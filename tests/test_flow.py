import asyncio
import base64
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

import httpx
import pytest
import sqlalchemy as sa

import e2e
import local
from collab import server
from conftest import PLUGIN

USERS = {
    "code-ana": {"account_id": "acc-ana", "email": "ana@example.com", "name": "Ana"},
    "code-ben": {"account_id": "acc-ben", "email": "ben@example.com", "name": "Ben"},
    "code-cleo": {"account_id": "acc-cleo", "email": "cleo@example.com", "name": "Cleo"},
}
SERVER = "http://server"


async def fake_exchange(grant):
    return {"access_token": grant.get("code", "refreshed"), "refresh_token": "refresh", "expires_in": 3600}


JIRA_SITE = "https://site.example"


async def fake_atlassian(method, url, token=None, headers=None, timeout=30, **kwargs):
    if url.endswith("/me"):
        return {**USERS[token], "account_status": "active"}
    raise AssertionError(f"unexpected Atlassian call {method} {url}: the server never reaches Jira")


class FakeJira:
    TOKENS = {f"tok-{u['name'].lower()}": u for u in USERS.values()}

    def __init__(self):
        self.issues: dict[str, dict] = {}
        self.content: dict[str, bytes] = {}
        self.links: dict[str, list[str]] = {}
        self.hidden: dict[str, set[str]] = {}
        self.outside: set[str] = set()
        self.clock = 0

    def stamp(self) -> str:
        self.clock += 1
        return f"2026-11-22T10:{self.clock // 60:02d}:{self.clock % 60:02d}.000+0000"

    def add(self, key: str, **fields) -> dict:
        issue = {"id": str(1000 + len(self.issues)), "key": key, "fields": {
            "summary": "Refund flow", "status": {"name": "To Do", "statusCategory": {"key": "new"}},
            "creator": {"accountId": "acc-ana", "displayName": "Ana"}, "assignee": None, "attachment": [],
            "comment": {"comments": [], "total": 0}, **fields}}
        self.issues[key] = issue
        self.touch(key)
        return issue

    def touch(self, key: str) -> None:
        self.issues[key]["fields"]["updated"] = self.stamp()

    def handler(self, request: httpx.Request) -> httpx.Response:
        email, _, token = base64.b64decode(request.headers["authorization"].removeprefix("Basic ")).decode().partition(":")
        user = self.TOKENS.get(token)
        if not user or user["email"] != email:
            return httpx.Response(401, json={"errorMessages": ["not authenticated"]})
        me = {"accountId": user["account_id"], "displayName": user["name"]}
        path, method = request.url.path, request.method
        if path == "/rest/api/3/myself":
            return httpx.Response(200, json=me)
        visible = {k: i for k, i in self.issues.items() if user["account_id"] not in self.hidden.get(k, set())}
        if path == "/rest/api/3/search/jql":
            found = [i for k, i in visible.items() if k not in self.outside]
            return httpx.Response(200, json={"issues": copy.deepcopy(found)})
        key = path.split("/")[5] if path.startswith("/rest/api/3/issue/") else None
        if key and path == f"/rest/api/3/issue/{key}" and method == "GET":
            if key not in visible:
                return httpx.Response(404, json={"errorMessages": ["Issue does not exist or you do not have "
                                                                   "permission to see it."]})
            return httpx.Response(200, json={"id": visible[key]["id"], "key": key})
        if path.endswith("/remotelink"):
            self.links.setdefault(key, []).append(json.loads(request.content)["globalId"])
            return httpx.Response(200, json={"id": 1})
        if path.endswith("/attachments") and method == "POST":
            assert request.headers.get("x-atlassian-token") == "no-check"
            head, _, rest = request.content.partition(b"\r\n\r\n")
            data = rest.rsplit(b"\r\n--", 1)[0]
            name = re.search(rb'filename="([^"]+)"', head)[1].decode()
            aid = str(len(self.content) + 1)
            url = f"{JIRA_SITE}/rest/api/3/attachment/content/{aid}"
            self.content[url] = data
            att = {"id": aid, "filename": name, "size": len(data), "mimeType": "text/markdown", "author": me,
                   "created": "2026-11-22T10:00:00.000+0000", "content": url}
            self.issues[key]["fields"]["attachment"].append(att)
            self.touch(key)
            return httpx.Response(200, json=[att])
        if path.endswith("/comment") and method == "POST":
            c = {"id": str(len(self.issues[key]["fields"]["comment"]["comments"]) + 1), "author": me,
                 "body": json.loads(request.content)["body"], "created": self.stamp(), "updated": self.stamp()}
            field = self.issues[key]["fields"]["comment"]
            field.update(comments=[*field["comments"], c], total=field["total"] + 1)
            self.touch(key)
            return httpx.Response(201, json=c)
        if str(request.url) in self.content:
            return httpx.Response(200, content=self.content[str(request.url)])
        raise AssertionError(f"unexpected Jira call {method} {path}")


JIRA = FakeJira()


async def jira_task(laptop, tid: str, key: str = "PAY-1", **fields) -> str:
    if key not in JIRA.issues:
        JIRA.add(key, **fields)
    await laptop.call("POST", "/api/jira", {"team": tid, "site": JIRA_SITE, "jql": "project = PAY",
                                            "token": f"tok-{laptop.name}"})
    await laptop.mod.poll_jira(tid)
    return (await laptop.mod.find_ticket(key))[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    server.db.connect(f"sqlite+aiosqlite:///{tmp_path / 'collab.db'}")
    asyncio.run(empty_database())
    monkeypatch.setattr(server.auth, "exchange", fake_exchange)
    monkeypatch.setattr(server.auth, "atlassian", fake_atlassian)
    monkeypatch.setattr(JIRA, "__dict__", FakeJira().__dict__)
    monkeypatch.setattr(server.config.CONFIG, "client_id", "client")
    monkeypatch.setattr(server.config.CONFIG, "server_key", os.urandom(32))
    server.events.clients.clear()
    server.events.presence.clear()
    server.auth.recent.clear()
    yield tmp_path
    # the database's connections close now, while a loop can run them, not later when the collector finds them
    asyncio.run(server.db.engine.dispose())


def server_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url=SERVER)


