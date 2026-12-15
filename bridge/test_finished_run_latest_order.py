"""B178: 終了 run の「最新1行」(finished_runs) を古い遅延書き込みで巻き戻さない。

`/threads/{id}/run` と再起動時の `_last_runs` 復元は finished_runs の1行だけを見る。
B94 はメモリ上の `_last_runs` を新しい run で巻き戻さないよう守ったが、sqlite への
書き込みは `_last_runs` のチェック後・ロック外で行っていたため、古い run の reaper が
遅れて書くと新しい run の最新行を上書きしていた（＝再起動後に古い run の状態が出る）。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean(client, tmp_path):  # noqa: F811
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    yield
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
    ReplyDispatcher._adopted.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _fake_agent(tmp_path, name: str, exit_code: int, sleep: float) -> str:
    fake = tmp_path / f"{name}.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"sleep {sleep}\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(fake)


def _latest_row(thread_id: str = "hermes:h1") -> dict | None:
    rows = [r for r in _store().list_finished_runs() if r["thread_id"] == thread_id]
    return rows[0] if rows else None


def _wait_finished(thread_id: str = "hermes:h1", timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = ReplyDispatcher.run_status(thread_id, tail_lines=0) or {}
        if last and not last.get("running") and last.get("finished_at"):
            return last
        time.sleep(0.02)
    return last


def test_store_ignores_older_finished_run_overwrite():
    store = _store()
    store.set_finished_run(
        thread_id="hermes:order1",
        agent="hermes",
        pid=200,
        started_at=100.0,
        finished_at=200.0,
        exit_code=3,
        log_path="/tmp/new.log",
        cwd="/tmp",
    )
    # 古い run の書き込みが後から届いても最新行を巻き戻さない
    store.set_finished_run(
        thread_id="hermes:order1",
        agent="hermes",
        pid=100,
        started_at=90.0,
        finished_at=150.0,
        exit_code=0,
        log_path="/tmp/old.log",
        cwd="/tmp",
    )
    rows = [r for r in store.list_finished_runs() if r["thread_id"] == "hermes:order1"]
    assert len(rows) == 1
    assert rows[0]["pid"] == 200
    assert rows[0]["exit_code"] == 3
    assert rows[0]["finished_at"] == 200.0


def test_store_same_finished_at_stays_idempotent():
    store = _store()
    store.set_finished_run(
        thread_id="hermes:order2",
        agent="hermes",
        pid=300,
        started_at=100.0,
        finished_at=200.0,
        exit_code=0,
        log_path="/tmp/a.log",
        cwd="/tmp",
    )
    # 同じ終了時刻（同一 run の再記録）は従来どおり置換する
    store.set_finished_run(
        thread_id="hermes:order2",
        agent="hermes",
        pid=300,
        started_at=100.0,
        finished_at=200.0,
        exit_code=9,
        log_path="/tmp/a.log",
        cwd="/tmp",
    )
    rows = [r for r in store.list_finished_runs() if r["thread_id"] == "hermes:order2"]
    assert len(rows) == 1
    assert rows[0]["exit_code"] == 9


def test_late_older_reaper_write_does_not_overwrite_newer_latest(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)

    # 1本目（古い run）の永続化だけを意図的に遅らせて、
    # 「_last_runs チェック → 書込み」の間の窓を確定再現する。
    original = StateStore.set_finished_run
    state = {"first_pid": None, "delayed": False}

    def slow_first(self, *args, **kwargs):
        pid = kwargs.get("pid")
        if pid is None and len(args) >= 3:
            pid = args[2]
        if state["first_pid"] is not None and pid == state["first_pid"] and not state["delayed"]:
            state["delayed"] = True
            time.sleep(1.0)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(StateStore, "set_finished_run", slow_first)

    monkeypatch.setenv("HERMES_BIN", _fake_agent(tmp_path, "slow_a", exit_code=0, sleep=0.05))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs-a"))
    r = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "A"})
    assert r.status_code == 202, r.text
    pid_a = r.json()["pid"]
    state["first_pid"] = pid_a

    first = _wait_finished()
    assert first["pid"] == pid_a and first["running"] is False

    # 1本目の永続化が遅れている間に2本目が走って終わる
    monkeypatch.setenv("HERMES_BIN", _fake_agent(tmp_path, "fast_b", exit_code=3, sleep=0.01))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs-b"))
    r2 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "B"})
    assert r2.status_code == 202, r2.text
    pid_b = r2.json()["pid"]

    deadline = time.time() + 5.0
    row = None
    while time.time() < deadline:
        row = _latest_row()
        if row and row["pid"] == pid_b:
            break
        time.sleep(0.02)
    assert row is not None and row["pid"] == pid_b

    # 1本目の遅延書込みが終わるのを待ってから最新行を確認する
    time.sleep(1.4)
    latest = _latest_row()
    assert latest is not None
    assert latest["pid"] == pid_b, f"older run {pid_a} overwrote newer latest row: {latest}"
    assert latest["exit_code"] == 3

    # 再起動相当（メモリを捨てて attach）でも最新は新しい run
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    status = ReplyDispatcher.run_status("hermes:h1", tail_lines=0)
    assert status is not None
    assert status["pid"] == pid_b
    assert status["exit_code"] == 3
