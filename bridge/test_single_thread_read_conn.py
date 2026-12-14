"""B139: 単票取得（詳細・メッセージ）の SQLite 読み取り接続を再利用する回帰テスト。

実DBでは新しい接続を毎回張るだけで SQLite のスキーマ読込に約0.7ms かかり、
`GET /threads/{id}` と `/messages` のホットパスを支配していた。接続をスレッド
ローカルに使い回す最適化が壊れたら落ちるよう、以下を固定する:
  1. 同じ DB への連続した get_thread / get_messages で接続を張り直さない
  2. 他接続（hermes 本番プロセス相当）のコミットが次のクエリで見える（古いスナップショットに固定しない）
  3. DB ファイルが入れ替わった（dev/ino 変化）時は接続を張り直して新しい中身を返す
  4. 再利用経路の出力が毎回新規接続で読んだ結果と完全一致する
"""

import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import adapters as A  # noqa: E402


def _make_hermes_db(path) -> None:
    con = sqlite3.connect(str(path))
    con.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, display_name TEXT, title TEXT, cwd TEXT,
            last_activity_at REAL, started_at REAL, last_read_at REAL,
            message_count INTEGER, ended_at REAL, archived INTEGER,
            pinned INTEGER, hidden INTEGER, last_activity_description TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, tool_name TEXT, timestamp REAL, active INTEGER
        )
        """
    )
    now = time.time() - 600
    con.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h1", None, "Single thread", "/tmp", now, now - 10, None, 2, now, 0, 0, 0, "Done"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        ("h1", "user", "Hello", None, now - 5),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        ("h1", "assistant", "Hi there", None, now - 4),
    )
    con.commit()
    con.close()


def test_repeated_single_thread_reads_reuse_connection(tmp_path, monkeypatch):
    db = tmp_path / "hermes_state.db"
    _make_hermes_db(db)
    monkeypatch.setenv("HERMES_STATE_DB", str(db))

    real_connect = A.sqlite3.connect
    calls = {"n": 0}

    def counting_connect(*args, **kwargs):
        calls["n"] += 1
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(A.sqlite3, "connect", counting_connect)

    assert A.HermesAdapter.get_thread("h1") is not None
    after_first = calls["n"]

    for _ in range(3):
        A.HermesAdapter.get_thread("h1")
        msgs = A.HermesAdapter.get_messages("h1")
        assert len(msgs) == 2
    assert calls["n"] == after_first
    first_conn = A._read_only_connection(str(db))
    assert A._read_only_connection(str(db)) is first_conn


def test_cached_connection_sees_external_commits(tmp_path, monkeypatch):
    db = tmp_path / "hermes_state.db"
    _make_hermes_db(db)
    monkeypatch.setenv("HERMES_STATE_DB", str(db))

    assert len(A.HermesAdapter.get_messages("h1")) == 2

    writer = sqlite3.connect(str(db))
    writer.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        ("h1", "assistant", "New reply", None, time.time()),
    )
    writer.execute("UPDATE sessions SET message_count = 3 WHERE id = 'h1'")
    writer.commit()
    writer.close()

    msgs = A.HermesAdapter.get_messages("h1")
    assert [m.content for m in msgs] == ["Hello", "Hi there", "New reply"]
    assert A.HermesAdapter.get_thread("h1").message_count == 3


def test_replaced_db_file_reopens_connection(tmp_path, monkeypatch):
    db = tmp_path / "hermes_state.db"
    _make_hermes_db(db)
    monkeypatch.setenv("HERMES_STATE_DB", str(db))

    assert len(A.HermesAdapter.get_messages("h1")) == 2
    old_conn = A._read_only_connection(str(db))

    # 別ファイルを作って atomic に差し替える（inode が変わる）
    other = tmp_path / "hermes_state_new.db"
    _make_hermes_db(other)
    con = sqlite3.connect(str(other))
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, 1)",
        ("h1", "assistant", "From replacement", None, time.time()),
    )
    con.commit()
    con.close()
    os.replace(other, db)

    msgs = A.HermesAdapter.get_messages("h1")
    assert msgs[-1].content == "From replacement"
    assert A._read_only_connection(str(db)) is not old_conn


def test_reused_connection_matches_fresh_connection(tmp_path, monkeypatch):
    db = tmp_path / "hermes_state.db"
    _make_hermes_db(db)
    monkeypatch.setenv("HERMES_STATE_DB", str(db))

    # 1回目（新規接続）と2回目（再利用）
    first_thread = A.HermesAdapter.get_thread("h1")
    first_msgs = A.HermesAdapter.get_messages("h1")
    # 新規接続で読んだ参照値
    ref = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    ref.row_factory = sqlite3.Row
    try:
        ref_row = ref.execute(
            A._HERMES_THREAD_SELECT + " WHERE s.id = ? AND COALESCE(s.hidden, 0) = 0", ("h1",)
        ).fetchone()
        ref_msgs = ref.execute(
            "SELECT id, role, content, tool_name, timestamp FROM messages "
            "WHERE session_id = ? AND active = 1 ORDER BY id ASC",
            ("h1",),
        ).fetchall()
    finally:
        ref.close()

    second_thread = A.HermesAdapter.get_thread("h1")
    second_msgs = A.HermesAdapter.get_messages("h1")

    for summary in (first_thread, second_thread):
        assert summary.id == f"hermes:h1"
        assert summary.title == (ref_row["display_name"] or ref_row["title"])
        assert summary.message_count == 2
    for msgs in (first_msgs, second_msgs):
        assert [(m.id, m.role, m.content, m.tool_name, m.timestamp) for m in msgs] == [
            (
                str(r["id"]),
                A.normalize_role(r["role"] or "system"),
                r["content"] or "",
                r["tool_name"],
                A.to_iso_utc(r["timestamp"]),
            )
            for r in ref_msgs
        ]
