import asyncio
import json
from datetime import timedelta

import httpx

from app import assistant, db
from app.assistant import AssistantClient, handle_next
from app.config import Settings
from app.worker import process_update
from tests.conftest import NOW, VIENNA


def make_settings(path, **kw):
    base = dict(inbox_url="http://n8n/inbox", inbox_key="ik", whisper_url="http://w/stt", whisper_key="wk")
    return Settings(bot_token="t", allowed_chat_ids=frozenset({1}), db_path=path, tz=VIENNA,
                    tick_seconds=15, enable_bot=True, **{**base, **kw})


class FakeTelegram:
    def __init__(self):
        self.sent, self.downloads = [], 0

    async def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))

    async def send_typing(self, chat_id):
        pass

    async def download(self, file_id):
        self.downloads += 1
        return b"OggS"


class Services:
    """Stands in for n8n and Whisper."""

    def __init__(self, inbox=200, heard="купити хліб"):
        self.inbox, self.heard, self.asked, self.stt = inbox, heard, [], []

    def __call__(self, request):
        if request.url.host == "w":
            self.stt.append(request)
            return httpx.Response(200, json={"text": self.heard})
        self.asked.append(request)
        return httpx.Response(self.inbox, json={"reply": "Додано"})


def run(path, services, *updates, now=NOW, settings=None):
    """Feed updates through the poller, then let the queue run dry."""
    settings = settings or make_settings(path)
    tg = FakeTelegram()

    async def go():
        client = AssistantClient(settings, transport=httpx.MockTransport(services))
        for i, msg in enumerate(updates, 1):
            reply = await process_update(tg, settings, {"update_id": i, "message": {"chat": {"id": 1}, **msg}}, now,
                                         transport=httpx.MockTransport(services))
            if reply:
                await tg.send_message(*reply)
        while await handle_next(tg, client, settings, now):
            pass
        await client.aclose()

    asyncio.run(go())
    return tg


def test_text_goes_to_the_inbox_and_the_reply_comes_back(path):
    s = Services()
    tg = run(path, s, {"text": "купити хліб завтра"})
    assert tg.sent == [(1, "Додано")]
    assert s.asked[0].headers["authorization"] == "Bearer ik"
    assert httpx.Response(200, content=s.asked[0].content).json() == {
        "chat_id": 1, "text": "купити хліб завтра", "message_id": "tg:1"}
    assert db.next_queued(path) is None


def test_voice_is_transcribed_first(path):
    s = Services()
    tg = run(path, s, {"voice": {"file_id": "f", "duration": 3}}, settings=make_settings(path, whisper_language="uk"))
    assert tg.sent == [(1, "🎤 купити хліб\n\nДодано")]
    assert s.stt[0].headers["authorization"] == "Bearer wk"
    assert b'name="language"' in s.stt[0].content and b'filename="voice.ogg"' in s.stt[0].content


def test_commands_stay_in_the_bot(path):
    s = Services()
    tg = run(path, s, {"text": "/add 08:30 Vitamins"}, {"text": "/help"})
    assert s.asked == [] and tg.sent[0][1].startswith("Saved r1")
    assert tg.sent[1][1] == assistant.HELP


def test_without_settings_the_bot_behaves_as_before(path):
    s = Services()
    tg = run(path, s, {"text": "hello"}, {"voice": {"file_id": "f", "duration": 3}},
             settings=make_settings(path, inbox_key=""))
    assert tg.sent == [(1, "Unknown command. Try /help")] and s.asked == []


def test_strangers_are_ignored(path):
    s = Services()
    tg = run(path, s, {"chat": {"id": 666}, "text": "add spam"}, {"chat": {"id": 666}, "voice": {"file_id": "f"}})
    assert tg.sent == [] and s.asked == []


def test_outage_keeps_the_message_and_retries_without_whisper(path):
    down = Services(inbox=503)
    tg = run(path, down, {"voice": {"file_id": "f", "duration": 3}}, {"text": "second"})
    assert len(down.asked) == 1  # the second message waits its turn
    assert "kept your message" in tg.sent[0][1] and len(tg.sent) == 1

    up = Services()
    assert run(path, up).sent == []  # not due yet
    tg = run(path, up, now=NOW + timedelta(seconds=31))
    assert [t for _, t in tg.sent] == ["🎤 купити хліб\n\nДодано", "Додано"]
    assert up.stt == [] and tg.downloads == 0


def test_gives_up_and_hands_the_text_back(path):
    now = NOW
    for _ in range(assistant.MAX_ATTEMPTS):
        tg = run(path, Services(inbox=500), *([{"text": "купити сир"}] if now == NOW else []), now=now)
        now += timedelta(minutes=11)
    assert "купити сир" in tg.sent[-1][1] and db.next_queued(path) is None


