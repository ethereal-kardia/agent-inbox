"""B83: 新規作成時の exec_policy を「一覧取得前」でも詳細/返信で解決する回帰テスト。

従来は pending な exec_policy の紐付けが `_load_raw_threads`（一覧系エンドポイント）
だけで行われていたため、作成直後にスレッド詳細を開いて返信すると、要求した
readonly/standard ではなく既定の yolo で走っていた
（実測: 詳細 `exec_policy=yolo` / 返信 argv に `--yolo`）。
`_find_thread`（詳細・返信・state PATCH・queue など全部が通る）で解決する。
"""

import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


def _install_fake_hermes(tmp_path, monkeypatch, name="fake_hermes.sh"):
    argv_file = str(tmp_path / ("argv_" + name + ".txt"))
    fake_bin = tmp_path / name
    fake_bin.write_text(
        "#!/usr/bin/env bash\n"
        # 同一テスト内で create_session と reply の偽バイナリが並行して走るため、
        # 直接 `>` で書くと「サイズ>0 を確認 → 読み出し」の間に切り詰められて
        # 空argvを読むことがある（実測 1/19 で flake）。一時ファイル + mv で原子的に置換する。
        'tmp="$ARGV_OUT.$$.tmp"\n'
        'printf \'%s\\n\' "$@" > "$tmp"\n'
        'mv "$tmp" "$ARGV_OUT"\n',
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setenv("ARGV_OUT", argv_file)
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "replies"))
    return argv_file


def _wait_argv(argv_file, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(argv_file) and os.path.getsize(argv_file) > 0:
            return [ln for ln in open(argv_file, encoding="utf-8").read().split("\n") if ln]
        time.sleep(0.02)
    raise AssertionError("argv was not recorded")


def _clear_argv(argv_file):
    if os.path.exists(argv_file):
        os.unlink(argv_file)


def _insert_hermes_session(session_id, cwd, activity_at):
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, None, "New Task", cwd, activity_at, activity_at - 5, None,
         1, None, 0, 0, 0, "started"),
    )
    conn.commit()
    conn.close()


def _state_rows():
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        return {
            row[0]: row[1]
            for row in conn.execute("SELECT thread_id, exec_policy FROM thread_states")
        }
    finally:
        conn.close()


def _create_readonly_thread(client, headers, workspace="/home/testuser"):
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={
            "agent": "hermes",
            "prompt": "read only task",
            "workspace": workspace,
            "exec_policy": "readonly",
        },
    )
    assert r.status_code == 202, r.text


def test_detail_binds_pending_policy_before_any_list(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    argv_file = _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)
    _insert_hermes_session("h2", "/home/testuser", time.time())

    # 一覧取得なしで詳細を開く: ここで紐付いていないと yolo のまま
    detail = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "readonly"

    # そのまま返信しても readonly の argv（-t で書き込み系ツール無効）
    _clear_argv(argv_file)
    reply = client.post(
        "/api/v1/threads/hermes:h2/reply", headers=headers, json={"message": "next"}
    )
    assert reply.status_code == 202, reply.text
    argv = _wait_argv(argv_file)
    assert "-t" in argv, argv
    assert "--yolo" not in argv, argv

    # 紐付けは一度きり（後から一覧を踏んでも同じ値）
    listed = client.get("/api/v1/threads?agent=hermes", headers=headers).json()["items"]
    policies = {item["id"]: item["exec_policy"] for item in listed}
    assert policies["hermes:h2"] == "readonly"
    assert policies["hermes:h1"] == "yolo"
    assert _state_rows()["hermes:h2"] == "readonly"


def test_reply_binds_pending_policy_without_detail_or_list(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    argv_file = _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)
    _insert_hermes_session("h5", "/home/testuser", time.time())

    reply = client.post(
        "/api/v1/threads/hermes:h5/reply", headers=headers, json={"message": "next"}
    )
    assert reply.status_code == 202, reply.text
    argv = _wait_argv(argv_file)
    assert "-t" in argv, argv
    assert "--yolo" not in argv, argv
    assert _state_rows()["hermes:h5"] == "readonly"


def test_detail_does_not_steal_policy_from_newest_candidate(client, tmp_path, monkeypatch):
    """複数の未状態スレッドがある時は一覧と同じ規則（最新を採用）で紐付ける。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)
    now = time.time()
    _insert_hermes_session("h2", "/home/testuser", now - 120)
    _insert_hermes_session("h3", "/home/testuser", now)

    # 古い方の詳細を開いても、ポリシーは新しい方に付く（誤爆しない）
    older = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert older.status_code == 200
    rows = _state_rows()
    assert "hermes:h2" not in rows
    assert rows["hermes:h3"] == "readonly"

    newer = client.get("/api/v1/threads/hermes:h3", headers=headers)
    assert newer.json()["exec_policy"] == "readonly"


def test_detail_without_pending_does_not_write_state(client):
    headers = _get_auth_headers(client)
    detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "yolo"
    assert _state_rows() == {}


def test_detail_rejects_unknown_thread_after_binding(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)

    missing = client.get("/api/v1/threads/hermes:does-not-exist", headers=headers)
    assert missing.status_code == 404
