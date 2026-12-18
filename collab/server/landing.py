"""The lite server's own pages: a landing page with the hook, three animated points and the app as it looks, and a how-to page.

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
h1 { margin: 0 auto 40px; max-width: 18ch; font-size: 58px; line-height: 1.04; font-weight: 500; letter-spacing: -.03em; }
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

/* the product as it looks today: the app's own layout and colours, one task open with its brief, chat and people */
.preview { --a-sunken: #07080d; --a-bg: #0b0d14; --a-panel: #11141c; --a-raised: #1a1e28; --a-line: rgba(238,240,245,.08);
           --a-line2: rgba(238,240,245,.14); --a-text: #eef0f5; --a-muted: #a3a9b8; --a-faint: #7a8296; --a-hi: #74cdc3;
           --a-soft: rgba(79,179,169,.12); --a-acc-line: rgba(79,179,169,.45);
           --ana: #7fb0e8; --ben: #e58f86; --maya: #8cc7a1;
           margin: 0 auto; max-width: 1120px; border: 1px solid var(--a-line2); border-radius: 14px; overflow: hidden; text-align: left;
           background: var(--a-bg); color: var(--a-text); font-size: 13px; line-height: 19px; box-shadow: 0 24px 64px rgba(0,0,0,.45); }
.preview svg { width: 14px; height: 14px; flex: none; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.pv-top { display: flex; align-items: center; gap: 12px; height: 44px; padding: 0 20px; background: var(--a-sunken); border-bottom: 1px solid var(--a-line); }
.pv-top b { font-weight: 500; font-size: 14px; } .pv-top b i { font: 500 14px var(--mono); font-style: normal; color: var(--accent); margin-right: 8px; }
.pv-top .me { margin-left: auto; display: flex; align-items: center; gap: 8px; color: var(--a-muted); font-size: 12px; }
.pv-bell { position: relative; display: grid; place-items: center; width: 26px; height: 26px; color: var(--a-muted); }
.pv-bell em { position: absolute; top: -2px; right: -4px; min-width: 14px; height: 14px; padding: 0 3px; border-radius: 7px; background: var(--accent);
              color: var(--a-sunken); font: 600 10px/14px var(--sans); font-style: normal; text-align: center; }
.av { --hue: var(--a-muted); position: relative; display: inline-grid; place-items: center; flex: none; width: 28px; height: 28px; border-radius: 50%;
      background: color-mix(in srgb, var(--hue) 16%, var(--a-panel)); color: var(--hue); font-size: 10px; font-weight: 600; }
.av.sm { width: 22px; height: 22px; font-size: 9px; }
.av.ag { border-radius: 7px; font: 600 12px/1 var(--mono); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--hue) 35%, transparent); }
.av.ag.sm { border-radius: 6px; font-size: 11px; }
.av.work::after { content: ''; position: absolute; inset: -3px; border-radius: 8px; border: 1.5px solid var(--accent); animation: pv-ring 2.4s cubic-bezier(.22,1,.36,1) infinite; }
.h-ana { --hue: var(--ana); } .h-ben { --hue: var(--ben); } .h-maya { --hue: var(--maya); }
.pv-live { position: relative; display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--accent); flex: none; }
.pv-live::after { content: ''; position: absolute; inset: -3px; border-radius: 50%; border: 1.5px solid var(--accent); animation: pv-ring 2.4s cubic-bezier(.22,1,.36,1) infinite; }
@keyframes pv-ring { 0% { opacity: .9; transform: scale(.6); } 70%, 100% { opacity: 0; transform: scale(1.6); } }
.pv-grid { display: grid; grid-template-columns: 232px minmax(0, 1fr) 248px; grid-template-rows: 576px; }
.pv-list { background: var(--a-sunken); border-right: 1px solid var(--a-line); padding: 12px 8px; }
.pv-new { display: flex; align-items: center; gap: 8px; height: 32px; padding: 0 8px 0 12px; margin-bottom: 12px; background: var(--a-panel);
          border: 1px solid var(--a-line); border-radius: 8px; color: var(--a-muted); }
.pv-new > span:not(.pv-kbd) { flex: 1; }
.pv-kbd { font: 10px/14px var(--mono); padding: 0 4px; border: 1px solid var(--a-line2); border-bottom-width: 2px; border-radius: 4px; color: var(--a-muted); }
.pv-pair { position: relative; padding: 7px 12px; border-radius: 8px; margin-bottom: 2px; }
.pv-pair.on { background: var(--a-raised); }
.pv-pair.unread::before { content: ''; position: absolute; left: 0; top: 9px; bottom: 9px; width: 2px; border-radius: 1px; background: var(--accent); }
.pv-pair .t { display: flex; align-items: center; gap: 8px; color: var(--a-muted); }
.pv-pair.on .t, .pv-pair.unread .t { color: var(--a-text); } .pv-pair.unread .t { font-weight: 500; }
.pv-pair .t span:first-child { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pv-pair time { font-size: 11px; color: var(--a-faint); font-variant-numeric: tabular-nums; font-weight: 400; }
.pv-pair .s { display: flex; align-items: center; gap: 8px; margin-top: 2px; font-size: 12px; line-height: 17px; color: var(--a-faint); }
.pv-pair .s span:first-child { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pv-pair.unread .s span:first-child { color: var(--a-muted); }
.pv-badge { min-width: 16px; height: 16px; padding: 0 4px; border-radius: 8px; background: var(--accent); color: var(--a-sunken); font-size: 10px; font-weight: 600; line-height: 16px; text-align: center; }
.pv-view { display: grid; grid-template-rows: auto auto minmax(0, 1fr) auto; min-width: 0; min-height: 0; overflow: hidden; }
.pv-head { display: flex; align-items: center; gap: 12px; padding: 10px 24px; border-bottom: 1px solid var(--a-line); }
.pv-head .ti { flex: 1; min-width: 0; } .pv-head b { display: block; font-weight: 500; font-size: 15px; line-height: 21px; }
.pv-head small { display: flex; align-items: center; gap: 6px; font-size: 11px; line-height: 15px; color: var(--a-faint); }
.pv-head small .on { color: var(--a-hi); }
.pv-stack { display: flex; } .pv-stack .av { box-shadow: 0 0 0 2px var(--a-bg); } .pv-stack .av + .av { margin-left: -3px; }
.pv-btn { display: inline-flex; align-items: center; gap: 6px; height: 28px; padding: 0 10px; border-radius: 8px; background: var(--a-raised);
          border: 1px solid var(--a-line); font-size: 12px; white-space: nowrap; }
.pv-info { display: grid; gap: 8px; padding: 10px 24px 12px; border-bottom: 1px solid var(--a-line); font-size: 12px; }
.pv-info p { margin: 0; color: var(--a-muted); line-height: 18px; }
.pv-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.pv-chip { display: inline-flex; align-items: center; gap: 6px; height: 24px; padding: 0 8px; border: 1px solid var(--a-line); border-radius: 6px;
           background: var(--a-panel); color: var(--a-text); font-size: 11px; }
.pv-chip svg { width: 12px; height: 12px; color: var(--a-faint); } .pv-chip i { font-style: normal; color: var(--a-faint); }
.pv-chip.add { background: none; border-style: dashed; color: var(--a-muted); }
.pv-chat { padding: 4px 0; overflow: hidden; }
.pv-day { display: flex; align-items: center; gap: 12px; padding: 12px 24px 0; color: var(--a-faint); font-size: 11px; }
.pv-day::before, .pv-day::after { content: ''; flex: 1; height: 1px; background: var(--a-line); }
.pv-msg { display: grid; grid-template-columns: 28px minmax(0, 1fr); column-gap: 12px; padding: 0 24px; margin-top: 12px; }
.pv-msg .n { display: flex; align-items: baseline; gap: 8px; line-height: 18px; }
.pv-msg .n b { color: var(--hue); font-weight: 500; }
.pv-msg .n time { color: var(--a-faint); font-size: 11px; font-variant-numeric: tabular-nums; }
.pv-tag { display: inline-flex; align-items: center; height: 16px; padding: 0 6px; border-radius: 8px; background: var(--a-soft); color: var(--a-hi);
          font-size: 10px; font-weight: 500; align-self: center; }
.pv-msg p { margin: 2px 0 0; line-height: 20px; }
.pv-msg code { font: 12px var(--mono); background: var(--a-raised); padding: 0 4px; border-radius: 4px; }
.pv-answer { margin-top: 6px; padding: 10px 14px; background: var(--a-panel); border: 1px solid var(--a-line); border-radius: 12px; }
.pv-answer p { margin: 0; }
.pv-think { display: grid; grid-template-columns: 28px minmax(0, 1fr); column-gap: 12px; align-items: center; padding: 0 24px; margin-top: 14px; }
.pv-think div { display: flex; align-items: center; gap: 8px; min-width: 0; color: var(--a-muted); font-size: 12px; }
.pv-think span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .pv-think span b { font-weight: 500; color: var(--a-text); }
.pv-think time { color: var(--a-faint); font-variant-numeric: tabular-nums; }
.pv-typing { display: inline-flex; gap: 3px; flex: none; }
.pv-typing i { width: 4px; height: 4px; border-radius: 50%; background: var(--accent); animation: blink 1.2s infinite; }
.pv-typing i:nth-child(2) { animation-delay: .2s; } .pv-typing i:nth-child(3) { animation-delay: .4s; }
@keyframes blink { 0%, 80%, 100% { opacity: .2; } 40% { opacity: 1; } }
.pv-bar { padding: 8px 24px 16px; }
.pv-composer { background: var(--a-panel); border: 1px solid var(--a-line2); border-radius: 14px; }
.pv-composer .ph { padding: 10px 14px 2px; color: var(--a-faint); }
.pv-row { display: flex; align-items: center; gap: 8px; padding: 4px 8px 8px; }
.pv-modes { display: inline-flex; gap: 2px; padding: 2px; background: var(--a-sunken); border: 1px solid var(--a-line); border-radius: 9px; }
.pv-modes span { height: 22px; padding: 0 9px; border-radius: 7px; font-size: 11px; line-height: 22px; color: var(--a-muted); }
.pv-modes .on { background: var(--a-raised); color: var(--a-text); }
.pv-hint { flex: 1; text-align: right; font-size: 11px; color: var(--a-faint); white-space: nowrap; overflow: hidden; }
.pv-send { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 8px; background: var(--a-raised); color: var(--a-faint); }
.pv-side { background: var(--a-sunken); border-left: 1px solid var(--a-line); padding: 16px 12px; }
.pv-side h4 { margin: 0; padding: 0 8px 8px; font-size: 12px; font-weight: 400; color: var(--a-muted); }
.pv-person { padding: 2px 0 8px; }
.pv-person > div { display: flex; align-items: center; gap: 10px; min-height: 32px; padding: 0 8px; font-weight: 500; }
.pv-agents { margin-left: 21px; padding-left: 8px; border-left: 1px solid var(--a-line); }
.pv-agent { display: grid; grid-template-columns: 22px minmax(0, 1fr); align-items: center; column-gap: 10px; padding: 5px 8px; }
.pv-agent div span { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pv-agent small { display: block; font-size: 11px; line-height: 15px; color: var(--a-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pv-agent small.on { color: var(--a-hi); }
.pv-invite { margin-top: 8px; padding: 12px; border: 1px dashed var(--a-line2); border-radius: 12px; }
.pv-invite .pv-btn { justify-content: center; width: 100%; }
@media (prefers-reduced-motion: reduce) { .av.work::after, .pv-live::after { display: none; } }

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

/* three points, each a small looping scene; one row */
.feats { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; max-width: 1056px; margin: 0 auto; padding: 40px 0 0; }
.feat { background: var(--card); border: 1px solid var(--line); border-radius: 16px; overflow: hidden; }
.feat svg { display: block; width: 100%; height: auto; background: var(--deep); border-bottom: 1px solid var(--line); }
.feat h3 { margin: 0; padding: 20px 24px 24px; font-size: 16px; line-height: 24px; font-weight: 500; }
.feat svg text { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
.feat svg .mono { font-family: var(--mono); }
.feat * { transform-box: fill-box; }
.loop { animation-duration: 6s; animation-iteration-count: infinite; animation-timing-function: var(--ease); }
/* 1: Maya stays focused while her context answers your question */
.f1 .type { transform-origin: left center; animation-name: type; }
@keyframes type { 0% { transform: scaleX(0); } 12%, 100% { transform: scaleX(1); } }
.f1 .ask { animation-name: ask; }
@keyframes ask { 0%, 14% { opacity: 0; transform: translateY(6px); } 20%, 92% { opacity: 1; transform: none; } 100% { opacity: 0; } }
.f1 .pkt { animation-name: pkt; animation-timing-function: linear; }
@keyframes pkt { 0%, 24% { opacity: 0; transform: translateX(0); } 27% { opacity: 1; } 46% { opacity: 1; transform: translateX(48px); }
                 49%, 100% { opacity: 0; transform: translateX(48px); } }
.f1 .ans { animation-name: ans; }
@keyframes ans { 0%, 50% { opacity: 0; transform: translateY(6px) scale(.96); } 56%, 92% { opacity: 1; transform: none; } 100% { opacity: 0; } }
.f1 .zz { animation: zz 2.4s ease-in-out infinite; }
@keyframes zz { 0%, 100% { opacity: .35; transform: translateY(0); } 50% { opacity: 1; transform: translateY(-3px); } }
/* 2: three people feed one task until it is done */
.f2 .flow { stroke-dasharray: 3 7; animation: flow 1s linear infinite; }
@keyframes flow { to { stroke-dashoffset: -10; } }
.f2 .ring { stroke-dasharray: 189; transform: rotate(-90deg); transform-origin: center; animation-name: ring; }
@keyframes ring { 0% { stroke-dashoffset: 189; opacity: 1; } 70%, 92% { stroke-dashoffset: 0; opacity: 1; } 100% { stroke-dashoffset: 0; opacity: 0; } }
.f2 .done { animation-name: done; }
@keyframes done { 0%, 70% { opacity: 0; transform: scale(.5); } 76%, 92% { opacity: 1; transform: scale(1); } 100% { opacity: 0; } }
.f2 .todo { animation-name: todo; }
@keyframes todo { 0%, 66% { opacity: 1; } 72%, 96% { opacity: 0; } 100% { opacity: 1; } }
.f2 .ping { transform-origin: center; animation-name: ping; animation-duration: 2s; animation-timing-function: ease-out; }
@keyframes ping { 0% { opacity: .7; transform: scale(1); } 100% { opacity: 0; transform: scale(1.7); } }
.f2 .p2 { animation-delay: .66s; } .f2 .p3 { animation-delay: 1.33s; }
/* 3: plain text is locked on the laptop, and only the locked form travels */
.f3 .plain { animation-name: plain; }
@keyframes plain { 0%, 28% { opacity: 1; } 32%, 96% { opacity: 0; } 100% { opacity: 1; } }
.f3 .cipher { animation-name: cipher; }
@keyframes cipher { 0%, 28% { opacity: 0; } 32%, 96% { opacity: 1; } 100% { opacity: 0; } }
.f3 .shackle { animation-name: shackle; }
@keyframes shackle { 0%, 18% { transform: translateY(-5px); } 26%, 94% { transform: none; } 100% { transform: translateY(-5px); } }
.f3 .lockbody { animation-name: lockc; }
@keyframes lockc { 0%, 20% { fill: #1a1e28; } 26%, 94% { fill: #4fb3a9; } 100% { fill: #1a1e28; } }
.f3 .bag { animation-name: bag; animation-timing-function: cubic-bezier(.65,0,.35,1); }
@keyframes bag { 0%, 36% { opacity: 0; transform: translateX(0); } 40% { opacity: 1; } 68% { opacity: 1; transform: translateX(112px); }
                 72%, 100% { opacity: 0; transform: translateX(112px); } }
.f3 .led { animation-name: led; }
@keyframes led { 0%, 68% { fill: #2a2f3a; } 72%, 92% { fill: #4fb3a9; } 100% { fill: #2a2f3a; } }
@media (prefers-reduced-motion: reduce) {
  .feat * { animation: none !important; }
  .f1 .pkt, .f3 .plain, .f3 .bag, .f2 .ring { opacity: 0; }
  .f2 .todo { opacity: 0; }
}
.shown { padding: 96px 0 128px; }

@media (prefers-reduced-motion: reduce) { .hero { animation: none; } }
@media (max-width: 900px) {
  .pv-grid { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto; }
  .pv-hint { display: none; } .pv-row { justify-content: space-between; }
  .pv-msg, .pv-think, .pv-head, .pv-bar, .pv-day { padding-left: 16px; padding-right: 16px; }
  .pv-list, .pv-side, .pv-info { display: none; }
  .shown { padding: 80px 0 96px; }
  .feats { grid-template-columns: none; grid-auto-flow: column; grid-auto-columns: minmax(260px, 80%); overflow-x: auto;
           scroll-snap-type: x mandatory; padding-bottom: 8px; }
  .feat { scroll-snap-align: start; }
}
@media (max-width: 600px) {
  nav, main, footer { padding-left: 16px; padding-right: 16px; }
  .hero { padding: 48px 0 48px; }
  h1 { font-size: 40px; }
  .doc h1 { font-size: 36px; }
  .sub { font-size: 17px; line-height: 26px; }
  .term .line { flex-direction: column; align-items: stretch; }
}
"""