class Laptop:
    def __init__(self, name: str, tmp):
        spec = importlib.util.spec_from_file_location(f"gateway_{name}", PLUGIN / "gateway.py")
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.mod.SETTINGS_FILE = tmp / f"{name}-settings.json"
        gw = self.mod.Gateway(SERVER, 4100)
        gw.keychain = e2e.Keychain(f"test/{name}/{tmp}")
        gw.device, gw.session = None, None
        gw.http = server_client()
        gw.jira_http = httpx.AsyncClient(transport=httpx.MockTransport(JIRA.handler), follow_redirects=True)
        self.name = name
        self.mod.gw = gw
        self.gw = gw
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.mod.app), base_url="http://127.0.0.1:4100",
                                        headers={"authorization": f"Bearer {local.local_token()}"})

    def restart(self) -> None:
        self.gw.states.clear()
        self.gw.opened.clear()

    async def call(self, method: str, route: str, body=None, expect: int = 200, **kwargs):
        r = await self.client.request(method, route, json=body, **kwargs)
        assert r.status_code == expect, (route, r.status_code, r.text)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    async def atlassian_return(self, code: str) -> str:
        start = await self.call("POST", "/local/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(start["url"]).query)["state"][0]
        async with server_client() as s:
            r = await s.get("/auth/callback", params={"state": state, "code": code})
            assert r.status_code == 303, r.text
        return r.headers["location"]

    async def login(self, code: str):
        back = urllib.parse.urlsplit(await self.atlassian_return(code))
        assert back.netloc == "127.0.0.1:4100" and back.path == "/local/login/done"
        r = await self.client.get(f"{back.path}?{back.query}", headers={"authorization": ""})
        assert r.status_code == 200, r.text
        assert (await self.call("GET", "/local/status"))["signedIn"]


async def empty_database() -> None:
    async with server.db.transaction() as conn:
        await conn.run_sync(server.db.metadata.drop_all)
        await conn.execute(sa.text("DROP TABLE IF EXISTS alembic_version"))
    await server.db.migrate()


async def stored_text() -> str:
    async with server.db.transaction() as conn:
        return "\n".join([str(row) for table in server.db.metadata.sorted_tables
                          for row in await conn.execute(sa.select(table))])


async def sql(statement):
    async with server.db.transaction() as conn:
        return await conn.execute(statement)


async def rows(query) -> list[dict]:
    async with server.db.transaction() as conn:
        return await server.db.all_(conn, query)


def run(coro):
    return asyncio.run(coro)


def test_team_lifecycle(world):
    async def scenario():
        ana, ben, cleo = Laptop("ana", world), Laptop("ben", world), Laptop("cleo", world)
        for laptop, code in ((ana, "code-ana"), (ben, "code-ben"), (cleo, "code-cleo")):
            await laptop.login(code)

        team = await ana.call("POST", "/local/teams", {"name": "Payments squad"})
        tid = team["id"]

        inv = await ana.call("POST", "/local/invites", {"email": "ben@example.com"})
        link = inv["link"]
        secret = link[-10:]
        assert local.short_invite(link) == (SERVER, link[-16:-10], secret) and secret not in await stored_text()
        assert [i["email"] for i in (await ana.call("GET", "/local/team"))["invites"]] == ["ben@example.com"]

        await cleo.call("POST", "/local/join", {"link": link}, expect=403)
        wrong = secret[:-1] + ("a" if secret[-1] != "a" else "b")
        await ben.call("POST", "/local/join", {"link": link[:-10] + wrong}, expect=400)
        joined = await ben.call("POST", "/local/join", {"link": link})
        assert joined["name"] == "Payments squad"
        await ben.call("POST", "/local/join", {"link": link}, expect=404)

        info = await ana.call("GET", "/local/team")
        assert {(m["name"], m["email"]) for m in info["members"]} == {("Ana", "ana@example.com"), ("Ben", "ben@example.com")}
        assert all(d["label"] for m in info["members"] for d in m["devices"])
        assert all(d["trusted"] for m in info["members"] for d in m["devices"]) and not info["untrusted"]

        description = {"type": "doc", "content": [{"type": "paragraph", "content": [
            {"type": "text", "text": "Use idempotency keys"}]}]}
        task = {"id": await jira_task(ana, tid, description=description)}
        await ana.call("POST", "/api/tasks", {"name": "x"}, expect=404)
        await ana.call("POST", f"/api/tasks/{task['id']}", {"description": "edited"}, expect=404)
        await ana.call("POST", f"/api/tasks/{task['id']}/join")
        await ben.call("POST", f"/api/tasks/{task['id']}/join")
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "the webhook signs with HMAC-SHA256"})
        state = await ben.call("GET", "/api/state")
        t = next(x for x in state["tasks"] if x["id"] == task["id"])
        assert t["name"] == "PAY-1 Refund flow" and t["description"] == "Use idempotency keys"
        assert t["createdBy"] == "Ana"
        assert t["chat"]["entries"][0]["text"] == "the webhook signs with HMAC-SHA256"
        assert any("Ana wrote in PAY-1 Refund flow" in n["text"] for n in state["notifications"])

        up = await ana.client.post(f"/api/tasks/{task['id']}/files", params={"name": "spec/refunds.md"},
                                   content=b"# Refunds\nJira design", headers={"content-type": "text/markdown"})
        assert up.status_code == 200, up.text
        t = next(x for x in (await ben.call("GET", "/api/state"))["tasks"] if x["id"] == task["id"])
        f = next(iter(t["files"].values()))
        assert f["name"] == "spec/refunds.md" and f["author"] == "Ana" and f["url"].startswith(JIRA_SITE)
        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        await ana.mod.poll_jira(tid)
        got = await ben.client.get(f"/api/tasks/{task['id']}/file", params={"name": "spec/refunds.md"})
        assert got.content == b"# Refunds\nJira design"
        assert "Jira design" not in await stored_text()

        await ben.call("POST", f"/api/tasks/{task['id']}/comments", {"text": "looks good\nship it"})
        await ben.mod.poll_jira(tid)
        t = next(x for x in (await ana.call("GET", "/api/state"))["tasks"] if x["id"] == task["id"])
        assert [(c["author"], c["text"]) for c in t["comments"]] == [("Ben", "looks good\nship it")]

        await ana.call("POST", "/api/sessions", {"id": "sess-ana", "name": "refunds branch", "folder": "/home/ana/pay"})
        await ana.call("POST", "/api/sessions/sess-ana/context", {
            "generation": 1, "offset": 0, "end": 120, "format": 3, "commit": "c0ffee", "ref": "refs/mirror/acc-ana/sess-ana",
            "remote": "git@git.example:acme/payments.git",
            "data": json.dumps({"role": "developer", "text": "add the refund endpoint"}) + "\n"})
        ctx = await ben.call("GET", "/api/sessions/sess-ana/context")
        assert "add the refund endpoint" in ctx["data"] and ctx["chunks"] == 1
        assert (ctx["commit"], ctx["remote"]) == ("c0ffee", "git@git.example:acme/payments.git")
        assert (await ben.call("GET", "/api/state"))["sessions"]["sess-ana"]["context"]["ref"] == "refs/mirror/acc-ana/sess-ana"

        for plain in ("Payments squad", "idempotency", "HMAC-SHA256", "refund endpoint", "refunds branch",
                      "/home/ana/pay", "PAY-1", "Refund flow", "spec/refunds.md", "ship it", JIRA_SITE,
                      "ana@example.com", "ben@example.com", "acme/payments", "c0ffee", "refs/mirror"):
            assert plain not in await stored_text(), plain

        await cleo.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "cleo@example.com"}))["link"]})
        pending = await ana.call("POST", "/local/invites", {"email": "dan@example.com"})

        ben_id = "acc-ben"
        removed = await ana.call("POST", "/local/remove", {"user": ben_id})
        assert removed["keyVersion"] == 2
        await ben.call("GET", "/api/state", expect=200)
        assert (await ben.call("GET", "/api/state"))["team"] is None
        async with server_client() as s:
            r = await s.get(f"/api/teams/{tid}/state", headers={"authorization": f"Bearer {ben.gw.session['token']}"})
            assert r.status_code == 403
        assert not (await ana.call("GET", "/local/team"))["invites"]
        assert pending["link"]

        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "after the key change"})
        await cleo.call("POST", f"/api/tasks/{task['id']}/join")
        t = next(x for x in (await cleo.call("GET", "/api/state"))["tasks"] if x["id"] == task["id"])
        assert [e["text"] for e in t["chat"]["entries"]] == ["the webhook signs with HMAC-SHA256", "after the key change"]
        assert cleo.gw.teams[tid]["view"]["keyVersion"] == 2 and set(cleo.gw.teams[tid]["keys"]) == {1, 2}
        return ana, cleo, tid, task

    run(scenario())


