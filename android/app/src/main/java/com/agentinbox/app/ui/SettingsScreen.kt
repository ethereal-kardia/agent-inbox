package com.agentinbox.app.ui

import android.content.Intent
import android.net.Uri
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Logout
import androidx.compose.material.icons.filled.BugReport
import androidx.compose.material.icons.filled.SystemUpdate
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import kotlin.math.abs
import kotlin.math.roundToInt
import com.agentinbox.app.BuildConfig
import com.agentinbox.app.R
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.ThemeMode
import java.net.URLEncoder
import kotlinx.coroutines.launch

@Composable
private fun TextSizeSettingRow(
    label: String,
    scale: Float,
    onScaleChange: (Float) -> Unit
) {
    // ドラッグ中はDataStoreに書かず、指を離した時だけ通知する。
    var localPercent by remember(scale) { mutableFloatStateOf(scale * 100f) }
    var manualText by remember(scale) { mutableStateOf((scale * 100f).roundToInt().toString()) }

    val applyPercent: (Float) -> Unit = { raw ->
        val clamped = clampConversationFontScale(raw / 100f)
        localPercent = clamped * 100f
        manualText = (clamped * 100f).roundToInt().toString()
        onScaleChange(clamped)
    }

    fun applyManual() {
        val parsed = manualText.toIntOrNull() ?: return
        if (parsed > 0) applyPercent(parsed.toFloat())
    }

    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = label,
                style = MaterialTheme.typography.titleSmall,
                modifier = Modifier.weight(1f)
            )
            Text(
                text = conversationZoomPercentText(localPercent / 100f),
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary
            )
            TextButton(
                onClick = {
                    applyPercent(DEFAULT_CONVERSATION_FONT_SCALE * 100f)
                }
            ) {
                Text(stringResource(R.string.reset_title))
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf(50, 100, 200).forEach { pct ->
                FilterChip(
                    selected = abs(localPercent - pct) < 0.5f,
                    onClick = { applyPercent(pct.toFloat()) },
                    label = { Text("$pct%") }
                )
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedTextField(
                value = manualText,
                onValueChange = { input ->
                    manualText = input.filter { it.isDigit() }.take(3)
                },
                label = { Text(stringResource(R.string.text_size_manual_hint)) },
                suffix = { Text("%") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(
                    keyboardType = KeyboardType.Number,
                    imeAction = ImeAction.Done
                ),
                keyboardActions = KeyboardActions(onDone = { applyManual() }),
                modifier = Modifier.weight(1f)
            )
            OutlinedButton(onClick = { applyManual() }) {
                Text(stringResource(R.string.text_size_apply))
            }
        }
        Slider(
            value = localPercent,
            onValueChange = {
                localPercent = it
                manualText = it.roundToInt().toString()
            },
            onValueChangeFinished = {
                onScaleChange(roundToIntPercent(localPercent) / 100f)
            },
            valueRange = MIN_CONVERSATION_FONT_SCALE * 100f..MAX_CONVERSATION_FONT_SCALE * 100f,
            modifier = Modifier.fillMaxWidth()
        )
    }
}

