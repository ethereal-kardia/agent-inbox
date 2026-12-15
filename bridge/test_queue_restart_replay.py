"""B195 (N2): キュー項目の永続行削除が失敗しても、bridge 再起動で同じ指示を二重実行しない。

修正前の実測（tmp DB・delete_run_queue_item を失敗させた隔離 probe）:
  pump pid=4321 / dispatched=['first'] / db rows=2 ['first','second']
  → 再起動相当（RunQueue.reset→attach）で restored=['first','second']
  → 実行済みの "first" がキュー先頭に復活し、recover_stale/pump でもう一度走る。

固定する不変条件:
  1. dispatch の前に run_queue.dispatched=1 の目印が永続化される（spawn 時点で確認できる）
  2. 行削除に失敗して行が残っても、再起動の attach はその行を復元しない
  3. 目印自体が書けない時は dispatch せず、項目をキュー先頭に戻す（fail closed）
  4. dispatched 列の無い旧 run_queue は自動マイグレーションされ、既存行は未実行として残る
"""

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:replay"


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(tid: str = THREAD_ID) -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-12T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _patch_dispatch(monkeypatch, pid: int = 4321):
    dispatched: list[str] = []
    monkeypatch.setattr(
        ReplyDispatcher,
        "dispatch",
        classmethod(lambda cls, t, m: dispatched.append(m) or pid),
    )
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    return dispatched


def _delete_boom(self, item_id):
    raise sqlite3.OperationalError("attempt to write a readonly database")


def _claim_boom(self, item_id):
    raise sqlite3.OperationalError("attempt to write a readonly database")


def test_pump_delete_failure_does_not_replay_on_restart(tmp_path, monkeypatch):
    """削除失敗で行が残っても、再起動後は未実行の項目だけが復元される。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    dispatched = _patch_dispatch(monkeypatch)
    thread = _thread()

    RunQueue.enqueue(thread, "first")
    RunQueue.enqueue(thread, "second")
    monkeypatch.setattr(StateStore, "delete_run_queue_item", _delete_boom)

    assert RunQueue.pump(thread) == 4321
    assert dispatched == ["first"]
    # 削除は失敗しているので DB には2行残る（先頭は dispatched=1 の目印付き）
    rows = store.list_run_queue_items(include_dispatched=True)
    assert [(r["message"], r["id"]) for r in rows][0][0] == "first"
    assert store.count_run_queue_items() == 2

    # bridge 再起動を再現
    RunQueue.reset()
    RunQueue.attach(StateStore(db))
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["second"]
    assert store.count_run_queue_items() == 1  # 目印付きの行は掃除される

    dispatched.clear()
    assert RunQueue.pump(thread) == 4321
    assert dispatched == ["second"]  # 実行済みの "first" は二度と走らない


def test_claim_marker_is_persisted_before_delete(tmp_path, monkeypatch):
    """永続行を消す時点で、その項目の行に dispatched=1 が既に付いている。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "only")
    dispatched = _patch_dispatch(monkeypatch)
    seen: list[list[tuple[str, int]]] = []
    real_delete = StateStore.delete_run_queue_item

    def _spy_delete(self, item_id):
        rows = StateStore.list_run_queue_items(self, include_dispatched=True)
        seen.append([(r["message"], int(r["dispatched"])) for r in rows])
        return real_delete(self, item_id)

    monkeypatch.setattr(StateStore, "delete_run_queue_item", _spy_delete)
    assert RunQueue.pump(_thread()) == 4321
    assert dispatched == ["only"]
    assert seen == [[("only", 1)]]
    assert store.count_run_queue_items() == 0


def test_claim_failure_skips_dispatch_and_keeps_item_queued(tmp_path, monkeypatch):
    """目印が書けない時は dispatch せず、項目をキューの元の位置に戻す（fail closed）。"""
    db = str(tmp_path / "state.db")
    store = StateStore(db)
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "first")
    RunQueue.enqueue(_thread(), "second")
    dispatched = _patch_dispatch(monkeypatch)
    monkeypatch.setattr(StateStore, "mark_run_queue_item_dispatched", _claim_boom)

    with pytest.raises(sqlite3.OperationalError):
        RunQueue.pump(_thread())
    assert dispatched == []
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["first", "second"]
    assert store.count_run_queue_items() == 2
    assert [r["message"] for r in store.list_run_queue_items()] == ["first", "second"]

    # 再起動相当でも順序そのままで残る
    RunQueue.reset()
    RunQueue.attach(StateStore(db))
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["first", "second"]


def test_legacy_run_queue_migrates_dispatched_column(tmp_path):
    """dispatched 列の無い旧テーブルは自動マイグレーションされ、既存行は未実行のまま。"""
    db = str(tmp_path / "legacy.db")
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE run_queue (id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, "
        "message TEXT NOT NULL, created_at REAL NOT NULL, thread_json TEXT NOT NULL)"
    )
    con.execute(
        "INSERT INTO run_queue (id, thread_id, message, created_at, thread_json) "
        "VALUES (?, ?, ?, ?, ?)",
        ("old1", THREAD_ID, "legacy", 10.0, json.dumps(_thread().model_dump(mode="json"))),
    )
    con.commit()
    con.close()

    store = StateStore(db)
    with sqlite3.connect(db) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(run_queue)")]
        flag = conn.execute("SELECT dispatched FROM run_queue WHERE id='old1'").fetchone()[0]
    assert "dispatched" in cols and flag == 0

    assert RunQueue.attach(store) == 1
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["legacy"]
