package com.agentinbox.app.ui

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import com.agentinbox.app.data.ThreadMessage

enum class MessageRoleFilter { ALL, CONVERSATION, TOOLS }

fun isToolOrThinkingRole(role: String): Boolean {
    return role == "tool" || role == "thinking"
}

fun filterThreadMessages(
    messages: List<ThreadMessage>,
    filter: MessageRoleFilter
): List<ThreadMessage> {
    return when (filter) {
        MessageRoleFilter.ALL -> messages
        MessageRoleFilter.CONVERSATION -> messages.filter {
            it.role == "user" || it.role == "assistant" || it.role == "notification"
        }
        MessageRoleFilter.TOOLS -> messages.filter { isToolOrThinkingRole(it.role) }
    }
}

fun countToolOrThinkingMessages(messages: List<ThreadMessage>): Int {
    return messages.count { isToolOrThinkingRole(it.role) }
}

@Composable
fun MessageRoleFilterBar(
    selected: MessageRoleFilter,
    totalCount: Int,
    conversationCount: Int,
    toolCount: Int,
    onSelect: (MessageRoleFilter) -> Unit,
    modifier: Modifier = Modifier
) {
    if (toolCount <= 0 && selected == MessageRoleFilter.ALL) return
    Row(
        modifier = modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 12.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        FilterChip(
            selected = selected == MessageRoleFilter.ALL,
            onClick = { onSelect(MessageRoleFilter.ALL) },
            label = { Text(stringResource(R.string.msg_filter_all, totalCount)) }
        )
        FilterChip(
            selected = selected == MessageRoleFilter.CONVERSATION,
            onClick = { onSelect(MessageRoleFilter.CONVERSATION) },
            label = { Text(stringResource(R.string.msg_filter_conversation, conversationCount)) }
        )
        FilterChip(
            selected = selected == MessageRoleFilter.TOOLS,
            onClick = { onSelect(MessageRoleFilter.TOOLS) },
            label = { Text(stringResource(R.string.msg_filter_tools, toolCount)) }
        )
    }
}