private fun roundToIntPercent(percent: Float): Float = percent.roundToInt().toFloat()

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    state: InboxUiState,
    onBack: () -> Unit,
    onThemeModeChange: (ThemeMode) -> Unit,
    onShowThreadAvatarsChange: (Boolean) -> Unit,
    onNotifyOnRunFinishedChange: (Boolean) -> Unit,
    onSnippetMaxLinesChange: (Int) -> Unit,
    onInboxListFontScaleChange: (Float) -> Unit = {},
    onConversationFontScaleChange: (Float) -> Unit = {},
    onSplitGridEnabledChange: (Boolean) -> Unit = {},
    onSplitColumnsChange: (Boolean, Int) -> Unit = { _, _ -> },
    onSplitRowsChange: (Boolean, Int) -> Unit = { _, _ -> },
    onDefaultAgentChange: (String) -> Unit,
    onDefaultWorkspaceChange: (String) -> Unit,
    onBrowseWorkspaces: (String?) -> Unit,
    onUpsertWorkspace: (path: String, alias: String, pinned: Boolean, markUsed: Boolean) -> Unit,
    onToggleWorkspacePin: (String) -> Unit,
    onRemoveWorkspace: (String) -> Unit,
    onShortcutsChange: (List<ReplyShortcut>) -> Unit,
    onShortcutsPerRowChange: (Int) -> Unit,
    onShortcutMaxRowsChange: (Int) -> Unit = {},
    onComposerRowHeightDpChange: (Int) -> Unit = {},
    onCheckUpdate: () -> Unit,
    onInstallUpdate: () -> Unit,
    onDisconnect: () -> Unit,
    onClearError: () -> Unit,
    onHealthCheck: () -> Unit,
    onRebuildSearchIndex: () -> Unit,
    onClearSearchRebuildMessage: () -> Unit,
    onClearLocalCache: () -> Unit = {},
    onRefreshUploads: () -> Unit,
    onDeleteUpload: (String) -> Unit,
    onCleanupUploads: (Int) -> Unit,
    onClearUploadActionMessage: () -> Unit,
    onRefreshStaleThreads: () -> Unit = {},
    onArchiveStaleThreads: () -> Unit = {},
    onRefreshDevices: () -> Unit = {},
    onRevokeDevice: (String) -> Unit = {},
    onClearDeviceActionMessage: () -> Unit = {},
    onRefreshLabels: () -> Unit = {},
    onRenameLabel: (String, String) -> Unit = { _, _ -> },
    onDeleteLabel: (String) -> Unit = {},
    onClearLabelActionMessage: () -> Unit = {}
) {
    BackHandler(onBack = onBack)

    val context = LocalContext.current
    val clipboardManager = LocalClipboardManager.current
    val snackbarHostState = remember { SnackbarHostState() }
    val coroutineScope = rememberCoroutineScope()
    val savedMsg = stringResource(R.string.settings_saved)
    val feedbackFallbackMsg = stringResource(R.string.feedback_browser_fallback)

    var showDisconnectDialog by remember { mutableStateOf(false) }
    var showFeedbackDialog by remember { mutableStateOf(false) }
    var feedbackIsBug by remember { mutableStateOf(true) }
    var feedbackTitle by remember { mutableStateOf("") }
    var feedbackBody by remember { mutableStateOf("") }

    LaunchedEffect(state.errorMessage) {
        val msg = state.errorMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            onClearError()
        }
    }

    LaunchedEffect(Unit) {
        onHealthCheck()
        onRefreshUploads()
        onRefreshStaleThreads()
        onRefreshDevices()
    }

    LaunchedEffect(state.searchRebuildResultMessage) {
        val msg = state.searchRebuildResultMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            onClearSearchRebuildMessage()
        }
    }

    LaunchedEffect(state.deviceActionMessage) {
        val msg = state.deviceActionMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            onClearDeviceActionMessage()
        }
    }

    LaunchedEffect(state.uploadActionMessage) {
        val msg = state.uploadActionMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            onClearUploadActionMessage()
        }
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

    if (showFeedbackDialog) {
        AlertDialog(
            onDismissRequest = { showFeedbackDialog = false },
            title = { Text(stringResource(R.string.feedback_dialog_title)) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        FilterChip(
                            selected = feedbackIsBug,
                            onClick = { feedbackIsBug = true },
                            label = { Text(stringResource(R.string.feedback_type_bug)) }
                        )
                        FilterChip(
                            selected = !feedbackIsBug,
                            onClick = { feedbackIsBug = false },
                            label = { Text(stringResource(R.string.feedback_type_feature)) }
                        )
                    }
                    OutlinedTextField(
                        value = feedbackTitle,
                        onValueChange = { feedbackTitle = it },
                        label = { Text(stringResource(R.string.feedback_title_label)) },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth()
                    )
                    OutlinedTextField(
                        value = feedbackBody,
                        onValueChange = { feedbackBody = it },
                        label = { Text(stringResource(R.string.feedback_body_label)) },
                        minLines = 3,
                        maxLines = 6,
                        modifier = Modifier.fillMaxWidth()
                    )
                    Text(
                        text = stringResource(R.string.feedback_env_notice),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val issueUrl = buildFeedbackIssueUrl(
                        isBug = feedbackIsBug,
                        title = feedbackTitle,
                        body = feedbackBody
                    )
                    val fallbackText = buildFeedbackIssueBody(feedbackBody)
                    showFeedbackDialog = false
                    feedbackTitle = ""
                    feedbackBody = ""
                    runCatching {
                        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(issueUrl)))
                    }.onFailure {
                        clipboardManager.setText(AnnotatedString(fallbackText))
                        coroutineScope.launch {
                            snackbarHostState.showSnackbar(feedbackFallbackMsg)
                        }
                    }
                }) {
                    Text(stringResource(R.string.feedback_submit_github))
                }
            },
            dismissButton = {
                TextButton(onClick = { showFeedbackDialog = false }) {
                    Text(stringResource(R.string.cancel))
                }
            }
        )
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        text = stringResource(R.string.settings_title),
                        fontWeight = FontWeight.Bold
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = stringResource(R.string.settings_back)
                        )
                    }
                }
            )
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            // Section 1: Display
            SettingsSectionTitle(stringResource(R.string.settings_section_display))
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = stringResource(R.string.settings_theme),
                            style = MaterialTheme.typography.titleSmall
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            FilterChip(
                                selected = state.settings.themeMode == ThemeMode.SYSTEM,
                                onClick = { onThemeModeChange(ThemeMode.SYSTEM) },
                                label = { Text(stringResource(R.string.settings_theme_system)) }
                            )
                            FilterChip(
                                selected = state.settings.themeMode == ThemeMode.LIGHT,
                                onClick = { onThemeModeChange(ThemeMode.LIGHT) },
                                label = { Text(stringResource(R.string.settings_theme_light)) }
                            )
                            FilterChip(
                                selected = state.settings.themeMode == ThemeMode.DARK,
                                onClick = { onThemeModeChange(ThemeMode.DARK) },
                                label = { Text(stringResource(R.string.settings_theme_dark)) }
                            )
                        }
                    }

                    HorizontalDivider()

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = stringResource(R.string.settings_show_avatars),
                                style = MaterialTheme.typography.titleSmall
                            )
                            Text(
                                text = stringResource(R.string.settings_show_avatars_desc),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        Spacer(modifier = Modifier.width(12.dp))
                        Switch(
                            checked = state.settings.showThreadAvatars,
                            onCheckedChange = onShowThreadAvatarsChange
                        )
                    }

                    HorizontalDivider()

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = stringResource(R.string.settings_notify_runs),
                                style = MaterialTheme.typography.titleSmall
                            )
                            Text(
                                text = stringResource(R.string.settings_notify_runs_desc),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        Spacer(modifier = Modifier.width(12.dp))
                        Switch(
                            checked = state.settings.notifyOnRunFinished,
                            onCheckedChange = onNotifyOnRunFinishedChange
                        )
                    }

                    HorizontalDivider()

                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = stringResource(R.string.settings_snippet_lines),
                            style = MaterialTheme.typography.titleSmall
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            listOf(1, 2, 3).forEach { lines ->
                                FilterChip(
                                    selected = state.settings.snippetMaxLines == lines,
                                    onClick = { onSnippetMaxLinesChange(lines) },
                                    label = { Text("$lines") }
                                )
                            }
                        }
                    }

                    HorizontalDivider()

                    Text(
                        text = stringResource(R.string.settings_text_size_hint),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )

                    TextSizeSettingRow(
                        label = stringResource(R.string.settings_inbox_list_text_size),
                        scale = state.settings.inboxListFontScale,
                        onScaleChange = onInboxListFontScaleChange
                    )

                    TextSizeSettingRow(
                        label = stringResource(R.string.settings_conversation_text_size),
                        scale = state.settings.conversationFontScale,
                        onScaleChange = onConversationFontScaleChange
                    )

                    HorizontalDivider()

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = stringResource(R.string.settings_split_grid),
                                style = MaterialTheme.typography.titleSmall
                            )
                            Text(
                                text = stringResource(R.string.settings_split_grid_desc),
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant
                            )
                        }
                        Spacer(modifier = Modifier.width(12.dp))
                        Switch(
                            checked = state.settings.splitGridEnabled,
                            onCheckedChange = onSplitGridEnabledChange
                        )
                    }

                    if (state.settings.splitGridEnabled) {
                        SplitGridOrientationSettings(
                            title = stringResource(R.string.settings_split_orientation_portrait),
                            columns = state.settings.splitPortraitColumns,
                            rows = state.settings.splitPortraitRows,
                            onColumnsChange = { cols -> onSplitColumnsChange(false, cols) },
                            onRowsChange = { rowsCount -> onSplitRowsChange(false, rowsCount) }
                        )
                        SplitGridOrientationSettings(
                            title = stringResource(R.string.settings_split_orientation_landscape),
                            columns = state.settings.splitLandscapeColumns,
                            rows = state.settings.splitLandscapeRows,
                            onColumnsChange = { cols -> onSplitColumnsChange(true, cols) },
                            onRowsChange = { rowsCount -> onSplitRowsChange(true, rowsCount) }
                        )
                    }
                }
            }

            // Section 2: New Session Defaults
            SettingsSectionTitle(stringResource(R.string.settings_section_defaults))
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(14.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = stringResource(R.string.settings_default_agent),
                            style = MaterialTheme.typography.titleSmall
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            FilterChip(
                                selected = state.settings.defaultAgent == "agy",
                                onClick = { onDefaultAgentChange("agy") },
                                label = { Text("agy") }
                            )
                            FilterChip(
                                selected = state.settings.defaultAgent == "hermes",
                                onClick = { onDefaultAgentChange("hermes") },
                                label = { Text("hermes") }
                            )
                            FilterChip(
                                selected = state.settings.defaultAgent == "opencode",
                                onClick = { onDefaultAgentChange("opencode") },
                                label = { Text("opencode") }
                            )
                        }
                    }

                    HorizontalDivider()

                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            text = stringResource(R.string.settings_default_workspace),
                            style = MaterialTheme.typography.titleSmall
                        )
                        WorkspaceDropdownField(
                            selectedPath = state.settings.defaultWorkspace,
                            savedWorkspaces = state.settings.savedWorkspaces,
                            threadRecentPaths = state.threads.map { it.workspace }.filter { it.isNotBlank() },
                            browseState = state.workspaceBrowse,
                            isLoadingBrowse = state.isLoadingWorkspaceBrowse,
                            browseError = state.workspaceBrowseError,
                            onSelectPath = { selected ->
                                onDefaultWorkspaceChange(selected)
                                coroutineScope.launch {
                                    snackbarHostState.showSnackbar(savedMsg)
                                }
                            },
                            onBrowse = onBrowseWorkspaces,
                            onUpsertWorkspace = onUpsertWorkspace,
                            onTogglePin = onToggleWorkspacePin,
                            onRemoveWorkspace = onRemoveWorkspace
                        )
                    }
                }
            }

            // Section 2.5: Reply Shortcuts
            SettingsSectionTitle(stringResource(R.string.settings_section_shortcuts))
            ShortcutSettingsSection(
                shortcuts = state.settings.shortcuts,
                shortcutsPerRow = state.settings.shortcutsPerRow,
                shortcutMaxRows = state.settings.shortcutMaxRows,
                composerRowHeightDp = state.settings.composerRowHeightDp,
                onShortcutsChange = onShortcutsChange,
                onShortcutsPerRowChange = onShortcutsPerRowChange,
                onShortcutMaxRowsChange = onShortcutMaxRowsChange,
                onComposerRowHeightDpChange = onComposerRowHeightDpChange
            )

            // Section 3: Connection
            SettingsSectionTitle(stringResource(R.string.settings_section_connection))
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(
                            text = stringResource(R.string.settings_connected_bridge),
                            style = MaterialTheme.typography.titleSmall
                        )
                        Text(
                            text = state.auth?.baseUrl ?: state.savedBaseUrl.ifBlank { "-" },
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }
                    OutlinedButton(
                        onClick = { showDisconnectDialog = true },
                        colors = ButtonDefaults.outlinedButtonColors(
                            contentColor = MaterialTheme.colorScheme.error
                        )
                    ) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.Logout,
                            contentDescription = null
                        )
                        Spacer(modifier = Modifier.width(8.dp))
                        Text(stringResource(R.string.disconnect))
                    }
                }
            }

            // Section 3.5: Server Diagnostics
            SettingsSectionTitle(stringResource(R.string.settings_section_diagnostics))
            ServerDiagnosticsCard(
                health = state.bridgeHealth,
                isLoading = state.isLoadingBridgeHealth,
                isRebuilding = state.isRebuildingSearchIndex,
                onRefresh = onHealthCheck,
                onRebuildIndex = onRebuildSearchIndex,
                onClearLocalCache = onClearLocalCache
            )
            
            // Section 3.6: Upload Storage
            SettingsSectionTitle(stringResource(R.string.settings_section_uploads))
            UploadStorageCard(
                uploadList = state.uploadList,
                isLoading = state.isLoadingUploads,
                isCleaning = state.isCleaningUploads,
                deletingFilename = state.deletingUploadFilename,
                onRefresh = onRefreshUploads,
                onDeleteFile = onDeleteUpload,
                onCleanupOldFiles = onCleanupUploads
            )

            // Section 3.7: Stale Threads Cleanup
            SettingsSectionTitle(stringResource(R.string.settings_section_stale))
            StaleThreadsCard(
                staleCount = state.staleThreadsCount,
                isChecking = state.isCheckingStaleThreads,
                isArchiving = state.isArchivingStaleThreads,
                onRefresh = onRefreshStaleThreads,
                onArchiveAll = onArchiveStaleThreads
            )

            // Section 3.8: Paired Devices
            SettingsSectionTitle(stringResource(R.string.settings_section_devices))
            PairedDevicesCard(
                devices = state.pairedDevices,
                isLoading = state.isLoadingDevices,
                revokingDeviceId = state.revokingDeviceId,
                onRefresh = onRefreshDevices,
                onRevokeDevice = onRevokeDevice
            )

            // Section 3.9: Label Management
            SettingsSectionTitle(stringResource(R.string.settings_section_labels))
            LabelManagementCard(
                labels = state.availableLabels,
                isBusy = state.isManagingLabels,
                actionMessage = state.labelActionMessage,
                onRefresh = onRefreshLabels,
                onRenameLabel = onRenameLabel,
                onDeleteLabel = onDeleteLabel,
                onClearMessage = onClearLabelActionMessage
            )

            // Section 4: App Info
            SettingsSectionTitle(stringResource(R.string.settings_section_app))
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Text(
                            text = stringResource(R.string.settings_version),
                            style = MaterialTheme.typography.titleSmall
                        )
                        Text(
                            text = "v${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE})",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant
                        )
                    }

                    val update = state.availableUpdate
                    if (update != null) {
                        Button(
                            onClick = onInstallUpdate,
                            enabled = !state.isUpdating
                        ) {
                            Icon(
                                imageVector = Icons.Default.SystemUpdate,
                                contentDescription = null
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Text(
                                when {
                                    state.isUpdating -> "Downloading..."
                                    update.versionName == "ready" -> "Restart to apply update"
                                    update.versionName.startsWith("build ") ->
                                        "${stringResource(R.string.settings_install_update)} (${update.versionName})"
                                    else ->
                                        "${stringResource(R.string.settings_install_update)} (v${update.versionName})"
                                }
                            )
                        }
                    } else {
                        OutlinedButton(onClick = onCheckUpdate) {
                            Icon(
                                imageVector = Icons.Default.SystemUpdate,
                                contentDescription = null
                            )
                            Spacer(modifier = Modifier.width(8.dp))
                            Text(stringResource(R.string.settings_check_update))
                        }
                    }

                    HorizontalDivider()

                    OutlinedButton(
                        onClick = { showFeedbackDialog = true },
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(
                            imageVector = Icons.Default.BugReport,
                            contentDescription = null
                        )
                        Spacer(modifier = Modifier.width(8.dp))
                        Text(stringResource(R.string.settings_send_feedback))
                    }
                }
            }

            Spacer(modifier = Modifier.height(16.dp))
        }
    }
}

