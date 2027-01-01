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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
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
import androidx.compose.ui.input.pointer.isTertiaryPressed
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
    onLoadModels: (String) -> Unit = {},
    onCreateSession: (agent: String, prompt: String, workspace: String?, model: String?, contextLength: Int?, reasoningEffort: String?, execPolicy: String, clearDraft: Boolean) -> Unit = { _, _, _, _, _, _, _, _ -> },
    onCancelNewSession: () -> Unit = {},
    onUploadNewSessionAttachment: (Uri) -> Unit = {},
    onRemoveNewSessionAttachment: (String) -> Unit = {},
    onBrowseWorkspaces: (String?) -> Unit = {},
    onUpsertWorkspace: (path: String, alias: String, pinned: Boolean, markUsed: Boolean) -> Unit = { _, _, _, _ -> },
    onToggleWorkspacePin: (String) -> Unit = {},
    onRemoveWorkspace: (String) -> Unit = {},
    onConversationFontScaleChange: (Float) -> Unit,
    modifier: Modifier = Modifier
) {
    Column(modifier = modifier.fillMaxSize()) {
        for (row in 0 until grid.rows) {
            Row(modifier = Modifier.weight(1f).fillMaxWidth()) {
                for (col in 0 until grid.columns) {
                    val slot = row * grid.columns + col
                    val threadId = state.splitPanes.getOrNull(slot).orEmpty()
                    Box(modifier = Modifier.weight(1f).fillMaxHeight()) {
                        if (slot in state.creatingSplitSlots) {
                            // 新規セッション送信直後〜実スレッド割当完了までは予約スロットで作成中を出す
                            SplitPaneCreating(isActive = state.activeSplitSlot == slot)
                        } else if (state.pendingNewSessionSlot == slot) {
                            // 枠内でそのまま新規セッション作成フォームを表示する
                            SplitNewSessionCell(
                                slot = slot,
                                isActive = state.activeSplitSlot == slot,
                                state = state,
                                onFocusPane = onFocusPane,
                                onCancelNewSession = onCancelNewSession,
                                onDraftChange = onDraftChange,
                                onLoadModels = onLoadModels,
                                onCreateSession = onCreateSession,
                                onUpdateShortcuts = onUpdateShortcuts,
                                onCyclePaneThread = onCyclePaneThread,
                                onUploadAttachment = onUploadNewSessionAttachment,
                                onRemoveAttachment = onRemoveNewSessionAttachment,
                                onBrowseWorkspaces = onBrowseWorkspaces,
                                onUpsertWorkspace = onUpsertWorkspace,
                                onToggleWorkspacePin = onToggleWorkspacePin,
                                onRemoveWorkspace = onRemoveWorkspace
                            )
                        } else if (threadId.isBlank()) {
                            SplitEmptyPane(
                                slot = slot,
                                isActive = state.activeSplitSlot == slot,
                                onActivate = { onFocusPane(slot) },
                                onNewSession = { onNewSessionInPane(slot) }
                            )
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
private fun SplitNewSessionCell(
    slot: Int,
    isActive: Boolean,
    state: InboxUiState,
    onFocusPane: (Int) -> Unit,
    onCancelNewSession: () -> Unit,
    onDraftChange: (String, String) -> Unit,
    onLoadModels: (String) -> Unit,
    onCreateSession: (agent: String, prompt: String, workspace: String?, model: String?, contextLength: Int?, reasoningEffort: String?, execPolicy: String, clearDraft: Boolean) -> Unit,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onCyclePaneThread: (Int, Int) -> Unit,
    onUploadAttachment: (Uri) -> Unit,
    onRemoveAttachment: (String) -> Unit,
    onBrowseWorkspaces: (String?) -> Unit,
    onUpsertWorkspace: (path: String, alias: String, pinned: Boolean, markUsed: Boolean) -> Unit,
    onToggleWorkspacePin: (String) -> Unit,
    onRemoveWorkspace: (String) -> Unit
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            // 枠内のどこを触ってもアクティブペインに切り替える
            .pointerInput(slot, isActive) {
                if (!isActive) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press && !ev.buttons.isTertiaryPressed) {
                                onFocusPane(slot)
                            }
                        }
                    }
                }
            }
            .then(
                if (isActive) Modifier.border(2.dp, MaterialTheme.colorScheme.primary) else Modifier
            )
    ) {
        Surface(
            tonalElevation = if (isActive) 4.dp else 1.dp,
            color = if (isActive) {
                MaterialTheme.colorScheme.secondaryContainer
            } else {
                MaterialTheme.colorScheme.surfaceContainerHigh
            },
            modifier = Modifier
                .fillMaxWidth()
                .pointerInput(slot) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press && ev.buttons.isTertiaryPressed) {
                                ev.changes.forEach { it.consume() }
                                onCancelNewSession()
                            }
                        }
                    }
                }
        ) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onFocusPane(slot) }
                    .padding(horizontal = 8.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Text(
                    text = "${slot + 1}",
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Text(
                    text = stringResource(R.string.new_session),
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = if (isActive) FontWeight.Bold else FontWeight.Normal,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                IconButton(
                    onClick = onCancelNewSession,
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
        NewSessionPane(
            state = state,
            replyText = state.drafts[NEW_SESSION_THREAD_ID].orEmpty(),
            onReplyTextChange = { text -> onDraftChange(NEW_SESSION_THREAD_ID, text) },
            onLoadModels = onLoadModels,
            onCreateSession = onCreateSession,
            onUpdateShortcuts = onUpdateShortcuts,
            onSelectPreviousSession = { onCyclePaneThread(slot, -1) },
            onSelectNextSession = { onCyclePaneThread(slot, 1) },
            onUploadAttachment = onUploadAttachment,
            onRemoveAttachment = onRemoveAttachment,
            onBrowseWorkspaces = onBrowseWorkspaces,
            onUpsertWorkspace = onUpsertWorkspace,
            onToggleWorkspacePin = onToggleWorkspacePin,
            onRemoveWorkspace = onRemoveWorkspace,
            compact = true,
            autoFocusInput = isActive,
            modifier = Modifier.weight(1f).fillMaxWidth()
        )
    }
}

@Composable
private fun SplitEmptyPane(
    slot: Int,
    isActive: Boolean,
    onActivate: () -> Unit,
    onNewSession: () -> Unit
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(
                if (isActive) MaterialTheme.colorScheme.secondaryContainer
                else MaterialTheme.colorScheme.surfaceContainerLowest
            )
            .clickable(onClick = onActivate)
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
        // 空きペインのタップはアクティブ化のみ（ピッカーは開かない）。
        // 既存セッションは左のインボックス一覧、新規はこのボタンから。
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
    var showRenameDialog by remember(threadId) { mutableStateOf(false) }
    var renameInput by remember(threadId, detail?.title, detail?.customTitle) {
        mutableStateOf(detail?.customTitle?.takeIf { it.isNotBlank() } ?: detail?.title.orEmpty())
    }
    if (showRenameDialog && detail != null) {
        AlertDialog(
            onDismissRequest = { showRenameDialog = false },
            title = { Text(stringResource(R.string.rename_thread)) },
            text = {
                OutlinedTextField(
                    value = renameInput,
                    onValueChange = { renameInput = it },
                    placeholder = { Text(stringResource(R.string.rename_thread_hint)) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        onRenameThread(detail.id, renameInput)
                        showRenameDialog = false
                    }
                ) {
                    Text(stringResource(R.string.save_title))
                }
            },
            dismissButton = {
                Row {
                    if (!detail.customTitle.isNullOrBlank()) {
                        TextButton(
                            onClick = {
                                onRenameThread(detail.id, "")
                                showRenameDialog = false
                            }
                        ) {
                            Text(stringResource(R.string.reset_title))
                        }
                    }
                    TextButton(onClick = { showRenameDialog = false }) {
                        Text(stringResource(R.string.cancel))
                    }
                }
            }
        )
    }
    Column(
        modifier = Modifier
            .fillMaxSize()
            // 枠内のどこを触ってもアクティブ（フォーカス）ペインに切り替える（消費はしないので子の操作は通常通り）
            .pointerInput(slot, isActive) {
                if (!isActive) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press && !ev.buttons.isTertiaryPressed) {
                                onFocusPane(slot)
                            }
                        }
                    }
                }
            }
            .then(
                if (isActive) Modifier.border(2.dp, MaterialTheme.colorScheme.primary) else Modifier
            )
    ) {
        // ペインのヘッダ（タイトル・状態・名前変更・フォーカス・閉じる）
        Surface(
            tonalElevation = if (isActive) 4.dp else 1.dp,
            color = if (isActive) {
                MaterialTheme.colorScheme.secondaryContainer
            } else {
                MaterialTheme.colorScheme.surfaceContainerHigh
            },
            modifier = Modifier
                .fillMaxWidth()
                .pointerInput(slot) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press && ev.buttons.isTertiaryPressed) {
                                ev.changes.forEach { it.consume() }
                                onClearPane(slot)
                            }
                        }
                    }
                }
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
                    modifier = Modifier
                        .weight(1f)
                        .clickable(enabled = detail != null) {
                            if (isActive && detail != null) {
                                renameInput = detail.customTitle?.takeIf { it.isNotBlank() } ?: detail.title
                                showRenameDialog = true
                            } else {
                                onFocusPane(slot)
                            }
                        }
                )
                if (detail != null && detail.status == "running") {
                    Text(
                        text = statusLabel(status),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.primary
                    )
                }
                if (detail != null) {
                    IconButton(
                        onClick = {
                            onFocusPane(slot)
                            renameInput = detail.customTitle?.takeIf { it.isNotBlank() } ?: detail.title
                            showRenameDialog = true
                        },
                        modifier = Modifier.size(28.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.Edit,
                            contentDescription = stringResource(R.string.rename_thread),
                            modifier = Modifier.size(15.dp)
                        )
                    }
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
                shortcutMaxRows = state.settings.shortcutMaxRows,
                composerRowHeightDp = state.settings.composerRowHeightDp,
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
                autoFocusInput = isActive,
                modifier = Modifier.weight(1f).fillMaxWidth()
            )
        }
    }
}
