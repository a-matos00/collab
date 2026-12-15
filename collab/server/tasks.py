import time

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .auth import Caller, caller, full_mode, lite_mode, team_access
from .common import check_id
from .events import add_notification, next_rev, notify, team_member_ids
from .sessions import get_session, put_session

router = APIRouter()
T, TM, TA, D = db.tasks.c, db.task_members.c, db.task_agents.c, db.task_docs.c
# what a task's documents added after its creation may take on the server, encrypted, all together
MAX_TASK_DOCS_BYTES = 1_000_000


def entry_view(e: dict) -> dict:
    out = {"id": e["id"], "by": e["by"], "ai": e["ai"], "ask": e["ask"], "text": e["text"], "at": e["at"],
           "rev": e["rev"]}
    if e["ask"]:
        out.update(status=e["status"], device=e["device_id"], error=e["error"])
    if e["answers"]:
        out["answers"] = e["answers"]
    return out


def doc_view(d: dict) -> dict:
    return {"id": d["id"], "by": d["by"], "meta": d["meta"], "bytes": d["bytes"], "at": d["added_at"]}


async def task_views(conn: AsyncConnection, tasks: list[dict], since: int = 0) -> list[dict]:
    ids = [t["id"] for t in tasks]
    out = {t["id"]: {"id": t["id"], "team": t["team_id"], "createdBy": t["created_by"], "members": [], "agents": [],
                     "proofs": {}, "details": t["details"], "jira": t["jira"], "jiraUpdated": t["jira_updated"],
                     "docs": [], "chat": {"entries": [], "read": {}}, "createdAt": t["created_at"], "updatedAt": t["updated_at"],
                     "archivedAt": t["archived_at"], "rev": t["rev"]}
           for t in tasks}
    if not ids:
        return []
    for m in await db.all_(conn, sa.select(db.task_members).where(TM.task_id.in_(ids))
                           .order_by(TM.added_at, TM.user_id)):
        out[m["task_id"]]["members"].append(m["user_id"])
    for a in await db.all_(conn, sa.select(db.task_agents).where(TA.task_id.in_(ids))
                           .order_by(TA.added_at, TA.session_id)):
        out[a["task_id"]]["agents"].append(a["session_id"])
        out[a["task_id"]]["proofs"][a["session_id"]] = a["proof"]
    for d in await db.all_(conn, sa.select(D.task_id, D.id, D.by, D.meta, D.bytes, D.added_at).where(D.task_id.in_(ids))
                           .order_by(D.added_at, D.id)):
        out[d["task_id"]]["docs"].append(doc_view(d))
    for e in await db.all_(conn, sa.select(db.chat_entries).where(db.chat_entries.c.task_id.in_(ids),
                                                                   db.chat_entries.c.rev > since)
                           .order_by(db.chat_entries.c.seq)):
        out[e["task_id"]]["chat"]["entries"].append(entry_view(e))
    for r in await db.all_(conn, sa.select(db.chat_reads).where(db.chat_reads.c.task_id.in_(ids))):
        out[r["task_id"]]["chat"]["read"][r["user_id"]] = r["n"]
    return list(out.values())


async def team_tasks(conn: AsyncConnection, tid: str, since: int = 0) -> list[dict]:
    return await task_views(conn, await db.all_(conn, sa.select(db.tasks).where(T.team_id == tid, T.rev > since)
                                                .order_by(T.created_at, T.id)), since)


async def task_view(conn: AsyncConnection, tid: str) -> dict:
    return (await task_views(conn, [await get_task(conn, tid)]))[0]


async def get_task(conn: AsyncConnection, tid: str) -> dict:
    t = await db.one(conn, sa.select(db.tasks).where(T.id == tid))
    if not t:
        raise HTTPException(404, f"task {tid} not found")
    return t


async def task_member_ids(conn: AsyncConnection, tid: str) -> list[str]:
    return list((await conn.execute(sa.select(TM.user_id).where(TM.task_id == tid)
                                    .order_by(TM.added_at, TM.user_id))).scalars())


async def team_task(conn: AsyncConnection, tid: str, c: Caller, lock: bool = False) -> dict:
    t = await get_task(conn, tid)
    await team_access(conn, t["team_id"], c, lock)
    return t


async def member_task(conn: AsyncConnection, tid: str, c: Caller, lock: bool = False) -> dict:
    t = await team_task(conn, tid, c, lock)
    if c.id not in await task_member_ids(conn, tid):
        raise HTTPException(403, "join the task first")
    return t


