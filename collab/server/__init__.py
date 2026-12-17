import argparse
import asyncio
import contextlib
import os
import time
import urllib.parse
from pathlib import Path

import sqlalchemy as sa
import uvicorn
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

from . import auth, chat, config, db, join, logs, sessions, tasks, teams, tls
from .auth import Caller, caller, logins
from .config import CONFIG, DATA_DIR, DEFAULT_PORT
from .events import CLOSE, clients, notify, presence, user_team_ids

EXPIRE_SECONDS = 60
# a comment line on an idle event stream: the gateway notices a connection that died silently (a NAT or proxy dropping
# it) by the missing keepalives, and connects again rather than wait for events that never come
KEEPALIVE_SECONDS = 20
UNUSED_TEAMS_SECONDS = 3600


async def expire() -> None:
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
    checked = 0.0
    while True:
        try:
            await expire()
        except Exception:
            logs.log.exception("removing expired data failed")
        if time.time() - checked >= UNUSED_TEAMS_SECONDS:
            checked = time.time()
            try:
                if deleted := await teams.delete_unused_teams(checked):
                    logs.log.info("deleted unused teams", extra={"fields": {"teams": deleted,
                                                                            "days": CONFIG.retention_days}})
            except Exception:
                logs.log.exception("deleting unused teams failed")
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
    try:
        async with db.transaction() as conn:
            await conn.execute(sa.select(1))
    except Exception:
        logs.log.exception("health check: the database is not reachable")
        return JSONResponse({"status": "unavailable", "database": False}, status_code=503)
    return {"status": "ok", "database": True}


app.include_router(join.router)  # last: its /{code} must not hide other routes


@app.get("/api/events")
async def event_stream(c: Caller = Depends(caller)):
    q: asyncio.Queue = asyncio.Queue()
    clients[q] = (c.id, c.device["id"])

    async def stream():
        try:
            yield "data: update:\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event == CLOSE:
                    return
                if event.startswith("context:"):
                    yield f"event: context\ndata: {event.removeprefix('context:')}\n\n"
                else:
                    yield f"data: {event}\n\n"
        finally:
            clients.pop(q, None)
            if c.device["id"] not in {d for _u, d in clients.values()} and presence.pop(c.device["id"], None):
                async with db.read() as conn:
                    teams_ = await user_team_ids(conn, c.id)
                await notify(*teams_)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


class Server(uvicorn.Server):
    def handle_exit(self, sig, frame) -> None:
        from collab import https
        https.stopping.set()  # Caddy, if it runs beside this server, stops with it; that is not a crash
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
    tls_files = tls_settings()
    if os.environ.get("COLLAB_TLS_CERT"):
        fields["tls"] = "given certificate"
    elif os.environ.get("COLLAB_TLS") == "letsencrypt":
        fields["tls"] = "Let's Encrypt, through Caddy"
        print(f"Teammates join with an invite link, or set up with this address:\n  {CONFIG.public_url}", flush=True)
    elif tls_files:
        pem = Path(tls_files["ssl_certfile"]).read_text()
        pin = CONFIG.pin = tls.fingerprint(pem)
        CONFIG.spki_pin = tls.spki_pin(pem)
        fields["tls"] = "self-signed, pinned"
        fields["address"] = f"{CONFIG.public_url}?pin={pin}"
        print(f"Teammates join with an invite link, or set up with this address:\n  {CONFIG.public_url}?pin={pin}",
              flush=True)
    logs.log.info("starting", extra={"fields": fields})
    Server(uvicorn.Config(app, host=args.host, port=args.port, log_config=None, **tls_files)).run()


def tls_settings() -> dict[str, str]:
    """TLS for uvicorn: a certificate given in COLLAB_TLS_CERT and COLLAB_TLS_KEY, else, for a lite server at an https
    address, its own self-signed one, made on the first start. A full server is usually behind a proxy that holds
    its certificate, so it serves plain http on this machine unless given one."""
    cert, key = os.environ.get("COLLAB_TLS_CERT"), os.environ.get("COLLAB_TLS_KEY")
    if bool(cert) != bool(key):
        raise SystemExit("collab server: set both COLLAB_TLS_CERT and COLLAB_TLS_KEY, or neither")
    if cert and key:
        return {"ssl_certfile": cert, "ssl_keyfile": key}
    parts = urllib.parse.urlsplit(CONFIG.public_url)
    # letsencrypt: Caddy, started beside the server by `collab server`, holds the certificate and passes requests on
    # (uvicorn takes the client's address from Caddy's X-Forwarded-For, as it trusts 127.0.0.1 by default)
    if not CONFIG.lite or parts.scheme != "https" or os.environ.get("COLLAB_TLS") == "letsencrypt":
        return {}
    cert_file, key_file, made = tls.ensure_certificate(config.CONFIG_DIR, parts.hostname)
    if made:
        print(f"Made this server's certificate at {cert_file}; laptops pin it through invite links.", flush=True)
    return {"ssl_certfile": str(cert_file), "ssl_keyfile": str(key_file)}
