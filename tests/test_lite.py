import asyncio
import base64
from pathlib import Path
import os
import http.server
import json
import re
import ssl
import threading
import time

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from test_flow import SERVER, Laptop, rows, run, server, server_client, stored_text, world

import e2e
import local


@pytest.fixture
def lite_world(world, monkeypatch):
    monkeypatch.setattr(server.config.CONFIG, "lite", True)
    monkeypatch.setattr(server.config.CONFIG, "public_url", SERVER)
    monkeypatch.setattr(server.config.CONFIG, "client_id", "")
    return world


async def laptop(name: str, tmp) -> Laptop:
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

        await ana.call("POST", "/local/login", expect=400)
        await ana.call("POST", "/local/teams", {"name": "Payments"}, expect=404)
        async with server_client() as s:
            assert (await s.get("/api/info")).json() == {"mode": "lite"}
            r = await s.post("/auth/start", json={"encPk": "x", "signPk": "y", "port": 4100})
            assert r.status_code == 404

        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow", "description": "Use idempotency keys"})
        t = await my_task(ana, task["id"])
        assert (t["name"], t["description"], t["createdBy"]) == ("Refund flow", "Use idempotency keys", "Ana")
        assert t["members"] == [ana.gw.me["id"]] and t["jira"] is None
        state = await ana.call("GET", "/api/state")
        assert state["lite"] and state["team"] is None
        assert not (await ben.call("GET", "/api/state"))["tasks"]

        ana.gw.pin = "the-server-certificate-pin"
        inv = await ana.call("POST", "/local/invites", {"task": task["id"], "for": "Ben"})
        assert inv["link"].startswith(f"collab-invite:{SERVER}/") and "?pin=the-server-certificate-pin#" in inv["link"]
        assert [i["email"] for i in (await ana.call("GET", "/local/team", params={"task": task["id"]}))["invites"]] == ["Ben"]
        ben.gw.pin = "another-certificate-pin"
        await ben.call("POST", "/local/join", {"link": inv["link"]}, expect=400)
        ben.gw.pin = cleo.gw.pin = ana.gw.pin
        joined = await ben.call("POST", "/local/join", {"link": inv["link"]})
        assert joined["task"] == task["id"] and joined["name"] == "Refund flow"
        await cleo.call("POST", "/local/join", {"link": inv["link"]}, expect=404)
        t = await my_task(ben, task["id"])
        assert t["members"] == [ana.gw.me["id"], ben.gw.me["id"]]
        members = (await ben.call("GET", "/local/team", params={"task": task["id"]}))["members"]
        assert [m["name"] for m in members] == ["Ana", "Ben"]

        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "the webhook signs with HMAC-SHA256"})
        assert [e["text"] for e in (await my_task(ben, task["id"]))["chat"]["entries"]] == [
            "the webhook signs with HMAC-SHA256"]
        assert not (await cleo.call("GET", "/api/state"))["tasks"]
        await cleo.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "hi"}, expect=404)

        other = await ben.call("POST", "/api/tasks", {"name": "Invoices"})
        assert {t["name"] for t in (await ben.call("GET", "/api/state"))["tasks"]} == {"Refund flow", "Invoices"}
        assert {t["name"] for t in (await ana.call("GET", "/api/state"))["tasks"]} == {"Refund flow"}
        assert other["team"] != task["team"]

        stored = await stored_text()
        for plain in ("Refund flow", "idempotency", "HMAC-SHA256", "Invoices", "Ana", "Ben"):
            # Whole words only: a short name can turn up by chance inside base64 ciphertext.
            assert not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(plain)}(?![A-Za-z0-9_-])", stored), plain
        assert not await rows(sa.select(server.db.invites).where(server.db.invites.c.email_hash.is_not(None)))

        r = await ana.call("POST", "/local/remove", {"task": task["id"], "user": ben.gw.me["id"]})
        assert r["keyVersion"] == 2
        assert {t["name"] for t in (await ben.call("GET", "/api/state"))["tasks"]} == {"Invoices"}

        await ana.call("POST", "/local/leave", {"task": task["id"]}, expect=409)
        await ana.call("POST", "/local/team/delete", {"task": task["id"]})
        assert not (await ana.call("GET", "/api/state"))["tasks"]

    run(scenario())


