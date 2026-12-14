"""N2: cancel の SIGKILL escalation（spawn した run）が実際に効くことの回帰テスト。

これまで `cancel()` の escalation は adopted run（再起動で引き継いだ run）側だけが
テストされていた。spawn した run（`_schedule_kill_escalation`）は
「猶予内に自力で終わる」経路しか実行されておらず、SIGTERM を無視する CLI に対して
SIGKILL する分岐（adapters.py の killpg 行）はテストで一度も実行されていなかった
（coverage: `--source=agent_inbox_bridge -m pytest` で当該行が missing）。

この分岐が壊れると、cancel しても `is_running` が True のまま残り、
(1) `/reply` が永久に 409 (2) キューが永久に流れない (3) 完了通知も出ない
＝「走らせて放置」の端末として一番困る詰まり方をする。ここを固定する。
"""

import os
import signal
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue, _pid_alive  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD = "hermes:esc57"


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    RunQueue.reset()
    ReplyDispatcher._store = None
    _clear()
    yield
    _clear()
    RunQueue.reset()
    ReplyDispatcher._store = None


def _clear() -> None:
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()
    ReplyDispatcher._cancelling.clear()
    ReplyDispatcher._cancelling_pid.clear()
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()


def _thread() -> ThreadSummary:
    return ThreadSummary(
        id=THREAD,
        agent="hermes",
        external_id="esc57",
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _fake_cli(tmp_path, monkeypatch, sleep_s: float = 30.0):
    """SIGTERM を無視する偽 hermes。ハンドラ設置後に ready マーカーを書く。

    ready を待たずに cancel すると「TERM を無視する前に死ぬ」レースになるので、
    テストは必ず `_wait_ready()` を先に呼ぶ（既存の test_cancel_no_overlap と同じ配慮）。
    """
    ready = tmp_path / "ready"
    bin_path = tmp_path / "hermes"
    bin_path.write_text(
        "#!/usr/bin/env python3\n"
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(ready)!r}, 'w').write('1')\n"
        f"time.sleep({sleep_s})\n",
        encoding="utf-8",
    )
    bin_path.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(bin_path))
    return ready


def _wait_ready(ready, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ready.exists():
            # ready を書いた直後に sleep へ入るので、ハンドラ設置済みとみなせる
            time.sleep(0.05)
            return
        time.sleep(0.02)
    raise AssertionError("fake hermes did not become ready")


def _wait_dead(pid: int, timeout: float = 5.0):
    start = time.time()
    while time.time() - start < timeout:
        if not _pid_alive(pid):
            return time.time() - start
        time.sleep(0.02)
    return None


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _force_kill(pid: int) -> None:
    try:
        if _pid_alive(pid):
            if os.getsid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
    except Exception:
        pass


def test_first_cancel_escalates_spawned_run_ignoring_sigterm(tmp_path, monkeypatch):
    """1回目の cancel だけで、猶予後に SIGKILL されてスレッドが解放される。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.5)
    ready = _fake_cli(tmp_path, monkeypatch)
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)

    pid = RunQueue.dispatch_now(_thread(), "m1")
    _wait_ready(ready)
    assert ReplyDispatcher.is_running(THREAD) is True

    assert ReplyDispatcher.cancel(_thread()) is True
    # SIGTERM は無視されるので、猶予の間はまだ実行中扱い
    assert ReplyDispatcher.is_running(THREAD) is True

    died_after = _wait_dead(pid, timeout=5.0)
    assert died_after is not None, "spawned run survived SIGTERM: escalation did not fire"
    assert died_after >= 0.4, f"escalation fired before the grace elapsed ({died_after:.2f}s)"

    deadline = time.time() + 3.0
    while time.time() < deadline and ReplyDispatcher.is_running(THREAD):
        time.sleep(0.05)
    assert ReplyDispatcher.is_running(THREAD) is False
    assert THREAD not in ReplyDispatcher._active_procs
    # is_running() は proc.poll() が終了を返した時点で False になる（B101 の adopted と違い
    # spawn した run は reaper が記録する）。reaper はその後で finished_run / history を書き、
    # 最後に active_runs 行を消すので、この assertion を直後に置くと reaper の sqlite 書き込みと
    # レースして 20回中2回（修正前は 15回中4回）落ちていた（実測: 行は 8.5〜9.6ms 後に消える）。
    # 検出したいのは「行が残り続ける」ことなので、猶予つきで不変条件を待つ。
    assert _wait_until(lambda: store.list_active_runs() == [], timeout=5.0), store.list_active_runs()
    history = store.list_finished_run_history(thread_id=THREAD)
    assert [row["pid"] for row in history] == [pid], history
    assert history[0]["exit_code"] == -signal.SIGKILL


def test_escalated_run_is_recorded_for_completion_notification(tmp_path, monkeypatch):
    """SIGKILL で終わった run も終了 run として残り、完了通知(N1)の根拠になる。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    ready = _fake_cli(tmp_path, monkeypatch)
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)

    pid = RunQueue.dispatch_now(_thread(), "m1")
    _wait_ready(ready)
    assert ReplyDispatcher.cancel(_thread()) is True
    assert _wait_dead(pid, timeout=5.0) is not None

    deadline = time.time() + 3.0
    finished = []
    while time.time() < deadline:
        finished = store.list_finished_run_history(thread_id=THREAD)
        if finished:
            break
        time.sleep(0.05)
    assert finished, "escalated run left no finished_run_history row (notification anchor lost)"
    row = finished[0]
    assert row["pid"] == pid
    assert row["exit_code"] == -signal.SIGKILL
    assert row["agent"] == "hermes"
    assert row["log_path"], "log_path が空だと通知からログを辿れない"


def test_thread_is_usable_after_escalation(tmp_path, monkeypatch):
    """escalation 後は reply もキューも詰まらない（409 が残らない）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    ready = _fake_cli(tmp_path, monkeypatch)
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)

    first = RunQueue.dispatch_now(_thread(), "m1")
    _wait_ready(ready)
    assert ReplyDispatcher.cancel(_thread()) is True
    assert _wait_dead(first, timeout=5.0) is not None

    deadline = time.time() + 3.0
    while time.time() < deadline and ReplyDispatcher.is_running(THREAD):
        time.sleep(0.05)
    assert ReplyDispatcher.is_running(THREAD) is False

    # 2本目は普通に dispatch できる（ThreadAlreadyRunningError にならない）
    pid = RunQueue.dispatch_now(_thread(), "m2")
    assert pid > 0
    try:
        assert ReplyDispatcher.is_running(THREAD) is True
    finally:
        ReplyDispatcher.cancel(_thread())
        _wait_dead(pid, timeout=5.0)
        _force_kill(pid)
