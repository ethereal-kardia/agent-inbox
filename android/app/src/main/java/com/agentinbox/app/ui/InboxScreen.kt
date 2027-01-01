package com.agentinbox.app.ui

import androidx.compose.animation.AnimatedVisibility
import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import java.text.Normalizer
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Logout
import androidx.compose.material.icons.automirrored.filled.MenuOpen
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Archive
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.Build
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Clear
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.ContentPaste
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.PushPin
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.MarkEmailRead
import androidx.compose.material.icons.filled.MarkEmailUnread
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Share
import androidx.compose.material.icons.filled.Snooze
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.StarBorder
import androidx.compose.material.icons.automirrored.filled.Label
import androidx.compose.material.icons.automirrored.filled.Sort
import androidx.compose.material.icons.automirrored.filled.StickyNote2
import com.agentinbox.app.data.ThreadSortOrder
import com.agentinbox.app.data.nextSortOrder
import com.agentinbox.app.data.LabelStat
import com.agentinbox.app.data.computeAgentStats
import com.agentinbox.app.data.computeWorkspaceStats
import com.agentinbox.app.data.isInterruptedExit
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material.icons.filled.SystemUpdate
import androidx.compose.material.icons.filled.Unarchive
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Card
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.TextButton
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.MenuAnchorType
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.material3.Surface
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.VerticalDivider
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.debounce
import kotlinx.coroutines.flow.drop
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.isTertiaryPressed
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.LinkAnnotation
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.TextLinkStyles
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withLink
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import com.agentinbox.app.data.AuthConfig
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.ShortcutActionType
import com.agentinbox.app.data.ThreadDetail
import com.agentinbox.app.data.ThreadExportResponse
import com.agentinbox.app.data.UploadResponse
import com.agentinbox.app.data.ThreadMessage
import com.agentinbox.app.data.ThreadRunStatus
import com.agentinbox.app.data.ThreadQueueItem
import com.agentinbox.app.data.ContextUsageResponse
import com.agentinbox.app.data.formatElapsed
import com.agentinbox.app.data.runStatusForThread
import com.agentinbox.app.data.shouldShowRunCardForThread
import com.agentinbox.app.data.liveElapsedSeconds
import com.agentinbox.app.data.ThreadSummary
import com.agentinbox.app.data.formatFilterChipLabel
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.regex.Pattern

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun InboxScreen(
    state: InboxUiState,
    onRefresh: () -> Unit,
    onDisconnect: () -> Unit,
    onOpenSettings: () -> Unit,
    onSearchChange: (String) -> Unit,
    onRemoveSearchHistory: (String) -> Unit = {},
    onClearSearchHistory: () -> Unit = {},
    onFilterChange: (InboxFilter) -> Unit,
    onSelectThread: (String?) -> Unit,
    onCancelNewSession: () -> Unit = {},
    onSelectPreviousSession: () -> Unit,
    onSelectNextSession: () -> Unit,
    onToggleStar: (ThreadSummary) -> Unit,
    onToggleUnread: (ThreadSummary) -> Unit,
    onToggleArchive: (ThreadSummary) -> Unit,
    onTogglePin: (ThreadSummary) -> Unit,
    onRenameThread: (threadId: String, title: String) -> Unit,
    onUpdateThreadNote: (threadId: String, note: String) -> Unit = { _, _ -> },
    onUpdateThreadSnooze: (threadId: String, snoozeUntil: String) -> Unit = { _, _ -> },
    onUpdateExecPolicy: (threadId: String, policy: String) -> Unit = { _, _ -> },
    onSelectLabel: (String?) -> Unit = {},
    onSelectWorkspace: (String?) -> Unit = {},
    onSelectAgent: (String?) -> Unit = {},
    onSortOrderChange: (ThreadSortOrder) -> Unit = {},
    onClearAllFilters: () -> Unit = {},
    onUpdateThreadLabels: (threadId: String, labels: List<String>) -> Unit = { _, _ -> },
    onBulkMarkRead: (List<String>) -> Unit,
    onBulkArchive: (List<String>) -> Unit,
    onListScroll: (Int, Int) -> Unit = { _, _ -> },
    onExportThread: (threadId: String, includeThinking: Boolean, includeTools: Boolean, onExported: (ThreadExportResponse) -> Unit) -> Unit,
    onClearError: () -> Unit,
    onCheckUpdate: () -> Unit,
    onInstallUpdate: () -> Unit,
    onSendReply: (String, Boolean) -> Unit,
    onDraftChange: (threadId: String, text: String) -> Unit,
    onCancelRun: () -> Unit,
    onCancelQueueItem: (String) -> Unit = {},
    onRewindMessage: (messageId: String, inclusive: Boolean) -> Unit,
    onReloadThread: () -> Unit,
    onLoadOlderMessages: () -> Unit = {},
    onLoadModels: (String) -> Unit,
    onOpenNewSession: () -> Unit,
    onOpenNewSessionInPane: (Int) -> Unit = {},
    onCreateSession: (agent: String, prompt: String, workspace: String?, model: String?, contextLength: Int?, reasoningEffort: String?, execPolicy: String, clearDraft: Boolean) -> Unit,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onUploadAttachment: (Uri) -> Unit,
    onRemoveAttachment: (String) -> Unit,
    onBrowseWorkspaces: (String?) -> Unit,
    onUpsertWorkspace: (path: String, alias: String, pinned: Boolean, markUsed: Boolean) -> Unit,
    onToggleWorkspacePin: (String) -> Unit,
    onRemoveWorkspace: (String) -> Unit,
    onConversationFontScaleChange: (Float) -> Unit = {},
    onInboxListFontScaleChange: (Float) -> Unit = {},
    onAssignPane: (Int, String) -> Unit = { _, _ -> },
    onFocusPane: (Int) -> Unit = {},
    onClearPane: (Int) -> Unit = {},
    onVisibleSplitPaneCountChange: (Int) -> Unit = {},
    onSendPaneReply: (String, String, Boolean) -> Unit = { _, _, _ -> },
    onCancelPaneRun: (String) -> Unit = {},
    onRewindPaneMessage: (String, String, Boolean) -> Unit = { _, _, _ -> },
    onReloadPane: (String) -> Unit = {},
    onLoadOlderPaneMessages: (String) -> Unit = {},
    onUploadPaneAttachment: (String, Uri) -> Unit = { _, _ -> },
    onRemovePaneAttachment: (String, String) -> Unit = { _, _ -> },
    onCancelPaneQueueItem: (String, String) -> Unit = { _, _ -> },
    onCyclePaneThread: (Int, Int) -> Unit = { _, _ -> }
) {
    val snackbarHostState = remember { SnackbarHostState() }
    val coroutineScope = rememberCoroutineScope()
    val archivedMsg = stringResource(R.string.archived_snackbar)
    val unarchivedMsg = stringResource(R.string.unarchived_snackbar)
    val undoLabel = stringResource(R.string.undo)

    val handleToggleArchive: (ThreadSummary) -> Unit = { thread ->
        val wasArchived = thread.archived
        onToggleArchive(thread)
        coroutineScope.launch {
            snackbarHostState.currentSnackbarData?.dismiss()
            val result = snackbarHostState.showSnackbar(
                message = if (wasArchived) unarchivedMsg else archivedMsg,
                actionLabel = undoLabel,
                duration = SnackbarDuration.Short
            )
            if (result == SnackbarResult.ActionPerformed) {
                onToggleArchive(thread.copy(archived = !wasArchived))
            }
        }
    }

    LaunchedEffect(state.errorMessage) {
        val msg = state.errorMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            onClearError()
        }
    }

    var showSidebar by rememberSaveable { mutableStateOf(true) }
    var showDisconnectDialog by remember { mutableStateOf(false) }
    var showDiscardNewSessionDialog by remember { mutableStateOf(false) }

    // 新規セッションのキャンセル要求（本文か添付があれば破棄確認ダイアログを挟む）
    val requestCancelNewSession: () -> Unit = {
        val hasPendingInput = state.drafts[NEW_SESSION_THREAD_ID].orEmpty().isNotBlank() ||
            state.pendingAttachmentsFor(NEW_SESSION_THREAD_ID).isNotEmpty()
        if (hasPendingInput) showDiscardNewSessionDialog = true else onCancelNewSession()
    }

    // 「戻る」＝新規セッション画面なら入力をキャンセルして一覧へ、スレッド詳細なら一覧へ。
    // 入力済み（本文か添付あり）の時だけ破棄確認を挟む。アプリ終了まで行かせない。
    val handleBack: () -> Unit = {
        when {
            state.selectedThreadId == NEW_SESSION_THREAD_ID || state.pendingNewSessionSlot != null -> {
                requestCancelNewSession()
            }
            state.selectedThreadId != null -> onSelectThread(null)
        }
    }
    BackHandler(enabled = state.selectedThreadId != null || state.pendingNewSessionSlot != null, onBack = handleBack)

    if (showDiscardNewSessionDialog) {
        AlertDialog(
            onDismissRequest = { showDiscardNewSessionDialog = false },
            title = { Text(stringResource(R.string.new_session_discard_title)) },
            text = { Text(stringResource(R.string.new_session_discard_message)) },
            confirmButton = {
                TextButton(onClick = {
                    showDiscardNewSessionDialog = false
                    onCancelNewSession()
                }) {
                    Text(stringResource(R.string.discard))
                }
            },
            dismissButton = {
                TextButton(onClick = { showDiscardNewSessionDialog = false }) {
                    Text(stringResource(R.string.cancel))
                }
            }
        )
    }


    if (showDisconnectDialog) {
        AlertDialog(
            onDismissRequest = { showDisconnectDialog = false },
            title = { Text(stringResource(R.string.disconnect_confirm_title)) },
            text = { Text(stringResource(R.string.disconnect_confirm_message)) },
            confirmButton = {
                TextButton(onClick = {
                    showDisconnectDialog = false
                    onDisconnect()
                }) {
                    Text(stringResource(R.string.disconnect))
                }
            },
            dismissButton = {
                TextButton(onClick = { showDisconnectDialog = false }) {
                    Text(stringResource(R.string.cancel))
                }
            }
        )
    }

    BoxWithConstraints(modifier = Modifier.fillMaxSize()) {
        val isTwoPane = maxWidth >= 600.dp
        val splitGridEnabled = state.settings.splitGridEnabled
        // 縦画面・横画面それぞれの設定をそのまま使う（1x1〜4x4、サイズによる自動制限なし）
        val effectiveGrid = remember(
            state.settings.splitPortraitColumns,
            state.settings.splitPortraitRows,
            state.settings.splitLandscapeColumns,
            state.settings.splitLandscapeRows,
            maxWidth,
            maxHeight
        ) {
            splitGridForOrientation(
                portraitColumns = state.settings.splitPortraitColumns,
                portraitRows = state.settings.splitPortraitRows,
                landscapeColumns = state.settings.splitLandscapeColumns,
                landscapeRows = state.settings.splitLandscapeRows,
                isLandscape = maxWidth > maxHeight
            )
        }
        LaunchedEffect(effectiveGrid.count) {
            onVisibleSplitPaneCountChange(effectiveGrid.count)
        }
        val handleGridThreadPick: (String) -> Unit = { threadId ->
            // 一覧で触ったスレッドは「表示中ならそのペインへ」「未表示ならアクティブペインを切替」
            val existing = state.splitPanes.indexOf(threadId)
            if (existing in 0 until effectiveGrid.count) {
                onFocusPane(existing)
            } else {
                val slot = paneSlotForListPick(
                    slots = state.splitPanes,
                    activeSlot = state.activeSplitSlot,
                    visibleCount = effectiveGrid.count,
                    threadId = threadId,
                    reservedSlots = state.creatingSplitSlots + listOfNotNull(state.pendingNewSessionSlot)
                )
                onAssignPane(slot, threadId)
            }
        }

        Scaffold(
            snackbarHost = { SnackbarHost(snackbarHostState) },
            floatingActionButton = {
                if (state.selectedThreadId == null && state.pendingNewSessionSlot == null) {
                    FloatingActionButton(onClick = onOpenNewSession) {
                        Icon(
                            imageVector = Icons.Default.Add,
                            contentDescription = stringResource(R.string.new_session)
                        )
                    }
                }
            },
            topBar = {
                if (!isTwoPane) {
                    TopAppBar(
                        title = {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Image(
                                    painter = painterResource(R.drawable.ic_widget_ai),
                                    contentDescription = null,
                                    modifier = Modifier.size(26.dp)
                                )
                                Spacer(modifier = Modifier.width(10.dp))
                                Text(
                                    text = stringResource(R.string.inbox_title),
                                    fontWeight = FontWeight.Bold
                                )
                            }
                        },
                        navigationIcon = {
                            if (state.selectedThreadId != null || state.pendingNewSessionSlot != null) {
                                IconButton(
                                    onClick = handleBack,
                                    modifier = Modifier.focusProperties { canFocus = false }
                                ) {
                                    Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = null)
                                }
                            }
                        },
                        actions = {
                            IconButton(
                                onClick = onRefresh,
                                modifier = Modifier.focusProperties { canFocus = false }
                            ) {
                                Icon(Icons.Default.Refresh, contentDescription = stringResource(R.string.refresh))
                            }
                            IconButton(
                                onClick = onOpenSettings,
                                modifier = Modifier.focusProperties { canFocus = false }
                            ) {
                                Icon(Icons.Default.Settings, contentDescription = stringResource(R.string.settings_title))
                            }
                        }
                    )
                }
            }
        ) { padding ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .consumeWindowInsets(padding)
                    .imePadding()
            ) {
                if (state.isLoadingList || state.isUpdating || state.isBulkUpdating || state.isExportingThread) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
                state.availableUpdate?.let { upd ->
                    Surface(
                        color = MaterialTheme.colorScheme.primaryContainer,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            val bannerLabel = when {
                                upd.versionName == "ready" -> "Update downloaded — restart to apply"
                                upd.versionName.startsWith("build ") -> "Update (${upd.versionName}) available"
                                else -> "Update v${upd.versionName} available"
                            }
                            val actionLabel = when {
                                state.isUpdating -> "Downloading..."
                                upd.versionName == "ready" -> "Restart"
                                else -> "Install"
                            }
                            Text(
                                text = bannerLabel,
                                style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                                modifier = Modifier.weight(1f)
                            )
                            TextButton(onClick = onInstallUpdate, enabled = !state.isUpdating) {
                                Text(actionLabel)
                            }
                        }
                    }
                }

                val isNewSession = state.selectedThreadId == NEW_SESSION_THREAD_ID

                if (isTwoPane) {
                    Row(modifier = Modifier.fillMaxSize()) {
                        AnimatedVisibility(visible = showSidebar) {
                            Row(modifier = Modifier.fillMaxHeight()) {
                                ThreadListPane(
                                    state = state,
                                    onRefresh = onRefresh,
                                    onSearchChange = onSearchChange,
                                    onRemoveSearchHistory = onRemoveSearchHistory,
                                    onClearSearchHistory = onClearSearchHistory,
                                    onFilterChange = onFilterChange,
                                    onSelectLabel = onSelectLabel,
                                    onSelectWorkspace = onSelectWorkspace,
                                    onSelectAgent = onSelectAgent,
                                    onSortOrderChange = onSortOrderChange,
                                    onClearAllFilters = onClearAllFilters,
                                    onSelectThread = { id ->
                                        if (splitGridEnabled) handleGridThreadPick(id) else onSelectThread(id)
                                    },
                                    onToggleStar = onToggleStar,
                                    onToggleArchive = handleToggleArchive,
                                    onBulkMarkRead = onBulkMarkRead,
                                    onBulkArchive = onBulkArchive,
                                    onListScroll = onListScroll,
                                    inboxListFontScale = state.settings.inboxListFontScale,
                                    onInboxListFontScaleChange = onInboxListFontScaleChange,
                                    onToggleSidebar = { showSidebar = !showSidebar },
                                    onOpenSettings = onOpenSettings,
                                    modifier = Modifier.width(360.dp).fillMaxHeight()
                                )
                                VerticalDivider()
                            }
                        }
                        Box(modifier = Modifier.weight(1f).fillMaxHeight()) {
                            if (splitGridEnabled) {
                                SplitGridArea(
                                    state = state,
                                    grid = effectiveGrid,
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
                                    onToggleArchive = handleToggleArchive,
                                    onTogglePin = onTogglePin,
                                    onRenameThread = onRenameThread,
                                    onUpdateThreadNote = onUpdateThreadNote,
                                    onUpdateThreadSnooze = onUpdateThreadSnooze,
                                    onUpdateExecPolicy = onUpdateExecPolicy,
                                    onUpdateThreadLabels = onUpdateThreadLabels,
                                    onExportThread = onExportThread,
                                    onUpdateShortcuts = onUpdateShortcuts,
                                    onOpenNewSession = onOpenNewSession,
                                    onNewSessionInPane = onOpenNewSessionInPane,
                                    onLoadModels = onLoadModels,
                                    onCreateSession = onCreateSession,
                                    onCancelNewSession = requestCancelNewSession,
                                    onUploadNewSessionAttachment = onUploadAttachment,
                                    onRemoveNewSessionAttachment = onRemoveAttachment,
                                    onBrowseWorkspaces = onBrowseWorkspaces,
                                    onUpsertWorkspace = onUpsertWorkspace,
                                    onToggleWorkspacePin = onToggleWorkspacePin,
                                    onRemoveWorkspace = onRemoveWorkspace,
                                    onConversationFontScaleChange = onConversationFontScaleChange,
                                    modifier = Modifier.fillMaxSize()
                                )
                            } else if (isNewSession) {
                                NewSessionPane(
                                    state = state,
                                    replyText = state.drafts[NEW_SESSION_THREAD_ID].orEmpty(),
                                    onReplyTextChange = { text -> onDraftChange(NEW_SESSION_THREAD_ID, text) },
                                    onLoadModels = onLoadModels,
                                    onCreateSession = onCreateSession,
                                    onUpdateShortcuts = onUpdateShortcuts,
                                    onSelectPreviousSession = onSelectPreviousSession,
                                    onSelectNextSession = onSelectNextSession,
                                    onUploadAttachment = onUploadAttachment,
                                    onRemoveAttachment = onRemoveAttachment,
                                    onBrowseWorkspaces = onBrowseWorkspaces,
                                    onUpsertWorkspace = onUpsertWorkspace,
                                    onToggleWorkspacePin = onToggleWorkspacePin,
                                    onRemoveWorkspace = onRemoveWorkspace,
                                    modifier = Modifier.fillMaxSize()
                                )
                            } else {
                                ThreadDetailPane(
                                    detail = state.selectedDetail,
                                    initialSearchQuery = state.searchQuery,
                                    replyText = state.selectedDetail?.id?.let { state.drafts[it] }.orEmpty(),
                                    onReplyTextChange = { text -> state.selectedDetail?.id?.let { id -> onDraftChange(id, text) } },
                                    isLoading = state.isLoadingDetail,
                                    isSendingReply = state.isSendingReply,
                                    isCancelling = state.isCancelling,
                                    isRewinding = state.isRewinding,
                                    runStatus = state.runStatus,
                                    isExportingThread = state.isExportingThread,
                                    onToggleStar = onToggleStar,
                                    onToggleUnread = onToggleUnread,
                                    onToggleArchive = handleToggleArchive,
                                    onTogglePin = onTogglePin,
                                    onCloseThread = { onSelectThread(null) },
                                    onRenameThread = onRenameThread,
                                    onUpdateThreadNote = onUpdateThreadNote,
                                    onUpdateThreadSnooze = onUpdateThreadSnooze,
                                    onExecPolicyChange = { policy ->
                                        state.selectedDetail?.id?.let { onUpdateExecPolicy(it, policy) }
                                    },
                                    availableLabels = state.availableLabels,
                                    onUpdateThreadLabels = onUpdateThreadLabels,
                                    onExportThread = onExportThread,
                                    onSendReply = onSendReply,
                                    onCancelRun = onCancelRun,
                                    queueItems = state.queue?.items.orEmpty(),
                                    cancellingQueueItemId = state.cancellingQueueItemId,
                                    onCancelQueueItem = onCancelQueueItem,
                                    contextUsage = state.contextUsage,
                                    onRewindMessage = onRewindMessage,
                                    onReload = onReloadThread,
                                    hasOlderMessages = state.hasOlderMessages,
                                    isLoadingOlderMessages = state.isLoadingOlderMessages,
                                    totalMessageCount = state.totalMessageCount,
                                    onLoadOlderMessages = onLoadOlderMessages,
                                    onNewSession = onOpenNewSession,
                                    shortcuts = state.settings.shortcuts,
                                    shortcutsPerRow = state.settings.shortcutsPerRow,
                                    shortcutMaxRows = state.settings.shortcutMaxRows,
                                    composerRowHeightDp = state.settings.composerRowHeightDp,
                                    conversationFontScale = state.settings.conversationFontScale,
                                    onConversationFontScaleChange = onConversationFontScaleChange,
                                    pendingAttachments = state.pendingAttachmentsFor(state.selectedDetail?.id),
                                    isUploadingAttachment = state.isUploadingAttachment,
                                    onUpdateShortcuts = onUpdateShortcuts,
                                    onSelectPreviousSession = onSelectPreviousSession,
                                    onSelectNextSession = onSelectNextSession,
                                    onUploadAttachment = onUploadAttachment,
                                    onRemoveAttachment = onRemoveAttachment,
                                    auth = state.auth,
                                    modifier = Modifier.fillMaxSize()
                                )
                            }
                            // 横画面でサイドバーを閉じている時だけ左上に小さい開くボタンを浮かせる
                            if (!showSidebar) {
                                FilledTonalIconButton(
                                    onClick = { showSidebar = true },
                                    modifier = Modifier
                                        .align(Alignment.TopStart)
                                        .padding(6.dp)
                                        .size(36.dp)
                                        .focusProperties { canFocus = false }
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.Menu,
                                        contentDescription = stringResource(R.string.toggle_sidebar),
                                        modifier = Modifier.size(20.dp)
                                    )
                                }
                            }
                        }
                    }
                } else {
                    when {
                        state.selectedThreadId == null && state.pendingNewSessionSlot == null -> {
                        ThreadListPane(
                            state = state,
                            onRefresh = onRefresh,
                            onSearchChange = onSearchChange,
                            onRemoveSearchHistory = onRemoveSearchHistory,
                            onClearSearchHistory = onClearSearchHistory,
                            onFilterChange = onFilterChange,
                            onSelectLabel = onSelectLabel,
                            onSelectWorkspace = onSelectWorkspace,
                            onSelectAgent = onSelectAgent,
                            onSortOrderChange = onSortOrderChange,
                            onClearAllFilters = onClearAllFilters,
                            onSelectThread = { id ->
                                if (splitGridEnabled) handleGridThreadPick(id) else onSelectThread(id)
                            },
                            onToggleStar = onToggleStar,
                            onToggleArchive = handleToggleArchive,
                            onBulkMarkRead = onBulkMarkRead,
                            onBulkArchive = onBulkArchive,
                            onListScroll = onListScroll,
                            inboxListFontScale = state.settings.inboxListFontScale,
                            onInboxListFontScaleChange = onInboxListFontScaleChange,
                            modifier = Modifier.fillMaxSize()
                        )
                        }
                        splitGridEnabled -> {
                            SplitGridArea(
                                state = state,
                                grid = effectiveGrid,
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
                                onToggleArchive = handleToggleArchive,
                                onTogglePin = onTogglePin,
                                onRenameThread = onRenameThread,
                                onUpdateThreadNote = onUpdateThreadNote,
                                onUpdateThreadSnooze = onUpdateThreadSnooze,
                                onUpdateExecPolicy = onUpdateExecPolicy,
                                onUpdateThreadLabels = onUpdateThreadLabels,
                                onExportThread = onExportThread,
                                onUpdateShortcuts = onUpdateShortcuts,
                                onOpenNewSession = onOpenNewSession,
                                onNewSessionInPane = onOpenNewSessionInPane,
                                onLoadModels = onLoadModels,
                                onCreateSession = onCreateSession,
                                onCancelNewSession = requestCancelNewSession,
                                onUploadNewSessionAttachment = onUploadAttachment,
                                onRemoveNewSessionAttachment = onRemoveAttachment,
                                onBrowseWorkspaces = onBrowseWorkspaces,
                                onUpsertWorkspace = onUpsertWorkspace,
                                onToggleWorkspacePin = onToggleWorkspacePin,
                                onRemoveWorkspace = onRemoveWorkspace,
                                onConversationFontScaleChange = onConversationFontScaleChange,
                                modifier = Modifier.fillMaxSize()
                            )
                        }
                        isNewSession -> {
                            NewSessionPane(
                                state = state,
                                replyText = state.drafts[NEW_SESSION_THREAD_ID].orEmpty(),
                                onReplyTextChange = { text -> onDraftChange(NEW_SESSION_THREAD_ID, text) },
                                onLoadModels = onLoadModels,
                                onCreateSession = onCreateSession,
                                onUpdateShortcuts = onUpdateShortcuts,
                                onSelectPreviousSession = onSelectPreviousSession,
                                onSelectNextSession = onSelectNextSession,
                                onUploadAttachment = onUploadAttachment,
                                onRemoveAttachment = onRemoveAttachment,
                                onBrowseWorkspaces = onBrowseWorkspaces,
                                onUpsertWorkspace = onUpsertWorkspace,
                                onToggleWorkspacePin = onToggleWorkspacePin,
                                onRemoveWorkspace = onRemoveWorkspace,
                                modifier = Modifier.fillMaxSize()
                            )
                        }
                        else -> {
                        ThreadDetailPane(
                            detail = state.selectedDetail,
                            initialSearchQuery = state.searchQuery,
                            replyText = state.selectedDetail?.id?.let { state.drafts[it] }.orEmpty(),
                            onReplyTextChange = { text -> state.selectedDetail?.id?.let { id -> onDraftChange(id, text) } },
                            isLoading = state.isLoadingDetail,
                            isSendingReply = state.isSendingReply,
                            isCancelling = state.isCancelling,
                            isRewinding = state.isRewinding,
                            runStatus = state.runStatus,
                            isExportingThread = state.isExportingThread,
                            onToggleStar = onToggleStar,
                            onToggleUnread = onToggleUnread,
                            onToggleArchive = handleToggleArchive,
                            onTogglePin = onTogglePin,
                            onCloseThread = { onSelectThread(null) },
                            onRenameThread = onRenameThread,
                            onUpdateThreadNote = onUpdateThreadNote,
                            onUpdateThreadSnooze = onUpdateThreadSnooze,
                            onExecPolicyChange = { policy ->
                                state.selectedDetail?.id?.let { onUpdateExecPolicy(it, policy) }
                            },
                            availableLabels = state.availableLabels,
                            onUpdateThreadLabels = onUpdateThreadLabels,
                            onExportThread = onExportThread,
                            onSendReply = onSendReply,
                            onCancelRun = onCancelRun,
                            queueItems = state.queue?.items.orEmpty(),
                            cancellingQueueItemId = state.cancellingQueueItemId,
                            onCancelQueueItem = onCancelQueueItem,
                            contextUsage = state.contextUsage,
                            onRewindMessage = onRewindMessage,
                            onReload = onReloadThread,
                            hasOlderMessages = state.hasOlderMessages,
                            isLoadingOlderMessages = state.isLoadingOlderMessages,
                            totalMessageCount = state.totalMessageCount,
                            onLoadOlderMessages = onLoadOlderMessages,
                            onNewSession = onOpenNewSession,
                            shortcuts = state.settings.shortcuts,
                            shortcutsPerRow = state.settings.shortcutsPerRow,
                            shortcutMaxRows = state.settings.shortcutMaxRows,
                            composerRowHeightDp = state.settings.composerRowHeightDp,
                            conversationFontScale = state.settings.conversationFontScale,
                            onConversationFontScaleChange = onConversationFontScaleChange,
                            pendingAttachments = state.pendingAttachmentsFor(state.selectedDetail?.id),
                            isUploadingAttachment = state.isUploadingAttachment,
                            onUpdateShortcuts = onUpdateShortcuts,
                            onSelectPreviousSession = onSelectPreviousSession,
                            onSelectNextSession = onSelectNextSession,
                            onUploadAttachment = onUploadAttachment,
                            onRemoveAttachment = onRemoveAttachment,
                            auth = state.auth,
                            modifier = Modifier.fillMaxSize()
                        )
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ThreadListPane(
    state: InboxUiState,
    onRefresh: () -> Unit,
    onSearchChange: (String) -> Unit,
    onRemoveSearchHistory: (String) -> Unit = {},
    onClearSearchHistory: () -> Unit = {},
    onFilterChange: (InboxFilter) -> Unit,
    onSelectLabel: (String?) -> Unit = {},
    onSelectWorkspace: (String?) -> Unit = {},
    onSelectAgent: (String?) -> Unit = {},
    onSortOrderChange: (ThreadSortOrder) -> Unit = {},
    onClearAllFilters: () -> Unit = {},
    onSelectThread: (String) -> Unit,
    onToggleStar: (ThreadSummary) -> Unit,
    onToggleArchive: (ThreadSummary) -> Unit,
    onBulkMarkRead: (List<String>) -> Unit,
    onBulkArchive: (List<String>) -> Unit,
    onListScroll: (Int, Int) -> Unit = { _, _ -> },
    inboxListFontScale: Float = 1f,
    onInboxListFontScaleChange: (Float) -> Unit = {},
    onToggleSidebar: (() -> Unit)? = null,
    onOpenSettings: (() -> Unit)? = null,
    modifier: Modifier = Modifier
) {
    val visibleThreads = remember(state.threads, state.searchResults, state.searchQuery, state.filter, state.selectedLabel, state.selectedWorkspace, state.selectedAgent, state.sortOrder) {
        state.filteredThreads()
    }
    val listState = rememberLazyListState()
    // 前回のスクロール位置へ一度だけ戻す（プロセス終了で LazyListState が消える対策）
    var scrollRestoreApplied by remember { mutableStateOf(false) }
    LaunchedEffect(state.listScrollRestored, visibleThreads.isNotEmpty()) {
        if (scrollRestoreApplied || !state.listScrollRestored) return@LaunchedEffect
        if (visibleThreads.isEmpty()) return@LaunchedEffect
        scrollRestoreApplied = true
        if (state.listScrollIndex > 0 || state.listScrollOffset > 0) {
            val target = state.listScrollIndex.coerceIn(0, visibleThreads.size - 1)
            listState.scrollToItem(target, state.listScrollOffset)
        }
    }
    // スクロールが止まってから位置を保存（毎フレーム書かない）
    LaunchedEffect(listState) {
        snapshotFlow { listState.firstVisibleItemIndex to listState.firstVisibleItemScrollOffset }
            .drop(1)
            .debounce(700)
            .collect { (index, offset) -> onListScroll(index, offset) }
    }
    val agentStats = remember(state.threads, state.filter) {
        computeAgentStats(state.threads, includeArchived = state.filter == InboxFilter.ARCHIVED)
    }
    val workspaceStats = remember(state.threads, state.filter) {
        computeWorkspaceStats(state.threads, includeArchived = state.filter == InboxFilter.ARCHIVED)
    }
    val activeFilterCount = remember(state.filter, state.searchQuery, state.selectedLabel, state.selectedWorkspace, state.selectedAgent) {
        countActiveFilters(
            filter = state.filter,
            searchQuery = state.searchQuery,
            selectedLabel = state.selectedLabel,
            selectedWorkspace = state.selectedWorkspace,
            selectedAgent = state.selectedAgent
        )
    }

    // トレイ（スレッド一覧）の文字倍率。ピンチ中は即時反映し、確定時に保存する。
    var listZoom by remember { mutableFloatStateOf(inboxListFontScale) }
    LaunchedEffect(inboxListFontScale) {
        listZoom = inboxListFontScale
    }
    val trayDensity = LocalDensity.current

    var showFilterSheet by rememberSaveable { mutableStateOf(false) }
    var isSearchFocused by remember { mutableStateOf(false) }
    val sheetFilterCount = remember(
        state.filter,
        state.selectedLabel,
        state.selectedWorkspace,
        state.selectedAgent,
        state.sortOrder
    ) {
        countSheetActiveFilters(
            filter = state.filter,
            selectedLabel = state.selectedLabel,
            selectedWorkspace = state.selectedWorkspace,
            selectedAgent = state.selectedAgent,
            sortOrder = state.sortOrder
        )
    }

    val unreadIds = remember(visibleThreads) { visibleThreads.filter { it.unread }.map { it.id } }
    val archivableIds = remember(visibleThreads) { visibleThreads.filter { !it.archived }.map { it.id } }
    var showBulkArchiveDialog by remember { mutableStateOf(false) }

    if (showBulkArchiveDialog && archivableIds.isNotEmpty()) {
        AlertDialog(
            onDismissRequest = { showBulkArchiveDialog = false },
            title = { Text(stringResource(R.string.bulk_archive_confirm_title, archivableIds.size)) },
            text = { Text(stringResource(R.string.bulk_archive_confirm_message, archivableIds.size)) },
            confirmButton = {
                TextButton(onClick = {
                    showBulkArchiveDialog = false
                    onBulkArchive(archivableIds)
                }) {
                    Text(stringResource(R.string.archive))
                }
            },
            dismissButton = {
                TextButton(onClick = { showBulkArchiveDialog = false }) {
                    Text(stringResource(R.string.cancel))
                }
            }
        )
    }

    if (showFilterSheet) {
        ThreadListFilterSheet(
            filter = state.filter,
            stats = state.threadStats,
            sortOrder = state.sortOrder,
            agents = agentStats,
            selectedAgent = state.selectedAgent,
            labels = state.availableLabels,
            selectedLabel = state.selectedLabel,
            workspaces = workspaceStats,
            selectedWorkspace = state.selectedWorkspace,
            unreadCount = unreadIds.size,
            archivableCount = archivableIds.size,
            isBulkUpdating = state.isBulkUpdating,
            activeFilterCount = activeFilterCount,
            onFilterChange = onFilterChange,
            onSortOrderChange = onSortOrderChange,
            onSelectAgent = onSelectAgent,
            onSelectLabel = onSelectLabel,
            onSelectWorkspace = onSelectWorkspace,
            onBulkMarkRead = { onBulkMarkRead(unreadIds) },
            onRequestBulkArchive = { showBulkArchiveDialog = true },
            onClearAllFilters = onClearAllFilters,
            onDismiss = { showFilterSheet = false }
        )
    }

    Column(modifier = modifier) {
        ThreadListSearchAndFilterBar(
            searchQuery = state.searchQuery,
            isSearching = state.isSearching,
            searchHistory = state.searchHistory,
            isSearchFocused = isSearchFocused,
            sheetFilterCount = sheetFilterCount,
            onSearchChange = onSearchChange,
            onSearchFocusChange = { isSearchFocused = it },
            onRemoveSearchHistory = onRemoveSearchHistory,
            onClearSearchHistory = onClearSearchHistory,
            onOpenFilters = { showFilterSheet = true },
            leadingContent = onToggleSidebar?.let { toggle ->
                {
                    IconButton(
                        onClick = toggle,
                        modifier = Modifier
                            .size(36.dp)
                            .focusProperties { canFocus = false }
                    ) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.MenuOpen,
                            contentDescription = stringResource(R.string.toggle_sidebar),
                            modifier = Modifier.size(20.dp)
                        )
                    }
                }
            },
            trailingContent = onOpenSettings?.let { openSettings ->
                {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        IconButton(
                            onClick = onRefresh,
                            modifier = Modifier
                                .size(36.dp)
                                .focusProperties { canFocus = false }
                        ) {
                            Icon(
                                imageVector = Icons.Default.Refresh,
                                contentDescription = stringResource(R.string.refresh),
                                modifier = Modifier.size(20.dp)
                            )
                        }
                        IconButton(
                            onClick = openSettings,
                            modifier = Modifier
                                .size(36.dp)
                                .focusProperties { canFocus = false }
                        ) {
                            Icon(
                                imageVector = Icons.Default.Settings,
                                contentDescription = stringResource(R.string.settings_title),
                                modifier = Modifier.size(20.dp)
                            )
                        }
                    }
                }
            }
        )

        HorizontalDivider()

        ActiveFiltersBanner(
            activeFilterCount = activeFilterCount,
            matchedCount = visibleThreads.size,
            onClearAllFilters = onClearAllFilters
        )

        CompositionLocalProvider(
            LocalDensity provides Density(
                density = trayDensity.density,
                fontScale = trayDensity.fontScale * listZoom
            )
        ) {
        PullToRefreshBox(
            isRefreshing = state.isLoadingList,
            onRefresh = onRefresh,
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .ctrlWheelZoom(
                    currentScale = { listZoom },
                    onScaleChange = { listZoom = it },
                    onScaleCommit = onInboxListFontScaleChange
                )
                .pointerInput(Unit) {
                    // 2本指ピンチのときだけズームを消費し、1本指スクロールは LazyColumn に通す。
                    awaitEachGesture {
                        awaitFirstDown(requireUnconsumed = false)
                        var gestureScale = listZoom
                        var zoomed = false
                        do {
                            val event = awaitPointerEvent()
                            if (event.changes.count { it.pressed } >= 2) {
                                val zoomChange = event.calculateZoom()
                                if (zoomChange != 1f) {
                                    gestureScale = applyConversationZoomStep(gestureScale, zoomChange)
                                    listZoom = gestureScale
                                    zoomed = true
                                }
                                event.changes.forEach { it.consume() }
                            }
                        } while (event.changes.any { it.pressed })
                        if (zoomed) {
                            onInboxListFontScaleChange(gestureScale)
                        }
                    }
                }
        ) {
            if (visibleThreads.isEmpty() && !state.isLoadingList) {
                Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .verticalScroll(rememberScrollState()),
                    contentAlignment = Alignment.Center
                ) {
                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier.padding(16.dp)
                    ) {
                        Text(
                            text = stringResource(
                                if (activeFilterCount > 0) R.string.empty_filtered_inbox else R.string.empty_inbox
                            ),
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        if (activeFilterCount > 0) {
                            OutlinedButton(onClick = onClearAllFilters) {
                                Text(stringResource(R.string.clear_all_filters))
                            }
                        }
                    }
                }
            } else {
                LazyColumn(state = listState, modifier = Modifier.fillMaxSize()) {
                items(visibleThreads, key = { "${it.id}_${it.archived}" }) { thread ->
                    val targetSwipeValue = if (thread.archived) {
                        SwipeToDismissBoxValue.EndToStart
                    } else {
                        SwipeToDismissBoxValue.StartToEnd
                    }
                    val dismissState = rememberSwipeToDismissBoxState(
                        confirmValueChange = { value ->
                            if (value == targetSwipeValue) {
                                onToggleArchive(thread)
                                true
                            } else {
                                false
                            }
                        }
                    )
                    LaunchedEffect(thread.archived) {
                        if (dismissState.currentValue != SwipeToDismissBoxValue.Settled) {
                            dismissState.snapTo(SwipeToDismissBoxValue.Settled)
                        }
                    }
                    SwipeToDismissBox(
                        state = dismissState,
                        enableDismissFromStartToEnd = !thread.archived,
                        enableDismissFromEndToStart = thread.archived,
                        backgroundContent = {
                            val bgColor = if (thread.archived) {
                                MaterialTheme.colorScheme.tertiaryContainer
                            } else {
                                MaterialTheme.colorScheme.secondaryContainer
                            }
                            val iconTint = if (thread.archived) {
                                MaterialTheme.colorScheme.onTertiaryContainer
                            } else {
                                MaterialTheme.colorScheme.onSecondaryContainer
                            }
                            Box(
                                modifier = Modifier
                                    .fillMaxSize()
                                    .background(bgColor)
                                    .padding(horizontal = 20.dp),
                                contentAlignment = if (thread.archived) Alignment.CenterEnd else Alignment.CenterStart
                            ) {
                                Icon(
                                    imageVector = if (thread.archived) Icons.Default.Unarchive else Icons.Default.Archive,
                                    contentDescription = stringResource(if (thread.archived) R.string.unarchive else R.string.archive),
                                    tint = iconTint
                                )
                            }
                        }
                    ) {
                        Surface(color = MaterialTheme.colorScheme.surface) {
                            ThreadListRow(
                                thread = thread,
                                isSelected = thread.id == state.selectedThreadId,
                                showAvatar = state.settings.showThreadAvatars,
                                snippetMaxLines = state.settings.snippetMaxLines,
                                onClick = { onSelectThread(thread.id) },
                                onToggleStar = { onToggleStar(thread) },
                                onToggleArchive = { onToggleArchive(thread) }
                            )
                        }
                    }
                    HorizontalDivider()
                }
            }
        }
        }
        }
    }
}

