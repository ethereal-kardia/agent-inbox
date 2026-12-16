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

fun clampSplitColumns(columns: Int): Int = columns.coerceIn(MIN_SPLIT_COLUMNS, MAX_SPLIT_COLUMNS)

fun clampSplitRows(rows: Int): Int = rows.coerceIn(MIN_SPLIT_ROWS, MAX_SPLIT_ROWS)

/**
 * 縦画面・横画面それぞれに保存した段組み設定（1x1〜4x4）を、そのまま使う。
 * 画面サイズによる自動制限はしない（auto-fit は廃止）。
 */
fun splitGridForOrientation(
    portraitColumns: Int,
    portraitRows: Int,
    landscapeColumns: Int,
    landscapeRows: Int,
    isLandscape: Boolean
): SplitGridSpec =
    if (isLandscape) {
        SplitGridSpec(clampSplitColumns(landscapeColumns), clampSplitRows(landscapeRows))
    } else {
        SplitGridSpec(clampSplitColumns(portraitColumns), clampSplitRows(portraitRows))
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
