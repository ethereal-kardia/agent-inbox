"""実行中スレッドへの POST /reply が二重 dispatch を起こさないことを固定する。

(a) 修正前の実測: 同じスレッドに /reply を連投すると、1本目の run が生きている間に
    2本目のプロセスが spawn され、_active_procs が上書きされて1本目が追跡不能になる
    （cancel しても1本目は残る）。
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402


def _fake_agent(tmp_path, capture_file, sleep_seconds=1.5):
    fake = tmp_path / "fake_single_run.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> \"{capture_file}\"\n"
        f"sleep {sleep_seconds}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake


def _spawned(capture_file) -> int:
    if not os.path.exists(capture_file):
        return 0
    return len([ln for ln in open(capture_file, encoding="utf-8").read().splitlines() if ln.strip()])


def _wait_until_idle(thread_id, timeout=6.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not ReplyDispatcher.is_running(thread_id):
            return True
        time.sleep(0.05)
    return False


def test_reply_while_running_is_rejected(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    capture_file = tmp_path / "spawns.txt"
    fake = _fake_agent(tmp_path, capture_file)
    monkeypatch.setenv("HERMES_BIN", str(fake))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    RunQueue.reset()

    r1 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "first"})
    assert r1.status_code == 202, r1.text
    time.sleep(0.2)
    assert ReplyDispatcher.is_running("hermes:h1") is True

    r2 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "second"})
    # 実DB/セッションを壊す二重起動は拒否し、キュー利用を促す
    assert r2.status_code == 409, r2.text
    detail = r2.json()["detail"].lower()
    assert "running" in detail and "queue" in detail

    time.sleep(0.3)
    assert _spawned(capture_file) == 1

    assert _wait_until_idle("hermes:h1") is True
    # run が終われば通常どおり dispatch できる
    r3 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "third"})
    assert r3.status_code == 202, r3.text
    assert _wait_until_idle("hermes:h1") is True
    assert _spawned(capture_file) == 2


def test_queue_while_running_still_works(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    capture_file = tmp_path / "queue_spawns.txt"
    fake = _fake_agent(tmp_path, capture_file, sleep_seconds=0.6)
    monkeypatch.setenv("HERMES_BIN", str(fake))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    RunQueue.reset()

    r1 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "run-1"})
    assert r1.status_code == 202, r1.text
    time.sleep(0.15)

    # 実行中は /queue に積める（拒否しない）
    rq = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "run-2"})
    assert rq.status_code == 202, rq.text
    assert rq.json()["status"] == "queued"

    # 1本目が終わると2本目が自動で走る
    deadline = time.time() + 8.0
    while time.time() < deadline and _spawned(capture_file) < 2:
        time.sleep(0.05)
    assert _spawned(capture_file) == 2
    assert _wait_until_idle("hermes:h1") is True
    RunQueue.reset()
