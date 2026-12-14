package com.agentinbox.app.data

import com.agentinbox.app.notify.RunNotificationKind
import com.agentinbox.app.notify.notificationKind
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 停止した run を「失敗」として描画しない（B121）。
 *
 * bridge の `/cancel` は SIGTERM を送るので、終了した run の exit_code は -15
 * （TERM を無視する CLI は猶予後 SIGKILL で -9）になる。
 * 通知は B112 で INTERRUPTED 扱いになったが、スレッド詳細の実行カードは
 * `ThreadRunStatus.failed()`（exit_code != 0）だけで色と文面を決めていたため、
 * スマホから停止した直後に赤い「失敗 · 00:03」が表示されていた
 * （実測: 隔離bridge の `/threads/{id}/run` が exit_code=-15 / failed()=true）。
 */
class RunStopNotFailureTest {

    private fun run(exitCode: Int?, running: Boolean = false) = ThreadRunStatus(
        threadId = "hermes:h1",
        agent = "hermes",
        running = running,
        startedAt = "2026-12-14T06:19:23.886206+00:00",
        finishedAt = "2026-12-14T06:19:25.396177+00:00",
        exitCode = exitCode
    )

    @Test
    fun stoppedRunsAreNotFailures() {
        for (code in listOf(-15, -9, 130, 137, 143)) {
            val stopped = run(code)
            assertFalse("exit $code must not be shown as failure", stopped.failed())
            assertEquals(
                "exit $code must be interrupted",
                RunNotificationKind.INTERRUPTED,
                notificationKind(stopped)
            )
        }
    }

    @Test
    fun realFailuresStayFailures() {
        for (code in listOf(1, 2, 127)) {
            val broken = run(code)
            assertTrue("exit $code must stay a failure", broken.failed())
            assertEquals(
                "exit $code must be failed",
                RunNotificationKind.FAILED,
                notificationKind(broken)
            )
        }
    }

    @Test
    fun successAndRunningAreNotFailures() {
        assertFalse(run(0).failed())
        assertFalse(run(null).failed())
        // 実行中は終了コードが入っていても失敗表示にしない
        assertFalse(run(1, running = true).failed())
        assertFalse(run(-15, running = true).failed())
    }
}
