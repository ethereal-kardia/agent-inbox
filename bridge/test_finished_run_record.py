"""B94: run の終了記録が「後から載った別 run」に食われて完了通知(N1)が落ちる。

バグ（実測）: `_reap()` はプロセス終了後にロックを取ってから `cls._runs[thread.id]` を
引き直し、「その thread の record が自分（proc）か」を確認していた。一方 `is_running()` は
poll() が終わった proc を `_active_procs` から即座に外すため、終了直後〜reaper がロックを
取るまでの間（log の close や temp query file の unlink はロックの前）に `/reply`・`/queue`
が入ると、同じスレッドへ新しい run が dispatch され `_runs[thread.id]` が置き換わる。
その状態で動き出した古い reaper は `record.proc is proc` が False になり、
`finished_runs` / `finished_run_history` のどちらにも記録せずに終わる
→ `GET /runs?finished_only=true&since=` に載らず、スマホの完了通知が永久に落ちる。

この再現は reaper のロック前処理（unlink）で止めて window を確定的に作る。
"""

import os
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app  # noqa: E402

from agent_inbox_bridge import adapters  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(scope="function")
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(tmp_path / "missing_brain"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    yield TestClient(app)
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _auth_headers(client: TestClient) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    jwt_token = client.post("/api/v1/pair/exchange", json={"pair_token": tok}).json()[
        "access_token"
    ]
    return {"Authorization": f"Bearer {jwt_token}"}


def _thread(thread_id: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _fake_agent(tmp_path, sleep_seconds: float):
    fake = tmp_path / "fake-hermes.sh"
    fake.write_text("#!/usr/bin/env bash\nsleep %s\n" % sleep_seconds, encoding="utf-8")
    fake.chmod(0o755)
    return fake


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _hold_reaper_before_lock(monkeypatch):
    """reaper のロック前処理（temp query file の unlink）で一度だけ止める。"""
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    real_unlink = os.unlink

    def slow_unlink(path, *args, **kwargs):
        if "agent_inbox_reply_" in str(path) and calls["n"] == 0:
            calls["n"] += 1
            entered.set()
            release.wait(timeout=15)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(adapters.os, "unlink", slow_unlink)
    return entered, release


def _history_pids(store: StateStore, thread_id: str = "hermes:h1"):
    return sorted(
        int(row["pid"]) for row in store.list_finished_run_history(thread_id=thread_id)
    )


def test_finished_run_survives_slot_replacement(client, tmp_path, monkeypatch):
    """終了直後に同じスレッドへ次の run が載っても、先の run の完了が記録される。"""
    tid = "hermes:h1"
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 0.2)))
    store = _store()
    entered, release = _hold_reaper_before_lock(monkeypatch)

    pid1 = ReplyDispatcher.dispatch(_thread(tid), "first")
    assert entered.wait(10), "reaper never reached the pre-lock cleanup"
    # ここが実運用の window: プロセスは終了済みだが reaper はまだロックを取っていない。
    # アプリのポーリング（/threads/{id}/run など）が is_running を呼ぶと _active_procs が外れ、
    # その後の返信が同じスレッドへ新しい run を載せる。
    assert ReplyDispatcher.is_running(tid) is False
    pid2 = ReplyDispatcher.dispatch(_thread(tid), "second")
    assert pid2 != pid1
    release.set()

    assert _wait_until(lambda: not ReplyDispatcher.is_running(tid))
    # 2本目は通常どおり記録される
    assert _wait_until(lambda: pid2 in _history_pids(store)), _history_pids(store)
    # 1本目も「終了 run」として残る（N1 通知の根拠）
    assert pid1 in _history_pids(store), (
        "run pid %s finished but was dropped from finished history: %s"
        % (pid1, _history_pids(store))
    )
    api = client.get(
        "/api/v1/runs?finished_only=true&since=0", headers=_auth_headers(client)
    ).json()
    assert {run["pid"] for run in api["runs"]} >= {pid1, pid2}


def test_late_reap_does_not_regress_latest_finished_run(client, tmp_path, monkeypatch):
    """先の run の遅れて届いた終了記録が、より新しい終了 run の行を上書きしない。"""
    tid = "hermes:h1"
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 0.15)))
    store = _store()
    entered, release = _hold_reaper_before_lock(monkeypatch)

    pid1 = ReplyDispatcher.dispatch(_thread(tid), "first")
    assert entered.wait(10)
    assert ReplyDispatcher.is_running(tid) is False
    pid2 = ReplyDispatcher.dispatch(_thread(tid), "second")
    # 2本目が終わって（＝より新しい終了 run として記録されて）から 1本目の reaper を解放する
    assert _wait_until(lambda: any(r["pid"] == pid2 for r in store.list_finished_runs()))
    release.set()

    assert _wait_until(lambda: pid1 in _history_pids(store)), _history_pids(store)
    latest = store.list_finished_runs()
    assert [r["pid"] for r in latest] == [pid2], latest
    assert ReplyDispatcher.run_status(tid)["pid"] == pid2


def test_normal_reap_records_latest_and_state(client, tmp_path, monkeypatch):
    """通常経路（置き換えなし）は従来どおり: 終了記録・_last_runs・_runs 掃除。"""
    tid = "hermes:h1"
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 0.1)))
    store = _store()

    pid = ReplyDispatcher.dispatch(_thread(tid), "only")
    assert _wait_until(lambda: ReplyDispatcher.run_status(tid) is not None and not ReplyDispatcher.is_running(tid))
    assert _wait_until(lambda: pid in _history_pids(store)), _history_pids(store)

    status = ReplyDispatcher.run_status(tid)
    assert status["pid"] == pid
    assert status["running"] is False
    assert status["exit_code"] == 0
    assert [r["pid"] for r in store.list_finished_runs()] == [pid]
    assert ReplyDispatcher._runs.get(tid) is None
    # is_running を何度叩いても履歴は増えない（冪等）
    for _ in range(3):
        ReplyDispatcher.is_running(tid)
    assert _history_pids(store) == [pid]
