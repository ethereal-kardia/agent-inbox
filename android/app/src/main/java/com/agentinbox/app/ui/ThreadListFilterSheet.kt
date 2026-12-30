package com.agentinbox.app.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Sort
import androidx.compose.material.icons.filled.Archive
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.FilterAltOff
import androidx.compose.material.icons.filled.History
import androidx.compose.material.icons.filled.MarkEmailRead
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import com.agentinbox.app.data.AgentStat
import com.agentinbox.app.data.LabelStat
import com.agentinbox.app.data.ThreadSortOrder
import com.agentinbox.app.data.ThreadStatsResponse
import com.agentinbox.app.data.WorkspaceStat
import com.agentinbox.app.data.formatFilterChipLabel

/**
 * フィルタシート内で適用中の条件数を数える（検索クエリは検索欄に表示されるため除外）。
 */
fun countSheetActiveFilters(
    filter: InboxFilter,
    selectedLabel: String?,
    selectedWorkspace: String?,
    selectedAgent: String?,
    sortOrder: ThreadSortOrder
): Int {
    var count = 0
    if (filter != InboxFilter.ALL) count++
    if (!selectedLabel.isNullOrBlank()) count++
    if (!selectedWorkspace.isNullOrBlank()) count++
    if (!selectedAgent.isNullOrBlank()) count++
    if (sortOrder != ThreadSortOrder.RECENT) count++
    return count
}

/**
 * 検索履歴チップ行を表示すべきか判定する。
 * 横画面で高さを圧迫しないよう、検索欄にフォーカスがありクエリが空のときだけ表示する。
 */
fun shouldShowSearchHistory(
    searchQuery: String,
    searchHistory: List<String>,
    isSearchFocused: Boolean
): Boolean {
    return isSearchFocused && searchQuery.isBlank() && searchHistory.isNotEmpty()
}

/**
 * スレッド一覧の上部固定バー。
 * 検索欄とフィルタ開閉ボタンを1行に集約し、横画面でも一覧領域を広く確保する。
 */
@Composable
fun ThreadListSearchAndFilterBar(
    searchQuery: String,
    isSearching: Boolean,
    searchHistory: List<String>,
    isSearchFocused: Boolean,
    sheetFilterCount: Int,
    onSearchChange: (String) -> Unit,
    onSearchFocusChange: (Boolean) -> Unit,
    onRemoveSearchHistory: (String) -> Unit,
    onClearSearchHistory: () -> Unit,
    onOpenFilters: () -> Unit,
    leadingContent: (@Composable () -> Unit)? = null,
    trailingContent: (@Composable () -> Unit)? = null,
    modifier: Modifier = Modifier
) {
    Column(modifier = modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            leadingContent?.invoke()

            Surface(
                shape = RoundedCornerShape(8.dp),
                border = BorderStroke(
                    width = 1.dp,
                    color = if (isSearchFocused) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.outlineVariant
                    }
                ),
                color = MaterialTheme.colorScheme.surface,
                modifier = Modifier
                    .weight(1f)
                    .height(36.dp)
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    Icon(
                        imageVector = Icons.Default.Search,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(16.dp)
                    )
                    BasicTextField(
                        value = searchQuery,
                        onValueChange = onSearchChange,
                        singleLine = true,
                        textStyle = MaterialTheme.typography.bodySmall.copy(
                            color = MaterialTheme.colorScheme.onSurface
                        ),
                        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                        modifier = Modifier
                            .weight(1f)
                            .onFocusChanged { onSearchFocusChange(it.isFocused) }
                            .keepFocusOnArrowKeys(),
                        decorationBox = { innerTextField ->
                            Box(contentAlignment = Alignment.CenterStart) {
                                if (searchQuery.isEmpty()) {
                                    Text(
                                        text = stringResource(R.string.search_hint),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                                innerTextField()
                            }
                        }
                    )
                    if (isSearching) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(14.dp),
                            strokeWidth = 2.dp
                        )
                    } else if (searchQuery.isNotEmpty()) {
                        IconButton(
                            onClick = { onSearchChange("") },
                            modifier = Modifier.size(24.dp)
                        ) {
                            Icon(
                                imageVector = Icons.Default.Close,
                                contentDescription = null,
                                modifier = Modifier.size(15.dp)
                            )
                        }
                    }
                }
            }

            BadgedBox(
                badge = {
                    if (sheetFilterCount > 0) {
                        Badge { Text(sheetFilterCount.toString()) }
                    }
                }
            ) {
                FilledTonalIconButton(
                    onClick = onOpenFilters,
                    modifier = Modifier.size(36.dp),
                    colors = if (sheetFilterCount > 0) {
                        IconButtonDefaults.filledTonalIconButtonColors(
                            containerColor = MaterialTheme.colorScheme.primaryContainer,
                            contentColor = MaterialTheme.colorScheme.onPrimaryContainer
                        )
                    } else {
                        IconButtonDefaults.filledTonalIconButtonColors()
                    }
                ) {
                    Icon(
                        imageVector = Icons.Default.Tune,
                        contentDescription = stringResource(R.string.open_filters),
                        modifier = Modifier.size(18.dp)
                    )
                }
            }

            trailingContent?.invoke()
        }

        if (shouldShowSearchHistory(searchQuery, searchHistory, isSearchFocused)) {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 12.dp, vertical = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically
            ) {
                Icon(
                    imageVector = Icons.Default.History,
                    contentDescription = stringResource(R.string.recent_searches),
                    modifier = Modifier.size(16.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                )
                searchHistory.forEach { term ->
                    AssistChip(
                        onClick = { onSearchChange(term) },
                        label = {
                            Text(
                                text = term,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                        },
                        trailingIcon = {
                            Icon(
                                imageVector = Icons.Default.Close,
                                contentDescription = stringResource(R.string.remove_search_history_item),
                                modifier = Modifier
                                    .size(16.dp)
                                    .clickable { onRemoveSearchHistory(term) }
                            )
                        }
                    )
                }
                TextButton(onClick = onClearSearchHistory) {
                    Text(
                        text = stringResource(R.string.clear_search_history),
                        style = MaterialTheme.typography.labelSmall
                    )
                }
            }
        }
    }
}

