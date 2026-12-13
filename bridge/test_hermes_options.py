import json
import time
from test_bridge import _get_auth_headers, client  # noqa: F401


def test_hermes_models_include_hset_metadata(client, tmp_path, monkeypatch):  # noqa: F811
    from adapters import ModelCatalog

    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text(
        "model:\n"
        "  default: nvidia/Qwen3.8-Flash-Next-FP4-Local\n"
        "  context_length: 262144\n"
        "agent:\n"
        "  reasoning_effort: medium\n"
        "  reasoning_overrides:\n"
        "    gemini-3-8-flash: low\n",
        encoding="utf-8",
    )
    ctx_json = tmp_path / "model_contexts.json"
    ctx_json.write_text(json.dumps({"gemini/gemini-3.8-flash": 131072}), encoding="utf-8")
    reg_sh = tmp_path / "model_registry.sh"
    reg_sh.write_text(
        'GEMINI_MODELS=("gemini/gemini-3.8-flash")\n'
        'OPENROUTER_MODELS=()\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg_yaml))
    monkeypatch.setenv("HERMES_MODEL_CONTEXTS_JSON", str(ctx_json))
    monkeypatch.setenv("MODEL_REGISTRY_FILE", str(reg_sh))
    # 上限は provider の /v1/models 実測から来る（ここでは取得結果だけを差し込む）
    from agent_inbox_bridge import context_catalog

    seed = tmp_path / "catalog.json"
    seed.write_text(
        json.dumps({"fetched_at": time.time(), "limits": {"gemini/gemini-3.8-flash": 1048576}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(seed))
    context_catalog.reset_for_tests()
    ModelCatalog._cache.clear()

    headers = _get_auth_headers(client)
    res = client.get("/api/v1/models?agent=hermes&refresh=true", headers=headers)
    assert res.status_code == 200
    models = {m["id"]: m for m in res.json()["models"]}
    assert "gemini/gemini-3.8-flash" in models
    g = models["gemini/gemini-3.8-flash"]
    assert g["default_context_length"] == 131072
    assert g["max_context_length"] == 1048576
    assert 131072 in g["context_options"]
    assert 1048576 in g["context_options"]
    assert g["default_reasoning"] == "low"
    assert g["reasoning_options"] == ["none", "low", "medium", "high"]


def test_create_hermes_session_with_reasoning_and_context(client, tmp_path, monkeypatch):  # noqa: F811
    captured = {}

    class DummyProc:
        pid = 43210

        def wait(self):
            return 0

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        return DummyProc()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    fake_hermes = tmp_path / "hermes"
    fake_hermes.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_hermes.chmod(0o755)
    ctx_json = tmp_path / "model_contexts.json"
    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text("model:\n  default: other/model\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_BIN", str(fake_hermes))
    monkeypatch.setenv("HERMES_MODEL_CONTEXTS_JSON", str(ctx_json))
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg_yaml))

    headers = _get_auth_headers(client)
    res = client.post(
        "/api/v1/threads",
        json={
            "agent": "hermes",
            "prompt": "Hello with options",
            "model": "gemini/gemini-3.8-flash",
            "context_length": 131072,
            "reasoning_effort": "low",
        },
        headers=headers,
    )
    assert res.status_code == 202
    assert "--provider" in captured["cmd"]
    assert "gemini" in captured["cmd"]
    assert "--reasoning" in captured["cmd"]
    idx = captured["cmd"].index("--reasoning")
    assert captured["cmd"][idx + 1] == "low"
    saved = json.loads(ctx_json.read_text(encoding="utf-8"))
    assert saved["gemini/gemini-3.8-flash"] == 131072


def test_create_hermes_session_invalid_options_returns_400(client):  # noqa: F811
    headers = _get_auth_headers(client)
    res1 = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "Hi", "reasoning_effort": "invalid_level"},
        headers=headers,
    )
    assert res1.status_code == 400

    res2 = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "Hi", "context_length": 100},
        headers=headers,
    )
    assert res2.status_code == 400

def test_hermes_deepseek_v4_offers_256k_and_1m(tmp_path, monkeypatch):
    """deepseek-v4 系は 1M 窓。以前は 131072 に丸めていて 256K/500K が選べなかった。"""
    from agent_inbox_bridge.hermes_settings import build_hermes_model_option, read_hermes_settings

    cfg_yaml = tmp_path / "config.yaml"
    cfg_yaml.write_text(
        "model:\n"
        "  default: deepseek-v4.1-flash\n"
        "  provider: opencode-go\n"
        "model_overrides:\n"
        "  opencode-go:\n"
        "    deepseek-v4.1-flash:\n"
        "      context_window: 262144\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg_yaml))
    monkeypatch.setenv("HERMES_MODEL_CONTEXTS_JSON", str(tmp_path / "none.json"))
    # 上限の素の値は provider の /v1/models 実測（ここではその結果だけを差し込む）
    from agent_inbox_bridge import context_catalog

    seed = tmp_path / "catalog.json"
    seed.write_text(
        json.dumps({"fetched_at": time.time(), "limits": {"opencode-go/deepseek-v4.1-flash": 1000000}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(seed))
    context_catalog.reset_for_tests()

    settings = read_hermes_settings()
    assert settings["model_overrides"] == {"deepseek-v4.1-flash": 262144}

    opt = build_hermes_model_option("deepseek-v4.1-flash", "DeepSeek V4.1 Flash", settings)
    assert opt.default_context_length == 262144
    assert opt.max_context_length == 1000000
    assert 262144 in opt.context_options
    assert 524288 in opt.context_options


def test_apply_context_for_default_model_writes_model_overrides(tmp_path, monkeypatch):
    """既定モデルの文脈長変更はグローバルではなく model_overrides に書く（他モデルを巻き込まない）。"""
    from agent_inbox_bridge.hermes_settings import apply_hermes_context_length

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "model:\n  default: deepseek-v4.1-flash\n  provider: opencode-go\n", encoding="utf-8"
    )
    monkeypatch.setenv("HERMES_CONFIG_YAML", str(cfg))
    monkeypatch.setenv("HERMES_MODEL_CONTEXTS_JSON", str(tmp_path / "ctx.json"))

    calls = []
    monkeypatch.setattr(
        "agent_inbox_bridge.hermes_settings.subprocess.run",
        lambda cmd, **kw: calls.append(list(cmd)),
    )
    apply_hermes_context_length("/bin/hermes", "deepseek-v4.1-flash", 524288)

    assert calls, "hermes config set が呼ばれていない"
    cmd = calls[0]
    assert cmd[:3] == ["/bin/hermes", "config", "set"]
    assert cmd[3] == r"model_overrides.opencode-go.deepseek-v4\.1-flash.context_window"
    assert cmd[4] == "524288"
    assert json.loads((tmp_path / "ctx.json").read_text(encoding="utf-8"))["deepseek-v4.1-flash"] == 524288
