package com.agentinbox.app.notify

import com.agentinbox.app.data.INTERRUPTED_EXIT_CODES
import com.agentinbox.app.data.ThreadRunStatus
import com.agentinbox.app.data.isInterruptedExit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 停止（cancel / サービス停止）を「失敗」通知にしない。
 *
 * bridge の cancel は SIGTERM を送るので、終了した run の exit_code は -15（TERM を無視する
 * CLI は猶予後 SIGKILL で -9）になる。従来の通知は `ThreadRunStatus.failed()`
 * （exit_code != 0）だけで文面を決めていたため、スマホから停止ボタンを押した直後に
 * 「エージェント失敗（終了コード -15）」が届いていた。
 * `notificationKind()` はシグナル由来の終了コードを INTERRUPTED として扱う。
 */
class RunNotifyInterruptedTest {

    private fun run(exitCode: Int?, running: Boolean = false, id: String = "hermes:h1") =
        ThreadRunStatus(
            threadId = id,
            agent = "hermes",
            running = running,
            finishedAt = "2026-12-14T03:58:27.251099+00:00",
            exitCode = exitCode
        )

    @Test
    fun cancelSigtermIsInterruptedNotFailed() {
        val cancelled = run(-15)
        // B121: 実行カードも同じ判定を使うようになったため failed() も停止を失敗扱いしない
        assertFalse(cancelled.failed())
        assertEquals(RunNotificationKind.INTERRUPTED, notificationKind(cancelled))
    }

    @Test
    fun escalatedSigkillIsInterrupted() {
        assertEquals(RunNotificationKind.INTERRUPTED, notificationKind(run(-9)))
    }

    @Test
    fun shellStyleSignalExitCodesAreInterrupted() {
        for (code in listOf(130, 137, 143)) {
            assertEquals("exit $code", RunNotificationKind.INTERRUPTED, notificationKind(run(code)))
            assertTrue("exit $code", isInterruptedExit(code))
        }
    }

    @Test
    fun realFailureStaysFailed() {
        for (code in listOf(1, 2, 127, 255)) {
            assertEquals("exit $code", RunNotificationKind.FAILED, notificationKind(run(code)))
            assertFalse("exit $code", isInterruptedExit(code))
        }
    }

    @Test
    fun successIsFinished() {
        assertEquals(RunNotificationKind.FINISHED, notificationKind(run(0)))
    }

    @Test
    fun unknownExitCodeIsFinishedLikeFailedFalse() {
        // adopted run など exit_code を取れない run（null）は従来どおり「完了」扱い。
        assertEquals(RunNotificationKind.FINISHED, notificationKind(run(null)))
        assertFalse(isInterruptedExit(null))
    }

    @Test
    fun runningRunIsNotReportedAsFailed() {
        assertEquals(RunNotificationKind.FINISHED, notificationKind(run(null, running = true)))
    }

    @Test
    fun interruptedThenRealFailureKeepDistinctKinds() {
        // キュー(N2)の連続実行: 停止 → 本物の失敗 が同じスレッドで起きても取り違えない。
        val stopped = run(-15, id = "hermes:q")
        val broken = run(1, id = "hermes:q")
        assertEquals(RunNotificationKind.INTERRUPTED, notificationKind(stopped))
        assertEquals(RunNotificationKind.FAILED, notificationKind(broken))
    }

    @Test
    fun interruptedCodesAreOnlySignalDerived() {
        assertFalse(isInterruptedExit(0))
        assertFalse(isInterruptedExit(1))
        assertTrue(isInterruptedExit(-15))
        assertEquals(setOf(-15, -9, 130, 137, 143), INTERRUPTED_EXIT_CODES)
    }
}
