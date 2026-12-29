"""Reads Radicale (CalDAV) and hands the result to the assistant (n8n).

The bot does this because n8n's HTTP node cannot send PROPFIND and REPORT. It only
reads and passes on; what a change means is decided in Postgres (sync_calendar).

A missing event drops its todo, so a reading is all or nothing: any error, or no
"assistant" calendar, and nothing is sent.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx
import icalendar
import recurring_ical_events

from .schedule import UTC, to_iso

log = logging.getLogger("calendar")

DAYS = 30
EVERY = 300  # seconds
RESEND = timedelta(minutes=15)  # also when nothing changed, so lost writes get repaired
LINKED = "@assistant"  # end of the UID of every event the assistant made

_D, _C = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
_KEY = "%Y%m%dT%H%M%SZ"

_PROPFIND = """<?xml version="1.0"?>
<D:propfind xmlns:D="DAV:"><D:prop><D:resourcetype/></D:prop></D:propfind>"""

_REPORT = """<?xml version="1.0"?>
<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
<D:prop><C:calendar-data/></D:prop>
<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">
{}
</C:comp-filter></C:comp-filter></C:filter></C:calendar-query>"""
_IN_WINDOW = '<C:time-range start="{}" end="{}"/>'
_IS_LINKED = f'<C:prop-filter name="UID"><C:text-match>{LINKED}</C:text-match></C:prop-filter>'


class Incomplete(Exception):
    """Radicale answered, but not with everything we need."""


def _event(e, tz) -> dict:
    start = e["DTSTART"].dt
    all_day = not isinstance(start, datetime)
    if all_day:
        key = start.strftime("%Y%m%d")
        start = datetime.combine(start, datetime.min.time(), tzinfo=tz)
    else:
        if start.tzinfo is None:  # no zone means local time
            start = start.replace(tzinfo=tz)
        key = start.astimezone(UTC).strftime(_KEY)
    return {
        "uid": str(e["UID"]),
        "start": key,
        "start_at": to_iso(start),
        "all_day": all_day,
        "title": " ".join(str(e.get("SUMMARY", "")).split()),
    }


def _occurrences(ics: str, now: datetime, tz) -> list[dict]:
    """One calendar object -> its occurrences in the window, repeats included."""
    local = now.astimezone(tz)
    found = recurring_ical_events.of(icalendar.Calendar.from_ical(ics)).between(local, local + timedelta(days=DAYS))
    events = [_event(e, tz) for e in found if str(e.get("STATUS", "")).upper() != "CANCELLED"]
    return [{**e, "title": e["title"] or "(no title)"} for e in events]


def _linked(ics: str, tz) -> list[dict]:
    masters = [e for e in icalendar.Calendar.from_ical(ics).walk("VEVENT") if "RECURRENCE-ID" not in e]
    return [_event(e, tz) for e in masters if str(e["UID"]).endswith(LINKED)]


async def read(http, settings, now: datetime) -> dict:
    """Everything sync_calendar needs, from all calendars of the user."""
    auth = httpx.BasicAuth(settings.calendar_user, settings.calendar_password)
    base = httpx.URL(settings.calendar_url)

    async def dav(method, url, body):
        r = await http.request(method, url, content=body, auth=auth,
                               headers={"Depth": "1", "Content-Type": "application/xml"})
        if r.status_code != 207:
            raise Incomplete(f"{method}: HTTP {r.status_code}")
        return ElementTree.fromstring(r.content)

    async def query(url, condition):
        tree = await dav("REPORT", url, _REPORT.format(condition))
        return [data.text or "" for data in tree.iter(f"{_C}calendar-data")]

    listing = await dav("PROPFIND", base, _PROPFIND)
    calendars = [
        base.join(urlsplit(r.findtext(f"{_D}href")).path)  # path only: the password stays on this host
        for r in listing.iter(f"{_D}response")
        if r.find(f".//{_D}resourcetype/{_C}calendar") is not None
    ]
    if not any(url.path.endswith("/assistant/") for url in calendars):
        raise Incomplete("no assistant calendar")

    # A day of slack for all-day events, which have no zone. _occurrences cuts exactly.
    window = _IN_WINDOW.format((now - timedelta(days=1)).strftime(_KEY), (now + timedelta(days=DAYS + 1)).strftime(_KEY))
    events, linked = [], []
    for url in calendars:
        for ics in await query(url, window):
            try:
                events += _occurrences(ics, now, settings.tz)
            except Exception as exc:  # somebody's odd event must not stop the sync
                log.warning("skipped an unreadable event: %s", type(exc).__name__)
        for ics in await query(url, _IS_LINKED):
            linked += _linked(ics, settings.tz)  # must be readable, or its todo would be dropped
    order = lambda e: (e["start_at"], e["uid"])
    return {"events": sorted(events, key=order), "linked": sorted(linked, key=order)}


class CalendarSync:
    def __init__(self, settings, transport=None):
        self._s = settings
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), transport=transport)
        self._last, self._sent_at = None, None

    async def run(self, tg, now: datetime) -> bool:
        """One round. Returns whether the assistant was called."""
        reading = await read(self._http, self._s, now)
        if reading == self._last and now - self._sent_at < RESEND:
            return False
        r = await self._http.post(
            self._s.calendar_sync_url,
            headers={"Authorization": f"Bearer {self._s.inbox_key}"},
            json={"chat_id": self._s.calendar_chat_id, "read_at": to_iso(now), **reading},
        )
        r.raise_for_status()
        self._last, self._sent_at = reading, now
        # Say what changed, each chat only about its own todos.
        news: dict[int, list[str]] = {}
        body = r.json()
        for result, line in zip(body["results"], body["lines"]):
            if line and int(result["chat_id"]) in self._s.allowed_chat_ids:
                news.setdefault(int(result["chat_id"]), []).append(line)
        for chat_id, lines in news.items():
            await tg.send_message(chat_id, "📅 " + "\n".join(lines)[:4000])
        return True

    async def aclose(self) -> None:
        await self._http.aclose()


async def calendar_loop(tg, sync, utcnow, stats) -> None:
    while True:
        try:
            await sync.run(tg, utcnow())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # may contain URLs or event text: log the type only
            stats["errors"] += 1
            log.warning("calendar sync failed: %s", exc if isinstance(exc, Incomplete) else type(exc).__name__)
        await asyncio.sleep(EVERY)
