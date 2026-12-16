package com.agentinbox.app.ui

/** マルチセッショングリッドの段組み（列×行）。 */
data class SplitGridSpec(val columns: Int, val rows: Int) {
    /** 同時に表示できるペイン数。 */
    val count: Int get() = columns * rows
}

const val MIN_SPLIT_COLUMNS = 1
const val MAX_SPLIT_COLUMNS = 4
const val MIN_SPLIT_ROWS = 1
const val MAX_SPLIT_ROWS = 4
const val MAX_SPLIT_PANES = 16

// auto-fit の最小ペイン寸法。横画面は 340dp 角、縦画面は横幅が足りないので
// 幅 440dp / 高さ 420dp を下限にして列を絞り上下に積む。
const val MIN_SPLIT_PANE_WIDTH_LANDSCAPE_DP = 340f
const val MIN_SPLIT_PANE_HEIGHT_LANDSCAPE_DP = 340f
const val MIN_SPLIT_PANE_WIDTH_PORTRAIT_DP = 440f
const val MIN_SPLIT_PANE_HEIGHT_PORTRAIT_DP = 420f

fun clampSplitColumns(columns: Int): Int = columns.coerceIn(MIN_SPLIT_COLUMNS, MAX_SPLIT_COLUMNS)

fun clampSplitRows(rows: Int): Int = rows.coerceIn(MIN_SPLIT_ROWS, MAX_SPLIT_ROWS)

/**
 * 設定値（=上限）を実際の画面サイズに収まる段組みに落とす。
 *
 * 期待する挙動:
 * - スマホ縦 360x780, 2x2 -> 1x1
 * - スマホ横 780x360, 2x2 -> 2x1
 * - タブレット縦 800x1280, 2x2 -> 1x2
 * - タブレット横 1280x800, 2x2 -> 2x2
 */
fun effectiveSplitGrid(
    configuredColumns: Int,
    configuredRows: Int,
    widthDp: Float,
    heightDp: Float,
    autoFit: Boolean
): SplitGridSpec {
    val maxCols = clampSplitColumns(configuredColumns)
    val maxRows = clampSplitRows(configuredRows)
    if (!autoFit) return SplitGridSpec(maxCols, maxRows)
    val landscape = widthDp >= heightDp
    val minW = if (landscape) MIN_SPLIT_PANE_WIDTH_LANDSCAPE_DP else MIN_SPLIT_PANE_WIDTH_PORTRAIT_DP
    val minH = if (landscape) MIN_SPLIT_PANE_HEIGHT_LANDSCAPE_DP else MIN_SPLIT_PANE_HEIGHT_PORTRAIT_DP
    val fitCols = (widthDp / minW).toInt().coerceAtLeast(MIN_SPLIT_COLUMNS)
    val fitRows = (heightDp / minH).toInt().coerceAtLeast(MIN_SPLIT_ROWS)
    return SplitGridSpec(
        columns = maxCols.coerceAtMost(fitCols),
        rows = maxRows.coerceAtMost(fitRows)
    )
}

/**
 * 一覧から選んだスレッドを入れるスロットを決める。
 * 既に表示中ならそのスロット、そうでなければ active スロット -> 先頭の空きを作る。
 */
fun choosePaneSlotForThread(
    slots: List<String>,
    configuredSlot: Int,
    visibleCount: Int,
    threadId: String
): Int {
    if (visibleCount <= 0) return 0
    val existing = slots.indexOf(threadId)
    if (existing in 0 until visibleCount) return existing
    val preferred = configuredSlot.coerceIn(0, visibleCount - 1)
    if (slots.getOrNull(preferred).isNullOrBlank()) return preferred
    for (i in 0 until visibleCount) {
        if (slots.getOrNull(i).isNullOrBlank()) return i
    }
    return preferred
}
