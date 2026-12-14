"""cycle 102 / B149: agy 検索結果のキャッシュ（検索DB変化トークン付き）の契約。

B147 で hermes / opencode の本文ヒット結果は DB 変化トークン付きで再利用するように
なったが、agy だけは毎回 FTS 検索を実行していた（実DBコピー実測 p50: agy sync 3.0ms +
agy search 3.2ms が `?q=th` の 10.0ms 検索のうち 6.2ms）。sync は brain_dir の変化を
検知するために毎回走らせる必要があるが、検索DBが変化していなければ FTS 検索の
結果は同値なので再利用できる。

このファイルで固定する不変条件:
  1. 検索DBが変わっていなければ 2回目以降は読み取り接続に触れずキャッシュを返す
     （auto_sync=False の経路＝サーバのホットパスも同様）
  2. 戻り値 dict を書き換えてもキャッシュを汚さない
  3. brain_dir の transcript 変化は sync が DB に書き込み、キャッシュを即座に無効化する
  4. 外部接続による検索DBの変更も data_version 変化で無効化される
  5. 空検索語は空結果（キャッシュ経路でも例外にしない）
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


def _write_transcript(brain_dir: str, cid: str, docs, mode="w"):
    logs_dir = os.path.join(brain_dir, cid, ".system_generated", "logs")
    os.makedirs(logs_dir, exist_ok=True)
    path = os.path.join(logs_dir, "transcript.jsonl")
    with open(path, mode, encoding="utf-8") as f:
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


def _seed(tmp_path):
    brain = str(tmp_path / "brain")
    db = str(tmp_path / "search.db")
    _write_transcript(brain, "c1", [("user", "alpha needle one")])
    _write_transcript(brain, "c2", [("assistant", "alpha just alpha")])
    index = si.AgySearchIndex(db)
    return index, brain, db


def test_second_call_hits_cache_without_touching_db(tmp_path, monkeypatch):
    index, brain, db = _seed(tmp_path)

    first = index.search_term("needle", brain)
    assert set(first) == {"agy:c1"}
    # 呼び出し側の書き換えがキャッシュを汚さない
    first["agy:c1"] = "mutated"
    first["extra"] = "x"

    # ホットパス（sync 済み・auto_sync=False）のキャッシュヒットで DB 読み取りに触れない
    def _bomb(_path):
        raise AssertionError("cache hit should not open search connection")

    monkeypatch.setattr(si, "_search_read_connection", _bomb)
    second = index.search_term("needle", None, False)
    assert second == {"agy:c1": "alpha needle one"}
    # auto_sync=True でも sync が no-op なら検索はキャッシュから返る
    assert index.search_term("needle", brain) == {"agy:c1": "alpha needle one"}


def test_transcript_change_invalidates_cache(tmp_path):
    index, brain, db = _seed(tmp_path)
    assert set(index.search_term("needle", brain)) == {"agy:c1"}

    # 新規会話が増える → sync が検索DBを更新 → トークン変化で新結果を返す
    _write_transcript(brain, "c3", [("user", "another needle here")])
    assert set(index.search_term("needle", brain)) == {"agy:c1", "agy:c3"}

    # 既存 transcript への追記も検知する
    _write_transcript(brain, "c2", [("user", "needle arrived")], mode="a")
    assert set(index.search_term("needle", brain)) == {"agy:c1", "agy:c3", "agy:c2"}


def test_external_db_change_invalidates_cache(tmp_path):
    index, brain, db = _seed(tmp_path)
    assert set(index.search_term("gamma", brain)) == set()

    # 別接続が検索DBへ直接書き込む → data_version が進みキャッシュが外れる
    conn = sqlite3.connect(db)
    cur = conn.execute(
        "INSERT INTO agy_docs (conversation_id, role, content) VALUES ('c9', 'user', 'gamma text')"
    )
    doc_id = cur.lastrowid
    conn.execute(
        "INSERT INTO agy_docs_fts (rowid, content) VALUES (?, ?)",
        (doc_id, si._agy_pad_content("gamma text")),
    )
    conn.commit()
    conn.close()
    assert set(index.search_term("gamma", brain)) == {"agy:c9"}


def test_empty_term_returns_empty(tmp_path):
    index, brain, db = _seed(tmp_path)
    assert index.search_term("", brain) == {}
    assert index.search_term("", None, False) == {}
