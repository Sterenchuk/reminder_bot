import asyncio
import json
from datetime import timedelta

import httpx
import pytest

from app import calendar_sync
from app.calendar_sync import CalendarSync, Incomplete
from tests.conftest import NOW
from tests.test_assistant import FakeTelegram, make_settings

CAL = dict(calendar_url="http://cal/Oleksandr/", calendar_user="Oleksandr", calendar_password="pw", calendar_chat_id=1)


def ics(*lines, uid="phone-1"):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//t//EN", "BEGIN:VEVENT", f"UID:{uid}",
                        "DTSTAMP:20261001T000000Z", *lines, "END:VEVENT", "END:VCALENDAR", ""])


class Radicale:
    """One calendar for the user, one for the assistant, and an address book."""

    def __init__(self, main=(), assistant=(), status=207, has_assistant=True, answer=None):
        self.main, self.assistant, self.status, self.has_assistant = main, assistant, status, has_assistant
        self.answer, self.posted = answer or {"results": [], "lines": []}, []

    def __call__(self, request):
        if request.url.host == "n8n":
            assert request.url.path == "/webhook/calendar"
            self.posted.append(json.loads(request.content))
            return httpx.Response(200, json=self.answer)
        ns = 'xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:R="urn:ietf:params:xml:ns:carddav"'
        prop = "<response><href>{}</href><propstat><prop>{}</prop></propstat></response>"
        if request.method == "PROPFIND":
            kinds = {"/Oleksandr/": "", "/Oleksandr/main/": "<C:calendar/>", "/Oleksandr/people/": "<R:addressbook/>"}
            if self.has_assistant:
                kinds["/Oleksandr/assistant/"] = "<C:calendar/>"
            body = "".join(prop.format(h, f"<resourcetype>{k}</resourcetype>") for h, k in kinds.items())
        else:
            items = {"/Oleksandr/main/": self.main, "/Oleksandr/assistant/": self.assistant}[request.url.path]
            if b"prop-filter" in request.content:
                items = [i for i in items if "@assistant" in i]
            body = "".join(prop.format("/x.ics", f"<C:calendar-data>{i}</C:calendar-data>") for i in items)
        return httpx.Response(self.status, text=f"<multistatus {ns}>{body}</multistatus>")


def rounds(path, server, *times, tg=None):
    settings = make_settings(path, inbox_url="http://n8n/webhook/inbox", **CAL)

    async def go():
        sync = CalendarSync(settings, transport=httpx.MockTransport(server))
        out = [await sync.run(tg or FakeTelegram(), t) for t in times]
        await sync.aclose()
        return out

    return asyncio.run(go())


def test_reads_repeats_all_day_and_local_times(path):
    server = Radicale(main=[
        ics("DTSTART;TZID=Europe/Vienna:20260904T080000", "RRULE:FREQ=WEEKLY", "SUMMARY:Gym", uid="gym"),
        ics("DTSTART;VALUE=DATE:20261025", "DTEND;VALUE=DATE:20261026", "SUMMARY:Holiday", uid="holiday"),
        ics("DTSTART:20270501T080000Z", "SUMMARY:Far away", uid="far"),
        ics("DTSTART:20261024T080000Z", "STATUS:CANCELLED", "SUMMARY:Off", uid="off"),
        "garbage",
    ])
    rounds(path, server, NOW)
    events = server.posted[0]["events"]
    assert [e["start"] for e in events if e["uid"] == "gym"] == [
        "20261030T070000Z", "20261106T070000Z", "20261113T070000Z", "20261120T070000Z"]  # after the clock change
    holiday = next(e for e in events if e["uid"] == "holiday")
    assert (holiday["start"], holiday["all_day"], holiday["start_at"]) == ("20261025", True, "2026-10-24T22:00:00Z")
    assert {e["uid"] for e in events} == {"gym", "holiday"}


def test_assistant_events_are_read_at_any_date(path):
    server = Radicale(assistant=[ics("DTSTART:20270501T080000Z", "SUMMARY:Exam", uid="todo-7@assistant")])
    rounds(path, server, NOW)
    assert server.posted[0]["events"] == []
    assert [(e["uid"], e["start"], e["title"]) for e in server.posted[0]["linked"]] == [
        ("todo-7@assistant", "20270501T080000Z", "Exam")]


@pytest.mark.parametrize("server", [Radicale(status=401), Radicale(status=500), Radicale(has_assistant=False)])
def test_an_incomplete_reading_is_never_sent(path, server):
    with pytest.raises(Incomplete):
        rounds(path, server, NOW)
    assert server.posted == []


def test_an_unreadable_assistant_event_stops_the_sync(path):
    server = Radicale(assistant=["garbage todo-7@assistant"])
    with pytest.raises(Exception):
        rounds(path, server, NOW)
    assert server.posted == []


def test_unchanged_calendar_is_sent_again_only_after_a_while(path):
    server = Radicale(main=[ics("DTSTART:20261024T080000Z", "SUMMARY:A")])
    later = [NOW + timedelta(minutes=m) for m in (0, 5, 10, 15)]
    assert rounds(path, server, *later) == [True, False, False, True]


def test_changes_are_reported_to_the_chat_they_belong_to(path):
    tg = FakeTelegram()
    answer = {"results": [{"chat_id": "1"}, {"chat_id": "1"}, {"chat_id": "666"}], "lines": ["Dropped: a", "", "Dropped: b"]}
    rounds(path, Radicale(answer=answer), NOW, tg=tg)
    assert tg.sent == [(1, "📅 Dropped: a")]


def test_needs_the_assistant(path):
    assert make_settings(path, **CAL).calendar_enabled
    assert not make_settings(path, inbox_key="", **CAL).calendar_enabled