def test_concurrent_removal_and_stale_package(world):
    async def scenario():
        ana, ben, cleo = Laptop("ana", world), Laptop("ben", world), Laptop("cleo", world)
        for laptop, code in ((ana, "code-ana"), (ben, "code-ben"), (cleo, "code-cleo")):
            await laptop.login(code)
        tid = (await ana.call("POST", "/local/teams", {"name": "t"}))["id"]
        for laptop, email in ((ben, "ben@example.com"), (cleo, "cleo@example.com")):
            await laptop.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": email}))["link"]})
        team = await ana.gw.team(tid)
        payload = {"team": tid, "version": 1, "basedOn": 0, "by": ana.gw.device.id, "removed": [], "roster": [],
                   "wrapped": {}, "previous": ""}
        async with server_client() as s:
            r = await s.post(f"/api/teams/{tid}/rotate", json={"payload": payload, "signature": ana.gw.device.sign("rotate", payload)},
                             headers={"authorization": f"Bearer {ana.gw.session['token']}"})
            assert r.status_code == 409
        await ana.call("POST", "/local/admins", {"user": "acc-cleo", "admin": True})
        await cleo.call("POST", "/local/remove", {"user": "acc-ben"})
        ana.gw.teams[tid] = team
        r = await ana.call("POST", "/local/remove", {"user": "acc-cleo"})
        assert r["keyVersion"] == 3

    run(scenario())