COPY_SCRIPT = """<script>
for (const b of document.querySelectorAll('.copy')) b.onclick = async () => {
  const code = b.parentElement.querySelector('code');
  try {
    await navigator.clipboard.writeText(code.dataset.cmd);
    b.textContent = 'Copied';
  } catch {  // no clipboard access (an older browser, or a certificate the browser does not trust): select it instead
    const range = document.createRange();
    range.selectNodeContents(code.querySelector('.c'));
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    b.textContent = 'Selected';
  }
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
  <div class="line"><code data-cmd="{c}"><span class="p">$</span><span class="c">{c}</span></code><button class="copy" type="button">Copy</button></div>
</div></div>"""


PREVIEW = """<div class="preview" aria-hidden="true">
  <div class="pv-top"><b><i>&rsaquo;</i>collab</b>
    <span class="me"><span class="pv-bell"><svg viewBox="0 0 24 24"><path d="M10.3 21a2 2 0 0 0 3.4 0"/><path d="M3.3 15.3A1 1 0 0 0 4 17h16a1 1 0 0 0 .7-1.7C19.4 14 18 12.5 18 8A6 6 0 0 0 6 8c0 4.5-1.4 6-2.7 7.3"/></svg><em>1</em></span>
      <span class="av sm h-ana">AN</span>Ana</span></div>
  <div class="pv-grid">
    <div class="pv-list">
      <div class="pv-new"><svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg><span>New task</span><span class="pv-kbd">N</span></div>
      <div class="pv-pair on"><div class="t"><span>Refund flow</span><time>14:13</time></div>
        <div class="s"><span>Ana's AI: Yes. In refunds/partial.py…</span><i class="pv-live"></i></div></div>
      <div class="pv-pair unread"><div class="t"><span>Billing export</span><time>13:40</time></div>
        <div class="s"><span>Ben: CSV export is up on staging</span><span class="pv-badge">2</span></div></div>
      <div class="pv-pair"><div class="t"><span>Onboarding emails</span><time>Wed</time></div>
        <div class="s"><span>Maya: The copy is in the doc</span></div></div>
    </div>
    <div class="pv-view">
      <div class="pv-head"><div class="ti"><b>Refund flow</b><small>3 people · <span class="on">Ben's agent is working</span></small></div>
        <span class="pv-stack"><span class="av sm h-ana">AN</span><span class="av sm h-ben">BE</span><span class="av sm h-maya">MA</span></span>
        <span class="pv-btn">Invite</span></div>
      <div class="pv-info">
        <p>Let support refund part of an order from the admin panel, and email the customer.</p>
        <div class="pv-chips"><span class="pv-chip"><svg viewBox="0 0 24 24"><path d="M6 3v12"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/></svg>acme/shop</span><span class="pv-chip"><svg viewBox="0 0 24 24"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>refund-spec.pdf<i>84 KB</i></span>
          <span class="pv-chip"><svg viewBox="0 0 24 24"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>api-notes.md<i>6 KB</i></span><span class="pv-chip add">+ Add</span></div>
      </div>
      <div class="pv-chat">
        <div class="pv-day">Today</div>
        <div class="pv-msg h-ben"><span class="av h-ben">BE</span><div><div class="n"><b>Ben</b><time>13:58</time></div>
          <p>Partial refunds are in on my side, tests pass</p></div></div>
        <div class="pv-msg h-ana"><span class="av h-ana">AN</span><div><div class="n"><b>Ana</b><time>14:05</time><span class="pv-tag">Ask AI</span></div>
          <p>Does Ben's change handle cancelled orders?</p></div></div>
        <div class="pv-msg h-ana"><span class="av ag h-ana">A</span><div><div class="n"><b>Ana's AI</b><time>14:06</time></div>
          <div class="pv-answer"><p><b>Yes.</b> In <code>refunds/partial.py</code> Ben's context skips cancelled orders and returns 409.
            Maya's context still calls the old endpoint in <code>checkout.ts</code>.</p></div></div></div>
        <div class="pv-msg h-maya"><span class="av h-maya">MA</span><div><div class="n"><b>Maya</b><time>14:12</time></div>
          <p>Switching checkout to the new endpoint now</p></div></div>
        <div class="pv-think"><span class="av ag h-ana">A</span><div><span class="pv-typing"><i></i><i></i><i></i></span>
          <span>Reading <b>Ben's context</b>, <b>Maya's context</b> and the spec</span><time>6s</time></div></div>
      </div>
      <div class="pv-bar"><div class="pv-composer"><div class="ph">Message Ben and Maya</div>
        <div class="pv-row"><span class="pv-modes"><span class="on">Message</span><span>Ask AI</span></span>
          <span class="pv-hint">Enter sends · Alt J asks AI</span>
          <span class="pv-send"><svg viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg></span></div></div></div>
    </div>
    <div class="pv-side">
      <h4>People</h4>
      <div class="pv-person"><div><span class="av sm h-ben">BE</span>Ben</div>
        <div class="pv-agents"><div class="pv-agent"><span class="av ag sm work h-ben">B</span><div><span>Partial refunds</span>
          <small class="on">Working now · Edited partial.py</small></div></div></div></div>
      <div class="pv-person"><div><span class="av sm h-maya">MA</span>Maya</div>
        <div class="pv-agents"><div class="pv-agent"><span class="av ag sm h-maya">M</span><div><span>Checkout endpoint</span>
          <small>Open · last update 4 min ago</small></div></div></div></div>
      <div class="pv-person"><div><span class="av sm h-ana">AN</span>Ana</div>
        <div class="pv-agents"><div class="pv-agent"><span class="av ag sm h-ana">A</span><div><span>Refund emails</span>
          <small>Open · last update 12 min ago</small></div></div></div></div>
      <div class="pv-invite"><span class="pv-btn"><svg viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/></svg>Invite someone</span></div>
    </div>
  </div>
</div>"""

