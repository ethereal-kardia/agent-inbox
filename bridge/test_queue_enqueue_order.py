"""B170: 並列 enqueue の積まれた順序が DB と再起動で入れ替わる（N2 キューの FIFO）。

従来 `RunQueue.enqueue()` は QueueItem の作成（created_at）→ DB 書き込み → メモリ追加を
ロック外で行っていたため、先に作成された項目の DB 書き込みが遅れると、後から作られた
項目が先にメモリへ並び、永続側（ORDER BY created_at ASC）と逆順になった。
実測: 1件目(first)の永続化を 0.3 秒遅らせて2件目(second)を積むと
  memory order = ['second', 'first']
  db order     = ['first', 'second']
  after restart= ['first', 'second']
＝ 待機中に積んだ指示の実行順が bridge 再起動で入れ替わる。
"""

import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:queue-order"


def _thread(tid: str = THREAD_ID) -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
        title="queue-order",
        snippet="",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-15T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


class _SlowStore(StateStore):
    """指定メッセージの永続化を遅らせて、並列 enqueue の窓を確実に踏む。"""

    def __init__(self, path: str, slow_message: str, delay: float = 0.3):
        super().__init__(path)
        self.slow_message = slow_message
        self.delay = delay
        self.entered = threading.Event()

    def add_run_queue_item(self, item_id, thread_id, message, created_at, thread_json):
        if message == self.slow_message:
            self.entered.set()
            time.sleep(self.delay)
        super().add_run_queue_item(item_id, thread_id, message, created_at, thread_json)


def test_enqueue_order_matches_persistence_and_survives_restart(tmp_path):
    """先に積んだ項目が永続化待ちの間に後続が積まれても、順序は DB・再起動で一致する。"""
    store = _SlowStore(str(tmp_path / "state.db"), slow_message="first")
    RunQueue.attach(store)

    first_thread = threading.Thread(target=lambda: RunQueue.enqueue(_thread(), "first"))
    first_thread.start()
    assert store.entered.wait(timeout=5.0)
    RunQueue.enqueue(_thread(), "second")
    first_thread.join(timeout=5.0)
    assert not first_thread.is_alive()

    in_memory = [entry["message"] for entry in RunQueue.items(THREAD_ID)]
    persisted = [row["message"] for row in store.list_run_queue_items()]
    assert in_memory == ["first", "second"]
    assert persisted == ["first", "second"]

    # 再起動相当: メモリを捨てて永続ストアから復元しても同じ順序
    RunQueue.reset()
    assert RunQueue.attach(store) == 2
    assert [entry["message"] for entry in RunQueue.items(THREAD_ID)] == ["first", "second"]


def test_concurrent_enqueue_memory_order_matches_db(tmp_path):
    """並列 enqueue でもメモリ順と DB 順が乖離しない（遅い永続化を混ぜた8件）。"""
    store = _SlowStore(str(tmp_path / "state.db"), slow_message="m3", delay=0.15)
    RunQueue.attach(store)

    errors = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        try:
            RunQueue.enqueue(_thread(), f"m{i}")
        except Exception as exc:  # pragma: no cover - 失敗時のみ
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for i, t in enumerate(threads):
        t.start()
        # 起動順を安定させる（m3 は永続化が遅いので追い越し窓が生まれる）
        if i == 0:
            store.entered.wait(timeout=5.0)
        time.sleep(0.005)
    for t in threads:
        t.join(timeout=5.0)
        assert not t.is_alive()

    assert not errors, errors
    in_memory = [entry["message"] for entry in RunQueue.items(THREAD_ID)]
    persisted = [row["message"] for row in store.list_run_queue_items()]
    assert len(in_memory) == 8
    assert in_memory == persisted
