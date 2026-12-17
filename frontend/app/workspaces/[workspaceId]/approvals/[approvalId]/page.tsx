"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useState } from "react";
import { api, errorMessage, type Approval, type CalendarItem, type JsonObject, type Member } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { ErrorBox, fmtDate, Loading, Notice, PageHeader, StatusBadge } from "@/components/ui";
import { Icon } from "@/components/icons";
import { useWorkspace } from "@/components/workspace-context";

type Json = JsonObject;
const asObj = (v: unknown): Json => (v && typeof v === "object" && !Array.isArray(v) ? (v as Json) : {});
const asArr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown): string => (typeof v === "string" ? v : v === undefined || v === null ? "" : String(v));
const STRUCTURED_VIEWS = new Set([
  "set_strategy",
  "set_calendar",
  "generate_creative",
  "assign_brief",
  "send_status_email",
  "sync_google_calendar",
  "publish_video",
  "generate_video",
]);

function parse(text: string): { value?: Json; error?: string } {
  try {
    const v: unknown = JSON.parse(text);
    if (!v || typeof v !== "object" || Array.isArray(v)) return { error: "Payload must be a JSON object" };
    return { value: v as Json };
  } catch (e) {
    return { error: `Invalid JSON: ${errorMessage(e)}` };
  }
}

function LinkedVideoCard({ item }: { item: CalendarItem | null | undefined }) {
  if (!item) return null;
  const idea = item.idea_json ?? {};
  return (
    <div className="card" style={{ marginBottom: 14 }}>
      <div className="muted small" style={{ textTransform: "uppercase", letterSpacing: "0.04em", fontWeight: 600 }}>Video context</div>
      <div style={{ marginTop: 4 }}><strong>{idea.title ?? "Untitled video"}</strong></div>
      <div className="meta" style={{ marginTop: 2 }}>
        {item.scheduled_for && <span>Scheduled {fmtDate(item.scheduled_for)}</span>}
        {idea.format && <><span className="sep">·</span><span>{idea.format}</span></>}
        {idea.keywords?.length ? <><span className="sep">·</span><span>{idea.keywords.join(", ")}</span></> : null}
      </div>
      {idea.hook && <p className="small" style={{ margin: "8px 0 0" }}><strong>Hook:</strong> {idea.hook}</p>}
    </div>
  );
}

function TopicPerfLine({ perf }: { perf: Json }) {
  const status = str(perf.status);
  if (!status || status === "unavailable") return null;
  const days = typeof perf.lookback_days === "number" ? perf.lookback_days : 90;
  if (status === "no_results") {
    return <div className="muted small" style={{ marginTop: 4 }}>YouTube ({days}d): no recent matching videos found</div>;
  }
  const avg = typeof perf.avg_views_per_day === "number" ? Math.round(perf.avg_views_per_day).toLocaleString() : "0";
  const med = typeof perf.median_views === "number" ? perf.median_views.toLocaleString() : "0";
  const count = typeof perf.sample_count === "number" ? perf.sample_count : 0;
  const top = asObj(perf.top_video);
  const topTitle = str(top.title);
  const topId = str(top.video_id);
  return (
    <div className="muted small" style={{ marginTop: 4 }}>
      YouTube ({days}d): <strong>{avg}</strong> views/day avg · median {med} views ({count} videos)
      {topTitle && (
        <>
          {" · top: "}
          {topId ? (
            <a href={`https://www.youtube.com/watch?v=${encodeURIComponent(topId)}`} target="_blank" rel="noreferrer">{topTitle}</a>
          ) : (
            topTitle
          )}
        </>
      )}
    </div>
  );
}

