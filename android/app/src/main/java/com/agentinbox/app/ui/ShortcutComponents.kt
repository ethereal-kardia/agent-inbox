package com.agentinbox.app.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.AttachFile
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Image
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.InputChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentinbox.app.R
import com.agentinbox.app.data.ReplyShortcut
import com.agentinbox.app.data.ShortcutActionType
import com.agentinbox.app.data.UploadResponse
import com.agentinbox.app.data.defaultReplyShortcuts
import com.agentinbox.app.data.execPolicyValues
import com.agentinbox.app.data.normalizeExecPolicy

/**
 * 実行権限ポリシーの3択（yolo / standard / readonly）。
 * 現在値を強調表示し、タップで即時保存する。onSelect が null なら表示のみ。
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ExecPolicySelector(
    selected: String,
    enabled: Boolean,
    onSelect: ((String) -> Unit)?,
    rowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    modifier: Modifier = Modifier
) {
    val current = normalizeExecPolicy(selected)
    val safeHeight = clampComposerRowHeightDp(rowHeightDp)
    val labelFontSp = composerLabelFontSizeSp(safeHeight)
    val chipHorizontalPadding = if (safeHeight <= 20) 6.dp else 8.dp
    Row(
        modifier = modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        Text(
            text = stringResource(R.string.exec_policy_label),
            style = MaterialTheme.typography.labelSmall,
            fontSize = labelFontSp.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        execPolicyValues.forEach { policy ->
            val isSelected = current == policy
            val isInteractive = enabled && onSelect != null
            Surface(
                shape = RoundedCornerShape(6.dp),
                border = BorderStroke(
                    width = 1.dp,
                    color = if (isSelected) {
                        MaterialTheme.colorScheme.primary.copy(alpha = 0.6f)
                    } else {
                        MaterialTheme.colorScheme.outlineVariant
                    }
                ),
                color = if (isSelected) {
                    MaterialTheme.colorScheme.secondaryContainer
                } else {
                    MaterialTheme.colorScheme.surface
                },
                contentColor = if (isSelected) {
                    MaterialTheme.colorScheme.onSecondaryContainer
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                },
                modifier = Modifier
                    .height(safeHeight.dp)
                    .clip(RoundedCornerShape(6.dp))
                    .clickable(enabled = isInteractive) { onSelect?.invoke(policy) }
            ) {
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier.padding(horizontal = chipHorizontalPadding)
                ) {
                    Text(
                        text = stringResource(execPolicyLabelRes(policy)),
                        style = MaterialTheme.typography.labelSmall,
                        fontSize = labelFontSp.sp,
                        fontWeight = if (isSelected) FontWeight.SemiBold else FontWeight.Normal,
                        maxLines = 1
                    )
                }
            }
        }
    }
}

internal fun execPolicyLabelRes(policy: String): Int = when (normalizeExecPolicy(policy)) {
    "standard" -> R.string.exec_policy_standard
    "readonly" -> R.string.exec_policy_readonly
    else -> R.string.exec_policy_yolo
}

internal const val MIN_SHORTCUT_COLUMNS = 2
internal const val MAX_SHORTCUT_COLUMNS = 8
internal const val MIN_SHORTCUT_MAX_ROWS = 1
internal const val MAX_SHORTCUT_MAX_ROWS = 10
internal const val DEFAULT_SHORTCUT_MAX_ROWS = 1
internal const val MIN_COMPOSER_ROW_HEIGHT_DP = 16
internal const val MAX_COMPOSER_ROW_HEIGHT_DP = 36
internal const val DEFAULT_COMPOSER_ROW_HEIGHT_DP = 26
internal val COMPOSER_ROW_HEIGHT_PRESETS_DP = listOf(16, 18, 20, 22, 24, 26, 30, 34)
internal const val SHORTCUT_BUTTON_HEIGHT_DP = DEFAULT_COMPOSER_ROW_HEIGHT_DP
internal const val SHORTCUT_ROW_SPACING_DP = 3

internal fun clampShortcutColumns(columns: Int): Int =
    columns.coerceIn(MIN_SHORTCUT_COLUMNS, MAX_SHORTCUT_COLUMNS)

internal fun clampShortcutMaxRows(maxRows: Int): Int =
    maxRows.coerceIn(MIN_SHORTCUT_MAX_ROWS, MAX_SHORTCUT_MAX_ROWS)

internal fun clampComposerRowHeightDp(heightDp: Int): Int =
    heightDp.coerceIn(MIN_COMPOSER_ROW_HEIGHT_DP, MAX_COMPOSER_ROW_HEIGHT_DP)

internal fun shortcutRowSpacingDp(rowHeightDp: Int): Int =
    if (clampComposerRowHeightDp(rowHeightDp) <= 20) 2 else SHORTCUT_ROW_SPACING_DP

internal fun composerLabelFontSizeSp(rowHeightDp: Int): Int = when (clampComposerRowHeightDp(rowHeightDp)) {
    in 16..18 -> 9
    in 19..22 -> 10
    in 23..26 -> 11
    else -> 12
}

internal fun composerIconSizeDp(rowHeightDp: Int): Int =
    (clampComposerRowHeightDp(rowHeightDp) - 6).coerceIn(12, 20)

internal fun shortcutGridRowCount(shortcutCount: Int, columns: Int): Int {
    if (shortcutCount <= 0) return 1
    val safeCols = clampShortcutColumns(columns)
    return (shortcutCount + safeCols - 1) / safeCols
}

/** 設定段数（1..10）と登録件数から、グリッドに描画する総段数を返す。 */
internal fun shortcutGridTotalRows(shortcutCount: Int, columns: Int, targetRows: Int): Int {
    val safeCols = clampShortcutColumns(columns)
    val safeTarget = clampShortcutMaxRows(targetRows)
    val filledRows = if (shortcutCount <= 0) 0 else (shortcutCount + safeCols - 1) / safeCols
    return maxOf(filledRows, safeTarget)
}