def test_tampering_server_is_detected(world):
    async def scenario():
        ana, ben = Laptop("ana", world), Laptop("ben", world)
        await ana.login("code-ana")
        await ben.login("code-ben")
        tid = (await ana.call("POST", "/local/teams", {"name": "t"}))["id"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "ben@example.com"}))["link"]})
        task = {"id": await jira_task(ana, tid)}
        await ana.call("POST", f"/api/tasks/{task['id']}/join")
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "original"})
        db = server.db

        fake = e2e.Device.new()
        await sql(sa.insert(db.devices).values(id="fake", user_id="acc-ben", enc_pk=fake.enc_pk, sign_pk=fake.sign_pk,
                                               created_at=1e12))
        await sql(sa.insert(db.team_devices).values(team_id=tid, device_id="fake", user_id="acc-ben",
                                                    enc_pk=fake.enc_pk, sign_pk=fake.sign_pk,
                                                    stamp=e2e.b64e(os.urandom(32)), stamp_version=1, added_at=1e12))
        ana.gw.teams.clear()
        info = await ana.call("GET", "/local/team")
        assert info["untrusted"] == ["fake"]
        r = await ana.call("POST", "/local/remove", {"user": "acc-ben"})
        assert set(r["removed"]) == {"fake", ben.gw.device.id}
        key2 = db.team_keys.c.team_id == tid, db.team_keys.c.version == 2
        pkg = (await rows(sa.select(db.team_keys).where(*key2)))[0]
        assert "fake" not in pkg["payload"]["wrapped"]

        first = (await rows(sa.select(db.chat_entries)))[0]
        await sql(sa.insert(db.chat_entries).values({**{k: v for k, v in first.items() if k != "seq"}, "id": "moved"}))
        ana.restart()
        state = await ana.call("GET", "/api/state")
        texts = [e["text"] for e in state["tasks"][0]["chat"]["entries"]]
        assert texts == ["original", ana.mod.UNREADABLE]

        forger = e2e.Device.new()
        forged = {**pkg["payload"], "removed": []}
        await sql(sa.update(db.team_keys).where(*key2).values(payload=forged, signature=forger.sign("rotate", forged)))
        ana.gw.teams.clear()
        await ana.call("GET", "/api/state", expect=409)

    run(scenario())


def test_server_rolls_back_key_version(world):
    async def scenario():
        ana, ben = Laptop("ana", world), Laptop("ben", world)
        await ana.login("code-ana")
        await ben.login("code-ben")
        tid = (await ana.call("POST", "/local/teams", {"name": "t"}))["id"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "ben@example.com"}))["link"]})
        cleo = Laptop("cleo", world)
        await cleo.login("code-cleo")
        await cleo.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "cleo@example.com"}))["link"]})
        await ana.call("POST", "/local/remove", {"user": "acc-cleo"})
        await ben.call("GET", "/api/state")
        await roll_back(tid)
        ben.gw.teams.clear()
        await ben.call("GET", "/api/state", expect=409)

    run(scenario())


async def roll_back(tid: str) -> None:
    db = server.db
    await sql(sa.update(db.teams).where(db.teams.c.id == tid).values(key_version=1))
    await sql(sa.delete(db.team_keys).where(db.team_keys.c.team_id == tid, db.team_keys.c.version == 2))


async def team_of_two(world):
    ana, ben = Laptop("ana", world), Laptop("ben", world)
    await ana.login("code-ana")
    await ben.login("code-ben")
    tid = (await ana.call("POST", "/local/teams", {"name": "t"}))["id"]
    await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "ben@example.com"}))["link"]})
    return ana, ben, tid


