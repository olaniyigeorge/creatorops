"""strategy_onboarding: niche selection, then the 30-day content calendar.

Both steps are high-stakes (Medium autonomy escalates them). If the admin rejects a
proposal, their note has already been written to workspace memory by the approval
route, so the next attempt's prompt contains it; the workflow just tries again,
up to MAX_ATTEMPTS.
"""

from typing import Optional

from pydantic import ValidationError

from app.agents.strategy import ESTIMATES_NOTE, StrategyAgent, rank_options
from app.core.config import settings
from app.db.models import CalendarItem, Workspace
from app.db.repo import WorkspaceRepo
from app.gate.autonomy import ActionType, ProposedAction
from app.integrations import youtube
from app.memory.service import add_memory, workspace_context
from app.schemas.profile import ChannelProfile
from app.schemas.strategy import CalendarPayload, NichePayload, TopicPerformance
from app.tasks.runner import register_workflow
from app.workflows.context import (
    Draft,
    PayloadInvalid,
    WorkflowContext,
    register_executor,
    register_payload_validator,
)

MAX_ATTEMPTS = 3


# Indirection points that tests replace.
def get_agent() -> StrategyAgent:
    return StrategyAgent()


def fetch_signals(profile: ChannelProfile) -> youtube.MarketSignals:
    return youtube.collect_signals_sync(
        settings.YOUTUBE_API_KEY, profile.region_code, profile.competitors
    )


def check_topic_performance(profile: ChannelProfile, queries: list[str]) -> dict[str, dict]:
    return youtube.evaluate_topics_sync(
        settings.YOUTUBE_API_KEY, queries, region_code=profile.region_code
    )


def _lookup_perf(perf_map: dict[str, dict], query: str) -> Optional[dict]:
    clean = " ".join((query or "").split())
    if clean in perf_map:
        return perf_map[clean]
    low = clean.lower()
    for k, v in perf_map.items():
        if k.lower() == low:
            return v
    return None


def _topic_evidence_summary(perf_map: dict[str, dict]) -> str:
    if not perf_map:
        return ""
    ok = [v for v in perf_map.values() if v.get("status") == "ok"]
    if ok:
        days = ok[0].get("lookback_days", 90)
        lines = [f"YouTube recent performance (last {days} days):"]
        for v in ok:
            top = v.get("top_video") or {}
            top_part = f" | top: {top['title']} ({top.get('views', 0):,} views)" if top.get("title") else ""
            lines.append(
                f"- {v['query']}: {v.get('avg_views_per_day', 0):.0f} views/day avg, "
                f"median {v.get('median_views', 0):,} views ({v.get('sample_count', 0)} videos){top_part}"
            )
        return "\n".join(lines)
    notes = sorted({v.get("note", "") for v in perf_map.values() if v.get("note")})
    return f"YouTube topic check: {'; '.join(notes)}" if notes else ""


# ------------------------------------------------------------- payload validation


def validate_niche_payload(payload: dict) -> dict:
    try:
        p = NichePayload(**payload)
    except ValidationError as exc:
        raise PayloadInvalid(str(exc)) from exc
    if p.selected not in {o.get("name") for o in p.options}:
        raise PayloadInvalid(f"'{p.selected}' is not one of the proposed options")
    return p.model_dump()


def validate_calendar_payload(payload: dict) -> dict:
    try:
        return CalendarPayload(**payload).model_dump(mode="json")
    except ValidationError as exc:
        raise PayloadInvalid(str(exc)) from exc


# ---------------------------------------------------------------------- executors


def apply_niche(db, action, payload: dict) -> dict:
    p = validate_niche_payload(payload)
    chosen = next(o for o in p["options"] if o["name"] == p["selected"])
    ws = db.get(Workspace, action.workspace_id)
    ws.brand_json = {
        **(ws.brand_json or {}),
        "niche": {
            "name": chosen["name"],
            "rationale": chosen.get("rationale", ""),
            "keywords": chosen.get("keywords", []),
            "score": chosen.get("score"),
        },
    }
    if action.verdict == "proceed":  # no human decision exists, so record it here
        add_memory(db, ws.id, "decision", f"Niche selected automatically: {chosen['name']}")
    return {"niche": chosen["name"]}


def apply_calendar(db, action, payload: dict) -> dict:
    p = validate_calendar_payload(payload)
    repo = WorkspaceRepo(db, CalendarItem, action.workspace_id)
    # A new plan replaces the old *unstarted* one; items already in progress are kept.
    for old in repo.list(status="planned"):
        repo.delete(old.id)
    from datetime import datetime

    for item in p["items"]:
        idea = {k: item[k] for k in ("title", "hook", "keywords", "format")}
        if item.get("youtube_performance"):
            idea["youtube_performance"] = item["youtube_performance"]
        repo.add(
            idea_json=idea,
            scheduled_for=datetime.fromisoformat(item["scheduled_for"]),
            status="planned",
        )
    return {"created": len(p["items"]), "niche": p["niche"]}


