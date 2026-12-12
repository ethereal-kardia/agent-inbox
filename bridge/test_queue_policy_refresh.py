"""継続モード(N3): キューに積んだ後に exec_policy を変更した場合の実 argv を固定する。

RunQueue は enqueue 時点の ThreadSummary スナップショット（exec_policy を含む）を
保持して dispatch するため、積んだ後にポリシーを厳しくしても古い緩いポリシーで
走っていた（実行中 run の終了後・bridge 再起動後の自動 dispatch も同様）。
dispatch 時点の永続ストアの値を正とする回帰テスト。
"""

import os
import stat
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from typing import cast

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import (  # noqa: E402
    ExecPolicy,
    ThreadStatePatch,
    ThreadSummary,
)
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(policy: str = "yolo", tid: str = "hermes:h1") -> ThreadSummary:
    return ThreadSummary(
        id=tid,
        agent="hermes",
        external_id=tid.split(":", 1)[1],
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
        exec_policy=cast(ExecPolicy, policy),
    )


def _fake_hermes(tmp_path) -> str:
    """起動された argv 全部と query-file のメッセージを EVENTS_OUT に記録する。"""
    path = tmp_path / "fake_hermes_policy.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'msg_file=""\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--query-file" ]; then msg_file="$a"; fi\n'
        '  prev="$a"\n'
        "done\n"
        'msg=$(cat "$msg_file")\n'
        'printf \'launch %s %s\\n\' "$msg" "$*" >> "$EVENTS_OUT"\n'
        "sleep 0.9\n"
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


def _setup(tmp_path, monkeypatch) -> str:
    events = str(tmp_path / "events.txt")
    monkeypatch.setenv("HERMES_BIN", _fake_hermes(tmp_path))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("EVENTS_OUT", events)
    return events


def _events(path: str) -> list[str]:
    if not os.path.exists(path):
        return []
    return [ln for ln in open(path, encoding="utf-8").read().split("\n") if ln]


def _wait(predicate, timeout: float = 15.0, message: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    raise AssertionError(f"timeout waiting for {message}; events={_events(os.environ['EVENTS_OUT'])}")


def _launch_line(events: list[str], msg: str) -> str:
    for line in events:
        if line.startswith("launch ") and line.split()[1] == msg:
            return line
    raise AssertionError(f"no launch for {msg}: {events}")


def test_pump_uses_policy_changed_after_enqueue(tmp_path, monkeypatch):
    """積んだ後に readonly へ変更 → 次の dispatch は readonly の argv になる。"""
    events = _setup(tmp_path, monkeypatch)
    store = StateStore()
    RunQueue.attach(store)

    thread = _thread("yolo", tid="hermes:qp_a")
    store.update_thread_state(thread.id, ThreadStatePatch(exec_policy="readonly"))
    RunQueue.enqueue(thread, "after-change")  # スナップショットは yolo のまま

    assert RunQueue.pump(thread) > 0
    _wait(lambda: len(_events(events)) >= 1, message="first dispatch")
    line = _launch_line(_events(events), "after-change")
    assert "-t" in line and "--yolo" not in line, line


def test_queued_item_uses_policy_changed_while_running(client, tmp_path, monkeypatch):
    """実行中に積む → PATCH で readonly → run 終了後の自動 dispatch が readonly。"""
    events = _setup(tmp_path, monkeypatch)
    headers = _get_auth_headers(client)
    RunQueue.attach(StateStore())

    r1 = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "m1"})
    assert r1.status_code == 202, r1.text
    assert r1.json()["exec_policy"] == "yolo"

    q = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "m2"})
    assert q.status_code == 202 and q.json()["status"] == "queued"

    p = client.patch(
        "/api/v1/threads/hermes:h1/state", headers=headers, json={"exec_policy": "readonly"}
    )
    assert p.status_code == 200 and p.json()["exec_policy"] == "readonly"

    _wait(lambda: len(_events(events)) >= 2, message="queued dispatch")
    first = _launch_line(_events(events), "m1")
    second = _launch_line(_events(events), "m2")
    assert "--yolo" in first, first
    assert "-t" in second and "--yolo" not in second, second
    # 後続テストのスレッドロックを汚さないよう、この run の終了まで待つ
    _wait(lambda: not ReplyDispatcher.is_running("hermes:h1"), message="m2 finished")


def test_recover_stale_uses_current_policy_after_restart(tmp_path, monkeypatch):
    """再起動で復元したキュー項目も、再起動後の現在ポリシーで dispatch する。"""
    _setup(tmp_path, monkeypatch)
    store = StateStore()
    RunQueue.attach(store)

    thread = _thread("yolo", tid="hermes:qp_c")
    RunQueue.enqueue(thread, "survivor")  # thread_json には yolo が永続化される
    store.update_thread_state(thread.id, ThreadStatePatch(exec_policy="readonly"))

    # bridge 再起動相当: メモリを捨てて永続ストアから復元
    RunQueue.reset()
    assert RunQueue.attach(store) == 1

    captured = {}

    def _capture(cls, t, m):
        captured["policy"] = t.exec_policy
        return 4242

    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(ReplyDispatcher, "adopted_pid", classmethod(lambda cls, tid: None))
    monkeypatch.setattr(ReplyDispatcher, "dispatch", classmethod(_capture))

    started = RunQueue.recover_stale()
    assert started and started[0]["pid"] == 4242
    assert captured["policy"] == "readonly"
    assert RunQueue.count(thread.id) == 0
