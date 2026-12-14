"""cycle 100 / B147: 検索本文ヒットの結果キャッシュ（DB 変化トークン付き）の契約。

実DBコピー実測(p50): hermes 2文字 LIKE th 30.8ms / 設定 39.6ms（messages 全表走査）、
hermes trigram the 16.8ms、opencode th 15.6ms。アプリは同じ q で 20秒毎に一覧を
取り直す。結果キャッシュは DB が変わっていないことを
(dev, ino, size, mtime_ns, PRAGMA data_version) で確認できた時だけ返す。

このファイルで固定する不変条件:
  1. DB が変わっていなければ 2回目以降は読み取り接続に触れずキャッシュを返す
     （キャッシュが壊れて毎回検索する状態に戻ったら落ちる）
  2. 他接続のコミット（追加・active=0 更新）は data_version 変化で即座に無効化される
  3. DB ファイル差し替え（inode 変化）でも新しい内容を返す
  4. opencode も同じ契約
  5. DB が存在しない時の空結果はキャッシュに固定されない
"""

import json
import os
import sqlite3

import pytest

from agent_inbox_bridge import search_index as si


@pytest.fixture(autouse=True)
def _clear_hit_cache():
    si.clear_search_hit_cache()
    yield
    si.clear_search_hit_cache()


def _make_hermes_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, "
        "active INTEGER, role TEXT)"
    )
    conn.execute("CREATE TABLE messages_fts_trigram (rowid INTEGER, content TEXT)")
    for i, (sid, content, active) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?, 'user')", (i, sid, content, active)
        )
    conn.commit()
    conn.close()


def _make_opencode_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE part (session_id TEXT, data TEXT, time_created INTEGER)"
    )
    for i, (sid, text) in enumerate(rows, start=1):
        conn.execute(
            "INSERT INTO part VALUES (?, ?, ?)",
            (sid, json.dumps({"type": "text", "text": text}), i),
        )
    conn.commit()
    conn.close()


def test_second_call_hits_cache_without_touching_db(tmp_path, monkeypatch):
    db_path = str(tmp_path / "hermes.db")
    _make_hermes_db(db_path, [("s1", "alpha beta", 1)])

    first = si.search_hermes_term("alpha", db_path)
    assert set(first) == {"hermes:s1"}
    # 呼び出し側が戻り値の dict を書き換えてもキャッシュを汚さない
    first["hermes:s1"] = "mutated"
    first["extra"] = "x"

    # キャッシュヒット時は DB 読み取り接続に一切触れない（壊れたら落ちる）
    def _bomb(_path):
        raise AssertionError("cache hit should not open search connection")

    monkeypatch.setattr(si, "_search_read_connection", _bomb)
    second = si.search_hermes_term("alpha", db_path)
    assert second == {"hermes:s1": "alpha beta"}


def test_external_commit_invalidates_cache(tmp_path):
    db_path = str(tmp_path / "hermes.db")
    _make_hermes_db(db_path, [("s1", "alpha one", 1), ("s2", "alpha two", 1)])

    assert set(si.search_hermes_term("alpha", db_path)) == {"hermes:s1", "hermes:s2"}

    # 別接続のコミット（追加）→ data_version が進みキャッシュが外れる
    w = sqlite3.connect(db_path)
    w.execute(
        "INSERT INTO messages VALUES (10, 's3', 'alpha three', 1, 'user')"
    )
    w.commit()
    assert "hermes:s3" in si.search_hermes_term("alpha", db_path)

    # active=0 への更新も反映（古いキャッシュを返さない）
    w.execute("UPDATE messages SET active = 0 WHERE session_id = 's1'")
    w.commit()
    w.close()
    result = si.search_hermes_term("alpha", db_path)
    assert "hermes:s1" not in result
    assert set(result) == {"hermes:s2", "hermes:s3"}


def test_file_replacement_invalidates_cache(tmp_path):
    db_a = str(tmp_path / "a.db")
    _make_hermes_db(db_a, [("old", "needle one", 1)])
    assert set(si.search_hermes_term("needle", db_a)) == {"hermes:old"}

    db_b = str(tmp_path / "b.db")
    _make_hermes_db(db_b, [("new", "needle two", 1)])
    os.replace(db_b, db_a)

    assert set(si.search_hermes_term("needle", db_a)) == {"hermes:new"}


def test_opencode_term_cached_and_invalidated(tmp_path, monkeypatch):
    db_path = str(tmp_path / "opencode.db")
    _make_opencode_db(db_path, [("ses1", "alpha beta")])

    first = si.search_opencode_term("alpha", db_path)
    assert set(first) == {"opencode:ses1"}

    def _bomb(_path):
        raise AssertionError("cache hit should not open search connection")

    monkeypatch.setattr(si, "_search_read_connection", _bomb)
    assert si.search_opencode_term("alpha", db_path) == first

    monkeypatch.undo()
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO part VALUES (?, ?, ?)",
        ("ses2", json.dumps({"type": "text", "text": "alpha gamma"}), 2),
    )
    conn.commit()
    conn.close()
    assert set(si.search_opencode_term("alpha", db_path)) == {
        "opencode:ses1",
        "opencode:ses2",
    }


def test_missing_db_result_is_not_cached(tmp_path):
    db_path = str(tmp_path / "later.db")
    assert si.search_hermes_term("alpha", db_path) == {}
    # 後から出来た DB はそのまま読める（存在しない時の {} を固定しない）
    _make_hermes_db(db_path, [("s1", "alpha now", 1)])
    assert set(si.search_hermes_term("alpha", db_path)) == {"hermes:s1"}


def test_cache_hit_from_another_thread(tmp_path, monkeypatch):
    """変化トークン用の接続は複数スレッドで使える（check_same_thread=False）。

    実サーバでは検索がスレッドプールから呼ばれるため、ここが
    check_same_thread=True だと毎回 ProgrammingError→キャッシュ無効に戻る。
    """
    from concurrent.futures import ThreadPoolExecutor

    db_path = str(tmp_path / "hermes.db")
    _make_hermes_db(db_path, [("s1", "alpha beta", 1)])
    assert set(si.search_hermes_term("alpha", db_path)) == {"hermes:s1"}

    def _bomb(_path):
        raise AssertionError("cache hit should not open search connection")

    monkeypatch.setattr(si, "_search_read_connection", _bomb)
    results = list(ThreadPoolExecutor(max_workers=4).map(
        lambda _: si.search_hermes_term("alpha", db_path), range(8)
    ))
    assert all(set(r) == {"hermes:s1"} for r in results)

