# /// script
# requires-python = ">=3.11"
# dependencies = ["fastapi", "uvicorn", "httpx", "pynacl>=1.6", "keyring"]
# ///
import asyncio
import base64
import contextlib
import contextvars
import copy
import functools
import fcntl
import html
import json
import mimetypes
import os
import re
import secrets
import socket
import sys
import tempfile
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

import e2e
import fresh
import github
import office
import local
import sync

STATIC = Path(__file__).parent / "static"
SETTINGS_FILE = local.STATE / "settings.json"
LOCK_FILE = local.STATE / "gateway.lock"
RECONNECT_DELAY_SECONDS = 2
# the server writes a keepalive on an idle event stream every 20 seconds: a stream silent for longer than this is taken
# as dead (a NAT or proxy dropped it without closing it), so events may be missed and checked views are not trusted
STREAM_SILENCE_SECONDS = 70
NOTICES_KEPT = 200
ROTATE_ATTEMPTS = 3
INVITE_PREFIX = "collab-invite:"
UNREADABLE = "(cannot be decrypted on this device)"
JIRA_POLL_SECONDS = 30
JIRA_FULL_CHECK_SECONDS = 600
CHAT_PAGE = 50
JIRA_DONE = "done"


class TeamError(Exception):
    pass


def fail(status: int, detail: str):
    raise HTTPException(status, detail)


def settings() -> dict:
    return local.read_json(SETTINGS_FILE)


def save_settings(**changes) -> None:
    local.write_private(SETTINGS_FILE, json.dumps({**settings(), **changes}))


problems: contextvars.ContextVar[list | None] = contextvars.ContextVar("problems", default=None)


def problem(text: str) -> None:
    print(f"collab gateway: check failed: {text}", file=sys.stderr, flush=True)
    found = problems.get()
    if found is not None and text not in found:
        found.append(text)


class Gateway:
    def __init__(self, server: str, port: int):
        self.server, self.port = server, port
        self.lite = local.lite()
        self.keychain = e2e.Keychain(f"collab/{local.PROFILE}/{server}")
        stored = self.keychain.get("device")
        self.device = e2e.Device.from_json(stored) if stored else None
        self.session = self.keychain.get("session")
        self.pin = local.server_pin()
        self.http = httpx.AsyncClient(base_url=server, timeout=60, verify=local.ssl_context() or True)
        self.teams: dict[str, dict] = {}
        self.states: dict[str, dict] = {}
        self.opened: dict[str, dict] = {}
        self.task_team: dict[str, str] = {}
        self.session_team: dict[str, str] = {}
        self.locals: set[asyncio.Queue] = set()
        self.reported: list[str] | None = None
        self.login: dict | None = None
        self.login_secret: tuple[str, e2e.Device] | None = None
        self.session_owner: dict[str, str] = {}
        self.connected = asyncio.Event()
        self.jira_http = httpx.AsyncClient(follow_redirects=True)
        self.jira_wake = asyncio.Event()
        self.jira_polled: dict[str, tuple[tuple[str, str], float]] = {}
        self.jira_checked: dict[str, tuple[tuple[str, str], float]] = {}
        self.departures: set[str] = set()
        self.jira_errors: dict[str, str] = {}
        self.local_sessions: dict[str, dict] = settings().get("localSessions", {})
        # lite: each project folder's task (None: the folder stays private), so a conversation started there is linked
        self.folder_tasks: dict[str, str | None] = settings().get("folderTasks", {})
        self.team_repos: dict[str, str] = settings().get("teamRepos", {})  # a task's team -> owner/name on GitHub
        self.repo_members: dict[str, list[str]] = settings().get("repoMembers", {})  # repo -> GitHub logins added
        self.granting = asyncio.Lock()
        self.asking: set[str] = set()
        self.background: set[asyncio.Task] = set()
        # teams whose checked view is still the server's: read while the event stream was connected, and no change of
        # the team was announced on it, nor made by this gateway, since. Those are not read again on each request.
        self.current: set[str] = set()
        # the same for a team's whole state (tasks, chat, conversations), and for the list of this device's teams
        self.fresh: dict[str, dict] = {}
        self.ids: list[str] | None = None
        self.changes = 0
        self.heard = 0.0  # time.monotonic() of the event stream's last line


    @property
    def me(self) -> dict:
        if not self.session or not self.device or not self.device.id:
            fail(401, f"not signed in; run {local.CLI} login")
        return self.session["user"]

    async def api(self, method: str, route: str, **kwargs):
        self.me
        headers = {**kwargs.pop("headers", {}), "authorization": f"Bearer {self.session['token']}"}
        writes, views = method != "GET", not route.startswith(KEEPS_TEAMS)
        # a change of one task or conversation changes the state of its team alone (when it is known)
        tid = None if views else self.team_of_route(route)
        if writes:
            self.changed(tid, views=views)
        try:
            r = await self.http.request(method, route, headers=headers, **kwargs)
        except httpx.HTTPError as e:
            fail(502, f"the collab server is not reachable: {e}")
        finally:
            if writes:  # also what was read while it ran may be from before it
                self.changed(tid, views=views)
        if r.status_code == 401:
            self.signed_out()
        if r.is_error:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            fail(r.status_code, detail if isinstance(detail, str) else f"collab server: HTTP {r.status_code}")
        return r

    async def get(self, route: str, **kwargs):
        return (await self.api("GET", route, **kwargs)).json()

    async def post(self, route: str, body: dict | None = None, **kwargs):
        return (await self.api("POST", route, json=body, **kwargs)).json()

    def team_of_route(self, route: str) -> str | None:
        parts = route.split("/")
        if len(parts) > 4 and parts[2] == "tasks":
            return self.task_team.get(parts[3])
        if len(parts) > 4 and parts[2] == "sessions":
            return self.session_team.get(parts[3])
        return None

    def changed(self, tid: str | None = None, views: bool = True) -> None:
        """A team (or, without tid, any team) changed: its state, and unless views is False its view and the list of
        teams, are read (and checked) again when next used. What was read before this, but is still on its way, is not
        taken as current either."""
        self.changes += 1
        if tid:
            self.fresh.pop(tid, None)
            if views:
                self.current.discard(tid)
                if self.ids is not None and tid not in self.ids:
                    self.ids = None
        else:
            self.fresh.clear()
            if views:
                self.current.clear()
                self.ids = None

    def signed_out(self) -> None:
        self.session = None
        self.keychain.delete("session")
        self.changed()
        self.teams.clear()
        self.states.clear()
        self.opened.clear()
        broadcast("update")


    def stored_keys(self, tid: str) -> dict[int, bytes]:
        return {int(v): e2e.b64d(k) for v, k in (self.keychain.get(f"team:{tid}") or {}).items()}

    def store_keys(self, tid: str, keys: dict[int, bytes]) -> None:
        self.keychain.set(f"team:{tid}", {str(v): e2e.b64e(k) for v, k in sorted(keys.items())})

    async def team(self, tid: str, view: dict | None = None, read_at: int | None = None) -> dict:
        """The team, checked: its keys and trusted devices from its whole history. The check runs again only when the
        key version or the devices change. read_at: self.changes when `view` was requested from the server."""
        if view is None:
            cached = self.teams.get(tid)
            if cached and tid in self.current and self.listening():
                await self.own_profile(tid, cached["view"])
                return cached
            read_at = self.changes
            view = next((v for v in await self.get("/api/teams") if v["id"] == tid), None)
            if view is None:
                fail(404, "this device is not in that team")
        check = json.dumps([view["keyVersion"], [(d["id"], d["stamp"], d.get("removedAt")) for d in view["devices"]]])
        cached = self.teams.get(tid)
        if cached and cached["check"] == check:
            cached["view"] = view
            self.open_view(tid, view)
            await self.own_profile(tid, view)
            self.still_current(tid, read_at)
            return cached
        k = await self.get(f"/api/teams/{tid}/keys")
        if k["keyVersion"] != view["keyVersion"]:
            view = next((v for v in await self.get("/api/teams") if v["id"] == tid), view)
        packages = {p["version"]: p for p in k["packages"]}
        stored = self.stored_keys(tid)
        newest = settings().get("versions", {}).get(tid, 0)
        try:
            keys = self.fill_keys(tid, view, packages, stored, k.get("recovery"), newest)
            roster, untrusted, known = replay(tid, view, packages, keys)
        except (TeamError, e2e.DecryptError) as e:
            fail(409, f"team {tid} failed its checks and is not used: {e}")
        if self.device.id not in roster:
            fail(409, "this device is not among the team's checked devices")
        if keys != stored:
            self.store_keys(tid, keys)
        current = view["keyVersion"]
        if newest != current:
            save_settings(versions={**settings().get("versions", {}), tid: current})
        if (k.get("recovery") or {}).get("version") != current:
            with contextlib.suppress(HTTPException):
                await self.post(f"/api/teams/{tid}/recovery", self.recovery(tid, current, keys[current]))
        self.teams[tid] = {"view": view, "roster": roster, "untrusted": untrusted, "known": known, "keys": keys,
                           "packages": packages, "check": check}
        self.open_view(tid, view)
        await self.own_profile(tid, view)
        self.note_changes(tid, view, roster)
        self.still_current(tid, read_at)
        return self.teams[tid]

    def still_current(self, tid: str, read_at: int | None) -> None:
        if read_at is not None and read_at == self.changes and self.listening():
            self.current.add(tid)

    def listening(self) -> bool:
        """The event stream is connected and was heard from recently, so a change of a team would have been announced.
        (A server without keepalives is heard from only when something changes: its views are then reused for a
        while after an event, and otherwise read again, as before.)"""
        return self.connected.is_set() and time.monotonic() - self.heard < STREAM_SILENCE_SECONDS

    def open_view(self, tid: str, view: dict) -> None:
        for uid, u in view["users"].items():
            p = self.dec_json(tid, u.get("profile"), "profile", uid, "profile", None, uid) or {}
            u.update(name=p.get("name") or uid, email=p.get("email", ""), github=p.get("github", ""),
                     repo=p.get("repo", ""))
        view["labels"] = {d["id"]: self.dec(tid, d["label"], "device", d["id"], "label", author=d["user"])
                          for d in view["devices"] if d.get("label")}

    async def own_profile(self, tid: str, view: dict) -> None:
        me = self.me
        profile = {"name": me["name"], "email": me.get("email", ""), "github": me.get("github", ""),
                   "repo": self.team_repos.get(tid, "")}
        mine = view["users"].get(me["id"], {})
        if {k: mine.get(k) for k in profile} == profile and self.device.id in view["labels"]:
            return
        with contextlib.suppress(HTTPException):
            await self.post(f"/api/teams/{tid}/profile", {
                "profile": self.enc(tid, profile, "profile", me["id"], "profile"),
                "label": self.enc(tid, socket.gethostname(), "device", self.device.id, "label")})
            mine.update(profile)
            view["labels"][self.device.id] = socket.gethostname()

    def note_changes(self, tid: str, view: dict, roster: dict) -> None:
        s = settings()
        before = s.get("known", {}).get(tid)
        now = sorted(roster)
        if before == now:
            return
        if before is not None:
            devices = {d["id"]: d for d in view["devices"]}
            labels, users = view.get("labels", {}), view["users"]

            def name(uid: str) -> str:
                return users.get(uid, {}).get("name", uid)

            had = {devices[d]["user"] for d in before if d in devices}
            # lite: each task is a team of its own, so the notice names the task (a developer has several)
            where = self.dec(tid, view["name"], "team", tid, "name") if self.lite else "the team"
            texts = []
            for did in sorted(set(now) - set(before)):
                user, label = roster[did]["user"], labels.get(did, did)
                if user == self.me["id"]:
                    texts.append(f"A new device ({label}) was added to your account. If it was not you, remove it in Team.")
                elif user in had:
                    texts.append(f"{name(user)} added a device ({label})")
                else:
                    texts.append(f"{name(user)} joined {where}")
            for did in sorted(set(before) - set(now)):
                if did in devices:
                    texts.append(f"{name(devices[did]['user'])}'s device ({labels.get(did, did)}) was removed from "
                                 f"{where}")
            notices = s.get("notices", {})
            notices[tid] = (notices.get(tid, []) + [
                {"id": f"local-{e2e.new_id()}", "kind": "team", "task": None, "count": 1, "at": time.time(),
                 "read": False, "actor": "", "text": t} for t in texts])[-NOTICES_KEPT:]
            save_settings(notices=notices)
        save_settings(known={**settings().get("known", {}), tid: now})

    def fill_keys(self, tid: str, view: dict, packages: dict, keys: dict[int, bytes], recovery: dict | None,
                  newest: int = 0) -> dict:
        keys = dict(keys)
        did = self.device.id
        if not keys:
            if not recovery or not e2e.verify(self.device.sign_pk, "recovery", {
                    "team": tid, "device": did, "version": recovery["version"], "box": recovery["box"]},
                    recovery["signature"]):
                raise TeamError("this device has no key of the team")
            keys[recovery["version"]] = self.device.unseal(recovery["box"])
        if max(max(keys), newest) > view["keyVersion"]:
            raise TeamError(f"the server shows key version {view['keyVersion']}, older than the "
                            f"{max(max(keys), newest)} this laptop has seen")
        for v in range(max(keys) + 1, view["keyVersion"] + 1):
            sealed = ((packages.get(v) or {}).get("payload") or {}).get("wrapped", {}).get(did)
            if not sealed:
                raise TeamError(f"key version {v} was not given to this device")
            keys[v] = self.device.unseal(sealed)
        for v in range(max(keys), 1, -1):
            if v - 1 not in keys:
                p = (packages.get(v) or {}).get("payload")
                if not p:
                    raise TeamError(f"the server has no package for key version {v}")
                keys[v - 1] = e2e.decrypt({v: keys[v]}, p["previous"], e2e.history_aad(tid, v))
        return keys

    def recovery(self, tid: str, version: int, key: bytes) -> dict:
        box = e2e.seal(self.device.enc_pk, key)
        return {"version": version, "box": box,
                "signature": self.device.sign("recovery", {"team": tid, "device": self.device.id, "version": version,
                                                           "box": box})}


    def keys(self, tid: str) -> tuple[dict[int, bytes], int]:
        t = self.teams.get(tid)
        if not t:
            fail(409, "the team is not loaded")
        return t["keys"], t["view"]["keyVersion"]

    def enc(self, tid: str, value, kind: str, oid: str, field: str, **extra) -> str:
        return self.seal(*self.keys(tid), tid, value, kind, oid, field, **extra)

    def seal(self, keys: dict[int, bytes], version: int, tid: str, value, kind: str, oid: str, field: str, **extra):
        aad = f"{tid}|{kind}|{oid}|{field}"
        env = {"v": value, "d": self.device.id, "t": time.time(), **extra}
        env["s"] = self.device.sign("value", {"aad": aad, **env})
        return e2e.encrypt_json(keys, version, env, aad)

    def unseal(self, tid: str, value, kind: str, oid: str, field: str, author: str | None = None) -> dict | None:
        aad, what = f"{tid}|{kind}|{oid}|{field}", f"{kind} {oid} {field}"
        self.keys(tid)
        if isinstance(value, str):
            key = (self.teams[tid]["check"], value, aad, author)
            opened = self.opened.setdefault(tid, {})
            if key not in opened:
                opened[key] = self.open_value(tid, value, aad, author, what)
            env, failed = opened[key]
        else:
            env, failed = self.open_value(tid, value, aad, author, what)
        if failed:
            problem(failed)
            return None
        return copy.deepcopy(env)

    def open_value(self, tid: str, value, aad: str, author: str | None, what: str) -> tuple[dict | None, str | None]:
        try:
            env = e2e.decrypt_json(self.keys(tid)[0], value, aad)
            signature = env.pop("s")
            device = self.teams[tid]["known"].get(env.get("d"))
            if not device or not e2e.verify(device["signPk"], "value", {"aad": aad, **env}, signature):
                raise e2e.DecryptError("not signed by a device of the team")
            if author is not None and device["user"] != author:
                raise e2e.DecryptError("written by someone else than the server says")
        except (e2e.DecryptError, ValueError, KeyError, TypeError, AttributeError) as e:
            return None, f"{what}: {e}"
        return {**env, "user": device["user"]}, None

    def dec(self, tid: str, value, kind: str, oid: str, field: str, default: str = "", author: str | None = None):
        if value is None:
            return default
        env = self.unseal(tid, value, kind, oid, field, author)
        return UNREADABLE if env is None else env["v"]

    def dec_json(self, tid: str, value, kind: str, oid: str, field: str, default=None, author: str | None = None):
        if value is None:
            return default
        env = self.unseal(tid, value, kind, oid, field, author)
        return default if env is None else env["v"]

    def notice(self, tid: str, kind: str, task: str | None, text: str, many: str | None = None) -> str:
        return self.enc(tid, {"text": text, "many": many}, "notice", kind, task or "")


    def users(self, tid: str) -> dict:
        return self.teams[tid]["view"]["users"] if tid in self.teams else {}

    def member_of(self, tid: str, atlassian_id: str | None) -> str | None:
        return atlassian_id if atlassian_id in self.users(tid) else None

    def name(self, tid: str, uid: str | None) -> str:
        if uid == "jira":
            return "Jira"
        return self.users(tid).get(uid, {}).get("name") or uid or ""


