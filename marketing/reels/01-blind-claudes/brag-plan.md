# Brag plan: collab lite, reel 1 "Your Claudes can't see each other"

## What is this app?
collab lite links the Claude Code conversations of a team into a task: each teammate's live context is shared, there is one task chat, and Ask AI answers from all the teammates' contexts.

## The angle
Problem, then fix. Two teammates' Claudes work on the same task blind: same file, opposite rules. collab links them; Ask AI sees both and names the conflict. Emotion: relief.

## Hook (0-1.5 s)
Formula: relatable problem statement. "Your Claudes can't see each other." slams in over two terminals that start typing the same prompt at the same moment.

## Key moments
- Both Claudes write `refunds.py`. Caption: "Same file, written twice."
- One returns 409 for cancelled orders, the other refunds them. Caption: "Two different rules."
- collab links the two terminals into the task "Refund flow"; context flows into it after every turn.
- The app's task chat (recreated from static/index.html): Ben asks, Ask AI answers from Ana's context and his.

## Outro
End card: `$collab` wordmark, "Pair your team's Claude Code.", "Link in bio".

## User flow shown
Two Claude Code sessions, then linked into one task, then Ask AI in the task chat.

## Tone
- Preset: polished. Direction: calm engineering film, precise, no hype.
- Text slams in fast, then holds for reading. Hard cuts between captions, one shared mask-reveal motion.

## Format: vertical 1080x1920, 30 fps. Duration: 23.5 s.
Instagram safe zone: all text inside x 72-960, y 236-1490.

## Visual identity (from landing.py and static/index.html)
- Background #0b0d14, sunken #07080d, panel #11141c, raised #1a1e28, line rgba(238,240,245,.08/.14)
- Text #eef0f5, muted #a3a9b8, faint #7a8296, accent #4fb3a9, live #4cc38a, danger #e5484d
- Chat colours: me #8fa8d8, them #8fbf9f, my AI #d9a866, their AI #d98a80
- IBM Plex Sans 500/600 (display, -0.03em like the landing h1), IBM Plex Mono (terminal, `$` mark)
- Strongest visual: the landing's terminal box and the app's task chat with Send / Ask AI buttons.

## Audio
- Music: our own bed, assets/music/bed.wav, composed by tools/compose_music.py (relief: B minor, unresolved, until the fix at 9.0 s resolves to D major and the groove comes in; 106.7 BPM). Fades in, ducks under the key cues, fades out over the end card. tools/remux_audio.py mixes it with the SFX at -14 LUFS.
- SFX (Kenney CC0, from the brag skill): sparse keypresses on typing, soft impacts on caption changes, one click on Ask AI, one bell on the end card. Pre-mixed into assets/sfx/sfx-mix.wav by tools/mix_sfx.py from sfx.json.
- Audio-reactive visuals: none, by choice (pulsing would fight the calm, precise tone).

## Storyboard
1. Hook, 0-3.3 s: label `$ collab lite`; headline; two terminals "Ana's laptop" / "Ben's laptop" type `add partial refunds`, then `Write(refunds.py)` and `cancelled: 409` / `cancelled: refund`.
2. Same file, 3.3-6.3 s: caption swap, danger underline under both `Write(refunds.py)`.
3. Two rules, 6.3-9.0 s: underline `409` and `refund`.
4. Link, 9.0-12.3 s: "$collab links them." Terminal bars switch to a live dot and "Refund flow"; a bracket draws from both terminals into the task; packets flow; note "conversation + code, after every turn".
5. Ask AI, 12.3-20.2 s: "Ask AI reads both." App panel rises: task Refund flow, contexts of Ana and Ben (live), chat. Ben types a question, presses Ask AI, Ben's AI answers.
6. End card, 20.2-23.5 s.
