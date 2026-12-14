"""B124: 並列 enqueue / pump でも「積んだ指示が消えない・二重に走らない」。

既存の queue テスト（test_queue.py, test_queue_cancel_claim.py）はすべて逐次
1〜2件で、アプリが連打・リトライ・複数端末から同時に積む状況を固定していない。
実測（2026-12-14, 隔離ブリッジ :8766 + 偽 hermes）では 60 件を3ms間隔で
並列 enqueue して 60/60 が1回ずつ走り、DB の run_queue 行も 0 に戻ったが、
この不変条件を守るテストは1本も無かった（壊れても既存 422 テストは全 pass）。

固定する不変条件:
  1. 並列 enqueue で項目が落ちない（メモリ・DB の件数が一致し、再起動復元でも同じ集合）
  2. 同一スレッドで run が二重に走らない（pump が直列化されている）
  3. 実行中に積んだ項目は、drain 後にちょうど1回ずつ走ってキューが空になる
"""

import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:concurrent"
CONCURRENCY = 24


def _thread(tid: str = THREAD_ID) -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
        title="concurrent",
        snippet="",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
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


class _DispatchProbe:
    """ReplyDispatcher.dispatch / is_running を差し替えて競合を観測する。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.dispatched = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.busy = False
        self._pid = 900000

    def is_running(self, thread_id):  # noqa: ARG002
        with self.lock:
            running = self.busy
        # 実装では proc/DB を参照するので判定には時間がかかる（競合窓を現実的にする）
        time.sleep(0.0005)
        return running

    def dispatch(self, thread, message):  # noqa: ARG002
        with self.lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.busy = True
            self._pid += 1
            pid = self._pid
            # dispatch の中で run が走っている扱いにする（pump の直列化を測るため）
            assert self.in_flight == 1, "同じスレッドで run が二重に走った"
            self.dispatched.append(message)
        time.sleep(0.0005)
        with self.lock:
            self.in_flight -= 1
            self.busy = False
        return pid


@pytest.fixture
def probe(monkeypatch):
    p = _DispatchProbe()
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: p.is_running(tid)))
    monkeypatch.setattr(
        ReplyDispatcher, "dispatch", classmethod(lambda cls, thread, message: p.dispatch(thread, message))
    )
    return p


@pytest.fixture
def store(tmp_path):
    s = StateStore(str(tmp_path / "state.db"))
    RunQueue.attach(s)
    return s


def test_concurrent_enqueue_persists_every_item(store, probe):
    """24 本の並列 enqueue が1件も落ちず、再起動復元でも同じ集合になる。"""
    probe.busy = True  # 実行中スレッド相当: pump は何もしない

    errors = []
    made = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        try:
            item = RunQueue.enqueue(_thread(), f"m{i}")
            RunQueue.pump(_thread())
            with lock:
                made.append(item.id)
        except Exception as exc:  # pragma: no cover - 失敗時のみ
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(CONCURRENCY)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    assert len(made) == CONCURRENCY
    assert len(set(made)) == CONCURRENCY
    assert RunQueue.count(THREAD_ID) == CONCURRENCY
    assert len(store.list_run_queue_items()) == CONCURRENCY
    assert probe.dispatched == []  # busy 中は走らない

    # 再起動相当: メモリを捨てて永続ストアから復元する
    RunQueue.reset()
    restored = RunQueue.attach(store)
    assert restored == CONCURRENCY
    assert RunQueue.count(THREAD_ID) == CONCURRENCY
    assert {e["id"] for e in RunQueue.items(THREAD_ID)} == set(made)


def test_concurrent_pump_never_double_dispatches(store, probe):
    """累積キューを複数スレッドから同時に pump しても、run は1本ずつ直列に走る。"""
    for i in range(CONCURRENCY):
        RunQueue.enqueue(_thread(), f"s{i}")
    assert RunQueue.count(THREAD_ID) == CONCURRENCY

    def pumper() -> None:
        # 空になるまで叩き続ける（busy を見て諦めると競合窓を踏まないので retry する）
        for _ in range(400):
            if RunQueue.count(THREAD_ID) == 0:
                return
            RunQueue.pump(_thread())

    threads = [threading.Thread(target=pumper) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    while RunQueue.pump(_thread()) is not None:
        pass

    assert probe.max_in_flight == 1
    assert len(probe.dispatched) == CONCURRENCY
    assert len(set(probe.dispatched)) == CONCURRENCY
    assert sorted(probe.dispatched) == sorted(f"s{i}" for i in range(CONCURRENCY))
    assert RunQueue.count(THREAD_ID) == 0
    assert store.list_run_queue_items() == []


def test_drain_after_concurrent_enqueue_runs_each_item_once(store, probe):
    """実行中に積まれた項目は、空いた時点の drain でちょうど1回ずつ走る。"""
    probe.busy = True

    def worker(i: int) -> None:
        RunQueue.enqueue(_thread(), f"q{i}")
        RunQueue.pump(_thread())

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(CONCURRENCY)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert RunQueue.count(THREAD_ID) == CONCURRENCY
    assert probe.dispatched == []

    probe.busy = False  # run 終了 → reaper 相当の drain
    drained = 0
    while True:
        pid = RunQueue.pump(_thread())
        if pid is None:
            break
        drained += 1

    assert drained == CONCURRENCY
    assert len(probe.dispatched) == CONCURRENCY
    assert len(set(probe.dispatched)) == CONCURRENCY
    assert sorted(probe.dispatched) == sorted(f"q{i}" for i in range(CONCURRENCY))
    assert RunQueue.count(THREAD_ID) == 0
    assert store.list_run_queue_items() == []
