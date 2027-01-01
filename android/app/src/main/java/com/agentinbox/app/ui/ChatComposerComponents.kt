package com.agentinbox.app.ui

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.Clear
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentPaste
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LocalMinimumInteractiveComponentSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.MenuAnchorType
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.isAltPressed
import androidx.compose.ui.input.key.isCtrlPressed
import androidx.compose.ui.input.key.isMetaPressed
import androidx.compose.ui.input.key.isShiftPressed
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.EXEC_POLICY_YOLO
import com.agentinbox.app.data.ThreadQueueItem
import com.agentinbox.app.data.ContextUsageResponse
import com.agentinbox.app.data.normalizeAgentName
import com.agentinbox.app.data.queuePreview
import com.agentinbox.app.data.ShortcutActionType
import com.agentinbox.app.data.UploadResponse

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
internal fun NewSessionPane(
    state: InboxUiState,
    replyText: String,
    onReplyTextChange: (String) -> Unit,
    onLoadModels: (String) -> Unit,
    onCreateSession: (agent: String, prompt: String, workspace: String?, model: String?, contextLength: Int?, reasoningEffort: String?, execPolicy: String, clearDraft: Boolean) -> Unit,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onSelectPreviousSession: () -> Unit,
    onSelectNextSession: () -> Unit,
    onUploadAttachment: (Uri) -> Unit,
    onRemoveAttachment: (String) -> Unit,
    onBrowseWorkspaces: (String?) -> Unit,
    onUpsertWorkspace: (path: String, alias: String, pinned: Boolean, markUsed: Boolean) -> Unit,
    onToggleWorkspacePin: (String) -> Unit,
    onRemoveWorkspace: (String) -> Unit,
    compact: Boolean = false,
    autoFocusInput: Boolean = true,
    modifier: Modifier = Modifier
) {
    // 新規セッションの既定ハーネス = 前回使ったもの（サーバー/ローカル両方に永続化）
    var selectedAgent by remember { mutableStateOf(normalizeAgentName(state.settings.defaultAgent)) }
    val enabledAgents = remember(state.bridgeHealth?.enabledAgents) {
        (state.bridgeHealth?.enabledAgents ?: emptyList()).ifEmpty {
            listOf("agy", "hermes", "opencode")
        }
    }
    var selectedModelId by remember { mutableStateOf<String?>(null) }
    var modelMenuExpanded by remember { mutableStateOf(false) }
    var selectedContextLength by remember { mutableStateOf<Int?>(null) }
    var contextMenuExpanded by remember { mutableStateOf(false) }
    var selectedReasoning by remember { mutableStateOf<String?>(null) }
    // 新規セッションの実行権限。既定は従来動作（全権限）。
    var selectedExecPolicy by remember { mutableStateOf(EXEC_POLICY_YOLO) }
    var workspaceText by remember { mutableStateOf(state.settings.defaultWorkspace) }

    val agentModels = state.availableModels[selectedAgent].orEmpty()
    val defaultModelLabel = stringResource(R.string.model_default)
    val loadingModelsLabel = stringResource(R.string.model_loading)
    val selectedModelOption = agentModels.firstOrNull { it.id == selectedModelId }
    val selectedModelLabel = selectedModelOption?.label
        ?: if (state.isLoadingModels && agentModels.isEmpty()) loadingModelsLabel else defaultModelLabel

    val formatCtxK: (Int) -> String = { tokens ->
        if (tokens >= 1024) "${tokens / 1024}k" else "$tokens"
    }
    val contextOptions = selectedModelOption?.contextOptions?.takeIf { it.isNotEmpty() }
        ?: listOf(65536, 131072, 262144, 524288, 1048576)
    val reasoningOptions = selectedModelOption?.reasoningOptions?.takeIf { it.isNotEmpty() }
        ?: listOf("none", "low", "medium", "high", "xhigh")
    val maxCtx = selectedModelOption?.maxContextLength
    val defaultCtx = selectedModelOption?.defaultContextLength
    val selectedContextLabel = when {
        selectedContextLength != null && maxCtx != null ->
            "${formatCtxK(selectedContextLength!!)} / ${formatCtxK(maxCtx)}"
        selectedContextLength != null ->
            formatCtxK(selectedContextLength!!)
        defaultCtx != null && maxCtx != null ->
            "$defaultModelLabel (${formatCtxK(defaultCtx)} / ${formatCtxK(maxCtx)})"
        defaultCtx != null ->
            "$defaultModelLabel (${formatCtxK(defaultCtx)})"
        else -> defaultModelLabel
    }

    LaunchedEffect(enabledAgents) {
        if (selectedAgent !in enabledAgents) {
            selectedAgent = enabledAgents.firstOrNull() ?: "agy"
            selectedModelId = null
            selectedContextLength = null
            selectedReasoning = null
        }
    }

    LaunchedEffect(selectedAgent) {
        onLoadModels(selectedAgent)
    }

    Column(modifier = modifier) {
        if (!compact) {
            Surface(tonalElevation = 2.dp, modifier = Modifier.fillMaxWidth()) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    AgentBadge(agent = selectedAgent)
                    Text(
                        text = stringResource(R.string.new_session),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold
                    )
                }
            }

            HorizontalDivider()
        }

        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(if (compact) 8.dp else 16.dp),
            verticalArrangement = Arrangement.spacedBy(if (compact) 6.dp else 12.dp)
        ) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                enabledAgents.forEach { agentKey ->
                    FilterChip(
                        selected = selectedAgent == agentKey,
                        onClick = {
                            if (selectedAgent != agentKey) {
                                selectedAgent = agentKey
                                selectedModelId = null
                                selectedContextLength = null
                                selectedReasoning = null
                            }
                        },
                        label = { Text(agentKey) }
                    )
                }
            }
            ExposedDropdownMenuBox(
                expanded = modelMenuExpanded,
                onExpandedChange = { modelMenuExpanded = !modelMenuExpanded },
                modifier = Modifier.fillMaxWidth()
            ) {
                OutlinedTextField(
                    value = selectedModelLabel,
                    onValueChange = {},
                    readOnly = true,
                    singleLine = true,
                    label = { Text(stringResource(R.string.model_label)) },
                    trailingIcon = {
                        ExposedDropdownMenuDefaults.TrailingIcon(expanded = modelMenuExpanded)
                    },
                    modifier = Modifier
                        .menuAnchor(MenuAnchorType.PrimaryNotEditable, enabled = true)
                        .fillMaxWidth()
                )
                ExposedDropdownMenu(
                    expanded = modelMenuExpanded,
                    onDismissRequest = { modelMenuExpanded = false }
                ) {
                    DropdownMenuItem(
                        text = { Text(defaultModelLabel) },
                        onClick = {
                            selectedModelId = null
                            selectedContextLength = null
                            selectedReasoning = null
                            modelMenuExpanded = false
                        }
                    )
                    agentModels.forEach { option ->
                        DropdownMenuItem(
                            text = { Text(option.label) },
                            onClick = {
                                selectedModelId = option.id
                                selectedContextLength = null
                                selectedReasoning = null
                                modelMenuExpanded = false
                            }
                        )
                    }
                }
            }
            if (selectedAgent == "hermes") {
                ExposedDropdownMenuBox(
                    expanded = contextMenuExpanded,
                    onExpandedChange = { contextMenuExpanded = !contextMenuExpanded },
                    modifier = Modifier.fillMaxWidth()
                ) {
                    OutlinedTextField(
                        value = selectedContextLabel,
                        onValueChange = {},
                        readOnly = true,
                        singleLine = true,
                        label = { Text(stringResource(R.string.context_length_label)) },
                        trailingIcon = {
                            ExposedDropdownMenuDefaults.TrailingIcon(expanded = contextMenuExpanded)
                        },
                        modifier = Modifier
                            .menuAnchor(MenuAnchorType.PrimaryNotEditable, enabled = true)
                            .fillMaxWidth()
                    )
                    ExposedDropdownMenu(
                        expanded = contextMenuExpanded,
                        onDismissRequest = { contextMenuExpanded = false }
                    ) {
                        DropdownMenuItem(
                            text = {
                                Text(
                                    if (defaultCtx != null) "$defaultModelLabel (${formatCtxK(defaultCtx)})"
                                    else defaultModelLabel
                                )
                            },
                            onClick = {
                                selectedContextLength = null
                                contextMenuExpanded = false
                            }
                        )
                        contextOptions.forEach { ctxVal ->
                            DropdownMenuItem(
                                text = { Text(formatCtxK(ctxVal)) },
                                onClick = {
                                    selectedContextLength = ctxVal
                                    contextMenuExpanded = false
                                }
                            )
                        }
                    }
                }
                Text(
                    text = stringResource(R.string.reasoning_effort_label),
                    style = MaterialTheme.typography.labelMedium
                )
                FlowRow(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    FilterChip(
                        selected = selectedReasoning == null,
                        onClick = { selectedReasoning = null },
                        label = {
                            Text(
                                selectedModelOption?.defaultReasoning?.let { "$defaultModelLabel ($it)" }
                                    ?: defaultModelLabel
                            )
                        }
                    )
                    reasoningOptions.forEach { eff ->
                        FilterChip(
                            selected = selectedReasoning == eff,
                            onClick = { selectedReasoning = eff },
                            label = { Text(eff) }
                        )
                    }
                }
            }
            WorkspaceDropdownField(
                selectedPath = workspaceText,
                savedWorkspaces = state.settings.savedWorkspaces,
                threadRecentPaths = state.threads.map { it.workspace }.filter { it.isNotBlank() },
                browseState = state.workspaceBrowse,
                isLoadingBrowse = state.isLoadingWorkspaceBrowse,
                browseError = state.workspaceBrowseError,
                onSelectPath = { workspaceText = it },
                onBrowse = onBrowseWorkspaces,
                onUpsertWorkspace = onUpsertWorkspace,
                onTogglePin = onToggleWorkspacePin,
                onRemoveWorkspace = onRemoveWorkspace,
                label = stringResource(R.string.workspace_field_label)
            )
        }

        HorizontalDivider()

        ChatInputBar(
            threadId = NEW_SESSION_THREAD_ID,
            replyText = replyText,
            onReplyTextChange = onReplyTextChange,
            placeholderResId = R.string.new_session_prompt_hint,
            isRunning = false,
            allowSendWhileRunning = false,
            isSendingReply = state.isCreatingSession,
            isCancelling = false,
            isRewinding = false,
            onSendReply = { text, clearDraft ->
                onCreateSession(
                    selectedAgent,
                    text,
                    workspaceText.trim().ifBlank { null },
                    selectedModelId,
                    if (selectedAgent == "hermes") selectedContextLength else null,
                    if (selectedAgent == "hermes") selectedReasoning else null,
                    selectedExecPolicy,
                    clearDraft
                )
            },
            onCancelRun = {},
            onNewSession = null,
            shortcuts = state.settings.shortcuts,
            shortcutsPerRow = state.settings.shortcutsPerRow,
            shortcutMaxRows = state.settings.shortcutMaxRows,
            composerRowHeightDp = state.settings.composerRowHeightDp,
            pendingAttachments = state.pendingAttachmentsFor(NEW_SESSION_THREAD_ID),
            isUploadingAttachment = state.isUploadingAttachment,
            onUpdateShortcuts = onUpdateShortcuts,
            onSelectPreviousSession = onSelectPreviousSession,
            onSelectNextSession = onSelectNextSession,
            allowThreadActions = false,
            execPolicy = selectedExecPolicy,
            onExecPolicyChange = { selectedExecPolicy = it },
            onUploadAttachment = onUploadAttachment,
            onRemoveAttachment = onRemoveAttachment,
            autoFocus = autoFocusInput
        )
    }
}

