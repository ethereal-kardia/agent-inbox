"""B109: cancel の pgrep フォールバックにも SIGKILL escalation を張る回帰テスト。

bridge が追跡を失った run（in-memory の proc なし・active_runs 行なし・adopted なし）は
`pgrep -f <external_id>` フォールバックで SIGTERM を1回送るだけだった。
TERM を無視する CLI ではそのまま走り続け、`cancel()` が True を返したまま実体が
生き残る（実測: 9秒後も生存）。その状態で同じスレッドへ /reply すると同一セッションに
2本目のプロセスが載る＝B67/B71 が防いでいる事故そのもの。

B77 の adopted 用 escalation（猶予後 SIGKILL・直前に cmdline 再確認・非リーダーは
killpg しない）を pgrep で SIGTERM を送った pid にも適用する。
"""

import os
import subprocess
import sys
import time
from typing import Literal

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402

SID = "escalate109sid"


@pytest.fixture(autouse=True)
def _clean_state():
    def _reset():
        ReplyDispatcher._store = None
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        getattr(ReplyDispatcher, "_cancelling", {}).clear()
        getattr(ReplyDispatcher, "_cancelling_pid", {}).clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()

    _reset()
    yield
    _reset()


def _thread(agent: Literal["hermes", "agy", "opencode"] = "hermes") -> ThreadSummary:
    return ThreadSummary(
        id=f"{agent}:{SID}",
        agent=agent,
        external_id=SID,
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _term_ignoring_cli(tmp_path, name: str = "hermes") -> str:
    """SIGTERM を無視して回り続ける偽 CLI（shutdown 中の実 CLI 相当）。"""
    path = tmp_path / name
    path.write_text("#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 0.1; done\n")
    path.chmod(0o755)
    return str(path)


def _wait_dead(proc, timeout: float = 6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return proc.poll() is not None


def _kill(*procs):
    for proc in procs:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def test_pgrep_fallback_escalates_to_sigkill(tmp_path, monkeypatch):
    """追跡外の TERM 無視 CLI も、猶予後に SIGKILL されて実際に止まる。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.6)
    fake = _term_ignoring_cli(tmp_path)
    agent = subprocess.Popen([fake, "chat", "--resume", SID], start_new_session=True)
    try:
        time.sleep(0.3)
        assert agent.poll() is None
        assert ReplyDispatcher.cancel(_thread()) is True
        assert _wait_dead(agent, timeout=6.0) is True, "TERM を無視する run が止まらない"
    finally:
        _kill(agent)


def test_pgrep_escalation_leaves_bystander_alone(tmp_path, monkeypatch):
    """同じ ID を argv に含むだけのプロセスは SIGTERM も SIGKILL もされない（B75 維持）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    fake = _term_ignoring_cli(tmp_path)
    agent = subprocess.Popen([fake, "chat", "--resume", SID], start_new_session=True)
    bystander = subprocess.Popen(["/bin/sh", "-c", "trap '' TERM; sleep 30", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher.cancel(_thread()) is True
        assert _wait_dead(agent, timeout=6.0) is True
        # 猶予 + 余裕を過ぎても無関係プロセスは生きている
        time.sleep(1.2)
        assert bystander.poll() is None, "unrelated shell holding the session id was killed"
    finally:
        _kill(agent, bystander)


def test_escalation_only_targets_signaled_agent_pids(tmp_path, monkeypatch):
    """escalation に渡るのは「cmdline が agent と判定されて SIGTERM を送った」pid だけ。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)  # 実際には殺さない
    calls: list[tuple[str, int, str, str]] = []
    monkeypatch.setattr(
        ReplyDispatcher,
        "_schedule_adopted_kill",
        lambda tid, pid, agent, ext: calls.append((tid, pid, agent, ext)),
    )
    fake = _term_ignoring_cli(tmp_path)
    agent = subprocess.Popen([fake, "chat", "--resume", SID], start_new_session=True)
    bystander = subprocess.Popen(["/bin/sh", "-c", "sleep 30", SID])
    try:
        time.sleep(0.3)
        assert ReplyDispatcher.cancel(_thread()) is True
        time.sleep(0.2)
        pids = [pid for _, pid, _, _ in calls]
        assert pids == [agent.pid], f"escalation targets {pids}, expected only the agent"
        assert calls[0] == (_thread().id, agent.pid, "hermes", SID)
    finally:
        _kill(agent, bystander)