/** 縦画面/横画面それぞれの段組み（列1〜4 × 行1〜4）を選ぶブロック。 */
@Composable
private fun SplitGridOrientationSettings(
    title: String,
    columns: Int,
    rows: Int,
    onColumnsChange: (Int) -> Unit,
    onRowsChange: (Int) -> Unit
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(
            text = title,
            style = MaterialTheme.typography.titleSmall
        )
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = stringResource(R.string.settings_split_columns),
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.width(48.dp)
            )
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                (1..4).forEach { cols ->
                    FilterChip(
                        selected = columns == cols,
                        onClick = { onColumnsChange(cols) },
                        label = { Text("$cols") }
                    )
                }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(
                text = stringResource(R.string.settings_split_rows),
                style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.width(48.dp)
            )
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                (1..4).forEach { rowsCount ->
                    FilterChip(
                        selected = rows == rowsCount,
                        onClick = { onRowsChange(rowsCount) },
                        label = { Text("$rowsCount") }
                    )
                }
            }
        }
        Text(
            text = stringResource(
                R.string.settings_split_summary,
                columns,
                rows,
                columns * rows
            ),
            style = MaterialTheme.typography.bodySmall,
            fontWeight = FontWeight.Medium
        )
    }
}

@Composable
private fun SettingsSectionTitle(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.labelLarge,
        color = MaterialTheme.colorScheme.primary,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier.padding(horizontal = 4.dp)
    )
}

