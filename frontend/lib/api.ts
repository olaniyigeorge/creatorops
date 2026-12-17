// Typed API client. Every call goes through /api (rewritten to the backend) with the session cookie.

export type Role = "owner" | "editor";
export type Autonomy = "low" | "medium" | "high";
export type RunStatus = "pending" | "running" | "waiting_approval" | "succeeded" | "failed";
export type JsonObject = Record<string, unknown>;

export interface User { id: string; email: string; name: string }
export interface WorkspaceSummary { id: string; name: string; role: Role }
export interface Workspace {
  id: string;
  name: string;
  autonomy: Autonomy;
  guardrail_threshold: number;
  publish_human_floor: number;
  video_gen_enabled: boolean;
  video_budget_usd: number;
  video_spent_usd: number;
  brand_json: JsonObject;
  rubric_json: JsonObject;
}
export type WorkspaceUpdate = Partial<Pick<Workspace,
  "name" | "autonomy" | "guardrail_threshold" | "publish_human_floor" |
  "video_gen_enabled" | "video_budget_usd" | "brand_json" | "rubric_json">>;

export interface Member { user_id: string; email: string; name: string; role: Role }
export interface Invitation { id: string; email: string; role: Role; expires_at: string; token: string }

export type Goal = "growth" | "monetization" | "engagement";
export interface ChannelProfile {
  channel_name: string;
  goal: Goal;
  audience: string;
  tone: string;
  brand_voice: string;
  niche_hint: string | null;
  banned_topics: string[];
  extra_rules: string[];
  competitors: string[];
  videos_per_week: number;
  region_code: string;
}

export interface Action {
  id: string;
  step_key: string;
  type: string;
  summary: string;
  status: string;
  verdict: string | null;
  gate_reason: string | null;
  guardrail_score: number | null;
  estimated_cost_usd: number | null;
  result_json: JsonObject | null;
  created_at: string;
}
export interface Run {
  id: string;
  workflow: string;
  params_json: JsonObject;
  status: RunStatus;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}
export interface RunDetail extends Run { actions: Action[] }

export interface Approval {
  id: string;
  status: "pending" | "approved" | "rejected";
  decision_note: string | null;
  decided_at: string | null;
  created_at: string;
  action: Action;
  payload: JsonObject;
  guardrail_feedback: string | null;
}
export interface ApprovalDecision {
  decision: "approve" | "reject";
  note?: string;
  edited_payload?: JsonObject;
}

export interface Notification {
  id: string;
  kind: string;
  title: string;
  body: string;
  link: string | null;
  read_at: string | null;
  created_at: string;
}

export interface CreativePackage {
  titles: { title: string; angle: string }[];
  description: string;
  tags: string[];
  thumbnail_concepts: string[];
  video_plan: string[];
}
export interface GoogleCalendarStatus {
  connected: boolean;
  email: string | null;
  oauth_configured: boolean;
}

export interface CalendarItem {
  id: string;
  idea_json: {
    title?: string;
    hook?: string;
    keywords?: string[];
    format?: string;
    creative?: CreativePackage;
    thumbnail_asset_id?: string;
    google_calendar_event_id?: string;
    google_calendar_html_link?: string;
    google_calendar_synced_at?: string;
  };
  scheduled_for: string | null;
  status: string;
}

export type BriefStatus = "draft" | "assigned" | "in_progress" | "submitted" | "changes_requested" | "done";

export interface YouTubeStatus {
  connected: boolean;
  channel_title: string | null;
  oauth_configured: boolean;
}

export interface SignedUpload {
  upload_url: string;
  cloud_name: string;
  api_key: string;
  timestamp: number;
  signature: string;
  folder: string;
  resource_type: string;
  tags: string;
}

export interface Deliverable {
  id: string;
  kind: "video" | "thumbnail" | "captions" | string;
  source: "editor" | "ai" | "owner" | string;
  public_id: string;
  version: number;
  url: string;
  filename: string;
  bytes: number | null;
  duration: number | null;
  format: string;
  notes: string;
  uploaded_by_name: string;
  created_at: string;
}

export interface VideoScenePrompt {
  scene_number: number;
  duration_seconds: number;
  visual_prompt: string;
  voiceover: string;
  on_screen_text: string;
}

export interface VideoPromptPack {
  hook: string;
  aspect_ratio: string;
  target_duration_seconds: number;
  style_direction: string;
  voiceover_script: string;
  scenes: VideoScenePrompt[];
  export_prompt: string;
  generated_at?: string;
}

export interface ReviewNote {
  author: string;
  role?: string;
  text: string;
  timestamp_sec: number | null;
  created_at: string;
}