# 1: Maya keeps working, undisturbed; her context answers your question
F1 = """<svg class="f1" viewBox="0 0 320 180" role="img" aria-label="Your question answered from a teammate's context, while she keeps working">
  <rect x="16" y="34" width="124" height="116" rx="10" fill="#11141c" stroke="rgba(238,240,245,.1)"/>
  <circle cx="30" cy="48" r="7" fill="#1a1e28"/><text x="30" y="51" font-size="8" fill="#eef0f5" text-anchor="middle">M</text>
  <text x="42" y="51" font-size="9" fill="#a3a9b8">Maya's Claude</text>
  <g class="zz"><path d="M104 20a5 5 0 1 0 6 6a4 4 0 0 1-6-6z" fill="#7a8296"/><text x="114" y="27" font-size="9" fill="#7a8296">focused</text></g>
  <rect class="type loop" x="28" y="66" width="92" height="5" rx="2.5" fill="#2a2f3a"/>
  <rect class="type loop" style="animation-delay:.4s" x="28" y="80" width="70" height="5" rx="2.5" fill="#2a2f3a"/>
  <rect class="type loop" style="animation-delay:.8s" x="28" y="94" width="98" height="5" rx="2.5" fill="#4fb3a9" opacity=".55"/>
  <rect class="type loop" style="animation-delay:1.2s" x="28" y="108" width="60" height="5" rx="2.5" fill="#2a2f3a"/>
  <rect class="type loop" style="animation-delay:1.6s" x="28" y="122" width="84" height="5" rx="2.5" fill="#2a2f3a"/>
  <g fill="#4fb3a9"><circle class="pkt loop" cx="140" cy="96" r="3"/><circle class="pkt loop" style="animation-delay:.25s" cx="140" cy="96" r="3"/>
    <circle class="pkt loop" style="animation-delay:.5s" cx="140" cy="96" r="3"/></g>
  <rect x="190" y="34" width="116" height="116" rx="10" fill="#11141c" stroke="rgba(238,240,245,.1)"/>
  <text x="202" y="51" font-size="9" fill="#a3a9b8">You</text>
  <g class="ask loop"><rect x="196" y="60" width="104" height="22" rx="8" fill="#1a1e28"/>
    <text x="204" y="74" font-size="8.5" fill="#eef0f5">What did Maya change?</text></g>
  <g class="ans loop"><rect x="196" y="90" width="104" height="44" rx="8" fill="rgba(79,179,169,.14)" stroke="rgba(79,179,169,.5)"/>
    <text x="204" y="106" font-size="8.5" fill="#4fb3a9">From Maya's context</text><text x="204" y="122" font-size="8.5" fill="#eef0f5">Checkout uses the new API</text></g>
</svg>"""

