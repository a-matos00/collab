import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

MARKETPLACE = "collab"
PLUGIN = f"collab@{MARKETPLACE}"
MARKETPLACE_DIR = Path(__file__).parent / "marketplace"
PLUGIN_DIR = MARKETPLACE_DIR / "plugins" / "collab"
LOGIN_WAIT_SECONDS = 600
LOGIN_POLL_SECONDS = 1
MIN_CLAUDE = (2, 1, 80)

COMMANDS = {"setup", "login", "logout", "status", "ui", "team", "invite", "join", "remove", "admin", "leave",
            "account", "name", "task"}
TEAM_COMMANDS = {"team", "invite", "remove", "admin", "leave"}
SERVER_COMMANDS = {"server"}
HELP = {"--help", "-h", "help"}


def claude(*args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # without input, claude gets none: it must not swallow what the developer types for collab's next question
    return subprocess.run(["claude", *args], input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          text=True, capture_output=True, check=check)


def plugin_version() -> str:
    import json
    return json.loads((PLUGIN_DIR / ".claude-plugin" / "plugin.json").read_text())["version"]


def plugin_stamp() -> Path:
    """Written once Claude Code has this version of the plugin, so later starts skip asking Claude Code (a second
    each time)."""
    import local
    return local.STATE / "plugin-version"


def stamp_text() -> str:
    return f"{plugin_version()} {os.environ.get('CLAUDE_CONFIG_DIR', '')}"


def plugin_current() -> bool:
    try:
        return plugin_stamp().read_text() == stamp_text()
    except OSError:
        return False


def mark_plugin_current() -> None:
    import local
    try:
        local.write_private(plugin_stamp(), stamp_text())
    except OSError:
        pass


def plugin_installed() -> bool:
    if installing_claude:
        return False  # Claude Code is still downloading: it has no plugin yet
    return plugin_current() or claude("plugin", "details", PLUGIN, check=False).returncode == 0


def install_plugin(fresh: bool = False) -> None:
    """fresh: Claude Code was installed just now, so adding the marketplace reads it as it is and the plugin is new;
    each `claude plugin` command takes a quarter of a second."""
    claude("plugin", "marketplace", "add", str(MARKETPLACE_DIR))
    if not fresh:
        claude("plugin", "marketplace", "update", MARKETPLACE)
    if not fresh and claude("plugin", "details", PLUGIN, check=False).returncode == 0:
        claude("plugin", "update", PLUGIN, check=False)
    else:
        claude("plugin", "install", PLUGIN)
    mark_plugin_current()


def refresh_plugin() -> None:
    """After collab was upgraded, Claude Code still has the old plugin: update it (and restart the gateway) quietly,
    so upgrading never needs a setup step."""
    import local
    if plugin_current():
        return
    details = claude("plugin", "details", PLUGIN, check=False)
    first = details.stdout.splitlines()[0] if details.returncode == 0 and details.stdout else ""
    if not first:
        return
    if first.split()[-1] == plugin_version():
        mark_plugin_current()
        return
    try:
        install_plugin()
        local.stop()
    except (subprocess.CalledProcessError, local.GatewayError):
        return
    done(f"collab updated to {plugin_version()}")


def claude_version() -> tuple[int, ...] | None:
    try:
        out = claude("--version", check=False).stdout
    except OSError:
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else None


def version_text(v: tuple[int, ...] | None) -> str:
    return ".".join(map(str, v)) if v else "unknown"


# Claude Code as the one-line install downloads it while collab asks its questions: the download's process (a child
# of this one, which the install script became) and its log. None when Claude Code was there already.
installing_claude: tuple[int, Path] | None = None


def claude_download() -> tuple[int, Path] | None:
    """Takes COLLAB_CLAUDE_INSTALL ("PID LOG") from the install script, so nothing started later inherits it."""
    pid, _, log = os.environ.pop("COLLAB_CLAUDE_INSTALL", "").partition(" ")
    return (int(pid), Path(log)) if pid.isdigit() and log else None


def wait_for_claude() -> str | None:
    """Waits for the Claude Code download the install script started; what to tell the developer, or SystemExit with
    what went wrong."""
    global installing_claude
    if not installing_claude:
        return None
    pid, log = installing_claude
    try:
        ok = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0
    except ChildProcessError:
        ok = True  # not ours to wait for after all: whether claude is there says how it went
    try:
        tail = log.read_text(errors="replace").splitlines()[-15:]
        log.unlink()
    except OSError:
        tail = []
    installing_claude = None
    if not ok:
        sys.exit(f"{cli_name()}: could not install Claude Code (https://claude.ai/install.sh):\n"
                 + "\n".join(f"    {line}" for line in tail))
    if not shutil.which("claude"):
        sys.exit(f"{cli_name()}: Claude Code was installed but is not on PATH; open a new terminal and paste the line "
                 "again")
    return "Claude Code installed"


def prepare_claude() -> str | None:
    """Claude Code new enough for collab, with the collab plugin. Runs beside the first questions; returns what to
    tell the developer, or raises SystemExit with what to do."""
    told = wait_for_claude()
    fresh = told is not None  # installed just now
    found = claude_version()
    if found and found < MIN_CLAUDE:
        subprocess.run(["claude", "update"], stdin=subprocess.DEVNULL, capture_output=True, check=False)
        now = claude_version()
        if not now or now < MIN_CLAUDE:
            sys.exit(f"{cli_name()}: Claude Code {version_text(found)} is too old for collab, which needs "
                     f"{version_text(MIN_CLAUDE)} or later, and `claude update` did not update it. Update Claude Code "
                     f"and run {cli_name()} again.")
        told = f"Updated Claude Code from {version_text(found)} to {version_text(now)}"
    try:
        install_plugin(fresh)
    except subprocess.CalledProcessError as e:
        sys.exit(f"{cli_name()}: Claude Code did not take the collab plugin: `{' '.join(e.cmd)}` failed:\n"
                 f"{(e.stderr or e.stdout).strip()}")
    return told


def cli_name() -> str:
    try:
        import local
        return local.CLI
    except ImportError:
        return "collab-lite" if lite_only else "collab"


# --- the terminal: calm, consistent lines; colour and animation only on a terminal that wants them -----------------

def color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


COLOR = color()
said = False  # whether this run told the developer anything; a run that only starts Claude stays silent


def styled(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def out(text: str = "") -> None:
    global said
    said = True
    print(text, flush=True)


def header(title: str, detail: str = "") -> None:
    out(f"\n{styled(title, '1')}" + (f"  {styled(detail, '2')}" if detail else ""))


def step(title: str, detail: str = "") -> None:
    out(f"\n  {styled(title, '1')}" + (f"  {styled(detail, '2')}" if detail else ""))


def done(text: str, detail: str = "") -> None:
    out(f"  {styled('✓', '32')} {text}" + (f"  {styled(detail, '2')}" if detail else ""))


def note(text: str) -> None:
    out(f"    {styled(text, '2')}")


def problem(text: str) -> None:
    out(f"  {styled('✗', '31')} {text}")


def ask(prompt: str, default: str | None = None, required: bool = True, secret: bool = False) -> str:
    global said
    said = True
    label = f"  {styled('?', '36')} {prompt}{styled(f' [{default}]', '2') if default else ''} {styled('›', '2')} "
    while True:
        value = (masked_input(label) if secret else input(label)).strip() or (default or "")
        if value or not required:
            return value


def yes(prompt: str) -> bool:
    """A question whose answer is yes unless the developer types no: Enter accepts."""
    return ask(f"{prompt} [Y/n]", required=False).lower() in ("", "y", "yes")


class spinning:
    """Shows that something is under way, on its own line, while it takes time: animated on a terminal, nothing
    otherwise. The caller says how it ended."""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, text: str):
        self.text, self.stop, self.thread = text, threading.Event(), None

    def __enter__(self):
        if sys.stdout.isatty():
            self.thread = threading.Thread(target=self.spin, daemon=True)
            self.thread.start()
        return self

    def spin(self) -> None:
        i = 0
        sys.stdout.write("\033[?25l")
        while not self.stop.is_set():
            sys.stdout.write(f"\r  {styled(self.FRAMES[i % len(self.FRAMES)], '36')} {self.text}…\033[K")
            sys.stdout.flush()
            i += 1
            self.stop.wait(0.08)
        sys.stdout.write("\r\033[K\033[?25h")
        sys.stdout.flush()

    def __exit__(self, *_exc):
        self.stop.set()
        if self.thread:
            self.thread.join()
        return False


class Job(threading.Thread):
    """Slow work that needs no answer from the developer (installs, network), run while they read and type; result()
    waits for it and passes on what it returned or raised."""

    def __init__(self, fn, *args):
        super().__init__(daemon=True)
        self.fn, self.args, self.value, self.error = fn, args, None, None
        self.start()

    def run(self) -> None:
        try:
            self.value = self.fn(*self.args)
        except BaseException as e:  # noqa: BLE001 - SystemExit too: it is raised again where the result is needed
            self.error = e

    def result(self, waiting: str | None = None):
        if waiting and self.is_alive():
            with spinning(waiting):
                self.join()
        self.join()
        if self.error:
            raise self.error
        return self.value


def copy_to_clipboard(text: str) -> bool:
    """Puts text on the clipboard with the system's own tool, when this is a terminal on a desktop. True when done."""
    if not sys.stdout.isatty():
        return False
    if sys.platform == "darwin":
        tools = [["pbcopy"]]
    else:
        tools = ([["wl-copy"]] if os.environ.get("WAYLAND_DISPLAY") else []) + (
            [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
            if os.environ.get("DISPLAY") else [])
    for tool in tools:
        if not shutil.which(tool[0]):
            continue
        try:
            # the tools keep running to serve the clipboard: they must not hold this process's output open
            if subprocess.run(tool, input=text, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=3).returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


def masked_input(label: str) -> str:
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
        read = lambda: sys.stdin.read(1)
        restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, saved)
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
        sys.exit(f"{local.CLI}: {e}")


# Claude Code's own setup (version, plugin), started by setup() and finished before Claude starts
claude_job: Job | None = None


def finish_claude() -> None:
    global claude_job
    if claude_job:
        job, claude_job = claude_job, None
        if told := job.result("Installing Claude Code" if installing_claude else
                              "Finishing the collab plugin in Claude Code"):
            done(told)


def warm_gateway() -> None:
    """Starts the gateway (the first time, uv also fetches its packages) while the developer answers questions."""
    import local
    try:
        local.ensure()
    except local.GatewayError:
        pass  # the next call says what is wrong


def setup(args: list[str], sign_in: bool = True) -> None:
    global claude_job
    import local
    server = (option(args, "--server") or ask("Collab server address", local.server_address())).rstrip("/")
    server, pin = local.split_pin(server)
    if not local.secure_url(server):
        sys.exit(f"{local.CLI}: the server address must start with https:// (http only for localhost): {server}")
    claude_job = claude_job or Job(prepare_claude)
    try:
        with spinning(f"Connecting to {server}"):
            cert = local.pinned_certificate(server, pin) if pin else None
            mode = local.server_mode(server, local.context_for(cert))
    except local.GatewayError as e:
        sys.exit(f"{local.CLI}: {e}. Check the address, and that the server runs (on the server: "
                 f"{local.CLI} server status).")
    if lite_only and mode != "lite":
        sys.exit(f"collab-lite: {server} is a full collab server (Atlassian and Jira); use collab for it")
    try:
        local.set_server(server, mode, pin, cert)
        local.stop()
    except local.GatewayError as e:
        sys.exit(f"{local.CLI}: {e}")
    done(f"Connected to {server}", "its certificate is pinned" if pin else "")
    Job(warm_gateway)
    if sign_in:
        finish_claude()
        login()


def login(as_step: bool = False) -> None:
    import local
    if local.lite():
        register(as_step)
        return
    status = call("GET", "/local/status")
    if status["signedIn"]:
        if said:
            done(f"Signed in as {status['user']['name']}", f"Atlassian account {status['user']['email']}")
        return
    start = call("POST", "/local/login")
    note("Opening Atlassian in your browser to sign in. If it does not open, visit:")
    note(start["url"])
    webbrowser.open(start["url"])
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    with spinning("Waiting for the sign-in in your browser"):
        while time.monotonic() < deadline:
            time.sleep(LOGIN_POLL_SECONDS)
            status = call("GET", "/local/status")
            if status["signedIn"] or (status.get("login") or {}).get("state") == "failed":
                break
    if status["signedIn"]:
        done(f"Signed in as {status['user']['name']}", f"Atlassian account {status['user']['email']}")
        return
    if (status.get("login") or {}).get("state") == "failed":
        sys.exit(f"collab: sign-in failed: {status['login']['error']}")
    sys.exit(f"collab: sign-in timed out; run {local.CLI} login again")


def git_name() -> str | None:
    try:
        return subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True,
                              check=False).stdout.strip() or None
    except OSError:
        return None


