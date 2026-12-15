package com.agentinbox.app.data

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * 返信ポーリングの期限更新（B174）。
 *
 * startReplyPolling は期限（REPLY_POLL_MAX_MINUTES=60分）だけでループを抜けていたため、
 * 60分を超えて走り続ける run では「まだ実行中」を実測していても追跡を打ち切っていた。
 * 実行中/キュー残を観測している間は期限を now + 上限 に更新し続ける。
 */
class ReplyPollDeadlineTest {

    private val maxMillis = 60L * 60_000L
    private val deadline = 10_000_000L

    @Test
    fun activeRunAtDeadlineExtendsDeadline() {
        val now = deadline + 1
        assertEquals(
            now + maxMillis,
            replyPollDeadlineAfterObservation(
                nowMillis = now,
                deadlineMillis = deadline,
                maxMillis = maxMillis,
                running = true,
                queuedCount = 0
            )
        )
    }

    @Test
    fun queuedInstructionsExtendDeadlineEvenWhenIdle() {
        val now = deadline + 5_000L
        assertEquals(
            now + maxMillis,
            replyPollDeadlineAfterObservation(
                nowMillis = now,
                deadlineMillis = deadline,
                maxMillis = maxMillis,
                running = false,
                queuedCount = 2
            )
        )
    }

    @Test
    fun activeObservationSlidesDeadlineForward() {
        val now = deadline - 10_000L
        assertEquals(
            now + maxMillis,
            replyPollDeadlineAfterObservation(
                nowMillis = now,
                deadlineMillis = deadline,
                maxMillis = maxMillis,
                running = true,
                queuedCount = 0
            )
        )
    }

    @Test
    fun idleObservationKeepsDeadlineSoLoopCanEnd() {
        val now = deadline + 1
        assertEquals(
            deadline,
            replyPollDeadlineAfterObservation(
                nowMillis = now,
                deadlineMillis = deadline,
                maxMillis = maxMillis,
                running = false,
                queuedCount = 0
            )
        )
    }
}