internal fun shortcutGridMaxHeightDp(
    maxRows: Int,
    rowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP
): Int {
    val safeRows = clampShortcutMaxRows(maxRows)
    val safeHeight = clampComposerRowHeightDp(rowHeightDp)
    val spacing = shortcutRowSpacingDp(safeHeight)
    return safeRows * safeHeight + (safeRows - 1) * spacing
}

/** 1件のショートカットを fromIndex から toIndex へ移動した新しいリストを返す。 */
internal fun moveShortcut(
    shortcuts: List<ReplyShortcut>,
    fromIndex: Int,
    toIndex: Int
): List<ReplyShortcut> {
    if (fromIndex !in shortcuts.indices || toIndex !in shortcuts.indices || fromIndex == toIndex) {
        return shortcuts
    }
    val mutable = shortcuts.toMutableList()
    val moved = mutable.removeAt(fromIndex)
    mutable.add(toIndex, moved)
    return mutable
}

/** 列数で分割した段まるごとを fromRow から toRow へ移動した新しいリストを返す。 */
internal fun moveShortcutRow(
    shortcuts: List<ReplyShortcut>,
    columns: Int,
    fromRow: Int,
    toRow: Int
): List<ReplyShortcut> {
    if (shortcuts.isEmpty()) return shortcuts
    val safeCols = clampShortcutColumns(columns)
    val rows = shortcuts.chunked(safeCols).toMutableList()
    if (fromRow !in rows.indices || toRow !in rows.indices || fromRow == toRow) {
        return shortcuts
    }
    val moved = rows.removeAt(fromRow)
    rows.add(toRow, moved)
    return rows.flatten()
}

