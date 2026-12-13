"""B71: cancel 直後の二重 dispatch 防止（shutdown 中の run を実行中として扱う）。

修正前は `cancel()` が `_active_procs` から即座に外していたため、
SIGTERM を受けたプロセスがまだ生きている間に同じスレッドへ
`/reply`（またはキュー先頭の自動 dispatch）が走り、同一セッションに
2プロセスが重なっていた（B67 で塞いだのと同じ事故クラス）。
"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    RunQueue,
    ThreadAlreadyRunningError,
)
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state():
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    getattr(ReplyDispatcher, "_cancelling", {}).clear()
    ReplyDispatcher._active_procs.clear()
    ReplyDispatcher._runs.clear()
    ReplyDispatcher._last_runs.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    getattr(ReplyDispatcher, "_cancelling", {}).clear()
    ReplyDispatcher._active_procs.clear()
    ReplyDispatcher._runs.clear()
    ReplyDispatcher._last_runs.clear()


THREAD = "hermes:c71"


def _thread() -> ThreadSummary:
    return ThreadSummary(
        id=THREAD,
        agent="hermes",
        external_id="c71",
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
        exec_policy="yolo",
    )


def _slow_fake_cli(tmp_path, monkeypatch, sleep_s: float = 2.0):
    """SIGTERM を無視する偽 hermes（python 実装なので子プロセスも TERM を無視する）。

    start/end を時刻付きで記録する。SIGKILL された場合は end が書かれない。
    """
    trace = tmp_path / "trace.txt"
    fake = tmp_path / "fake_hermes_slow.py"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(trace)!r}, 'a').write('start %.6f\\n' % time.time())\n"
        "sys.stdout.flush()\n"
        f"time.sleep({sleep_s})\n"
        f"open({str(trace)!r}, 'a').write('end %.6f\\n' % time.time())\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("HERMES_BIN", str(fake))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    return trace


def _intervals(trace) -> list:
    """trace の start/end を (start, end) のリストにする（未終了は None）。"""
    starts, ends = [], []
    for line in trace.read_text(encoding="utf-8").splitlines():
        kind, ts = line.split()
        (starts if kind == "start" else ends).append(float(ts))
    out = []
    for idx, start in enumerate(starts):
        out.append((start, ends[idx] if idx < len(ends) else None))
    return out


def _wait_started(trace, count: int = 1, timeout: float = 10.0):
    """偽CLIが SIGTERM ハンドラを設置し終えて 'start' を書くまで待つ。"""
    def _ok():
        if not trace.exists():
            return False
        return len([ln for ln in trace.read_text(encoding='utf-8').splitlines() if ln.startswith('start')]) >= count
    _wait(_ok, timeout=timeout)


def _wait(cond, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_reply_after_cancel_is_rejected_until_process_exits(tmp_path, monkeypatch):
    trace = _slow_fake_cli(tmp_path, monkeypatch, sleep_s=2.0)
    RunQueue.dispatch_now(_thread(), "m1")
    _wait(lambda: ReplyDispatcher.is_running(THREAD))
    _wait_started(trace)

    assert ReplyDispatcher.cancel(_thread()) is True
    # プロセスは SIGTERM を無視してまだ生きている = 実行中扱いのまま
    assert ReplyDispatcher.is_running(THREAD) is True

    with pytest.raises(ThreadAlreadyRunningError):
        RunQueue.dispatch_now(_thread(), "m2")

    _wait(lambda: not ReplyDispatcher.is_running(THREAD), timeout=15)
    # 実際に終わってからは dispatch できる（詰まらない）
    pid = RunQueue.dispatch_now(_thread(), "m2")
    assert pid > 0
    _wait(lambda: len(_intervals(trace)) == 2 and _intervals(trace)[1][1] is not None, timeout=10)
    intervals = _intervals(trace)
    assert intervals[1][0] >= intervals[0][1], intervals  # 実行区間が重ならない


def test_queued_item_waits_for_cancelled_run_to_exit(tmp_path, monkeypatch):
    trace = _slow_fake_cli(tmp_path, monkeypatch, sleep_s=2.0)
    RunQueue.dispatch_now(_thread(), "m1")
    _wait(lambda: ReplyDispatcher.is_running(THREAD))
    _wait_started(trace)
    RunQueue.enqueue(_thread(), "m2")

    assert ReplyDispatcher.cancel(_thread()) is True
    # cancel 直後にキュー先頭が走ってはいけない
    assert RunQueue.pump(_thread()) is None
    assert RunQueue.count(THREAD) == 1

    _wait(lambda: RunQueue.count(THREAD) == 0, timeout=15)
    _wait(lambda: len(_intervals(trace)) == 2 and _intervals(trace)[1][1] is not None, timeout=10)
    intervals = _intervals(trace)
    assert intervals[1][0] >= intervals[0][1], intervals  # 重なりゼロ
    assert not ReplyDispatcher.is_running(THREAD)


def test_cancelled_run_reaps_and_clears_cancel_flag(tmp_path, monkeypatch):
    trace = _slow_fake_cli(tmp_path, monkeypatch, sleep_s=2.0)
    RunQueue.dispatch_now(_thread(), "m1")
    _wait(lambda: ReplyDispatcher.is_running(THREAD))
    _wait_started(trace)
    assert ReplyDispatcher.cancel(_thread()) is True
    assert THREAD in ReplyDispatcher._cancelling

    _wait(lambda: not ReplyDispatcher.is_running(THREAD), timeout=15)
    _wait(lambda: THREAD not in ReplyDispatcher._cancelling, timeout=5)
    status = ReplyDispatcher.run_status(THREAD)
    assert status is not None and status["running"] is False
    # 偽CLIは TERM を無視して完走する（＝cancel 後に実際の終了まで running 扱いだった）
    assert status["exit_code"] == 0
    assert THREAD not in ReplyDispatcher._active_procs


def test_second_cancel_escalates_to_sigkill(tmp_path, monkeypatch):
    """SIGTERM を無視する run でも、再 cancel で即 SIGKILL されて詰まらない。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)
    trace = _slow_fake_cli(tmp_path, monkeypatch, sleep_s=30.0)
    RunQueue.dispatch_now(_thread(), "m1")
    _wait(lambda: ReplyDispatcher.is_running(THREAD))
    _wait_started(trace)

    assert ReplyDispatcher.cancel(_thread()) is True
    time.sleep(0.3)
    assert ReplyDispatcher.is_running(THREAD) is True  # TERM 無視
    assert ReplyDispatcher.cancel(_thread()) is True  # 2回目 = SIGKILL

    _wait(lambda: not ReplyDispatcher.is_running(THREAD), timeout=5)
    # SIGKILL されたので end 行は書かれない（＝sleep を待たずに即死）
    lines = trace.read_text(encoding="utf-8").splitlines()
    assert [ln for ln in lines if ln.startswith("start")], lines
    assert not [ln for ln in lines if ln.startswith("end")], lines


