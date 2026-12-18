# GCCC Contest Dashboard

Real-time contest war-room display + persistent historical database for the Gulf Coast Contest Club.

## Architecture

```
N1MM seats  →  UDP broadcast → [ Pi Collector ]  (LAN, this repo)
                                   ├─ SQLite DB (USB stick)
                                   ├─ FastAPI local API + WebSocket
                                   └─ async mirror → Supabase (cloud)
                                            │
                                [ Kiosk laptop ]           [ Render: remote/review ]
                                fullscreen browser          reads Supabase realtime
                                HDMI → big screen           gated by Supabase Auth
```

## Quick start

See `deploy/README-pi-setup.md` for the full Pi installation guide.

```bash
cd collector
pip install -r requirements.txt
python main.py              # starts UDP listener + web server on :8080
```

Open `http://localhost:8080` for the dashboard, `http://localhost:8080/admin.html` for contest admin.

## Directory layout

```
contest-dashboard/
  collector/
    config.py      §0 verify-first: N1MM field names + all tunable constants
    ingest.py      UDP packet parser (uses config field names throughout)
    db.py          SQLite schema + CRUD (WAL mode)
    mirror.py      Async Supabase mirror with retry queue (also drains gcal_* ops)
    gcal.py        Google Calendar push — writes contests to the public GCCC calendar
    api.py         FastAPI routes + WebSocket broadcaster
    main.py        Entrypoint: asyncio UDP + uvicorn in one loop
    requirements.txt
  frontend/
    index.html     War-room + leaderboard dashboard (auto-rotates)
    admin.html     Contest lifecycle + station setup
    style.css      GCCC theme (matches main site tokens)
    dashboard.js   WebSocket client + data-source abstraction
    admin.js       Admin API calls
  schema/
    supabase.sql   Postgres schema for Supabase (with RLS + realtime)
  deploy/
    gccc-collector.service   systemd service for the Pi
    README-pi-setup.md       Full Pi + kiosk + N1MM setup guide
```

## Phase status

- [x] **Phase 1 (MVP):** Collector (ingest + dedupe + edit/delete) + in-room war-room + leaderboard + admin
- [ ] Phase 2: Historical review + Supabase mirror + Render deployment
- [ ] Phase 3: Gated remote view (Supabase Auth)
- [ ] Phase 4: Feed stats onto the public GCCC website

## Google Calendar push (public calendar sync)

`calendar.html` on the public site **reads** the GCCC Google Calendar
(`gulfcoastcontestclub@gmail.com`) with a browser API key. `gcal.py` does the
**write** half: creating, editing, or deleting a contest in the admin creates,
updates, or removes a matching calendar event, so the dashboard is the one place
to add a contest and the public calendar follows.

It rides the same durable `mirror_queue` as the Supabase mirror (a contest write
enqueues a `gcal_upsert` / `gcal_delete` row in the same transaction), so an
offline Pi still pushes the event once it's back. The event id is derived from
the contest id (`gcccontest<ID>`), so pushes are idempotent and no schema change
is needed. Only contests with a `start_utc` land on the calendar; one without
dates is skipped until an edit adds them.

**One-time setup (stays off until done):**

1. Share the GCCC calendar with the service account's `client_email`
   (reuse the Balance/tava-hub one), permission **Make changes to events**.
2. Put the service account JSON key on the Pi at `/home/pi/gccc-gcal-sa.json`
   (or edit `GCAL_SA_JSON` in the service file).
3. Confirm `GCAL_CALENDAR_ID` / `GCAL_SA_JSON` in `deploy/gccc-collector.service`,
   then `git pull`, `pip install -r requirements.txt` (adds `google-auth`), and
   `sudo systemctl restart gccc-collector`.

Leaving `GCAL_SA_JSON` pointing at a missing file keeps the push disabled —
`gcal_*` rows simply wait in the queue, exactly like the Supabase mirror does
when its URL is blank.

## §0 Verify-first checklist (before first live use)

- [ ] Capture a real N1MM ContactInfo packet; confirm XML field names match `collector/config.py → N1MM_FIELDS`
- [ ] Verify `isoriginal` / `netbiosname` behavior across multi-seat setup (single vs subnet-broadcast dedupe)
- [ ] Confirm `band` field format (numeric MHz string vs label string)
- [ ] Test `ContactReplace` and `ContactDelete` packets are received and handled correctly
