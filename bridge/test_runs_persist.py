"""B68: 直近終了 run の sqlite 永続化（bridge 再起動後も完了通知が落ちない）。

前提の実測（修正前）: 隔離bridge(:8766, DBコピー) で reply→終了後
`GET /runs?finished_only=true&since=<t>` は total=1 を返すが、bridge を再起動すると
total=0 になった。`_last_runs` がメモリのみだったため、Android の通知ワーカー
（watermark 以降だけを差分取得する）は再起動前の完了を永久に拾えない。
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
def _clean_dispatcher(client, tmp_path):  # noqa: F811 - client を先に初期化するため依存させる
    RunQueue.reset()
    _clear_memory()
    # TestClient は lifespan を回さないため、実サービスの起動時と同じ attach を再現する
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


def _fake_agent(tmp_path, name: str, exit_code: int = 0) -> str:
    fake = tmp_path / f"{name}.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> \"{tmp_path}/argv-{name}.log\"\n"
        "sleep 0.3\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(fake)


def _wait_finished(thread_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = ReplyDispatcher.run_status(thread_id, tail_lines=0) or {}
        if last and not last.get("running") and last.get("finished_at"):
            return last
        time.sleep(0.05)
    return last


def _wait_persisted(thread_id: str, timeout: float = 10.0) -> list[dict]:
    deadline = time.time() + timeout
    rows: list[dict] = []
    while time.time() < deadline:
        rows = [r for r in _store().list_finished_runs() if r["thread_id"] == thread_id]
        if rows:
            return rows
        time.sleep(0.05)
    return rows


def _run_once(client, monkeypatch, tmp_path, name: str, exit_code: int = 0) -> dict:
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", _fake_agent(tmp_path, name, exit_code))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / f"logs-{name}"))
    r = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": name})
    assert r.status_code == 202, r.text
    return _wait_finished("hermes:h1")


def test_finished_run_is_persisted(client, tmp_path, monkeypatch):
    final = _run_once(client, monkeypatch, tmp_path, "ok", exit_code=0)
    assert final["exit_code"] == 0
    rows = _wait_persisted("hermes:h1")
    assert len(rows) == 1
    row = rows[0]
    assert row["agent"] == "hermes"
    assert row["exit_code"] == 0
    assert row["started_at"] is not None and row["finished_at"] >= row["started_at"]
    assert row["log_path"]


def test_finished_runs_survive_restart(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    _run_once(client, monkeypatch, tmp_path, "restart", exit_code=0)
    _wait_persisted("hermes:h1")

    # bridge 再起動の再現: メモリ状態を捨て、同じ DB から attach し直す
    _clear_memory()
    # B70: 履歴は DB が正なので、メモリを捨てても finished_runs() は DB から3件返せる
    ReplyDispatcher.attach_store(_store())
    ReplyDispatcher.attach_store(_store())
    ReplyDispatcher.adopt_persisted_runs(_store())

    restored = ReplyDispatcher.finished_runs()
    assert len(restored) == 1
    assert restored[0]["thread_id"] == "hermes:h1"

    r = client.get(
        "/api/v1/runs",
        headers=headers,
        params={"finished_only": "true", "since": 0, "tail": 0},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["runs"][0]["thread_id"] == "hermes:h1"
    assert body["runs"][0]["exit_code"] == 0
    assert body["runs"][0]["running"] is False

    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is False
    assert run["exit_code"] == 0
    assert run["finished_at"] is not None
    assert run["started_at"] is not None


def test_restored_run_respects_watermark(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    final = _run_once(client, monkeypatch, tmp_path, "watermark", exit_code=0)
    rows = _wait_persisted("hermes:h1")
    finished_ts = rows[0]["finished_at"]
    assert final["finished_at"]

    _clear_memory()
    ReplyDispatcher.attach_store(_store())

    # 通知済み watermark（= finished_at）以降だけを見る Android を再現 → 再通知しない
    after = client.get(
        "/api/v1/runs",
        headers=headers,
        params={"finished_only": "true", "since": repr(finished_ts), "tail": 0},
    )
    assert after.status_code == 200
    assert after.json()["total"] == 0


def test_new_run_replaces_finished_row(client, tmp_path, monkeypatch):
    _run_once(client, monkeypatch, tmp_path, "first", exit_code=0)
    _wait_persisted("hermes:h1")
    _run_once(client, monkeypatch, tmp_path, "second", exit_code=3)
    rows = _wait_persisted("hermes:h1")
    assert len(rows) == 1  # スレッドごとに直近1行（メモリ _last_runs と同じ意味）
    deadline = time.time() + 5
    while time.time() < deadline and rows[0]["exit_code"] != 3:
        time.sleep(0.05)
        rows = [r for r in _store().list_finished_runs() if r["thread_id"] == "hermes:h1"]
    assert rows[0]["exit_code"] == 3


def test_no_finished_row_means_no_run_status(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    _clear_memory()
    ReplyDispatcher.attach_store(_store())

    assert ReplyDispatcher.finished_runs() == []
    run = client.get("/api/v1/threads/hermes:h1/run", headers=headers).json()
    assert run["running"] is False
    assert run["finished_at"] is None
    assert run["exit_code"] is None