gw: "Gateway" = None
# server routes whose changes leave every team's view (members, devices, keys, invites, profiles) as it was
KEEPS_TEAMS = ("/api/sessions", "/api/tasks/", "/api/presence", "/api/seen", "/api/notifications/")


def unit() -> str:
    return "task" if gw.lite else "team"


def full_mode() -> None:
    if gw.lite:
        fail(404, "this collab server runs in lite mode: it has no Atlassian sign-in or Jira")


def lite_mode() -> None:
    if not gw.lite:
        fail(404, "tasks come from the team's Jira tickets")


def replay(tid: str, view: dict, packages: dict, keys: dict[int, bytes]) -> tuple[dict, list[str]]:
    # every time a device joined: a device that was removed, or whose member left, and joined again with a new invite
    # has its earlier entries too. Each entry counts only at its own key version, and each key version's package
    # replaces the roster, so a removed device is trusted again only from a new invite signed at a later version.
    devices = sorted((e for d in view["devices"] for e in [d, *({**d, **x} for x in d.get("earlier") or [])]),
                     key=lambda d: d["addedAt"])
    roster: dict[str, dict] = {}
    known: dict[str, dict] = {}
    for v in range(1, view["keyVersion"] + 1):
        key = keys.get(v)
        if key is None:
            raise TeamError(f"key version {v} is missing")
        if v > 1:
            pkg = packages.get(v)
            p = (pkg or {}).get("payload") or {}
            signer = roster.get((pkg or {}).get("by"))
            if not signer or p.get("team") != tid or p.get("version") != v or p.get("basedOn") != v - 1 \
                    or p.get("by") != pkg["by"] or not e2e.verify(signer["signPk"], "rotate", p, pkg["signature"]):
                raise TeamError(f"key version {v} was not made by a device of the team")
            if e2e.decrypt({v: key}, p["previous"], e2e.history_aad(tid, v)) != keys[v - 1]:
                raise TeamError(f"key version {v} does not lock version {v - 1}")
            roster = {r["device"]: r for r in p.get("roster") or []}
            known.update(roster)
        for d in devices:
            if d["stampVersion"] != v or d["id"] in roster:
                continue
            if not e2e.check_stamp(key, e2e.stamp_payload(tid, d["user"], d["id"], d["encPk"], d["signPk"], v), d["stamp"]):
                continue
            inv = d.get("invite")
            if inv is None:
                trusted = v == 1 and not roster and d["user"] == view["createdBy"]
            else:
                inviter = roster.get(inv.get("by"))
                trusted = bool(inviter) and inv.get("keyVersion") == v and e2e.verify(
                    inviter["signPk"], "invite", {"team": tid, "invite": inv["id"], "emailSeal": inv.get("emailSeal"),
                                                  "keyVersion": v, "by": inv["by"]}, inv["signature"])
            if trusted:
                roster[d["id"]] = known[d["id"]] = {"device": d["id"], "user": d["user"], "encPk": d["encPk"],
                                                    "signPk": d["signPk"]}
    active = {d["id"] for d in view["devices"] if not d.get("removedAt")}
    return {k: r for k, r in roster.items() if k in active}, sorted(active - set(roster)), known


def broadcast(event: str, data: str = "") -> None:
    for q in gw.locals:
        q.put_nowait((event, data))