def test_server_cannot_change_authors_or_order(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = {"id": await jira_task(ana, tid)}
        for laptop in (ana, ben):
            await laptop.call("POST", f"/api/tasks/{task['id']}/join")
        for text in ("one", "two", "three"):
            await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": text})
        assert (await ben.call("GET", "/api/state"))["warnings"] == []

        e = server.db.chat_entries
        first, second, _third = await rows(sa.select(e).order_by(e.c.seq))
        await sql(sa.update(e).where(e.c.seq == first["seq"]).values(by="acc-ben"))
        await sql(sa.delete(e).where(e.c.seq == second["seq"]))
        ben.restart()
        state = await ben.call("GET", "/api/state")
        assert [e["text"] for e in state["tasks"][0]["chat"]["entries"]] == [ana.mod.UNREADABLE, "three"]
        assert any("someone else" in w for w in state["warnings"])
        assert any("was removed" in w for w in state["warnings"])

        await ben.call("POST", "/api/sessions", {"id": "sess-ben", "name": "ben's agent"})
        await sql(sa.insert(server.db.task_agents).values(task_id=task["id"], session_id="sess-ben", proof="",
                                                          added_at=1e12))
        ana.restart()
        state = await ana.call("GET", "/api/state")
        assert "sess-ben" not in state["tasks"][0]["agents"]
        await ben.call("POST", f"/api/tasks/{task['id']}/agents", {"agent": "sess-ben", "assign": True})
        assert "sess-ben" in (await ana.call("GET", "/api/state"))["tasks"][0]["agents"]

    run(scenario())


def test_sign_in_started_elsewhere_gives_no_token(world):
    async def scenario():
        ana, mallory = Laptop("ana", world), Laptop("mallory", world)
        await ana.login("code-ana")
        back = urllib.parse.urlsplit(await mallory.atlassian_return("code-ana"))
        r = await ana.client.get(f"{back.path}?{back.query}", headers={"authorization": ""})
        assert r.status_code == 400
        assert not (await mallory.call("GET", "/local/status"))["signedIn"]
        assert len(await rows(sa.select(server.db.devices))) == 1
        lid = urllib.parse.parse_qs(back.query)["id"][0]
        async with server_client() as s:
            r = await s.post("/auth/finish", json={"id": lid, "code": "guess"})
            assert r.status_code == 410

    run(scenario())


def test_a_session_lasts_from_its_last_use_and_is_extended_at_most_once_an_hour(world):
    async def scenario():
        ana = Laptop("ana", world)
        await ana.login("code-ana")
        tokens = server.db.tokens
        headers = {"authorization": f"Bearer {ana.gw.session['token']}"}
        lasting, hour = server.config.SESSION_TOKEN_SECONDS, server.config.TOKEN_REFRESH_SECONDS

        async def me(expect: int = 200) -> float | None:
            async with server_client() as s:
                assert (await s.get("/api/me", headers=headers)).status_code == expect
            found = await rows(sa.select(tokens.c.expires_at))
            return found[0]["expires_at"] if found else None

        recent = (await rows(sa.select(tokens.c.expires_at)))[0]["expires_at"] - 60
        await sql(sa.update(tokens).values(expires_at=recent))
        assert await me() == recent  # used within the hour: no write
        await sql(sa.update(tokens).values(expires_at=time.time() + lasting - 2 * hour))
        assert await me() > time.time() + lasting - 60  # older: 30 days from now again
        await sql(sa.update(tokens).values(expires_at=time.time() - 1))
        await me(expect=401)

    run(scenario())


def test_a_device_outside_the_team_is_refused_and_an_unknown_team_is_not_found(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        cleo = Laptop("cleo", world)
        await cleo.login("code-cleo")
        async with server_client() as s:
            for who, team, status in ((cleo, tid, 403), (ana, "nosuchteam", 404), (ben, tid, 200)):
                r = await s.get(f"/api/teams/{team}/state", headers={"authorization": f"Bearer {who.gw.session['token']}"})
                assert r.status_code == status, r.text
        await ana.call("POST", "/local/remove", {"user": "acc-ben"})
        async with server_client() as s:
            r = await s.get(f"/api/teams/{tid}/keys", headers={"authorization": f"Bearer {ben.gw.session['token']}"})
            assert r.status_code == 403

    run(scenario())


def test_membership_changes_are_noticed_locally(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await sql(sa.delete(server.db.notifications))
        texts = [n["text"] for n in (await ana.call("GET", "/api/state"))["notifications"]]
        assert "Ben joined the team" in texts
        await ana.call("POST", "/api/notifications/read")
        assert all(n["read"] for n in (await ana.call("GET", "/api/state"))["notifications"])

    run(scenario())


def test_context_gap_between_loads_is_detected(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await ana.call("POST", "/api/sessions", {"id": "s1", "name": "agent"})
        for start, end in ((0, 10), (10, 20), (20, 30)):
            await ana.call("POST", "/api/sessions/s1/context", {"generation": 1, "offset": start, "end": end, "format": 3,
                                                                "data": f"chunk {start}\n"})
        first = await ben.call("GET", "/api/sessions/s1/context", params={"since": 0})
        assert first["lastEnd"] == 30 and first["chunks"] == 3
        await ben.call("GET", "/api/sessions/s1/context", params={"since": 2, "after": 20})
        await ben.call("GET", "/api/sessions/s1/context", params={"since": 2, "after": 10}, expect=409)
        newest = await ben.call("GET", "/api/sessions/s1/context", params={"since": 2, "tail": "true"})
        assert newest["data"] == "chunk 20\n" and newest["lastEnd"] == 30

    run(scenario())


def test_server_keeps_no_atlassian_grant(world):
    async def scenario():
        ana = Laptop("ana", world)
        await ana.login("code-ana")
        await ana.call("POST", "/local/teams", {"name": "t"})
        assert "code-ana" not in await stored_text() and "refresh" not in await stored_text()

    run(scenario())


def test_rollback_is_refused_even_after_losing_the_keychain_entry(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        cleo = Laptop("cleo", world)
        await cleo.login("code-cleo")
        await cleo.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"email": "cleo@example.com"}))["link"]})
        td = server.db.team_devices
        bens = td.c.team_id == tid, td.c.device_id == ben.gw.device.id
        old_recovery = (await rows(sa.select(td.c.recovery).where(*bens)))[0]["recovery"]
        await ana.call("POST", "/local/remove", {"user": "acc-cleo"})
        await ben.call("GET", "/api/state")
        await roll_back(tid)
        await sql(sa.update(td).where(*bens).values(recovery=old_recovery))
        ben.gw.keychain.delete(f"team:{tid}")
        ben.gw.teams.clear()
        await ben.call("GET", "/api/state", expect=409)

    run(scenario())


