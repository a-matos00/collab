"""Shared Claude Code conversations, the conversations open on each device, and their live context."""

import time

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .auth import Caller, caller, team_access
from .common import check_id
from .events import add_notification, is_live, next_rev, notify, presence, team_member_ids, user_team_ids

router = APIRouter()
S = db.sessions.c


def context_view(s: dict) -> dict | None:
    if s["context_generation"] is None:
        return None
    return {"generation": s["context_generation"], "format": s["context_format"], "end": s["context_end"],
            "chunks": s["context_chunks"], "bytes": s["context_bytes"], "code": s["context_code"],
            "updatedAt": s["context_updated_at"]}


def session_view(s: dict) -> dict:
    return {"id": s["id"], "team": s["team_id"], "owner": s["owner"], "name": s["name"], "folder": s["folder"],
            "shared": s["shared"], "paused": s["paused"], "registeredAt": s["registered_at"],
            "revokedAt": s["revoked_at"], "context": context_view(s)}


async def team_sessions(conn: AsyncConnection, tid: str) -> dict:
    rows = await db.all_(conn, sa.select(db.sessions).where(S.team_id == tid).order_by(S.registered_at))
    return {s["id"]: {**session_view(s), "live": is_live(s["id"])} for s in rows}


async def get_session(conn: AsyncConnection, sid: str) -> dict:
    s = await db.one(conn, sa.select(db.sessions).where(S.id == sid))
    if not s:
        raise HTTPException(404, f"conversation {sid} is not registered")
    return s


async def own_session(conn: AsyncConnection, sid: str, c: Caller, lock: bool = False) -> dict:
    """The caller's conversation; lock: for a change, which locks its team (and then reads the row again)."""
    s = await get_session(conn, sid)
    if s["owner"] != c.id:
        raise HTTPException(403, "this conversation belongs to someone else")
    await team_access(conn, s["team_id"], c, lock)
    return await get_session(conn, sid) if lock else s


async def put_session(conn: AsyncConnection, sid: str, tid: str, c: Caller, name: str, folder: str | None) -> dict:
    """Share a conversation with the team (registering it), or rename it. The team must be locked."""
    check_id(sid, "session id")
    existing = await db.one(conn, sa.select(db.sessions).where(S.id == sid))
    if existing and (existing["owner"] != c.id or existing["team_id"] != tid):
        raise HTTPException(403, "this conversation belongs to someone else or another team")
    if existing:
        await conn.execute(sa.update(db.sessions).where(S.id == sid).values(
            name=name, folder=folder or existing["folder"], shared=True, revoked_at=None))
    else:
        await conn.execute(sa.insert(db.sessions).values(
            id=sid, team_id=tid, owner=c.id, name=name, folder=folder, shared=True, paused=False,
            registered_at=time.time(), revoked_at=None))
    return await get_session(conn, sid)


class SessionIn(BaseModel):
    id: str
    team: str
    name: str  # enc
    folder: str | None = None  # enc
    notice: str | None = None  # enc


@router.post("/api/sessions")
async def share_session(b: SessionIn, c: Caller = Depends(caller)):
    """Share a Claude conversation with the team, or rename it."""
    async with db.transaction() as conn:
        await team_access(conn, b.team, c, lock=True)
        s = await put_session(conn, b.id, b.team, c, b.name, b.folder)
        if b.notice:
            await add_notification(conn, b.team, await team_member_ids(conn, b.team), c.id, "agent", notice=b.notice)
    await notify(b.team)
    return session_view(s)


NO_CONTEXT = {"context_generation": None, "context_format": None, "context_end": None, "context_chunks": None,
              "context_bytes": None, "context_code": None, "context_updated_at": None}


