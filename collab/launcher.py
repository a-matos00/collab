"""collab: the one command of collab — run the server, set up a laptop, manage teams, start Claude Code with collab.

    collab server [--host H] [--port P] [--database URL]
                                                  run the collab server; the first start asks for the Atlassian
                                                  app's credentials and creates the server key
    collab setup [--server URL]                   install or update the plugin, set the collab server, sign in
    collab login                                  sign in with Atlassian (opens the browser)
    collab logout
    collab status                                 who is signed in, teams, the UI address
    collab ui [--task ID]                         open the collab UI in the browser
    collab team use ID                            choose the team the UI and new shares use
    collab team show                              members, devices with key fingerprints, open invites
    collab invite EMAIL                           an invite link to send to a new member (valid 24 hours, once)
    collab join LINK                              join a team with an invite link
    collab remove EMAIL | --device ID             remove a member (admins) or a device; the team key changes
    collab admin EMAIL [--remove]                 make a member admin, or take the role away (admins)
    collab leave                                  leave the active team
    collab team delete                            delete the active team and everything in it (admins)
    collab account delete                         delete your account: leave all teams, delete your data
    collab [claude options...]                    start Claude Code with collab, e.g. collab --resume; it first
                                                  asks for what is missing: the invite link or server, a team,
                                                  the team's Jira connection, your Jira API token
    collab --profile NAME ...                     a separate sign-in and keys, e.g. a second developer on this laptop

Every other argument is passed to `claude` unchanged. Invite links carry the team key's secret: send them only to the
invitee, and paste them only into `collab join` or the UI, never into a Claude conversation.
"""

import os
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

MARKETPLACE = "collab"
PLUGIN = f"collab@{MARKETPLACE}"
MARKETPLACE_DIR = Path(__file__).parent / "marketplace"
PLUGIN_DIR = MARKETPLACE_DIR / "plugins" / "collab"
LOGIN_WAIT_SECONDS = 600  # the server's sign-in timeout
LOGIN_POLL_SECONDS = 1

COMMANDS = {"setup", "login", "logout", "status", "ui", "team", "invite", "join", "remove", "admin", "leave",
            "account"}
SERVER_COMMANDS = {"server"}


def claude(*args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["claude", *args], input=stdin, text=True, capture_output=True, check=check)


def plugin_installed() -> bool:
    return claude("plugin", "details", PLUGIN, check=False).returncode == 0


# ---------- terminal output: numbered steps, details dimmed, check marks ----------

COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
shown_steps = 0  # steps printed so far by this run


def styled(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def step(title: str, detail: str = "") -> None:
    global shown_steps
    shown_steps += 1
    print(f"\n{styled(f'{shown_steps}  {title}', '1')}" + (f"  {styled(detail, '2')}" if detail else ""))


def done(text: str) -> None:
    print(f"   {styled('✓', '32')} {text}")


def note(text: str) -> None:
    print(f"   {styled(text, '2')}")


def problem(text: str) -> None:
    print(f"   {styled('✗', '31')} {text}")


def ask(prompt: str, default: str | None = None, required: bool = True, secret: bool = False) -> str:
    """One answer, on the step's indent. Required answers are asked again until given; others may be empty. secret:
    typed characters show as stars."""
    label = f"   {prompt}{styled(f' [{default}]', '2') if default else ''} {styled('›', '2')} "
    while True:
        value = (masked_input(label) if secret else input(label)).strip() or (default or "")
        if value or not required:
            return value


def masked_input(label: str) -> str:
    """Read a line from the terminal showing a star for each character (Backspace removes one, Ctrl+C stops)."""
    sys.stdout.write(label)
    sys.stdout.flush()
    chars: list[str] = []
    if os.name == "nt":
        import msvcrt
        read = msvcrt.getwch
        restore = None
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        tty.setraw(fd)
        read = lambda: sys.stdin.read(1)  # noqa: E731
        restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, saved)  # noqa: E731
    try:
        while True:
            ch = read()
            if ch in ("\r", "\n"):
                break
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch in ("\x7f", "\x08"):
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
            elif ch.isprintable():
                chars.append(ch)
                sys.stdout.write("*")
            sys.stdout.flush()
    finally:
        if restore:
            restore()
        sys.stdout.write("\r\n")
        sys.stdout.flush()
    return "".join(chars)


def option(args: list[str], flag: str) -> str | None:
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            value = args[i + 1]
            del args[i:i + 2]
            return value
        sys.exit(f"{flag} needs a value")
    return None


def call(method: str, route: str, body=None, timeout: float = 60) -> dict:
    import local
    try:
        return local.call(method, route, body, timeout=timeout)
    except local.GatewayError as e:
        sys.exit(f"collab: {e}")


