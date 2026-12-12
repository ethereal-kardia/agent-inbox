package com.agentinbox.app.data

import android.os.Build
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class UnauthorizedException(message: String = "Unauthorized") : Exception(message)
class ApiException(val code: Int, message: String) : Exception(message)

object BridgeApiClient {
    private val jsonMediaType = "application/json; charset=utf-8".toMediaType()

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(20, TimeUnit.SECONDS)
        .build()

    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = false
    }

    private val jsonWithDefaults = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    fun normalizeBaseUrl(rawHostOrUrl: String): String {
        var trimmed = rawHostOrUrl.trim().trimEnd('/')
        if (trimmed.isBlank()) return ""

        val scheme = if (trimmed.startsWith("https://")) {
            trimmed = trimmed.removePrefix("https://")
            "https://"
        } else if (trimmed.startsWith("http://")) {
            trimmed = trimmed.removePrefix("http://")
            "http://"
        } else {
            "http://"
        }

        val hostPart: String
        val portPart: String
        if (trimmed.contains(":")) {
            val parts = trimmed.split(":", limit = 2)
            hostPart = parts[0]
            portPart = ":" + parts[1]
        } else {
            hostPart = trimmed
            portPart = ":8765"
        }

        val finalHost = if (hostPart.matches(Regex("""^\d{1,3}\.\d{1,3}\.\d{1,3}$"""))) {
            "100.$hostPart"
        } else {
            hostPart
        }

        return "$scheme$finalHost$portPart"
    }

    private fun executeRequest(request: Request): String {
        client.newCall(request).execute().use { response ->
            val bodyStr = response.body?.string().orEmpty()
            if (response.code == 401) {
                throw UnauthorizedException(bodyStr.ifBlank { "HTTP 401 Unauthorized" })
            }
            if (!response.isSuccessful) {
                throw ApiException(response.code, bodyStr.ifBlank { "HTTP ${response.code}" })
            }
            return bodyStr
        }
    }

    suspend fun exchangePair(
        baseUrl: String,
        pairToken: String,
        deviceName: String = Build.MODEL ?: "Android"
    ): PairExchangeResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/pair/exchange"
        val payload = json.encodeToString(
            PairExchangeRequest(pairToken = pairToken.trim(), deviceName = deviceName)
        )
        val request = Request.Builder()
            .url(url)
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(PairExchangeResponse.serializer(), body)
    }

    suspend fun pairTailscale(
        baseUrl: String,
        deviceName: String = Build.MODEL ?: "Android"
    ): PairExchangeResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/pair/tailscale"
        val payload = json.encodeToString(
            PairExchangeRequest(pairToken = "", deviceName = deviceName)
        )
        val request = Request.Builder()
            .url(url)
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(PairExchangeResponse.serializer(), body)
    }

    suspend fun getThreads(
        baseUrl: String,
        accessToken: String,
        q: String? = null,
        unreadOnly: Boolean = false,
        includeArchived: Boolean = false,
        limit: Int = 50,
        offset: Int = 0
    ): ThreadListResponse = withContext(Dispatchers.IO) {
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/threads".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val urlBuilder = base.newBuilder()
            .addQueryParameter("unread_only", unreadOnly.toString())
            .addQueryParameter("include_archived", includeArchived.toString())
            .addQueryParameter("limit", limit.toString())
            .addQueryParameter("offset", offset.toString())
        if (!q.isNullOrBlank()) {
            urlBuilder.addQueryParameter("q", q.trim())
        }
        val request = Request.Builder()
            .url(urlBuilder.build())
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadListResponse.serializer(), body)
    }

    suspend fun getThreadDetail(
        baseUrl: String,
        accessToken: String,
        threadId: String
    ): ThreadDetail = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadDetail.serializer(), body)
    }

    suspend fun getThreadMessages(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        limit: Int = 50,
        offset: Int = 0,
        includeThinking: Boolean = true,
        includeTools: Boolean = true,
        order: String = "desc"
    ): ThreadMessagesResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/messages".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("limit", limit.toString())
            .addQueryParameter("offset", offset.toString())
            .addQueryParameter("include_thinking", includeThinking.toString())
            .addQueryParameter("include_tools", includeTools.toString())
            .addQueryParameter("order", order)
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadMessagesResponse.serializer(), body)
    }

    suspend fun exportThreadMarkdown(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        includeThinking: Boolean = false,
        includeTools: Boolean = false
    ): ThreadExportResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/export".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("include_thinking", includeThinking.toString())
            .addQueryParameter("include_tools", includeTools.toString())
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadExportResponse.serializer(), body)
    }

    suspend fun patchThreadState(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        patch: ThreadStatePatch
    ): ThreadSummary = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/state"
        val payload = json.encodeToString(ThreadStatePatch.serializer(), patch)
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .patch(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadSummary.serializer(), body)
    }

    suspend fun bulkUpdateThreadState(
        baseUrl: String,
        accessToken: String,
        threadIds: List<String>,
        patch: ThreadStatePatch
    ): BulkThreadStateResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/bulk-state"
        val payload = json.encodeToString(
            BulkThreadStateRequest.serializer(),
            BulkThreadStateRequest(threadIds = threadIds, patch = patch)
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(BulkThreadStateResponse.serializer(), body)
    }

    suspend fun sendReply(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        message: String
    ): ThreadReplyResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/reply"
        val payload = json.encodeToString(
            ThreadReplyRequest.serializer(),
            ThreadReplyRequest(message = message)
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadReplyResponse.serializer(), body)
    }

    /** 実行中キューに積む（実行中 run が無ければ bridge 側で即時実行される）。 */
    suspend fun enqueueReply(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        message: String
    ): ThreadQueueAddResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/queue"
        val payload = json.encodeToString(
            ThreadQueueAddRequest.serializer(),
            ThreadQueueAddRequest(message = message)
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadQueueAddResponse.serializer(), body)
    }

    /** キューの中身（積まれた順、position は1始まり）。 */
    suspend fun getThreadQueue(
        baseUrl: String,
        accessToken: String,
        threadId: String
    ): ThreadQueueResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/queue"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadQueueResponse.serializer(), body)
    }

    /** キューから1件取り消す（実行中の run には影響しない）。 */
    suspend fun deleteQueueItem(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        itemId: String
    ): ThreadQueueDeleteResponse = withContext(Dispatchers.IO) {
        val encodedThread = URLEncoder.encode(threadId, "UTF-8")
        val encodedItem = URLEncoder.encode(itemId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedThread/queue/$encodedItem"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .delete()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadQueueDeleteResponse.serializer(), body)
    }

    suspend fun getModels(
        baseUrl: String,
        accessToken: String,
        agent: String
    ): List<ModelOption> = withContext(Dispatchers.IO) {
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/models".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("agent", agent)
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(AgentModelsResponse.serializer(), body).models
    }

    suspend fun browseWorkspaces(
        baseUrl: String,
        accessToken: String,
        path: String? = null
    ): WorkspaceBrowseResponse = withContext(Dispatchers.IO) {
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/workspaces/browse".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val builder = base.newBuilder()
        val trimmed = path?.trim().orEmpty()
        if (trimmed.isNotEmpty()) {
            builder.addQueryParameter("path", trimmed)
        }
        val request = Request.Builder()
            .url(builder.build())
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(WorkspaceBrowseResponse.serializer(), body)
    }

    suspend fun createThread(
        baseUrl: String,
        accessToken: String,
        agent: String,
        prompt: String,
        workspace: String? = null,
        model: String? = null,
        contextLength: Int? = null,
        reasoningEffort: String? = null,
        execPolicy: String = EXEC_POLICY_YOLO
    ): ThreadCreateResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads"
        val payload = json.encodeToString(
            ThreadCreateRequest.serializer(),
            ThreadCreateRequest(
                agent = agent,
                prompt = prompt,
                workspace = workspace?.trim()?.ifBlank { null },
                model = model?.trim()?.ifBlank { null },
                contextLength = contextLength,
                reasoningEffort = reasoningEffort?.trim()?.ifBlank { null },
                execPolicy = normalizeExecPolicy(execPolicy)
            )
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadCreateResponse.serializer(), body)
    }

    suspend fun cancelThread(
        baseUrl: String,
        accessToken: String,
        threadId: String
    ): ThreadCancelResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/cancel"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post("{}".toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadCancelResponse.serializer(), body)
    }

    suspend fun getActiveRuns(
        baseUrl: String,
        accessToken: String,
        tailLines: Int = 0
    ): ActiveRunsResponse = withContext(Dispatchers.IO) {
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/runs".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("tail", tailLines.toString())
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ActiveRunsResponse.serializer(), body)
    }

    /**
     * 終了済み run の差分取得（bridge B51）。since は epoch 秒。
     * ポーリング間隔より短く終わった run もここで拾える。
     */
    suspend fun getFinishedRuns(
        baseUrl: String,
        accessToken: String,
        sinceSeconds: Double,
        tailLines: Int = 0
    ): ActiveRunsResponse = withContext(Dispatchers.IO) {
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/runs".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("finished_only", "true")
            .addQueryParameter("since", sinceSeconds.toString())
            .addQueryParameter("tail", tailLines.toString())
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ActiveRunsResponse.serializer(), body)
    }

    suspend fun getThreadRun(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        tailLines: Int = 8
    ): ThreadRunStatus = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val base = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/run".toHttpUrlOrNull()
            ?: throw ApiException(0, "Invalid base URL: $baseUrl")
        val url = base.newBuilder()
            .addQueryParameter("tail", tailLines.toString())
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadRunStatus.serializer(), body)
    }

    /**
     * スレッドのコンテキスト使用量（bridge B64）。表示専用で、値はサーバーの実測/推計をそのまま出す。
     */
    suspend fun getThreadContext(
        baseUrl: String,
        accessToken: String,
        threadId: String
    ): ContextUsageResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/context"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ContextUsageResponse.serializer(), body)
    }

    suspend fun rewindThread(
        baseUrl: String,
        accessToken: String,
        threadId: String,
        messageId: String,
        inclusive: Boolean = false
    ): ThreadRewindResponse = withContext(Dispatchers.IO) {
        val encodedId = URLEncoder.encode(threadId, "UTF-8")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/$encodedId/rewind"
        val payload = json.encodeToString(
            ThreadRewindRequest.serializer(),
            ThreadRewindRequest(messageId = messageId, inclusive = inclusive)
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadRewindResponse.serializer(), body)
    }

    suspend fun uploadFile(
        baseUrl: String,
        accessToken: String,
        filename: String,
        mimeType: String,
        bytes: ByteArray
    ): UploadResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/uploads"
        val safeMime = mimeType.ifBlank { "application/octet-stream" }
        val mediaType = runCatching { safeMime.toMediaType() }
            .getOrDefault("application/octet-stream".toMediaType())
        val encodedName = URLEncoder.encode(filename.ifBlank { "upload.bin" }, "UTF-8").replace("+", "%20")
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .header("X-Filename", encodedName)
            .post(bytes.toRequestBody(mediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UploadResponse.serializer(), body)
    }

    suspend fun downloadUploadBytes(
        baseUrl: String,
        accessToken: String,
        storedFilename: String
    ): ByteArray = withContext(Dispatchers.IO) {
        val encodedName = URLEncoder.encode(storedFilename, "UTF-8").replace("+", "%20")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/uploads/$encodedName"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        client.newCall(request).execute().use { response ->
            if (response.code == 401) {
                throw UnauthorizedException("HTTP 401 Unauthorized")
            }
            if (!response.isSuccessful) {
                throw ApiException(response.code, "HTTP ${response.code}")
            }
            response.body?.bytes() ?: ByteArray(0)
        }
    }

    suspend fun getPreferences(
        baseUrl: String,
        accessToken: String
    ): UserPreferencesResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/preferences"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UserPreferencesResponse.serializer(), body)
    }

    suspend fun getHealth(
        baseUrl: String
    ): BridgeHealthResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/health"
        val request = Request.Builder()
            .url(url)
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(BridgeHealthResponse.serializer(), body)
    }

    suspend fun rebuildSearchIndex(
        baseUrl: String,
        accessToken: String
    ): SearchIndexRebuildResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/search/rebuild"
        val longClient = client.newBuilder()
            .readTimeout(120, TimeUnit.SECONDS)
            .build()
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post("{}".toRequestBody(jsonMediaType))
            .build()
        longClient.newCall(request).execute().use { response ->
            val bodyStr = response.body?.string().orEmpty()
            if (response.code == 401) {
                throw UnauthorizedException(bodyStr.ifBlank { "HTTP 401 Unauthorized" })
            }
            if (!response.isSuccessful) {
                throw ApiException(response.code, bodyStr.ifBlank { "HTTP ${response.code}" })
            }
            json.decodeFromString(SearchIndexRebuildResponse.serializer(), bodyStr)
        }
    }

    suspend fun putPreferences(
        baseUrl: String,
        accessToken: String,
        payload: UserPreferencesPayload
    ): UserPreferencesResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/preferences"
        val bodyStr = jsonWithDefaults.encodeToString(UserPreferencesPayload.serializer(), payload)
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .put(bodyStr.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UserPreferencesResponse.serializer(), body)
    }

    suspend fun getThreadStats(
        baseUrl: String,
        accessToken: String
    ): ThreadStatsResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/stats"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(ThreadStatsResponse.serializer(), body)
    }

    suspend fun getStaleThreads(
        baseUrl: String,
        accessToken: String,
        days: Int = 30,
        limit: Int = 200
    ): StaleThreadsResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/threads/stale?days=$days&exclude_pinned=true&exclude_starred=true&limit=$limit"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(StaleThreadsResponse.serializer(), body)
    }
    suspend fun listUploads(
        baseUrl: String,
        accessToken: String
    ): UploadListResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/uploads"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UploadListResponse.serializer(), body)
    }

    suspend fun deleteUpload(
        baseUrl: String,
        accessToken: String,
        filename: String
    ): UploadDeleteResponse = withContext(Dispatchers.IO) {
        val encoded = URLEncoder.encode(filename, "UTF-8").replace("+", "%20")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/uploads/$encoded"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .delete()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UploadDeleteResponse.serializer(), body)
    }

    suspend fun cleanupUploads(
        baseUrl: String,
        accessToken: String,
        olderThanDays: Int = 30,
        dryRun: Boolean = false
    ): UploadCleanupResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/uploads/cleanup?older_than_days=$olderThanDays&dry_run=$dryRun"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post("{}"
                .toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(UploadCleanupResponse.serializer(), body)
    }

    suspend fun listDevices(
        baseUrl: String,
        accessToken: String,
        includeRevoked: Boolean = false
    ): DeviceListResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/devices?include_revoked=$includeRevoked"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(DeviceListResponse.serializer(), body)
    }

    suspend fun revokeDevice(
        baseUrl: String,
        accessToken: String,
        deviceId: String
    ): DeviceRevokeResponse = withContext(Dispatchers.IO) {
        val encoded = URLEncoder.encode(deviceId, "UTF-8").replace("+", "%20")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/devices/$encoded"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .delete()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(DeviceRevokeResponse.serializer(), body)
    }

    suspend fun listLabels(
        baseUrl: String,
        accessToken: String,
        includeArchived: Boolean = false
    ): LabelListResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/labels?include_archived=$includeArchived"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .get()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(LabelListResponse.serializer(), body)
    }

    suspend fun renameLabel(
        baseUrl: String,
        accessToken: String,
        oldName: String,
        newName: String
    ): LabelRenameResponse = withContext(Dispatchers.IO) {
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/labels/rename"
        val payload = json.encodeToString(
            LabelRenameRequest.serializer(),
            LabelRenameRequest(oldName = oldName, newName = newName)
        )
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .post(payload.toRequestBody(jsonMediaType))
            .build()
        val body = executeRequest(request)
        json.decodeFromString(LabelRenameResponse.serializer(), body)
    }

    suspend fun deleteLabel(
        baseUrl: String,
        accessToken: String,
        label: String
    ): LabelDeleteResponse = withContext(Dispatchers.IO) {
        val encoded = URLEncoder.encode(label, "UTF-8").replace("+", "%20")
        val url = "${normalizeBaseUrl(baseUrl)}/api/v1/labels/$encoded"
        val request = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $accessToken")
            .delete()
            .build()
        val body = executeRequest(request)
        json.decodeFromString(LabelDeleteResponse.serializer(), body)
    }
}