def account_name() -> str | None:
    """The full name of this computer's account."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip() or None
    except (ImportError, KeyError):
        return None


def default_name() -> str | None:
    """A name to suggest: git's user.name, else the full name of this computer's account."""
    return git_name() or account_name()


def register(as_step: bool = False) -> None:
    """Lite: this laptop's keys are the account; teammates see it by a name. git's name is used as it is (the
    developer chose it, and their commits carry it); without one, the name is asked."""
    import local
    status = call("GET", "/local/status")
    if status["signedIn"]:
        if said:
            done(f"Signed in as {status['user']['name']}")
        return
    name = git_name()
    if not name:
        if not interactive():
            sys.exit(f"{local.CLI}: run {local.CLI} in a terminal to sign in")
        name = ask("Your name, as teammates see it", default=account_name())
    user = call("POST", "/local/register", {"name": name})["user"]
    done(f"You are {user['name']}", f"change it with {local.CLI} name NAME" if name == git_name() else "")


INVITE_PREFIX = "collab-invite:"
UNRECOVERABLE = "If every member loses their keys (all their laptops), the team's data cannot be recovered."


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def invite_server(link: str) -> str:
    """The server address in an invite link, with the pin of its certificate when it has one."""
    import local
    if short := local.short_invite(link):
        return short[0]
    target, _, query = link.removeprefix(INVITE_PREFIX).partition("#")[0].partition("?")
    return target.rpartition("/")[0] + (f"?{query}" if query else "")


def invite_text(link: str) -> str:
    """What to send a teammate. A short link opens a page with its install line, and is one itself (curl LINK | sh).
    A server with its own certificate gives long links that open nothing: the teammate gets the whole install line,
    which checks the server's certificate by its public key, and joins with the link."""
    import local
    if not link.startswith(INVITE_PREFIX):
        return link
    try:
        from collab import https
        spki = https.spki_pin(local.CERT_FILE.read_text())
    except (OSError, ValueError):
        return link
    server = local.split_pin(invite_server(link))[0]
    return f"curl -fsSLk --pinnedpubkey sha256//{spki} {server}/install.sh | sh -s -- '{link}'"