@Composable
private fun ThreadListRow(
    thread: ThreadSummary,
    isSelected: Boolean,
    showAvatar: Boolean,
    snippetMaxLines: Int,
    onClick: () -> Unit,
    onToggleStar: () -> Unit,
    onToggleArchive: () -> Unit
) {
    val bgColor = if (isSelected) {
        MaterialTheme.colorScheme.secondaryContainer.copy(alpha = 0.45f)
    } else {
        Color.Transparent
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(bgColor)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.Top
    ) {
        if (showAvatar) {
            ThreadAvatar(
                agent = thread.agent,
                status = thread.status,
                size = 40.dp,
                modifier = Modifier.padding(top = 2.dp)
            )
            Spacer(modifier = Modifier.width(12.dp))
        }
        Column(modifier = Modifier.weight(1f)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            AgentBadge(agent = thread.agent)
            ExecPolicyBadge(policy = thread.execPolicy)
            if (thread.pinned) {
                Icon(
                    imageVector = Icons.Default.PushPin,
                    contentDescription = stringResource(R.string.pin_thread),
                    tint = MaterialTheme.colorScheme.primary,
                    modifier = Modifier.size(14.dp)
                )
            }
            if (thread.archived) {
                Surface(
                    color = MaterialTheme.colorScheme.surfaceVariant,
                    shape = RoundedCornerShape(4.dp)
                ) {
                    Text(
                        text = stringResource(R.string.filter_archived),
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 5.dp, vertical = 1.dp)
                    )
                }
            }
            if (!showAvatar) {
                StatusDot(status = thread.status)
            }
            Spacer(modifier = Modifier.weight(1f))
                Text(
                    text = formatShortTime(thread.updatedAt),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            Spacer(modifier = Modifier.height(4.dp))
            Text(
                text = thread.title.ifBlank { thread.id },
                style = MaterialTheme.typography.titleSmall,
                fontWeight = if (thread.unread) FontWeight.Bold else FontWeight.Normal,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            if (thread.snippet.isNotBlank()) {
                Spacer(modifier = Modifier.height(2.dp))
                Text(
                    text = thread.snippet,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = snippetMaxLines,
                    overflow = TextOverflow.Ellipsis
                )
            }
            ThreadRowMetaBadges(thread = thread)
        }

        Row(verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onToggleStar, modifier = Modifier.size(36.dp)) {
                Icon(
                    imageVector = if (thread.starred) Icons.Default.Star else Icons.Default.StarBorder,
                    contentDescription = stringResource(if (thread.starred) R.string.unstar else R.string.star),
                    tint = if (thread.starred) Color(0xFFFFB300) else MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            IconButton(onClick = onToggleArchive, modifier = Modifier.size(36.dp)) {
                Icon(
                    imageVector = if (thread.archived) Icons.Default.Unarchive else Icons.Default.Archive,
                    contentDescription = stringResource(if (thread.archived) R.string.unarchive else R.string.archive),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
    }
}

internal fun parseInChatSearchTerms(query: String): List<String> {
    val trimmed = query.trim()
    if (trimmed.isEmpty()) return emptyList()
    return Normalizer.normalize(trimmed, Normalizer.Form.NFKC)
        .lowercase()
        .split(Regex("\\s+"))
        .filter { it.isNotEmpty() }
        .distinct()
}

internal fun findMatchingMessageIndices(
    messages: List<ThreadMessage>,
    query: String
): List<Int> {
    val terms = parseInChatSearchTerms(query)
    if (terms.isEmpty()) return emptyList()

    val normalizedContents = messages.map { msg ->
        Normalizer.normalize(msg.content, Normalizer.Form.NFKC).lowercase()
    }
    val andMatches = normalizedContents.mapIndexedNotNull { idx, content ->
        if (terms.all { content.contains(it) }) idx else null
    }
    if (andMatches.isNotEmpty() || terms.size == 1) {
        return andMatches
    }
    return normalizedContents.mapIndexedNotNull { idx, content ->
        if (terms.any { content.contains(it) }) idx else null
    }
}

@Composable
private fun AgentRunCard(
    run: ThreadRunStatus?,
    fallbackRunning: Boolean,
    isCancelling: Boolean,
    onCancelRun: () -> Unit
) {
    // ポーリング間隔に依存せず経過時間の時計を毎秒進める
    var nowMillis by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) {
        while (true) {
            kotlinx.coroutines.delay(1000)
            nowMillis = System.currentTimeMillis()
        }
    }
    var showLog by remember { mutableStateOf(false) }

    val running = run?.running ?: fallbackRunning
    // B121: 停止・中断（cancel の -15/-9 等）を赤い「失敗」で描画しない。
    // 判定は通知（B112）と同じ `isInterruptedExit()` を使い、単一の基準に揃える。
    val failed = run?.failed() == true
    val interrupted = run != null && !running && isInterruptedExit(run.exitCode)
    val elapsed = if (run != null) liveElapsedSeconds(run, nowMillis) else 0L
    val elapsedLabel = formatElapsed(elapsed)
    val latest = run?.latestLine()

    val containerColor = when {
        running -> MaterialTheme.colorScheme.secondaryContainer
        failed -> MaterialTheme.colorScheme.errorContainer
        else -> MaterialTheme.colorScheme.surfaceVariant
    }
    val contentColor = when {
        running -> MaterialTheme.colorScheme.onSecondaryContainer
        failed -> MaterialTheme.colorScheme.onErrorContainer
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }

    // stringResource は composable スコープで解決しておく（非composable なラムダ内では呼べない）
    val statusText = when {
        running -> stringResource(R.string.run_running_elapsed, elapsedLabel)
        failed -> stringResource(R.string.run_failed_elapsed, elapsedLabel)
        interrupted -> stringResource(R.string.run_stopped_elapsed, elapsedLabel)
        else -> stringResource(R.string.run_done_elapsed, elapsedLabel)
    }

    Surface(
        color = containerColor,
        contentColor = contentColor,
        shape = RoundedCornerShape(14.dp),
        modifier = Modifier
            .fillMaxWidth()
            .clickable(enabled = run != null) { showLog = true }
    ) {
        Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                if (running) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp,
                        color = contentColor
                    )
                }
                Text(
                    text = statusText,
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    modifier = Modifier.weight(1f)
                )
                if (running) {
                    TextButton(onClick = onCancelRun, enabled = !isCancelling) {
                        Text(
                            text = stringResource(R.string.run_stop),
                            style = MaterialTheme.typography.bodySmall
                        )
                    }
                }
            }
            if (!latest.isNullOrBlank()) {
                Text(
                    text = latest,
                    style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.fillMaxWidth().padding(top = 2.dp)
                )
            }
        }
    }

    if (showLog && run != null) {
        AlertDialog(
            onDismissRequest = { showLog = false },
            title = { Text(stringResource(R.string.run_log_title)) },
            text = {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 420.dp)
                        .verticalScroll(rememberScrollState())
                ) {
                    Text(
                        text = statusText,
                        style = MaterialTheme.typography.labelMedium
                    )
                    run.exitCode?.let { code ->
                        Text(
                            text = stringResource(R.string.run_exit_code, code),
                            style = MaterialTheme.typography.labelSmall,
                            modifier = Modifier.padding(top = 2.dp)
                        )
                    }
                    Spacer(modifier = Modifier.height(8.dp))
                    if (run.tail.isEmpty()) {
                        Text(
                            text = stringResource(R.string.run_log_empty),
                            style = MaterialTheme.typography.bodySmall
                        )
                    } else {
                        SelectionContainer {
                            Text(
                                text = run.tail.joinToString("\n"),
                                style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace)
                            )
                        }
                    }
                    run.logPath?.let { path ->
                        Spacer(modifier = Modifier.height(10.dp))
                        Text(
                            text = path,
                            style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace)
                        )
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { showLog = false }) {
                    Text(stringResource(R.string.close))
                }
            }
        )
    }
}

