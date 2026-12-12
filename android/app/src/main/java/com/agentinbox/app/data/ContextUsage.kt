package com.agentinbox.app.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

/**
 * コンテキスト使用量（bridge B64 `GET /api/v1/threads/{id}/context`）。
 * used_tokens は hermes/opencode では推計値、agy では測れないので null が返る。
 * アプリ側では「推測で埋めない」ため null をそのまま「不明」として表示する。
 */
@Serializable
@SerialName("ContextCumulative")
data class ContextCumulative(
    @SerialName("input_tokens")
    val inputTokens: Long? = null,
    @SerialName("output_tokens")
    val outputTokens: Long? = null,
    @SerialName("cache_read_tokens")
    val cacheReadTokens: Long? = null,
    @SerialName("estimated_cost_usd")
    val estimatedCostUsd: Double? = null
)

@Serializable
@SerialName("ContextUsage")
data class ContextUsageResponse(
    @SerialName("thread_id")
    val threadId: String = "",
    val agent: String = "",
    val model: String? = null,
    @SerialName("context_length")
    val contextLength: Int? = null,
    @SerialName("context_length_source")
    val contextLengthSource: String? = null,
    @SerialName("used_tokens")
    val usedTokens: Int? = null,
    @SerialName("used_tokens_source")
    val usedTokensSource: String = USED_TOKENS_UNAVAILABLE,
    val cumulative: ContextCumulative = ContextCumulative(),
    val percent: Double? = null,
    @SerialName("message_count")
    val messageCount: Int = 0
)

const val USED_TOKENS_UNAVAILABLE = "unavailable"

/** 使用率の帯。80%超で橙、95%超で赤。 */
enum class ContextSeverity { NORMAL, WARN, CRITICAL }

/** 使用率（API の percent が無ければ used/limit から自前で計算。どちらか欠けたら null）。 */
fun effectiveContextPercent(usage: ContextUsageResponse): Double? {
    val limit = usage.contextLength ?: return null
    val used = usage.usedTokens ?: return null
    if (limit <= 0) return null
    return usage.percent ?: (used.toDouble() / limit.toDouble() * 100.0)
}

fun contextSeverity(percent: Double?): ContextSeverity = when {
    percent == null -> ContextSeverity.NORMAL
    percent > 95.0 -> ContextSeverity.CRITICAL
    percent > 80.0 -> ContextSeverity.WARN
    else -> ContextSeverity.NORMAL
}

/**
 * トークン数の短縮表記。`12.3k` / `131k` / `999`。
 * 100k 未満は小数1桁（切り捨てではなく四捨五入）、100k 以上は整数 k。
 */
fun formatTokenCount(tokens: Long): String {
    if (tokens < 1000) return tokens.toString()
    if (tokens < 100_000) {
        val tenths = (tokens + 50) / 100
        val whole = tenths / 10
        val frac = tenths % 10
        return if (frac == 0L) "${whole}k" else "$whole.${frac}k"
    }
    return "${(tokens + 500) / 1000}k"
}

/**
 * 入力バー上のピル文言。`12.3k / 131k (9%)`。
 * used_tokens が不明なら「上限 131k / 使用量 不明」と出し、推測値は絶対に出さない。
 */
fun formatContextPill(
    usage: ContextUsageResponse,
    unknownUsedLabel: String,
    unknownLimitLabel: String
): String {
    val limitLabel = usage.contextLength?.let { formatTokenCount(it.toLong()) }
    val usedLabel = usage.usedTokens?.let { formatTokenCount(it.toLong()) }
    if (usedLabel == null && limitLabel != null) {
        return "$limitLabel / $unknownUsedLabel"
    }
    if (usedLabel == null) {
        return "$unknownUsedLabel / $unknownLimitLabel"
    }
    if (limitLabel == null) {
        return "$usedLabel / $unknownLimitLabel"
    }
    val percent = effectiveContextPercent(usage) ?: return "$usedLabel / $limitLabel"
    return "$usedLabel / $limitLabel (${Math.round(percent)}%)"
}

/** 内訳シートに出す値ラベル。null は「—」で、数値を捏造しない。 */
fun formatNullableCount(value: Long?): String = value?.toString() ?: "—"

fun formatNullableCost(value: Double?): String = when {
    value == null -> "—"
    value <= 0.0 -> "$0.00"
    value < 0.01 -> "<$0.01"
    else -> String.format("%.2f", value)
}
