"""継続モード: thread_states.labels_json の壊れた1行で中核APIが500になる。

実測（修正前・隔離DB）: labels_json に非JSONや JSON の非リストを1行入れると、
get_all_thread_states() / get_thread_state() の素の json.loads が例外を出し
GET /threads, /threads/{id}, /stats, /labels, /backup/export, PATCH /state まで
全て 500 になる（その1スレッドだけではなく端末全体が使えなくなる）。
rename_label / delete_label だけは既に壊れた行を読み飛ばしていた。
"""

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.state_store import StateStore  # noqa: E402


def _set_labels_raw(db_path: str, thread_id: str, raw: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO thread_states (thread_id, labels_json, updated_at) VALUES (?, ?, 1.0) "
            "ON CONFLICT(thread_id) DO UPDATE SET labels_json = excluded.labels_json",
            (thread_id, raw),
        )


def _db_path() -> str:
    return os.environ["AGENT_INBOX_STATE_DB"]


def test_store_skips_corrupt_labels_json():
    store = StateStore()
    _set_labels_raw(store.db_path, "hermes:bad", "{not-json")
    _set_labels_raw(store.db_path, "hermes:scalar", '{"a": 1}')
    _set_labels_raw(store.db_path, "hermes:mixed", json.dumps(["ok", 5, None]))

    assert store.get_thread_state("hermes:bad")["labels"] is None
    assert store.get_thread_state("hermes:scalar")["labels"] is None
    assert store.get_thread_state("hermes:mixed")["labels"] == ["ok"]
    all_states = store.get_all_thread_states()
    assert all_states["hermes:bad"]["labels"] is None
    assert all_states["hermes:scalar"]["labels"] is None
    assert all_states["hermes:mixed"]["labels"] == ["ok"]


def test_list_and_detail_survive_corrupt_labels(client):
    headers = _get_auth_headers(client)
    _set_labels_raw(_db_path(), "hermes:h1", "{not-json")

    r = client.get("/api/v1/threads?include_archived=true", headers=headers)
    assert r.status_code == 200
    ids = [item["id"] for item in r.json()["items"]]
    assert "hermes:h1" in ids

    r = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert r.status_code == 200
    assert r.json()["labels"] == []


def test_readonly_and_stats_endpoints_survive_corrupt_labels(client):
    headers = _get_auth_headers(client)
    _set_labels_raw(_db_path(), "hermes:h1", '{"not": "a list"}')

    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    assert client.get("/api/v1/labels", headers=headers).status_code == 200
    assert client.get("/api/v1/backup/export", headers=headers).status_code == 200


def test_update_state_survives_corrupt_labels(client):
    headers = _get_auth_headers(client)
    _set_labels_raw(_db_path(), "hermes:h1", "{not-json")

    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"unread": False},
        headers=headers,
    )
    assert r.status_code == 200
    assert r.json()["labels"] == []


def test_backup_import_merge_survives_corrupt_labels(client):
    headers = _get_auth_headers(client)
    _set_labels_raw(_db_path(), "hermes:h1", "{not-json")

    r = client.post(
        "/api/v1/backup/import",
        json={"mode": "merge", "thread_states": {"hermes:h1": {"unread": False}}},
        headers=headers,
    )
    assert r.status_code == 200
    assert r.json()["restored_thread_states"] == 1