function NicheView({ payload, onSelect, editable }: { payload: Json; onSelect: (name: string) => void; editable: boolean }) {
  const options = asArr(payload.options).map(asObj);
  const selected = str(payload.selected);
  return (
    <>
      <p className="muted small">{str(payload.estimates_note)}</p>
      <div role="radiogroup" aria-label="Choose a niche">
        {options.map((o) => {
          const name = str(o.name);
          const subScores = [
            typeof o.search_demand === "number" ? `demand ${o.search_demand.toFixed(2)}` : "",
            typeof o.competition === "number" ? `competition ${o.competition.toFixed(2)}` : "",
            typeof o.trend === "number" ? `trend ${o.trend >= 0 ? "+" : ""}${o.trend.toFixed(2)}` : "",
            typeof o.monetization === "number" ? `monetization ${o.monetization.toFixed(2)}` : "",
          ].filter(Boolean);
          return (
            <label key={name} className="pick">
              <input type="radio" name="niche" disabled={!editable} checked={selected === name} onChange={() => onSelect(name)} />
              <span className="grow">
                <strong>{name}</strong>
                <span className="muted small" style={{ display: "block" }}>{asArr(o.keywords).map(str).join(", ")}</span>
                <span style={{ display: "block", marginTop: 6, fontSize: "0.92rem" }}>{str(o.rationale)}</span>
                {subScores.length > 0 && <span className="muted small" style={{ display: "block", marginTop: 4 }}>{subScores.join(" · ")}</span>}
                <TopicPerfLine perf={asObj(o.youtube_performance)} />
              </span>
              <span className="score">{typeof o.score === "number" ? o.score.toFixed(2) : "—"}</span>
            </label>
          );
        })}
      </div>
      {str(payload.evidence) && <details><summary>Market evidence used</summary><pre>{str(payload.evidence)}</pre></details>}
    </>
  );
}

function CalendarView({ payload }: { payload: Json }) {
  const items = asArr(payload.items).map(asObj);
  return (
    <>
      <p>Niche: <strong>{str(payload.niche)}</strong> · {items.length} videos</p>
      <ol className="steps">
        {items.map((i, n) => {
          const keywords = asArr(i.keywords).map(str).filter(Boolean);
          const hook = str(i.hook);
          return (
            <li key={n}>
              <strong>{str(i.title)}</strong>{" "}
              <span className="muted small">{fmtDate(str(i.scheduled_for))} · {str(i.format)}</span>
              {hook && <div className="small" style={{ marginTop: 4 }}><strong>Hook:</strong> {hook}</div>}
              {keywords.length > 0 && <div className="muted small" style={{ marginTop: 2 }}>Keywords: {keywords.join(", ")}</div>}
              <TopicPerfLine perf={asObj(i.youtube_performance)} />
            </li>
          );
        })}
      </ol>
      {str(payload.evidence) && <details><summary>YouTube topic check</summary><pre>{str(payload.evidence)}</pre></details>}
    </>
  );
}

function GoogleCalendarSyncView({ payload }: { payload: Json }) {
  const events = asArr(payload.events).map(asObj);
  return (
    <>
      <p>Events to sync to Google Calendar: <strong>{events.length}</strong></p>
      <ol className="steps">
        {events.map((ev, idx) => (
          <li key={idx}>
            <strong>{str(ev.title)}</strong>{" "}
            <span className="muted small">
              {fmtDate(str(ev.scheduled_for))}
              {typeof ev.duration_minutes === "number" ? ` (${ev.duration_minutes}m)` : ""} ·{" "}
              {ev.existing_event_id ? "update existing event" : "create new event"}
            </span>
            {str(ev.description) && (
              <div className="small" style={{ marginTop: 4, whiteSpace: "pre-wrap" }}>{str(ev.description)}</div>
            )}
          </li>
        ))}
      </ol>
    </>
  );
}

