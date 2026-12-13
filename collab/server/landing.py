"""The lite server's own pages: a landing page whose centre is the one install line, and a how-to page.

Design pass after unslop by Damir Sokolovsky (@heydamir), CC BY 4.0.
"""

import html

STYLE = """
:root { --bg: #0b0d14; --deep: #07080d; --card: #11141c; --raised: #1a1e28; --line: rgba(238,240,245,.08);
        --fg: #eef0f5; --muted: #a3a9b8; --faint: #7a8296; --accent: #4fb3a9; --ease: cubic-bezier(.22,1,.36,1);
        --mono: ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace; }
* { box-sizing: border-box; }
html { background: var(--bg); }
body { margin: 0; background: var(--bg); color: var(--fg); font: 15px/22px system-ui, -apple-system, "Segoe UI", sans-serif; }
a { color: inherit; }
nav { display: flex; align-items: center; justify-content: space-between; max-width: 1120px; height: 64px; margin: 0 auto; padding: 0 32px; }
.logo { display: flex; align-items: center; gap: 8px; font-size: 16px; font-weight: 500; text-decoration: none; }
.logo .p { font-family: var(--mono); color: var(--accent); }
nav .links { display: flex; gap: 24px; }
nav .links a { color: var(--muted); text-decoration: none; font-size: 14px; transition: color .15s var(--ease); }
nav .links a:hover { color: var(--fg); }
main { max-width: 1120px; margin: 0 auto; padding: 0 32px; }
.hero { padding: 64px 0 48px; text-align: center; animation: rise .4s var(--ease) both; }
@keyframes rise { from { opacity: 0; transform: translateY(8px); } }
h1 { margin: 0 auto 20px; max-width: 16ch; font-size: 64px; line-height: 1.04; font-weight: 500; letter-spacing: -.03em; }
.sub { margin: 0 auto 40px; max-width: 36rem; color: var(--muted); font-size: 19px; line-height: 30px; }
.install { max-width: 680px; margin: 0 auto; text-align: left; }
.term { background: var(--deep); border: 1px solid var(--line); border-radius: 14px; overflow: hidden; }
.term .bar { display: flex; align-items: center; height: 36px; padding: 0 16px; border-bottom: 1px solid var(--line);
             color: var(--faint); font: 12px/16px var(--mono); }
.term .line { display: flex; align-items: center; gap: 12px; padding: 16px 12px 16px 20px; }
.term code { flex: 1; min-width: 0; font: 15px/24px var(--mono); overflow-wrap: anywhere; }
.term code .p { color: var(--accent); margin-right: 12px; user-select: none; }
.copy { flex: none; height: 40px; padding: 0 16px; border: 0; border-radius: 8px; cursor: pointer; font: 500 14px/20px inherit;
        font-family: inherit; color: #0b0d14; background: var(--fg); box-shadow: inset 0 1px 0 rgba(255,255,255,.12);
        transition: background-color .15s var(--ease), transform .15s var(--ease); }
.copy:hover { background: #ffffff; }
.copy:active { transform: scale(.97); }
.copy:focus-visible, a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.hint { margin: 16px 0 0; color: var(--faint); font-size: 14px; line-height: 20px; text-align: center; }
.hint a { color: var(--muted); }
.k { font: 12px/16px var(--mono); padding: 2px 6px; border: 1px solid var(--line); border-bottom-width: 2px; border-radius: 4px;
     background: var(--raised); color: var(--fg); }

/* the product, as it looks: one task's chat */
.preview { margin: 0 auto; max-width: 1056px; border: 1px solid var(--line); border-radius: 16px; overflow: hidden;
           background: var(--card); display: grid; grid-template-columns: 220px 1fr 260px; height: 420px;
           box-shadow: 0 24px 64px rgba(0,0,0,.4); }
.pv-side { background: var(--deep); border-right: 1px solid var(--line); padding: 12px; }
.pv-task { padding: 8px 12px; border-radius: 8px; margin-bottom: 4px; }
.pv-task.on { background: var(--raised); box-shadow: inset 0 1px 0 rgba(255,255,255,.06); }
.pv-task b { display: block; font-weight: 500; font-size: 14px; }
.pv-task span { color: var(--faint); font-size: 12px; line-height: 16px; }
.pv-chat { display: flex; flex-direction: column; min-width: 0; }
.pv-head { height: 48px; display: flex; align-items: center; padding: 0 20px; border-bottom: 1px solid var(--line); font-weight: 500; }
.pv-msgs { flex: 1; padding: 12px 0; overflow: hidden; }
.pv-day { display: flex; align-items: center; gap: 12px; padding: 4px 20px 8px; color: var(--faint); font-size: 12px; }
.pv-day::before, .pv-day::after { content: ''; flex: 1; height: 1px; background: var(--line); }
.pv-msg { display: grid; grid-template-columns: 44px 1fr; gap: 12px; padding: 8px 20px; }
.pv-msg time { color: var(--faint); font: 12px/20px var(--mono); }
.pv-msg b { font-weight: 500; font-size: 13px; }
.pv-msg b.ai { color: var(--accent); }
.pv-msg p { margin: 0; color: var(--muted); font-size: 14px; line-height: 20px; }
.pv-msg p code { font: 12px var(--mono); background: var(--raised); padding: 1px 4px; border-radius: 4px; color: var(--fg); }
.pv-bar { display: flex; gap: 8px; padding: 12px 20px; border-top: 1px solid var(--line); }
.pv-input { flex: 1; height: 36px; border: 1px solid var(--line); border-radius: 8px; background: var(--deep); color: var(--faint);
            font-size: 14px; line-height: 34px; padding: 0 12px; }
.pv-btn { height: 36px; padding: 0 12px; border-radius: 8px; font-size: 14px; line-height: 36px; background: var(--raised);
          border: 1px solid var(--line); }
.pv-ctx { border-left: 1px solid var(--line); padding: 12px 0; }
.pv-ctx h4 { margin: 0 16px 8px; font-size: 13px; font-weight: 500; color: var(--muted); }
.pv-row { padding: 8px 16px; border-top: 1px solid var(--line); }
.pv-row b { display: block; font-weight: 500; font-size: 14px; }
.pv-row span { color: var(--faint); font-size: 12px; line-height: 16px; }
.pv-row span i { font-style: normal; color: var(--muted); }

.facts { display: grid; grid-template-columns: repeat(2, 1fr); gap: 32px 64px; max-width: 880px; margin: 0 auto; padding: 96px 0 128px; }
.fact { display: grid; grid-template-columns: 18px 1fr; gap: 12px; }
.fact svg { width: 18px; height: 18px; margin-top: 2px; fill: none; stroke: var(--faint); stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.fact h3 { margin: 0 0 4px; font-size: 15px; font-weight: 500; }
.fact p { margin: 0; color: var(--muted); font-size: 14px; line-height: 22px; }
footer { max-width: 1120px; margin: 0 auto; padding: 24px 32px 48px; display: flex; justify-content: space-between; gap: 16px;
         flex-wrap: wrap; color: var(--faint); font-size: 13px; line-height: 20px; border-top: 1px solid var(--line); }
footer a { color: var(--muted); text-decoration: none; }

.doc { max-width: 720px; margin: 0 auto; padding: 80px 0 128px; }
.doc h1 { margin: 0 0 12px; max-width: none; font-size: 44px; line-height: 1.08; letter-spacing: -.02em; }
.doc .sub { margin: 0 0 56px; }
.steps { list-style: none; margin: 0; padding: 0; counter-reset: s; }
.steps li { position: relative; padding: 0 0 40px 56px; counter-increment: s; }
.steps li::before { content: counter(s); position: absolute; left: 0; top: 0; width: 32px; height: 32px; border-radius: 8px;
                    display: grid; place-items: center; font: 13px/1 var(--mono); color: var(--muted);
                    background: var(--card); border: 1px solid var(--line); }
.steps li::after { content: ''; position: absolute; left: 16px; top: 40px; bottom: 8px; width: 1px; background: var(--line); }
.steps li:last-child::after { display: none; }
.steps h3 { margin: 4px 0 8px; font-size: 17px; line-height: 24px; font-weight: 500; }
.steps p { margin: 0 0 12px; color: var(--muted); }
.doc .install { margin: 4px 0 12px; max-width: none; }
.doc h2 { margin: 64px 0 16px; font-size: 22px; font-weight: 500; letter-spacing: -.01em; }
.faq details { border-top: 1px solid var(--line); padding: 16px 0; }
.faq details:last-child { border-bottom: 1px solid var(--line); }
.faq summary { cursor: pointer; font-weight: 500; list-style: none; display: flex; justify-content: space-between; }
.faq summary::after { content: '+'; color: var(--faint); font-family: var(--mono); }
.faq details[open] summary::after { content: '−'; }
.faq p { margin: 8px 0 0; color: var(--muted); }

@media (prefers-reduced-motion: reduce) { .hero { animation: none; } }
@media (max-width: 900px) {
  .preview { grid-template-columns: 1fr; height: auto; }
  .pv-side, .pv-ctx { display: none; }
  .facts { grid-template-columns: 1fr; padding: 64px 0 96px; }
}
@media (max-width: 600px) {
  nav, main, footer { padding-left: 16px; padding-right: 16px; }
  .hero { padding: 48px 0 48px; }
  h1 { font-size: 40px; }
  .doc h1 { font-size: 36px; }
  .sub { font-size: 17px; line-height: 26px; }
  .term .line { flex-direction: column; align-items: stretch; }
  .pv-msg:nth-child(2), .pv-msg:nth-child(5) { display: none; }
}
"""

