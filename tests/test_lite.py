"""Lite mode: no Atlassian and no Jira. Laptops register their device keys with a name, every task is made in the UI
as its own encrypted space, and people join a task only with its invite link. Uses the server, gateways and fakes of
test_flow.py."""

import time

import pytest
import sqlalchemy as sa
from test_flow import SERVER, Laptop, rows, run, server, server_client, stored_text, world  # noqa: F401 (world: the fixture)

import e2e
import local


@pytest.fixture
def lite_world(world, monkeypatch):
    monkeypatch.setattr(server.config.CONFIG, "lite", True)
    monkeypatch.setattr(server.config.CONFIG, "public_url", SERVER)
    monkeypatch.setattr(server.config.CONFIG, "client_id", "")
    return world


async def laptop(name: str, tmp) -> Laptop:
    """A laptop of a lite server, signed in with its owner's name."""
    x = Laptop(name.lower(), tmp)
    x.gw.lite = True
    r = await x.call("POST", "/local/register", {"name": name})
    assert r["user"]["name"] == name
    return x


async def my_task(x: Laptop, tid: str) -> dict:
    return next(t for t in (await x.call("GET", "/api/state"))["tasks"] if t["id"] == tid)


def test_tasks_are_created_and_joined_with_their_invite_links(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        cleo = await laptop("Cleo", lite_world)

        # No Atlassian sign-in and no teams of several tasks.
        await ana.call("POST", "/local/login", expect=400)
        await ana.call("POST", "/local/teams", {"name": "Payments"}, expect=404)
        async with server_client() as s:
            assert (await s.get("/api/info")).json() == {"mode": "lite"}
            r = await s.post("/auth/start", json={"encPk": "x", "signPk": "y", "port": 4100})
            assert r.status_code == 404

        # A task starts with its creator as its only member.
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow", "description": "Use idempotency keys"})
        t = await my_task(ana, task["id"])
        assert (t["name"], t["description"], t["createdBy"]) == ("Refund flow", "Use idempotency keys", "Ana")
        assert t["members"] == [ana.gw.me["id"]] and t["jira"] is None
        state = await ana.call("GET", "/api/state")
        assert state["lite"] and state["team"] is None
        assert not (await ben.call("GET", "/api/state"))["tasks"]

        # The invite link is the only thing needed to join; it works once.
        inv = await ana.call("POST", "/local/invites", {"task": task["id"], "for": "Ben"})
        assert [i["email"] for i in (await ana.call("GET", "/local/team", params={"task": task["id"]}))["invites"]] == ["Ben"]
        joined = await ben.call("POST", "/local/join", {"link": inv["link"]})
        assert joined["task"] == task["id"] and joined["name"] == "Refund flow"
        await cleo.call("POST", "/local/join", {"link": inv["link"]}, expect=404)
        t = await my_task(ben, task["id"])
        assert t["members"] == [ana.gw.me["id"], ben.gw.me["id"]]
        members = (await ben.call("GET", "/local/team", params={"task": task["id"]}))["members"]
        assert [m["name"] for m in members] == ["Ana", "Ben"]

        # Encrypted chat between them; Cleo sees nothing of it.
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "the webhook signs with HMAC-SHA256"})
        assert [e["text"] for e in (await my_task(ben, task["id"]))["chat"]["entries"]] == [
            "the webhook signs with HMAC-SHA256"]
        assert not (await cleo.call("GET", "/api/state"))["tasks"]
        await cleo.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "hi"}, expect=404)

        # Each task has its own members: Ben's own task is not Ana's.
        other = await ben.call("POST", "/api/tasks", {"name": "Invoices"})
        assert {t["name"] for t in (await ben.call("GET", "/api/state"))["tasks"]} == {"Refund flow", "Invoices"}
        assert {t["name"] for t in (await ana.call("GET", "/api/state"))["tasks"]} == {"Refund flow"}
        assert other["team"] != task["team"]

        # The server keeps none of it readable.
        for plain in ("Refund flow", "idempotency", "HMAC-SHA256", "Invoices", "Ana", "Ben"):
            assert plain not in await stored_text(), plain
        assert not await rows(sa.select(server.db.invites).where(server.db.invites.c.email_hash.is_not(None)))

        # Removing Ben makes a new key for Ana's devices; Ben loses the task now.
        r = await ana.call("POST", "/local/remove", {"task": task["id"], "user": ben.gw.me["id"]})
        assert r["keyVersion"] == 2
        assert {t["name"] for t in (await ben.call("GET", "/api/state"))["tasks"]} == {"Invoices"}

        # Leaving and deleting are per task.
        await ana.call("POST", "/local/leave", {"task": task["id"]}, expect=409)  # its only member deletes it instead
        await ana.call("POST", "/local/team/delete", {"task": task["id"]})
        assert not (await ana.call("GET", "/api/state"))["tasks"]

    run(scenario())


