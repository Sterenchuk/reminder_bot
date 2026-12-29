# reminder-bot plans

The bot is the control panel for todos, reminders and calendar. It handles Telegram,
voice, repeating reminders and reading the calendar. Todos, events and the wording of
every answer live in n8n and Postgres (home_lab: `roles/master/ai/n8n`, roadmap `todo/ai.md`).

| What | Lives in | Commands |
|---|---|---|
| Todos, one-time reminders | Postgres `assistant` | `/list` `/once` `/done` `/del` `/snooze` `/high` `/normal` `/low` |
| Repeating reminders (r1, r2) | this bot's SQLite | `/list` `/add` `/weekdays` `/del r1` `/snooze r1` |
| Appointments | Radicale | `/week`, or any calendar app |

## Done

- [x] Stage 1: `/snooze` (merged).

## Written, not committed or deployed

- [ ] Free text and voice through the assistant, with a queue for outages.
- [ ] Stage 3, calendar: Radicale over CalDAV, read here, compared in Postgres. Deleted,
      moved and renamed events change their todo.
- [ ] `/week`, `/report`, severity, `/once` as a todo.
- [ ] Repeats from free text ("щодня о 8 вітаміни") become reminders.

## Next

- [x] Give the bot `CALENDAR_URL`, `CALENDAR_USER` and `CALENDAR_PASSWORD` in home_lab
      (written, not deployed). Without them everything works except the calendar sync.
- [x] Update `README.md` and `.env.example`.
- [ ] Deploy (home_lab A10), then check with the real model and the phone.
- [ ] Buttons: done, +1 h, tomorrow, drop (A12).
- [ ] Weekly and monthly repeats. Only daily and Mon-Fri work; a repeating calendar
      event does the rest.
- [ ] Stage 2, `/store`: probably drop it, Memos keeps notes now. Alex decides.

Details of the old stages: `PLAN_STAGE_*.md`.
