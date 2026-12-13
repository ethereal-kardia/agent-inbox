import json
import os
import re
import subprocess
from typing import Dict, List, Optional

from .models import ModelOption
from . import model_limits

VALID_REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
STANDARD_CONTEXT_PRESETS = [65536, 131072, 262144, 524288, 1048576]


def normalize_reasoning_key(model_id: str) -> str:
    clean = model_id
    for prefix in ("gemini/", "google/", "vllm/", "vllm-solo/", "openrouter/", "opencode-go/"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
            break
    return clean.replace(".", "-").replace("/", "-")


def read_hermes_settings() -> Dict[str, object]:
    cfg_path = os.path.expanduser(os.environ.get("HERMES_CONFIG_YAML", "~/.hermes/config.yaml"))
    base_urls: List[str] = []
    default_model = ""
    default_provider = ""
    config_context_length: Optional[int] = None
    global_reasoning = ""
    reasoning_overrides: Dict[str, str] = {}
    # model_overrides.<provider>.<model>.context_window — Hermes が実際に使う per-model 上限。
    # ここを読まないと「アプリの表示」と「Hermes の実効値」が食い違う（deepseek 128K 問題）。
    raw_model_overrides: Dict[str, Dict[str, Dict[str, str]]] = {}
    mo_provider: Optional[str] = None
    mo_model: Optional[str] = None

    if os.path.isfile(cfg_path):
        try:
            text = open(cfg_path, "r", encoding="utf-8", errors="replace").read()
            section = ""
            in_overrides = False
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if line and not line[0].isspace() and ":" in line:
                    section = line.split(":", 1)[0].strip()
                    in_overrides = False
                    mo_provider = mo_model = None
                    continue
                if section == "model_overrides":
                    # 2段ネスト（provider -> model -> field）をインデントで読む
                    if ":" not in stripped:
                        continue
                    mo_key, _, mo_val = stripped.partition(":")
                    mo_key = mo_key.strip().strip("\"'")
                    mo_val = mo_val.split("#", 1)[0].strip().strip("\"'")
                    mo_indent = len(line) - len(line.lstrip(" "))
                    if mo_indent <= 2:
                        mo_provider, mo_model = mo_key, None
                    elif mo_indent <= 4:
                        mo_model = mo_key
                    elif mo_provider and mo_model:
                        raw_model_overrides.setdefault(mo_provider, {}).setdefault(mo_model, {})[mo_key] = mo_val
                    continue
                if section == "model":
                    if stripped.startswith("base_url:"):
                        val = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                        if val:
                            base_urls.append(val.rstrip("/"))
                    elif stripped.startswith("default:") and not default_model:
                        val = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                        if val:
                            default_model = val
                    elif stripped.startswith("context_length:"):
                        val = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                        if val.isdigit():
                            config_context_length = int(val)
                    elif stripped.startswith("provider:") and not default_provider:
                        val = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                        if val:
                            default_provider = val
                elif section == "agent":
                    if stripped.startswith("reasoning_overrides:"):
                        in_overrides = True
                        continue
                    if in_overrides:
                        if line.startswith("    ") and ":" in stripped:
                            k, v = stripped.split(":", 1)
                            k_norm = k.strip().strip("\"'").replace(".", "-").replace("/", "-")
                            v_clean = v.split("#", 1)[0].strip().strip("\"'")
                            if k_norm and v_clean:
                                reasoning_overrides[k_norm] = v_clean
                            continue
                        in_overrides = False
                    if stripped.startswith("reasoning_effort:"):
                        val = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
                        if val:
                            global_reasoning = val
        except Exception:
            pass

    model_contexts: Dict[str, int] = {}
    ctx_json_path = os.path.expanduser(
        os.environ.get("HERMES_MODEL_CONTEXTS_JSON", "~/.hermes/model_contexts.json")
    )
    if os.path.isfile(ctx_json_path):
        try:
            raw = json.loads(open(ctx_json_path, "r", encoding="utf-8", errors="replace").read())
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                        model_contexts[str(k)] = v
        except Exception:
            pass

    recipe_max_map: Dict[str, int] = {}
    reg_path = os.environ.get(
        "MODEL_REGISTRY_FILE",
        os.path.expanduser("~/workspace/system-ops/model_registry.sh"),
    )
    recipe_dir = os.path.expanduser(
        os.environ.get("HERMES_RECIPE_DIR", "~/workspace/spark-vllm-docker/recipes")
    )
    if os.path.isfile(reg_path) and os.path.isdir(recipe_dir):
        try:
            reg_text = open(reg_path, "r", encoding="utf-8", errors="replace").read()
            for m_id, recipe_name in re.findall(
                r'VLLM_(?:CLUSTER|CLUSTER3|SOLO)_MODELS\["([^"]+)"\]="([^"]+)"', reg_text
            ):
                rfile = os.path.join(recipe_dir, f"{recipe_name}.yaml")
                if os.path.isfile(rfile):
                    for rline in open(rfile, "r", encoding="utf-8", errors="replace"):
                        m_len = re.match(r"^\s*max_model_len:\s*[\"']?(\d+)[\"']?", rline)
                        if m_len:
                            recipe_max_map[m_id] = int(m_len.group(1))
                            break
        except Exception:
            pass

    # Hermes 自身が probe して保存した文脈長キャッシュ（<model>@<base_url>: N）。
    # ローカル配備の窓はこれが実測値になる（recipe が auto のときの頼り）。
    deployed_limits: Dict[str, int] = {}
    cache_path = os.path.expanduser(
        os.environ.get("HERMES_CONTEXT_CACHE_YAML", "~/.hermes/context_length_cache.yaml")
    )
    if os.path.isfile(cache_path):
        try:
            for cline in open(cache_path, "r", encoding="utf-8", errors="replace"):
                cline = cline.strip()
                if ":" not in cline or cline.startswith("#"):
                    continue
                ckey, _, cval = cline.rpartition(":")
                ckey = ckey.strip().strip("\"'")
                cval = cval.strip()
                if cval.isdigit() and int(cval) > 0 and "@" in ckey:
                    model_part = ckey.split("@", 1)[0].strip().lower()
                    if model_part:
                        deployed_limits[model_part] = int(cval)
        except Exception:
            pass

    # 平坦化: model_id(lower) -> context_window。provider ごとに同名モデルがある場合は後勝ち
    # （実運用では provider は1つに定まるので衝突しない）。
    model_overrides: Dict[str, int] = {}
    for _prov, _models in raw_model_overrides.items():
        for _mname, _fields in _models.items():
            _raw = str(_fields.get("context_window", "")).strip()
            if _raw.isdigit() and int(_raw) > 0:
                model_overrides[_mname.strip().lower()] = int(_raw)

    return {
        "base_urls": base_urls,
        "default_model": default_model,
        "default_provider": default_provider,
        "config_context_length": config_context_length,
        "model_overrides": model_overrides,
        "deployed_limits": deployed_limits,
        "global_reasoning": global_reasoning,
        "reasoning_overrides": reasoning_overrides,
        "model_contexts": model_contexts,
        "recipe_max_map": recipe_max_map,
    }


def _parse_provider_ids(text: str) -> List[str]:
    """config.yaml のトップレベル `providers:` セクション直下の provider キーを拾う。"""
    out: List[str] = []
    in_providers = False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line and not line[0].isspace():
            in_providers = line.split(":", 1)[0].strip() == "providers"
            continue
        if in_providers and line.startswith("  ") and not line.startswith("    "):
            key = line.strip().split(":", 1)[0].strip().strip("\"'")
            if key:
                out.append(key)
    return out


def apply_hermes_context_length(bin_path: str, model_clean: str, context_length: int) -> None:
    settings = read_hermes_settings()
    default_model = str(settings.get("default_model") or "")
    target_key = model_clean or default_model

    ctx_json_path = os.path.expanduser(
        os.environ.get("HERMES_MODEL_CONTEXTS_JSON", "~/.hermes/model_contexts.json")
    )
    if target_key:
        try:
            parent = os.path.dirname(ctx_json_path)
            if parent and os.path.isdir(parent):
                data: Dict[str, int] = {}
                if os.path.isfile(ctx_json_path):
                    raw = json.loads(open(ctx_json_path, "r", encoding="utf-8", errors="replace").read())
                    if isinstance(raw, dict):
                        data = raw
                data[target_key] = context_length
                with open(ctx_json_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    is_default_target = (
        not model_clean
        or (
            bool(default_model)
            and (
                model_clean == default_model
                or model_clean.endswith(default_model)
                or default_model.endswith(model_clean)
            )
        )
    )
    if is_default_target:
        # Hermes の実効値は model_overrides（per-model）が正。グローバル model.context_length は
        # 他のモデルまで巻き添えで絞るので、provider が分かる時はそちらへ書く。
        provider = str(settings.get("default_provider") or "").strip()
        model_key = target_key.split("/", 1)[-1].strip()
        if provider and model_key:
            dotted = "model_overrides.{}.{}.context_window".format(
                provider, model_key.replace(".", "\\.")
            )
            cmd = [bin_path, "config", "set", dotted, str(context_length)]
        else:
            cmd = [bin_path, "config", "set", "model.context_length", str(context_length)]
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        except Exception:
            pass


def _model_tail(model_id: str) -> str:
    """provider 接頭辞を落とした model 名（小文字）。"""
    return (model_id or "").strip().lower().rsplit("/", 1)[-1]


def build_hermes_model_option(model_id: str, label: str, settings: Dict[str, object]) -> ModelOption:
    low = model_id.lower()
    recipe_max_map: Dict[str, int] = settings.get("recipe_max_map", {})  # type: ignore[assignment]
    model_contexts: Dict[str, int] = settings.get("model_contexts", {})  # type: ignore[assignment]
    default_model = str(settings.get("default_model") or "")
    config_ctx = settings.get("config_context_length")
    reasoning_overrides: Dict[str, str] = settings.get("reasoning_overrides", {})  # type: ignore[assignment]
    deployed_limits: Dict[str, int] = settings.get("deployed_limits", {}) or {}  # type: ignore[assignment]
    global_reasoning = str(settings.get("global_reasoning") or "")

    # モデルの素の上限は実測だけ（数字はコードに置かない）。
    # ローカル: vLLM /v1/models の max_model_len -> recipe -> Hermes の probe キャッシュ。
    # リモート: provider の /v1/models（context_catalog）-> 情報なしなら安全側の既定。
    is_local_id = model_limits.is_local(model_id) or model_id in recipe_max_map
    UNKNOWN_MAX = 131072  # 情報が無いときの表示上限（モデルの事実ではなく安全側の既定）

    if is_local_id:
        live_local, _ = model_limits.lookup_local(model_id)
        if live_local:
            max_ctx = live_local
        elif model_id in recipe_max_map:
            max_ctx = recipe_max_map[model_id]
        else:
            max_ctx = deployed_limits.get(_model_tail(model_id), 0) or UNKNOWN_MAX
    else:
        table_ctx, _table_src = model_limits.lookup(model_id)
        max_ctx = table_ctx or UNKNOWN_MAX

    overrides_ctx: Dict[str, int] = settings.get("model_overrides", {})  # type: ignore[assignment]

    def _override_ctx_for(mid: str) -> Optional[int]:
        """model_overrides を model_id の表記ゆれ（provider 接頭辞あり/なし）越しに引く。"""
        m = (mid or "").strip().lower()
        if not m:
            return None
        if m in overrides_ctx:
            return overrides_ctx[m]
        tail = m.rsplit("/", 1)[-1]
        if tail in overrides_ctx:
            return overrides_ctx[tail]
        for key in sorted(overrides_ctx, key=len, reverse=True):
            if key and (key in m or key in tail):
                return overrides_ctx[key]
        return None

    ov_ctx = _override_ctx_for(model_id)

    if model_id in model_contexts:
        def_ctx = model_contexts[model_id]
    elif ov_ctx:
        def_ctx = ov_ctx
    elif isinstance(config_ctx, int) and config_ctx > 0 and default_model and (
        model_id == default_model or default_model in model_id
    ):
        def_ctx = config_ctx
    elif model_id in recipe_max_map:
        def_ctx = recipe_max_map[model_id]
    elif low.startswith("gemini/") or low.startswith("google/"):
        def_ctx = 262144
    else:
        def_ctx = 131072

    # 上限は「モデルの素の能力」の下限として扱う（override の方が大きい場合はそちらを採る）
    max_ctx = max(max_ctx, def_ctx)

    ctx_opts = sorted({c for c in STANDARD_CONTEXT_PRESETS if c <= max_ctx} | {def_ctx, max_ctx})

    if "qwen" in low:
        r_opts = ["none", "low", "medium", "xhigh"]
    elif "glm" in low or "deepseek" in low or low.startswith("gemini/") or low.startswith("google/"):
        r_opts = ["none", "low", "medium", "high"]
    else:
        r_opts = ["none", "low", "medium", "high", "xhigh"]

    norm_key = normalize_reasoning_key(model_id)
    def_r = ""
    if norm_key in reasoning_overrides:
        def_r = reasoning_overrides[norm_key]
    else:
        for k, v in reasoning_overrides.items():
            if k in norm_key or norm_key in k:
                def_r = v
                break
    if not def_r:
        def_r = global_reasoning or "medium"
    if def_r not in r_opts:
        r_opts = r_opts + [def_r]

    return ModelOption(
        id=model_id,
        label=label,
        default_context_length=def_ctx,
        max_context_length=max_ctx,
        context_options=ctx_opts,
        default_reasoning=def_r,
        reasoning_options=r_opts,
    )