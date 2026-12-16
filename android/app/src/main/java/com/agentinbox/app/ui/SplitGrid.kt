package com.agentinbox.app.ui

import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import androidx.compose.ui.res.stringResource
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.ThreadDetail
import com.agentinbox.app.data.ThreadExportResponse
import com.agentinbox.app.data.ThreadSummary
import com.agentinbox.app.data.UploadResponse

/**
 * 複数セッションを同時に表示するグリッド。
 * 各セルは ThreadDetailPane（compact）を1つ持ち、詳細・下書き・実行状態・キューを
 * ペインごとに独立して持つ（状態は ViewModel の pane* マップが正）。
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun SplitGridArea(
    state: InboxUiState,
    grid: SplitGridSpec,
    onFocusPane: (Int) -> Unit,
    onClearPane: (Int) -> Unit,
    onAssignPane: (Int, String) -> Unit,
    onDraftChange: (String, String) -> Unit,
    onSendPaneReply: (String, String, Boolean) -> Unit,
    onCancelPaneRun: (String) -> Unit,
    onRewindPaneMessage: (String, String, Boolean) -> Unit,
    onReloadPane: (String) -> Unit,
    onLoadOlderPaneMessages: (String) -> Unit,
    onUploadPaneAttachment: (String, Uri) -> Unit,
    onRemovePaneAttachment: (String, String) -> Unit,
    onCancelPaneQueueItem: (String, String) -> Unit,
    onCyclePaneThread: (Int, Int) -> Unit,
    onToggleStar: (ThreadSummary) -> Unit,
    onToggleUnread: (ThreadSummary) -> Unit,
    onToggleArchive: (ThreadSummary) -> Unit,
    onTogglePin: (ThreadSummary) -> Unit,
    onRenameThread: (String, String) -> Unit,
    onUpdateThreadNote: (String, String) -> Unit,
    onUpdateThreadSnooze: (String, String) -> Unit,
    onUpdateExecPolicy: (String, String) -> Unit,
    onUpdateThreadLabels: (String, List<String>) -> Unit,
    onExportThread: (String, Boolean, Boolean, (ThreadExportResponse) -> Unit) -> Unit,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onOpenNewSession: () -> Unit,
    onNewSessionInPane: (Int) -> Unit = {},
    onConversationFontScaleChange: (Float) -> Unit,
    modifier: Modifier = Modifier
) {
    var pickerSlot by remember { mutableStateOf<Int?>(null) }
    // フィルタ結果を関連フィールドでだけ再計算する（ポーリングで state が変わるたびに
    // 全スレッドの filter+sort が走ってダイアログがカクつくのを防ぐ）
    val pickerThreads = remember(
        state.threads,
        state.searchResults,
        state.searchQuery,
        state.filter,
        state.selectedLabel,
        state.selectedWorkspace,
        state.selectedAgent,
        state.sortOrder
    ) { state.filteredThreads() }

    pickerSlot?.let { slot ->
        SplitPaneThreadPickerDialog(
            slot = slot,
            threads = pickerThreads,
            onDismiss = { pickerSlot = null },
            onPick = { threadId ->
                onAssignPane(slot, threadId)
                pickerSlot = null
            }
        )
    }

    Column(modifier = modifier.fillMaxSize()) {
        for (row in 0 until grid.rows) {
            Row(modifier = Modifier.weight(1f).fillMaxWidth()) {
                for (col in 0 until grid.columns) {
                    val slot = row * grid.columns + col
                    val threadId = state.splitPanes.getOrNull(slot).orEmpty()
                    Box(modifier = Modifier.weight(1f).fillMaxHeight()) {
                        if (threadId.isBlank()) {
                            if (state.isCreatingSession && state.activeSplitSlot == slot) {
                                // 新規セッション送信直後〜実スレッド出現まではこのスロットで作成中を出す
                                SplitPaneCreating(isActive = true)
                            } else {
                                SplitEmptyPane(
                                    slot = slot,
                                    isActive = state.activeSplitSlot == slot,
                                    onPick = { pickerSlot = slot },
                                    onNewSession = { onNewSessionInPane(slot) }
                                )
                            }
                        } else {
                            SplitPaneCell(
                                slot = slot,
                                threadId = threadId,
                                isActive = state.activeSplitSlot == slot,
                                state = state,
                                onFocusPane = onFocusPane,
                                onClearPane = onClearPane,
                                onDraftChange = onDraftChange,
                                onSendPaneReply = onSendPaneReply,
                                onCancelPaneRun = onCancelPaneRun,
                                onRewindPaneMessage = onRewindPaneMessage,
                                onReloadPane = onReloadPane,
                                onLoadOlderPaneMessages = onLoadOlderPaneMessages,
                                onUploadPaneAttachment = onUploadPaneAttachment,
                                onRemovePaneAttachment = onRemovePaneAttachment,
                                onCancelPaneQueueItem = onCancelPaneQueueItem,
                                onCyclePaneThread = onCyclePaneThread,
                                onToggleStar = onToggleStar,
                                onToggleUnread = onToggleUnread,
                                onToggleArchive = onToggleArchive,
                                onTogglePin = onTogglePin,
                                onRenameThread = onRenameThread,
                                onUpdateThreadNote = onUpdateThreadNote,
                                onUpdateThreadSnooze = onUpdateThreadSnooze,
                                onUpdateExecPolicy = onUpdateExecPolicy,
                                onUpdateThreadLabels = onUpdateThreadLabels,
                                onExportThread = onExportThread,
                                onUpdateShortcuts = onUpdateShortcuts,
                                onOpenNewSession = onOpenNewSession,
                                onConversationFontScaleChange = onConversationFontScaleChange
                            )
                        }
                    }
                    if (col < grid.columns - 1) {
                        VerticalDivider()
                    }
                }
            }
            if (row < grid.rows - 1) {
                HorizontalDivider()
            }
        }
    }
}

@Composable
private fun SplitPaneCreating(isActive: Boolean) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(
                if (isActive) MaterialTheme.colorScheme.secondaryContainer
                else MaterialTheme.colorScheme.surfaceContainerLowest
            )
            .then(
                if (isActive) Modifier.border(2.dp, MaterialTheme.colorScheme.primary) else Modifier
            )
            .padding(12.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        CircularProgressIndicator(modifier = Modifier.size(28.dp))
        Spacer(modifier = Modifier.size(8.dp))
        Text(
            text = stringResource(R.string.split_pane_creating),
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
    }
}

@Composable
private fun SplitEmptyPane(
    slot: Int,
    isActive: Boolean,
    onPick: () -> Unit,
    onNewSession: () -> Unit
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(
                if (isActive) MaterialTheme.colorScheme.secondaryContainer
                else MaterialTheme.colorScheme.surfaceContainerLowest
            )
            .clickable(onClick = onPick)
            .then(
                if (isActive) Modifier.border(2.dp, MaterialTheme.colorScheme.primary) else Modifier
            )
            .padding(12.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Text(
            text = stringResource(R.string.split_pane_empty, slot + 1),
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis
        )
        Spacer(modifier = Modifier.size(8.dp))
        OutlinedButton(onClick = onPick) {
            Text(stringResource(R.string.split_pane_pick))
        }
        Spacer(modifier = Modifier.size(4.dp))
        TextButton(onClick = onNewSession) {
            Text(stringResource(R.string.split_pane_new))
        }
    }
}

@Composable
private fun SplitPaneCell(
    slot: Int,
    threadId: String,
    isActive: Boolean,
    state: InboxUiState,
    onFocusPane: (Int) -> Unit,
    onClearPane: (Int) -> Unit,
    onDraftChange: (String, String) -> Unit,
    onSendPaneReply: (String, String, Boolean) -> Unit,
    onCancelPaneRun: (String) -> Unit,
    onRewindPaneMessage: (String, String, Boolean) -> Unit,
    onReloadPane: (String) -> Unit,
    onLoadOlderPaneMessages: (String) -> Unit,
    onUploadPaneAttachment: (String, Uri) -> Unit,
    onRemovePaneAttachment: (String, String) -> Unit,
    onCancelPaneQueueItem: (String, String) -> Unit,
    onCyclePaneThread: (Int, Int) -> Unit,
    onToggleStar: (ThreadSummary) -> Unit,
    onToggleUnread: (ThreadSummary) -> Unit,
    onToggleArchive: (ThreadSummary) -> Unit,
    onTogglePin: (ThreadSummary) -> Unit,
    onRenameThread: (String, String) -> Unit,
    onUpdateThreadNote: (String, String) -> Unit,
    onUpdateThreadSnooze: (String, String) -> Unit,
    onUpdateExecPolicy: (String, String) -> Unit,
    onUpdateThreadLabels: (String, List<String>) -> Unit,
    onExportThread: (String, Boolean, Boolean, (ThreadExportResponse) -> Unit) -> Unit,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onOpenNewSession: () -> Unit,
    onConversationFontScaleChange: (Float) -> Unit
) {
    val detail = state.paneDetails[threadId]
    val isLoading = threadId in state.paneLoading && detail == null
    Column(
        modifier = Modifier
            .fillMaxSize()
            // 枠内のどこを触ってもアクティブ（フォーカス）ペインに切り替える（消費はしないので子の操作は通常通り）
            .pointerInput(slot, isActive) {
                if (!isActive) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press) onFocusPane(slot)
                        }
                    }
                }
            }
            .then(
                if (isActive) Modifier.border(2.dp, MaterialTheme.colorScheme.primary) else Modifier
            )
    ) {
        // ペインのヘッダ（タイトル・状態・フォーカス・閉じる）
        Surface(
            tonalElevation = if (isActive) 4.dp else 1.dp,
            color = if (isActive) {
                MaterialTheme.colorScheme.secondaryContainer
            } else {
                MaterialTheme.colorScheme.surfaceContainerHigh
            },
            modifier = Modifier.fillMaxWidth()
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onFocusPane(slot) }
                    .padding(horizontal = 8.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                val status = detail?.status ?: "idle"
                StatusDot(status = status)
                Text(
                    text = "${slot + 1}",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                AgentBadge(agent = detail?.agent ?: "")
                Text(
                    text = detail?.let { it.customTitle?.takeIf { ct -> ct.isNotBlank() } ?: it.title }
                        ?: stringResource(R.string.split_pane_loading),
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = if (isActive) FontWeight.Bold else FontWeight.Normal,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                if (detail != null && detail.status == "running") {
                    Text(
                        text = statusLabel(status),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary
                    )
                }
                IconButton(
                    onClick = { onClearPane(slot) },
                    modifier = Modifier.size(28.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.Close,
                        contentDescription = stringResource(R.string.split_pane_close),
                        modifier = Modifier.size(16.dp)
                    )
                }
            }
        }
        if (isLoading) {
            Box(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentAlignment = Alignment.Center
            ) {
                CircularProgressIndicator()
            }
        } else if (detail == null) {
            Box(
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentAlignment = Alignment.Center
            ) {
                Text(
                    text = stringResource(R.string.split_pane_loading),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        } else {
            ThreadDetailPane(
                detail = detail,
                initialSearchQuery = "",
                replyText = state.drafts[threadId].orEmpty(),
                onReplyTextChange = { text -> onDraftChange(threadId, text) },
                isLoading = false,
                isSendingReply = threadId in state.paneSending,
                isCancelling = threadId in state.paneCancelling,
                isRewinding = threadId in state.paneRewinding,
                runStatus = state.paneRunStatuses[threadId],
                isExportingThread = state.isExportingThread,
                onToggleStar = onToggleStar,
                onToggleUnread = onToggleUnread,
                onToggleArchive = onToggleArchive,
                onTogglePin = onTogglePin,
                onCloseThread = { onClearPane(slot) },
                onRenameThread = onRenameThread,
                onUpdateThreadNote = onUpdateThreadNote,
                onUpdateThreadSnooze = onUpdateThreadSnooze,
                onExecPolicyChange = { policy -> onUpdateExecPolicy(threadId, policy) },
                availableLabels = state.availableLabels,
                onUpdateThreadLabels = onUpdateThreadLabels,
                onExportThread = onExportThread,
                onSendReply = { text, clear -> onSendPaneReply(threadId, text, clear) },
                onCancelRun = { onCancelPaneRun(threadId) },
                onRewindMessage = { msgId, inclusive -> onRewindPaneMessage(threadId, msgId, inclusive) },
                onReload = { onReloadPane(threadId) },
                hasOlderMessages = threadId in state.paneHasOlder,
                isLoadingOlderMessages = threadId in state.paneLoadingOlder,
                totalMessageCount = state.paneTotalMessages[threadId] ?: detail.messages.size,
                onLoadOlderMessages = { onLoadOlderPaneMessages(threadId) },
                onNewSession = onOpenNewSession,
                shortcuts = state.settings.shortcuts,
                shortcutsPerRow = state.settings.shortcutsPerRow,
                conversationFontScale = state.settings.conversationFontScale,
                onConversationFontScaleChange = onConversationFontScaleChange,
                pendingAttachments = state.pendingAttachmentsFor(threadId),
                isUploadingAttachment = threadId in state.paneUploading,
                onUpdateShortcuts = onUpdateShortcuts,
                onSelectPreviousSession = { onCyclePaneThread(slot, -1) },
                onSelectNextSession = { onCyclePaneThread(slot, 1) },
                onUploadAttachment = { uri -> onUploadPaneAttachment(threadId, uri) },
                onRemoveAttachment = { path -> onRemovePaneAttachment(threadId, path) },
                queueItems = state.paneQueues[threadId]?.items.orEmpty(),
                cancellingQueueItemId = state.paneCancellingQueueItem[threadId],
                onCancelQueueItem = { itemId -> onCancelPaneQueueItem(threadId, itemId) },
                contextUsage = state.paneContext[threadId],
                auth = state.auth,
                compact = true,
                modifier = Modifier.weight(1f).fillMaxWidth()
            )
        }
    }
}

@Composable
private fun SplitPaneThreadPickerDialog(
    slot: Int,
    threads: List<ThreadSummary>,
    onDismiss: () -> Unit,
    onPick: (String) -> Unit
) {
    var query by remember { mutableStateOf("") }
    val filtered = remember(threads, query) {
        val q = query.trim().lowercase()
        if (q.isEmpty()) threads else threads.filter {
            it.title.lowercase().contains(q) ||
                it.agent.lowercase().contains(q) ||
                it.workspace.lowercase().contains(q)
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(stringResource(R.string.split_pane_picker_title, slot + 1)) },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    singleLine = true,
                    placeholder = { Text(stringResource(R.string.split_pane_search_hint)) },
                    modifier = Modifier.fillMaxWidth()
                )
                LazyColumn(modifier = Modifier.fillMaxWidth().heightIn(max = 360.dp)) {
                    items(filtered, key = { it.id }) { thread ->
                        Column(
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { onPick(thread.id) }
                                .padding(vertical = 8.dp, horizontal = 4.dp)
                        ) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp)
                            ) {
                                StatusDot(status = thread.status)
                                AgentBadge(agent = thread.agent)
                                Text(
                                    text = thread.title.ifBlank { thread.id },
                                    style = MaterialTheme.typography.bodyMedium,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f)
                                )
                            }
                            if (thread.snippet.isNotBlank()) {
                                Text(
                                    text = thread.snippet,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.padding(start = 18.dp)
                                )
                            }
                        }
                        HorizontalDivider()
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text(stringResource(R.string.close))
            }
        }
    )
}
