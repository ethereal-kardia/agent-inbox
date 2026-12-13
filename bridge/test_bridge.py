import json
import os
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app
from agent_inbox_bridge import context_catalog


@pytest.fixture(scope="function")
def client(tmp_path, monkeypatch):
    hermes_db = tmp_path / "hermes_state.db"
    agy_db = tmp_path / "agy_summaries.db"
    brain_dir = tmp_path / "brain"
    state_db = tmp_path / "bridge_state.db"

    # Seed Hermes DB
    hcon = sqlite3.connect(str(hermes_db))
    hcon.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            display_name TEXT,
            title TEXT,
            cwd TEXT,
            last_activity_at REAL,
            started_at REAL,
            last_read_at REAL,
            message_count INTEGER,
            ended_at REAL,
            archived INTEGER,
            pinned INTEGER,
            hidden INTEGER,
            last_activity_description TEXT
        )
        """
    )
    hcon.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            role TEXT,
            content TEXT,
            tool_name TEXT,
            timestamp REAL,
            active INTEGER
        )
        """
    )
    now = time.time() - 600
    hcon.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h1", None, "Hermes Task", "/home/testuser", now, now - 10, None, 2, now, 0, 0, 0, "Done"),
    )
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) VALUES (?, ?, ?, ?, ?, ?)",
        ("h1", "user", "Check server", None, now - 5, 1),
    )
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) VALUES (?, ?, ?, ?, ?, ?)",
        ("h1", "assistant", "Server is OK", None, now, 1),
    )
    hcon.commit()
    hcon.close()

    # Seed Agy DB
    acon = sqlite3.connect(str(agy_db))
    acon.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            preview TEXT,
            step_count INTEGER,
            last_modified_time TEXT,
            status TEXT,
            not_fully_idle INTEGER,
            workspace_uris TEXT,
            parent_conversation_id TEXT
        )
        """
    )
    acon.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "a1",
            "Agy Build App",
            "Let's build Agent Inbox",
            4,
            "2026-11-27 04:00:00+00:00",
            "CASCADE_RUN_STATUS_IDLE",
            0,
            '["file:///home/testuser/workspace/agent-inbox"]',
            "",
        ),
    )
    acon.commit()
    acon.close()

    # Seed Agy transcript
    tpath = brain_dir / "a1" / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(
        json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-11-27T04:00:00Z", "content": "<USER_REQUEST>\nHello Agy\n</USER_REQUEST>"})
        + "\n"
        + json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-11-27T04:00:05Z", "response": "Hi there!", "tool_calls": [{"name": "run_command"}]})
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("HERMES_STATE_DB", str(hermes_db))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(agy_db))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(brain_dir))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(state_db))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    # opencode は実機DB/バイナリに依存しないよう明示的に無効化する
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    # 実測カタログはネットワークに出さない（空 + fetched_at=now で更新も走らせない）
    seed = tmp_path / "context_catalog.json"
    seed.write_text(json.dumps({"fetched_at": time.time(), "limits": {}}), encoding="utf-8")
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(seed))
    context_catalog.reset_for_tests()

    return TestClient(app)


def _get_auth_headers(client: TestClient) -> dict:
    r1 = client.post("/api/v1/pair/create")
    assert r1.status_code == 200
    tok = r1.json()["pair_token"]
    r2 = client.post("/api/v1/pair/exchange", json={"pair_token": tok})
    assert r2.status_code == 200
    jwt_token = r2.json()["access_token"]
    return {"Authorization": f"Bearer {jwt_token}"}


def test_health_endpoint(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "ok"
    assert data["agents"]["agy"] == 1
    assert data["agents"]["hermes"] == 1
    assert data["total_threads"] == 2


def test_unauthorized_access(client):
    r = client.get("/api/v1/threads")
    assert r.status_code == 401


def test_pair_create_and_exchange(client):
    r1 = client.post("/api/v1/pair/create")
    assert r1.status_code == 200
    pair_token = r1.json()["pair_token"]

    r2 = client.post("/api/v1/pair/exchange", json={"pair_token": pair_token})
    assert r2.status_code == 200
    body = r2.json()
    assert body["access_token"]
    assert body["expires_at"]

    # Second exchange must fail
    r3 = client.post("/api/v1/pair/exchange", json={"pair_token": pair_token})
    assert r3.status_code == 401


def test_list_threads_and_filters(client):
    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads?limit=10", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 2
    dates = [x["updated_at"] for x in data["items"]]
    assert dates == sorted(dates, reverse=True)

    r_agy = client.get("/api/v1/threads?agent=agy", headers=headers)
    assert r_agy.status_code == 200
    assert r_agy.json()["total"] == 1
    assert r_agy.json()["items"][0]["id"] == "agy:a1"

    r_q = client.get("/api/v1/threads?q=Hermes", headers=headers)
    assert r_q.status_code == 200
    assert r_q.json()["total"] == 1
    assert r_q.json()["items"][0]["id"] == "hermes:h1"

    # Full-text body search (Hermes message body only)
    r_body_h = client.get("/api/v1/threads?q=Check", headers=headers)
    assert r_body_h.status_code == 200
    assert r_body_h.json()["total"] == 1
    assert r_body_h.json()["items"][0]["id"] == "hermes:h1"
    assert "Check" in r_body_h.json()["items"][0]["snippet"]

    # Cross-field AND search (Agy title + Agy body)
    r_body_a = client.get("/api/v1/threads?q=Build+there", headers=headers)
    assert r_body_a.status_code == 200
    assert r_body_a.json()["total"] == 1
    assert r_body_a.json()["items"][0]["id"] == "agy:a1"
    assert "there" in r_body_a.json()["items"][0]["snippet"]

    r_unread = client.get("/api/v1/threads?unread_only=true", headers=headers)
    assert r_unread.status_code == 200
    assert r_unread.json()["total"] == 1
    assert r_unread.json()["items"][0]["id"] == "hermes:h1"


def test_thread_details(client):
    headers = _get_auth_headers(client)

    r_agy = client.get("/api/v1/threads/agy:a1", headers=headers)
    assert r_agy.status_code == 200
    agy_data = r_agy.json()
    assert agy_data["title"] == "Agy Build App"
    assert len(agy_data["messages"]) == 3  # user + tool + assistant
    assert agy_data["messages"][0]["content"] == "Hello Agy"

    r_herm = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert r_herm.status_code == 200
    assert len(r_herm.json()["messages"]) == 2

    r_404 = client.get("/api/v1/threads/agy:nonexistent", headers=headers)
    assert r_404.status_code == 404


def test_update_thread_state_persistence(client):
    headers = _get_auth_headers(client)

    r_patch = client.patch(
        "/api/v1/threads/agy:a1/state",
        headers=headers,
        json={"starred": True, "archived": True, "unread": False, "labels": ["work"]},
    )
    assert r_patch.status_code == 200
    patched = r_patch.json()
    assert patched["title"] == "Agy Build App"
    assert patched["starred"] is True
    assert patched["archived"] is True
    assert patched["unread"] is False
    assert patched["labels"] == ["work"]

    r_no_arch = client.get("/api/v1/threads?include_archived=false", headers=headers)
    assert r_no_arch.status_code == 200
    assert all(x["id"] != "agy:a1" for x in r_no_arch.json()["items"])

    r_with_arch = client.get("/api/v1/threads?include_archived=true", headers=headers)
    assert r_with_arch.status_code == 200
    assert any(x["id"] == "agy:a1" and x["starred"] is True for x in r_with_arch.json()["items"])

    r_404 = client.patch("/api/v1/threads/agy:missing/state", headers=headers, json={"starred": True})
    assert r_404.status_code == 404


def test_reply_to_thread(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    capture_file = tmp_path / "captured.txt"

    fake_bin = tmp_path / "fake_agent.sh"
    fake_bin.write_text(
        f"#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {capture_file}\n"
        f"sleep 0.2\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)

    monkeypatch.setenv("AGY_BIN", str(fake_bin))
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    # Empty message -> 400 (valid thread ID, empty message)
    r_empty = client.post("/api/v1/threads/agy:a1/reply", headers=headers, json={"message": "   "})
    assert r_empty.status_code == 400

    # Missing thread -> 404
    r_404 = client.post("/api/v1/threads/agy:missing/reply", headers=headers, json={"message": "hello"})
    assert r_404.status_code == 404

    # Valid agy reply -> 202
    r_agy = client.post("/api/v1/threads/agy:a1/reply", headers=headers, json={"message": "Continue build"})
    assert r_agy.status_code == 202
    body_agy = r_agy.json()
    assert body_agy["thread_id"] == "agy:a1"
    assert body_agy["status"] == "accepted"
    assert body_agy["pid"] > 0

    # While subprocess is running, thread status reflects running
    r_detail = client.get("/api/v1/threads/agy:a1", headers=headers)
    assert r_detail.status_code == 200
    assert r_detail.json()["status"] == "running"

    # Valid hermes reply -> 202
    r_herm = client.post("/api/v1/threads/hermes:h1/reply", headers=headers, json={"message": "Check logs"})
    assert r_herm.status_code == 202
    assert r_herm.json()["thread_id"] == "hermes:h1"

    time.sleep(0.4)
    captured = capture_file.read_text(encoding="utf-8")
    assert "--conversation a1" in captured
    assert "Continue build" in captured
    assert "--resume h1" in captured


def test_create_thread(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    capture_file = tmp_path / "create_captured.txt"

    fake_bin = tmp_path / "fake_new_agent.sh"
    fake_bin.write_text(
        f"#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {capture_file}\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)

    monkeypatch.setenv("AGY_BIN", str(fake_bin))
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    # Empty prompt -> 400
    r_empty = client.post("/api/v1/threads", headers=headers, json={"agent": "agy", "prompt": "  "})
    assert r_empty.status_code == 400

    # Valid agy create with model -> 202
    r_agy = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "agy", "prompt": "Start fresh task", "model": "gemini-4-neon-medium"},
    )
    assert r_agy.status_code == 202
    assert r_agy.json()["agent"] == "agy"
    assert r_agy.json()["pid"] > 0

    # Valid hermes create with model -> 202
    r_herm = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "Hello hermes", "model": "local/test-model"},
    )
    assert r_herm.status_code == 202
    assert r_herm.json()["agent"] == "hermes"

    time.sleep(0.3)
    captured = capture_file.read_text(encoding="utf-8")
    assert "--model gemini-4-neon-medium" in captured
    assert "--print=Start fresh task" in captured
    assert "-m local/test-model" in captured
    assert "--query-file" in captured


def test_list_models(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)

    fake_agy = tmp_path / "fake_agy.sh"
    fake_agy.write_text(
        "#!/usr/bin/env bash\n"
        "printf 'gemini-4-neon-high    Gemini 4 Neon (High)\\n'\n"
        "printf 'claude-opus-5-5-high  Claude Opus 5.5 (High)\\n'\n",
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("AGY_BIN", str(fake_agy))

    fake_cfg = tmp_path / "config.yaml"
    fake_cfg.write_text(
        "model:\n"
        "  default: org/local-coder-30b\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(fake_cfg))

    r_agy = client.get("/api/v1/models?agent=agy&refresh=true", headers=headers)
    assert r_agy.status_code == 200
    agy_models = r_agy.json()["models"]
    assert len(agy_models) == 2
    assert agy_models[0]["id"] == "gemini-4-neon-high"
    assert agy_models[0]["label"] == "Gemini 4 Neon (High)"

    r_herm = client.get("/api/v1/models?agent=hermes&refresh=true", headers=headers)
    assert r_herm.status_code == 200
    herm_models = r_herm.json()["models"]
    assert any(m["id"] == "org/local-coder-30b" for m in herm_models)


def test_pair_web_allowed_loopback():
    from main import app
    c = TestClient(app, client=("127.0.0.1", 50000))
    res = c.get("/pair")
    assert res.status_code == 200
    assert "<svg" in res.text
    assert "Bridge URL" in res.text
    assert "Pair Token" in res.text


def test_pair_web_allowed_tailscale():
    from main import app
    c = TestClient(app, client=("100.64.0.10", 50000))
    res = c.get("/pair")
    assert res.status_code == 200
    assert "<svg" in res.text


def test_pair_web_forbidden_external():
    from main import app
    c = TestClient(app, client=("203.0.113.10", 50000))
    res = c.get("/pair")
    assert res.status_code == 403
    assert "Access restricted" in res.text


def test_pair_tailscale_success(monkeypatch):
    # Mock subprocess calls to simulate Tailscale verification
    def mock_subprocess_run(*args, **kwargs):
        if args[0][0] == "tailscale" and args[0][1] == "whois":
            return type('MockResult', (), {'stdout': '{"UserProfile": {"LoginName": "test@example.com"}, "Node": {"ComputedName": "test-device"}}', 'returncode': 0})
        elif args[0][0] == "tailscale" and args[0][1] == "status":
            return type('MockResult', (), {'stdout': '{"Self": {"UserID": "test@example.com@ts-id"}}', 'returncode': 0})
        return type('MockResult', (), {'stdout': '', 'returncode': 0})

    # Mock the subprocess.run call
    monkeypatch.setattr("subprocess.run", mock_subprocess_run)
    
    # Set environment variable for owner login
    monkeypatch.setenv("AGENT_INBOX_OWNER_EMAIL", "test@example.com")
    
    # Create a test client with Tailscale IP
    from main import app
    c = TestClient(app, client=("100.64.0.10", 50000))
    
    # Test that the endpoint accepts valid Tailscale IPs
    res = c.post("/api/v1/pair/tailscale")
    assert res.status_code == 200
    assert "access_token" in res.json()


def test_pair_tailscale_forbidden_external(monkeypatch):
    # Test with external IP that should be forbidden
    from main import app
    c = TestClient(app, client=("203.0.113.10", 50000))
    
    # Test that external IP is denied
    res = c.post("/api/v1/pair/tailscale")
    assert res.status_code == 403
    assert "not an authorized Tailscale node" in res.json()["detail"]


def test_health_includes_uptime_and_version(client):
    res = client.get("/api/v1/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["version"] == "0.1.0"
    assert isinstance(data["uptime_seconds"], int)
    assert data["uptime_seconds"] >= 0
    assert isinstance(data["started_at"], str) and "T" in data["started_at"]


def test_thread_pin_and_custom_title(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Older thread (hermes:h1) is pinned and renamed -> should float to top
    patch_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"pinned": True, "custom_title": "Pinned Priority Task"},
        headers=headers,
    )
    assert patch_res.status_code == 200
    patched = patch_res.json()
    assert patched["pinned"] is True
    assert patched["custom_title"] == "Pinned Priority Task"
    assert patched["title"] == "Pinned Priority Task"

    # List should put pinned thread first
    listed = client.get("/api/v1/threads", headers=headers).json()
    assert listed["items"][0]["id"] == "hermes:h1"
    assert listed["items"][0]["pinned"] is True

    # pinned_only filter returns only pinned threads
    pinned_list = client.get("/api/v1/threads?pinned_only=true", headers=headers).json()
    assert pinned_list["total"] == 1
    assert pinned_list["items"][0]["id"] == "hermes:h1"

    # Empty custom_title clears override and restores original title
    clear_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"custom_title": "", "pinned": False},
        headers=headers,
    )
    assert clear_res.status_code == 200
    cleared = clear_res.json()
    assert cleared["pinned"] is False
    assert cleared["custom_title"] is None
    assert cleared["title"] == "Hermes Task"


def test_bulk_thread_state_and_filters(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Bulk star + mark read (with one missing id and one duplicate)
    res = client.post(
        "/api/v1/threads/bulk-state",
        json={
            "thread_ids": ["hermes:h1", "hermes:h1", "agy:missing-id"],
            "patch": {"starred": True, "unread": False},
        },
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["updated_ids"] == ["hermes:h1"]
    assert body["not_found_ids"] == ["agy:missing-id"]
    assert body["updated_count"] == 1

    # starred_only filter returns only starred threads
    starred_list = client.get("/api/v1/threads?starred_only=true", headers=headers).json()
    assert starred_list["total"] == 1
    assert starred_list["items"][0]["id"] == "hermes:h1"
    assert starred_list["items"][0]["starred"] is True

    # running_only filter returns 0 when no thread is running
    running_list = client.get("/api/v1/threads?running_only=true", headers=headers).json()
    assert running_list["total"] == 0


def test_export_thread_markdown(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = client.get("/api/v1/threads/hermes:h1/export", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["thread_id"] == "hermes:h1"
    assert body["filename"].endswith(".md")
    assert body["message_count"] == 2
    assert "# Hermes Task" in body["markdown"]
    assert "## User" in body["markdown"]
    assert "Check server" in body["markdown"]
    assert "## Assistant" in body["markdown"]
    assert "Server is OK" in body["markdown"]

    not_found = client.get("/api/v1/threads/hermes:does-not-exist/export", headers=headers)
    assert not_found.status_code == 404


def test_health_search_index_and_rebuild(client):
    health = client.get("/api/v1/health").json()
    assert "search_index" in health
    assert isinstance(health["search_index"]["indexed_conversations"], int)
    assert isinstance(health["search_index"]["indexed_documents"], int)
    assert isinstance(health["search_index"]["db_size_bytes"], int)

    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = client.post("/api/v1/search/rebuild", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert isinstance(body["indexed_conversations"], int)
    assert isinstance(body["indexed_documents"], int)
    assert body["db_size_bytes"] >= 0


def test_workspace_label_filters_and_labels_endpoint(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Assign labels to hermes:h1
    patch_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"labels": ["ops", "urgent"]},
        headers=headers,
    )
    assert patch_res.status_code == 200

    # Filter by workspace (trailing slash normalized)
    ws_res = client.get("/api/v1/threads?workspace=/home/testuser/", headers=headers).json()
    assert ws_res["total"] >= 1
    assert all(item["workspace"].rstrip("/") == "/home/testuser" for item in ws_res["items"])

    # Filter by label
    lbl_res = client.get("/api/v1/threads?label=urgent", headers=headers).json()
    assert lbl_res["total"] == 1
    assert lbl_res["items"][0]["id"] == "hermes:h1"

    # List aggregated labels
    labels_res = client.get("/api/v1/labels", headers=headers)
    assert labels_res.status_code == 200
    labels = labels_res.json()["labels"]
    assert {"name": "ops", "count": 1} in labels
    assert {"name": "urgent", "count": 1} in labels


def test_thread_stats_endpoint(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Pin and star hermes:h1
    client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"pinned": True, "starred": True, "unread": True},
        headers=headers,
    )

    res = client.get("/api/v1/stats", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == body["active"] + body["archived"]
    assert body["total"] >= 2
    assert body["pinned"] >= 1
    assert body["starred"] >= 1
    assert body["unread"] >= 1
    assert body["by_agent"].get("hermes", 0) >= 1


def test_list_and_delete_uploads(client, tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(upload_dir))

    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Upload a sample file
    up_res = client.post(
        "/api/v1/uploads",
        content=b"hello attachment",
        headers={**headers, "X-Filename": "note.txt", "Content-Type": "text/plain"},
    )
    assert up_res.status_code == 200
    saved_name = os.path.basename(up_res.json()["path"])

    # List uploads
    list_res = client.get("/api/v1/uploads", headers=headers)
    assert list_res.status_code == 200
    listed = list_res.json()
    assert listed["total_count"] == 1
    assert listed["total_bytes"] == len(b"hello attachment")
    assert listed["items"][0]["filename"] == saved_name

    # Delete upload
    del_res = client.delete(f"/api/v1/uploads/{saved_name}", headers=headers)
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True
    assert del_res.json()["freed_bytes"] == len(b"hello attachment")

    # Verify empty list and 404 on second delete
    after_list = client.get("/api/v1/uploads", headers=headers).json()
    assert after_list["total_count"] == 0
    assert client.delete(f"/api/v1/uploads/{saved_name}", headers=headers).status_code == 404


def test_cleanup_uploads_dry_run_and_execute(client, tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads_cleanup"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(upload_dir))

    old_file = upload_dir / "old_attachment.txt"
    new_file = upload_dir / "new_attachment.txt"
    old_file.write_bytes(b"old-data")
    new_file.write_bytes(b"new-data")
    old_ts = time.time() - (40 * 86400)
    os.utime(old_file, (old_ts, old_ts))

    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Dry run reports old file without deleting it
    dry_res = client.post("/api/v1/uploads/cleanup?older_than_days=30&dry_run=true", headers=headers)
    assert dry_res.status_code == 200
    dry_body = dry_res.json()
    assert dry_body["dry_run"] is True
    assert dry_body["deleted_files"] == ["old_attachment.txt"]
    assert dry_body["deleted_count"] == 1
    assert dry_body["freed_bytes"] == len(b"old-data")
    assert old_file.exists()

    # Actual cleanup deletes only old file and keeps new file
    exec_res = client.post("/api/v1/uploads/cleanup?older_than_days=30&dry_run=false", headers=headers)
    assert exec_res.status_code == 200
    exec_body = exec_res.json()
    assert exec_body["dry_run"] is False
    assert exec_body["deleted_files"] == ["old_attachment.txt"]
    assert not old_file.exists()
    assert new_file.exists()


def test_thread_note_save_preserve_and_clear(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Save note with surrounding whitespace
    save_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"note": "  Check deployment logs tomorrow  "},
        headers=headers,
    )
    assert save_res.status_code == 200
    assert save_res.json()["note"] == "Check deployment logs tomorrow"

    # Verify note is returned in thread detail and list
    detail_res = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail_res.status_code == 200
    assert detail_res.json()["note"] == "Check deployment logs tomorrow"

    list_res = client.get("/api/v1/threads", headers=headers).json()
    h1_item = next(item for item in list_res["items"] if item["id"] == "hermes:h1")
    assert h1_item["note"] == "Check deployment logs tomorrow"

    # Patching another field without note preserves existing note
    other_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"starred": True},
        headers=headers,
    )
    assert other_res.status_code == 200
    assert other_res.json()["starred"] is True
    assert other_res.json()["note"] == "Check deployment logs tomorrow"

    # Passing empty/whitespace note clears it to None
    clear_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"note": "   "},
        headers=headers,
    )
    assert clear_res.status_code == 200
    assert clear_res.json()["note"] is None

    after_detail = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    assert after_detail["note"] is None


def test_get_thread_messages_pagination_and_filters(client, tmp_path):
    hermes_db = tmp_path / "hermes_state.db"
    now = time.time() - 500
    hcon = sqlite3.connect(str(hermes_db))
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) VALUES (?, ?, ?, ?, ?, ?)",
        ("h1", "thinking", "Analyzing server metrics", None, now + 1, 1),
    )
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) VALUES (?, ?, ?, ?, ?, ?)",
        ("h1", "tool", "uptime output", "run_command", now + 2, 1),
    )
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) VALUES (?, ?, ?, ?, ?, ?)",
        ("h1", "assistant", "All systems nominal", None, now + 3, 1),
    )
    hcon.commit()
    hcon.close()

    # Unauthenticated request must return 401
    unauth = client.get("/api/v1/threads/hermes:h1/messages")
    assert unauth.status_code == 401

    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Pagination: page 1 (offset=0, limit=2)
    p1 = client.get("/api/v1/threads/hermes:h1/messages?limit=2&offset=0", headers=headers)
    assert p1.status_code == 200
    b1 = p1.json()
    assert b1["thread_id"] == "hermes:h1"
    assert b1["total"] == 5
    assert b1["limit"] == 2
    assert b1["offset"] == 0
    assert b1["has_more"] is True
    assert [m["content"] for m in b1["items"]] == ["Check server", "Server is OK"]

    # Pagination: final page (offset=4, limit=2)
    p3 = client.get("/api/v1/threads/hermes:h1/messages?limit=2&offset=4", headers=headers)
    assert p3.status_code == 200
    b3 = p3.json()
    assert b3["total"] == 5
    assert b3["has_more"] is False
    assert [m["content"] for m in b3["items"]] == ["All systems nominal"]

    # Filter out thinking and tool messages
    filtered = client.get(
        "/api/v1/threads/hermes:h1/messages?include_thinking=false&include_tools=false",
        headers=headers,
    )
    assert filtered.status_code == 200
    bf = filtered.json()
    assert bf["total"] == 3
    assert bf["has_more"] is False
    assert all(m["role"] not in ("thinking", "tool") for m in bf["items"])

    # Reverse order (latest first)
    desc = client.get("/api/v1/threads/hermes:h1/messages?order=desc&limit=2", headers=headers)
    assert desc.status_code == 200
    bd = desc.json()
    assert bd["total"] == 5
    assert bd["has_more"] is True
    assert [m["content"] for m in bd["items"]] == ["All systems nominal", "uptime output"]

    # Non-existent thread returns 404
    missing = client.get("/api/v1/threads/hermes:does-not-exist/messages", headers=headers)
    assert missing.status_code == 404


def test_list_stale_threads_excludes_pinned_and_starred(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # With days=0, hermes:h1 (updated 600s ago) is stale
    res = client.get("/api/v1/threads/stale?days=0", headers=headers)
    assert res.status_code == 200
    body = res.json()
    stale_ids = [item["id"] for item in body["items"]]
    assert "hermes:h1" in stale_ids

    # Pinning hermes:h1 excludes it by default
    client.patch("/api/v1/threads/hermes:h1/state", json={"pinned": True}, headers=headers)
    res_after_pin = client.get("/api/v1/threads/stale?days=0", headers=headers).json()
    assert "hermes:h1" not in [item["id"] for item in res_after_pin["items"]]

    # Explicitly setting exclude_pinned=false includes it again
    res_include_pin = client.get("/api/v1/threads/stale?days=0&exclude_pinned=false", headers=headers).json()
    assert "hermes:h1" in [item["id"] for item in res_include_pin["items"]]


def test_devices_list_revoke_and_legacy_jwt_compat(client):
    import jwt as pyjwt
    from agent_inbox_bridge.state_store import StateStore

    # Unauthenticated requests must return 401
    assert client.get("/api/v1/devices").status_code == 401
    assert client.delete("/api/v1/devices/unknown").status_code == 401

    # Pair two devices
    p1 = client.post("/api/v1/pair/create").json()
    t1 = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": p1["pair_token"], "device_name": "Pixel-9"},
    ).json()["access_token"]
    h1 = {"Authorization": f"Bearer {t1}"}

    p2 = client.post("/api/v1/pair/create").json()
    t2 = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": p2["pair_token"], "device_name": "Tablet-S9"},
    ).json()["access_token"]
    h2 = {"Authorization": f"Bearer {t2}"}

    # List devices as Pixel-9
    res = client.get("/api/v1/devices", headers=h1)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    by_name = {d["device_name"]: d for d in body["items"]}
    assert by_name["Pixel-9"]["is_current"] is True
    assert by_name["Tablet-S9"]["is_current"] is False
    assert by_name["Pixel-9"]["revoked"] is False
    assert by_name["Tablet-S9"]["revoked"] is False

    tablet_id = by_name["Tablet-S9"]["device_id"]

    # Revoke Tablet-S9 from Pixel-9
    rev = client.delete(f"/api/v1/devices/{tablet_id}", headers=h1)
    assert rev.status_code == 200
    rev_body = rev.json()
    assert rev_body["device_id"] == tablet_id
    assert rev_body["device_name"] == "Tablet-S9"
    assert rev_body["revoked"] is True
    assert rev_body["revoked_at"]

    # Revoked device token is rejected immediately
    assert client.get("/api/v1/threads", headers=h2).status_code == 401
    assert client.get("/api/v1/devices", headers=h2).status_code == 401

    # Active device token still works
    res_active = client.get("/api/v1/devices", headers=h1)
    assert res_active.status_code == 200
    assert res_active.json()["total"] == 1
    assert res_active.json()["items"][0]["device_name"] == "Pixel-9"

    # include_revoked=true returns both devices
    res_all = client.get("/api/v1/devices?include_revoked=true", headers=h1)
    assert res_all.status_code == 200
    assert res_all.json()["total"] == 2
    all_by_name = {d["device_name"]: d for d in res_all.json()["items"]}
    assert all_by_name["Tablet-S9"]["revoked"] is True
    assert all_by_name["Tablet-S9"]["revoked_at"] is not None

    # Revoke non-existent device returns 404
    assert client.delete("/api/v1/devices/does-not-exist", headers=h1).status_code == 404

    # Backward compatibility: legacy JWT without jti claim still authenticates
    store = StateStore()
    secret = store._get_config_value("jwt_secret")
    legacy_token = pyjwt.encode(
        {"sub": "mobile", "device": "LegacyPhone", "exp": int(time.time()) + 3600},
        secret,
        algorithm="HS256",
    )
    legacy_res = client.get("/api/v1/devices", headers={"Authorization": f"Bearer {legacy_token}"})
    assert legacy_res.status_code == 200

def test_thread_snooze_until_filter_expiry_and_stats(client):
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Invalid ISO-8601 timestamp is rejected with 422
    bad_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"snooze_until": "not-a-timestamp"},
        headers=headers,
    )
    assert bad_res.status_code == 422

    # Set future snooze_until
    future_iso = "2099-01-01T00:00:00+00:00"
    snooze_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"snooze_until": f"  {future_iso}  "},
        headers=headers,
    )
    assert snooze_res.status_code == 200
    assert snooze_res.json()["snooze_until"] == future_iso

    # Returned in thread detail
    detail_res = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail_res.status_code == 200
    assert detail_res.json()["snooze_until"] == future_iso

    # snoozed_only=true returns only snoozed thread
    snoozed_list = client.get("/api/v1/threads?snoozed_only=true", headers=headers).json()
    assert [item["id"] for item in snoozed_list["items"]] == ["hermes:h1"]

    # include_snoozed=false excludes snoozed thread
    unsnoozed_list = client.get("/api/v1/threads?include_snoozed=false", headers=headers).json()
    assert "hermes:h1" not in [item["id"] for item in unsnoozed_list["items"]]

    # Stats count includes snoozed=1
    stats = client.get("/api/v1/stats", headers=headers).json()
    assert stats["snoozed"] == 1

    # Patching another field preserves snooze_until
    star_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"starred": True},
        headers=headers,
    )
    assert star_res.status_code == 200
    assert star_res.json()["starred"] is True
    assert star_res.json()["snooze_until"] == future_iso

    # Expired (past) snooze_until automatically resurfaces as None
    past_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"snooze_until": "2020-01-01T00:00:00+00:00"},
        headers=headers,
    )
    assert past_res.status_code == 200
    assert past_res.json()["snooze_until"] is None
    assert client.get("/api/v1/threads?snoozed_only=true", headers=headers).json()["total"] == 0
    assert client.get("/api/v1/stats", headers=headers).json()["snoozed"] == 0

    # Set again and clear explicitly with empty string
    client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"snooze_until": future_iso},
        headers=headers,
    )
    clear_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"snooze_until": "   "},
        headers=headers,
    )
    assert clear_res.status_code == 200
    assert clear_res.json()["snooze_until"] is None
    assert client.get("/api/v1/threads/hermes:h1", headers=headers).json()["snooze_until"] is None


def test_health_diagnostics_disk_db_size_and_active_devices(client):
    res0 = client.get("/api/v1/health")
    assert res0.status_code == 200
    body0 = res0.json()
    assert body0["status"] == "ok"
    assert isinstance(body0["state_db_size_bytes"], int) and body0["state_db_size_bytes"] > 0
    assert body0["active_devices"] == 0
    assert body0["total_devices"] == 0
    assert body0["tracked_thread_states"] == 0
    assert isinstance(body0["disk_free_bytes"], int) and body0["disk_free_bytes"] > 0
    assert isinstance(body0["disk_total_bytes"], int) and body0["disk_total_bytes"] >= body0["disk_free_bytes"]
    assert body0["disk"]["free_bytes"] == body0["disk_free_bytes"]
    assert body0["disk"]["total_bytes"] == body0["disk_total_bytes"]
    assert body0["disk"]["used_bytes"] >= 0

    # Pair 2 devices
    p1 = client.post("/api/v1/pair/create").json()
    t1 = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": p1["pair_token"], "device_name": "Phone-A"},
    ).json()["access_token"]
    h1 = {"Authorization": f"Bearer {t1}"}

    p2 = client.post("/api/v1/pair/create").json()
    client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": p2["pair_token"], "device_name": "Tablet-B"},
    )

    body1 = client.get("/api/v1/health").json()
    assert body1["active_devices"] == 2
    assert body1["total_devices"] == 2

    # Revoke Tablet-B -> active_devices drops to 1, total_devices remains 2
    devices = client.get("/api/v1/devices", headers=h1).json()["items"]
    tablet_id = next(d["device_id"] for d in devices if d["device_name"] == "Tablet-B")
    assert client.delete(f"/api/v1/devices/{tablet_id}", headers=h1).status_code == 200

    body2 = client.get("/api/v1/health").json()
    assert body2["active_devices"] == 1
    assert body2["total_devices"] == 2

    # Mutate a thread state -> tracked_thread_states increments
    assert client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"pinned": True},
        headers=h1,
    ).status_code == 200
    body3 = client.get("/api/v1/health").json()
    assert body3["tracked_thread_states"] >= 1


def test_is_allowed_pair_ip_boundaries():
    from agent_inbox_bridge.main import is_allowed_pair_ip

    for allowed in (
        "testclient",
        "127.0.0.1",
        "::1",
        "100.64.0.1",
        "100.127.255.254",
        "fd7a:115c:a1e0::1",
    ):
        assert is_allowed_pair_ip(allowed) is True, f"Expected allowed: {allowed}"

    for denied in (
        None,
        "",
        "198.51.100.10",
        "10.0.0.1",
        "8.8.8.8",
        "2001:db8::1",
        "not-an-ip",
    ):
        assert is_allowed_pair_ip(denied) is False, f"Expected denied: {denied}"


def test_label_rename_merge_and_delete(client):
    p = client.post("/api/v1/pair/create").json()
    token = client.post(
        "/api/v1/pair/exchange",
        json={"pair_token": p["pair_token"], "device_name": "TestPhone"},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Assign labels to two threads (one already has the target label to test deduplication/merge)
    assert client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"labels": ["bug", "urgent"]},
        headers=headers,
    ).status_code == 200
    assert client.patch(
        "/api/v1/threads/agy:a1/state",
        json={"labels": ["bug", "defect"]},
        headers=headers,
    ).status_code == 200

    # Validation errors: empty or identical names -> 422
    assert client.post(
        "/api/v1/labels/rename",
        json={"old_name": "bug", "new_name": "   "},
        headers=headers,
    ).status_code == 422
    assert client.post(
        "/api/v1/labels/rename",
        json={"old_name": "bug", "new_name": "bug"},
        headers=headers,
    ).status_code == 422

    # Rename & merge "bug" -> "defect"
    rename_res = client.post(
        "/api/v1/labels/rename",
        json={"old_name": " bug ", "new_name": " defect "},
        headers=headers,
    )
    assert rename_res.status_code == 200
    rename_body = rename_res.json()
    assert rename_body["old_name"] == "bug"
    assert rename_body["new_name"] == "defect"
    assert rename_body["updated_count"] == 2

    # Verify thread labels updated and deduplicated
    t1 = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    t2 = client.get("/api/v1/threads/agy:a1", headers=headers).json()
    assert t1["labels"] == ["defect", "urgent"]
    assert t2["labels"] == ["defect"]

    # Verify /api/v1/labels reflects the merge
    labels_after_rename = {
        item["name"]: item["count"]
        for item in client.get("/api/v1/labels", headers=headers).json()["labels"]
    }
    assert "bug" not in labels_after_rename
    assert labels_after_rename["defect"] == 2
    assert labels_after_rename["urgent"] == 1

    # Delete "defect" across all threads
    del_res = client.delete("/api/v1/labels/defect", headers=headers)
    assert del_res.status_code == 200
    assert del_res.json() == {"name": "defect", "updated_count": 2}

    # Verify removal
    assert client.get("/api/v1/threads/hermes:h1", headers=headers).json()["labels"] == ["urgent"]
    assert client.get("/api/v1/threads/agy:a1", headers=headers).json()["labels"] == []
    labels_after_delete = {
        item["name"]: item["count"]
        for item in client.get("/api/v1/labels", headers=headers).json()["labels"]
    }
    assert "defect" not in labels_after_delete
    assert labels_after_delete["urgent"] == 1

    # Deleting non-existent label returns updated_count=0
    del_missing = client.delete("/api/v1/labels/nonexistent", headers=headers)
    assert del_missing.status_code == 200
    assert del_missing.json() == {"name": "nonexistent", "updated_count": 0}


def test_search_threads_metadata_fields(client):
    """Test that search includes custom_title, note, and labels in metadata, plus has_note filter."""
    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Set metadata on hermes:h1
    res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={
            "custom_title": "Custom Title Test",
            "note": "部署共有チェックリスト確認済み",
            "labels": ["release-blocker", "qa"],
        },
        headers=headers,
    )
    assert res.status_code == 200

    # Search by custom title, note, and label
    for q in ("Custom Title Test", "チェックリスト", "release-blocker"):
        search_res = client.get("/api/v1/threads", params={"q": q}, headers=headers)
        assert search_res.status_code == 200
        ids = [t["id"] for t in search_res.json()["items"]]
        assert ids == ["hermes:h1"]

    # has_note=true returns only threads with non-empty note
    note_res = client.get("/api/v1/threads", params={"has_note": "true"}, headers=headers)
    assert note_res.status_code == 200
    assert [t["id"] for t in note_res.json()["items"]] == ["hermes:h1"]

    # Clearing note removes it from has_note=true
    clear_res = client.patch(
        "/api/v1/threads/hermes:h1/state",
        json={"note": ""},
        headers=headers,
    )
    assert clear_res.status_code == 200
    note_after = client.get("/api/v1/threads", params={"has_note": "true"}, headers=headers)
    assert note_after.status_code == 200
    assert note_after.json()["total"] == 0

def test_get_thread_messages_filters(client, monkeypatch):
    """Test message filtering by role, multi-term q, tool_name, pagination, and invalid role 422."""
    from agent_inbox_bridge.models import ThreadMessage
    import agent_inbox_bridge.main as bridge_main

    pair = client.post("/api/v1/pair/create").json()
    token = client.post("/api/v1/pair/exchange", json={"pair_token": pair["pair_token"]}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    sample_messages = [
        ThreadMessage(id="m1", role="user", content="Please check database latency", timestamp="2026-12-11T00:00:01Z"),
        ThreadMessage(id="m2", role="thinking", content="Inspecting SQL query plan", timestamp="2026-12-11T00:00:02Z"),
        ThreadMessage(id="m3", role="tool", content="rows=1200 latency=450ms", tool_name="run_sql_query", timestamp="2026-12-11T00:00:03Z"),
        ThreadMessage(id="m4", role="assistant", content="Database latency is caused by missing index", timestamp="2026-12-11T00:00:04Z"),
        ThreadMessage(id="m5", role="user", content="Thanks, apply the index fix", timestamp="2026-12-11T00:00:05Z"),
    ]
    monkeypatch.setattr(bridge_main.HermesAdapter, "get_messages", staticmethod(lambda _ext_id: list(sample_messages)))

    # Multi-term case-insensitive AND search
    r1 = client.get("/api/v1/threads/hermes:h1/messages", params={"q": "database latency"}, headers=headers)
    assert r1.status_code == 200
    assert r1.json()["total"] == 2
    assert [m["id"] for m in r1.json()["items"]] == ["m1", "m4"]

    # tool_name search
    r2 = client.get("/api/v1/threads/hermes:h1/messages", params={"q": "run_sql_query"}, headers=headers)
    assert r2.status_code == 200
    assert [m["id"] for m in r2.json()["items"]] == ["m3"]

    # role filter
    r3 = client.get("/api/v1/threads/hermes:h1/messages", params={"role": "user"}, headers=headers)
    assert r3.status_code == 200
    assert [m["id"] for m in r3.json()["items"]] == ["m1", "m5"]

    # combined q + role
    r4 = client.get("/api/v1/threads/hermes:h1/messages", params={"q": "index", "role": "assistant"}, headers=headers)
    assert r4.status_code == 200
    assert [m["id"] for m in r4.json()["items"]] == ["m4"]

    # q + desc + pagination
    r5 = client.get(
        "/api/v1/threads/hermes:h1/messages",
        params={"q": "database latency", "order": "desc", "limit": 1, "offset": 0},
        headers=headers,
    )
    assert r5.status_code == 200
    assert r5.json()["total"] == 2
    assert r5.json()["has_more"] is True
    assert [m["id"] for m in r5.json()["items"]] == ["m4"]

    # invalid role -> 422
    r6 = client.get("/api/v1/threads/hermes:h1/messages", params={"role": "invalid_role"}, headers=headers)
    assert r6.status_code == 422


def test_read_log_tail_strips_ansi_and_caps_lines(tmp_path):
    from agent_inbox_bridge.adapters import read_log_tail

    log = tmp_path / "run.log"
    log.write_bytes(
        b"\x1b[32m[ok]\x1b[0m compiling\r\n"
        b"\n"
        b"--- [2026-12-12T00:00:00+00:00] dispatch agy:a1 ---\n"
        + b"line-%d\n" % 42
        + b"x" * 900 + b"\n"
    )
    tail = read_log_tail(str(log), max_lines=5)
    assert "[ok] compiling" in tail
    assert not any(line.startswith("--- [") for line in tail)
    assert "line-42" in tail
    assert max(len(line) for line in tail) <= 400
    assert read_log_tail("", 5) == []
    assert read_log_tail(str(tmp_path / "missing.log"), 5) == []


def test_thread_run_status_live(client, tmp_path, monkeypatch):
    headers = _get_auth_headers(client)
    fake_bin = tmp_path / "fake_run_agent.sh"
    fake_bin.write_text(
        "#!/usr/bin/env bash\n"
        "echo 'working line 1'\n"
        "sleep 1.2\n"
        "echo 'done line 2'\n",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    monkeypatch.setenv("AGY_BIN", str(fake_bin))
    monkeypatch.setenv("HERMES_BIN", str(fake_bin))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    # 未実行 → running=false で 200（404 にしない: 画面のポーリングを止めない）
    r_idle = client.get("/api/v1/threads/agy:a1/run", headers=headers)
    assert r_idle.status_code == 200
    assert r_idle.json()["running"] is False

    r = client.post("/api/v1/threads/agy:a1/reply", headers=headers, json={"message": "go"})
    assert r.status_code == 202

    time.sleep(0.5)
    run = client.get("/api/v1/threads/agy:a1/run", headers=headers).json()
    assert run["running"] is True
    assert run["agent"] == "agy"
    assert run["pid"] > 0
    assert run["started_at"] is not None
    assert run["elapsed_seconds"] >= 0.3
    assert any("working line 1" in line for line in run["tail"])

    active = client.get("/api/v1/runs", headers=headers).json()
    assert active["total"] >= 1
    assert any(item["thread_id"] == "agy:a1" for item in active["runs"])

    deadline = time.time() + 10
    final = run
    while time.time() < deadline:
        final = client.get("/api/v1/threads/agy:a1/run", headers=headers).json()
        if not final["running"]:
            break
        time.sleep(0.2)
    assert final["running"] is False
    assert final["exit_code"] == 0
    assert final["finished_at"] is not None
    assert final["elapsed_seconds"] >= 1.0
    assert any("done line 2" in line for line in final["tail"])