function CreativeView({ payload, item }: { payload: Json; item?: CalendarItem | null }) {
  if (str(payload.kind) === "thumbnail") {
    return (
      <>
        <LinkedVideoCard item={item} />
        <h3>Thumbnail prompt</h3>
        <p><em>{str(payload.prompt)}</em></p>
      </>
    );
  }
  const pkg = asObj(payload.package);
  const thumbs = asArr(pkg.thumbnail_concepts).map(str).filter(Boolean);
  const scenes = asArr(pkg.video_plan).map(str).filter(Boolean);
  return (
    <>
      <LinkedVideoCard item={item} />
      <h3>Title options</h3>
      <ul className="plain-list">{asArr(pkg.titles).map(asObj).map((t, i) => <li key={i}><strong>{str(t.title)}</strong> <span className="muted small">{str(t.angle)}</span></li>)}</ul>
      <h3>Description</h3>
      <pre style={{ whiteSpace: "pre-wrap" }}>{str(pkg.description)}</pre>
      <h3>Tags</h3>
      <p className="small">{asArr(pkg.tags).map(str).join(", ") || "—"}</p>
      {thumbs.length > 0 && (
        <>
          <h3>Thumbnail concepts</h3>
          <ol className="steps">{thumbs.map((c, i) => <li key={i}>{c}</li>)}</ol>
        </>
      )}
      {scenes.length > 0 && (
        <>
          <h3>Video plan</h3>
          <ol className="steps">{scenes.map((s, i) => <li key={i}>{s}</li>)}</ol>
        </>
      )}
    </>
  );
}

function BriefView({ payload, item, members }: { payload: Json; item?: CalendarItem | null; members: Member[] }) {
  const body = asObj(payload.body);
  const outline = asArr(body.outline).map(asObj);
  const shots = asArr(body.shot_list).map(str).filter(Boolean);
  const refs = asArr(body.references).map(str).filter(Boolean);
  const deliverables = asArr(body.deliverables).map(str).filter(Boolean);
  const editorId = str(payload.editor_id);
  const editor = members.find((m) => m.user_id === editorId);
  return (
    <>
      <LinkedVideoCard item={item} />
      <p className="small">
        <strong>Editor:</strong> {editor ? (editor.name || editor.email) : editorId || "Draft (no editor assigned yet)"}
        {str(payload.due_at) && <> · <strong>Due:</strong> {fmtDate(str(payload.due_at))}</>}
      </p>
      <h3>Objective</h3>
      <p>{str(body.objective) || "—"}</p>
      {outline.length > 0 && (
        <>
          <h3>Outline</h3>
          <ol className="steps">
            {outline.map((s, i) => (
              <li key={i}>
                <strong>{str(s.heading)}</strong>
                {str(s.notes) && <div className="small" style={{ marginTop: 2 }}>{str(s.notes)}</div>}
              </li>
            ))}
          </ol>
        </>
      )}
      {shots.length > 0 && (
        <>
          <h3>Shot list</h3>
          <ul className="plain-list">{shots.map((s, i) => <li key={i}>{s}</li>)}</ul>
        </>
      )}
      {refs.length > 0 && (
        <>
          <h3>References</h3>
          <ul className="plain-list">{refs.map((r, i) => <li key={i}>{r}</li>)}</ul>
        </>
      )}
      {deliverables.length > 0 && (
        <>
          <h3>Deliverables</h3>
          <ul className="plain-list">{deliverables.map((d, i) => <li key={i}>{d}</li>)}</ul>
        </>
      )}
      {str(body.editor_notes) && (
        <>
          <h3>Editor notes</h3>
          <p className="small" style={{ whiteSpace: "pre-wrap" }}>{str(body.editor_notes)}</p>
        </>
      )}
    </>
  );
}

