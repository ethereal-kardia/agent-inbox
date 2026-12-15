"""B203 (継続モード/N1-N2): active_runs.start_ticks が壊れた1行で起動時 adopt が全滅する。

B197 は pid が非数値の行だけを読み飛ばしていたが、生きた pid の行で start_ticks が
非数値だと `int(stored_ticks)` が ValueError を投げ、adopt_persisted_runs ごと落ちる。
lifespan は adopted_ok=False で以降の watch / recover_stale を飛ばすため、
再起動前のキュー(N2)が永久に dispatch されず、残りの adopted run の完了通知(N1)も落ちる。
"""

import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_runtime(tmp_path, monkeypatch):
    db = str(tmp_path / "bridge_state.db")
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", db)
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._last_runs.clear()
    yield
    RunQueue.reset()
    ReplyDispatcher._store = None
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._last_runs.clear()


def _thread(thread_id: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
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
        exec_policy="yolo",
    )


def _insert_active(db_path: str, thread_id: str, pid, started_at: float, start_ticks) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO active_runs (thread_id, pid, started_at, agent, start_ticks) "
            "VALUES (?, ?, ?, 'hermes', ?)",
            (thread_id, pid, started_at, start_ticks),
        )


def test_parse_start_ticks_tolerates_corrupt_values():
    from agent_inbox_bridge.adapters import _parse_start_ticks

    assert _parse_start_ticks(None) is None
    assert _parse_start_ticks(True) is None
    assert _parse_start_ticks("oops") is None
    assert _parse_start_ticks(12345) == 12345
    assert _parse_start_ticks("12345") == 12345


def test_adopt_survives_corrupt_start_ticks_and_processes_rest():
    """start_ticks が壊れた生きた行があっても adopt は落ちず、後続の行も採用する。"""
    store = StateStore()
    ReplyDispatcher.attach_store(store)
    now = time.time()
    _insert_active(store.db_path, "hermes:badticks", os.getpid(), now, "oops")
    _insert_active(store.db_path, "hermes:alive", os.getpid(), now, None)

    adopted = ReplyDispatcher.adopt_persisted_runs(store)  # 旧コードでは ValueError

    ids = [r["thread_id"] for r in adopted]
    assert ids == ["hermes:badticks", "hermes:alive"]
    assert ReplyDispatcher.adopted_pid("hermes:badticks") == os.getpid()
    assert ReplyDispatcher.adopted_pid("hermes:alive") == os.getpid()
    # 壊れた start_ticks は現在の値へ自己修復される（次回起動で同一性検証できる）
    with sqlite3.connect(store.db_path) as conn:
        row = conn.execute(
            "SELECT start_ticks, typeof(start_ticks) FROM active_runs WHERE thread_id='hermes:badticks'"
        ).fetchone()
    assert row is not None and row[1] == "integer" and row[0] is not None


def test_adopt_created_row_survives_corrupt_start_ticks():
    """対応付け前の作成 run 行でも start_ticks が壊れていれば落ちずに追跡へ戻す。"""
    store = StateStore()
    ReplyDispatcher.attach_store(store)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
    try:
        row_thread_id = f"{ReplyDispatcher.CREATED_ROW_PREFIX}{proc.pid}"
        _insert_active(store.db_path, row_thread_id, proc.pid, time.time(), "oops")

        adopted = ReplyDispatcher.adopt_persisted_runs(store)  # 旧コードでは ValueError

        assert adopted == []
        with ReplyDispatcher._lock:
            assert proc.pid in ReplyDispatcher._created_runs
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_restart_queue_recovery_not_blocked_by_corrupt_start_ticks():
    """壊れた行が混じっても adopt が通り、キュー項目の復元先が壊れない（attach まで到達）。"""
    store = StateStore()
    thread = _thread("hermes:h1")
    store.add_run_queue_item(
        item_id="item-1",
        thread_id=thread.id,
        message="queued-before-restart",
        created_at=time.time(),
        thread_json=json.dumps(thread.model_dump(mode="json"), ensure_ascii=False),
    )
    _insert_active(store.db_path, "hermes:badticks", os.getpid(), time.time(), "oops")

    ReplyDispatcher.attach_store(store)
    adopted = ReplyDispatcher.adopt_persisted_runs(store)  # 旧コードでは例外で以降が止まる
    loaded = RunQueue.attach(store)

    assert [r["thread_id"] for r in adopted] == ["hermes:badticks"]
    assert loaded == 1
    assert RunQueue.items("hermes:h1")[0]["message"] == "queued-before-restart"