/** 指定段（0-indexed）の末尾位置にショートカットを挿入した新しいリストを返す。 */
internal fun insertShortcutInRow(
    shortcuts: List<ReplyShortcut>,
    columns: Int,
    rowIndex: Int,
    shortcut: ReplyShortcut
): List<ReplyShortcut> {
    val safeCols = clampShortcutColumns(columns)
    val insertAt = ((rowIndex.coerceAtLeast(0) + 1) * safeCols).coerceAtMost(shortcuts.size)
    val mutable = shortcuts.toMutableList()
    mutable.add(insertAt, shortcut)
    return mutable
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ShortcutGridBar(
    shortcuts: List<ReplyShortcut>,
    columns: Int,
    maxRows: Int = DEFAULT_SHORTCUT_MAX_ROWS,
    rowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    enabled: Boolean,
    onShortcutTap: (ReplyShortcut) -> Unit,
    onShortcutLongPress: (ReplyShortcut) -> Unit,
    onAddShortcut: () -> Unit
) {
    val safeCols = clampShortcutColumns(columns)
    val safeMaxRows = clampShortcutMaxRows(maxRows)
    val safeHeight = clampComposerRowHeightDp(rowHeightDp)
    val rowSpacing = shortcutRowSpacingDp(safeHeight)
    val labelFontSp = composerLabelFontSizeSp(safeHeight)
    val addIconDp = (composerIconSizeDp(safeHeight) - 2).coerceIn(10, 16)
    val cornerRadius = if (safeHeight <= 20) 4.dp else 6.dp
    val totalRows = shortcutGridTotalRows(shortcuts.size, safeCols, safeMaxRows)
    val needsScroll = totalRows > safeMaxRows
    val gridModifier = if (needsScroll) {
        Modifier
            .fillMaxWidth()
            .heightIn(max = shortcutGridMaxHeightDp(safeMaxRows, safeHeight).dp)
            .verticalScroll(rememberScrollState())
    } else {
        Modifier.fillMaxWidth()
    }
    Column(
        modifier = gridModifier,
        verticalArrangement = Arrangement.spacedBy(rowSpacing.dp)
    ) {
        for (rowIndex in 0 until totalRows) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(3.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                for (colIndex in 0 until safeCols) {
                    val slotIndex = rowIndex * safeCols + colIndex
                    val item = shortcuts.getOrNull(slotIndex)
                    if (item != null) {
                        val isSend = item.action == ShortcutActionType.SEND_TEXT
                        val isSessionNav = item.action == ShortcutActionType.PREV_SESSION ||
                            item.action == ShortcutActionType.NEXT_SESSION ||
                            item.action.isThreadAction
                        val containerColor = when {
                            isSend -> MaterialTheme.colorScheme.secondaryContainer
                            isSessionNav -> MaterialTheme.colorScheme.tertiaryContainer
                            else -> MaterialTheme.colorScheme.surface
                        }
                        val contentColor = when {
                            isSend -> MaterialTheme.colorScheme.onSecondaryContainer
                            isSessionNav -> MaterialTheme.colorScheme.onTertiaryContainer
                            else -> MaterialTheme.colorScheme.onSurface
                        }
                        val fallbackLabel = shortcutActionShortRes(item.action)
                            ?.let { stringResource(it) } ?: item.text
                        Surface(
                            shape = RoundedCornerShape(cornerRadius),
                            border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                            color = containerColor,
                            contentColor = contentColor,
                            modifier = Modifier
                                .weight(1f)
                                .height(safeHeight.dp)
                                .clip(RoundedCornerShape(cornerRadius))
                                .combinedClickable(
                                    enabled = enabled,
                                    onClick = { onShortcutTap(item) },
                                    onLongClick = { onShortcutLongPress(item) }
                                )
                        ) {
                            Box(
                                contentAlignment = Alignment.Center,
                                modifier = Modifier.padding(horizontal = 3.dp)
                            ) {
                                Text(
                                    text = item.label.ifBlank { fallbackLabel },
                                    style = MaterialTheme.typography.labelSmall,
                                    fontSize = labelFontSp.sp,
                                    fontWeight = if (isSend || isSessionNav) FontWeight.SemiBold else FontWeight.Medium,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                        }
                    } else {
                        Surface(
                            shape = RoundedCornerShape(cornerRadius),
                            border = BorderStroke(
                                1.dp,
                                MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)
                            ),
                            color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.25f),
                            contentColor = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.55f),
                            modifier = Modifier
                                .weight(1f)
                                .height(safeHeight.dp)
                                .clip(RoundedCornerShape(cornerRadius))
                                .combinedClickable(
                                    enabled = enabled,
                                    onClick = onAddShortcut,
                                    onLongClick = onAddShortcut
                                )
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Icon(
                                    imageVector = Icons.Default.Add,
                                    contentDescription = stringResource(R.string.shortcut_add),
                                    modifier = Modifier.size(addIconDp.dp)
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ShortcutEditDialog(
    initial: ReplyShortcut?,
    onDismiss: () -> Unit,
    onSave: (ReplyShortcut) -> Unit,
    onDelete: (() -> Unit)? = null,
    onRequestAddNew: (() -> Unit)? = null
) {
    var label by remember(initial) { mutableStateOf(initial?.label.orEmpty()) }
    var text by remember(initial) { mutableStateOf(initial?.text.orEmpty()) }
    var action by remember(initial) { mutableStateOf(initial?.action ?: ShortcutActionType.INPUT_TEXT) }
    val isActionOnly = action.isActionOnly
    // stringResource は composable スコープで解決しておく（confirmButton の onClick は非composable）
    val actionShortLabel = shortcutActionShortRes(action)?.let { stringResource(it) }
    val defaultActionLabel = actionShortLabel.orEmpty()

    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Text(
                text = stringResource(
                    if (initial == null) R.string.shortcut_add else R.string.shortcut_edit
                )
            )
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedTextField(
                    value = label,
                    onValueChange = { label = it },
                    label = { Text(stringResource(R.string.shortcut_field_label)) },
                    placeholder = if (isActionOnly) {
                        { Text(defaultActionLabel) }
                    } else null,
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth()
                )
                if (!isActionOnly) {
                    OutlinedTextField(
                        value = text,
                        onValueChange = { text = it },
                        label = { Text(stringResource(R.string.shortcut_field_text)) },
                        minLines = 1,
                        maxLines = 3,
                        modifier = Modifier.fillMaxWidth()
                    )
                }
                Text(
                    text = stringResource(R.string.shortcut_field_action),
                    style = MaterialTheme.typography.labelMedium
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    // アクション種別チップ（新しいアクションはここに1行足すだけで編集UIに出る）
                    listOf(
                        ShortcutActionType.INPUT_TEXT,
                        ShortcutActionType.SEND_TEXT,
                        ShortcutActionType.PREV_SESSION,
                        ShortcutActionType.NEXT_SESSION,
                        ShortcutActionType.ARCHIVE,
                        ShortcutActionType.TOGGLE_PIN,
                        ShortcutActionType.TOGGLE_STAR,
                        ShortcutActionType.TOGGLE_UNREAD,
                        ShortcutActionType.SNOOZE,
                        ShortcutActionType.LABELS,
                        ShortcutActionType.NOTE,
                        ShortcutActionType.EXPORT,
                        ShortcutActionType.RELOAD
                    ).forEach { choice ->
                        FilterChip(
                            selected = action == choice,
                            onClick = { action = choice },
                            label = { Text(stringResource(shortcutActionLabelRes(choice))) }
                        )
                    }
                }
                if (onRequestAddNew != null) {
                    OutlinedButton(
                        onClick = onRequestAddNew,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Icon(
                            imageVector = Icons.Default.Add,
                            contentDescription = null,
                            modifier = Modifier.size(16.dp)
                        )
                        Spacer(modifier = Modifier.width(6.dp))
                        Text(stringResource(R.string.shortcut_add))
                    }
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    val cleanText = if (isActionOnly) "" else text.trim()
                    val fallbackLabel = actionShortLabel ?: cleanText
                    val cleanLabel = label.trim().ifBlank { fallbackLabel }
                    if (isActionOnly || cleanText.isNotEmpty()) {
                        val updated = ReplyShortcut(
                            id = initial?.id ?: "sc-${System.currentTimeMillis()}",
                            label = cleanLabel,
                            text = cleanText,
                            action = action
                        )
                        onSave(updated)
                    }
                },
                enabled = isActionOnly || text.isNotBlank()
            ) {
                Text(stringResource(R.string.settings_save))
            }
        },
        dismissButton = {
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                if (onDelete != null) {
                    TextButton(onClick = onDelete) {
                        Text(
                            text = stringResource(R.string.shortcut_delete),
                            color = MaterialTheme.colorScheme.error
                        )
                    }
                }
                TextButton(onClick = onDismiss) {
                    Text(stringResource(R.string.cancel))
                }
            }
        }
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun AttachmentChipsRow(
    attachments: List<UploadResponse>,
    isUploading: Boolean,
    onRemove: (String) -> Unit
) {
    if (attachments.isEmpty() && !isUploading) return
    FlowRow(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp)
    ) {
        attachments.forEach { att ->
            val isImage = att.mimeType.startsWith("image/")
            InputChip(
                selected = false,
                onClick = { onRemove(att.path) },
                leadingIcon = {
                    Icon(
                        imageVector = if (isImage) Icons.Default.Image else Icons.Default.AttachFile,
                        contentDescription = null,
                        modifier = Modifier.size(16.dp)
                    )
                },
                trailingIcon = {
                    Icon(
                        imageVector = Icons.Default.Close,
                        contentDescription = stringResource(R.string.shortcut_delete),
                        modifier = Modifier.size(14.dp)
                    )
                },
                label = {
                    Text(
                        text = att.filename,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.labelSmall
                    )
                }
            )
        }
        if (isUploading) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier.padding(vertical = 6.dp, horizontal = 4.dp)
            ) {
                CircularProgressIndicator(
                    modifier = Modifier.size(14.dp),
                    strokeWidth = 2.dp
                )
                Text(
                    text = stringResource(R.string.uploading_attachment),
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ShortcutSettingsSection(
    shortcuts: List<ReplyShortcut>,
    shortcutsPerRow: Int,
    shortcutMaxRows: Int = DEFAULT_SHORTCUT_MAX_ROWS,
    composerRowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    onShortcutsChange: (List<ReplyShortcut>) -> Unit,
    onShortcutsPerRowChange: (Int) -> Unit,
    onShortcutMaxRowsChange: (Int) -> Unit = {},
    onComposerRowHeightDpChange: (Int) -> Unit = {}
) {
    var editingTarget by remember { mutableStateOf<ReplyShortcut?>(null) }
    var isAddingNew by remember { mutableStateOf(false) }
    var addingToRowIndex by remember { mutableStateOf<Int?>(null) }
    val safeCols = clampShortcutColumns(shortcutsPerRow)

    if (isAddingNew || editingTarget != null) {
        val current = editingTarget
        val targetRow = addingToRowIndex
        ShortcutEditDialog(
            initial = current,
            onDismiss = {
                editingTarget = null
                isAddingNew = false
                addingToRowIndex = null
            },
            onSave = { updated ->
                val next = when {
                    current != null -> shortcuts.map { if (it.id == current.id) updated else it }
                    targetRow != null -> insertShortcutInRow(shortcuts, safeCols, targetRow, updated)
                    else -> shortcuts + updated
                }
                onShortcutsChange(next)
                editingTarget = null
                isAddingNew = false
                addingToRowIndex = null
            },
            onDelete = if (current != null) {
                {
                    onShortcutsChange(shortcuts.filterNot { it.id == current.id })
                    editingTarget = null
                }
            } else null
        )
    }

    Card(modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = stringResource(R.string.settings_shortcuts_per_row),
                    style = MaterialTheme.typography.titleSmall
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    listOf(3, 4, 5, 6, 7, 8).forEach { cols ->
                        FilterChip(
                            selected = shortcutsPerRow == cols,
                            onClick = { onShortcutsPerRowChange(cols) },
                            label = { Text("$cols") }
                        )
                    }
                }
            }

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = stringResource(R.string.settings_shortcuts_max_rows),
                    style = MaterialTheme.typography.titleSmall
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    (MIN_SHORTCUT_MAX_ROWS..MAX_SHORTCUT_MAX_ROWS).forEach { rows ->
                        FilterChip(
                            selected = shortcutMaxRows == rows,
                            onClick = { onShortcutMaxRowsChange(rows) },
                            label = { Text("$rows") }
                        )
                    }
                }
            }

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    text = stringResource(R.string.settings_composer_row_height),
                    style = MaterialTheme.typography.titleSmall
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    COMPOSER_ROW_HEIGHT_PRESETS_DP.forEach { dp ->
                        FilterChip(
                            selected = composerRowHeightDp == dp,
                            onClick = { onComposerRowHeightDpChange(dp) },
                            label = { Text("${dp}dp") }
                        )
                    }
                }
            }

            HorizontalDivider()

            Text(
                text = stringResource(R.string.settings_shortcuts_hint),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )

            val groupedRows = shortcuts.chunked(safeCols)
            groupedRows.forEachIndexed { rowIndex, rowItems ->
                Surface(
                    shape = RoundedCornerShape(8.dp),
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.45f),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 10.dp, vertical = 8.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp)
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(2.dp)
                        ) {
                            Text(
                                text = stringResource(
                                    R.string.shortcut_row_header,
                                    rowIndex + 1,
                                    rowItems.size,
                                    safeCols
                                ),
                                style = MaterialTheme.typography.labelMedium,
                                fontWeight = FontWeight.SemiBold,
                                color = MaterialTheme.colorScheme.primary,
                                modifier = Modifier.weight(1f)
                            )
                            IconButton(
                                onClick = {
                                    onShortcutsChange(
                                        moveShortcutRow(shortcuts, safeCols, rowIndex, rowIndex - 1)
                                    )
                                },
                                enabled = rowIndex > 0,
                                modifier = Modifier.size(30.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.KeyboardArrowUp,
                                    contentDescription = stringResource(R.string.shortcut_row_move_up),
                                    modifier = Modifier.size(18.dp)
                                )
                            }
                            IconButton(
                                onClick = {
                                    onShortcutsChange(
                                        moveShortcutRow(shortcuts, safeCols, rowIndex, rowIndex + 1)
                                    )
                                },
                                enabled = rowIndex < groupedRows.lastIndex,
                                modifier = Modifier.size(30.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.KeyboardArrowDown,
                                    contentDescription = stringResource(R.string.shortcut_row_move_down),
                                    modifier = Modifier.size(18.dp)
                                )
                            }
                            IconButton(
                                onClick = {
                                    editingTarget = null
                                    addingToRowIndex = rowIndex
                                    isAddingNew = true
                                },
                                modifier = Modifier.size(30.dp)
                            ) {
                                Icon(
                                    imageVector = Icons.Default.Add,
                                    contentDescription = stringResource(R.string.shortcut_add_to_row),
                                    modifier = Modifier.size(18.dp)
                                )
                            }
                        }

                        rowItems.forEachIndexed { colIndex, item ->
                            val globalIndex = rowIndex * safeCols + colIndex
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                val actionLabelRes = shortcutActionLabelRes(item.action)
                                val badgeColor = when (item.action) {
                                    ShortcutActionType.SEND_TEXT -> MaterialTheme.colorScheme.secondaryContainer
                                    ShortcutActionType.PREV_SESSION,
                                    ShortcutActionType.NEXT_SESSION -> MaterialTheme.colorScheme.tertiaryContainer
                                    else -> if (item.action.isThreadAction) MaterialTheme.colorScheme.tertiaryContainer
                                        else MaterialTheme.colorScheme.surface
                                }
                                Surface(
                                    shape = RoundedCornerShape(6.dp),
                                    color = badgeColor,
                                    modifier = Modifier.width(52.dp)
                                ) {
                                    Box(
                                        contentAlignment = Alignment.Center,
                                        modifier = Modifier.padding(horizontal = 4.dp, vertical = 5.dp)
                                    ) {
                                        Text(
                                            text = item.label.ifBlank { stringResource(actionLabelRes) },
                                            style = MaterialTheme.typography.labelSmall,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis
                                        )
                                    }
                                }
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = item.text.ifBlank { stringResource(actionLabelRes) },
                                        style = MaterialTheme.typography.bodySmall,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    Text(
                                        text = stringResource(actionLabelRes),
                                        style = MaterialTheme.typography.labelSmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant
                                    )
                                }
                                IconButton(
                                    onClick = {
                                        onShortcutsChange(
                                            moveShortcut(shortcuts, globalIndex, globalIndex - 1)
                                        )
                                    },
                                    enabled = globalIndex > 0,
                                    modifier = Modifier.size(30.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.KeyboardArrowUp,
                                        contentDescription = stringResource(R.string.shortcut_move_up),
                                        modifier = Modifier.size(16.dp)
                                    )
                                }
                                IconButton(
                                    onClick = {
                                        onShortcutsChange(
                                            moveShortcut(shortcuts, globalIndex, globalIndex + 1)
                                        )
                                    },
                                    enabled = globalIndex < shortcuts.lastIndex,
                                    modifier = Modifier.size(30.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.KeyboardArrowDown,
                                        contentDescription = stringResource(R.string.shortcut_move_down),
                                        modifier = Modifier.size(16.dp)
                                    )
                                }
                                IconButton(
                                    onClick = { editingTarget = item },
                                    modifier = Modifier.size(30.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.Edit,
                                        contentDescription = stringResource(R.string.shortcut_edit),
                                        modifier = Modifier.size(16.dp)
                                    )
                                }
                                IconButton(
                                    onClick = { onShortcutsChange(shortcuts.filterNot { it.id == item.id }) },
                                    modifier = Modifier.size(30.dp)
                                ) {
                                    Icon(
                                        imageVector = Icons.Default.Delete,
                                        contentDescription = stringResource(R.string.shortcut_delete),
                                        tint = MaterialTheme.colorScheme.error,
                                        modifier = Modifier.size(16.dp)
                                    )
                                }
                            }
                        }
                    }
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Button(
                    onClick = {
                        editingTarget = null
                        addingToRowIndex = null
                        isAddingNew = true
                    },
                    modifier = Modifier.weight(1f)
                ) {
                    Icon(
                        imageVector = Icons.Default.Add,
                        contentDescription = null,
                        modifier = Modifier.size(16.dp)
                    )
                    Spacer(modifier = Modifier.width(6.dp))
                    Text(stringResource(R.string.shortcut_add))
                }
                OutlinedButton(
                    onClick = {
                        onShortcutsChange(defaultReplyShortcuts())
                        onShortcutsPerRowChange(6)
                        onShortcutMaxRowsChange(DEFAULT_SHORTCUT_MAX_ROWS)
                        onComposerRowHeightDpChange(DEFAULT_COMPOSER_ROW_HEIGHT_DP)
                    }
                ) {
                    Icon(
                        imageVector = Icons.Default.Refresh,
                        contentDescription = null,
                        modifier = Modifier.size(16.dp)
                    )
                    Spacer(modifier = Modifier.width(4.dp))
                    Text(stringResource(R.string.shortcut_reset))
                }
            }
        }
    }
}

