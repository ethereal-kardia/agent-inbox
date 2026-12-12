"""B63: 未使用端末の自動失効（auto_prune_devices）の回帰テスト。"""
import os
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app
from agent_inbox_bridge.state_store import StateStore

DAY = 86400.0


@pytest.fixture
def store(tmp_path):
    return StateStore(str(tmp_path / "bridge_state.db"))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "hermes_state.db"))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    return TestClient(app)


def _insert_device(store, device_id, name, age_days, revisited=False, revoked=False):
    now = time.time() - age_days * DAY
    last_seen = now + (5 * DAY if revisited else 0.0)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "INSERT INTO paired_devices (device_id, device_name, sub, created_at, expires_at, last_seen_at, revoked_at) "
            "VALUES (?, ?, 'mobile', ?, ?, ?, ?)",
            (device_id, name, now, now + 365 * DAY, last_seen, time.time() if revoked else None),
        )


def _active_ids(store):
    return {d["device_id"] for d in store.list_devices()}


def test_unused_old_device_is_pruned_but_used_and_recent_are_kept(store):
    _insert_device(store, "test-device-1", "test-device", age_days=10)
    _insert_device(store, "smoke-device-2", "smoke", age_days=30)
    _insert_device(store, "real-phone", "Pixel", age_days=10, revisited=True)
    _insert_device(store, "fresh", "New Phone", age_days=1)

    result = store.auto_prune_devices()
    assert result["dry_run"] is False
    assert result["max_age_days"] == 7.0
    assert result["candidate_count"] == 2
    assert result["pruned_count"] == 2
    assert {d["device_id"] for d in result["devices"]} == {"test-device-1", "smoke-device-2"}

    assert _active_ids(store) == {"real-phone", "fresh"}
    # 行は消さず revoked にする（監査のため保持）
    all_devices = {d["device_id"]: d for d in store.list_devices(include_revoked=True)}
    assert all_devices["test-device-1"]["revoked"] is True
    assert all_devices["test-device-1"]["revoked_at"] is not None
    assert all_devices["real-phone"]["revoked"] is False


def test_used_only_moments_after_pairing_still_counts_as_used(store):
    # validate_jwt の last_seen 更新は60秒間隔なので、ペアリング直後の数秒の利用を再訪とみなす
    _insert_device(store, "used-quickly", "Phone", age_days=10)
    created = time.time() - 10 * DAY
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?",
            (created + 0.4, "used-quickly"),
        )
    assert store.auto_prune_devices()["candidate_count"] == 0
    assert _active_ids(store) == {"used-quickly"}


def test_dry_run_reports_candidates_without_revoking(store):
    _insert_device(store, "test-device-1", "test-device", age_days=10)
    result = store.auto_prune_devices(dry_run=True)
    assert result["dry_run"] is True
    assert result["candidate_count"] == 1
    assert result["pruned_count"] == 0
    assert _active_ids(store) == {"test-device-1"}
    # もう一度 dry_run しても同じ候補（副作用なし）
    assert store.auto_prune_devices(dry_run=True)["candidate_count"] == 1


def test_max_age_days_is_respected(store):
    _insert_device(store, "three-days", "A", age_days=3)
    assert store.auto_prune_devices(max_age_days=7, dry_run=True)["candidate_count"] == 0
    assert store.auto_prune_devices(max_age_days=2, dry_run=True)["candidate_count"] == 1


def test_already_revoked_devices_are_not_reported(store):
    _insert_device(store, "old-revoked", "Old", age_days=10, revoked=True)
    result = store.auto_prune_devices()
    assert result["candidate_count"] == 0
    assert result["pruned_count"] == 0


def test_prune_endpoint_requires_auth(client):
    assert client.post("/api/v1/devices/prune").status_code == 401
    assert client.get("/api/v1/devices").status_code == 401


def test_prune_endpoint_dry_run_default_then_execute(client):
    h = _auth_headers(client)
    store = StateStore()
    _insert_device(store, "test-device-1", "test-device", age_days=10)
    _insert_device(store, "test-device-2", "test-device", age_days=12)

    dry = client.post("/api/v1/devices/prune", headers=h)
    assert dry.status_code == 200
    body = dry.json()
    assert body["dry_run"] is True
    assert body["candidate_count"] == 2
    assert body["pruned_count"] == 0
    assert {d["device_id"] for d in body["devices"]} == {"test-device-1", "test-device-2"}

    real = client.post("/api/v1/devices/prune?dry_run=false", headers=h)
    assert real.status_code == 200
    assert real.json()["pruned_count"] == 2
    assert real.json()["candidate_count"] == 2

    # 端末一覧から消え、再実行では候補ゼロ（冪等）
    listing = client.get("/api/v1/devices", headers=h).json()
    names = [d["device_name"] for d in listing["items"]]
    assert "test-device" not in names
    assert client.post("/api/v1/devices/prune?dry_run=false", headers=h).json()["candidate_count"] == 0

    # include_revoked では残っている（削除していない）
    all_list = client.get("/api/v1/devices?include_revoked=true", headers=h).json()
    assert {"test-device-1", "test-device-2"} <= {d["device_id"] for d in all_list["items"]}


def test_list_devices_auto_prunes_before_returning(client):
    h = _auth_headers(client)
    store = StateStore()
    _insert_device(store, "test-device-1", "test-device", age_days=10)
    assert "test-device-1" in {d["device_id"] for d in store.list_devices()}

    listing = client.get("/api/v1/devices", headers=h).json()
    ids = {d["device_id"] for d in listing["items"]}
    assert "test-device-1" not in ids
    assert "test-device-1" not in _active_ids(store)


def test_list_devices_keeps_device_that_just_authenticated(client):
    # 認証を通した端末は last_seen が進むので、古くても一覧に残る
    h = _auth_headers(client)
    store = StateStore()
    payload = store.validate_jwt(h["Authorization"].removeprefix("Bearer "))
    assert payload is not None
    _insert_device(store, "old-real", "Pixel", age_days=10)
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?",
            (time.time(), "old-real"),
        )
    ids = {d["device_id"] for d in client.get("/api/v1/devices", headers=h).json()["items"]}
    assert "old-real" in ids


def test_first_authentication_is_always_recorded(client):
    # ペアリング直後（60秒以内）の初回認証でも last_seen が必ず進む = 自動失効の対象にならない
    store = StateStore()
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    access = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": tok, "device_name": "just-paired"},
    ).json()["access_token"]
    assert client.get("/api/v1/devices", headers={"Authorization": f"Bearer {access}"}).status_code == 200
    with sqlite3.connect(store.db_path) as conn:
        created_at, last_seen = conn.execute(
            "SELECT created_at, last_seen_at FROM paired_devices WHERE device_name = 'just-paired'"
        ).fetchone()
    assert last_seen > created_at


def test_prune_endpoint_rejects_negative_age(client):
    h = _auth_headers(client)
    assert client.post("/api/v1/devices/prune?max_age_days=-1", headers=h).status_code == 422


def _auth_headers(client):
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    access = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": tok, "device_name": "pytest-client"},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {access}"}
