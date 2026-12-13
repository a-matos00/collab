"""The lite server's own pages: a landing page whose centre is the one install line, and a how-to page."""

import html

STYLE = """
:root { --bg: #0b0b10; --fg: #f1f1f4; --muted: #9a9aa8; --faint: #6a6a78; --line: rgba(255,255,255,.09);
        --card: rgba(255,255,255,.035); --a1: #7c6cff; --a2: #22d3ee; --a3: #f472b6; --ok: #4ade80; }
* { box-sizing: border-box; }
html { background: var(--bg); }
body { margin: 0; color: var(--fg); font: 16px/1.6 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
       background: var(--bg); min-height: 100vh; overflow-x: hidden; }
a { color: inherit; }
.glow { position: fixed; inset: -20vh -20vw auto; height: 90vh; pointer-events: none; z-index: 0;
        background: radial-gradient(40vw 30vh at 30% 40%, rgba(124,108,255,.28), transparent 70%),
                    radial-gradient(35vw 28vh at 70% 35%, rgba(34,211,238,.18), transparent 70%),
                    radial-gradient(30vw 25vh at 50% 70%, rgba(244,114,182,.12), transparent 70%);
        filter: blur(20px); animation: drift 18s ease-in-out infinite alternate; }
@keyframes drift { to { transform: translate3d(2vw, 3vh, 0) scale(1.05); } }
.grid { position: fixed; inset: 0; pointer-events: none; z-index: 0; opacity: .5;
        background-image: linear-gradient(var(--line) 1px, transparent 1px), linear-gradient(90deg, var(--line) 1px, transparent 1px);
        background-size: 56px 56px; mask-image: radial-gradient(ellipse at 50% 30%, #000 20%, transparent 70%);
        -webkit-mask-image: radial-gradient(ellipse at 50% 30%, #000 20%, transparent 70%); }
nav, main, footer { position: relative; z-index: 1; }
nav { display: flex; align-items: center; justify-content: space-between; max-width: 1080px; margin: 0 auto; padding: 20px 24px; }
.logo { display: flex; align-items: center; gap: 10px; font-weight: 600; letter-spacing: -.01em; text-decoration: none; }
.mark { width: 22px; height: 22px; border-radius: 7px; background: conic-gradient(from 200deg, var(--a1), var(--a2), var(--a3), var(--a1)); }
nav .links a { color: var(--muted); text-decoration: none; margin-left: 24px; font-size: 14px; }
nav .links a:hover { color: var(--fg); }
main { max-width: 1080px; margin: 0 auto; padding: 0 24px; }
.hero { text-align: center; padding: 12vh 0 64px; }
.eyebrow { display: inline-flex; align-items: center; gap: 8px; padding: 4px 12px; border: 1px solid var(--line);
           border-radius: 999px; color: var(--muted); font-size: 13px; background: var(--card); }
.eyebrow i { width: 6px; height: 6px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 12px var(--ok); }
h1 { font-size: clamp(36px, 6.4vw, 72px); line-height: 1.04; letter-spacing: -.035em; margin: 24px auto 20px; max-width: 14ch; }
h1 span { background: linear-gradient(90deg, var(--a1), var(--a2) 50%, var(--a3)); -webkit-background-clip: text;
          background-clip: text; color: transparent; }
.sub { color: var(--muted); font-size: clamp(16px, 2vw, 19px); max-width: 58ch; margin: 0 auto 48px; }
.install { max-width: 720px; margin: 0 auto; }
.frame { position: relative; padding: 1px; border-radius: 16px;
         background: linear-gradient(120deg, var(--a1), var(--a2), var(--a3), var(--a1)); background-size: 300% 300%;
         animation: flow 8s linear infinite; box-shadow: 0 30px 120px -30px rgba(124,108,255,.55); }
@keyframes flow { to { background-position: 300% 0; } }
.term { border-radius: 15px; background: #0e0e15; overflow: hidden; text-align: left; }
.bar { display: flex; align-items: center; gap: 6px; padding: 12px 16px; border-bottom: 1px solid var(--line); }
.bar i { width: 10px; height: 10px; border-radius: 50%; background: #2a2a35; }
.bar span { margin-left: auto; color: var(--faint); font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; }
.line { display: flex; align-items: center; gap: 12px; padding: 20px 16px 20px 20px; }
.line code { flex: 1; min-width: 0; font: 15px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace; overflow-wrap: anywhere;
             user-select: all; }
.line code b { color: var(--a2); font-weight: 400; user-select: none; margin-right: 10px; }
.copy { flex: none; height: 40px; padding: 0 18px; border: 0; border-radius: 10px; cursor: pointer; font: 600 14px inherit;
        font-family: inherit; color: #0b0b10; background: linear-gradient(90deg, #fff, #dcdcff); transition: transform .15s; }
.copy:hover { transform: translateY(-1px); }
.copy.done { background: var(--ok); }
.hint { color: var(--faint); font-size: 14px; margin-top: 16px; }
.hint a { color: var(--muted); }
.features { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 16px; padding: 48px 0 96px; }
.card { border: 1px solid var(--line); border-radius: 16px; padding: 24px; background: var(--card); backdrop-filter: blur(6px); }
.card .ic { width: 36px; height: 36px; border-radius: 10px; display: grid; place-items: center; margin-bottom: 16px;
            background: rgba(124,108,255,.14); color: #b9b0ff; }
.card .ic svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.card h3 { margin: 0 0 6px; font-size: 16px; letter-spacing: -.01em; }
.card p { margin: 0; color: var(--muted); font-size: 14px; }
footer { max-width: 1080px; margin: 0 auto; padding: 32px 24px 48px; color: var(--faint); font-size: 13px;
         border-top: 1px solid var(--line); display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
footer a { color: var(--muted); text-decoration: none; }
.doc { max-width: 760px; margin: 0 auto; padding: 8vh 0 80px; }
.doc h1 { text-align: left; margin: 0 0 12px; max-width: none; font-size: clamp(32px, 5vw, 52px); }
.doc .sub { margin: 0 0 48px; text-align: left; }
.steps { list-style: none; padding: 0; margin: 0; counter-reset: s; }
.steps li { position: relative; padding: 0 0 40px 64px; counter-increment: s; }
.steps li::before { content: counter(s); position: absolute; left: 0; top: 0; width: 40px; height: 40px; border-radius: 12px;
                    display: grid; place-items: center; font-weight: 600; background: var(--card); border: 1px solid var(--line); }
.steps li::after { content: ''; position: absolute; left: 20px; top: 48px; bottom: 8px; width: 1px; background: var(--line); }
.steps li:last-child::after { display: none; }
.steps h3 { margin: 6px 0 6px; font-size: 18px; letter-spacing: -.01em; }
.steps p, .faq p { margin: 0 0 8px; color: var(--muted); }
.k { font: 13px ui-monospace, SFMono-Regular, Menlo, monospace; background: rgba(255,255,255,.07); border: 1px solid var(--line);
     border-radius: 6px; padding: 1px 6px; color: var(--fg); }
.doc h2 { margin: 56px 0 16px; font-size: 24px; letter-spacing: -.02em; }
.faq details { border: 1px solid var(--line); border-radius: 12px; padding: 14px 18px; margin-bottom: 10px; background: var(--card); }
.faq summary { cursor: pointer; font-weight: 500; }
.faq details[open] summary { margin-bottom: 8px; }
.doc .install { margin: 0; max-width: none; }
@media (prefers-reduced-motion: reduce) { .glow, .frame { animation: none; } }
@media (max-width: 560px) { .line { flex-direction: column; align-items: stretch; } nav .links a { margin-left: 16px; } }
"""