@Composable
internal fun ChatInputBar(
    threadId: String,
    replyText: String,
    onReplyTextChange: (String) -> Unit,
    placeholderResId: Int,
    isRunning: Boolean,
    allowSendWhileRunning: Boolean,
    isSendingReply: Boolean,
    isCancelling: Boolean,
    isRewinding: Boolean,
    onSendReply: (String, Boolean) -> Unit,
    onCancelRun: () -> Unit,
    onNewSession: (() -> Unit)?,
    shortcuts: List<ReplyShortcut>,
    shortcutsPerRow: Int,
    shortcutMaxRows: Int = DEFAULT_SHORTCUT_MAX_ROWS,
    composerRowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    pendingAttachments: List<UploadResponse>,
    isUploadingAttachment: Boolean,
    onUpdateShortcuts: (List<ReplyShortcut>) -> Unit,
    onSelectPreviousSession: () -> Unit,
    onSelectNextSession: () -> Unit,
    onThreadAction: (ShortcutActionType) -> Unit = {},
    allowThreadActions: Boolean = true,
    execPolicy: String = EXEC_POLICY_YOLO,
    onExecPolicyChange: ((String) -> Unit)? = null,
    onUploadAttachment: (Uri) -> Unit,
    onRemoveAttachment: (String) -> Unit,
    queuedItems: List<ThreadQueueItem> = emptyList(),
    cancellingQueueItemId: String? = null,
    onCancelQueuedItem: (String) -> Unit = {},
    contextUsage: ContextUsageResponse? = null,
    autoFocus: Boolean = true
) {
    val clipboardManager = LocalClipboardManager.current
    val focusManager = LocalFocusManager.current
    val inputFocusRequester = remember { FocusRequester() }
    LaunchedEffect(threadId, autoFocus) {
        if (autoFocus) {
            runCatching { inputFocusRequester.requestFocus() }
        }
    }
    var editingShortcut by remember { mutableStateOf<ReplyShortcut?>(null) }
    var isAddingShortcut by remember { mutableStateOf(false) }
    var showContextSheet by remember { mutableStateOf(false) }
    var isInputFocused by remember { mutableStateOf(false) }
    if (showContextSheet && contextUsage != null) {
        ContextUsageSheet(usage = contextUsage, onDismiss = { showContextSheet = false })
    }

    var replyFieldValue by remember(threadId) {
        mutableStateOf(
            TextFieldValue(
                text = replyText,
                selection = TextRange(replyText.length)
            )
        )
    }
    var lastEmittedText by remember(threadId) { mutableStateOf(replyText) }
    LaunchedEffect(threadId, replyText) {
        if (
            shouldSyncExternalReplyText(
                currentText = replyFieldValue.text,
                externalText = replyText,
                lastEmittedText = lastEmittedText,
                hasComposition = replyFieldValue.composition != null
            )
        ) {
            replyFieldValue = TextFieldValue(
                text = replyText,
                selection = TextRange(replyText.length)
            )
            lastEmittedText = replyText
        }
    }

    val insertTextAtCursor: (String) -> Unit = { insert ->
        val current = replyFieldValue
        val start = current.selection.min.coerceIn(0, current.text.length)
        val end = current.selection.max.coerceIn(0, current.text.length)
        val nextText = current.text.substring(0, start) + insert + current.text.substring(end)
        val nextCursor = start + insert.length
        replyFieldValue = TextFieldValue(
            text = nextText,
            selection = TextRange(nextCursor)
        )
        lastEmittedText = nextText
        onReplyTextChange(nextText)
    }

    val imagePickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) onUploadAttachment(uri)
    }
    val filePickerLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.GetContent()
    ) { uri ->
        if (uri != null) onUploadAttachment(uri)
    }

    if (isAddingShortcut || editingShortcut != null) {
        val target = editingShortcut
        ShortcutEditDialog(
            initial = target,
            onDismiss = {
                editingShortcut = null
                isAddingShortcut = false
            },
            onSave = { updated ->
                val next = if (target == null) {
                    shortcuts + updated
                } else {
                    shortcuts.map { if (it.id == target.id) updated else it }
                }
                onUpdateShortcuts(next)
                editingShortcut = null
                isAddingShortcut = false
            },
            onDelete = if (target != null) {
                {
                    onUpdateShortcuts(shortcuts.filterNot { it.id == target.id })
                    editingShortcut = null
                }
            } else null,
            onRequestAddNew = if (target != null) {
                {
                    editingShortcut = null
                    isAddingShortcut = true
                }
            } else null
        )
    }

    val showStopButton = isRunning || isSendingReply
    val showSendButton = !showStopButton || allowSendWhileRunning
    val canSend = (replyText.isNotBlank() || pendingAttachments.isNotEmpty()) && !isSendingReply && !isRewinding && !isUploadingAttachment
    val canSubmitCurrentReply = showSendButton && canSend
    val submitCurrentReply: () -> Unit = {
        if (canSubmitCurrentReply) {
            val toSend = replyText.trim()
            if (toSend.isNotEmpty() || pendingAttachments.isNotEmpty()) {
                onSendReply(toSend, true)
            }
        }
    }

    val safeRowHeight = clampComposerRowHeightDp(composerRowHeightDp)
    val actionIconSize = composerIconSizeDp(safeRowHeight).dp
    val compactSpacing = if (safeRowHeight <= 20) 2.dp else 3.dp

    Surface(
        tonalElevation = 2.dp,
        modifier = Modifier.fillMaxWidth()
    ) {
        CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides Dp.Unspecified) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 10.dp, vertical = compactSpacing),
            verticalArrangement = Arrangement.spacedBy(compactSpacing)
        ) {
            // 狭い画面・IME表示中・複数行入力でも最下段の送信ボタン行を常に確保するため、
            // 上部要素＋入力欄を weight(1f, fill = false) + verticalScroll で収める。
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f, fill = false)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(compactSpacing)
            ) {
            // 実行権限とコンテキスト使用量ピルを横1行に統合（狭いペインでも折り返さず横スクロールで収める）
            if (onExecPolicyChange != null || contextUsage != null) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    if (onExecPolicyChange != null) {
                        ExecPolicySelector(
                            selected = execPolicy,
                            enabled = !isSendingReply,
                            onSelect = onExecPolicyChange,
                            rowHeightDp = safeRowHeight
                        )
                    }
                    if (contextUsage != null) {
                        ContextUsagePill(
                            usage = contextUsage,
                            rowHeightDp = safeRowHeight,
                            onClick = { showContextSheet = true }
                        )
                    }
                }
            }

            if (queuedItems.isNotEmpty()) {
                QueueStrip(
                    items = queuedItems,
                    cancellingItemId = cancellingQueueItemId,
                    onCancelItem = onCancelQueuedItem
                )
            }

            // Row 1 (Top): Evenly distributed shortcut grid (no horizontal scroll; long-press to edit/add)
            ShortcutGridBar(
                shortcuts = if (allowThreadActions) shortcuts
                    else shortcuts.filter { !it.action.isThreadAction },
                columns = shortcutsPerRow,
                maxRows = shortcutMaxRows,
                rowHeightDp = safeRowHeight,
                enabled = !isSendingReply,
                onShortcutTap = { sc ->
                    when (sc.action) {
                        ShortcutActionType.INPUT_TEXT -> {
                            insertTextAtCursor(sc.text)
                        }
                        ShortcutActionType.SEND_TEXT -> {
                            if ((!isRunning || allowSendWhileRunning) && !isSendingReply && !isRewinding) {
                                onSendReply(sc.text, false)
                            }
                        }
                        ShortcutActionType.PREV_SESSION -> {
                            onSelectPreviousSession()
                        }
                        ShortcutActionType.NEXT_SESSION -> {
                            onSelectNextSession()
                        }
                        ShortcutActionType.ARCHIVE -> {
                            onThreadAction(sc.action)
                        }
                        else -> {
                            if (sc.action.isThreadAction) onThreadAction(sc.action)
                        }
                    }
                },
                onShortcutLongPress = { sc ->
                    editingShortcut = sc
                },
                onAddShortcut = {
                    isAddingShortcut = true
                }
            )

            // Pending uploaded attachment chips
            AttachmentChipsRow(
                attachments = pendingAttachments,
                isUploading = isUploadingAttachment,
                onRemove = onRemoveAttachment
            )

            // Row 2 (Middle): Full-width compact message input field (min 36dp, expands up to 4 lines)
            Surface(
                shape = RoundedCornerShape(8.dp),
                border = BorderStroke(
                    width = 1.dp,
                    color = if (isInputFocused) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.outlineVariant
                    }
                ),
                color = MaterialTheme.colorScheme.surface,
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 36.dp)
            ) {
                BasicTextField(
                    value = replyFieldValue,
                    onValueChange = { next ->
                        replyFieldValue = next
                        if (next.text != lastEmittedText) {
                            lastEmittedText = next.text
                            onReplyTextChange(next.text)
                        }
                    },
                    enabled = !isSendingReply,
                    maxLines = 4,
                    textStyle = MaterialTheme.typography.bodyMedium.copy(
                        color = MaterialTheme.colorScheme.onSurface
                    ),
                    cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 10.dp, vertical = 7.dp)
                        .focusRequester(inputFocusRequester)
                        .onFocusChanged { isInputFocused = it.isFocused }
                        .keepFocusOnArrowKeys()
                        .onPreviewKeyEvent { keyEvent ->
                            when (
                                resolveEscapeClearFocusAction(
                                    isEscapeKey = keyEvent.key == Key.Escape,
                                    isCtrlPressed = keyEvent.isCtrlPressed,
                                    isAltPressed = keyEvent.isAltPressed,
                                    isMetaPressed = keyEvent.isMetaPressed,
                                    isShiftPressed = keyEvent.isShiftPressed,
                                    isKeyDown = keyEvent.type == KeyEventType.KeyDown,
                                    isKeyUp = keyEvent.type == KeyEventType.KeyUp,
                                    repeatCount = keyEvent.nativeKeyEvent.repeatCount
                                )
                            ) {
                                EscapeClearFocusAction.CLEAR_FOCUS -> {
                                    focusManager.clearFocus()
                                    return@onPreviewKeyEvent true
                                }
                                EscapeClearFocusAction.CONSUME_ONLY -> return@onPreviewKeyEvent true
                                EscapeClearFocusAction.NONE -> Unit
                            }
                            when (
                                resolveCtrlEnterKeyAction(
                                    isEnterKey = keyEvent.key == Key.Enter || keyEvent.key == Key.NumPadEnter,
                                    isCtrlPressed = keyEvent.isCtrlPressed,
                                    isAltPressed = keyEvent.isAltPressed,
                                    isMetaPressed = keyEvent.isMetaPressed,
                                    isShiftPressed = keyEvent.isShiftPressed,
                                    isKeyDown = keyEvent.type == KeyEventType.KeyDown,
                                    isKeyUp = keyEvent.type == KeyEventType.KeyUp,
                                    repeatCount = keyEvent.nativeKeyEvent.repeatCount,
                                    canSubmit = canSubmitCurrentReply
                                )
                            ) {
                                CtrlEnterKeyAction.SUBMIT -> {
                                    submitCurrentReply()
                                    true
                                }
                                CtrlEnterKeyAction.CONSUME_ONLY -> true
                                CtrlEnterKeyAction.NONE -> false
                            }
                        },
                    decorationBox = { innerTextField ->
                        Box(contentAlignment = Alignment.CenterStart) {
                            if (replyFieldValue.text.isEmpty()) {
                                Text(
                                    text = stringResource(placeholderResId),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                            innerTextField()
                        }
                    }
                )
            }
            }

            // Row 3 (Bottom): Image, File, Paste, Add, Clear + Send/Stop button (scales with composerRowHeightDp)
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(2.dp)
            ) {
                IconButton(
                    onClick = { imagePickerLauncher.launch("image/*") },
                    enabled = !isSendingReply && !isUploadingAttachment,
                    modifier = Modifier.size(safeRowHeight.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.Image,
                        contentDescription = stringResource(R.string.shortcut_attach_image),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(actionIconSize)
                    )
                }
                IconButton(
                    onClick = { filePickerLauncher.launch("*/*") },
                    enabled = !isSendingReply && !isUploadingAttachment,
                    modifier = Modifier.size(safeRowHeight.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.AttachFile,
                        contentDescription = stringResource(R.string.shortcut_attach_file),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(actionIconSize)
                    )
                }
                IconButton(
                    onClick = {
                        val pasted = clipboardManager.getText()?.text.orEmpty()
                        if (pasted.isNotEmpty()) {
                            insertTextAtCursor(pasted)
                        }
                    },
                    enabled = !isSendingReply,
                    modifier = Modifier.size(safeRowHeight.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.ContentPaste,
                        contentDescription = stringResource(R.string.shortcut_paste),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(actionIconSize)
                    )
                }
                if (onNewSession != null) {
                    IconButton(
                        onClick = onNewSession,
                        enabled = !isSendingReply,
                        modifier = Modifier.size(safeRowHeight.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.Add,
                            contentDescription = stringResource(R.string.new_session),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(actionIconSize)
                        )
                    }
                }
                if (replyText.isNotEmpty()) {
                    IconButton(
                        onClick = {
                            replyFieldValue = TextFieldValue("", TextRange.Zero)
                            lastEmittedText = ""
                            onReplyTextChange("")
                        },
                        enabled = !isSendingReply,
                        modifier = Modifier.size(safeRowHeight.dp)
                    ) {
                        Icon(
                            imageVector = Icons.Default.Clear,
                            contentDescription = stringResource(R.string.shortcut_clear),
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.size(actionIconSize)
                        )
                    }
                }

                Spacer(modifier = Modifier.weight(1f))

                if (showStopButton) {
                    IconButton(
                        onClick = onCancelRun,
                        enabled = !isCancelling,
                        modifier = Modifier.size(safeRowHeight.dp)
                    ) {
                        if (isCancelling) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(actionIconSize),
                                strokeWidth = 2.dp
                            )
                        } else {
                            Icon(
                                imageVector = Icons.Default.Stop,
                                contentDescription = stringResource(R.string.cancel_run),
                                tint = MaterialTheme.colorScheme.error,
                                modifier = Modifier.size(actionIconSize)
                            )
                        }
                    }
                }
                if (showSendButton) {
                    IconButton(
                        onClick = submitCurrentReply,
                        enabled = canSend,
                        modifier = Modifier.size(safeRowHeight.dp)
                    ) {
                        Icon(
                            imageVector = Icons.AutoMirrored.Filled.Send,
                            contentDescription = stringResource(
                                if (isRunning) R.string.queue_add_message else R.string.send_reply
                            ),
                            tint = if (canSend) {
                                MaterialTheme.colorScheme.primary
                            } else {
                                MaterialTheme.colorScheme.onSurfaceVariant
                            },
                            modifier = Modifier.size(actionIconSize)
                        )
                    }
                }
            }
        }
        }
    }
}

