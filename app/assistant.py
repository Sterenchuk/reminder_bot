"""Free text and voice: Telegram -> Whisper -> the assistant inbox (n8n).

Messages wait in SQLite until the assistant has answered, so nothing is lost
while the model or the cluster restarts. They are handled one at a time and in
order: "add milk" must land before "milk is done".
"""
import asyncio
import json
import logging
from datetime import timedelta

import httpx

from . import db
from .commands import add_repeating, format_reminders
from .schedule import to_iso

log = logging.getLogger("assistant")

MAX_VOICE_SECONDS = 300
MAX_ATTEMPTS = 10  # with the delays below: gives up after about an hour

HELP = """Write or say it, in Ukrainian or English:
"купити хліб завтра", "bread is done", "move the dentist to Friday 11:30"
"терміново подзвонити в банк": asks every hour until it is done
"в календар: дантист пт 10:00": also goes to the calendar
"щодня о 8 вітаміни": repeats

/list     todos and repeating reminders
/week     calendar, next 7 days
/report   done, missed, pending, next week (comes by itself at 21:00)

/done 12   /del 12   /snooze 12 1h30m   (also 1d, 1w, 1mo)
/high 12   /normal 12   /low 12
/once [YYYY-MM-DD] HH:MM text

Repeating reminders are r1, r2, …
/add HH:MM text        every day
/weekdays HH:MM text   Monday to Friday
/del r1   /snooze r1 20m

Delete, move or rename an event in the calendar and its todo follows."""

VIEWS = {"/list": "list", "/week": "week", "/calendar": "week", "/report": "report", "/recap": "report"}


class Rejected(Exception):
    """The service refused this message, so trying again will not help."""


def _check(response: httpx.Response) -> None:
    # 401/403/404 are setup problems (wrong key, workflow not published): those
    # get fixed while the message waits. Other 4xx mean the message itself is bad.
    if response.status_code in (400, 413, 415, 422):
        raise Rejected(f"HTTP {response.status_code}")
    response.raise_for_status()


class AssistantClient:
    def __init__(self, settings, transport=None, timeout=300):
        self._s = settings
        # The model reads ~22 tokens/s, so an answer can take a minute or more.
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10), transport=transport)

    async def transcribe(self, audio: bytes) -> str:
        data = {"language": self._s.whisper_language} if self._s.whisper_language else {}
        r = await self._http.post(
            self._s.whisper_url,
            headers={"Authorization": f"Bearer {self._s.whisper_key}"},
            files={"file": ("voice.ogg", audio, "audio/ogg")},
            data=data,
        )
        _check(r)
        return (r.json().get("text") or "").strip()

    async def ask(self, chat_id: int, text: str, message_id: str | None = None, actions=None) -> dict:
        r = await self._http.post(
            self._s.inbox_url,
            headers={"Authorization": f"Bearer {self._s.inbox_key}"},
            json={"chat_id": chat_id, "text": text,
                  **({"message_id": message_id} if message_id else {}), **({"actions": actions} if actions else {})},
        )
        _check(r)
        return r.json()

    async def aclose(self) -> None:
        await self._http.aclose()


def finish(settings, chat_id: int, answer: dict, now) -> str:
    """The assistant's answer plus what only this bot knows: repeating reminders."""
    reply = answer["reply"]
    for result, line in zip(answer.get("results", []), answer.get("lines", [])):
        if result["result"] == "repeat" and result["repeat"] in ("daily", "weekdays"):
            saved = add_repeating(settings.db_path, chat_id, result["repeat"], result["time"], result["text"], now, settings.tz)
            reply = reply.replace(line, saved, 1)
        elif result["result"] == "list":
            reply += _repeating(settings, chat_id)
    return reply[:4000]


def _repeating(settings, chat_id: int) -> str:
    lines = format_reminders(db.list_reminders(settings.db_path, chat_id), settings.tz)
    return "\n\n🔁 Reminders\n" + "\n".join(lines) if lines else ""


