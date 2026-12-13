"""B81: 一括状態更新が id ごとに全スレッド走査しないことを固定する回帰テスト。

背景:
- 旧実装は req.thread_ids の各 id について `_find_thread()` を呼んでいた。
  `_find_thread()` は毎回エージェントの全スレッドを列挙するため、一括更新の
  コストは「件数 × 全走査」だった（実DB 2312件・20件更新で実測 約0.96秒）。
- 新実装はリクエストに現れる接頭辞のエージェントだけを1回列挙し、存在判定は
  集合で行う。件数が増えても走査回数はエージェント数（最大3）で一定。
"""

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

from agent_inbox_bridge.adapters import AgyAdapter, HermesAdapter, OpenCodeAdapter


def test_bulk_state_updates_existing_and_reports_missing(client):
    headers = _get_auth_headers(client)
    ids = ["hermes:h1", "agy:a1", "hermes:missing", "", "agy:a1", "  "]
    r = client.post(
        "/api/v1/threads/bulk-state",
        json={"thread_ids": ids, "patch": {"starred": True}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["updated_ids"] == ["hermes:h1", "agy:a1"]
    assert body["not_found_ids"] == ["hermes:missing"]
    assert body["updated_count"] == 2

    # 実際に状態が永続化されている（一覧の応答に反映される）
    threads = client.get("/api/v1/threads?limit=10", headers=headers).json()["items"]
    by_id = {t["id"]: t for t in threads}
    assert by_id["hermes:h1"]["starred"] is True
    assert by_id["agy:a1"]["starred"] is True


def test_bulk_state_unknown_agent_prefix_is_not_found(client):
    headers = _get_auth_headers(client)
    r = client.post(
        "/api/v1/threads/bulk-state",
        json={"thread_ids": ["nope:x", "h1"], "patch": {"unread": False}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_count"] == 0
    assert r.json()["not_found_ids"] == ["nope:x", "h1"]


def test_bulk_state_lists_each_agent_once(client, monkeypatch):
    """件数ではなく「使うエージェントごとに1回」しか列挙しないこと。"""
    headers = _get_auth_headers(client)
    counts = {"hermes": 0, "agy": 0, "opencode": 0}

    real_hermes = HermesAdapter.get_threads
    real_agy = AgyAdapter.get_threads
    real_opencode = OpenCodeAdapter.get_threads

    def counting_hermes():
        counts["hermes"] += 1
        return real_hermes()

    def counting_agy():
        counts["agy"] += 1
        return real_agy()

    def counting_opencode():
        counts["opencode"] += 1
        return real_opencode()

    monkeypatch.setattr(HermesAdapter, "get_threads", staticmethod(counting_hermes))
    monkeypatch.setattr(AgyAdapter, "get_threads", staticmethod(counting_agy))
    monkeypatch.setattr(OpenCodeAdapter, "get_threads", staticmethod(counting_opencode))

    r = client.post(
        "/api/v1/threads/bulk-state",
        json={
            "thread_ids": ["hermes:h1", "agy:a1", "hermes:ghost", "agy:ghost"],
            "patch": {"archived": False},
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_count"] == 2
    assert counts == {"hermes": 1, "agy": 1, "opencode": 0}


def test_bulk_state_does_not_list_unused_agents(client, monkeypatch):
    headers = _get_auth_headers(client)
    calls = {"hermes": 0, "agy": 0, "opencode": 0}

    real_hermes = HermesAdapter.get_threads

    def counting_hermes():
        calls["hermes"] += 1
        return real_hermes()

    monkeypatch.setattr(HermesAdapter, "get_threads", staticmethod(counting_hermes))
    monkeypatch.setattr(
        AgyAdapter, "get_threads", staticmethod(lambda: pytest.fail("agy listed"))
    )
    monkeypatch.setattr(
        OpenCodeAdapter, "get_threads", staticmethod(lambda: pytest.fail("opencode listed"))
    )

    r = client.post(
        "/api/v1/threads/bulk-state",
        json={"thread_ids": ["hermes:h1"], "patch": {"unread": False}},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert calls["hermes"] == 1


def test_bulk_state_requires_auth(client):
    r = client.post(
        "/api/v1/threads/bulk-state",
        json={"thread_ids": ["hermes:h1"], "patch": {"unread": False}},
    )
    assert r.status_code == 401
