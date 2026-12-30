package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ChatComposerKeyEventTest {

    @Test
    fun ctrlEnterKeyDownSubmitsWhenCanSubmit() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = true,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 0,
            canSubmit = true
        )
        assertEquals(CtrlEnterKeyAction.SUBMIT, action)
    }

    @Test
    fun ctrlEnterKeyDownConsumesWithoutSubmittingWhenCannotSubmit() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = true,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 0,
            canSubmit = false
        )
        assertEquals(CtrlEnterKeyAction.CONSUME_ONLY, action)
    }

    @Test
    fun ctrlEnterKeyRepeatConsumesWithoutDuplicateSubmit() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = true,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 1,
            canSubmit = true
        )
        assertEquals(CtrlEnterKeyAction.CONSUME_ONLY, action)
    }

    @Test
    fun ctrlEnterKeyUpConsumesEvent() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = true,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = false,
            isKeyUp = true,
            repeatCount = 0,
            canSubmit = true
        )
        assertEquals(CtrlEnterKeyAction.CONSUME_ONLY, action)
    }

    @Test
    fun plainEnterPassesThroughForNewline() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = true,
            isCtrlPressed = false,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 0,
            canSubmit = true
        )
        assertEquals(CtrlEnterKeyAction.NONE, action)
    }

    @Test
    fun extraModifierKeysPassThrough() {
        assertEquals(
            CtrlEnterKeyAction.NONE,
            resolveCtrlEnterKeyAction(
                isEnterKey = true,
                isCtrlPressed = true,
                isAltPressed = true,
                isMetaPressed = false,
                isShiftPressed = false,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                canSubmit = true
            )
        )
        assertEquals(
            CtrlEnterKeyAction.NONE,
            resolveCtrlEnterKeyAction(
                isEnterKey = true,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = true,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                canSubmit = true
            )
        )
        assertEquals(
            CtrlEnterKeyAction.NONE,
            resolveCtrlEnterKeyAction(
                isEnterKey = true,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = true,
                isShiftPressed = false,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0,
                canSubmit = true
            )
        )
    }

    @Test
    fun nonEnterKeyWithCtrlPassesThroughIncludingCtrlSpace() {
        val action = resolveCtrlEnterKeyAction(
            isEnterKey = false,
            isCtrlPressed = true,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 0,
            canSubmit = true
        )
        assertEquals(CtrlEnterKeyAction.NONE, action)
    }

    @Test
    fun syncExternalReplyTextSkipsWhenUnchanged() {
        assertFalse(
            shouldSyncExternalReplyText(
                currentText = "hello",
                externalText = "hello",
                lastEmittedText = "hello",
                hasComposition = false
            )
        )
    }

    @Test
    fun syncExternalReplyTextAlwaysAppliesEmptyClearEvenDuringComposition() {
        assertTrue(
            shouldSyncExternalReplyText(
                currentText = "にほんご",
                externalText = "",
                lastEmittedText = "にほんご",
                hasComposition = true
            )
        )
    }

    @Test
    fun syncExternalReplyTextSkipsDelayedEchoDuringComposition() {
        assertFalse(
            shouldSyncExternalReplyText(
                currentText = "あい",
                externalText = "あ",
                lastEmittedText = "あい",
                hasComposition = true
            )
        )
    }

    @Test
    fun syncExternalReplyTextSkipsStaleEmittedEcho() {
        assertFalse(
            shouldSyncExternalReplyText(
                currentText = "abc",
                externalText = "ab",
                lastEmittedText = "ab",
                hasComposition = false
            )
        )
    }

    @Test
    fun syncExternalReplyTextAppliesExternalUpdateWhenNotComposing() {
        assertTrue(
            shouldSyncExternalReplyText(
                currentText = "",
                externalText = "shared text",
                lastEmittedText = "",
                hasComposition = false
            )
        )
    }

    @Test
    fun escapeKeyDownClearsFocus() {
        val action = resolveEscapeClearFocusAction(
            isEscapeKey = true,
            isCtrlPressed = false,
            isAltPressed = false,
            isMetaPressed = false,
            isShiftPressed = false,
            isKeyDown = true,
            isKeyUp = false,
            repeatCount = 0
        )
        assertEquals(EscapeClearFocusAction.CLEAR_FOCUS, action)
    }

    @Test
    fun escapeKeyRepeatAndUpConsumeOnly() {
        assertEquals(
            EscapeClearFocusAction.CONSUME_ONLY,
            resolveEscapeClearFocusAction(
                isEscapeKey = true,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 1
            )
        )
        assertEquals(
            EscapeClearFocusAction.CONSUME_ONLY,
            resolveEscapeClearFocusAction(
                isEscapeKey = true,
                isCtrlPressed = false,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                isKeyDown = false,
                isKeyUp = true,
                repeatCount = 0
            )
        )
    }

    @Test
    fun escapeWithModifierPassesThrough() {
        assertEquals(
            EscapeClearFocusAction.NONE,
            resolveEscapeClearFocusAction(
                isEscapeKey = true,
                isCtrlPressed = true,
                isAltPressed = false,
                isMetaPressed = false,
                isShiftPressed = false,
                isKeyDown = true,
                isKeyUp = false,
                repeatCount = 0
            )
        )
    }

    @Test
    fun unhandledArrowKeyDownAndUpAreConsumedToKeepFocus() {
        assertTrue(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = true,
                isAltPressed = false,
                isMetaPressed = false,
                isKeyDown = true,
                isKeyUp = false
            )
        )
        assertTrue(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = true,
                isAltPressed = false,
                isMetaPressed = false,
                isKeyDown = false,
                isKeyUp = true
            )
        )
    }

    @Test
    fun unhandledArrowKeyWithAltOrMetaPassesThrough() {
        assertFalse(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = true,
                isAltPressed = true,
                isMetaPressed = false,
                isKeyDown = true,
                isKeyUp = false
            )
        )
        assertFalse(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = true,
                isAltPressed = false,
                isMetaPressed = true,
                isKeyDown = true,
                isKeyUp = false
            )
        )
    }

    @Test
    fun nonArrowKeyAndUnknownEventTypePassThrough() {
        assertFalse(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = false,
                isAltPressed = false,
                isMetaPressed = false,
                isKeyDown = true,
                isKeyUp = false
            )
        )
        assertFalse(
            shouldConsumeUnhandledArrowKey(
                isArrowKey = true,
                isAltPressed = false,
                isMetaPressed = false,
                isKeyDown = false,
                isKeyUp = false
            )
        )
    }
}