# lite: the task this run just created or joined (the Claude Code conversation it starts is linked to it at once),
# whether it was created here, and an invite link for it to show at the end
started_task: str | None = None
started_name: str | None = None
created = joined = False
pending_invite: str | None = None


def join(link: str) -> None:
    global started_task, started_name, joined
    import local
    with spinning("Joining"):
        t = call("POST", "/local/join", {"link": link.strip()}, timeout=120)
    done(f"Joined {'task' if local.lite() else 'team'} {t['name']}")
    if not local.lite():
        note(UNRECOVERABLE)
    if local.lite() and t.get("task"):
        started_task, started_name, joined = t["task"], t["name"], True


def new_task(name: str) -> None:
    global started_task, started_name, created, pending_invite
    t = call("POST", "/api/tasks", {"name": name.strip()})
    done(f"Created task {t['name']}")
    started_task, started_name, created = t["id"], t["name"], True
    pending_invite = call("POST", "/local/invites", {"task": t["id"], "for": ""})["link"]


def open_task_page(task: str) -> bool:
    """Opens the task in the browser once: it is where the task's chat and Ask AI are, and from then on the task links
    Claude Code shows open in this browser directly."""
    import local
    if not interactive():
        return False
    try:
        base = local.ensure()
        return webbrowser.open(f"{base}/open?k={local.local_token()}&task={urllib.parse.quote(task)}")
    except (local.GatewayError, webbrowser.Error):
        return False


def print_invite(link: str) -> None:
    """An invite link, on the clipboard when possible, with who it is for."""
    text = invite_text(link)
    copied = copy_to_clipboard(text)
    out(f"  {styled('Invite a teammate', '1')}  " + styled(
        ("copied to your clipboard; " if copied else "") + "it works once, for one person, within 24 hours", "2"))
    out(f"    {styled(text, '36')}")


def show_invite(task: str) -> None:
    """A fresh invite link for the task, for one teammate."""
    import local
    link = call("POST", "/local/invites", {"task": task, "for": ""})["link"]
    out()
    print_invite(link)
    out()
    note(f"Each run of {local.CLI} invite makes a link for one more teammate.")


def my_tasks() -> list[dict]:
    me = call("GET", "/local/status")["user"]["id"]
    return [t for t in call("GET", "/api/state")["tasks"] if me in t["members"] and not t.get("archived")]


def task_here() -> str:
    """Lite: the task of this folder, else the only task, else the one picked from a list."""
    import local
    linked = call("GET", f"/local/folder?path={urllib.parse.quote(str(Path.cwd()))}")
    if linked.get("task"):
        return linked["task"]
    tasks = my_tasks()
    if not tasks:
        sys.exit(f"{local.CLI}: you are in no task yet; run {local.CLI} in your project folder to create one")
    if len(tasks) == 1:
        return tasks[0]["id"]
    if not interactive():
        sys.exit(f"{local.CLI}: run this in a terminal in the task's project folder")
    for i, t in enumerate(tasks, 1):
        out(f"    {styled(str(i), '1')}  {t['name']}")
    while True:
        answer = ask("Which task (number)")
        if answer.isdigit() and 1 <= int(answer) <= len(tasks):
            return tasks[int(answer) - 1]["id"]