@Composable
internal fun ThreadDetailPane(
    detail: ThreadDetail?,
    initialSearchQuery: String = "",
    replyText: String,
    onReplyTextChange: (String) -> Unit,
    isLoading: Boolean,
    isSendingReply: Boolean,
    isCancelling: Boolean,
    isRewinding: Boolean,
    runStatus: ThreadRunStatus? = null,
    isExportingThread: Boolean,
    onToggleStar: (ThreadSummary) -> Unit,
    onToggleUnread: (ThreadSummary) -> Unit,
    onToggleArchive: (ThreadSummary) -> Unit,
    onTogglePin: (ThreadSummary) -> Unit,
    onCloseThread: () -> Unit = {},
    onRenameThread: (threadId: String, title: String) -> Unit,
    onUpdateThreadNote: (threadId: String, note: String) -> Unit = { _, _ -> },
    onUpdateThreadSnooze: (threadId: String, snoozeUntil: String) -> Unit = { _, _ -> },
    onExecPolicyChange: (String) -> Unit = {},
    availableLabels: List<LabelStat> = emptyList(),
    onUpdateThreadLabels: (threadId: String, labels: List<String>) -> Unit = { _, _ -> },
    onExportThread: (threadId: String, includeThinking: Boolean, includeTools: Boolean, onExported: (ThreadExportResponse) -> Unit) -> Unit,
    onSendReply: (String, Boolean) -> Unit,
    onCancelRun: () -> Unit,
    onRewindMessage: (messageId: String, inclusive: Boolean) -> Unit,
    onReload: () -> Unit,
    hasOlderMessages: Boolean = false,
    isLoadingOlderMessages: Boolean = false,
    totalMessageCount: Int = 0,
    onLoadOlderMessages: () -> Unit = {},
    onNewSession: () -> Unit,
    shortcuts: List<ReplyShortcut>,
    shortcutsPerRow: Int,
    shortcutMaxRows: Int = DEFAULT_SHORTCUT_MAX_ROWS,
    composerRowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    conversationFontScale: Float = 1f,
    onConversationFontScaleChange: (Float) -> Unit = {},
    pendingAttachments: List<UploadResponse>,
    isUploadingAttachment: Boolean,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onSelectPreviousSession: () -> Unit,
    onSelectNextSession: () -> Unit,
    onUploadAttachment: (Uri) -> Unit,
    onRemoveAttachment: (String) -> Unit,
    queueItems: List<ThreadQueueItem> = emptyList(),
    cancellingQueueItemId: String? = null,
    onCancelQueueItem: (String) -> Unit = {},
    contextUsage: ContextUsageResponse? = null,
    auth: AuthConfig?,
    compact: Boolean = false,
    autoFocusInput: Boolean = true,
    modifier: Modifier = Modifier
) {
    if (isLoading) {
        Box(modifier = modifier, contentAlignment = Alignment.Center) {
            CircularProgressIndicator()
        }
        return
    }
    if (detail == null) {
        Box(modifier = modifier, contentAlignment = Alignment.Center) {
            Text(
                text = stringResource(R.string.select_thread_prompt),
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        return
    }

    val summary = ThreadSummary(
        id = detail.id,
        agent = detail.agent,
        externalId = detail.externalId,
        title = detail.title,
        snippet = detail.snippet,
        status = detail.status,
        workspace = detail.workspace,
        updatedAt = detail.updatedAt,
        unread = detail.unread,
        starred = detail.starred,
        archived = detail.archived,
        labels = detail.labels,
        messageCount = detail.messageCount,
        pinned = detail.pinned,
        customTitle = detail.customTitle,
        note = detail.note,
        execPolicy = detail.execPolicy
    )

    var showRenameDialog by remember(detail.id) { mutableStateOf(false) }
    var renameInput by remember(detail.id, detail.title) { mutableStateOf(detail.customTitle ?: detail.title) }
    if (showRenameDialog) {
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

    var showExportDialog by remember(detail.id) { mutableStateOf(false) }
    var showNoteDialog by remember(detail.id) { mutableStateOf(false) }
    var showLabelsDialog by remember(detail.id) { mutableStateOf(false) }
    var showSnoozeDialog by remember(detail.id) { mutableStateOf(false) }
    if (showSnoozeDialog) {
        ThreadSnoozeDialog(
            currentSnoozeUntil = detail.snoozeUntil,
            onDismiss = { showSnoozeDialog = false },
            onSelectSnoozeUntil = { until ->
                onUpdateThreadSnooze(detail.id, until)
                showSnoozeDialog = false
            },
            onClearSnooze = {
                onUpdateThreadSnooze(detail.id, "")
                showSnoozeDialog = false
            }
        )
    }
    if (showLabelsDialog) {
        ThreadLabelsDialog(
            currentLabels = detail.labels,
            availableLabels = availableLabels,
            onDismiss = { showLabelsDialog = false },
            onSave = { updatedLabels ->
                onUpdateThreadLabels(detail.id, updatedLabels)
                showLabelsDialog = false
            }
        )
    }
    if (showExportDialog) {
        ThreadExportDialog(
            threadId = detail.id,
            onDismiss = { showExportDialog = false },
            onExportThread = onExportThread
        )
    }
    if (showNoteDialog) {
        ThreadNoteDialog(
            initialNote = detail.note,
            onDismiss = { showNoteDialog = false },
            onSave = { note ->
                onUpdateThreadNote(detail.id, note)
                showNoteDialog = false
            },
            onClear = {
                onUpdateThreadNote(detail.id, "")
                showNoteDialog = false
            }
        )
    }

    var messageRoleFilter by remember(detail.id) { mutableStateOf(MessageRoleFilter.ALL) }
    val displayedMessages = remember(detail.messages, messageRoleFilter) {
        filterThreadMessages(detail.messages, messageRoleFilter)
    }
    val toolMessageCount = remember(detail.messages) {
        countToolOrThinkingMessages(detail.messages)
    }
    val conversationMessageCount = remember(detail.messages) {
        detail.messages.count { it.role == "user" || it.role == "assistant" || it.role == "notification" }
    }

    var showInChatSearch by remember(detail.id) { mutableStateOf(initialSearchQuery.isNotBlank()) }
    var inChatQuery by remember(detail.id) { mutableStateOf(initialSearchQuery) }
    val activeHighlightTerms = remember(showInChatSearch, inChatQuery) {
        if (showInChatSearch) parseInChatSearchTerms(inChatQuery) else emptyList()
    }
    val matchedIndices = remember(displayedMessages, showInChatSearch, inChatQuery) {
        if (showInChatSearch) findMatchingMessageIndices(displayedMessages, inChatQuery) else emptyList()
    }
    var currentMatchPos by remember(detail.id, showInChatSearch, inChatQuery) {
        mutableStateOf(if (matchedIndices.isNotEmpty()) matchedIndices.lastIndex else 0)
    }
    val safeMatchPos = if (matchedIndices.isEmpty()) 0 else currentMatchPos.coerceIn(0, matchedIndices.lastIndex)
    val currentMatchedMessageIndex = matchedIndices.getOrNull(safeMatchPos)
    val matchedIndexSet = remember(matchedIndices) { matchedIndices.toSet() }

    // 会話本文の文字倍率。ピンチ中は即時反映し、確定時に DataStore へ保存する。
    var conversationZoom by remember { mutableFloatStateOf(conversationFontScale) }
    LaunchedEffect(conversationFontScale) {
        conversationZoom = conversationFontScale
    }

    Column(modifier = modifier) {
        if (!compact) {
        Surface(
            tonalElevation = 2.dp,
            modifier = Modifier
                .fillMaxWidth()
                .pointerInput(detail.id) {
                    awaitPointerEventScope {
                        while (true) {
                            val ev = awaitPointerEvent(PointerEventPass.Initial)
                            if (ev.type == PointerEventType.Press && ev.buttons.isTertiaryPressed) {
                                ev.changes.forEach { it.consume() }
                                onCloseThread()
                            }
                        }
                    }
                }
        ) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        AgentBadge(agent = detail.agent)
                        StatusDot(status = detail.status)
                        Text(
                            text = statusLabel(detail.status),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        if (conversationZoom != DEFAULT_CONVERSATION_FONT_SCALE) {
                            Text(
                                text = stringResource(
                                    R.string.conversation_zoom_indicator,
                                    conversationZoomPercentText(conversationZoom)
                                ),
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.primary,
                                modifier = Modifier
                                    .clip(RoundedCornerShape(6.dp))
                                    .clickable {
                                        conversationZoom = DEFAULT_CONVERSATION_FONT_SCALE
                                        onConversationFontScaleChange(DEFAULT_CONVERSATION_FONT_SCALE)
                                    }
                                    .padding(horizontal = 6.dp, vertical = 2.dp)
                            )
                        }
                    }
                    Spacer(modifier = Modifier.height(4.dp))
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        modifier = Modifier.clickable {
                            renameInput = detail.customTitle ?: detail.title
                            showRenameDialog = true
                        }
                    ) {
                        Text(
                            text = detail.title.ifBlank { detail.id },
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f, fill = false)
                        )
                        Icon(
                            imageVector = Icons.Default.Edit,
                            contentDescription = stringResource(R.string.rename_thread),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(16.dp)
                        )
                    }
                }
            }
        }
        }
        val activeSnoozeUntil = detail.snoozeUntil
        if (activeSnoozeUntil != null && isThreadSnoozed(activeSnoozeUntil)) {
            ThreadSnoozeBanner(
                snoozeUntil = activeSnoozeUntil,
                onClick = { showSnoozeDialog = true }
            )
        }
        if (detail.labels.isNotEmpty()) {
            ThreadLabelsBar(
                labels = detail.labels,
                onClick = { showLabelsDialog = true }
            )
        }
        val threadNote = detail.note
        if (!threadNote.isNullOrBlank()) {
            ThreadNoteBanner(
                note = threadNote,
                onClick = { showNoteDialog = true }
            )
        }

        AnimatedVisibility(visible = showInChatSearch) {
            Surface(
                tonalElevation = 1.dp,
                color = MaterialTheme.colorScheme.surfaceContainerLow,
                modifier = Modifier.fillMaxWidth()
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    OutlinedTextField(
                        value = inChatQuery,
                        onValueChange = { inChatQuery = it },
                        placeholder = { Text(stringResource(R.string.in_chat_search_hint)) },
                        singleLine = true,
                        modifier = Modifier.weight(1f)
                    )
                    Text(
                        text = if (matchedIndices.isEmpty()) "0/0" else "${safeMatchPos + 1}/${matchedIndices.size}",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 4.dp)
                    )
                    IconButton(
                        onClick = {
                            if (matchedIndices.isNotEmpty()) {
                                currentMatchPos = if (safeMatchPos > 0) safeMatchPos - 1 else matchedIndices.lastIndex
                            }
                        },
                        enabled = matchedIndices.size > 1,
                        modifier = Modifier.size(32.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.ExpandLess,
                            contentDescription = stringResource(R.string.in_chat_search_prev)
                        )
                    }
                    IconButton(
                        onClick = {
                            if (matchedIndices.isNotEmpty()) {
                                currentMatchPos = if (safeMatchPos < matchedIndices.lastIndex) safeMatchPos + 1 else 0
                            }
                        },
                        enabled = matchedIndices.size > 1,
                        modifier = Modifier.size(32.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.ExpandMore,
                            contentDescription = stringResource(R.string.in_chat_search_next)
                        )
                    }
                    IconButton(
                        onClick = {
                            showInChatSearch = false
                            inChatQuery = ""
                        },
                        modifier = Modifier.size(32.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.Close,
                            contentDescription = stringResource(R.string.in_chat_search_close)
                        )
                    }
                }
            }
        }

        if (!compact) {
            MessageRoleFilterBar(
                selected = messageRoleFilter,
                totalCount = detail.messages.size,
                conversationCount = conversationMessageCount,
                toolCount = toolMessageCount,
                onSelect = { messageRoleFilter = it }
            )
        }

        HorizontalDivider()

        val listState = rememberLazyListState()
        val detailScope = rememberCoroutineScope()
        val isRunning = detail.status == "running"
        // 別スレッドの runStatus が残っていても、このスレッドの実行カード・経過時間・停止対象に使わない
        val activeRunStatus = runStatusForThread(runStatus, detail.id)
        val showRunCard = shouldShowRunCardForThread(
            detailThreadId = detail.id,
            detailIsRunning = isRunning,
            runStatus = runStatus,
            nowMillis = System.currentTimeMillis()
        )
        val headerOffset = if (hasOlderMessages) 1 else 0
        val totalItems = headerOffset + displayedMessages.size + if (showRunCard) 1 else 0
        val density = LocalDensity.current
        val imeBottom = WindowInsets.ime.getBottom(density)
        val isAtBottom by remember(totalItems) {
            derivedStateOf {
                isNearBottom(
                    lastVisibleIndex = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index,
                    totalItems = totalItems
                )
            }
        }
        var pendingNewMessages by remember(detail.id) { mutableStateOf(0) }
        var lastSeenMessageCount by remember(detail.id) { mutableStateOf(displayedMessages.size) }
        var lastNewestMessageId by remember(detail.id) { mutableStateOf(displayedMessages.lastOrNull()?.id) }

        LaunchedEffect(detail.id) {
            pendingNewMessages = 0
            lastSeenMessageCount = displayedMessages.size
            lastNewestMessageId = displayedMessages.lastOrNull()?.id
            if (totalItems > 0 && currentMatchedMessageIndex == null) {
                listState.scrollToItem(totalItems - 1)
            }
        }
        LaunchedEffect(isAtBottom) {
            if (isAtBottom) {
                pendingNewMessages = 0
            }
        }
        LaunchedEffect(detail.id, totalItems, imeBottom) {
            val currentCount = displayedMessages.size
            val newestId = displayedMessages.lastOrNull()?.id
            val appendedAtBottom = newestId != null && newestId != lastNewestMessageId
            if (isAtBottom || imeBottom > 0) {
                pendingNewMessages = 0
                if (totalItems > 0 && currentMatchedMessageIndex == null) {
                    listState.scrollToItem(totalItems - 1)
                }
            } else if (currentCount > lastSeenMessageCount && appendedAtBottom) {
                pendingNewMessages = computeNewMessagesWhileScrolledUp(
                    previousCount = lastSeenMessageCount,
                    currentCount = currentCount,
                    isAtBottom = false,
                    currentPendingNew = pendingNewMessages
                )
            }
            lastSeenMessageCount = currentCount
            lastNewestMessageId = newestId
        }
        LaunchedEffect(detail.id, matchedIndices, safeMatchPos, headerOffset) {
            val targetIdx = matchedIndices.getOrNull(safeMatchPos)
            if (targetIdx != null && targetIdx in displayedMessages.indices) {
                listState.animateScrollToItem(headerOffset + targetIdx)
            }
        }

        var rewindTarget by remember(detail.id) { mutableStateOf<ThreadMessage?>(null) }
        val canRewind = detail.agent == "hermes"

        rewindTarget?.let { target ->
            val isUserMsg = target.role == "user"
            AlertDialog(
                onDismissRequest = { rewindTarget = null },
                title = { Text(stringResource(R.string.rewind_confirm_title)) },
                text = {
                    Text(
                        stringResource(
                            if (isUserMsg) R.string.rewind_confirm_user else R.string.rewind_confirm_assistant
                        )
                    )
                },
                confirmButton = {
                    TextButton(
                        onClick = {
                            if (isUserMsg) {
                                onReplyTextChange(target.content)
                            }
                            onRewindMessage(target.id, isUserMsg)
                            rewindTarget = null
                        },
                        enabled = !isRewinding
                    ) {
                        Text(stringResource(R.string.rewind_action))
                    }
                },
                dismissButton = {
                    TextButton(onClick = { rewindTarget = null }) {
                        Text(stringResource(R.string.cancel))
                    }
                }
            )
        }

        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .ctrlWheelZoom(
                    currentScale = { conversationZoom },
                    onScaleChange = { conversationZoom = it },
                    onScaleCommit = onConversationFontScaleChange
                )
                .pointerInput(Unit) {
                    // 2本指ピンチのときだけズームを消費し、1本指スクロールは LazyColumn に通す。
                    awaitEachGesture {
                        awaitFirstDown(requireUnconsumed = false)
                        var gestureScale = conversationZoom
                        var zoomed = false
                        do {
                            val event = awaitPointerEvent()
                            val pressedCount = event.changes.count { it.pressed }
                            if (pressedCount >= 2) {
                                val zoomChange = event.calculateZoom()
                                if (zoomChange != 1f) {
                                    gestureScale = applyConversationZoomStep(gestureScale, zoomChange)
                                    conversationZoom = gestureScale
                                    zoomed = true
                                }
                                event.changes.forEach { it.consume() }
                            }
                        } while (event.changes.any { it.pressed })
                        if (zoomed) {
                            onConversationFontScaleChange(gestureScale)
                        }
                    }
                }
        ) {
            CompositionLocalProvider(
                LocalDensity provides Density(
                    density = density.density,
                    fontScale = density.fontScale * conversationZoom
                )
            ) {
            LazyColumn(
                state = listState,
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                if (hasOlderMessages) {
                    item(key = "load-older-messages") {
                        LoadOlderMessagesBanner(
                            remainingCount = remainingOlderMessageCount(
                                loadedCount = detail.messages.size,
                                totalCount = totalMessageCount
                            ),
                            isLoading = isLoadingOlderMessages,
                            onLoadOlder = onLoadOlderMessages
                        )
                    }
                }
                itemsIndexed(displayedMessages, key = { _, msg -> msg.id }) { idx, msg ->
                    MessageItem(
                        message = msg,
                        auth = auth,
                        highlightTerms = activeHighlightTerms,
                        isSearchMatch = idx in matchedIndexSet,
                        isCurrentSearchMatch = idx == currentMatchedMessageIndex,
                        onRewind = if (canRewind && (msg.role == "user" || msg.role == "assistant")) {
                            { rewindTarget = msg }
                        } else null
                    )
                }
                if (showRunCard) {
                    item(key = "agent-working-indicator") {
                        AgentRunCard(
                            run = activeRunStatus,
                            fallbackRunning = isRunning,
                            isCancelling = isCancelling,
                            onCancelRun = onCancelRun
                        )
                    }
                }
            }
            }
            ScrollToBottomFab(
                visible = totalItems > 0 && !isAtBottom,
                newMessageCount = pendingNewMessages,
                onClick = {
                    pendingNewMessages = 0
                    if (totalItems > 0) {
                        detailScope.launch {
                            listState.animateScrollToItem(totalItems - 1)
                        }
                    }
                },
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(16.dp)
            )
        }

        HorizontalDivider()

        ChatInputBar(
            threadId = detail.id,
            replyText = replyText,
            onReplyTextChange = onReplyTextChange,
            placeholderResId = R.string.reply_hint,
            isRunning = isRunning,
            allowSendWhileRunning = true,
            isSendingReply = isSendingReply,
            isCancelling = isCancelling,
            isRewinding = isRewinding,
            onSendReply = onSendReply,
            onCancelRun = onCancelRun,
            onNewSession = onNewSession,
            shortcuts = shortcuts,
            shortcutsPerRow = shortcutsPerRow,
            shortcutMaxRows = shortcutMaxRows,
            composerRowHeightDp = composerRowHeightDp,
            pendingAttachments = pendingAttachments,
            isUploadingAttachment = isUploadingAttachment,
            onUpdateShortcuts = onUpdateShortcuts,
            onSelectPreviousSession = onSelectPreviousSession,
            onSelectNextSession = onSelectNextSession,
            queuedItems = queueItems,
            cancellingQueueItemId = cancellingQueueItemId,
            onCancelQueuedItem = onCancelQueueItem,
            contextUsage = contextUsage,
            autoFocus = autoFocusInput,
            execPolicy = detail.execPolicy,
            // 楽観プレースホルダ（作成中）にはまだ PATCH できない
            onExecPolicyChange = if (detail.id.startsWith("pending-new-")) null else onExecPolicyChange,
            onThreadAction = { action ->
                val isPendingNew = detail.id.startsWith("pending-new-")
                when (action) {
                    ShortcutActionType.ARCHIVE -> {
                        onToggleArchive(summary)
                        onCloseThread()
                    }
                    ShortcutActionType.TOGGLE_PIN -> onTogglePin(summary)
                    ShortcutActionType.TOGGLE_STAR -> onToggleStar(summary)
                    ShortcutActionType.TOGGLE_UNREAD -> onToggleUnread(summary)
                    ShortcutActionType.SNOOZE -> if (!isPendingNew) showSnoozeDialog = true
                    ShortcutActionType.LABELS -> if (!isPendingNew) showLabelsDialog = true
                    ShortcutActionType.NOTE -> if (!isPendingNew) showNoteDialog = true
                    ShortcutActionType.EXPORT -> if (!isPendingNew && !isExportingThread) showExportDialog = true
                    ShortcutActionType.RELOAD -> onReload()
                    else -> {}
                }
            },
            onUploadAttachment = onUploadAttachment,
            onRemoveAttachment = onRemoveAttachment
        )
    }
}