export interface YouTubeMetadata {
  title: string;
  description: string;
  tags: string[];
  category_id: string;
  privacy_status: "private" | "unlisted" | "public";
  publish_at: string | null;
  video_asset_id: string | null;
  thumbnail_asset_id: string | null;
  locked?: boolean;
}

export interface YouTubePublish {
  video_id: string;
  url: string;
  privacy_status: string;
  publish_at: string | null;
  published_at: string;
  thumbnail_set?: boolean;
  status: string;
}

export interface ProductionPanel {
  item: CalendarItem;
  brief: Brief | null;
  deliverables: Deliverable[];
  ai_video_prompt_pack: VideoPromptPack | null;
  review: { status: string; notes: ReviewNote[]; updated_at?: string };
  youtube_metadata: YouTubeMetadata;
  youtube_publish: YouTubePublish | null;
  google_calendar: {
    event_id?: string | null;
    html_link?: string | null;
    synced_at?: string | null;
    deadline_event_id?: string | null;
    deadline_html_link?: string | null;
  };
}
export interface BriefBody {
  objective: string;
  outline: { heading: string; notes: string }[];
  shot_list: string[];
  references: string[];
  deliverables: string[];
  editor_notes: string;
}
export interface Brief {
  id: string;
  calendar_item_id: string;
  title: string;
  editor_id: string | null;
  due_at: string | null;
  status: BriefStatus;
  overdue: boolean;
  followup_count: number;
  body_json: BriefBody;
  submitted_at: string | null;
  created_at: string;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
    this.name = "ApiError";
  }
}

/** FastAPI's `detail` is a string, or a list of validation errors. Make either readable. */
export function detailToString(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        if (d && typeof d === "object") {
          const e = d as { loc?: unknown[]; msg?: string };
          const where = (e.loc ?? []).filter((p) => p !== "body").join(".");
          return where ? `${where}: ${e.msg ?? "invalid"}` : (e.msg ?? "invalid");
        }
        return String(d);
      })
      .join("; ");
  }
  return detail ? JSON.stringify(detail) : "Request failed";
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : "Something went wrong";
}

interface Options { redirectOn401?: boolean }

async function request<T>(method: string, path: string, body?: unknown, opts: Options = {}): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401 && opts.redirectOn401 !== false && typeof window !== "undefined") {
    if (!window.location.pathname.startsWith("/login")) {
      const next = window.location.pathname + window.location.search;
      window.location.assign(`/login?next=${encodeURIComponent(next)}`);
    }
    throw new ApiError(401, "Not signed in");
  }
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  let data: unknown = undefined;
  try { data = text ? JSON.parse(text) : undefined; } catch { /* non-JSON error body */ }
  if (!res.ok) {
    const detail = data && typeof data === "object" ? (data as { detail?: unknown }).detail : undefined;
    throw new ApiError(res.status, detail !== undefined ? detailToString(detail) : `${res.status} ${res.statusText}`);
  }
  return data as T;
}

const get = <T,>(p: string, o?: Options) => request<T>("GET", p, undefined, o);
const post = <T,>(p: string, b?: unknown, o?: Options) => request<T>("POST", p, b ?? {}, o);