/**
 * フィルタ・並び替え・一括操作を集約したボトムシート。
 * 横画面など高さが限られる環境でも全項目にアクセスできるよう縦スクロール対応にする。
 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ThreadListFilterSheet(
    filter: InboxFilter,
    stats: ThreadStatsResponse?,
    sortOrder: ThreadSortOrder,
    agents: List<AgentStat>,
    selectedAgent: String?,
    labels: List<LabelStat>,
    selectedLabel: String?,
    workspaces: List<WorkspaceStat>,
    selectedWorkspace: String?,
    unreadCount: Int,
    archivableCount: Int,
    isBulkUpdating: Boolean,
    activeFilterCount: Int,
    onFilterChange: (InboxFilter) -> Unit,
    onSortOrderChange: (ThreadSortOrder) -> Unit,
    onSelectAgent: (String?) -> Unit,
    onSelectLabel: (String?) -> Unit,
    onSelectWorkspace: (String?) -> Unit,
    onBulkMarkRead: () -> Unit,
    onRequestBulkArchive: () -> Unit,
    onClearAllFilters: () -> Unit,
    onDismiss: () -> Unit
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp)
                .padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Text(
                    text = stringResource(R.string.filter_sheet_title),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (activeFilterCount > 0 || sortOrder != ThreadSortOrder.RECENT) {
                        TextButton(onClick = {
                            onClearAllFilters()
                            onSortOrderChange(ThreadSortOrder.RECENT)
                        }) {
                            Icon(
                                imageVector = Icons.Default.FilterAltOff,
                                contentDescription = null,
                                modifier = Modifier.size(16.dp)
                            )
                            Spacer(modifier = Modifier.width(4.dp))
                            Text(stringResource(R.string.clear_all_filters))
                        }
                    }
                    IconButton(onClick = onDismiss) {
                        Icon(
                            imageVector = Icons.Default.Close,
                            contentDescription = stringResource(R.string.close)
                        )
                    }
                }
            }

            HorizontalDivider()

            // ステータスフィルタ
            Text(
                text = stringResource(R.string.filter_section_status),
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                FilterChip(
                    selected = filter == InboxFilter.ALL,
                    onClick = { onFilterChange(InboxFilter.ALL) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_all), stats?.active)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.UNREAD,
                    onClick = { onFilterChange(InboxFilter.UNREAD) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_unread), stats?.unread)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.STARRED,
                    onClick = { onFilterChange(InboxFilter.STARRED) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_starred), stats?.starred)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.ARCHIVED,
                    onClick = { onFilterChange(InboxFilter.ARCHIVED) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_archived), stats?.archived)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.PINNED,
                    onClick = { onFilterChange(InboxFilter.PINNED) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_pinned), stats?.pinned)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.RUNNING,
                    onClick = { onFilterChange(InboxFilter.RUNNING) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_running), stats?.running)) }
                )
                FilterChip(
                    selected = filter == InboxFilter.SNOOZED,
                    onClick = { onFilterChange(InboxFilter.SNOOZED) },
                    label = { Text(formatFilterChipLabel(stringResource(R.string.filter_snoozed), stats?.snoozed)) }
                )
            }

            // 並び替え
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                Icon(
                    imageVector = Icons.AutoMirrored.Filled.Sort,
                    contentDescription = null,
                    modifier = Modifier.size(16.dp),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant
                )
                Text(
                    text = stringResource(R.string.sort_threads),
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
            }
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                FilterChip(
                    selected = sortOrder == ThreadSortOrder.RECENT,
                    onClick = { onSortOrderChange(ThreadSortOrder.RECENT) },
                    label = { Text(stringResource(R.string.sort_recent)) }
                )
                FilterChip(
                    selected = sortOrder == ThreadSortOrder.UNREAD_FIRST,
                    onClick = { onSortOrderChange(ThreadSortOrder.UNREAD_FIRST) },
                    label = { Text(stringResource(R.string.sort_unread_first)) }
                )
                FilterChip(
                    selected = sortOrder == ThreadSortOrder.MOST_MESSAGES,
                    onClick = { onSortOrderChange(ThreadSortOrder.MOST_MESSAGES) },
                    label = { Text(stringResource(R.string.sort_most_messages)) }
                )
            }

            // エージェント・ラベル・ワークスペース
            if (agents.size >= 2 || selectedAgent != null) {
                Text(
                    text = stringResource(R.string.agent_filter),
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                AgentFilterRow(
                    agents = agents,
                    selectedAgent = selectedAgent,
                    onSelectAgent = onSelectAgent
                )
            }

            if (labels.isNotEmpty() || selectedLabel != null) {
                Text(
                    text = stringResource(R.string.thread_labels),
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                LabelFilterRow(
                    labels = labels,
                    selectedLabel = selectedLabel,
                    onSelectLabel = onSelectLabel
                )
            }

            if (workspaces.size >= 2 || selectedWorkspace != null) {
                Text(
                    text = stringResource(R.string.workspace_filter),
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                WorkspaceFilterRow(
                    workspaces = workspaces,
                    selectedWorkspace = selectedWorkspace,
                    onSelectWorkspace = onSelectWorkspace
                )
            }

            // 一括操作
            val showBulkArchive = filter != InboxFilter.ARCHIVED && archivableCount > 0
            if (unreadCount > 0 || showBulkArchive) {
                HorizontalDivider()
                Text(
                    text = stringResource(R.string.filter_section_bulk_actions),
                    style = MaterialTheme.typography.labelLarge,
                    color = MaterialTheme.colorScheme.onSurfaceVariant
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp)
                ) {
                    if (unreadCount > 0) {
                        AssistChip(
                            onClick = {
                                onBulkMarkRead()
                                onDismiss()
                            },
                            enabled = !isBulkUpdating,
                            leadingIcon = {
                                Icon(
                                    imageVector = Icons.Default.MarkEmailRead,
                                    contentDescription = null,
                                    modifier = Modifier.size(16.dp)
                                )
                            },
                            label = { Text(stringResource(R.string.bulk_mark_read, unreadCount)) }
                        )
                    }
                    if (showBulkArchive) {
                        AssistChip(
                            onClick = {
                                onDismiss()
                                onRequestBulkArchive()
                            },
                            enabled = !isBulkUpdating,
                            leadingIcon = {
                                Icon(
                                    imageVector = Icons.Default.Archive,
                                    contentDescription = null,
                                    modifier = Modifier.size(16.dp)
                                )
                            },
                            label = { Text(stringResource(R.string.bulk_archive, archivableCount)) }
                        )
                    }
                }
            }
        }
    }
}