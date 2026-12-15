"""B209: finished_runs / finished_run_history の壊れた時刻値で完了通知APIが落ちる。

B197/B206 は pid/exit_code/started_at の非数値を読み飛ばしたが、
`RunRecord.restore()` は finished_at / started_at を素の `float()` で読み、
`to_dict()` は `datetime.fromtimestamp()` を無防備に呼んでいた。float() が通る
非有限値（nan/inf）や datetime の範囲外（1e30）が1行でも入ると:

- `GET /api/v1/runs?finished_only=true`（完了通知の差分API, N1）が 500
- `GET /api/v1/threads/{id}/run` が 500
- Android の RunWatchWorker は Result.retry() を繰り返し完了通知が永久に来ない

修正: restore で finished_at を検証（不正なら行をスキップ）、started_at は
`_parse_started_at()`（datetime 範囲も検証）でフォールバックする。
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (  # noqa: E402
    ReplyDispatcher,
    _parse_started_at,
)
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:corrupt-times"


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


def _insert_history(store: StateStore, thread_id: str, started_at, finished_at, exit_code=0):
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO finished_run_history "
            "(thread_id, finished_at, agent, pid, started_at, exit_code, log_path, cwd) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (thread_id, finished_at, "hermes", 4242, started_at, exit_code, "/tmp/x.log", "/tmp"),
        )


def _insert_finished(store: StateStore, thread_id: str, started_at, finished_at, exit_code=0):
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO finished_runs "
            "(thread_id, agent, pid, started_at, finished_at, exit_code, log_path, cwd) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (thread_id, "hermes", 4242, started_at, finished_at, exit_code, "/tmp/x.log", "/tmp"),
        )


def test_parse_started_at_rejects_datetime_out_of_range():
    now = 1234.5
    assert _parse_started_at(1e30, now) == now
    assert _parse_started_at(-1e30, now) == now
    assert _parse_started_at("1e30", now) == now


def test_finished_runs_list_survives_nan_started_at_in_history(store):
    now = time.time()
    _insert_history(store, TID, "nan", now - 5.0)
    ReplyDispatcher.attach_store(store)

    rows = ReplyDispatcher.finished_runs(since=None, tail_lines=0)
    picked = [r for r in rows if r["thread_id"] == TID]
    assert len(picked) == 1
    assert picked[0]["started_at"]
    assert picked[0]["finished_at"]


def test_finished_runs_list_survives_huge_started_at_in_history(store):
    now = time.time()
    _insert_history(store, TID, 1e30, now - 5.0)
    ReplyDispatcher.attach_store(store)

    rows = ReplyDispatcher.finished_runs(since=None, tail_lines=0)
    picked = [r for r in rows if r["thread_id"] == TID]
    assert len(picked) == 1
    assert picked[0]["started_at"]


def test_run_status_survives_huge_started_at_from_finished_runs(store):
    now = time.time()
    _insert_finished(store, TID, 1e30, now - 5.0, exit_code=0)
    ReplyDispatcher.attach_store(store)

    status = ReplyDispatcher.run_status(TID, tail_lines=0)
    assert status is not None
    assert status["running"] is False
    assert status["started_at"]
    assert status["finished_at"]


def test_finished_runs_skips_nonfinite_finished_at_in_history(store):
    now = time.time()
    _insert_history(store, TID, now - 5.0, "nan")
    _insert_history(store, TID + "2", now - 4.0, "inf")
    ReplyDispatcher.attach_store(store)

    rows = ReplyDispatcher.finished_runs(since=None, tail_lines=0)
    assert [r["thread_id"] for r in rows if r["thread_id"] in (TID, TID + "2")] == []


def test_runs_api_survives_corrupt_times(client):
    """/runs?finished_only=true と /threads/{id}/run が 500 にならない（N1）。"""
    from test_bridge import _get_auth_headers  # noqa: E402

    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    now = time.time()
    _insert_history(store, TID, "nan", now - 5.0)
    _insert_finished(store, TID, 1e30, now - 5.0)
    _reset_memory()
    ReplyDispatcher.attach_store(store)
    headers = _get_auth_headers(client)
    try:
        r = client.get(
            "/api/v1/runs",
            headers=headers,
            params={"finished_only": "true", "tail": 0},
        )
        assert r.status_code == 200, r.text
        r2 = client.get(
            f"/api/v1/threads/{TID}/run",
            headers=headers,
            params={"tail": 0},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["started_at"]
    finally:
        _reset_memory()