def test_registering_again_with_the_same_keys_is_the_same_account(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        uid, device = ana.gw.me["id"], ana.gw.device.id
        ana.gw.signed_out()  # the session expired
        await ana.call("POST", "/local/register", {"name": "Ana"})
        assert (ana.gw.me["id"], ana.gw.device.id) == (uid, device)

        # The keys must sign the request, recently, for this server.
        d = e2e.Device.new()
        body = {"encPk": d.enc_pk, "signPk": d.sign_pk, "at": time.time()}
        async with server_client() as s:
            for at, signer, address in ((body["at"], d, "http://elsewhere"), (body["at"], e2e.Device.new(), SERVER),
                                        (body["at"] - 3600, d, SERVER)):
                payload = {"encPk": d.enc_pk, "signPk": d.sign_pk, "server": address, "at": at}
                r = await s.post("/auth/register", json={**body, "at": at, "signature": signer.sign("register", payload)})
                assert r.status_code == 400, r.text

    run(scenario())


def test_name_changes_reach_the_tasks(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        await ana.call("POST", "/local/name", {"name": "Ana K."})
        ben.restart()
        assert (await ben.call("GET", "/api/state"))["users"][ana.gw.me["id"]]["name"] == "Ana K."

    run(scenario())


def test_first_prompt_offers_the_developers_tasks(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)

        async def prompt(sid, text):
            return await ana.call("POST", "/local/prompt", {"session": sid, "prompt": text, "project": str(lite_world)})

        assert "in no task yet" in (await prompt("s1", "add the refund endpoint"))["message"]
        first = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        await ana.call("POST", "/api/tasks", {"name": "Invoices"})
        held = await prompt("s1", "add the refund endpoint")
        assert held["block"] and "Reply with its name: Refund flow, Invoices" in held["message"]
        assert "Reply with its name" in (await prompt("s1", "1"))["message"]  # not a task's name: asked again
        linked = await prompt("s1", "refund FLOW")
        assert "now linked to the task Refund flow" in linked["message"]
        assert not (await prompt("s1", "add the refund endpoint"))["block"]
        assert "s1" in (await my_task(ana, first["id"]))["agents"]

        # The tools name a task by its name or id.
        r = await ana.call("POST", "/api/sessions/link", {"id": "s2", "task": "invoices"})
        assert r["key"] == "Invoices"
        await ana.call("POST", "/api/sessions/link", {"id": "s3", "task": "nothing"}, expect=404)

        assert (await prompt("s4", "no task"))["block"]
        assert not (await prompt("s4", "go on"))["block"]

    run(scenario())


def test_lite_server_refuses_full_mode_requests(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        headers = {"authorization": f"Bearer {ana.gw.session['token']}"}
        d = ana.gw.device
        async with server_client() as s:
            tid, key = e2e.new_id(), e2e.new_key()
            stamp = e2e.stamp(key, e2e.stamp_payload(tid, ana.gw.me["id"], d.id, d.enc_pk, d.sign_pk, 1))
            team = {"id": tid, "name": "x", "stamp": stamp, "recovery": ana.gw.recovery(tid, 1, key)}
            assert (await s.post("/api/teams", json=team, headers=headers)).status_code == 400  # no task
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        async with server_client() as s:
            r = await s.post(f"/api/teams/{task['team']}/invites", headers=headers, json={
                "id": e2e.new_id(), "email": "ben@example.com", "emailSeal": "x", "locked": "x", "keyVersion": 1,
                "signature": "x"})
            assert r.status_code == 400
            r = await s.post(f"/api/teams/{task['team']}/jira", headers=headers, json={"config": None})
            assert r.status_code == 404

    run(scenario())


def test_private_network_addresses_may_use_http():
    for url in ("http://192.168.1.20:4000", "http://10.0.0.5:4000", "http://172.16.3.4", "http://collab.local:4000",
                "http://localhost:4000", "https://collab.example.com"):
        assert local.secure_url(url) and server.config.secure_url(url), url
    for url in ("http://collab.example.com", "http://8.8.8.8:4000", "http://172.32.0.1"):
        assert not local.secure_url(url) and not server.config.secure_url(url), url