def test_registering_again_with_the_same_keys_is_the_same_account(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        uid, device = ana.gw.me["id"], ana.gw.device.id
        ana.gw.signed_out()
        await ana.call("POST", "/local/register", {"name": "Ana"})
        assert (ana.gw.me["id"], ana.gw.device.id) == (uid, device)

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

        async def prompt(sid, text, folder="project"):
            (lite_world / folder).mkdir(exist_ok=True)
            return await ana.call("POST", "/local/prompt", {"session": sid, "prompt": text,
                                                            "project": str(lite_world / folder)})

        assert "no task yet" in (await prompt("s1", "add the refund endpoint"))["message"]
        first = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        await ana.call("POST", "/api/tasks", {"name": "Invoices"})
        held = await prompt("s1", "add the refund endpoint")
        assert held["block"] and "pick a task: Refund flow, Invoices" in held["message"]
        assert "pick a task" in (await prompt("s1", "1"))["message"]
        linked = await prompt("s1", "refund FLOW")
        assert "linked to Refund flow" in linked["message"]
        assert not (await prompt("s1", "add the refund endpoint"))["block"]
        assert "s1" in (await my_task(ana, first["id"]))["agents"]

        # the folder remembers its task: the next conversation there is linked without asking
        assert not (await prompt("s6", "add tests"))["block"]
        assert "s6" in (await my_task(ana, first["id"]))["agents"]
        assert (await ana.call("GET", "/local/folder", params={"path": str(lite_world / "project")}))["task"] == first["id"]

        r = await ana.call("POST", "/api/sessions/link", {"id": "s2", "task": "invoices"})
        assert r["key"] == "Invoices"
        await ana.call("POST", "/api/sessions/link", {"id": "s3", "task": "nothing"}, expect=404)

        # "no task" keeps a folder private: its next conversation is not asked and not linked
        assert "stays private" in (await prompt("s4", "no task", "private"))["message"]
        assert not (await prompt("s4", "go on", "private"))["block"]
        assert not (await prompt("s7", "hello", "private"))["block"]
        state = await ana.call("GET", "/api/state")
        assert not any("s7" in t["agents"] for t in state["tasks"])

        assert '"new NAME"' in (await prompt("s5", "add the refund endpoint", "payouts"))["message"]
        made = await prompt("s5", "new Payouts v2", "payouts")
        assert "created and linked to Payouts v2" in made["message"]
        payouts = next(t for t in (await ana.call("GET", "/api/state"))["tasks"] if t["name"] == "Payouts v2")
        assert "s5" in payouts["agents"] and not (await prompt("s5", "go on", "payouts"))["block"]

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
            assert (await s.post("/api/teams", json=team, headers=headers)).status_code == 400
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        async with server_client() as s:
            r = await s.post(f"/api/teams/{task['team']}/invites", headers=headers, json={
                "id": e2e.new_id(), "email": "ben@example.com", "emailSeal": "x", "locked": "x", "keyVersion": 1,
                "signature": "x"})
            assert r.status_code == 400
            r = await s.post(f"/api/teams/{task['team']}/jira", headers=headers, json={"config": None})
            assert r.status_code == 404

    run(scenario())


def test_a_checked_task_is_read_again_only_after_the_server_announces_a_change(lite_world, monkeypatch):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        tid = task["team"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        reads = []
        for x in (ana, ben):
            real = x.gw.get

            async def counted(route, real=real, **kwargs):
                reads.append(route)
                return await real(route, **kwargs)
            monkeypatch.setattr(x.gw, "get", counted)

        async def team_reads(x: Laptop) -> int:
            reads.clear()
            await x.gw.team(tid)
            return reads.count("/api/teams")

        assert await team_reads(ana) == 1 and await team_reads(ana) == 1  # the event stream is not connected
        listen(ana)
        ana.mod.server_event("message", "update:")  # as the stream starts
        assert await team_reads(ana) == 1 and await team_reads(ana) == 0

        # a stream that went silent (no keepalive) may have died without closing: nothing it would announce is trusted
        ana.gw.heard -= ana.mod.STREAM_SILENCE_SECONDS + 1
        assert await team_reads(ana) == 1 and await team_reads(ana) == 1
        ana.gw.heard = time.monotonic()  # heard again on the same connection: nothing announced was lost on the way
        assert await team_reads(ana) == 0
        ana.mod.server_event("context", "some-conversation")  # a conversation's new context changes no team
        assert await team_reads(ana) == 0
        ana.mod.server_event("message", "update:someothertask")
        assert await team_reads(ana) == 0
        ana.mod.server_event("message", f"update:{tid}")
        assert await team_reads(ana) == 1 and await team_reads(ana) == 0

        # a change this gateway makes itself is read back at once, without waiting for its event
        made = await ana.call("POST", "/local/invites", {"task": task["id"]})
        assert await team_reads(ana) == 1
        assert any(i["link"] == made["link"] for i in (await ana.call("GET", "/local/team", params={"task": task["id"]}))["invites"])

        # a view read before a change is not taken as current, even when it arrives after it
        read_at = ana.gw.changes
        ana.gw.changed(tid)
        await ana.gw.team(tid, ana.gw.teams[tid]["view"], read_at)
        assert tid not in ana.gw.current

        # removed: the server tells Ben's device, whose next use of the task reads it again and is refused
        listen(ben)
        ben.mod.server_event("message", "update:")
        await ben.gw.team(tid)
        assert tid in ben.gw.current
        await ana.call("POST", "/local/remove", {"task": task["id"], "user": ben.gw.me["id"]})
        assert await team_reads(ana) == 1 and ana.gw.teams[tid]["view"]["keyVersion"] == 2
        ben.mod.server_event("message", "update:")
        with pytest.raises(HTTPException):
            await ben.gw.team(tid)

        ana.gw.connected.clear()
        assert await team_reads(ana) == 1 and await team_reads(ana) == 1

        # signing in again, as another account or device, reuses no view checked before
        listen(ana)
        ana.mod.server_event("message", "update:")
        assert await team_reads(ana) == 1 and await team_reads(ana) == 0
        await ana.call("POST", "/local/register", {"name": "Ana"})
        assert await team_reads(ana) == 1

    run(scenario())


def listen(x: Laptop) -> None:
    """As if the gateway's event stream had just connected and been heard from."""
    x.gw.heard = time.monotonic()
    x.gw.connected.set()


def test_leaving_tells_the_members_other_devices_and_the_stream_sends_keepalives(lite_world, monkeypatch):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        tid = task["team"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        # a queue standing for each one's event stream (a second device of Ben's would be told the same way)
        queues = {}
        for x in (ana, ben):
            q = queues[x.name] = asyncio.Queue()
            server.events.clients[q] = (x.gw.me["id"], x.gw.device.id)
        await ben.call("POST", "/local/leave", {"task": task["id"]})
        told = {name: [q.get_nowait() for _ in range(q.qsize())] for name, q in queues.items()}
        assert "update:" in told["ben"] and f"update:{tid}" in told["ana"]
        for q in queues.values():
            server.events.clients.pop(q)

        monkeypatch.setattr(server, "KEEPALIVE_SECONDS", 0.01)
        response = await server.event_stream(server.auth.Caller({"id": ana.gw.me["id"]}, {"id": ana.gw.device.id}))
        stream = response.body_iterator
        assert await anext(stream) == "data: update:\n\n"
        assert await anext(stream) == ": keepalive\n\n"
        await stream.aclose()

    run(scenario())


def test_a_tasks_state_is_read_again_only_after_a_change_and_its_details_only_once(lite_world, monkeypatch):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow", "docs": [{"name": "spec.md", "text": "s" * 5000}]})
        tid = task["team"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        stream = asyncio.Queue()  # Ben's event stream
        server.events.clients[stream] = (ben.gw.me["id"], ben.gw.device.id)
        reads, answers = [], []
        real = ben.gw.get

        async def counted(route, **kwargs):
            reads.append(route)
            answer = await real(route, **kwargs)
            answers.append(answer)
            return answer
        monkeypatch.setattr(ben.gw, "get", counted)

        def deliver():
            while not stream.empty():
                event = stream.get_nowait()
                if event.startswith("context:"):
                    ben.mod.server_event("context", event.removeprefix("context:"))
                else:
                    ben.mod.server_event("message", event)

        async def state_reads() -> tuple[int, dict]:
            deliver()
            reads.clear()
            state = await ben.call("GET", "/api/state")
            return len([r for r in reads if r.startswith("/api/teams")]), next(t for t in state["tasks"] if t["id"] == task["id"])

        assert (await state_reads())[0] >= 2 and (await state_reads())[0] >= 2  # the event stream is not connected
        listen(ben)
        ben.mod.server_event("message", "update:")
        assert (await state_reads())[0] == 2  # the list of tasks and the task's state
        await state_reads()  # reporting the open conversations (presence) on the first read is announced too
        assert (await state_reads())[0] == 0

        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "refunds go through the ledger"})
        n, t = await state_reads()
        assert n == 1 and t["chat"]["entries"][-1]["text"] == "refunds go through the ledger"
        # the task's details (with its document) came once; later reads leave them out, and the task keeps them
        assert "details" not in next(x for x in answers[-1]["tasks"] if x["id"] == task["id"])
        assert [d["name"] for d in t["docs"]] == ["spec.md"] and t["name"] == "Refund flow"
        assert (await state_reads())[0] == 0

        # a teammate's conversation context changes the state that shows it
        await ana.call("POST", "/api/sessions/link", {"id": "s-ana", "task": task["id"]})
        assert (await state_reads())[0] == 1
        await ana.call("POST", "/api/sessions/s-ana/context", {"generation": 1, "offset": 0, "end": 10, "format": 4,
                                                               "data": "{}"})
        assert (await state_reads())[0] == 1 and (await state_reads())[0] == 0

        # what this gateway writes itself is read back without waiting for its event
        await ben.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "agreed"})
        reads.clear()
        assert (await ben.call("GET", "/api/state")) and len([r for r in reads if r.startswith("/api/teams")]) == 1

        ben.gw.heard -= ben.mod.STREAM_SILENCE_SECONDS + 1  # a silent stream: nothing is taken as current
        assert (await state_reads())[0] >= 2
        server.events.clients.pop(stream)

    run(scenario())