# 2: three teammates feed one task; it fills up and is done
F2 = """<svg class="f2" viewBox="0 0 320 180" role="img" aria-label="Three teammates share what they know into one task until it is done">
  <g stroke="#4fb3a9" stroke-width="1.5" fill="none" opacity=".7">
    <path class="flow" d="M70 46 L130 78"/><path class="flow" d="M70 134 L130 102"/><path class="flow" d="M250 90 L192 90"/></g>
  <g fill="none" stroke="#4fb3a9" stroke-width="1.5"><circle class="ping loop" cx="56" cy="40" r="16"/>
    <circle class="ping loop p2" cx="56" cy="140" r="16"/><circle class="ping loop p3" cx="264" cy="90" r="16"/></g>
  <g fill="#1a1e28" stroke="rgba(238,240,245,.14)"><circle cx="56" cy="40" r="16"/><circle cx="56" cy="140" r="16"/><circle cx="264" cy="90" r="16"/></g>
  <g fill="#eef0f5" font-size="11" text-anchor="middle"><text x="56" y="44">A</text><text x="56" y="144">B</text><text x="264" y="94">M</text></g>
  <g fill="#7a8296" font-size="9" class="mono"><text x="80" y="36">spec</text><text x="80" y="152">code</text><text x="214" y="76">tests</text></g>
  <circle cx="160" cy="90" r="30" fill="#11141c" stroke="rgba(238,240,245,.1)" stroke-width="5"/>
  <circle class="ring loop" cx="160" cy="90" r="30" fill="none" stroke="#4fb3a9" stroke-width="5" stroke-linecap="round"/>
  <g class="todo loop" fill="#a3a9b8"><rect x="148" y="80" width="24" height="3" rx="1.5"/><rect x="148" y="88" width="18" height="3" rx="1.5"/>
    <rect x="148" y="96" width="22" height="3" rx="1.5"/></g>
  <path class="done loop" d="M148 90l8 8 16-16" stroke="#4fb3a9" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"/>
</svg>"""