function PublishVideoView({ payload, item }: { payload: Json; item?: CalendarItem | null }) {
  const tags = asArr(payload.tags).map(str).filter(Boolean);
  return (
    <>
      <LinkedVideoCard item={item} />
      <div className="card" style={{ marginBottom: 14 }}>
        <p className="small" style={{ marginTop: 0 }}>
          <strong>YouTube Title:</strong> {str(payload.title)}
        </p>
        <p className="small">
          <strong>Privacy:</strong> {str(payload.privacy_status) || "private"}
          {str(payload.publish_at) && <> · <strong>Scheduled:</strong> {fmtDate(str(payload.publish_at))}</>}
          {str(payload.thumbnail_asset_id) && <> · <strong>Custom thumbnail attached</strong></>}
        </p>
        <pre style={{ whiteSpace: "pre-wrap" }}>{str(payload.description)}</pre>
        {tags.length > 0 && <p className="muted small" style={{ marginBottom: 0 }}>Tags: {tags.join(", ")}</p>}
      </div>
    </>
  );
}

function GenerateVideoView({ payload, item }: { payload: Json; item?: CalendarItem | null }) {
  return (
    <>
      <LinkedVideoCard item={item} />
      <div className="card" style={{ marginBottom: 14 }}>
        <p className="small" style={{ marginTop: 0 }}>
          <strong>Duration:</strong> {str(payload.duration_seconds)}s
        </p>
        <pre style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}>{str(payload.prompt)}</pre>
      </div>
    </>
  );
}

function EmailView({ payload }: { payload: Json }) {
  return (
    <div className="card" style={{ marginBottom: 14 }}>
      <p className="small" style={{ marginTop: 0 }}>
        <strong>Audience:</strong> {str(payload.audience) || "—"}
      </p>
      <p className="small">
        <strong>Subject:</strong> {str(payload.subject) || "—"}
      </p>
      <pre style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}>{str(payload.body)}</pre>
    </div>
  );
}

