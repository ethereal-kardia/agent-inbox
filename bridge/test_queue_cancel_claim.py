"""B76: キュー先頭は dispatch 前に原子的に確保される（取り消しとの競合）。

従来は `pump()` が `_lock` 内で先頭を「読む」だけで、dispatch（数百 ms）が終わってから
`_drop()` していた。その窓で `DELETE /queue/{item_id}` が入ると `remove()` が
True（removed）を返しながら dispatch は続行し、「取り消したはずの指示が走る」。
pop＋永続削除を dispatch 前に済ませ、remove() は False（not_found）を返すことを固定する。
"""

import os
import stat
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

import threading  # noqa: E402
import time  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(tid: str = "hermes:race") -> ThreadSummary:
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


def _fake_hermes(tmp_path):
    """argv の query-file を EVENTS_OUT に記録する偽 hermes（即終了）。"""
    events = tmp_path / "events.txt"
    path = tmp_path / "fake_hermes.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'msg_file=""\nprev=""\n'
        'for a in "$@"; do if [ "$prev" = "--query-file" ]; then msg_file="$a"; fi; prev="$a"; done\n'
        'printf \'run %s\\n\' "$(cat "$msg_file")" >> "$EVENTS_OUT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path), events


def _events(path) -> list:
    if not path.exists():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln]


def _slow_dispatch(monkeypatch, delay: float = 0.5):
    real = ReplyDispatcher.dispatch
    calls = []

    def slow(thread, message):
        calls.append(message)
        time.sleep(delay)
        return real(thread, message)

    monkeypatch.setattr(ReplyDispatcher, "dispatch", staticmethod(slow))
    return calls


def test_remove_during_dispatch_reports_not_found(tmp_path, monkeypatch):
    """dispatch 実行中（＝確保済み）の取り消しは True を返してはいけない。"""
    fake, events = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    calls = _slow_dispatch(monkeypatch)

    thread = _thread()
    item = RunQueue.enqueue(thread, "claimed")
    out = {}
    worker = threading.Thread(target=lambda: out.setdefault("pid", RunQueue.pump(thread)))
    worker.start()
    time.sleep(0.15)  # pump はすでに先頭を確保して dispatch 中

    removed = RunQueue.remove(thread.id, item.id)
    worker.join(timeout=10)
    time.sleep(0.5)

    assert removed is False              # removed=True と嘘をつかない
    assert RunQueue.items(thread.id) == []
    assert out["pid"] is not None
    assert calls == ["claimed"]
    assert _events(events) == ["run claimed"]


def test_remove_before_dispatch_never_runs(tmp_path, monkeypatch):
    """dispatch 前の取り消しは True で、その指示は一度も走らない。"""
    fake, events = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _thread("hermes:cancel-before")
    item = RunQueue.enqueue(thread, "cancelled")
    assert RunQueue.remove(thread.id, item.id) is True
    assert RunQueue.pump(thread) is None
    time.sleep(0.3)
    assert _events(events) == []


def test_head_is_claimed_in_store_before_dispatch(tmp_path, monkeypatch):
    """dispatch 中は pending 行が DB から消えている（二重 dispatch/取り消し不能を防ぐ）。"""
    fake, events = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    store = StateStore(str(tmp_path / "state.db"))
    RunQueue.attach(store)
    _slow_dispatch(monkeypatch)

    thread = _thread("hermes:store-claim")
    item = RunQueue.enqueue(thread, "m1")
    RunQueue.enqueue(thread, "m2")
    out = {}
    worker = threading.Thread(target=lambda: out.setdefault("pid", RunQueue.pump(thread)))
    worker.start()
    time.sleep(0.15)

    assert [r["message"] for r in store.list_run_queue_items()] == ["m2"]
    assert [e["message"] for e in RunQueue.items(thread.id)] == ["m2"]
    assert RunQueue.remove(thread.id, item.id) is False
    worker.join(timeout=10)
    time.sleep(1.0)
    # m1 は確保済みで取り消せず、reaper が m2 を続けて流す（二重実行はない）
    assert _events(events) == ["run m1", "run m2"]
