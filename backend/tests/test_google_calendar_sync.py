import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.auth import google
from app.auth.security import decrypt_secret, encrypt_secret
from app.db import models as m
from app.db.repo import WorkspaceRepo
from app.integrations import google_calendar
from app.workflows import google_calendar_flow
from tests.conftest import make_client_for, make_user, new_workspace


class FakeCalendarClient:
    def __init__(self):
        self.calls: list[dict] = []

    def upsert_event(
        self,
        access_token: str,
        *,
        title: str,
        description: str,
        scheduled_for: datetime,
        duration_minutes: int = 60,
        existing_event_id=None,
        calendar_id: str = "primary",
    ):
        self.calls.append(
            {
                "access_token": access_token,
                "title": title,
                "description": description,
                "scheduled_for": scheduled_for,
                "duration_minutes": duration_minutes,
                "existing_event_id": existing_event_id,
                "calendar_id": calendar_id,
            }
        )
        action = "updated" if existing_event_id else "created"
        event_id = existing_event_id or f"gcal_{len(self.calls)}"
        return google_calendar.SyncedEvent(
            event_id=event_id,
            html_link=f"https://calendar.google.com/event?eid={event_id}",
            action=action,
        )


def _connect_workspace(db, wid: str, *, expired: bool = False, refresh_token: str = "ref-1"):
    ws = db.get(m.Workspace, uuid.UUID(wid))
    delta = timedelta(minutes=-5) if expired else timedelta(hours=1)
    ws.google_calendar_token = encrypt_secret(
        {
            "access_token": "tok-old" if expired else "tok-live",
            "refresh_token": refresh_token,
            "expires_at": (datetime.now(timezone.utc) + delta).isoformat(),
            "calendar_id": "primary",
        }
    )
    ws.google_calendar_email = "creator@example.com"
    db.commit()


def _seed_calendar_items(db, wid: str) -> list[m.CalendarItem]:
    repo = WorkspaceRepo(db, m.CalendarItem, uuid.UUID(wid))
    base = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
    a = repo.add(
        idea_json={"title": "Phishing Link Breakdown", "hook": "What happens in 3 seconds", "format": "story", "keywords": ["phishing"]},
        scheduled_for=base,
        status="planned",
    )
    b = repo.add(
        idea_json={"title": "Holiday Scam Traps", "hook": "Stay safe this December", "format": "listicle", "keywords": ["scams"]},
        scheduled_for=base + timedelta(days=3),
        status="planned",
    )
    db.commit()
    return [a, b]


def test_encrypt_decrypt_roundtrip():
    raw = {"access_token": "abc", "refresh_token": "xyz"}
    enc = encrypt_secret(raw)
    assert "abc" not in enc
    assert decrypt_secret(enc) == raw


def test_google_calendar_oauth_connect_status_and_disconnect(client, db, monkeypatch):
    wid, _ = new_workspace(client, db, "medium")

    monkeypatch.setattr(google, "oauth_configured", lambda: True)
    monkeypatch.setattr(
        google,
        "exchange_calendar_code",
        lambda code: google.GoogleCalendarTokens(
            access_token="access-123",
            refresh_token="refresh-456",
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            email="owner@gmail.com",
        ),
    )

    st = client.get(f"/workspaces/{wid}/calendar/google/status").json()
    assert st == {"connected": False, "email": None, "oauth_configured": True}

    start = client.get(f"/auth/google/calendar/connect?workspace_id={wid}", follow_redirects=False)
    assert start.status_code == 307
    assert "calendar.events" in start.headers["location"]
    state = start.cookies["oauth_state"]

    cb = client.get(f"/auth/google/callback?code=ok&state={state}", follow_redirects=False)
    assert cb.status_code == 307
    assert "gcal=connected" in cb.headers["location"]

    # Token is encrypted in DB and never leaked in WorkspaceOut.
    ws_json = client.get(f"/workspaces/{wid}").json()
    assert "google_calendar_token" not in ws_json
    st2 = client.get(f"/workspaces/{wid}/calendar/google/status").json()
    assert st2 == {"connected": True, "email": "owner@gmail.com", "oauth_configured": True}

    assert client.delete(f"/workspaces/{wid}/calendar/google").status_code == 204
    assert client.get(f"/workspaces/{wid}/calendar/google/status").json()["connected"] is False