def test_rejected_message_is_not_retried(path):
    tg = run(path, Services(inbox=400), {"text": "x"})
    assert "could not handle" in tg.sent[0][1] and db.next_queued(path) is None


def test_silence_and_long_voice(path):
    s = Services(heard="")
    tg = run(path, s, {"voice": {"file_id": "f", "duration": 3}}, {"voice": {"file_id": "f", "duration": 999}})
    assert s.asked == [] and len(tg.sent) == 2


def test_replayed_update_is_queued_once(path):
    settings = make_settings(path)
    for _ in range(2):
        assistant.accept(settings, 7, {"chat": {"id": 1}, "text": "a"}, NOW)
    db.delete_queued(path, 7)
    assert db.next_queued(path) is None


class Answers(Services):
    def __init__(self, reply="ok", results=(), lines=(), **kw):
        super().__init__(**kw)
        self.answer = {"reply": reply, "results": list(results), "lines": list(lines)}

    def __call__(self, request):
        super().__call__(request)
        return httpx.Response(self.inbox, json=self.answer)

    def bodies(self):
        return [json.loads(r.content) for r in self.asked]


def test_todo_commands_skip_the_model(path):
    s = Answers()
    run(path, s, {"text": "/once 14:30 Call"}, {"text": "/done 12"}, {"text": "/del #12"}, {"text": "/high 12"},
        {"text": "/snooze 12 1h30m"})
    assert [b["actions"][0] for b in s.bodies()] == [
        {"action": "add", "text": "Call", "date": "2026-10-23", "time": "14:30"},
        {"action": "done", "id": 12}, {"action": "drop", "id": 12},
        {"action": "priority", "id": 12, "severity": "high"},
        {"action": "snooze", "id": 12, "date": "2026-10-23", "time": "11:30"}]
    assert s.bodies()[0]["message_id"] == "tg:1"  # a retry is applied once


def test_bad_todo_commands_answer_at_once(path):
    s = Answers()
    tg = run(path, s, {"text": "/done"}, {"text": "/snooze 12 soon"}, {"text": "/once 25:00 x"},
             {"text": "/once 2026-10-01 10:00 x"})
    assert s.asked == [] and len(tg.sent) == 4


def test_r_numbers_are_the_bots_own_reminders(path):
    s = Answers()
    tg = run(path, s, {"text": "/add 08:30 Vitamins"}, {"text": "/snooze r1 1h"}, {"text": "/del r1"})
    assert s.asked == [] and tg.sent[2] == (1, "Deleted r1")


def test_list_shows_todos_and_reminders(path):
    db.add_reminder(path, 1, "Vitamins", "daily", "09:00", "2026-10-24T07:00:00Z")
    s = Answers("☑️ Todos (1)\n#4 bread", [{"result": "list"}], ["x"])
    tg = run(path, s, {"text": "/list"}, {"text": "що в списку?"}, {"text": "/week"})
    assert "#4 bread" in tg.sent[0][1] and "r1 [daily 09:00] Vitamins" in tg.sent[0][1]
    assert [b["text"] for b in s.bodies()] == ["list", "week", "що в списку?"]
    tg = run(path, Answers(inbox=503), {"text": "/list"})
    assert "not answering" in tg.sent[0][1] and "Vitamins" in tg.sent[0][1]


def test_a_repeat_in_free_text_becomes_a_reminder(path):
    line = "The bot itself handles repeating reminders. Send:\n/add 08:00 вітаміни"
    s = Answers(f"Added #5: bread\n{line}", [{"result": "added"}, {"result": "repeat", "repeat": "daily", "time": "08:00", "text": "вітаміни"}],
                ["Added #5: bread", line])
    tg = run(path, s, {"text": "хліб, і щодня о 8 вітаміни"})
    assert tg.sent[0][1].startswith("Added #5: bread\nSaved r1 (daily 08:00): вітаміни")
    assert db.list_reminders(path, 1)[0]["text"] == "вітаміни"


def test_old_queue_table_gets_the_new_column(tmp_path):
    p = str(tmp_path / "old.db")
    with db.connect(p) as conn:
        conn.execute("CREATE TABLE queue (id INTEGER PRIMARY KEY, chat_id INTEGER, text TEXT, file_id TEXT,"
                     " attempts INTEGER NOT NULL DEFAULT 0, next_try TEXT)")
    db.init_db(p)
    db.init_db(p)
    db.queue_message(p, 1, 1, "x", None, "2026-01-01T00:00:00Z", "[]")
    assert db.next_queued(p)["actions"] == "[]"
