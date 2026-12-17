import collections
import hashlib
import html
import json
import secrets
import time
import urllib.parse

import httpx
import nacl.exceptions
import nacl.signing
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .common import b64d, email_hash, new_id
from .config import (
    ATLASSIAN_SCOPES,
    CONFIG,
    LOGIN_SECONDS,
    RATE_LIMIT,
    RATE_WINDOW_SECONDS,
    SESSION_TOKEN_SECONDS,
    TOKEN_REFRESH_SECONDS,
)
from .events import user_team_ids

router = APIRouter()


class Caller:
    def __init__(self, user: dict, device: dict):
        self.user, self.device = user, device

    @property
    def id(self) -> str:
        return self.user["id"]


recent: dict[str, collections.deque] = {}


def limit(key: str) -> None:
    now = time.monotonic()
    times = recent.setdefault(key, collections.deque())
    while times and times[0] < now - RATE_WINDOW_SECONDS:
        times.popleft()
    if len(times) >= RATE_LIMIT:
        raise HTTPException(429, "too many requests; try again in a minute")
    times.append(now)
    if len(recent) > 100_000:
        for k in [k for k, v in recent.items() if not v or v[-1] < now - RATE_WINDOW_SECONDS]:
            del recent[k]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def device_view(d: dict) -> dict:
    return {"id": d["id"], "user": d["user_id"], "encPk": d["enc_pk"], "signPk": d["sign_pk"],
            "createdAt": d["created_at"], "revokedAt": d["revoked_at"]}


async def caller(request: Request) -> Caller:
    auth = request.headers.get("authorization", "")
    token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
    if not token:
        raise HTTPException(401, "sign in again (collab login)")
    now, hashed = time.time(), token_hash(token)
    T, U, D = db.tokens.c, db.users.c, db.devices.c
    async with db.read() as conn:
        row = await db.one(conn, sa.select(T.expires_at, T.user_id, U.id.label("known_user"), U.email_hash,
                                           D.id, D.user_id.label("device_user"), D.enc_pk, D.sign_pk, D.created_at,
                                           D.revoked_at)
                           .select_from(db.tokens.outerjoin(db.users, U.id == T.user_id)
                                        .outerjoin(db.devices, D.id == T.device_id))
                           .where(T.hash == hashed))
    if not row or row["expires_at"] < now:
        raise HTTPException(401, "sign in again (collab login)")
    if not row["known_user"] or not row["id"] or row["revoked_at"]:
        raise HTTPException(401, "this account or device can no longer use collab; sign in again")
    if row["expires_at"] < now + SESSION_TOKEN_SECONDS - TOKEN_REFRESH_SECONDS:
        # a session lasts SESSION_TOKEN_SECONDS after its last use; extending it at most once per TOKEN_REFRESH_SECONDS
        # keeps a write, and SQLite's write lock, out of almost every request
        async with db.transaction() as conn:
            await conn.execute(sa.update(db.tokens).where(T.hash == hashed)
                               .values(expires_at=now + SESSION_TOKEN_SECONDS))
    device = {"id": row["id"], "user_id": row["device_user"], "enc_pk": row["enc_pk"], "sign_pk": row["sign_pk"],
              "created_at": row["created_at"], "revoked_at": row["revoked_at"]}
    return Caller({"id": row["user_id"], "emailHash": row["email_hash"]}, device_view(device))


async def team_access(conn: AsyncConnection, tid: str, c: Caller, lock: bool = False) -> dict:
    """The team, when the caller is a member and their device is in it: one query."""
    TM, TD = db.team_members.c, db.team_devices.c
    query = (sa.select(db.teams, TM.member.label("_member"), TD.device_id.label("_device"),
                       TD.removed_at.label("_removed"))
             .select_from(db.teams.outerjoin(db.team_members, sa.and_(TM.team_id == db.teams.c.id, TM.user_id == c.id))
                          .outerjoin(db.team_devices, sa.and_(TD.team_id == db.teams.c.id,
                                                              TD.device_id == c.device["id"])))
             .where(db.teams.c.id == tid))
    row = await db.one(conn, query.with_for_update() if lock else query)
    if not row:
        raise HTTPException(404, "team not found")
    if not row.pop("_member") or not row.pop("_device") or row.pop("_removed"):
        raise HTTPException(403, "this device is not in the team")
    return row


def public_user(u: dict) -> dict:
    return {"id": u["id"]}


@router.get("/api/info")
async def info():
    return {"mode": "lite" if CONFIG.lite else "full"}


