"""B72: bridge 再起動で引き継いだ(adopted) run が終わったときに、
あとから積んだキューが自動 dispatch されることを固定する。

バグ: boot 時にキューが空だったスレッドには watcher が居ないため、
そのあと POST /queue で積んでも、adopted run の終了時に誰も pump せず
指示が永久にキューに残っていた（実測: 隔離bridge :8766 で total=1 のまま）。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()


def _thread(thread_id: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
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
        exec_policy="yolo",
    )


def _spawn_survivor(seconds: float = 30.0) -> subprocess.Popen:
    """adopted pid の代役。start_new_session は不要（pid 生存だけ見る）。"""
    return subprocess.Popen(["sleep", str(seconds)])


def _wait_until(predicate, timeout: float = 8.0, interval: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _fake_dispatch(monkeypatch, calls):
    monkeypatch.setattr(
        ReplyDispatcher,
        "dispatch",
        classmethod(lambda cls, t, m: calls.append((t.id, m)) or 4242),
    )


def test_pump_registers_watcher_for_adopted_run(monkeypatch):
    """adopted run が生きている間に積んだ項目は、その run の終了で dispatch される。"""
    tid = "hermes:h1"
    owner = _spawn_survivor(30.0)
    calls = []
    try:
        _fake_dispatch(monkeypatch, calls)
        ReplyDispatcher._adopted[tid] = owner.pid
        thread = _thread(tid)
        RunQueue.enqueue(thread, "queued-after-restart")

        # 実行中なので dispatch はされない（が、watcher は登録される）
        assert RunQueue.pump(thread) is None
        assert calls == []
        assert RunQueue.count(tid) == 1
        assert ReplyDispatcher._adopted_watchers.get(tid) == owner.pid

        owner.kill()
        owner.wait(timeout=5)

        assert _wait_until(lambda: calls == [(tid, "queued-after-restart")]), calls
        assert _wait_until(lambda: RunQueue.count(tid) == 0)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_pump_does_not_stack_watchers(monkeypatch):
    """pump を連投しても watcher は1本で、dispatch も1回だけ。"""
    tid = "hermes:h1"
    owner = _spawn_survivor(30.0)
    calls = []
    try:
        _fake_dispatch(monkeypatch, calls)
        ReplyDispatcher._adopted[tid] = owner.pid
        thread = _thread(tid)
        RunQueue.enqueue(thread, "only-once")

        for _ in range(5):
            assert RunQueue.pump(thread) is None
        # 同一 pid の watcher は1本だけ（連投しても増えない）
        assert len(ReplyDispatcher._adopted_watchers) == 1

        owner.kill()
        owner.wait(timeout=5)

        assert _wait_until(lambda: calls == [(tid, "only-once")]), calls
        # 終了後にもう一度 pump しても二重 dispatch されない
        assert RunQueue.pump(thread) is None
        time.sleep(0.2)
        assert calls == [(tid, "only-once")]
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_watch_adopted_run_calls_on_exit_once():
    """同じ (thread, pid) に watch_adopted_run を重ねても on_exit は1回だけ。"""
    tid = "hermes:h1"
    owner = _spawn_survivor(30.0)
    hits = []
    try:
        ReplyDispatcher._adopted[tid] = owner.pid
        for _ in range(3):
            ReplyDispatcher.watch_adopted_run(tid, owner.pid, on_exit=lambda: hits.append(1))
        owner.kill()
        owner.wait(timeout=5)
        assert _wait_until(lambda: len(hits) == 1)
        time.sleep(0.3)
        assert hits == [1]
        # watcher 記録は終了時に掃除される
        assert _wait_until(lambda: tid not in ReplyDispatcher._adopted_watchers)
        assert tid not in ReplyDispatcher._adopted
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_pump_does_not_register_watcher_for_normal_active_run(monkeypatch):
    """通常の（_active_procs 上の）実行中 run には adopted watcher を作らない。"""
    tid = "hermes:h1"
    owner = _spawn_survivor(30.0)
    calls = []
    try:
        _fake_dispatch(monkeypatch, calls)
        ReplyDispatcher._active_procs[tid] = owner
        thread = _thread(tid)
        RunQueue.enqueue(thread, "wait-for-reaper")

        assert RunQueue.pump(thread) is None
        assert ReplyDispatcher._adopted_watchers == {}
        assert calls == []
        # 通常 run は reaper が pump する（ここで直接 pump しても同じ結果）
        ReplyDispatcher._active_procs.pop(tid, None)
        owner.kill()
        owner.wait(timeout=5)
        assert RunQueue.pump(thread) == 4242
        assert [m for _, m in calls] == ["wait-for-reaper"]
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


def test_queue_api_keeps_item_until_adopted_run_exits(monkeypatch):
    """API 経由: adopted run 中の POST /queue は 202 queued → 終了後に自動 dispatch。"""
    tid = "hermes:h1"
    owner = _spawn_survivor(30.0)
    calls = []
    try:
        _fake_dispatch(monkeypatch, calls)
        ReplyDispatcher._adopted[tid] = owner.pid
        monkeypatch.setattr(
            "agent_inbox_bridge.main._find_thread",
            lambda thread_id: _thread(thread_id) if thread_id == tid else None,
        )
        monkeypatch.setattr(
            "agent_inbox_bridge.main.apply_state_override",
            lambda summary, state: summary,
        )
        from fastapi.testclient import TestClient
        from agent_inbox_bridge.main import app
        from test_bridge import _get_auth_headers

        with TestClient(app) as c:
            headers = _get_auth_headers(c)
            res = c.post(f"/api/v1/threads/{tid}/queue",
                         json={"message": "api-queued"}, headers=headers)
            assert res.status_code == 202, res.text
            body = res.json()
            assert body["status"] == "queued"
            assert body["total"] == 1

            owner.kill()
            owner.wait(timeout=5)
            assert _wait_until(lambda: calls == [(tid, "api-queued")]), calls
            assert _wait_until(lambda: RunQueue.count(tid) == 0)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)