def test_after_reconnecting_only_conversations_with_something_to_send_are_synced(lite_world, monkeypatch):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        monkeypatch.setattr(ana.mod.sync, "STATE_DIR", lite_world / "sync")
        (lite_world / "sync").mkdir()
        for sid, size, offset, info in (
                ("open", 10, 10, {"open": True}),
                ("grew", 20, 10, {}),
                ("done", 10, 10, {}),
                ("linked-never-sent", 10, None, {"linked": True}),
                ("unshared", 10, None, {"linked": True, "unshared": True}),
                ("private", 10, None, {})):
            transcript = lite_world / f"{sid}.jsonl"
            transcript.write_bytes(b"x" * size)
            ana.gw.local_sessions[sid] = {"transcript": str(transcript), **info}
            if offset is not None:
                (lite_world / "sync" / f"{sid}.json").write_text(json.dumps({"offset": offset}))
        synced = []

        async def fake_sync(sid, last_message=None):
            synced.append(sid)
        monkeypatch.setattr(ana.mod, "sync_session", fake_sync)
        ana.mod.sync_all()
        await asyncio.sleep(0)
        assert sorted(synced) == ["grew", "linked-never-sent", "open"]

    run(scenario())


def test_an_unreachable_keychain_is_a_503_that_says_what_to_do(lite_world, monkeypatch):
    async def scenario():
        import keyring
        ana = await laptop("Ana", lite_world)
        await ana.call("POST", "/api/tasks", {"name": "Refund flow"})

        def gone(*_args):  # what jeepney raises when the D-Bus session's socket is gone
            raise FileNotFoundError(2, "No such file or directory")

        backend = keyring.get_keyring()
        for method in ("get_password", "set_password", "delete_password"):
            monkeypatch.setattr(backend, method, gone)
        ana.gw.teams.clear()  # the next read checks the task again, with its keys from the keychain
        for method, route, body in (("GET", "/api/state", None), ("POST", "/local/name", {"name": "Ana B"})):
            r = await ana.call(method, route, body, expect=503)
            assert r["detail"] == f"the OS keychain is not reachable: unlock it, then run {local.CLI} status"

    run(scenario())


def test_http_only_on_this_machine():
    for url in ("http://localhost:4000", "http://127.0.0.1:4000", "https://collab.example.com",
                "https://192.168.1.20:4000"):
        assert local.secure_url(url) and server.config.secure_url(url), url
    for url in ("http://192.168.1.20:4000", "http://10.0.0.5:4000", "http://collab.local:4000",
                "http://collab.example.com", "http://8.8.8.8:4000"):
        assert not local.secure_url(url) and not server.config.secure_url(url), url


@pytest.fixture
def tls_server(tmp_path):
    """A lite server's /api/info over its own self-signed certificate, as the server makes it."""
    from collab.server import tls

    cert, key, made = tls.ensure_certificate(tmp_path, "127.0.0.1")
    assert made and oct(key.stat().st_mode & 0o777) == "0o600"
    assert tls.ensure_certificate(tmp_path, "127.0.0.1")[2] is False

    class Info(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"mode": "lite"}).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Info)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{httpd.server_address[1]}", tls.fingerprint(cert.read_text())
    httpd.shutdown()


