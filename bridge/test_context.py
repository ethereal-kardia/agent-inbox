"""B64: GET /api/v1/threads/{thread_id}/context の回帰テスト。

方針:
- 実DBは使わない。tmp の Hermes/OpenCode DB と test_bridge.client の隔離 state DB のみ。
- 「実測できるものだけ実測」を固定する: 未知モデルは context_length=null、
  agy は used_tokens=null、推計式は英日混在で固定、認証必須、DBが無くても503にしない。
"""

import json
import os
import sqlite3
import sys
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_inbox_bridge.main as bridge_main  # noqa: E402
from agent_inbox_bridge import context_catalog  # noqa: E402


def _seed_catalog(tmp_path, monkeypatch, limits):
    """provider の /v1/models を叩かずに、その取得結果だけを差し込む（数字は実測スナップショット）。"""
    seed = tmp_path / "context_catalog_seed.json"
    seed.write_text(json.dumps({"fetched_at": time.time(), "limits": limits}), encoding="utf-8")
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(seed))
    context_catalog.reset_for_tests()
from agent_inbox_bridge.context_usage import estimate_tokens  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402


def _make_empty_config(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model:\n  default: dummy-model\n", encoding="utf-8")
    return cfg


def _seed_hermes_db(path, model="deepseek-v4.1-flash"):
    """HermesAdapter.get_threads が読む列 + 使用量用の列を持つDBを作る。"""
    con = sqlite3.connect(str(path))
    con.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            display_name TEXT, title TEXT, cwd TEXT,
            last_activity_at REAL, started_at REAL, last_read_at REAL,
            message_count INTEGER, ended_at REAL, archived INTEGER,
            pinned INTEGER, hidden INTEGER, last_activity_description TEXT,
            model TEXT, input_tokens INTEGER, output_tokens INTEGER,
            cache_read_tokens INTEGER, estimated_cost_usd REAL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT, role TEXT, content TEXT, tool_name TEXT,
            timestamp REAL, active INTEGER, reasoning TEXT
        )
        """
    )
    now = time.time()
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "hc1", "Ctx Test", "Ctx Test", "/home/testuser",
            now, now - 60, None, 3, None, 0, 0, 0, "done",
            model, 1000, 200, 50, 0.0123,
        ),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active, reasoning) "
        "VALUES (?,?,?,?,?,?,?)",
        ("hc1", "user", "a" * 4000, None, now - 3, 1, None),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active, reasoning) "
        "VALUES (?,?,?,?,?,?,?)",
        ("hc1", "assistant", "あいうえお", None, now - 2, 1, "abcdefgh"),
    )
    # inactive は数えない
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active, reasoning) "
        "VALUES (?,?,?,?,?,?,?)",
        ("hc1", "user", "z" * 8000, None, now - 1, 0, None),
    )
    con.commit()
    con.close()


def test_estimate_tokens_mixed_language():
    assert estimate_tokens(None) == 0
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("あいうえお") == 5
    # ASCII 4文字=1 + 非ASCII 5文字=5
    assert estimate_tokens("abcdあいうえお") == 6


def test_hermes_context_usage_estimated_and_cumulative(client, tmp_path, monkeypatch):
    db = tmp_path / "hermes_ctx.db"
    _seed_hermes_db(db)
    monkeypatch.setenv("HERMES_STATE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(_make_empty_config(tmp_path)))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)
    _seed_catalog(tmp_path, monkeypatch, {"opencode-go/deepseek-v4.1-flash": 1000000})

    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads/hermes:hc1/context", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["thread_id"] == "hermes:hc1"
    assert body["agent"] == "hermes"
    assert body["model"] == "deepseek-v4.1-flash"
    # opencode-go /v1/models の limit.context（実測カタログ）がそのまま出る
    assert body["context_length"] == 1000000
    assert body["context_length_source"] == "provider_catalog"
    # 4000/4 + 5 + reasoning 8/4=2 = 1007（inactive 8000文字は数えない）
    assert body["used_tokens"] == 1007
    assert body["used_tokens_source"] == "estimated"
    assert body["cumulative"] == {
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_tokens": 50,
        "estimated_cost_usd": 0.0123,
    }
    assert body["percent"] == round(1007 * 100.0 / 1000000, 1)
    assert body["message_count"] == 3


def test_unknown_model_context_length_is_null(client, tmp_path, monkeypatch):
    db = tmp_path / "hermes_unknown.db"
    _seed_hermes_db(db, model="mystery-local-model-9000")
    monkeypatch.setenv("HERMES_STATE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(_make_empty_config(tmp_path)))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)

    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads/hermes:hc1/context", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["model"] == "mystery-local-model-9000"
    assert body["context_length"] is None
    assert body["context_length_source"] is None
    assert body["percent"] is None
    # 使用量の推計自体は可能（上限が無いだけ）
    assert body["used_tokens"] == 1007
    assert body["used_tokens_source"] == "estimated"


def test_context_length_from_config(client, tmp_path, monkeypatch):
    db = tmp_path / "hermes_cfg.db"
    _seed_hermes_db(db, model="mystery-local-model-9000")
    cfg = tmp_path / "config_ctx.yaml"
    cfg.write_text("model:\n  context_length: 65536\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_STATE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)

    headers = _get_auth_headers(client)
    body = client.get("/api/v1/threads/hermes:hc1/context", headers=headers).json()
    assert body["context_length"] == 65536
    assert body["context_length_source"] == "config"


def test_context_length_from_model_overrides(client, tmp_path, monkeypatch):
    """model_overrides（Hermes の実効値）が既知モデル表より優先されること。

    deepseek-v4.1-flash は表では 1M だが、model_overrides で 262144 に絞っていれば
    アプリの表示も 262144 でなければ「見えてる値と実態が違う」状態になる。
    """
    db = tmp_path / "hermes_mo.db"
    _seed_hermes_db(db, model="deepseek-v4.1-flash")
    cfg = tmp_path / "config_mo.yaml"
    cfg.write_text(
        "model:\n"
        "  default: deepseek-v4.1-flash\n"
        "model_overrides:\n"
        "  opencode-go:\n"
        "    deepseek-v4.1-flash:\n"
        "      context_window: 262144\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_STATE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)

    headers = _get_auth_headers(client)
    body = client.get("/api/v1/threads/hermes:hc1/context", headers=headers).json()
    assert body["context_length"] == 262144
    assert body["context_length_source"] == "model_overrides"
    assert body["percent"] == round(1007 * 100.0 / 262144, 1)


def test_context_length_from_env_override(client, tmp_path, monkeypatch):
    db = tmp_path / "hermes_env.db"
    _seed_hermes_db(db, model="mystery-local-model-9000")
    monkeypatch.setenv("HERMES_STATE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(_make_empty_config(tmp_path)))
    monkeypatch.setenv(
        "AGENT_INBOX_CONTEXT_OVERRIDES",
        json.dumps({"mystery-local-model-9000": 32768}),
    )

    headers = _get_auth_headers(client)
    body = client.get("/api/v1/threads/hermes:hc1/context", headers=headers).json()
    assert body["context_length"] == 32768
    assert body["context_length_source"] == "env_override"


def test_agy_used_tokens_is_null(client):
    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads/agy:a1/context", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["agent"] == "agy"
    assert body["model"] is None
    assert body["context_length"] is None
    assert body["used_tokens"] is None
    assert body["used_tokens_source"] == "unavailable"
    assert body["percent"] is None
    assert body["cumulative"]["input_tokens"] is None
    assert body["message_count"] == 4


def test_opencode_context_usage(client, tmp_path, monkeypatch):
    db = tmp_path / "opencode_ctx.db"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, directory TEXT, "
        "time_created INTEGER, time_updated INTEGER, parent_id TEXT, time_archived INTEGER, "
        "model TEXT, cost REAL, tokens_input INTEGER, tokens_output INTEGER, tokens_cache_read INTEGER)"
    )
    con.execute(
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
    )
    con.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, "
        "time_created INTEGER, data TEXT)"
    )
    con.execute(
        "INSERT INTO session VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "ses_ctx1", "OC Ctx", "/home/testuser", 1000, 2000, None, None,
            json.dumps({"id": "qwen3-coder-30b", "providerID": "local"}),
            0.5, 100, 20, 5,
        ),
    )
    con.execute(
        "INSERT INTO message VALUES ('m1', 'ses_ctx1', 1000, ?)",
        (json.dumps({"role": "assistant"}),),
    )
    con.execute(
        "INSERT INTO part VALUES ('p1', 'm1', 'ses_ctx1', 1000, ?)",
        (json.dumps({"type": "text", "text": "abcd"}),),
    )
    con.execute(
        "INSERT INTO message VALUES ('m2', 'ses_ctx1', 2000, ?)",
        (json.dumps({"role": "assistant"}),),
    )
    con.execute(
        "INSERT INTO part VALUES ('p2', 'm2', 'ses_ctx1', 2000, ?)",
        (json.dumps({"type": "reasoning", "text": "あいうえお"}),),
    )
    con.commit()
    con.close()

    monkeypatch.setenv("OPENCODE_DB", str(db))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(_make_empty_config(tmp_path)))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)

    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads/opencode:ses_ctx1/context", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["agent"] == "opencode"
    assert body["model"] == "qwen3-coder-30b"
    # ローカル配備の窓は recipe（max_model_len）でしか分からない。opencode の DB には
    # モデル名しか無いので上限は「不明」を返す（ベンダ公表値で埋めない）。
    assert body["context_length"] is None
    assert body["context_length_source"] is None
    assert body["percent"] is None
    assert body["used_tokens"] == 6
    assert body["used_tokens_source"] == "estimated"
    assert body["cumulative"] == {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_tokens": 5,
        "estimated_cost_usd": 0.5,
    }
    assert body["message_count"] == 2


def test_context_requires_auth(client):
    r = client.get("/api/v1/threads/hermes:h1/context")
    assert r.status_code == 401


def test_missing_db_returns_null_not_503(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "does_not_exist.db"))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(_make_empty_config(tmp_path)))
    summary = ThreadSummary(
        id="hermes:ghost",
        agent="hermes",
        external_id="ghost",
        title="Ghost",
        snippet="",
        status="idle",
        workspace="",
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=0,
    )
    monkeypatch.setattr(bridge_main, "_find_thread", lambda _tid: summary)

    headers = _get_auth_headers(client)
    r = client.get("/api/v1/threads/hermes:ghost/context", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["used_tokens"] is None
    assert body["used_tokens_source"] == "unavailable"
    assert body["context_length"] is None
    assert body["cumulative"]["input_tokens"] is None


def test_remote_limits_come_from_provider_catalog(tmp_path, monkeypatch):
    """リモートの上限は provider の /v1/models 実測カタログから引く（コードに数字を置かない）。"""
    from agent_inbox_bridge.context_usage import resolve_context_length

    _seed_catalog(tmp_path, monkeypatch, {
        "openrouter/z-ai/glm-5.2": 1048576,
        "openrouter/deepseek/deepseek-v4-pro": 1048576,
    })
    assert resolve_context_length("openrouter/z-ai/glm-5.2") == (1048576, "provider_catalog")
    assert resolve_context_length("deepseek/deepseek-v4-pro") == (1048576, "provider_catalog")
    assert resolve_context_length("glm-5.2") == (1048576, "provider_catalog")
    # カタログに無いモデルは推測しない
    assert resolve_context_length("mystery-model-9000") == (None, None)
    # ローカル配備は provider カタログを引かない（配備側の実測が根拠）
    assert resolve_context_length("vllm/glm-5.2") == (None, None)


def test_local_deployed_probe_used_when_recipe_unknown(tmp_path, monkeypatch):
    """recipe が auto のローカル配備は Hermes の probe キャッシュ（実測）を使う。"""
    from agent_inbox_bridge.context_usage import resolve_context_length

    cache = tmp_path / "ctx_cache.yaml"
    cache.write_text(
        "context_lengths:\n"
        "  deepseek-v4-flash-0731@http://127.0.0.1:8000/v1: 500000\n",
        encoding="utf-8",
    )
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model:\n  default: dummy\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_CONTEXT_CACHE_YAML", str(cache))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg))
    monkeypatch.delenv("AGENT_INBOX_CONTEXT_OVERRIDES", raising=False)
    _seed_catalog(tmp_path, monkeypatch, {})

    assert resolve_context_length("vllm/deepseek-v4-flash-0731") == (500000, "deployed_probe")


def test_catalog_parses_provider_payloads(tmp_path, monkeypatch):
    """カタログは provider のレスポンス形から読む。数字はどこにも書かない。"""
    payloads = {
        "http://catalog.example/opencode/v1/models": {
            "data": [{"id": "deepseek-v4.1-flash", "limit": {"context": 1000000, "output": 384000}}]
        },
        "https://openrouter.ai/api/v1/models": {
            "data": [
                {"id": "z-ai/glm-5.2", "context_length": 1048576},
                {"id": "deepseek/deepseek-v4-pro", "context_length": 1048576},
            ]
        },
        "https://generativelanguage.googleapis.com/v1beta/models?key=testkey": {
            "models": [{"name": "models/gemini-3.8-flash", "inputTokenLimit": 1048576}]
        },
        "http://local.example:8080/v1/models": {
            "data": [{"id": "glm-5.3-flash", "max_model_len": 524288}]
        },
    }
    monkeypatch.setattr(
        context_catalog, "_http_json", lambda url, headers=None: payloads.get(url)
    )
    monkeypatch.setattr(
        context_catalog, "_hermes_env", lambda: {"OPENCODE_GO_API_KEY": "k", "GOOGLE_API_KEY": "testkey"}
    )
    monkeypatch.setattr(
        context_catalog,
        "_hermes_runtime",
        lambda: {"provider": "opencode-go", "base_url": "http://catalog.example/opencode/v1"},
    )
    monkeypatch.setattr(
        context_catalog, "_local_api_bases", lambda: {"vllm/glm-5.3-flash": "http://local.example:8080"}
    )
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(tmp_path / "catalog.json"))
    context_catalog.reset_for_tests()

    limits = context_catalog._fetch_all()
    assert limits == {
        "opencode-go/deepseek-v4.1-flash": 1000000,
        "openrouter/z-ai/glm-5.2": 1048576,
        "openrouter/deepseek/deepseek-v4-pro": 1048576,
        "gemini/gemini-3.8-flash": 1048576,
        "vllm/glm-5.3-flash": 524288,
    }


def test_catalog_survives_provider_failure(tmp_path, monkeypatch):
    """取れない provider があっても、取れた分だけで動く。"""
    monkeypatch.setattr(
        context_catalog,
        "_http_json",
        lambda url, headers=None: {"data": [{"id": "z-ai/glm-5.2", "context_length": 1048576}]}
        if "openrouter" in url
        else None,
    )
    monkeypatch.setattr(context_catalog, "_hermes_env", lambda: {})
    monkeypatch.setattr(context_catalog, "_hermes_runtime", lambda: {})
    monkeypatch.setattr(context_catalog, "_local_api_bases", lambda: {})
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(tmp_path / "catalog.json"))
    context_catalog.reset_for_tests()

    assert context_catalog._fetch_all() == {"openrouter/z-ai/glm-5.2": 1048576}