ICON = {
    "share": '<path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"/><path d="m16 6-4-4-4 4"/><path d="M12 2v13"/>',
    "ask": '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
    "repo": '<path d="M6 3v12"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
}

COPY_SCRIPT = """<script>
for (const b of document.querySelectorAll('.copy')) b.onclick = async () => {
  await navigator.clipboard.writeText(b.parentElement.querySelector('code').dataset.cmd);
  b.textContent = 'Copied';
  setTimeout(() => { b.textContent = 'Copy'; }, 1600);
};
</script>"""


def shell(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>{STYLE}</style></head>
<body>
<nav><a class="logo" href="/"><span class="p">$</span>collab</a>
  <div class="links"><a href="/how">How it works</a></div></nav>
{body}
<footer><span>collab, shared Claude Code for small teams</span><a href="/how">How it works</a></footer>
{COPY_SCRIPT}
</body></html>"""


def install_box(command: str) -> str:
    c = html.escape(command)
    return f"""<div class="install"><div class="term">
  <div class="bar">your project folder</div>
  <div class="line"><code data-cmd="{c}"><span class="p">$</span>{c}</code><button class="copy" type="button">Copy</button></div>
</div></div>"""


def fact(icon: str, title: str, text: str) -> str:
    return (f'<div class="fact"><svg viewBox="0 0 24 24">{ICON[icon]}</svg>'
            f"<div><h3>{title}</h3><p>{text}</p></div></div>")


PREVIEW = """<div class="preview" aria-hidden="true">
  <div class="pv-side">
    <div class="pv-task on"><b>Refund flow</b><span>3 members · 14:12</span></div>
    <div class="pv-task"><b>Billing export</b><span>2 members · 11:40</span></div>
    <div class="pv-task"><b>Onboarding emails</b><span>2 members · Mon</span></div>
  </div>
  <div class="pv-chat">
    <div class="pv-head">Refund flow</div>
    <div class="pv-msgs">
      <div class="pv-day">Today</div>
      <div class="pv-msg"><time>13:58</time><div><b>Ben</b><p>Partial refunds are in on my side, tests pass</p></div></div>
      <div class="pv-msg"><time>14:05</time><div><b>You</b><p>Does Ben's change handle refunds on cancelled orders?</p></div></div>
      <div class="pv-msg"><time>14:06</time><div><b class="ai">Your AI</b><p>Yes. In <code>refunds/partial.py</code> Ben's context
        skips cancelled orders and returns 409. Maya's context still calls the old endpoint in <code>checkout.ts</code>.</p></div></div>
      <div class="pv-msg"><time>14:12</time><div><b>Maya</b><p>Switching checkout to the new endpoint now</p></div></div>
    </div>
    <div class="pv-bar"><div class="pv-input">Message</div><div class="pv-btn">Send</div><div class="pv-btn">Ask AI</div></div>
  </div>
  <div class="pv-ctx">
    <h4>Contexts</h4>
    <div class="pv-row"><b>Partial refunds</b><span>By Ben, in <i>acme/shop</i></span></div>
    <div class="pv-row"><b>Checkout endpoint</b><span>By Maya, in <i>acme/shop</i></span></div>
    <div class="pv-row"><b>Refund emails</b><span>By you, in <i>acme/mailer</i></span></div>
  </div>
</div>"""


def landing(command: str) -> str:
    return shell("collab", f"""<main>
<section class="hero">
  <h1>Your team's Claude Code, shared as you work</h1>
  <p class="sub">Each teammate's Claude Code conversations on a task, end-to-end encrypted, with a chat beside them
  and a Claude that has read them all.</p>
  {install_box(command)}
  <p class="hint">Mac or Linux. Paste it in a terminal in your project folder · <a href="/how">How it works</a></p>
</section>
{PREVIEW}
<section class="facts">
  {fact("share", "Use claude as usual", "Each conversation linked to a task becomes one of its contexts, and the team sees it as it goes")}
  {fact("ask", "Ask AI", "A fresh Claude on your machine reads every context in the task and answers what was done, decided or built")}
  {fact("repo", "One private repository", "collab can make the folder a private GitHub repository, push new commits, and give teammates access when they join")}
  {fact("lock", "End-to-end encrypted", "Conversations and chat are encrypted on your laptop, so the server stores only what it cannot read")}
</section>
</main>""")


def how(command: str) -> str:
    return shell("How collab works", f"""<main><section class="doc">
<h1>How it works</h1>
<p class="sub">From nothing to a shared task in a few minutes. You need a Mac or Linux laptop and a Claude account.</p>
<ol class="steps">
  <li><h3>Paste the line in your project folder</h3>
    <p>Open a terminal in the folder you work in and paste:</p>
    {install_box(command)}
    <p>It installs what is missing: uv, Claude Code, the GitHub CLI and collab. Pasting it again later upgrades collab.</p></li>
  <li><h3>Name yourself and your task</h3>
    <p>collab asks for your name, which teammates see, and what you are working on. That becomes the task.</p></li>
  <li><h3>Put the code on GitHub, if you want</h3>
    <p>Say yes and collab signs you in to GitHub, makes the folder a private repository with a <span class="k">.gitignore</span>
    that leaves out secrets such as <span class="k">.env</span> and keys, and pushes it. From then on new commits are pushed for you. Uncommitted changes never are.</p></li>
  <li><h3>Invite a teammate</h3>
    <p>In the chat, press <b>Invite</b> and send the link yourself. Your teammate pastes it into a terminal the same way.
    The link works once, within 24 hours. They join the task and, if it has a repository, get access and a copy of the code.</p></li>
  <li><h3>Work with <span class="k">claude</span> as usual</h3>
    <p>Claude Code opens in the folder, already part of the task. After your first message the conversation becomes a
    context of the task. Name it with <span class="k">/rename</span> in Claude Code, or from its popup in the chat.</p></li>
  <li><h3>More tasks, with their specs</h3>
    <p>In the app, the <b>+ New task</b> button makes another task. Give it a GitHub repository and attach documents
    such as a functional spec as text or Markdown. Ask AI reads both.</p></li>
  <li><h3>Chat and ask</h3>
    <p>The chat page shows the task's messages and contexts. Click a context to see what it shared. Press <b>Ask AI</b>
    to have a fresh Claude answer from all the contexts in the task.</p></li>
</ol>
<h2>Questions</h2>
<div class="faq">
  <details><summary>What exactly is shared</summary>
    <p>A condensed copy of each linked conversation, meaning your prompts, Claude's answers, one line per tool call and errors,
    and the pushed commit of the branch it works on. Uncommitted or unpushed code is not shared.</p></details>
  <details><summary>Who can read it</summary>
    <p>Only the members of the task. Everything is encrypted on your laptop before it is sent, and the server stores data it cannot read.</p></details>
  <details><summary>Does a slash command like /resume start a context</summary>
    <p>No. A conversation becomes a context only after a real message. Reopening Claude Code in the same project shows as the same context.</p></details>
  <details><summary>Can I stop sharing for a while</summary>
    <p>Yes. Ask Claude to pause sharing for the conversation, and to resume it later.</p></details>
</div>
</section></main>""")
