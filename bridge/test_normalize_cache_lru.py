"""cycle 103 / B150: normalize_text のメモ化を LRU にしたことの契約。

実DBコピー実測（hermes 1.07GB / opencode 299MB・in-process・DB変化でヒットキャッシュを
失った状態の `?q=` 相当 = hermes+opencode 並行検索、p50）:
  - normalized キャッシュ予算(8M chars)が埋まった後: the 101.2ms / git 81.6ms
  - 同じ条件・修正後（LRU で直近検索の本文を保持）: the 33.7ms / git 17.8ms
  - 修正前は予算が埋まった瞬間に「以後一切キャッシュしない・古いエントリも追い出さない」
    ため、長時間動いている bridge では予算の 8M chars を消費した後、検索のたびに
    本文1.7MB の NFKC をやり直していた（~90ms/クエリ）。

このファイルで固定する不変条件:
  1. 予算が埋まったら最も使われていないエントリから追い出す（ヒットしたものは残る）
  2. 予算充填後でも新しい入力はキャッシュされ、同じ入力の2回目は NFKC を回さない
  3. 予算自体を超える巨大入力はキャッシュしない（結果は同じ）
  4. 並行呼び出しで文字数会計が壊れない（ロック内で移動・追い出し）
  5. キャッシュの追い出しで検索結果が変わらない（FTS 検証の同値）
"""

import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_inbox_bridge import search_index as si


@pytest.fixture(autouse=True)
def _clear_caches():
    si.clear_normalize_cache()
    si.clear_search_hit_cache()
    yield
    si.clear_normalize_cache()
    si.clear_search_hit_cache()


def test_lru_evicts_least_recently_used_when_char_budget_is_full(monkeypatch):
    """予算がいっぱいの時は最近使っていないものから追い出す（ヒットで順位更新）。"""
    monkeypatch.setattr(si, "_NORM_CACHE_MAX_CHARS", 12)
    a, b, c = "aaaaaa", "bbbbbb", "cccccc"
    assert si.normalize_text(a) == a
    assert si.normalize_text(b) == b
    assert si._NORM_CACHE_CHARS == 12
    # a を使って新しい位置へ（b が最も古くなる）
    assert si.normalize_text(a) == a
    assert si.normalize_text(c) == c
    assert c in si._NORM_CACHE
    assert a in si._NORM_CACHE
    assert b not in si._NORM_CACHE
    assert si._NORM_CACHE_CHARS == 12
    # 追い出されても結果は同じ（再計算されるだけ）
    assert si.normalize_text(b) == b


def test_lru_evicts_by_entry_count(monkeypatch):
    """文字数に余裕があってもエントリ数上限で追い出す。"""
    monkeypatch.setattr(si, "_NORM_CACHE_MAX_ENTRIES", 2)
    assert si.normalize_text("one") == "one"
    assert si.normalize_text("two") == "two"
    assert si.normalize_text("one") == "one"  # one を MRU に
    assert si.normalize_text("three") == "three"
    assert "two" not in si._NORM_CACHE
    assert "one" in si._NORM_CACHE and "three" in si._NORM_CACHE


def test_new_input_is_cached_after_budget_fill(monkeypatch):
    """予算が埋まっていても新しい入力はキャッシュされる（旧実装は二度とキャッシュしない）。"""
    monkeypatch.setattr(si, "_NORM_CACHE_MAX_CHARS", 20)
    for i in range(4):
        si.normalize_text(f"old-{i}-xxxxxxxxxx")  # 予算を埋める（各16文字）
    assert si._NORM_CACHE_CHARS <= 20

    calls = []
    real = unicodedata.normalize

    def spy(form, text):
        calls.append(text)
        return real(form, text)

    monkeypatch.setattr(si.unicodedata, "normalize", spy)
    target = "Ｈｅｌｌｏ　検索対象"
    assert si.normalize_text(target) == "hello 検索対象"
    assert si.normalize_text(target) == "hello 検索対象"
    assert calls == [target]  # 2回目はキャッシュヒット（旧実装はここでも NFKC を回した）


def test_oversize_input_is_not_cached(monkeypatch):
    """1エントリだけで予算を超える入力はキャッシュせず結果だけ返す。"""
    monkeypatch.setattr(si, "_NORM_CACHE_MAX_CHARS", 10)
    big = "ｘ" * 100
    assert si.normalize_text(big) == "x" * 100
    assert big not in si._NORM_CACHE
    assert si._NORM_CACHE_CHARS == 0


def test_concurrent_normalize_keeps_char_accounting_consistent():
    """複数スレッドから呼んでも例外なし・会計が一致（lock の退行ガード）。"""
    monkeypatch = pytest.MonkeyPatch()
    original_max = si._NORM_CACHE_MAX_CHARS
    si._NORM_CACHE_MAX_CHARS = 500
    try:
        inputs = [f"入力-{t}-{i}-" + "あ" * 20 for t in range(8) for i in range(60)]

        def work(t):
            for i in range(60):
                text = inputs[t * 60 + i]
                assert si.normalize_text(text) == text.lower()

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work, range(8)))
        assert si._NORM_CACHE_CHARS == sum(len(k) for k in si._NORM_CACHE)
        assert si._NORM_CACHE_CHARS <= 500
    finally:
        si._NORM_CACHE_MAX_CHARS = original_max
        monkeypatch.undo()


def _make_hermes_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, "
        "active INTEGER, role TEXT)"
    )
    conn.execute(
        "CREATE VIRTUAL TABLE messages_fts_trigram USING fts5(content, tokenize='trigram')"
    )
    rows = [
        (1, "s1", "alpha Needle 最初の一致", 1, "user"),
        (2, "s1", "NEEDLE 同じセッションの新しい一致", 1, "assistant"),
        (3, "s2", "no match here", 1, "user"),
        (4, "s3", "日本語の本文に needle がある", 1, "user"),
        (5, "s4", "inactive needle", 0, "user"),
    ]
    for row in rows:
        conn.execute("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", row)
        conn.execute(
            "INSERT INTO messages_fts_trigram (rowid, content) VALUES (?, ?)",
            (row[0], row[2]),
        )
    conn.commit()
    conn.close()


def _reference_hermes_search(term, db_path):
    """素の unicodedata.normalize("NFKC") で検証する参照実装（同じ SQL・同じ順）。"""
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT m.session_id, m.content FROM messages_fts_trigram f "
            "JOIN messages m ON m.id = f.rowid "
            "WHERE messages_fts_trigram MATCH ? AND m.active = 1 "
            "AND m.role IN ('user', 'assistant', 'gemini') ORDER BY m.id DESC",
            (f'"{term}"',),
        ).fetchall()
    finally:
        conn.close()
    results = {}
    for sid, content in rows:
        key = f"hermes:{sid}"
        if key in results:
            continue
        if unicodedata.normalize("NFKC", content).lower().find(term) != -1:
            results[key] = content
    return results


def test_search_results_unchanged_under_cache_pressure(tmp_path, monkeypatch):
    """LRU で追い出しながら検索しても、参照実装と完全に同じ結果（同値）。"""
    db = str(tmp_path / "hermes.db")
    _make_hermes_db(db)
    expected = _reference_hermes_search("needle", db)
    assert "hermes:s1" in expected and "hermes:s3" in expected
    assert "hermes:s2" not in expected and "hermes:s4" not in expected

    monkeypatch.setattr(si, "_NORM_CACHE_MAX_CHARS", 40)  # 毎回追い出しが起きる予算
    for _ in range(3):
        si.clear_search_hit_cache()
        assert si.search_hermes_term("needle", db) == expected