def test_rate_limit(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        codes = [(await ana.client.post("/local/invites", json={"email": f"x{i}@example.com"})).status_code
                 for i in range(server.config.RATE_LIMIT + 1)]
        assert codes[-1] == 429 and 200 in codes

    run(scenario())


def test_secure_addresses():
    assert local.secure_url("https://collab.example.com")
    assert local.secure_url("http://127.0.0.1:4000") and local.secure_url("http://localhost:4000")
    assert not local.secure_url("http://collab.example.com")
    with pytest.raises(SystemExit):
        server.config.configure({"COLLAB_ATLASSIAN_CLIENT_ID": "a", "COLLAB_ATLASSIAN_CLIENT_SECRET": "b",
                                 "COLLAB_SERVER_KEY": base64.b64encode(os.urandom(32)).decode(),
                                 "COLLAB_PUBLIC_URL": "http://collab.example.com"})


def test_guard_blocks_agents_from_collab_secrets():
    def guard(tool_input):
        r = subprocess.run([sys.executable, str(PLUGIN / "guard.py")], input=json.dumps({"tool_input": tool_input}),
                           capture_output=True, text=True, check=True)
        return "deny" in r.stdout
    assert guard({"command": "curl -s http://127.0.0.1:4100/local/invites -d '{}'"})
    assert guard({"file_path": str(local.STATE / "local-token")})
    assert guard({"command": "collab invite eve@example.com"})
    assert guard({"command": "secret-tool lookup service collab"})
    assert guard({"command": "echo collab-invite:https://x/1#abc"})
    assert not guard({"command": "curl http://localhost:3000/api/users"})
    assert not guard({"command": "pytest -q"})
    assert not guard({"file_path": "README.md", "content": f"logs in {local.STATE}/gateway.log; run collab invite EMAIL"})
    assert not guard({"file_path": "guard.py", "old_string": "x", "new_string": "local-token collab-invite:"})


def test_server_key_command_and_default_location(tmp_path, monkeypatch):
    key_file = tmp_path / "config" / "collab" / "server.key"
    monkeypatch.setattr(server.config, "DEFAULT_KEY_FILE", key_file)
    env = {"COLLAB_ATLASSIAN_CLIENT_ID": "a", "COLLAB_ATLASSIAN_CLIENT_SECRET": "b"}
    with pytest.raises(SystemExit, match="no server key"):
        server.config.configure(env, data_dir=tmp_path / "data")
    server.config.write_server_key(key_file)
    assert oct(key_file.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(SystemExit, match="already exists"):
        server.config.write_server_key(key_file)
    monkeypatch.setattr(server.config.CONFIG, "server_key", b"")
    server.config.configure(env, data_dir=tmp_path / "data")
    assert len(server.config.CONFIG.server_key) == 32


def test_jira_tickets_reach_the_server_only_encrypted(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid, assignee={"accountId": "acc-ben", "displayName": "Ben"})
        tasks = server.db.tasks

        async def stored_task():
            return (await rows(sa.select(tasks).where(tasks.c.id == task)))[0]

        members = await rows(sa.select(server.db.task_members.c.user_id).where(server.db.task_members.c.task_id == task))
        assert {"user_id": "acc-ben"} in members
        assert JIRA.links["PAY-1"] == [f"collab-task-{task}"]
        for plain in ("PAY-1", "Refund flow", JIRA_SITE, "project = PAY"):
            assert plain not in await stored_text(), plain

        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        assert (await ben.mod.find_ticket("PAY-1"))[1] == task

        JIRA.issues["PAY-1"]["fields"]["attachment"] = [{
            "id": 7, "filename": "plan.pdf", "size": 3, "mimeType": "application/pdf", "created": "2026-11-22T10:00:00.000+0000",
            "author": {"accountId": "acc-ben", "displayName": "Ben"}, "content": f"{JIRA_SITE}/rest/api/3/attachment/content/7"}]
        JIRA.issues["PAY-1"]["fields"]["comment"] = {"total": 1, "comments": [{
            "id": 9, "author": {"accountId": "acc-out", "displayName": "Outside Person"},
            "body": {"type": "doc", "content": [{"type": "paragraph", "content": [
                {"type": "text", "text": "ping "}, {"type": "mention", "attrs": {"text": "@Ana"}}]}]},
            "created": "2026-11-22T11:00:00.000+0000", "updated": "2026-11-22T11:00:00.000+0000"}]}
        JIRA.touch("PAY-1")
        await ben.mod.poll_jira(tid)
        state = await ana.call("GET", "/api/state")
        out = next(x for x in state["tasks"] if x["id"] == task)
        assert [(f["name"], f["author"]) for f in out["files"].values()] == [("plan.pdf", "Ben")]
        assert [(c["author"], c["text"]) for c in out["comments"]] == [("Outside Person", "ping @Ana")]
        notes = (await ben.call("GET", "/api/state"))["notifications"]
        assert any(n["text"] == "plan.pdf was attached to PAY-1 in Jira" for n in notes)
        assert state["warnings"] == []

        t = await stored_task()
        updated, jira = t["jira_updated"], t["jira"]
        await ana.mod.poll_jira(tid)
        t = await stored_task()
        assert (t["jira_updated"], t["jira"]) == (updated, jira)
        stale = await ana.gw.post(f"/api/teams/{tid}/tickets/{task}", {"jira": jira, "updated": updated - 1})
        assert stale == {"accepted": False}

        linked = await ana.call("POST", "/api/sessions/link", {"id": "s1", "key": "pay-1", "name": "PAY-1-refunds"})
        assert linked["task"] == task
        assert not (await ana.call("GET", "/api/sessions/s1/context/status"))["paused"]
        JIRA.issues["PAY-1"]["fields"]["status"] = {"name": "Done", "statusCategory": {"key": "done"}}
        JIRA.touch("PAY-1")
        await ana.mod.poll_jira(tid)
        assert (await ana.call("GET", "/api/sessions/s1/context/status"))["paused"]

        await sql(sa.update(tasks).where(tasks.c.id == task).values(jira_updated=tasks.c.jira_updated + 1))
        ana.restart()
        assert any("update time" in w for w in (await ana.call("GET", "/api/state"))["warnings"])

    run(scenario())


def test_migrations_match_the_tables(world):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    async def differences():
        async with server.db.transaction() as conn:
            return await conn.run_sync(lambda c: compare_metadata(MigrationContext.configure(c), server.db.metadata))

    assert run(differences()) == []


def test_context_chunks_are_rows(world):
    async def scenario():
        ana, ben, _tid = await team_of_two(world)
        await ana.call("POST", "/api/sessions", {"id": "s1", "name": "agent"})
        chunks = server.db.context_chunks

        async def upload(generation, offset, end, text):
            return await ana.call("POST", "/api/sessions/s1/context", {
                "generation": generation, "offset": offset, "end": end, "format": 3,
                "data": json.dumps({"role": "developer", "text": text}) + "\n"})

        await upload(1, 0, 10, "first")
        await upload(1, 10, 20, "second")
        await upload(1, 10, 20, "second")
        stored = await rows(sa.select(chunks.c.generation, chunks.c.n, chunks.c.start, chunks.c.end))
        assert stored == [{"generation": 1, "n": 0, "start": 0, "end": 10}, {"generation": 1, "n": 1, "start": 10, "end": 20}]
        assert "second" in (await ben.call("GET", "/api/sessions/s1/context"))["data"]

        await upload(2, 0, 5, "rewritten")
        assert await rows(sa.select(chunks.c.generation, chunks.c.n)) == [{"generation": 2, "n": 0}]
        data = (await ben.call("GET", "/api/sessions/s1/context"))["data"]
        assert "rewritten" in data and "second" not in data

    run(scenario())


def test_concurrent_changes_are_applied_one_after_the_other(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)

        await asyncio.gather(*[laptop.gw.post(f"/api/teams/{tid}/tickets/{task}", {"jira": f"e1.{n}", "updated": 1e10 + n})
                               for n in range(20) for laptop in (ana, ben)])
        tasks = server.db.tasks
        assert (await rows(sa.select(tasks.c.jira, tasks.c.jira_updated).where(tasks.c.id == task))) == [
            {"jira": "e1.19", "jira_updated": 1e10 + 19}]

        await ana.call("POST", "/api/sessions", {"id": "s1", "name": "agent"})
        chunk = {"generation": 1, "offset": 0, "end": 10, "data": "e1.x", "size": 1}
        await asyncio.gather(*[ana.gw.post("/api/sessions/s1/context", chunk) for _ in range(10)])
        assert len(await rows(sa.select(server.db.context_chunks))) == 1

    run(scenario())


def test_gateways_load_only_what_changed(world, monkeypatch):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)
        for laptop in (ana, ben):
            await laptop.call("POST", f"/api/tasks/{task}/join")
        for text in ("one", "two"):
            await ana.call("POST", f"/api/tasks/{task}/chat", {"text": text})
        first = await ben.call("GET", "/api/state")
        rev = ben.gw.states[tid]["rev"]

        await ana.call("POST", f"/api/tasks/{task}/chat", {"text": "three"})
        changes = await ben.gw.get(f"/api/teams/{tid}/state", params={"since": rev})
        assert changes["since"] == rev and [e["id"] for x in changes["tasks"] for e in x["chat"]["entries"]] == [
            e["id"] for e in (await ana.call("GET", "/api/state"))["tasks"][0]["chat"]["entries"][2:]]

        opened = []
        decrypt = e2e.decrypt_json
        monkeypatch.setattr(e2e, "decrypt_json", lambda *a: opened.append(a[2]) or decrypt(*a))
        merged = await ben.call("GET", "/api/state")
        assert [e["text"] for e in merged["tasks"][0]["chat"]["entries"]] == ["one", "two", "three"]
        assert len([a for a in opened if "|chat|" in a]) == 1
        opened.clear()
        assert (await ben.call("GET", "/api/state"))["tasks"] == merged["tasks"]
        assert opened == []
        ben.restart()
        whole = await ben.call("GET", "/api/state")
        assert whole["tasks"] == merged["tasks"] and len(first["tasks"][0]["chat"]["entries"]) == 2

        e = server.db.chat_entries
        rev = (await sql(sa.update(server.db.teams).where(server.db.teams.c.id == tid)
                         .values(rev=server.db.teams.c.rev + 1).returning(server.db.teams.c.rev))).scalar_one()
        await sql(sa.update(e).where(e.c.id == merged["tasks"][0]["chat"]["entries"][0]["id"]).values(by="acc-ben", rev=rev))
        await sql(sa.update(server.db.tasks).values(rev=rev))
        state = await ben.call("GET", "/api/state")
        assert [x["text"] for x in state["tasks"][0]["chat"]["entries"]] == [ana.mod.UNREADABLE, "two", "three"]
        assert any("someone else" in w for w in state["warnings"])

        await sql(sa.update(server.db.teams).values(rev=1))
        await ben.call("GET", "/api/state")
        assert ben.gw.states[tid]["rev"] == 1

    run(scenario())


def test_database_is_chosen_by_url(tmp_path):
    assert server.db.connect(f"sqlite+aiosqlite:///{tmp_path / 'x.db'}").dialect.name == "sqlite"
    with pytest.raises(SystemExit, match="must be"):
        server.db.connect("mysql+aiomysql://u:p@host/collab")


def test_ask_ai_is_answered_by_the_askers_gateway(world, monkeypatch):
    prompts = []

    async def fake_claude(prompt, cwd, config_dir, repos=()):
        prompts.append(prompt)
        return "the refunds use idempotency keys"

    async def scenario():
        ana, ben, tid = await team_of_two(world)
        monkeypatch.setattr(ana.mod.fresh, "run_claude", fake_claude)
        task = await jira_task(ana, tid)
        for laptop in (ana, ben):
            await laptop.call("POST", f"/api/tasks/{task}/join")
        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        await ben.call("POST", "/api/sessions/link", {"id": "s-ben", "key": "PAY-1", "name": "PAY-1-refunds"})
        await ben.call("POST", "/api/sessions/s-ben/context", {
            "generation": 1, "offset": 0, "end": 10, "format": 3,
            "data": json.dumps({"role": "developer", "text": "store an idempotency key per refund"}) + "\n"})

        await ana.call("POST", f"/api/tasks/{task}/chat", {"text": "how do refunds avoid doubles?", "ask": True})
        await asyncio.gather(*ana.gw.background)
        assert "store an idempotency key per refund" in prompts[0] and "how do refunds avoid doubles?" in prompts[0]
        t = next(x for x in (await ben.call("GET", "/api/state"))["tasks"] if x["id"] == task)
        question, answer = t["chat"]["entries"]
        assert question["status"] == "done" and answer["answers"] == question["id"]
        assert answer["text"] == "the refunds use idempotency keys" and answer["ai"]

        with pytest.raises(ben.mod.HTTPException) as refused:
            await ben.gw.post(f"/api/tasks/{task}/chat/{question['id']}/answer", {"id": "x", "text": "e1.x"})
        assert refused.value.status_code == 403
        got = await ana.call("POST", f"/api/tasks/{task}/ask", {"question": "who works on it?"})
        assert got["answer"] == "the refunds use idempotency keys" and len(prompts) == 2

    run(scenario())


def test_ask_ai_reads_only_new_context_and_starts_over_after_a_compaction(world):
    def record(text):
        return json.dumps({"role": "developer", "text": text}) + "\n"

    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)
        for laptop in (ana, ben):
            await laptop.call("POST", f"/api/tasks/{task}/join")
        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        await ben.call("POST", "/api/sessions/link", {"id": "s-ben", "key": "PAY-1", "name": "PAY-1-refunds"})
        upload = lambda generation, offset, end, text: ben.call("POST", "/api/sessions/s-ben/context", {
            "generation": generation, "offset": offset, "end": end, "format": 3, "data": record(text)})

        reads = []
        get_context = ana.mod.get_context

        async def counted(sid, since=0, after=0):
            reads.append(since)
            return await get_context(sid, since=since, after=after)

        ana.mod.get_context = counted
        await upload(1, 0, 10, "one")
        assert (await ana.mod.cached_context("s-ben"))["data"] == record("one")
        await upload(1, 10, 20, "two")
        assert (await ana.mod.cached_context("s-ben"))["data"] == record("one") + record("two")
        assert reads == [0, 1]

        await upload(2, 0, 30, "summary")
        assert (await ana.mod.cached_context("s-ben"))["data"] == record("summary")
        assert reads[-1] == 0

    run(scenario())


