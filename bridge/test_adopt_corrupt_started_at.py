"""壊れた started_at 行で adopted run の通知(N1)と startup 復旧(N2)が落ちる。

B197/B199/B203 は active_runs / run_queue / start_ticks の壊れた値を読み飛ばしたが、
started_at は各消費箇所で素の `float()` 変換が残っていた。1行でも非数値だと:

- `record_adopted_exit()` が記録前に ValueError → adopted run の完了が履歴に残らず
  完了通知(N1)が永久に落ちる（active_runs 行も消えない）。
- `_adopted_record()`（`GET /runs` / `GET /threads/{id}/run`）が 500。
- 起動時の `adopt_persisted_runs()` が作成 run 行（`created:*`）で例外を投げ、
  lifespan の adopt 全体が中断してキュー(N2)復元まで到達しない。

修正: `_parse_started_at()` で非数値・非有限は観測時刻へフォールバックし、
上記4箇所をヘルパー経由にする。
"""

import os
import sqlite3
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    _parse_started_at,
    _proc_start_ticks,
)
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:corrupt-started-at"


def _reset_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        ReplyDispatcher._cancelling_pid.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._store = None


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    _reset_memory()
    st = StateStore(str(tmp_path / "bridge_state.db"))
    yield st
    _reset_memory()


def _corrupt_started_at(store: StateStore, thread_id: str, pid: int, value="oops"):
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE active_runs SET started_at = ? WHERE thread_id = ? AND pid = ?",
            (value, thread_id, int(pid)),
        )


def test_parse_started_at_rejects_bad_values():
    now = 1234.5
    assert _parse_started_at("oops", now) == now
    assert _parse_started_at(None, now) == now
    assert _parse_started_at(True, now) == now
    assert _parse_started_at("nan", now) == now
    assert _parse_started_at(float("inf"), now) == now
    assert _parse_started_at("1234.25", 0.0) == pytest.approx(1234.25)
    assert _parse_started_at(99, 0.0) == pytest.approx(99.0)


def test_adopted_exit_records_notification_with_corrupt_started_at(store):
    """壊れた started_at でも is_running 経由の終了観測が履歴に残る（N1）。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        store.set_active_run(
            TID,
            proc.pid,
            time.time() - 5.0,
            agent="hermes",
            log_path="/tmp/agent-inbox-replies/x.log",
            cwd="/tmp",
            start_ticks=_proc_start_ticks(proc.pid),
        )
        _corrupt_started_at(store, TID, proc.pid)
        ReplyDispatcher.attach_store(store)
        ReplyDispatcher.adopt_persisted_runs(store)
        assert ReplyDispatcher.adopted_pid(TID) == proc.pid

        proc.kill()
        proc.wait()
        assert ReplyDispatcher.is_running(TID) is False

        rows = [
            r for r in store.list_finished_run_history(limit=50)
            if r["thread_id"] == TID
        ]
        assert rows, "adopted run の終了が履歴に残らない（N1 通知が落ちる）"
        assert rows[0]["agent"] == "hermes"
        assert rows[0]["started_at"] is not None
        assert store.list_active_runs() == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_run_status_survives_corrupt_started_at(store):
    """adopted run の /runs・/threads/{id}/run が 500 にならない。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        store.set_active_run(
            TID,
            proc.pid,
            time.time() - 5.0,
            agent="hermes",
            log_path="/tmp/agent-inbox-replies/x.log",
            cwd="/tmp",
            start_ticks=_proc_start_ticks(proc.pid),
        )
        _corrupt_started_at(store, TID, proc.pid)
        ReplyDispatcher.attach_store(store)
        ReplyDispatcher.adopt_persisted_runs(store)

        status = ReplyDispatcher.run_status(TID, tail_lines=0)
        assert status is not None
        assert status["running"] is True
        assert status["started_at"]
        # 一覧（GET /runs）も同じヘルパーを通る
        active = ReplyDispatcher.active_runs(tail_lines=0)
        assert [r["thread_id"] for r in active] == [TID]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_startup_adopt_survives_corrupt_started_at_on_created_row(store):
    """起動時 adopt が壊れた created:* 行で止まらず、後続行も処理する（N2）。"""
    dead = subprocess.Popen(["true"])
    dead.wait()
    created_id = f"created:{dead.pid}"
    store.set_active_run(created_id, dead.pid, time.time() - 3.0, agent="hermes")
    _corrupt_started_at(store, created_id, dead.pid)

    live = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        store.set_active_run(
            TID,
            live.pid,
            time.time() - 3.0,
            agent="hermes",
            start_ticks=_proc_start_ticks(live.pid),
        )
        ReplyDispatcher.attach_store(store)
        adopted = ReplyDispatcher.adopt_persisted_runs(store)
        assert [r["thread_id"] for r in adopted] == [TID]
        assert ReplyDispatcher.adopted_pid(TID) == live.pid
    finally:
        if live.poll() is None:
            live.kill()
            live.wait()
