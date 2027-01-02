package com.agentinbox.app.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.agentinbox.app.BuildConfig
import com.agentinbox.app.R
import com.agentinbox.app.IncomingShare
import com.agentinbox.app.mergeSharedDraft
import com.agentinbox.app.data.AppSettings
import com.agentinbox.app.data.AppStore
import com.agentinbox.app.data.addSearchHistoryEntry
import com.agentinbox.app.data.removeSearchHistoryEntry
import com.agentinbox.app.data.AppUpdater
import com.agentinbox.app.data.ThemeMode
import com.agentinbox.app.data.AppVersionInfo
import com.agentinbox.app.data.AuthConfig
import com.agentinbox.app.data.BridgeApiClient
import com.agentinbox.app.data.ApiException
import com.agentinbox.app.data.BridgeHealthResponse
import com.agentinbox.app.data.ModelOption
import com.agentinbox.app.data.normalizeAgentName
import com.agentinbox.app.data.EXEC_POLICY_YOLO
import com.agentinbox.app.data.normalizeExecPolicy
import com.agentinbox.app.data.QrPairPayload
import com.agentinbox.app.data.SearchIndexStats
import com.agentinbox.app.data.ThreadDetail
import com.agentinbox.app.data.ThreadExportResponse
import com.agentinbox.app.data.ThreadMessage
import com.agentinbox.app.data.ThreadStatePatch
import com.agentinbox.app.data.ThreadRunStatus
import com.agentinbox.app.data.ContextUsageResponse
import com.agentinbox.app.data.ReplyRoute
import com.agentinbox.app.data.ThreadQueueResponse
import com.agentinbox.app.data.resolveReplyRoute
import com.agentinbox.app.data.isRunActiveForThread
import com.agentinbox.app.data.shouldQueueAfterReplyConflict
import com.agentinbox.app.data.shouldKeepPolling
import com.agentinbox.app.data.replyPollDeadlineAfterObservation
import com.agentinbox.app.data.cancelTrackingPlan
import com.agentinbox.app.data.shouldResumeTrackingAfterQueueCancel
import com.agentinbox.app.data.ThreadStatsResponse
import com.agentinbox.app.data.ThreadSummary
import com.agentinbox.app.data.UnauthorizedException
import com.agentinbox.app.data.DeviceInfo
import com.agentinbox.app.data.LabelStat
import com.agentinbox.app.data.normalizeAgentKey
import com.agentinbox.app.data.ThreadSortOrder
import com.agentinbox.app.data.normalizeWorkspacePath
import com.agentinbox.app.data.sortThreads
import com.agentinbox.app.widget.InboxWidget
import android.net.Uri
import android.provider.OpenableColumns
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.SavedWorkspace
import com.agentinbox.app.data.UploadResponse
import com.agentinbox.app.data.UploadListResponse
import com.agentinbox.app.data.UserPreferencesPayload
import com.agentinbox.app.data.WorkspaceBrowseResponse
import com.agentinbox.app.data.defaultReplyShortcuts
import com.agentinbox.app.data.toSyncedWorkspace
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import com.agentinbox.app.notify.offlineBaseline
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import java.text.Normalizer

const val NEW_SESSION_THREAD_ID = "__new_session__"

/** 返信後のライブ追跡: 何秒間隔で状態を取りに行くか。 */
const val REPLY_POLL_INTERVAL_MS = 2500L
/** 返信後のライブ追跡を打ち切るまでの上限（実行中/キュー残を実測している間は都度延長する）。 */
const val REPLY_POLL_MAX_MINUTES = 60
/** 実行ログのうち画面に出す末尾行数。 */
const val RUN_TAIL_LINES = 8
/** 一覧のバックグラウンド自動更新間隔（前面にいる間だけ回す）。 */
const val LIST_POLL_INTERVAL_MS = 20_000L
/** 新規セッション作成後、実スレッドが一覧に現れるまで探し続ける上限。 */
const val NEW_SESSION_MATCH_MAX_MINUTES = 5

enum class InboxFilter { ALL, UNREAD, STARRED, ARCHIVED, PINNED, RUNNING, SNOOZED }

data class InboxUiState(
    val isInitializing: Boolean = true,
    val auth: AuthConfig? = null,
    val savedBaseUrl: String = "",
    val threads: List<ThreadSummary> = emptyList(),
    val selectedThreadId: String? = null,
    val selectedDetail: ThreadDetail? = null,
    val isLoadingList: Boolean = false,
    val isLoadingDetail: Boolean = false,
    val isPairing: Boolean = false,
    val searchQuery: String = "",
    val searchResults: List<ThreadSummary>? = null,
    val isSearching: Boolean = false,
    val searchHistory: List<String> = emptyList(),
    val threadStats: ThreadStatsResponse? = null,
    val filter: InboxFilter = InboxFilter.ALL,
    val errorMessage: String? = null,
    val availableUpdate: AppVersionInfo? = null,
    val isUpdating: Boolean = false,
    val updateError: String? = null,
    val isSendingReply: Boolean = false,
    val queue: ThreadQueueResponse? = null,
    val cancellingQueueItemId: String? = null,
    val isCancelling: Boolean = false,
    val isRewinding: Boolean = false,
    val runStatus: ThreadRunStatus? = null,
    val contextUsage: ContextUsageResponse? = null,
    val isCreatingSession: Boolean = false,
    val availableModels: Map<String, List<ModelOption>> = emptyMap(),
    val isLoadingModels: Boolean = false,
    val drafts: Map<String, String> = emptyMap(),
    val draftAttachments: Map<String, List<UploadResponse>> = emptyMap(),
    val isUploadingAttachment: Boolean = false,
    val workspaceBrowse: WorkspaceBrowseResponse? = null,
    val isLoadingWorkspaceBrowse: Boolean = false,
    val workspaceBrowseError: String? = null,
    val settings: AppSettings = AppSettings(),
    val isBulkUpdating: Boolean = false,
    val isExportingThread: Boolean = false,
    val bridgeHealth: BridgeHealthResponse? = null,
    val isLoadingBridgeHealth: Boolean = false,
    val isRebuildingSearchIndex: Boolean = false,
    val searchRebuildResultMessage: String? = null,
    val uploadList: UploadListResponse? = null,
    val isLoadingUploads: Boolean = false,
    val isCleaningUploads: Boolean = false,
    val deletingUploadFilename: String? = null,
    val uploadActionMessage: String? = null,
    val staleThreadsCount: Int? = null,
    val staleThreadIds: List<String> = emptyList(),
    val isCheckingStaleThreads: Boolean = false,
    val isArchivingStaleThreads: Boolean = false,
    val pendingShare: IncomingShare? = null,
    val pairedDevices: List<DeviceInfo> = emptyList(),
    val isLoadingDevices: Boolean = false,
    val revokingDeviceId: String? = null,
    val deviceActionMessage: String? = null,
    val isManagingLabels: Boolean = false,
    val labelActionMessage: String? = null,
    val availableLabels: List<LabelStat> = emptyList(),
    val selectedLabel: String? = null,
    val selectedWorkspace: String? = null,
    val selectedAgent: String? = null,
    val sortOrder: ThreadSortOrder = ThreadSortOrder.RECENT,
    val hasOlderMessages: Boolean = false,
    val isLoadingOlderMessages: Boolean = false,
    val totalMessageCount: Int = 0,
    // 一覧のスクロール位置（プロセス再起動をまたいだ復元用）。restored=true になって初めて適用する
    val listScrollIndex: Int = 0,
    val listScrollOffset: Int = 0,
    val listScrollRestored: Boolean = false,
    // ---- マルチセッショングリッド（スレッドIDキーの独立状態） ----
    val splitPanes: List<String> = emptyList(),
    val activeSplitSlot: Int = 0,
    val pendingNewSessionSlot: Int? = null,
    val creatingSplitSlots: Set<Int> = emptySet(),
    val paneDetails: Map<String, ThreadDetail> = emptyMap(),
    val paneLoading: Set<String> = emptySet(),
    val paneRunStatuses: Map<String, ThreadRunStatus> = emptyMap(),
    val paneQueues: Map<String, ThreadQueueResponse> = emptyMap(),
    val paneContext: Map<String, ContextUsageResponse> = emptyMap(),
    val paneSending: Set<String> = emptySet(),
    val paneCancelling: Set<String> = emptySet(),
    val paneRewinding: Set<String> = emptySet(),
    val paneHasOlder: Set<String> = emptySet(),
    val paneLoadingOlder: Set<String> = emptySet(),
    val paneUploading: Set<String> = emptySet(),
    val paneTotalMessages: Map<String, Int> = emptyMap(),
    val paneCancellingQueueItem: Map<String, String> = emptyMap()
) {
    fun pendingAttachmentsFor(threadId: String?): List<UploadResponse> {
        return threadId?.let { draftAttachments[it] }.orEmpty()
    }

    fun filteredThreads(): List<ThreadSummary> {
        val trimmed = searchQuery.trim()
        val useServerResults = trimmed.isNotEmpty() && searchResults != null
        val source = if (useServerResults) searchResults.orEmpty() else threads
        val terms = if (useServerResults || trimmed.isEmpty()) {
            emptyList()
        } else {
            Normalizer.normalize(trimmed, Normalizer.Form.NFKC)
                .lowercase()
                .split(Regex("\\s+"))
                .filter { it.isNotEmpty() }
        }
        val includeArchivedInAll = trimmed.isNotEmpty()
        return source.filter { t ->
            val isSnoozed = isThreadSnoozed(t.snoozeUntil)
            val matchFilter = when (filter) {
                InboxFilter.ALL -> includeArchivedInAll || (!t.archived && !isSnoozed)
                InboxFilter.UNREAD -> !t.archived && !isSnoozed && t.unread
                InboxFilter.STARRED -> !t.archived && t.starred
                InboxFilter.ARCHIVED -> t.archived
                InboxFilter.PINNED -> !t.archived && t.pinned
                InboxFilter.RUNNING -> !t.archived && t.status == "running"
                InboxFilter.SNOOZED -> !t.archived && isSnoozed
            }
            val matchQuery = if (terms.isEmpty()) {
                true
            } else {
                val haystack = Normalizer.normalize(
                    "${t.title} ${t.snippet} ${t.agent} ${t.workspace}",
                    Normalizer.Form.NFKC
                ).lowercase()
                terms.all { haystack.contains(it) }
            }
            val matchLabel = selectedLabel == null || t.labels.contains(selectedLabel)
            val matchWorkspace = selectedWorkspace == null || normalizeWorkspacePath(t.workspace) == selectedWorkspace
            val matchAgent = selectedAgent == null || normalizeAgentKey(t.agent) == selectedAgent
            matchFilter && matchLabel && matchWorkspace && matchAgent && matchQuery
        }.let { sortThreads(it, sortOrder) }
    }
}

internal fun resolveAdjacentThreadId(
    threads: List<ThreadSummary>,
    currentThreadId: String?,
    delta: Int
): String? {
    if (threads.isEmpty() || delta == 0) return null
    val currentIndex = currentThreadId?.let { id -> threads.indexOfFirst { it.id == id } } ?: -1
    if (currentIndex < 0) {
        return threads.firstOrNull()?.id
    }
    val targetIndex = currentIndex + delta
    if (targetIndex !in threads.indices) return null
    return threads[targetIndex].id
}

class InboxViewModel(application: Application) : AndroidViewModel(application) {
    private val store = AppStore(application)
    private val json = Json { ignoreUnknownKeys = true }

    private val _uiState = MutableStateFlow(InboxUiState())
    val uiState: StateFlow<InboxUiState> = _uiState.asStateFlow()
    private var replyPollJob: Job? = null
    private var panePollJob: Job? = null
    private var listPollJob: Job? = null
    private var draftSaveJob: Job? = null
    private var searchJob: Job? = null
    private var listScrollSaveJob: Job? = null
    private var lastThreadRestoreStarted = false
    // N1: 通知タップは認証（DataStore）の読み込みより先に届く。auth 未確立時の
    // 選択要求を捨てずに持ち、認証確立後に一度だけ適用する。
    private val notificationSelection = NotificationThreadSelection()

    init {
        // 前回の一覧スクロール位置を復元（プロセス終了で LazyListState が消える対策）
        viewModelScope.launch {
            val pos = runCatching { store.listScrollFlow.first() }.getOrNull()
            _uiState.update {
                it.copy(
                    listScrollIndex = pos?.first ?: 0,
                    listScrollOffset = pos?.second ?: 0,
                    listScrollRestored = true
                )
            }
        }
        viewModelScope.launch {
            val savedDrafts = store.draftsFlow.first()
            if (savedDrafts.isNotEmpty()) {
                _uiState.update { state ->
                    state.copy(drafts = savedDrafts + state.drafts)
                }
            }
        }
        viewModelScope.launch {
            store.searchHistoryFlow.collect { history ->
                _uiState.update { it.copy(searchHistory = history) }
            }
        }
        viewModelScope.launch {
            store.appSettingsFlow.collect { settings ->
                _uiState.update { it.copy(settings = settings) }
            }
        }
        viewModelScope.launch {
            store.savedBaseUrlFlow.collect { url ->
                _uiState.update { it.copy(savedBaseUrl = url) }
            }
        }
        viewModelScope.launch {
            store.cachedThreadsFlow.collect { cached ->
                _uiState.update { state ->
                    if (state.threads.isEmpty() && cached.isNotEmpty()) {
                        state.copy(threads = cached)
                    } else {
                        state
                    }
                }
            }
        }
        viewModelScope.launch {
            store.authFlow.collect { auth ->
                val wasNull = _uiState.value.auth == null
                _uiState.update { it.copy(isInitializing = false, auth = auth) }
                if (auth != null && wasNull) {
                    refreshThreads()
                    // N1: 認証確立前に届いていた通知タップを優先して開く
                    // （捨てると cold start の「タップでスレッドへ」が毎回失敗し、
                    //  restoreLastThread() が前回の別スレッドを開いてしまう）。
                    val pendingThread = notificationSelection.takePending()
                    if (pendingThread != null) {
                        selectThread(pendingThread)
                    } else {
                        restoreLastThread()
                    }
                    syncPreferencesFromServer()
                    loadModels("agy")
                    loadModels("hermes")
                    loadModels("opencode")
                    browseWorkspaces(null)
                    checkForUpdate(silent = true)
                    restoreSplitPanes()
                }
            }
        }
    }