def running(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def presence() -> list[str]:
    for i in gw.local_sessions.values():
        if i.get("open") and i.get("pid") and not running(i["pid"]):
            i["open"] = False
    return sorted(sid for sid, i in gw.local_sessions.items() if i.get("open"))


async def push_presence(again: bool = False) -> None:
    now = presence()
    if gw.session and gw.connected.is_set() and (again or now != gw.reported):
        with contextlib.suppress(HTTPException):
            await gw.post("/api/presence", {"sessions": now})
            gw.reported = now


async def server_events() -> None:
    while True:
        if not gw.session:
            await asyncio.sleep(RECONNECT_DELAY_SECONDS)
            continue
        try:
            async with gw.http.stream("GET", "/api/events", timeout=None,
                                      headers={"authorization": f"Bearer {gw.session['token']}"}) as r:
                if r.status_code == 401:
                    gw.signed_out()
                    continue
                if r.is_error:
                    raise httpx.HTTPError(f"HTTP {r.status_code}")
                gw.changed()  # changes made while it was not connected were not announced
                gw.heard = time.monotonic()
                gw.connected.set()
                gw.reported = None
                await push_presence()
                in_background(resume_asks())
                sync_all()
                event, keepalives, lines = "message", False, r.aiter_lines()
                while True:
                    try:
                        # once the server has shown it sends keepalives, a silent stream is a dead one
                        line = await asyncio.wait_for(anext(lines), STREAM_SILENCE_SECONDS if keepalives else None)
                    except StopAsyncIteration:
                        break
                    except TimeoutError:
                        raise httpx.ReadTimeout("no keepalive from the server; connecting again") from None
                    gw.heard = time.monotonic()
                    if line.startswith(":"):
                        keepalives = True
                    elif not line:
                        event = "message"
                    elif line.startswith("event:"):
                        event = line.removeprefix("event:").strip()
                    elif line.startswith("data:"):
                        server_event(event, line.removeprefix("data:").strip())
        except httpx.HTTPError as e:
            print(f"collab gateway: server events: {e}", file=sys.stderr, flush=True)
        gw.connected.clear()
        gw.changed()
        await asyncio.sleep(RECONNECT_DELAY_SECONDS)


def server_event(event: str, data: str) -> None:
    """One event from the server: a conversation's new context, or a change of a team ("update:TEAM") or of the
    member's teams ("update:")."""
    if event == "context":
        # a conversation's new context changes its context status in the states that show it, nothing else
        for tid in [tid for tid, s in gw.fresh.items() if data in s["sessions"]]:
            gw.changed(tid, views=False)
        broadcast("context", data)
        return
    gw.changed(data.partition(":")[2] or None)
    broadcast("update")
    if gw.lite and gw.team_repos:
        in_background(grant_repo_access())


app = FastAPI()


def cookie_name() -> str:
    return f"collab_{gw.port}"


@app.exception_handler(e2e.KeychainUnavailable)
async def keychain_unreachable(_request: Request, e: e2e.KeychainUnavailable):
    print(f"collab gateway: {e}", file=sys.stderr, flush=True)
    return JSONResponse({"detail": f"the OS keychain is not reachable: unlock it, then run {local.CLI} status"}, 503)


@app.middleware("http")
async def protect(request: Request, call_next):
    hosts = {f"127.0.0.1:{gw.port}", f"localhost:{gw.port}"}
    if request.headers.get("host") not in hosts:
        return JSONResponse({"detail": "wrong host"}, 403)
    origin = request.headers.get("origin")
    if origin and origin not in {f"http://{h}" for h in hosts}:
        return JSONResponse({"detail": "cross-site requests are not allowed"}, 403)
    path = request.url.path
    token = local.local_token()
    auth = request.headers.get("authorization", "")
    ok = auth == f"Bearer {token}" or request.cookies.get(cookie_name()) == token
    if path in ("/open", "/local/login/done") or (path == "/" and not ok):
        return await call_next(request)
    if not ok:
        return JSONResponse({"detail": f"open the collab UI with {local.CLI} ui"}, 401)
    return await call_next(request)


@app.get("/open")
async def open_ui(k: str = "", task: str = ""):
    if k != local.local_token():
        return HTMLResponse(f"Invalid link. Run {local.CLI} ui.", 403)
    r = RedirectResponse(f"/?task={urllib.parse.quote(task)}" if task else "/", 303)
    r.set_cookie(cookie_name(), k, httponly=True, samesite="strict", max_age=365 * 24 * 3600, path="/")
    return r


@app.get("/")
async def index(request: Request):
    if request.cookies.get(cookie_name()) != local.local_token():
        return HTMLResponse("<!doctype html><meta charset=utf-8><title>collab</title><body style=\"font:15px system-ui;"
                            "background:#141415;color:#ededed;padding:48px\">Open the collab UI from a terminal with "
                            f"<code>{local.CLI} ui</code>; this browser then opens task links directly.")
    return HTMLResponse((STATIC / "index.html").read_text(), headers={"cache-control": "no-store"})


@app.get("/local/ping")
async def ping():
    return {"ok": True, "profile": local.PROFILE}


@app.get("/local/status")
async def status():
    teams = []
    if gw.session:
        with contextlib.suppress(HTTPException):
            read_at = gw.changes
            views = await gw.get("/api/teams")

            async def checked(v: dict) -> dict | None:
                with contextlib.suppress(HTTPException):
                    await gw.team(v["id"], v, read_at)
                    return {"id": v["id"], "name": gw.dec(v["id"], v["name"], "team", v["id"], "name")}

            teams = [t for t in await asyncio.gather(*(checked(v) for v in views)) if t]
    return {"server": gw.server, "mode": "lite" if gw.lite else "full", "profile": local.PROFILE, "port": gw.port,
            "signedIn": bool(gw.session),
            "user": (gw.session or {}).get("user"), "device": gw.device.id if gw.device else None,
            "login": gw.login, "teams": teams, "activeTeam": active_team(teams),
            "uiUrl": f"http://127.0.0.1:{gw.port}"}


def active_team(teams: list[dict]) -> str | None:
    chosen = settings().get("activeTeam")
    ids = [t["id"] for t in teams]
    return chosen if chosen in ids else (ids[0] if ids else None)


async def team_ids() -> list[str]:
    if gw.ids is not None and gw.listening():
        return list(gw.ids)
    read_at = gw.changes
    ids = [v["id"] for v in await gw.get("/api/teams")]
    if read_at == gw.changes and gw.listening():
        gw.ids = ids
    return list(ids)


async def current_team(team: str | None = None) -> str:
    ids = await team_ids()
    tid = team or active_team([{"id": i} for i in ids])
    if not tid or tid not in ids:
        fail(409, "you are not in a team yet: create one, or join with an invite link" if not gw.lite
             else "give the task")
    return tid


@app.post("/local/login")
async def login():
    if gw.lite:
        fail(400, f"this collab server has no Atlassian sign-in: sign in with your name ({local.CLI} login)")
    device = gw.device or e2e.Device.new()
    try:
        r = await gw.http.post("/auth/start", json={"encPk": device.enc_pk, "signPk": device.sign_pk, "port": gw.port})
    except httpx.HTTPError as e:
        fail(502, f"the collab server is not reachable: {e}")
    if r.is_error:
        fail(r.status_code, r.json().get("detail", f"HTTP {r.status_code}"))
    start = r.json()
    gw.login = {"state": "pending", "url": start["url"], "error": None}
    gw.login_secret = (start["id"], device)
    return gw.login


DONE_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>collab · {title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
  :root {{
    --sunken: #0f0f10; --bg: #141415; --panel: #19191b; --line: rgba(237, 237, 237, .08);
    --text: #ededed; --muted: #a1a1a6; --faint: #85858b; --ok: #4cc38a; --danger: #e5484d;
    --sans: 'IBM Plex Sans', system-ui, sans-serif; --mono: 'IBM Plex Mono', ui-monospace, monospace;
    --ease: cubic-bezier(0.22, 1, 0.36, 1);
    color-scheme: dark;
  }}
  * {{ box-sizing: border-box; margin: 0; }}
  body {{
    min-height: 100vh; display: grid; place-items: center; padding: 24px;
    background: radial-gradient(ellipse at top, #1c1c1f 0%, var(--bg) 60%) fixed;
    color: var(--text); font: 14px/20px var(--sans); -webkit-font-smoothing: antialiased;
  }}
  .card {{
    width: 100%; max-width: 420px; padding: 40px 32px 32px; text-align: center;
    background: var(--panel); border: 1px solid var(--line); border-radius: 16px;
    box-shadow: 0 24px 64px rgba(0, 0, 0, .4);
    animation: rise 400ms var(--ease) both;
  }}
  .mark {{
    width: 56px; height: 56px; margin: 0 auto 24px; display: grid; place-items: center; border-radius: 50%;
    color: var(--{tone}); background: color-mix(in srgb, var(--{tone}) 12%, transparent);
    border: 1px solid color-mix(in srgb, var(--{tone}) 35%, transparent);
  }}
  .mark svg {{ width: 24px; height: 24px; fill: none; stroke: currentColor; stroke-width: 2;
               stroke-linecap: round; stroke-linejoin: round; }}
  .mark path {{ stroke-dasharray: 1; stroke-dashoffset: 1; animation: draw 500ms 200ms var(--ease) forwards; }}
  h1 {{ font-size: 20px; line-height: 28px; font-weight: 500; overflow-wrap: anywhere; }}
  p {{ margin-top: 8px; color: var(--muted); overflow-wrap: anywhere; }}
  footer {{ margin-top: 32px; padding-top: 16px; border-top: 1px solid var(--line);
            font: 12px/16px var(--mono); color: var(--faint); }}
  @keyframes rise {{ from {{ opacity: 0; transform: translateY(8px); }} }}
  @keyframes draw {{ to {{ stroke-dashoffset: 0; }} }}
  @media (prefers-reduced-motion: reduce) {{
    .card, .mark path {{ animation: none; stroke-dashoffset: 0; }}
  }}
</style>
</head>
<body>
<main class="card">
  <div class="mark"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="{icon}" pathLength="1"/></svg></div>
  <h1>{title}</h1>
  <p>{text}</p>
  <footer>collab</footer>
</main>
</body>
</html>"""


def done_page(title: str, text: str, status: int = 200) -> HTMLResponse:
    ok = status < 400
    return HTMLResponse(DONE_PAGE.format(
        title=html.escape(title), text=html.escape(text), tone="ok" if ok else "danger",
        icon="M5 12.5l4.5 4.5L19 7.5" if ok else "M7 7l10 10M17 7L7 17"), status)


@app.get("/local/login/done")
async def login_done(id: str = "", code: str = "", error: str = ""):
    pending = gw.login_secret
    if not pending or not gw.login or gw.login["state"] != "pending" or not secrets.compare_digest(pending[0], id):
        return done_page("Not signed in", f"This sign-in was not started on this laptop. Run {local.CLI} login here.",
                         400)
    gw.login_secret = None
    if error:
        gw.login.update(state="failed", error=error)
        return done_page("Not signed in", error, 400)
    try:
        r = await gw.http.post("/auth/finish", json={"id": id, "code": code})
    except httpx.HTTPError as e:
        gw.login.update(state="failed", error=f"the collab server is not reachable: {e}")
        return done_page("Not signed in", gw.login["error"], 502)
    if r.is_error:
        gw.login.update(state="failed", error=r.json().get("detail", f"HTTP {r.status_code}"))
        return done_page("Not signed in", gw.login["error"], 400)
    result, device = r.json(), pending[1]
    device.id = result["device"]
    gw.keychain.set("device", device.to_json())
    gw.device = device
    gw.session = {"token": result["token"], "user": result["user"]}
    gw.changed()  # another account or device: no view checked before is reused
    gw.keychain.set("session", gw.session)
    gw.login.update(state="done")
    broadcast("update")
    return done_page(f"Signed in as {result['user']['name']}", "You can close this tab and return to the terminal.")


@app.post("/local/register")
async def register(request: Request):
    lite_mode()
    name = str((await body(request)).get("name") or (gw.session or {}).get("user", {}).get("name") or "").strip()
    if not name:
        fail(400, "name is required")
    device = gw.device or e2e.Device.new()
    at = time.time()
    signature = device.sign("register", {"encPk": device.enc_pk, "signPk": device.sign_pk, "server": gw.server,
                                         "at": at})
    try:
        r = await gw.http.post("/auth/register", json={"encPk": device.enc_pk, "signPk": device.sign_pk, "at": at,
                                                       "signature": signature})
    except httpx.HTTPError as e:
        fail(502, f"the collab server is not reachable: {e}")
    if r.is_error:
        fail(r.status_code, r.json().get("detail", f"HTTP {r.status_code}"))
    result = r.json()
    device.id = result["device"]
    gw.keychain.set("device", device.to_json())
    gw.device = device
    gw.session = {"token": result["token"], "user": {"id": result["user"]["id"], "name": name, "email": ""}}
    gw.changed()  # another account or device: no view checked before is reused
    gw.keychain.set("session", gw.session)
    broadcast("update")
    return {"signedIn": True, "user": gw.session["user"]}


@app.post("/local/name")
async def rename(request: Request):
    lite_mode()
    name = str((await body(request)).get("name", "")).strip()
    if not name:
        fail(400, "name is required")
    me = gw.me
    gw.session = {**gw.session, "user": {**me, "name": name}}
    gw.keychain.set("session", gw.session)
    for tid in await team_ids():
        with contextlib.suppress(HTTPException):
            await gw.team(tid)
    broadcast("update")
    return {"name": name}


@app.post("/local/logout")
async def logout():
    if gw.session:
        with contextlib.suppress(HTTPException):
            await gw.post("/auth/logout")
        gw.signed_out()
    return {"signedIn": False}


async def body(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        fail(400, "invalid JSON")
    if not isinstance(data, dict):
        fail(400, "a JSON object is expected")
    return data


@app.post("/local/teams")
async def create_team(request: Request):
    full_mode()
    b = await body(request)
    name = str(b.get("name", "")).strip()
    if not name:
        fail(400, "name is required")
    tid, _ = await new_team(name)
    save_settings(activeTeam=tid)
    broadcast("update")
    return {"id": tid, "name": name}


async def new_team(name: str, task: dict | None = None) -> tuple[str, str | None]:
    me = gw.me
    tid, key = e2e.new_id(), e2e.new_key()
    keys = {1: key}
    gw.store_keys(tid, keys)
    d = gw.device
    stamp = e2e.stamp(key, e2e.stamp_payload(tid, me["id"], d.id, d.enc_pk, d.sign_pk, 1))
    out = {"id": tid, "name": gw.seal(keys, 1, tid, name, "team", tid, "name"), "stamp": stamp,
           "recovery": gw.recovery(tid, 1, key)}
    task_id = None
    if task is not None:
        task_id = e2e.new_id()
        out["task"] = {"id": task_id, "details": gw.seal(keys, 1, tid, task, "task", task_id, "details")}
    await gw.post("/api/teams", out)
    await gw.team(tid)
    return tid, task_id


@app.post("/api/tasks")
async def create_task(request: Request):
    lite_mode()
    b = await body(request)
    name = str(b.get("name", "")).strip()
    if not name:
        fail(400, "name is required")
    repo = ""
    if str(b.get("repo") or "").strip():
        raw = str(b["repo"]).strip()
        m = github.REPO_URL.search(raw) or re.fullmatch(r"([\w.-]+/[\w.-]+)", raw)
        if not m:
            fail(400, "the repository must be a GitHub address like https://github.com/owner/name, or owner/name")
        repo = m[1]
    docs = parse_docs(b.get("docs"))
    if sum(doc_size(d) for d in docs) > MAX_TASK_DOC_BYTES:
        fail(400, f"the documents are too big: at most {MAX_TASK_DOC_BYTES // 1000} KB in all")
    out = await make_task(name, str(b.get("description") or "").strip(), repo, docs)
    if repo:
        gw.team_repos[out["team"]] = repo
        save_settings(teamRepos=gw.team_repos)
        with contextlib.suppress(HTTPException):
            await gw.team(out["team"])
        in_background(grant_repo_access())
    return out


MAX_TASK_DOC_BYTES = 200_000


def doc_path(name: str) -> str:
    """A document's name, with the folders it was picked in (a/b/spec.md); nothing that climbs out of its folder."""
    parts = [p for p in name.replace("\\", "/").split("/") if p.strip() and p not in (".", "..")]
    return "/".join(parts)


def doc_size(d: dict) -> int:
    return len(base64.b64decode(d["data"])) if d.get("data") else len(str(d.get("text", "")).encode())


def parse_docs(picked: list | None) -> list[dict]:
    """Documents picked in the UI: text as it is, any other file as base64; Office files also keep their text."""
    docs = []
    for d in picked or []:
        dname = doc_path(str((d or {}).get("name") or ""))
        if not dname:
            continue
        if (d or {}).get("data"):  # any other file, as base64
            try:
                raw = base64.b64decode(str(d["data"]), validate=True)
            except ValueError:
                fail(400, f"{dname} could not be read")
            if raw:
                doc = {"name": dname, "data": base64.b64encode(raw).decode()}
                try:  # Word, Excel and PowerPoint files also keep their text, which Ask AI reads
                    if (text := office.text_of(dname, raw)) is not None:
                        doc["text"] = text
                except office.OfficeError as e:
                    fail(400, str(e))
                docs.append(doc)
        elif str((d or {}).get("text") or "").strip():
            docs.append({"name": dname, "text": str(d["text"])})
    return docs


async def make_task(name: str, description: str = "", repo: str = "", docs: list | None = None) -> dict:
    details = {"name": name, "description": description} | ({"repo": repo} if repo else {}) | (
        {"docs": docs} if docs else {})
    tid, task = await new_team(name, details)
    gw.task_team[task] = tid
    broadcast("update")
    return {"id": task, "team": tid, "name": name}


def task_details(tid: str, t: dict) -> dict:
    """The decrypted details a task was created with in lite: name, description, repo, docs."""
    if not t.get("details"):
        return {}
    return gw.dec_json(tid, t["details"], "task", t["id"], "details", {}, t["createdBy"]) or {}


def added_docs(tid: str, t: dict) -> list[dict]:
    """Documents added to a task after its creation, each with its name and size as its author encrypted them."""
    out = []
    for d in t.get("docs") or []:
        meta = gw.dec_json(tid, d["meta"], "taskdoc", f"{t['id']}:{d['id']}", "meta", None, d["by"])
        if isinstance(meta, dict) and meta.get("name"):
            out.append({"id": d["id"], "name": str(meta["name"]), "size": int(meta.get("size") or 0), "by": d["by"],
                        "at": d["at"]})
    return out


doc_cache: dict[tuple[str, str], dict] = {}


async def added_doc_content(tid: str, task: str, d: dict) -> dict | None:
    """An added document's content, checked to come from the member who added it; documents never change."""
    if (task, d["id"]) not in doc_cache:
        got = await gw.get(f"/api/tasks/{task}/docs/{d['id']}")
        doc = gw.dec_json(tid, got["content"], "taskdoc", f"{task}:{d['id']}", "content", None, d["by"])
        if not isinstance(doc, dict) or doc.get("name") != d["name"]:
            return None
        doc_cache[(task, d["id"])] = doc
    return doc_cache[(task, d["id"])]


async def all_docs(tid: str, t: dict) -> list[dict]:
    """A task's documents with their content: the ones it was created with, then the ones added later."""
    async def content(d: dict) -> dict | None:
        try:
            return await added_doc_content(tid, t["id"], d)
        except HTTPException:  # removed meanwhile, or the server is away: answer from the rest
            return None

    later = await asyncio.gather(*(content(d) for d in added_docs(tid, t)))
    return (task_details(tid, t).get("docs") or []) + [d for d in later if d]


@app.post("/api/tasks/{task}/docs")
async def add_task_docs(task: str, request: Request):
    lite_mode()
    tid, t = await task_of(task)
    docs = parse_docs((await body(request)).get("docs"))
    if not docs:
        fail(400, "no documents to add")
    have = [{"name": x.get("name", ""), "size": doc_size(x)} for x in task_details(tid, t).get("docs") or []] + added_docs(tid, t)
    names = {x["name"] for x in have}
    for d in docs:
        if d["name"] in names:
            fail(409, f'the task already has a document named "{d["name"]}"')
        names.add(d["name"])
    if sum(x["size"] for x in have) + sum(doc_size(d) for d in docs) > MAX_TASK_DOC_BYTES:
        fail(400, f"the documents are too big: a task holds at most {MAX_TASK_DOC_BYTES // 1000} KB in all")
    shown, me = task_name(tid, t), gw.me["name"]
    for d in docs:
        did = e2e.new_id()
        oid = f"{task}:{did}"
        await gw.post(f"/api/tasks/{task}/docs", {
            "id": did, "meta": gw.enc(tid, {"name": d["name"], "size": doc_size(d)}, "taskdoc", oid, "meta"),
            "content": gw.enc(tid, d, "taskdoc", oid, "content"),
            "notice": gw.notice(tid, "doc", task, f"{me} added {d['name']} to {shown}", f"{me} added {{n}} documents to {shown}")})
    broadcast("update")
    return {"added": [d["name"] for d in docs]}


@app.delete("/api/tasks/{task}/docs/{did}")
async def remove_task_doc(task: str, did: str):
    await task_of(task)
    await gw.api("DELETE", f"/api/tasks/{task}/docs/{did}")
    doc_cache.pop((task, did), None)
    broadcast("update")
    return {"removed": did}


@app.post("/local/team")
async def choose_team(request: Request):
    tid = (await body(request)).get("id")
    if tid not in await team_ids():
        fail(404, "this device is not in that team")
    save_settings(activeTeam=tid)
    broadcast("update")
    return {"activeTeam": tid}


@app.get("/local/team")
async def team_info(team: str | None = None, task: str | None = None):
    tid = await team_of(team, task)
    t = await gw.team(tid)
    v = t["view"]
    labels = v.get("labels", {})
    members = []
    for uid in v["members"]:
        devices = [{"id": d["id"], "label": labels.get(d["id"], ""), "addedAt": d["addedAt"],
                    "fingerprint": e2e.fingerprint(d["encPk"], d["signPk"]), "trusted": d["id"] in t["roster"],
                    "thisDevice": d["id"] == gw.device.id}
                   for d in v["devices"] if d["user"] == uid and not d.get("removedAt")]
        members.append({**v["users"].get(uid, {"id": uid}), "admin": uid in v["admins"], "devices": devices})
    return {"id": tid, "name": gw.dec(tid, v["name"], "team", tid, "name"), "keyVersion": v["keyVersion"],
            "me": gw.me["id"], "admin": gw.me["id"] in v["admins"], "members": members, "untrusted": t["untrusted"],
            "invites": [invite_out(tid, v, i) for i in v["invites"]]}


def invite_out(tid: str, view: dict, i: dict) -> dict:
    by = next((d["user"] for d in view["devices"] if d["id"] == i["by"]), None)
    return {k: i[k] for k in ("id", "createdAt", "expiresAt")} | {
        "by": gw.name(tid, by), "email": gw.dec(tid, i["emailSeal"], "invite", i["id"], "email", author=by),
        "link": local.read_json(local.INVITE_LINKS_FILE).get(i["id"])}


def remember_invite_link(iid: str, link: str | None) -> None:
    links = local.read_json(local.INVITE_LINKS_FILE)
    if link:
        links[iid] = link
    else:
        links.pop(iid, None)
    local.write_private(local.INVITE_LINKS_FILE, json.dumps(links))


async def team_of(team: str | None, task: str | None) -> str:
    if task and not team:
        return (await task_of(task))[0]
    return await current_team(team)


@app.post("/local/invites")
async def create_invite(request: Request):
    b = await body(request)
    email = str(b.get("email" if not gw.lite else "for") or "").strip()
    email = email if gw.lite else email.lower()
    tid = await team_of(b.get("team"), b.get("task"))
    t = await gw.team(tid)
    version = t["view"]["keyVersion"]
    if gw.pin:  # the server's own certificate: the link must carry its pin, so it cannot be short
        iid, secret = e2e.new_id(), os.urandom(e2e.INVITE_SECRET_BYTES)
        link = f"{INVITE_PREFIX}{gw.server}/{iid}?pin={gw.pin}#{e2e.b64e(secret)}"
    else:
        iid, code = ("".join(secrets.choice(local.INVITE_ALPHABET) for _ in range(n)) for n in (6, 10))
        secret = await asyncio.to_thread(e2e.short_invite_key, iid, code)
        link = f"{gw.server}/{iid}{code}"
    locked = e2e.lock(secret, {"team": tid, "version": version, "key": e2e.b64e(t["keys"][version])})
    seal = gw.enc(tid, email, "invite", iid, "email")
    signature = gw.device.sign("invite", {"team": tid, "invite": iid, "emailSeal": seal, "keyVersion": version,
                                          "by": gw.device.id})
    inv = await gw.post(f"/api/teams/{tid}/invites", {
        "id": iid, "email": None if gw.lite else email, "emailSeal": seal, "locked": locked, "keyVersion": version,
        "signature": signature})
    remember_invite_link(iid, link)
    broadcast("update")
    return {"link": link, "email": email,
            "expiresAt": inv["expiresAt"]}


@app.delete("/local/invites/{iid}")
async def cancel_invite(iid: str, team: str | None = None, task: str | None = None):
    tid = await team_of(team, task)
    await gw.api("DELETE", f"/api/teams/{tid}/invites/{iid}")
    remember_invite_link(iid, None)
    broadcast("update")
    return {"cancelled": True}


@app.post("/local/join")
async def join(request: Request):
    link = str((await body(request)).get("link", "")).strip()
    short = local.short_invite(link)
    if short:
        server, iid, secret_text = short
        pin = None
    else:
        rest = link.removeprefix(INVITE_PREFIX) if link.startswith(INVITE_PREFIX) else ""
        target, _, secret_text = rest.partition("#")
        target, pin = local.split_pin(target)
        server, _, iid = target.rpartition("/")
    if not (server and iid and secret_text):
        fail(400, "not an invite link (they look like https://server/k7qx2m4pa9wz3hfn, or "
                  f"{INVITE_PREFIX}https://server/id?pin=…#secret)")
    if server.rstrip("/") != gw.server:
        fail(400, f"this invite is for the collab server {server}, but this laptop uses {gw.server}")
    if pin and pin != gw.pin:
        fail(400, f"this invite names another certificate for {server} than the one this laptop trusts; if the "
                  f"server made a new one, run {local.CLI} setup with this invite link")
    me = gw.me
    inv = await gw.get(f"/api/invites/{urllib.parse.quote(iid)}")
    try:
        secret = await asyncio.to_thread(e2e.short_invite_key, iid, secret_text) if short else e2e.b64d(secret_text)
        payload = e2e.unlock(secret, inv["locked"])
    except e2e.DecryptError as e:
        fail(400, str(e))
    tid, version = inv["team"], inv["keyVersion"]
    if payload.get("team") != tid or payload.get("version") != version:
        fail(409, "the invite does not match its team")
    view, packages = inv["teamView"], {p["version"]: p for p in inv["packages"]}
    try:
        keys = gw.fill_keys(tid, view, packages, {version: e2e.b64d(payload["key"])}, None)
        roster, _, _ = replay(tid, view, packages, keys)
    except (TeamError, e2e.DecryptError) as e:
        fail(409, f"the team failed its checks: {e}")
    inviter = roster.get(inv["by"])
    if not inviter or not e2e.verify(inviter["signPk"], "invite", {
            "team": tid, "invite": inv["id"], "emailSeal": inv["emailSeal"], "keyVersion": version, "by": inv["by"]},
            inv["signature"]):
        fail(409, "the invite was not signed by a device of the team")
    gw.store_keys(tid, keys)
    d = gw.device
    stamp = e2e.stamp(keys[version], e2e.stamp_payload(tid, me["id"], d.id, d.enc_pk, d.sign_pk, version))
    await gw.post(f"/api/invites/{urllib.parse.quote(iid)}/confirm",
                  {"stamp": stamp, "stampVersion": version, "recovery": gw.recovery(tid, version, keys[version])})
    save_settings(activeTeam=tid)
    t = await gw.team(tid)
    broadcast("update")
    out = {"id": tid, "name": gw.dec(tid, t["view"]["name"], "team", tid, "name")}
    if gw.lite:
        tasks = (await server_state(tid))["tasks"]
        out["task"] = tasks[0]["id"] if tasks else None
    return out


@app.post("/local/admins")
async def set_admin(request: Request):
    b = await body(request)
    tid = await team_of(b.get("team"), b.get("task"))
    await gw.post(f"/api/teams/{tid}/admins", {"user": str(b.get("user", "")), "admin": bool(b.get("admin"))})
    gw.teams.pop(tid, None)
    broadcast("update")
    return {"admin": bool(b.get("admin"))}


def forget_team(tid: str) -> None:
    gw.changed()
    for kept in (gw.teams, gw.states, gw.opened):
        kept.pop(tid, None)
    gw.keychain.delete(f"team:{tid}")
    if settings().get("activeTeam") == tid:
        save_settings(activeTeam=None)


@app.post("/local/leave")
async def leave_team(request: Request):
    b = await body(request)
    tid = await team_of(b.get("team"), b.get("task"))
    await gw.post(f"/api/teams/{tid}/leave")
    forget_team(tid)
    broadcast("update")
    return {"left": tid}


@app.post("/local/team/delete")
async def delete_team(request: Request):
    b = await body(request)
    tid = await team_of(b.get("team"), b.get("task"))
    await gw.api("DELETE", f"/api/teams/{tid}")
    forget_team(tid)
    broadcast("update")
    return {"deleted": tid}


@app.post("/local/account/delete")
async def delete_account():
    tids = await team_ids()
    await gw.post("/api/me/delete")
    for tid in tids:
        forget_team(tid)
    gw.keychain.delete("device")
    gw.device = None
    gw.signed_out()
    return {"deleted": True}


async def complete_departures(tid: str) -> None:
    if tid in gw.departures:
        return
    gw.departures.add(tid)
    try:
        t = await gw.team(tid)
        v = t["view"]
        gone = {d["id"] for d in v["devices"] if not d.get("removedAt") and d["user"] not in v["members"]}
        if gone and (not t["untrusted"] or gw.me["id"] in v["admins"]):
            await remove_devices(tid, departed=True)
    except HTTPException as e:
        print(f"collab gateway: removing departed members of team {tid}: {e.detail}", file=sys.stderr, flush=True)
    finally:
        gw.departures.discard(tid)


@app.post("/local/remove")
async def remove(request: Request):
    b = await body(request)
    tid = await team_of(b.get("team"), b.get("task"))
    return await remove_devices(tid, user=b.get("user"), device=b.get("device"))


async def remove_devices(tid: str, user: str | None = None, device: str | None = None, departed: bool = False) -> dict:
    for attempt in range(ROTATE_ATTEMPTS):
        gw.teams.pop(tid, None)
        t = await gw.team(tid)
        v = t["view"]
        active = [d for d in v["devices"] if not d.get("removedAt")]
        chosen = {d["id"] for d in active if (device and d["id"] == device) or (user and d["user"] == user)
                  or (departed and d["user"] not in v["members"])}
        if not chosen:
            fail(404, f"no such member or device in the {unit()}")
        if gw.device.id in chosen:
            fail(400, "this device cannot remove itself; remove it from another device")
        removed = chosen | set(t["untrusted"])
        remaining = [t["roster"][d["id"]] for d in active if d["id"] not in removed]
        old, new = v["keyVersion"], v["keyVersion"] + 1
        key = e2e.new_key()
        payload = {
            "team": tid, "version": new, "basedOn": old, "by": gw.device.id, "removed": sorted(removed),
            "roster": sorted(remaining, key=lambda r: r["device"]),
            "wrapped": {r["device"]: e2e.seal(r["encPk"], key) for r in remaining},
            "previous": e2e.encrypt({new: key}, new, t["keys"][old], e2e.history_aad(tid, new)),
        }
        try:
            await gw.post(f"/api/teams/{tid}/rotate", {"payload": payload, "signature": gw.device.sign("rotate", payload)})
        except HTTPException as e:
            if e.status_code == 409 and attempt + 1 < ROTATE_ATTEMPTS:
                continue
            raise
        gw.teams.pop(tid, None)
        await gw.team(tid)
        broadcast("update")
        return {"removed": sorted(removed), "keyVersion": new}


def task_out(tid: str, t: dict) -> dict:
    g = gw
    j = ticket_of(tid, t)
    out = {k: t[k] for k in ("id", "team", "members", "createdAt", "updatedAt")}
    out["jira"] = ({k: j.get(k) for k in ("key", "url", "summary", "description", "status", "done")}
                   | {"assignee": g.member_of(tid, j.get("assignee"))} if j else None)
    if t.get("details"):
        d = g.dec_json(tid, t["details"], "task", t["id"], "details", {}, t["createdBy"]) or {}
        out["name"], out["description"] = d.get("name") or UNREADABLE, d.get("description", "")
        out["repo"] = d.get("repo") or g.team_repos.get(tid, "")
        admin = g.me["id"] in ((g.teams.get(tid) or {}).get("view") or {}).get("admins", [])
        out["docs"] = [{"name": x.get("name", ""), "size": doc_size(x)} for x in d.get("docs") or []] + [
            {"id": x["id"], "name": x["name"], "size": x["size"], "by": g.name(tid, x["by"]),
             "removable": x["by"] == g.me["id"] or admin} for x in added_docs(tid, t)]
        out["createdBy"] = g.name(tid, t["createdBy"])
    else:
        out["name"] = f"{j['key']} {j.get('summary', '')}".strip() if j else UNREADABLE
        out["description"] = (j or {}).get("description", "")
        creator = (j or {}).get("creator") or {}
        by = g.member_of(tid, creator.get("id"))
        out["createdBy"] = g.name(tid, by) if by else (creator.get("name") or g.name(tid, t["createdBy"]))
    proofs = t.get("proofs") or {}
    out["agents"] = [a for a in t["agents"] if a in proofs and g.session_owner.get(a) and g.unseal(
        tid, proofs[a], "agent", f"{t['id']}:{a}", "assign", g.session_owner[a])]
    def jira_author(x: dict) -> str:
        member = g.member_of(tid, x["author"])
        return g.name(tid, member) if member else x["authorName"]

    out["files"] = {fid: {**f, "author": jira_author(f)} for fid, f in (j or {}).get("files", {}).items()}
    out["comments"] = [{**c, "author": jira_author(c)} for c in (j or {}).get("comments", [])]
    entries = opened(tid, t["chat"]["entries"], "chat", "by")
    me, read = gw.me["id"], t["chat"]["read"]
    offset = max(0, len(entries) - CHAT_PAGE)
    out["chat"] = {"entries": entries[offset:], "offset": offset, "total": len(entries), "read": read,
                   "unread": sum(1 for e in entries[read.get(me, 0):] if e["by"] != me or e["ai"])}
    out["archived"] = bool(t.get("archivedAt"))
    gw.task_team[t["id"]] = tid
    return out


def opened(tid: str, items: list[dict], kind: str, author_field: str, time_field: str = "at") -> list[dict]:
    ids = {x["id"] for x in items}
    out = []
    for x in items:
        env = gw.unseal(tid, x["text"], kind, x["id"], "text", x[author_field])
        y = {**x, "text": env["v"] if env else UNREADABLE}
        if env:
            y[time_field] = env["t"]
            if env.get("prev") and env["prev"] not in ids:
                problem(f"the {kind} entry before {x['id']} was removed by the server")
        if x.get("error"):
            y["error"] = gw.dec(tid, x["error"], kind, x["id"], "error", author=x[author_field])
        out.append(y)
    return out


def code_out(tid: str, sid: str, owner: str, context: dict | None) -> dict | None:
    if not context:
        return context
    code = gw.dec_json(tid, context.get("code"), "context", sid, "code", {}, owner) or {}
    return {k: v for k, v in context.items() if k != "code"} | {
        "commit": code.get("commit"), "ref": code.get("ref"), "remote": code.get("remote")}


def session_out(tid: str, s: dict) -> dict:
    gw.session_team[s["id"]] = tid
    gw.session_owner[s["id"]] = s["owner"]
    folder = gw.dec(tid, s.get("folder"), "session", s["id"], "folder", author=s["owner"]) if s.get("folder") else None
    return {**s, "context": code_out(tid, s["id"], s["owner"], s.get("context")),
            "name": gw.dec(tid, s.get("name"), "session", s["id"], "name", author=s["owner"]),
            "folder": folder, "project": project_of(folder)}


@functools.lru_cache(maxsize=512)
def project_of(folder: str | None) -> str | None:
    """The project a conversation's folder belongs to (its git repository's top folder): conversations of one developer
    in one project show as one agent, however often Claude Code is reopened there."""
    return local.folder_key(folder) if folder and Path(folder).is_dir() else folder


def notification_out(tid: str, n: dict) -> dict:
    text, many = UNREADABLE, None
    if n.get("notice"):
        author = None if n["actor"] == "jira" else n["actor"].removeprefix("ai:")
        x = gw.dec_json(tid, n["notice"], "notice", n["kind"], n.get("task") or "", {}, author)
        text, many = x.get("text") or UNREADABLE, x.get("many")
    if n["count"] > 1 and many:
        text = many.replace("{n}", str(n["count"]))
    return {k: n[k] for k in ("id", "kind", "task", "count", "at", "read", "actor")} | {"text": text or ""}


def merge_entries(kept: list[dict], changed: list[dict]) -> list[dict]:
    out = list(kept)
    at = {e["id"]: i for i, e in enumerate(out)}
    for e in changed:
        if e["id"] not in at:
            at[e["id"]] = len(out)
            out.append(e)
        elif out[at[e["id"]]].get("rev", 0) <= e.get("rev", 0):
            out[at[e["id"]]] = e
    return out


def strings(value) -> set[str]:
    found, stack = set(), [value]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            found.add(x)
        elif isinstance(x, dict):
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return found


async def server_state(tid: str, reuse: bool = False) -> dict:
    """The team's state, its view checked. reuse: what was read before, when the event stream announced no change of
    the team since (and this gateway made none)."""
    if reuse and tid in gw.fresh and tid in gw.teams and gw.listening():
        return gw.fresh[tid]
    while True:
        kept = gw.states.get(tid)
        read_at = gw.changes
        params = {"since": kept["rev"] if kept else 0}
        if kept and (known := [t for t, x in kept["tasks"].items() if x.get("details")]):
            params["known"] = ",".join(known)  # their details never change: a newer server leaves them out
        s = await gw.get(f"/api/teams/{tid}/state", params=params)
        await gw.team(tid, s["team"], read_at)
        kept = gw.states.get(tid)
        if s["since"] == 0 or (kept and kept["rev"] >= s["since"]):
            break
        gw.states.pop(tid, None)
    if s["since"] == 0:
        kept = {"rev": 0, "tasks": {}, "notifications": {}}
    for x in s["tasks"]:
        old = kept["tasks"].get(x["id"])
        if old and old["rev"] > x["rev"]:
            continue
        entries = merge_entries(old["chat"]["entries"] if old else [], x["chat"]["entries"])
        details = x["details"] if "details" in x else (old or {}).get("details")
        kept["tasks"][x["id"]] = {**x, "details": details, "chat": {**x["chat"], "entries": entries}}
    for n in s["notifications"]:
        old = kept["notifications"].get(n["id"])
        if not old or old["rev"] <= n["rev"]:
            kept["notifications"][n["id"]] = n
    kept["rev"] = max(kept["rev"], s["rev"]) if s["since"] else s["rev"]
    v = s["team"]
    if any(not d.get("removedAt") and d["user"] not in v["members"] for d in v["devices"]):
        in_background(complete_departures(tid))
    gw.states[tid] = kept
    whole = {**s, "tasks": list(kept["tasks"].values()),
             "notifications": sorted(kept["notifications"].values(), key=lambda n: -n["rev"])}
    present = strings(whole)
    gw.opened[tid] = {k: v for k, v in gw.opened.get(tid, {}).items() if k[1] in present}
    if read_at == gw.changes and gw.listening():
        gw.fresh[tid] = whole
    return whole


@app.get("/api/state")
async def state(team: str | None = None):
    found = problems.set([])
    try:
        return await team_state(team)
    finally:
        problems.reset(found)


async def team_state(team: str | None) -> dict:
    me = gw.me
    await push_presence()
    ids = await team_ids()
    if gw.lite and not team:
        return await all_tasks_state(ids)
    tid = team or active_team([{"id": i} for i in ids])
    if not tid or tid not in ids:
        return {"me": me, "lite": gw.lite, "cli": local.CLI, "team": None, "teams": [], "users": {me["id"]: me},
                "seen": [], "tasks": [], "sessions": {}, "notifications": [],
                "jira": {"connected": False, "hasToken": bool(jira_token())}, "warnings": []}
    data = await team_data(tid)
    teams = []
    for i in ids:
        with contextlib.suppress(HTTPException):
            other = gw.teams.get(i) or await gw.team(i)
            teams.append({"id": i, "name": gw.dec(i, other["view"]["name"], "team", i, "name")})
    data["notifications"].sort(key=lambda n: -n["at"])
    return {"me": me, "device": gw.device.id, "lite": gw.lite, "cli": local.CLI, **data, "teams": teams,
            "warnings": list(problems.get() or [])}


async def team_data(tid: str) -> dict:
    s = await server_state(tid, reuse=True)
    t = gw.teams[tid]
    sessions = {sid: session_out(tid, x) for sid, x in s["sessions"].items()}
    notices = [n for n in s["notifications"] if n["kind"] not in ("team", "device")]
    v = t["view"]
    return {
        "team": {"id": tid, "name": gw.dec(tid, v["name"], "team", tid, "name"), "members": v["members"],
                 "untrusted": len(t["untrusted"])},
        "users": v["users"], "seen": s["seen"],
        "tasks": [task_out(tid, x) for x in s["tasks"]],
        "sessions": sessions,
        "notifications": [notification_out(tid, n) for n in notices] + [
            # lite: the team's notices belong to its one task, so clicking one opens it
            {**n, "task": n["task"] or (s["tasks"][0]["id"] if gw.lite and len(s["tasks"]) == 1 else None)}
            for n in settings().get("notices", {}).get(tid, [])],
        "jira": jira_view(tid, s["jira"]),
    }


async def all_tasks_state(ids: list[str]) -> dict:
    me = gw.me
    out = {"me": me, "device": gw.device.id, "lite": True, "cli": local.CLI, "team": None, "teams": [],
           "users": {me["id"]: me}, "seen": [], "tasks": [], "sessions": {}, "notifications": [],
           "jira": {"connected": False, "hasToken": False}}

    async def one(tid: str) -> dict | None:
        try:
            return await team_data(tid)
        except HTTPException as e:
            problem(f"task space {tid}: {e.detail}")
            return None

    # each task is a team of its own: read them all at once, not one round trip after the other
    for data in await asyncio.gather(*(one(tid) for tid in ids)):
        if data is None:
            continue
        out["users"] = {**data["users"], **out["users"]}
        out["seen"] = data["seen"]
        out["tasks"] += data["tasks"]
        out["sessions"].update(data["sessions"])
        out["notifications"] += data["notifications"]
    out["notifications"].sort(key=lambda n: -n["at"])
    return {**out, "warnings": list(problems.get() or [])}


async def task_of(tid_task: str) -> tuple[str, dict]:
    tid = gw.task_team.get(tid_task)
    candidates = [tid] if tid else await team_ids()
    for team in candidates:
        s = await server_state(team, reuse=True)
        for x in s["tasks"]:
            gw.task_team[x["id"]] = team
        for sid, x in s["sessions"].items():
            gw.session_owner[sid] = x["owner"]
        t = next((x for x in s["tasks"] if x["id"] == tid_task), None)
        if t:
            return team, t
    fail(404, f"task {tid_task} not found")


def task_name(tid: str, t: dict) -> str:
    return task_out(tid, t)["name"]


@app.post("/api/notifications/read")
async def read_notifications(team: str | None = None):
    tids = await team_ids() if gw.lite and not team else [await current_team(team)]
    for tid in tids:
        await gw.post("/api/notifications/read", {"team": tid})
        notices = settings().get("notices", {})
        if any(not n["read"] for n in notices.get(tid, [])):
            notices[tid] = [{**n, "read": True} for n in notices[tid]]
            save_settings(notices=notices)
            broadcast("update")
    return {"read": True}


@app.post("/api/seen")
async def mark_seen(request: Request):
    return await gw.post("/api/seen", {"ids": [str(i) for i in (await body(request)).get("ids", [])]})


@app.post("/api/tasks/{task}/join")
async def join_task(task: str):
    tid, t = await task_of(task)
    out = await gw.post(f"/api/tasks/{task}/join", {
        "notice": gw.notice(tid, "join", task, f"{gw.me['name']} joined {task_name(tid, t)}")})
    broadcast("update")
    return task_out(tid, out)


@app.post("/api/tasks/{task}/agents")
async def assign_agent(task: str, request: Request):
    b = await body(request)
    tid, t = await task_of(task)
    agent = str(b.get("agent", ""))
    shown = session_out(tid, (await server_state(tid))["sessions"].get(agent, {"id": agent}))["name"]
    verb = "assigned" if b.get("assign") else "removed"
    out = await gw.post(f"/api/tasks/{task}/agents", {
        "agent": agent, "assign": bool(b.get("assign")),
        "proof": gw.enc(tid, "assigned", "agent", f"{task}:{agent}", "assign") if b.get("assign") else None,
        "notice": gw.notice(tid, "agent", task, f"{gw.me['name']} {verb} context {shown} "
                                                f"{'to' if b.get('assign') else 'from'} {task_name(tid, t)}")})
    broadcast("update")
    return task_out(tid, out)


@app.post("/api/tasks/{task}/files")
async def put_file(task: str, name: str, request: Request):
    tid, j, cfg = await task_ticket(task)
    name = name.strip()
    if not name:
        fail(400, "name is required")
    declared = request.headers.get("content-type", "")
    ftype = declared if declared and declared != "application/octet-stream" else (
        mimetypes.guess_type(name)[0] or "application/octet-stream")
    try:
        out = await jira("POST", cfg["site"], f"/rest/api/3/issue/{j['key']}/attachments", timeout=300,
                         headers={"X-Atlassian-Token": "no-check"}, files={"file": (name, await request.body(), ftype)})
    except JiraError as e:
        fail(400, f"cannot attach {name} to {j['key']} in Jira: {e}")
    await poll_jira(tid)
    return attachment_file(out[0]) if out else {}


@app.post("/api/tasks/{task}/comments")
async def add_comment(task: str, request: Request):
    text = str((await body(request)).get("text", "")).strip()
    if not text:
        fail(400, "text is required")
    tid, j, cfg = await task_ticket(task)
    try:
        out = await jira("POST", cfg["site"], f"/rest/api/3/issue/{j['key']}/comment", json={"body": adf_doc(text)})
    except JiraError as e:
        fail(400, f"cannot comment on {j['key']} in Jira: {e}")
    await poll_jira(tid)
    return comment_entry(out)


@app.get("/api/tasks/{task}/doc")
async def get_task_doc(task: str, name: str = "", id: str = ""):
    tid, raw = await task_of(task)
    if id:
        later = next((d for d in added_docs(tid, raw) if d["id"] == id), None)
        doc = later and await added_doc_content(tid, task, later)
    else:
        doc = next((d for d in task_details(tid, raw).get("docs") or [] if d.get("name") == name), None)
    if not doc:
        fail(404, f'document "{name or id}" not found in task {task}')
    # what a teammate uploaded never runs on this page: text is shown as plain text, PDFs and photos inline, anything
    # else is downloaded, and the sandbox keeps scripts in any of them from running
    headers = {"x-content-type-options": "nosniff", "content-security-policy": "sandbox"}
    if not doc.get("data"):
        return Response(doc["text"], media_type="text/plain; charset=utf-8", headers=headers)
    kind = mimetypes.guess_type(doc["name"])[0] or "application/octet-stream"
    inline = kind in ("application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp")
    quoted = urllib.parse.quote(doc["name"])
    return Response(base64.b64decode(doc["data"]), media_type=kind if inline else "application/octet-stream",
                    headers=headers | {"content-disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quoted}"})


@app.get("/api/tasks/{task}/file")
async def get_file_by_name(task: str, name: str):
    tid, t = await task_of(task)
    named = [f for f in task_out(tid, t)["files"].values() if f["name"] == name]
    if not named:
        fail(404, f'file "{name}" not found in task {task}')
    f = max(named, key=lambda f: f["updatedAt"])
    _tid, _j, cfg = await task_ticket(task)
    try:
        data = await jira("GET", cfg["site"], f["url"], timeout=120, raw=True)
    except JiraError as e:
        fail(400, f"cannot read {f['name']} from Jira: {e}")
    media = f"{f['type']}; charset=utf-8" if f["type"].startswith("text/") else f["type"]
    return Response(data, media_type=media, headers={
        "content-disposition": f"inline; filename*=UTF-8''{urllib.parse.quote(Path(f['name']).name)}"})


@app.post("/api/tasks/{task}/chat")
async def post_chat(task: str, request: Request):
    b = await body(request)
    text = str(b.get("text", "")).strip()
    if not text:
        fail(400, "text is required")
    tid, t = await task_of(task)
    eid = e2e.new_id()
    ai = b.get("session") is not None
    who = f"{gw.me['name']}'s AI" if ai else gw.me["name"]
    name = task_name(tid, t)
    prev = t["chat"]["entries"][-1]["id"] if t["chat"]["entries"] else None
    out = await gw.post(f"/api/tasks/{task}/chat", {
        "id": eid, "text": gw.enc(tid, text, "chat", eid, "text", prev=prev), "ask": bool(b.get("ask")), "session": b.get("session"),
        "notice": gw.notice(tid, "message", task, f"{who} wrote in {name}", f"{who} wrote {{n}} messages in {name}")})
    broadcast("update")
    if out.get("ask"):
        in_background(answer_in_chat(task, eid, text))
    return {**out, "text": text}


@app.get("/api/tasks/{task}/chat")
async def chat_page(task: str, before: int | None = None):
    found = problems.set([])
    try:
        tid, t = await task_of(task)
        entries = opened(tid, t["chat"]["entries"], "chat", "by")
        end = len(entries) if before is None else max(0, min(before, len(entries)))
        start = max(0, end - CHAT_PAGE)
        return {"task": task, "entries": entries[start:end], "offset": start, "total": len(entries),
                "warnings": list(problems.get() or [])}
    finally:
        problems.reset(found)


@app.post("/api/tasks/{task}/chat/read")
async def read_chat(task: str):
    await task_of(task)
    out = await gw.post(f"/api/tasks/{task}/chat/read")
    broadcast("update")
    return out


@app.post("/api/sessions")
async def share_session(request: Request):
    b = await body(request)
    tid = await current_team(b.get("team"))
    await gw.team(tid)
    sid, name = str(b["id"]), str(b.get("name", "")).strip()
    if not name:
        fail(400, "name is required")
    out = await gw.post("/api/sessions", {
        "id": sid, "team": tid, "name": gw.enc(tid, name, "session", sid, "name"),
        "folder": gw.enc(tid, b["folder"], "session", sid, "folder") if b.get("folder") else None,
        "notice": gw.notice(tid, "agent", None, f"{gw.me['name']} shared context {name}")})
    remember_session(sid, linked=True, unshared=False)
    await push_presence(again=True)
    in_background(sync_session(sid))
    broadcast("update")
    return session_out(tid, out)


@app.post("/api/sessions/{sid}/name")
async def rename_session(sid: str, request: Request):
    """A conversation renamed in Claude Code (/rename): its agent takes the name."""
    name = str((await body(request)).get("name", "")).strip()
    if not name:
        fail(400, "name is required")
    try:
        tid = await session_team(sid)
    except HTTPException as e:
        if e.status_code != 404:
            raise
        # not in a task yet: the context takes the name when the conversation is linked to one
        known = gw.local_sessions.get(sid, {})
        remember_session(sid, name=name, **({"pending": {**known["pending"], "name": name}} if known.get("pending") else {}))
        return {"name": name, "linked": False}
    out = await gw.post(f"/api/sessions/{sid}/name", {"name": gw.enc(tid, name, "session", sid, "name")})
    broadcast("update")
    return session_out(tid, out)


async def session_team(sid: str) -> str:
    tid = gw.session_team.get(sid)
    if not tid:
        tid = (await gw.get(f"/api/sessions/{sid}/context/status"))["team"]
        gw.session_team[sid] = tid
    await gw.team(tid)
    return tid


@app.post("/api/sessions/{sid}/unshare")
async def unshare(sid: str):
    tid = await session_team(sid)
    out = await gw.post(f"/api/sessions/{sid}/unshare")
    broadcast("update")
    return session_out(tid, out)


@app.post("/api/sessions/link")
async def link(request: Request):
    b = await body(request)
    if gw.lite:
        task = await find_task(str(b.get("task") or ""))
        b["name"] = gw.local_sessions.get(str(b.get("id")), {}).get("name") or b.get("name")
        if b.get("lazy"):
            # a conversation that starts in a linked folder joins the task at its first prompt: one opened and
            # closed without a word never shows up as an agent or in the chat
            remember_session(str(b["id"]), pending={"task": task["id"], "name": b.get("name"),
                                                    "folder": b.get("folder")})
            return {"key": task["name"], "url": f"http://127.0.0.1:{gw.port}/?task={task['id']}", "pending": True}
        return await link_to_task(str(b["id"]), task, b.get("name"), b.get("folder"))
    return await link_conversation(str(b["id"]), str(b["key"]), b.get("name"), b.get("folder"))


async def link_conversation(sid: str, key: str, name: str | None, folder: str | None) -> dict:
    key = key.strip().upper()
    found = await find_ticket(key)
    if not found:
        await poll_jira()
        found = await find_ticket(key)
    if not found:
        fail(404, f"no task for {key}: it is not among the team's Jira tickets (see Jira in the UI)")
    tid, task = found
    return {**await link_task(sid, tid, task, str(name or key), folder, key), "key": key}


async def link_to_task(sid: str, task: dict, name: str | None, folder: str | None) -> dict:
    # unnamed (linked on its own): the task's name and a number, until the developer names it with /rename
    name = name or f"{task['name']} {len(task.get('agents', [])) + 1}"
    out = await link_task(sid, task["team"], task["id"], str(name), folder, task["name"])
    return {**out, "key": task["name"]}


async def link_task(sid: str, tid: str, task: str, name: str, folder: str | None, shown: str) -> dict:
    again = gw.lite and folder and await working_there(tid, task, folder)
    out = await gw.post("/api/sessions/link", {
        "id": sid, "task": task, "name": gw.enc(tid, name, "session", sid, "name"),
        "proof": gw.enc(tid, "assigned", "agent", f"{task}:{sid}", "assign"),
        "folder": gw.enc(tid, folder, "session", sid, "folder") if folder else None,
        # Claude Code reopened in the same project is the same agent to teammates: no second "works on" notice
        "notice": None if again else gw.notice(tid, "agent", task, f"{gw.me['name']}'s context {name} is linked to {shown}")})
    gw.session_team[sid] = tid
    remember_session(sid, linked=True, unshared=False)
    if folder and gw.lite:
        remember_folder(folder, task)
    await push_presence(again=True)
    in_background(sync_session(sid))
    broadcast("update")
    return {**out, "name": name, "url": f"http://127.0.0.1:{gw.port}/?task={task}"}


async def working_there(tid: str, task: str, folder: str) -> bool:
    """Whether one of this developer's conversations in the folder's project already works on the task."""
    with contextlib.suppress(HTTPException):
        s = await server_state(tid)
        t = next((x for x in s["tasks"] if x["id"] == task), None)
        here = project_of(folder)
        for sid in (t or {}).get("agents", []):
            x = s["sessions"].get(sid)
            if x and x["owner"] == gw.me["id"] and session_out(tid, x)["project"] == here:
                return True
    return False


async def my_tasks() -> list[dict]:
    me = gw.me["id"]
    tasks = (await team_state(None))["tasks"]
    return sorted([t for t in tasks if me in t["members"] and not t["archived"]], key=lambda t: (t["createdAt"], t["id"]))


async def find_task(value: str) -> dict:
    value = value.strip()
    tasks = await my_tasks()
    found = [t for t in tasks if t["id"] == value] or [t for t in tasks if t["name"].lower() == value.lower()]
    if not found:
        fail(404, f'no task "{value}" among your tasks')
    if len(found) > 1:
        fail(409, f'several of your tasks are named "{value}"; give the task id')
    return found[0]


NO_TICKET = {"no ticket", "no-ticket", "no task", "no-task", "none"}
LINK_FIRST = ("collab: link this conversation to a Jira ticket first. Reply with its key (e.g. PROJ-123), or "
              "\"no ticket\" to continue without sharing.")


async def my_open_tickets() -> list[str]:
    out = []
    for tid in await team_ids():
        for t in (await team_state(tid))["tasks"]:
            j = t.get("jira") or {}
            if j.get("assignee") == gw.me["id"] and not j.get("done") and not t["archived"]:
                out.append(t["name"])
    return sorted(out)


@app.post("/local/prompt")
async def prompt_gate(request: Request):
    b = await body(request)
    sid, text = str(b.get("session", "")), str(b.get("prompt", "")).strip()
    info = gw.local_sessions.get(sid) or {}
    if info.get("linked") or info.get("noTicket"):
        return {"block": False}
    try:
        status = await gw.get(f"/api/sessions/{sid}/context/status")
        if status.get("shared") and status.get("tasks"):
            remember_session(sid, linked=True, unshared=False)
            return {"block": False}
    except HTTPException as e:
        if e.status_code != 404:
            raise
    if text.lower() in NO_TICKET:
        remember_session(sid, noTicket=True)
        if gw.lite and b.get("project"):
            remember_folder(str(b["project"]), None)
            return {"block": True, "message": "collab: not shared; this folder stays private. To share it later, ask "
                                              "Claude to link it to a task."}
        return {"block": True, "message": "collab: this conversation is not linked; nothing of it is published. "
                                          "Send your request."}
    if gw.lite:
        return await lite_prompt_gate(sid, text, b)
    if sync.TICKET_KEY.fullmatch(text.upper()):
        try:
            linked = await link_conversation(sid, text, b.get("branch") or text.upper(), b.get("project"))
        except HTTPException as e:
            return {"block": True, "message": f"collab: {e.detail}. {LINK_FIRST.removeprefix('collab: ')}"}
        return {"block": True, "message": f"this conversation is now linked to the {linked['key']} task, its context "
                                          f"gets synchronized to the collab server while you work. Open task chat at "
                                          f"{linked['url']}"}
    offered = await my_open_tickets()
    return {"block": True, "message": LINK_FIRST + (f" Assigned to you: {', '.join(offered)}." if offered else "")}


NEW_TASK = re.compile(r"new\s+(.+)", re.I | re.S)


def linked_message(name: str, url: str, created: bool = False) -> str:
    return f"collab: {'created and ' if created else ''}linked to {name}. Chat: {url}"


async def lite_prompt_gate(sid: str, text: str, b: dict) -> dict:
    folder = await folder_task(str(b["project"])) if b.get("project") else {"known": False}
    if folder["known"]:  # this folder's choice was made before: follow it without asking
        if folder["task"] is None:
            remember_session(sid, noTicket=True)
            return {"block": False}
        try:
            await link_to_task(sid, await find_task(folder["task"]), b.get("branch") or folder["name"], b["project"])
            return {"block": False}
        except HTTPException:
            pass
    if m := NEW_TASK.fullmatch(text):
        name = m[1].strip()
        task = await make_task(name)
        try:
            linked = await link_to_task(sid, task, b.get("branch") or name, b.get("project"))
        except HTTPException as e:
            return {"block": True, "message": f"collab: created the task {name}, but linking failed: {e.detail}"}
        return {"block": True, "message": linked_message(name, linked["url"], created=True)}
    tasks = await my_tasks()
    named = [t for t in tasks if t["name"].lower() == text.lower()]
    if len(named) > 1:
        return {"block": True, "message": f"collab: several of your tasks are named \"{named[0]['name']}\". Reply \"no "
                                          "task\", then ask Claude to link this conversation with set_task and the "
                                          "task's id from get_tasks."}
    if named:
        task = named[0]
        try:
            linked = await link_to_task(sid, task, b.get("branch") or task["name"], b.get("project"))
        except HTTPException as e:
            return {"block": True, "message": f"collab: {e.detail}"}
        return {"block": True, "message": linked_message(task["name"], linked["url"])}
    if not tasks:
        return {"block": True, "message": "collab: no task yet. Reply \"new NAME\" to create one, or \"no task\"."}
    listed = ", ".join(t["name"] for t in tasks)
    return {"block": True, "message": f"collab: pick a task: {listed}. Reply its name, \"new NAME\", or \"no task\"."}


@app.get("/api/sessions/{sid}/context/status")
async def context_status(sid: str):
    info = await gw.get(f"/api/sessions/{sid}/context/status")
    info["paused"] = False
    # only Jira pauses publishing (a done or archived ticket): lite has neither, so its sync needs no task state
    if info.get("shared") and info.get("tasks") and not gw.lite:
        tid = info["team"]
        s = await server_state(tid)
        mine = [t for t in s["tasks"] if t["id"] in info["tasks"]]
        info["paused"] = bool(mine) and all(t.get("archivedAt") or (ticket_of(tid, t) or {}).get("done") for t in mine)
    return info


@app.post("/api/sessions/{sid}/context")
async def append_context(sid: str, request: Request):
    b = await body(request)
    tid = await session_team(sid)
    data = str(b.get("data", ""))
    place = f"{int(b['generation'])}:{int(b['offset'])}:{int(b['end'])}"
    r = await gw.api("POST", f"/api/sessions/{sid}/context", json={
        **{k: b.get(k) for k in ("generation", "offset", "end", "format")},
        "code": gw.enc(tid, {k: b.get(k) for k in ("commit", "ref", "remote")}, "context", sid, "code")
        if b.get("commit") else None,
        "data": gw.enc(tid, data, "context", sid, place), "size": len(data.encode())})
    return r.json()


@app.get("/api/sessions/{sid}/context")
async def get_context(sid: str, since: int = 0, after: int = 0, tail: bool = False):
    """tail: only the chunks from since on, wherever they start (the UI's "working on" line needs just the newest)."""
    s = await gw.get(f"/api/sessions/{sid}/context", params={"since": since})
    tid = s["team"]
    gw.session_team[sid] = tid
    await gw.team(tid)
    parts, end = [], after if s["since"] else 0
    if tail and s["records"]:
        end = s["records"][0]["o"]
    for r in s["records"]:
        if r["o"] != end:
            fail(409, "the conversation's chunks on the server have a gap")
        end = r["e"]
        env = gw.unseal(tid, r["d"], "context", sid, f"{s['generation']}:{r['o']}:{r['e']}", s["owner"])
        if env is None:
            fail(409, "the conversation's context failed its checks")
        parts.append(env["v"])
    info = code_out(tid, sid, s["owner"], {k: v for k, v in s.items() if k != "records"})
    return {**info, "data": "".join(parts), "lastEnd": end}


def remember_folder(folder: str, task: str | None) -> None:
    key = local.folder_key(folder)
    if key not in gw.folder_tasks or gw.folder_tasks[key] != task:
        gw.folder_tasks[key] = task
        save_settings(folderTasks=gw.folder_tasks)


@app.get("/local/folder")
async def folder_task(path: str):
    """The task a project folder is linked to: known (asked before), its task (None: private) and the task's name."""
    key = local.folder_key(path)
    if key not in gw.folder_tasks:
        return {"known": False, "task": None}
    task = gw.folder_tasks[key]
    if task is None:
        return {"known": True, "task": None}
    found = next((t for t in await my_tasks() if t["id"] == task), None)
    if not found:  # the task was deleted or left: ask again
        del gw.folder_tasks[key]
        save_settings(folderTasks=gw.folder_tasks)
        return {"known": False, "task": None}
    return {"known": True, "task": task, "name": found["name"]}


@app.post("/local/github")
async def set_github(request: Request):
    """The GitHub login of this developer: teammates' collab adds it to the repositories of tasks they share."""
    login = str((await body(request)).get("login") or "").strip()
    if login != gw.me.get("github", ""):
        gw.session = {**gw.session, "user": {**gw.me, "github": login}}
        gw.keychain.set("session", gw.session)
        for tid in await team_ids():
            with contextlib.suppress(HTTPException):
                await gw.team(tid)
    return {"github": login}


@app.post("/local/repo")
async def set_task_repo(request: Request):
    """The GitHub repository of a task's code, made or found by this developer; its members get write access."""
    b = await body(request)
    task, repo = str(b.get("task") or ""), str(b.get("repo") or "")
    tid, _t = await task_of(task)
    gw.team_repos[tid] = repo
    save_settings(teamRepos=gw.team_repos)
    with contextlib.suppress(HTTPException):
        await gw.team(tid)
    await grant_repo_access()
    return {"repo": repo}


@app.get("/local/repo")
async def task_repo(task: str):
    """The task's GitHub repository, as a member's profile names it, and who shares it."""
    tid, _t = await task_of(task)
    t = await gw.team(tid)
    for uid, u in t["view"]["users"].items():
        if u.get("repo") and uid in t["view"]["members"]:
            return {"repo": u["repo"], "by": u.get("name", "")}
    return {"repo": None}


async def grant_repo_access() -> None:
    """Add the GitHub logins of the members of each task this developer has a repository for. Runs when the server
    reports a change, such as a teammate joining, so they get access at once."""
    if gw.granting.locked():
        return
    async with gw.granting:
        for tid, repo in list(gw.team_repos.items()):
            try:
                t = await gw.team(tid)
            except HTTPException:
                continue
            done = set(gw.repo_members.get(repo, []))
            mine = gw.me.get("github", "")
            for uid in t["view"]["members"]:
                login = t["view"]["users"].get(uid, {}).get("github", "")
                if login and login != mine and login not in done:
                    if await asyncio.to_thread(github.add, repo, login):
                        done.add(login)
                        gw.repo_members[repo] = sorted(done)
                        save_settings(repoMembers=gw.repo_members)


@app.post("/local/folder")
async def set_folder_task(request: Request):
    b = await body(request)
    remember_folder(str(b["path"]), b.get("task") or None)
    return {"saved": True}


def remember_session(sid: str, **info) -> None:
    known = gw.local_sessions.setdefault(sid, {})
    if {k: known.get(k) for k in info} != info:
        known.update(info)
        save_settings(localSessions=gw.local_sessions)


def run_config(state: dict, t: dict) -> str | None:
    """The Claude config folder of this developer's own agents in the task, else of any of their agents."""
    me = gw.me["id"]
    order = [sid for sid in t["agents"] if state["sessions"].get(sid, {}).get("owner") == me]
    order += [sid for sid in gw.local_sessions if sid not in order]
    return next((gw.local_sessions[sid]["configDir"] for sid in order
                 if (gw.local_sessions.get(sid) or {}).get("configDir")), None)


ask_cache: dict[str, dict] = {}


async def cached_context(sid: str) -> dict:
    # Ask AI reads every agent's context on each question: keep what was read and fetch only the new chunks
    known = ask_cache.get(sid)
    if known:
        try:
            r = await get_context(sid, since=known["chunks"], after=known["lastEnd"])
            if r["generation"] == known["generation"] and r["chunks"] >= known["chunks"]:
                ask_cache[sid] = {**r, "data": known["data"] + r["data"]}
                return ask_cache[sid]
        except HTTPException as e:
            if e.status_code != 409:
                ask_cache.pop(sid, None)
                raise
    try:
        ask_cache[sid] = await get_context(sid)
    except HTTPException:
        ask_cache.pop(sid, None)
        raise
    return ask_cache[sid]


async def ask(tid: str, task: str, question: str, asker: str) -> str:
    s = await team_data(tid)
    t = next((x for x in s["tasks"] if x["id"] == task), None)
    if not t or gw.me["id"] not in t["members"]:
        fail(403, "join the task first")
    config_dir = run_config(s, t)
    mine = [sid for sid in t["agents"] if s["sessions"].get(sid, {}).get("owner") == gw.me["id"]]
    folders = [gw.local_sessions[sid]["project"] for sid in mine + list(gw.local_sessions)
               if (gw.local_sessions.get(sid) or {}).get("project")]
    repos = fresh.Repos([Path(f) for f in dict.fromkeys(folders)], local.STATE / "clones")

    async def context(sid: str) -> dict | None:
        try:
            return await cached_context(sid)
        except HTTPException:
            return None

    async def nothing(value):
        return value

    raw = gw.states.get(tid, {}).get("tasks", {}).get(task) or {}  # as team_data just read it
    details = task_details(tid, raw)
    present = [sid for sid in t["agents"] if sid in s["sessions"]]
    share = fresh.agent_share(len(present))
    # documents and contexts are read at once; then each context's code and the repository (a fetch over the
    # network) are prepared at once, not one after the other
    task_docs, *contexts = await asyncio.gather(all_docs(tid, raw) if raw else nothing([]),
                                                *(context(sid) for sid in present))
    docs = fresh.docs_text(task_docs)
    # one task, one repository: the task's own, or else the one its contexts work in
    repo = details.get("repo") or gw.team_repos.get(tid) or next(
        (c["remote"] for c in contexts if c and c.get("remote")), None)
    repo_text, *agents = await asyncio.gather(
        fresh.repo_text(repos, repo) if repo else nothing(""),
        *(fresh.agent_material(s, sid, ctx, repos, share) for sid, ctx in zip(present, contexts)))
    prompt = (f"{fresh.ASK_PROMPT}\n\nQUESTION (asked by {asker})\n{question}\n\n"
              f"## Task\n{fresh.task_text(t)}{repo_text}\n\n"
              + (f"## Task documents\n\n{docs}\n\n" if docs else "")
              + "## Contexts\n\n" + ("\n\n".join(agents) or "(none)")
              + f"\n\n## Chat\n{fresh.chat_text(t, s)}")
    with tempfile.TemporaryDirectory(prefix="collab-ask-") as empty:
        repos.link(Path(empty))
        fresh.write_docs(task_docs, Path(empty))
        return await fresh.run_claude(prompt, Path(empty), config_dir, list(repos.used()))


async def answer_in_chat(task: str, eid: str, question: str) -> None:
    if eid in gw.asking:
        return
    gw.asking.add(eid)
    try:
        tid, _t = await task_of(task)
        text = error = None
        try:
            text = await ask(tid, task, question, gw.me["name"])
        except (fresh.FreshRunError, HTTPException, OSError) as e:
            error = str(getattr(e, "detail", e))
            print(f"collab gateway: Ask AI in task {task}: {error}", file=sys.stderr, flush=True)
        tid, t = await task_of(task)
        aid = e2e.new_id()
        await gw.post(f"/api/tasks/{task}/chat/{eid}/answer", {
            "id": aid,
            "text": gw.enc(tid, text, "chat", aid, "text",
                           prev=t["chat"]["entries"][-1]["id"] if t["chat"]["entries"] else None) if text else None,
            "error": gw.enc(tid, error or "no answer", "chat", eid, "error") if not text else None,
            "notice": gw.notice(tid, "message", task, f"{gw.me['name']}'s AI answered in {task_name(tid, t)}")})
        broadcast("update")
    except HTTPException as e:
        print(f"collab gateway: posting the answer in task {task}: {e.detail}", file=sys.stderr, flush=True)
    finally:
        gw.asking.discard(eid)


async def resume_asks() -> None:
    me = gw.me["id"]
    for tid in await team_ids():
        for t in (await server_state(tid))["tasks"]:
            for e in opened(tid, t["chat"]["entries"], "chat", "by"):
                if e.get("ask") and e["by"] == me and e.get("device") == gw.device.id and e.get("status") == "requested":
                    in_background(answer_in_chat(t["id"], e["id"], e["text"]))


async def sync_session(sid: str, last_message: str | None = None) -> None:
    info = gw.local_sessions.get(sid)
    if not info or not info.get("transcript") or not gw.session:  # linked before any hook told where it is
        return
    user = {"id": gw.me["id"], "name": gw.me["name"]}

    def work() -> bool:
        transcript = Path(info["transcript"])
        if last_message:
            sync.wait_for_final_message(transcript, last_message)
        s = sync.Sync(user, sid, transcript, Path(info["project"]))
        sync.run_locked(s)
        return s.unshared

    if await asyncio.to_thread(work):
        remember_session(sid, unshared=True)  # a sync after reconnecting need not ask about it again


def sync_all() -> None:
    """After (re)connecting: what the conversations wrote while the server could not be reached. A closed one whose
    transcript ends where its last upload ended has nothing to send, nor one that was never linked or shared."""
    for sid, info in list(gw.local_sessions.items()):
        if info.get("open") or behind(sid, info):
            in_background(sync_session(sid))


def behind(sid: str, info: dict) -> bool:
    state = sync.load_state(sync.STATE_DIR / f"{sid}.json")
    if not state.get("offset"):
        return bool(info.get("linked")) and not info.get("unshared")
    try:
        return Path(info.get("transcript") or "").stat().st_size != state["offset"]
    except OSError:
        return False


async def link_pending(sid: str) -> None:
    pending = gw.local_sessions.get(sid, {}).get("pending")
    if not pending:
        return
    remember_session(sid, pending=None)
    with contextlib.suppress(HTTPException):
        await link_to_task(sid, await find_task(pending["task"]), pending.get("name"), pending.get("folder"))


def live_session(sid: str) -> str:
    """The conversation a Claude Code process is in now. Its MCP server keeps the id it started with, but /resume
    (or /clear) moves the process to another conversation: that one is the open one with the same process id, the
    one whose transcript changed last."""
    known = gw.local_sessions.get(sid) or {}
    pid = known.get("pid")
    if not pid or known.get("open"):
        return sid

    def changed(s: str) -> float:
        with contextlib.suppress(OSError, TypeError):
            return Path(gw.local_sessions[s]["transcript"]).stat().st_mtime
        return 0.0

    same = [s for s, v in gw.local_sessions.items() if v.get("pid") == pid and v.get("open")]
    return max(same, key=changed) if same else sid


@app.get("/local/sessions/{sid}/live")
async def get_live_session(sid: str):
    return {"id": live_session(sid)}


@app.post("/local/prompted")
async def prompted(request: Request):
    """The conversation got its first prompt (or another): a link waiting for it is made now."""
    await link_pending(str((await body(request)).get("session", "")))
    return {"ok": True}


@app.post("/local/sync")
async def hook_event(request: Request):
    b = await body(request)
    sid = str(b.get("session", ""))
    if not sid or not all(ch.isalnum() or ch in "-_" for ch in sid) or not b.get("transcript"):
        fail(400, "session and transcript are required")
    reported = {"project": b.get("project"), "configDir": b.get("configDir"), "pid": b.get("pid")}
    remember_session(sid, transcript=str(b["transcript"]), open=b.get("event") != "SessionEnd",
                     **{k: v for k, v in reported.items() if v})
    if b.get("event") == "SessionEnd":
        remember_session(sid, pending=None)  # ended before its first prompt: never linked
    elif b.get("event") in ("Stop", "PostToolUse"):
        await link_pending(sid)
    await push_presence()
    in_background(sync_session(sid, b.get("lastMessage") if b.get("event") == "Stop" else None))
    return {"ok": True, "noTicket": bool(gw.local_sessions[sid].get("noTicket"))}


def in_background(coro) -> None:
    task = asyncio.create_task(coro)
    gw.background.add(task)
    task.add_done_callback(gw.background.discard)


@app.post("/api/tasks/{task}/ask")
async def ask_task(task: str, request: Request):
    question = str((await body(request)).get("question", "")).strip()
    if not question:
        fail(400, "question is required")
    tid, _t = await task_of(task)
    try:
        return {"answer": await ask(tid, task, question, f"{gw.me['name']}, through their Claude")}
    except fresh.FreshRunError as e:
        fail(502, str(e))


class JiraError(Exception):
    def __init__(self, text: str, status: int | None = None):
        super().__init__(text)
        self.status = status


def jira_token() -> str | None:
    stored = gw.keychain.get("jira")
    return stored.get("token") if stored else None


async def jira(method: str, site: str, path: str, token: str | None = None, headers: dict | None = None,
               timeout: float = 30, raw: bool = False, **kwargs):
    token = token or jira_token()
    if not token:
        raise JiraError("no Jira API token on this laptop: add yours in the UI under Jira")
    url = path if path.startswith("https://") else f"{site}{path}"
    try:
        r = await gw.jira_http.request(method, url, auth=(gw.me["email"], token), timeout=timeout,
                                       headers={"accept": "application/json", **(headers or {})}, **kwargs)
    except httpx.HTTPError as e:
        raise JiraError(f"Jira is not reachable: {e}")
    if r.is_error:
        try:
            body_ = r.json()
        except ValueError:
            body_ = {}
        detail = "; ".join(body_.get("errorMessages") or []) or r.text[:300]
        raise JiraError(f"Jira {method} {urllib.parse.urlsplit(url).path}: HTTP {r.status_code} {detail}".strip(),
                        r.status_code)
    if raw:
        return r.content
    return r.json() if r.content else {}


def adf_text(node) -> str:
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text", "")
    if node.get("type") in ("mention", "emoji"):
        return (node.get("attrs") or {}).get("text", "")
    if node.get("type") == "hardBreak":
        return "\n"
    inner = "".join(adf_text(c) for c in node.get("content", []))
    blocks = {"paragraph", "heading", "listItem", "codeBlock", "blockquote", "rule"}
    return inner + "\n" if node.get("type") in blocks else inner


def adf_doc(text: str) -> dict:
    return {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": line}] if line else []}
        for line in text.split("\n")]}


def jira_time(value: str | None) -> float:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%f%z").timestamp() if value else time.time()


def attachment_file(a: dict) -> dict:
    name = a["filename"]
    author = a.get("author") or {}
    return {"id": str(a["id"]), "name": name, "size": a.get("size", 0),
            "type": a.get("mimeType") or mimetypes.guess_type(name)[0] or "application/octet-stream",
            "author": author.get("accountId"), "authorName": author.get("displayName", ""),
            "updatedAt": jira_time(a.get("created")), "url": a["content"]}


def comment_entry(c: dict) -> dict:
    author = c.get("author") or {}
    return {"id": str(c["id"]), "author": author.get("accountId"), "authorName": author.get("displayName", ""),
            "text": adf_text(c.get("body")).strip(), "createdAt": jira_time(c.get("created")),
            "updatedAt": jira_time(c.get("updated") or c.get("created"))}


async def ticket_comments(site: str, key: str, field: dict) -> list[dict]:
    comments = field.get("comments") or []
    while len(comments) < field.get("total", 0):
        page_ = await jira("GET", site, f"/rest/api/3/issue/{key}/comment",
                           params={"startAt": len(comments), "maxResults": 100, "orderBy": "created"})
        if not page_.get("comments"):
            break
        comments = comments + page_["comments"]
    return comments


def jira_config(tid: str, value) -> dict | None:
    return gw.dec_json(tid, value, "team", tid, "jira") if value else None


def ticket_of(tid: str, t: dict) -> dict | None:
    if not t.get("jira"):
        return None
    j = gw.dec_json(tid, t["jira"], "ticket", t["id"], "jira")
    if j is not None and j.get("updated") != t.get("jiraUpdated"):
        problem(f"ticket of task {t['id']}: the server's update time does not match the ticket")
    return j


def ticket_task_id(tid: str, site: str, issue: str) -> str:
    return e2e.keyed_id(gw.keys(tid)[0][1], f"{site}|{issue}")


async def poll_jira(only: str | None = None) -> None:
    if not gw.session or not jira_token():
        return
    for tid in [only] if only else await team_ids():
        try:
            await poll_team(tid)
            gw.jira_errors.pop(tid, None)
        except (JiraError, HTTPException, KeyError, ValueError) as e:
            gw.jira_errors[tid] = str(getattr(e, "detail", e))
            print(f"collab gateway: Jira poll of team {tid}: {gw.jira_errors[tid]}", file=sys.stderr, flush=True)


async def poll_team(tid: str) -> None:
    s = await server_state(tid)
    cfg = jira_config(tid, s["jira"])
    if not cfg:
        return
    known = {t["id"]: t for t in s["tasks"]}
    members = s["team"]["members"]
    started = time.time()
    last = gw.jira_polled.get(tid)
    jql = cfg["jql"]
    if last and last[0] == (cfg["site"], cfg["jql"]):
        jql = f"({jql}) AND updated >= -{int((started - last[1]) // 60) + 2}m"
    body_ = {"jql": jql, "maxResults": 100,
             "fields": ["summary", "description", "status", "assignee", "creator", "attachment", "comment", "updated"]}
    changed = False
    while True:
        page_ = await jira("POST", cfg["site"], "/rest/api/3/search/jql", json=body_)
        for issue in page_.get("issues", []):
            changed |= await upload_ticket(tid, cfg, issue, known, members)
        if not page_.get("nextPageToken"):
            break
        body_["nextPageToken"] = page_["nextPageToken"]
    gw.jira_polled[tid] = ((cfg["site"], cfg["jql"]), started)
    checked = gw.jira_checked.get(tid)
    if not checked or checked[0] != (cfg["site"], cfg["jql"]) or started - checked[1] >= JIRA_FULL_CHECK_SECONDS:
        changed |= await check_query(tid, cfg, members)
        gw.jira_checked[tid] = ((cfg["site"], cfg["jql"]), started)
    if changed:
        broadcast("update")


async def check_query(tid: str, cfg: dict, members: list[str]) -> bool:
    known = {t["id"]: t for t in (await server_state(tid))["tasks"]}
    matching: dict[str, str] = {}
    body_ = {"jql": cfg["jql"], "maxResults": 100, "fields": ["updated"]}
    while True:
        page_ = await jira("POST", cfg["site"], "/rest/api/3/search/jql", json=body_)
        for issue in page_.get("issues", []):
            matching[ticket_task_id(tid, cfg["site"], str(issue["id"]))] = str(issue["id"])
        if not page_.get("nextPageToken"):
            break
        body_["nextPageToken"] = page_["nextPageToken"]
    changed = False
    missing = [issue for task, issue in matching.items() if task not in known]
    for i in range(0, len(missing), 100):
        found = await jira("POST", cfg["site"], "/rest/api/3/search/jql", json={
            "jql": f"id in ({','.join(missing[i:i + 100])})", "maxResults": 100,
            "fields": ["summary", "description", "status", "assignee", "creator", "attachment", "comment", "updated"]})
        for issue in found.get("issues", []):
            changed |= await upload_ticket(tid, cfg, issue, known, members)
    archive = await gone_tickets(tid, cfg, {x: t for x, t in known.items() if x not in matching
                                            and not t.get("archivedAt")})
    restore = [x for x, t in known.items() if x in matching and t.get("archivedAt")]
    seen = settings().get("jiraSeen", {})
    save_settings(jiraSeen={**seen, tid: sorted(matching)})
    if archive or restore:
        r = await gw.post(f"/api/teams/{tid}/archive", {"archive": archive, "restore": restore})
        changed |= bool(r.get("changed"))
    return changed


async def gone_tickets(tid: str, cfg: dict, candidates: dict[str, dict]) -> list[str]:
    if not candidates or "currentuser(" in cfg["jql"].replace(" ", "").lower():
        return []
    seen_before = set(settings().get("jiraSeen", {}).get(tid, []))
    gone = []
    for task, t in candidates.items():
        key = (ticket_of(tid, t) or {}).get("key")
        if not key:
            continue
        try:
            await jira("GET", cfg["site"], f"/rest/api/3/issue/{urllib.parse.quote(key)}", params={"fields": "id"})
            gone.append(task)
        except JiraError as e:
            if e.status == 404 and task in seen_before:
                gone.append(task)
    return gone


async def upload_ticket(tid: str, cfg: dict, issue: dict, known: dict, members: list[str]) -> bool:
    site, key, f = cfg["site"], issue["key"], issue["fields"]
    updated = jira_time(f.get("updated"))
    task = ticket_task_id(tid, site, str(issue["id"]))
    current = known.get(task)
    if current and current.get("jiraUpdated", 0) >= updated:
        return False
    old = (ticket_of(tid, current) if current else None) or {}
    status = f.get("status") or {}
    creator = f.get("creator") or {}
    ticket = {
        "key": key, "url": f"{site}/browse/{key}", "summary": f.get("summary", ""),
        "description": adf_text(f.get("description")).strip(), "status": status.get("name"),
        "done": (status.get("statusCategory") or {}).get("key") == JIRA_DONE,
        "assignee": (f.get("assignee") or {}).get("accountId"),
        "creator": {"id": creator.get("accountId"), "name": creator.get("displayName", "")},
        "files": {str(a["id"]): attachment_file(a) for a in f.get("attachment") or []},
        "comments": [comment_entry(c) for c in await ticket_comments(site, key, f.get("comment") or {})],
        "linked": bool(old.get("linked")), "updated": updated,
    }
    if not ticket["linked"]:
        try:
            await jira("POST", site, f"/rest/api/3/issue/{key}/remotelink", json={
                "globalId": f"collab-task-{task}",
                "object": {"url": f"http://127.0.0.1:{local.GATEWAY_PORT}/?task={task}", "title": f"Collab task: {key}"}})
            ticket["linked"] = True
        except JiraError as e:
            print(f"collab gateway: Jira: {e}", file=sys.stderr, flush=True)
    notices = []

    def notify(kind: str, text: str, to: list[str] | None = None, many: str | None = None) -> None:
        notices.append({"kind": kind, "to": to, "notice": gw.notice(tid, kind, task, text, many)})

    if old:
        added = [x for i, x in ticket["files"].items() if i not in old.get("files", {})]
        if added:
            notify("file", f"{added[0]['name']} was attached to {key} in Jira" if len(added) == 1
                   else f"{len(added)} files were attached to {key} in Jira", many=f"{{n}} files were attached to {key} in Jira")
        seen = {c["id"] for c in old.get("comments", [])}
        task_members = (current or {}).get("members", [])
        for c in ticket["comments"]:
            if c["id"] not in seen:
                author = gw.member_of(tid, c["author"])
                notify("comment", f"{c['authorName'] or 'Someone'} commented on {key} in Jira",
                       [m for m in task_members if m != author], f"{{n}} comments on {key} in Jira")
        if old.get("done") != ticket["done"]:
            notify("jira", f"{key} is done: publishing its contexts is paused" if ticket["done"]
                   else f"{key} was reopened: publishing its contexts resumed")
    assignee = gw.member_of(tid, ticket["assignee"])
    join = [assignee] if assignee in members and assignee not in (current or {}).get("members", []) else []
    if join:
        notify("jira", f"You were assigned {key} in Jira and joined its task", join)
    r = await gw.post(f"/api/teams/{tid}/tickets/{task}", {
        "jira": gw.enc(tid, ticket, "ticket", task, "jira"), "updated": updated, "members": join, "notices": notices})
    return bool(r.get("accepted"))


async def poll_jira_forever() -> None:
    while True:
        try:
            await poll_jira()
        except Exception as e:
            print(f"collab gateway: Jira poll: {e}", file=sys.stderr, flush=True)
        gw.jira_wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(gw.jira_wake.wait(), JIRA_POLL_SECONDS)


def jira_view(tid: str, value) -> dict:
    cfg = jira_config(tid, value) or {}
    return {"connected": bool(cfg), "site": cfg.get("site"), "jql": cfg.get("jql"), "hasToken": bool(jira_token()),
            "error": gw.jira_errors.get(tid)}


def site_url(value: str) -> str:
    site = str(value or "").strip().rstrip("/")
    if not site.startswith("https://"):
        site = f"https://{site}"
    parts = urllib.parse.urlsplit(site)
    if not parts.hostname or parts.path or parts.query:
        fail(400, "enter the Jira site's address, e.g. https://yourcompany.atlassian.net")
    return f"https://{parts.netloc}"


@app.post("/api/jira")
async def save_jira(request: Request):
    full_mode()
    b = await body(request)
    tid = await current_team(b.get("team"))
    s = await server_state(tid)
    cfg = jira_config(tid, s["jira"]) or {}
    site = site_url(b["site"]) if b.get("site") else cfg.get("site")
    jql = str(b.get("jql") or "").strip() or cfg.get("jql")
    token = str(b.get("token") or "").strip() or None
    if not site or not jql:
        fail(400, "enter the Jira site and a JQL query")
    try:
        if token:
            who = await jira("GET", site, "/rest/api/3/myself", token=token)
            if who.get("accountId") != gw.me["id"]:
                fail(400, "this Jira API token belongs to another Atlassian account than the one signed in to collab")
            gw.keychain.set("jira", {"token": token})
        await jira("POST", site, "/rest/api/3/search/jql", json={"jql": jql, "maxResults": 1, "fields": ["summary"]})
    except JiraError as e:
        fail(400, str(e))
    if (site, jql) != (cfg.get("site"), cfg.get("jql")):
        await gw.post(f"/api/teams/{tid}/jira", {"config": gw.enc(tid, {"site": site, "jql": jql}, "team", tid, "jira")})
    await poll_jira(tid)
    return {"connected": True}


async def task_ticket(task: str) -> tuple[str, dict, dict]:
    full_mode()
    tid, t = await task_of(task)
    j = ticket_of(tid, t)
    s = await server_state(tid)
    cfg = jira_config(tid, s["jira"])
    if not j or not cfg:
        fail(400, "this task has no Jira ticket")
    return tid, j, cfg


async def find_ticket(key: str) -> tuple[str, str] | None:
    for tid in await team_ids():
        s = await server_state(tid)
        for t in s["tasks"]:
            j = ticket_of(tid, t)
            if j and j["key"] == key:
                return tid, t["id"]
    return None


@app.get("/api/events")
async def events():
    q: asyncio.Queue = asyncio.Queue()
    gw.locals.add(q)

    async def stream():
        try:
            yield "data: update\n\n"
            while True:
                event, data = await q.get()
                yield f"event: context\ndata: {data}\n\n" if event == "context" else f"data: {event}\n\n"
        finally:
            gw.locals.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"cache-control": "no-cache"})