async def add_task_member(conn: AsyncConnection, tid: str, user: str) -> None:
    await conn.execute(db.insert_ignore(db.task_members, task_id=tid, user_id=user, added_at=time.time()))


async def touch(conn: AsyncConnection, t: dict, updated: bool = True) -> None:
    values = {"rev": await next_rev(conn, t["team_id"])} | ({"updated_at": time.time()} if updated else {})
    await conn.execute(sa.update(db.tasks).where(T.id == t["id"]).values(**values))


class DocIn(BaseModel):
    id: str
    meta: str
    content: str
    notice: str | None = None


@router.post("/api/tasks/{tid}/docs")
async def add_doc(tid: str, b: DocIn, c: Caller = Depends(caller)):
    """A document added to a lite task after its creation: its name and size (meta) and its content, each encrypted."""
    lite_mode()
    async with db.transaction() as conn:
        t = await member_task(conn, tid, c, lock=True)
        check_id(b.id, "document id")
        if await db.one(conn, sa.select(D.id).where(D.task_id == tid, D.id == b.id)):
            raise HTTPException(409, "a document with this id exists")
        used = (await conn.execute(sa.select(sa.func.coalesce(sa.func.sum(D.bytes), 0))
                                   .where(D.task_id == tid))).scalar_one()
        if used + len(b.content) > MAX_TASK_DOCS_BYTES:
            raise HTTPException(413, "the task has no room for this document")
        doc = {"task_id": tid, "id": b.id, "by": c.id, "meta": b.meta, "content": b.content, "bytes": len(b.content),
               "added_at": time.time()}
        await conn.execute(sa.insert(db.task_docs).values(**doc))
        await add_notification(conn, t["team_id"], await task_member_ids(conn, tid), c.id, "doc", task=tid,
                               notice=b.notice)
        await touch(conn, t)
    await notify(t["team_id"])
    return doc_view(doc)