    fun checkForUpdate(silent: Boolean = false) {
        if (!BuildConfig.ENABLE_SELF_UPDATE) return
        val baseUrl = _uiState.value.auth?.baseUrl ?: _uiState.value.savedBaseUrl
        if (baseUrl.isBlank()) return
        viewModelScope.launch {
            _uiState.update { it.copy(updateError = null) }
            runCatching {
                AppUpdater.checkForUpdate(baseUrl)
            }.onSuccess { info ->
                _uiState.update { it.copy(availableUpdate = info, updateError = null) }
                if (!silent && info == null) {
                    _uiState.update { it.copy(errorMessage = "Already up to date") }
                }
            }.onFailure { err ->
                val msg = err.message ?: "Update check failed"
                _uiState.update {
                    it.copy(
                        updateError = msg,
                        errorMessage = if (!silent) msg else it.errorMessage
                    )
                }
            }
        }
    }

    fun installUpdate() {
        if (!BuildConfig.ENABLE_SELF_UPDATE) return
        val baseUrl = _uiState.value.auth?.baseUrl ?: _uiState.value.savedBaseUrl
        val info = _uiState.value.availableUpdate ?: return
        if (baseUrl.isBlank() || _uiState.value.isUpdating) return
        viewModelScope.launch {
            _uiState.update { it.copy(isUpdating = true, updateError = null, errorMessage = null) }
            runCatching {
                val apkFile = AppUpdater.downloadApk(getApplication(), baseUrl, info)
                AppUpdater.launchInstaller(getApplication(), apkFile)
            }.onSuccess {
                _uiState.update { it.copy(isUpdating = false, updateError = null) }
            }.onFailure { err ->
                val msg = err.message ?: "Update install failed"
                _uiState.update {
                    it.copy(
                        isUpdating = false,
                        updateError = msg,
                        errorMessage = msg
                    )
                }
            }
        }
    }

    fun pairWithQrPayload(rawText: String) {
        val trimmed = rawText.trim()
        val parsed = runCatching {
            json.decodeFromString(QrPairPayload.serializer(), trimmed)
        }.getOrNull()
        if (parsed != null && parsed.host.isNotBlank() && parsed.token.isNotBlank()) {
            pairManual(parsed.host, parsed.token)
        } else {
            _uiState.update { it.copy(errorMessage = "Invalid QR payload") }
        }
    }

