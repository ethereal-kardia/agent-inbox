"""スレッド状態の PATCH が並行しても列を失わないこと（N3 の事故防止）。

旧実装は SELECT → マージ → INSERT OR REPLACE だったため、別フィールドへの
並行 PATCH が後勝ちで片方を消していた（実測: 300回中269回）。readonly に
切り替えた直後に unread 更新が来ると yolo に戻り、次の run が全権限で走る。
"""

import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.models import ThreadStatePatch  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


def test_concurrent_patches_do_not_lose_fields(tmp_path):
    store = StateStore(str(tmp_path / "state.db"))
    thread_id = "hermes:atomic"
    store.update_thread_state(thread_id, ThreadStatePatch(unread=True, exec_policy="yolo"))

    lost = 0
    rounds = 60
    for _ in range(rounds):
        store.update_thread_state(thread_id, ThreadStatePatch(unread=True, exec_policy="yolo"))
        barrier = threading.Barrier(2)

        def patch_unread():
            barrier.wait()
            store.update_thread_state(thread_id, ThreadStatePatch(unread=False))

        def patch_policy():
            barrier.wait()
            store.update_thread_state(thread_id, ThreadStatePatch(exec_policy="readonly"))

        threads = [threading.Thread(target=patch_unread), threading.Thread(target=patch_policy)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        state = store.get_thread_state(thread_id)
        if not (state["unread"] is False and state["exec_policy"] == "readonly"):
            lost += 1
    assert lost == 0, f"{lost}/{rounds} concurrent patches lost a column"


def test_partial_patch_keeps_other_columns(tmp_path):
    store = StateStore(str(tmp_path / "state.db"))
    tid = "hermes:partial"
    store.update_thread_state(tid, ThreadStatePatch(unread=False, labels=["a", "b"], note=" memo "))

    # ポリシー変更だけでも unread / labels / note は消えない
    state = store.update_thread_state(tid, ThreadStatePatch(exec_policy="readonly"))
    assert state["exec_policy"] == "readonly"
    assert state["unread"] is False
    assert state["labels"] == ["a", "b"]
    assert state["note"] == "memo"

    # unread 更新だけでもポリシーは戻らない
    state = store.update_thread_state(tid, ThreadStatePatch(unread=True))
    assert state["exec_policy"] == "readonly"
    assert state["unread"] is True


def test_empty_patch_only_touches_updated_at(tmp_path):
    store = StateStore(str(tmp_path / "state.db"))
    tid = "hermes:nop"
    first = store.update_thread_state(tid, ThreadStatePatch(exec_policy="standard", starred=True))
    second = store.update_thread_state(tid, ThreadStatePatch())
    assert second["exec_policy"] == "standard"
    assert second["starred"] is True
    assert second["updated_at"] >= first["updated_at"]


def test_clearing_text_fields(client):
    headers = _get_auth_headers(client)
    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"note": "keep me", "custom_title": "Title"},
    )
    assert r.status_code == 200
    # 空文字はクリア（NULL）。他フィールドは保持される
    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"note": "   ", "exec_policy": "readonly"},
    )
    body = r.json()
    assert body["note"] is None
    assert body["title"] == "Title"
    assert body["exec_policy"] == "readonly"

    r = client.patch(
        "/api/v1/threads/hermes:h1/state", headers=headers, json={"custom_title": ""}
    )
    body = r.json()
    assert body["custom_title"] is None
    assert body["exec_policy"] == "readonly"
