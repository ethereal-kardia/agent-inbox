"""B64: スレッドのコンテキスト使用量を解決する（実測できるものだけ実測する）。

- context_length（上限）の解決順: 環境変数 AGENT_INBOX_CONTEXT_OVERRIDES(JSON)
  -> config.yaml の model_overrides.<provider>.<model>.context_window（Hermes の実効値）
  -> config.yaml の model.context_length（グローバル）
  -> 既知モデル表。未知は None（推測値を返さない）。
  明示設定を表より先に見るのは、表が世代遅れのとき「アプリの表示」と「Hermes が実際に使う値」が
  食い違うため（deepseek-v4.1-flash が 128K と表示されていた件）。
- used_tokens（現在値）はアダプタごとに事情が違う:
  * hermes: `messages.token_count` は実DBで全件 NULL のため使わない。
    active=1 の content+reasoning の文字数から近似推計する（source="estimated"）。
  * opencode: メッセージ本文から同式で推計する（source="estimated"）。
  * agy: トークン列が存在しないため None（source="unavailable"）。
- 累計トークン/コストは各DBのセッション行にある実値だけを cumulative に入れる。
"""

import json
import os
import sqlite3
from typing import Dict, Optional, Tuple

from .hermes_settings import read_hermes_settings
from .models import ContextCumulative, ContextUsageResponse, ThreadSummary

# 既知モデルの文脈長。値はベンダ公表値、またはこのホストの model_registry/hermes_settings
# が表示上限として使っている値（deepseek/qwen/GLM 系）に合わせている。
# キーは小文字の部分一致。長いキーから先に評価する（"gpt-4.1" が "gpt-4" に食われない）。
MODEL_CONTEXT_LENGTHS: Dict[str, int] = {
    # Anthropic（全モデル 200K, claude-2 のみ 100K）
    "claude-2": 100000,
    "claude-3": 200000,
    "claude-4": 200000,
    "claude-sonnet": 200000,
    "claude-opus": 200000,
    "claude-haiku": 200000,
    # OpenAI
    "gpt-4.1": 1047576,
    "gpt-4o": 128000,
    "gpt-5": 400000,
    "o4-mini": 200000,
    "o3": 200000,
    # DeepSeek（旧 API は 128K、v4 系は 1M。opencode-go /v1/models の limit.context 実測値）
    "deepseek-v4.1-flash": 1000000,
    "deepseek-v4": 1000000,
    "deepseek": 128000,
    # Qwen / GLM（このホストの model_registry 表示上限に一致）
    "qwen3.8-flash": 262144,
    "qwen3-coder": 262144,
    "qwen3": 131072,
    "glm-5.3-flash": 524288,
    "glm-5.2": 131072,
    "glm-4": 131072,
    "glm-5": 131072,
    # Google
    "gemini/": 1048576,
    "google/": 1048576,
}


def estimate_tokens(text: Optional[str]) -> int:
    """文字数からの近似トークン数。

    英語/コードは約4文字で1トークン、日本語/中国語は1文字で約1トークンという
    一般的な近似。ASCII は (文字数+3)//4、それ以外（CJK・絵文字など）は1文字1トークン。
    """
    if not text:
        return 0
    ascii_chars = 0
    wide_chars = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_chars += 1
        else:
            wide_chars += 1
    return (ascii_chars + 3) // 4 + wide_chars


def _load_env_overrides() -> Dict[str, int]:
    raw = os.environ.get("AGENT_INBOX_CONTEXT_OVERRIDES")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    out: Dict[str, int] = {}
    for key, val in parsed.items():
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            out[str(key)] = val
    return out


def resolve_context_length(model: Optional[str]) -> Tuple[Optional[int], Optional[str]]:
    """(上限トークン数, 出所) を返す。未知なら (None, None)。

    明示設定（env -> model_overrides -> config）を既知モデル表より先に評価する。
    表は「何も設定していないときの当たり値」であって、Hermes の実効値を上書きしてはいけない。
    """
    if not model:
        return None, None
    low = model.strip().lower()

    for key, val in _load_env_overrides().items():
        if key.strip().lower() == low:
            return val, "env_override"

    try:
        overrides = read_hermes_settings().get("model_overrides") or {}
    except Exception:
        overrides = {}
    if isinstance(overrides, dict) and overrides:
        norm = {str(k).strip().lower(): v for k, v in overrides.items()}
        if low in norm:
            return int(norm[low]), "model_overrides"
        # model_id に接頭辞が付く場合（vllm/xxx など）は長いキー優先で部分一致
        for key in sorted(norm, key=len, reverse=True):
            if key and key in low:
                return int(norm[key]), "model_overrides"

    try:
        config_ctx = read_hermes_settings().get("config_context_length")
    except Exception:
        config_ctx = None
    if isinstance(config_ctx, int) and not isinstance(config_ctx, bool) and config_ctx > 0:
        return config_ctx, "config"

    for key in sorted(MODEL_CONTEXT_LENGTHS, key=len, reverse=True):
        if key in low:
            return MODEL_CONTEXT_LENGTHS[key], "model_table"
    return None, None


def _empty_cumulative() -> ContextCumulative:
    return ContextCumulative(
        input_tokens=None,
        output_tokens=None,
        cache_read_tokens=None,
        estimated_cost_usd=None,
    )


