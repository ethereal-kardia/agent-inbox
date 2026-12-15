"""継続モード(N3): dispatch 直前のポリシー再読込が失敗した時に fail-closed で走らせる。

RunQueue._current_thread() は enqueue 後に厳しくされた exec_policy を反映するため
永続ストアを読み直すが、読み取りが例外（DBロック等）になった時に enqueue 時点の
スナップショット（緩いポリシー）へフォールバックしていた。すると
「readonly に変更済みなのに古い yolo のまま --yolo で dispatch される」＝ N3 の
fail-open になる。読めない時は最小権限（readonly）へ倒す契約を固定する。
"""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from typing import cast

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import (  # noqa: E402
    ExecPolicy,
    ThreadStatePatch,
    ThreadSummary,
)
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(policy: str = "yolo", tid: str = "hermes:qpr_failclosed") -> ThreadSummary:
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
        exec_policy=cast(ExecPolicy, policy),
    )


def test_policy_lookup_error_falls_back_to_readonly(tmp_path, monkeypatch):
    """ポリシー再読込が sqlite エラーでも、スナップショットの yolo へ戻さない。"""
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    store = StateStore()
    RunQueue.attach(store)

    thread = _thread("yolo")
    # 積んだ後に readonly へ変更済み（本来走るべきは readonly）
    store.update_thread_state(thread.id, ThreadStatePatch(exec_policy="readonly"))

    def _boom(thread_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "get_thread_state", _boom)

    captured = {}

    def _capture(cls, t, m):
        captured["policy"] = t.exec_policy
        return 4243

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(ReplyDispatcher, "adopted_pid", classmethod(lambda cls, tid: None))
    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(_capture))

    RunQueue.enqueue(thread, "must-stay-readonly")
    assert RunQueue.pump(thread) == 4243, "pump should dispatch once"
    assert captured["policy"] == "readonly", (
        "stale yolo snapshot must not be used when the policy re-read fails"
    )
    assert RunQueue.count(thread.id) == 0


def test_unknown_stored_policy_value_falls_back_to_readonly(monkeypatch):
    """永続側の解釈不能な exec_policy も yolo に丸めず最小権限へ倒す。"""
    thread = _thread("yolo")

    class _Store:
        def __init__(self, policy):
            self._policy = policy

        def purge_dispatched_run_queue_items(self):
            return 0

        def list_run_queue_items(self):
            return []

        def get_thread_state(self, thread_id):
            return {"exec_policy": self._policy}

    for raw, expected in [
        ("read_only", "readonly"),
        ("", "readonly"),
        (None, "readonly"),
        ("standard", "standard"),
        ("readonly", "readonly"),
        ("yolo", "yolo"),
    ]:
        RunQueue.attach(_Store(raw))
        assert RunQueue._current_thread(thread).exec_policy == expected, raw
    RunQueue.reset()