def setup(args: list[str], sign_in: bool = True) -> None:
    import local
    server = option(args, "--server") or ask("Collab server address", local.server_url())
    note("Installing the collab plugin in Claude Code…")
    try:
        # Re-adding refreshes the marketplace, so an upgraded collab package brings its newer plugin.
        claude("plugin", "marketplace", "add", str(MARKETPLACE_DIR))
        claude("plugin", "marketplace", "update", MARKETPLACE)
        if plugin_installed():
            claude("plugin", "update", PLUGIN, check=False)
        else:
            claude("plugin", "install", PLUGIN)
    except subprocess.CalledProcessError as e:
        sys.exit(f"collab: `{' '.join(e.cmd)}` failed:\n{(e.stderr or e.stdout).strip()}")
    previous = local.server_url()
    try:
        local.set_server(server)
    except local.GatewayError as e:
        sys.exit(f"collab: {e}")
    if previous and previous != server.rstrip("/") and local.alive(local.base_url()):
        note("The server changed: stop the running gateway (collab logout, then restart your session).")
    done(f"Server {server}")
    if sign_in:
        login()


def login(as_step: bool = False) -> None:
    """Sign in with Atlassian in the browser, when not signed in. as_step: show it as a step of the setup."""
    status = call("GET", "/local/status")
    if status["signedIn"]:
        done(f"Signed in to collab as {status['user']['name']}  "
                 f"{styled('Atlassian account ' + status['user']['email'], '2')}")
        return
    if as_step:
        step("Sign in", "with your Atlassian account")
    start = call("POST", "/local/login")
    note("Opening Atlassian in your browser. If it does not open, visit:")
    note(start["url"])
    webbrowser.open(start["url"])
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(LOGIN_POLL_SECONDS)
        status = call("GET", "/local/status")
        if status["signedIn"]:
            done(f"Signed in to collab as {status['user']['name']}  "
                 f"{styled('Atlassian account ' + status['user']['email'], '2')}")
            return
        if (status.get("login") or {}).get("state") == "failed":
            sys.exit(f"collab: sign-in failed: {status['login']['error']}")
    sys.exit("collab: sign-in timed out; run collab login again")


# ---------- first run: `collab` asks for whatever is missing ----------

INVITE_PREFIX = "collab-invite:"
UNRECOVERABLE = "If every member loses their keys (all their laptops), the team's data cannot be recovered."


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def invite_server(link: str) -> str:
    """The collab server an invite link belongs to: collab-invite:<server>/<invite id>#<secret>."""
    return link.removeprefix(INVITE_PREFIX).partition("#")[0].rpartition("/")[0]


def join(link: str) -> None:
    t = call("POST", "/local/join", {"link": link.strip()}, timeout=120)
    done(f"Joined team {t['name']}")
    note(UNRECOVERABLE)


def prepare() -> None:
    """Before Claude Code starts: set up collab, sign in, be in a team, and connect Jira, asking in the terminal for
    whatever is missing. Each question is asked only while its answer is missing."""
    import local
    invite = None
    if not plugin_installed() or not local.server_url():
        if not interactive():
            sys.exit("collab: run collab once in a terminal to set it up")
        print(styled("Setting up collab", "1") + styled("  · each question is asked once", "2"))
        step("Server")
        answer = ask("Invite link, or the collab server address")
        if answer.startswith(INVITE_PREFIX):
            invite = answer
        setup(["--server", invite_server(answer) if invite else answer], sign_in=False)
    login(as_step=interactive())
    if invite:
        step("Team")
        join(invite)
    elif not call("GET", "/local/status")["teams"] and interactive():
        step("Team", "you are in no team yet")
        answer = ask("Invite link to join a team, or a name to create one")
        if answer.startswith(INVITE_PREFIX):
            join(answer)
        else:
            t = call("POST", "/local/teams", {"name": answer})
            done(f"Created team {t['name']}")
            note("Invite members with: collab invite EMAIL")
            note(UNRECOVERABLE)
    if interactive():
        connect_jira()
    if shown_steps:
        print(f"\n{styled('Starting Claude Code…', '2')}\n")


PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]+")


def project_query(answer: str) -> str:
    """The JQL for the tickets that become tasks: from project keys ("PROJ" or "PROJ, WEB"); anything else is taken as
    JQL as it is, for teams that need a narrower query."""
    keys = [k.strip().upper() for k in answer.split(",") if k.strip()]
    if keys and all(PROJECT_KEY.fullmatch(k) for k in keys):
        return f"project = {keys[0]}" if len(keys) == 1 else f"project in ({', '.join(keys)})"
    return answer


