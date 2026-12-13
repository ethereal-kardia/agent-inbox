"""モデルの文脈長（上限）を provider から実測して集める。

数字をコードに埋めない。取るのは各 provider のカタログそのもの:

- opencode-go : {model.base_url}/models の data[].limit.context
- openrouter  : https://openrouter.ai/api/v1/models の context_length
- gemini      : generativelanguage.googleapis.com/v1beta/models の inputTokenLimit
- ローカルvLLM : model_registry.sh の VLLM_API_BASE を叩いて data[].max_model_len

結果は JSON にキャッシュし、TTL 内はキャッシュ、期限切れはバックグラウンド更新。
更新失敗時は古いキャッシュをそのまま使う（取れないことを理由に表示を消さない）。
一度も取れていなければ「不明」（推測値は返さない）。
"""

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

TTL_SECONDS = 6 * 3600
HTTP_TIMEOUT = 6

_lock = threading.Lock()
_refreshing = False
_limits: Dict[str, int] = {}
_fetched_at: float = 0.0


def _cache_path() -> str:
    return os.path.expanduser(
        os.environ.get("AGENT_INBOX_CONTEXT_CATALOG", "~/.cache/agent-inbox/context_catalog.json")
    )


def _hermes_env() -> Dict[str, str]:
    """~/.hermes/.env（と環境変数）から API キーを読む。環境変数が優先。"""
    out: Dict[str, str] = {}
    path = os.path.expanduser(os.environ.get("HERMES_ENV_FILE", "~/.hermes/.env"))
    if os.path.isfile(path):
        try:
            for line in open(path, "r", encoding="utf-8", errors="replace"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip().strip("\"'")
        except Exception:
            pass
    for key in ("OPENCODE_GO_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        if os.environ.get(key):
            out[key] = os.environ[key]
    return out


def _hermes_runtime() -> Dict[str, str]:
    """config.yaml の model.provider / model.base_url を最小限だけ読む。"""
    out: Dict[str, str] = {}
    path = os.path.expanduser(os.environ.get("HERMES_CONFIG_YAML", "~/.hermes/config.yaml"))
    if not os.path.isfile(path):
        return out
    try:
        section = ""
        for line in open(path, "r", encoding="utf-8", errors="replace"):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if not line[0].isspace() and ":" in line:
                section = line.split(":", 1)[0].strip()
                continue
            if section != "model":
                continue
            for field in ("provider", "base_url"):
                if stripped.startswith(field + ":") and field not in out:
                    out[field] = stripped.split(":", 1)[1].split("#", 1)[0].strip().strip("\"'")
    except Exception:
        pass
    return out


def _local_api_bases() -> Dict[str, str]:
    """model_registry.sh の VLLM_API_BASE（登録キー -> エンドポイント）。"""
    out: Dict[str, str] = {}
    path = os.path.expanduser(
        os.environ.get("MODEL_REGISTRY_FILE", "~/workspace/system-ops/model_registry.sh")
    )
    if not os.path.isfile(path):
        return out
    try:
        text = open(path, "r", encoding="utf-8", errors="replace").read()
        for key, base in re.findall(r'VLLM_API_BASE\["([^"]+)"\]="([^"]+)"', text):
            out[key] = base.rstrip("/")
    except Exception:
        pass
    return out


_UA = "agent-inbox-bridge/1.0"


def _http_json(url: str, headers: Optional[Dict[str, str]] = None) -> Optional[object]:
    # opencode は素の urllib UA を 403 で弾くので名乗る
    hdrs = {"User-Agent": _UA}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _fetch_opencode_go(env: Dict[str, str], runtime: Dict[str, str]) -> Dict[str, int]:
    key = env.get("OPENCODE_GO_API_KEY")
    if not key:
        return {}
    base = "https://opencode.ai/zen/go/v1"
    if (runtime.get("provider") or "").strip() == "opencode-go" and runtime.get("base_url"):
        base = runtime["base_url"].rstrip("/")
    payload = _http_json(base + "/models", {"Authorization": f"Bearer {key}"})
    out: Dict[str, int] = {}
    for m in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
        mid = m.get("id")
        ctx = ((m.get("limit") or {}).get("context")) if isinstance(m, dict) else None
        if mid and isinstance(ctx, int) and ctx > 0:
            out[f"opencode-go/{mid}"] = ctx
    return out


def _fetch_openrouter() -> Dict[str, int]:
    payload = _http_json("https://openrouter.ai/api/v1/models")
    out: Dict[str, int] = {}
    for m in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
        mid = m.get("id")
        ctx = m.get("context_length")
        if mid and isinstance(ctx, int) and ctx > 0:
            out[f"openrouter/{mid}"] = ctx
    return out


def _fetch_gemini(env: Dict[str, str]) -> Dict[str, int]:
    key = env.get("GOOGLE_API_KEY") or env.get("GEMINI_API_KEY")
    if not key:
        return {}
    payload = _http_json(
        "https://generativelanguage.googleapis.com/v1beta/models?key=" + urllib.parse.quote(key)
    )
    out: Dict[str, int] = {}
    for m in (payload or {}).get("models", []) if isinstance(payload, dict) else []:
        name = str(m.get("name") or "").split("/")[-1]
        ctx = m.get("inputTokenLimit")
        if name and isinstance(ctx, int) and ctx > 0:
            out[f"gemini/{name}"] = ctx
    return out


def _local_match(registry_key: str, served: List[Tuple[str, int]]) -> Optional[int]:
    """登録キー（vllm/xxx）に対応する served モデルを 1 つだけ選ぶ。曖昧なら None。"""
    tail = registry_key.rstrip("/").rsplit("/", 1)[-1].strip().lower()
    if not tail:
        return None
    exact = [ctx for sid, ctx in served if sid.strip().lower() == tail]
    if exact:
        return exact[0]
    fuzzy = [
        (sid, ctx)
        for sid, ctx in served
        if tail in sid.strip().lower() or sid.strip().lower() in tail
    ]
    if len(fuzzy) == 1:
        return fuzzy[0][1]
    if len(served) == 1 and fuzzy:
        return served[0][1]
    return None


def _fetch_local(bases: Dict[str, str]) -> Dict[str, int]:
    """vLLM の /v1/models は max_model_len を返す。停止中のエンドポイントは単に飛ばす。"""
    by_base: Dict[str, List[Tuple[str, int]]] = {}
    for base in sorted(set(bases.values())):
        payload = _http_json(base + "/v1/models")
        served: List[Tuple[str, int]] = []
        for m in (payload or {}).get("data", []) if isinstance(payload, dict) else []:
            mid = str(m.get("id") or "")
            ctx = m.get("max_model_len")
            if mid and isinstance(ctx, int) and ctx > 0:
                served.append((mid, ctx))
        by_base[base] = served
    out: Dict[str, int] = {}
    for key, base in bases.items():
        ctx = _local_match(key, by_base.get(base, []))
        if ctx:
            out[key] = ctx
    return out


def _fetch_all() -> Dict[str, int]:
    env = _hermes_env()
    runtime = _hermes_runtime()
    limits: Dict[str, int] = {}
    for part in (
        _fetch_opencode_go(env, runtime),
        _fetch_openrouter(),
        _fetch_gemini(env),
        _fetch_local(_local_api_bases()),
    ):
        limits.update(part)
    return limits


def _load_cache() -> Tuple[Dict[str, int], float]:
    path = _cache_path()
    if not os.path.isfile(path):
        return {}, 0.0
    try:
        raw = json.loads(open(path, "r", encoding="utf-8", errors="replace").read())
        limits = {str(k): int(v) for k, v in (raw.get("limits") or {}).items() if int(v) > 0}
        return limits, float(raw.get("fetched_at") or 0.0)
    except Exception:
        return {}, 0.0


def _save_cache(limits: Dict[str, int], fetched_at: float) -> None:
    path = _cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"fetched_at": fetched_at, "limits": limits}, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _refresh_sync() -> None:
    global _refreshing, _limits, _fetched_at
    try:
        limits = _fetch_all()
        if limits:
            with _lock:
                _limits = limits
                _fetched_at = time.time()
                _save_cache(limits, _fetched_at)
    finally:
        with _lock:
            _refreshing = False


def refresh_async() -> None:
    """バックグラウンドで更新（リクエストを待たせない）。"""
    global _refreshing
    with _lock:
        if _refreshing:
            return
        _refreshing = True
    threading.Thread(target=_refresh_sync, daemon=True, name="context-catalog-refresh").start()


def reset_for_tests() -> None:
    """テスト用: プロセス内キャッシュを捨てる（キャッシュファイルのパスは env で差し替える）。"""
    global _limits, _fetched_at
    with _lock:
        _limits, _fetched_at = {}, 0.0


def get_limits(force: bool = False) -> Dict[str, int]:
    """{full model id: 上限トークン}。一度も取れていなければ空 dict。"""
    global _limits, _fetched_at
    with _lock:
        if not _fetched_at:
            cached_limits, cached_at = _load_cache()
            if cached_limits:
                _limits, _fetched_at = cached_limits, cached_at
        limits = dict(_limits)
        fetched_at = _fetched_at
    stale = (time.time() - fetched_at) >= TTL_SECONDS
    if force or stale or not limits:
        refresh_async()
    return limits