/**
 * 実行中に積まれた指示の一覧（残件数 + 1件ずつ取り消し）。
 * 積んだ本文はまだメッセージではないので、ここでプレビューを見せる。
 */
@Composable
private fun QueueStrip(
    items: List<ThreadQueueItem>,
    cancellingItemId: String?,
    onCancelItem: (String) -> Unit
) {
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        shape = RoundedCornerShape(10.dp),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp)) {
            Text(
                text = stringResource(R.string.queue_waiting, items.size),
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.onSecondaryContainer
            )
            items.forEachIndexed { index, item ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        text = "${item.position.takeIf { it > 0 } ?: (index + 1)}. ${queuePreview(item.message)}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f)
                    )
                    IconButton(
                        onClick = { onCancelItem(item.id) },
                        enabled = cancellingItemId == null,
                        modifier = Modifier.size(28.dp)
                    ) {
                        if (cancellingItemId == item.id) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(14.dp),
                                strokeWidth = 2.dp
                            )
                        } else {
                            Icon(
                                imageVector = Icons.Default.Close,
                                contentDescription = stringResource(R.string.queue_remove_item),
                                modifier = Modifier.size(16.dp),
                                tint = MaterialTheme.colorScheme.onSecondaryContainer
                            )
                        }
                    }
                }
            }
        }
    }
}