def test_laptops_pin_the_lite_servers_own_certificate(tls_server, tmp_path, monkeypatch):
    url, pin = tls_server
    assert local.split_pin(f"{url}?pin={pin}") == (url, pin) and local.split_pin(url) == (url, None)
    with pytest.raises(local.GatewayError, match="cannot check"):
        local.server_mode(url)
    with pytest.raises(local.GatewayError, match="does not have the certificate"):
        local.pinned_certificate(url, "A" * 43)
    cert = local.pinned_certificate(url, pin)
    assert local.server_mode(url, local.context_for(cert)) == "lite"

    monkeypatch.setattr(local, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(local, "CERT_FILE", tmp_path / "server-cert.pem")
    monkeypatch.setattr(local, "STATE", tmp_path)
    local.set_server(url, "lite", pin, cert)
    assert local.server_address() == f"{url}?pin={pin}" and local.server_mode(url, local.ssl_context()) == "lite"
    assert oct(local.CERT_FILE.stat().st_mode & 0o777) == "0o600"
    local.set_server("https://collab.example.com", "full")
    assert local.ssl_context() is None and not local.CERT_FILE.exists()
    assert local.server_address() == "https://collab.example.com"


def test_short_invite_links_open_a_page_that_installs_and_joins(lite_world):
    import hashlib
    import io
    import zipfile
    from collab.server import join

    async def scenario():
        ana, ben = await laptop("Ana", lite_world), await laptop("Ben", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow", "description": ""})
        link = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        server_url, iid, secret = local.short_invite(link)
        assert server_url == SERVER and link == f"{SERVER}/{iid}{secret}" and len(iid + secret) == 16
        assert secret not in await stored_text()

        async with server_client() as s:
            page = await s.get(f"/{iid}{secret}", headers={"accept": "text/html"})
            assert page.status_code == 200 and page.headers["referrer-policy"] == "no-referrer"
            assert f"curl -fsSL {link} | sh" in page.text and "in your project folder" in page.text
            piped = (await s.get(f"/{iid}{secret}", headers={"accept": "*/*"})).text
            assert f'link="${{1:-{link}}}"' in piped and "command -v collab-lite" in piped
            script = (await s.get("/install.sh")).text
            # collab comes from the server itself, as the version it runs, checked by its hash
            name, wheel = join.wheel()
            assert f"curl -fsSL -o \"$tmp/{name}\" {SERVER}/install/{name} || return 1" in script
            assert f'[ "$sum" = {hashlib.sha256(wheel).hexdigest()} ]' in script
            assert f'uv tool install --force --quiet "$tmp/{name}"' in script
            served = await s.get(f"/install/{name}")
            assert served.status_code == 200 and served.content == wheel
            assert (await s.get("/install/claude_collab-0.0.1-py3-none-any.whl")).status_code == 404
            names = zipfile.ZipFile(io.BytesIO(wheel)).namelist()
            assert "collab/launcher.py" in names and f"{name.split('-py3')[0]}.dist-info/entry_points.txt" in names
            assert not any("__pycache__" in n for n in names)
            assert 'exec collab-lite "$link" </dev/tty' in script and f'link="${{1:-{SERVER}}}"' in script
            start = await s.get("/", headers={"accept": "text/html"})
            assert start.status_code == 200 and f"curl -fsSL {SERVER}/install.sh | sh" in start.text
            assert (await s.get("/not-an-invite-code")).status_code == 404
            assert (await s.get("/health")).status_code == 200

        joined = await ben.call("POST", "/local/join", {"link": link})
        assert joined["task"] == task["id"]
        await ben.call("POST", "/local/join", {"link": link}, expect=404)

    run(scenario())


def test_short_invite_secrets_are_redacted_and_kept_from_agents():
    import subprocess
    import sys

    import sync
    from conftest import PLUGIN

    link = "https://collab.example.com:4000/k7qx2m" + "pa9wz3hfn4"
    assert sync.redact_text(f"join with {link} today") == f"join with {link[:-10]}{sync.REDACTED} today"
    assert sync.redact_text("see https://github.com/anthropics") == "see https://github.com/anthropics"
    r = subprocess.run([sys.executable, str(PLUGIN / "guard.py")], capture_output=True, text=True, check=True,
                       input=json.dumps({"tool_input": {"command": f"curl {link}"}}))
    assert "deny" in r.stdout
    assert e2e.short_invite_key("k7qx2m", "pa9wz3hfn4") == e2e.short_invite_key("k7qx2m", "pa9wz3hfn4")
    assert e2e.short_invite_key("k7qx2m", "pa9wz3hfn4") != e2e.short_invite_key("k7qx2n", "pa9wz3hfn4")


def test_a_try_out_server_caps_how_many_people_a_team_has(lite_world, monkeypatch):
    monkeypatch.setattr(server.config.CONFIG, "max_team_members", 2)

    async def scenario():
        ana, ben, cleo = [await laptop(n, lite_world) for n in ("Ana", "Ben", "Cleo")]
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        for_ben = await ana.call("POST", "/local/invites", {"task": task["id"], "for": "Ben"})
        for_cleo = await ana.call("POST", "/local/invites", {"task": task["id"], "for": "Cleo"})
        await ben.call("POST", "/local/join", {"link": for_ben["link"]})
        await cleo.call("POST", "/local/join", {"link": for_cleo["link"]}, expect=403)
        await ana.call("POST", "/local/invites", {"task": task["id"], "for": "Dan"}, expect=403)
        assert (await my_task(ana, task["id"]))["members"] == [ana.gw.me["id"], ben.gw.me["id"]]

    run(scenario())


def test_a_try_out_server_deletes_teams_nobody_uses(lite_world, monkeypatch):
    monkeypatch.setattr(server.config.CONFIG, "retention_days", 30)

    async def scenario():
        ana = await laptop("Ana", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "started"})
        assert await server.teams.delete_unused_teams(time.time() + 29 * 24 * 3600) == 0
        assert (await ana.call("GET", "/api/state"))["tasks"]
        assert await server.teams.delete_unused_teams(time.time() + 31 * 24 * 3600) == 1
        assert not (await ana.call("GET", "/api/state"))["tasks"]

    run(scenario())


def test_the_whole_lite_flow_from_the_terminal(lite_world, monkeypatch, capsys):
    """Ana runs the one command in her repository and names a task; Ben runs it with the invite link it printed. Then a
    plain `claude` anywhere in either repository is linked, with no question and no other command."""
    import asyncio
    import os
    import subprocess as sp
    import sys

    from collab import launcher
    import sync

    loop = asyncio.new_event_loop()
    ana, ben = (loop.run_until_complete(laptop(n, lite_world)) for n in ("Ana", "Ben"))
    me = [ana]

    def gateway(method, route, body=None, timeout=None):
        r = loop.run_until_complete(me[0].client.request(method, route, json=body))
        if r.status_code != 200:
            raise local.GatewayError(r.text, r.status_code)
        return r.json()

    for repo in ("ana-repo", "ben-repo"):
        sp.run(["git", "init", "-q", str(lite_world / repo)], check=True)
        (lite_world / repo / "src").mkdir()
    monkeypatch.setattr(launcher, "call", gateway)
    monkeypatch.setattr(local, "call", gateway)
    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(local, "base_url", lambda: "http://127.0.0.1:4100")
    monkeypatch.setattr(launcher, "interactive", lambda: True)
    monkeypatch.setattr(launcher, "login", lambda: None)
    monkeypatch.setattr(launcher, "refresh_plugin", lambda: None)
    monkeypatch.setattr(launcher, "plugin_installed", lambda: True)
    monkeypatch.setattr(launcher, "open_task_page", lambda task: None)
    monkeypatch.setattr(local, "server_url", lambda: SERVER)
    monkeypatch.setattr(launcher, "invite_server", lambda link: SERVER)
    started = []
    monkeypatch.setattr(launcher.os, "execvp", lambda prog, argv: started.append(os.environ.get("COLLAB_TASK")))

    def one_command(repo, args, answers):
        replies = iter(answers)
        monkeypatch.setattr("builtins.input", lambda _label: next(replies))
        for name in ("started_task", "created", "joined", "pending_invite"):  # each run is a new process
            monkeypatch.setattr(launcher, name, None)
        monkeypatch.chdir(lite_world / repo)
        monkeypatch.setattr(sys, "argv", ["collab-lite", *args])
        launcher.main_lite()
        assert next(replies, None) is None  # every question asked was answered, none more

    def plain_claude(repo, session):
        monkeypatch.delenv("COLLAB_TASK", raising=False)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(lite_world / repo / "src"))
        return sync.session_start({"session_id": session, "source": "startup"}, False, launched=False)

    one_command("ana-repo", [], ["Refund flow", "n"])  # n: not on GitHub, as the next test covers
    link = re.search(r"(collab-invite:\S+|https?://\S+/\S{16})", capsys.readouterr().out)[1]
    task = loop.run_until_complete(ana.call("GET", "/api/state"))["tasks"][0]
    assert task["name"] == "Refund flow" and started == [task["id"]]

    me[0] = ben
    one_command("ben-repo", [link], [])  # joining asks nothing: only the task's creator decides about GitHub
    assert started[-1] == task["id"] and "You're in. You joined Refund flow." in capsys.readouterr().out

    for who, repo, session in ((ana, "ana-repo", "a1"), (ben, "ben-repo", "b1")):
        me[0] = who
        assert "linked to Refund flow" in plain_claude(repo, session)["systemMessage"]
    # a conversation joins the task at its first prompt: one opened and closed without a word never shows up
    t = loop.run_until_complete(my_task(ana, task["id"]))
    assert not {"a1", "b1"} & set(t["agents"])
    me[0] = ana
    plain_claude("ana-repo", "a2")
    gateway("POST", "/local/sync", {"session": "a2", "transcript": "/nowhere.jsonl", "event": "SessionEnd"})
    for who, session in ((ana, "a1"), (ben, "b1")):
        me[0] = who
        gateway("POST", "/local/prompted", {"session": session})
    t = loop.run_until_complete(my_task(ana, task["id"]))
    assert "a2" not in t["agents"]
    # linked on their own, agents are numbered in the task until renamed in Claude Code (/rename)
    names = {sid: x["name"] for sid, x in loop.run_until_complete(ana.call("GET", "/api/state"))["sessions"].items()}
    assert (names["a1"], names["b1"]) == ("Refund flow 1", "Refund flow 2")
    me[0] = ana
    gateway("POST", "/api/sessions/a1/name", {"name": "Webhooks"})
    me[0] = ben
    assert loop.run_until_complete(ben.call("GET", "/api/state"))["sessions"]["a1"]["name"] == "Webhooks"
    # Claude Code reopened in the project: the same agent to teammates, with no second "works on" notice
    notices = lambda: sum(n["count"] for n in loop.run_until_complete(ben.call("GET", "/api/state"))["notifications"])
    before = notices()
    me[0] = ana
    plain_claude("ana-repo", "a3")
    gateway("POST", "/local/prompted", {"session": "a3"})
    st = loop.run_until_complete(ana.call("GET", "/api/state"))
    assert st["sessions"]["a1"]["project"] == st["sessions"]["a3"]["project"] == str((lite_world / "ana-repo").resolve())
    assert notices() == before
    assert {"a1", "b1"} <= set(t["agents"]) and len(t["members"]) == 2
    loop.close()