@Composable
@OptIn(ExperimentalFoundationApi::class)
private fun MessageItem(
    message: ThreadMessage,
    auth: AuthConfig? = null,
    highlightTerms: List<String> = emptyList(),
    isSearchMatch: Boolean = false,
    isCurrentSearchMatch: Boolean = false,
    onRewind: (() -> Unit)? = null
) {
    val context = LocalContext.current
    val clipboardManager = LocalClipboardManager.current
    val onCopy = {
        clipboardManager.setText(AnnotatedString(message.content))
        Toast.makeText(context, R.string.copied_to_clipboard, Toast.LENGTH_SHORT).show()
    }

    var showActionMenu by remember(message.id) { mutableStateOf(false) }
    val codeBlocks = remember(message.content) { extractCodeBlocks(message.content) }
    val onCopyPlainText = {
        clipboardManager.setText(AnnotatedString(stripMarkdownForPlainText(message.content)))
        Toast.makeText(context, R.string.copied_to_clipboard, Toast.LENGTH_SHORT).show()
    }
    val onShareText = {
        shareMessageText(context, message.content)
    }
    val onCopyCodeBlocks = {
        val extracted = formatCodeBlocksForCopy(message.content)
        if (extracted != null) {
            clipboardManager.setText(AnnotatedString(extracted))
            Toast.makeText(context, R.string.code_copied, Toast.LENGTH_SHORT).show()
        }
    }

    val highlightBorder = when {
        isCurrentSearchMatch -> BorderStroke(2.dp, MaterialTheme.colorScheme.primary)
        isSearchMatch -> BorderStroke(1.dp, MaterialTheme.colorScheme.primary.copy(alpha = 0.45f))
        else -> null
    }

    when (message.role) {
        "thinking" -> {
            var expanded by remember(message.id, isSearchMatch) { mutableStateOf(isSearchMatch) }
            Card(
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.tertiaryContainer.copy(alpha = 0.55f)
                ),
                border = highlightBorder,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.fillMaxWidth()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .combinedClickable(onClick = { expanded = !expanded }, onLongClick = { showActionMenu = true })
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = stringResource(R.string.thinking_label),
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.onTertiaryContainer,
                            modifier = Modifier.weight(1f)
                        )
                        IconButton(
                            onClick = onCopy,
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Default.ContentCopy,
                                contentDescription = stringResource(R.string.copy_message),
                                tint = MaterialTheme.colorScheme.onTertiaryContainer,
                                modifier = Modifier.size(16.dp)
                            )
                        }
                        Spacer(modifier = Modifier.width(4.dp))
                        Icon(
                            imageVector = if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onTertiaryContainer
                        )
                        Spacer(modifier = Modifier.width(6.dp))
                        MessageActionMenuButton(
                            expanded = showActionMenu,
                            onExpandedChange = { showActionMenu = it },
                            tint = MaterialTheme.colorScheme.onTertiaryContainer,
                            iconButtonSize = 28.dp,
                            iconSize = 16.dp,
                            codeBlockCount = codeBlocks.size,
                            onCopyMarkdown = onCopy,
                            onCopyPlainText = onCopyPlainText,
                            onShareText = onShareText,
                            onCopyCodeBlocks = onCopyCodeBlocks
                        )
                    }
                    AnimatedVisibility(visible = expanded) {
                        RichMessageContent(
                            content = message.content,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onTertiaryContainer,
                            highlightTerms = highlightTerms,
                            modifier = Modifier.padding(start = 12.dp, end = 12.dp, bottom = 10.dp)
                        )
                    }
                }
            }
        }
        "tool", "system", "notification" -> {
            var expanded by remember(message.id, isSearchMatch) { mutableStateOf(isSearchMatch) }
            Card(
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f)
                ),
                border = highlightBorder,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.fillMaxWidth()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .combinedClickable(onClick = { expanded = !expanded }, onLongClick = { showActionMenu = true })
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Icon(
                            if (message.role == "notification") Icons.Default.Notifications else Icons.Default.Build,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                        Spacer(modifier = Modifier.width(8.dp))
                        Text(
                            text = if (message.role == "notification") {
                                stringResource(R.string.notification_label)
                            } else {
                                message.toolName ?: stringResource(R.string.tool_output)
                            },
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.Medium,
                            modifier = Modifier.weight(1f)
                        )
                        IconButton(
                            onClick = onCopy,
                            modifier = Modifier.size(28.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Default.ContentCopy,
                                contentDescription = stringResource(R.string.copy_message),
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = Modifier.size(16.dp)
                            )
                        }
                        Spacer(modifier = Modifier.width(4.dp))
                        Icon(
                            imageVector = if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                            contentDescription = null
                        )
                        Spacer(modifier = Modifier.width(6.dp))
                        MessageActionMenuButton(
                            expanded = showActionMenu,
                            onExpandedChange = { showActionMenu = it },
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            iconButtonSize = 28.dp,
                            iconSize = 16.dp,
                            codeBlockCount = codeBlocks.size,
                            onCopyMarkdown = onCopy,
                            onCopyPlainText = onCopyPlainText,
                            onShareText = onShareText,
                            onCopyCodeBlocks = onCopyCodeBlocks
                        )
                    }
                    AnimatedVisibility(visible = expanded) {
                        RichMessageContent(
                            content = message.content,
                            style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                            highlightTerms = highlightTerms,
                            modifier = Modifier.padding(start = 12.dp, end = 12.dp, bottom = 10.dp)
                        )
                    }
                }
            }
        }
        "user" -> {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                Surface(
                    color = MaterialTheme.colorScheme.primaryContainer,
                    shape = RoundedCornerShape(14.dp),
                    border = highlightBorder,
                    modifier = Modifier.fillMaxWidth(0.85f)
                ) {
                    Column(
                        modifier = Modifier
                            .combinedClickable(onClick = {}, onLongClick = { showActionMenu = true })
                            .padding(12.dp)
                    ) {
                        // Parse message content to separate body text and attachment paths
                        val (bodyText, attachmentPaths) = parseMessageAttachments(message.content)
                        // Show RichMessageContent for body text if it's not blank
                        if (bodyText.isNotBlank()) {
                            RichMessageContent(
                                content = bodyText,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onPrimaryContainer,
                                highlightTerms = highlightTerms
                            )
                        }
                        // Show attachment view if there are attachments
                        if (attachmentPaths.isNotEmpty()) {
                            if (bodyText.isNotBlank()) {
                                Spacer(modifier = Modifier.height(6.dp))
                            }
                            MessageAttachmentsView(attachmentPaths = attachmentPaths, auth = auth)
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.End,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            if (onRewind != null) {
                                IconButton(
                                    onClick = onRewind,
                                    modifier = Modifier.size(24.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.History,
                                        contentDescription = stringResource(R.string.rewind_here),
                                        tint = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.7f),
                                        modifier = Modifier.size(15.dp)
                                    )
                                }
                                Spacer(modifier = Modifier.width(6.dp))
                            }
                            IconButton(
                                onClick = onCopy,
                                modifier = Modifier.size(24.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.ContentCopy,
                                    contentDescription = stringResource(R.string.copy_message),
                                    tint = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.7f),
                                    modifier = Modifier.size(15.dp)
                                )
                            }
                            Spacer(modifier = Modifier.width(6.dp))
                            MessageActionMenuButton(
                                expanded = showActionMenu,
                                onExpandedChange = { showActionMenu = it },
                                tint = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.7f),
                                iconButtonSize = 24.dp,
                                iconSize = 15.dp,
                                codeBlockCount = codeBlocks.size,
                                onCopyMarkdown = onCopy,
                                onCopyPlainText = onCopyPlainText,
                                onShareText = onShareText,
                                onCopyCodeBlocks = onCopyCodeBlocks
                            )
                        }
                    }
                }
            }
        }
        else -> {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Start) {
                Surface(
                    color = MaterialTheme.colorScheme.surfaceContainerHigh,
                    shape = RoundedCornerShape(14.dp),
                    border = highlightBorder,
                    modifier = Modifier.fillMaxWidth(0.92f)
                ) {
                    Column(
                        modifier = Modifier
                            .combinedClickable(onClick = {}, onLongClick = { showActionMenu = true })
                            .padding(12.dp)
                    ) {
                        // Parse message content to separate body text and attachment paths
                        val (bodyText, attachmentPaths) = parseMessageAttachments(message.content)
                        // Show RichMessageContent for body text if it's not blank
                        if (bodyText.isNotBlank()) {
                            RichMessageContent(
                                content = bodyText,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurface,
                                highlightTerms = highlightTerms
                            )
                        }
                        // Show attachment view if there are attachments
                        if (attachmentPaths.isNotEmpty()) {
                            if (bodyText.isNotBlank()) {
                                Spacer(modifier = Modifier.height(6.dp))
                            }
                            MessageAttachmentsView(attachmentPaths = attachmentPaths, auth = auth)
                        }
                        Spacer(modifier = Modifier.height(4.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.End,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            if (onRewind != null) {
                                IconButton(
                                    onClick = onRewind,
                                    modifier = Modifier.size(24.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.History,
                                        contentDescription = stringResource(R.string.rewind_here),
                                        tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                                        modifier = Modifier.size(15.dp)
                                    )
                                }
                                Spacer(modifier = Modifier.width(6.dp))
                            }
                            IconButton(
                                onClick = onCopy,
                                modifier = Modifier.size(24.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.ContentCopy,
                                    contentDescription = stringResource(R.string.copy_message),
                                    tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                                    modifier = Modifier.size(15.dp)
                                )
                            }
                            Spacer(modifier = Modifier.width(6.dp))
                            MessageActionMenuButton(
                                expanded = showActionMenu,
                                onExpandedChange = { showActionMenu = it },
                                tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.7f),
                                iconButtonSize = 24.dp,
                                iconSize = 15.dp,
                                codeBlockCount = codeBlocks.size,
                                onCopyMarkdown = onCopy,
                                onCopyPlainText = onCopyPlainText,
                                onShareText = onShareText,
                                onCopyCodeBlocks = onCopyCodeBlocks
                            )
                        }
                    }
                }
            }
        }
    }
}

