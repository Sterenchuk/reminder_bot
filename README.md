# reminder-bot

FastAPI + SQLite + Telegram long polling. Reminders: one-shot, daily, Mon-Fri.
Use `/snooze ID [minutes]` to move a reminder's next run; the default is 10 minutes.

## Assistant (optional)
With `INBOX_URL` and `INBOX_KEY` set, any message that is not a `/command` goes to
the assistant workflow in n8n, which keeps the todos and answers. With
`WHISPER_URL` and `WHISPER_KEY` also set, voice messages are transcribed first.
Messages wait in SQLite and are retried for about an hour if the assistant is down.
`/list`, `/week` and `/report` ask the assistant directly, without the model. `/list`
also shows the repeating reminders, even if the assistant is down.

`/once`, `/done`, `/high`, `/normal` and `/low` are about todos. So are `/del 12` and
`/snooze 12`. Repeating reminders stay in the bot's own database: `/add`, `/weekdays`,
`/del r1`, `/snooze r1`. Without these settings the bot handles only its own reminders.

## Calendar (optional)
With `CALENDAR_URL` (the user's CalDAV home, for example
`http://radicale/Oleksandr/`), `CALENDAR_USER` and `CALENDAR_PASSWORD` set, the bot
reads all calendars of that user every 5 minutes, 30 days ahead, repeats included. It
passes them to the assistant, so this needs `INBOX_URL` and `INBOX_KEY` too.

`/week` and `/report` then show the events, only to the first chat in
`ALLOWED_CHAT_IDS`. If an event made from a todo is deleted, moved or renamed in the
calendar, the todo follows and the bot says so. The bot never writes to the calendar,
n8n does. There must be a calendar named `assistant`, otherwise nothing is synced.

## Run locally
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements-dev.txt
    pytest
    cp .env.example .env        # fill BOT_TOKEN
    set -a && . ./.env && set +a
    uvicorn app.main:app --reload

## Run in Docker
    docker compose up --build -d
    docker compose logs -f

## Run in Kubernetes
The manifests are in `k8s/`. They create a one-replica Deployment, a PVC mounted
at `/data`, a ConfigMap, and an internal Service. Create the bot token Secret
outside Git (for example, locally with `kubectl create secret generic
reminder-secret --from-literal=BOT_TOKEN='your-token'`), then apply the manifests:

    kubectl apply -f k8s/

For a local kind cluster, build and load the image before applying the manifests:

    docker build -t reminder-bot:latest .
    kind load docker-image reminder-bot:latest
    kubectl apply -f k8s/
    kubectl port-forward service/reminder-bot 8000:8000

The API is then available at `http://localhost:8000`. The cluster needs a default
StorageClass or another provisioner for the PVC to become bound.

The GitHub Actions workflow deploys successful pushes to `main`. Configure the
`DOCKERHUB_USERNAME` Actions variable and the `DOCKERHUB_TOKEN`, `BOT_TOKEN`, and
`KUBECONFIG` Actions secrets. The kubeconfig must point to a Kubernetes API
reachable by the GitHub runner; a private k3s API requires a self-hosted runner
on a network that can reach it. Use a kubeconfig with only the permissions needed
to manage this application's resources.

## Bot setup
1. Talk to @BotFather, send /newbot, copy the token into .env as BOT_TOKEN.
2. Start the app, send /start to your bot. It replies with your chat id.
3. Put the id in ALLOWED_CHAT_IDS, restart. Send /help.

## Endpoints
GET /health (liveness), GET /ready (DB check), GET /metrics (Prometheus text)

## Important
Run exactly ONE instance: two pollers on the same token fight each other (Telegram returns 409),
and SQLite is a single-writer file.
