"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, errorMessage, type CalendarItem, type Member } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { EmptyState, ErrorBox, Loading, Notice, PageHeader, StatusBadge } from "@/components/ui";
import { Icon } from "@/components/icons";
import { useWorkspace } from "@/components/workspace-context";

function DateTile({ iso }: { iso: string | null }) {
  const d = iso ? new Date(iso) : null;
  const ok = d && !Number.isNaN(d.getTime());
  return (
    <div style={{ width: 52, flex: "none", textAlign: "center", borderRadius: 14, padding: "6px 0", background: "var(--accent-soft)", color: "var(--accent)" }}>
      <div style={{ fontSize: "0.68rem", fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.06em" }}>{ok ? d.toLocaleDateString(undefined, { month: "short" }) : "TBD"}</div>
      <div style={{ fontSize: "1.35rem", fontWeight: 800, lineHeight: 1.1 }}>{ok ? d.getDate() : "–"}</div>
    </div>
  );
}

function Item({
  item,
  workspaceId,
  isOwner,
  editors,
  gcalConnected,
  onSyncOne,
}: {
  item: CalendarItem;
  workspaceId: string;
  isOwner: boolean;
  editors: Member[];
  gcalConnected: boolean;
  onSyncOne: (itemId: string) => Promise<void>;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [editorId, setEditorId] = useState("");
  const idea = item.idea_json;
  const creative = idea.creative;
  const synced = Boolean(idea.google_calendar_event_id);

  async function launch(workflow: string, params: Record<string, unknown>) {
    setBusy(true);
    setError(undefined);
    try {
      const run = await api.startRun(workspaceId, workflow, params);
      router.push(`/workspaces/${workspaceId}/runs/${run.id}`);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  }

  async function syncSingle() {
    setBusy(true);
    setError(undefined);
    try {
      await onSyncOne(item.id);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <article className="card">
      <div className="list-item" style={{ alignItems: "flex-start" }}>
        <DateTile iso={item.scheduled_for} />
        <div className="grow">
          <div className="row between" style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>
            <strong style={{ lineHeight: 1.3 }}>{idea.title ?? "Untitled idea"}</strong>
            <StatusBadge status={item.status} />
          </div>
          <div className="meta">
            {idea.format && <span>{idea.format}</span>}
            {idea.keywords?.length ? <><span className="sep">·</span><span>{idea.keywords.slice(0, 3).join(", ")}</span></> : null}
            {synced && (
              <>
                <span className="sep">·</span>
                {idea.google_calendar_html_link ? (
                  <a href={idea.google_calendar_html_link} target="_blank" rel="noreferrer">Synced to Google Calendar</a>
                ) : (
                  <span>Synced to Google Calendar</span>
                )}
              </>
            )}
          </div>
        </div>
      </div>
      {idea.hook && <p style={{ margin: "12px 0 4px" }}>{idea.hook}</p>}

      {creative && (
        <details>
          <summary>Creative · {creative.titles.length} title options</summary>
          <ul className="plain-list">{creative.titles.map((t, i) => <li key={i}><strong>{t.title}</strong> <span className="muted small">{t.angle}</span></li>)}</ul>
          <pre style={{ whiteSpace: "pre-wrap" }}>{creative.description}</pre>
          <p className="small">Tags: {creative.tags.join(", ") || "—"}</p>
          {creative.thumbnail_concepts.length > 0 && <p className="small">Thumbnail concepts: {creative.thumbnail_concepts.join(" | ")}</p>}
        </details>
      )}

      <ErrorBox message={error} />
      <div className="stack" style={{ marginTop: 12 }}>
        <div className="row">
          <Link className="btn primary sm" href={`/workspaces/${workspaceId}/calendar/${item.id}`}>
            <Icon name="play" size={16} />Open Studio
          </Link>
          {isOwner && (
            <button className="sm" onClick={() => launch("creative_for_item", { calendar_item_id: item.id })} disabled={busy}>
              <Icon name="sparkle" size={16} />{creative ? "Regenerate creative" : "Generate creative"}
            </button>
          )}
          {isOwner && gcalConnected && item.scheduled_for && (
            <button className="sm" onClick={syncSingle} disabled={busy}>
              <Icon name="calendar" size={16} />{synced ? "Re-sync to Google Calendar" : "Sync to Google Calendar"}
            </button>
          )}
        </div>
        {isOwner && item.status !== "briefed" && (
          <div className="row" style={{ flexWrap: "nowrap" }}>
            <select aria-label="Editor" value={editorId} onChange={(e) => setEditorId(e.target.value)} style={{ minHeight: 36, padding: "6px 36px 6px 12px" }}>
              <option value="">No editor yet (draft)</option>
              {editors.map((m) => <option key={m.user_id} value={m.user_id}>{m.name || m.email}</option>)}
            </select>
            <button className="sm" disabled={busy} onClick={() => launch("brief_for_item", { calendar_item_id: item.id, ...(editorId ? { editor_id: editorId } : {}) })}>
              <Icon name="film" size={16} />Brief
            </button>
          </div>
        )}
      </div>
    </article>
  );
}

export default function CalendarPage() {
  const router = useRouter();
  const { workspace, isOwner } = useWorkspace();
  const id = workspace.id;
  const cal = useAsync(() => api.calendar(id), [id]);
  const members = useAsync(() => api.members(id), [id]);
  const gcal = useAsync(() => api.googleCalendarStatus(id), [id]);
  const [syncing, setSyncing] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [syncError, setSyncError] = useState<string>();
  const [syncNotice, setSyncNotice] = useState<string>();
  const [lastRunId, setLastRunId] = useState<string>();

  useEffect(() => {
    if (typeof window === "undefined") return;
    const status = new URLSearchParams(window.location.search).get("gcal");
    if (status === "connected") {
      setSyncNotice("Google Calendar connected. You can now sync your scheduled items.");
    } else if (status === "cancelled") {
      setSyncError("Google Calendar connection was cancelled.");
    }
  }, []);

  const editors = (members.data ?? []).filter((m) => m.role === "editor");
  const scheduledCount = (cal.data ?? []).filter((i) => Boolean(i.scheduled_for)).length;
  const gcalConnected = Boolean(gcal.data?.connected);
  const connectHref = `/api/auth/google/calendar/connect?workspace_id=${encodeURIComponent(id)}&next=${encodeURIComponent(`/workspaces/${id}/calendar`)}`;
  const autonomyHint =
    workspace.autonomy === "low"
      ? "Low autonomy: syncing creates a pending approval first so you can review the events."
      : `${workspace.autonomy === "high" ? "High" : "Medium"} autonomy: syncing pushes events to Google Calendar immediately.`;

  async function runSync(itemIds?: string[]) {
    setSyncing(true);
    setSyncError(undefined);
    setSyncNotice(undefined);
    setLastRunId(undefined);
    try {
      const run = await api.startRun(
        id,
        "sync_google_calendar",
        itemIds ? { calendar_item_ids: itemIds } : {},
      );
      if (run.status === "succeeded") {
        setLastRunId(run.id);
        setSyncNotice(
          itemIds?.length === 1
            ? "Synced video to Google Calendar."
            : `Synced ${scheduledCount} scheduled item${scheduledCount === 1 ? "" : "s"} to Google Calendar.`,
        );
        cal.reload();
        return;
      }
      if (run.status === "failed") {
        setSyncError(run.error || "Google Calendar sync failed.");
        return;
      }
      // waiting_approval (Low autonomy) or async worker run: take the user straight to the run.
      router.push(`/workspaces/${id}/runs/${run.id}`);
    } catch (e) {
      setSyncError(errorMessage(e));
    } finally {
      setSyncing(false);
    }
  }

  async function disconnect() {
    setDisconnecting(true);
    setSyncError(undefined);
    setSyncNotice(undefined);
    try {
      await api.disconnectGoogleCalendar(id);
      gcal.reload();
      setSyncNotice("Disconnected Google Calendar.");
    } catch (e) {
      setSyncError(errorMessage(e));
    } finally {
      setDisconnecting(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Content calendar"
        subtitle="What's planned, and what the agent has prepared for it."
        actions={<button className="sm" onClick={cal.reload}><Icon name="refresh" size={16} />Refresh</button>}
      />

      {isOwner && (
        <section className="card" style={{ marginBottom: 16 }}>
          <div className="row between" style={{ alignItems: "center", gap: 12 }}>
            <div>
              <strong>Google Calendar sync</strong>
              <div className="muted small" style={{ marginTop: 2 }}>
                {gcalConnected
                  ? `Connected as ${gcal.data?.email || "Google account"} · ${autonomyHint}`
                  : gcal.data?.oauth_configured === false
                    ? "Google OAuth is not configured on the server."
                    : `Connect your Google account to sync scheduled videos. ${autonomyHint}`}
              </div>
            </div>
            <div className="row" style={{ gap: 8 }}>
              {gcalConnected ? (
                <>
                  <button
                    className="primary sm"
                    disabled={syncing || scheduledCount === 0}
                    onClick={() => runSync()}
                  >
                    <Icon name="calendar" size={16} />
                    {syncing ? "Syncing…" : `Sync to Google Calendar (${scheduledCount})`}
                  </button>
                  <button className="sm" disabled={disconnecting || syncing} onClick={disconnect}>
                    {disconnecting ? "Disconnecting…" : "Disconnect"}
                  </button>
                </>
              ) : (
                <a
                  className="btn primary sm"
                  href={connectHref}
                  aria-disabled={gcal.data?.oauth_configured === false}
                >
                  <Icon name="calendar" size={16} />Connect Google Calendar
                </a>
              )}
            </div>
          </div>
          {syncNotice && (
            <div style={{ marginTop: 10 }}>
              <Notice icon="checkCircle">
                {syncNotice}{" "}
                {lastRunId && <Link href={`/workspaces/${id}/runs/${lastRunId}`}>View run</Link>}
              </Notice>
            </div>
          )}
          <ErrorBox message={syncError} />
        </section>
      )}

      <ErrorBox message={cal.error} />
      {cal.loading && <Loading />}
      {cal.data && cal.data.length === 0 && (
        <EmptyState
          icon="calendar"
          title="Nothing planned yet"
          action={isOwner ? <Link className="btn primary" href={`/workspaces/${id}/runs`}>Run a strategy</Link> : undefined}
        >
          Run <code>strategy_onboarding</code> and approve the calendar to fill this in.
        </EmptyState>
      )}
      <div className="list stagger">
        {(cal.data ?? []).map((item) => (
          <Item
            key={item.id}
            item={item}
            workspaceId={id}
            isOwner={isOwner}
            editors={editors}
            gcalConnected={gcalConnected}
            onSyncOne={(itemId) => runSync([itemId])}
          />
        ))}
      </div>
    </>
  );
}
