import json
import time

import nacl.exceptions
import nacl.signing
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncConnection

from . import db
from .auth import Caller, caller, limit, public_user, team_access
from .common import b64d, check_id, email_hash
from .config import CONFIG, EMAIL, INVITE_SECONDS
from .events import CLOSE, clients, next_rev, notification_view, notify, notify_device, presence, team_member_ids
from .sessions import end_membership, stop_sharing, team_sessions
from .tasks import team_tasks

router = APIRouter()
TM, TD, TK, I = db.team_members.c, db.team_devices.c, db.team_keys.c, db.invites.c


def device_view(d: dict) -> dict:
    out = {"id": d["device_id"], "user": d["user_id"], "encPk": d["enc_pk"], "signPk": d["sign_pk"],
           "stamp": d["stamp"], "stampVersion": d["stamp_version"], "invite": d["invite"], "addedAt": d["added_at"],
           "removedAt": d["removed_at"]}
    if d["earlier"]:
        out["earlier"] = d["earlier"]
    if d["label"] is not None:
        out["label"] = d["label"]
    return out


async def team_devices(conn: AsyncConnection, tid: str) -> list[dict]:
    return await db.all_(conn, sa.select(db.team_devices).where(TD.team_id == tid).order_by(TD.added_at, TD.device_id))


async def team_view(conn: AsyncConnection, team: dict) -> dict:
    return (await team_views(conn, [team]))[0]


async def team_views(conn: AsyncConnection, teams: list[dict]) -> list[dict]:
    """The views of several teams, with three queries in all rather than three per team."""
    ids, now = [t["id"] for t in teams], time.time()
    everyone, devices, invites = ({tid: [] for tid in ids} for _ in range(3))
    if not ids:
        return []
    for m in await db.all_(conn, sa.select(db.team_members).where(TM.team_id.in_(ids))
                           .order_by(TM.joined_at, TM.user_id)):
        everyone[m["team_id"]].append(m)
    for d in await db.all_(conn, sa.select(db.team_devices).where(TD.team_id.in_(ids))
                           .order_by(TD.added_at, TD.device_id)):
        devices[d["team_id"]].append(d)
    for i in await db.all_(conn, sa.select(db.invites).where(I.team_id.in_(ids), I.expires_at > now)
                           .order_by(I.created_at)):
        invites[i["team_id"]].append(i)
    return [{
        "id": t["id"], "name": t["name"], "createdBy": t["created_by"], "createdAt": t["created_at"],
        "keyVersion": t["key_version"], "members": [m["user_id"] for m in everyone[t["id"]] if m["member"]],
        "admins": [m["user_id"] for m in everyone[t["id"]] if m["member"] and m["admin"]],
        "users": {m["user_id"]: {"id": m["user_id"], "profile": m["profile"]} for m in everyone[t["id"]]},
        "devices": [device_view(d) for d in devices[t["id"]]],
        "invites": [{"id": i["id"], "emailSeal": i["email_seal"], "by": i["by"], "createdAt": i["created_at"],
                     "expiresAt": i["expires_at"]} for i in invites[t["id"]]],
    } for t in teams]


async def key_packages(conn: AsyncConnection, tid: str) -> list[dict]:
    return [{"version": k["version"], "by": k["by"], "payload": k["payload"], "signature": k["signature"],
             "createdAt": k["created_at"]}
            for k in await db.all_(conn, sa.select(db.team_keys).where(TK.team_id == tid).order_by(TK.version))]


@router.get("/api/teams")
async def list_teams(c: Caller = Depends(caller)):
    async with db.read() as conn:
        teams = await db.all_(conn, sa.select(db.teams).join(db.team_members, TM.team_id == db.teams.c.id)
                              .join(db.team_devices, TD.team_id == db.teams.c.id)
                              .where(TM.user_id == c.id, TM.member, TD.device_id == c.device["id"],
                                     TD.removed_at.is_(None))
                              .order_by(db.teams.c.created_at))
        return await team_views(conn, teams)