ICON = {
    "share": '<path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"/><path d="m16 6-4-4-4 4"/><path d="M12 2v13"/>',
    "ask": '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    "repo": '<path d="M6 3v12"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
}

COPY_SCRIPT = """<script>
for (const b of document.querySelectorAll('.copy')) b.onclick = async () => {
  await navigator.clipboard.writeText(b.parentElement.querySelector('code').dataset.cmd);
  b.textContent = 'Copied'; b.classList.add('done');
  setTimeout(() => { b.textContent = 'Copy'; b.classList.remove('done'); }, 1800);
};
</script>"""


def shell(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>{STYLE}</style></head>
<body><div class="glow"></div><div class="grid"></div>
<nav><a class="logo" href="/"><span class="mark"></span>collab</a>
  <div class="links"><a href="/how">How it works</a></div></nav>
{body}
<footer><span>collab: shared Claude Code for small teams</span><span><a href="/how">How it works</a></span></footer>
{COPY_SCRIPT}
</body></html>"""


def install_box(command: str) -> str:
    c = html.escape(command)
    return f"""<div class="install"><div class="frame"><div class="term">
  <div class="bar"><i></i><i></i><i></i><span>terminal · your project folder</span></div>
  <div class="line"><code data-cmd="{c}"><b>$</b>{c}</code><button class="copy" type="button">Copy</button></div>
</div></div></div>"""


def card(icon: str, title: str, text: str) -> str:
    return (f'<div class="card"><div class="ic"><svg viewBox="0 0 24 24">{ICON[icon]}</svg></div>'
            f"<h3>{title}</h3><p>{text}</p></div>")


def landing(command: str) -> str:
    return shell("collab", f"""<main>
<section class="hero">
  <span class="eyebrow"><i></i>For teams building with Claude Code</span>
  <h1>Your team's Claude Code, <span>in one room.</span></h1>
  <p class="sub">Every Claude Code conversation on a task is shared with your teammates, end-to-end encrypted.
  Chat beside the work, ask what anyone built, and keep the code in one private repository.</p>
  {install_box(command)}
  <p class="hint">Mac or Linux. Open a terminal in your project folder, paste, press Enter. · <a href="/how">How it works</a></p>
</section>
<section class="features">
  {card("share", "Contexts, shared as you work", "Use <b>claude</b> as you always do. Each conversation linked to a task is shared with the team as it goes.")}
  {card("ask", "Ask AI", "A fresh Claude on your machine reads every context in the task and answers what was done, decided or built.")}
  {card("repo", "One private repo", "collab can put your folder in a private GitHub repository, push new commits, and give teammates access when they join.")}
  {card("lock", "End-to-end encrypted", "Conversations and chat are encrypted on your laptop. The server only stores what it cannot read.")}
</section>
</main>""")


def how(command: str) -> str:
    return shell("How collab works", f"""<main><section class="doc">
<h1>How it works</h1>
<p class="sub">From nothing to a shared task in about two minutes. You need a Mac or Linux laptop and a Claude account.</p>
<ol class="steps">
  <li><h3>Paste the line in your project folder</h3>
    <p>Open a terminal in the folder you work in and paste:</p>
    {install_box(command)}
    <p style="margin-top:12px">It installs what is missing: uv, Claude Code, the GitHub CLI and collab. Pasting it again later upgrades collab.</p></li>
  <li><h3>Name yourself and your task</h3>
    <p>collab asks for your name, which teammates see, and what you are working on. That becomes the task.</p></li>
  <li><h3>Put the code on GitHub (optional)</h3>
    <p>Say yes and collab signs you in to GitHub, makes the folder a <b>private</b> repository with a <span class="k">.gitignore</span>
    that leaves out secrets such as <span class="k">.env</span> and keys, and pushes it. From then on new commits are pushed for you; uncommitted changes never are.</p></li>
  <li><h3>Invite a teammate</h3>
    <p>In the chat, press <b>Invite</b> and send the link yourself. Your teammate pastes it into a terminal the same way.
    The link works once, within 24 hours. They join the task and, if it has a repository, get access and a copy of the code.</p></li>
  <li><h3>Work with <span class="k">claude</span> as usual</h3>
    <p>Claude Code opens in the folder, already part of the task. After your first message, the conversation becomes a
    <b>context</b> of the task. Name it with <span class="k">/rename</span> in Claude Code, or from its popup in the chat.</p></li>
  <li><h3>Chat and ask</h3>
    <p>The chat page lists the task's messages and contexts. Click a context to see what it shared. Press <b>Ask AI</b>
    to have a fresh Claude answer from all the contexts in the task.</p></li>
</ol>
<h2>Questions</h2>
<div class="faq">
  <details><summary>What exactly is shared?</summary>
    <p>A condensed copy of each linked conversation (your prompts, Claude's answers, one line per tool call, errors) and the
    pushed commit of the branch it works on. Uncommitted or unpushed code is not shared.</p></details>
  <details><summary>Who can read it?</summary>
    <p>Only the members of the task. Everything is encrypted on your laptop before it is sent; the server stores data it cannot read.</p></details>
  <details><summary>Does a slash command like /resume start a context?</summary>
    <p>No. A conversation becomes a context only after a real message. Reopening Claude Code in the same project shows as the same context.</p></details>
  <details><summary>Can I stop sharing for a while?</summary>
    <p>Yes. Ask Claude to pause sharing for the conversation, and to resume it later.</p></details>
</div>
</section></main>""")
