package com.agentinbox.app.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * B188: キュー項目の取り消し応答（removed）からの追跡再開判定（N2）。
 *
 * bridge の `DELETE .../queue/{item_id}` は、項目が既に dispatch 決定済み
 * （pump が先頭を原子的に確保した後・B76）だと `removed=false / status="not_found"` を返し、
 * その指示は実際には走っている（隔離 bridge の実測: removed=false かつ /run running=true）。
 * アプリは従来この応答を無視して項目をローカル表示から消していたため、走っている run の
 * 進捗・停止・完了が画面に出ないまま「取り消せた」と見えていた。
 */
class QueueCancelTrackingTest {

    @Test
    fun notRemovedMeansAlreadyDispatchedSoTrackingStarts() {
        assertTrue(shouldResumeTrackingAfterQueueCancel(removed = false))
    }

    @Test
    fun removedMeansReallyGoneSoNoTrackingNeeded() {
        assertFalse(shouldResumeTrackingAfterQueueCancel(removed = true))
    }

    @Test
    fun dispatchedWindowBeforeRunIsVisibleStillNeedsTracking() {
        // B76 の removed=false は run が /run に現れる前（spawn 直後）にも返り得る。
        // その窓では shouldResumeTrackingAfterCancel(false, 0) は false なので、
        // removed=false からは無条件に追跡を始める必要がある（前提の固定）。
        assertFalse(shouldResumeTrackingAfterCancel(runRunning = false, queuedCount = 0))
        assertTrue(shouldResumeTrackingAfterQueueCancel(removed = false))
    }
}