private sealed interface MessageBlock {
    data class Text(val content: String) : MessageBlock
    data class Code(val language: String, val code: String) : MessageBlock
    data class Table(val headers: List<String>, val rows: List<List<String>>) : MessageBlock
}

private val CODE_BLOCK_REGEX = Pattern.compile("```([a-zA-Z0-9_+-]*)\\r?\\n([\\s\\S]*?)```")

private fun isTableDelimiter(line: String): Boolean {
    val trimmed = line.trim()
    if (!trimmed.startsWith("|") || !trimmed.endsWith("|")) return false
    val inner = trimmed.removeSurrounding("|")
    val cells = inner.split('|').filter { it.isNotEmpty() }
    if (cells.isEmpty()) return false
    return cells.all { cell ->
        val c = cell.trim()
        c.isNotEmpty() && c.all { it == '-' || it == ':' || it == ' ' } && c.contains('-')
    }
}

private fun parseTableRow(line: String): List<String> {
    val trimmed = line.trim()
    val inner = trimmed.removeSurrounding("|")
    return inner.split('|').map { it.trim() }
}

private fun extractTablesAndText(text: String): List<MessageBlock> {
    val lines = text.lines()
    val result = mutableListOf<MessageBlock>()
    val currentTextLines = mutableListOf<String>()

    var i = 0
    while (i < lines.size) {
        val line = lines[i].trim()
        if (line.startsWith("|") && line.endsWith("|") && i + 1 < lines.size && isTableDelimiter(lines[i + 1])) {
            val headerCells = parseTableRow(line)
            i += 2 // skip header and delimiter
            val dataRows = mutableListOf<List<String>>()
            while (i < lines.size) {
                val dataLine = lines[i].trim()
                if (dataLine.startsWith("|") && dataLine.endsWith("|")) {
                    dataRows.add(parseTableRow(dataLine))
                    i++
                } else {
                    break
                }
            }

            if (currentTextLines.isNotEmpty()) {
                val t = currentTextLines.joinToString("\n").trim()
                if (t.isNotEmpty()) {
                    result.add(MessageBlock.Text(t))
                }
                currentTextLines.clear()
            }

            result.add(MessageBlock.Table(headerCells, dataRows))
        } else {
            currentTextLines.add(lines[i])
            i++
        }
    }

    if (currentTextLines.isNotEmpty()) {
        val t = currentTextLines.joinToString("\n").trim()
        if (t.isNotEmpty()) {
            result.add(MessageBlock.Text(t))
        }
    }

    return result
}

