package com.agentinbox.app.notify

import com.agentinbox.app.data.ThreadRunStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B116: 通知設定を OFF→ON に戻した時に、OFF 中に終わった run が一斉通知されないこと。
 *
 * ワーカーは設定 OFF で解除され、snapshot の watermark は OFF 前のまま残る。
 * そのまま再開すると `runsToNotify` は「watermark より後に終わった全 run」を返すため、
 * 通知IDがスレッド単位でも、別スレッドの古い完了がまとめて通知される
 * （実測: 3スレッド×OFF中の完了で通知対象 3 件）。
 */
class RunRebaselineOnEnableTest {

    private fun run(id: String, finishedAtMillis: Long) = ThreadRunStatus(
        threadId = id,
        agent = "hermes",
        running = false,
        finishedAt = java.time.Instant.ofEpochMilli(finishedAtMillis).toString(),
        exitCode = 0
    )

    @Test
    fun withoutRebaselineOldRunsFloodTheNotificationQueue() {
        val offAt = 1_797_000_000_000L
        val finished = listOf(
            run("hermes:a", offAt + 60_000),
            run("hermes:b", offAt + 120_000),
            run("hermes:c", offAt + 180_000)
        )
        // 旧挙動（再基準化なし）: OFF 前の watermark のままだと 3 件とも通知対象になる
        assertEquals(3, runsToNotify(finished, offAt).size)
    }

    @Test
    fun rebaselineDetectsOnlyTheOffToOnTransition() {
        // 起動直後の初回 emit（previous == null）は切り替えではない
        assertFalse(shouldRebaselineOnEnable(null, true))
        assertFalse(shouldRebaselineOnEnable(null, false))
        // OFF → ON だけ作り直す
        assertTrue(shouldRebaselineOnEnable(false, true))
        // ON → ON / ON → OFF は作り直さない
        assertFalse(shouldRebaselineOnEnable(true, true))
        assertFalse(shouldRebaselineOnEnable(true, false))
        assertFalse(shouldRebaselineOnEnable(false, false))
    }

    @Test
    fun rebaselineSuppressesRunsFinishedWhileDisabled() {
        val offAt = 1_797_000_000_000L
        val enableAt = offAt + 3_600_000L
        val finished = listOf(
            run("hermes:a", offAt + 60_000),
            run("hermes:b", offAt + 120_000),
            run("hermes:c", offAt + 180_000)
        )
        // ON に戻した瞬間に watermark を「今」へ進める → OFF 中の完了は通知しない
        assertEquals(0, runsToNotify(finished, enableAt).size)
    }

    @Test
    fun runFinishedAfterReenableIsStillNotified() {
        val enableAt = 1_797_000_000_000L
        val finished = listOf(
            // enable の 2 秒前に終わったものは（直後に観測されるので）通知しない
            run("hermes:before", enableAt - 2_000),
            // enable 後に終わったものは通知する
            run("hermes:after", enableAt + 90_000)
        )
        assertEquals(listOf("hermes:after"), runsToNotify(finished, enableAt).map { it.threadId })
    }
}