async def stop_sharing(conn: AsyncConnection, tid: str, where) -> list[str]:
    """Stop sharing the team's conversations matched by where: their context is deleted and they leave their tasks.
    Their owners' syncs stop and remove the code mirrors from the git remotes. Returns their ids."""
    sids = list((await conn.execute(sa.select(S.id).where(S.team_id == tid, where))).scalars())
    if sids:
        await conn.execute(sa.delete(db.context_chunks).where(db.context_chunks.c.session_id.in_(sids)))
        tasks = sa.select(db.task_agents.c.task_id).where(db.task_agents.c.session_id.in_(sids))
        await conn.execute(sa.update(db.tasks).where(db.tasks.c.id.in_(tasks)).values(rev=await next_rev(conn, tid)))
        await conn.execute(sa.delete(db.task_agents).where(db.task_agents.c.session_id.in_(sids)))
        await conn.execute(sa.update(db.sessions).where(S.id.in_(sids), S.shared)
                           .values(shared=False, revoked_at=time.time()))
        await conn.execute(sa.update(db.sessions).where(S.id.in_(sids)).values(**NO_CONTEXT))
    return sids


async def end_membership(conn: AsyncConnection, tid: str, users: set[str]) -> None:
    """What members who left the team (or were removed) had in it: their conversations stop being shared (context
    deleted), they leave its tasks, and their notifications and open invites are deleted. Their chat messages stay."""
    if not users:
        return
    await stop_sharing(conn, tid, S.owner.in_(users))
    task_ids = sa.select(db.tasks.c.id).where(db.tasks.c.team_id == tid).scalar_subquery()
    await conn.execute(sa.delete(db.task_members).where(db.task_members.c.task_id.in_(task_ids),
                                                        db.task_members.c.user_id.in_(users)))
    await conn.execute(sa.update(db.tasks).where(db.tasks.c.team_id == tid).values(rev=await next_rev(conn, tid)))
    await conn.execute(sa.delete(db.notifications).where(db.notifications.c.team_id == tid,
                                                         db.notifications.c.user_id.in_(users)))
    devices = sa.select(db.team_devices.c.device_id).where(db.team_devices.c.team_id == tid,
                                                           db.team_devices.c.user_id.in_(users))
    await conn.execute(sa.delete(db.invites).where(db.invites.c.team_id == tid, db.invites.c.by.in_(devices)))
    await conn.execute(sa.update(db.team_members).where(db.team_members.c.team_id == tid,
                                                        db.team_members.c.user_id.in_(users))
                       .values(member=False, admin=False))


@router.post("/api/sessions/{sid}/unshare")
async def unshare_session(sid: str, c: Caller = Depends(caller)):
    """Stop sharing a conversation: its context is deleted from the server and it leaves its tasks. The owner's sync
    stops and removes the code mirror from the git remote."""
    async with db.transaction() as conn:
        s = await own_session(conn, sid, c, lock=True)
        await stop_sharing(conn, s["team_id"], S.id == sid)
        s = await get_session(conn, sid)
    await notify(s["team_id"])
    return session_view(s)


class PauseIn(BaseModel):
    paused: bool


