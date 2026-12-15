package com.agentinbox.app.data

import kotlinx.serialization.Serializable
import kotlinx.serialization.SerialName

@Serializable
@SerialName("ThreadSummary")
data class ThreadSummary(
    val id: String,
    val agent: String,
    @SerialName("external_id")
    val externalId: String,
    val title: String,
    val snippet: String,
    val status: String,
    val workspace: String,
    @SerialName("updated_at")
    val updatedAt: String,
    val unread: Boolean,
    val starred: Boolean,
    val archived: Boolean,
    val labels: List<String> = emptyList(),
    @SerialName("message_count")
    val messageCount: Int = 0,
    val pinned: Boolean = false,
    @SerialName("custom_title")
    val customTitle: String? = null,
    val note: String? = null,
    @SerialName("snooze_until")
    val snoozeUntil: String? = null,
    @SerialName("exec_policy")
    val execPolicy: String = EXEC_POLICY_YOLO
)

@Serializable
@SerialName("ThreadMessage")
data class ThreadMessage(
    val id: String,
    val role: String,
    val content: String,
    @SerialName("tool_name")
    val toolName: String? = null,
    val timestamp: String
)

@Serializable
@SerialName("ThreadDetail")
data class ThreadDetail(
    val id: String,
    val agent: String,
    @SerialName("external_id")
    val externalId: String,
    val title: String,
    val snippet: String,
    val status: String,
    val workspace: String,
    @SerialName("updated_at")
    val updatedAt: String,
    val unread: Boolean,
    val starred: Boolean,
    val archived: Boolean,
    val labels: List<String> = emptyList(),
    @SerialName("message_count")
    val messageCount: Int = 0,
    val pinned: Boolean = false,
    @SerialName("custom_title")
    val customTitle: String? = null,
    val note: String? = null,
    @SerialName("snooze_until")
    val snoozeUntil: String? = null,
    @SerialName("exec_policy")
    val execPolicy: String = EXEC_POLICY_YOLO,
    val messages: List<ThreadMessage> = emptyList()
)

@Serializable
@SerialName("ThreadMessagesResponse")
data class ThreadMessagesResponse(
    @SerialName("thread_id")
    val threadId: String,
    val items: List<ThreadMessage> = emptyList(),
    val total: Int = 0,
    val limit: Int = 50,
    val offset: Int = 0,
    @SerialName("has_more")
    val hasMore: Boolean = false
)

@Serializable
@SerialName("ThreadExportResponse")
data class ThreadExportResponse(
    @SerialName("thread_id")
    val threadId: String,
    val filename: String,
    val markdown: String,
    @SerialName("message_count")
    val messageCount: Int = 0
)

@Serializable
@SerialName("ThreadListResponse")
data class ThreadListResponse(
    val items: List<ThreadSummary>,
    val total: Int,
    val limit: Int,
    val offset: Int
)

@Serializable
@SerialName("ThreadStatePatch")
data class ThreadStatePatch(
    val unread: Boolean? = null,
    val starred: Boolean? = null,
    val archived: Boolean? = null,
    val labels: List<String>? = null,
    val pinned: Boolean? = null,
    @SerialName("custom_title")
    val customTitle: String? = null,
    val note: String? = null,
    @SerialName("snooze_until")
    val snoozeUntil: String? = null,
    @SerialName("exec_policy")
    val execPolicy: String? = null
)

@Serializable
@SerialName("BulkThreadStateRequest")
data class BulkThreadStateRequest(
    @SerialName("thread_ids")
    val threadIds: List<String>,
    val patch: ThreadStatePatch
)

@Serializable
@SerialName("BulkThreadStateResponse")
data class BulkThreadStateResponse(
    @SerialName("updated_ids")
    val updatedIds: List<String> = emptyList(),
    @SerialName("not_found_ids")
    val notFoundIds: List<String> = emptyList(),
    @SerialName("updated_count")
    val updatedCount: Int = 0
)

@Serializable
@SerialName("PairExchangeRequest")
data class PairExchangeRequest(
    @SerialName("pair_token")
    val pairToken: String,
    @SerialName("device_name")
    val deviceName: String = "Android"
)

