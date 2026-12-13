"""B85: 一括状態更新(bulk-state)が pending な exec_policy を奪う/取りこぼす穴の回帰テスト。

背景:
- `POST /api/v1/threads` で `exec_policy=readonly` を指定した直後、スレッドIDは未確定なので
  `pending_exec_policies` に積み、そのスレッドが最初に観測された経路で
  `_bind_pending_exec_policies()` が一度だけ thread_states へ書き込む。
- ところが bulk-state（B81）だけはアダプタの一覧を自分で引いて thread_states を書くため、
  紐付けを通らずに「状態行」を先に作ってしまっていた。pending の候補条件は
  「状態行がまだ無いスレッド」なので、以後 pending は永久に紐付かず、
  ユーザーが要求した readonly が既定の yolo（全権限）に化ける
  （実測: bulk-state 直後の詳細 `exec_policy=yolo` / 返信 argv に `--yolo`）。
"""

import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


def _install_fake_hermes(tmp_path, monkeypatch, name="fake_hermes.sh"):
    """argv を「プロセスごとのファイル」に原子的に記録する偽 hermes。

    同じテスト内で create_session と reply が並行して走るため、単一ファイルに `>` で
    上書きすると (a) 書き込み途中を読んで空 argv になる (b) 古い create_session の
    argv を reply の argv と誤読する、の2つの flake があった（実測 1/19 で失敗）。
    `$ARGV_OUT.<pid>` に tmp+mv で置き、テスト側は最新 mtime を読む。
    """
    argv_prefix = str(tmp_path / ("argv_" + name + ".txt"))
    fake_bin = tmp_path / name
    fake_bin.write_text(
        "#!/usr/bin/env bash\n"
        'tmp="$ARGV_OUT.$$.tmp"\n'
        'printf \'%s\\n\' "$@" > "$tmp"\n'
        'mv "$tmp" "$ARGV_OUT.$$"\n',
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setenv("ARGV_OUT", argv_prefix)
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "replies"))
    return argv_prefix


def _argv_files(argv_prefix):
    import glob

    return [p for p in glob.glob(argv_prefix + ".*") if not p.endswith(".tmp")]


def _wait_argv(argv_prefix, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        files = [p for p in _argv_files(argv_prefix) if os.path.getsize(p) > 0]
        if files:
            newest = max(files, key=os.path.getmtime)
            return [ln for ln in open(newest, encoding="utf-8").read().split("\n") if ln]
        time.sleep(0.02)
    raise AssertionError("argv was not recorded")


def _clear_argv(argv_prefix):
    for path in _argv_files(argv_prefix):
        os.unlink(path)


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


def test_bulk_state_binds_pending_policy_before_writing_state(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    argv_file = _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)
    _insert_hermes_session("h2", "/home/testuser", time.time())

    # アプリの「まとめて既読/アーカイブ」に相当する書き込みが先に来るケース
    r = client.post(
        "/api/v1/threads/bulk-state",
        headers=headers,
        json={"thread_ids": ["hermes:h2"], "patch": {"unread": False}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_ids"] == ["hermes:h2"]

    # 要求した readonly が失われていないこと（ここが修正前は yolo だった）
    detail = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "readonly"
    assert _state_rows()["hermes:h2"] == "readonly"

    # 返信も readonly の argv（-t で書き込み系ツール無効 / --yolo なし）
    _clear_argv(argv_file)
    reply = client.post(
        "/api/v1/threads/hermes:h2/reply", headers=headers, json={"message": "next"}
    )
    assert reply.status_code == 202, reply.text
    argv = _wait_argv(argv_file)
    assert "-t" in argv, argv
    assert "--yolo" not in argv, argv


def test_bulk_state_explicit_exec_policy_wins_and_consumes_pending(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)
    _insert_hermes_session("h2", "/home/testuser", time.time())

    r = client.post(
        "/api/v1/threads/bulk-state",
        headers=headers,
        json={"thread_ids": ["hermes:h2"], "patch": {"exec_policy": "standard"}},
    )
    assert r.status_code == 200, r.text
    # 明示 patch が勝つ（pending の readonly で上書きしない）
    assert _state_rows()["hermes:h2"] == "standard"

    # pending は消費済みなので、後から現れた別スレッドに readonly が漏れない
    _insert_hermes_session("h3", "/home/testuser", time.time())
    detail = client.get("/api/v1/threads/hermes:h3", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "yolo"
    assert "hermes:h3" not in _state_rows()


def test_bulk_state_does_not_steal_pending_from_other_thread(client, tmp_path, monkeypatch):
    """既存スレッドへの bulk-state が、新規スレッド用の pending を横取りしない。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)

    # h1 は updated_at が作成時刻より十分古いので候補にならない（従来どおり）
    r = client.post(
        "/api/v1/threads/bulk-state",
        headers=headers,
        json={"thread_ids": ["hermes:h1"], "patch": {"unread": False}},
    )
    assert r.status_code == 200, r.text
    assert _state_rows()["hermes:h1"] == "yolo"

    # 新規スレッドが現れれば pending はそちらに付く
    _insert_hermes_session("h2", "/home/testuser", time.time())
    detail = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert detail.json()["exec_policy"] == "readonly"
    assert _state_rows()["hermes:h2"] == "readonly"


def test_bulk_state_with_missing_id_keeps_pending_for_real_thread(client, tmp_path, monkeypatch):
    """存在しないIDだけの bulk-state では pending を消費しない。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)
    _create_readonly_thread(client, headers)

    r = client.post(
        "/api/v1/threads/bulk-state",
        headers=headers,
        json={"thread_ids": ["hermes:ghost"], "patch": {"unread": False}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["not_found_ids"] == ["hermes:ghost"]

    _insert_hermes_session("h2", "/home/testuser", time.time())
    detail = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert detail.json()["exec_policy"] == "readonly"