def connect_jira() -> None:
    """Connect the team to Jira, or add this laptop's Jira API token, when missing. Required: tasks come from Jira."""
    import local
    state = call("GET", "/api/state")
    jira = state.get("jira") or {}
    if not state.get("team") or (jira.get("connected") and jira.get("hasToken")):
        return
    step("Jira")
    connect = not jira.get("connected")
    site = jql = token = None
    while True:
        if connect and not site:
            site = ask("Enter your project's Jira site (e.g. project_name.atlassian.net)")
        if connect and not jql:
            jql = project_query(ask("Enter your Jira project key (e.g. PROJ; several: PROJ, WEB)"))
        if not token:
            token = ask("Enter your Jira API token", secret=True)
        try:
            local.call("POST", "/api/jira", {"site": site, "jql": jql, "token": token}, timeout=120)
        except local.GatewayError as e:
            # Ask again only for the answer that failed.
            text = str(e)
            if "/myself" in text or "another Atlassian account" in text or e.status in (401, 403):
                problem("Jira did not accept this API token. It must be a token of your own Atlassian account "
                        "(the one signed in to collab).")
                token = None
            elif "/search/jql" in text:
                problem(f"Jira refused the project: {text.split(': ', 1)[-1]}")
                jql = None
            elif "address" in text or "not reachable" in text:
                problem(f"This Jira site cannot be reached: {text}")
                site = None
            else:
                problem(text)
                token = None
            continue
        done("Jira connected" if connect else "Jira token saved")
        return


def show_status() -> None:
    s = call("GET", "/local/status")
    print(f"server   {s['server']}\nprofile  {s['profile']}\nUI       {s['uiUrl']}")
    print(f"user     {s['user']['name']} <{s['user']['email']}>" if s["signedIn"] else "user     not signed in")
    for t in s["teams"]:
        print(f"team     {t['name']} ({t['id']}){'  (active)' if t['id'] == s['activeTeam'] else ''}")


def show_team() -> None:
    t = call("GET", "/local/team")
    print(f"{t['name']} ({t['id']}), key version {t['keyVersion']}")
    for m in t["members"]:
        print(f"  {m.get('name', m['id'])} <{m.get('email', '')}>{'  admin' if m.get('admin') else ''}")
        for d in m["devices"]:
            mark = "this device" if d["thisDevice"] else ("" if d["trusted"] else "NOT CHECKED")
            print(f"    {d['label']:<24} {d['fingerprint']}  {d['id']}  {mark}")
    if t["untrusted"]:
        print(f"  {len(t['untrusted'])} device(s) failed the checks and are not used; removing anyone removes them too")
    for i in t["invites"]:
        print(f"  invite for {i['email']} by {i['by']}, expires {time.strftime('%Y-%m-%d %H:%M', time.localtime(i['expiresAt']))}")


def command(args: list[str]) -> None:
    name, rest = args[0], args[1:]
    if name == "setup":
        setup(rest)
    elif name == "login":
        login()
    elif name == "logout":
        call("POST", "/local/logout")
        print("Signed out. The keys stay in the OS keychain for the next sign-in on this laptop.")
    elif name == "status":
        show_status()
    elif name == "ui":
        import local
        task = option(rest, "--task") or ""
        base = local.ensure()
        url = f"{base}/open?k={local.local_token()}" + (f"&task={task}" if task else "")
        webbrowser.open(url)
        print(f"The collab UI is open in your browser ({base}).")
    elif name == "team" and rest[:1] == ["use"] and len(rest) == 2:
        call("POST", "/local/team", {"id": rest[1]})
        print(f"Active team: {rest[1]}")
    elif name == "team" and rest[:1] in (["show"], []):
        show_team()
    elif name == "invite" and len(rest) == 1:
        inv = call("POST", "/local/invites", {"email": rest[0]})
        done(f"Invite for {inv['email']}")
        note(f"Valid until {time.strftime('%Y-%m-%d %H:%M', time.localtime(inv['expiresAt']))}, usable once. Send it "
             "to them yourself; they paste it when they first run collab.")
        print(f"\n   {inv['link']}\n")
    elif name == "join" and len(rest) == 1:
        join(rest[0])
    elif name == "remove" and rest:
        device = option(rest, "--device")
        body = {"device": device} if device else {"user": member_by_email(rest[0])["id"]}
        r = call("POST", "/local/remove", body, timeout=120)
        print(f"Removed; the team key is now version {r['keyVersion']}.")
    elif name == "admin" and rest:
        member = member_by_email(rest[0])
        grant = "--remove" not in rest
        call("POST", "/local/admins", {"user": member["id"], "admin": grant})
        done(f"{member.get('name', member['id'])} is {'now' if grant else 'no longer'} an admin")
    elif name == "leave" and not rest:
        team = call("GET", "/local/team")
        if confirmed(f"Leave {team['name']}? You lose access now; to come back, a member must invite you again."):
            call("POST", "/local/leave", {"team": team["id"]})
            done(f"You left {team['name']}")
    elif name == "team" and rest == ["delete"]:
        team = call("GET", "/local/team")
        if confirmed(f"Delete {team['name']} and everything in it, for every member? This cannot be undone."):
            call("POST", "/local/team/delete", {"team": team["id"]})
            done(f"{team['name']} was deleted")
    elif name == "account" and rest == ["delete"]:
        if confirmed("Delete your account? You leave all your teams, and your conversations, context, name and "
                     "email are deleted. This cannot be undone."):
            call("POST", "/local/account/delete", timeout=120)
            done("Your account was deleted and this laptop is signed out")
    else:
        sys.exit(__doc__)


