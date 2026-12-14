"""cycle 97 / B144: 検索ホットパスの「接続再利用 + mmap」と「agy 同期の並行化」の契約。

実DBコピー（hermes 1.07GB / opencode 299MB / agy index 73MB / 654 conv）in-process 実測
（2026-12-15）:
  hermes LIKE `the`/`th` 25.9→16.0 / 56.2→30.4ms、hermes FTS `git` 16.6→11.1ms
  opencode 21.7→16.0ms、agy 17.7→13.8ms、agy sync(実brain) 7.3→3.0ms
  E2E `/api/v1/threads?limit=150&q=` p50: the 89.4→46.7ms / th 143.7→67.6ms /
  設定 131.6→65.1ms（レスポンスは 6 経路すべて sha256 一致）

このファイルで固定する不変条件:
  1. 検索用読み取り専用接続はスレッド内で使い回す（検索のたびに connect しない）
  2. DB ファイルが入れ替わった（dev/ino が変化）ら新しいファイルを読み直す
  3. agy の sync は差分が無ければ書き込みトランザクションを張らず、listdir を使わない
  4. agy の sync は本文検索の並行ワーカー内で走り、複数タームでも1回だけ
"""

import json
import os
import sqlite3
import threading

from agent_inbox_bridge import search_index as si
from agent_inbox_bridge.models import ThreadSummary

from test_bridge import client  # noqa: F401  (conftest の隔離DBを有効にする)


class _CountingSqlite:
    """`si.sqlite3` を差し替えて connect 回数と実行 SQL を記録する（接続は本物）。"""

    def __init__(self):
        self.connects = 0
        self.statements = []

    def connect(self, *args, **kwargs):
        self.connects += 1
        conn = sqlite3.connect(*args, **kwargs)
        conn.set_trace_callback(self.statements.append)
        return conn


def _make_hermes_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, content TEXT, "
        "active INTEGER, role TEXT)"
    )
    conn.execute("CREATE TABLE messages_fts_trigram (rowid INTEGER, content TEXT)")
    for i, (sid, content) in enumerate(rows, start=1):
        conn.execute("INSERT INTO messages VALUES (?, ?, ?, 1, 'user')", (i, sid, content))
    conn.commit()
    conn.close()


def test_read_connection_is_reused_per_thread(tmp_path, monkeypatch):
    db_path = str(tmp_path / "h.db")
    _make_hermes_db(db_path, [("s1", "hello world")])
    rec = _CountingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    c1 = si._search_read_connection(db_path)
    c2 = si._search_read_connection(db_path)
    assert c1 is c2
    assert rec.connects == 1

    # 別スレッドは自前の接続を持つ（読取専用 mode=ro の接続はスレッド共有しない）
    other = {}

    def worker():
        other["conn"] = si._search_read_connection(db_path)
        other["same"] = other["conn"] is c1

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert other["same"] is False
    assert rec.connects == 2


def test_repeated_hermes_search_opens_only_one_connection(tmp_path, monkeypatch):
    db_path = str(tmp_path / "hermes.db")
    _make_hermes_db(db_path, [("s1", "alpha beta"), ("s2", "gamma delta")])
    rec = _CountingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    for _ in range(5):
        assert "hermes:s1" in si.search_hermes_term("alpha", db_path)
        assert "hermes:s1" in si.search_hermes_term("alpha", db_path)

    # 検索を 10 回呼んでも追加の connect はしない（B147 の DB 変化トークン用に
    # ファイルごと1本 + 検索用1本の計2本。旧実装は毎回 connect して close していた）
    assert rec.connects == 2
    # mmap は接続生成時に 1 回だけ設定する
    assert sum(1 for s in rec.statements if "mmap_size" in s) == 1


def test_connection_rebuilt_when_db_file_is_replaced(tmp_path, monkeypatch):
    db_a = str(tmp_path / "a.db")
    _make_hermes_db(db_a, [("old", "needle one")])
    rec = _CountingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)

    assert "hermes:old" in si.search_hermes_term("needle", db_a)

    # スナップショット差し替え（backup の追いかけ）を模す: 別 inode の新ファイルに os.replace
    db_b = str(tmp_path / "b.db")
    _make_hermes_db(db_b, [("new", "needle two")])
    os.replace(db_b, db_a)

    result = si.search_hermes_term("needle", db_a)
    assert "hermes:new" in result
    assert "hermes:old" not in result  # 古い inode を読み続けない
    # 差し替え前後で 検索接続 + 変化トークン接続 の計4本（inode 変化で両方張り直す）
    assert rec.connects == 4