internal enum class CtrlEnterKeyAction {
    NONE,
    SUBMIT,
    CONSUME_ONLY
}

internal fun resolveCtrlEnterKeyAction(
    isEnterKey: Boolean,
    isCtrlPressed: Boolean,
    isAltPressed: Boolean,
    isMetaPressed: Boolean,
    isShiftPressed: Boolean,
    isKeyDown: Boolean,
    isKeyUp: Boolean,
    repeatCount: Int,
    canSubmit: Boolean
): CtrlEnterKeyAction {
    // Ctrl+Enter のみを送信ショートカットとして扱い、Ctrl+Space 等の言語切替系は素通しする
    if (!isEnterKey || !isCtrlPressed || isAltPressed || isMetaPressed || isShiftPressed) {
        return CtrlEnterKeyAction.NONE
    }
    if (isKeyDown) {
        return if (repeatCount == 0 && canSubmit) {
            CtrlEnterKeyAction.SUBMIT
        } else {
            CtrlEnterKeyAction.CONSUME_ONLY
        }
    }
    if (isKeyUp) {
        return CtrlEnterKeyAction.CONSUME_ONLY
    }
    return CtrlEnterKeyAction.NONE
}

/**
 * 外部（ViewModel）から流れてきた replyText で入力欄を上書き同期すべきか判定する。
 * 高速タイピング時の遅延エコーバックや IME 変換中（composition != null）に上書きすると
 * composition が消えて強制確定してしまうため、送信後の空文字クリアまたは非変換時の外部変更のみ同期する。
 */