@Serializable
@SerialName("PairExchangeResponse")
data class PairExchangeResponse(
    @SerialName("access_token")
    val accessToken: String,
    @SerialName("token_type")
    val tokenType: String = "bearer",
    @SerialName("expires_at")
    val expiresAt: String
)

@Serializable
@SerialName("QrPairPayload")
data class QrPairPayload(
    val v: Int = 1,
    val host: String,
    val token: String
)

@Serializable
@SerialName("ThreadReplyRequest")
data class ThreadReplyRequest(
    val message: String
)

/** 実行中キューへ積む本文（bridge の ThreadQueueAddRequest と同形）。 */
@Serializable
@SerialName("ThreadQueueAddRequest")
data class ThreadQueueAddRequest(
    val message: String
)

@Serializable
@SerialName("ThreadReplyResponse")
data class ThreadReplyResponse(
    @SerialName("thread_id")
    val threadId: String,
    val status: String,
    val pid: Int,
    @SerialName("queued_at")
    val queuedAt: String
)

@Serializable
@SerialName("ModelOption")
data class ModelOption(
    val id: String,
    val label: String,
    @SerialName("default_context_length")
    val defaultContextLength: Int? = null,
    @SerialName("max_context_length")
    val maxContextLength: Int? = null,
    @SerialName("context_options")
    val contextOptions: List<Int> = emptyList(),
    @SerialName("default_reasoning")
    val defaultReasoning: String? = null,
    @SerialName("reasoning_options")
    val reasoningOptions: List<String> = emptyList()
)

@Serializable
@SerialName("AgentModelsResponse")
data class AgentModelsResponse(
    val agent: String,
    val models: List<ModelOption> = emptyList()
)

@Serializable
@SerialName("ThreadCreateRequest")
data class ThreadCreateRequest(
    val agent: String,
    val prompt: String,
    val workspace: String? = null,
    val model: String? = null,
    @SerialName("context_length")
    val contextLength: Int? = null,
    @SerialName("reasoning_effort")
    val reasoningEffort: String? = null,
    @SerialName("exec_policy")
    val execPolicy: String = EXEC_POLICY_YOLO
)

@Serializable
@SerialName("ThreadCreateResponse")
data class ThreadCreateResponse(
    val agent: String,
    val status: String,
    val pid: Int,
    @SerialName("queued_at")
    val queuedAt: String
)

@Serializable
@SerialName("ThreadCancelResponse")
data class ThreadCancelResponse(
    @SerialName("thread_id")
    val threadId: String,
    val cancelled: Boolean,
    val status: String
)

@Serializable
@SerialName("ThreadRewindRequest")
data class ThreadRewindRequest(
    @SerialName("message_id")
    val messageId: String,
    val inclusive: Boolean = false
)

@Serializable
@SerialName("ThreadRewindResponse")
data class ThreadRewindResponse(
    @SerialName("thread_id")
    val threadId: String,
    @SerialName("message_id")
    val messageId: String,
    @SerialName("removed_count")
    val removedCount: Int = 0
)

@Serializable
@SerialName("UploadResponse")
data class UploadResponse(
    val path: String,
    val filename: String,
    @SerialName("mime_type")
    val mimeType: String = "application/octet-stream",
    val size: Int = 0
)

@Serializable
enum class ShortcutActionType {
    INPUT_TEXT,
    SEND_TEXT,
    PREV_SESSION,
    NEXT_SESSION,
    ARCHIVE,
    TOGGLE_PIN,
    TOGGLE_STAR,
    TOGGLE_UNREAD,
    SNOOZE,
    LABELS,
    NOTE,
    EXPORT,
    RELOAD;

    /** スレッドを開いている時だけ意味があるアクション（新規セッション画面では隠す）。 */
    val isThreadAction: Boolean
        get() = this != INPUT_TEXT && this != SEND_TEXT &&
            this != PREV_SESSION && this != NEXT_SESSION

    /** 入力テキストを持たないアクション（編集ダイアログで本文欄を出さない）。 */
    val isActionOnly: Boolean
        get() = this != INPUT_TEXT && this != SEND_TEXT
}

