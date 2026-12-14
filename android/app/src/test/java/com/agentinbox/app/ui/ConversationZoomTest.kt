package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class ConversationZoomTest {

    @Test
    fun clampKeepsValuesInsideRange() {
        assertEquals(0.7f, clampConversationFontScale(0.5f), 0.0001f)
        assertEquals(2.0f, clampConversationFontScale(2.5f), 0.0001f)
        assertEquals(1.25f, clampConversationFontScale(1.25f), 0.0001f)
        assertEquals(1.0f, clampConversationFontScale(1.0f), 0.0001f)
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
        assertEquals(2.0f, applyConversationZoomStep(1.5f, 2.0f), 0.0001f)
        assertEquals(0.7f, applyConversationZoomStep(0.8f, 0.5f), 0.0001f)
        assertEquals(1.3f, applyConversationZoomStep(1.3f, Float.NaN), 0.0001f)
        assertEquals(1.3f, applyConversationZoomStep(1.3f, 0f), 0.0001f)
        assertEquals(1.1f, applyConversationZoomStep(Float.NaN, 1.1f), 0.0001f)
    }

    @Test
    fun percentTextRoundsAndClamps() {
        assertEquals("100%", conversationZoomPercentText(1.0f))
        assertEquals("120%", conversationZoomPercentText(1.2f))
        assertEquals("70%", conversationZoomPercentText(0.2f))
        assertEquals("200%", conversationZoomPercentText(3.0f))
        assertEquals("100%", conversationZoomPercentText(Float.NaN))
    }
}
