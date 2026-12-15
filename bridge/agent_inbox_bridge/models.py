from typing import Literal, Optional
from pydantic import BaseModel
from datetime import datetime
import json

# スレッド単位の実行権限ポリシー（既定は現行動作と同じ全権限 yolo）
ExecPolicy = Literal["yolo", "standard", "readonly"]

class ThreadSummary(BaseModel):
    id: str
    agent: Literal["agy", "hermes", "opencode", "codex", "claude_code"]
    external_id: str
    title: str
    snippet: str
    status: Literal["running", "waiting_input", "idle", "error"]
    workspace: str
    updated_at: str
    unread: bool
    starred: bool
    archived: bool
    labels: list[str]
    message_count: int
    pinned: bool = False
    custom_title: Optional[str] = None
    note: Optional[str] = None
    snooze_until: Optional[str] = None
    exec_policy: ExecPolicy = "yolo"

class ThreadMessage(BaseModel):
    id: str
    role: Literal["user", "assistant", "tool", "system", "thinking", "notification"]
    content: str
    tool_name: Optional[str] = None
    timestamp: str

class ThreadDetail(ThreadSummary):
    messages: list[ThreadMessage]


class ContextCumulative(BaseModel):
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    estimated_cost_usd: Optional[float] = None


class ContextUsageResponse(BaseModel):
    thread_id: str
    agent: str
    model: Optional[str] = None
    context_length: Optional[int] = None
    context_length_source: Optional[str] = None
    used_tokens: Optional[int] = None
    used_tokens_source: str
    cumulative: ContextCumulative
    percent: Optional[float] = None
    message_count: int

class ThreadMessagesResponse(BaseModel):
    thread_id: str
    items: list[ThreadMessage]
    total: int
    limit: int
    offset: int
    has_more: bool


class StaleThreadsResponse(BaseModel):
    days: int
    exclude_pinned: bool
    exclude_starred: bool
    total: int
    items: list[ThreadSummary]


class ThreadExportResponse(BaseModel):
    thread_id: str
    filename: str
    markdown: str
    message_count: int

class ThreadListResponse(BaseModel):
    items: list[ThreadSummary]
    total: int
    limit: int
    offset: int

class ThreadStatePatch(BaseModel):
    unread: Optional[bool] = None
    starred: Optional[bool] = None
    archived: Optional[bool] = None
    labels: Optional[list[str]] = None
    pinned: Optional[bool] = None
    custom_title: Optional[str] = None
    note: Optional[str] = None
    snooze_until: Optional[str] = None
    exec_policy: Optional[ExecPolicy] = None


class BulkThreadStateRequest(BaseModel):
    thread_ids: list[str]
    patch: ThreadStatePatch


class BulkThreadStateResponse(BaseModel):
    updated_ids: list[str]
    not_found_ids: list[str]
    updated_count: int

class PairCreateResponse(BaseModel):
    pair_token: str
    expires_at: str
    qr_payload: str

class PairExchangeRequest(BaseModel):
    pair_token: str
    device_name: str = "Android"

class PairExchangeResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: str


class PairTailscaleRequest(BaseModel):
    device_name: Optional[str] = None

class ThreadReplyRequest(BaseModel):
    message: str

class ThreadReplyResponse(BaseModel):
    thread_id: str
    status: Literal["accepted"] = "accepted"
    pid: int
    queued_at: str
    exec_policy: str = "yolo"
    requested_exec_policy: str = "yolo"
    policy_note: Optional[str] = None

class ThreadQueueAddRequest(BaseModel):
    message: str


class ThreadQueueItem(BaseModel):
    id: str
    thread_id: str
    message: str
    created_at: str
    position: int


class ThreadQueueResponse(BaseModel):
    thread_id: str
    items: list[ThreadQueueItem]
    total: int
    running: bool = False


class ThreadQueueAddResponse(BaseModel):
    thread_id: str
    item_id: str
    # dispatched = 実行中 run が無かったので即時 dispatch した / queued = 先行 run の後ろに積んだ
    status: Literal["queued", "dispatched"]
    pid: Optional[int] = None
    position: int = 0
    total: int = 0
    # B175: 即時 dispatch 時は /reply と同じく要求値・実効値・降格 note を返す。
    # queued はまだ dispatch していないので実効値は None（要求値のみ）。
    exec_policy: Optional[str] = None
    requested_exec_policy: Optional[str] = None
    policy_note: Optional[str] = None


class ThreadQueueDeleteResponse(BaseModel):
    thread_id: str
    item_id: str
    removed: bool
    status: Literal["removed", "not_found"]
    remaining: int = 0


class ThreadCreateRequest(BaseModel):
    agent: Literal["agy", "hermes", "opencode"] = "agy"
    prompt: str
    workspace: Optional[str] = None
    model: Optional[str] = None
    context_length: Optional[int] = None
    reasoning_effort: Optional[str] = None
    exec_policy: ExecPolicy = "yolo"

class ThreadCreateResponse(BaseModel):
    agent: Literal["agy", "hermes", "opencode"]
    status: Literal["accepted"] = "accepted"
    pid: int
    queued_at: str
    # B160: 初回プロンプトで実際に適用したポリシー（/reply と同じ契約）
    exec_policy: str = "yolo"
    requested_exec_policy: str = "yolo"
    policy_note: Optional[str] = None

class ModelOption(BaseModel):
    id: str
    label: str
    default_context_length: Optional[int] = None
    max_context_length: Optional[int] = None
    context_options: list[int] = []
    default_reasoning: Optional[str] = None
    reasoning_options: list[str] = []