class RecoveryIn(BaseModel):
    version: int
    box: str
    signature: str


class TaskIn(BaseModel):
    id: str
    details: str


class TeamIn(BaseModel):
    id: str
    name: str
    stamp: str
    recovery: RecoveryIn
    task: TaskIn | None = None


def team_device(tid: str, c: Caller, stamp: str, version: int, invite: dict | None, recovery: RecoveryIn) -> dict:
    return {"team_id": tid, "device_id": c.device["id"], "user_id": c.id, "enc_pk": c.device["encPk"],
            "sign_pk": c.device["signPk"], "stamp": stamp, "stamp_version": version, "invite": invite,
            "label": None, "added_at": time.time(), "removed_at": None, "recovery": recovery.model_dump(),
            "earlier": None}


@router.post("/api/teams")
async def create_team(b: TeamIn, c: Caller = Depends(caller)):
    check_id(b.id, "team id")
    if b.recovery.version != 1:
        raise HTTPException(400, "a new team starts at key version 1")
    if CONFIG.lite != (b.task is not None):
        raise HTTPException(400, "in lite mode a team is created with its task" if CONFIG.lite
                            else "tasks come from Jira tickets")
    if b.task:
        check_id(b.task.id, "task id")
    now = time.time()
    async with db.transaction() as conn:
        created = await conn.execute(db.insert_ignore(db.teams, id=b.id, name=b.name, created_by=c.id,
                                                      created_at=now, key_version=1, jira=None))
        if not created.rowcount:
            raise HTTPException(409, "a team with this id exists")
        await conn.execute(sa.insert(db.team_members).values(team_id=b.id, user_id=c.id, member=True, admin=True,
                                                             joined_at=now))
        await conn.execute(sa.insert(db.team_devices).values(**team_device(b.id, c, b.stamp, 1, None, b.recovery)))
        if b.task:
            if not (await conn.execute(db.insert_ignore(db.tasks, id=b.task.id, team_id=b.id, created_by=c.id,
                                                        details=b.task.details, jira=None, jira_updated=0,
                                                        created_at=now, updated_at=now,
                                                        rev=await next_rev(conn, b.id)))).rowcount:
                raise HTTPException(409, "a task with this id exists")
            await conn.execute(sa.insert(db.task_members).values(task_id=b.task.id, user_id=c.id, added_at=now))
        view = await team_view(conn, await db.one(conn, sa.select(db.teams).where(db.teams.c.id == b.id)))
    await notify(b.id)
    return view


class TeamNameIn(BaseModel):
    name: str