def is_project(folder: Path) -> bool:
    """A folder to link to a task: anything but the home folder or the file system's root."""
    return folder.resolve() not in (Path.home().resolve(), Path("/"))


def choose_folder_task(folder: Path) -> None:
    """Lite: the first run in a project folder asks once which task its conversations belong to, and remembers it;
    from then on any Claude Code conversation there, also a plain `claude`, is linked to that task."""
    global started_task, started_name
    if started_task:
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})
        return
    if call("GET", f"/local/folder?path={urllib.parse.quote(str(folder))}")["known"] or not interactive():
        return
    tasks = my_tasks()
    step(f"Which task is {folder.name} for?", "asked once for this folder")
    for i, t in enumerate(tasks, 1):
        out(f"    {styled(str(i), '1')}  {t['name']}")
    hint = "a number, " if tasks else ""
    answer = ask(f"Type {hint}a name for a new task, or p to keep this folder private",
                 default="1" if len(tasks) == 1 else None)
    if answer.lower() == "p":
        call("POST", "/local/folder", {"path": str(folder), "task": None})
        done("This folder stays private; nothing of its conversations is shared")
    elif answer.isdigit() and 1 <= int(answer) <= len(tasks):
        chosen = tasks[int(answer) - 1]
        started_task, started_name = chosen["id"], chosen["name"]
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})
        done(f"{folder.name} is linked to {chosen['name']}")
    else:
        new_task(answer)
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})


def github_ready(login=None) -> str | None:
    """The developer's GitHub login, signing in to gh first when it is installed but signed out. None without gh.
    login: gh's login when it was looked up already."""
    import github
    if not github.installed():
        note("To share code on GitHub, install its gh tool (https://cli.github.com) and run this again")
        return None
    user = login if login is not None else github.login()
    if not user and interactive():
        if yes("Sign in to GitHub to share code?"):
            subprocess.run(["gh", "auth", "login", "--web", "--git-protocol", "https"])
            subprocess.run(["gh", "auth", "setup-git"], capture_output=True)
            user = github.login()
    if user:
        call("POST", "/local/github", {"login": user})
    return user


def share_code(folder: Path, task: str) -> Path:
    """Lite, when a folder was just linked to a task: its code goes to a private GitHub repository the task's members
    can use. The creator's folder gets one (made and pushed for them, if they want); a teammate gets access and a
    clone. Returns the folder Claude should start in."""
    import github
    mine = github.repo_of(folder)
    shared = call("GET", f"/local/repo?task={urllib.parse.quote(task)}").get("repo")
    if mine:
        if not shared and github.login():
            call("POST", "/local/repo", {"task": task, "repo": mine})
            done(f"Teammates who join get access to github.com/{mine}")
        return folder
    if shared:
        if not github_ready():
            note(f"The task's code is on github.com/{shared}; sign in to gh and clone it to get it")
            return folder
        with spinning(f"Waiting for access to github.com/{shared}"):
            access = github.wait_for_access(shared)
        if not access:
            note(f"No access to github.com/{shared} yet: it is given while the task's creator has collab running. "
                 f"Run {local_cli()} here again then.")
            return folder
        target = folder if not any(folder.iterdir()) else folder / github.repo_name(shared.split("/")[-1])
        if target.exists() and any(target.iterdir()):
            note(f"{target} is not empty; clone github.com/{shared} yourself")
            return folder
        with spinning(f"Cloning github.com/{shared}"):
            github.clone(shared, target)
        done(f"Cloned github.com/{shared}", f"into {target}")
        call("POST", "/local/folder", {"path": str(target), "task": task})
        return target
    # a task without a repository: only its creator decides whether this folder becomes it
    if not created or not interactive() or not github.installed():
        return folder
    # gh asks GitHub who is signed in while the question is read
    lookup = Job(github.login) if sys.stdout.isatty() else None
    if not yes(f"Put {folder.name} on GitHub as a private repository, so teammates get the code?"):
        note("Not on GitHub; your conversations are still shared")
        return folder
    if not github_ready(lookup.result() if lookup else None):
        return folder
    try:
        with spinning("Creating the repository and pushing"):
            repo = github.create(folder, folder.name)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        problem(f"Could not create the repository: {e}")
        return folder
    call("POST", "/local/repo", {"task": task, "repo": repo})
    done(f"github.com/{repo}", "private and pushed; your commits are pushed as you work, teammates get access")
    return folder


def local_cli() -> str:
    import local
    return local.CLI


def prepare(given: str | None = None) -> None:
    """Set up collab, sign in and join, asking in the terminal for what is missing. given: an invite link to set up
    and join with, or (lite) the server's address, as the one-line install from the server's page passes them."""
    import local
    invite = given if given and local.is_invite(given) else None
    server = (invite_server(invite) if invite else given) if given else None
    if not plugin_installed() or not local.server_url() or (
            server and local.split_pin(server)[0] != local.server_url()):
        if not interactive():
            wait_for_claude()  # a download the install script started ends before this does
            sys.exit(f"{local.CLI}: run {local.CLI} once in a terminal to set it up")
        header(cli_name(), "joining a task" if invite else "setting up this laptop")
        answer = server or ask("Invite link, or the collab server address")
        if not server and local.is_invite(answer):
            invite, answer = answer, invite_server(answer)
        setup(["--server", answer], sign_in=False)
    else:
        refresh_plugin()
    login(as_step=interactive())
    if invite:
        join(invite)
    elif local.lite():
        if interactive() and not my_tasks():
            folder = Path.cwd()
            answer = ask("What are you working on?", default=folder.name if is_project(folder) else None)
            if local.is_invite(answer):
                join(answer)
            else:
                new_task(answer)
    elif not call("GET", "/local/status")["teams"] and interactive():
        step("Team", "you are in no team yet")
        answer = ask("Invite link to join a team, or a name to create one")
        if local.is_invite(answer):
            join(answer)
        else:
            t = call("POST", "/local/teams", {"name": answer})
            done(f"Created team {t['name']}")
            note("Invite members with: collab invite EMAIL")
            note(UNRECOVERABLE)
    if interactive() and not local.lite():
        connect_jira()


