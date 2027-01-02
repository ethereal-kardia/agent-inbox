package com.agentinbox.app

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.lifecycle.lifecycleScope
import com.agentinbox.app.data.AppVersionInfo
import com.agentinbox.app.data.PlayUpdateController
import com.agentinbox.app.data.PlayUpdateUiState
import com.agentinbox.app.data.ThemeMode
import com.agentinbox.app.notify.AppForegroundTracker
import com.agentinbox.app.notify.FAST_FOLLOW_UP_SECONDS
import com.agentinbox.app.notify.RunNotifications
import com.agentinbox.app.notify.RunWatchScheduler
import com.agentinbox.app.notify.isAnyRunActive
import com.agentinbox.app.notify.shouldRebaselineOnEnable
import com.agentinbox.app.notify.shouldScheduleFastFollowUpOnBackground
import com.agentinbox.app.ui.InboxScreen
import com.agentinbox.app.ui.InboxViewModel
import com.agentinbox.app.ui.NEW_SESSION_THREAD_ID
import com.agentinbox.app.ui.PairingScreen
import com.agentinbox.app.ui.SettingsScreen
import com.agentinbox.app.ui.ShareTargetDialog
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private val viewModel: InboxViewModel by viewModels()
    private lateinit var playUpdateController: PlayUpdateController
    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }
    private val playUpdateState = mutableStateOf(
        PlayUpdateUiState(isSupported = !BuildConfig.ENABLE_SELF_UPDATE)
    )
    private var isSettingsVisible: Boolean = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        startRunWatch()
        playUpdateController = PlayUpdateController(this) { next ->
            playUpdateState.value = next
        }
        if (!BuildConfig.ENABLE_SELF_UPDATE) {
            playUpdateController.checkForUpdate(silent = true)
        }
        handleIncomingIntent(intent)

        setContent {
            val baseState by viewModel.uiState.collectAsState()
            val playState = playUpdateState.value
            val state = if (!BuildConfig.ENABLE_SELF_UPDATE) {
                val playUpdateInfo = playState.availableVersionCode?.let { code ->
                    AppVersionInfo(
                        versionCode = code,
                        versionName = if (playState.isDownloaded) "ready" else "build $code"
                    )
                }
                baseState.copy(
                    availableUpdate = playUpdateInfo,
                    isUpdating = playState.isDownloading,
                    errorMessage = baseState.errorMessage ?: playState.message
                )
            } else {
                baseState
            }
            val useDarkTheme = when (state.settings.themeMode) {
                ThemeMode.SYSTEM -> isSystemInDarkTheme()
                ThemeMode.LIGHT -> false
                ThemeMode.DARK -> true
            }
            val colors = if (useDarkTheme) darkColorScheme() else lightColorScheme()
            var showSettings by rememberSaveable { mutableStateOf(false) }
            isSettingsVisible = showSettings

            MaterialTheme(colorScheme = colors) {
                when {
                    state.isInitializing -> {
                        Box(
                            modifier = Modifier.fillMaxSize(),
                            contentAlignment = Alignment.Center
                        ) {
                            CircularProgressIndicator()
                        }
                    }
                    state.auth == null -> {
                        showSettings = false
                        PairingScreen(
                            initialUrl = state.savedBaseUrl,
                            isLoading = state.isPairing,
                            errorMessage = state.errorMessage,
                            onQrScanned = { viewModel.pairWithQrPayload(it) },
                            onManualConnect = { url, token -> viewModel.pairManual(url, token) }
                        )
                    }
                    showSettings && state.pendingShare == null -> {
                        SettingsScreen(
                            state = state,
                            onBack = { showSettings = false },
                            onThemeModeChange = { viewModel.updateThemeMode(it) },
                            onShowThreadAvatarsChange = { viewModel.updateShowThreadAvatars(it) },
                            onNotifyOnRunFinishedChange = { enabled ->
                                viewModel.updateNotifyOnRunFinished(enabled)
                                if (enabled) requestNotificationPermissionIfNeeded()
                            },
                            onSnippetMaxLinesChange = { viewModel.updateSnippetMaxLines(it) },
                            onInboxListFontScaleChange = { viewModel.updateInboxListFontScale(it) },
                            onConversationFontScaleChange = { viewModel.updateConversationFontScale(it) },
                            onSplitGridEnabledChange = { viewModel.updateSplitGridEnabled(it) },
                            onSplitColumnsChange = { landscape, cols ->
                                viewModel.updateSplitColumns(landscape, cols)
                            },
                            onSplitRowsChange = { landscape, rows ->
                                viewModel.updateSplitRows(landscape, rows)
                            },
                            onDefaultAgentChange = { viewModel.updateDefaultAgent(it) },
                            onDefaultWorkspaceChange = { viewModel.updateDefaultWorkspace(it) },
                            onBrowseWorkspaces = { viewModel.browseWorkspaces(it) },
                            onUpsertWorkspace = { path, alias, pinned, markUsed ->
                                viewModel.upsertSavedWorkspace(path, alias, pinned, markUsed)
                            },
                            onToggleWorkspacePin = { viewModel.toggleWorkspacePin(it) },
                            onRemoveWorkspace = { viewModel.removeSavedWorkspace(it) },
                            onShortcutsChange = { viewModel.updateReplyShortcuts(it) },
                            onShortcutsPerRowChange = { viewModel.updateShortcutsPerRow(it) },
                            onShortcutMaxRowsChange = { viewModel.updateShortcutMaxRows(it) },
                            onComposerRowHeightDpChange = { viewModel.updateComposerRowHeightDp(it) },
                            onCheckUpdate = {
                                if (BuildConfig.ENABLE_SELF_UPDATE) {
                                    viewModel.checkForUpdate(silent = false)
                                } else {
                                    playUpdateController.checkForUpdate(silent = false)
                                }
                            },
                            onInstallUpdate = {
                                if (BuildConfig.ENABLE_SELF_UPDATE) {
                                    viewModel.installUpdate()
                                } else {
                                    playUpdateController.startOrCompleteUpdate()
                                }
                            },
                            onDisconnect = {
                                showSettings = false
                                viewModel.disconnect()
                            },
                            onClearError = {
                                viewModel.clearError()
                                playUpdateController.clearMessage()
                            },
                            onHealthCheck = { viewModel.loadBridgeHealth() },
                            onRebuildSearchIndex = { viewModel.rebuildSearchIndex() },
                            onClearSearchRebuildMessage = { viewModel.clearSearchRebuildMessage() },
                            onClearLocalCache = { viewModel.clearLocalCachesAndResetFilters() },
                            onRefreshUploads = { viewModel.loadUploads() },
                            onDeleteUpload = { viewModel.deleteUploadedFile(it) },
                            onCleanupUploads = { viewModel.cleanupOldUploads(it) },
                            onClearUploadActionMessage = { viewModel.clearUploadActionMessage() },
                            onRefreshStaleThreads = { viewModel.loadStaleThreads() },
                            onArchiveStaleThreads = { viewModel.archiveStaleThreads() },
                            onRefreshDevices = { viewModel.loadDevices() },
                            onRevokeDevice = { viewModel.revokeDevice(it) },
                            onClearDeviceActionMessage = { viewModel.clearDeviceActionMessage() },
                            onRefreshLabels = { viewModel.refreshLabels() },
                            onRenameLabel = { oldName, newName -> viewModel.renameLabelAcrossThreads(oldName, newName) },
                            onDeleteLabel = { viewModel.deleteLabelAcrossThreads(it) },
                            onClearLabelActionMessage = { viewModel.clearLabelActionMessage() }
                        )
                    }
                    else -> {
                        state.pendingShare?.let { share ->
                            ShareTargetDialog(
                                share = share,
                                threads = state.threads,
                                onSelectNewSession = {
                                    viewModel.applyPendingShareToThread(NEW_SESSION_THREAD_ID)
                                },
                                onSelectThread = { targetId ->
                                    viewModel.applyPendingShareToThread(targetId)
                                },
                                onDismiss = { viewModel.dismissPendingShare() }
                            )
                        }
                        InboxScreen(
                            state = state,
                            onRefresh = { viewModel.refreshThreads() },
                            onDisconnect = { viewModel.disconnect() },
                            onOpenSettings = { showSettings = true },
                            onSearchChange = { viewModel.updateSearchQuery(it) },
                            onRemoveSearchHistory = { viewModel.removeSearchHistoryItem(it) },
                            onClearSearchHistory = { viewModel.clearSearchHistory() },
                            onFilterChange = { viewModel.updateFilter(it) },
                            onSelectThread = { viewModel.selectThread(it) },
                            onSelectPreviousSession = { viewModel.selectPreviousThread() },
                            onSelectNextSession = { viewModel.selectNextThread() },
                            onToggleStar = { viewModel.toggleStar(it) },
                            onToggleUnread = { viewModel.toggleUnread(it) },
                            onToggleArchive = { viewModel.toggleArchive(it) },
                            onTogglePin = { viewModel.togglePin(it) },
                            onRenameThread = { threadId, title -> viewModel.renameThread(threadId, title) },
                            onUpdateThreadNote = { threadId, note -> viewModel.updateThreadNote(threadId, note) },
                            onUpdateThreadSnooze = { threadId, snoozeUntil -> viewModel.updateThreadSnooze(threadId, snoozeUntil) },
                            onUpdateExecPolicy = { threadId, policy -> viewModel.updateExecPolicy(threadId, policy) },
                            onSelectLabel = { viewModel.selectLabel(it) },
                            onSelectWorkspace = { viewModel.selectWorkspace(it) },
                            onSelectAgent = { viewModel.selectAgent(it) },
                            onSortOrderChange = { viewModel.setSortOrder(it) },
                            onClearAllFilters = { viewModel.clearAllFilters() },
                            onUpdateThreadLabels = { threadId, labels -> viewModel.updateThreadLabels(threadId, labels) },
                            onBulkMarkRead = { viewModel.bulkMarkRead(it) },
                            onBulkArchive = { viewModel.bulkArchive(it) },
                            onListScroll = { index, offset -> viewModel.saveListScroll(index, offset) },
                            onExportThread = { threadId, includeThinking, includeTools, onExported ->
                                viewModel.exportThread(threadId, includeThinking, includeTools, onExported)
                            },
                            onClearError = {
                                viewModel.clearError()
                                playUpdateController.clearMessage()
                            },
                            onCheckUpdate = {
                                if (BuildConfig.ENABLE_SELF_UPDATE) {
                                    viewModel.checkForUpdate(silent = false)
                                } else {
                                    playUpdateController.checkForUpdate(silent = false)
                                }
                            },
                            onInstallUpdate = {
                                if (BuildConfig.ENABLE_SELF_UPDATE) {
                                    viewModel.installUpdate()
                                } else {
                                    playUpdateController.startOrCompleteUpdate()
                                }
                            },
                            onSendReply = { text, clearDraft -> viewModel.sendReply(text, clearDraft) },
                            onDraftChange = { threadId, text -> viewModel.updateDraft(threadId, text) },
                            onCancelRun = { viewModel.cancelActiveRun() },
                            onCancelQueueItem = { itemId -> viewModel.cancelQueueItem(itemId) },
                            onRewindMessage = { msgId, inclusive -> viewModel.rewindToMessage(msgId, inclusive) },
                            onReloadThread = { viewModel.refreshThreads() },
                            onLoadOlderMessages = { viewModel.loadOlderMessages() },
                            onLoadModels = { viewModel.loadModels(it) },
                            onOpenNewSession = { viewModel.openNewSession() },
                            onOpenNewSessionInPane = { slot -> viewModel.openNewSessionInPane(slot) },
                            onCancelNewSession = { viewModel.cancelNewSession() },
                            onCreateSession = { agent, prompt, ws, model, ctxLen, reasoning, execPolicy, clearDraft ->
                                viewModel.createNewSession(agent, prompt, ws, model, ctxLen, reasoning, execPolicy, clearDraft)
                            },
                            onUpdateShortcuts = { viewModel.updateReplyShortcuts(it) },
                            onUploadAttachment = { viewModel.uploadAttachment(it) },
                            onRemoveAttachment = { viewModel.removeAttachment(it) },
                            onBrowseWorkspaces = { viewModel.browseWorkspaces(it) },
                            onUpsertWorkspace = { path, alias, pinned, markUsed ->
                                viewModel.upsertSavedWorkspace(path, alias, pinned, markUsed)
                            },
                            onToggleWorkspacePin = { viewModel.toggleWorkspacePin(it) },
                            onRemoveWorkspace = { viewModel.removeSavedWorkspace(it) },
                            onConversationFontScaleChange = { viewModel.updateConversationFontScale(it) },
                            onInboxListFontScaleChange = { viewModel.updateInboxListFontScale(it) },
                            onAssignPane = { slot, threadId -> viewModel.assignSplitPane(slot, threadId) },
                            onFocusPane = { slot -> viewModel.focusSplitPane(slot) },
                            onClearPane = { slot -> viewModel.clearSplitPane(slot) },
                            onVisibleSplitPaneCountChange = { count -> viewModel.updateVisibleSplitPaneCount(count) },
                            onSendPaneReply = { threadId, text, clearDraft ->
                                viewModel.sendPaneReply(threadId, text, clearDraft)
                            },
                            onCancelPaneRun = { threadId -> viewModel.cancelPaneRun(threadId) },
                            onRewindPaneMessage = { threadId, msgId, inclusive ->
                                viewModel.rewindPaneMessage(threadId, msgId, inclusive)
                            },
                            onReloadPane = { threadId -> viewModel.loadPaneThread(threadId) },
                            onLoadOlderPaneMessages = { threadId -> viewModel.loadOlderPaneMessages(threadId) },
                            onUploadPaneAttachment = { threadId, uri ->
                                viewModel.uploadPaneAttachment(threadId, uri)
                            },
                            onRemovePaneAttachment = { threadId, path ->
                                viewModel.removePaneAttachment(threadId, path)
                            },
                            onCancelPaneQueueItem = { threadId, itemId ->
                                viewModel.cancelPaneQueueItem(threadId, itemId)
                            },
                            onCyclePaneThread = { slot, delta -> viewModel.cycleSplitPaneThread(slot, delta) }
                        )
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (!BuildConfig.ENABLE_SELF_UPDATE) {
            playUpdateController.onResume()
        }
        if (viewModel.uiState.value.auth != null) {
            viewModel.refreshThreads()
            viewModel.syncPreferencesFromServer()
            // 前面復帰時にコンテキスト使用量を1回だけ更新する（B65）
            viewModel.refreshContextUsage()
        }
    }

    override fun onDestroy() {
        if (::playUpdateController.isInitialized) {
            playUpdateController.destroy()
        }
        super.onDestroy()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIncomingIntent(intent)
    }

    override fun onStart() {
        super.onStart()
        AppForegroundTracker.isForeground = true
        // 前面にいる間は一覧を自動で追従させる（開き直さないと更新されない件）
        viewModel.startListAutoRefresh()
    }

    override fun onStop() {
        AppForegroundTracker.isForeground = false
        viewModel.stopListAutoRefresh()
        // B201: 実行中の run を残してアプリを離れる時は、完了通知(N1)が
        // 15分定期ワーカー待ちにならないよう2分の追いかけを1回積む。
        scheduleRunWatchFollowUpOnBackground()
        super.onStop()
    }

    private fun scheduleRunWatchFollowUpOnBackground() {
        val state = viewModel.uiState.value
        val active = isAnyRunActive(
            threadStatuses = state.threads.map { it.status },
            runStatusRunning = state.runStatus?.running,
            detailStatus = state.selectedDetail?.status
        )
        if (shouldScheduleFastFollowUpOnBackground(state.settings.notifyOnRunFinished, active)) {
            RunWatchScheduler.scheduleFastFollowUp(this, FAST_FOLLOW_UP_SECONDS)
        }
    }

    /** 設定（ON/OFF）を見て15分周期の実行監視ワーカーを同期する。 */
    private fun startRunWatch() {
        RunNotifications.ensureChannel(this)
        lifecycleScope.launch {
            var previousEnabled: Boolean? = null
            viewModel.uiState
                .filter { !it.isInitializing }
                .map { it.settings.notifyOnRunFinished }
                .distinctUntilChanged()
                .collect { enabled ->
                    // OFF→ON に戻した時は、OFF 中に終わった run を一斉通知しないよう
                    // 基準を作り直してからワーカーを再開する（B116）。
                    if (shouldRebaselineOnEnable(previousEnabled, enabled)) {
                        viewModel.rebaselineRunWatchWatermark()
                    }
                    previousEnabled = enabled
                    RunWatchScheduler.sync(this@MainActivity, enabled)
                    if (enabled) requestNotificationPermissionIfNeeded()
                }
        }
    }

    private fun requestNotificationPermissionIfNeeded() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        if (RunNotifications.canPost(this)) return
        notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    private fun handleIncomingIntent(intent: Intent?) {
        // B177: extra を消さないと Activity 再生成で同じ launch Intent が再配信され、
        // ユーザーが別スレッドへ移動済みでも通知タップ時のスレッドへ引き戻される。
        val threadId = consumeThreadIdExtra(
            read = { intent?.getStringExtra("thread_id") },
            clear = { intent?.removeExtra("thread_id") }
        )
        if (threadId != null) {
            viewModel.selectThread(threadId)
        }
        val incoming = extractIncomingShare(intent) ?: return
        viewModel.enqueueIncomingShare(incoming)
        intent?.action = null
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val state = viewModel.uiState.value
        val isShortcutContextActive =
            !state.isInitializing &&
                state.auth != null &&
                !isSettingsVisible &&
                state.pendingShare == null
        when (
            resolveGlobalShortcutKeyAction(
                keyCode = event.keyCode,
                isCtrlPressed = event.isCtrlPressed,
                isAltPressed = event.isAltPressed,
                isMetaPressed = event.isMetaPressed,
                isShiftPressed = event.isShiftPressed,
                action = event.action,
                repeatCount = event.repeatCount,
                isShortcutContextActive = isShortcutContextActive
            )
        ) {
            GlobalShortcutKeyAction.NEW_SESSION -> {
                if (state.settings.splitGridEnabled) {
                    // グリッドでは空きペインがあっても、フォーカス中の（押した）枠で開く
                    viewModel.openNewSessionInPane(state.activeSplitSlot)
                } else {
                    viewModel.openNewSession()
                }
                return true
            }
            GlobalShortcutKeyAction.CLOSE_ACTIVE -> {
                when {
                    state.settings.splitGridEnabled && state.pendingNewSessionSlot == state.activeSplitSlot -> {
                        viewModel.cancelNewSession()
                    }
                    state.settings.splitGridEnabled -> {
                        viewModel.clearSplitPane(state.activeSplitSlot)
                    }
                    state.selectedThreadId == NEW_SESSION_THREAD_ID -> {
                        viewModel.cancelNewSession()
                    }
                    state.selectedThreadId != null -> {
                        viewModel.selectThread(null)
                    }
                }
                return true
            }
            GlobalShortcutKeyAction.CONSUME_ONLY -> return true
            GlobalShortcutKeyAction.NONE -> Unit
        }
        return super.dispatchKeyEvent(event)
    }
}

internal enum class GlobalShortcutKeyAction {
    NONE,
    NEW_SESSION,
    CLOSE_ACTIVE,
    CONSUME_ONLY
}

internal fun resolveGlobalShortcutKeyAction(
    keyCode: Int,
    isCtrlPressed: Boolean,
    isAltPressed: Boolean,
    isMetaPressed: Boolean,
    isShiftPressed: Boolean,
    action: Int,
    repeatCount: Int,
    isShortcutContextActive: Boolean
): GlobalShortcutKeyAction {
    // IME が Ctrl+N / Ctrl+W を横取りする環境向けに Alt+N / Alt+W も併用可能にする
    val hasSingleSupportedModifier = (isCtrlPressed xor isAltPressed) && !isMetaPressed && !isShiftPressed
    if (!isShortcutContextActive || !hasSingleSupportedModifier) {
        return GlobalShortcutKeyAction.NONE
    }
    val targetAction = when (keyCode) {
        KeyEvent.KEYCODE_N -> GlobalShortcutKeyAction.NEW_SESSION
        KeyEvent.KEYCODE_W -> GlobalShortcutKeyAction.CLOSE_ACTIVE
        else -> return GlobalShortcutKeyAction.NONE
    }
    if (action == KeyEvent.ACTION_DOWN) {
        return if (repeatCount == 0) targetAction else GlobalShortcutKeyAction.CONSUME_ONLY
    }
    if (action == KeyEvent.ACTION_UP) {
        return GlobalShortcutKeyAction.CONSUME_ONLY
    }
    return GlobalShortcutKeyAction.NONE
}