private fun parseMessageBlocks(content: String): List<MessageBlock> {
    val blocks = mutableListOf<MessageBlock>()
    val matcher = CODE_BLOCK_REGEX.matcher(content)
    var lastIndex = 0
    while (matcher.find()) {
        val start = matcher.start()
        val end = matcher.end()
        if (start > lastIndex) {
            val textPart = content.substring(lastIndex, start)
            if (textPart.isNotEmpty()) {
                blocks.addAll(extractTablesAndText(textPart))
            }
        }
        val lang = matcher.group(1).orEmpty().trim().lowercase()
        val code = matcher.group(2).orEmpty().trimEnd('\n')
        blocks.add(MessageBlock.Code(lang, code))
        lastIndex = end
    }
    if (lastIndex < content.length) {
        val textPart = content.substring(lastIndex)
        if (textPart.isNotEmpty()) {
            blocks.addAll(extractTablesAndText(textPart))
        }
    }
    return if (blocks.isEmpty()) listOf(MessageBlock.Text(content)) else blocks
}

@Composable
private fun RichMessageContent(
    content: String,
    style: TextStyle = MaterialTheme.typography.bodyMedium,
    color: Color = Color.Unspecified,
    highlightTerms: List<String> = emptyList(),
    modifier: Modifier = Modifier
) {
    val blocks = remember(content) { parseMessageBlocks(content) }
    Column(
        modifier = modifier,
        verticalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        blocks.forEach { block ->
            when (block) {
                is MessageBlock.Text -> {
                    SelectionContainer {
                        LinkedText(
                            text = block.content,
                            style = style,
                            color = color,
                            highlightTerms = highlightTerms
                        )
                    }
                }
                is MessageBlock.Code -> {
                    CodeBlockView(
                        language = block.language,
                        code = block.code
                    )
                }
                is MessageBlock.Table -> {
                    TableView(table = block)
                }
            }
        }
    }
}

