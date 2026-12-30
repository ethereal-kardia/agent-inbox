package com.agentinbox.app.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.json.Json
import com.agentinbox.app.ui.clampConversationFontScale

val Context.agentInboxDataStore: DataStore<Preferences> by preferencesDataStore(name = "agent_inbox_prefs")

data class AuthConfig(val baseUrl: String, val accessToken: String)

enum class ThemeMode { SYSTEM, LIGHT, DARK }

data class AppSettings(
    val themeMode: ThemeMode = ThemeMode.SYSTEM,
    val showThreadAvatars: Boolean = true,
    val snippetMaxLines: Int = 2,
    val defaultAgent: String = "agy",
    val defaultWorkspace: String = "",
    val shortcuts: List<ReplyShortcut> = defaultReplyShortcuts(),
    val shortcutsPerRow: Int = 6,
    val shortcutMaxRows: Int = 1,
    val composerRowHeightDp: Int = 26,
    val savedWorkspaces: List<SavedWorkspace> = emptyList(),
    val notifyOnRunFinished: Boolean = true,
    val conversationFontScale: Float = 1f,
    val inboxListFontScale: Float = 1f,
    val splitGridEnabled: Boolean = false,
    // 縦画面・横画面で別々に保存する段組み設定（1x1〜4x4、画面サイズによる制限なし）
    val splitPortraitColumns: Int = 1,
    val splitPortraitRows: Int = 1,
    val splitLandscapeColumns: Int = 2,
    val splitLandscapeRows: Int = 1
)

/** 通知ワーカーの前回観測状態（実行中スレッドと、通知済み終了時刻）。 */
data class RunWatchSnapshot(
    val activeThreadIds: Set<String> = emptySet(),
    val finishedWatermark: Long = 0L,
    // 初回観測で基準合わせが済んだか（未設定の間は通知せず watermark だけ進める）
    val baselineSet: Boolean = false
)

class AppStore(private val context: Context) {
    private val dataStore = context.agentInboxDataStore
    private val json = Json { ignoreUnknownKeys = true }

    companion object {
        private val KEY_BASE_URL = stringPreferencesKey("base_url")
        private val KEY_ACCESS_TOKEN = stringPreferencesKey("access_token")
        private val KEY_CACHED_THREADS = stringPreferencesKey("cached_threads_json")
        private val KEY_CACHED_THREAD_STATS = stringPreferencesKey("cached_thread_stats_json")
        private val KEY_THEME_MODE = stringPreferencesKey("theme_mode")
        private val KEY_SHOW_THREAD_AVATARS = booleanPreferencesKey("show_thread_avatars")
        private val KEY_SNIPPET_MAX_LINES = intPreferencesKey("snippet_max_lines")
        private val KEY_CONVERSATION_FONT_SCALE = floatPreferencesKey("conversation_font_scale")
        private val KEY_INBOX_LIST_FONT_SCALE = floatPreferencesKey("inbox_list_font_scale")
        private val KEY_DEFAULT_AGENT = stringPreferencesKey("default_agent")
        private val KEY_DEFAULT_WORKSPACE = stringPreferencesKey("default_workspace")
        private val KEY_REPLY_SHORTCUTS = stringPreferencesKey("reply_shortcuts_json")
        private val KEY_SHORTCUTS_PER_ROW = intPreferencesKey("shortcuts_per_row")
        private val KEY_SHORTCUT_MAX_ROWS = intPreferencesKey("shortcut_max_rows")
        private val KEY_COMPOSER_ROW_HEIGHT_DP = intPreferencesKey("composer_row_height_dp")
        private val KEY_THREAD_DRAFTS = stringPreferencesKey("thread_drafts_json")
        private val KEY_SAVED_WORKSPACES = stringPreferencesKey("saved_workspaces_json")
        private val KEY_SEARCH_HISTORY = stringPreferencesKey("search_history_json")
        private val KEY_NOTIFY_RUN_FINISHED = booleanPreferencesKey("notify_run_finished")
        private val KEY_RUN_WATCH_ACTIVE = stringPreferencesKey("run_watch_active_ids_json")
        private val KEY_RUN_WATCH_WATERMARK = longPreferencesKey("run_watch_watermark")
        private val KEY_RUN_WATCH_BASELINE = booleanPreferencesKey("run_watch_baseline_set")
        private val KEY_LAST_THREAD_ID = stringPreferencesKey("last_thread_id")
        private val KEY_LIST_SCROLL = stringPreferencesKey("inbox_list_scroll")
        private val KEY_SPLIT_GRID_ENABLED = booleanPreferencesKey("split_grid_enabled")
        private val KEY_SPLIT_PORTRAIT_COLUMNS = intPreferencesKey("split_portrait_columns")
        private val KEY_SPLIT_PORTRAIT_ROWS = intPreferencesKey("split_portrait_rows")
        private val KEY_SPLIT_LANDSCAPE_COLUMNS = intPreferencesKey("split_landscape_columns")
        private val KEY_SPLIT_LANDSCAPE_ROWS = intPreferencesKey("split_landscape_rows")
        private val KEY_SPLIT_PANES = stringPreferencesKey("split_panes_json")
    }