def main() -> None:
    global gw
    local.private_dir()
    lock = LOCK_FILE.open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    server = local.server_url()
    if not server:
        sys.exit(f"collab gateway: no server configured; run {local.CLI} setup")
    if not local.secure_url(server):
        sys.exit(f"collab gateway: the server address must be https (http only for localhost); run {local.CLI} setup "
                 f"again with an invite link: {server}")
    try:
        e2e.require_os_keychain()
    except e2e.KeychainUnavailable as e:
        sys.exit(f"collab gateway: {e}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if local.PROFILE == "default":
        sock.bind(("127.0.0.1", local.GATEWAY_PORT))
    else:
        # the port of this profile's last gateway when it is free: open UI tabs then reconnect by themselves and
        # their task links keep working, as with the default profile's fixed port
        try:
            sock.bind(("127.0.0.1", int(local.read_json(local.GATEWAY_FILE).get("port") or 0)))
        except (OSError, ValueError, TypeError, OverflowError):
            sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        gw = Gateway(server, port)
    except local.GatewayError as e:
        sys.exit(f"collab gateway: {e}")
    local.write_private(local.GATEWAY_FILE, json.dumps({"port": port, "pid": os.getpid(), "startedAt": time.time()}))

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        workers = [asyncio.create_task(server_events())]
        if not gw.lite:
            workers.append(asyncio.create_task(poll_jira_forever()))
        yield
        for w in workers:
            w.cancel()

    app.router.lifespan_context = lifespan
    print(f"collab gateway: {local.PROFILE} on 127.0.0.1:{port} for {server}", file=sys.stderr, flush=True)
    # an open event stream never ends by itself: without a shutdown timeout a stopped gateway would hang,
    # holding the lock, and no new gateway could start
    uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=2)).run(sockets=[sock])


if __name__ == "__main__":
    main()
