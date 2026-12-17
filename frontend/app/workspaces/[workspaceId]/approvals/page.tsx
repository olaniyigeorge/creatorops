"use client";
import Link from "next/link";
import { useState } from "react";
import { api, type Approval, type JsonObject } from "@/lib/api";
import { useAsync } from "@/lib/hooks";
import { EmptyState, ErrorBox, fmtDate, Loading, Notice, PageHeader, StatusBadge } from "@/components/ui";
import { Icon } from "@/components/icons";
import { useWorkspace } from "@/components/workspace-context";

const FILTERS = [["pending", "Pending"], ["approved", "Approved"], ["rejected", "Rejected"], ["all", "All"]] as const;

const asObj = (v: unknown): JsonObject => (v && typeof v === "object" && !Array.isArray(v) ? (v as JsonObject) : {});
const asArr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown): string => (typeof v === "string" ? v : v === undefined || v === null ? "" : String(v));

function previewLines(a: Approval): string[] {
  const p = a.payload ?? {};
  const t = a.action.type;
  if (t === "set_strategy") {
    const opts = asArr(p.options).map(asObj);
    const chosen = opts.find((o) => str(o.name) === str(p.selected)) ?? opts[0];
    const lines = [`Selected: ${str(p.selected) || "—"} (${opts.length} options)`];
    if (chosen && str(chosen.rationale)) lines.push(str(chosen.rationale));
    return lines;
  }
  if (t === "set_calendar") {
    const items = asArr(p.items).map(asObj);
    const first = items[0];
    const lines = [`Niche: ${str(p.niche) || "—"} · ${items.length} videos`];
    if (first) {
      const hook = str(first.hook);
      lines.push(`Starts with: "${str(first.title)}"${hook ? ` — Hook: ${hook}` : ""}`);
    }
    return lines;
  }
  if (t === "generate_creative") {
    if (str(p.kind) === "thumbnail") return [`Thumbnail prompt: ${str(p.prompt)}`];
    const pkg = asObj(p.package);
    const titles = asArr(pkg.titles).map(asObj);
    const thumbs = asArr(pkg.thumbnail_concepts);
    const scenes = asArr(pkg.video_plan);
    const firstTitle = titles[0] ? str(titles[0].title) : "";
    const parts = [
      `${titles.length} title option${titles.length === 1 ? "" : "s"}`,
      ...(thumbs.length ? [`${thumbs.length} thumbnail concept${thumbs.length === 1 ? "" : "s"}`] : []),
      ...(scenes.length ? [`${scenes.length} scene prompts`] : []),
    ];
    return [parts.join(" · "), ...(firstTitle ? [`Top title: "${firstTitle}"`] : [])];
  }
  if (t === "assign_brief") {
    const body = asObj(p.body);
    const outline = asArr(body.outline);
    const obj = str(body.objective);
    return [
      ...(obj ? [`Objective: ${obj}`] : []),
      `${outline.length} outline section${outline.length === 1 ? "" : "s"}${p.due_at ? ` · due ${fmtDate(str(p.due_at))}` : ""}`,
    ];
  }
  if (t === "send_status_email") {
    return [`To ${str(p.audience) || "recipient"}: "${str(p.subject)}"`];
  }
  if (t === "sync_google_calendar") {
    const events = asArr(p.events).map(asObj);
    const first = events[0];
    return [
      `${events.length} Google Calendar event${events.length === 1 ? "" : "s"}${first ? ` — starts with "${str(first.title)}"` : ""}`,
    ];
  }
  if (t === "publish_video") {
    return [
      `YouTube (${str(p.privacy_status) || "private"}): "${str(p.title)}"${str(p.publish_at) ? ` · scheduled ${fmtDate(str(p.publish_at))}` : ""}`,
    ];
  }
  if (t === "generate_video") {
    return [`AI video (${str(p.duration_seconds)}s): ${str(p.prompt)}`];
  }
  return [];
}

export default function ApprovalsPage() {
  const { workspace, isOwner } = useWorkspace();
  const id = workspace.id;
  const [filter, setFilter] = useState<string>("pending");
  const list = useAsync(() => (isOwner ? api.approvals(id, filter === "all" ? undefined : filter) : Promise.resolve([])), [id, isOwner, filter]);

  if (!isOwner) return <><PageHeader title="Approvals" /><Notice icon="shield">Only the workspace owner can review approvals.</Notice></>;
  return (
    <>
      <PageHeader
        title="Approvals"
        subtitle="Decisions the agent needs from you before it continues."
        actions={<button className="sm" onClick={list.reload}><Icon name="refresh" size={16} />Refresh</button>}
      />
      <div className="seg" role="group" aria-label="Filter" style={{ marginBottom: 16 }}>
        {FILTERS.map(([v, label]) => (
          <button key={v} aria-pressed={filter === v} onClick={() => setFilter(v)}>{label}</button>
        ))}
      </div>
      <ErrorBox message={list.error} />
      {list.loading && <Loading />}
      {list.data && list.data.length === 0 && (
        <EmptyState icon="checkCircle" title={filter === "pending" ? "All caught up" : `Nothing ${filter === "all" ? "here" : filter}`}>
          {filter === "pending" ? "When the agent needs a decision, it will appear here." : "Nothing matches this filter."}
        </EmptyState>
      )}
      <div className="list stagger">
        {(list.data ?? []).map((a) => {
          const lines = previewLines(a);
          return (
            <Link key={a.id} href={`/workspaces/${id}/approvals/${a.id}`} className="card list-item">
              <span className="grow">
                <span className="card-title clamp">{a.action.summary}</span>
                <span className="meta">
                  <span>{a.action.type.replace(/_/g, " ")}</span><span className="sep">·</span><span>{fmtDate(a.created_at)}</span>
                </span>
                {lines.map((line, idx) => (
                  <span key={idx} className="small clamp" style={{ display: "block", marginTop: idx === 0 ? 6 : 2 }}>
                    {line}
                  </span>
                ))}
                {a.action.gate_reason && <span className="muted small" style={{ display: "block", marginTop: 4 }}>{a.action.gate_reason}</span>}
              </span>
              <StatusBadge status={a.status} />
              <Icon name="chevron" className="chev" size={18} />
            </Link>
          );
        })}
      </div>
    </>
  );
}