async def show(settings, chat_id: int, view: str, now, transport=None) -> str:
    """/list, /week, /report: answered without the model, so not queued behind it."""
    client = AssistantClient(settings, transport, timeout=15)
    try:
        return finish(settings, chat_id, await client.ask(chat_id, view), now)
    except Exception as exc:
        log.warning("%s failed: %s", view, type(exc).__name__)
        return "The assistant is not answering right now." + (_repeating(settings, chat_id) if view == "list" else "")
    finally:
        await client.aclose()


def accept(settings, update_id: int, msg: dict, now, actions=None) -> str | None:
    """Queue a message. Returns a reply only if it cannot be queued."""
    chat_id = msg["chat"]["id"]
    voice = msg.get("voice")
    if voice:
        if not settings.voice_enabled:
            return "Voice is not set up yet. Please write it."
        if voice.get("duration", 0) > MAX_VOICE_SECONDS:
            return f"That is too long. Voice messages can be up to {MAX_VOICE_SECONDS // 60} minutes."
        db.queue_message(settings.db_path, update_id, chat_id, None, voice["file_id"], to_iso(now))
    else:
        db.queue_message(settings.db_path, update_id, chat_id, msg["text"], None, to_iso(now),
                         json.dumps(actions) if actions else None)
    return None


async def _typing(tg, chat_id: int) -> None:
    """Telegram shows "typing" for 5 seconds, so repeat it while we work."""
    while True:
        try:
            await tg.send_typing(chat_id)
        except Exception:
            pass  # cosmetic
        await asyncio.sleep(4)


async def _answer(tg, client, settings, row, now) -> str:
    text, heard = row["text"], ""
    if row["file_id"]:
        if text is None:
            text = await client.transcribe(await tg.download(row["file_id"]))
            # Kept, so a retry does not run Whisper again.
            db.set_queued_text(settings.db_path, row["id"], text)
        if not text:
            return "I could not hear any words in that. Please try again."
        heard = f"🎤 {text}\n\n"
    actions = json.loads(row["actions"]) if row["actions"] else None
    answer = await client.ask(row["chat_id"], text, f"tg:{row['id']}", actions)
    return heard + finish(settings, row["chat_id"], answer, now)


async def handle_next(tg, client, settings, now) -> bool:
    """Handle the oldest message if it is due. False if there is nothing to do."""
    path = settings.db_path
    row = db.next_queued(path)
    if row is None or row["next_try"] > to_iso(now):
        return False
    typing = asyncio.create_task(_typing(tg, row["chat_id"]))
    try:
        reply = await _answer(tg, client, settings, row, now)
    except Exception as exc:  # the text may contain the bot token: log the type only
        attempts = row["attempts"] + 1
        log.warning("message %s, attempt %s failed: %s", row["id"], attempts, type(exc).__name__)
        text = db.next_queued(path)["text"] or "your voice message"
        if isinstance(exc, Rejected) or attempts >= MAX_ATTEMPTS:
            db.delete_queued(path, row["id"])
            reply = f"The assistant could not handle this, please send it again later:\n{text}"
        else:
            delay = min(30 * 2 ** (attempts - 1), 600)
            db.retry_queued(path, row["id"], attempts, to_iso(now + timedelta(seconds=delay)))
            reply = "The assistant is not answering. I kept your message and will keep trying." if attempts == 1 else None
    else:
        db.delete_queued(path, row["id"])
    finally:
        typing.cancel()
    if reply:
        try:
            await tg.send_message(row["chat_id"], reply)
        except Exception as exc:
            log.warning("reply send failed: %s", type(exc).__name__)
    return True


async def assistant_loop(tg, client, settings, utcnow) -> None:
    while True:
        try:
            busy = await handle_next(tg, client, settings, utcnow())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("assistant loop failed: %s", type(exc).__name__)
            busy = False
        if not busy:
            await asyncio.sleep(1)