export const api = {
  me: () => get<User>("/auth/me", { redirectOn401: false }),
  devLogin: (email: string, name?: string) =>
    post<void>("/auth/dev-login", { email, ...(name ? { name } : {}) }, { redirectOn401: false }),
  logout: () => post<void>("/auth/logout"),

  workspaces: () => get<WorkspaceSummary[]>("/workspaces"),
  createWorkspace: (name: string) => post<Workspace>("/workspaces", { name }),
  workspace: (id: string) => get<Workspace>(`/workspaces/${id}`),
  updateWorkspace: (id: string, patch: WorkspaceUpdate) => request<Workspace>("PATCH", `/workspaces/${id}`, patch),

  members: (id: string) => get<Member[]>(`/workspaces/${id}/members`),
  invite: (id: string, email: string) => post<Invitation>(`/workspaces/${id}/invitations`, { email }),
  acceptInvitation: (token: string) => post<WorkspaceSummary>("/invitations/accept", { token }),

  onboarding: (id: string) => get<ChannelProfile>(`/workspaces/${id}/onboarding`),
  saveOnboarding: (id: string, profile: ChannelProfile) =>
    request<ChannelProfile>("PUT", `/workspaces/${id}/onboarding`, profile),

  runs: (id: string) => get<Run[]>(`/workspaces/${id}/runs`),
  run: (id: string, runId: string) => get<RunDetail>(`/workspaces/${id}/runs/${runId}`),
  startRun: (id: string, workflow: string, params?: JsonObject) =>
    post<Run>(`/workspaces/${id}/runs`, params ? { workflow, params } : { workflow }),

  approvals: (id: string, status?: string) =>
    get<Approval[]>(`/workspaces/${id}/approvals${status ? `?status=${status}` : ""}`),
  approval: (id: string, approvalId: string) => get<Approval>(`/workspaces/${id}/approvals/${approvalId}`),
  decide: (id: string, approvalId: string, d: ApprovalDecision) =>
    post<Approval>(`/workspaces/${id}/approvals/${approvalId}/decision`, d),

  notifications: (id: string, unread = false) =>
    get<Notification[]>(`/workspaces/${id}/notifications${unread ? "?unread=true" : ""}`),
  markRead: (id: string, nid: string) => post<Notification>(`/workspaces/${id}/notifications/${nid}/read`),

  briefs: (id: string) => get<Brief[]>(`/workspaces/${id}/briefs`),
  brief: (id: string, briefId: string) => get<Brief>(`/workspaces/${id}/briefs/${briefId}`),
  setBriefStatus: (id: string, briefId: string, status: BriefStatus) =>
    post<Brief>(`/workspaces/${id}/briefs/${briefId}/status`, { status }),
  updateBrief: (id: string, briefId: string, patch: { editor_id?: string; due_at?: string }) =>
    request<Brief>("PATCH", `/workspaces/${id}/briefs/${briefId}`, patch),

  calendar: (id: string) => get<CalendarItem[]>(`/workspaces/${id}/calendar`),
  calendarItem: (id: string, itemId: string) => get<CalendarItem>(`/workspaces/${id}/calendar/${itemId}`),
  productionPanel: (id: string, itemId: string) =>
    get<ProductionPanel>(`/workspaces/${id}/calendar/${itemId}/production`),
  signDeliverableUpload: (id: string, itemId: string, kind: "video" | "thumbnail" | "captions") =>
    post<SignedUpload>(`/workspaces/${id}/calendar/${itemId}/deliverables/sign`, { kind }),
  registerDeliverable: (
    id: string,
    itemId: string,
    body: {
      kind: "video" | "thumbnail" | "captions";
      source?: "editor" | "ai" | "owner";
      public_id: string;
      secure_url: string;
      filename?: string;
      bytes?: number;
      duration?: number;
      format?: string;
      notes?: string;
    },
  ) => post<Deliverable>(`/workspaces/${id}/calendar/${itemId}/deliverables`, body),
  reviewDeliverable: (
    id: string,
    itemId: string,
    body: { status: "in_review" | "changes_requested" | "approved"; note?: string; timestamp_sec?: number | null },
  ) => post<ProductionPanel>(`/workspaces/${id}/calendar/${itemId}/review`, body),
  updateYouTubeMetadata: (id: string, itemId: string, body: Omit<YouTubeMetadata, "locked">) =>
    request<ProductionPanel>("PUT", `/workspaces/${id}/calendar/${itemId}/youtube-metadata`, body),
  generateVideoPromptPack: (
    id: string,
    itemId: string,
    body: { aspect_ratio: "16:9" | "9:16" | "1:1"; duration_seconds: number },
  ) => post<ProductionPanel>(`/workspaces/${id}/calendar/${itemId}/ai-video/prompt-pack`, body),
  googleCalendarStatus: (id: string) => get<GoogleCalendarStatus>(`/workspaces/${id}/calendar/google/status`),
  disconnectGoogleCalendar: (id: string) => request<void>("DELETE", `/workspaces/${id}/calendar/google`),
  youtubeStatus: (id: string) => get<YouTubeStatus>(`/workspaces/${id}/youtube/status`),
  disconnectYouTube: (id: string) => request<void>("DELETE", `/workspaces/${id}/youtube`),
};

export async function uploadFileToCloudinary(
  signed: SignedUpload,
  file: File,
): Promise<{ public_id: string; secure_url: string; bytes?: number; duration?: number; format?: string }> {
  const form = new FormData();
  form.append("file", file);
  form.append("api_key", signed.api_key);
  form.append("timestamp", String(signed.timestamp));
  form.append("signature", signed.signature);
  form.append("folder", signed.folder);
  form.append("tags", signed.tags);

  const res = await fetch(signed.upload_url, { method: "POST", body: form });
  const data = (await res.json().catch(() => ({}))) as {
    public_id?: string;
    secure_url?: string;
    bytes?: number;
    duration?: number;
    format?: string;
    error?: { message?: string };
  };
  if (!res.ok || !data.public_id || !data.secure_url) {
    throw new Error(data.error?.message || `Cloudinary upload failed (${res.status})`);
  }
  return {
    public_id: data.public_id,
    secure_url: data.secure_url,
    bytes: data.bytes,
    duration: data.duration,
    format: data.format,
  };
}
