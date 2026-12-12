package com.agentinbox.app.data

import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ContextUsageTest {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = false
    }

    private fun usage(
        usedTokens: Int? = 12300,
        contextLength: Int? = 131072,
        percent: Double? = null,
        source: String = "estimated"
    ) = ContextUsageResponse(
        threadId = "hermes:t1",
        agent = "hermes",
        model = "deepseek-v4.1-flash",
        contextLength = contextLength,
        contextLengthSource = "model_table",
        usedTokens = usedTokens,
        usedTokensSource = source,
        percent = percent,
        messageCount = 12
    )

    @Test
    fun parsesBridgePayload() {
        val payload = """
            {
              "thread_id": "hermes:t1",
              "agent": "hermes",
              "model": "deepseek-v4.1-flash",
              "context_length": 128000,
              "context_length_source": "model_table",
              "used_tokens": 54716,
              "used_tokens_source": "estimated",
              "cumulative": {
                "input_tokens": 88305,
                "output_tokens": 17345,
                "cache_read_tokens": 1487104,
                "estimated_cost_usd": 0.0
              },
              "percent": 42.7,
              "message_count": 54
            }
        """.trimIndent()
        val parsed = json.decodeFromString(ContextUsageResponse.serializer(), payload)
        assertEquals(128000, parsed.contextLength)
        assertEquals(54716, parsed.usedTokens)
        assertEquals(88305L, parsed.cumulative.inputTokens)
        assertEquals(1487104L, parsed.cumulative.cacheReadTokens)
        assertEquals(54, parsed.messageCount)
    }

    @Test
    fun parsesNullableFieldsForUnknownModelAndAgy() {
        val payload = """
            {
              "thread_id": "agy:a1",
              "agent": "agy",
              "model": null,
              "context_length": null,
              "context_length_source": null,
              "used_tokens": null,
              "used_tokens_source": "unavailable",
              "cumulative": {"input_tokens": null, "output_tokens": null,
                             "cache_read_tokens": null, "estimated_cost_usd": null},
              "percent": null,
              "message_count": 3
            }
        """.trimIndent()
        val parsed = json.decodeFromString(ContextUsageResponse.serializer(), payload)
        assertNull(parsed.contextLength)
        assertNull(parsed.usedTokens)
        assertNull(parsed.cumulative.inputTokens)
        assertNull(effectiveContextPercent(parsed))
    }

    @Test
    fun shortensTokenCounts() {
        assertEquals("999", formatTokenCount(999))
        assertEquals("1k", formatTokenCount(1000))
        assertEquals("12.3k", formatTokenCount(12300))
        assertEquals("12.3k", formatTokenCount(12345))
        assertEquals("100k", formatTokenCount(99999))
        assertEquals("131k", formatTokenCount(131072))
        assertEquals("1024k", formatTokenCount(1024000))
    }

    @Test
    fun pillShowsUsedLimitAndPercent() {
        assertEquals("12.3k / 131k (9%)", formatContextPill(usage(), "使用量 不明", "上限 不明"))
        // API の percent を優先する
        assertEquals("12.3k / 131k (42%)", formatContextPill(usage(percent = 42.4), "使用量 不明", "上限 不明"))
    }

    @Test
    fun pillNeverInventsUsageWhenUsedTokensMissing() {
        assertEquals(
            "131k / 使用量 不明",
            formatContextPill(usage(usedTokens = null, source = "unavailable"), "使用量 不明", "上限 不明")
        )
    }

    @Test
    fun pillHandlesMissingLimit() {
        assertEquals(
            "12.3k / 上限 不明",
            formatContextPill(usage(contextLength = null), "使用量 不明", "上限 不明")
        )
        assertEquals(
            "使用量 不明 / 上限 不明",
            formatContextPill(usage(usedTokens = null, contextLength = null), "使用量 不明", "上限 不明")
        )
    }

    @Test
    fun percentIsComputedWhenApiOmitsIt() {
        val computed = effectiveContextPercent(usage(usedTokens = 13107))
        assertEquals(10.0, computed!!, 0.01)
    }

    @Test
    fun severityThresholdsAreMatchPlan() {
        assertEquals(ContextSeverity.NORMAL, contextSeverity(null))
        assertEquals(ContextSeverity.NORMAL, contextSeverity(80.0))
        assertEquals(ContextSeverity.WARN, contextSeverity(80.1))
        assertEquals(ContextSeverity.WARN, contextSeverity(95.0))
        assertEquals(ContextSeverity.CRITICAL, contextSeverity(95.1))
    }

    @Test
    fun nullableValuesRenderAsDashes() {
        assertEquals("—", formatNullableCount(null))
        assertEquals("42", formatNullableCount(42L))
        assertEquals("—", formatNullableCost(null))
        assertEquals("$0.00", formatNullableCost(0.0))
        assertEquals("<$0.01", formatNullableCost(0.004))
        assertEquals("0.42", formatNullableCost(0.42))
    }
}