def member_by_email(email: str) -> dict:
    """The member of the active team with this email."""
    team = call("GET", "/local/team")
    member = next((m for m in team["members"] if m.get("email", "").lower() == email.lower()), None)
    if not member:
        sys.exit(f"collab: {email} is not a member of {team['name']}")
    return member


def confirmed(question: str) -> bool:
    """The developer typed yes; asked only in a terminal."""
    if not interactive():
        sys.exit("collab: run this in a terminal, to confirm it")
    return ask(f"{question} Type yes to confirm", required=False).strip().lower() == "yes"


def read_settings(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))


def server_command(args: list[str]) -> None:
    """Run the server. The first start asks for the Atlassian app's client id and secret (saved, readable only by this
    user) and creates the server key, so nothing has to be prepared by hand. The environment still wins, for servers
    whose secrets come from a secrets manager."""
    import getpass

    from collab.server import config
    from collab.server import main as run_server

    port = option(list(args), "--port") or str(config.DEFAULT_PORT)
    public_url = os.environ.get("COLLAB_PUBLIC_URL") or f"http://localhost:{port}"
    saved = read_settings(config.SETTINGS_FILE)
    for key, value in saved.items():
        os.environ.setdefault(key, value)
    if not (os.environ.get("COLLAB_ATLASSIAN_CLIENT_ID") and os.environ.get("COLLAB_ATLASSIAN_CLIENT_SECRET")):
        if not sys.stdin.isatty():
            sys.exit("collab server: start it once in a terminal to enter the Atlassian app's client id and secret")
        print("First start. Create an Atlassian OAuth 2.0 app (README.md, Server) with the callback URL\n"
              f"  {public_url}/auth/callback\nand paste its credentials:")
        client_id = ask("Client ID")
        secret = ""
        while not secret:
            secret = getpass.getpass("Secret (not shown): ").strip()
        saved.update(COLLAB_ATLASSIAN_CLIENT_ID=client_id, COLLAB_ATLASSIAN_CLIENT_SECRET=secret)
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(config.SETTINGS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in saved.items()))
        os.environ.update(COLLAB_ATLASSIAN_CLIENT_ID=client_id, COLLAB_ATLASSIAN_CLIENT_SECRET=secret)
        print(f"Saved in {config.SETTINGS_FILE}.")
    using_default_key = not os.environ.get("COLLAB_SERVER_KEY_FILE") and not os.environ.get("COLLAB_SERVER_KEY")
    if using_default_key and not config.DEFAULT_KEY_FILE.exists():
        path = config.write_server_key()
        print(f"Server key created at {path}. Back it up: without it, everyone signs in again.")
    run_server(args[1:])


def main() -> None:
    args = sys.argv[1:]
    if args[:1] and args[0] in SERVER_COMMANDS:
        server_command(args)
        return
    profile = option(args, "--profile")
    if profile:
        os.environ["COLLAB_PROFILE"] = profile
    sys.path.insert(0, str(PLUGIN_DIR))  # local.py, shared with the plugin; reads COLLAB_PROFILE on import
    if args[:1] and args[0] in COMMANDS:
        if args[0] != "setup" and not shutil.which("uv"):
            sys.exit("collab: uv is not installed or not on PATH")
        command(args)
        return
    if not shutil.which("claude"):
        sys.exit("collab: Claude Code (`claude`) is not installed or not on PATH")
    prepare()
    os.environ["COLLAB_LAUNCHED"] = "1"  # the plugin shares sessions started with `collab` only, not plain `claude`
    os.execvp("claude", ["claude", *args])


if __name__ == "__main__":
    main()
