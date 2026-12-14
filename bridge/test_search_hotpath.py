"""cycle 94 / B141: 検索（`?q=`）のホットパスを速くした契約を固定する。

実DBコピー（2771スレッド・hermes 1.05GB / opencode 299MB / agy index 73MB）の
in-process 実測（2026-12-15）:
  `list_threads(q=...)` p50: the 99.0ms -> 75.7ms / 設定 164.0ms -> 111.5ms /
  th 164.5ms -> 103.1ms。
内訳（修正前）: hermes 25.6 / 72.7 / 64.4ms、opencode 53.3 / 29.1 / 57.0ms、
agy search 2.9 / 43.4 / 25.0ms、agy sync 7.2ms（3エージェントは直列実行）。

このファイルで固定する不変条件:
  1. opencode 検索は「軽い rowid で時間順に並べて LIMIT → その行だけ data を引く」二段構え
     （旧実装の1文クエリに戻ると実行SQLのスキャンで落ちる）
  2. 結果辞書は旧 SQL（1文・ORDER BY time_created DESC）と完全一致（順序・同点は除く内容一致）
  3. hermes / agy の LIKE フォールバックは lower(content) を使わない
     （= 行ごとの lower() 呼び出しで 10ms 損していた）が、大文字小文字の一致は従来どおり
  4. 3エージェントの本文検索は並行実行（直列に戻ると 2×sleep の時間で落ちる）
  5. 並行化しても 1 エージェントでも彼我の結果は従来と同じ（同値）
"""

import sqlite3
import threading
import time

import pytest

from agent_inbox_bridge import search_index as si
from agent_inbox_bridge.models import ThreadSummary

from test_bridge import client  # noqa: F401  (conftest の隔離DBを有効にする)


class _RecordingSqlite:
    """`si.sqlite3` を差し替えて実行された SQL を記録する（接続自体は本物）。"""

    def __init__(self):
        self.statements = []

    def connect(self, *args, **kwargs):
        conn = sqlite3.connect(*args, **kwargs)
        conn.set_trace_callback(self.statements.append)
        return conn


