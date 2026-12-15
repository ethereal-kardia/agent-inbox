package com.agentinbox.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.History
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.agentinbox.app.R
import com.agentinbox.app.data.ThreadDetail
import com.agentinbox.app.data.ThreadMessage
import com.agentinbox.app.data.ThreadSummary

const val MESSAGE_PAGE_SIZE = 50

fun mergeOlderMessages(
    existing: List<ThreadMessage>,
    olderDesc: List<ThreadMessage>
): List<ThreadMessage> {
    if (olderDesc.isEmpty()) return existing
    val existingIds = existing.mapTo(HashSet(existing.size)) { it.id }
    val seenOlderIds = HashSet<String>(olderDesc.size)
    val olderAsc = olderDesc.filter { msg ->
        msg.id !in existingIds && seenOlderIds.add(msg.id)
    }.asReversed()
    return if (olderAsc.isEmpty()) existing else olderAsc + existing
}

/**
 * 末尾ページ（order=desc の最新 N 件）を、読み込み済みのメッセージ列へ末尾側だけマージする。
 *
 * B183: 実行中ポーリングが詳細（全メッセージ）を取り直していた間は使っていなかったが、
 * ポーリングを末尾1ページ取得に変えたため、既存の読み込み済み過去分を捨てずに新着だけを足す。
 * `newestDesc` は bridge の order=desc（新しい順）。既存列は昇順（古い→新しい）。
 * 接続点は「newestDesc の最先頭（＝古い側の端）の id」を既存列で探して決める
 * （両者は同じサーバー順序なので id で一致する。見つからない時は newDesc を正とする）。
 */
fun mergeNewestMessages(
    existing: List<ThreadMessage>,
    newestDesc: List<ThreadMessage>
): List<ThreadMessage> {
    if (newestDesc.isEmpty()) return existing
    val newestAsc = newestDesc.asReversed()
    val anchor = newestAsc.first().id
    val idx = existing.indexOfFirst { it.id == anchor }
    if (idx < 0) return newestAsc
    return existing.take(idx) + newestAsc
}

fun remainingOlderMessageCount(loadedCount: Int, totalCount: Int): Int {
    return (totalCount - loadedCount).coerceAtLeast(0)
}

fun ThreadSummary.toThreadDetail(messages: List<ThreadMessage>): ThreadDetail {
    return ThreadDetail(
        id = id,
        agent = agent,
        externalId = externalId,
        title = title,
        snippet = snippet,
        status = status,
        workspace = workspace,
        updatedAt = updatedAt,
        unread = unread,
        starred = starred,
        archived = archived,
        labels = labels,
        messageCount = messageCount,
        pinned = pinned,
        customTitle = customTitle,
        note = note,
        snoozeUntil = snoozeUntil,
        execPolicy = execPolicy,
        messages = messages
    )
}

@Composable
fun LoadOlderMessagesBanner(
    remainingCount: Int,
    isLoading: Boolean,
    onLoadOlder: () -> Unit,
    modifier: Modifier = Modifier
) {
    Box(
        modifier = modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp),
        contentAlignment = Alignment.Center
    ) {
        OutlinedButton(
            onClick = onLoadOlder,
            enabled = !isLoading
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                if (isLoading) {
                    CircularProgressIndicator(
                        modifier = Modifier.size(16.dp),
                        strokeWidth = 2.dp
                    )
                    Text(text = stringResource(R.string.loading_older_messages))
                } else {
                    Icon(
                        imageVector = Icons.Default.History,
                        contentDescription = null,
                        modifier = Modifier.size(18.dp)
                    )
                    Text(
                        text = if (remainingCount > 0) {
                            stringResource(R.string.load_older_messages_with_count, remainingCount)
                        } else {
                            stringResource(R.string.load_older_messages)
                        }
                    )
                }
            }
        }
    }
}