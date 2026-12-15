"""B185: spawn 中の cancel が `not_running` を返して取りこぼされる（停止ボタンが効かない）。

`/reply`（`RunQueue.dispatch_now`）もキューの `pump` もスレッドロックを保持したまま
`ReplyDispatcher.dispatch()` の中で Popen してから `_active_procs` へ登録する。
`cancel()` はロックを取らずに `_active_procs` を読むので、この窓（spawn 中）に入った
cancel は「実行中なし」と判定して False を返し、直後に始まった run がそのまま走り続ける
（直後の完了通知 N1 も鳴る＝ユーザーからは停止できていない）。

固定する契約:
1. spawn 中の cancel は、登録された run に対して SIGTERM を送り True を返す
   （スレッドロックで dispatch と直列化し、待ってでも新しい proc を止める）。
2. spawn 前に届いた cancel（相手が居ない）は従来どおり False で、次の run は殺さない。
"""

import os
import stat
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(tid: str = "hermes:cancel-inflight-7c9e") -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-15T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
    )


def _fake_hermes(tmp_path, sleep_seconds: int = 30):
    """EVENTS_OUT に started/finished を記録する偽 hermes。"""
    events = tmp_path / "events.txt"
    path = tmp_path / "fake_hermes.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'started %s\\n\' "$$" >> "$EVENTS_OUT"\n'
        f"sleep {sleep_seconds}\n"
        'printf \'finished %s\\n\' "$$" >> "$EVENTS_OUT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path), events


def _events(path) -> list:
    if not path.exists():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _slow_spawn(monkeypatch, delay: float = 0.5):
    """dispatch を「ロック保持のまま spawn 前で止まる」状態にして窓を確定する。"""
    real = ReplyDispatcher.dispatch

    def slow(thread, message):
        time.sleep(delay)
        return real(thread, message)

    monkeypatch.setattr(ReplyDispatcher, "dispatch", staticmethod(slow))


def test_cancel_during_inflight_dispatch_stops_the_new_run(tmp_path, monkeypatch):
    fake, events = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    _slow_spawn(monkeypatch)

    thread = _thread()
    out = {}
    worker = threading.Thread(
        target=lambda: out.setdefault("pid", RunQueue.dispatch_now(thread, "hello"))
    )
    worker.start()
    time.sleep(0.15)  # dispatch_now はスレッドロックを保持して spawn 中（proc 未登録）

    cancelled = ReplyDispatcher.cancel(thread)
    worker.join(timeout=10)
    pid = out["pid"]
    try:
        assert cancelled is True, "spawn 中の cancel が取りこぼされた（not_running）"
        assert _wait_dead(pid, 3.0), "新しい run が止まらず生き残った"
        # 止めた run は sleep を抜けて finished を書かない（SIGTERM で中断）
        assert [e for e in _events(events) if e.startswith("finished")] == []
    finally:
        if pid and _alive(pid):
            try:
                os.killpg(os.getpgid(pid), 9)
            except OSError:
                pass


def test_cancel_before_dispatch_is_not_replayed_to_next_run(tmp_path, monkeypatch):
    fake, events = _fake_hermes(tmp_path, sleep_seconds=0)
    monkeypatch.setenv("HERMES_BIN", fake)
    monkeypatch.setenv("EVENTS_OUT", str(events))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    thread = _thread("hermes:cancel-idle-4b1d")
    assert ReplyDispatcher.cancel(thread) is False  # 相手が居ない

    pid = RunQueue.dispatch_now(thread, "go")
    deadline = time.time() + 5.0
    while time.time() < deadline and ReplyDispatcher.is_running(thread.id):
        time.sleep(0.05)
    assert [e for e in _events(events) if e.startswith("finished")] != [], (
        "cancel 前に始まった run が殺された"
    )
    assert pid > 0
