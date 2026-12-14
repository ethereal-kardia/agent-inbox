package com.agentinbox.app.ui

import kotlin.math.roundToInt

const val MIN_CONVERSATION_FONT_SCALE = 0.1f
const val MAX_CONVERSATION_FONT_SCALE = 3.0f
const val DEFAULT_CONVERSATION_FONT_SCALE = 1.0f

/** トレイ側・会話側の文字倍率を 10%..300% (0.1..3.0) に収める。NaN / 無限大 / 負値は既定の 1.0 に戻す。 */
internal fun clampConversationFontScale(scale: Float): Float {
    if (scale.isNaN() || scale.isInfinite() || scale <= 0f) return DEFAULT_CONVERSATION_FONT_SCALE
    return scale.coerceIn(MIN_CONVERSATION_FONT_SCALE, MAX_CONVERSATION_FONT_SCALE)
}

/** ピンチの増分（calculateZoom の値）を現在倍率に掛けて範囲内に収める。 */
internal fun applyConversationZoomStep(current: Float, zoomChange: Float): Float {
    if (zoomChange.isNaN() || zoomChange.isInfinite() || zoomChange <= 0f) {
        return clampConversationFontScale(current)
    }
    return clampConversationFontScale(clampConversationFontScale(current) * zoomChange)
}

/** ステータス行に出す倍率表記（例: 1.0 -> "100%", 1.2 -> "120%"）。 */
internal fun conversationZoomPercentText(scale: Float): String {
    val percent = (clampConversationFontScale(scale) * 100f).roundToInt()
    return "$percent%"
}
