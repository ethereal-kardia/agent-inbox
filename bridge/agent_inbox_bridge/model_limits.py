"""モデルの文脈長（上限）の正典表。

ここだけが「いくつまで入るか」の知識を持つ。picker（hermes_settings）と
使用量ピル（context_usage）は両方これを通す（同じ数字を2箇所に書かない）。

値の出所はすべて実測:
- opencode-go : GET https://opencode.ai/zen/go/v1/models の limit.context
- openrouter  : GET https://openrouter.ai/api/v1/models の context_length
- gemini      : Google AI Studio 公表値（OpenRouter 上の同モデル値と一致）
- ローカル(vllm/vllm-solo): recipe の max_model_len（実際に配備した値）。
  ここには載せない。recipe が `auto` や未整備のときは「不明」として扱い、
  ベンダ公表値を勝手に当てない（サーバが受け取れない長さを勧める方が害が大きい）。
"""

from typing import Dict, Optional, Tuple

# ローカル配備の model id 接頭辞。これらは provider 表を引かない。
LOCAL_ID_PREFIXES = ("vllm/", "vllm-solo/")

# provider 接頭辞込みの id -> limit.context（実測値）
PROVIDER_CONTEXT_LIMITS: Dict[str, int] = {
    # --- opencode-go（/v1/models の limit.context をそのまま） ---
    "opencode-go/deepseek-v4.1-flash": 1_000_000,
    "opencode-go/deepseek-v4-pro": 1_000_000,
    "opencode-go/glm-5.3": 1_000_000,
    "opencode-go/glm-5.3-flash": 1_000_000,
    "opencode-go/qwen3.8-flash": 1_000_000,
    "opencode-go/qwen3.8-max": 1_000_000,
    "opencode-go/qwen3.7-plus": 1_000_000,
    "opencode-go/kimi-k3": 1_048_576,
    "opencode-go/kimi-k3.1-pro": 1_048_576,
    "opencode-go/minimax-m3": 1_000_000,
    "opencode-go/minimax-m3.1-flash": 1_000_000,
    "opencode-go/mimo-v2.6-flash": 1_048_576,
    "opencode-go/mimo-v2.6-pro": 1_048_576,
    "opencode-go/claude-haiku-5-5": 1_000_000,
    "opencode-go/gpt-5.6-luna": 1_050_000,
    "opencode-go/gpt-6-luna": 1_050_000,
    "opencode-go/grok-4.7": 500_000,
    "opencode-go/muse-spark-1.2-contributor": 1_048_576,
    "opencode-go/muse-spark-1.3-contributor": 1_048_576,
    "opencode-go/iceman-contributor-free": 262_144,
    # --- openrouter（api/v1/models の context_length） ---
    "openrouter/z-ai/glm-5.2": 1_048_576,
    "openrouter/z-ai/glm-5.3": 1_048_576,
    "openrouter/z-ai/glm-5.3-flash": 1_048_576,
    "openrouter/deepseek/deepseek-v4-pro": 1_048_576,
    "openrouter/deepseek/deepseek-v4.1-flash": 1_048_576,
    "openrouter/deepseek/deepseek-v4-flash-0731": 1_048_576,
    "openrouter/qwen/qwen3.8-flash": 1_000_000,
    "openrouter/google/gemini-3.8-flash": 1_048_576,
    # --- gemini（Google AI Studio） ---
    "gemini/gemini-3.8-flash": 1_048_576,
    "google/gemini-3.8-flash": 1_048_576,
}

# 表に無い id のための世代フォールバック（古いモデル名）。
# 明示設定 > 上表 > この表、の順で使う。
LEGACY_FAMILY_LIMITS: Dict[str, int] = {
    "claude-2": 100_000,
    "claude-3": 200_000,
    "claude-4": 200_000,
    "claude-sonnet": 200_000,
    "claude-opus": 200_000,
    "claude-haiku": 200_000,
    "gpt-4.1": 1_047_576,
    "gpt-4o": 128_000,
    "gpt-5": 400_000,
    "o4-mini": 200_000,
    "o3": 200_000,
    "deepseek": 128_000,
    "glm-4": 131_072,
    "glm-5": 131_072,
    "gemini/": 1_048_576,
    "google/": 1_048_576,
}


def is_local(model_id: Optional[str]) -> bool:
    """ローカル配備（vLLM等）の model id か。"""
    m = (model_id or "").strip().lower()
    return any(m.startswith(p) for p in LOCAL_ID_PREFIXES)


def _build_aliases() -> Dict[str, int]:
    """provider 接頭辞を落とした別名 -> 上限。先に定義した provider が勝つ（opencode-go が先）。"""
    aliases: Dict[str, int] = {}
    for key, val in PROVIDER_CONTEXT_LIMITS.items():
        if "/" not in key:
            continue
        for alias in (key.split("/", 1)[1], key.rsplit("/", 1)[-1]):
            aliases.setdefault(alias.lower(), val)
    return aliases


_ALIASES = _build_aliases()


def _candidates(model_id: str):
    """表引き用の候補を「具体 -> 一般」の順で返す。"""
    m = model_id.strip().lower()
    out = [m]
    if "/" in m:
        rest = m.split("/", 1)[1]
        out.append(rest)            # opencode-go/deepseek-v4.1-flash -> deepseek-v4.1-flash
        out.append(m.rsplit("/", 1)[-1])  # deepseek/deepseek-v4-pro -> deepseek-v4-pro
    seen = set()
    return [c for c in out if c and not (c in seen or seen.add(c))]


def lookup(model_id: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """(上限トークン, 出所) を返す。分からなければ (None, None)。

    ローカル配備はこの表を引かない（recipe の実測値だけが根拠になる）。
    """
    if not model_id:
        return None, None
    if is_local(model_id):
        return None, None
    for cand in _candidates(model_id):
        if cand in PROVIDER_CONTEXT_LIMITS:
            return PROVIDER_CONTEXT_LIMITS[cand], "provider_catalog"
        if cand in _ALIASES:
            return _ALIASES[cand], "provider_catalog"
    low = model_id.strip().lower()
    for key in sorted(LEGACY_FAMILY_LIMITS, key=len, reverse=True):
        if key in low:
            return LEGACY_FAMILY_LIMITS[key], "family_table"
    return None, None