def test_a_teammate_who_joins_gets_access_to_the_tasks_repository(lite_world, monkeypatch):
    import github
    added = []
    monkeypatch.setattr(github, "add", lambda repo, user: added.append((repo, user)) or True)

    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        await ana.call("POST", "/local/github", {"login": "ana-gh"})
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        await ana.call("POST", "/local/repo", {"task": task["id"], "repo": "ana-gh/refund-flow"})
        await ben.call("POST", "/local/github", {"login": "ben-gh"})
        link = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        await ben.call("POST", "/local/join", {"link": link})
        assert (await ben.call("GET", "/local/repo", params={"task": task["id"]}))["repo"] == "ana-gh/refund-flow"
        await ana.mod.grant_repo_access()  # what a server event (Ben joining) runs on Ana's laptop
        await ana.mod.grant_repo_access()
        assert added == [("ana-gh/refund-flow", "ben-gh")]

    run(scenario())


XLSX = (Path(__file__).parent / "fixtures" / "limits.xlsx").read_bytes()
PDF = b"%PDF-1.4\n\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\n%%EOF"


def test_a_task_made_with_a_repository_and_a_spec_gives_both_to_ask_ai(lite_world, monkeypatch):
    import github
    monkeypatch.setattr(github, "add", lambda repo, user: True)
    prompts, repos_read, seen_files = [], [], []

    async def fake_claude(prompt, cwd, config_dir, repos=()):
        prompts.append(prompt)
        seen_files.extend((p.relative_to(cwd).as_posix(), p.read_bytes()) for p in sorted((cwd / "docs").rglob("*")) if p.is_file())
        return "refunds over 500 EUR need a second approval"

    async def fake_repo_text(repos, repo):
        repos_read.append(repo)
        return f"\nRepository: github.com/{repo}, repository folder repo1, default branch at commit abc123"

    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        monkeypatch.setattr(ana.mod.fresh, "run_claude", fake_claude)
        monkeypatch.setattr(ana.mod.fresh, "repo_text", fake_repo_text)
        await ana.call("POST", "/api/tasks", {"name": "x", "repo": "not a repository"}, expect=400)
        await ana.call("POST", "/api/tasks", {"name": "x", "docs": [{"name": f"{i}.md", "text": "a" * 50_000} for i in range(5)]},
                       expect=400)
        spec = "# Refunds\nRefunds over 500 EUR need a second approval."
        task = await ana.call("POST", "/api/tasks", {
            "name": "Refund flow", "repo": "https://github.com/acme/shop.git",
            "docs": [{"name": "specs/refunds.md", "text": spec}, {"name": "empty.txt", "text": "  "},
                     {"name": "flow.pdf", "data": base64.b64encode(PDF).decode()},
                     {"name": "../../tools/tool.zip", "data": base64.b64encode(b"PK\x03\x04zip").decode()},
                     {"name": "limits.xlsx", "data": base64.b64encode(XLSX).decode()}]})
        link = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        await ben.call("POST", "/local/join", {"link": link})

        t = await my_task(ben, task["id"])
        assert t["repo"] == "acme/shop" and t["docs"] == [
            {"name": "specs/refunds.md", "size": len(spec)}, {"name": "flow.pdf", "size": len(PDF)}, {"name": "tools/tool.zip", "size": 7},
            {"name": "limits.xlsx", "size": len(XLSX)}]
        assert "text" not in t["docs"][0]  # the state carries names only; the text is read on demand
        doc = await ben.call("GET", f"/api/tasks/{task['id']}/doc", params={"name": "specs/refunds.md"})
        assert doc.text == spec
        await ben.call("GET", f"/api/tasks/{task['id']}/doc", params={"name": "other.md"}, expect=404)
        pdf = await ben.call("GET", f"/api/tasks/{task['id']}/doc", params={"name": "flow.pdf"})
        assert pdf.content == PDF and pdf.headers["content-type"] == "application/pdf"
        assert pdf.headers["content-disposition"].startswith("inline") and pdf.headers["content-security-policy"] == "sandbox"
        z = await ben.call("GET", f"/api/tasks/{task['id']}/doc", params={"name": "tools/tool.zip"})
        assert z.headers["content-type"] == "application/octet-stream" and z.headers["content-disposition"].startswith("attachment")

        got = await ana.call("POST", f"/api/tasks/{task['id']}/ask", {"question": "when is a second approval needed?"})
        assert got["answer"] == "refunds over 500 EUR need a second approval" and repos_read == ["acme/shop"]
        assert "### specs/refunds.md\n" + spec in prompts[0] and "github.com/acme/shop, repository folder repo1" in prompts[0]
        assert "docs/flow.pdf; open it with Read" in prompts[0]
        assert seen_files == [("docs/flow.pdf", PDF), ("docs/limits.xlsx", XLSX), ("docs/tools/tool.zip", b"PK\x03\x04zip")]
        assert "docs/limits.xlsx; its text:)\n## Sheet: Limits\nCountry\tMax refund\nHR\t500" in prompts[0]
        await ana.call("POST", "/api/tasks", {"name": "x", "docs": [{"name": "bad.docx", "data": "bm90IGEgemlw"}]}, expect=400)

    run(scenario())


