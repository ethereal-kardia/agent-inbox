package com.agentinbox.app.ui

import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.input.pointer.isCtrlPressed
import androidx.compose.ui.input.pointer.pointerInput
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.pow
import kotlin.math.roundToInt

const val MIN_CONVERSATION_FONT_SCALE = 0.1f
const val MAX_CONVERSATION_FONT_SCALE = 3.0f
const val DEFAULT_CONVERSATION_FONT_SCALE = 1.0f
private const val CONVERSATION_WHEEL_ZOOM_BASE = 1.1f
private const val WHEEL_ZOOM_COMMIT_DEBOUNCE_MS = 250L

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

/**
 * マウスホイール（Ctrl押下時）の scrollDelta.y から次の文字倍率を計算する。
 * Android Compose ではホイール上回転が scrollDelta.y < 0（拡大）、下回転が > 0（縮小）。
 */
internal fun applyConversationWheelZoom(current: Float, scrollDeltaY: Float): Float {
    if (scrollDeltaY.isNaN() || scrollDeltaY.isInfinite() || scrollDeltaY == 0f) {
        return clampConversationFontScale(current)
    }
    val clampedDelta = scrollDeltaY.coerceIn(-10f, 10f)
    val factor = CONVERSATION_WHEEL_ZOOM_BASE.toDouble().pow(-clampedDelta.toDouble()).toFloat()
    return applyConversationZoomStep(current, factor)
}

/**
 * Ctrl + マウスホイールで拡大縮小を行う Modifier。
 * PointerEventPass.Initial でイベントを先取りして消費するため、Ctrl押下中は子 LazyColumn をスクロールさせない。
 * Ctrl が押されていない通常のマウスホイールは消費せず、そのままスクロールさせる。
 */
internal fun Modifier.ctrlWheelZoom(
    currentScale: () -> Float,
    onScaleChange: (Float) -> Unit,
    onScaleCommit: (Float) -> Unit
): Modifier = pointerInput(Unit) {
    coroutineScope {
        var commitJob: Job? = null
        awaitPointerEventScope {
            while (true) {
                val event = awaitPointerEvent(PointerEventPass.Initial)
                if (event.type == PointerEventType.Scroll && event.keyboardModifiers.isCtrlPressed) {
                    val deltaY = event.changes.fold(0f) { acc, change -> acc + change.scrollDelta.y }
                    if (deltaY != 0f) {
                        val nextScale = applyConversationWheelZoom(currentScale(), deltaY)
                        onScaleChange(nextScale)
                        event.changes.forEach { it.consume() }
                        commitJob?.cancel()
                        commitJob = launch {
                            delay(WHEEL_ZOOM_COMMIT_DEBOUNCE_MS)
                            onScaleCommit(nextScale)
                        }
                    }
                }
            }
        }
    }
}

/** ステータス行に出す倍率表記（例: 1.0 -> "100%", 1.2 -> "120%"）。 */
internal fun conversationZoomPercentText(scale: Float): String {
    val percent = (clampConversationFontScale(scale) * 100f).roundToInt()
    return "$percent%"
}