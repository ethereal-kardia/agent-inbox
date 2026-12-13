"""モデルの文脈長（上限）を引く窓口。

数字はここに書かない。実測カタログ（context_catalog: provider の /v1/models）だけを見る。
ローカル配備（vllm/vllm-solo）は provider カタログではなく配備側の実測
（vLLM /v1/models の max_model_len / recipe / Hermes の probe キャッシュ）が根拠なので、
呼び出し側が lookup_local も含めて順に判断する。
"""

from typing import Dict, Optional, Tuple

from . import context_catalog

# ローカル配備の model id 接頭辞
LOCAL_ID_PREFIXES = ("vllm/", "vllm-solo/")


def is_local(model_id: Optional[str]) -> bool:
    """ローカル配備（vLLM等）の model id か。"""
    m = (model_id or "").strip().lower()
    return any(m.startswith(p) for p in LOCAL_ID_PREFIXES)


def _candidates(model_id: str):
    """表引き用の候補を「具体 -> 一般」の順で返す。"""
    m = model_id.strip().lower()
    out = [m]
    if "/" in m:
        out.append(m.split("/", 1)[1])       # opencode-go/x -> x
        out.append(m.rsplit("/", 1)[-1])     # deepseek/deepseek-v4-pro -> deepseek-v4-pro
    seen = set()
    return [c for c in out if c and not (c in seen or seen.add(c))]


def _alias_match(limits: Dict[str, int], name: str) -> Optional[int]:
    """provider 接頭辞を落とした名前でも引けるようにする（glm-5.2 -> openrouter/z-ai/glm-5.2）。"""
    low = name.strip().lower()
    hits = []
    for key, val in limits.items():
        aliases = [key.split("/", 1)[1] if "/" in key else "", key.rsplit("/", 1)[-1]]
        if any(a and a.lower() == low for a in aliases):
            hits.append(val)
    return hits[0] if hits else None


def lookup(model_id: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """(上限トークン, 出所) を返す。分からなければ (None, None)。

    ローカル配備はここでは答えない（配備側の実測が根拠）。
    """
    if not model_id or is_local(model_id):
        return None, None
    limits = context_catalog.get_limits()
    if not limits:
        return None, None
    lowered = {str(k).lower(): v for k, v in limits.items()}
    for cand in _candidates(model_id):
        if cand in lowered:
            return lowered[cand], "provider_catalog"
    alias = _alias_match(lowered, model_id)
    return (alias, "provider_catalog") if alias is not None else (None, None)


def lookup_local(model_id: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """ローカル配備の実測値（vLLM /v1/models の max_model_len、登録キー引き）。"""
    if not model_id:
        return None, None
    limits = context_catalog.get_limits()
    val = limits.get(model_id.strip())
    if isinstance(val, int) and val > 0:
        return val, "deployed_probe"
    return None, None