def full_mode() -> None:
    if CONFIG.lite:
        raise HTTPException(404, "this collab server runs in lite mode: it has no Atlassian sign-in or Jira")


def lite_mode() -> None:
    if not CONFIG.lite:
        raise HTTPException(404, "this collab server signs in with Atlassian")


class AtlassianError(Exception):
    pass


async def atlassian(method: str, url: str, token: str | None = None, headers: dict | None = None,
                    timeout: float = 30, **kwargs):
    headers = {"accept": "application/json"} | ({"authorization": f"Bearer {token}"} if token else {}) | (headers or {})
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        r = await client.request(method, url, headers=headers, **kwargs)
    if r.is_error:
        try:
            body = r.json()
        except ValueError:
            body = {}
        detail = body.get("error_description") or "; ".join(body.get("errorMessages") or []) or r.text[:300]
        raise AtlassianError(f"Atlassian {method} {urllib.parse.urlsplit(url).path}: HTTP {r.status_code} {detail}")
    return r.json() if r.content else {}


async def exchange(grant: dict) -> dict:
    return await atlassian("POST", f"{CONFIG.auth_url}/oauth/token", json={
        "client_id": CONFIG.client_id, "client_secret": CONFIG.client_secret, **grant})


logins: dict[str, dict] = {}


class LoginStartIn(BaseModel):
    encPk: str
    signPk: str
    port: int


@router.post("/auth/start")
async def login_start(b: LoginStartIn, request: Request):
    full_mode()
    limit(f"start:{client_ip(request)}")
    if not CONFIG.client_id:
        raise HTTPException(503, "the server has no Atlassian app configured")
    if not 0 < b.port < 65536:
        raise HTTPException(400, "invalid port")
    lid, state = secrets.token_urlsafe(16), secrets.token_urlsafe(24)
    logins[lid] = {"state": state, "port": b.port, "encPk": b.encPk, "signPk": b.signPk,
                   "expiresAt": time.time() + LOGIN_SECONDS, "code": None, "result": None}
    query = urllib.parse.urlencode({
        "audience": "api.atlassian.com", "client_id": CONFIG.client_id, "scope": ATLASSIAN_SCOPES,
        "redirect_uri": f"{CONFIG.public_url}/auth/callback", "state": f"{lid}.{state}", "response_type": "code",
        "prompt": "consent"})
    return {"id": lid, "url": f"{CONFIG.auth_url}/authorize?{query}", "expiresIn": LOGIN_SECONDS}


def page(title: str, text: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>collab</title><body style=\"font:15px system-ui;"
                        f"background:#141415;color:#ededed;padding:48px\"><h1 style=\"font-size:20px\">{html.escape(title)}"
                        f"</h1><p>{html.escape(text)}</p>", status_code=status)


def back_to_gateway(lid: str, login: dict, **params) -> RedirectResponse:
    query = urllib.parse.urlencode({"id": lid, **params})
    return RedirectResponse(f"http://127.0.0.1:{login['port']}/local/login/done?{query}", 303)


@router.get("/auth/callback")
async def login_callback(state: str = "", code: str = "", error: str = ""):
    lid, _, secret = state.partition(".")
    login = logins.get(lid)
    if not login or not secrets.compare_digest(login["state"], secret) or login["expiresAt"] < time.time():
        return page("Sign-in expired", "Start again with collab login.", 400)
    if error or not code:
        logins.pop(lid, None)
        return back_to_gateway(lid, login, error=f"Atlassian sign-in was not completed ({error or 'no code'})")
    result = await sign_in(login, code)
    if isinstance(result, str):
        logins.pop(lid, None)
        return back_to_gateway(lid, login, error=result)
    login.update(result=result, code=secrets.token_urlsafe(24))
    return back_to_gateway(lid, login, code=login["code"])


async def active_device(conn: AsyncConnection, sign_pk: str) -> dict | None:
    return await db.one(conn, sa.select(db.devices).where(db.devices.c.sign_pk == sign_pk,
                                                          db.devices.c.revoked_at.is_(None)))


