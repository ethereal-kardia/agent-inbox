package com.agentinbox.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.agentinbox.app.R
import com.agentinbox.app.data.ContextCumulative
import com.agentinbox.app.data.ContextSeverity
import com.agentinbox.app.data.ContextUsageResponse
import com.agentinbox.app.data.USED_TOKENS_UNAVAILABLE
import com.agentinbox.app.data.contextSeverity
import com.agentinbox.app.data.effectiveContextPercent
import com.agentinbox.app.data.formatContextPill
import com.agentinbox.app.data.formatNullableCost
import com.agentinbox.app.data.formatNullableCount

/** 80%超で橙、95%超で赤。通常は控えめなグレー系。 */
private val ContextWarnColor = Color(0xFFE08B00)

/**
 * 入力バー上の使用量ピル `12.3k / 131k (9%)`。
 * タップで内訳シートを開く。used_tokens が取れていないスレッドでは値を捏造せず「不明」と出す。
 */
@Composable
internal fun ContextUsagePill(
    usage: ContextUsageResponse?,
    rowHeightDp: Int = DEFAULT_COMPOSER_ROW_HEIGHT_DP,
    onClick: () -> Unit
) {
    if (usage == null) return
    val safeHeight = clampComposerRowHeightDp(rowHeightDp)
    val labelFontSp = composerLabelFontSizeSp(safeHeight)
    val percent = effectiveContextPercent(usage)
    val severity = contextSeverity(percent)
    val label = formatContextPill(
        usage = usage,
        unknownUsedLabel = stringResource(R.string.context_used_unknown),
        unknownLimitLabel = stringResource(R.string.context_limit_unknown)
    )
    val contentColor = when (severity) {
        ContextSeverity.CRITICAL -> MaterialTheme.colorScheme.error
        ContextSeverity.WARN -> ContextWarnColor
        ContextSeverity.NORMAL -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(50),
        color = contentColor.copy(alpha = 0.12f),
        modifier = Modifier
            .padding(start = 2.dp)
            .height(safeHeight.dp)
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            modifier = Modifier.padding(horizontal = if (safeHeight <= 20) 7.dp else 10.dp)
        ) {
            Text(
                text = label,
                style = MaterialTheme.typography.labelSmall,
                fontSize = labelFontSp.sp,
                fontWeight = FontWeight.Medium,
                color = contentColor,
                maxLines = 1,
                softWrap = false
            )
        }
    }
}

/** 内訳シート。数値はすべてサーバー値の表示のみ（null は「—」）。 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ContextUsageSheet(usage: ContextUsageResponse, onDismiss: () -> Unit) {
    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 20.dp, end = 20.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            Text(
                text = stringResource(R.string.context_sheet_title),
                style = MaterialTheme.typography.titleMedium
            )
            Text(
                text = listOfNotNull(usage.agent, usage.model).joinToString(" · "),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
            HorizontalDivider(modifier = Modifier.padding(vertical = 6.dp))

            val percent = effectiveContextPercent(usage)
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_used),
                value = usage.usedTokens?.toString() ?: stringResource(R.string.context_used_unknown),
                detail = usedSourceLabel(usage.usedTokensSource)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_limit),
                value = usage.contextLength?.toString() ?: stringResource(R.string.context_limit_unknown),
                detail = contextLimitSourceLabel(usage.contextLengthSource)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_percent),
                value = percent?.let { "${Math.round(it)}%" } ?: stringResource(R.string.context_used_unknown)
            )
            HorizontalDivider(modifier = Modifier.padding(vertical = 6.dp))
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_messages),
                value = usage.messageCount.toString()
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_input),
                value = formatNullableCount(usage.cumulative.inputTokens)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_output),
                value = formatNullableCount(usage.cumulative.outputTokens)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_cache_read),
                value = formatNullableCount(usage.cumulative.cacheReadTokens)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_cost),
                value = formatNullableCost(usage.cumulative.estimatedCostUsd)
            )
            ContextSheetRow(
                label = stringResource(R.string.context_sheet_compactions),
                value = "—",
                detail = stringResource(R.string.context_sheet_unavailable)
            )
        }
    }
}

@Composable
private fun ContextSheetRow(label: String, value: String, detail: String? = null) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Text(
            text = label,
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant
        )
        if (detail != null) {
            Text(
                text = " ($detail)",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
        Text(
            text = value,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            textAlign = androidx.compose.ui.text.style.TextAlign.End,
            modifier = Modifier.weight(1f)
        )
    }
}

/** used_tokens_source の表示（estimated=推計 / unavailable=不明）。 */
@Composable
private fun usedSourceLabel(source: String): String = when (source) {
    USED_TOKENS_UNAVAILABLE -> stringResource(R.string.context_source_unavailable)
    else -> stringResource(R.string.context_source_estimated)
}

/** 上限の出所（model_table / config / env_override）。 */
@Composable
private fun contextLimitSourceLabel(source: String?): String = when (source) {
    "model_table" -> stringResource(R.string.context_limit_source_model_table)
    "config" -> stringResource(R.string.context_limit_source_config)
    "env_override" -> stringResource(R.string.context_limit_source_env)
    else -> stringResource(R.string.context_source_unavailable)
}

/** Compose プレビュー用のダミー値（実データではない）。 */
private fun previewContextUsage(): ContextUsageResponse = ContextUsageResponse(
    threadId = "hermes:preview",
    agent = "hermes",
    model = "deepseek-v4.1-flash",
    contextLength = 131072,
    contextLengthSource = "model_table",
    usedTokens = 12300,
    usedTokensSource = "estimated",
    cumulative = ContextCumulative(
        inputTokens = 88305,
        outputTokens = 17345,
        cacheReadTokens = 1487104,
        estimatedCostUsd = 0.42
    ),
    percent = 9.4,
    messageCount = 54
)

@Preview(showBackground = true, widthDp = 320)
@Composable
private fun ContextUsagePillPreview() {
    MaterialTheme {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            ContextUsagePill(usage = previewContextUsage(), onClick = {})
            ContextUsagePill(
                usage = previewContextUsage().copy(usedTokens = null, usedTokensSource = USED_TOKENS_UNAVAILABLE, percent = null),
                onClick = {}
            )
            ContextUsagePill(
                usage = previewContextUsage().copy(usedTokens = 125000, percent = 95.4),
                onClick = {}
            )
        }
    }
}
