"""Live updates: the gateways' event streams, the conversations they report open, and notifications."""

import asyncio
import time

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .common import new_id

# Event streams of gateways: queue -> (user, device). A gateway's stream also marks the conversations it reports
# (POST /api/presence) live.
clients: dict[asyncio.Queue, tuple[str, str]] = {}
presence: dict[str, set[str]] = {}  # device -> the conversations open on it
CLOSE = "close"


async def team_member_ids(conn: AsyncConnection, tid: str) -> list[str]:
    """The team's current members, in the order they joined."""
    m = db.team_members
    rows = await conn.execute(sa.select(m.c.user_id).where(m.c.team_id == tid, m.c.member)
                              .order_by(m.c.joined_at, m.c.user_id))
    return list(rows.scalars())


async def next_rev(conn: AsyncConnection, tid: str) -> int:
    """Count a change to the team's tasks, chat entries or notifications: the count to store with what changed."""
    return (await conn.execute(sa.update(db.teams).where(db.teams.c.id == tid).values(rev=db.teams.c.rev + 1)
                               .returning(db.teams.c.rev))).scalar_one()


async def user_team_ids(conn: AsyncConnection, user: str) -> list[str]:
    m = db.team_members
    return list((await conn.execute(sa.select(m.c.team_id).where(m.c.user_id == user, m.c.member))).scalars())


async def notify(*tids: str, event: str = "update") -> None:
    """Tell the gateways of the teams' members, after the change is committed: "update" (reload) or "context:<session
    id>" (that context grew)."""
    if not clients or not tids:
        return
    async with db.transaction() as conn:
        members = {tid: set(await team_member_ids(conn, tid)) for tid in dict.fromkeys(tids)}
    for tid, users in members.items():
        for q, (user, _device) in list(clients.items()):
            if user in users:
                q.put_nowait(f"{event}:{tid}" if event == "update" else event)


def notify_device(device: str) -> None:
    for q, (_user, d) in list(clients.items()):
        if d == device:
            q.put_nowait("update:")


def is_live(sid: str) -> bool:
    connected = {d for _u, d in clients.values()}
    return any(sid in sessions for d, sessions in presence.items() if d in connected)


def notification_view(n: dict) -> dict:
    return {"id": n["id"], "team": n["team_id"], "user": n["user_id"], "actor": n["actor"], "kind": n["kind"],
            "task": n["task_id"], "count": n["count"], "at": n["at"], "read": n["read"], "notice": n["notice"],
            "rev": n["rev"]}


async def add_notification(conn: AsyncConnection, tid: str, users, actor: str, kind: str, task: str | None = None,
                           notice: str | None = None) -> None:
    """Notify each of users except the actor. notice: the text, encrypted and signed by the actor's gateway. Repeated
    activity of the same kind, actor and task merges into the user's latest unread notification, counted."""
    n = db.notifications
    now = time.time()
    for user in dict.fromkeys(users):
        if user == actor:
            continue
        last = await db.one(conn, sa.select(n).where(n.c.user_id == user, n.c.team_id == tid)
                            .order_by(n.c.seq.desc()).limit(1))
        if last and not last["read"] and (last["kind"], last["actor"], last["task_id"]) == (kind, actor, task):
            await conn.execute(sa.update(n).where(n.c.seq == last["seq"])
                               .values(count=n.c.count + 1, at=now, notice=notice, rev=await next_rev(conn, tid)))
            continue
        await conn.execute(sa.insert(n).values(id=new_id(), team_id=tid, user_id=user, actor=actor, kind=kind,
                                               task_id=task, count=1, at=now, read=False, notice=notice,
                                               rev=await next_rev(conn, tid)))
