import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# 既存の client フィクスチャと認証ヘルパをそのまま使う（DB 二重定義を避ける）
from test_bridge import _get_auth_headers, client  # noqa: F401


def _state_rows():
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    conn = sqlite3.connect(db_path)
    try:
        return {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT thread_id, exec_policy FROM thread_states"
            ).fetchall()
        }
    finally:
        conn.close()


def test_exec_policy_defaults_to_yolo(client):
    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads", headers=headers)
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "threads should not be empty"
    assert all(item["exec_policy"] == "yolo" for item in items)

    detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "yolo"


def test_exec_policy_patch_persists_and_survives_other_patches(client):
    headers = _get_auth_headers(client)

    r = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"exec_policy": "readonly"},
    )
    assert r.status_code == 200
    assert r.json()["exec_policy"] == "readonly"

    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.json()["items"][0]["exec_policy"] == "readonly"

    # 他のフィールドの PATCH で exec_policy が巻き戻らない（INSERT OR REPLACE 回帰）
    r2 = client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"pinned": True},
    )
    assert r2.status_code == 200
    assert r2.json()["exec_policy"] == "readonly"
    assert r2.json()["pinned"] is True

    # DB に実際に永続化されている
    rows = _state_rows()
    assert rows["hermes:h1"] == "readonly"

    # 既存スレッドの既定は yolo のまま
    agy = client.get("/api/v1/threads/agy:a1", headers=headers)
    assert agy.json()["exec_policy"] == "yolo"
    assert rows.get("agy:a1") in (None, "yolo")


def test_exec_policy_invalid_value_returns_422(client):
    headers = _get_auth_headers(client)
    for bad in ("godmode", "YOLO ", 1):
        r = client.patch(
            "/api/v1/threads/hermes:h1/state",
            headers=headers,
            json={"exec_policy": bad},
        )
        assert r.status_code == 422, bad


def test_exec_policy_backup_export_and_import(client):
    headers = _get_auth_headers(client)
    client.patch(
        "/api/v1/threads/hermes:h1/state",
        headers=headers,
        json={"exec_policy": "standard"},
    )

    export = client.get("/api/v1/backup/export", headers=headers)
    assert export.status_code == 200
    payload = export.json()
    assert payload["thread_states"]["hermes:h1"]["exec_policy"] == "standard"

    imported = client.post(
        "/api/v1/backup/import",
        headers=headers,
        json={"mode": "replace", "thread_states": payload["thread_states"]},
    )
    assert imported.status_code == 200
    assert _state_rows()["hermes:h1"] == "standard"


def _set_state_policy(thread_id: str, value) -> None:
    db_path = os.environ["AGENT_INBOX_STATE_DB"]
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO thread_states (thread_id, updated_at, exec_policy) "
            "VALUES (?, ?, ?)",
            (thread_id, time.time(), value),
        )
        conn.commit()
    finally:
        conn.close()


def test_unknown_stored_exec_policy_fails_closed_to_readonly(client):
    """解釈できない保存値（タイポ・破損行・別バージョンの未知ポリシー）は yolo ではなく readonly。"""
    headers = _get_auth_headers(client)
    for bad in ("read_only", "sandbox", 1):
        _set_state_policy("hermes:h1", bad)

        detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["exec_policy"] == "readonly", bad

        listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
        assert listed.status_code == 200
        policies = {item["id"]: item["exec_policy"] for item in listed.json()["items"]}
        assert policies["hermes:h1"] == "readonly", bad

        export = client.get("/api/v1/backup/export", headers=headers).json()
        assert export["thread_states"]["hermes:h1"]["exec_policy"] == "readonly", bad


def test_null_or_blank_exec_policy_remains_yolo(client):
    """未指定（NULL / 空文字）は従来どおり既定の yolo（既存挙動を壊さない）。"""
    headers = _get_auth_headers(client)
    for blank in (None, "", "   "):
        _set_state_policy("hermes:h1", blank)
        detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
        assert detail.status_code == 200
        assert detail.json()["exec_policy"] == "yolo", blank


def test_create_thread_exec_policy_binds_new_thread(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    fake_bin = tmp_path / "fake_hermes.sh"
    fake_bin.write_text("#!/usr/bin/env bash\nexit 0\n")
    fake_bin.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "replies"))

    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "read only task", "exec_policy": "readonly"},
    )
    assert r.status_code == 202

    # 起動直後はスレッドIDが未確定。新セッションが観測された最初の一覧取得で紐付く
    hermes_db = os.environ["HERMES_STATE_DB"]
    now = time.time()
    conn = sqlite3.connect(hermes_db)
    conn.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h2", "Readonly Task", "Readonly Task", "/home/testuser", now, now, None, 1, None, 0, 0, 0, "started"),
    )
    conn.commit()
    conn.close()

    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.status_code == 200
    policies = {item["id"]: item["exec_policy"] for item in listed.json()["items"]}
    assert policies["hermes:h2"] == "readonly"
    assert policies["hermes:h1"] == "yolo"

    rows = _state_rows()
    assert rows["hermes:h2"] == "readonly"
    # 紐付けは一度きり: pending は空になっている
    export = client.get("/api/v1/backup/export", headers=headers).json()
    assert export["thread_states"]["hermes:h2"]["exec_policy"] == "readonly"