@Serializable
data class ReplyShortcut(
    val id: String,
    val label: String,
    val text: String = "",
    val action: ShortcutActionType = ShortcutActionType.INPUT_TEXT
)

fun defaultReplyShortcuts(): List<ReplyShortcut> = listOf(
    ReplyShortcut(id = "default-1", label = "1", text = "1", action = ShortcutActionType.INPUT_TEXT),
    ReplyShortcut(id = "default-2", label = "2", text = "2", action = ShortcutActionType.INPUT_TEXT),
    ReplyShortcut(id = "default-3", label = "3", text = "3", action = ShortcutActionType.INPUT_TEXT),
    ReplyShortcut(id = "default-4", label = "4", text = "4", action = ShortcutActionType.INPUT_TEXT),
    ReplyShortcut(id = "default-5", label = "5", text = "5", action = ShortcutActionType.INPUT_TEXT),
    ReplyShortcut(id = "default-6", label = "6", text = "6", action = ShortcutActionType.INPUT_TEXT)
)

@Serializable
@SerialName("WorkspaceBrowseEntry")
data class WorkspaceBrowseEntry(
    val name: String,
    val path: String
)

@Serializable
@SerialName("WorkspaceBrowseResponse")
data class WorkspaceBrowseResponse(
    @SerialName("current_path")
    val currentPath: String,
    @SerialName("current_label")
    val currentLabel: String,
    @SerialName("parent_path")
    val parentPath: String? = null,
    @SerialName("home_path")
    val homePath: String = "",
    val directories: List<WorkspaceBrowseEntry> = emptyList()
)

@Serializable
data class SavedWorkspace(
    val path: String,
    val alias: String = "",
    val pinned: Boolean = false,
    val lastUsedAt: Long = 0L
) {
    fun shortPath(homePath: String = ""): String {
        val cleanPath = path.trimEnd('/')
        val cleanHome = homePath.trimEnd('/')
        if (cleanPath.isEmpty()) return "~ (Home)"
        if (cleanHome.isNotEmpty()) {
            if (cleanPath == cleanHome) return "~ (Home)"
            if (cleanPath.startsWith("$cleanHome/")) {
                return "~/${cleanPath.removePrefix("$cleanHome/")}"
            }
        }
        return path
    }

    fun displayTitle(homePath: String = ""): String {
        val name = alias.trim()
        return if (name.isNotEmpty()) name else shortPath(homePath)
    }
}

@Serializable
data class SyncedWorkspace(
    val path: String,
    val alias: String = "",
    val pinned: Boolean = false,
    @SerialName("last_used_at")
    val lastUsedAt: Long = 0L
) {
    fun toSavedWorkspace(): SavedWorkspace = SavedWorkspace(
        path = path,
        alias = alias,
        pinned = pinned,
        lastUsedAt = lastUsedAt
    )
}

fun SavedWorkspace.toSyncedWorkspace(): SyncedWorkspace = SyncedWorkspace(
    path = path,
    alias = alias,
    pinned = pinned,
    lastUsedAt = lastUsedAt
)

@Serializable
data class UserPreferencesPayload(
    @SerialName("default_agent")
    val defaultAgent: String = "agy",
    @SerialName("default_workspace")
    val defaultWorkspace: String = "",
    @SerialName("saved_workspaces")
    val savedWorkspaces: List<SyncedWorkspace> = emptyList(),
    val shortcuts: List<ReplyShortcut>? = null
)

@Serializable
data class UserPreferencesResponse(
    @SerialName("default_agent")
    val defaultAgent: String = "agy",
    @SerialName("default_workspace")
    val defaultWorkspace: String = "",
    @SerialName("saved_workspaces")
    val savedWorkspaces: List<SyncedWorkspace> = emptyList(),
    val shortcuts: List<ReplyShortcut>? = null,
    @SerialName("updated_at")
    val updatedAt: Double? = null
)