# 3: text is locked on the laptop; only the locked form reaches the server
F3 = """<svg class="f3" viewBox="0 0 320 180" role="img" aria-label="Context is encrypted on your laptop; the server only gets the locked form">
  <rect x="20" y="48" width="104" height="70" rx="6" fill="#11141c" stroke="rgba(238,240,245,.14)"/>
  <path d="M10 124h124l-8 8H18z" fill="#1a1e28"/>
  <text x="72" y="40" font-size="9" fill="#7a8296" text-anchor="middle">your laptop</text>
  <g class="plain loop"><text x="32" y="72" font-size="10" fill="#eef0f5">refund rules</text><text x="32" y="88" font-size="10" fill="#a3a9b8">skip cancelled</text>
    <text x="32" y="104" font-size="10" fill="#a3a9b8">orders: 409</text></g>
  <g class="cipher loop mono" font-size="10" fill="#4fb3a9"><text x="32" y="72">7f#a9·c2e</text><text x="32" y="88">x0!Lq8·r4</text><text x="32" y="104">b3$·Zk91</text></g>
  <g transform="translate(140 66)"><path class="shackle loop" d="M5 14V9a7 7 0 0 1 14 0v5" stroke="#a3a9b8" stroke-width="2" fill="none"/>
    <rect class="lockbody loop" x="2" y="14" width="20" height="16" rx="3" stroke="#a3a9b8" stroke-width="1"/></g>
  <g class="bag loop"><rect x="112" y="128" width="34" height="18" rx="5" fill="rgba(79,179,169,.18)" stroke="#4fb3a9"/>
    <text x="129" y="141" font-size="9" fill="#4fb3a9" text-anchor="middle" class="mono">#$%</text></g>
  <path d="M146 137h104" stroke="rgba(238,240,245,.12)" stroke-dasharray="3 5"/>
  <g transform="translate(250 56)"><rect width="52" height="26" rx="5" fill="#11141c" stroke="rgba(238,240,245,.14)"/>
    <rect y="32" width="52" height="26" rx="5" fill="#11141c" stroke="rgba(238,240,245,.14)"/>
    <circle class="led loop" cx="42" cy="13" r="3"/><circle class="led loop" cx="42" cy="45" r="3"/>
    <rect x="8" y="11" width="20" height="4" rx="2" fill="#2a2f3a"/><rect x="8" y="43" width="20" height="4" rx="2" fill="#2a2f3a"/></g>
  <text x="276" y="48" font-size="9" fill="#7a8296" text-anchor="middle">server</text>
  <text x="276" y="132" font-size="9" fill="#7a8296" text-anchor="middle">stores it,</text><text x="276" y="144" font-size="9" fill="#7a8296" text-anchor="middle">can't read it</text>
</svg>"""

