package com.agentinbox.app

import com.agentinbox.app.data.ThreadMessage
import com.agentinbox.app.ui.MessageRoleFilter
import com.agentinbox.app.ui.countToolOrThinkingMessages
import com.agentinbox.app.ui.filterThreadMessages
import com.agentinbox.app.ui.isToolOrThinkingRole
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MessageRoleFilterTest {

    private fun msg(id: String, role: String) = ThreadMessage(
        id = id,
        role = role,
        content = "body-$id",
        timestamp = "2026-12-11T00:00:00Z"
    )

    @Test
    fun isToolOrThinkingRoleMatchesOnlyToolAndThinking() {
        assertTrue(isToolOrThinkingRole("tool"))
        assertTrue(isToolOrThinkingRole("thinking"))
        assertFalse(isToolOrThinkingRole("user"))
        assertFalse(isToolOrThinkingRole("assistant"))
    }

    @Test
    fun filterThreadMessagesSeparatesConversationAndTools() {
        val sample = listOf(
            msg("1", "user"),
            msg("2", "thinking"),
            msg("3", "tool"),
            msg("4", "assistant")
        )
        assertEquals(4, filterThreadMessages(sample, MessageRoleFilter.ALL).size)
        assertEquals(listOf("1", "4"), filterThreadMessages(sample, MessageRoleFilter.CONVERSATION).map { it.id })
        assertEquals(listOf("2", "3"), filterThreadMessages(sample, MessageRoleFilter.TOOLS).map { it.id })
        assertEquals(2, countToolOrThinkingMessages(sample))
    }

    @Test
    fun notificationRoleStaysInConversationButNeverInTools() {
        val sample = listOf(
            msg("1", "user"),
            msg("2", "notification"),
            msg("3", "tool")
        )
        // 内部通知はユーザー発話の代わりに会話ビューへ出る（自分の発言に見せない）
        assertEquals(
            listOf("1", "2"),
            filterThreadMessages(sample, MessageRoleFilter.CONVERSATION).map { it.id }
        )
        assertEquals(listOf("3"), filterThreadMessages(sample, MessageRoleFilter.TOOLS).map { it.id })
        assertFalse(isToolOrThinkingRole("notification"))
    }
}