def test_cancel_adopted_run_blocks_dispatch_until_death(tmp_path, monkeypatch):
    """再起動で引き継いだ run も cancel 直後は実行中扱い（二重 dispatch させない）。"""
    import subprocess

    # B80: adopted 分岐は cmdline が agent 実行らしい時だけシグナルを送るので、
    # 偽 CLI は argv に agent 名と external_id を持つ形にする。
    fake = tmp_path / "hermes"
    fake.write_text("#!/bin/sh\nwhile :; do sleep 0.3; done\n")
    fake.chmod(0o755)
    proc = subprocess.Popen([str(fake), "chat", "--resume", "c71"], start_new_session=True)
    ReplyDispatcher._adopted[THREAD] = proc.pid
    try:
        assert ReplyDispatcher.is_running(THREAD) is True
        assert ReplyDispatcher.cancel(_thread()) is True
        assert ReplyDispatcher.is_running(THREAD) is True
        with pytest.raises(ThreadAlreadyRunningError):
            RunQueue.dispatch_now(_thread(), "m2")
        proc.wait(timeout=10)
        _wait(lambda: not ReplyDispatcher.is_running(THREAD), timeout=10)
        assert THREAD not in ReplyDispatcher._adopted
    finally:
        if proc.poll() is None:
            proc.kill()
