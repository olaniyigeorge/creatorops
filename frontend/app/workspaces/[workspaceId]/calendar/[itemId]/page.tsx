"use client";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import {
  api,
  errorMessage,
  uploadFileToCloudinary,
  type Deliverable,
  type ProductionPanel,
  type VideoPromptPack,
  type YouTubeMetadata,
} from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { ErrorBox, fmtDate, Loading, Notice, PageHeader, StatusBadge } from "@/components/ui";
import { Icon } from "@/components/icons";
import { useWorkspace } from "@/components/workspace-context";

type Tab = "deliverables" | "ai_video" | "publish";

function formatBytes(b: number | null): string {
  if (!b) return "";
  if (b < 1024 * 1024) return `${Math.round(b / 1024)} KB`;
  return `${(b / (1024 * 1024)).toFixed(1)} MB`;
}

function formatSec(sec: number | null): string {
  if (sec === null || sec === undefined) return "";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function promptPackMarkdown(title: string, pack: VideoPromptPack): string {
  const lines = [
    `# Video Prompt Pack: ${title}`,
    `- Aspect ratio: ${pack.aspect_ratio}`,
    `- Target duration: ${pack.target_duration_seconds}s`,
    "",
    `## Hook`,
    pack.hook,
    "",
    `## Style Direction`,
    pack.style_direction,
    "",
    `## Master Prompt (Paste into Veo / Runway / HeyGen / Kling / CapCut)`,
    pack.export_prompt,
    "",
    `## Voiceover Script`,
    pack.voiceover_script,
    "",
    `## Scene-by-Scene Prompts`,
    ...pack.scenes.flatMap((s) => [
      `### Scene ${s.scene_number} (${s.duration_seconds}s)`,
      `- Visual: ${s.visual_prompt}`,
      ...(s.voiceover ? [`- Voiceover: ${s.voiceover}`] : []),
      ...(s.on_screen_text ? [`- On-screen text: ${s.on_screen_text}`] : []),
      "",
    ]),
  ];
  return lines.join("\n");
}

function downloadText(filename: string, content: string, mime = "text/plain") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function DisabledTooltip({ reason, children }: { reason?: string; children: React.ReactNode }) {
  if (!reason) return <>{children}</>;
  return (
    <span className="tooltip-wrap" data-tooltip={reason} title={reason} tabIndex={0}>
      {children}
    </span>
  );
}

export default function ItemProductionPage() {
  const router = useRouter();
  const { itemId } = useParams<{ itemId: string }>();
  const { workspace, isOwner } = useWorkspace();
  const wid = workspace.id;

  const panel = useAsync(() => api.productionPanel(wid, itemId), [wid, itemId]);
  const gcal = useAsync(() => api.googleCalendarStatus(wid), [wid]);
  const ytStatus = useAsync(() => api.youtubeStatus(wid), [wid]);

  const [tab, setTab] = useState<Tab>("deliverables");
  const [selectedVideoId, setSelectedVideoId] = useState<string>("");
  const [uploadNote, setUploadNote] = useState("");
  const [uploadingKind, setUploadingKind] = useState<string>();
  const [reviewNote, setReviewNote] = useState("");
  const [reviewTs, setReviewTs] = useState<string>("");
  const [busy, setBusy] = useState<string>();
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();

  // AI Video state
  const [aspectRatio, setAspectRatio] = useState<"16:9" | "9:16" | "1:1">("16:9");
  const [targetDuration, setTargetDuration] = useState(60);
  const [veoDuration, setVeoDuration] = useState(8);

  // YouTube metadata form state
  const [meta, setMeta] = useState<YouTubeMetadata | null>(null);
  const [tagsText, setTagsText] = useState("");
  const [unlockMeta, setUnlockMeta] = useState(false);

  const videoRef = useRef<HTMLVideoElement | null>(null);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    if (params.get("yt") === "connected") {
      setTab("publish");
      setNotice("YouTube channel connected.");
    } else if (params.get("yt") === "cancelled") {
      setTab("publish");
      setError("YouTube connection was cancelled.");
    } else if (params.get("gcal") === "connected") {
      setTab("publish");
      setNotice("Google Calendar connected.");
    }
  }, []);

  useEffect(() => {
    const d = panel.data;
    if (!d) return;
    const videos = d.deliverables.filter((a) => a.kind === "video");
    const firstVideo = videos[0];
    if (firstVideo && !videos.some((v) => v.id === selectedVideoId)) {
      setSelectedVideoId(firstVideo.id);
    }
    setMeta(d.youtube_metadata);
    setTagsText((d.youtube_metadata.tags ?? []).join(", "));
  }, [panel.data, selectedVideoId]);

  async function handleUpload(
    kind: "video" | "thumbnail" | "captions",
    file: File | undefined,
    source?: "editor" | "ai" | "owner",
  ) {
    if (!file) return;
    setUploadingKind(`${kind}:${source ?? "default"}`);
    setError(undefined);
    setNotice(undefined);
    try {
      const signed = await api.signDeliverableUpload(wid, itemId, kind);
      const uploaded = await uploadFileToCloudinary(signed, file);
      const saved = await api.registerDeliverable(wid, itemId, {
        kind,
        source,
        public_id: uploaded.public_id,
        secure_url: uploaded.secure_url,
        filename: file.name,
        bytes: uploaded.bytes ?? file.size,
        duration: uploaded.duration,
        format: uploaded.format ?? file.name.split(".").pop() ?? "",
        notes: uploadNote.trim(),
      });
      setUploadNote("");
      if (kind === "video") setSelectedVideoId(saved.id);
      setNotice(`Uploaded ${kind} v${saved.version} to Cloudinary.`);
      panel.reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setUploadingKind(undefined);
    }
  }

  async function submitReview(status: "in_review" | "changes_requested" | "approved") {
    setBusy(`review:${status}`);
    setError(undefined);
    setNotice(undefined);
    try {
      const ts = reviewTs.trim() === "" ? null : Math.max(0, Math.floor(Number(reviewTs)));
      await api.reviewDeliverable(wid, itemId, {
        status,
        note: reviewNote.trim(),
        timestamp_sec: Number.isNaN(ts) ? null : ts,
      });
      setReviewNote("");
      setReviewTs("");
      setNotice(
        status === "approved"
          ? "Deliverable approved! YouTube metadata is pre-filled and ready in the Publish tab."
          : status === "changes_requested"
            ? "Changes requested and editor notified."
            : "Marked as in review.",
      );
      panel.reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(undefined);
    }
  }

  async function generatePromptPack() {
    setBusy("prompt_pack");
    setError(undefined);
    setNotice(undefined);
    try {
      await api.generateVideoPromptPack(wid, itemId, {
        aspect_ratio: aspectRatio,
        duration_seconds: targetDuration,
      });
      setNotice("Generated Video Prompt Pack from Strategy + Brief + Creative.");
      panel.reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(undefined);
    }
  }

  async function saveMetadata() {
    if (!meta) return;
    setBusy("save_meta");
    setError(undefined);
    setNotice(undefined);
    try {
      const tags = tagsText
        .split(",")
        .map((t) => t.trim())
        .filter(Boolean);
      await api.updateYouTubeMetadata(wid, itemId, {
        title: meta.title,
        description: meta.description,
        tags,
        category_id: meta.category_id || "22",
        privacy_status: meta.privacy_status,
        publish_at: meta.publish_at || null,
        video_asset_id: meta.video_asset_id,
        thumbnail_asset_id: meta.thumbnail_asset_id,
      });
      setUnlockMeta(false);
      setNotice("Saved YouTube publish metadata.");
      panel.reload();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(undefined);
    }
  }

  async function launchWorkflow(workflow: string, params: Record<string, unknown>, successMsg: string) {
    setBusy(workflow);
    setError(undefined);
    setNotice(undefined);
    try {
      const run = await api.startRun(wid, workflow, params);
      if (run.status === "succeeded") {
        setNotice(successMsg);
        panel.reload();
        return;
      }
      if (run.status === "failed") {
        setError(run.error || `${workflow} failed.`);
        return;
      }
      router.push(`/workspaces/${wid}/runs/${run.id}`);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(undefined);
    }
  }

  if (panel.loading) return <Loading />;
  if (panel.error || !panel.data) {
    return (
      <>
        <ErrorBox message={panel.error || "Calendar item not found."} />
        <Link className="btn" href={`/workspaces/${wid}/calendar`}>Back to calendar</Link>
      </>
    );
  }

  const d: ProductionPanel = panel.data;
  const idea = d.item.idea_json;
  const title = idea.title || "Untitled video";
  const videos = d.deliverables.filter((a) => a.kind === "video");
  const thumbnails = d.deliverables.filter((a) => a.kind === "thumbnail");
  const captions = d.deliverables.filter((a) => a.kind === "captions");
  const activeVideo: Deliverable | undefined = videos.find((v) => v.id === selectedVideoId) ?? videos[0];
  const latestThumb = thumbnails[0];
  const latestCaptions = captions[0];
  const reviewStatus = d.review.status || "none";
  const isApproved = reviewStatus === "approved";
  const canUpload = isOwner || Boolean(d.brief);
  const metaLocked = isApproved && Boolean(meta?.locked) && !unlockMeta;

  const publishBlockers: string[] = [];
  if (!ytStatus.data?.connected) publishBlockers.push("Connect your YouTube channel first");
  if (videos.length === 0) publishBlockers.push("Upload at least one video deliverable first");
  if (!isApproved) {
    publishBlockers.push(
      reviewStatus === "delivered"
        ? "Latest video cut isn't approved yet — go to Deliverables & Review and click Approve Delivery"
        : `Approve the video in Deliverables & Review first (current status: ${reviewStatus.replace(/_/g, " ")})`,
    );
  }
  if (busy) publishBlockers.push("Another action is currently running");
  const publishDisabledReason = publishBlockers.length > 0 ? publishBlockers.join(" · ") : undefined;
  const approveDisabledReason =
    videos.length === 0
      ? "Upload at least one video deliverable before approving"
      : busy
        ? "Action in progress"
        : undefined;
  const syncCalDisabledReason = !d.item.scheduled_for
    ? "This item has no target publish date set"
    : busy
      ? "Action in progress"
      : undefined;

  const studioPath = `/workspaces/${wid}/calendar/${itemId}`;
  const connectYtHref = `/api/auth/google/youtube/connect?workspace_id=${encodeURIComponent(wid)}&next=${encodeURIComponent(studioPath)}`;
  const connectGcalHref = `/api/auth/google/calendar/connect?workspace_id=${encodeURIComponent(wid)}&next=${encodeURIComponent(studioPath)}`;

  return (
    <>
      <PageHeader
        back={{ href: `/workspaces/${wid}/calendar`, label: "Content calendar" }}
        title={title}
        subtitle={
          <span className="meta" style={{ marginTop: 0 }}>
            <StatusBadge status={d.item.status} />
            {reviewStatus !== "none" && (
              <>
                <span className="sep">·</span>
                <span>review: {reviewStatus.replace(/_/g, " ")}</span>
              </>
            )}
            {d.item.scheduled_for && (
              <>
                <span className="sep">·</span>
                <span>Target publish: {fmtDate(d.item.scheduled_for)}</span>
              </>
            )}
            {d.brief && (
              <>
                <span className="sep">·</span>
                <Link href={`/workspaces/${wid}/briefs/${d.brief.id}`}>Brief ({d.brief.status})</Link>
              </>
            )}
          </span>
        }
        actions={<button className="sm" onClick={panel.reload}><Icon name="refresh" size={16} />Refresh</button>}
      />

      {idea.hook && (
        <div className="card" style={{ marginBottom: 14 }}>
          <div className="small"><strong>Hook:</strong> {idea.hook}</div>
          {idea.keywords?.length ? (
            <div className="muted small" style={{ marginTop: 4 }}>Keywords: {idea.keywords.join(", ")}</div>
          ) : null}
        </div>
      )}

      {notice && <div style={{ marginBottom: 12 }}><Notice icon="checkCircle">{notice}</Notice></div>}
      <ErrorBox message={error} />

      <div className="seg" role="tablist" aria-label="Production studio tabs" style={{ marginBottom: 16 }}>
        <button role="tab" aria-pressed={tab === "deliverables"} onClick={() => setTab("deliverables")}>
          Deliverables & Review ({videos.length})
        </button>
        <button role="tab" aria-pressed={tab === "ai_video"} onClick={() => setTab("ai_video")}>
          AI Video
        </button>
        <button role="tab" aria-pressed={tab === "publish"} onClick={() => setTab("publish")}>
          Publish & Calendar
        </button>
      </div>

      {/* ============================ TAB 1: DELIVERABLES & REVIEW ============================ */}
      {tab === "deliverables" && (
        <div className="stack">
          <section className="card pad-lg">
            <div className="row between" style={{ alignItems: "center", marginBottom: 10 }}>
              <h3 style={{ margin: 0 }}>Video Deliverable Preview</h3>
              {videos.length > 0 && (
                <div className="row" style={{ gap: 6 }}>
                  {videos.map((v) => (
                    <button
                      key={v.id}
                      className={`sm ${activeVideo?.id === v.id ? "primary" : ""}`}
                      onClick={() => setSelectedVideoId(v.id)}
                    >
                      v{v.version} ({v.source})
                    </button>
                  ))}
                </div>
              )}
            </div>

            {activeVideo ? (
              <>
                <video
                  ref={videoRef}
                  key={activeVideo.url}
                  src={activeVideo.url}
                  controls
                  style={{ width: "100%", maxHeight: 440, borderRadius: 10, background: "#000" }}
                />
                <div className="meta" style={{ marginTop: 8 }}>
                  <span>v{activeVideo.version}</span>
                  <span className="sep">·</span>
                  <span>source: {activeVideo.source}</span>
                  {activeVideo.filename && <><span className="sep">·</span><span>{activeVideo.filename}</span></>}
                  {activeVideo.bytes ? <><span className="sep">·</span><span>{formatBytes(activeVideo.bytes)}</span></> : null}
                  {activeVideo.duration ? <><span className="sep">·</span><span>{formatSec(activeVideo.duration)}</span></> : null}
                  {activeVideo.uploaded_by_name && <><span className="sep">·</span><span>by {activeVideo.uploaded_by_name}</span></>}
                </div>
              </>
            ) : (
              <p className="muted">No video uploaded yet. Upload a cut below (editor or AI video) to preview and review inline.</p>
            )}

            {(latestThumb || latestCaptions) && (
              <div className="row" style={{ marginTop: 14, gap: 16, alignItems: "flex-start" }}>
                {latestThumb && (
                  <div>
                    <div className="muted small" style={{ marginBottom: 4 }}>Thumbnail v{latestThumb.version}</div>
                    <img
                      src={latestThumb.url}
                      alt="Uploaded thumbnail"
                      style={{ width: 200, borderRadius: 8, border: "1px solid var(--border)" }}
                    />
                  </div>
                )}
                {latestCaptions && (
                  <div>
                    <div className="muted small" style={{ marginBottom: 4 }}>Captions v{latestCaptions.version}</div>
                    <a className="btn sm" href={latestCaptions.url} target="_blank" rel="noreferrer">
                      Download {latestCaptions.filename || "captions.srt"}
                    </a>
                  </div>
                )}
              </div>
            )}
          </section>

          {canUpload && (
            <section className="card pad-lg">
              <h3 style={{ marginTop: 0 }}>Upload Media Deliverables (Cloudinary)</h3>
              <p className="muted small">Uploads go directly to Cloudinary and automatically increment versions (v1, v2, …).</p>
              <label htmlFor="upload-note">Upload note <span className="hint">(optional, e.g. &quot;Fixed audio levels on intro&quot;)</span></label>
              <input
                id="upload-note"
                type="text"
                value={uploadNote}
                onChange={(e) => setUploadNote(e.target.value)}
                placeholder="What changed in this version?"
              />
              <div className="row" style={{ marginTop: 12, gap: 10 }}>
                <label className="btn primary sm" style={{ cursor: "pointer" }}>
                  <Icon name="film" size={16} />
                  {uploadingKind?.startsWith("video:") ? "Uploading video…" : "Upload Video (MP4/MOV)"}
                  <input
                    type="file"
                    accept="video/*"
                    hidden
                    disabled={Boolean(uploadingKind)}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = "";
                      void handleUpload("video", f);
                    }}
                  />
                </label>
                <label className="btn sm" style={{ cursor: "pointer" }}>
                  <Icon name="plus" size={16} />
                  {uploadingKind?.startsWith("thumbnail:") ? "Uploading thumbnail…" : "Upload Thumbnail"}
                  <input
                    type="file"
                    accept="image/*"
                    hidden
                    disabled={Boolean(uploadingKind)}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = "";
                      void handleUpload("thumbnail", f);
                    }}
                  />
                </label>
                <label className="btn sm" style={{ cursor: "pointer" }}>
                  <Icon name="plus" size={16} />
                  {uploadingKind?.startsWith("captions:") ? "Uploading captions…" : "Upload Captions (.srt/.vtt)"}
                  <input
                    type="file"
                    accept=".srt,.vtt,text/plain"
                    hidden
                    disabled={Boolean(uploadingKind)}
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      e.target.value = "";
                      void handleUpload("captions", f);
                    }}
                  />
                </label>
              </div>
            </section>
          )}

          <section className="card pad-lg">
            <div className="row between" style={{ alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>Owner Review & Approval Gate</h3>
              <StatusBadge status={reviewStatus} />
            </div>

            {isOwner && (
              <div style={{ marginTop: 12 }}>
                <label htmlFor="review-note">Review note / revision feedback</label>
                <textarea
                  id="review-note"
                  rows={2}
                  value={reviewNote}
                  onChange={(e) => setReviewNote(e.target.value)}
                  placeholder="Add notes for the editor (or capture a video timestamp below)..."
                />
                <div className="row" style={{ marginTop: 8, gap: 8, alignItems: "center" }}>
                  <input
                    type="number"
                    min={0}
                    style={{ width: 130 }}
                    value={reviewTs}
                    onChange={(e) => setReviewTs(e.target.value)}
                    placeholder="Timestamp (sec)"
                  />
                  {activeVideo && (
                    <button
                      type="button"
                      className="sm"
                      onClick={() => {
                        if (videoRef.current) setReviewTs(String(Math.floor(videoRef.current.currentTime)));
                      }}
                    >
                      Capture current time
                    </button>
                  )}
                </div>
                <div className="row" style={{ marginTop: 12, gap: 8 }}>
                  <button
                    className="sm"
                    disabled={Boolean(busy)}
                    onClick={() => submitReview("in_review")}
                  >
                    Mark In Review
                  </button>
                  <button
                    className="danger sm"
                    disabled={Boolean(busy)}
                    onClick={() => submitReview("changes_requested")}
                  >
                    Request Changes
                  </button>
                  <DisabledTooltip reason={approveDisabledReason}>
                    <button
                      className="primary sm"
                      disabled={Boolean(approveDisabledReason)}
                      onClick={() => submitReview("approved")}
                    >
                      <Icon name="check" size={16} />
                      {busy === "review:approved" ? "Approving…" : "Approve Delivery"}
                    </button>
                  </DisabledTooltip>
                </div>
              </div>
            )}

            {d.review.notes.length > 0 && (
              <div style={{ marginTop: 16 }}>
                <h4>Review & Revision History</h4>
                <ul className="plain-list">
                  {d.review.notes.map((n, idx) => (
                    <li key={idx} className="small" style={{ padding: "6px 0" }}>
                      <strong>{n.author}</strong>{" "}
                      <span className="muted">{fmtDate(n.created_at)}</span>
                      {n.timestamp_sec !== null && n.timestamp_sec !== undefined && (
                        <>
                          {" · "}
                          <button
                            type="button"
                            className="sm"
                            style={{ padding: "1px 6px", fontSize: "0.75rem" }}
                            onClick={() => {
                              if (videoRef.current) {
                                videoRef.current.currentTime = n.timestamp_sec ?? 0;
                                void videoRef.current.play().catch(() => {});
                              }
                            }}
                          >
                            @{formatSec(n.timestamp_sec)}
                          </button>
                        </>
                      )}
                      <div>{n.text}</div>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        </div>
      )}

      {/* ============================ TAB 2: AI VIDEO TRACK ============================ */}
      {tab === "ai_video" && (
        <div className="stack">
          <section className="card pad-lg">
            <h3 style={{ marginTop: 0 }}>AI Video Prompt Pack</h3>
            <p className="muted small">
              Synthesizes this item&apos;s Strategy + Brief + Creative into scene-by-scene prompts ready for Veo, Runway, HeyGen, Kling, or CapCut.
            </p>
            {isOwner && (
              <div className="row" style={{ gap: 8, alignItems: "center", marginBottom: 12 }}>
                <select
                  aria-label="Aspect ratio"
                  value={aspectRatio}
                  onChange={(e) => setAspectRatio(e.target.value as "16:9" | "9:16" | "1:1")}
                  style={{ width: 110 }}
                >
                  <option value="16:9">16:9</option>
                  <option value="9:16">9:16</option>
                  <option value="1:1">1:1</option>
                </select>
                <input
                  type="number"
                  min={8}
                  max={1800}
                  style={{ width: 120 }}
                  value={targetDuration}
                  onChange={(e) => setTargetDuration(Number(e.target.value) || 60)}
                  aria-label="Target duration seconds"
                />
                <span className="muted small">sec</span>
                <button className="primary sm" disabled={Boolean(busy)} onClick={generatePromptPack}>
                  <Icon name="sparkle" size={16} />
                  {busy === "prompt_pack"
                    ? "Synthesizing…"
                    : d.ai_video_prompt_pack
                      ? "Regenerate Prompt Pack"
                      : "Generate Video Prompt Pack"}
                </button>
              </div>
            )}

            {d.ai_video_prompt_pack && (
              <>
                <div className="row" style={{ gap: 8, marginBottom: 12 }}>
                  <button
                    className="sm"
                    onClick={() => {
                      void navigator.clipboard.writeText(promptPackMarkdown(title, d.ai_video_prompt_pack!));
                      setNotice("Copied Video Prompt Pack to clipboard.");
                    }}
                  >
                    <Icon name="copy" size={16} />Copy Prompt Pack
                  </button>
                  <button
                    className="sm"
                    onClick={() => downloadText(`${title.slice(0, 40)}.md`, promptPackMarkdown(title, d.ai_video_prompt_pack!), "text/markdown")}
                  >
                    Export .md
                  </button>
                  <button
                    className="sm"
                    onClick={() => downloadText(`${title.slice(0, 40)}.json`, JSON.stringify(d.ai_video_prompt_pack, null, 2), "application/json")}
                  >
                    Export .json
                  </button>
                </div>

                <h4>Hook ({d.ai_video_prompt_pack.aspect_ratio} · {d.ai_video_prompt_pack.target_duration_seconds}s)</h4>
                <p>{d.ai_video_prompt_pack.hook}</p>

                {d.ai_video_prompt_pack.style_direction && (
                  <>
                    <h4>Style direction</h4>
                    <p className="small">{d.ai_video_prompt_pack.style_direction}</p>
                  </>
                )}

                <h4>Master Export Prompt</h4>
                <pre style={{ whiteSpace: "pre-wrap" }}>{d.ai_video_prompt_pack.export_prompt}</pre>

                <h4>Scenes ({d.ai_video_prompt_pack.scenes.length})</h4>
                <ol className="steps">
                  {d.ai_video_prompt_pack.scenes.map((s) => (
                    <li key={s.scene_number}>
                      <strong>Scene {s.scene_number}</strong>{" "}
                      <span className="muted small">({s.duration_seconds}s)</span>
                      <div className="small" style={{ marginTop: 4 }}>{s.visual_prompt}</div>
                      {s.voiceover && <div className="muted small" style={{ marginTop: 2 }}>VO: {s.voiceover}</div>}
                      {s.on_screen_text && <div className="muted small">Text: {s.on_screen_text}</div>}
                    </li>
                  ))}
                </ol>

                {d.ai_video_prompt_pack.voiceover_script && (
                  <details>
                    <summary>Full voiceover script</summary>
                    <pre style={{ whiteSpace: "pre-wrap" }}>{d.ai_video_prompt_pack.voiceover_script}</pre>
                  </details>
                )}
              </>
            )}
          </section>

          {canUpload && (
            <section className="card pad-lg">
              <h3 style={{ marginTop: 0 }}>Mode 1 — Re-import AI-Generated Video</h3>
              <p className="muted small">
                Generated a video externally (Veo, Runway, HeyGen, Kling, CapCut)? Upload the MP4 here to attach it to the same versioned deliverables slot.
              </p>
              <label className="btn primary sm" style={{ cursor: "pointer" }}>
                <Icon name="film" size={16} />
                {uploadingKind === "video:ai" ? "Uploading AI video…" : "Upload AI-Generated Video"}
                <input
                  type="file"
                  accept="video/*"
                  hidden
                  disabled={Boolean(uploadingKind)}
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    e.target.value = "";
                    void handleUpload("video", f, "ai").then(() => setTab("deliverables"));
                  }}
                />
              </label>
            </section>
          )}

          {isOwner && (
            <section className="card pad-lg">
              <h3 style={{ marginTop: 0 }}>Mode 2 — Direct API Generation (Veo)</h3>
              <p className="muted small">
                Runs the autonomy-gated <code>generate_ai_video</code> workflow using your configured video provider and budget (Settings → AI video generation).
              </p>
              <div className="row" style={{ gap: 8, alignItems: "center" }}>
                <input
                  type="number"
                  min={4}
                  max={60}
                  style={{ width: 100 }}
                  value={veoDuration}
                  onChange={(e) => setVeoDuration(Number(e.target.value) || 8)}
                />
                <span className="muted small">seconds</span>
                <button
                  className="sm"
                  disabled={Boolean(busy)}
                  onClick={() =>
                    launchWorkflow(
                      "generate_ai_video",
                      {
                        calendar_item_id: itemId,
                        duration_seconds: veoDuration,
                        ...(d.ai_video_prompt_pack?.export_prompt ? { prompt: d.ai_video_prompt_pack.export_prompt } : {}),
                      },
                      "AI video generated and attached to deliverables.",
                    )
                  }
                >
                  <Icon name="bolt" size={16} />
                  {busy === "generate_ai_video" ? "Starting job…" : "Generate via API"}
                </button>
              </div>
              {!workspace.video_gen_enabled && (
                <p className="muted small" style={{ marginTop: 8 }}>
                  AI video API generation is currently disabled for this workspace. Enable it and set a budget in{" "}
                  <Link href={`/workspaces/${wid}/settings`}>Settings</Link>.
                </p>
              )}
            </section>
          )}
        </div>
      )}

      {/* ============================ TAB 3: PUBLISH & CALENDAR ============================ */}
      {tab === "publish" && (
        <div className="stack">
          <section className="card pad-lg">
            <div className="row between" style={{ alignItems: "center", gap: 12 }}>
              <div>
                <h3 style={{ margin: 0 }}>Google Calendar Sync</h3>
                <div className="muted small" style={{ marginTop: 4 }}>
                  {gcal.data?.connected
                    ? `Connected as ${gcal.data.email || "Google account"}`
                    : "Not connected yet."}
                </div>
              </div>
              {isOwner && (
                gcal.data?.connected ? (
                  <DisabledTooltip reason={syncCalDisabledReason}>
                    <button
                      className="sm"
                      disabled={Boolean(syncCalDisabledReason)}
                      onClick={() =>
                        launchWorkflow(
                          "sync_google_calendar",
                          { calendar_item_ids: [itemId] },
                          "Synced publish event to Google Calendar.",
                        )
                      }
                    >
                      <Icon name="calendar" size={16} />
                      {d.google_calendar.event_id ? "Re-sync Publish Event" : "Sync Publish Event"}
                    </button>
                  </DisabledTooltip>
                ) : (
                  <a className="btn sm" href={connectGcalHref}>
                    <Icon name="calendar" size={16} />Connect Google Calendar
                  </a>
                )
              )}
            </div>
            <div className="meta" style={{ marginTop: 10 }}>
              <span>
                Production deadline:{" "}
                {d.google_calendar.deadline_html_link ? (
                  <a href={d.google_calendar.deadline_html_link} target="_blank" rel="noreferrer">View event</a>
                ) : (
                  "not synced yet"
                )}
              </span>
              <span className="sep">·</span>
              <span>
                Publish slot:{" "}
                {d.google_calendar.html_link ? (
                  <a href={d.google_calendar.html_link} target="_blank" rel="noreferrer">View event</a>
                ) : (
                  "not synced yet"
                )}
              </span>
            </div>
          </section>

          <section className="card pad-lg">
            <div className="row between" style={{ alignItems: "center", gap: 12 }}>
              <div>
                <h3 style={{ margin: 0 }}>YouTube Publishing</h3>
                <div className="muted small" style={{ marginTop: 4 }}>
                  {ytStatus.data?.connected
                    ? `Connected channel: ${ytStatus.data.channel_title || "YouTube"}`
                    : "Connect your YouTube channel to push approved videos via resumable upload."}
                </div>
              </div>
              {isOwner && (
                ytStatus.data?.connected ? (
                  <button
                    className="sm"
                    onClick={async () => {
                      await api.disconnectYouTube(wid);
                      ytStatus.reload();
                      setNotice("Disconnected YouTube.");
                    }}
                  >
                    Disconnect
                  </button>
                ) : (
                  <a className="btn primary sm" href={connectYtHref}>
                    <Icon name="play" size={16} />Connect YouTube
                  </a>
                )
              )}
            </div>

            {d.youtube_publish && (
              <div style={{ marginTop: 12 }}>
                <Notice icon="checkCircle">
                  Status: <strong>{d.youtube_publish.status}</strong> ({d.youtube_publish.privacy_status}) ·{" "}
                  <a href={d.youtube_publish.url} target="_blank" rel="noreferrer">{d.youtube_publish.url}</a>
                  {d.youtube_publish.publish_at && <> · Scheduled for {fmtDate(d.youtube_publish.publish_at)}</>}
                </Notice>
              </div>
            )}

            {meta && (
              <div style={{ marginTop: 16 }}>
                <div className="row between" style={{ alignItems: "center" }}>
                  <h4 style={{ margin: 0 }}>YouTube Metadata</h4>
                  {isOwner && isApproved && meta.locked && (
                    <button className="sm" onClick={() => setUnlockMeta((v) => !v)}>
                      {unlockMeta ? "Relock" : "Unlock to edit"}
                    </button>
                  )}
                </div>

                {!isApproved && (
                  <p className="muted small" style={{ marginTop: 6 }}>
                    {reviewStatus === "delivered"
                      ? "Your latest video upload hasn't been approved yet. "
                      : "Approve a video deliverable first to enable Push to YouTube. "}
                    <button
                      type="button"
                      className="sm ghost"
                      style={{ display: "inline-flex", minHeight: 0, padding: "2px 6px", textDecoration: "underline" }}
                      onClick={() => setTab("deliverables")}
                    >
                      Go to Deliverables &amp; Review
                    </button>
                  </p>
                )}

                <label htmlFor="yt-title">Title (max 100 chars)</label>
                <input
                  id="yt-title"
                  type="text"
                  maxLength={100}
                  disabled={!isOwner || metaLocked}
                  value={meta.title}
                  onChange={(e) => setMeta({ ...meta, title: e.target.value })}
                />

                <label htmlFor="yt-desc">Description</label>
                <textarea
                  id="yt-desc"
                  rows={5}
                  disabled={!isOwner || metaLocked}
                  value={meta.description}
                  onChange={(e) => setMeta({ ...meta, description: e.target.value })}
                />

                <label htmlFor="yt-tags">Tags (comma-separated)</label>
                <input
                  id="yt-tags"
                  type="text"
                  disabled={!isOwner || metaLocked}
                  value={tagsText}
                  onChange={(e) => setTagsText(e.target.value)}
                />

                <div className="row" style={{ gap: 10, marginTop: 8 }}>
                  <div className="grow">
                    <label htmlFor="yt-privacy">Privacy (safe default: Private)</label>
                    <select
                      id="yt-privacy"
                      disabled={!isOwner || metaLocked}
                      value={meta.privacy_status}
                      onChange={(e) => setMeta({ ...meta, privacy_status: e.target.value as YouTubeMetadata["privacy_status"] })}
                    >
                      <option value="private">Private (recommended / required for scheduled publish)</option>
                      <option value="unlisted">Unlisted</option>
                      <option value="public">Public</option>
                    </select>
                  </div>
                  <div className="grow">
                    <label htmlFor="yt-video">Video version</label>
                    <select
                      id="yt-video"
                      disabled={!isOwner || metaLocked}
                      value={meta.video_asset_id ?? ""}
                      onChange={(e) => setMeta({ ...meta, video_asset_id: e.target.value || null })}
                    >
                      <option value="">Latest video</option>
                      {videos.map((v) => (
                        <option key={v.id} value={v.id}>
                          v{v.version} ({v.source}) {v.filename ? `— ${v.filename}` : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="grow">
                    <label htmlFor="yt-thumb">Custom thumbnail</label>
                    <select
                      id="yt-thumb"
                      disabled={!isOwner || metaLocked}
                      value={meta.thumbnail_asset_id ?? ""}
                      onChange={(e) => setMeta({ ...meta, thumbnail_asset_id: e.target.value || null })}
                    >
                      <option value="">None</option>
                      {thumbnails.map((t) => (
                        <option key={t.id} value={t.id}>
                          v{t.version} ({t.source}) {t.filename ? `— ${t.filename}` : ""}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                <label htmlFor="yt-sched">Scheduled publish time (UTC ISO, optional — requires Private)</label>
                <input
                  id="yt-sched"
                  type="text"
                  disabled={!isOwner || metaLocked}
                  value={meta.publish_at ?? ""}
                  onChange={(e) => setMeta({ ...meta, publish_at: e.target.value || null })}
                  placeholder="2026-12-20T15:00:00+00:00"
                />

                {isOwner && (
                  <div className="row" style={{ marginTop: 14, gap: 10 }}>
                    {!metaLocked && (
                      <button className="sm" disabled={Boolean(busy)} onClick={saveMetadata}>
                        {busy === "save_meta" ? "Saving…" : "Save Metadata"}
                      </button>
                    )}
                    <DisabledTooltip reason={publishDisabledReason}>
                      <button
                        className="primary sm"
                        disabled={Boolean(publishDisabledReason)}
                        onClick={() =>
                          launchWorkflow(
                            "publish_video_to_youtube",
                            {
                              calendar_item_id: itemId,
                              ...(meta.video_asset_id ? { video_asset_id: meta.video_asset_id } : {}),
                              ...(meta.thumbnail_asset_id ? { thumbnail_asset_id: meta.thumbnail_asset_id } : {}),
                              privacy_status: meta.privacy_status,
                              ...(meta.publish_at ? { publish_at: meta.publish_at } : {}),
                            },
                            "Pushed video to YouTube and updated Google Calendar.",
                          )
                        }
                      >
                        <Icon name="play" size={16} />
                        {busy === "publish_video_to_youtube" ? "Pushing…" : "Push to YouTube"}
                      </button>
                    </DisabledTooltip>
                  </div>
                )}
              </div>
            )}
          </section>
        </div>
      )}
    </>
  );
}