/** 設定一覧などに出すフルラベル。 */
private fun shortcutActionLabelRes(action: ShortcutActionType): Int = when (action) {
    ShortcutActionType.INPUT_TEXT -> R.string.shortcut_action_input
    ShortcutActionType.SEND_TEXT -> R.string.shortcut_action_send
    ShortcutActionType.PREV_SESSION -> R.string.shortcut_action_prev_session
    ShortcutActionType.NEXT_SESSION -> R.string.shortcut_action_next_session
    ShortcutActionType.ARCHIVE -> R.string.shortcut_action_archive
    ShortcutActionType.TOGGLE_PIN -> R.string.shortcut_action_pin
    ShortcutActionType.TOGGLE_STAR -> R.string.shortcut_action_star
    ShortcutActionType.TOGGLE_UNREAD -> R.string.shortcut_action_unread
    ShortcutActionType.SNOOZE -> R.string.shortcut_action_snooze
    ShortcutActionType.LABELS -> R.string.shortcut_action_labels
    ShortcutActionType.NOTE -> R.string.shortcut_action_note
    ShortcutActionType.EXPORT -> R.string.shortcut_action_export
    ShortcutActionType.RELOAD -> R.string.shortcut_action_reload
}

/** ショートカットボタンに出す短縮ラベル。null = テキスト系（item.text を使う）。 */
private fun shortcutActionShortRes(action: ShortcutActionType): Int? = when (action) {
    ShortcutActionType.PREV_SESSION -> R.string.shortcut_action_prev_session_short
    ShortcutActionType.NEXT_SESSION -> R.string.shortcut_action_next_session_short
    ShortcutActionType.ARCHIVE -> R.string.shortcut_action_archive_short
    ShortcutActionType.TOGGLE_PIN -> R.string.shortcut_action_pin_short
    ShortcutActionType.TOGGLE_STAR -> R.string.shortcut_action_star_short
    ShortcutActionType.TOGGLE_UNREAD -> R.string.shortcut_action_unread_short
    ShortcutActionType.SNOOZE -> R.string.shortcut_action_snooze_short
    ShortcutActionType.LABELS -> R.string.shortcut_action_labels_short
    ShortcutActionType.NOTE -> R.string.shortcut_action_note_short
    ShortcutActionType.EXPORT -> R.string.shortcut_action_export_short
    ShortcutActionType.RELOAD -> R.string.shortcut_action_reload_short
    else -> null
}