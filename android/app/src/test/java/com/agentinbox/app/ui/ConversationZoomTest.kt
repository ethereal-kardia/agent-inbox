package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class ConversationZoomTest {

    @Test
    fun clampKeepsValuesInsideRange() {
        assertEquals(0.1f, clampConversationFontScale(0.05f), 0.0001f)
        assertEquals(3.0f, clampConversationFontScale(3.5f), 0.0001f)
        assertEquals(1.25f, clampConversationFontScale(1.25f), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(1.0f), 0.0001f)
        assertEquals(0.1f, clampConversationFontScale(0.1f), 0.0001f)
        assertEquals(3.0f, clampConversationFontScale(3.0f), 0.0001f)
    }

    @Test
    fun clampFallsBackToDefaultForInvalidValues() {
        assertEquals(1.0f, clampConversationFontScale(Float.NaN), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(Float.POSITIVE_INFINITY), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(Float.NEGATIVE_INFINITY), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(0f), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(-1.5f), 0.0001f)
    }

    @Test
    fun zoomStepMultipliesAndClamps() {
        assertEquals(1.2f, applyConversationZoomStep(1.0f, 1.2f), 0.0001f)
        assertEquals(3.0f, applyConversationZoomStep(1.5f, 2.0f), 0.0001f)
        assertEquals(0.1f, applyConversationZoomStep(0.2f, 0.5f), 0.0001f)
        assertEquals(1.3f, applyConversationZoomStep(1.3f, Float.NaN), 0.0001f)
        assertEquals(1.3f, applyConversationZoomStep(1.3f, 0f), 0.0001f)
        assertEquals(1.1f, applyConversationZoomStep(Float.NaN, 1.1f), 0.0001f)
    }

    @Test
    fun wheelZoomUpEnlargesAndDownShrinks() {
        // Android Compose では上回転が負 (拡大)、下回転が正 (縮小)
        assertEquals(1.1f, applyConversationWheelZoom(1.0f, -1.0f), 0.0001f)
        assertEquals(1.0f, applyConversationWheelZoom(1.1f, 1.0f), 0.0001f)
        // 小数 delta（スムーズホイール/トラックパッド）も比例して拡大縮小
        val halfUp = applyConversationWheelZoom(1.0f, -0.5f)
        assertEquals(1.0f, applyConversationWheelZoom(halfUp, 0.5f), 0.0001f)
    }

    @Test
    fun wheelZoomClampsAndHandlesInvalidDelta() {
        assertEquals(3.0f, applyConversationWheelZoom(2.9f, -5.0f), 0.0001f)
        assertEquals(0.1f, applyConversationWheelZoom(0.12f, 5.0f), 0.0001f)
        assertEquals(1.2f, applyConversationWheelZoom(1.2f, 0f), 0.0001f)
        assertEquals(1.2f, applyConversationWheelZoom(1.2f, Float.NaN), 0.0001f)
        assertEquals(1.2f, applyConversationWheelZoom(1.2f, Float.POSITIVE_INFINITY), 0.0001f)
        assertEquals(1.2f, applyConversationWheelZoom(1.2f, Float.NEGATIVE_INFINITY), 0.0001f)
    }

    @Test
    fun percentTextRoundsAndClamps() {
        assertEquals("100%", conversationZoomPercentText(1.0f))
        assertEquals("120%", conversationZoomPercentText(1.2f))
        assertEquals("10%", conversationZoomPercentText(0.1f))
        assertEquals("300%", conversationZoomPercentText(3.0f))
        assertEquals("100%", conversationZoomPercentText(Float.NaN))
    }
}