    fun pairManual(rawHost: String, pairToken: String) {
        if (rawHost.isBlank()) {
            _uiState.update { it.copy(errorMessage = "Host address is required") }
            return
        }
        viewModelScope.launch {
            _uiState.update { it.copy(isPairing = true, errorMessage = null) }
            val baseUrl = BridgeApiClient.normalizeBaseUrl(rawHost)
            runCatching {
                if (pairToken.isBlank()) {
                    BridgeApiClient.pairTailscale(baseUrl = baseUrl)
                } else {
                    BridgeApiClient.exchangePair(baseUrl = baseUrl, pairToken = pairToken)
                }
            }.onSuccess { res ->
                store.saveAuth(baseUrl = baseUrl, accessToken = res.accessToken)
                _uiState.update { it.copy(isPairing = false, errorMessage = null) }
                refreshThreads()
                checkForUpdate(silent = true)
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isPairing = false,
                        errorMessage = err.message ?: getApplication<Application>().getString(R.string.error_network)
                    )
                }
            }
        }
    }

    fun refreshThreads(silent: Boolean = false, refreshDetail: Boolean = true) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            if (!silent) {
                _uiState.update { it.copy(isLoadingList = true, errorMessage = null) }
            }
            runCatching {
                BridgeApiClient.getThreads(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    includeArchived = true,
                    limit = 150
                )
            }.onSuccess { res ->
                _uiState.update { it.copy(threads = res.items, isLoadingList = false) }
                store.saveCachedThreads(res.items)
                InboxWidget.refreshAll(getApplication())
            }.onFailure { err ->
                if (silent) {
                    // 自動更新の失敗は画面に出さない（次の周期で取り直す）
                    _uiState.update { it.copy(isLoadingList = false) }
                } else {
                    handleApiError(err, stopListLoading = true)
                }
            }
        }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.getThreadStats(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken
                )
            }.onSuccess { stats ->
                _uiState.update { it.copy(threadStats = stats) }
                store.saveCachedThreadStats(stats)
                InboxWidget.refreshAll(getApplication())
            }
        }
        refreshLabels()
        val currentId = _uiState.value.selectedThreadId
        // 返信ポーリング中に詳細を取り直すと楽観メッセージ/run状態が巻き戻るので触らない
        val pollingOwnsDetail = replyPollJob?.isActive == true
        if (
            refreshDetail &&
            !pollingOwnsDetail &&
            currentId != null &&
            currentId != NEW_SESSION_THREAD_ID &&
            !currentId.startsWith("pending-new-")
        ) {
            reloadSelectedThread(silent = true)
        }
    }

    /** 前面にいる間だけ一覧を静かに取り直す（開き直さないと更新されない問題の解消）。 */
    fun startListAutoRefresh() {
        if (listPollJob?.isActive == true) return
        listPollJob = viewModelScope.launch {
            while (true) {
                delay(LIST_POLL_INTERVAL_MS)
                if (_uiState.value.auth == null) continue
                if (_uiState.value.isCreatingSession) continue
                // 詳細は触らない（開いているスレッドのスクロール/読み込み済みページを巻き戻さない）
                refreshThreads(silent = true, refreshDetail = false)
            }
        }
    }

    fun stopListAutoRefresh() {
        listPollJob?.cancel()
        listPollJob = null
    }

    fun reloadSelectedThread(silent: Boolean = false) {
        val auth = _uiState.value.auth ?: return
        val threadId = _uiState.value.selectedThreadId ?: return
        if (threadId == NEW_SESSION_THREAD_ID || threadId.startsWith("pending-new-")) return
        viewModelScope.launch {
            if (!silent) {
                _uiState.update { it.copy(isLoadingDetail = true) }
            }
            runCatching {
                BridgeApiClient.getThreadDetail(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.onSuccess { detail ->
                if (_uiState.value.selectedThreadId == threadId) {
                    _uiState.update {
                        it.copy(
                            selectedDetail = detail,
                            isLoadingDetail = false,
                            hasOlderMessages = false,
                            isLoadingOlderMessages = false,
                            totalMessageCount = detail.messages.size
                        )
                    }
                }
            }.onFailure { err ->
                if (!silent) {
                    handleApiError(err, stopDetailLoading = true)
                }
            }
        }
    }

    fun loadModels(agent: String) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.availableModels.containsKey(agent)) return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoadingModels = true) }
            runCatching {
                BridgeApiClient.getModels(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    agent = agent
                )
            }.onSuccess { list ->
                _uiState.update { state ->
                    state.copy(
                        availableModels = state.availableModels + (agent to list),
                        isLoadingModels = false
                    )
                }
            }.onFailure {
                _uiState.update { it.copy(isLoadingModels = false) }
            }
        }
    }

    /**
     * 空きペインの「新規セッション」から開く。
     * そのスロットをアクティブにしておくので、作成完了時の selectThread(created.id) が
     * 同じスロットへ割り当てられ、グリッド表示に戻って新スレッドがそのペインに入る。
     */
    fun openNewSessionInPane(slot: Int) {
        val clamped = slot.coerceIn(0, MAX_SPLIT_PANES - 1)
        _uiState.update { it.copy(activeSplitSlot = clamped, pendingNewSessionSlot = clamped) }
        openNewSession(keepPendingSlot = true)
    }

    fun openNewSession(keepPendingSlot: Boolean = false) {
        replyPollJob?.cancel()
        val st0 = _uiState.value
        val defaultAgent = st0.settings.defaultAgent
        val targetSlot: Int? = if (st0.settings.splitGridEnabled) {
            if (keepPendingSlot && st0.pendingNewSessionSlot != null) {
                st0.pendingNewSessionSlot.coerceIn(0, MAX_SPLIT_PANES - 1)
            } else {
                paneSlotForListPick(
                    slots = st0.splitPanes,
                    activeSlot = st0.activeSplitSlot,
                    visibleCount = visibleSplitPaneCount(),
                    threadId = NEW_SESSION_THREAD_ID,
                    reservedSlots = st0.creatingSplitSlots
                )
            }
        } else {
            null
        }
        _uiState.update {
            it.copy(
                selectedThreadId = NEW_SESSION_THREAD_ID,
                selectedDetail = null,
                isLoadingDetail = false,
                errorMessage = null,
                activeSplitSlot = targetSlot ?: it.activeSplitSlot,
                pendingNewSessionSlot = targetSlot
            )
        }
        loadModels(defaultAgent)
        // 新規セッション画面のハーネス候補は bridge の有効エージェント一覧から作る
        loadBridgeHealth()
    }

    /**
     * 新規セッション画面から「戻る」＝入力をキャンセルして一覧へ戻る。
     * 下書き・添付を破棄し、永続化済みの下書きも消す（開き直しても残らない）。
     */
    fun cancelNewSession() {
        _uiState.update {
            it.copy(
                pendingNewSessionSlot = null,
                drafts = it.drafts - NEW_SESSION_THREAD_ID,
                draftAttachments = it.draftAttachments - NEW_SESSION_THREAD_ID
            )
        }
        draftSaveJob?.cancel()
        viewModelScope.launch { runCatching { store.saveDrafts(_uiState.value.drafts) } }
        val st = _uiState.value
        if (st.settings.splitGridEnabled) {
            // グリッド表示中はキャンセルで一覧へ落とさずグリッドへ戻す
            // （アクティブペインのスレッド→最初の非空スレッドの順で復帰先を選ぶ）
            val back = st.splitPanes.getOrNull(st.activeSplitSlot).orEmpty()
                .ifBlank { st.splitPanes.firstOrNull { it.isNotBlank() }.orEmpty() }
            if (back.isNotBlank()) {
                selectThread(back)
                return
            }
        }
        selectThread(null)
    }

    fun createNewSession(
        agent: String,
        prompt: String,
        workspace: String?,
        model: String? = null,
        contextLength: Int? = null,
        reasoningEffort: String? = null,
        execPolicy: String = EXEC_POLICY_YOLO,
        clearDraft: Boolean = true
    ) {
        val auth = _uiState.value.auth ?: return
        val attachments = if (clearDraft) _uiState.value.pendingAttachmentsFor(NEW_SESSION_THREAD_ID) else emptyList()
        val trimmed = prompt.trim()
        if ((trimmed.isEmpty() && attachments.isEmpty()) || _uiState.value.isCreatingSession) return

        val composed = if (attachments.isEmpty()) {
            trimmed
        } else {
            val attBlock = attachments.joinToString("\n") { "- ${it.path}" }
            if (trimmed.isEmpty()) "[Attachments]\n$attBlock" else "$trimmed\n\n[Attachments]\n$attBlock"
        }

        val existingIds = _uiState.value.threads.map { it.id }.toSet()
        val pendingId = "pending-new-${System.currentTimeMillis()}"
        val nowIso = java.time.Instant.now().toString()
        val titlePreview = trimmed.lineSequence().firstOrNull()?.take(48).orEmpty().ifBlank { "New Session" }
        val optimisticDetail = ThreadDetail(
            id = pendingId,
            agent = agent,
            externalId = pendingId,
            title = titlePreview,
            snippet = composed.take(120),
            status = "running",
            workspace = workspace?.trim().orEmpty(),
            updatedAt = nowIso,
            unread = false,
            starred = false,
            archived = false,
            labels = emptyList(),
            messageCount = 1,
            execPolicy = normalizeExecPolicy(execPolicy),
            messages = listOf(
                ThreadMessage(
                    id = "pending-msg-1",
                    role = "user",
                    content = composed,
                    toolName = null,
                    timestamp = nowIso
                )
            )
        )

        // ペインの「新規」から開いた時は、その枠が既存スレッドで埋まっていても
        // 他の空きペインへ逃がさず、押した枠に作る（explicit=true）。
        val explicitSplitSlot = _uiState.value.pendingNewSessionSlot?.takeIf { it in 0 until MAX_SPLIT_PANES }
        val reservedSplitSlot: Int? = if (_uiState.value.settings.splitGridEnabled) {
            val st0 = _uiState.value
            explicitSplitSlot ?: paneSlotForListPick(
                slots = st0.splitPanes,
                activeSlot = st0.activeSplitSlot,
                visibleCount = visibleSplitPaneCount(),
                threadId = pendingId,
                reservedSlots = st0.creatingSplitSlots
            )
        } else {
            null
        }

        replyPollJob?.cancel()
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    isCreatingSession = true,
                    selectedThreadId = pendingId,
                    selectedDetail = optimisticDetail,
                    isLoadingDetail = false,
                    errorMessage = null,
                    pendingNewSessionSlot = null,
                    activeSplitSlot = reservedSplitSlot ?: it.activeSplitSlot,
                    creatingSplitSlots = if (reservedSplitSlot != null) {
                        it.creatingSplitSlots + reservedSplitSlot
                    } else {
                        it.creatingSplitSlots
                    }
                )
            }
            runCatching {
                BridgeApiClient.createThread(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    agent = agent,
                    prompt = composed,
                    workspace = workspace,
                    model = model,
                    contextLength = contextLength,
                    reasoningEffort = reasoningEffort,
                    execPolicy = normalizeExecPolicy(execPolicy)
                )
            }.onSuccess {
                workspace?.trim()?.takeIf { it.isNotEmpty() }?.let { recordWorkspaceUsed(it) }
                // 次回の新規セッションはこのハーネスを既定にする
                if (agent != _uiState.value.settings.defaultAgent) {
                    updateDefaultAgent(agent)
                }
                _uiState.update { state ->
                    state.copy(
                        isCreatingSession = false,
                        drafts = if (clearDraft) state.drafts - NEW_SESSION_THREAD_ID else state.drafts,
                        draftAttachments = if (clearDraft) state.draftAttachments - NEW_SESSION_THREAD_ID else state.draftAttachments
                    )
                }
                if (clearDraft) {
                    draftSaveJob?.cancel()
                    store.saveDrafts(_uiState.value.drafts)
                }
                // 早めに実スレッドへ差し替えつつ、現れない間は諦めずに追い続ける
                viewModelScope.launch {
                    try {
                        val delays = longArrayOf(300L, 500L, 700L, 1000L, 1200L)
                        val deadline = System.currentTimeMillis() + NEW_SESSION_MATCH_MAX_MINUTES * 60_000L
                        var attempt = 0
                        while (System.currentTimeMillis() < deadline) {
                            delay(if (attempt < delays.size) delays[attempt] else 2500L)
                            attempt += 1
                            val currentAuth = _uiState.value.auth ?: return@launch
                            val res = runCatching {
                                BridgeApiClient.getThreads(
                                    baseUrl = currentAuth.baseUrl,
                                    accessToken = currentAuth.accessToken,
                                    includeArchived = true,
                                    limit = 150
                                )
                            }.getOrNull() ?: continue

                            _uiState.update { it.copy(threads = res.items) }
                            store.saveCachedThreads(res.items)
                            InboxWidget.refreshAll(getApplication())

                            val created = res.items.firstOrNull { it.agent == agent && it.id !in existingIds }
                            if (created != null) {
                                val stNow = _uiState.value
                                if (stNow.settings.splitGridEnabled) {
                                    // マルチセッション時は待ち中に他ペインへフォーカスが移っていても
                                    // 予約スロットへ割り当てて確実にアクティブにする
                                    val otherReserved = if (reservedSplitSlot != null) {
                                        stNow.creatingSplitSlots - reservedSplitSlot
                                    } else {
                                        stNow.creatingSplitSlots
                                    }
                                    val targetSlot = resolveNewSessionSplitSlot(
                                        slots = stNow.splitPanes,
                                        reservedSlot = reservedSplitSlot,
                                        activeSlot = stNow.activeSplitSlot,
                                        visibleCount = maxOf(
                                            visibleSplitPaneCount(),
                                            (reservedSplitSlot ?: -1) + 1
                                        ),
                                        threadId = created.id,
                                        reservedSlots = otherReserved,
                                        forceReserved = explicitSplitSlot != null
                                    )
                                    if (reservedSplitSlot != null) {
                                        _uiState.update { st ->
                                            st.copy(creatingSplitSlots = st.creatingSplitSlots - reservedSplitSlot)
                                        }
                                    }
                                    assignSplitPane(targetSlot, created.id)
                                } else if (stNow.selectedThreadId == pendingId) {
                                    selectThread(created.id)
                                    startReplyPolling(created.id, 0)
                                } else {
                                    // 既に別画面へ移っていたら一覧だけ最新化して終わる
                                    refreshThreads()
                                }
                                return@launch
                            }
                        }
                    } finally {
                        if (reservedSplitSlot != null) {
                            _uiState.update { st ->
                                st.copy(creatingSplitSlots = st.creatingSplitSlots - reservedSplitSlot)
                            }
                        }
                    }
                }
            }.onFailure { err ->
                _uiState.update { state ->
                    state.copy(
                        isCreatingSession = false,
                        creatingSplitSlots = if (reservedSplitSlot != null) {
                            state.creatingSplitSlots - reservedSplitSlot
                        } else {
                            state.creatingSplitSlots
                        },
                        pendingNewSessionSlot = if (state.settings.splitGridEnabled && reservedSplitSlot != null) {
                            reservedSplitSlot
                        } else {
                            state.pendingNewSessionSlot
                        },
                        selectedThreadId = if (state.selectedThreadId == pendingId) NEW_SESSION_THREAD_ID else state.selectedThreadId,
                        selectedDetail = if (state.selectedDetail?.id == pendingId) null else state.selectedDetail
                    )
                }
                handleApiError(err)
            }
        }
    }

    /**
     * アプリ起動時に、最後に開いていたスレッドへ戻す（プロセス終了で選択が消える対策）。
     * 一覧がキャッシュ→サーバの順に埋まるのを最大15秒待ってから判定する。
     */
    private fun restoreLastThread() {
        if (lastThreadRestoreStarted) return
        lastThreadRestoreStarted = true
        if (_uiState.value.settings.splitGridEnabled) return
        viewModelScope.launch {
            val lastId = runCatching { store.lastThreadIdFlow.first() }.getOrNull() ?: return@launch
            if (lastId == NEW_SESSION_THREAD_ID || lastId.startsWith("pending-new-")) return@launch
            val appears = withTimeoutOrNull(15_000) {
                _uiState.map { st -> st.threads.any { it.id == lastId && !it.archived } }.first { it }
            } ?: false
            if (!appears) return@launch
            // 待っている間にユーザーが別スレッドを開いていたら邪魔しない
            if (_uiState.value.selectedThreadId != null) return@launch
            if (_uiState.value.auth == null) return@launch
            selectThread(lastId)
        }
    }

    /** 一覧のスクロール位置を保存（UI側でデバウンス済み）。 */
    fun saveListScroll(index: Int, offset: Int) {
        listScrollSaveJob?.cancel()
        listScrollSaveJob = viewModelScope.launch {
            runCatching { store.saveListScroll(index, offset) }
        }
    }

    fun selectThread(threadId: String?) {
        replyPollJob?.cancel()
        if (threadId == null) {
            // 一覧へ戻る＝保留中の通知タップは破棄する（順序が逆のタップを後から開かない）
            notificationSelection.clear()
            viewModelScope.launch { runCatching { store.saveLastThreadId(null) } }
            _uiState.update {
                it.copy(
                    selectedThreadId = null,
                    selectedDetail = null,
                    runStatus = null,
                    contextUsage = null,
                    queue = null,
                    hasOlderMessages = false,
                    isLoadingOlderMessages = false,
                    totalMessageCount = 0
                )
            }
            // 一覧に戻った時点で最新化する（開き直さないと古いまま問題の解消）
            refreshThreads()
            return
        }
        // N1: cold start では通知タップがここの時点で auth=null になる
        // （DataStore 由来の authFlow は非同期）。捨てずに保留し、認証確立後に開き直す。
        val auth = _uiState.value.auth
        if (auth == null) {
            notificationSelection.hold(threadId)
            return
        }
        // 分割グリッド表示中は、一覧タップと同じ規則でペインに割り当てる
        // （通知タップ・ウィジェットの行タップ・外部intentから開いた場合も同様）。
        // 空きペインがあればそちらへ入れ、見ているアクティブなセッションは潰さない。
        if (_uiState.value.settings.splitGridEnabled) {
            val st0 = _uiState.value
            val slot = paneSlotForListPick(
                slots = st0.splitPanes,
                activeSlot = st0.activeSplitSlot,
                visibleCount = visibleSplitPaneCount(),
                threadId = threadId,
                reservedSlots = st0.creatingSplitSlots
            )
            assignSplitPane(slot, threadId)
            return
        }
        if (threadId != NEW_SESSION_THREAD_ID && !threadId.startsWith("pending-new-")) {
            // 次回起動時の再開位置として記憶（一覧に戻れば null でクリアされる）
            viewModelScope.launch { runCatching { store.saveLastThreadId(threadId) } }
        }
        val existingSummary = _uiState.value.threads.find { it.id == threadId }
            ?: _uiState.value.searchResults?.find { it.id == threadId }
        _uiState.update {
            it.copy(
                selectedThreadId = threadId,
                isLoadingDetail = true,
                queue = null,
                // 別スレッドの実行状態（経過時間・実行カード・停止対象）を持ち越さない
                runStatus = null,
                // 別スレッドの使用量を出したままにしない（取得できるまでピルは非表示）
                contextUsage = null,
                hasOlderMessages = false,
                isLoadingOlderMessages = false,
                totalMessageCount = 0
            )
        }
        viewModelScope.launch {
            if (existingSummary != null && existingSummary.messageCount > MESSAGE_PAGE_SIZE) {
                val pageResult = runCatching {
                    BridgeApiClient.getThreadMessages(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        limit = MESSAGE_PAGE_SIZE,
                        offset = 0,
                        order = "desc"
                    )
                }.getOrNull()
                if (pageResult != null) {
                    val detail = existingSummary.toThreadDetail(pageResult.items.asReversed())
                    _uiState.update {
                        it.copy(
                            selectedDetail = detail,
                            isLoadingDetail = false,
                            hasOlderMessages = pageResult.hasMore,
                            isLoadingOlderMessages = false,
                            totalMessageCount = pageResult.total
                        )
                    }
                    if (detail.unread) {
                        applyStatePatch(threadId, ThreadStatePatch(unread = false))
                    }
                    startRunTrackingIfNeeded(detail)
                    return@launch
                }
            }
            runCatching {
                BridgeApiClient.getThreadDetail(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.onSuccess { detail ->
                _uiState.update {
                    it.copy(
                        selectedDetail = detail,
                        isLoadingDetail = false,
                        hasOlderMessages = false,
                        isLoadingOlderMessages = false,
                        totalMessageCount = detail.messages.size
                    )
                }
                if (detail.unread) {
                    applyStatePatch(threadId, ThreadStatePatch(unread = false))
                }
                startRunTrackingIfNeeded(detail)
            }.onFailure { err ->
                handleApiError(err, stopDetailLoading = true)
            }
        }
    }

    fun loadOlderMessages() {
        val state = _uiState.value
        val auth = state.auth ?: return
        val detail = state.selectedDetail ?: return
        if (state.isLoadingOlderMessages || !state.hasOlderMessages) return
        val threadId = detail.id
        val currentOffset = detail.messages.size
        _uiState.update { it.copy(isLoadingOlderMessages = true) }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.getThreadMessages(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    limit = MESSAGE_PAGE_SIZE,
                    offset = currentOffset,
                    order = "desc"
                )
            }.onSuccess { resp ->
                _uiState.update { current ->
                    val curDetail = current.selectedDetail
                    if (curDetail == null || curDetail.id != threadId) {
                        current.copy(isLoadingOlderMessages = false)
                    } else {
                        val merged = mergeOlderMessages(curDetail.messages, resp.items)
                        current.copy(
                            selectedDetail = curDetail.copy(messages = merged),
                            hasOlderMessages = resp.hasMore,
                            totalMessageCount = resp.total,
                            isLoadingOlderMessages = false
                        )
                    }
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoadingOlderMessages = false) }
                handleApiError(err)
            }
        }
    }

    fun selectPreviousThread() {
        val state = _uiState.value
        val targetId = resolveAdjacentThreadId(
            threads = state.filteredThreads(),
            currentThreadId = state.selectedThreadId,
            delta = -1
        ) ?: return
        selectThread(targetId)
    }

    fun selectNextThread() {
        val state = _uiState.value
        val targetId = resolveAdjacentThreadId(
            threads = state.filteredThreads(),
            currentThreadId = state.selectedThreadId,
            delta = 1
        ) ?: return
        selectThread(targetId)
    }

    fun toggleStar(thread: ThreadSummary) {
        applyStatePatch(thread.id, ThreadStatePatch(starred = !thread.starred))
    }

    fun toggleUnread(thread: ThreadSummary) {
        applyStatePatch(thread.id, ThreadStatePatch(unread = !thread.unread))
    }

    fun toggleArchive(thread: ThreadSummary) {
        applyStatePatch(thread.id, ThreadStatePatch(archived = !thread.archived))
    }

    fun togglePin(thread: ThreadSummary) {
        applyStatePatch(thread.id, ThreadStatePatch(pinned = !thread.pinned))
    }

    fun renameThread(threadId: String, newTitle: String) {
        applyStatePatch(threadId, ThreadStatePatch(customTitle = newTitle.trim()))
    }

    fun updateThreadNote(threadId: String, note: String) {
        applyStatePatch(threadId, ThreadStatePatch(note = note.trim()))
    }

    fun updateThreadSnooze(threadId: String, snoozeUntil: String) {
        applyStatePatch(threadId, ThreadStatePatch(snoozeUntil = snoozeUntil.trim()))
    }

    /** 実行権限ポリシーを PATCH /state で即時保存する。 */
    fun updateExecPolicy(threadId: String, policy: String) {
        applyStatePatch(threadId, ThreadStatePatch(execPolicy = normalizeExecPolicy(policy)))
    }

    fun refreshLabels() {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.listLabels(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken
                )
            }.onSuccess { res ->
                _uiState.update { state ->
                    val stillExists = state.selectedLabel != null &&
                        res.labels.any { it.name == state.selectedLabel }
                    state.copy(
                        availableLabels = res.labels,
                        selectedLabel = if (stillExists) state.selectedLabel else null
                    )
                }
            }
        }
    }

    fun selectLabel(label: String?) {
        _uiState.update { state ->
            val next = if (label != null && state.selectedLabel == label) null else label
            state.copy(selectedLabel = next)
        }
    }

    fun renameLabelAcrossThreads(oldName: String, newName: String) {
        val auth = _uiState.value.auth ?: return
        val oldClean = oldName.trim()
        val newClean = newName.trim()
        if (oldClean.isEmpty() || newClean.isEmpty() || oldClean == newClean) return
        viewModelScope.launch {
            _uiState.update { it.copy(isManagingLabels = true, labelActionMessage = null) }
            runCatching {
                BridgeApiClient.renameLabel(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    oldName = oldClean,
                    newName = newClean
                )
            }.onSuccess { res ->
                val msg = getApplication<Application>().getString(
                    R.string.labels_renamed_message,
                    res.oldName,
                    res.newName,
                    res.updatedCount
                )
                _uiState.update { state ->
                    state.copy(
                        isManagingLabels = false,
                        labelActionMessage = msg,
                        selectedLabel = if (state.selectedLabel == res.oldName) res.newName else state.selectedLabel
                    )
                }
                refreshThreads()
            }.onFailure { err ->
                _uiState.update { it.copy(isManagingLabels = false) }
                handleApiError(err)
            }
        }
    }

    fun deleteLabelAcrossThreads(label: String) {
        val auth = _uiState.value.auth ?: return
        val clean = label.trim()
        if (clean.isEmpty()) return
        viewModelScope.launch {
            _uiState.update { it.copy(isManagingLabels = true, labelActionMessage = null) }
            runCatching {
                BridgeApiClient.deleteLabel(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    label = clean
                )
            }.onSuccess { res ->
                val msg = getApplication<Application>().getString(
                    R.string.labels_deleted_message,
                    res.name,
                    res.updatedCount
                )
                _uiState.update { state ->
                    state.copy(
                        isManagingLabels = false,
                        labelActionMessage = msg,
                        selectedLabel = if (state.selectedLabel == res.name) null else state.selectedLabel
                    )
                }
                refreshThreads()
            }.onFailure { err ->
                _uiState.update { it.copy(isManagingLabels = false) }
                handleApiError(err)
            }
        }
    }

    fun clearLabelActionMessage() {
        _uiState.update { it.copy(labelActionMessage = null) }
    }

    fun selectWorkspace(workspacePath: String?) {
        val normalized = workspacePath?.let { normalizeWorkspacePath(it) }?.ifEmpty { null }
        _uiState.update { state ->
            val next = if (normalized != null && state.selectedWorkspace == normalized) null else normalized
            state.copy(selectedWorkspace = next)
        }
    }

    fun setSortOrder(order: ThreadSortOrder) {
        _uiState.update { it.copy(sortOrder = order) }
    }

    fun clearAllFilters() {
        searchJob?.cancel()
        _uiState.update {
            it.copy(
                searchQuery = "",
                searchResults = null,
                isSearching = false,
                filter = InboxFilter.ALL,
                selectedLabel = null,
                selectedWorkspace = null,
                selectedAgent = null
            )
        }
    }

    fun selectAgent(agent: String?) {
        val normalized = agent?.let { normalizeAgentKey(it) }?.ifEmpty { null }
        _uiState.update { state ->
            val next = if (normalized != null && state.selectedAgent == normalized) null else normalized
            state.copy(selectedAgent = next)
        }
    }

    fun updateThreadLabels(threadId: String, labels: List<String>) {
        val cleaned = labels.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.patchThreadState(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    patch = ThreadStatePatch(labels = cleaned)
                )
            }.onSuccess { updated ->
                val newList = _uiState.value.threads
                    .map { if (it.id == updated.id) updated else it }
                    .sortedWith(compareByDescending<ThreadSummary> { it.pinned }.thenByDescending { it.updatedAt })
                val newDetail = _uiState.value.selectedDetail?.let { d ->
                    if (d.id == updated.id) d.copy(labels = updated.labels) else d
                }
                _uiState.update { it.copy(threads = newList, selectedDetail = newDetail) }
                store.saveCachedThreads(newList)
                refreshLabels()
            }.onFailure { err ->
                handleApiError(err)
            }
        }
    }

    fun updateDraft(threadId: String, text: String) {
        if (threadId.isBlank()) return
        _uiState.update { state ->
            val next = if (text.isEmpty()) {
                state.drafts - threadId
            } else {
                state.drafts + (threadId to text)
            }
            state.copy(drafts = next)
        }
        draftSaveJob?.cancel()
        draftSaveJob = viewModelScope.launch {
            delay(150)
            store.saveDrafts(_uiState.value.drafts)
        }
    }

    fun sendReply(message: String, clearDraft: Boolean = true) {
        val auth = _uiState.value.auth ?: return
        val detail = _uiState.value.selectedDetail ?: return
        if (detail.id.startsWith("pending-new-")) return
        val attachments = if (clearDraft) _uiState.value.pendingAttachmentsFor(detail.id) else emptyList()
        val trimmed = message.trim()
        if ((trimmed.isEmpty() && attachments.isEmpty()) || _uiState.value.isSendingReply) return

        val composed = if (attachments.isEmpty()) {
            trimmed
        } else {
            val attBlock = attachments.joinToString("\n") { "- ${it.path}" }
            if (trimmed.isEmpty()) "[Attachments]\n$attBlock" else "$trimmed\n\n[Attachments]\n$attBlock"
        }

        val threadId = detail.id
        val prevCount = detail.messages.size

        // 実行中の送信はキューに積む（多重 dispatch を避ける。B53）
        // 別スレッドの runStatus（切替直後に残ることがある）を実行中と誤認しない
        val isRunActive = isRunActiveForThread(
            detailStatus = detail.status,
            runStatus = _uiState.value.runStatus,
            threadId = threadId
        )
        if (resolveReplyRoute(isRunActive) == ReplyRoute.ENQUEUE) {
            enqueueReply(
                auth = auth,
                threadId = threadId,
                composed = composed,
                detail = detail,
                clearDraft = clearDraft
            )
            return
        }

        viewModelScope.launch {
            _uiState.update { it.copy(isSendingReply = true, errorMessage = null) }
            runCatching {
                BridgeApiClient.sendReply(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    message = composed
                )
            }.onSuccess { res ->
                val optimistic = ThreadMessage(
                    id = "local-${System.currentTimeMillis()}",
                    role = "user",
                    content = composed,
                    toolName = null,
                    timestamp = res.queuedAt
                )
                _uiState.update { state ->
                    val updatedDetail = state.selectedDetail?.let { d ->
                        if (d.id == threadId) {
                            d.copy(
                                status = "running",
                                messages = d.messages + optimistic
                            )
                        } else d
                    }
                    val updatedList = state.threads.map { t ->
                        if (t.id == threadId) t.copy(status = "running") else t
                    }
                    state.copy(
                        isSendingReply = false,
                        drafts = if (clearDraft) state.drafts - threadId else state.drafts,
                        draftAttachments = if (clearDraft) state.draftAttachments - threadId else state.draftAttachments,
                        selectedDetail = updatedDetail,
                        threads = updatedList,
                        queue = null,
                        // 最初のポーリングを待たずに経過時間カウントを始める
                        runStatus = ThreadRunStatus(
                            threadId = threadId,
                            agent = detail.agent,
                            running = true,
                            startedAt = res.queuedAt,
                            tail = emptyList()
                        )
                    )
                }
                if (clearDraft) {
                    draftSaveJob?.cancel()
                    store.saveDrafts(_uiState.value.drafts)
                }
                startReplyPolling(threadId, prevCount)
            }.onFailure { err ->
                // 端末の実行中判定が古いだけなら、指示を捨てずにキューへ回す（B107）。
                // bridge は二重 dispatch 防止のため /reply を 409 で拒否する。
                if (err is ApiException && shouldQueueAfterReplyConflict(err.code)) {
                    enqueueReply(
                        auth = auth,
                        threadId = threadId,
                        composed = composed,
                        detail = detail,
                        clearDraft = clearDraft
                    )
                } else {
                    _uiState.update { it.copy(isSendingReply = false) }
                    handleApiError(err)
                }
            }
        }
    }

    /** 実行中 run の後ろに積む。積んだ本文はまだメッセージではないのでキュー一覧に出す。 */
    private fun enqueueReply(
        auth: AuthConfig?,
        threadId: String,
        composed: String,
        detail: ThreadDetail,
        clearDraft: Boolean
    ) {
        if (auth == null) return
        val prevCount = detail.messages.size
        viewModelScope.launch {
            _uiState.update { it.copy(isSendingReply = true, errorMessage = null) }
            runCatching {
                BridgeApiClient.enqueueReply(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    message = composed
                )
            }.onSuccess { res ->
                val queue = runCatching {
                    BridgeApiClient.getThreadQueue(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId
                    )
                }.getOrNull()
                // 空いていた場合は bridge が即時 dispatch するので、通常送信と同じ見た目にする
                val dispatched = res.status == "dispatched"
                val optimistic = if (dispatched) {
                    ThreadMessage(
                        id = "local-${System.currentTimeMillis()}",
                        role = "user",
                        content = composed,
                        toolName = null,
                        timestamp = ""
                    )
                } else null
                _uiState.update { state ->
                    val updatedDetail = state.selectedDetail?.let { d ->
                        if (d.id == threadId) {
                            d.copy(
                                status = "running",
                                messages = if (optimistic != null) d.messages + optimistic else d.messages
                            )
                        } else d
                    }
                    state.copy(
                        isSendingReply = false,
                        drafts = if (clearDraft) state.drafts - threadId else state.drafts,
                        draftAttachments = if (clearDraft) state.draftAttachments - threadId else state.draftAttachments,
                        selectedDetail = updatedDetail,
                        threads = state.threads.map { t ->
                            if (t.id == threadId) t.copy(status = "running") else t
                        },
                        queue = queue ?: state.queue,
                        runStatus = if (dispatched) {
                            ThreadRunStatus(
                                threadId = threadId,
                                agent = detail.agent,
                                running = true,
                                startedAt = queue?.items?.firstOrNull()?.createdAt ?: "",
                                tail = emptyList()
                            )
                        } else state.runStatus
                    )
                }
                if (clearDraft) {
                    draftSaveJob?.cancel()
                    store.saveDrafts(_uiState.value.drafts)
                }
                // アプリ外で始まった run でも、積んだ以上は終了まで追跡する
                startReplyPolling(threadId, prevCount)
            }.onFailure { err ->
                _uiState.update { it.copy(isSendingReply = false) }
                handleApiError(err)
            }
        }
    }

    /** キューから1件取り消す（実行中 run には影響しない）。 */
    fun cancelQueueItem(itemId: String) {
        val auth = _uiState.value.auth ?: return
        val threadId = _uiState.value.selectedThreadId ?: return
        if (_uiState.value.cancellingQueueItemId != null) return
        val initialMessageCount = _uiState.value.selectedDetail?.messages?.size ?: 0
        viewModelScope.launch {
            _uiState.update { it.copy(cancellingQueueItemId = itemId, errorMessage = null) }
            runCatching {
                BridgeApiClient.deleteQueueItem(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    itemId = itemId
                )
            }.onSuccess { res ->
                if (shouldResumeTrackingAfterQueueCancel(res.removed)) {
                    // B188: bridge は既に dispatch 決定済みの項目（B76）に removed=false /
                    // not_found を返す＝指示はもう走っている。ローカルのキューから黙って
                    // 消して「取り消せた」と見せると、走っている run の進捗・停止・完了が
                    // 画面に出ない（B115 と同じ穴）。実行中表示に戻し、キューを取り直して
                    // ライブ追跡を始める。
                    _uiState.update { state ->
                        state.copy(
                            cancellingQueueItemId = null,
                            selectedDetail = state.selectedDetail?.let { d ->
                                if (d.id == threadId) d.copy(status = "running") else d
                            },
                            threads = state.threads.map { t ->
                                if (t.id == threadId) t.copy(status = "running") else t
                            }
                        )
                    }
                    refreshQueue(threadId)
                    startReplyPolling(threadId, initialMessageCount)
                    return@onSuccess
                }
                _uiState.update { state ->
                    val current = state.queue
                    val remaining = current?.items?.filterNot { it.id == itemId } ?: emptyList()
                    state.copy(
                        cancellingQueueItemId = null,
                        queue = current?.copy(items = remaining, total = remaining.size)
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(cancellingQueueItemId = null) }
                handleApiError(err)
            }
        }
    }

    /**
     * コンテキスト使用量を取り直す（表示専用。失敗しても画面は壊さず、古い値を残す）。
     * 呼ぶのは「スレッドを開いた時 / 返信完了時 / cancel 成功直後 / run の running→false 遷移 / 前面復帰」だけ。
     */
    private fun refreshContextUsage(threadId: String) {
        val auth = _uiState.value.auth ?: return
        if (threadId.startsWith("pending-new-") || threadId == NEW_SESSION_THREAD_ID) return
        viewModelScope.launch {
            val usage = runCatching {
                BridgeApiClient.getThreadContext(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull() ?: return@launch
            if (_uiState.value.selectedThreadId != threadId) return@launch
            _uiState.update { it.copy(contextUsage = usage) }
        }
    }

    /** アプリ前面復帰時に、開いているスレッドの使用量を1回だけ更新する。 */
    fun refreshContextUsage() {
        val threadId = _uiState.value.selectedThreadId ?: return
        refreshContextUsage(threadId)
    }

    /** キューの残件数を取り直す（スレッドを開いた時・ポーリング外の更新用）。 */
    private fun refreshQueue(threadId: String) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            val queue = runCatching {
                BridgeApiClient.getThreadQueue(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull() ?: return@launch
            if (_uiState.value.selectedThreadId != threadId) return@launch
            _uiState.update { it.copy(queue = queue) }
        }
    }

    fun uploadAttachment(uri: Uri) {
        val auth = _uiState.value.auth ?: return
        val threadId = _uiState.value.selectedThreadId ?: return
        if (_uiState.value.isUploadingAttachment) return
        viewModelScope.launch {
            _uiState.update { it.copy(isUploadingAttachment = true, errorMessage = null) }
            runCatching {
                val resolver = getApplication<Application>().contentResolver
                val mime = resolver.getType(uri) ?: "application/octet-stream"
                var filename = "upload.bin"
                resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                    if (cursor.moveToFirst()) {
                        val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        if (idx >= 0) {
                            val name = cursor.getString(idx)
                            if (!name.isNullOrBlank()) filename = name
                        }
                    }
                }
                val bytes = withContext(Dispatchers.IO) {
                    resolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalStateException("Cannot read selected file")
                }
                if (bytes.size > 20 * 1024 * 1024) {
                    throw IllegalArgumentException("File exceeds 20MB limit")
                }
                BridgeApiClient.uploadFile(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    filename = filename,
                    mimeType = mime,
                    bytes = bytes
                )
            }.onSuccess { uploaded ->
                _uiState.update { state ->
                    val current = state.draftAttachments[threadId].orEmpty()
                    state.copy(
                        isUploadingAttachment = false,
                        draftAttachments = state.draftAttachments + (threadId to (current + uploaded))
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isUploadingAttachment = false) }
                handleApiError(err)
            }
        }
    }

    fun removeAttachment(path: String) {
        val threadId = _uiState.value.selectedThreadId ?: return
        _uiState.update { state ->
            val updated = state.draftAttachments[threadId].orEmpty().filterNot { it.path == path }
            val nextMap = if (updated.isEmpty()) {
                state.draftAttachments - threadId
            } else {
                state.draftAttachments + (threadId to updated)
            }
            state.copy(draftAttachments = nextMap)
        }
    }

    fun clearAttachments() {
        val threadId = _uiState.value.selectedThreadId ?: return
        _uiState.update { it.copy(draftAttachments = it.draftAttachments - threadId) }
    }

    fun enqueueIncomingShare(share: IncomingShare) {
        if (!share.hasContent) return
        _uiState.update { it.copy(pendingShare = share) }
    }

    fun dismissPendingShare() {
        _uiState.update { it.copy(pendingShare = null) }
    }

    fun applyPendingShareToThread(targetThreadId: String) {
        val share = _uiState.value.pendingShare ?: return
        _uiState.update { it.copy(pendingShare = null) }
        if (targetThreadId == NEW_SESSION_THREAD_ID) {
            openNewSession()
        } else {
            selectThread(targetThreadId)
        }
        val sharedText = share.text
        if (!sharedText.isNullOrBlank()) {
            val existing = _uiState.value.drafts[targetThreadId].orEmpty()
            val merged = mergeSharedDraft(existing, sharedText)
            updateDraft(targetThreadId, merged)
        }
        if (share.imageUris.isNotEmpty()) {
            uploadAttachmentsForThread(targetThreadId, share.imageUris)
        }
    }

    private fun uploadAttachmentsForThread(threadId: String, uris: List<Uri>) {
        val auth = _uiState.value.auth ?: return
        if (uris.isEmpty()) return
        viewModelScope.launch {
            _uiState.update { it.copy(isUploadingAttachment = true, errorMessage = null) }
            try {
                val resolver = getApplication<Application>().contentResolver
                for (uri in uris) {
                    val mime = resolver.getType(uri) ?: "application/octet-stream"
                    var filename = "upload.bin"
                    resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                        if (cursor.moveToFirst()) {
                            val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                            if (idx >= 0) {
                                val name = cursor.getString(idx)
                                if (!name.isNullOrBlank()) filename = name
                            }
                        }
                    }
                    val bytes = withContext(Dispatchers.IO) {
                        resolver.openInputStream(uri)?.use { it.readBytes() }
                            ?: throw IllegalStateException("Cannot read selected file")
                    }
                    if (bytes.size > 20 * 1024 * 1024) {
                        throw IllegalArgumentException("File exceeds 20MB limit")
                    }
                    val uploaded = BridgeApiClient.uploadFile(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        filename = filename,
                        mimeType = mime,
                        bytes = bytes
                    )
                    _uiState.update { state ->
                        val current = state.draftAttachments[threadId].orEmpty()
                        state.copy(
                            draftAttachments = state.draftAttachments + (threadId to (current + uploaded))
                        )
                    }
                }
                _uiState.update { it.copy(isUploadingAttachment = false) }
            } catch (err: Throwable) {
                _uiState.update { it.copy(isUploadingAttachment = false) }
                handleApiError(err)
            }
        }
    }

    fun cancelActiveRun() {
        val auth = _uiState.value.auth ?: return
        val threadId = _uiState.value.selectedThreadId ?: return
        if (_uiState.value.isCancelling) return

        replyPollJob?.cancel()
        viewModelScope.launch {
            _uiState.update { it.copy(isCancelling = true, isSendingReply = false, errorMessage = null) }
            runCatching {
                BridgeApiClient.cancelThread(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.onSuccess {
                _uiState.update { state ->
                    val updatedDetail = state.selectedDetail?.let { d ->
                        if (d.id == threadId) d.copy(status = "idle") else d
                    }
                    val updatedList = state.threads.map { t ->
                        if (t.id == threadId) t.copy(status = "idle") else t
                    }
                    state.copy(
                        isCancelling = false,
                        selectedDetail = updatedDetail,
                        threads = updatedList,
                        runStatus = if (state.runStatus?.threadId == threadId) {
                            state.runStatus.copy(running = false)
                        } else state.runStatus,
                        errorMessage = getApplication<Application>().getString(R.string.run_cancelled)
                    )
                }
                reloadSelectedThread(silent = true)
                refreshThreads()
                // cancel 成功直後（中断後は使用量も必ず変わる）
                refreshContextUsage(threadId)
                // N2: cancel は実行中 run だけを止める。キューが残っていれば bridge は
                // 次を自動 dispatch するので、追跡を止めたままだと画面が止まったように見える。
                resumeTrackingAfterCancel(threadId)
            }.onFailure { err ->
                _uiState.update { it.copy(isCancelling = false) }
                handleApiError(err)
            }
        }
    }

    fun rewindToMessage(messageId: String, inclusive: Boolean) {
        val auth = _uiState.value.auth ?: return
        val threadId = _uiState.value.selectedThreadId ?: return
        if (_uiState.value.isRewinding) return

        replyPollJob?.cancel()
        viewModelScope.launch {
            _uiState.update { it.copy(isRewinding = true, isSendingReply = false, errorMessage = null) }
            runCatching {
                BridgeApiClient.rewindThread(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    messageId = messageId,
                    inclusive = inclusive
                )
            }.onSuccess {
                _uiState.update {
                    it.copy(
                        isRewinding = false,
                        errorMessage = getApplication<Application>().getString(R.string.rewind_done)
                    )
                }
                reloadSelectedThread(silent = false)
                refreshThreads()
            }.onFailure { err ->
                _uiState.update { it.copy(isRewinding = false) }
                handleApiError(err)
            }
        }
    }

    /**
     * cancel 成功後、止まっていないもの（キュー・生きた run）が残っていれば追跡を再開する（N2）。
     *
     * 従来は cancel 成功で `replyPollJob` を止めたまま再開しなかったため、キューが続いても
     * 画面は idle のままで、進捗・停止・完了のどれも更新されなかった（実測: bridge は
     * cancel 後も残り2件を順に実行し終了履歴3件）。B200: 再開の可否を一発の観測結果で
     * 決めると、bridge がキュー項目を pop してから run を登録するまでの窓（/run は
     * running=false・/queue は total=0）や取得失敗（null）で追跡を失う。追跡は常に開始し
     * （何も走っていなければ poll が3回の空観測で終了する）、楽観的な実行中表示だけを
     * 観測結果で切り替える。
     */
    private fun resumeTrackingAfterCancel(threadId: String) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            val run = runCatching {
                BridgeApiClient.getThreadRun(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    tailLines = RUN_TAIL_LINES
                )
            }.getOrNull()
            val queue = runCatching {
                BridgeApiClient.getThreadQueue(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull()
            if (_uiState.value.selectedThreadId != threadId) return@launch
            // B200: 一発の観測で「何も走っていない」と判断しない（dispatch 窓・取得失敗で
            // キュー項目を見失う）。追跡は常に開始し、楽観的な実行中表示だけを観測で決める。
            val plan = cancelTrackingPlan(run?.running, queue?.total)
            _uiState.update { state ->
                state.copy(
                    runStatus = run ?: state.runStatus,
                    queue = queue ?: state.queue,
                    // 観測で実行中/キュー残がある時だけ実行中表示に戻す（cancel 時の idle を上書き）
                    selectedDetail = if (plan.optimisticRunning) state.selectedDetail?.let { d ->
                        if (d.id == threadId) d.copy(status = "running") else d
                    } else state.selectedDetail,
                    threads = if (plan.optimisticRunning) state.threads.map { t ->
                        if (t.id == threadId) t.copy(status = "running") else t
                    } else state.threads
                )
            }
            if (plan.startTracking) {
                startReplyPolling(threadId, _uiState.value.selectedDetail?.messages?.size ?: 0)
            }
        }
    }

    private fun startReplyPolling(threadId: String, initialMessageCount: Int) {
        replyPollJob?.cancel()
        replyPollJob = viewModelScope.launch {
            // 実行ログ付きでライブ状態を取り、終わるまで諦めない（長時間ジョブ対策）
            val pollBudgetMillis = REPLY_POLL_MAX_MINUTES * 60_000L
            var deadlineMillis = System.currentTimeMillis() + pollBudgetMillis
            var idleStreak = 0
            while (System.currentTimeMillis() < deadlineMillis) {
                delay(REPLY_POLL_INTERVAL_MS)
                val auth = _uiState.value.auth ?: return@launch
                if (_uiState.value.selectedThreadId != threadId) return@launch

                val run = runCatching {
                    BridgeApiClient.getThreadRun(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        tailLines = RUN_TAIL_LINES
                    )
                }.getOrNull()

                val queue = runCatching {
                    BridgeApiClient.getThreadQueue(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId
                    )
                }.getOrNull()

                // B183: 実行中は 2.5 秒ごとに詳細（全メッセージ付き）を取り直していた。
                // 実測 192 メッセージのスレッドで 1 回 217KB(gzip) になり、長い run の間それを
                // 回し続ける。末尾1ページ（最新 MESSAGE_PAGE_SIZE 件、同 16KB）だけを取り、
                // 読み込み済みの過去分には触らず末尾だけマージする。
                val page = runCatching {
                    BridgeApiClient.getThreadMessages(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        limit = MESSAGE_PAGE_SIZE,
                        offset = 0,
                        order = "desc"
                    )
                }.getOrNull() ?: continue

                val wasRunning = _uiState.value.runStatus?.running == true
                if (_uiState.value.selectedThreadId == threadId) {
                    _uiState.update { state ->
                        val detail = state.selectedDetail
                        val keepOptimistic = page.total <= initialMessageCount
                        val mergedMessages = if (keepOptimistic) {
                            detail?.messages ?: page.items.asReversed()
                        } else {
                            mergeNewestMessages(detail?.messages ?: emptyList(), page.items)
                        }
                        val total = maxOf(page.total, mergedMessages.size)
                        state.copy(
                            selectedDetail = detail?.copy(messages = mergedMessages),
                            hasOlderMessages = mergedMessages.size < total,
                            totalMessageCount = total,
                            runStatus = run ?: state.runStatus,
                            queue = queue ?: state.queue
                        )
                    }
                }

                // run が取れなかった時は楽観更新済みの status にフォールバックする
                val runningNow = run?.running ?: (_uiState.value.selectedDetail?.status == "running")
                val queuedNow = queue?.total ?: 0
                // running が true→false に落ちた瞬間（exit_code=-15 の中断も含む）は使用量を取り直す
                if (wasRunning && !runningNow) {
                    refreshContextUsage(threadId)
                }
                // キューが残っていれば bridge が次を自動 dispatch するので監視を続ける
                if (shouldKeepPolling(runningNow, queuedNow)) {
                    idleStreak = 0
                    // 実行中/キュー残を実測している間は期限を更新し、上限超えの run も追い続ける
                    deadlineMillis = replyPollDeadlineAfterObservation(
                        nowMillis = System.currentTimeMillis(),
                        deadlineMillis = deadlineMillis,
                        maxMillis = pollBudgetMillis,
                        running = runningNow,
                        queuedCount = queuedNow
                    )
                } else {
                    idleStreak += 1
                    if (page.total > initialMessageCount || idleStreak >= 3) {
                        // 返信完了時。詳細はポーリング用の1リクエストで最新化したいので、
                        // pollingOwnsDetail を手放してから一覧＋詳細を更新する。
                        refreshContextUsage(threadId)
                        replyPollJob = null
                        refreshThreads()
                        return@launch
                    }
                }
            }
        }
    }

    /** 実行中スレッドを開いた時にライブ状態の追跡を始める。 */
    private fun startRunTrackingIfNeeded(detail: ThreadDetail) {
        if (detail.id.startsWith("pending-new-")) return
        // 積まれたままの指示は実行中でなくても表示したいので、開いた時点で残件数を取り直す
        refreshQueue(detail.id)
        // スレッドを開いた時
        refreshContextUsage(detail.id)
        if (detail.status == "running") {
            startReplyPolling(detail.id, detail.messages.size)
        }
    }

    private fun applyStatePatch(threadId: String, patch: ThreadStatePatch) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.patchThreadState(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    patch = patch
                )
            }.onSuccess { updated ->
                val newList = _uiState.value.threads
                    .map { if (it.id == updated.id) updated else it }
                    .sortedWith(compareByDescending<ThreadSummary> { it.pinned }.thenByDescending { it.updatedAt })
                val newDetail = _uiState.value.selectedDetail?.let { d ->
                    if (d.id == updated.id) {
                        d.copy(
                            title = updated.title,
                            unread = updated.unread,
                            starred = updated.starred,
                            archived = updated.archived,
                            labels = updated.labels,
                            pinned = updated.pinned,
                                customTitle = updated.customTitle,
                                note = updated.note,
                                snoozeUntil = updated.snoozeUntil,
                                execPolicy = updated.execPolicy
                            )
                    } else d
                }
                val updatedPaneDetail = _uiState.value.paneDetails[updated.id]?.let { d ->
                    d.copy(
                        title = updated.title,
                        unread = updated.unread,
                        starred = updated.starred,
                        archived = updated.archived,
                        labels = updated.labels,
                        pinned = updated.pinned,
                        customTitle = updated.customTitle,
                        note = updated.note,
                        snoozeUntil = updated.snoozeUntil,
                        execPolicy = updated.execPolicy
                    )
                }
                val currentSlots = _uiState.value.splitPanes
                val nextSlots = if (updated.archived) {
                    currentSlots.map { if (it == updated.id) "" else it }
                } else currentSlots
                if (nextSlots != currentSlots) persistSplitPanes(nextSlots)
                _uiState.update {
                    it.copy(
                        threads = newList,
                        selectedDetail = newDetail,
                        paneDetails = if (updatedPaneDetail != null) {
                            it.paneDetails + (updated.id to updatedPaneDetail)
                        } else it.paneDetails,
                        splitPanes = nextSlots,
                        selectedThreadId = if (updated.archived && it.selectedThreadId == updated.id) null else it.selectedThreadId
                    )
                }
                store.saveCachedThreads(newList)
                InboxWidget.refreshAll(getApplication())
            }.onFailure { err ->
                handleApiError(err)
            }
        }
    }

    fun bulkMarkRead(threadIds: List<String>) {
        applyBulkStatePatch(threadIds, ThreadStatePatch(unread = false))
    }

    fun bulkArchive(threadIds: List<String>) {
        applyBulkStatePatch(threadIds, ThreadStatePatch(archived = true))
    }

    private fun applyBulkStatePatch(threadIds: List<String>, patch: ThreadStatePatch) {
        val auth = _uiState.value.auth ?: return
        val uniqueIds = threadIds.map { it.trim() }.filter { it.isNotEmpty() }.distinct()
        if (uniqueIds.isEmpty() || _uiState.value.isBulkUpdating) return
        viewModelScope.launch {
            _uiState.update { it.copy(isBulkUpdating = true, errorMessage = null) }
            runCatching {
                BridgeApiClient.bulkUpdateThreadState(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadIds = uniqueIds,
                    patch = patch
                )
            }.onSuccess { res ->
                val updatedSet = res.updatedIds.toSet()
                fun applyPatchToSummary(t: ThreadSummary): ThreadSummary {
                    if (t.id !in updatedSet) return t
                    return t.copy(
                        unread = patch.unread ?: t.unread,
                        starred = patch.starred ?: t.starred,
                        archived = patch.archived ?: t.archived,
                        pinned = patch.pinned ?: t.pinned
                    )
                }
                val newList = _uiState.value.threads
                    .map(::applyPatchToSummary)
                    .sortedWith(compareByDescending<ThreadSummary> { it.pinned }.thenByDescending { it.updatedAt })
                val newSearchResults = _uiState.value.searchResults
                    ?.map(::applyPatchToSummary)
                    ?.sortedWith(compareByDescending<ThreadSummary> { it.pinned }.thenByDescending { it.updatedAt })
                val newDetail = _uiState.value.selectedDetail?.let { d ->
                    if (d.id in updatedSet) {
                        d.copy(
                            unread = patch.unread ?: d.unread,
                            starred = patch.starred ?: d.starred,
                            archived = patch.archived ?: d.archived,
                            pinned = patch.pinned ?: d.pinned
                        )
                    } else d
                }
                _uiState.update { state ->
                    val clearSelected = patch.archived == true && state.selectedThreadId in updatedSet
                    state.copy(
                        threads = newList,
                        searchResults = newSearchResults,
                        selectedDetail = if (clearSelected) null else newDetail,
                        selectedThreadId = if (clearSelected) null else state.selectedThreadId,
                        isBulkUpdating = false
                    )
                }
                store.saveCachedThreads(newList)
                InboxWidget.refreshAll(getApplication())
            }.onFailure { err ->
                _uiState.update { it.copy(isBulkUpdating = false) }
                handleApiError(err)
            }
        }
    }

    fun updateSearchQuery(query: String) {
        searchJob?.cancel()
        val trimmed = query.trim()
        if (trimmed.isEmpty()) {
            _uiState.update {
                it.copy(
                    searchQuery = query,
                    searchResults = null,
                    isSearching = false
                )
            }
            return
        }
        val auth = _uiState.value.auth
        _uiState.update {
            it.copy(
                searchQuery = query,
                isSearching = auth != null
            )
        }
        if (auth == null) return
        searchJob = viewModelScope.launch {
            delay(300)
            runCatching {
                BridgeApiClient.getThreads(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    q = trimmed,
                    includeArchived = true,
                    limit = 150
                )
            }.onSuccess { res ->
                if (_uiState.value.searchQuery.trim() == trimmed) {
                    _uiState.update {
                        it.copy(
                            searchResults = res.items,
                            isSearching = false
                        )
                    }
                    if (trimmed.length >= 2) {
                        val updatedHistory = addSearchHistoryEntry(_uiState.value.searchHistory, trimmed)
                        if (updatedHistory != _uiState.value.searchHistory) {
                            _uiState.update { it.copy(searchHistory = updatedHistory) }
                            viewModelScope.launch {
                                store.saveSearchHistory(updatedHistory)
                            }
                        }
                    }
                }
            }.onFailure {
                if (_uiState.value.searchQuery.trim() == trimmed) {
                    _uiState.update { it.copy(isSearching = false) }
                }
            }
        }
    }

    fun removeSearchHistoryItem(query: String) {
        val updated = removeSearchHistoryEntry(_uiState.value.searchHistory, query)
        _uiState.update { it.copy(searchHistory = updated) }
        viewModelScope.launch {
            store.saveSearchHistory(updated)
        }
    }

    fun clearSearchHistory() {
        _uiState.update { it.copy(searchHistory = emptyList()) }
        viewModelScope.launch {
            store.saveSearchHistory(emptyList())
        }
    }

    fun updateFilter(filter: InboxFilter) {
        _uiState.update { it.copy(filter = filter) }
    }

    fun clearError() {
        _uiState.update { it.copy(errorMessage = null) }
    }

    fun loadDevices() {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isLoadingDevices) return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoadingDevices = true) }
            runCatching {
                BridgeApiClient.listDevices(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    includeRevoked = false
                )
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        pairedDevices = res.items,
                        isLoadingDevices = false
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoadingDevices = false) }
                handleApiError(err)
            }
        }
    }

    fun revokeDevice(deviceId: String) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.revokingDeviceId != null) return
        val targetIsCurrent = _uiState.value.pairedDevices.any { it.deviceId == deviceId && it.isCurrent }
        viewModelScope.launch {
            _uiState.update { it.copy(revokingDeviceId = deviceId) }
            runCatching {
                BridgeApiClient.revokeDevice(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    deviceId = deviceId
                )
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        revokingDeviceId = null,
                        pairedDevices = it.pairedDevices.filterNot { d -> d.deviceId == deviceId },
                        deviceActionMessage = getApplication<Application>().getString(
                            R.string.devices_revoked_message,
                            res.deviceName
                        )
                    )
                }
                if (targetIsCurrent) {
                    disconnect()
                } else {
                    loadDevices()
                }
            }.onFailure { err ->
                _uiState.update { it.copy(revokingDeviceId = null) }
                handleApiError(err)
            }
        }
    }

    fun clearDeviceActionMessage() {
        _uiState.update { it.copy(deviceActionMessage = null) }
    }

    fun updateThemeMode(mode: ThemeMode) {
        viewModelScope.launch {
            store.saveThemeMode(mode)
        }
    }

    fun updateShowThreadAvatars(show: Boolean) {
        viewModelScope.launch {
            store.saveShowThreadAvatars(show)
        }
    }

    fun updateNotifyOnRunFinished(enabled: Boolean) {
        viewModelScope.launch {
            store.saveNotifyOnRunFinished(enabled)
        }
    }

    /** 通知設定を ON に戻した直後に、通知の基準（watermark）を作り直す。
     *
     * OFF の間はワーカーが解除されていて watermark が止まるため、そのまま再開すると
     * OFF 中に終わった run が全部「未通知」として返り、ON にした瞬間に古い完了が
     * 一斉通知される（実測: 別スレッド3本の完了で通知対象3件）。基準を作り直すことで
     * 「ON にした後で終わった run」だけを通知する。
     *
     * B123: 基準は端末時計ではなく bridge の `finished_at` から作る。watermark は
     * bridge 時計の値とだけ比較されるので、端末時計が進んでいると（手動で日時を変えた・
     * RTC リセット直後など）未来の since が固定され、以後の完了通知が永久に落ちる
     * （watermark は前進のみで自己回復しない）。取得できない時は baselineSet=false にして
     * 次の観測で基準合わせからやり直す（古い完了を勝手に鳴らさない）。
     */
    suspend fun rebaselineRunWatchWatermark() {
        val snapshot = store.runWatchSnapshotFlow.first()
        val auth = _uiState.value.auth
        val bridgeRuns = if (auth == null) null else runCatching {
            BridgeApiClient.getFinishedRuns(
                baseUrl = auth.baseUrl,
                accessToken = auth.accessToken,
                sinceSeconds = 0.0,
                tailLines = 0
            ).runs
        }.getOrNull()
        val baseline = offlineBaseline(bridgeRuns, snapshot.finishedWatermark)
        store.saveRunWatchSnapshot(
            activeThreadIds = if (baseline.baselineSet) emptySet() else snapshot.activeThreadIds,
            finishedWatermark = baseline.watermarkMillis,
            baselineSet = baseline.baselineSet
        )
    }

    fun updateSnippetMaxLines(lines: Int) {
        viewModelScope.launch {
            store.saveSnippetMaxLines(lines)
        }
    }

    fun updateConversationFontScale(scale: Float) {
        viewModelScope.launch {
            store.saveConversationFontScale(scale)
        }
    }

    fun updateInboxListFontScale(scale: Float) {
        viewModelScope.launch {
            store.saveInboxListFontScale(scale)
        }
    }

    fun updateSplitGridEnabled(enabled: Boolean) {
        viewModelScope.launch { store.saveSplitGridEnabled(enabled) }
    }

    fun updateSplitColumns(landscape: Boolean, columns: Int) {
        viewModelScope.launch { store.saveSplitColumns(landscape, columns) }
    }

    fun updateSplitRows(landscape: Boolean, rows: Int) {
        viewModelScope.launch { store.saveSplitRows(landscape, rows) }
    }

    fun syncPreferencesFromServer() {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.getPreferences(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken
                )
            }.onSuccess { serverPrefs ->
                if (serverPrefs.updatedAt != null) {
                    store.applySyncedPreferences(
                        defaultAgent = serverPrefs.defaultAgent,
                        defaultWorkspace = serverPrefs.defaultWorkspace,
                        savedWorkspaces = serverPrefs.savedWorkspaces.map { it.toSavedWorkspace() },
                        shortcuts = serverPrefs.shortcuts
                    )
                } else {
                    val local = store.getAppSettingsOnce()
                    val hasLocalCustom = local.savedWorkspaces.isNotEmpty() ||
                        local.defaultWorkspace.isNotEmpty() ||
                        local.defaultAgent != "agy" ||
                        local.shortcuts != defaultReplyShortcuts()
                    if (hasLocalCustom) {
                        pushPreferencesToServer(local)
                    }
                }
            }.onFailure { err ->
                if (err is UnauthorizedException) {
                    handleApiError(err)
                }
            }
        }
    }

    private fun pushPreferencesToServer(settings: AppSettings) {
        val auth = _uiState.value.auth ?: return
        val payload = UserPreferencesPayload(
            defaultAgent = settings.defaultAgent,
            defaultWorkspace = settings.defaultWorkspace,
            savedWorkspaces = settings.savedWorkspaces.map { it.toSyncedWorkspace() },
            shortcuts = settings.shortcuts
        )
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.putPreferences(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    payload = payload
                )
            }.onFailure { err ->
                if (err is UnauthorizedException) {
                    handleApiError(err)
                }
            }
        }
    }

    fun updateDefaultAgent(agent: String) {
        val normalized = normalizeAgentName(agent)
        viewModelScope.launch {
            store.saveDefaultAgent(normalized)
            pushPreferencesToServer(_uiState.value.settings.copy(defaultAgent = normalized))
        }
    }

    fun updateDefaultWorkspace(workspace: String) {
        val trimmed = workspace.trim()
        viewModelScope.launch {
            store.saveDefaultWorkspace(trimmed)
            pushPreferencesToServer(_uiState.value.settings.copy(defaultWorkspace = trimmed))
        }
    }

    fun browseWorkspaces(path: String? = null) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoadingWorkspaceBrowse = true, workspaceBrowseError = null) }
            runCatching {
                BridgeApiClient.browseWorkspaces(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    path = path
                )
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        workspaceBrowse = res,
                        isLoadingWorkspaceBrowse = false,
                        workspaceBrowseError = null
                    )
                }
            }.onFailure { err ->
                _uiState.update {
                    it.copy(
                        isLoadingWorkspaceBrowse = false,
                        workspaceBrowseError = err.message ?: "Failed to load directories"
                    )
                }
            }
        }
    }

    fun recordWorkspaceUsed(path: String) {
        val normalized = path.trim().trimEnd('/')
        if (normalized.isEmpty()) return
        val home = _uiState.value.workspaceBrowse?.homePath?.trimEnd('/').orEmpty()
        if (home.isNotEmpty() && normalized == home) return
        val now = System.currentTimeMillis()
        val current = _uiState.value.settings.savedWorkspaces
        val existing = current.firstOrNull { it.path.trimEnd('/') == normalized }
        val updatedEntry = if (existing != null) {
            existing.copy(path = normalized, lastUsedAt = now)
        } else {
            SavedWorkspace(path = normalized, alias = "", pinned = false, lastUsedAt = now)
        }
        val merged = mergeAndTrimWorkspaces(current, updatedEntry)
        viewModelScope.launch {
            store.saveWorkspaces(merged)
            pushPreferencesToServer(_uiState.value.settings.copy(savedWorkspaces = merged))
        }
    }

    fun upsertSavedWorkspace(
        path: String,
        alias: String,
        pinned: Boolean,
        markUsed: Boolean = false
    ) {
        val normalized = path.trim().trimEnd('/')
        if (normalized.isEmpty()) return
        val current = _uiState.value.settings.savedWorkspaces
        val existing = current.firstOrNull { it.path.trimEnd('/') == normalized }
        val lastUsed = if (markUsed) System.currentTimeMillis() else (existing?.lastUsedAt ?: System.currentTimeMillis())
        val updatedEntry = SavedWorkspace(
            path = normalized,
            alias = alias.trim(),
            pinned = pinned,
            lastUsedAt = lastUsed
        )
        val merged = mergeAndTrimWorkspaces(current, updatedEntry)
        viewModelScope.launch {
            store.saveWorkspaces(merged)
            pushPreferencesToServer(_uiState.value.settings.copy(savedWorkspaces = merged))
        }
    }

    fun toggleWorkspacePin(path: String) {
        val normalized = path.trim().trimEnd('/')
        if (normalized.isEmpty()) return
        val current = _uiState.value.settings.savedWorkspaces
        val existing = current.firstOrNull { it.path.trimEnd('/') == normalized } ?: return
        val updatedEntry = existing.copy(pinned = !existing.pinned)
        val merged = mergeAndTrimWorkspaces(current, updatedEntry)
        viewModelScope.launch {
            store.saveWorkspaces(merged)
            pushPreferencesToServer(_uiState.value.settings.copy(savedWorkspaces = merged))
        }
    }

    fun removeSavedWorkspace(path: String) {
        val normalized = path.trim().trimEnd('/')
        val filtered = _uiState.value.settings.savedWorkspaces.filterNot { it.path.trimEnd('/') == normalized }
        viewModelScope.launch {
            store.saveWorkspaces(filtered)
            pushPreferencesToServer(_uiState.value.settings.copy(savedWorkspaces = filtered))
        }
    }

    private fun mergeAndTrimWorkspaces(
        current: List<SavedWorkspace>,
        updated: SavedWorkspace
    ): List<SavedWorkspace> {
        val normalized = updated.path.trimEnd('/')
        val others = current.filterNot { it.path.trimEnd('/') == normalized }
        val all = listOf(updated) + others
        val pinned = all.filter { it.pinned }.sortedByDescending { it.lastUsedAt }
        val recent = all.filterNot { it.pinned }.sortedByDescending { it.lastUsedAt }.take(15)
        return pinned + recent
    }

    fun updateReplyShortcuts(shortcuts: List<ReplyShortcut>) {
        viewModelScope.launch {
            store.saveReplyShortcuts(shortcuts)
            pushPreferencesToServer(_uiState.value.settings.copy(shortcuts = shortcuts))
        }
    }

    fun updateShortcutsPerRow(columns: Int) {
        viewModelScope.launch {
            store.saveShortcutsPerRow(columns)
        }
    }

    fun updateShortcutMaxRows(rows: Int) {
        viewModelScope.launch {
            store.saveShortcutMaxRows(rows)
        }
    }

    fun updateComposerRowHeightDp(heightDp: Int) {
        viewModelScope.launch {
            store.saveComposerRowHeightDp(heightDp)
        }
    }

    fun exportThread(
        threadId: String,
        includeThinking: Boolean = false,
        includeTools: Boolean = false,
        onExported: (ThreadExportResponse) -> Unit
    ) {
        val auth = _uiState.value.auth ?: return
        if (threadId == NEW_SESSION_THREAD_ID || threadId.startsWith("pending-new-")) return
        if (_uiState.value.isExportingThread) return
        viewModelScope.launch {
            _uiState.update { it.copy(isExportingThread = true, errorMessage = null) }
            runCatching {
                BridgeApiClient.exportThreadMarkdown(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    includeThinking = includeThinking,
                    includeTools = includeTools
                )
            }.onSuccess { res ->
                _uiState.update { it.copy(isExportingThread = false) }
                onExported(res)
            }.onFailure { err ->
                _uiState.update { it.copy(isExportingThread = false) }
                handleApiError(err)
            }
        }
    }

    fun loadBridgeHealth() {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isLoadingBridgeHealth) return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoadingBridgeHealth = true) }
            runCatching {
                BridgeApiClient.getHealth(baseUrl = auth.baseUrl)
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        bridgeHealth = res,
                        isLoadingBridgeHealth = false
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoadingBridgeHealth = false) }
                handleApiError(err)
            }
        }
    }

    fun rebuildSearchIndex() {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isRebuildingSearchIndex) return
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    isRebuildingSearchIndex = true,
                    searchRebuildResultMessage = null,
                    errorMessage = null
                )
            }
            runCatching {
                BridgeApiClient.rebuildSearchIndex(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken
                )
            }.onSuccess { res ->
                val updatedStats = SearchIndexStats(
                    indexedConversations = res.indexedConversations,
                    indexedDocuments = res.indexedDocuments,
                    dbSizeBytes = res.dbSizeBytes
                )
                val msg = getApplication<Application>().getString(
                    R.string.diagnostics_rebuild_done,
                    res.indexed,
                    res.indexedConversations,
                    res.indexedDocuments
                )
                _uiState.update { state ->
                    state.copy(
                        bridgeHealth = state.bridgeHealth?.copy(searchIndex = updatedStats),
                        isRebuildingSearchIndex = false,
                        searchRebuildResultMessage = msg
                    )
                }
                loadBridgeHealth()
            }.onFailure { err ->
                _uiState.update { it.copy(isRebuildingSearchIndex = false) }
                handleApiError(err)
            }
        }
    }

    fun loadStaleThreads(days: Int = 30) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isCheckingStaleThreads) return
        viewModelScope.launch {
            _uiState.update { it.copy(isCheckingStaleThreads = true) }
            runCatching {
                BridgeApiClient.getStaleThreads(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    days = days
                )
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        staleThreadsCount = res.total,
                        staleThreadIds = res.items.map { t -> t.id },
                        isCheckingStaleThreads = false
                    )
                }
            }.onFailure {
                _uiState.update { it.copy(isCheckingStaleThreads = false) }
            }
        }
    }

    fun archiveStaleThreads(days: Int = 30) {
        val auth = _uiState.value.auth ?: return
        val ids = _uiState.value.staleThreadIds
        if (ids.isEmpty() || _uiState.value.isArchivingStaleThreads) return
        viewModelScope.launch {
            _uiState.update { it.copy(isArchivingStaleThreads = true) }
            runCatching {
                BridgeApiClient.bulkUpdateThreadState(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadIds = ids,
                    patch = ThreadStatePatch(archived = true)
                )
            }.onSuccess {
                _uiState.update {
                    it.copy(
                        isArchivingStaleThreads = false,
                        staleThreadsCount = 0,
                        staleThreadIds = emptyList()
                    )
                }
                refreshThreads()
                loadStaleThreads(days)
            }.onFailure { err ->
                _uiState.update { it.copy(isArchivingStaleThreads = false) }
                handleApiError(err)
            }
        }
    }

    fun clearSearchRebuildMessage() {
        _uiState.update { it.copy(searchRebuildResultMessage = null) }
    }

    fun clearLocalCachesAndResetFilters() {
        viewModelScope.launch {
            store.clearLocalCaches()
            _uiState.update {
                it.copy(
                    searchQuery = "",
                    searchResults = null,
                    searchHistory = emptyList(),
                    filter = InboxFilter.ALL,
                    selectedLabel = null,
                    selectedWorkspace = null,
                    selectedAgent = null,
                    sortOrder = ThreadSortOrder.RECENT,
                    threadStats = null,
                    searchRebuildResultMessage = getApplication<Application>().getString(R.string.diagnostics_cache_cleared)
                )
            }
            InboxWidget.refreshAll(getApplication())
            refreshThreads()
            loadBridgeHealth()
        }
    }

    fun loadUploads() {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isLoadingUploads) return
        viewModelScope.launch {
            _uiState.update { it.copy(isLoadingUploads = true) }
            runCatching {
                BridgeApiClient.listUploads(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken
                )
            }.onSuccess { res ->
                _uiState.update {
                    it.copy(
                        uploadList = res,
                        isLoadingUploads = false
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(isLoadingUploads = false) }
                handleApiError(err)
            }
        }
    }

    fun deleteUploadedFile(filename: String) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.deletingUploadFilename != null || _uiState.value.isCleaningUploads) return
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    deletingUploadFilename = filename,
                    uploadActionMessage = null,
                    errorMessage = null
                )
            }
            runCatching {
                BridgeApiClient.deleteUpload(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    filename = filename
                )
            }.onSuccess { res ->
                val msg = getApplication<Application>().getString(
                    R.string.uploads_deleted_toast,
                    res.filename,
                    formatByteSize(res.freedBytes)
                )
                _uiState.update { state ->
                    val current = state.uploadList
                    val updatedList = current?.let { list ->
                        val remaining = list.items.filterNot { it.filename == filename }
                        list.copy(
                            items = remaining,
                            totalCount = remaining.size,
                            totalBytes = remaining.sumOf { it.size }
                        )
                    }
                    state.copy(
                        uploadList = updatedList,
                        deletingUploadFilename = null,
                        uploadActionMessage = msg
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(deletingUploadFilename = null) }
                handleApiError(err)
            }
        }
    }

    fun cleanupOldUploads(olderThanDays: Int = 30) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.isCleaningUploads || _uiState.value.deletingUploadFilename != null) return
        viewModelScope.launch {
            _uiState.update {
                it.copy(
                    isCleaningUploads = true,
                    uploadActionMessage = null,
                    errorMessage = null
                )
            }
            runCatching {
                BridgeApiClient.cleanupUploads(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    olderThanDays = olderThanDays,
                    dryRun = false
                )
            }.onSuccess { res ->
                val msg = if (res.deletedCount == 0) {
                    getApplication<Application>().getString(
                        R.string.uploads_cleanup_none,
                        res.olderThanDays
                    )
                } else {
                    getApplication<Application>().getString(
                        R.string.uploads_cleanup_done,
                        res.deletedCount,
                        formatByteSize(res.freedBytes)
                    )
                }
                _uiState.update {
                    it.copy(
                        isCleaningUploads = false,
                        uploadActionMessage = msg
                    )
                }
                loadUploads()
            }.onFailure { err ->
                _uiState.update { it.copy(isCleaningUploads = false) }
                handleApiError(err)
            }
        }
    }

    fun clearUploadActionMessage() {
        _uiState.update { it.copy(uploadActionMessage = null) }
    }

    // ================= マルチセッショングリッド =================

    private fun persistSplitPanes(slots: List<String>) {
        viewModelScope.launch { runCatching { store.saveSplitPanes(slots) } }
    }

    private fun restoreSplitPanes() {
        viewModelScope.launch {
            val saved = runCatching { store.splitPanesFlow.first() }
                .getOrNull().orEmpty().take(MAX_SPLIT_PANES)
            if (saved.isEmpty()) return@launch
            _uiState.update { state ->
                if (state.splitPanes.isEmpty()) state.copy(splitPanes = saved) else state
            }
            saved.filter { it.isNotBlank() }.distinct().forEach { id -> loadPaneThread(id) }
            ensurePanePolling()
        }
    }

    private var reportedVisibleSplitPaneCount: Int? = null

    fun updateVisibleSplitPaneCount(count: Int) {
        if (count in 1..MAX_SPLIT_PANES) {
            reportedVisibleSplitPaneCount = count
        }
    }

    /** いま表示しているグリッドのペイン数（InboxScreen の実測値を優先し、未報告時のみ向き設定から算出）。 */
    private fun visibleSplitPaneCount(): Int {
        reportedVisibleSplitPaneCount?.let { return it }
        val s = _uiState.value.settings
        val landscape = getApplication<Application>().resources.configuration.orientation ==
            android.content.res.Configuration.ORIENTATION_LANDSCAPE
        return splitGridForOrientation(
            s.splitPortraitColumns,
            s.splitPortraitRows,
            s.splitLandscapeColumns,
            s.splitLandscapeRows,
            landscape
        ).count
    }

    fun focusSplitPane(slot: Int) {
        val id = _uiState.value.splitPanes.getOrNull(slot).orEmpty()
        _uiState.update { state ->
            state.copy(
                activeSplitSlot = slot,
                selectedThreadId = if (id.isNotBlank()) id else state.selectedThreadId
            )
        }
        if (id.isNotBlank() && _uiState.value.paneDetails[id] == null) loadPaneThread(id)
    }

    fun assignSplitPane(slot: Int, threadId: String) {
        if (slot < 0 || slot >= MAX_SPLIT_PANES || threadId.isBlank()) return
        val existing = _uiState.value.splitPanes.indexOf(threadId)
        if (existing == slot) {
            // 同じスロットに同じスレッド: フォーカスだけ
            focusSplitPane(slot)
            return
        }
        _uiState.update { state ->
            val next = state.splitPanes.toMutableList()
            while (next.size <= slot) next.add("")
            // 他のスロットに居るスレッドは指定スロットへ「移動」（重複表示しない）
            if (existing >= 0 && existing < next.size) next[existing] = ""
            next[slot] = threadId
            state.copy(
                splitPanes = next,
                activeSplitSlot = slot,
                selectedThreadId = threadId,
                pendingNewSessionSlot = if (state.pendingNewSessionSlot == slot) null else state.pendingNewSessionSlot
            )
        }
        persistSplitPanes(_uiState.value.splitPanes)
        loadPaneThread(threadId)
        ensurePanePolling()
    }

    fun clearSplitPane(slot: Int) {
        if (slot < 0 || slot >= MAX_SPLIT_PANES) return
        _uiState.update { state ->
            val clearedPending = if (state.pendingNewSessionSlot == slot) null else state.pendingNewSessionSlot
            if (slot !in state.splitPanes.indices) {
                // ペインを閉じたらそのスロットをアクティブにする（リストから開く先になる）
                state.copy(activeSplitSlot = slot, pendingNewSessionSlot = clearedPending)
            } else {
                val next = state.splitPanes.toMutableList()
                next[slot] = ""
                // 閉じたペインをアクティブのまま残す（次のリスト選択はここに入る）
                state.copy(splitPanes = next, activeSplitSlot = slot, pendingNewSessionSlot = clearedPending)
            }
        }
        persistSplitPanes(_uiState.value.splitPanes)
    }

    fun cycleSplitPaneThread(slot: Int, delta: Int) {
        val state = _uiState.value
        val currentId = state.splitPanes.getOrNull(slot).orEmpty()
        val nextId = resolveAdjacentThreadId(state.filteredThreads(), currentId, delta) ?: return
        assignSplitPane(slot, nextId)
    }

    fun loadPaneThread(threadId: String) {
        if (threadId.isBlank()) return
        val auth = _uiState.value.auth ?: return
        _uiState.update { it.copy(paneLoading = it.paneLoading + threadId) }
        viewModelScope.launch {
            val summary = _uiState.value.threads.find { it.id == threadId }
            var hasOlder = false
            var total = 0
            val paged = if (summary != null && summary.messageCount > MESSAGE_PAGE_SIZE) {
                val page = runCatching {
                    BridgeApiClient.getThreadMessages(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        limit = MESSAGE_PAGE_SIZE,
                        offset = 0,
                        order = "desc"
                    )
                }.getOrNull()
                if (page != null) {
                    hasOlder = page.hasMore
                    total = page.total
                    summary.toThreadDetail(page.items.asReversed())
                } else null
            } else null
            val resolved = paged ?: runCatching {
                BridgeApiClient.getThreadDetail(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull()
            if (resolved == null) {
                _uiState.update { it.copy(paneLoading = it.paneLoading - threadId) }
                return@launch
            }
            _uiState.update { state ->
                state.copy(
                    paneDetails = state.paneDetails + (threadId to resolved),
                    paneLoading = state.paneLoading - threadId,
                    paneHasOlder = if (hasOlder) state.paneHasOlder + threadId else state.paneHasOlder - threadId,
                    paneLoadingOlder = state.paneLoadingOlder - threadId,
                    paneTotalMessages = state.paneTotalMessages + (threadId to if (total > 0) total else resolved.messages.size)
                )
            }
            if (resolved.unread) applyStatePatch(threadId, ThreadStatePatch(unread = false))
            refreshPaneContext(threadId)
            refreshPaneQueue(threadId)
            ensurePanePolling()
        }
    }

    fun loadOlderPaneMessages(threadId: String) {
        val state = _uiState.value
        val auth = state.auth ?: return
        val detail = state.paneDetails[threadId] ?: return
        if (threadId in state.paneLoadingOlder || threadId !in state.paneHasOlder) return
        val offset = detail.messages.size
        _uiState.update { it.copy(paneLoadingOlder = it.paneLoadingOlder + threadId) }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.getThreadMessages(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    limit = MESSAGE_PAGE_SIZE,
                    offset = offset,
                    order = "desc"
                )
            }.onSuccess { resp ->
                _uiState.update { cur ->
                    val curDetail = cur.paneDetails[threadId]
                    if (curDetail == null) {
                        cur.copy(paneLoadingOlder = cur.paneLoadingOlder - threadId)
                    } else {
                        cur.copy(
                            paneDetails = cur.paneDetails + (threadId to curDetail.copy(
                                messages = mergeOlderMessages(curDetail.messages, resp.items)
                            )),
                            paneHasOlder = if (resp.hasMore) cur.paneHasOlder + threadId else cur.paneHasOlder - threadId,
                            paneTotalMessages = cur.paneTotalMessages + (threadId to resp.total),
                            paneLoadingOlder = cur.paneLoadingOlder - threadId
                        )
                    }
                }
            }.onFailure { err ->
                _uiState.update { it.copy(paneLoadingOlder = it.paneLoadingOlder - threadId) }
                handleApiError(err)
            }
        }
    }

    fun sendPaneReply(threadId: String, message: String, clearDraft: Boolean = true) {
        val auth = _uiState.value.auth ?: return
        val state = _uiState.value
        val detail = state.paneDetails[threadId] ?: return
        if (threadId.startsWith("pending-new-") || threadId in state.paneSending) return
        val attachments = if (clearDraft) state.pendingAttachmentsFor(threadId) else emptyList()
        val trimmed = message.trim()
        if (trimmed.isEmpty() && attachments.isEmpty()) return
        val composed = if (attachments.isEmpty()) {
            trimmed
        } else {
            val attBlock = attachments.joinToString("\n") { "- ${it.path}" }
            if (trimmed.isEmpty()) "[Attachments]\n$attBlock" else "$trimmed\n\n[Attachments]\n$attBlock"
        }
        val isRunActive = isRunActiveForThread(
            detailStatus = detail.status,
            runStatus = state.paneRunStatuses[threadId],
            threadId = threadId
        )
        _uiState.update { it.copy(paneSending = it.paneSending + threadId, errorMessage = null) }
        viewModelScope.launch {
            if (resolveReplyRoute(isRunActive) == ReplyRoute.ENQUEUE) {
                val res = runCatching {
                    BridgeApiClient.enqueueReply(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        message = composed
                    )
                }.getOrElse { err ->
                    _uiState.update { it.copy(paneSending = it.paneSending - threadId) }
                    handleApiError(err)
                    return@launch
                }
                val queue = runCatching {
                    BridgeApiClient.getThreadQueue(auth.baseUrl, auth.accessToken, threadId)
                }.getOrNull()
                val dispatched = res.status == "dispatched"
                _uiState.update { cur ->
                    val updatedDetail = cur.paneDetails[threadId]?.let { d ->
                        d.copy(status = "running")
                    }
                    cur.copy(
                        paneSending = cur.paneSending - threadId,
                        drafts = if (clearDraft) cur.drafts - threadId else cur.drafts,
                        draftAttachments = if (clearDraft) cur.draftAttachments - threadId else cur.draftAttachments,
                        paneDetails = if (updatedDetail != null) cur.paneDetails + (threadId to updatedDetail) else cur.paneDetails,
                        paneQueues = if (queue != null) cur.paneQueues + (threadId to queue) else cur.paneQueues,
                        paneRunStatuses = if (dispatched) {
                            cur.paneRunStatuses + (threadId to ThreadRunStatus(
                                threadId = threadId,
                                agent = detail.agent,
                                running = true,
                                startedAt = queue?.items?.firstOrNull()?.createdAt ?: "",
                                tail = emptyList()
                            ))
                        } else cur.paneRunStatuses,
                        threads = cur.threads.map { if (it.id == threadId) it.copy(status = "running") else it }
                    )
                }
            } else {
                val res = runCatching {
                    BridgeApiClient.sendReply(
                        baseUrl = auth.baseUrl,
                        accessToken = auth.accessToken,
                        threadId = threadId,
                        message = composed
                    )
                }.getOrElse { err ->
                    if (err is ApiException && shouldQueueAfterReplyConflict(err.code)) {
                        val queued = runCatching {
                            BridgeApiClient.enqueueReply(
                                baseUrl = auth.baseUrl,
                                accessToken = auth.accessToken,
                                threadId = threadId,
                                message = composed
                            )
                        }.getOrNull()
                        _uiState.update { cur ->
                            cur.copy(
                                paneSending = cur.paneSending - threadId,
                                paneDetails = cur.paneDetails[threadId]?.let { d ->
                                    cur.paneDetails + (threadId to d.copy(status = "running"))
                                } ?: cur.paneDetails,
                                threads = cur.threads.map {
                                    if (it.id == threadId) it.copy(status = if (queued != null) "running" else it.status) else it
                                }
                            )
                        }
                    } else {
                        _uiState.update { it.copy(paneSending = it.paneSending - threadId) }
                        handleApiError(err)
                    }
                    return@launch
                }
                val optimistic = ThreadMessage(
                    id = "local-${System.currentTimeMillis()}",
                    role = "user",
                    content = composed,
                    toolName = null,
                    timestamp = res.queuedAt
                )
                _uiState.update { cur ->
                    val updatedDetail = cur.paneDetails[threadId]?.let { d ->
                        d.copy(status = "running", messages = d.messages + optimistic)
                    }
                    cur.copy(
                        paneSending = cur.paneSending - threadId,
                        drafts = if (clearDraft) cur.drafts - threadId else cur.drafts,
                        draftAttachments = if (clearDraft) cur.draftAttachments - threadId else cur.draftAttachments,
                        paneDetails = if (updatedDetail != null) cur.paneDetails + (threadId to updatedDetail) else cur.paneDetails,
                        paneRunStatuses = cur.paneRunStatuses + (threadId to ThreadRunStatus(
                            threadId = threadId,
                            agent = detail.agent,
                            running = true,
                            startedAt = res.queuedAt,
                            tail = emptyList()
                        )),
                        paneQueues = cur.paneQueues - threadId,
                        threads = cur.threads.map { if (it.id == threadId) it.copy(status = "running") else it }
                    )
                }
            }
            if (clearDraft) runCatching { store.saveDrafts(_uiState.value.drafts) }
            ensurePanePolling()
        }
    }

    fun cancelPaneRun(threadId: String) {
        val auth = _uiState.value.auth ?: return
        if (threadId in _uiState.value.paneCancelling) return
        _uiState.update { it.copy(paneCancelling = it.paneCancelling + threadId, errorMessage = null) }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.cancelThread(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.onSuccess {
                _uiState.update { cur ->
                    val updatedDetail = cur.paneDetails[threadId]?.let { d -> d.copy(status = "idle") }
                    cur.copy(
                        paneCancelling = cur.paneCancelling - threadId,
                        paneDetails = if (updatedDetail != null) cur.paneDetails + (threadId to updatedDetail) else cur.paneDetails,
                        paneRunStatuses = cur.paneRunStatuses[threadId]?.let { r ->
                            cur.paneRunStatuses + (threadId to r.copy(running = false))
                        } ?: cur.paneRunStatuses,
                        threads = cur.threads.map { if (it.id == threadId) it.copy(status = "idle") else it }
                    )
                }
                loadPaneThread(threadId)
                refreshThreads(silent = true, refreshDetail = false)
            }.onFailure { err ->
                _uiState.update { it.copy(paneCancelling = it.paneCancelling - threadId) }
                handleApiError(err)
            }
        }
    }

    fun rewindPaneMessage(threadId: String, messageId: String, inclusive: Boolean) {
        val auth = _uiState.value.auth ?: return
        if (threadId in _uiState.value.paneRewinding) return
        _uiState.update { it.copy(paneRewinding = it.paneRewinding + threadId, errorMessage = null) }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.rewindThread(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    messageId = messageId,
                    inclusive = inclusive
                )
            }.onSuccess {
                _uiState.update { it.copy(paneRewinding = it.paneRewinding - threadId) }
                loadPaneThread(threadId)
                refreshThreads(silent = true, refreshDetail = false)
            }.onFailure { err ->
                _uiState.update { it.copy(paneRewinding = it.paneRewinding - threadId) }
                handleApiError(err)
            }
        }
    }

    fun cancelPaneQueueItem(threadId: String, itemId: String) {
        val auth = _uiState.value.auth ?: return
        if (_uiState.value.paneCancellingQueueItem[threadId] != null) return
        _uiState.update { it.copy(paneCancellingQueueItem = it.paneCancellingQueueItem + (threadId to itemId)) }
        viewModelScope.launch {
            runCatching {
                BridgeApiClient.deleteQueueItem(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId,
                    itemId = itemId
                )
            }.onSuccess { res ->
                val removed = runCatching { res.removed }.getOrDefault(true)
                _uiState.update { cur ->
                    val current = cur.paneQueues[threadId]
                    val remaining = current?.items?.filterNot { it.id == itemId } ?: emptyList()
                    cur.copy(
                        paneCancellingQueueItem = cur.paneCancellingQueueItem - threadId,
                        paneQueues = if (current != null) {
                            cur.paneQueues + (threadId to current.copy(items = remaining, total = remaining.size))
                        } else cur.paneQueues
                    )
                }
                if (!removed) loadPaneThread(threadId)
            }.onFailure { err ->
                _uiState.update { it.copy(paneCancellingQueueItem = it.paneCancellingQueueItem - threadId) }
                handleApiError(err)
            }
        }
    }

    fun uploadPaneAttachment(threadId: String, uri: Uri) {
        val auth = _uiState.value.auth ?: return
        if (threadId in _uiState.value.paneUploading) return
        _uiState.update { it.copy(paneUploading = it.paneUploading + threadId, errorMessage = null) }
        viewModelScope.launch {
            runCatching {
                val resolver = getApplication<Application>().contentResolver
                val mime = resolver.getType(uri) ?: "application/octet-stream"
                var filename = "upload.bin"
                resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                    if (cursor.moveToFirst()) {
                        val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        if (idx >= 0) {
                            val name = cursor.getString(idx)
                            if (!name.isNullOrBlank()) filename = name
                        }
                    }
                }
                val bytes = withContext(Dispatchers.IO) {
                    resolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalStateException("Cannot read selected file")
                }
                if (bytes.size > 20 * 1024 * 1024) {
                    throw IllegalArgumentException("File exceeds 20MB limit")
                }
                BridgeApiClient.uploadFile(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    filename = filename,
                    mimeType = mime,
                    bytes = bytes
                )
            }.onSuccess { uploaded ->
                _uiState.update { cur ->
                    val current = cur.draftAttachments[threadId].orEmpty()
                    cur.copy(
                        paneUploading = cur.paneUploading - threadId,
                        draftAttachments = cur.draftAttachments + (threadId to (current + uploaded))
                    )
                }
            }.onFailure { err ->
                _uiState.update { it.copy(paneUploading = it.paneUploading - threadId) }
                handleApiError(err)
            }
        }
    }

    fun removePaneAttachment(threadId: String, path: String) {
        _uiState.update { state ->
            val updated = state.draftAttachments[threadId].orEmpty().filterNot { it.path == path }
            val nextMap = if (updated.isEmpty()) {
                state.draftAttachments - threadId
            } else {
                state.draftAttachments + (threadId to updated)
            }
            state.copy(draftAttachments = nextMap)
        }
    }

    private fun refreshPaneContext(threadId: String) {
        val auth = _uiState.value.auth ?: return
        if (threadId.startsWith("pending-new-")) return
        viewModelScope.launch {
            val usage = runCatching {
                BridgeApiClient.getThreadContext(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull() ?: return@launch
            if (_uiState.value.splitPanes.none { it == threadId }) return@launch
            _uiState.update { it.copy(paneContext = it.paneContext + (threadId to usage)) }
        }
    }

    private fun refreshPaneQueue(threadId: String) {
        val auth = _uiState.value.auth ?: return
        viewModelScope.launch {
            val queue = runCatching {
                BridgeApiClient.getThreadQueue(
                    baseUrl = auth.baseUrl,
                    accessToken = auth.accessToken,
                    threadId = threadId
                )
            }.getOrNull() ?: return@launch
            if (_uiState.value.splitPanes.none { it == threadId }) return@launch
            _uiState.update { it.copy(paneQueues = it.paneQueues + (threadId to queue)) }
        }
    }

    /** 実行中のペインだけを 2 秒ごとに追従させる。ペインが空になればループ終了。 */
    private fun ensurePanePolling() {
        if (panePollJob?.isActive == true) return
        panePollJob = viewModelScope.launch {
            while (isActive) {
                delay(2000)
                val state = _uiState.value
                val auth = state.auth ?: break
                val ids = state.splitPanes.filter { it.isNotBlank() }.distinct()
                if (ids.isEmpty()) break
                for (id in ids) {
                    val detail = _uiState.value.paneDetails[id] ?: continue
                    val runStatus = _uiState.value.paneRunStatuses[id]
                    val queue = _uiState.value.paneQueues[id]
                    val active = detail.status == "running" ||
                        runStatus?.running == true ||
                        (queue?.total ?: 0) > 0
                    if (!active) continue
                    val fresh = runCatching {
                        BridgeApiClient.getThreadDetail(auth.baseUrl, auth.accessToken, id)
                    }.getOrNull() ?: continue
                    val run = runCatching {
                        BridgeApiClient.getThreadRun(auth.baseUrl, auth.accessToken, id)
                    }.getOrNull()
                    val freshQueue = runCatching {
                        BridgeApiClient.getThreadQueue(auth.baseUrl, auth.accessToken, id)
                    }.getOrNull()
                    _uiState.update { cur ->
                        cur.copy(
                            paneDetails = cur.paneDetails + (id to fresh),
                            paneRunStatuses = if (run != null) cur.paneRunStatuses + (id to run) else cur.paneRunStatuses,
                            paneQueues = if (freshQueue != null) cur.paneQueues + (id to freshQueue) else cur.paneQueues
                        )
                    }
                    if (detail.status == "running" && fresh.status != "running") {
                        refreshPaneContext(id)
                        refreshThreads(silent = true, refreshDetail = false)
                    }
                }
            }
            panePollJob = null
        }
    }

    fun disconnect() {
        replyPollJob?.cancel()
        panePollJob?.cancel()
        panePollJob = null
        viewModelScope.launch {
            store.clearAuth()
            _uiState.update {
                it.copy(
                    auth = null,
                    selectedThreadId = null,
                    selectedDetail = null,
                    errorMessage = null,
                    bridgeHealth = null,
                    searchRebuildResultMessage = null,
                    uploadList = null,
                    uploadActionMessage = null,
                    pendingShare = null,
                    pairedDevices = emptyList(),
                    deviceActionMessage = null,
                    labelActionMessage = null,
                    availableLabels = emptyList(),
                    selectedLabel = null,
                    selectedWorkspace = null,
                    selectedAgent = null,
                    sortOrder = ThreadSortOrder.RECENT,
                    hasOlderMessages = false,
                    isLoadingOlderMessages = false,
                    totalMessageCount = 0,
                    splitPanes = emptyList(),
                    activeSplitSlot = 0,
                    pendingNewSessionSlot = null,
                    creatingSplitSlots = emptySet(),
                    paneDetails = emptyMap(),
                    paneLoading = emptySet(),
                    paneRunStatuses = emptyMap(),
                    paneQueues = emptyMap(),
                    paneContext = emptyMap(),
                    paneSending = emptySet(),
                    paneCancelling = emptySet(),
                    paneRewinding = emptySet(),
                    paneHasOlder = emptySet(),
                    paneLoadingOlder = emptySet(),
                    paneUploading = emptySet(),
                    paneTotalMessages = emptyMap(),
                    paneCancellingQueueItem = emptyMap()
                )
            }
        }
    }



    private suspend fun handleApiError(
        err: Throwable,
        stopListLoading: Boolean = false,
        stopDetailLoading: Boolean = false
    ) {
        if (err is UnauthorizedException) {
            store.clearAuth()
            _uiState.update {
                it.copy(
                    auth = null,
                    isLoadingList = if (stopListLoading) false else it.isLoadingList,
                    isLoadingDetail = if (stopDetailLoading) false else it.isLoadingDetail,
                    errorMessage = getApplication<Application>().getString(R.string.error_unauthorized)
                )
            }
        } else {
            _uiState.update {
                it.copy(
                    isLoadingList = if (stopListLoading) false else it.isLoadingList,
                    isLoadingDetail = if (stopDetailLoading) false else it.isLoadingDetail,
                    errorMessage = err.message ?: getApplication<Application>().getString(R.string.error_network)
                )
            }
        }
    }
}