    val authFlow: Flow<AuthConfig?> = dataStore.data.map { prefs ->
        val baseUrl = prefs[KEY_BASE_URL]?.trim().orEmpty()
        val accessToken = prefs[KEY_ACCESS_TOKEN]?.trim().orEmpty()
        if (baseUrl.isNotEmpty() && accessToken.isNotEmpty()) {
            AuthConfig(baseUrl = baseUrl, accessToken = accessToken)
        } else {
            null
        }
    }

    val savedBaseUrlFlow: Flow<String> = dataStore.data.map { prefs ->
        prefs[KEY_BASE_URL].orEmpty()
    }

    val cachedThreadsFlow: Flow<List<ThreadSummary>> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_CACHED_THREADS] ?: return@map emptyList()
        runCatching {
            json.decodeFromString(ListSerializer(ThreadSummary.serializer()), raw)
        }.getOrDefault(emptyList())
    }

    val cachedThreadStatsFlow: Flow<ThreadStatsResponse?> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_CACHED_THREAD_STATS] ?: return@map null
        runCatching {
            json.decodeFromString(ThreadStatsResponse.serializer(), raw)
        }.getOrNull()
    }

    val appSettingsFlow: Flow<AppSettings> = dataStore.data.map { prefs ->
        val mode = runCatching {
            ThemeMode.valueOf(prefs[KEY_THEME_MODE] ?: ThemeMode.SYSTEM.name)
        }.getOrDefault(ThemeMode.SYSTEM)
        val showAvatars = prefs[KEY_SHOW_THREAD_AVATARS] ?: true
        val snippetLines = (prefs[KEY_SNIPPET_MAX_LINES] ?: 2).coerceIn(1, 3)
        val conversationFontScale = clampConversationFontScale(
            prefs[KEY_CONVERSATION_FONT_SCALE] ?: 1f
        )
        val inboxListFontScale = clampConversationFontScale(
            prefs[KEY_INBOX_LIST_FONT_SCALE] ?: 1f
        )
        val agent = normalizeAgentName(prefs[KEY_DEFAULT_AGENT])
        val workspace = prefs[KEY_DEFAULT_WORKSPACE].orEmpty()
        val shortcutsRaw = prefs[KEY_REPLY_SHORTCUTS]
        val shortcuts = if (shortcutsRaw.isNullOrBlank()) {
            defaultReplyShortcuts()
        } else {
            runCatching {
                json.decodeFromString(ListSerializer(ReplyShortcut.serializer()), shortcutsRaw)
            }.getOrDefault(defaultReplyShortcuts())
        }
        val perRow = (prefs[KEY_SHORTCUTS_PER_ROW] ?: 6).coerceIn(2, 8)
        val maxRows = (prefs[KEY_SHORTCUT_MAX_ROWS] ?: 1).coerceIn(1, 10)
        val composerRowHeight = (prefs[KEY_COMPOSER_ROW_HEIGHT_DP] ?: 26).coerceIn(16, 36)
        val notifyOnRunFinished = prefs[KEY_NOTIFY_RUN_FINISHED] ?: true
        val savedWorkspacesRaw = prefs[KEY_SAVED_WORKSPACES]
        val savedWorkspaces = if (savedWorkspacesRaw.isNullOrBlank()) {
            emptyList()
        } else {
            runCatching {
                json.decodeFromString(ListSerializer(SavedWorkspace.serializer()), savedWorkspacesRaw)
            }.getOrDefault(emptyList())
        }
        AppSettings(
            themeMode = mode,
            showThreadAvatars = showAvatars,
            snippetMaxLines = snippetLines,
            defaultAgent = agent,
            defaultWorkspace = workspace,
            shortcuts = shortcuts,
            shortcutsPerRow = perRow,
            shortcutMaxRows = maxRows,
            composerRowHeightDp = composerRowHeight,
            savedWorkspaces = savedWorkspaces,
            notifyOnRunFinished = notifyOnRunFinished,
            conversationFontScale = conversationFontScale,
            inboxListFontScale = inboxListFontScale,
            splitGridEnabled = prefs[KEY_SPLIT_GRID_ENABLED] ?: false,
            splitPortraitColumns = (prefs[KEY_SPLIT_PORTRAIT_COLUMNS] ?: 1).coerceIn(1, 4),
            splitPortraitRows = (prefs[KEY_SPLIT_PORTRAIT_ROWS] ?: 1).coerceIn(1, 4),
            splitLandscapeColumns = (prefs[KEY_SPLIT_LANDSCAPE_COLUMNS] ?: 2).coerceIn(1, 4),
            splitLandscapeRows = (prefs[KEY_SPLIT_LANDSCAPE_ROWS] ?: 1).coerceIn(1, 4)
        )
    }

    suspend fun saveAuth(baseUrl: String, accessToken: String) {
        dataStore.edit { prefs ->
            prefs[KEY_BASE_URL] = baseUrl.trim()
            prefs[KEY_ACCESS_TOKEN] = accessToken.trim()
        }
    }

    suspend fun clearAuth() {
        dataStore.edit { prefs ->
            prefs.remove(KEY_ACCESS_TOKEN)
            prefs.remove(KEY_CACHED_THREAD_STATS)
        }
    }

    suspend fun clearLocalCaches() {
        dataStore.edit { prefs ->
            prefs.remove(KEY_CACHED_THREADS)
            prefs.remove(KEY_CACHED_THREAD_STATS)
            prefs.remove(KEY_SEARCH_HISTORY)
        }
    }

    suspend fun saveCachedThreads(threads: List<ThreadSummary>) {
        val encoded = json.encodeToString(ListSerializer(ThreadSummary.serializer()), threads)
        dataStore.edit { prefs ->
            prefs[KEY_CACHED_THREADS] = encoded
        }
    }

    suspend fun saveCachedThreadStats(stats: ThreadStatsResponse) {
        val encoded = json.encodeToString(ThreadStatsResponse.serializer(), stats)
        dataStore.edit { prefs ->
            prefs[KEY_CACHED_THREAD_STATS] = encoded
        }
    }

    val runWatchSnapshotFlow: Flow<RunWatchSnapshot> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_RUN_WATCH_ACTIVE]
        val active = if (raw.isNullOrBlank()) {
            emptySet()
        } else {
            runCatching {
                json.decodeFromString(ListSerializer(String.serializer()), raw).toSet()
            }.getOrDefault(emptySet())
        }
        RunWatchSnapshot(
            activeThreadIds = active,
            finishedWatermark = prefs[KEY_RUN_WATCH_WATERMARK] ?: 0L,
            baselineSet = prefs[KEY_RUN_WATCH_BASELINE] ?: false
        )
    }

    suspend fun saveNotifyOnRunFinished(enabled: Boolean) {
        dataStore.edit { prefs ->
            prefs[KEY_NOTIFY_RUN_FINISHED] = enabled
        }
    }

    suspend fun saveRunWatchSnapshot(
        activeThreadIds: Set<String>,
        finishedWatermark: Long,
        baselineSet: Boolean = true
    ) {
        dataStore.edit { prefs ->
            prefs[KEY_RUN_WATCH_ACTIVE] = json.encodeToString(
                ListSerializer(String.serializer()),
                activeThreadIds.sorted()
            )
            prefs[KEY_RUN_WATCH_WATERMARK] = finishedWatermark
            prefs[KEY_RUN_WATCH_BASELINE] = baselineSet
        }
    }

    suspend fun saveThemeMode(mode: ThemeMode) {
        dataStore.edit { prefs ->
            prefs[KEY_THEME_MODE] = mode.name
        }
    }

    suspend fun saveShowThreadAvatars(show: Boolean) {
        dataStore.edit { prefs ->
            prefs[KEY_SHOW_THREAD_AVATARS] = show
        }
    }

    suspend fun saveSnippetMaxLines(lines: Int) {
        dataStore.edit { prefs ->
            prefs[KEY_SNIPPET_MAX_LINES] = lines.coerceIn(1, 3)
        }
    }

    suspend fun saveConversationFontScale(scale: Float) {
        dataStore.edit { prefs ->
            prefs[KEY_CONVERSATION_FONT_SCALE] = clampConversationFontScale(scale)
        }
    }

    suspend fun saveInboxListFontScale(scale: Float) {
        dataStore.edit { prefs ->
            prefs[KEY_INBOX_LIST_FONT_SCALE] = clampConversationFontScale(scale)
        }
    }

    suspend fun saveDefaultAgent(agent: String) {
        dataStore.edit { prefs ->
            prefs[KEY_DEFAULT_AGENT] = normalizeAgentName(agent)
        }
    }

    suspend fun saveDefaultWorkspace(workspace: String) {
        dataStore.edit { prefs ->
            prefs[KEY_DEFAULT_WORKSPACE] = workspace.trim()
        }
    }

    suspend fun saveReplyShortcuts(shortcuts: List<ReplyShortcut>) {
        val encoded = json.encodeToString(ListSerializer(ReplyShortcut.serializer()), shortcuts)
        dataStore.edit { prefs ->
            prefs[KEY_REPLY_SHORTCUTS] = encoded
        }
    }

    suspend fun saveShortcutsPerRow(columns: Int) {
        dataStore.edit { prefs ->
            prefs[KEY_SHORTCUTS_PER_ROW] = columns.coerceIn(2, 8)
        }
    }

    suspend fun saveShortcutMaxRows(rows: Int) {
        dataStore.edit { prefs ->
            prefs[KEY_SHORTCUT_MAX_ROWS] = rows.coerceIn(1, 10)
        }
    }

    suspend fun saveComposerRowHeightDp(heightDp: Int) {
        dataStore.edit { prefs ->
            prefs[KEY_COMPOSER_ROW_HEIGHT_DP] = heightDp.coerceIn(16, 36)
        }
    }

    suspend fun saveWorkspaces(workspaces: List<SavedWorkspace>) {
        val encoded = json.encodeToString(ListSerializer(SavedWorkspace.serializer()), workspaces)
        dataStore.edit { prefs ->
            prefs[KEY_SAVED_WORKSPACES] = encoded
        }
    }

    val draftsFlow: Flow<Map<String, String>> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_THREAD_DRAFTS] ?: return@map emptyMap()
        runCatching {
            json.decodeFromString(MapSerializer(String.serializer(), String.serializer()), raw)
        }.getOrDefault(emptyMap())
    }

    suspend fun saveDrafts(drafts: Map<String, String>) {
        val encoded = json.encodeToString(MapSerializer(String.serializer(), String.serializer()), drafts)
        dataStore.edit { prefs ->
            prefs[KEY_THREAD_DRAFTS] = encoded
        }
    }

    val searchHistoryFlow: Flow<List<String>> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_SEARCH_HISTORY] ?: return@map emptyList()
        runCatching {
            json.decodeFromString(ListSerializer(String.serializer()), raw)
        }.getOrDefault(emptyList())
    }

    suspend fun saveSearchHistory(history: List<String>) {
        val encoded = json.encodeToString(ListSerializer(String.serializer()), history.take(10))
        dataStore.edit { prefs ->
            prefs[KEY_SEARCH_HISTORY] = encoded
        }
    }

    /**
     * 最後に開いていたスレッド。プロセス終了をまたいで再開位置を復元するために保存する。
     * null を渡すとクリア（＝次回は一覧から）。
     */
    suspend fun saveLastThreadId(threadId: String?) {
        dataStore.edit { prefs ->
            if (threadId.isNullOrBlank()) prefs.remove(KEY_LAST_THREAD_ID) else prefs[KEY_LAST_THREAD_ID] = threadId
        }
    }

    val lastThreadIdFlow: Flow<String?> = dataStore.data.map { prefs ->
        prefs[KEY_LAST_THREAD_ID]?.takeIf { it.isNotBlank() }
    }

    /** 一覧のスクロール位置（firstVisibleItemIndex:offset）。"" なら未保存。 */
    val listScrollFlow: Flow<Pair<Int, Int>?> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_LIST_SCROLL] ?: return@map null
        val parts = raw.split(':')
        if (parts.size != 2) return@map null
        val index = parts[0].toIntOrNull() ?: return@map null
        val offset = parts[1].toIntOrNull() ?: return@map null
        index to offset
    }

    suspend fun saveListScroll(index: Int, offset: Int) {
        dataStore.edit { prefs -> prefs[KEY_LIST_SCROLL] = "$index:$offset" }
    }

    suspend fun saveSplitGridEnabled(enabled: Boolean) {
        dataStore.edit { prefs -> prefs[KEY_SPLIT_GRID_ENABLED] = enabled }
    }

    suspend fun saveSplitColumns(landscape: Boolean, columns: Int) {
        val key = if (landscape) KEY_SPLIT_LANDSCAPE_COLUMNS else KEY_SPLIT_PORTRAIT_COLUMNS
        dataStore.edit { prefs -> prefs[key] = columns.coerceIn(1, 4) }
    }

    suspend fun saveSplitRows(landscape: Boolean, rows: Int) {
        val key = if (landscape) KEY_SPLIT_LANDSCAPE_ROWS else KEY_SPLIT_PORTRAIT_ROWS
        dataStore.edit { prefs -> prefs[key] = rows.coerceIn(1, 4) }
    }

    /** グリッドのスロット配列（行優先、"" = 空き）。 */
    val splitPanesFlow: Flow<List<String>> = dataStore.data.map { prefs ->
        val raw = prefs[KEY_SPLIT_PANES] ?: return@map emptyList()
        runCatching {
            json.decodeFromString(ListSerializer(String.serializer()), raw)
        }.getOrDefault(emptyList())
    }

    suspend fun saveSplitPanes(slots: List<String>) {
        val trimmed = slots.take(16)
        val encoded = json.encodeToString(ListSerializer(String.serializer()), trimmed)
        dataStore.edit { prefs -> prefs[KEY_SPLIT_PANES] = encoded }
    }

    suspend fun getCachedThreadsOnce(): List<ThreadSummary> = cachedThreadsFlow.first()

    suspend fun getCachedThreadStatsOnce(): ThreadStatsResponse? = cachedThreadStatsFlow.first()

    suspend fun getAuthOnce(): AuthConfig? = authFlow.first()

    suspend fun getAppSettingsOnce(): AppSettings = appSettingsFlow.first()

    suspend fun applySyncedPreferences(
        defaultAgent: String,
        defaultWorkspace: String,
        savedWorkspaces: List<SavedWorkspace>,
        shortcuts: List<ReplyShortcut>?
    ) {
        val encodedWorkspaces = json.encodeToString(ListSerializer(SavedWorkspace.serializer()), savedWorkspaces)
        val encodedShortcuts = shortcuts?.let {
            json.encodeToString(ListSerializer(ReplyShortcut.serializer()), it)
        }
        dataStore.edit { prefs ->
            prefs[KEY_DEFAULT_AGENT] = normalizeAgentName(defaultAgent)
            prefs[KEY_DEFAULT_WORKSPACE] = defaultWorkspace.trim()
            prefs[KEY_SAVED_WORKSPACES] = encodedWorkspaces
            if (encodedShortcuts != null) {
                prefs[KEY_REPLY_SHORTCUTS] = encodedShortcuts
            }
        }
    }
}

fun addSearchHistoryEntry(
    current: List<String>,
    query: String,
    maxItems: Int = 10
): List<String> {
    val cleaned = query.trim()
    if (cleaned.length < 2) return current
    val deduped = current.filterNot { it.equals(cleaned, ignoreCase = true) }
    return (listOf(cleaned) + deduped).take(maxItems.coerceAtLeast(1))
}

fun removeSearchHistoryEntry(
    current: List<String>,
    query: String
): List<String> {
    val cleaned = query.trim()
    return current.filterNot { it.equals(cleaned, ignoreCase = true) }
}