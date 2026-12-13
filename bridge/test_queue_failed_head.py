"""B73: キューの先頭項目が起動できなくても後続を詰まらせない。"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()


def _thread(thread_id: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _patch_dispatch(monkeypatch, fail_for: set[str], pid: int = 999) -> list[str]:
    """指定メッセージだけ起動失敗させ、実際に dispatch した順序を返す。"""
    calls: list[str] = []

    def _dispatch(cls, thread, message):
        calls.append(message)
        if message in fail_for:
            raise FileNotFoundError("boom binary not found")
        return pid

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(_dispatch))
    return calls


def test_failed_head_does_not_block_following_items(monkeypatch):
    thread = _thread()
    calls = _patch_dispatch(monkeypatch, fail_for={"boom"})
    RunQueue.enqueue(thread, "boom")
    RunQueue.enqueue(thread, "after")

    assert RunQueue.pump(thread) == 999
    assert calls == ["boom", "after"]
    assert RunQueue.count(thread.id) == 0


def test_all_items_fail_raises_last_error_and_empties_queue(monkeypatch):
    thread = _thread()
    calls = _patch_dispatch(monkeypatch, fail_for={"a", "b"})
    RunQueue.enqueue(thread, "a")
    RunQueue.enqueue(thread, "b")

    with pytest.raises(FileNotFoundError):
        RunQueue.pump(thread)
    assert calls == ["a", "b"]
    assert RunQueue.count(thread.id) == 0

    # 失敗を片付けた後の pump は空キューとして None を返す（例外を再送しない）
    assert RunQueue.pump(thread) is None


def test_failed_item_is_removed_from_persistent_store(tmp_path, monkeypatch):
    store = StateStore(str(tmp_path / "state.db"))
    RunQueue.attach(store)
    thread = _thread()
    _patch_dispatch(monkeypatch, fail_for={"boom"})
    RunQueue.enqueue(thread, "boom")
    RunQueue.enqueue(thread, "after")
    assert store.count_run_queue_items() == 2

    assert RunQueue.pump(thread) == 999
    assert store.count_run_queue_items() == 0
    assert store.list_run_queue_items() == []


def test_queue_api_reports_queued_when_older_item_took_the_run(client, monkeypatch):
    """先に残っていた項目が走った場合、新しく積んだ項目は queued と返す（pid を横取りしない）。"""
    headers = _get_auth_headers(client)
    thread = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    older = RunQueue.enqueue(_thread(), "older")
    calls = _patch_dispatch(monkeypatch, fail_for=set(), pid=777)

    res = client.post(
        "/api/v1/threads/hermes:h1/queue", json={"message": "new"}, headers=headers
    )
    assert res.status_code == 202
    body = res.json()
    assert calls == ["older"]
    assert body["status"] == "queued"
    assert body["pid"] is None
    assert body["position"] == 1
    assert body["total"] == 1
    assert [i["id"] for i in RunQueue.items("hermes:h1")] == [body["item_id"]]
    assert older.id != body["item_id"]
    assert thread["id"] == "hermes:h1"


@pytest.fixture()
def _fake_hermes(tmp_path):
    events = tmp_path / "events.txt"
    path = tmp_path / "fake_hermes_b73.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'msg_file=""\nprev=""\n'
        'for a in "$@"; do\n  if [ "$prev" = "--query-file" ]; then msg_file="$a"; fi\n  prev="$a"\ndone\n'
        'printf \'start %s\\n\' "$(cat "$msg_file")" >> "$EVENTS_OUT"\n'
        "sleep 0.3\n"
        'printf \'end %s\\n\' "$(cat "$msg_file")" >> "$EVENTS_OUT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def test_reaper_pump_runs_tail_after_head_failure(tmp_path, monkeypatch, _fake_hermes):
    """実プロセスの reaper 経路でも、先頭の起動失敗で後続が止まらない。"""
    events = tmp_path / "events.txt"
    monkeypatch.setenv("HERMES_BIN", str(_fake_hermes))
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _thread()
    original = ReplyDispatcher.__dict__["dispatch"].__func__

    def _dispatch(cls, t, message):
        if message == "boom":
            raise FileNotFoundError("boom binary not found")
        return original(cls, t, message)

    real_hermes_pid = original(ReplyDispatcher, thread, "m1")
    assert real_hermes_pid > 0
    RunQueue.enqueue(thread, "boom")
    RunQueue.enqueue(thread, "m2")

    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(_dispatch))
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if events.exists() and "start m2" in events.read_text(encoding="utf-8"):
            break
        time.sleep(0.05)
    text = events.read_text(encoding="utf-8")
    assert "start m1" in text and "start m2" in text
    deadline = time.time() + 10.0
    while time.time() < deadline and RunQueue.count(thread.id) > 0:
        time.sleep(0.05)
    assert RunQueue.count(thread.id) == 0
