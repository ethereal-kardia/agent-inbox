package com.agentinbox.app.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * N2/B200: cancel 成功後のライブ追跡の開始可否と、楽観的な実行中表示の切り分け。
 *
 * bridge の `pump` はキュー項目を先頭から pop してから `_active_procs`/`_runs` に登録する。
 * その窓（隔離実測: dispatch 0.5〜2.3ms、0.5 秒に拡大したプローブでは 49 サンプル中 20 が
 * `/run` running=false かつ `/queue` total=0）では旧判定 `shouldResumeTrackingAfterCancel(false, 0)`
 * が false になり、直後に実行されるキュー項目の追跡を失っていた。取得失敗（null, null）も同様。
 */
class CancelTrackingPlanTest {

    @Test
    fun alwaysStartsTrackingEvenWhenSnapshotLooksIdle() {
        // 旧コードでは早期 return（追跡しない）だった組み合わせ
        val idle = cancelTrackingPlan(runRunning = false, queuedCount = 0)
        assertTrue(idle.startTracking)
        assertFalse(idle.optimisticRunning)

        val unknown = cancelTrackingPlan(runRunning = null, queuedCount = null)
        assertTrue(unknown.startTracking)
        assertFalse(unknown.optimisticRunning)

        val queueOnlyFailed = cancelTrackingPlan(runRunning = false, queuedCount = null)
        assertTrue(queueOnlyFailed.startTracking)
        assertFalse(queueOnlyFailed.optimisticRunning)
    }

    @Test
    fun observedBusyAlsoShowsOptimisticRunning() {
        val running = cancelTrackingPlan(runRunning = true, queuedCount = 0)
        assertTrue(running.startTracking)
        assertTrue(running.optimisticRunning)

        val queued = cancelTrackingPlan(runRunning = false, queuedCount = 1)
        assertTrue(queued.startTracking)
        assertTrue(queued.optimisticRunning)

        val runUnknown = cancelTrackingPlan(runRunning = null, queuedCount = 2)
        assertTrue(runUnknown.startTracking)
        assertTrue(runUnknown.optimisticRunning)
    }

    @Test
    fun displayPredicateStillMatchesResumeContract() {
        // 楽観表示の判定は従来の shouldResumeTrackingAfterCancel と同じ契約のまま
        assertFalse(cancelTrackingPlan(false, 0).optimisticRunning)
        assertTrue(cancelTrackingPlan(false, 1).optimisticRunning)
        assertTrue(cancelTrackingPlan(true, 0).optimisticRunning)
    }
}
