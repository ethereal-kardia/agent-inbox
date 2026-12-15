package com.agentinbox.app.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * N2: cancel 後のライブ追跡再開の判定。
 *
 * bridge の `/cancel` は「いま走っている run」を止めるだけで、実行中キュー(N2)は
 * reaper が run 終了直後に次を dispatch するため止まらない。アプリが cancel 成功で
 * 追跡を打ち切ると、キューが走っている間の進捗・停止・完了が画面に出ない
 * （実測: 隔離 :8766 で cancel 後も残り2件が順に走り、終了履歴3件）。
 */
class ResumeTrackingAfterCancelTest {

    @Test
    fun queueRemainingRestartsTrackingEvenIfNoRunYet() {
        // run がまだ立ち上がっていない瞬間（reaper の dispatch 前）でもキューが残っていれば追跡する
        assertTrue(shouldResumeTrackingAfterCancel(runRunning = false, queuedCount = 1))
        assertTrue(shouldResumeTrackingAfterCancel(runRunning = false, queuedCount = 3))
    }

    @Test
    fun liveRunRestartsTrackingEvenWithoutQueue() {
        // TERM を無視する CLI は猶予中まだ生きている（B71/B77）。終了を拾うため追跡する
        assertTrue(shouldResumeTrackingAfterCancel(runRunning = true, queuedCount = 0))
    }

    @Test
    fun nothingLeftKeepsTheOptimisticIdleState() {
        // 止めただけでキューも run も無い＝従来どおり idle のまま（無駄なポーリングをしない）
        assertFalse(shouldResumeTrackingAfterCancel(runRunning = false, queuedCount = 0))
    }

    @Test
    fun queueResponseFailureFallsBackToRunState() {
        // /queue が取れない（null）でも run が生きていれば追跡する
        assertTrue(shouldResumeTrackingAfterCancel(runRunning = true, queuedCount = null))
        assertFalse(shouldResumeTrackingAfterCancel(runRunning = false, queuedCount = null))
    }

    @Test
    fun runResponseFailureFallsBackToQueueCount() {
        // /run が取れない（null）でもキューが残っていれば追跡する
        assertTrue(shouldResumeTrackingAfterCancel(runRunning = null, queuedCount = 2))
        assertFalse(shouldResumeTrackingAfterCancel(runRunning = null, queuedCount = 0))
    }

    @Test
    fun bothUnknownDoesNotStartPolling() {
        // 両方失敗＝判定不能。表示用の shouldResumeTrackingAfterCancel は false（B200 以降、
        // ライブ追跡の開始可否は cancelTrackingPlan が常に true で決める）
        assertFalse(shouldResumeTrackingAfterCancel(runRunning = null, queuedCount = null))
    }

    @Test
    fun cancelDoesNotClearQueueContract() {
        // 前提の固定: キューが残っている限り shouldKeepPolling は true（cancel はキューを消さない）
        assertTrue(shouldKeepPolling(running = false, queuedCount = 1))
        assertFalse(shouldKeepPolling(running = false, queuedCount = 0))
    }
}