def test_low_autonomy_escalates_then_syncs_on_approval(client, db, worker, monkeypatch):
    fake = FakeCalendarClient()
    monkeypatch.setattr(google_calendar_flow, "get_calendar_client", lambda: fake)
    wid, _ = new_workspace(client, db, "low")
    _connect_workspace(db, wid)
    _seed_calendar_items(db, wid)

    r = client.post(f"/workspaces/{wid}/runs", json={"workflow": "sync_google_calendar"})
    assert r.status_code == 201
    rid = r.json()["id"]
    assert client.get(f"/workspaces/{wid}/runs/{rid}").json()["status"] == "waiting_approval"
    assert fake.calls == []  # nothing sent to Google Calendar yet

    [ap] = client.get(f"/workspaces/{wid}/approvals?status=pending").json()
    assert ap["action"]["type"] == "sync_google_calendar"
    assert len(ap["payload"]["events"]) == 2

    # Admin edits title before approving.
    edited = {
        "events": [
            {**ap["payload"]["events"][0], "title": "Edited Title"},
            ap["payload"]["events"][1],
        ]
    }
    dec = client.post(
        f"/workspaces/{wid}/approvals/{ap['id']}/decision",
        json={"decision": "approve", "edited_payload": edited},
    )
    assert dec.status_code == 200
    assert client.get(f"/workspaces/{wid}/runs/{rid}").json()["status"] == "succeeded"
    assert [c["title"] for c in fake.calls] == ["Edited Title", "Holiday Scam Traps"]

    items = client.get(f"/workspaces/{wid}/calendar").json()
    assert all(i["idea_json"].get("google_calendar_event_id") for i in items)
    assert all(i["idea_json"].get("google_calendar_html_link") for i in items)


@pytest.mark.parametrize("level", ["medium", "high"])
def test_medium_and_high_autonomy_sync_immediately_and_resync_updates(client, db, worker, monkeypatch, level):
    fake = FakeCalendarClient()
    monkeypatch.setattr(google_calendar_flow, "get_calendar_client", lambda: fake)
    wid, _ = new_workspace(client, db, level)
    _connect_workspace(db, wid)
    items = _seed_calendar_items(db, wid)

    # First click: creates 2 events immediately (no approval required).
    r1 = client.post(f"/workspaces/{wid}/runs", json={"workflow": "sync_google_calendar"})
    assert r1.status_code == 201
    assert client.get(f"/workspaces/{wid}/runs/{r1.json()['id']}").json()["status"] == "succeeded"
    assert client.get(f"/workspaces/{wid}/approvals?status=pending").json() == []
    assert len(fake.calls) == 2 and all(c["existing_event_id"] is None for c in fake.calls)

    # Second click on a single item: updates existing event idempotently.
    r2 = client.post(
        f"/workspaces/{wid}/runs",
        json={"workflow": "sync_google_calendar", "params": {"calendar_item_ids": [str(items[0].id)]}},
    )
    assert r2.status_code == 201
    assert client.get(f"/workspaces/{wid}/runs/{r2.json()['id']}").json()["status"] == "succeeded"
    assert len(fake.calls) == 3
    assert fake.calls[2]["existing_event_id"] == "gcal_1"


def test_sync_refreshes_expired_access_token_and_fails_if_disconnected(client, db, worker, monkeypatch):
    fake = FakeCalendarClient()
    monkeypatch.setattr(google_calendar_flow, "get_calendar_client", lambda: fake)
    monkeypatch.setattr(
        google,
        "refresh_access_token",
        lambda rt: ("tok-refreshed", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()),
    )

    wid, _ = new_workspace(client, db, "medium")
    _seed_calendar_items(db, wid)

    # Disconnected fails clearly.
    r_fail = client.post(f"/workspaces/{wid}/runs", json={"workflow": "sync_google_calendar"})
    run_fail = client.get(f"/workspaces/{wid}/runs/{r_fail.json()['id']}").json()
    assert run_fail["status"] == "failed" and "not connected" in run_fail["error"].lower()

    # Connected with expired token auto-refreshes before calling Google Calendar.
    _connect_workspace(db, wid, expired=True)
    r_ok = client.post(f"/workspaces/{wid}/runs", json={"workflow": "sync_google_calendar"})
    assert client.get(f"/workspaces/{wid}/runs/{r_ok.json()['id']}").json()["status"] == "succeeded"
    assert fake.calls[0]["access_token"] == "tok-refreshed"


def test_only_owners_can_connect_or_disconnect_google_calendar(client, engine, db, monkeypatch):
    monkeypatch.setattr(google, "oauth_configured", lambda: True)
    wid, _ = new_workspace(client, db, "medium")
    token = client.post(f"/workspaces/{wid}/invitations", json={"email": "ed@x.co"}).json()["token"]
    ed = make_client_for(engine, make_user(db, "ed@x.co"))
    ed.post("/invitations/accept", json={"token": token})

    assert ed.get(f"/auth/google/calendar/connect?workspace_id={wid}").status_code == 403
    assert ed.delete(f"/workspaces/{wid}/calendar/google").status_code == 403