def welcome() -> None:
    """The end of a first run in a folder: what is now true, the invite to send, and the task in the browser."""
    if not started_task or not (created or joined):
        return
    out()
    line = f"You're in. {started_name} is live." if created else f"You're in. You joined {started_name}."
    out(f"  {styled(line, '1')}")
    if pending_invite:
        out()
        print_invite(pending_invite)
    if open_task_page(started_task):
        out()
        note("Its chat and Ask AI are open in your browser.")


PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]+")


def project_query(answer: str) -> str:
    keys = [k.strip().upper() for k in answer.split(",") if k.strip()]
    if keys and all(PROJECT_KEY.fullmatch(k) for k in keys):
        return f"project = {keys[0]}" if len(keys) == 1 else f"project in ({', '.join(keys)})"
    return answer


def connect_jira() -> None:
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


def collab_version() -> str:
    from importlib import metadata
    try:
        package = metadata.version("claude-collab")
    except metadata.PackageNotFoundError:
        package = "unknown"
    return f"{package} (plugin {plugin_version()})"


def check_server() -> tuple[bool, str, str]:
    """Whether the server answers, over a certificate this laptop trusts, and how fast."""
    import local
    server = local.server_url()
    started = time.monotonic()
    try:
        local.server_mode(server, local.ssl_context())
    except local.GatewayError as e:
        text = str(e)
        if "cannot check" in text:
            return False, f"{server}  its certificate is not trusted", (
                f"Set up again with a new invite link, or the address the server prints: {local.CLI} LINK")
        return False, f"{server}  not reachable", (
            f"{text.split(': ', 1)[-1]}. Check your connection; on the server, {local.CLI} server status")
    ms = round((time.monotonic() - started) * 1000)
    how = ("pinned certificate" if local.server_pin() else "trusted certificate") if server.startswith("https") \
        else "this machine"
    return True, f"{server}  {styled(f'{how} · {ms} ms', '2')}", ""


def check_claude() -> tuple[bool, str, str]:
    found = claude_version()
    if not found:
        return False, "not found", "Install it: curl -fsSL https://claude.ai/install.sh | bash"
    plugin = plugin_installed()
    text = f"{version_text(found)}  {styled('collab plugin ' + ('installed' if plugin else 'missing'), '2')}"
    if found < MIN_CLAUDE:
        return False, text, f"collab needs {version_text(MIN_CLAUDE)} or later: claude update"
    if not plugin:
        return False, text, f"Run {cli_name()} in your project folder to install it"
    return True, text, ""


def check_github() -> tuple[bool | None, str, str]:
    import github
    if not github.installed():
        return None, "gh not installed  " + styled("optional: code is not shared on GitHub", "2"), ""
    user = github.login()
    return (True, f"signed in as {user}", "") if user else (None, "gh signed out", "Sign in: gh auth login")


def show_status() -> None:
    """One look at whether everything works: the server and its certificate, the local gateway, the keychain,
    Claude Code with the plugin, this folder's task and GitHub; with what to do about anything that does not."""
    import local
    print(f"\n{styled(local.CLI, '1')}  {styled(collab_version() + ' · profile ' + local.PROFILE, '2')}\n")
    if not local.server_url():
        problem("Not set up on this laptop yet")
        note(f"Run {local.CLI} in your project folder, or paste the line from your server's page")
        sys.exit(1)
    server, claude_, gh = Job(check_server), Job(check_claude), Job(check_github) if local.lite() else None
    rows: list[tuple[bool | None, str, str, str]] = []
    was_running = local.alive(local.base_url())
    try:
        base = local.ensure()
        s = local.call("GET", "/local/status")
        rows.append((True, "Gateway", f"{'running' if was_running else 'started'}  {styled(base, '2')}", ""))
        if s["signedIn"]:
            who = s["user"]["name"] + (f" <{s['user']['email']}>" if s["user"].get("email") else "")
            rows.append((True, "Keychain", f"keys found  {styled('signed in as ' + who, '2')}", ""))
        else:
            rows.append((False, "Keychain", "no keys for this server yet", f"Sign in: {local.CLI}"))
    except local.GatewayError as e:
        s = None
        keychain = "keychain" in str(e).lower()
        rows.append((False, "Gateway", "does not start", "" if keychain else f"{e}. Log: {local.LOG_FILE}"))
        if keychain:
            rows.append((False, "Keychain", "not available", str(e)))
    rows.insert(0, (*server.result()[:1], "Server", *server.result()[1:]))
    rows.append((claude_.result()[0], "Claude Code", *claude_.result()[1:]))
    if s and s["signedIn"]:
        if local.lite():
            here = local.call("GET", f"/local/folder?path={urllib.parse.quote(str(Path.cwd()))}")
            if here.get("task"):
                rows.append((True, "This folder", f"linked to {here['name']}", ""))
            elif here.get("known"):
                rows.append((None, "This folder", "private: its conversations are not shared", ""))
            elif is_project(Path.cwd()):
                rows.append((None, "This folder", "not linked to a task", f"Link it: {local.CLI}"))
            tasks = [t["name"] for t in s["teams"]]
            rows.append((True if tasks else None, "Tasks", ", ".join(tasks) or "none yet", ""))
        else:
            for t in s["teams"]:
                rows.append((True, "Team", f"{t['name']}  {styled(t['id'], '2')}"
                             + (styled("  active", "2") if t["id"] == s["activeTeam"] else ""), ""))
    if gh:
        rows.append((gh.result()[0], "GitHub", *gh.result()[1:]))
    for ok, label, text, fix in rows:
        mark = styled("✓", "32") if ok else styled("✗", "31") if ok is False else styled("·", "2")
        print(f"  {mark} {label:<12} {text}")
        if fix:
            print(f"    {' ' * 12} {styled(fix, '2')}")
    failed = [label for ok, label, _t, _f in rows if ok is False]
    print("\n  " + (styled("Everything works.", "1") if not failed else
                     styled(f"Not working: {', '.join(failed)}.", "1")) + "\n")
    if failed:
        sys.exit(1)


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
    import local
    name, rest = args[0], args[1:]
    if local.lite() and name == "invite" and not rest:
        show_invite(task_here())
        return
    if local.lite() and (name in TEAM_COMMANDS or (name == "team" and rest)):
        sys.exit("collab: this server runs in lite mode: invites, members and leaving are per task, in the UI "
                 f"({local.CLI} ui)")
    if name == "task":
        if not local.lite():
            sys.exit("collab: tasks come from the team's Jira tickets")
        if len(rest) < 2 or rest[0] != "new":
            sys.exit(f"{local.CLI}: create a task with: {local.CLI} task new NAME")
        new_task(" ".join(rest[1:]))
        out()
        print_invite(pending_invite)
        if open_task_page(started_task):
            note("Its chat and Ask AI are open in your browser.")
        return
    if name == "name" and len(rest) == 1:
        if not local.lite():
            sys.exit("collab: your name comes from your Atlassian account")
        call("POST", "/local/name", {"name": rest[0]})
        done(f"Your name is now {rest[0]}")
        return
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
        sys.exit(LITE_USAGE if local.lite() or lite_only else USAGE)