def test_gateway_syncs_and_tracks_the_conversations_hooks_report(world, monkeypatch):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await jira_task(ana, tid)
        await ana.call("POST", "/api/sessions/link", {"id": "s1", "key": "PAY-1", "name": "PAY-1-refunds"})
        loop = asyncio.get_running_loop()

        def through_ana(method, route, body=None):
            r = asyncio.run_coroutine_threadsafe(ana.client.request(method, route, json=body), loop).result()
            return r.status_code, r.json()

        monkeypatch.setattr(ana.mod.sync, "request", through_ana)
        transcript = world / "s1.jsonl"
        transcript.write_text(json.dumps({"type": "user", "timestamp": "2026-11-22T10:00:00Z",
                                          "message": {"role": "user", "content": "add the refund endpoint"}}) + "\n")
        project = world / "project"
        project.mkdir()

        await ana.call("POST", "/local/sync", {"session": "s1", "transcript": str(transcript), "project": str(project),
                                               "pid": os.getpid(), "event": "Stop"})
        await asyncio.gather(*ana.gw.background)
        assert "add the refund endpoint" in (await ben.call("GET", "/api/sessions/s1/context"))["data"]
        assert ana.mod.presence() == ["s1"]
        assert ana.gw.local_sessions["s1"]["project"] == str(project)

        await ana.call("POST", "/local/sync", {"session": "s1", "transcript": str(transcript), "event": "SessionEnd"})
        await asyncio.gather(*ana.gw.background)
        assert ana.mod.presence() == []
        ana.gw.local_sessions["s1"].update(open=True, pid=2**22 + 1)
        assert ana.mod.presence() == [] and not ana.gw.local_sessions["s1"]["open"]
        await ana.call("POST", "/local/sync", {"session": "../x", "transcript": "t"}, expect=400)

    run(scenario())


