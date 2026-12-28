package com.agentinbox.app.ui

import org.junit.Assert.assertEquals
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
}