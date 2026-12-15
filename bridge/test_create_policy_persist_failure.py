"""B162: 作成時の exec_policy を保存できない時に fail-open せず 503 で止める。

修正前の穴（N3）:
  POST /api/v1/threads で readonly/standard を指定すると、CLI を spawn した後に
  `add_pending_exec_policy()` で pending を保存する。ここが例外（sqlite の
  OperationalError 等）を投げると未処理の 500 になり、作成 run はそのまま走り続ける。
  pending が保存されていないので、そのスレッドは既定の yolo として何度でも
  フル権限で返信できる（ユーザーが指定した制限が黙って消える）。
"""

import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

FAKE_HERMES = "#!/usr/bin/env bash\necho \"$$\" > \"$FAKE_PID_FILE\"\nsleep 5\n"


@pytest.fixture(autouse=True)
def _fake_hermes(client, tmp_path):  # noqa: F811 - client を先に初期化する
    RunQueue.reset()
    ReplyDispatcher.attach_store(StateStore())
    fake = tmp_path / "fake_hermes.sh"
    fake.write_text(FAKE_HERMES, encoding="utf-8")
    fake.chmod(0o755)
    os.environ["HERMES_BIN"] = str(fake)
    os.environ["AGENT_INBOX_REPLY_LOG_DIR"] = str(tmp_path / "logs")
    os.environ["FAKE_PID_FILE"] = str(tmp_path / "fake.pid")
    yield tmp_path
    RunQueue.reset()
    ReplyDispatcher._store = None


def _fail_pending(*args, **kwargs):
    raise sqlite3.OperationalError("attempt to write a readonly database")


def _wait_pid_file(path, timeout: float = 5.0) -> int:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(path):
            text = open(path, encoding="utf-8").read().strip()
            if text:
                return int(text)
        time.sleep(0.02)
    raise AssertionError("fake hermes did not start")


def _wait_dead(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_create_with_unwritable_policy_store_fails_closed(client, monkeypatch):
    headers = _get_auth_headers(client)
    monkeypatch.setattr(StateStore, "add_pending_exec_policy", _fail_pending)
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "hello", "exec_policy": "readonly"},
    )
    # 500 ではなく、再試行可能な 503 で「何が起きたか」を返す
    assert r.status_code == 503, r.text
    assert "exec policy" in r.json()["detail"].lower()
    # 走らせたままにしない（指定した制限が消えたまま yolo で動くスレッドを残さない）
    pid = _wait_pid_file(os.environ["FAKE_PID_FILE"])
    assert _wait_dead(pid), "spawn した作成 run が生き残っている"
    assert StateStore().list_pending_exec_policies() == []
    assert StateStore().list_active_runs() == []
    runs = client.get("/api/v1/runs", headers=headers)
    assert runs.status_code == 200
    assert runs.json()["total"] == 0


def test_bind_write_failure_keeps_pending_and_does_not_raise(client, monkeypatch):
    """B162: 束縛時の thread_states 書き込みが失敗しても一覧は壊さない。

    修正前は `_bind_pending_exec_policies()` の `update_thread_state()` が無防備で、
    読み取り専用 DB 等では GET /threads ごと 500 になっていた。
    失敗時は pending を消費せず残し、次回の一覧取得で再試行する。
    """
    from agent_inbox_bridge import main as bridge_main
    from agent_inbox_bridge.models import ThreadSummary

    store = bridge_main.get_state_store()
    store.set_pending_exec_policies([])
    store.add_pending_exec_policy("hermes", "", "readonly", known_thread_ids=[])
    thread = ThreadSummary(
        id="hermes:brand-new-bind",
        agent="hermes",
        external_id="brand-new-bind",
        title="new",
        snippet="",
        status="idle",
        workspace="",
        updated_at=datetime.now(timezone.utc).isoformat(),
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=0,
    )

    real_update = StateStore.update_thread_state

    def _boom(self, thread_id, patch):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(StateStore, "update_thread_state", _boom)
    bridge_main._bind_pending_exec_policies(store, [thread])
    # 500 にならず、pending は残る（次回再試行できる）
    assert len(store.list_pending_exec_policies()) == 1

    monkeypatch.setattr(StateStore, "update_thread_state", real_update)
    bridge_main._bind_pending_exec_policies(store, [thread])
    assert store.list_pending_exec_policies() == []
    assert store.get_thread_state("hermes:brand-new-bind")["exec_policy"] == "readonly"


def test_create_yolo_does_not_need_pending_store(client, monkeypatch):
    """既定 yolo は pending を書かないので、保存先が壊れていても従来どおり 202。"""
    headers = _get_auth_headers(client)
    monkeypatch.setattr(StateStore, "add_pending_exec_policy", _fail_pending)
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "hello"},
    )
    assert r.status_code == 202, r.text