@router.post("/api/teams/{tid}")
async def rename_team(tid: str, b: TeamNameIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        team = await team_access(conn, tid, c, lock=True)
        await conn.execute(sa.update(db.teams).where(db.teams.c.id == tid).values(name=b.name))
        view = await team_view(conn, {**team, "name": b.name})
    await notify(tid)
    return view


@router.get("/api/teams/{tid}/keys")
async def team_keys(tid: str, c: Caller = Depends(caller)):
    async with db.read() as conn:
        team = await team_access(conn, tid, c)
        recovery = (await conn.execute(sa.select(TD.recovery).where(TD.team_id == tid,
                                                                    TD.device_id == c.device["id"]))).scalar()
        return {"keyVersion": team["key_version"], "packages": await key_packages(conn, tid), "recovery": recovery}


@router.post("/api/teams/{tid}/recovery")
async def put_recovery(tid: str, b: RecoveryIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        team = await team_access(conn, tid, c, lock=True)
        if b.version != team["key_version"]:
            raise HTTPException(409, f"the team key is at version {team['key_version']}")
        await conn.execute(sa.update(db.team_devices).where(TD.team_id == tid, TD.device_id == c.device["id"])
                           .values(recovery=b.model_dump()))
    return {"saved": True}


class InviteIn(BaseModel):
    id: str
    email: str | None = None
    emailSeal: str
    locked: str
    keyVersion: int
    signature: str


class ProfileIn(BaseModel):
    profile: str
    label: str


@router.post("/api/teams/{tid}/profile")
async def set_profile(tid: str, b: ProfileIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        await conn.execute(sa.update(db.team_members).where(TM.team_id == tid, TM.user_id == c.id)
                           .values(profile=b.profile))
        await conn.execute(sa.update(db.team_devices).where(TD.team_id == tid, TD.device_id == c.device["id"])
                           .values(label=b.label))
    await notify(tid)
    return {"saved": True}


@router.post("/api/teams/{tid}/invites")
async def create_invite(tid: str, b: InviteIn, c: Caller = Depends(caller)):
    limit(f"invite:{c.id}")
    check_id(b.id, "invite id")
    if CONFIG.lite:
        if b.email is not None:
            raise HTTPException(400, "in lite mode an invite is the link alone, without an email")
        hashed = None
    else:
        email = (b.email or "").strip().lower()
        if not EMAIL.fullmatch(email):
            raise HTTPException(400, "invalid email address")
        hashed = email_hash(email)
    now = time.time()
    async with db.transaction() as conn:
        team = await team_access(conn, tid, c, lock=True)
        if b.keyVersion != team["key_version"]:
            raise HTTPException(409, f"the team key is at version {team['key_version']}")
        await check_room(conn, tid)
        created = await conn.execute(db.insert_ignore(
            db.invites, id=b.id, team_id=tid, email_hash=hashed, email_seal=b.emailSeal,
            by=c.device["id"], locked=b.locked, signature=b.signature, key_version=b.keyVersion, created_at=now,
            expires_at=now + INVITE_SECONDS, fetched_by=None))
        if not created.rowcount:
            raise HTTPException(409, "an invite with this id exists")
    await notify(tid)
    return {"id": b.id, "expiresAt": now + INVITE_SECONDS}


@router.delete("/api/teams/{tid}/invites/{iid}")
async def cancel_invite(tid: str, iid: str, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        if not (await conn.execute(sa.delete(db.invites).where(I.id == iid, I.team_id == tid))).rowcount:
            raise HTTPException(404, "invite not found")
    await notify(tid)
    return {"cancelled": True}


async def check_room(conn: AsyncConnection, tid: str) -> None:
    """A server for trying collab out may cap how many people a team has (COLLAB_MAX_TEAM_MEMBERS)."""
    if not CONFIG.max_team_members:
        return
    members = (await conn.execute(sa.select(sa.func.count()).select_from(db.team_members)
                                  .where(TM.team_id == tid, TM.member))).scalar()
    if members >= CONFIG.max_team_members:
        raise HTTPException(403, f"this team is full: this server allows {CONFIG.max_team_members} people per team")


async def open_invite(conn: AsyncConnection, iid: str, c: Caller) -> tuple[dict, dict]:
    gone = HTTPException(404, "this invite does not exist, was used, cancelled, or replaced after a key change")
    inv = await db.one(conn, sa.select(db.invites).where(I.id == iid))
    if not inv:
        raise gone
    team = await db.one(conn, sa.select(db.teams).where(db.teams.c.id == inv["team_id"]).with_for_update())
    inv = await db.one(conn, sa.select(db.invites).where(I.id == iid))
    if not inv:
        raise gone
    if inv["expires_at"] < time.time():
        raise HTTPException(410, "this invite expired; ask for a new one")
    if inv["email_hash"] is not None and inv["email_hash"] != c.user["emailHash"]:
        raise HTTPException(403, "this invite is for another email address than your Atlassian account's")
    if inv["fetched_by"] not in (None, c.id) or inv["key_version"] != team["key_version"]:
        raise HTTPException(409, "this invite can no longer be used; ask for a new one")
    # A device that was removed, or whose member left, joins again like a new one: with a new invite, which the
    # laptops check as for any join (see confirm_invite)
    device = await db.one(conn, sa.select(TD.removed_at).where(TD.team_id == team["id"],
                                                               TD.device_id == c.device["id"]))
    member = await db.one(conn, sa.select(TM.member).where(TM.team_id == team["id"], TM.user_id == c.id))
    if device and not device["removed_at"] and member and member["member"]:
        raise HTTPException(409, "this device is already in the team")
    return team, inv


@router.get("/api/invites/{iid}")
async def get_invite(iid: str, c: Caller = Depends(caller)):
    limit(f"join:{c.id}")
    async with db.transaction() as conn:
        team, inv = await open_invite(conn, iid, c)
        if inv["fetched_by"] is None:
            await conn.execute(sa.update(db.invites).where(I.id == iid).values(fetched_by=c.id))
        return {"team": team["id"], "id": inv["id"], "emailSeal": inv["email_seal"], "by": inv["by"],
                "locked": inv["locked"], "signature": inv["signature"], "keyVersion": inv["key_version"],
                "expiresAt": inv["expires_at"], "teamView": await team_view(conn, team),
                "packages": await key_packages(conn, team["id"])}


class ConfirmIn(BaseModel):
    stamp: str
    stampVersion: int
    recovery: RecoveryIn


@router.post("/api/invites/{iid}/confirm")
async def confirm_invite(iid: str, b: ConfirmIn, c: Caller = Depends(caller)):
    limit(f"join:{c.id}")
    async with db.transaction() as conn:
        team, inv = await open_invite(conn, iid, c)
        tid = team["id"]
        member = await db.one(conn, sa.select(db.team_members).where(TM.team_id == tid, TM.user_id == c.id, TM.member))
        if not member:
            await check_room(conn, tid)
        if b.stampVersion != team["key_version"] or b.recovery.version != team["key_version"]:
            raise HTTPException(409, f"the team key is at version {team['key_version']}")
        invite = {"id": inv["id"], "by": inv["by"], "emailSeal": inv["email_seal"], "keyVersion": inv["key_version"],
                  "signature": inv["signature"]}
        row = team_device(tid, c, b.stamp, b.stampVersion, invite, b.recovery)
        old = await db.one(conn, sa.select(db.team_devices).where(TD.team_id == tid, TD.device_id == c.device["id"]))
        if old:
            # joining again: the earlier entry stays in the history, as laptops need it to check what the device did
            # (invites, key versions) while it was in the team; this new invite and stamp are what trust it again
            row["earlier"] = (old["earlier"] or []) + [{
                "stamp": old["stamp"], "stampVersion": old["stamp_version"], "invite": old["invite"],
                "addedAt": old["added_at"], "removedAt": old["removed_at"]}]
            await conn.execute(sa.update(db.team_devices).where(TD.team_id == tid, TD.device_id == c.device["id"])
                               .values(**row))
        else:
            await conn.execute(sa.insert(db.team_devices).values(**row))
        if not (await conn.execute(sa.update(db.team_members).where(TM.team_id == tid, TM.user_id == c.id, ~TM.member)
                                   .values(member=True, joined_at=time.time()))).rowcount:
            await conn.execute(db.insert_ignore(db.team_members, team_id=tid, user_id=c.id, member=True,
                                                joined_at=time.time()))
        if CONFIG.lite:
            tasks = await db.all_(conn, sa.select(db.tasks).where(db.tasks.c.team_id == tid))
            for t in tasks:
                await conn.execute(db.insert_ignore(db.task_members, task_id=t["id"], user_id=c.id,
                                                    added_at=time.time()))
                await conn.execute(sa.update(db.tasks).where(db.tasks.c.id == t["id"])
                                   .values(rev=await next_rev(conn, tid), updated_at=time.time()))
        await conn.execute(sa.delete(db.invites).where(I.id == iid))
        view = await team_view(conn, team)
    await notify(tid)
    return view


class RotateIn(BaseModel):
    payload: dict
    signature: str


@router.post("/api/teams/{tid}/rotate")
async def rotate(tid: str, b: RotateIn, c: Caller = Depends(caller)):
    p = b.payload
    async with db.transaction() as conn:
        team = await team_access(conn, tid, c, lock=True)
        if p.get("team") != tid or p.get("by") != c.device["id"]:
            raise HTTPException(400, "the package is not for this team or not by this device")
        if p.get("basedOn") != team["key_version"] or p.get("version") != team["key_version"] + 1:
            raise HTTPException(409, f"the team key is at version {team['key_version']}; check the team again")
        devices = {d["device_id"]: d for d in await team_devices(conn, tid)}
        active = {did for did, d in devices.items() if not d["removed_at"]}
        removed = set(p.get("removed") or [])
        if not removed or not removed <= active or c.device["id"] in removed:
            raise HTTPException(400, "remove at least one device of the team, not your own")
        remaining = active - removed
        roster = {r.get("device"): r for r in p.get("roster") or []}
        if set(roster) != remaining or set(p.get("wrapped") or {}) != remaining:
            raise HTTPException(409, "the team's devices changed; check the team again")
        for did, r in roster.items():
            d = devices[did]
            if (r.get("user"), r.get("encPk"), r.get("signPk")) != (d["user_id"], d["enc_pk"], d["sign_pk"]):
                raise HTTPException(409, "the team's devices changed; check the team again")
        members = {m["user_id"]: m for m in await db.all_(conn, sa.select(db.team_members).where(TM.team_id == tid))}
        if not members[c.id]["admin"] and any(
                devices[d]["user_id"] != c.id and members.get(devices[d]["user_id"], {}).get("member")
                for d in removed):
            raise HTTPException(403, "only an admin can remove other members or their devices")
        try:
            nacl.signing.VerifyKey(b64d(c.device["signPk"])).verify(
                json.dumps({"kind": "rotate", **p}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
                b64d(b.signature))
        except (nacl.exceptions.BadSignatureError, ValueError, TypeError):
            raise HTTPException(400, "invalid signature")
        now = time.time()
        await conn.execute(sa.update(db.team_devices).where(TD.team_id == tid, TD.device_id.in_(removed))
                           .values(removed_at=now, recovery=None))
        users_left = {devices[d]["user_id"] for d in remaining}
        if not any(m["member"] and m["admin"] and u in users_left for u, m in members.items()):
            raise HTTPException(409, "the team would have no admin; make another member admin first")
        await end_membership(conn, tid, {u for u, m in members.items() if m["member"] and u not in users_left})
        await conn.execute(sa.delete(db.invites).where(I.team_id == tid))
        await conn.execute(sa.update(db.teams).where(db.teams.c.id == tid).values(key_version=p["version"]))
        await conn.execute(sa.insert(db.team_keys).values(team_id=tid, version=p["version"], by=c.device["id"],
                                                          payload=p, signature=b.signature, created_at=now))
        view = await team_view(conn, {**team, "key_version": p["version"]})
    for did in removed:
        presence.pop(did, None)
        notify_device(did)
    await notify(tid)
    return view


async def require_admin(conn: AsyncConnection, tid: str, c: Caller) -> dict:
    team = await team_access(conn, tid, c, lock=True)
    if not (await conn.execute(sa.select(TM.admin).where(TM.team_id == tid, TM.user_id == c.id))).scalar():
        raise HTTPException(403, f"only an admin of the {unit()} can do this")
    return team


class AdminIn(BaseModel):
    user: str
    admin: bool


@router.post("/api/teams/{tid}/admins")
async def set_admin(tid: str, b: AdminIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        team = await require_admin(conn, tid, c)
        here = TM.team_id == tid, TM.user_id == b.user, TM.member
        if not (await conn.execute(sa.update(db.team_members).where(*here).values(admin=b.admin))).rowcount:
            raise HTTPException(404, "no such member in the team")
        if not (await conn.execute(sa.select(sa.func.count()).select_from(db.team_members)
                                   .where(TM.team_id == tid, TM.member, TM.admin))).scalar_one():
            raise HTTPException(409, "the team must keep at least one admin")
        view = await team_view(conn, team)
    await notify(tid)
    return view


def unit() -> str:
    return "task" if CONFIG.lite else "team"


async def check_can_leave(conn: AsyncConnection, tid: str, user: str) -> None:
    rows = await db.all_(conn, sa.select(TM.user_id, TM.admin).where(TM.team_id == tid, TM.member))
    if [r["user_id"] for r in rows] == [user]:
        raise HTTPException(409, f"you are the {unit()}'s only member: delete the {unit()} instead")
    if [r["user_id"] for r in rows if r["admin"]] == [user]:
        raise HTTPException(409, f"you are the {unit()}'s only admin: make another member admin first")


async def leave(conn: AsyncConnection, tid: str, user: str) -> None:
    await check_can_leave(conn, tid, user)
    await end_membership(conn, tid, {user})


@router.post("/api/teams/{tid}/leave")
async def leave_team(tid: str, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await team_access(conn, tid, c, lock=True)
        await leave(conn, tid, c.id)
    await notify(tid)
    tell_users([c.id])  # the member's other devices, no longer told about the team, forget what they knew of it
    return {"left": True}


async def delete_team_data(conn: AsyncConnection, tid: str) -> list[str]:
    members = await team_member_ids(conn, tid)
    items = sa.union(sa.select(db.tasks.c.id).where(db.tasks.c.team_id == tid),
                     sa.select(db.sessions.c.id).where(db.sessions.c.team_id == tid))
    await conn.execute(sa.delete(db.seen).where(db.seen.c.item.in_(items)))
    await conn.execute(sa.delete(db.teams).where(db.teams.c.id == tid))
    return members


def tell_users(users: list[str]) -> None:
    for q, (user, _device) in list(clients.items()):
        if user in users:
            q.put_nowait("update:")


async def unused_teams(conn: AsyncConnection, before: float) -> list[str]:
    """Teams with nothing new since `before`: no task, chat message, shared context or member after it."""
    activity = sa.union_all(
        sa.select(db.teams.c.id.label("team"), db.teams.c.created_at.label("at")),
        sa.select(TM.team_id, TM.joined_at),
        sa.select(db.tasks.c.team_id, db.tasks.c.updated_at),
        sa.select(db.tasks.c.team_id, db.chat_entries.c.at).join(db.tasks, db.tasks.c.id == db.chat_entries.c.task_id),
        sa.select(db.sessions.c.team_id, sa.func.coalesce(db.sessions.c.context_updated_at,
                                                          db.sessions.c.registered_at)),
    ).subquery()
    last = sa.select(activity.c.team).group_by(activity.c.team).having(sa.func.max(activity.c.at) < before)
    return list((await conn.execute(last)).scalars())


async def delete_unused_teams(now: float) -> int:
    """On a try-it-out server (COLLAB_RETENTION_DAYS), delete the teams nobody has used for that many days."""
    if not CONFIG.retention_days:
        return 0
    async with db.transaction() as conn:
        old = await unused_teams(conn, now - CONFIG.retention_days * 24 * 3600)
        members = [m for tid in old for m in await delete_team_data(conn, tid)]
    tell_users(members)
    return len(old)


@router.delete("/api/teams/{tid}")
async def delete_team(tid: str, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        await require_admin(conn, tid, c)
        members = await delete_team_data(conn, tid)
    tell_users(members)
    return {"deleted": True}


@router.post("/api/me/delete")
async def delete_account(c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        teams = list((await conn.execute(sa.select(TM.team_id).where(TM.user_id == c.id, TM.member)
                                         .order_by(TM.team_id))).scalars())
        alone, deleted = [], []
        for tid in teams:
            await conn.execute(sa.select(db.teams.c.id).where(db.teams.c.id == tid).with_for_update())
            members = await team_member_ids(conn, tid)
            if members == [c.id]:
                alone.append(tid)
            else:
                await check_can_leave(conn, tid, c.id)
        for tid in teams:
            if tid in alone:
                deleted += await delete_team_data(conn, tid)
            else:
                await leave(conn, tid, c.id)
        own = db.sessions.c.owner == c.id
        for tid in (await conn.execute(sa.select(db.sessions.c.team_id).distinct().where(own))).scalars():
            await stop_sharing(conn, tid, own)
        await conn.execute(sa.delete(db.sessions).where(own))
        await conn.execute(sa.update(db.team_members).where(TM.user_id == c.id).values(profile=None))
        await conn.execute(sa.update(db.team_devices).where(TD.user_id == c.id).values(label=None))
        await conn.execute(sa.delete(db.notifications).where(db.notifications.c.user_id == c.id))
        await conn.execute(sa.delete(db.seen).where(db.seen.c.user_id == c.id))
        await conn.execute(sa.delete(db.tokens).where(db.tokens.c.user_id == c.id))
        await conn.execute(sa.update(db.devices).where(db.devices.c.user_id == c.id, db.devices.c.revoked_at.is_(None))
                           .values(revoked_at=time.time()))
        await conn.execute(sa.update(db.users).where(db.users.c.id == c.id).values(email_hash=None))
    for q, (user, _device) in list(clients.items()):
        if user == c.id:
            q.put_nowait(CLOSE)
    await notify(*[t for t in teams if t not in alone])
    return {"deleted": True}


@router.get("/api/teams/{tid}/state")
async def team_state(tid: str, since: int = 0, known: str = "", c: Caller = Depends(caller)):
    """known: tasks whose details the gateway kept from an earlier read; details never change, so with since they are
    left out of those tasks (a task made with documents carries them in its details)."""
    n = db.notifications.c
    async with db.read() as conn:
        team = await team_access(conn, tid, c)
        since = since if 0 < since <= team["rev"] else 0
        tasks = await team_tasks(conn, tid, since)
        if since and known:
            kept = set(known.split(","))
            tasks = [{k: v for k, v in t.items() if k != "details"} if t["id"] in kept else t for t in tasks]
        notes = await db.all_(conn, sa.select(db.notifications).where(n.user_id == c.id, n.team_id == tid,
                                                                      n.rev > since).order_by(n.seq.desc()))
        seen = list((await conn.execute(sa.select(db.seen.c.item).where(db.seen.c.user_id == c.id))).scalars())
        return {"team": await team_view(conn, team), "me": public_user(c.user), "seen": seen, "rev": team["rev"],
                "since": since, "tasks": tasks,
                "sessions": await team_sessions(conn, tid),
                "notifications": [notification_view(x) for x in notes],
                "jira": team["jira"]}


class TeamIdIn(BaseModel):
    team: str


@router.post("/api/notifications/read")
async def read_notifications(b: TeamIdIn, c: Caller = Depends(caller)):
    n = db.notifications.c
    async with db.transaction() as conn:
        await team_access(conn, b.team, c, lock=True)
        await conn.execute(sa.update(db.notifications).where(n.user_id == c.id, n.team_id == b.team,
                                                             n.kind != "message", ~n.read)
                           .values(read=True, rev=await next_rev(conn, b.team)))
    await notify(b.team)
    return {"read": True}


class SeenIn(BaseModel):
    ids: list[str]


@router.post("/api/seen")
async def mark_seen(b: SeenIn, c: Caller = Depends(caller)):
    async with db.transaction() as conn:
        for item in dict.fromkeys(b.ids):
            check_id(item, "id")
            await conn.execute(db.insert_ignore(db.seen, user_id=c.id, item=item))
        count = (await conn.execute(sa.select(sa.func.count()).select_from(db.seen)
                                    .where(db.seen.c.user_id == c.id))).scalar_one()
    return {"seen": count}