private const val GITHUB_ISSUES_NEW_URL =
    "https://github.com/ethereal-kardia/agent-inbox/issues/new"

internal fun buildFeedbackEnvironmentBlock(
    versionName: String = BuildConfig.VERSION_NAME,
    versionCode: Int = BuildConfig.VERSION_CODE,
    androidRelease: String = Build.VERSION.RELEASE ?: "unknown",
    sdkInt: Int = Build.VERSION.SDK_INT,
    manufacturer: String = Build.MANUFACTURER ?: "",
    model: String = Build.MODEL ?: ""
): String {
    val device = listOf(manufacturer, model)
        .filter { it.isNotBlank() }
        .joinToString(" ")
        .ifBlank { "unknown" }
    return buildString {
        appendLine("### Environment")
        appendLine("- App: Agent Inbox v$versionName ($versionCode)")
        appendLine("- Android: $androidRelease (API $sdkInt)")
        appendLine("- Device: $device")
    }.trimEnd()
}

internal fun buildFeedbackIssueBody(
    userBody: String,
    envBlock: String = buildFeedbackEnvironmentBlock()
): String {
    val trimmed = userBody.trim()
    return if (trimmed.isNotEmpty()) {
        "$trimmed\n\n$envBlock"
    } else {
        "<!-- Please describe the issue or feedback here -->\n\n$envBlock"
    }
}

internal fun buildFeedbackIssueUrl(
    isBug: Boolean,
    title: String,
    body: String,
    envBlock: String = buildFeedbackEnvironmentBlock()
): String {
    val label = if (isBug) "bug" else "enhancement"
    val fullBody = buildFeedbackIssueBody(body, envBlock)
    val encodedLabel = URLEncoder.encode(label, "UTF-8")
    val encodedTitle = URLEncoder.encode(title.trim(), "UTF-8")
    val encodedBody = URLEncoder.encode(fullBody, "UTF-8")
    return "$GITHUB_ISSUES_NEW_URL?labels=$encodedLabel&title=$encodedTitle&body=$encodedBody"
}