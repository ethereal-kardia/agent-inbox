"""N2: キューに未実行の指示がある時、/reply が列を追い越さないことを固定する。

再現する状態: 先行 run のプロセスは終わっている（is_running=False）が、reaper の pump が
まだ動いていない窓（または再起動直後でキューに項目が残っている状態）。ここで `/reply` を
叩くと dispatch_now() は is_running だけを見て即時 dispatch するため、先に積まれた指示を
飛び越えて新しい返信が先に走る（FIFO の破れ）。
アプリは 409 を受けたらキューへ積み直す契約（B107）なので、409 を返せば順序が保たれる。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import (
    ReplyDispatcher,
    RunQueue,
    ThreadAlreadyRunningError,
)
from agent_inbox_bridge.models import ThreadSummary


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _fake_hermes(tmp_path):
    """1件あたり 0.25 秒かかり、渡されたメッセージを EVENTS_OUT に記録する偽 hermes。"""
    events = tmp_path / "events.txt"
    path = tmp_path / "fake_hermes_order.sh"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'msg_file=""\n'
        'prev=""\n'
        'for a in "$@"; do\n'
        '  if [ "$prev" = "--query-file" ]; then msg_file="$a"; fi\n'
        '  prev="$a"\n'
        "done\n"
        'msg=$(cat "$msg_file")\n'
        'printf \'start %s\\n\' "$msg" >> "$EVENTS_OUT"\n'
        "sleep 0.25\n"
        'printf \'end %s\\n\' "$msg" >> "$EVENTS_OUT"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path, events


def _setup_bin(tmp_path, monkeypatch):
    bin_path, events = _fake_hermes(tmp_path)
    monkeypatch.setenv("HERMES_BIN", str(bin_path))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("EVENTS_OUT", str(events))
    return events


def _events(path) -> list[str]:
    if not os.path.exists(path):
        return []
    return [ln for ln in open(path, encoding="utf-8").read().split("\n") if ln]


def _wait(predicate, timeout: float = 10.0, message: str = "condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    raise AssertionError(f"timeout waiting for {message}")


def _h1_summary(client) -> ThreadSummary:
    headers = _get_auth_headers(client)
    body = client.get("/api/v1/threads", headers=headers).json()
    item = next(t for t in body["items"] if t["id"] == "hermes:h1")
    return ThreadSummary.model_validate(item)


def test_reply_does_not_overtake_queued_instructions(client, tmp_path, monkeypatch):
    events = _setup_bin(tmp_path, monkeypatch)
    headers = _get_auth_headers(client)
    summary = _h1_summary(client)

    # 先行 run は終了済み（idle）だが、キューに未実行の指示が残っている状態
    RunQueue.enqueue(summary, "queued-first")
    assert RunQueue.count("hermes:h1") == 1
    assert ReplyDispatcher.is_running("hermes:h1") is False

    r = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "urgent"})
    assert r.status_code == 409, r.text
    assert "queue" in r.json()["detail"].lower()
    # 追い越し dispatch が起きていない
    assert _events(events) == []
    assert RunQueue.count("hermes:h1") == 1

    # アプリと同じように 409 を受けたらキューへ積む → 先に積まれた順で走る
    q = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "urgent"})
    assert q.status_code == 202, q.text
    _wait(lambda: len(_events(events)) >= 4, timeout=10.0, message="both runs finished")
    assert [ln.split()[0] for ln in _events(events)] == ["start", "end", "start", "end"]
    assert [ln.split()[1] for ln in _events(events)] == [
        "queued-first",
        "queued-first",
        "urgent",
        "urgent",
    ]
    # クラス状態（_active_procs）が次のテストへ漏れないよう reaper の完了まで待つ
    _wait(lambda: not ReplyDispatcher.is_running("hermes:h1"), message="thread idle")


def test_reply_still_dispatches_immediately_when_queue_empty(client, tmp_path, monkeypatch):
    events = _setup_bin(tmp_path, monkeypatch)
    headers = _get_auth_headers(client)
    r = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "solo"})
    assert r.status_code == 202, r.text
    _wait(lambda: len(_events(events)) >= 2, timeout=10.0, message="run finished")
    assert _events(events)[0] == "start solo"
    _wait(lambda: not ReplyDispatcher.is_running("hermes:h1"), message="thread idle")


def test_dispatch_now_rejects_when_queue_has_pending(monkeypatch):
    summary = ThreadSummary(
        id="hermes:h1",
        agent="hermes",
        external_id="h1",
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
    )
    calls: list[str] = []
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(
        ReplyDispatcher,
        "dispatch",
        classmethod(lambda cls, t, m: calls.append(m) or 4242),
    )
    RunQueue.enqueue(summary, "queued-first")
    with pytest.raises(ThreadAlreadyRunningError):
        RunQueue.dispatch_now(summary, "urgent")
    assert calls == []
    assert RunQueue.count("hermes:h1") == 1

    # キューが空なら従来どおり即時 dispatch される
    RunQueue.reset()
    assert RunQueue.dispatch_now(summary, "solo") == 4242
    assert calls == ["solo"]
