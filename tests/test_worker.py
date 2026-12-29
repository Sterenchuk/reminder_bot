import asyncio

from app import db
from app.worker import run_due
from tests.conftest import NOW, VIENNA


class FakeTelegram:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text):
        if self.fail:
            raise RuntimeError("network down")
        self.sent.append((chat_id, text))


def test_daily_is_sent_and_rescheduled(path):
    db.add_reminder(path, 1, "Vitamins", "daily", "09:00", "2026-10-23T07:00:00Z")
    tg = FakeTelegram()
    assert asyncio.run(run_due(tg, path, VIENNA, NOW)) == 1
    assert tg.sent == [(1, "Reminder: Vitamins")]
    assert db.list_reminders(path, 1)[0]["next_run"] == "2026-10-24T07:00:00Z"


def test_once_is_deleted_after_send(path):
    db.add_reminder(path, 1, "Call", "once", "09:00", "2026-10-23T07:00:00Z")
    asyncio.run(run_due(FakeTelegram(), path, VIENNA, NOW))
    assert db.list_reminders(path, 1) == []


def test_not_due_is_untouched(path):
    db.add_reminder(path, 1, "Later", "daily", "12:00", "2026-10-23T10:00:00Z")
    tg = FakeTelegram()
    assert asyncio.run(run_due(tg, path, VIENNA, NOW)) == 0
    assert tg.sent == []


def test_failed_send_is_retried_later(path):
    db.add_reminder(path, 1, "Call", "once", "09:00", "2026-10-23T07:00:00Z")
    assert asyncio.run(run_due(FakeTelegram(fail=True), path, VIENNA, NOW)) == 0
    assert len(db.list_reminders(path, 1)) == 1  # still there, will retry


def test_snoozed_after_selection_is_skipped_before_send(path, monkeypatch):
    db.add_reminder(path, 1, "Call", "once", "09:00", "2026-10-23T07:00:00Z")
    selected_due_check = db.reminder_is_still_due

    def snooze_then_check(db_path, reminder_id, expected, now_iso):
        db.snooze_reminder(path, 1, reminder_id, "2026-10-23T09:00:00Z")
        return selected_due_check(db_path, reminder_id, expected, now_iso)

    monkeypatch.setattr(db, "reminder_is_still_due", snooze_then_check)
    tg = FakeTelegram()
    assert asyncio.run(run_due(tg, path, VIENNA, NOW)) == 0
    assert tg.sent == []
    assert db.list_reminders(path, 1)[0]["next_run"] == "2026-10-23T09:00:00Z"


def test_snooze_during_send_is_preserved_for_recurring_reminder(path):
    db.add_reminder(path, 1, "Vitamins", "daily", "09:00", "2026-10-23T07:00:00Z")

    class SnoozingTelegram(FakeTelegram):
        async def send_message(self, chat_id, text):
            db.snooze_reminder(path, chat_id, 1, "2026-10-23T09:00:00Z")
            self.sent.append((chat_id, text))

    tg = SnoozingTelegram()
    assert asyncio.run(run_due(tg, path, VIENNA, NOW)) == 1
    assert tg.sent == [(1, "Reminder: Vitamins")]
    assert db.list_reminders(path, 1)[0]["next_run"] == "2026-10-23T09:00:00Z"


def test_snooze_during_send_prevents_once_reminder_deletion(path):
    db.add_reminder(path, 1, "Call", "once", "09:00", "2026-10-23T07:00:00Z")

    class SnoozingTelegram(FakeTelegram):
        async def send_message(self, chat_id, text):
            db.snooze_reminder(path, chat_id, 1, "2026-10-23T09:00:00Z")
            self.sent.append((chat_id, text))

    tg = SnoozingTelegram()
    assert asyncio.run(run_due(tg, path, VIENNA, NOW)) == 1
    assert len(db.list_reminders(path, 1)) == 1
    assert db.list_reminders(path, 1)[0]["next_run"] == "2026-10-23T09:00:00Z"