function Form({ approval, workspaceId, onDone }: { approval: Approval; workspaceId: string; onDone: () => void }) {
  const original = useMemo(() => JSON.stringify(approval.payload, null, 2), [approval.payload]);
  const [text, setText] = useState(original);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject">();
  const [error, setError] = useState<string>();
  useEffect(() => setText(original), [original]);

  const parsed = parse(text);
  const pending = approval.status === "pending";
  const edited = !!parsed.value && JSON.stringify(parsed.value) !== JSON.stringify(approval.payload);
  const type = approval.action.type;
  const view = parsed.value ?? approval.payload;

  const calendarItemId = str(view.calendar_item_id);
  const linkedItem = useAsync(
    () => (calendarItemId ? api.calendarItem(workspaceId, calendarItemId).catch(() => null) : Promise.resolve(null)),
    [workspaceId, calendarItemId],
  );
  const members = useAsync(
    () => (type === "assign_brief" ? api.members(workspaceId).catch(() => []) : Promise.resolve([])),
    [workspaceId, type],
  );

  function select(name: string) {
    if (parsed.value) setText(JSON.stringify({ ...parsed.value, selected: name }, null, 2));
  }

  async function decide(decision: "approve" | "reject") {
    setError(undefined);
    if (decision === "approve" && edited && !parsed.value) return setError(parsed.error);
    setBusy(decision);
    try {
      await api.decide(workspaceId, approval.id, {
        decision,
        ...(note.trim() ? { note: note.trim() } : {}),
        // Only send edits that really differ: an unchanged payload must not be recorded as "edited".
        ...(decision === "approve" && edited && parsed.value ? { edited_payload: parsed.value } : {}),
      });
      onDone();
    } catch (e) {
      const status = (e as { status?: number }).status;
      setError(status === 409 ? "This approval was already decided (maybe from another tab). Reloading." : errorMessage(e));
      if (status === 409) onDone();
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <>
      <h2>What you&apos;re approving</h2>
      {type === "set_strategy" && <NicheView payload={view} onSelect={select} editable={pending} />}
      {type === "set_calendar" && <CalendarView payload={view} />}
      {type === "generate_creative" && <CreativeView payload={view} item={linkedItem.data} />}
      {type === "assign_brief" && <BriefView payload={view} item={linkedItem.data} members={members.data ?? []} />}
      {type === "send_status_email" && <EmailView payload={view} />}
      {type === "sync_google_calendar" && <GoogleCalendarSyncView payload={view} />}
      {type === "publish_video" && <PublishVideoView payload={view} item={linkedItem.data} />}
      {type === "generate_video" && <GenerateVideoView payload={view} item={linkedItem.data} />}

      <details open={!STRUCTURED_VIEWS.has(type)}>
        <summary>Edit raw payload (JSON)</summary>
        <label htmlFor="payload" className="small">Changing this approves your version instead of the agent&apos;s. It is validated by the server.</label>
        <textarea id="payload" className="code" spellCheck={false} disabled={!pending} value={text} onChange={(e) => setText(e.target.value)} />
        {parsed.error && <div className="alert" role="alert">{parsed.error}</div>}
      </details>

      {pending ? (
        <>
          <label htmlFor="note">Note to the agent <span className="hint">(optional; saved as guidance it will remember)</span></label>
          <textarea id="note" maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
          <p className="field-help">Reject without a note and the agent only learns that it was declined. Add a note to say why.</p>
          <ErrorBox message={error} />
          <div className="sticky-actions action-bar">
            <button className="primary" disabled={!!busy || !!parsed.error} onClick={() => decide("approve")} style={{ flexGrow: 2 }}>
              <Icon name="check" size={18} />{busy === "approve" ? "Approving…" : edited ? "Approve with my edits" : "Approve"}
            </button>
            <button className="danger" disabled={!!busy} onClick={() => decide("reject")}>
              {busy === "reject" ? "Rejecting…" : "Reject"}
            </button>
          </div>
        </>
      ) : (
        <Notice icon="clock">
          <StatusBadge status={approval.status} /> <span className="muted">{fmtDate(approval.decided_at)}</span>
          {approval.decision_note && <p style={{ marginBottom: 0 }}>Note: {approval.decision_note}</p>}
        </Notice>
      )}
    </>
  );
}

export default function ApprovalDetailPage() {
  const { approvalId } = useParams<{ approvalId: string }>();
  const { workspace, isOwner } = useWorkspace();
  const id = workspace.id;
  const a = useAsync(() => (isOwner ? api.approval(id, approvalId) : Promise.reject(new Error("Owner only"))), [id, approvalId, isOwner]);

  if (!isOwner) return <Notice icon="shield">Only the workspace owner can review approvals.</Notice>;
  const d = a.data;
  return (
    <>
      {!d && <Link className="back" href={`/workspaces/${id}/approvals`}><Icon name="back" size={16} />All approvals</Link>}
      <ErrorBox message={a.error} />
      {a.loading && <Loading />}
      {d && (
        <>
          <PageHeader
            back={{ href: `/workspaces/${id}/approvals`, label: "All approvals" }}
            title={d.action.summary}
            subtitle={<StatusBadge status={d.status} />}
          />
          <div className="card">
            <h3>Why you&apos;re being asked</h3>
            <p style={{ marginBottom: 6 }}>{d.action.gate_reason ?? "—"}</p>
            <div className="meta">
              <span>{d.action.type.replace(/_/g, " ")}</span>
              <span className="sep">·</span>
              <span>guardrail {d.action.guardrail_score !== null ? d.action.guardrail_score.toFixed(2) : "n/a"}</span>
              {d.action.estimated_cost_usd !== null && <><span className="sep">·</span><span>est. ${d.action.estimated_cost_usd.toFixed(2)}</span></>}
              <span className="sep">·</span><Link href={`/workspaces/${id}/runs`}>runs</Link>
            </div>
            {d.guardrail_feedback && <p className="small" style={{ marginBottom: 0 }}>Guardrail feedback: {d.guardrail_feedback}</p>}
          </div>
          <Form approval={d} workspaceId={id} onDone={a.reload} />
        </>
      )}
    </>
  );
}