# --------------------------------------------------------------------- the workflow


def strategy_onboarding(ctx: WorkflowContext) -> dict:
    db = ctx.db
    ws = db.get(Workspace, ctx.workspace_id)
    if not (ws.brand_json or {}).get("onboarded"):
        raise ValueError("Complete onboarding before running the strategy workflow")
    profile = ChannelProfile(
        **{k: v for k, v in ws.brand_json.items() if k in ChannelProfile.model_fields}
    )
    agent = get_agent()
    memo: dict = {}

    def signals() -> youtube.MarketSignals:  # fetched at most once per execution
        if "s" not in memo:
            memo["s"] = fetch_signals(profile)
        return memo["s"]

    def context() -> str:
        return workspace_context(db, db.get(Workspace, ctx.workspace_id))

    # ---- step 1: niche
    niche: Optional[str] = None
    for attempt in range(1, MAX_ATTEMPTS + 1):

        def gen_niche(feedback: Optional[str]) -> Draft:
            sig = signals()
            ranked = rank_options(
                agent.propose_niches(
                    context(),
                    sig.summary(),
                    profile.goal,
                    feedback,
                    region_code=profile.region_code,
                ).options,
                profile.goal,
            )
            perf_map = check_topic_performance(profile, [o["name"] for o in ranked])
            for opt in ranked:
                perf = _lookup_perf(perf_map, opt["name"])
                if perf:
                    opt["youtube_performance"] = TopicPerformance(**perf).model_dump()
            evidence_parts = [p for p in (sig.summary(), _topic_evidence_summary(perf_map)) if p]
            payload = NichePayload(
                selected=ranked[0]["name"],
                options=ranked,
                evidence="\n\n".join(evidence_parts),
                estimates_note=ESTIMATES_NOTE,
            ).model_dump()
            text = "; ".join(f"{o['name']}: {o['rationale']}" for o in ranked)
            return Draft(
                ProposedAction(
                    type=ActionType.SET_STRATEGY,
                    summary=f"Select niche: {ranked[0]['name']}",
                    payload=payload,
                ),
                content=text,
            )

        out = ctx.propose(f"niche:{attempt}", gen_niche)
        if out.status == "executed":
            niche = out.result["niche"]
            break
        if out.status == "blocked":
            return {"stopped": "blocked", "step": "niche", "reason": out.reason}
    if niche is None:
        return {"stopped": "niche_rejected", "attempts": MAX_ATTEMPTS}

    # ---- step 2: calendar
    for attempt in range(1, MAX_ATTEMPTS + 1):

        def gen_calendar(feedback: Optional[str]) -> Draft:
            entries = agent.propose_calendar(
                context(),
                signals().summary(),
                niche,
                profile.videos_per_week,
                feedback,
                region_code=profile.region_code,
            )
            perf_map = check_topic_performance(profile, [e.title for e in entries])
            enriched = []
            for entry in entries:
                perf = _lookup_perf(perf_map, entry.title)
                enriched.append(
                    entry.model_copy(
                        update={"youtube_performance": TopicPerformance(**perf)}
                    )
                    if perf
                    else entry
                )
            payload = CalendarPayload(
                niche=niche,
                items=enriched,
                evidence=_topic_evidence_summary(perf_map),
            ).model_dump(mode="json")
            text = "; ".join(f"{e.title} - {e.hook}" for e in enriched)
            return Draft(
                ProposedAction(
                    type=ActionType.SET_CALENDAR,
                    summary=f"Plan {len(enriched)} videos for '{niche}'",
                    payload=payload,
                ),
                content=text,
            )

        out = ctx.propose(f"calendar:{attempt}", gen_calendar)
        if out.status == "executed":
            return {"niche": niche, "calendar_items": out.result["created"]}
        if out.status == "blocked":
            return {"stopped": "blocked", "step": "calendar", "reason": out.reason}
    return {"stopped": "calendar_rejected", "niche": niche, "attempts": MAX_ATTEMPTS}


register_executor(ActionType.SET_STRATEGY, apply_niche)
register_executor(ActionType.SET_CALENDAR, apply_calendar)
register_payload_validator(ActionType.SET_STRATEGY, validate_niche_payload)
register_payload_validator(ActionType.SET_CALENDAR, validate_calendar_payload)
register_workflow("strategy_onboarding", strategy_onboarding)