internal fun shouldSyncExternalReplyText(
    currentText: String,
    externalText: String,
    lastEmittedText: String,
    hasComposition: Boolean
): Boolean {
    if (externalText == currentText) return false
    if (externalText.isEmpty()) return true
    if (externalText == lastEmittedText) return false
    if (hasComposition) return false
    return true
}

internal enum class EscapeClearFocusAction {
    NONE,
    CLEAR_FOCUS,
    CONSUME_ONLY
}

/**
 * 物理キーボードの Esc 単押しで入力欄のフォーカスを外すための判定。
 * 他の修飾キー併用時は素通しし、リピート・KeyUp は消費のみ行う。
 */
internal fun resolveEscapeClearFocusAction(
    isEscapeKey: Boolean,
    isCtrlPressed: Boolean,
    isAltPressed: Boolean,
    isMetaPressed: Boolean,
    isShiftPressed: Boolean,
    isKeyDown: Boolean,
    isKeyUp: Boolean,
    repeatCount: Int
): EscapeClearFocusAction {
    if (!isEscapeKey || isCtrlPressed || isAltPressed || isMetaPressed || isShiftPressed) {
        return EscapeClearFocusAction.NONE
    }
    if (isKeyDown) {
        return if (repeatCount == 0) {
            EscapeClearFocusAction.CLEAR_FOCUS
        } else {
            EscapeClearFocusAction.CONSUME_ONLY
        }
    }
    if (isKeyUp) {
        return EscapeClearFocusAction.CONSUME_ONLY
    }
    return EscapeClearFocusAction.NONE
}