def test_documents_are_added_to_a_task_later_and_removed_by_who_added_them_or_an_admin(lite_world, monkeypatch):
    prompts = []

    async def fake_claude(prompt, cwd, config_dir, repos=()):
        prompts.append(prompt)
        return "ok"

    async def scenario():
        ana = await laptop("Ana", lite_world)
        ben = await laptop("Ben", lite_world)
        monkeypatch.setattr(ana.mod.fresh, "run_claude", fake_claude)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow", "docs": [{"name": "spec.md", "text": "v1"}]})
        tid = task["id"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": tid}))["link"]})

        limits = "Refunds over 500 EUR need a second approval"
        await ben.call("POST", f"/api/tasks/{tid}/docs", {"docs": [
            {"name": "notes/limits.md", "text": limits}, {"name": "flow.pdf", "data": base64.b64encode(PDF).decode()}]})
        await ben.call("POST", f"/api/tasks/{tid}/docs", {"docs": [{"name": "spec.md", "text": "v2"}]}, expect=409)
        await ben.call("POST", f"/api/tasks/{tid}/docs", {"docs": [{"name": "big.md", "text": "a" * 200_000}]}, expect=400)
        await ben.call("POST", f"/api/tasks/{tid}/docs", {"docs": [{"name": "blank.md", "text": " "}]}, expect=400)

        docs = (await my_task(ana, tid))["docs"]
        assert [(d["name"], d["size"], d.get("by"), d.get("removable")) for d in docs] == [
            ("spec.md", 2, None, None), ("notes/limits.md", len(limits), "Ben", True), ("flow.pdf", len(PDF), "Ben", True)]
        assert [d.get("removable") for d in (await my_task(ben, tid))["docs"]] == [None, True, True]
        assert (await ana.call("GET", f"/api/tasks/{tid}/doc", params={"id": docs[1]["id"]})).text == limits
        pdf = await ana.call("GET", f"/api/tasks/{tid}/doc", params={"id": docs[2]["id"]})
        assert pdf.content == PDF and pdf.headers["content-security-policy"] == "sandbox"
        notes = (await ana.call("GET", "/api/state"))["notifications"]
        assert any(n["kind"] == "doc" and n["text"] == "Ben added 2 documents to Refund flow" for n in notes)
        stored = await stored_text()
        assert "notes/limits.md" not in stored and "second approval" not in stored

        await ana.call("POST", f"/api/tasks/{tid}/ask", {"question": "when is a second approval needed?"})
        assert "### notes/limits.md\n" + limits in prompts[0] and "### spec.md\nv1" in prompts[0]

        cleo = await laptop("Cleo", lite_world)
        await cleo.call("GET", f"/api/tasks/{tid}/doc", params={"id": docs[1]["id"]}, expect=404)
        with pytest.raises(HTTPException) as refused:  # only the task's members may fetch a document, even encrypted
            await cleo.gw.get(f"/api/tasks/{tid}/docs/{docs[1]['id']}")
        assert refused.value.status_code in (403, 404)

        await ben.call("DELETE", f"/api/tasks/{tid}/docs/{docs[1]['id']}")
        await ana.call("DELETE", f"/api/tasks/{tid}/docs/{docs[2]['id']}")
        assert [d["name"] for d in (await my_task(ben, tid))["docs"]] == ["spec.md"]
        await ana.call("POST", f"/api/tasks/{tid}/docs", {"docs": [{"name": "plan.md", "text": "ship it"}]})
        plan = (await my_task(ben, tid))["docs"][1]
        assert plan["name"] == "plan.md" and not plan["removable"]
        await ben.call("DELETE", f"/api/tasks/{tid}/docs/{plan['id']}", expect=403)

    run(scenario())


def test_commits_are_pushed_only_in_repositories_collab_made(tmp_path):
    import subprocess as sp

    import github
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    sp.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    sp.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    g = lambda *a: sp.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=work, check=True,
                          capture_output=True, text=True).stdout.strip()
    g("remote", "add", "origin", str(remote))
    g("commit", "-q", "--allow-empty", "-m", "one")
    assert not github.autopush(work)  # not asked for: nothing is pushed
    g("config", github.AUTOPUSH, "true")
    assert github.autopush(work)
    assert not github.autopush(work)  # nothing new
    (work / "draft.txt").write_text("not committed")
    g("commit", "-q", "--allow-empty", "-m", "two")
    assert github.autopush(work)
    pushed = sp.run(["git", "log", "--format=%s", "main"], cwd=remote, capture_output=True, text=True).stdout.split()
    assert pushed == ["two", "one"]
    assert sp.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=remote, capture_output=True,
                  text=True).stdout == ""