async def sign_in(login: dict, code: str) -> dict | str:
    try:
        tokens = await exchange({"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": f"{CONFIG.public_url}/auth/callback"})
        me = await atlassian("GET", f"{CONFIG.api_url}/me", tokens["access_token"])
    except (AtlassianError, httpx.HTTPError, KeyError) as e:
        return f"Atlassian sign-in failed: {e}"
    if me.get("account_status", "active") != "active" or not me.get("account_id") or not me.get("email"):
        return "this Atlassian account is not active or has no email address"
    aid = me["account_id"]
    async with db.transaction() as conn:
        await conn.execute(db.insert_ignore(db.users, id=aid, created_at=time.time()))
        await conn.execute(sa.update(db.users).where(db.users.c.id == aid).values(email_hash=email_hash(me["email"])))
        device = await active_device(conn, login["signPk"])
    if device and (device["user_id"] != aid or device["enc_pk"] != login["encPk"]):
        return "these device keys belong to another account"
    return {"user": {"id": aid, "name": me.get("name") or me.get("nickname") or me["email"], "email": me["email"].lower()}}


class LoginFinishIn(BaseModel):
    id: str
    code: str


@router.post("/auth/finish")
async def login_finish(b: LoginFinishIn, request: Request):
    full_mode()
    limit(f"finish:{client_ip(request)}")
    login = logins.get(b.id)
    if not login or login["expiresAt"] < time.time() or not login["code"] \
            or not secrets.compare_digest(login["code"], b.code):
        raise HTTPException(410, "sign-in expired or invalid; start again")
    logins.pop(b.id, None)
    user = login["result"]["user"]
    token = secrets.token_urlsafe(32)
    async with db.transaction() as conn:
        await conn.execute(sa.select(db.users.c.id).where(db.users.c.id == user["id"]).with_for_update())
        device = await active_device(conn, login["signPk"])
        if device and (device["user_id"] != user["id"] or device["enc_pk"] != login["encPk"]):
            raise HTTPException(403, "these device keys belong to another account")
        if not device:
            device = {"id": new_id(), "user_id": user["id"], "enc_pk": login["encPk"], "sign_pk": login["signPk"],
                      "created_at": time.time(), "revoked_at": None}
            await conn.execute(sa.insert(db.devices).values(**device))
        await conn.execute(sa.insert(db.tokens).values(hash=token_hash(token), user_id=user["id"],
                                                       device_id=device["id"],
                                                       expires_at=time.time() + SESSION_TOKEN_SECONDS))
    return {"token": token, "device": device["id"], "user": user}


class RegisterIn(BaseModel):
    encPk: str
    signPk: str
    at: float
    signature: str


@router.post("/auth/register")
async def register(b: RegisterIn, request: Request):
    lite_mode()
    limit(f"register:{client_ip(request)}")
    if abs(time.time() - b.at) > LOGIN_SECONDS:
        raise HTTPException(400, "the request is too old, or this laptop's clock is wrong")
    try:
        nacl.signing.VerifyKey(b64d(b.signPk)).verify(
            json.dumps({"kind": "register", "encPk": b.encPk, "signPk": b.signPk, "server": CONFIG.public_url,
                        "at": b.at}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
            b64d(b.signature))
    except (nacl.exceptions.BadSignatureError, ValueError, TypeError):
        raise HTTPException(400, "invalid signature (is the laptop set up for this server's address?)")
    token = secrets.token_urlsafe(32)
    now = time.time()
    async with db.transaction() as conn:
        device = await active_device(conn, b.signPk)
        if device and device["enc_pk"] != b.encPk:
            raise HTTPException(403, "these device keys belong to another device")
        if not device:
            uid = new_id()
            await conn.execute(sa.insert(db.users).values(id=uid, email_hash=None, created_at=now))
            device = {"id": new_id(), "user_id": uid, "enc_pk": b.encPk, "sign_pk": b.signPk, "created_at": now,
                      "revoked_at": None}
            await conn.execute(sa.insert(db.devices).values(**device))
        await conn.execute(sa.insert(db.tokens).values(hash=token_hash(token), user_id=device["user_id"],
                                                       device_id=device["id"], expires_at=now + SESSION_TOKEN_SECONDS))
    return {"token": token, "device": device["id"], "user": {"id": device["user_id"]}}


@router.post("/auth/logout")
async def logout(request: Request, c: Caller = Depends(caller)):
    token = request.headers["authorization"].removeprefix("Bearer ").strip()
    async with db.transaction() as conn:
        await conn.execute(sa.delete(db.tokens).where(db.tokens.c.hash == token_hash(token)))
    return {"signedOut": True}


@router.get("/api/me")
async def me(c: Caller = Depends(caller)):
    async with db.read() as conn:
        teams = await user_team_ids(conn, c.id)
    return {"user": public_user(c.user), "device": c.device["id"], "teams": teams}
