"""
Google Calendar push for the public GCCC calendar (gulfcoastcontestclub@gmail.com).

Why this exists
---------------
calendar.html on the public site READS this Google Calendar with a browser API
key (read-only). Contests created in the dashboard never appeared there because
nothing WROTE to it. This module does the write half: when a contest is created,
edited, or deleted in the admin, a matching Google Calendar event is created,
updated, or removed — so the dashboard is the single place Joe adds a contest and
the public calendar follows.

How it runs
-----------
It rides the SAME durable mirror_queue the Supabase mirror uses (see mirror.py).
A contest write enqueues a `gcal_upsert` / `gcal_delete` row in the same SQLite
transaction, and the drain worker pushes it with retry/back-off. So if the Pi is
offline when a contest is added, the calendar event still lands once it's back.

Auth
----
Reuses the Balance/tava-hub Google service account. One-time setup (Joe):
  1. Share the GCCC calendar (gulfcoastcontestclub@gmail.com) with the service
     account's client_email, permission "Make changes to events".
  2. Put the service account JSON key on the Pi, e.g. /home/pi/gccc-gcal-sa.json
  3. Set GCAL_SA_JSON (that path) and GCAL_CALENDAR_ID in the systemd service.
Until the JSON file is present, is_configured() is False and gcal rows wait in
the queue (never dropped) — exactly like the Supabase mirror when its URL is blank.

Event identity
--------------
The Calendar event id is derived from the contest id: "gcccontest<ID>". It's a
valid base32hex id (chars a-v and 0-9), unique per calendar, so create/edit/delete
are idempotent and we don't need to store the returned event id on the contest row
(no schema change). Supabase contest ids already match the Pi's, so this id is
stable for the life of the contest.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta

from config import GCAL_SA_JSON, GCAL_CALENDAR_ID

log = logging.getLogger(__name__)

_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
_API = "https://www.googleapis.com/calendar/v3/calendars"

_creds = None  # cached google-auth service-account credentials


def is_configured() -> bool:
    """True only when a calendar id is set AND the key file actually exists.
    Keeps gcal rows queued (not failed) until Joe drops the key on the Pi."""
    return bool(GCAL_CALENDAR_ID) and bool(GCAL_SA_JSON) and os.path.isfile(GCAL_SA_JSON)


def event_id_for(contest_id: int) -> str:
    return f"gcccontest{int(contest_id)}"


def event_cal_id(event_id: int) -> str:
    """Calendar event id for a non-contest event (own namespace, base32hex-valid)."""
    return f"gccevent{int(event_id)}"


# ── Time handling ───────────────────────────────────────────────────────────

def _parse(dt_str: str):
    """Parse the dashboard's stored UTC strings. Accepts 'YYYY-MM-DD',
    'YYYY-MM-DDTHH:MM', 'YYYY-MM-DD HH:MM[:SS]', optional trailing 'Z'."""
    s = (dt_str or "").strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1]
    if not s:
        return None, False
    date_only = "T" not in s
    core = s if date_only else s
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(core, fmt), date_only
        except ValueError:
            continue
    return None, False


def _event_times(start_utc: str, end_utc: str) -> dict | None:
    """Return the Google Calendar start/end blocks, or None if there's no
    usable start (can't place an undated contest on a calendar)."""
    start_dt, start_date_only = _parse(start_utc)
    if start_dt is None:
        return None
    end_dt, end_date_only = _parse(end_utc)

    # All-day when the start carries no time of day.
    if start_date_only:
        end_date = (end_dt.date() if end_dt else start_dt.date())
        # Calendar all-day end date is exclusive — add a day so it shows inclusively.
        end_excl = end_date + timedelta(days=1)
        return {
            "start": {"date": start_dt.date().isoformat()},
            "end":   {"date": end_excl.isoformat()},
        }

    # Timed event. Default to a 24h window when no end is given.
    if end_dt is None or end_date_only:
        end_dt = start_dt + timedelta(hours=24)
    return {
        "start": {"dateTime": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "timeZone": "UTC"},
        "end":   {"dateTime": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "timeZone": "UTC"},
    }


def _build_body(payload: dict) -> dict | None:
    times = _event_times(payload.get("start_utc"), payload.get("end_utc"))
    if times is None:
        return None
    desc_bits = []
    if payload.get("contest_type"):
        desc_bits.append(str(payload["contest_type"]))
    if payload.get("location"):
        desc_bits.append(f"Location: {payload['location']}")
    if payload.get("notes"):
        desc_bits.append(str(payload["notes"]))
    desc_bits.append("Added automatically by the GCCC contest dashboard.")
    ext = {"private": {"gccc_contest_id": str(payload["contest_id"])}}
    body = {
        "id": event_id_for(payload["contest_id"]),
        "summary": payload.get("name") or "Contest",
        "description": "\n\n".join(desc_bits),
        "extendedProperties": ext,
        "source": {"title": "GCCC Contest Dashboard", "url": "https://contest.tavaone.com/"},
    }
    # "GCCC participating" — paint the event red (colorId 11 = Tomato) so it reads
    # as red in anyone's subscribed calendar, and flag it in a shared property so
    # the public calendar.html can show the red "GCCC Participating" pill. Omitting
    # these when not participating clears them (gcal pushes a full event body).
    if payload.get("participating"):
        body["colorId"] = "11"
        ext["shared"] = {"gccc_participating": "1"}
    if payload.get("location"):
        body["location"] = str(payload["location"])
    body.update(times)
    return body


def _build_event_body(payload: dict) -> dict | None:
    """Body for a non-contest calendar event (club meeting, Field Day, etc.)."""
    times = _event_times(payload.get("start_utc"), payload.get("end_utc"))
    if times is None:
        return None
    desc_bits = []
    if payload.get("notes"):
        desc_bits.append(str(payload["notes"]))
    if payload.get("location"):
        desc_bits.append(f"Location: {payload['location']}")
    desc_bits.append("Added automatically by the GCCC contest dashboard.")
    ext = {"private": {"gccc_event_id": str(payload["event_id"])}}
    body = {
        "id": event_cal_id(payload["event_id"]),
        "summary": payload.get("title") or "GCCC Event",
        "description": "\n\n".join(desc_bits),
        "extendedProperties": ext,
        "source": {"title": "GCCC Contest Dashboard", "url": "https://contest.tavaone.com/"},
    }
    # Featured on the home page → same red signal as a participating contest.
    if payload.get("participating"):
        body["colorId"] = "11"
        ext["shared"] = {"gccc_participating": "1", "gccc_kind": "event"}
    if payload.get("location"):
        body["location"] = str(payload["location"])
    body.update(times)
    return body


# ── Auth + HTTP (sync; run off the event loop) ──────────────────────────────

def _token() -> str:
    global _creds
    from google.oauth2 import service_account          # lazy import
    from google.auth.transport.requests import Request
    if _creds is None:
        _creds = service_account.Credentials.from_service_account_file(
            GCAL_SA_JSON, scopes=_SCOPES
        )
    if not _creds.valid:
        _creds.refresh(Request())
    return _creds.token


def _sync_push(op: str, payload: dict) -> None:
    import httpx  # already present (supabase dependency)

    cal = GCAL_CALENDAR_ID  # httpx quotes the path segment
    headers = {"Authorization": f"Bearer {_token()}"}

    # Which calendar event id + body builder depending on the op's object.
    if op in ("gcal_event_upsert", "gcal_event_delete"):
        eid = event_cal_id(payload["event_id"])
        build = _build_event_body
        label = "event %s" % payload.get("event_id")
    else:
        eid = event_id_for(payload["contest_id"])
        build = _build_body
        label = "contest %s" % payload.get("contest_id")

    with httpx.Client(timeout=20) as http:
        if op in ("gcal_delete", "gcal_event_delete"):
            r = http.delete(f"{_API}/{cal}/events/{eid}", headers=headers)
            # 404/410 = already gone; treat as success.
            if r.status_code not in (200, 204, 404, 410):
                raise RuntimeError(f"gcal delete {r.status_code}: {r.text[:300]}")
            return

        # upsert (gcal_upsert / gcal_event_upsert)
        body = build(payload)
        if body is None:
            # No start date yet — nothing to place. Ack so it leaves the queue;
            # a later edit that adds dates will enqueue a fresh upsert.
            log.info("gcal: %s has no start_utc, skipping calendar push", label)
            return
        # Insert with our fixed id; if it already exists (409) fall back to update.
        r = http.post(f"{_API}/{cal}/events", headers=headers, json=body)
        if r.status_code == 409:
            r = http.put(f"{_API}/{cal}/events/{eid}", headers=headers, json=body)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"gcal upsert {r.status_code}: {r.text[:300]}")


async def push(op: str, payload: dict) -> None:
    """Async entry point used by the drain worker. All google-auth + HTTP work
    happens in a thread so it never blocks the UDP/WebSocket event loop."""
    await asyncio.to_thread(_sync_push, op, payload)