def _usage_result(
    summary: ThreadSummary,
    model: Optional[str],
    used_tokens: Optional[int],
    used_tokens_source: str,
    cumulative: ContextCumulative,
    message_count: int,
) -> ContextUsageResponse:
    context_length, context_source = resolve_context_length(model)
    percent = None
    if used_tokens is not None and context_length:
        percent = round(used_tokens * 100.0 / context_length, 1)
    return ContextUsageResponse(
        thread_id=summary.id,
        agent=summary.agent,
        model=model,
        context_length=context_length,
        context_length_source=context_source,
        used_tokens=used_tokens,
        used_tokens_source=used_tokens_source,
        cumulative=cumulative,
        percent=percent,
        message_count=message_count,
    )


def _unavailable(summary: ThreadSummary, model: Optional[str] = None) -> ContextUsageResponse:
    return _usage_result(
        summary,
        model,
        None,
        "unavailable",
        _empty_cumulative(),
        summary.message_count,
    )


def _hermes_usage(summary: ThreadSummary) -> ContextUsageResponse:
    db_path = os.path.expanduser(os.environ.get("HERMES_STATE_DB", "~/.hermes/state.db"))
    if not os.path.exists(db_path):
        return _unavailable(summary)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        try:
            row = conn.execute(
                """
                SELECT model, input_tokens, output_tokens, cache_read_tokens,
                       estimated_cost_usd, message_count
                FROM sessions WHERE id = ?
                """,
                (summary.external_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            # 古い/最小スキーマ（テスト用DB等）: 累計列が無ければ message_count だけ読む
            row = conn.execute(
                "SELECT message_count FROM sessions WHERE id = ?",
                (summary.external_id,),
            ).fetchone()
        if row is None:
            return _unavailable(summary)

        keys = row.keys()
        model = row["model"] if "model" in keys else None

        def _int_or_none(col: str):
            return int(row[col]) if col in keys and row[col] is not None else None

        cumulative = ContextCumulative(
            input_tokens=_int_or_none("input_tokens"),
            output_tokens=_int_or_none("output_tokens"),
            cache_read_tokens=_int_or_none("cache_read_tokens"),
            estimated_cost_usd=(
                float(row["estimated_cost_usd"])
                if "estimated_cost_usd" in keys and row["estimated_cost_usd"] is not None
                else None
            ),
        )
        message_count = int(row["message_count"] or 0) if "message_count" in keys else 0

        try:
            msg_rows = conn.execute(
                "SELECT content, reasoning FROM messages WHERE session_id = ? AND active = 1",
                (summary.external_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            # reasoning 列が無いスキーマでは content のみで推計する
            msg_rows = conn.execute(
                "SELECT content FROM messages WHERE session_id = ? AND active = 1",
                (summary.external_id,),
            ).fetchall()
        total = 0
        for m in msg_rows:
            total += estimate_tokens(m["content"])
            if "reasoning" in m.keys():
                total += estimate_tokens(m["reasoning"])
    finally:
        conn.close()

    return _usage_result(summary, model, total, "estimated", cumulative, message_count)


def _opencode_usage(summary: ThreadSummary) -> ContextUsageResponse:
    from .adapters import OpenCodeAdapter

    db_path = OpenCodeAdapter._db_path()
    if not os.path.exists(db_path):
        return _unavailable(summary)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        try:
            row = conn.execute(
                """
                SELECT model, cost, tokens_input, tokens_output, tokens_cache_read
                FROM session WHERE id = ?
                """,
                (summary.external_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            row = conn.execute(
                "SELECT model, cost FROM session WHERE id = ?",
                (summary.external_id,),
            ).fetchone()
        if row is None:
            return _unavailable(summary)

        keys = row.keys()
        model = None
        raw_model = row["model"]
        if raw_model:
            try:
                parsed = json.loads(raw_model)
                if isinstance(parsed, dict):
                    model = parsed.get("id")
                elif isinstance(parsed, str):
                    model = parsed
            except Exception:
                model = str(raw_model)

        def _int_or_none(col: str):
            return int(row[col]) if col in keys and row[col] is not None else None

        cumulative = ContextCumulative(
            input_tokens=_int_or_none("tokens_input"),
            output_tokens=_int_or_none("tokens_output"),
            cache_read_tokens=_int_or_none("tokens_cache_read"),
            estimated_cost_usd=float(row["cost"]) if row["cost"] is not None else None,
        )
        message_count = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM message WHERE session_id = ?",
                (summary.external_id,),
            ).fetchone()["c"]
            or 0
        )

        total = 0
        for part in conn.execute(
            """
            SELECT p.data AS part_data, m.data AS message_data
            FROM part p JOIN message m ON m.id = p.message_id
            WHERE p.session_id = ? AND json_valid(p.data) AND json_valid(m.data)
              AND json_extract(p.data, '$.type') IN ('text', 'reasoning')
              AND typeof(json_extract(p.data, '$.text')) = 'text'
            """,
            (summary.external_id,),
        ):
            part_data = OpenCodeAdapter._parse_json(part["part_data"])
            if str(part_data.get("type")) not in ("text", "reasoning"):
                continue
            total += estimate_tokens(OpenCodeAdapter._extract_text(part_data))
    finally:
        conn.close()

    return _usage_result(summary, model, total, "estimated", cumulative, message_count)


def build_context_usage(summary: ThreadSummary) -> ContextUsageResponse:
    """スレッドのエージェントに応じて使用量を組み立てる。DB 不備でも例外にしない。"""
    try:
        if summary.agent == "hermes":
            return _hermes_usage(summary)
        if summary.agent == "opencode":
            return _opencode_usage(summary)
    except Exception:
        # DB が壊れていても API は 503 ではなく「不明」を返す
        return _unavailable(summary)
    # agy（および将来のエージェント）はトークン列が無い
    return _unavailable(summary)
