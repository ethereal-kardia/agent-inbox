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
 * 一覧・通知などから開くスレッドを表示するスロットを決める。
 * 既に表示中のスレッドならそのスロットへフォーカス。未表示なら
 * 「アクティブなペインが空きならそこ → そうでなければ表示中の空きスロットの先頭 →
 * 空きが無ければアクティブなペインを切り替える」。
 * 空きペインがあるのに、見ているアクティブなセッションを潰さないための規則。
 */
fun paneSlotForListPick(
    slots: List<String>,
    activeSlot: Int,
    visibleCount: Int,
    threadId: String,
    reservedSlots: Set<Int> = emptySet()
): Int {
    if (visibleCount <= 0) return 0
    val existing = slots.indexOf(threadId)
    if (existing in 0 until visibleCount) return existing
    val active = activeSlot.coerceIn(0, visibleCount - 1)
    fun isFree(idx: Int): Boolean =
        slots.getOrNull(idx).orEmpty().isBlank() && idx !in reservedSlots
    if (isFree(active)) return active
    val empty = (0 until visibleCount).firstOrNull { isFree(it) }
    if (empty != null) return empty
    // 全枠が埋まっている／予約中の場合、予約中スロットは奪わずに非予約スロットを優先する
    if (active !in reservedSlots) return active
    val unreserved = (0 until visibleCount).firstOrNull { it !in reservedSlots }
    return unreserved ?: active
}

/**
 * 新規セッション作成完了時に割り当てるスロットを決める。
 * 作成開始時に予約した reservedSlot が表示範囲内でまだ空ならそこへ入れる。
 * 待ち時間の間に別スレッドが予約スロットへ入ってしまった場合は、
 * 他の空きスロット（他の作成予約を除く）を優先し、空きが無ければ reservedSlot へ入れる。
 * forceReserved=true は「そのペインで新規セッションを押した」明示指定の時。
 * 既存スレッドが入っていても他の空きペインへ逃がさず reservedSlot に固定する。
 */
fun resolveNewSessionSplitSlot(
    slots: List<String>,
    reservedSlot: Int?,
    activeSlot: Int,
    visibleCount: Int,
    threadId: String,
    reservedSlots: Set<Int> = emptySet(),
    forceReserved: Boolean = false
): Int {
    if (visibleCount <= 0) return 0
    val existing = slots.indexOf(threadId)
    if (existing in 0 until visibleCount) return existing
    if (reservedSlot != null && reservedSlot in 0 until visibleCount) {
        if (forceReserved) return reservedSlot
        if (slots.getOrNull(reservedSlot).orEmpty().isBlank()) return reservedSlot
        val otherEmpty = (0 until visibleCount).firstOrNull {
            it != reservedSlot &&
                slots.getOrNull(it).orEmpty().isBlank() &&
                it !in reservedSlots
        }
        return otherEmpty ?: reservedSlot
    }
    return paneSlotForListPick(slots, activeSlot, visibleCount, threadId, reservedSlots)
}