def test_a_folder_becomes_a_private_repository_without_its_secrets(tmp_path, monkeypatch):
    """github.create with a stand-in gh: GitHub is a local folder, reached through git's url rewriting."""
    import subprocess as sp

    import github
    hub, bin_dir, folder = tmp_path / "hub", tmp_path / "bin", tmp_path / "Refund flow"
    (hub / "me").mkdir(parents=True)
    bin_dir.mkdir()
    folder.mkdir()
    (folder / "app.py").write_text("print('hi')\n")
    (folder / ".env").write_text("SECRET=1\n")
    fake = bin_dir / "gh"
    fake.write_text(f"""#!/bin/sh
# gh repo create NAME --private --source DIR --remote origin --push
[ "$1 $2" = "repo create" ] || exit 1
git init -q --bare "{hub}/me/$3.git"
cd "$6" && git remote add origin "https://github.com/me/$3.git" && git push -q -u origin HEAD
""")
    fake.chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{hub}/"]\n\tinsteadOf = https://github.com/\n[user]\n\tname = t\n\temail = t@t\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

    assert github.create(folder, folder.name) == "me/Refund-flow"
    files = sp.run(["git", "ls-tree", "-r", "--name-only", "main"], cwd=hub / "me" / "Refund-flow.git",
                   capture_output=True, text=True).stdout.split()
    assert files == [".gitignore", "app.py"]  # .env stays out
    assert github.repo_of(folder) == "me/Refund-flow"
    assert sp.run(["git", "config", github.AUTOPUSH], cwd=folder, capture_output=True, text=True).stdout.strip() == "true"


def test_the_install_line_works_with_a_servers_own_certificate(lite_world, monkeypatch, tmp_path):
    """curl cannot check a certificate the server made itself, so the line pins its key; the script then sets up
    with the address and its pin, installs what is missing side by side, and skips a collab that is up to date."""
    import subprocess
    from collab.server import join, tls

    cert, _key, _made = tls.ensure_certificate(tmp_path, "127.0.0.1")
    spki, pin = tls.spki_pin(cert.read_text()), tls.fingerprint(cert.read_text())
    monkeypatch.setattr(server.config.CONFIG, "pin", pin)
    monkeypatch.setattr(server.config.CONFIG, "spki_pin", spki)

    async def scenario():
        async with server_client() as s:
            line = f"curl -fsSLk --pinnedpubkey sha256//{spki} {SERVER}/install.sh | sh"
            assert line in (await s.get("/", headers={"accept": "text/html"})).text
            assert line in (await s.get("/how", headers={"accept": "text/html"})).text
            return (await s.get("/install.sh")).text

    script = run(scenario())
    assert f'link="${{1:-{SERVER}?pin={pin}}}"' in script
    assert f'[ "$installed" = "{join.version()}" ]' in script and "claude_pid=$!" in script and "gh_pid=$!" in script
    assert subprocess.run(["sh", "-n"], input=script, text=True).returncode == 0
    # the wheel is downloaded with the same pinned key as the script
    assert f"curl -fsSLk --pinnedpubkey sha256//{spki} -o \"$tmp/{join.wheel()[0]}\"" in script
    assert 'COLLAB_CLAUDE_INSTALL="$claude_pid $claude_log"' in script
    monkeypatch.setattr(server.config.CONFIG, "install_source", "git+https://example.com/collab")
    assert "  uv tool install --force --quiet git+https://example.com/collab\n" in join.script()
    monkeypatch.setattr(server.config.CONFIG, "spki_pin", "")
    assert join.install_command(f"{SERVER}/install.sh") == f"curl -fsSL {SERVER}/install.sh | sh"


def test_an_invite_link_opens_a_page_in_the_landings_look(lite_world):
    async def scenario():
        ana = await laptop("Ana", lite_world)
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        link = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        async with server_client() as s:
            page = (await s.get(link.removeprefix(SERVER), headers={"accept": "text/html"})).text
        assert "You are invited to a task" in page and f'data-cmd="curl -fsSL {link} | sh"' in page
        assert "https://" not in page.replace(SERVER, "")  # nothing loaded from elsewhere: the link stays here

    run(scenario())


async def chat_texts(x: Laptop, task: str) -> list[str]:
    return [e["text"] for e in (await my_task(x, task))["chat"]["entries"]]