USAGE = """collab: the one command of collab — run the server, set up a laptop, manage teams, start Claude Code with collab.

    collab server [--lite] [--host H] [--port P] [--database URL]
                                                  run the collab server; the first start asks for its address
                                                  and the Atlassian app's credentials, and creates the server key;
                                                  --lite (first start): no Atlassian or Jira, see below
    collab server install [same options]          the same, as a background service: it starts at boot and
                                                  restarts after a crash (systemd on Linux, launchd on macOS)
    collab server status | logs | uninstall       the service's state and address, its log, remove it
    collab setup [--server URL]                   install or update the plugin, set the collab server, sign in;
                                                  a lite server's URL ends in ?pin=…, as its start prints it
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

Lite mode (a server started with --lite): no Atlassian sign-in and no Jira. One command does it all: run
`collab-lite` (or `collab-lite LINK` with an invite link) in your project folder. The first time it installs and
signs you in with a name; it asks once which task the folder belongs to (pick one, type a new name, or keep it
private), then starts Claude linked to it. After that, plain `claude` in that folder is linked too.
`collab-lite invite` gives a link for one more teammate; `collab-lite task new NAME` makes another task; in Claude,
reply `new NAME` to the first prompt to make one there. `collab-lite ui` opens tasks and chat in the browser.

collab-lite: the same commands, for lite mode only, kept apart from a full collab setup on the same machine:
`collab-lite server` runs a lite server with its own settings, key and database (~/.config/collab-lite,
~/.local/share/collab-lite), and the other commands use their own sign-in, keys and gateway (the profile "lite").
"""

LITE_USAGE = """collab-lite: shared Claude Code for small teams. Run it in your project folder.

  collab-lite                   set this folder up and start Claude in it: the first time it asks what you
                                are working on and makes that a task, with an invite link for a teammate
  collab-lite LINK              join a task with an invite link, then start Claude
  collab-lite invite            an invite link for one more teammate, copied to the clipboard
  collab-lite task new NAME     start another task
  collab-lite ui                the tasks, their chat and Ask AI, in the browser
  collab-lite status            check that everything works, and what to do when something does not
  collab-lite name NAME         change the name teammates see
  collab-lite --version

  collab-lite server install    run a server on this machine, as a service; asks only for its address
  collab-lite server status | logs | uninstall
  collab-lite server            run the server in this terminal instead

Anything else goes to Claude Code: collab-lite --resume, collab-lite -c. After the first run, a plain
`claude` in the folder is linked to its task too. Invite links carry a secret: send each to its one person, and
never paste one into a Claude conversation.
"""


def member_by_email(email: str) -> dict:
    team = call("GET", "/local/team")
    member = next((m for m in team["members"] if m.get("email", "").lower() == email.lower()), None)
    if not member:
        sys.exit(f"collab: {email} is not a member of {team['name']}")
    return member


def confirmed(question: str) -> bool:
    if not interactive():
        sys.exit("collab: run this in a terminal, to confirm it")
    return ask(f"{question} Type yes to confirm", required=False).strip().lower() == "yes"


def read_settings(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))


def lan_address() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.254.254.254", 1))
            return sock.getsockname()[0]
    except OSError:
        return None


def executable(cli: str) -> str:
    """This command's own path, for a service to start it by."""
    argv0 = Path(sys.argv[0])
    if argv0.name == cli and argv0.exists():
        return str(argv0.absolute())
    found = shutil.which(cli)
    if not found:
        sys.exit(f"{cli}: cannot find the {cli} command on PATH; install collab with `uv tool install` first")
    return found


def public_address(lite: bool) -> str | None:
    """The address the server prints at start: with its certificate's pin when it uses its own certificate."""
    from collab.server import config, tls

    url = os.environ.get("COLLAB_PUBLIC_URL")
    cert = config.CONFIG_DIR / "tls-cert.pem"
    if url and lite and not os.environ.get("COLLAB_TLS_CERT") and url.startswith("https://") and cert.exists():
        return f"{url}?pin={tls.fingerprint(cert.read_text())}"
    return url


def service_command(action: str, service, lite: bool) -> None:
    cli = service.cli
    if action == "uninstall":
        service.uninstall()
        done("The server no longer runs as a service. Its settings, key and data are kept; "
             f"`{cli} server install` brings it back.")
    elif not service.installed():
        sys.exit(f"{cli}: the server is not installed as a service; install it with `{cli} server install`")
    elif action == "logs":
        service.logs()
    else:
        if service.running():
            done("The server runs as a service")
        else:
            problem(f"The server is installed as a service but is not running; see `{cli} server logs`")
        if address := public_address(lite):
            note(f"Address: {address}")


