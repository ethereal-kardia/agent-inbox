package com.agentinbox.app.ui

/**
 * 完了通知(N1)の「タップでスレッドへ」を cold start でも成立させるための保留箱。
 *
 * 通知タップは `MainActivity.onCreate` → `handleIncomingIntent` で同期的に
 * `selectThread()` へ渡るが、認証情報（baseUrl / token）は DataStore 由来で
 * 非同期にしか読めないため、この時点の `uiState.auth` は必ず null。
 * 旧実装は `selectThread()` の先頭で `auth ?: return` していたので、
 * アプリを閉じていた時の通知タップ（＝いちばん普通のケース）は捨てられ、
 * 認証後に `restoreLastThread()` が「前回開いていた別スレッド」を開いていた。
 *
 * ここでは auth 未確立時の要求を1件だけ保持し、認証確立後に1回だけ取り出す。
 * 「一覧へ戻る（null）」も明示要求として扱い、保留を破棄する。
 */
class NotificationThreadSelection {
    private var pending: String? = null

    /** auth 未確立時に届いた選択要求を保持する（null / 空白は保留の破棄）。 */
    fun hold(threadId: String?) {
        pending = threadId?.trim()?.takeIf { it.isNotEmpty() }
    }

    /** 保留中のスレッドIDを1回だけ取り出す（取り出したら消える）。 */
    fun takePending(): String? {
        val value = pending
        pending = null
        return value
    }

    /** 保留を捨てる（適用済み・一覧へ戻った時）。 */
    fun clear() {
        pending = null
    }

    /** 保留があるか（テストと診断用）。 */
    fun hasPending(): Boolean = pending != null
}