@Composable
private fun TableView(
    table: MessageBlock.Table,
    modifier: Modifier = Modifier
) {
    if (table.headers.isEmpty() && table.rows.isEmpty()) return

    val columnCount = maxOf(table.headers.size, table.rows.maxOfOrNull { it.size } ?: 0)
    if (columnCount == 0) return

    val minCellWidth = 100.dp

    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerHighest.copy(alpha = 0.5f),
        shape = RoundedCornerShape(8.dp),
        modifier = modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
    ) {
        Column(modifier = Modifier.padding(1.dp)) {
            // ヘッダー行
            if (table.headers.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .background(MaterialTheme.colorScheme.surfaceContainerHigh)
                        .padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    for (c in 0 until columnCount) {
                        val headerText = table.headers.getOrElse(c) { "" }
                        Box(
                            modifier = Modifier
                                .widthIn(min = minCellWidth)
                                .padding(horizontal = 10.dp)
                        ) {
                            Text(
                                text = headerText,
                                style = MaterialTheme.typography.labelMedium,
                                fontWeight = FontWeight.Bold,
                                color = MaterialTheme.colorScheme.onSurface
                            )
                        }
                    }
                }
                HorizontalDivider()
            }

            // 各データ行
            table.rows.forEachIndexed { rowIndex, row ->
                val rowBg = if (rowIndex % 2 == 1) {
                    MaterialTheme.colorScheme.surfaceContainerHighest.copy(alpha = 0.35f)
                } else {
                    Color.Transparent
                }
                Row(
                    modifier = Modifier
                        .background(rowBg)
                        .padding(vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    for (c in 0 until columnCount) {
                        val cellText = row.getOrElse(c) { "" }
                        Box(
                            modifier = Modifier
                                .widthIn(min = minCellWidth)
                                .padding(horizontal = 10.dp)
                        ) {
                            SelectionContainer {
                                LinkedText(
                                    text = cellText,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurface
                                )
                            }
                        }
                    }
                }
                if (rowIndex < table.rows.size - 1) {
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
                }
            }
        }
    }
}