@Serializable
@SerialName("SearchIndexStats")
data class SearchIndexStats(
    @SerialName("indexed_conversations")
    val indexedConversations: Int = 0,
    @SerialName("indexed_documents")
    val indexedDocuments: Int = 0,
    @SerialName("db_size_bytes")
    val dbSizeBytes: Long = 0L
)

@Serializable
@SerialName("BridgeHealthResponse")
data class BridgeHealthResponse(
    val status: String = "ok",
    val version: String = "",
    @SerialName("started_at")
    val startedAt: String = "",
    @SerialName("uptime_seconds")
    val uptimeSeconds: Long = 0L,
    val agents: Map<String, Int> = emptyMap(),
    @SerialName("enabled_agents")
    val enabledAgents: List<String> = emptyList(),
    @SerialName("total_threads")
    val totalThreads: Int = 0,
    @SerialName("search_index")
    val searchIndex: SearchIndexStats? = null,
    @SerialName("state_db_size_bytes")
    val stateDbSizeBytes: Long? = null,
    @SerialName("active_devices")
    val activeDevices: Int? = null,
    @SerialName("disk_free_bytes")
    val diskFreeBytes: Long? = null,
    @SerialName("disk_total_bytes")
    val diskTotalBytes: Long? = null
)

@Serializable
@SerialName("ThreadStatsResponse")
data class ThreadStatsResponse(
    val total: Int = 0,
    val active: Int = 0,
    val archived: Int = 0,
    val unread: Int = 0,
    val pinned: Int = 0,
    val starred: Int = 0,
    val running: Int = 0,
    val snoozed: Int = 0,
    @SerialName("by_agent")
    val byAgent: Map<String, Int> = emptyMap()
)

fun formatFilterChipLabel(baseLabel: String, count: Int?): String {
    if (count == null || count <= 0) return baseLabel
    return "$baseLabel ($count)"
}

@Serializable
@SerialName("SearchIndexRebuildResponse")
data class SearchIndexRebuildResponse(
    val status: String = "ok",
    val indexed: Int = 0,
    val skipped: Int = 0,
    val removed: Int = 0,
    @SerialName("indexed_conversations")
    val indexedConversations: Int = 0,
    @SerialName("indexed_documents")
    val indexedDocuments: Int = 0,
    @SerialName("db_size_bytes")
    val dbSizeBytes: Long = 0L
)

@Serializable
@SerialName("StaleThreadsResponse")
data class StaleThreadsResponse(
    val days: Int = 30,
    @SerialName("exclude_pinned")
    val excludePinned: Boolean = true,
    @SerialName("exclude_starred")
    val excludeStarred: Boolean = true,
    val total: Int = 0,
    val items: List<ThreadSummary> = emptyList()
)
@Serializable
@SerialName("ThreadRunStatus")
data class ThreadRunStatus(
    @SerialName("thread_id")
    val threadId: String,
    val agent: String? = null,
    val running: Boolean = false,
    val pid: Int? = null,
    @SerialName("started_at")
    val startedAt: String? = null,
    @SerialName("finished_at")
    val finishedAt: String? = null,
    @SerialName("elapsed_seconds")
    val elapsedSeconds: Double = 0.0,
    @SerialName("exit_code")
    val exitCode: Int? = null,
    val tail: List<String> = emptyList(),
    @SerialName("log_path")
    val logPath: String? = null,
    val workspace: String? = null
) {
    /** 表示用の経過時間（1時間超は h:mm:ss）。 */
    fun elapsedLabel(): String {
        val total = elapsedSeconds.toLong().coerceAtLeast(0L)
        val h = total / 3600
        val m = (total % 3600) / 60
        val s = total % 60
        return if (h > 0) String.format("%d:%02d:%02d", h, m, s) else String.format("%02d:%02d", m, s)
    }

    /** 直近ログの最終行（空行は除外済み）。 */
    fun latestLine(): String? = tail.lastOrNull { it.isNotBlank() }

    /**
     * 終了済みで失敗（exit_code != 0）か。
     * 停止・中断（シグナル由来）は「失敗」ではないので除外する（B121）。
     * スマホの停止ボタンは SIGTERM(-15) / SIGKILL(-9) で run を終えるため、
     * これを含めると停止直後に画面が赤い「失敗」になる。
     */
    fun failed(): Boolean =
        !running && exitCode != null && exitCode != 0 && !isInterruptedExit(exitCode)
}

