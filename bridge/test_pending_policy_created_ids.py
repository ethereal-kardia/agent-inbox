"""B92: 作成時の exec_policy が無関係な既存スレッドに吸い取られるのを防ぐ。

従来の pending exec_policy（B46/B83）は「状態行がまだ無い・直近5分に動いた」スレッドを
候補にし、max(updated_at) へ束縛していた。新規スレッドは CLI 起動直後でまだ一覧に
現れていないことが多く、その瞬間に一覧を引くと（アプリは作成直後に一覧を取り直す）、
無関係な「最近動いただけのスレッド」がポリシーを吸い取り、新規スレッドは既定の
yolo（全権限）で走っていた（実測: 隔離 :8766 で readonly 指定 → 別スレッドが readonly、
新規スレッドの返信 argv に --yolo）。

修正後は、作成要求の時点で存在した（直近に動きのあった）スレッドIDを pending に
一緒に保存し、候補から除外する。新規スレッドが現れてから一度だけ束縛する。
"""

import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from test_pending_policy_bind import (  # noqa: E402
    _clear_argv,
    _create_readonly_thread,
    _insert_hermes_session,
    _install_fake_hermes,
    _state_rows,
    _wait_argv,
)


def _pending_rows():
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        row = conn.execute(
            "SELECT value FROM config WHERE key = 'pending_exec_policies_json'"
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return []
    import json

    try:
        data = json.loads(row[0])
    except Exception:
        return []
    return data if isinstance(data, list) else []


def test_recent_unrelated_thread_does_not_steal_pending_policy(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)

    # 直近5秒前に動いた「状態行の無い」既存スレッド（旧ロジックでは最有力候補）
    _insert_hermes_session("other", "/home/testuser", time.time() - 5)

    # readonly で作成（偽バイナリはセッション行を作らない＝新規スレッドはまだ一覧に無い）
    _create_readonly_thread(client, headers)

    # アプリが作成直後に一覧を取り直す状況を再現
    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.status_code == 200

    # 既存スレッドは吸い取られておらず、pending は保留のまま
    assert _state_rows().get("hermes:other") is None
    assert len(_pending_rows()) == 1
    assert _pending_rows()[0].get("known_thread_ids"), _pending_rows()


def test_policy_binds_to_new_thread_once_it_appears(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    argv_file = _install_fake_hermes(tmp_path, monkeypatch)

    _insert_hermes_session("other", "/home/testuser", time.time() - 5)
    _create_readonly_thread(client, headers)
    client.get("/api/v1/threads?agent=hermes", headers=headers)  # 新規が現れる前の一覧

    # 新規スレッドが現れる（CLI がセッション行を書いた）
    _insert_hermes_session("h9", "/home/testuser", time.time())

    detail = client.get("/api/v1/threads/hermes:h9", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "readonly"

    # 返信は readonly の argv（-t で書き込み系ツールを無効化）で走る
    _clear_argv(argv_file)
    reply = client.post(
        "/api/v1/threads/hermes:h9/reply", headers=headers, json={"message": "next"}
    )
    assert reply.status_code == 202, reply.text
    argv = _wait_argv(argv_file)
    assert "-t" in argv, argv
    assert "--yolo" not in argv, argv

    rows = _state_rows()
    assert rows["hermes:h9"] == "readonly"
    assert rows.get("hermes:other") is None
    assert _pending_rows() == []


def test_thread_touched_after_request_but_before_new_one_is_not_used(client, tmp_path, monkeypatch):
    """要求時刻より前に動いた別スレッド（1時間以上前）も候補にしない。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)

    _insert_hermes_session("old", "/home/testuser", time.time() - 7200)
    _insert_hermes_session("recent", "/home/testuser", time.time() - 30)
    _create_readonly_thread(client, headers)
    client.get("/api/v1/threads?agent=hermes", headers=headers)

    assert _state_rows().get("hermes:old") is None
    assert _state_rows().get("hermes:recent") is None

    _insert_hermes_session("h10", "/home/testuser", time.time())
    detail = client.get("/api/v1/threads/hermes:h10", headers=headers)
    assert detail.json()["exec_policy"] == "readonly"
    assert _state_rows()["hermes:h10"] == "readonly"


def test_legacy_pending_record_without_snapshot_still_binds(client, tmp_path, monkeypatch):
    """known_thread_ids の無い旧レコードは従来どおり束縛する（後方互換）。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)

    from main import get_state_store

    _insert_hermes_session("other", "/home/testuser", time.time() - 5)
    get_state_store().add_pending_exec_policy("hermes", "", "readonly")  # 旧形式

    client.get("/api/v1/threads?agent=hermes", headers=headers)

    assert _state_rows().get("hermes:other") == "readonly"
    assert _pending_rows() == []