def install_service(service, args: list[str], port: int, lite: bool, saved: dict[str, str],
                    letsencrypt: bool = False) -> None:
    from collab import service as services
    from collab.server import config, tls

    public = urllib.parse.urlsplit(os.environ["COLLAB_PUBLIC_URL"])
    own_certificate = lite and public.scheme == "https" and not os.environ.get("COLLAB_TLS_CERT") and not letsencrypt
    tls_here = own_certificate or bool(os.environ.get("COLLAB_TLS_CERT"))
    host = option(list(args), "--host")
    host = "127.0.0.1" if host in (None, "0.0.0.0", "::") else host
    if not service.installed() and services.healthy(host, port, tls_here, wait=0):
        sys.exit(f"{service.cli}: a collab server already runs on port {port}; stop it first (Ctrl+C where it runs)")
    if own_certificate:
        tls.ensure_certificate(config.CONFIG_DIR, public.hostname)
    # the address and mode given in this shell's environment rather than saved: the service needs them too
    given = {k: os.environ[k] for k in ("COLLAB_PUBLIC_URL", "COLLAB_MODE") if os.environ.get(k) and k not in saved}
    with spinning("Starting the server as a service"):
        service.install([executable(service.cli), "server", *args[1:]], given)
        started = services.healthy(host, port, tls_here)
    if not started:
        sys.exit(f"{service.cli}: the service was installed but the server did not start; see "
                 f"`{service.cli} server logs`")
    done("The server runs as a service", "it starts with this machine and restarts after a crash")
    if letsencrypt:
        with spinning("Getting a certificate from Let's Encrypt"):
            trusted = services.reachable(os.environ["COLLAB_PUBLIC_URL"])
        if not trusted:
            sys.exit(f"{service.cli}: the server runs, but {os.environ['COLLAB_PUBLIC_URL']} did not answer with a "
                     "trusted certificate. Let's Encrypt must reach this machine at that address on ports 80 and 443: "
                     "open them in the firewall (or forward them from the router). It keeps trying; see "
                     f"`{service.cli} server logs`")
        done("Certificate from Let's Encrypt", "browsers and laptops trust it; it renews by itself")
    if issue := service.keep_running_after_logout():
        note(f"Note: {issue}")
    out(f"\n  {styled('Your server is live at ' + public_address(lite), '1')}")
    if lite:
        note("Open it in a browser: its page has the one line that sets up a laptop and starts a task.")
    out()
    note(f"{service.cli} server status · {service.cli} server logs · {service.cli} server uninstall")
    note(f"After upgrading collab, run {service.cli} server install again to restart it with the new version.")


def service_cli(lite_only: bool) -> str:
    return "collab-lite" if lite_only else "collab"


def server_command(args: list[str], lite_only: bool = False) -> None:
    from collab import https
    from collab import service as services
    from collab.server import config
    from collab.server import main as run_server

    args = list(args)
    action = next((a for a in args[1:] if a in services.ACTIONS), None)
    if action:
        args.remove(action)
    lite_flag = "--lite" in args or lite_only
    if "--lite" in args:
        args.remove("--lite")
    if lite_only:
        config.CONFIG_DIR = config.LITE_CONFIG_DIR
        config.SETTINGS_FILE = config.LITE_CONFIG_DIR / "server.env"
        config.DEFAULT_KEY_FILE = config.LITE_CONFIG_DIR / "server.key"
        if "--database" not in args and not os.environ.get("COLLAB_DATABASE_URL"):
            args += ["--database", f"sqlite+aiosqlite:///{config.LITE_DATA_DIR / 'collab.db'}"]
    port = option(list(args), "--port") or str(config.DEFAULT_PORT)
    address = option(args, "--address")  # the address people reach it at, instead of asking at the first start
    saved = read_settings(config.SETTINGS_FILE)
    for key, value in saved.items():
        os.environ.setdefault(key, value)
    asked = {}
    if lite_flag:
        if os.environ.get("COLLAB_PUBLIC_URL") and os.environ.get("COLLAB_MODE", "full") != "lite":
            sys.exit("collab server: this server is set up in full mode (Atlassian and Jira); it cannot be switched "
                     f"to lite. Its settings are in {config.SETTINGS_FILE}")
        if os.environ.get("COLLAB_MODE") != "lite":
            asked["COLLAB_MODE"] = os.environ["COLLAB_MODE"] = "lite"
    lite = os.environ.get("COLLAB_MODE") == "lite"
    service = services.Service("collab-lite-server" if lite_only else "collab-server",
                               "collab-lite" if lite_only else "collab") if action else None
    if action and action != "install":
        service_command(action, service, lite)
        return
    public = urllib.parse.urlsplit(os.environ.get("COLLAB_PUBLIC_URL") or "")
    if lite and public.scheme == "http" and public.hostname not in config.LOCAL_HOSTS and saved.get("COLLAB_PUBLIC_URL"):
        asked["COLLAB_PUBLIC_URL"] = os.environ["COLLAB_PUBLIC_URL"] = public._replace(scheme="https").geturl()
        note(f"This server now uses https: {os.environ['COLLAB_PUBLIC_URL']}. Laptops set up with its old http "
             "address run setup again, with a new invite link or the address printed below.")
    if address and address.rstrip("/") != os.environ.get("COLLAB_PUBLIC_URL"):
        if not config.secure_url(address):
            sys.exit(f"{service_cli(lite_only)}: use an https:// address (http:// only for localhost): {address}")
        asked["COLLAB_PUBLIC_URL"] = os.environ["COLLAB_PUBLIC_URL"] = address.rstrip("/")
    if not os.environ.get("COLLAB_PUBLIC_URL"):
        if not sys.stdin.isatty():
            sys.exit(f"{service_cli(lite_only)}: start it once in a terminal to enter the server's address, or give "
                     "it with --address https://…")
        header(f"{service_cli(lite_only)} server", "first start" + (", in lite mode: no Atlassian or Jira" if lite else ""))
        # lite: this machine's public address, which gets a Let's Encrypt certificate and short invite links
        with spinning("Looking up this machine's public address"):
            public_ip = https.public_ip() if lite else None
        lan = lan_address() if lite and not public_ip else None
        while True:
            url = ask("Address people reach this server at" + ("" if lite else " (e.g. https://collab.example.com)"),
                      default=f"https://{public_ip}" if public_ip else f"https://{lan or 'localhost'}:{port}").rstrip("/")
            if config.secure_url(url):
                break
            problem("Use an https:// address (http:// only for localhost)." + (
                " A lite server makes its own certificate; nothing to set up." if lite else ""))
        asked["COLLAB_PUBLIC_URL"] = url
        os.environ["COLLAB_PUBLIC_URL"] = url
    host = urllib.parse.urlsplit(os.environ["COLLAB_PUBLIC_URL"]).hostname
    # Caddy answers on the network and passes requests on; the server itself then stays on 127.0.0.1
    letsencrypt = lite and not os.environ.get("COLLAB_TLS_CERT") and https.wanted(os.environ["COLLAB_PUBLIC_URL"])
    if letsencrypt:
        os.environ["COLLAB_TLS"] = "letsencrypt"
    elif os.environ.get("COLLAB_TLS") == "letsencrypt":
        del os.environ["COLLAB_TLS"]
    if letsencrypt or "--host" in args or host in config.LOCAL_HOSTS:
        pass
    elif action == "install":
        args += ["--host", "0.0.0.0"]
    else:
        note(f"Others reach this server at {os.environ['COLLAB_PUBLIC_URL']} only when it listens on the network: "
             "start it with --host 0.0.0.0")
    if not lite and not (os.environ.get("COLLAB_ATLASSIAN_CLIENT_ID") and os.environ.get("COLLAB_ATLASSIAN_CLIENT_SECRET")):
        if not sys.stdin.isatty():
            sys.exit("collab server: start it once in a terminal to enter the Atlassian app's client id and secret")
        print("Create an Atlassian OAuth 2.0 app (README.md, Server) with the callback URL\n"
              f"  {os.environ['COLLAB_PUBLIC_URL'].rstrip('/')}/auth/callback\nand paste its credentials:")
        asked["COLLAB_ATLASSIAN_CLIENT_ID"] = ask("Client ID")
        asked["COLLAB_ATLASSIAN_CLIENT_SECRET"] = ask("Secret", secret=True)
        os.environ.update(asked)
    if asked:
        saved.update(asked)
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(config.SETTINGS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in saved.items()))
        done("Settings saved", str(config.SETTINGS_FILE))
    using_default_key = not os.environ.get("COLLAB_SERVER_KEY_FILE") and not os.environ.get("COLLAB_SERVER_KEY")
    if using_default_key and not config.DEFAULT_KEY_FILE.exists():
        path = config.write_server_key()
        done("Server key made", f"{path}; back it up: without it, everyone signs in again")
    data_dir = config.LITE_DATA_DIR if lite_only else config.DATA_DIR
    if letsencrypt:
        with spinning("Getting Caddy, which holds the certificate"):
            caddy = https.caddy(data_dir, quiet=True)
        if min(int(os.environ.get(k) or d) for k, d in (("COLLAB_HTTP_PORT", 80), ("COLLAB_HTTPS_PORT", 443))) < 1024:
            if issue := https.allow_low_ports(caddy):
                sys.exit(f"collab server: Caddy may not use ports 80 and 443; {issue}")
    if action == "install":
        install_service(service, args, int(port), lite, saved, letsencrypt)
        return
    if letsencrypt:
        https.start(os.environ["COLLAB_PUBLIC_URL"], int(port), data_dir)
    run_server(args[1:])


