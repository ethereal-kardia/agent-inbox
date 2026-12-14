"""cycle 95 / B142: opencode 本文検索の候補スキャンに前置きフィルタを入れた契約を固定する。

実DBコピー（opencode.db 299MB / part 13,142行・36MB）の実測（2026-12-15）:
  part の内訳 = tool 3,052行 / 33.1MB、text 2,519行 / 2.0MB。
  `$.text` を持つ行は 2,519行で、JSON の先頭 64バイトに `"text"` キーがある。
  ところが旧クエリは 36MB 全部を `data LIKE '%term%'` で走査していた
  （opencode 検索 44ms のうち約 24ms が tool パートのスキャン）。

固定する不変条件:
  1. 候補スキャンの WHERE に `substr(data, 1, 64) LIKE '%"text"%'` の前置きフィルタが入り、
     全量 LIKE より前に評価される（外すと tool パート 33MB の全量走査に戻る）
  2. 並び替えは rowid だけで行い json_extract はサブクエリの外（B141 の契約を維持）
  3. 結果は旧実装（全行 LIKE）と一致する：`$.text` を持つ行なら
     キー順が違う JSON も tool 種別の行も従来どおり候補（前置きは「結果に寄与しない行を
     安く落とす」だけで、結果の意味を変えない）
  4. 前置きで落ちる行（JSON の先頭 64バイトに `"text"` が無い＝tool の output だけに
     term がある行）は一致にしない
"""

import json
import sqlite3

from agent_inbox_bridge import search_index as si

from test_bridge import client  # noqa: F401  (conftest の隔離DBを有効にする)


class _RecordingSqlite:
    """`si.sqlite3` を差し替えて実行された SQL を記録する（接続自体は本物）。"""

    def __init__(self):
        self.statements = []

    def connect(self, *args, **kwargs):
        conn = sqlite3.connect(*args, **kwargs)
        conn.set_trace_callback(self.statements.append)
        return conn


def _make_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT NOT NULL, "
        "time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL)"
    )
    base = 1_700_000_000_000

    def compact(d):
        # opencode と同じ区切りなし JSON
        return json.dumps(d, separators=(",", ":"), ensure_ascii=False)

    specs = [
        ("s1", 1, compact({"type": "text", "text": "alpha needle short"})),
        ("s1", 3, compact({"type": "text", "text": "alpha needle longest of s1"})),
        ("s2", 2, compact({"type": "text", "text": "needle in second session"})),
        # キー順が違う text パート
        ("s4", 4, compact({"text": "needle reordered keys", "type": "text"})),
        # tool パート: 巨大な output に term があるが `$.text` は持たない（前置きで落ちる）
        ("s3", 5, compact({"type": "tool", "tool": "bash",
                           "state": {"output": "A" * 20000 + " needle"}})),
        # tool 種別でも `$.text` を持つ行は従来どおり候補（結果の意味は変えない）
        ("s5", 6, compact({"type": "tool", "text": "needle tool text only"})),
    ]
    for i, (sid, t, data) in enumerate(specs):
        conn.execute(
            "INSERT INTO part VALUES (?,?,?,?,?,?)",
            (f"p{i}", f"m{i}", sid, base + t, base + t, data),
        )
    conn.commit()
    conn.close()
    return path


def _legacy_opencode(term, db_path):
    """旧実装（1文・全行 LIKE）の参照実装。"""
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


def test_prefilter_is_evaluated_before_full_like(tmp_path, monkeypatch):
    """前置きフィルタが外れると tool パート 33MB の全量 LIKE 走査に戻る。"""
    db = _make_db(str(tmp_path / "opencode.db"))
    rec = _RecordingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    res = si.search_opencode_term("needle", db)
    assert res
    sqls = [s for s in rec.statements if "FROM part" in s]
    assert sqls, rec.statements
    q = sqls[0]
    # 前置きフィルタが候補スキャンの WHERE にあり、全量 LIKE より前にある
    # trace コールバックはバインド済み SQL を渡すので term パターンで位置を見る
    pre = q.index("substr(data, 1, 64) LIKE '%\"text\"%'")
    assert pre < q.index("data LIKE '%needle%'")
    # B141 の契約（rowid だけで並び替え・json_extract はサブクエリの外）は維持
    assert "FROM (SELECT rowid AS rid FROM part" in q
    assert "JOIN part p ON p.rowid = t.rid" in q
    assert q.index("json_extract") < q.index("FROM (SELECT rowid AS rid")
    assert "ORDER BY time_created DESC LIMIT 2000" in q


def test_results_match_legacy_with_prefilter(tmp_path):
    db = _make_db(str(tmp_path / "opencode.db"))
    for term in ("needle", "alpha", "second", "reordered", "tool", "no_such_term"):
        assert si.search_opencode_term(term, db) == _legacy_opencode(term, db), term
    # キー順が違う text パートも拾える
    assert si.search_opencode_term("reordered", db) == {"opencode:s4": "needle reordered keys"}
    # `$.text` を持つ行は種別が tool でも従来どおり候補（意味を変えない）
    assert "opencode:s5" in si.search_opencode_term("needle", db)
    # 同じセッションでは最長の text が勝つ（従来どおり）
    assert si.search_opencode_term("needle", db)["opencode:s1"] == "alpha needle longest of s1"


def test_tool_output_only_matches_are_skipped(tmp_path):
    """tool の output にしか無い語は一致しない（前置きで落ちる＝走査しない）。"""
    db = _make_db(str(tmp_path / "opencode.db"))
    assert si.search_opencode_term("AAAA", db) == {}
    # 前置きで落ちる行の数を SQL で確認（tool output の行は候補にならない）
    conn = sqlite3.connect(db)
    try:
        cand = conn.execute(
            "SELECT COUNT(*) FROM part WHERE substr(data, 1, 64) LIKE '%\"text\"%' "
            "AND data LIKE '%AAAA%'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert cand == 0
