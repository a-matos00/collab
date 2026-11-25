"""A task's chat, with questions to a member's own AI (Ask AI), answered by the asker's gateway."""

import time

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .auth import Caller, caller
from .common import check_id
from .events import add_notification, next_rev, notify
from .sessions import own_session
from .tasks import entry_view, member_task, task_member_ids, team_task, touch

router = APIRouter()
E, R = db.chat_entries.c, db.chat_reads.c


async def entry_exists(conn: AsyncConnection, tid: str, eid: str) -> None:
    if await db.one(conn, sa.select(E.seq).where(E.task_id == tid, E.id == eid)):
        raise HTTPException(409, "a message with this id exists")


async def mark_read(conn: AsyncConnection, tid: str, user: str) -> int:
    """The user has read all of the task's chat; how many entries that is."""
    n = (await conn.execute(sa.select(sa.func.count()).select_from(db.chat_entries).where(E.task_id == tid))).scalar_one()
    if not (await conn.execute(sa.update(db.chat_reads).where(R.task_id == tid, R.user_id == user)
                               .values(n=n))).rowcount:
        await conn.execute(sa.insert(db.chat_reads).values(task_id=tid, user_id=user, n=n))
    return n


class ChatIn(BaseModel):
    id: str
    text: str  # enc
    ask: bool = False  # a question for the user's own AI, answered from the context of all the task's agents
    session: str | None = None  # the user's agent writing it (through the collab plugin), if not the user
    notice: str | None = None  # enc


@router.post("/api/tasks/{tid}/chat")
async def post_chat(tid: str, b: ChatIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        t = await member_task(conn, tid, c, lock=True)
        check_id(b.id, "message id")
        if b.session is not None:
            await own_session(conn, b.session, c)
        await entry_exists(conn, tid, b.id)
        ai = b.session is not None
        entry = {"task_id": tid, "id": b.id, "by": c.id, "ai": ai, "ask": b.ask, "text": b.text, "at": time.time(),
                 "status": "requested" if b.ask else None, "device_id": c.device["id"] if b.ask else None,
                 "error": None, "answers": None,  # a question is answered by the asking device's gateway
                 "rev": await next_rev(conn, t["team_id"])}
        await conn.execute(sa.insert(db.chat_entries).values(**entry))
        if not ai:
            await mark_read(conn, tid, c.id)
        await add_notification(conn, t["team_id"], await task_member_ids(conn, tid), f"ai:{c.id}" if ai else c.id,
                               "message", task=tid, notice=b.notice)
        await touch(conn, t)
    await notify(t["team_id"])
    return entry_view(entry)


class AnswerIn(BaseModel):
    id: str
    text: str | None = None  # enc
    error: str | None = None  # enc
    notice: str | None = None  # enc


@router.post("/api/tasks/{tid}/chat/{eid}/answer")
async def answer_question(tid: str, eid: str, b: AnswerIn, c: Caller = Depends(caller)):
    """The answer to a question in the chat, from the asker's device that ran it."""
    async with db.transaction() as conn:
        t = await team_task(conn, tid, c, lock=True)
        q = await db.one(conn, sa.select(db.chat_entries).where(E.task_id == tid, E.id == eid, E.ask))
        if not q:
            raise HTTPException(404, "question not found")
        if q["by"] != c.id or q["device_id"] != c.device["id"] or q["status"] != "requested":
            raise HTTPException(403, "this question is answered by the device that asked it, once")
        if b.text is None:
            await conn.execute(sa.update(db.chat_entries).where(E.seq == q["seq"]).values(
                status="failed", error=b.error, rev=await next_rev(conn, t["team_id"])))
        else:
            check_id(b.id, "message id")
            await entry_exists(conn, tid, b.id)
            await conn.execute(sa.update(db.chat_entries).where(E.seq == q["seq"]).values(
                status="done", rev=await next_rev(conn, t["team_id"])))
            await conn.execute(sa.insert(db.chat_entries).values(
                task_id=tid, id=b.id, by=c.id, ai=True, ask=False, answers=eid, text=b.text, at=time.time(),
                rev=await next_rev(conn, t["team_id"])))
            await add_notification(conn, t["team_id"], await task_member_ids(conn, tid), f"ai:{c.id}", "message",
                                   task=tid, notice=b.notice)
        await touch(conn, t)
        q = await db.one(conn, sa.select(db.chat_entries).where(E.seq == q["seq"]))
    await notify(t["team_id"])
    return entry_view(q)


@router.post("/api/tasks/{tid}/chat/read")
async def read_chat(tid: str, c: Caller = Depends(caller)):
    n = db.notifications.c
    async with db.transaction() as conn:
        t = await member_task(conn, tid, c, lock=True)
        read = await mark_read(conn, tid, c.id)
        await touch(conn, t, updated=False)
        await conn.execute(sa.update(db.notifications).where(n.user_id == c.id, n.task_id == tid, n.kind == "message",
                                                             ~n.read).values(read=True, rev=await next_rev(conn, t["team_id"])))
    await notify(t["team_id"])
    return {"read": read}
