"""サイクル52: pending exec_policy（N3）の read-modify-write 競合を固定する。

従来は `list_pending_exec_policies()` と `set_pending_exec_policies()` が別接続で、
  - 並行する `add_pending_exec_policy()`（POST /threads）が互いを上書きし
    （実測: 24並行 add で 23件消失）、
  - `_bind_pending_exec_policies()` の「残りで丸ごと上書き」が、読み取り〜書き込みの
    間に追加された pending を消していた（実測: 5/5 消失）。
消えた pending は「作成時に選んだ readonly/standard」が適用されない＝初回も以後の
返信も既定 yolo（全権限）で走る。add / remove を1トランザクションにして固定する。
"""

import os
import sys
import threading
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge import main as bridge_main  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


def _workspaces(store):
    return sorted(str(i.get("workspace") or "") for i in store.list_pending_exec_policies())


def test_concurrent_adds_keep_every_pending(tmp_path):
    """並行 POST /threads（readonly）で、どのポリシーも失われない。"""
    from agent_inbox_bridge.state_store import StateStore

    store = StateStore(str(tmp_path / "state.db"))
    n = 24
    barrier = threading.Barrier(n)
    errors = []

    def worker(i):
        try:
            barrier.wait()
            store.add_pending_exec_policy("hermes", f"w{i}", "readonly")
        except Exception as exc:  # pragma: no cover - 失敗を可視化する
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert len(store.list_pending_exec_policies()) == n


def test_remove_only_targeted_identity(tmp_path):
    """消費した項目だけを消し、他の pending（同時追加分を含む）は残す。"""
    from agent_inbox_bridge.state_store import StateStore

    store = StateStore(str(tmp_path / "state.db"))
    store.add_pending_exec_policy("hermes", "w_keep", "standard")
    # created_at が同一でも workspace/agent/policy で区別できないため、
    # 実運用と同じく別時刻に積む
    time.sleep(0.01)
    store.add_pending_exec_policy("hermes", "w_drop", "readonly")
    target = [i for i in store.list_pending_exec_policies() if i["workspace"] == "w_drop"]

    remaining = store.remove_pending_exec_policies(target)

    assert remaining == 1
    assert _workspaces(store) == ["w_keep"]


def test_bind_write_back_keeps_concurrently_added_pending(client, monkeypatch):
    """bind の書き戻し中に追加された pending を潰さない（旧実装は丸ごと上書き）。"""
    store = bridge_main.get_state_store()
    store.set_pending_exec_policies([])
    store.add_pending_exec_policy("hermes", "", "readonly", known_thread_ids=[])

    thread = ThreadSummary(
        id="hermes:brand-new",
        agent="hermes",
        external_id="brand-new",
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

    original_update = store.update_thread_state
    added = {"done": False}

    def slow_update(thread_id, patch):
        # bind が読み取った後・書き戻す前に、別リクエストの POST /threads 相当が入る
        if not added["done"]:
            store.add_pending_exec_policy("hermes", "w_concurrent", "readonly")
            added["done"] = True
        return original_update(thread_id, patch)

    monkeypatch.setattr(store, "update_thread_state", slow_update)

    bridge_main._bind_pending_exec_policies(store, [thread])

    state = store.get_thread_state("hermes:brand-new")
    assert state["exec_policy"] == "readonly", "新規スレッドには束縛される"
    # 旧実装: set_pending_exec_policies([]) で同時追加分が消えた
    assert _workspaces(store) == ["w_concurrent"]


def test_expired_pending_is_ignored_and_pruned_on_next_write(tmp_path):
    """期限切れは返さない（読み取りは書き込まない）／次の更新でまとめて消える。"""
    from agent_inbox_bridge.state_store import StateStore

    store = StateStore(str(tmp_path / "state.db"))
    stale = {
        "agent": "hermes",
        "workspace": "w_stale",
        "policy": "readonly",
        "created_at": time.time() - store.PENDING_EXEC_POLICY_TTL - 60,
    }
    store.set_pending_exec_policies([stale])
    assert store.list_pending_exec_policies() == []

    store.add_pending_exec_policy("hermes", "w_fresh", "readonly")
    assert _workspaces(store) == ["w_fresh"]