def _make_brain(brain_dir, conv_id, text):
    logs = os.path.join(brain_dir, conv_id, ".system_generated", "logs")
    os.makedirs(logs, exist_ok=True)
    with open(os.path.join(logs, "transcript.jsonl"), "w") as f:
        f.write(json.dumps({"type": "USER_INPUT", "content": text}) + "\n")


class _NoListdirOs:
    """`si.os` を差し替え、listdir を呼んだら落ちるようにして scandir 1 パスを固定する。"""

    def __getattr__(self, name):
        if name == "listdir":
            raise AssertionError("sync は os.listdir を使わない（scandir 1 パス）")
        return getattr(os, name)


def test_agy_sync_without_changes_does_no_writes(tmp_path, monkeypatch):
    brain_dir = str(tmp_path / "brain")
    _make_brain(brain_dir, "conv1", "hello needle")
    idx = si.AgySearchIndex(str(tmp_path / "idx.db"))
    idx.sync(brain_dir)

    rec = _CountingSqlite()
    monkeypatch.setattr(si, "sqlite3", rec)
    monkeypatch.setattr(si, "os", _NoListdirOs())

    delta = idx.sync(brain_dir)
    assert delta == {"indexed": 0, "skipped": 1, "removed": 0}
    writes = [
        s for s in rec.statements
        if s.lstrip().upper().startswith(("BEGIN", "COMMIT", "INSERT", "DELETE", "UPDATE"))
    ]
    assert writes == []  # 変更なしの sync は読み取りだけ

    # 差分の検出（内容が変わった conv は再インデックス）
    _make_brain(brain_dir, "conv1", "hello needle changed")
    _make_brain(brain_dir, "conv2", "second needle")
    delta = idx.sync(brain_dir)
    assert delta == {"indexed": 2, "skipped": 0, "removed": 0}
    assert any("COMMIT" in s.upper() for s in rec.statements)

    # 会話ディレクトリが消えたらインデックスからも消える
    import shutil

    shutil.rmtree(os.path.join(brain_dir, "conv2"))
    delta = idx.sync(brain_dir)
    assert delta["removed"] == 1
    assert "agy:conv2" not in idx.search_term("needle", brain_dir, False)


def test_agy_sync_runs_once_inside_parallel_body_search(monkeypatch):
    events = []

    class _FakeAgy:
        def sync(self, brain_dir=None):
            events.append(("sync", threading.get_ident()))
            return {"indexed": 0, "skipped": 0, "removed": 0}

        def search_term(self, term, brain_dir=None, auto_sync=True):
            events.append(("search", term, auto_sync, threading.get_ident()))
            return {"agy:1": "body hit"}

    def hermes(term):
        events.append(("hermes", term))
        return {}

    def opencode(term):
        events.append(("opencode", term))
        return {}

    monkeypatch.setattr(si, "search_hermes_term", hermes)
    monkeypatch.setattr(si, "search_opencode_term", opencode)

    def _thread(tid, agent, i):
        return ThreadSummary(
            id=tid, agent=agent, external_id=tid, title="x", snippet="", status="idle",
            workspace="", updated_at="2026-12-15T00:00:00Z", unread=False, starred=False,
            archived=False, labels=[], message_count=1, pinned=False,
        )

    threads = [_thread("hermes:1", "hermes", 0), _thread("agy:1", "agy", 1)]
    matched = si.search_thread_matches(
        threads, "needle world", {"hermes", "opencode", "agy"}, agy_index=_FakeAgy()
    )

    syncs = [e for e in events if e[0] == "sync"]
    searches = [e for e in events if e[0] == "search"]
    # 2 タームでも sync は1回だけ（旧実装と同じ回数）、しかも検索と同じワーカーで
    # sync → search の順（sync は検索前に必ず終わっている）。auto_sync=False で二重 sync を防ぐ。
    assert len(syncs) == 1
    assert len(searches) == 2
    assert all(s[2] is False for s in searches)
    agy_term = "needle" if "needle" in [s[1] for s in searches] else "world"
    assert syncs[0][1] == next(s[3] for s in searches if s[1] == agy_term)
    # 元の検索挙動も不変: 両タームに一致する agy:1 が残る
    assert set(matched.matched_ids) == {"agy:1"}
