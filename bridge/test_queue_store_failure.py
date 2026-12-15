"""B163 (N2): キューの永続削除が失敗した時にメモリと DB が食い違うのを固定する。

修正前の実測（実DBを readonly にした隔離 probe）:
  - `RunQueue.remove()` はメモリから先に pop してから DB 行を消すため、
    削除失敗（OperationalError: attempt to write a readonly database）で
    メモリ 1 件 / DB 2 行に分裂 → 再起動で取り消した指示が復活（loaded=2）。
  - `RunQueue.pump()` は先頭を pop した直後に DB 行を消し、失敗を未捕捉で投げるため
    dispatch が 0 回のまま1件メモリから消え、reaper 側も例外を握り潰すので
    後続項目が誰にも pump されず止まる（OperationalError / memory 1件消失）。
  - HTTP では POST /queue が未処理 500、DELETE /queue/{id} が未処理 500 になる。
"""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD_ID = "hermes:qf"


@pytest.fixture(autouse=True)
def _clean_queue():
    RunQueue.reset()
    yield
    RunQueue.reset()


def _thread(tid: str = THREAD_ID) -> ThreadSummary:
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
    )


def _delete_boom(self, item_id):
    raise sqlite3.OperationalError("attempt to write a readonly database")


def _add_boom(self, *args, **kwargs):
    raise sqlite3.OperationalError("attempt to write a readonly database")


def test_remove_persist_failure_keeps_item_in_memory(tmp_path, monkeypatch):
    """永続行の削除が失敗したら、メモリも項目を残したまま（再起動で復活させない）。"""
    store = StateStore(str(tmp_path / "state.db"))
    RunQueue.attach(store)
    RunQueue.enqueue(_thread(), "keep")
    drop = RunQueue.enqueue(_thread(), "cancel")

    monkeypatch.setattr(StateStore, "delete_run_queue_item", _delete_boom)
    with pytest.raises(sqlite3.OperationalError):
        RunQueue.remove(THREAD_ID, drop.id)

    # どちらも「まだキューに在る」で一致している（取り消しは成立していない）
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["keep", "cancel"]
    assert store.count_run_queue_items() == 2


def test_pump_dispatches_even_when_persisted_delete_fails(tmp_path, monkeypatch):
    """dispatch 前の永続削除失敗で、指示が黙って捨てられない。"""
    store = StateStore(str(tmp_path / "state.db"))
    RunQueue.attach(store)
    dispatched: list[str] = []
    monkeypatch.setattr(
        ReplyDispatcher, "dispatch", classmethod(lambda cls, t, m: dispatched.append(m) or 4321)
    )
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: False))
    monkeypatch.setattr(StateStore, "delete_run_queue_item", _delete_boom)

    RunQueue.enqueue(_thread(), "first")
    RunQueue.enqueue(_thread(), "second")

    assert RunQueue.pump(_thread()) == 4321
    assert dispatched == ["first"]
    # 先頭は確保済み、後続だけ残る（メモリは止まらない）
    assert [i["message"] for i in RunQueue.items(THREAD_ID)] == ["second"]


def test_delete_api_returns_503_and_keeps_queued_item(client, monkeypatch):
    """DELETE /queue/{id} の永続削除失敗は 503 で、項目はキューに残る。"""
    headers = _get_auth_headers(client)
    store = StateStore()
    RunQueue.attach(store)
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: True))

    r = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "q1"})
    assert r.status_code == 202 and r.json()["status"] == "queued"
    item_id = r.json()["item_id"]

    monkeypatch.setattr(StateStore, "delete_run_queue_item", _delete_boom)
    d = client.delete(f"/api/v1/threads/hermes:h1/queue/{item_id}", headers=headers)
    assert d.status_code == 503, d.text
    assert "remove" in d.json()["detail"].lower()

    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers).json()
    assert q["total"] == 1 and q["items"][0]["id"] == item_id
    assert store.count_run_queue_items() == 1


def test_enqueue_api_returns_503_when_persist_fails(client, monkeypatch):
    """POST /queue の永続化失敗は 503 で、メモリにも幽霊を残さない。"""
    headers = _get_auth_headers(client)
    RunQueue.attach(StateStore())
    monkeypatch.setattr(ReplyDispatcher, "is_running", classmethod(lambda cls, tid: True))
    monkeypatch.setattr(StateStore, "add_run_queue_item", _add_boom)

    r = client.post("/api/v1/threads/hermes:h1/queue", headers=headers, json={"message": "x"})
    assert r.status_code == 503, r.text
    assert "persist" in r.json()["detail"].lower()
    assert RunQueue.count("hermes:h1") == 0
    assert StateStore().count_run_queue_items() == 0
