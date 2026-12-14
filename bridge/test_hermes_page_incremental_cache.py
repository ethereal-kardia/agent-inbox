"""cycle 101 / B148: 一覧1ページ分の hermes ThreadSummary をセッション単位の版で使い回す。

背景（実DBコピー・2026-12-15 実測）:
  `GET /threads?limit=150&include_archived=true` は DB 版が変わると1ページ分を
  `_HERMES_THREAD_SELECT` で読み直す。この SQL は top150 セッションの
  `visible_message_count` のために active 約17k行の content を読み、1回 17〜21ms。
  DB 版は hermes の他セッションへの書き込みでも変わるので、実行中はほぼ毎ポーリングが
  このコストを払っていた（live: warm 3.3ms / DB変化時 25〜47ms）。

このファイルで固定する不変条件:
  1. 応答は従来の全件 SELECT 経路と同値（visible_message_count / first_user_msg / last_msg /
     title / snippet / message_count など ThreadSummary の全フィールド）
  2. DB が変わっても、変わっていないセッションは expensive な SELECT を再実行しない
     （変わったセッションだけ組み立てる）
  3. 検出漏れしない: 追加・active 切替・content/role の書き換え・sessions 行の変更で必ず更新
  4. transcript_revision 列/トリガが無い旧スキーマは従来経路へフォールバックして動く
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import adapters as A  # noqa: E402


def _make_db(path: str, legacy: bool = False) -> None:
    conn = sqlite3.connect(path)
    if legacy:
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, display_name TEXT, title TEXT,"
            " cwd TEXT, last_activity_at REAL, started_at REAL, last_read_at REAL,"
            " message_count INTEGER, ended_at REAL, archived INTEGER, pinned INTEGER,"
            " hidden INTEGER, last_activity_description TEXT)"
        )
    else:
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, display_name TEXT, title TEXT,"
            " cwd TEXT, last_activity_at REAL, started_at REAL, last_read_at REAL,"
            " message_count INTEGER, ended_at REAL, archived INTEGER, pinned INTEGER,"
            " hidden INTEGER, last_activity_description TEXT,"
            " transcript_revision INTEGER DEFAULT 0)"
        )
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,"
        " role TEXT, content TEXT, tool_name TEXT, timestamp REAL, active INTEGER)"
    )
    conn.execute(
        "CREATE INDEX idx_messages_session_active"
        " ON messages(session_id, active, timestamp)"
    )
    if not legacy:
        conn.execute(
            "CREATE TRIGGER messages_transcript_revision_update"
            " AFTER UPDATE OF role, content, tool_calls, tool_name ON messages"
            " BEGIN UPDATE sessions SET transcript_revision = transcript_revision + 1"
            " WHERE id = new.session_id; END"
        )
    conn.commit()
    conn.close()


def _insert_session(path: str, sid: str, title: str, activity: float) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO sessions (id, display_name, title, cwd, last_activity_at, started_at,"
        " last_read_at, message_count, ended_at, archived, pinned, hidden,"
        " last_activity_description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (sid, None, title, "/home/testuser", activity, activity - 10, None, 1,
         activity - 5, 0, 0, 0, "desc"),
    )
    conn.commit()
    conn.close()


def _insert_message(path: str, sid: str, role: str, content: str, active: int = 1) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (sid, role, content, None, time.time(), active),
    )
    conn.commit()
    conn.close()


def _reference_threads(path: str, ids):
    """従来経路と同じ SQL で読んだ「正解」の ThreadSummary。"""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    ph = ",".join("?" for _ in ids)
    sql = (
        A._HERMES_THREAD_SELECT
        + f" WHERE s.id IN ({ph}) AND COALESCE(s.hidden, 0) = 0"
    )
    rows = conn.execute(sql, tuple(ids)).fetchall()
    conn.close()
    now = time.time()
    return {t.id: t for t in (A._hermes_thread_from_row(row, now) for row in rows)}


@pytest.fixture
def hermes_db(tmp_path, monkeypatch):
    path = str(tmp_path / "hermes.db")
    _make_db(path)
    monkeypatch.setenv("HERMES_STATE_DB", path)
    A.clear_row_cache()
    yield path
    A.clear_row_cache()


def _seed(path: str):
    base = time.time() - 500
    _insert_session(path, "s1", "Session One", base + 100)
    _insert_session(path, "s2", "Session Two", base + 200)
    _insert_message(path, "s1", "user", "hello s1")
    _insert_message(path, "s1", "assistant", "")  # 空本文（tool-call 行）
    _insert_message(path, "s1", "tool", "tool output")
    _insert_message(path, "s2", "user", "whitespace test")
    _insert_message(path, "s2", "assistant", "   ")  # 空白のみ（TRIM で除外）
    _insert_message(path, "s2", "assistant", "real answer")


def _fields(summary):
    return summary.model_dump(exclude={"status"})


def test_ids_path_matches_reference_full_select(hermes_db):
    """高速経路の ThreadSummary は従来 SQL の結果と全フィールド一致する。"""
    _seed(hermes_db)
    got = {t.id: t for t in A.HermesAdapter.get_threads(ids=["s2", "s1"])}
    want = _reference_threads(hermes_db, ["s1", "s2"])
    assert set(got) == set(want)
    for tid in want:
        assert _fields(got[tid]) == _fields(want[tid])
    assert got["hermes:s1"].message_count == 2  # 空 assistant は数えない
    assert got["hermes:s2"].message_count == 2  # 空白のみ assistant は数えない


def test_only_changed_session_is_rebuilt_after_db_change(hermes_db, monkeypatch):
    """DB が変わっても、変わっていないセッションは再構築（expensive SQL）しない。"""
    _seed(hermes_db)
    ids = ["s1", "s2"]
    first = {t.id: t for t in A.HermesAdapter.get_threads(ids=ids)}
    assert first["hermes:s1"].message_count == 2

    calls = []
    real = A._hermes_thread_from_row

    def spy(row, at):
        calls.append(str(row["id"]))
        return real(row, at)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy)

    _insert_message(hermes_db, "s1", "assistant", "new reply")  # s1 だけ変更
    second = {t.id: t for t in A.HermesAdapter.get_threads(ids=ids)}
    assert calls == ["s1"], f"変わっていない s2 まで再構築している: {calls}"
    assert second["hermes:s1"].message_count == 3
    assert _fields(second["hermes:s2"]) == _fields(first["hermes:s2"])

    # 念のため正解と同値
    want = _reference_threads(hermes_db, ids)
    for tid in want:
        assert _fields(second[tid]) == _fields(want[tid])


def test_content_update_invalidates_without_active_change(hermes_db, monkeypatch):
    """active 集合が同じでも content 書き換え（空→本文）を検出して更新する。"""
    _seed(hermes_db)
    ids = ["s1", "s2"]
    A.HermesAdapter.get_threads(ids=ids)  # キャッシュを温める
    calls = []
    real = A._hermes_thread_from_row

    def spy(row, at):
        calls.append(str(row["id"]))
        return real(row, at)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy)

    conn = sqlite3.connect(hermes_db)
    conn.execute(
        "UPDATE messages SET content = 'filled in' WHERE session_id = 's1'"
        " AND role = 'assistant' AND content = ''"
    )
    conn.commit()
    conn.close()

    got = {t.id: t for t in A.HermesAdapter.get_threads(ids=ids)}
    assert calls == ["s1"], f"content 変更が検出されていない: {calls}"
    assert got["hermes:s1"].message_count == 3
    want = _reference_threads(hermes_db, ids)
    assert _fields(got["hermes:s1"]) == _fields(want["hermes:s1"])


def test_active_toggle_invalidates(hermes_db, monkeypatch):
    """active の切替（id 集合の変化）を検出して件数・抜粋を更新する。"""
    _seed(hermes_db)
    ids = ["s1", "s2"]
    A.HermesAdapter.get_threads(ids=ids)
    calls = []
    real = A._hermes_thread_from_row

    def spy(row, at):
        calls.append(str(row["id"]))
        return real(row, at)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy)

    conn = sqlite3.connect(hermes_db)
    conn.execute(
        "UPDATE messages SET active = 0 WHERE session_id = 's2' AND content = 'real answer'"
    )
    conn.commit()
    conn.close()

    got = {t.id: t for t in A.HermesAdapter.get_threads(ids=ids)}
    assert calls == ["s2"], f"active 切替が検出されていない: {calls}"
    assert got["hermes:s2"].message_count == 1
    want = _reference_threads(hermes_db, ids)
    assert _fields(got["hermes:s2"]) == _fields(want["hermes:s2"])


def test_session_row_change_invalidates(hermes_db, monkeypatch):
    """sessions 行の変更（タイトル/アーカイブ）だけで再構築する。"""
    _seed(hermes_db)
    ids = ["s1", "s2"]
    A.HermesAdapter.get_threads(ids=ids)
    calls = []
    real = A._hermes_thread_from_row

    def spy(row, at):
        calls.append(str(row["id"]))
        return real(row, at)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy)

    conn = sqlite3.connect(hermes_db)
    conn.execute("UPDATE sessions SET title = 'Renamed Two', archived = 1 WHERE id = 's2'")
    conn.commit()
    conn.close()

    got = {t.id: t for t in A.HermesAdapter.get_threads(ids=ids)}
    assert calls == ["s2"]
    assert got["hermes:s2"].title == "Renamed Two"
    assert got["hermes:s2"].archived is True


def test_legacy_schema_falls_back_to_full_select(tmp_path, monkeypatch):
    """transcript_revision 列/トリガが無い旧スキーマでも従来どおり動く。"""
    path = str(tmp_path / "legacy.db")
    _make_db(path, legacy=True)
    monkeypatch.setenv("HERMES_STATE_DB", path)
    A.clear_row_cache()
    try:
        _seed(path)
        got = {t.id: t for t in A.HermesAdapter.get_threads(ids=["s1", "s2"])}
        want = _reference_threads(path, ["s1", "s2"])
        assert set(got) == set(want)
        for tid in want:
            assert _fields(got[tid]) == _fields(want[tid])
    finally:
        A.clear_row_cache()
