"""Collab server: connects the Claude Code conversations of a team working on the same tasks.

The server never reads team data. Everything developers and their agents write (conversation context, chat,
task texts, agent names) is encrypted on their laptops with the team key by the collab
gateway (collab/marketplace/plugins/collab/gateway.py) and stored here as opaque values, also members' names and
emails, device names and where code snapshots are. Readable here: account ids, team membership, devices and their
public keys, task and session ids, timestamps and sizes. Emails are kept only as keyed hashes, to match invites. Jira tickets are encrypted too: the server never reaches
Jira (sign-in only asks Atlassian for the profile); members' gateways poll Jira with their own Jira API tokens and
upload each ticket encrypted, with Jira's last update time readable so the newest upload wins. Team keys only reach the server wrapped: sealed to a
device's public key, locked with an invite secret the server never sees, or locked with a newer team key.

Every request is authenticated with a session token from Atlassian sign-in (OAuth 2.0 3LO) and tied to one device
(one laptop's keys). Members join a team through invites; removing a member or device creates a new team key version,
uploaded by the remover's gateway in one signed package.

Tasks only come from Jira tickets. A developer's
Claude Code conversation on a ticket's branch is shared to its task and publishes its context while they work.

Lite mode (COLLAB_MODE=lite) has no Atlassian and no Jira: a laptop registers its device keys for an account, each task
is made in the UI as a team of its own, and people join a task only with its invite link.

Modules: config (settings, paths), db (the database: tables, transactions, migrations), common (ids, encodings), events
(live updates, notifications), auth (tokens, Atlassian sign-in), teams, sessions (shared conversations, live context),
tasks (tasks, agents, the encrypted Jira tickets), chat. This module makes the app, runs the background loops and
serves the gateways' event streams.
"""

import argparse
import asyncio
import contextlib
import os
import time
from pathlib import Path

import sqlalchemy as sa
import uvicorn
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

from . import auth, chat, config, db, logs, sessions, tasks, teams
from .auth import Caller, caller, logins
from .config import CONFIG, DATA_DIR, DEFAULT_PORT
from .events import CLOSE, clients, notify, presence, user_team_ids

EXPIRE_SECONDS = 60  # how often expired invites, sign-ins and session tokens are removed


async def expire() -> None:
    """Remove expired invites, session tokens and sign-ins."""
    now = time.time()
    async with db.transaction() as conn:
        changed = list((await conn.execute(sa.select(db.invites.c.team_id).distinct()
                                           .where(db.invites.c.expires_at < now))).scalars())
        await conn.execute(sa.delete(db.invites).where(db.invites.c.expires_at < now))
        await conn.execute(sa.delete(db.tokens).where(db.tokens.c.expires_at < now))
    for lid in [lid for lid, login in logins.items() if login["expiresAt"] < now]:
        del logins[lid]
    await notify(*changed)


async def expire_forever() -> None:
    while True:
        try:
            await expire()
        except Exception:  # a database outage must not end the loop
            logs.log.exception("removing expired data failed")
        await asyncio.sleep(EXPIRE_SECONDS)


@contextlib.asynccontextmanager
async def lifespan(_app):
    workers = [asyncio.create_task(expire_forever())]
    yield
    for w in workers:
        w.cancel()
    await db.engine.dispose()


app = FastAPI(lifespan=lifespan)
app.middleware("http")(logs.log_requests)
for module in (auth, teams, sessions, tasks, chat):
    app.include_router(module.router)


@app.get("/health")
async def health():
    """For load balancers and monitoring: 200 when the server can use its database, 503 when it cannot."""
    try:
        async with db.transaction() as conn:
            await conn.execute(sa.select(1))
    except Exception:
        logs.log.exception("health check: the database is not reachable")
        return JSONResponse({"status": "unavailable", "database": False}, status_code=503)
    return {"status": "ok", "database": True}


@app.get("/api/events")
async def event_stream(c: Caller = Depends(caller)):
    """Live updates for a gateway: "update:<team>" when a team's data changed, "context" with a session id when its
    context grew. The stream also keeps the conversations the gateway reports (POST /api/presence) live."""
    q: asyncio.Queue = asyncio.Queue()
    clients[q] = (c.id, c.device["id"])

    async def stream():
        try:
            yield "data: update:\n\n"
            while True:
                event = await q.get()
                if event == CLOSE:
                    return
                if event.startswith("context:"):
                    yield f"event: context\ndata: {event.removeprefix('context:')}\n\n"
                else:
                    yield f"data: {event}\n\n"
        finally:
            clients.pop(q, None)
            if c.device["id"] not in {d for _u, d in clients.values()} and presence.pop(c.device["id"], None):
                async with db.transaction() as conn:
                    teams_ = await user_team_ids(conn, c.id)
                await notify(*teams_)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


class Server(uvicorn.Server):
    """Ends the event streams when asked to stop: uvicorn waits for open connections before exiting, and an event
    stream never ends by itself."""

    def handle_exit(self, sig, frame) -> None:
        for q in clients:
            q.put_nowait(CLOSE)
        super().handle_exit(sig, frame)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="collab server", description="Collab server.")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on; 0.0.0.0 for the whole network")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--database", help="database URL (default: COLLAB_DATABASE_URL, else a SQLite file "
                                           f"{DATA_DIR / 'collab.db'})")
    args = parser.parse_args(argv)
    logs.setup()
    url = args.database or os.environ.get("COLLAB_DATABASE_URL") or db.default_url(DATA_DIR)
    engine = db.connect(url)
    data_dir = Path(engine.url.database).expanduser().resolve().parent
    config.configure(os.environ, args.port, data_dir)
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    asyncio.run(db.migrate())
    fields = {"database": db.describe(), "mode": "lite" if CONFIG.lite else "full"}
    if not CONFIG.lite:
        fields["callback"] = f"{CONFIG.public_url}/auth/callback"
    logs.log.info("starting", extra={"fields": fields})
    Server(uvicorn.Config(app, host=args.host, port=args.port, log_config=None)).run()