def test_first_prompt_waits_for_a_ticket_or_no_ticket(world):
    async def scenario():
        ana, _ben, tid = await team_of_two(world)
        await jira_task(ana, tid, assignee={"accountId": "acc-ana", "displayName": "Ana"})

        async def prompt(sid, text):
            return await ana.call("POST", "/local/prompt", {"session": sid, "prompt": text, "project": str(world)})

        held = await prompt("s1", "add the refund endpoint")
        assert held["block"] and "PROJ-123" in held["message"] and "PAY-1 Refund flow" in held["message"]
        assert "not among" in (await prompt("s1", "PAY-9"))["message"]
        linked = await prompt("s1", "pay-1")
        assert linked["block"] and "now linked to the PAY-1 task" in linked["message"]
        assert not (await prompt("s1", "add the refund endpoint"))["block"]
        assert "s1" in next(t for t in (await ana.call("GET", "/api/state"))["tasks"])["agents"]

        assert (await prompt("s2", "no ticket"))["block"]
        assert not (await prompt("s2", "add the refund endpoint"))["block"]
        assert ana.gw.local_sessions["s2"]["noTicket"]

    run(scenario())


def test_published_context_carries_no_timestamps():
    import sync

    line = {"type": "user", "timestamp": "2026-11-22T23:14:05.123Z", "message": {"role": "user", "content": "fix it"}}
    records = sync.condense(line, {})
    assert records == [{"role": "developer", "text": "fix it"}]
    assert "23:14" not in sync.conversation_lines(json.dumps(line).encode() + b"\n", {})