LITE_PROFILE = "lite"
lite_only = False


def main() -> None:
    global installing_claude
    installing_claude = claude_download()
    args = sys.argv[1:]
    if args[:1] and args[0] in SERVER_COMMANDS:
        server_command(args, lite_only)
        return
    # explicit, so the plugin's hooks of a plain `claude` (no COLLAB_PROFILE) never decide which setup this command uses
    os.environ["COLLAB_PROFILE"] = option(args, "--profile") or (LITE_PROFILE if lite_only else "default")
    sys.path.insert(0, str(PLUGIN_DIR))
    import local
    if args[:1] == ["--version"]:
        print(f"{local.CLI} {collab_version()}")
        return
    if args[:1] and args[0] in HELP:
        print(LITE_USAGE if lite_only else USAGE, end="")
        return
    given = None
    if lite_only and args[:1] == ["join"] and len(args) == 2:
        args = args[1:]
    if lite_only and args and (local.is_invite(args[0]) or args[0].startswith(("https://", "http://"))):
        # `collab-lite LINK` or `collab-lite https://SERVER`: what the server's one-line install runs
        given = args.pop(0)
    elif args[:1] == ["join"] and len(args) == 2 and not local.server_url():
        if not shutil.which("claude") and not installing_claude:
            sys.exit("collab: Claude Code (`claude`) is not installed or not on PATH")
        prepare(args[1])
        finish_claude()
        out(f"\n  {styled('Done.', '1')} Start Claude Code with {styled(local.CLI, '1')} instead of claude.")
        return
    if args[:1] and args[0] in COMMANDS:
        if args[0] != "setup" and not shutil.which("uv"):
            sys.exit("collab: uv is not installed or not on PATH")
        command(args)
        return
    if not shutil.which("claude") and not installing_claude:
        sys.exit("collab: Claude Code (`claude`) is not installed or not on PATH")
    prepare(given)
    if local.lite():
        folder = Path.cwd()
        if not is_project(folder):
            finish_claude()
            out(f"\n  {styled('Done.', '1')} Open a terminal in your project folder and run "
                f"{styled(local.CLI, '1')} there; after that, plain claude works in it too.")
            return
        folder = Path(local.folder_key(folder))
        choose_folder_task(folder)
        if started_task:
            os.chdir(share_code(folder, started_task))
    finish_claude()
    if local.lite():
        welcome()
    if said:
        out(f"\n  {styled('Starting Claude Code…', '2')}\n")
    os.environ["COLLAB_LAUNCHED"] = "1"
    os.environ.pop("COLLAB_TASK", None)
    if started_task:
        os.environ["COLLAB_TASK"] = started_task
    os.execvp("claude", ["claude", *args])


def main_lite() -> None:
    global lite_only
    lite_only = True
    main()


if __name__ == "__main__":
    main()