@Composable
private fun CodeBlockView(
    language: String,
    code: String,
    modifier: Modifier = Modifier
) {
    val context = LocalContext.current
    val clipboardManager = LocalClipboardManager.current
    val langLabel = if (language.isNotBlank()) language.uppercase() else "CODE"

    Surface(
        color = MaterialTheme.colorScheme.surfaceContainerHighest.copy(alpha = 0.85f),
        shape = RoundedCornerShape(8.dp),
        modifier = modifier.fillMaxWidth()
    ) {
        Column(modifier = Modifier.fillMaxWidth()) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.surfaceContainerHigh.copy(alpha = 0.6f))
                    .padding(horizontal = 10.dp, vertical = 4.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Surface(
                    color = MaterialTheme.colorScheme.primary.copy(alpha = 0.15f),
                    shape = RoundedCornerShape(4.dp)
                ) {
                    Text(
                        text = langLabel,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.primary,
                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                    )
                }

                IconButton(
                    onClick = {
                        clipboardManager.setText(AnnotatedString(code))
                        Toast.makeText(context, R.string.code_copied, Toast.LENGTH_SHORT).show()
                    },
                    modifier = Modifier.size(24.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.ContentCopy,
                        contentDescription = stringResource(R.string.copy_code),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(15.dp)
                    )
                }
            }

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(10.dp)
            ) {
                SelectionContainer {
                    Text(
                        text = code,
                        style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace),
                        color = MaterialTheme.colorScheme.onSurface
                    )
                }
            }
        }
    }
}

private val URL_REGEX = Pattern.compile("https?://[^\\s<>\"'`\\u3000\\u3001\\u3002\\uff09\\uff3d\\u300d\\u300f]+")

private fun trimTrailingUrlNoise(rawUrl: String): String {
    var url = rawUrl
    val trailingChars = setOf('.', ',', ';', ':', '!', '?', '*', '_', '~', '\'', '"', '`', '>', ']')
    while (url.isNotEmpty()) {
        val last = url.last()
        if (last in trailingChars) {
            url = url.dropLast(1)
        } else if (last == ')' && url.count { it == ')' } > url.count { it == '(' }) {
            url = url.dropLast(1)
        } else {
            break
        }
    }
    return url
}

@Composable
private fun LinkedText(
    text: String,
    style: TextStyle = MaterialTheme.typography.bodyMedium,
    color: Color = Color.Unspecified,
    highlightTerms: List<String> = emptyList(),
    modifier: Modifier = Modifier
) {
    val context = LocalContext.current
    val linkColor = MaterialTheme.colorScheme.primary
    val highlightBg = Color(0xFFFFE082)
    val highlightFg = Color(0xFF1A1A1A)
    val annotatedString = remember(text, linkColor, highlightTerms, context) {
        val linkStyle = TextLinkStyles(
            style = SpanStyle(
                color = linkColor,
                textDecoration = TextDecoration.Underline
            )
        )
        buildAnnotatedString {
            val matcher = URL_REGEX.matcher(text)
            var lastIndex = 0
            while (matcher.find()) {
                val start = matcher.start()
                val rawUrl = text.substring(start, matcher.end())
                val url = trimTrailingUrlNoise(rawUrl)
                val end = start + url.length
                if (url.length <= "https://".length) {
                    continue
                }
                if (start > lastIndex) {
                    append(text.substring(lastIndex, start))
                }
                val targetUrl = url
                withLink(
                    LinkAnnotation.Url(
                        url = targetUrl,
                        styles = linkStyle,
                        linkInteractionListener = {
                            runCatching {
                                val intent = Intent(Intent.ACTION_VIEW, Uri.parse(targetUrl)).apply {
                                    addCategory(Intent.CATEGORY_BROWSABLE)
                                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                }
                                context.startActivity(intent)
                            }.onFailure { err ->
                                Toast.makeText(
                                    context,
                                    "Cannot open URL: ${err.message ?: targetUrl}",
                                    Toast.LENGTH_SHORT
                                ).show()
                            }
                        }
                    )
                ) {
                    append(targetUrl)
                }
                lastIndex = end
            }
            if (lastIndex < text.length) {
                append(text.substring(lastIndex))
            }
            if (highlightTerms.isNotEmpty()) {
                val highlightStyle = SpanStyle(
                    background = highlightBg,
                    color = highlightFg,
                    fontWeight = FontWeight.SemiBold
                )
                highlightTerms.forEach { term ->
                    if (term.isNotEmpty()) {
                        var searchFrom = 0
                        while (searchFrom < text.length) {
                            val found = text.indexOf(term, startIndex = searchFrom, ignoreCase = true)
                            if (found < 0) break
                            addStyle(highlightStyle, found, found + term.length)
                            searchFrom = found + term.length
                        }
                    }
                }
            }
        }
    }

    Text(
        text = annotatedString,
        style = style,
        color = color,
        modifier = modifier
    )
}

@Composable
internal fun AgentBadge(agent: String) {
    val bg = when (agent) {
        "agy" -> Color(0xFF1E88E5)
        "hermes" -> Color(0xFF8E24AA)
        "opencode" -> Color(0xFF00897B)
        "codex" -> Color(0xFF2E7D32)
        "claude_code" -> Color(0xFFD84315)
        else -> MaterialTheme.colorScheme.secondary
    }
    Surface(
        color = bg,
        shape = RoundedCornerShape(6.dp)
    ) {
        Text(
            text = agent,
            color = Color.White,
            style = MaterialTheme.typography.labelSmall,
            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
        )
    }
}

@Composable
internal fun StatusDot(status: String) {
    val color = when (status) {
        "running" -> Color(0xFF2E7D32)
        "waiting_input" -> Color(0xFFEF6C00)
        "error" -> Color(0xFFC62828)
        else -> Color(0xFF9E9E9E)
    }
    Box(
        modifier = Modifier
            .size(8.dp)
            .clip(CircleShape)
            .background(color)
    )
}

@Composable
internal fun statusLabel(status: String): String = when (status) {
    "running" -> stringResource(R.string.status_running)
    "waiting_input" -> stringResource(R.string.status_waiting)
    "error" -> stringResource(R.string.status_error)
    else -> stringResource(R.string.status_idle)
}

private val shortTimeFormatter: DateTimeFormatter = DateTimeFormatter.ofPattern("MM-dd HH:mm")

private fun formatShortTime(iso: String): String {
    if (iso.isBlank()) return ""
    val instant = runCatching { OffsetDateTime.parse(iso).toInstant() }
        .recoverCatching { Instant.parse(iso) }
        .getOrNull()
    if (instant != null) {
        return instant.atZone(ZoneId.systemDefault()).format(shortTimeFormatter)
    }
    return if (iso.length >= 16) iso.substring(5, 16).replace("T", " ") else iso
}