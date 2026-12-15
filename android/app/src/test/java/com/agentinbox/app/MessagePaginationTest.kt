package com.agentinbox.app

import com.agentinbox.app.data.ThreadMessage
import com.agentinbox.app.data.ThreadMessagesResponse
import com.agentinbox.app.data.ThreadSummary
import com.agentinbox.app.ui.mergeNewestMessages
import com.agentinbox.app.ui.mergeOlderMessages
import com.agentinbox.app.ui.remainingOlderMessageCount
import com.agentinbox.app.ui.toThreadDetail
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MessagePaginationTest {

    private val json = Json { ignoreUnknownKeys = true }

    private fun msg(id: String, content: String = "msg-$id"): ThreadMessage {
        return ThreadMessage(
            id = id,
            role = "user",
            content = content,
            timestamp = "2026-12-11T00:00:00Z"
        )
    }

    @Test
    fun mergeOlderMessagesReversesDescPrependsAndDeduplicates() {
        val existing = listOf(msg("m3"), msg("m4"), msg("m5"))
        // Bridge returns order=desc: newest-of-older-page first
        val olderDesc = listOf(msg("m3"), msg("m2"), msg("m1"), msg("m2"))
        val merged = mergeOlderMessages(existing, olderDesc)
        assertEquals(listOf("m1", "m2", "m3", "m4", "m5"), merged.map { it.id })
    }

    @Test
    fun mergeOlderMessagesHandlesEmptyOlderList() {
        val existing = listOf(msg("m1"), msg("m2"))
        assertEquals(existing, mergeOlderMessages(existing, emptyList()))
    }

    @Test
    fun mergeNewestMessagesKeepsLoadedHistoryAndAppendsNewTail() {
        // 既存は最新50件を昇順で保持（過去ページも読み込み済み）
        val existing = (1..50).map { msg("m$it") }
        // bridge は order=desc: 新しい順に 45..50 + 新着 51,52
        val newestDesc = (52 downTo 45).map { msg("m$it") }
        val merged = mergeNewestMessages(existing, newestDesc)
        assertEquals((1..52).map { "m$it" }, merged.map { it.id })
    }

    @Test
    fun mergeNewestMessagesTrimsOptimisticLocalMessagesPresentInServerTail() {
        val existing = listOf(msg("m1"), msg("m2"), msg("local-optimistic"))
        val newestDesc = listOf(msg("m3"), msg("m2"), msg("m1"))
        val merged = mergeNewestMessages(existing, newestDesc)
        assertEquals(listOf("m1", "m2", "m3"), merged.map { it.id })
    }

    @Test
    fun mergeNewestMessagesFallsBackToTailWhenNoOverlap() {
        val existing = listOf(msg("m1"), msg("m2"))
        val newestDesc = listOf(msg("m5"), msg("m4"), msg("m3"))
        val merged = mergeNewestMessages(existing, newestDesc)
        assertEquals(listOf("m3", "m4", "m5"), merged.map { it.id })
    }

    @Test
    fun mergeNewestMessagesHandlesEmptyTail() {
        val existing = listOf(msg("m1"), msg("m2"))
        assertEquals(existing, mergeNewestMessages(existing, emptyList()))
    }

    @Test
    fun remainingOlderMessageCountClampsAtZero() {
        assertEquals(70, remainingOlderMessageCount(loadedCount = 50, totalCount = 120))
        assertEquals(0, remainingOlderMessageCount(loadedCount = 50, totalCount = 50))
        assertEquals(0, remainingOlderMessageCount(loadedCount = 60, totalCount = 50))
    }

    @Test
    fun toThreadDetailPreservesAllMetadataFields() {
        val summary = ThreadSummary(
            id = "hermes:abc",
            agent = "hermes",
            externalId = "abc",
            title = "Original",
            snippet = "snip",
            status = "idle",
            workspace = "/ws",
            updatedAt = "2026-12-11T05:00:00Z",
            unread = true,
            starred = true,
            archived = false,
            labels = listOf("ops", "urgent"),
            messageCount = 120,
            pinned = true,
            customTitle = "Custom",
            note = "Remember this",
            snoozeUntil = "2026-12-12T00:00:00Z"
        )
        val messages = listOf(msg("m119"), msg("m120"))
        val detail = summary.toThreadDetail(messages)
        assertEquals("hermes:abc", detail.id)
        assertEquals("Custom", detail.customTitle)
        assertEquals("Remember this", detail.note)
        assertEquals("2026-12-12T00:00:00Z", detail.snoozeUntil)
        assertEquals(listOf("ops", "urgent"), detail.labels)
        assertEquals(2, detail.messages.size)
        assertTrue(detail.pinned)
    }

    @Test
    fun threadMessagesResponseDeserializesSnakeCaseFields() {
        val raw = """
            {
              "thread_id": "agy:t1",
              "items": [
                {"id": "m2", "role": "assistant", "content": "hi", "timestamp": "2026-12-11T01:00:00Z"}
              ],
              "total": 120,
              "limit": 50,
              "offset": 0,
              "has_more": true
            }
        """.trimIndent()
        val parsed = json.decodeFromString(ThreadMessagesResponse.serializer(), raw)
        assertEquals("agy:t1", parsed.threadId)
        assertEquals(1, parsed.items.size)
        assertEquals(120, parsed.total)
        assertEquals(50, parsed.limit)
        assertEquals(0, parsed.offset)
        assertTrue(parsed.hasMore)
    }
}