"""cycle 87 / B135: StateStore() のスキーマ初期化を DB ファイルごとに1回だけにする。

背景（実DBコピー・2026-12-15 実測）:
  アプリが叩く一覧 `/threads?limit=150` は 1リクエストで StateStore() を2回
  （ハンドラ本体＋`_pending_bindings_exist()`）、HTTP には認証の `validate_jwt` も
  入るので3回作る。StateStore.__init__ は毎回 CREATE TABLE IF NOT EXISTS ×7 と
  PRAGMA table_info ×2、jwt_secret 参照を走らせており、1回 0.30ms → 一覧で約0.6ms、
  detail/context では約0.9ms の固定費になっていた。
  テーブル作成は冪等なので、同一 DB ファイル（dev, ino）で2回目以降は省く。

固定する不変条件:
  1. 2回目以降の StateStore() はスキーマ初期化をやり直さない（DDL の execute 回数）
  2. 2回目以降は sqlite 接続すら開かない（設定読み出し等の各メソッドは従来どおり接続する）
  3. 初回は従来どおり全テーブル・列が揃う（レガシーDBからの自動マイグレーション含む）
  4. DB パスが違えば別々に初期化される（キャッシュが混ざらない）
  5. pytest の本番DBガードは初期化キャッシュと無関係に効く
"""

import os
import sqlite3
import threading

import pytest

from agent_inbox_bridge import state_store as SS
from agent_inbox_bridge.models import ThreadStatePatch
from agent_inbox_bridge.state_store import (
    ProductionStateDbInTestsError,
    StateStore,
)


def test_second_store_does_not_reinitialize_schema(tmp_path, monkeypatch):
    """同じ DB ファイルの2回目以降は _initialize_schema を呼ばない。"""
    calls = {"n": 0}
    real = StateStore._initialize_schema

    def spy(self):
        calls["n"] += 1
        return real(self)

    monkeypatch.setattr(StateStore, "_initialize_schema", spy)

    db = str(tmp_path / "state.db")
    for _ in range(5):
        StateStore(db)
    assert calls["n"] == 1, "StateStore() を開くたびにスキーマ初期化が走っている"


def test_second_store_does_not_even_connect(tmp_path, monkeypatch):
    """初期化済みなら StateStore() は sqlite 接続を開かない（実測の固定費を消す）。"""
    db = str(tmp_path / "state.db")
    StateStore(db)  # 初回だけスキーマを作る

    connects = {"n": 0}
    real_connect = SS.sqlite3.connect

    def spy_connect(*args, **kwargs):
        connects["n"] += 1
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(SS.sqlite3, "connect", spy_connect)
    for _ in range(10):
        StateStore(db)
    assert connects["n"] == 0, "初期化済みの DB なのに StateStore() が接続を開いている"


def test_first_store_creates_full_schema_and_legacy_migration(tmp_path, monkeypatch):
    """初回は従来どおり全テーブル・列を作り、古いDBもマイグレーションする。"""
    db = str(tmp_path / "legacy.db")
    con = sqlite3.connect(db)
    # B55 以前の想定: config だけがあり、thread_states に新列が無い旧スキーマ
    con.execute("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute(
        "CREATE TABLE thread_states (thread_id TEXT PRIMARY KEY, unread INTEGER, "
        "starred INTEGER, archived INTEGER, labels_json TEXT, updated_at REAL)"
    )
    con.commit()
    con.close()

    store = StateStore(db)
    # 2回目以降も普通に使える（キュー・状態・device の書き込み）
    store.update_thread_state("hermes:h1", ThreadStatePatch(unread=False))
    assert StateStore(db).get_thread_state("hermes:h1")["unread"] is False

    with sqlite3.connect(db) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        ts_cols = {r[1] for r in conn.execute("PRAGMA table_info(thread_states)")}
        active_cols = {r[1] for r in conn.execute("PRAGMA table_info(active_runs)")}
        secret = conn.execute(
            "SELECT value FROM config WHERE key='jwt_secret'"
        ).fetchone()
    assert {"config", "pair_tokens", "paired_devices", "thread_states", "run_queue",
            "active_runs", "finished_runs", "finished_run_history"} <= tables
    assert {"pinned", "custom_title", "note", "snooze_until", "exec_policy"} <= ts_cols
    assert {"start_ticks", "query_file", "agent", "log_path", "cwd"} <= active_cols
    assert secret and secret[0]


def test_different_db_paths_initialize_independently(tmp_path, monkeypatch):
    """キャッシュキーは DB ファイル単位（別パスは別々に初期化する）。"""
    calls = []
    real = StateStore._initialize_schema

    def spy(self):
        calls.append(self.db_path)
        return real(self)

    monkeypatch.setattr(StateStore, "_initialize_schema", spy)
    a = str(tmp_path / "a.db")
    b = str(tmp_path / "b.db")
    StateStore(a)
    StateStore(b)
    StateStore(a)
    StateStore(b)
    assert sorted(calls) == sorted([a, b])


def test_initialization_is_done_once_under_concurrent_first_use(tmp_path, monkeypatch):
    """初回を複数スレッドで同時に開いても初期化は1回（ロック内で判定し直す）。"""
    calls = {"n": 0}
    real = StateStore._initialize_schema
    lock = threading.Lock()

    def spy(self):
        with lock:
            calls["n"] += 1
        return real(self)

    monkeypatch.setattr(StateStore, "_initialize_schema", spy)
    db = str(tmp_path / "race.db")

    workers = [threading.Thread(target=lambda: StateStore(db)) for _ in range(8)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    assert calls["n"] == 1


def test_production_db_guard_still_raises_under_pytest():
    """初期化キャッシュとは独立に、pytest 下で本番DBを開こうとすると例外。"""
    with pytest.raises(ProductionStateDbInTestsError):
        StateStore(str(SS.repo_state_db_path()))
