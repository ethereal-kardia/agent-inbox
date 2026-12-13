"""B80: adopted（再起動で引き継いだ）run の cancel が無関係な pid を殺す。

バグ（実測）: bridge が SIGKILL されて `active_runs` 行だけが残り、その pid が
再起動後に別プロセスへ再利用されると、アプリの「停止」が cmdline を確認せずに
`killpg` していた。probe では睡眠プロセスが SIGTERM で死亡（VERDICT: SCOPE-LEAK）。
B75 は pgrep フォールバックだけを直しており、adopted 分岐は素通りだった。
さらに `os.killpg(os.getpgid(pid))` は非セッションリーダーだと bridge 自身の
プロセスグループを撃ちうる（B77 の escalation には入っていた防御が無かった）。

修正後は「external_id を含む argv を持ち、argv に agent バイナリ名がある」時だけ
シグナルを送る。合わない行は stale として捨てる（thread が永久に running で
詰まって reply 409 / キュー停止になるのを防ぐ）。
"""

import os
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue, _pid_alive  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

SID = "adopt80sid"
OTHER_SID = "adopt80other"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    ReplyDispatcher._store = None
    _clear()
    RunQueue.reset()
    yield
    _clear()
    RunQueue.reset()
    ReplyDispatcher._store = None


def _clear() -> None:
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()
    ReplyDispatcher._cancelling.clear()
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()


def _thread(sid: str = SID) -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:{sid}",
        agent="hermes",
        external_id=sid,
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


def _fake_hermes(tmp_path) -> str:
    # `exec` しない: argv に hermes バイナリ名と sid を残したまま待機させる
    path = tmp_path / "hermes"
    path.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n")
    path.chmod(0o755)
    return str(path)


def _adopt(tmp_path, thread: ThreadSummary, argv: list, new_session: bool = True):
    """再起動後に adopt される状態（active_runs 行 + 生存プロセス）を作る。"""
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    proc = subprocess.Popen(argv, start_new_session=new_session)
    time.sleep(0.3)
    store.set_active_run(
        thread.id,
        proc.pid,
        time.time(),
        agent=thread.agent,
        log_path=str(tmp_path / "x.log"),
        cwd="/tmp",
    )
    ReplyDispatcher.adopt_persisted_runs(store)
    assert ReplyDispatcher.adopted_pid(thread.id) == proc.pid
    return store, proc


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
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def test_cancel_adopted_skips_unrelated_pid_and_unsticks_thread(tmp_path, capsys):
    """pid 再利用（無関係プロセス）: 殺さず、stale 行を捨ててスレッドを解く。"""
    thread = _thread()
    proc = None
    try:
        # agent でも同じ sid でもない睡眠プロセスが active_runs に載っている状態
        store, proc = _adopt(tmp_path, thread, ["sleep", "300"], new_session=True)
        adopted_pid = ReplyDispatcher.adopted_pid(thread.id)
        assert adopted_pid == proc.pid
        assert ReplyDispatcher.is_running(thread.id) is True

        cancelled = ReplyDispatcher.cancel(thread)

        assert cancelled is False
        assert proc.poll() is None, "無関係なプロセスを殺してはいけない"
        out = capsys.readouterr().out
        assert f"[cancel] skip pid {adopted_pid}" in out
        assert "cmdline is not a hermes process" in out
        # stale 行は捨てる: 永久に running で詰まらない
        assert ReplyDispatcher.adopted_pid(thread.id) is None
        assert ReplyDispatcher.is_running(thread.id) is False
        assert store.list_active_runs() == []
    finally:
        if proc is not None:
            _kill(proc)


def test_cancel_adopted_kills_real_run(tmp_path, monkeypatch):
    """本物の adopted run（argv に sid と agent 名）は従来どおり止まる。"""
    bin_path = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", bin_path)
    thread = _thread()
    proc = None
    try:
        _, proc = _adopt(tmp_path, thread, [bin_path, "chat", "--resume", SID])
        cancelled = ReplyDispatcher.cancel(thread)
        assert cancelled is True
        assert _wait_dead(proc) is True
        assert ReplyDispatcher.is_running(thread.id) is False
    finally:
        if proc is not None:
            _kill(proc)


def test_cancel_adopted_skips_process_without_agent_binary(tmp_path):
    """sid を argv に含むだけのシェルは agent 実行と見なさない（B75 と同じ基準）。"""
    thread = _thread()
    proc = None
    try:
        _, proc = _adopt(
            tmp_path,
            thread,
            ["/bin/sh", "-c", f"sleep 300  # {SID}"],
            new_session=True,
        )
        cancelled = ReplyDispatcher.cancel(thread)
        assert cancelled is False
        assert proc.poll() is None
        assert ReplyDispatcher.adopted_pid(thread.id) is None
    finally:
        if proc is not None:
            _kill(proc)


def test_cancel_adopted_skips_other_session(tmp_path, monkeypatch):
    """別セッションの agent プロセス（external_id 不一致）は殺さない。"""
    bin_path = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", bin_path)
    thread = _thread()
    proc = None
    try:
        _, proc = _adopt(tmp_path, thread, [bin_path, "chat", "--resume", OTHER_SID])
        cancelled = ReplyDispatcher.cancel(thread)
        assert cancelled is False
        assert proc.poll() is None
        assert ReplyDispatcher.adopted_pid(thread.id) is None
    finally:
        if proc is not None:
            _kill(proc)


def test_cancel_adopted_non_leader_does_not_kill_bridge_group(tmp_path):
    """非セッションリーダーの adopted pid でも killpg で bridge 自身のグループを撃たない。"""
    thread = _thread()
    bin_path = _fake_hermes(tmp_path)
    proc = None
    try:
        # start_new_session=False: この pytest と同じプロセスグループに居る
        _, proc = _adopt(
            tmp_path, thread, [bin_path, "chat", "--resume", SID], new_session=False
        )
        assert os.getsid(proc.pid) != proc.pid
        cancelled = ReplyDispatcher.cancel(thread)
        assert cancelled is True
        assert _wait_dead(proc) is True
        # テストプロセス（同じグループ）は生きている＝killpg していない
        os.kill(os.getpid(), 0)
        assert ReplyDispatcher.is_running(thread.id) is False
    finally:
        if proc is not None:
            _kill(proc)