@router.get("/api/tasks/{tid}/docs/{did}")
async def get_doc(tid: str, did: str, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await member_task(conn, tid, c)
        d = await db.one(conn, sa.select(D.id, D.by, D.content).where(D.task_id == tid, D.id == did))
    if not d:
        raise HTTPException(404, "document not found")
    return d


@router.delete("/api/tasks/{tid}/docs/{did}")
async def remove_doc(tid: str, did: str, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        t = await member_task(conn, tid, c, lock=True)
        d = await db.one(conn, sa.select(D.by).where(D.task_id == tid, D.id == did))
        if not d:
            raise HTTPException(404, "document not found")
        admin = await db.one(conn, sa.select(db.team_members.c.admin).where(
            db.team_members.c.team_id == t["team_id"], db.team_members.c.user_id == c.id))
        if d["by"] != c.id and not (admin and admin["admin"]):
            raise HTTPException(403, "only the member who added a document, or an admin, removes it")
        await conn.execute(sa.delete(db.task_docs).where(D.task_id == tid, D.id == did))
        await touch(conn, t)
    await notify(t["team_id"])
    return {"removed": did}


class LinkIn(BaseModel):
    id: str
    task: str
    name: str
    folder: str | None = None
    proof: str
    notice: str | None = None


@router.post("/api/sessions/link")
async def link_session(b: LinkIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        t = await team_task(conn, b.task, c, lock=True)
        existing = await db.one(conn, sa.select(db.sessions).where(db.sessions.c.id == b.id))
        await put_session(conn, b.id, t["team_id"], c,
                          existing["name"] if existing and existing["shared"] else b.name, b.folder)
        await add_task_member(conn, t["id"], c.id)
        updated = await conn.execute(sa.update(db.task_agents).where(TA.task_id == t["id"], TA.session_id == b.id)
                                     .values(proof=b.proof))
        if not updated.rowcount:
            await conn.execute(sa.insert(db.task_agents).values(task_id=t["id"], session_id=b.id, proof=b.proof,
                                                                added_at=time.time()))
            if b.notice:  # none when the developer's agent in that project already works on the task
                await add_notification(conn, t["team_id"], await task_member_ids(conn, t["id"]), c.id, "agent",
                                       task=t["id"], notice=b.notice)
        await touch(conn, t)
    await notify(t["team_id"])
    return {"task": t["id"], "team": t["team_id"]}


class NoticeIn(BaseModel):
    notice: str | None = None


@router.post("/api/tasks/{tid}/join")
async def join_task(tid: str, b: NoticeIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        t = await team_task(conn, tid, c, lock=True)
        joined = c.id not in await task_member_ids(conn, tid)
        if joined:
            await add_task_member(conn, tid, c.id)
            await touch(conn, t)
            await add_notification(conn, t["team_id"], await task_member_ids(conn, tid), c.id, "join", task=tid,
                                   notice=b.notice)
        view = await task_view(conn, tid)
    if joined:
        await notify(t["team_id"])
    return view


class TaskAgentIn(BaseModel):
    agent: str
    assign: bool
    proof: str | None = None
    notice: str | None = None


@router.post("/api/tasks/{tid}/agents")
async def assign_agent(tid: str, b: TaskAgentIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        t = await member_task(conn, tid, c, lock=True)
        agent = await get_session(conn, b.agent)
        if agent["owner"] != c.id or agent["team_id"] != t["team_id"]:
            raise HTTPException(403, "you can only assign your own contexts of this team")
        members = await task_member_ids(conn, tid)
        here = TA.task_id == tid, TA.session_id == b.agent
        if b.assign:
            if not agent["shared"]:
                raise HTTPException(400, "share the context first")
            if not b.proof:
                raise HTTPException(400, "proof is required")
            if (await conn.execute(sa.update(db.task_agents).where(*here).values(proof=b.proof))).rowcount == 0:
                await conn.execute(sa.insert(db.task_agents).values(task_id=tid, session_id=b.agent, proof=b.proof,
                                                                    added_at=time.time()))
                await add_notification(conn, t["team_id"], members, c.id, "agent", task=tid, notice=b.notice)
        elif (await conn.execute(sa.delete(db.task_agents).where(*here))).rowcount:
            await add_notification(conn, t["team_id"], members, c.id, "agent", task=tid, notice=b.notice)
        await touch(conn, t)
        view = await task_view(conn, tid)
    await notify(t["team_id"])
    return view


class JiraIn(BaseModel):
    config: str | None


@router.post("/api/teams/{tid}/jira")
async def save_jira(tid: str, b: JiraIn, c: Caller = Depends(caller)):
    full_mode()
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        await conn.execute(sa.update(db.teams).where(db.teams.c.id == tid).values(jira=b.config))
    await notify(tid)
    return {"connected": b.config is not None}


class TicketNotice(BaseModel):
    kind: str
    to: list[str] | None = None
    notice: str


class TicketIn(BaseModel):
    jira: str
    updated: float
    members: list[str] = []
    notices: list[TicketNotice] = []


@router.post("/api/teams/{tid}/tickets/{task}")
async def put_ticket(tid: str, task: str, b: TicketIn, c: Caller = Depends(caller)):
    full_mode()
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        check_id(task, "task id")
        t = await db.one(conn, sa.select(db.tasks).where(T.id == task))
        if t and t["team_id"] != tid:
            raise HTTPException(403, "this task belongs to another team")
        if t and t["jira_updated"] >= b.updated:
            return {"accepted": False}
        now, rev = time.time(), await next_rev(conn, tid)
        if t:
            await conn.execute(sa.update(db.tasks).where(T.id == task).values(jira=b.jira, jira_updated=b.updated,
                                                                              updated_at=now, rev=rev))
        else:
            await conn.execute(sa.insert(db.tasks).values(id=task, team_id=tid, created_by="jira", jira=b.jira,
                                                          jira_updated=b.updated, created_at=now, updated_at=now,
                                                          rev=rev))
        team_members = set(await team_member_ids(conn, tid))
        for uid in b.members:
            if uid in team_members:
                await add_task_member(conn, task, uid)
        members = await task_member_ids(conn, task)
        for n in b.notices:
            users = [u for u in (n.to if n.to is not None else members) if u in members]
            await add_notification(conn, tid, users, "jira", n.kind, task=task, notice=n.notice)
    await notify(tid)
    return {"accepted": True}


class ArchiveIn(BaseModel):
    archive: list[str] = []
    restore: list[str] = []


@router.post("/api/teams/{tid}/archive")
async def archive_tickets(tid: str, b: ArchiveIn, c: Caller = Depends(caller)):
    full_mode()
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        changed = 0
        for ids, values in ((b.archive, {"archived_at": time.time()}), (b.restore, {"archived_at": None})):
            if ids:
                is_set = T.archived_at.is_(None) if values["archived_at"] else T.archived_at.is_not(None)
                changed += (await conn.execute(sa.update(db.tasks).where(T.team_id == tid, T.id.in_(ids), is_set)
                                               .values(**values, rev=await next_rev(conn, tid)))).rowcount
    if changed:
        await notify(tid)
    return {"changed": changed}
