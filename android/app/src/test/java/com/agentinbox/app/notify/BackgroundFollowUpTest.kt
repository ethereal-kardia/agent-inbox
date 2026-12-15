package com.agentinbox.app.notify

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B201: 実行中 run を残してアプリを背景へ移る時、2分の追いかけを積む。
 *
 * 追いかけは RunWatchWorker が「実行中 run を観測した後」にしか積めないので、
 * 返信送信直後にアプリを閉じると15分定期ワーカーまで誰も実行中を観測せず、
 * 完了通知(N1)が最大15分遅れていた。onStop で1回積んで連鎖へ渡す。
 */
class BackgroundFollowUpTest {

    @Test
    fun backgroundWithActiveRunAndNotificationsOnSchedulesFollowUp() {
        assertTrue(shouldScheduleFastFollowUpOnBackground(notifyEnabled = true, hasActiveRun = true))
    }

    @Test
    fun backgroundWithoutActiveRunDoesNotSchedule() {
        assertFalse(shouldScheduleFastFollowUpOnBackground(notifyEnabled = true, hasActiveRun = false))
    }

    @Test
    fun notificationsOffNeverSchedules() {
        assertFalse(shouldScheduleFastFollowUpOnBackground(notifyEnabled = false, hasActiveRun = true))
        assertFalse(shouldScheduleFastFollowUpOnBackground(notifyEnabled = false, hasActiveRun = false))
    }

    @Test
    fun anyRunningSignalCountsAsActiveRun() {
        // 一覧の status
        assertTrue(isAnyRunActive(listOf("idle", "running"), runStatusRunning = false, detailStatus = "idle"))
        // 追跡中の runStatus（詳細を開いていない時）
        assertTrue(isAnyRunActive(emptyList(), runStatusRunning = true, detailStatus = null))
        // 詳細の status（別端末が始めた run は一覧がまだ古いことがある）
        assertTrue(isAnyRunActive(listOf("idle"), runStatusRunning = null, detailStatus = "running"))
    }

    @Test
    fun idleStateIsNotActive() {
        assertFalse(isAnyRunActive(listOf("idle", "idle"), runStatusRunning = false, detailStatus = "idle"))
        assertFalse(isAnyRunActive(emptyList(), runStatusRunning = null, detailStatus = null))
        // runStatus.running は null を true と誤認しない
        assertFalse(isAnyRunActive(emptyList(), runStatusRunning = null, detailStatus = "idle"))
    }

    @Test
    fun followUpIsMuchShorterThanThePeriodicInterval() {
        // 背景へ移る時に積む遅延が定期間隔（15分）と変わらないと意味が無い
        assertEquals(120L, FAST_FOLLOW_UP_SECONDS)
        assertTrue(FAST_FOLLOW_UP_SECONDS < RunWatchScheduler.INTERVAL_MINUTES * 60)
        // 追いかけは「実行中を観測した時だけ」積まれる（＝観測前に閉じると積まれない）
        assertNull(fastFollowUpDelaySeconds(0))
        assertEquals(FAST_FOLLOW_UP_SECONDS, fastFollowUpDelaySeconds(1))
    }
}