def _make_opencode_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT NOT NULL, "
        "time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL)"
    )
    rows = []
    # 3 sessions / 同じ time_created の同点・長さ違い・text 以外の part を混ぜる
    base = 1_700_000_000_000
    import json as _json

    def text(t):
        return _json.dumps({"type": "text", "text": t})

    specs = [
        ("s1", 1, text("alpha needle short")),
        ("s1", 1, text("alpha needle slightly longer")),   # 同じ時刻でより長い → こちらが勝つ
        ("s1", 3, text("alpha needle longest of s1")),
        ("s2", 2, text("needle in second session")),
        ("s2", 2, '{"type":"tool","text":"needle tool text"}'),
        ("s2", 4, '{"type":"text","text":"needle in a json text part"}'),
        ("s3", 5, text("no match here")),
    ]
    for i, (sid, t, data) in enumerate(specs):
        rows.append((f"p{i}", f"m{i}", sid, base + t, base + t, data))
    conn.executemany("INSERT INTO part VALUES (?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return path


def _legacy_opencode(term, db_path):
    """旧実装（1文 SQL + ORDER BY time_created DESC）の参照実装。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        rows = conn.execute(
            "SELECT session_id, json_extract(data, '$.text') FROM part WHERE data LIKE ? "
            "ORDER BY time_created DESC LIMIT 2000",
            (f"%{term}%",),
        ).fetchall()
    finally:
        conn.close()
    results = {}
    for sid, text in rows:
        if isinstance(text, str) and term in si.normalize_text(text):
            key = f"opencode:{sid}"
            if key not in results or len(text) > len(results[key]):
                results[key] = text
    return results


def test_opencode_search_matches_legacy_sql(tmp_path):
    db = _make_opencode_db(str(tmp_path / "opencode.db"))
    for term in ("needle", "alpha", "second", "json", "no_match_here"):
        assert si.search_opencode_term(term, db) == _legacy_opencode(term, db), term
    assert si.search_opencode_term("needle", db)["opencode:s2"] == "needle in a json text part"


def test_opencode_search_sorts_rowids_before_extracting_text(tmp_path, monkeypatch):
    """1文クエリ（data を含む行を丸ごとソート）に戻ったら落ちる。"""
    db = _make_opencode_db(str(tmp_path / "opencode.db"))
    rec = _RecordingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    res = si.search_opencode_term("needle", db)
    assert res  # 実結果が出ていること
    sqls = [s for s in rec.statements if "FROM part" in s]
    assert sqls, rec.statements
    q = sqls[0]
    assert "FROM (SELECT rowid AS rid FROM part" in q
    assert "JOIN part p ON p.rowid = t.rid" in q
    # 並び替えより前に text を展開しない（json_extract はサブクエリの外）
    assert q.index("json_extract") < q.index("FROM (SELECT rowid AS rid")
    assert "ORDER BY time_created DESC LIMIT 2000" in q


def test_like_fallback_does_not_lower_each_row(tmp_path, monkeypatch):
    """`lower(content) LIKE` に戻ったら落ちる（行ごとの lower() が 10ms 損）。"""
    hermes_db = tmp_path / "hermes.db"
    conn = sqlite3.connect(hermes_db)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, "
        "active INTEGER, role TEXT)"
    )
    conn.execute(
        "CREATE TABLE messages_fts_trigram (rowid INTEGER, content TEXT)"
    )
    conn.execute("INSERT INTO messages VALUES (1, 's1', 'Hello World', 1, 'user')")
    conn.execute("INSERT INTO messages_fts_trigram VALUES (1, 'Hello World')")
    conn.commit()
    conn.close()

    rec = _RecordingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    # 2文字（FTS trigram の下限未満）→ LIKE フォールバック。大文字小文字は従来どおり無視
    res = si.search_hermes_term("HE", str(hermes_db))
    assert res == {"hermes:s1": "Hello World"}
    like_sql = [s for s in rec.statements if "LIKE" in s and "messages" in s]
    assert like_sql, rec.statements
    assert "lower(content) LIKE" not in like_sql[0]
    assert "content LIKE" in like_sql[0]


def _thread(i: int) -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:t{i}",
        agent="hermes",
        external_id=f"t{i}",
        title=f"title {i}",
        snippet="snippet",
        status="idle",
        workspace="/home/kirin/workspace/agent-inbox",
        updated_at="2026-12-15T00:00:00Z",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def test_body_search_runs_agents_in_parallel(monkeypatch):
    """3エージェントを直列に戻すと 0.5 秒超で落ちる（並行なら約 0.25 秒）。"""
    threads = [_thread(i) for i in range(3)]

    def slow_hermes(term, db_path=None):
        time.sleep(0.25)
        return {"hermes:t0": "hermes body needle"}

    def slow_opencode(term, db_path=None):
        time.sleep(0.25)
        return {"opencode:s1": "opencode body needle"}

    class _FakeAgy:
        def sync(self, brain_dir=None):
            return {"indexed": 0, "skipped": 0, "removed": 0}

        def search_term(self, term, brain_dir=None, auto_sync=True):
            time.sleep(0.25)
            return {"agy:c1": "agy body needle"}

    monkeypatch.setattr(si, "search_hermes_term", slow_hermes)
    monkeypatch.setattr(si, "search_opencode_term", slow_opencode)
    monkeypatch.setattr(si, "get_agy_search_index", lambda: _FakeAgy())
    si.clear_normalize_cache()

    t0 = time.monotonic()
    matches = si.search_thread_matches(threads, "needle", {"hermes", "opencode", "agy"})
    elapsed = time.monotonic() - t0

    # 直列なら 0.25*3 = 0.75s。並行なら 0.25s + 同期のオーバーヘッド
    assert elapsed < 0.45, f"body search looks sequential: {elapsed:.2f}s"
    assert matches.matched_ids == {"hermes:t0", "opencode:s1", "agy:c1"}
    assert matches.best_body_hit == {
        "hermes:t0": "hermes body needle",
        "opencode:s1": "opencode body needle",
        "agy:c1": "agy body needle",
    }


def test_parallel_search_merges_results_like_sequential(monkeypatch):
    """並行化しても 1 エージェントのみ・複数エージェントの結果は同値。"""
    threads = [_thread(i) for i in range(4)]

    def hermes_hit(term, db_path=None):
        return {"hermes:t1": "needle in hermes"}

    def opencode_hit(term, db_path=None):
        return {"opencode:s9": "needle in opencode"}

    monkeypatch.setattr(si, "search_hermes_term", hermes_hit)
    monkeypatch.setattr(si, "search_opencode_term", opencode_hit)
    monkeypatch.setattr(si, "get_agy_search_index", lambda: None)
    si.clear_normalize_cache()

    only_hermes = si.search_thread_matches(threads, "needle", {"hermes"})
    assert only_hermes.matched_ids == {"hermes:t1"}
    both = si.search_thread_matches(threads, "needle", {"hermes", "opencode"})
    assert both.matched_ids == {"hermes:t1", "opencode:s9"}
    assert both.best_body_hit["hermes:t1"] == "needle in hermes"
    assert both.best_body_hit["opencode:s9"] == "needle in opencode"