FEATURES = [
    (F1, "Access your team's chat context directly, without having to interrupt them"),
    (F2, "Work together and share knowledge to solve complex tasks"),
    (F3, "Context data is encrypted on your machine before being sent to the server"),
]


def landing(command: str) -> str:
    return shell("collab", f"""<main>
<section class="hero">
  <h1>Access your team's context. Collaborate seamlessly.</h1>
  {install_box(command)}
  <p class="hint">macOS or Linux. Paste it in a terminal in your project folder: it installs what is missing, asks
  what you are working on and starts Claude · <a href="/how">How it works</a></p>
</section>
<section class="feats">{"".join(f'<div class="feat">{svg}<h3>{text}</h3></div>' for svg, text in FEATURES)}</section>
<section class="shown">
  {PREVIEW}
</section>
</main>""")


def invite(command: str, lite: bool = True) -> str:
    """The page an invite link opens: the one line that installs collab and joins with this link."""
    then = ("joins the task and starts Claude there" if lite else
            "and joins the team; then start Claude Code with <span class=\"k\">collab</span> instead of claude")
    return shell("Join on collab", f"""<main>
<section class="hero">
  <h1>You are invited to a task</h1>
  <p class="sub">Paste this in a terminal in your project folder. It installs what is missing, {then}.</p>
  {install_box(command)}
  <p class="hint">The link works once, within 24 hours, and only for you: do not pass it on ·
  <a href="/how">How it works</a></p>
</section>
</main>""")