/**
 * 停止・中断で終わった run の終了コード。
 * - -15 / -9: subprocess が返す -SIGTERM / -SIGKILL（bridge の cancel が送るもの）
 * - 143 / 137: シェル経由で現れる 128+signal（SIGTERM / SIGKILL）
 * - 130: Ctrl-C / SIGINT 相当（対話シェルで起動された場合）
 *
 * 通知（B112）とスレッド詳細の実行カード（B121）の両方がこの1箇所を参照する。
 */
val INTERRUPTED_EXIT_CODES: Set<Int> = setOf(-15, -9, 130, 137, 143)

/** 停止・中断で終わった run か（＝ユーザー操作やサービス停止の結果で、失敗ではない）。 */
fun isInterruptedExit(exitCode: Int?): Boolean =
    exitCode != null && exitCode in INTERRUPTED_EXIT_CODES

@Serializable
@SerialName("ActiveRunsResponse")
data class ActiveRunsResponse(
    val runs: List<ThreadRunStatus> = emptyList(),
    val total: Int = 0
)

/**
 * 実行中キュー（bridge B52）の1件。
 * アプリ側では「未実行の指示」として本文プレビューと取り消しボタンにだけ使う。
 */
@Serializable
@SerialName("ThreadQueueItem")
data class ThreadQueueItem(
    val id: String,
    @SerialName("thread_id")
    val threadId: String,
    val message: String,
    @SerialName("created_at")
    val createdAt: String = "",
    val position: Int = 0
)

@Serializable
@SerialName("ThreadQueueResponse")
data class ThreadQueueResponse(
    @SerialName("thread_id")
    val threadId: String,
    val items: List<ThreadQueueItem> = emptyList(),
    val total: Int = 0,
    val running: Boolean = false
)

@Serializable
@SerialName("ThreadQueueAddResponse")
data class ThreadQueueAddResponse(
    @SerialName("thread_id")
    val threadId: String,
    @SerialName("item_id")
    val itemId: String,
    /** queued = 実行中 run の後ろに積んだ / dispatched = 空いていたので即時実行 */
    val status: String = "queued",
    val pid: Int? = null,
    val position: Int = 0,
    val total: Int = 0
)

@Serializable
@SerialName("ThreadQueueDeleteResponse")
data class ThreadQueueDeleteResponse(
    @SerialName("thread_id")
    val threadId: String,
    @SerialName("item_id")
    val itemId: String,
    val removed: Boolean = false,
    val status: String = "not_found",
    val remaining: Int = 0
)

/** 返信を「今すぐ送る」か「キューに積む」か。 */
enum class ReplyRoute { SEND_NOW, ENQUEUE }

/**
 * そのスレッドで run が走っている最中の送信は、bridge の /reply を叩かず
 * /queue に積む（B53）。実行中でなければ従来どおり即時送信。
 */
fun resolveReplyRoute(isRunActive: Boolean): ReplyRoute =
    if (isRunActive) ReplyRoute.ENQUEUE else ReplyRoute.SEND_NOW

/**
 * bridge の `/reply` が 409 を返した時の扱い（B107）。
 *
 * 端末が持っている実行中判定（詳細の status / runStatus）は、別端末が始めた run や
 * 詳細取得〜送信のあいだに始まった run を拾えず古いままになる。その状態で
 * `SEND_NOW` すると bridge は二重 dispatch 防止のため 409 で拒否するので、
 * 指示を捨てずにキューへ積み直す（N2）。409 以外は従来どおりエラー表示。
 */
fun shouldQueueAfterReplyConflict(statusCode: Int?): Boolean = statusCode == 409

/**
 * ライブ追跡を続けるべきか。run が終わってもキューが残っていれば
 * bridge が自動で次を dispatch するので、監視を打ち切らない。
 */
fun shouldKeepPolling(running: Boolean, queuedCount: Int): Boolean =
    running || queuedCount > 0