class AgentModelsResponse(BaseModel):
    agent: Literal["agy", "hermes", "opencode"]
    models: list[ModelOption]


class WorkspaceOption(BaseModel):
    path: str
    label: str


class WorkspaceListResponse(BaseModel):
    workspaces: list[WorkspaceOption]


class WorkspaceBrowseEntry(BaseModel):
    name: str
    path: str


class WorkspaceBrowseResponse(BaseModel):
    current_path: str
    current_label: str
    parent_path: Optional[str] = None
    home_path: str
    directories: list[WorkspaceBrowseEntry]


class ThreadCancelResponse(BaseModel):
    thread_id: str
    cancelled: bool
    status: Literal["cancelled", "not_running"]


class ThreadRunStatus(BaseModel):
    """実行中/直近終了したエージェント実行のライブ状態。"""

    thread_id: str
    agent: Optional[str] = None
    running: bool = False
    pid: Optional[int] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    elapsed_seconds: float = 0.0
    exit_code: Optional[int] = None
    tail: list[str] = []
    log_path: Optional[str] = None
    workspace: Optional[str] = None


class ActiveRunsResponse(BaseModel):
    runs: list[ThreadRunStatus]
    total: int


class ThreadRewindRequest(BaseModel):
    message_id: str
    inclusive: bool = False


class ThreadRewindResponse(BaseModel):
    thread_id: str
    message_id: str
    removed_count: int

class UploadResponse(BaseModel):
    path: str
    filename: str
    mime_type: str
    size: int


class SavedWorkspacePref(BaseModel):
    path: str
    alias: str = ""
    pinned: bool = False
    last_used_at: int = 0


class ReplyShortcutPref(BaseModel):
    id: str
    label: str
    text: str = ""
    action: Literal[
        "INPUT_TEXT",
        "SEND_TEXT",
        "PREV_SESSION",
        "NEXT_SESSION",
        "ARCHIVE",
        "TOGGLE_PIN",
        "TOGGLE_STAR",
        "TOGGLE_UNREAD",
        "SNOOZE",
        "LABELS",
        "NOTE",
        "EXPORT",
        "RELOAD",
    ] = "INPUT_TEXT"


class UserPreferences(BaseModel):
    default_agent: Literal["agy", "hermes", "opencode"] = "agy"
    default_workspace: str = ""
    saved_workspaces: list[SavedWorkspacePref] = []
    shortcuts: Optional[list[ReplyShortcutPref]] = None


class UserPreferencesResponse(UserPreferences):
    updated_at: Optional[float] = None


class SearchIndexRebuildResponse(BaseModel):
    status: Literal["ok"] = "ok"
    indexed: int
    skipped: int
    removed: int
    indexed_conversations: int
    indexed_documents: int
    db_size_bytes: int


class LabelStat(BaseModel):
    name: str
    count: int


class LabelListResponse(BaseModel):
    labels: list[LabelStat]


class LabelRenameRequest(BaseModel):
    old_name: str
    new_name: str


class LabelRenameResponse(BaseModel):
    old_name: str
    new_name: str
    updated_count: int


class LabelDeleteResponse(BaseModel):
    name: str
    updated_count: int


class ThreadStatsResponse(BaseModel):
    total: int
    active: int
    archived: int
    unread: int
    pinned: int
    starred: int
    running: int
    snoozed: int = 0
    by_agent: dict[str, int]


class DeviceInfo(BaseModel):
    device_id: str
    device_name: str
    sub: str = "mobile"
    created_at: str
    expires_at: str
    last_seen_at: Optional[str] = None
    revoked: bool = False
    revoked_at: Optional[str] = None
    is_current: bool = False


class DeviceListResponse(BaseModel):
    items: list[DeviceInfo]
    total: int


class DeviceRevokeResponse(BaseModel):
    device_id: str
    device_name: str
    revoked: bool
    revoked_at: str


class DevicePruneItem(BaseModel):
    device_id: str
    device_name: str
    created_at: Optional[str] = None


class DevicePruneResponse(BaseModel):
    dry_run: bool
    max_age_days: float
    candidate_count: int
    pruned_count: int
    devices: list[DevicePruneItem] = []


class UploadItem(BaseModel):
    filename: str
    path: str
    size: int
    updated_at: str


class UploadListResponse(BaseModel):
    items: list[UploadItem]
    total_count: int
    total_bytes: int


class UploadDeleteResponse(BaseModel):
    filename: str
    deleted: bool
    freed_bytes: int


class UploadCleanupResponse(BaseModel):
    dry_run: bool
    older_than_days: int
    deleted_files: list[str]
    deleted_count: int
    freed_bytes: int


class ThreadStateBackupItem(BaseModel):
    unread: Optional[bool] = None
    starred: Optional[bool] = None
    archived: Optional[bool] = None
    labels: Optional[list[str]] = None
    pinned: Optional[bool] = None
    custom_title: Optional[str] = None
    note: Optional[str] = None
    snooze_until: Optional[str] = None
    exec_policy: Optional[ExecPolicy] = None


class StateBackupPayload(BaseModel):
    version: int = 1
    exported_at: Optional[str] = None
    preferences: Optional[UserPreferences] = None
    thread_states: dict[str, ThreadStateBackupItem] = {}


class StateBackupImportRequest(BaseModel):
    mode: Literal["merge", "replace"] = "merge"
    preferences: Optional[UserPreferences] = None
    thread_states: dict[str, ThreadStateBackupItem] = {}


class StateBackupImportResponse(BaseModel):
    mode: Literal["merge", "replace"]
    restored_thread_states: int
    restored_preferences: bool