@router.post("/api/sessions/{sid}/pause")
async def pause_session(sid: str, b: PauseIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await own_session(conn, sid, c, lock=True)
        await conn.execute(sa.update(db.sessions).where(S.id == sid).values(paused=b.paused))
        s = await get_session(conn, sid)
    await notify(s["team_id"])
    return session_view(s)


class PresenceIn(BaseModel):
    sessions: list[str]  # the conversations open on this device


@router.post("/api/presence")
async def report_presence(b: PresenceIn, c: Caller = Depends(caller)):
    """The conversations open on the caller's device: live while its gateway's event stream is connected."""
    async with db.transaction() as conn:
        rows = await db.all_(conn, sa.select(S.id, S.team_id).where(S.id.in_(b.sessions), S.owner == c.id))
        teams = await user_team_ids(conn, c.id)
    own = {r["id"] for r in rows}
    if presence.get(c.device["id"]) != own:
        presence[c.device["id"]] = own
        await notify(*{r["team_id"] for r in rows}, *teams)
    return {"live": sorted(own)}


def publishing_paused(s: dict) -> bool:
    """Its owner paused it. (Whether all its tickets are done is only known to the gateways, which add that.)"""
    return bool(s["paused"])


# ---------- live context ----------


def context_info(s: dict) -> dict:
    c = context_view(s) or {}
    return {"generation": c.get("generation", 0), "format": c.get("format", 1), "end": c.get("end", 0),
            "chunks": c.get("chunks", 0), "bytes": c.get("bytes", 0), "code": c.get("code"), "updatedAt": c.get("updatedAt")}


@router.get("/api/sessions/{sid}/context/status")
async def context_status(sid: str, c: Caller = Depends(caller)):
    """For the owner's sync: whether the conversation is shared and how much of its transcript the server has."""
    async with db.transaction() as conn:
        s = await own_session(conn, sid, c)
        tasks = list((await conn.execute(sa.select(db.task_agents.c.task_id)
                                         .where(db.task_agents.c.session_id == sid))).scalars())
    return {"id": sid, "team": s["team_id"], "owner": s["owner"], "shared": s["shared"],
            "paused": publishing_paused(s), "tasks": tasks, **context_info(s)}


class ContextIn(BaseModel):
    generation: int
    offset: int  # byte offset in the owner's transcript where this chunk starts
    end: int  # where it ends
    data: str  # enc: the condensed conversation records between offset and end
    size: int  # their plaintext size
    format: int = 1
    code: str | None = None  # enc {commit, ref, remote}: the code snapshot in the project's own git remote


@router.post("/api/sessions/{sid}/context")
async def append_context(sid: str, b: ContextIn, c: Caller = Depends(caller)):
    """Append a chunk of the conversation and set the matching code snapshot. Idempotent by offset: a chunk the
    server already has is accepted without change. A new generation replaces the conversation; it starts at 0."""
    ch = db.context_chunks.c
    async with db.transaction() as conn:
        s = await own_session(conn, sid, c, lock=True)
        if not s["shared"]:
            raise HTTPException(403, "this conversation is not shared")
        if b.end < b.offset or b.offset < 0 or b.size < 0:
            raise HTTPException(400, "end must not be before offset")
        info = context_info(s)
        chunk = {"session_id": sid, "generation": b.generation, "start": b.offset, "end": b.end, "data": b.data}
        if b.generation > info["generation"]:
            if b.offset != 0:
                raise HTTPException(409, f"a new generation starts at offset 0; the server has generation "
                                         f"{info['generation']}")
            await conn.execute(sa.delete(db.context_chunks).where(ch.session_id == sid))
            await conn.execute(sa.insert(db.context_chunks).values(n=0, **chunk))
            chunks, size = 1, b.size
        elif b.generation < info["generation"] or b.offset > info["end"] or (b.offset < info["end"] < b.end):
            raise HTTPException(409, f"the server has generation {info['generation']} up to offset {info['end']}")
        elif b.end <= info["end"] and b.offset < info["end"]:
            return {"duplicate": True, **info}
        else:  # b.offset == end: append after what the server has
            await conn.execute(sa.insert(db.context_chunks).values(n=info["chunks"], **chunk))
            chunks, size = info["chunks"] + 1, info["bytes"] + b.size
        await conn.execute(sa.update(db.sessions).where(S.id == sid).values(
            context_generation=b.generation, context_format=b.format, context_end=b.end, context_chunks=chunks,
            context_bytes=size, context_code=b.code, context_updated_at=time.time()))
        s = await get_session(conn, sid)
    await notify(s["team_id"], event=f"context:{sid}")
    return context_info(s)


@router.get("/api/sessions/{sid}/context")
async def get_context(sid: str, since: int = 0, c: Caller = Depends(caller)):
    """A shared conversation's encrypted chunks from chunk `since` and its latest code snapshot."""
    ch = db.context_chunks.c
    async with db.transaction() as conn:
        s = await get_session(conn, sid)
        await team_access(conn, s["team_id"], c)
        if not s["shared"] and c.id != s["owner"]:
            raise HTTPException(403, "its owner stopped sharing this conversation")
        info = context_info(s)
        rows = await db.all_(conn, sa.select(ch.start, ch.end, ch.data).where(
            ch.session_id == sid, ch.generation == info["generation"], ch.n >= max(0, since)).order_by(ch.n))
    return {"id": sid, "team": s["team_id"], "owner": s["owner"], "shared": s["shared"], "revokedAt": s["revoked_at"],
            **info, "since": max(0, since), "records": [{"o": r["start"], "e": r["end"], "d": r["data"]} for r in rows]}