/**
 * 返信ポーリング（startReplyPolling）の期限を、直前の観測結果で更新する。
 *
 * ループは安全上限（REPLY_POLL_MAX_MINUTES）だけで抜けていたため、上限を超えて
 * 走り続ける run は「まだ実行中」を実測していても60分で追跡を打ち切っていた。
 * 打ち切られると /run・詳細・使用量の更新が止まり、完了しても画面は実行カードのまま
 * 経過時間だけ進み続ける（N1/N2。放置運用では致命的）。
 * 実行中かキュー残を実測している間は期限を now + 上限へ更新して次の観測を続ける。
 * 観測できなくなったら期限は更新されず既定どおり抜ける（無限ポーリングを防ぐ）。
 */
fun replyPollDeadlineAfterObservation(
    nowMillis: Long,
    deadlineMillis: Long,
    maxMillis: Long,
    running: Boolean,
    queuedCount: Int
): Long = if (shouldKeepPolling(running, queuedCount)) {
    maxOf(deadlineMillis, nowMillis + maxMillis)
} else {
    deadlineMillis
}

/**
 * cancel 成功後にライブ追跡を再開すべきか（N2）。
 *
 * bridge の `/cancel` は「いま走っている run」を止めるだけで、実行中キュー(N2)は
 * reaper が run 終了直後に次を dispatch するため止まらない（実測: 隔離 :8766 で
 * cancel 後も残り2件が順に走り、終了履歴が3件になった）。ところがアプリ側は
 * cancel 成功で `replyPollJob` を止めたまま追跡を再開していなかったため、
 * キューが続いている間も画面は idle のまま（進捗・停止・完了表示が出ない）で、
 * 「止めたのに裏で走り続けているのが見えない」状態になっていた。
 *
 * run / queue の取得に失敗した項目は null。run が生きているか、キューが残っていれば再開する
 * （両方不明なら再開しない＝従来動作）。
 *
 * B200: この判定は「いま実行中/キュー残として表示し、楽観的に実行中表示へ戻すか」にだけ使う。
 * ライブ追跡を始めるかどうかの門には使えない（[cancelTrackingPlan] を参照）。
 */
fun shouldResumeTrackingAfterCancel(runRunning: Boolean?, queuedCount: Int?): Boolean =
    runRunning == true || (queuedCount ?: 0) > 0

/**
 * cancel 成功後のライブ追跡の扱い（N2/B200）。
 *
 * `resumeTrackingAfterCancel` は従来 `shouldResumeTrackingAfterCancel(run?.running, queue?.total)`
 * が false なら追跡を再開しなかった。しかしこの一発の観測は「何も走っていない」ことを保証しない:
 * - bridge の `pump` はキュー項目を先頭から pop してから `_active_procs`/`_runs` に登録するため、
 *   その間（実測 0.5〜2.3ms、0.5 秒に拡大したプローブでは 49 サンプル中 20 サンプルが該当）は
 *   `/run` が running=false、`/queue` が total=0 を返す。その直後に項目は実行される。
 * - `/run` や `/queue` の取得が一時的に失敗すると null になり、`(false, 0)` と同じ判定になる
 *   （既存テスト bothUnknownDoesNotStartPolling が「再開しない」を固定していた）。
 * 追跡を始めても、実際に何も走っていなければ poll は3回の空観測で終了する（追加コストは
 * 最大3ポーリング）。取りこぼすと「止めたのに指示が裏で走り、進捗・停止・完了が画面に出ない」
 * 状態が続くため、開始は常に true に倒し、楽観的な実行中表示だけを観測結果で切り替える。
 */
data class CancelTrackingPlan(
    val startTracking: Boolean,
    val optimisticRunning: Boolean
)

fun cancelTrackingPlan(runRunning: Boolean?, queuedCount: Int?): CancelTrackingPlan =
    CancelTrackingPlan(
        startTracking = true,
        optimisticRunning = shouldResumeTrackingAfterCancel(runRunning, queuedCount)
    )

