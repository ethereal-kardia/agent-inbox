"""B145: agy 検索のパディング FTS（2文字語も索引で引く）の回帰テスト。

2文字以下の語が LIKE 全走査に落ちていたのを、本文の文字間にセパレータを挟んだ
trigram FTS で引くようにした。ここでは
- 結果が従来の LIKE 実装と完全一致すること（最大 id のドキュメントが勝つ）
- 2文字以上の検索が FTS の MATCH だけで完結し LIKE を発行しないこと
- 1文字語は従来どおり LIKE フォールバックで引けること
- 旧スキーマの DB を開いたら自動でパディング FTS に移行されること
を固定する。
"""

import json
import os
import sqlite3
import tempfile

from agent_inbox_bridge import search_index as si


def _write_transcript(brain_dir: str, cid: str, docs):
    logs_dir = os.path.join(brain_dir, cid, ".system_generated", "logs")
    os.makedirs(logs_dir, exist_ok=True)
    path = os.path.join(logs_dir, "transcript.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        for kind, text in docs:
            if kind == "user":
                f.write(json.dumps({
                    "type": "USER_INPUT",
                    "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>",
                }, ensure_ascii=False) + "\n")
            else:
                f.write(json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "response": text,
                }, ensure_ascii=False) + "\n")


def _seed_index(tmp_path):
    brain = os.path.join(tmp_path, "brain")
    db = os.path.join(tmp_path, "search.db")
    _write_transcript(brain, "c1", [
        ("user", "設定を確認して"),
        ("assistant", "Settings 設定完了"),
    ])
    _write_transcript(brain, "c2", [
        ("user", "日本語の設定 test"),
    ])
    _write_transcript(brain, "c3", [
        ("user", "the quick brown fox"),
        ("assistant", "nothing here 設定"),
    ])
    index = si.AgySearchIndex(db)
    index.sync(brain)
    return index, db


def _reference_like(db: str, term: str):
    """従来実装（LIKE + id DESC の先頭採用）の参照結果。"""
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT conversation_id, content FROM agy_docs WHERE content LIKE ? ESCAPE '\\' ORDER BY id DESC",
            (si._like_pattern(term),),
        ).fetchall()
    finally:
        conn.close()
    out = {}
    for cid, content in rows:
        key = f"agy:{cid}"
        if key not in out:
            out[key] = content
    return out


def test_two_char_search_matches_like_reference(tmp_path):
    index, db = _seed_index(str(tmp_path))
    for term in ["設定", "th", "設定完", "テスト", "日"]:
        got = index.search_term(term, auto_sync=False)
        assert got == _reference_like(db, term), term
    # 2文字 CJK が索引で引けている（セッションごとに最大 id の本文が勝つ）
    got = index.search_term("設定", auto_sync=False)
    assert set(got) == {"agy:c1", "agy:c2", "agy:c3"}
    assert got["agy:c1"] == "Settings 設定完了"


def test_two_char_search_uses_fts_match_not_like(tmp_path):
    index, db = _seed_index(str(tmp_path))
    conn = si._search_read_connection(db)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        got = index.search_term("設定", auto_sync=False)
    finally:
        conn.set_trace_callback(None)
    assert got, "boundary: padding FTS で一致するはず"
    joined = "\n".join(statements)
    assert "agy_docs_fts MATCH" in joined
    assert "' LIKE '" not in joined.upper() and " LIKE ?" not in joined, joined
    # 2文字語はセパレータ入りの3文字トークンとして問い合わせる
    assert si._agy_pad_term("設定") in joined


def test_one_char_search_falls_back_to_like(tmp_path):
    index, db = _seed_index(str(tmp_path))
    got = index.search_term("の", auto_sync=False)
    assert got == _reference_like(db, "の")
    assert got == {"agy:c2": "日本語の設定 test"}


def test_old_schema_is_migrated_to_padded_fts(tmp_path):
    db = os.path.join(tmp_path, "legacy.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE indexed_files (
            conversation_id TEXT PRIMARY KEY,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL
        );
        CREATE TABLE agy_docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE agy_docs_fts USING fts5(content, tokenize='trigram');
        """
    )
    conn.execute("INSERT INTO agy_docs (conversation_id, role, content) VALUES ('old1','user','設定メニューを開く')")
    conn.execute(
        "INSERT INTO agy_docs_fts (rowid, content) SELECT id, content FROM agy_docs"
    )
    conn.commit()
    conn.close()

    index = si.AgySearchIndex(db)
    # 2文字語が移行後は引ける
    got = index.search_term("設定", auto_sync=False)
    assert got == {"agy:old1": "設定メニューを開く"}
    conn = sqlite3.connect(db)
    try:
        meta = dict(conn.execute("SELECT key, value FROM search_meta").fetchall())
        assert meta.get("agy_fts_padding") == "1"
        # 生の FTS にはパディング済み本文が入っている
        raw = conn.execute("SELECT content FROM agy_docs_fts").fetchall()
        assert raw and all(si._AGY_PAD_SEP in row[0] for row in raw)
    finally:
        conn.close()