/**
 * テキスト入力欄がカーソル移動等で消費しなかった矢印キー（端到達や1行時の上下など）を
 * バブリング段階で消費すべきか判定する。
 * Alt/Meta 併用は将来のグローバルショートカット用に素通しし、通常の矢印・Shift/Ctrl 併用は消費して
 * Compose のフォーカス移動による意図しないフォーカス外れを防ぐ。
 */
internal fun shouldConsumeUnhandledArrowKey(
    isArrowKey: Boolean,
    isAltPressed: Boolean,
    isMetaPressed: Boolean,
    isKeyDown: Boolean,
    isKeyUp: Boolean
): Boolean {
    if (!isArrowKey || isAltPressed || isMetaPressed) return false
    return isKeyDown || isKeyUp
}

/**
 * 文字入力欄で矢印キーを押しても隣接要素へフォーカスが外れないようにする Modifier。
 * BasicTextField の内部カーソル移動は onKeyEvent より先に実行されるため、
 * 移動できない端の矢印キーのみを onKeyEvent で消費し、さらに focusProperties で4方向の脱出も遮断する。
 */
@OptIn(ExperimentalComposeUiApi::class)
internal fun Modifier.keepFocusOnArrowKeys(): Modifier = this
    .focusProperties {
        up = FocusRequester.Cancel
        down = FocusRequester.Cancel
        left = FocusRequester.Cancel
        right = FocusRequester.Cancel
    }
    .onKeyEvent { keyEvent ->
        val isArrowKey = keyEvent.key == Key.DirectionUp ||
            keyEvent.key == Key.DirectionDown ||
            keyEvent.key == Key.DirectionLeft ||
            keyEvent.key == Key.DirectionRight
        shouldConsumeUnhandledArrowKey(
            isArrowKey = isArrowKey,
            isAltPressed = keyEvent.isAltPressed,
            isMetaPressed = keyEvent.isMetaPressed,
            isKeyDown = keyEvent.type == KeyEventType.KeyDown,
            isKeyUp = keyEvent.type == KeyEventType.KeyUp
        )
    }