/**
 * キュー項目の取り消し応答（`removed`）から、ライブ追跡を始めるべきかを判定する（N2）。
 *
 * bridge の `DELETE .../queue/{item_id}` は、項目が既に dispatch 決定済み
 * （pump が先頭を原子的に確保した後・B76）だと `removed=false / status="not_found"` を返す。
 * このとき指示はもう走っている（`/threads/{id}/run` は running=true、実測あり）。
 * アプリがこれを「消えた」と扱うと、走っている run の進捗・停止・完了が画面に出ないまま
 * 「取り消せた」と見える（B115 の cancel 後と同じ穴）。`removed=false` は追跡を始める。
 * なお dispatch 決定の直後は run がまだ `/run` に現れない窓があるため、この判定は
 * `shouldResumeTrackingAfterCancel(false, 0)` に頼らず無条件に追跡を始める必要がある。
 */
fun shouldResumeTrackingAfterQueueCancel(removed: Boolean): Boolean = !removed

/** キュー表示用の1行プレビュー（長すぎる指示は折る）。 */
fun queuePreview(message: String, limit: Int = 60): String {
    val oneLine = message.replace(Regex("\\s+"), " ").trim()
    return if (oneLine.length <= limit) oneLine else oneLine.take(limit) + "…"
}

/** 終了済み run のカードを表示しておく時間（実行中は常に表示）。 */
const val RUN_FINISHED_VISIBLE_MS = 120_000L

/** ISO8601 文字列を epoch ミリ秒へ。失敗時は null。 */
fun parseIsoMillis(value: String): Long? =
    runCatching { java.time.OffsetDateTime.parse(value).toInstant().toEpochMilli() }.getOrNull()

/** 実行中、または終了直後だけカードを出す判定。 */
fun ThreadRunStatus?.isWorthShowing(nowMillis: Long, visibleWindowMs: Long = RUN_FINISHED_VISIBLE_MS): Boolean {
    val run = this ?: return false
    if (run.running) return true
    val finished = run.finishedAt?.let(::parseIsoMillis) ?: return false
    return nowMillis - finished in 0..visibleWindowMs
}

/**
 * 指定スレッドに属する runStatus だけを返す（別スレッドの実行状態を持ち越さない）。
 *
 * スレッドを切り替えた直後は前のスレッドの runStatus が残っていることがあるため、
 * 実行カードの表示・返信のキュー判定は必ずこの関数を通す。
 */
fun runStatusForThread(run: ThreadRunStatus?, threadId: String?): ThreadRunStatus? {
    if (run == null || threadId == null) return null
    return if (run.threadId == threadId) run else null
}

/** 表示中スレッドの実行カードを出すか。別スレッドの runStatus は無視する。 */
fun shouldShowRunCardForThread(
    detailThreadId: String,
    detailIsRunning: Boolean,
    runStatus: ThreadRunStatus?,
    nowMillis: Long
): Boolean = detailIsRunning || runStatusForThread(runStatus, detailThreadId).isWorthShowing(nowMillis)

/** 表示中スレッドが実行中か（詳細の status またはそのスレッドの runStatus）。 */
fun isRunActiveForThread(
    detailStatus: String?,
    runStatus: ThreadRunStatus?,
    threadId: String?
): Boolean = detailStatus == "running" || runStatusForThread(runStatus, threadId)?.running == true

/** 経過秒は startedAt から毎秒計算し直す（ポーリング間隔に依存させない）。 */
fun liveElapsedSeconds(run: ThreadRunStatus, nowMillis: Long): Long {
    val start = run.startedAt?.let { parseIsoMillis(it) }
    if (start != null) return ((nowMillis - start) / 1000).coerceAtLeast(0L)
    return run.elapsedSeconds.toLong().coerceAtLeast(0L)
}

/** mm:ss（1時間以上は h:mm:ss）。 */
fun formatElapsed(seconds: Long): String {
    val total = seconds.coerceAtLeast(0L)
    val h = total / 3600
    val m = (total % 3600) / 60
    val s = total % 60
    return if (h > 0) String.format("%d:%02d:%02d", h, m, s) else String.format("%02d:%02d", m, s)
}
