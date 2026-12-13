"""B70: 同一スレッドの連続 run を完了通知の差分APIから全件拾えることを固定する。

前提の実測（修正前）: 実DBコピーの隔離bridge(:8766)で reply→queue→queue と3本走らせると
argv の起動は3回だが `GET /runs?finished_only=true&since=<t0>` は **total=1**（最後の1件だけ）。
`finished_runs()` が `_last_runs`（スレッドごとの最新1件）しか見ていなかったため、
キューで積んだ中間の完了が通知対象から永久に落ちていた。
"""

import math
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:h1"


@pytest.fixture(autouse=True)
def _clean_dispatcher(client, tmp_path):  # noqa: F811 - client を先に初期化するため依存させる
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


def _epoch(iso: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(iso).timestamp()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _fake_agent(tmp_path, name: str) -> str:
    fake = tmp_path / f"{name}.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> \"{tmp_path}/argv-{name}.log\"\n"
        "sleep 0.3\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(fake)


def _run_three(client, tmp_path, monkeypatch) -> float:
    """reply + queue x2 で同一スレッドを3本走らせ、開始 epoch(t0) を返す。"""
    headers = _get_auth_headers(client)
    monkeypatch.setenv("HERMES_BIN", _fake_agent(tmp_path, "hist"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    t0 = time.time()
    r = client.post(f"/api/v1/threads/{THREAD_ID}/reply", headers=headers, json={"message": "m1"})
    assert r.status_code == 202, r.text
    for msg in ("m2", "m3"):
        r = client.post(f"/api/v1/threads/{THREAD_ID}/queue", headers=headers, json={"message": msg})
        assert r.status_code == 202, r.text
        assert r.json()["status"] in ("queued", "dispatched")
    _wait_total(client, headers, t0, 3)
    return t0


def _wait_total(client, headers, since: float, expected: int, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        r = client.get(
            "/api/v1/runs",
            headers=headers,
            params={"finished_only": "true", "since": repr(since), "tail": 0},
        )
        assert r.status_code == 200
        body = r.json()
        if body["total"] >= expected:
            return body
        time.sleep(0.1)
    return body


def test_queued_runs_all_appear_in_finished_runs(client, tmp_path, monkeypatch):
    t0 = _run_three(client, tmp_path, monkeypatch)

    rows = ReplyDispatcher.finished_runs(since=t0, tail_lines=0)
    assert len(rows) == 3
    assert {r["thread_id"] for r in rows} == {THREAD_ID}
    finished = [r["finished_at"] for r in rows]
    assert len(set(finished)) == 3
    # 新しい順に並ぶ
    assert finished == sorted(finished, reverse=True)
    assert all(r["exit_code"] == 0 and r["running"] is False for r in rows)


def test_finished_runs_api_returns_all_queued_completions(client, tmp_path, monkeypatch):
    t0 = _run_three(client, tmp_path, monkeypatch)
    headers = _get_auth_headers(client)

    body = _wait_total(client, headers, t0, 3)
    assert body["total"] == 3
    assert all(r["thread_id"] == THREAD_ID for r in body["runs"])

    # 最後の1件の finished_at を watermark にすると再通知対象は 0 件。
    # Android はミリ秒単位の watermark を送るので、ISO→float の丸めで since が
    # finished_at をわずかに下回らないよう ms に切り上げる（境界は排他）。
    watermark = body["runs"][0]["finished_at"]
    epoch = math.ceil(_epoch(watermark) * 1000) / 1000
    after = client.get(
        "/api/v1/runs",
        headers=headers,
        params={"finished_only": "true", "since": repr(epoch), "tail": 0},
    )
    assert after.status_code == 200
    assert after.json()["total"] == 0


def test_middle_completion_is_notified_when_since_is_earlier(client, tmp_path, monkeypatch):
    t0 = _run_three(client, tmp_path, monkeypatch)
    rows = ReplyDispatcher.finished_runs(since=t0, tail_lines=0)
    assert len(rows) == 3

    middle = rows[1]["finished_at"]
    epoch = math.ceil(_epoch(middle) * 1000) / 1000
    newer = ReplyDispatcher.finished_runs(since=epoch, tail_lines=0)
    assert len(newer) == 1
    assert newer[0]["finished_at"] == rows[0]["finished_at"]


def test_history_survives_restart(client, tmp_path, monkeypatch):
    t0 = _run_three(client, tmp_path, monkeypatch)

    # bridge 再起動の再現: メモリを捨てて同じ DB から attach し直す
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    ReplyDispatcher.attach_store(_store())

    rows = ReplyDispatcher.finished_runs(tail_lines=0)
    assert len(rows) == 3  # attach を重ねても重複しない
    assert {r["thread_id"] for r in rows} == {THREAD_ID}

    headers = _get_auth_headers(client)
    body = _wait_total(client, headers, t0, 3)
    assert body["total"] == 3
    # /threads/{id}/run は従来どおり「最新1件」
    run = client.get(f"/api/v1/threads/{THREAD_ID}/run", headers=headers).json()
    assert run["running"] is False
    assert run["finished_at"] == rows[0]["finished_at"]


def test_history_is_pruned_per_thread():
    store = _store()
    store.delete_finished_run_history()
    base = 1_700_000_000.0
    for i in range(25):
        store.set_finished_run_history(
            thread_id="hermes:prune",
            agent="hermes",
            pid=100 + i,
            started_at=base + i,
            finished_at=base + i + 0.5,
            exit_code=0,
            log_path=f"/tmp/prune-{i}.log",
            cwd="/tmp",
        )
    rows = store.list_finished_run_history(thread_id="hermes:prune", limit=100)
    assert len(rows) == StateStore.FINISHED_HISTORY_PER_THREAD == 20
    finished = [r["finished_at"] for r in rows]
    assert finished == sorted(finished, reverse=True)
    assert finished[0] == base + 24.5  # 最新は残る
    assert base + 0.5 not in finished  # 古いものは落ちる

    # 冪等: 同じ (thread_id, finished_at) を入れ直しても増えない
    store.set_finished_run_history(
        thread_id="hermes:prune",
        agent="hermes",
        pid=999,
        started_at=base + 24,
        finished_at=base + 24.5,
        exit_code=3,
        log_path="/tmp/prune-replace.log",
        cwd="/tmp",
    )
    rows = store.list_finished_run_history(thread_id="hermes:prune", limit=100)
    assert len(rows) == 20
    assert rows[0]["exit_code"] == 3
    assert rows[0]["log_path"] == "/tmp/prune-replace.log"