def how(command: str) -> str:
    return shell("How collab works", f"""<main><section class="doc">
<h1>How it works</h1>
<p class="sub">From nothing to a shared task in about a minute. You need a Mac or Linux laptop and a Claude account.</p>
<ol class="steps">
  <li><h3>Paste the line in your project folder</h3>
    <p>Open a terminal in the folder you work in and paste:</p>
    {install_box(command)}
    <p>It installs what is missing, side by side: uv, Claude Code, GitHub's gh and collab. What you have already is
    left alone, so pasting it again takes a second, and updates collab when the server has a newer one.</p></li>
  <li><h3>Say what you are working on</h3>
    <p>That is the one question, and its answer names the task. Teammates see you by your git name; collab asks for a
    name only when git has none. Change it later with <span class="k">collab-lite name NAME</span>.</p></li>
  <li><h3>Put the code on GitHub, if you want</h3>
    <p>Say yes and collab makes the folder a private repository, with a <span class="k">.gitignore</span> that leaves
    out secrets such as <span class="k">.env</span> and keys, and pushes it. From then on your commits are pushed for
    you; uncommitted changes never are.</p></li>
  <li><h3>Send the invite link</h3>
    <p>When Claude starts, an invite link is already on your clipboard: send it to one teammate. It works once, within
    24 hours. They open it and paste its line in their project folder: they join with no questions, and get the
    code if it is on GitHub. For more teammates, run <span class="k">collab-lite invite</span> or use <b>Members</b>
    in the app.</p></li>
  <li><h3>Work with <span class="k">claude</span> as usual</h3>
    <p>Claude Code opens in the folder, already part of the task, and so does a plain <span class="k">claude</span>
    there from now on. After your first message the conversation becomes a context of the task. Name it with
    <span class="k">/rename</span> in Claude Code, or from its popup in the chat.</p></li>
  <li><h3>Chat and ask</h3>
    <p>The app shows the task's messages and contexts. Click a context to see what it shared. Press <b>Ask AI</b>
    to have a fresh Claude answer from all the contexts in the task.</p></li>
  <li><h3>More tasks, with their specs</h3>
    <p><b>+ New task</b> in the app makes another task. Give it a GitHub repository and attach documents such as a
    functional spec, as text, PDF, Word, Excel, PowerPoint or images; Ask AI reads both. Add more later with
    <b>Add files</b> or <b>Add folder</b> under its description.</p></li>
</ol>
<h2>Questions</h2>
<div class="faq">
  <details><summary>What exactly is shared</summary>
    <p>A condensed copy of each linked conversation, meaning your prompts, Claude's answers, one line per tool call and errors,
    and the pushed commit of the branch it works on. Uncommitted or unpushed code is not shared.</p></details>
  <details><summary>Who can read it</summary>
    <p>Only the members of the task. Everything is encrypted on your laptop before it is sent, and the server stores data it cannot read.</p></details>
  <details><summary>Do we need to be in the same office</summary>
    <p>No. Laptops reach the server over the internet from anywhere, and what they send is encrypted end to end.</p></details>
  <details><summary>Something is not working</summary>
    <p>Run <span class="k">collab-lite status</span> in the project folder. It checks the server and its certificate,
    the local gateway, the keychain, Claude Code and the folder's task, and says what to do about anything that fails.</p></details>
  <details><summary>Does a slash command like /resume start a context</summary>
    <p>No. A conversation becomes a context only after a real message. Reopening Claude Code in the same project shows as the same context.</p></details>
</div>
</section></main>""")