def test_a_removed_member_joins_again_only_with_a_new_invite(lite_world):
    """In lite the laptop's keys are the account, so a removed member comes back on the same device: with a new invite
    from a current member, checked by every laptop as for any join, and never without one."""
    async def scenario():
        ana, ben, cleo, dan = [await laptop(n, lite_world) for n in ("Ana", "Ben", "Cleo", "Dan")]
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        tid, bid, bdev = task["team"], ben.gw.me["id"], ben.gw.device.id
        first = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        await ben.call("POST", "/local/join", {"link": first})
        # while he is in, Ben invites Cleo, and makes key version 2 when Dan leaves: checking both needs Ben's first
        # join, which stays in the history after he joins again
        await cleo.call("POST", "/local/join", {"link": (await ben.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        await dan.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        await dan.call("POST", "/local/leave", {"task": task["id"]})
        await ben.call("GET", "/api/state")
        await asyncio.gather(*ben.gw.background)
        assert (await ben.call("GET", "/local/team", params={"task": task["id"]}))["keyVersion"] == 2
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "before"})
        unused = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]

        assert (await ana.call("POST", "/local/remove", {"task": task["id"], "user": bid}))["keyVersion"] == 3
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "while Ben was away"})

        # without a new invite Ben gets nothing: the used and the cancelled invites are refused, the server answers 403
        assert not (await ben.call("GET", "/api/state"))["tasks"]
        await ben.call("POST", "/local/join", {"link": first}, expect=404)
        await ben.call("POST", "/local/join", {"link": unused}, expect=404)
        headers = {"authorization": f"Bearer {ben.gw.session['token']}"}
        async with server_client() as s:
            for route in (f"/api/teams/{tid}/keys", f"/api/teams/{tid}/state"):
                assert (await s.get(route, headers=headers)).status_code == 403
            assert tid not in [t["id"] for t in (await s.get("/api/teams", headers=headers)).json()]

        # a server that lets Ben back in by itself gives him no key, and Ana's laptop does not trust his device
        td, tm = server.db.team_devices.c, server.db.team_members.c
        async with server.db.transaction() as conn:
            removed_at = (await conn.execute(sa.select(td.removed_at).where(td.device_id == bdev))).scalar()
            await conn.execute(sa.update(server.db.team_devices).where(td.device_id == bdev).values(removed_at=None))
            await conn.execute(sa.update(server.db.team_members).where(tm.team_id == tid, tm.user_id == bid)
                               .values(member=True))
        with pytest.raises(HTTPException) as e:
            await ben.gw.team(tid)
        assert e.value.status_code == 409 and "key version 3 was not given to this device" in e.value.detail
        ana.gw.teams.pop(tid, None)
        assert (await ana.call("GET", "/local/team", params={"task": task["id"]}))["untrusted"] == [bdev]
        async with server.db.transaction() as conn:
            await conn.execute(sa.update(server.db.team_devices).where(td.device_id == bdev)
                               .values(removed_at=removed_at))
            await conn.execute(sa.update(server.db.team_members).where(tm.team_id == tid, tm.user_id == bid)
                               .values(member=False))
        ana.gw.teams.pop(tid, None)

        # nor does a history the server writes for him: only an invite signed at the current key version by a device
        # in the team makes his device trusted again
        t = await ana.gw.team(tid)
        view, keys, packages = t["view"], t["keys"], t["packages"]
        old = next(d for d in view["devices"] if d["id"] == bdev)
        stamp = e2e.stamp(keys[3], e2e.stamp_payload(tid, bid, bdev, old["encPk"], old["signPk"], 3))

        def rejoined(invite: dict, entry_stamp: str = stamp, version: int = 3) -> dict:
            again = {**old, "stamp": entry_stamp, "stampVersion": version, "invite": invite, "addedAt": time.time(),
                     "removedAt": None, "earlier": [{k: old[k] for k in ("stamp", "stampVersion", "invite", "addedAt",
                                                                         "removedAt")}]}
            return {**view, "devices": [again if d["id"] == bdev else d for d in view["devices"]]}

        def invite(signer, by: str, version: int = 3) -> dict:
            body = {"team": tid, "invite": e2e.new_id(), "emailSeal": "x", "keyVersion": version, "by": by}
            return {"id": body["invite"], "by": by, "emailSeal": "x", "keyVersion": version,
                    "signature": signer.sign("invite", body)}

        def trusted(v: dict) -> set:
            return set(ana.mod.replay(tid, v, packages, keys)[0])

        ana_dev, cleo_dev = ana.gw.device.id, cleo.gw.device.id
        assert bdev not in trusted(rejoined(invite(ben.gw.device, bdev)))       # signed by himself
        assert bdev not in trusted(rejoined(invite(ben.gw.device, ana_dev)))    # in Ana's name, signed by him
        assert bdev not in trusted(rejoined(old["invite"]))                     # his old invite, of key version 1
        assert bdev not in trusted(rejoined(invite(ana.gw.device, ana_dev, 2), version=2))  # before his removal
        assert bdev not in trusted(rejoined(invite(ana.gw.device, ana_dev), "not-a-stamp"))  # without the new key
        assert trusted(rejoined(invite(ana.gw.device, ana_dev))) == {ana_dev, bdev, cleo_dev}
        hidden = rejoined(invite(ana.gw.device, ana_dev))
        hidden["devices"] = [{k: x for k, x in d.items() if k != "earlier"} for d in hidden["devices"]]
        with pytest.raises(ana.mod.TeamError, match="key version 2 was not made by a device of the team"):
            ana.mod.replay(tid, hidden, packages, keys)

        # with a new invite Ben is back: he reads what was written, also while he was away, and writes
        again = (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]
        joined = await ben.call("POST", "/local/join", {"link": again})
        assert joined["task"] == task["id"]
        await ben.call("POST", "/local/join", {"link": again}, expect=404)
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "welcome back"})
        assert await chat_texts(ben, task["id"]) == ["before", "while Ben was away", "welcome back"]
        await ben.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "thanks"})
        for x in (ana, cleo):
            x.gw.teams.pop(tid, None)
            assert (await chat_texts(x, task["id"]))[-1] == "thanks"
            info = await x.call("GET", "/local/team", params={"task": task["id"]})
            assert not info["untrusted"] and [m["id"] for m in info["members"]] == [ana.gw.me["id"], cleo.gw.me["id"], bid]
            assert all(d["trusted"] for m in info["members"] for d in m["devices"])
        assert set(ben.gw.teams[tid]["keys"]) == {1, 2, 3}
        stored = await rows(sa.select(server.db.team_devices).where(td.device_id == bdev))
        assert [e["stampVersion"] for e in stored[0]["earlier"]] == [1] and stored[0]["stamp_version"] == 3

        # and removed and invited once more, the whole history still checks
        assert (await ana.call("POST", "/local/remove", {"task": task["id"], "user": bid}))["keyVersion"] == 4
        assert not (await ben.call("GET", "/api/state"))["tasks"]
        await ben.call("POST", "/local/join", {"link": (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]})
        assert (await chat_texts(ben, task["id"]))[-1] == "thanks"
        cleo.gw.teams.pop(tid, None)
        assert not (await cleo.call("GET", "/local/team", params={"task": task["id"]}))["untrusted"]

    run(scenario())


def test_a_member_who_left_joins_again_with_a_new_invite(lite_world):
    async def scenario():
        ana, ben = [await laptop(n, lite_world) for n in ("Ana", "Ben")]
        task = await ana.call("POST", "/api/tasks", {"name": "Refund flow"})
        tid, bid = task["team"], ben.gw.me["id"]

        async def invite() -> str:
            return (await ana.call("POST", "/local/invites", {"task": task["id"]}))["link"]

        first = await invite()
        await ben.call("POST", "/local/join", {"link": first})

        # left, and back before anyone made the new key (Ana's invite was made before; leaving keeps invites)
        back = await invite()
        await ben.call("POST", "/local/leave", {"task": task["id"]})
        assert not (await ben.call("GET", "/api/state"))["tasks"]
        await ben.call("POST", "/local/join", {"link": first}, expect=404)
        await ben.call("POST", "/local/join", {"link": back})
        await ana.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "hello again"})
        assert await chat_texts(ben, task["id"]) == ["hello again"]
        await ben.call("POST", "/local/join", {"link": await invite()}, expect=409)  # already in the task

        # left, Ana's laptop made the new key without him, and back with a new invite
        await ben.call("POST", "/local/leave", {"task": task["id"]})
        await ana.call("GET", "/api/state")
        await asyncio.gather(*ana.gw.background)
        assert (await ana.call("GET", "/local/team", params={"task": task["id"]}))["keyVersion"] == 2
        await ben.call("POST", "/local/join", {"link": await invite()})
        await ben.call("POST", f"/api/tasks/{task['id']}/chat", {"text": "back for good"})
        assert await chat_texts(ana, task["id"]) == ["hello again", "back for good"]
        info = await ana.call("GET", "/local/team", params={"task": task["id"]})
        assert not info["untrusted"] and [m["id"] for m in info["members"]] == [ana.gw.me["id"], bid]
        assert (await my_task(ana, task["id"]))["members"] == [ana.gw.me["id"], bid]

    run(scenario())
