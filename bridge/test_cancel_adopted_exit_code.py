"""B167: adopted run を cancel した時の終了コードが None のまま（通知が「完了」になる）。

bridge 再起動で引き継いだ adopted run は `record_adopted_exit()` が exit_code=None で
記録する（spawn していないので取れない、が元の設計）。しかし cancel で止めた場合は
「誰が・どう止めたか」を bridge 自身が知っている（SIGTERM を送った）。None のままだと
Android の `notificationKind()` は exit_code 無し＝FINISHED と判定し、ユーザーが停止
ボタンを押した直後に「完了」通知が出る（実行カードも失敗/中断ではなく完了表示）。
`-15` を記録すれば `isInterruptedExit()` に乗り「中断」になる。

自然終了（cancel していない adopted run）の exit_code は従来どおり None のままにする
（取れないものを推測しない）。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

SID = "adopt167sid"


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
    ReplyDispatcher._cancelling_pid.clear()
    ReplyDispatcher._adopted_exit_recorded.clear()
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
    path = tmp_path / "hermes"
    path.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n")
    path.chmod(0o755)
    return str(path)


def _adopt(tmp_path, thread: ThreadSummary, argv: list):
    """再起動後に adopt される状態（active_runs 行 + 生存プロセス）を作る。"""
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    proc = subprocess.Popen(argv, start_new_session=True)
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


def _wait_finished_record(thread_id: str, timeout: float = 8.0):
    """終了記録が `_last_runs` に載るまで待つ（watcher か is_running 経由）。"""
    end = time.time() + timeout
    while time.time() < end:
        ReplyDispatcher.is_running(thread_id)
        record = ReplyDispatcher._last_runs.get(thread_id)
        if record is not None and record.finished_at is not None:
            return record
        time.sleep(0.05)
    return ReplyDispatcher._last_runs.get(thread_id)


def _kill(proc):
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=3)
    except Exception:
        pass


def test_cancel_adopted_records_sigterm_exit_code(tmp_path, monkeypatch):
    """cancel で止めた adopted run は exit_code=-15 で記録される（通知が「中断」になる）。"""
    bin_path = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", bin_path)
    thread = _thread()
    proc = None
    try:
        store, proc = _adopt(tmp_path, thread, [bin_path, "chat", "--resume", SID])
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait_dead(proc) is True
        record = _wait_finished_record(thread.id)
        assert record is not None and record.finished_at is not None
        assert record.exit_code == -15

        # 通知の差分取得（/runs?finished_only=true）にも -15 が乗る
        rows = ReplyDispatcher.finished_runs(since=0.0, tail_lines=0)
        hit = [r for r in rows if r.get("thread_id") == thread.id]
        assert hit and hit[0].get("exit_code") == -15
        # 履歴テーブルにも -15 が永続化される
        hist = [r for r in store.list_finished_run_history(limit=50) if r["thread_id"] == thread.id]
        assert hist and hist[0]["exit_code"] == -15
    finally:
        if proc is not None:
            _kill(proc)


def _wait_watcher_record(thread_id: str, timeout: float = 8.0):
    """watcher 経路だけで終了記録が載り、後始末まで終わるのを待つ（is_running を呼ばない）。

    記録直後〜フラグ clear の間は `record_adopted_exit` の DB 書き込みで数 ms 空くので、
    「記録が載った」だけで判定せずフラグが消えるまで待つ。
    """
    end = time.time() + timeout
    while time.time() < end:
        record = ReplyDispatcher._last_runs.get(thread_id)
        if (
            record is not None
            and record.finished_at is not None
            and thread_id not in ReplyDispatcher._cancelling_pid
        ):
            return record
        time.sleep(0.05)
    return ReplyDispatcher._last_runs.get(thread_id)


def test_watcher_clears_cancelling_flag_after_recording(tmp_path, monkeypatch):
    """B168: watcher 経路の終了記録後に「中断中」フラグが残らない。

    修正前: watcher が record_adopted_exit を済ませても `_cancelling_pid` /
    `_cancelling` がスレッドに残り続けた（is_running 経路だけが clear していた非対称）。
    """
    bin_path = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", bin_path)
    thread = _thread()
    proc = None
    try:
        _, proc = _adopt(tmp_path, thread, [bin_path, "chat", "--resume", SID])
        # boot（lifespan）と同じく、on_exit 無しの watcher を張る
        ReplyDispatcher.watch_adopted_run(thread.id, proc.pid)
        assert ReplyDispatcher.cancel(thread) is True
        assert ReplyDispatcher._cancelling_pid.get(thread.id) == proc.pid  # cancel 直後は立つ
        assert _wait_dead(proc) is True
        record = _wait_watcher_record(thread.id)
        assert record is not None and record.finished_at is not None
        assert record.exit_code == -15
        assert thread.id not in ReplyDispatcher._cancelling_pid
        assert thread.id not in ReplyDispatcher._cancelling
    finally:
        if proc is not None:
            _kill(proc)


def test_adopted_run_without_cancel_keeps_null_exit_code(tmp_path, monkeypatch):
    """cancel していない adopted run の exit_code は推測せず None のまま。"""
    bin_path = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", bin_path)
    thread = _thread()
    proc = None
    try:
        _, proc = _adopt(tmp_path, thread, [bin_path, "chat", "--resume", SID])
        proc.kill()  # 外部要因で死亡（cancel 経由ではない）
        proc.wait(timeout=3)
        record = _wait_finished_record(thread.id)
        assert record is not None and record.finished_at is not None
        assert record.exit_code is None
    finally:
        if proc is not None:
            _kill(proc)
