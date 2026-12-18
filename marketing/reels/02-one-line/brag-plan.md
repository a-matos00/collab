# Brag plan: collab lite, reel 2 "One line. Your team's AI is connected."

## The angle
Speed of setup. The landing page's install box, one paste, a few terminal steps, one invite link, the teammate joins, both Claudes live in the task. A timer runs from the copy to the moment both are live. Emotion: "wait, that's it?"

## Hook (0-1.5 s)
Formula: number-first claim. "One line." at 168 px, "Your team's AI is connected." under it, the landing page's install box rising below.

## Honesty
- The terminal text is the real output of `curl -fsSL SERVER/install.sh | sh` and `collab-lite` (collab/server/join.py, collab/launcher.py), trimmed: the optional GitHub step is left out.
- Downloads take longer than shown: the terminal bar says "installs sped up" while they run. The timer counts screen time, not a measured setup time, and no caption claims a number of seconds.
- Server address 203.0.113.5 (documentation range) and invite code k7qx2mpa9wrt4hcz are fictional; the code uses the server's invite alphabet and length.

## Format: 1080x1920, 30 fps, 24.5 s. Text inside x 72-960, y 236-1490.

## Visual identity
Same tokens as reel 1 (landing.py, static/index.html): #0b0d14 / #07080d / #11141c / #1a1e28, text #eef0f5, accent #4fb3a9, IBM Plex Sans and Mono.

## Audio
Our own bed, assets/music/bed.wav from tools/compose_music.py: an upbeat pop groove in G at 104 BPM, the payoff (18.0 s) on a downbeat, one stop hit on the end card; fades out over the end card. SFX: click on Copy, keypresses on paste, Enter and typing, soft impacts on caption changes, a bong when both Claudes are live and the timer stops, a bell on the end card. No audio-reactive visuals (by choice).

## Storyboard
1. 0-2.6 s hook: "One line." + landing page (url bar, `$collab` nav, "Access your team's context. Collaborate seamlessly.", install box, hint).
2. 2.6-4.6 s "Copy the line.": cursor clicks Copy, it reads Copied, the timer appears at 0:00.
3. 4.6-7.9 s "Paste it in your project folder.": Ana's terminal, the pasted line, installs (sped up), step 1 Server.
4. 7.9-11.4 s "Your name. A task name.": step 2 Sign in, step 3 Task, "Refund flow" typed, created.
5. 11.4-14.2 s "Send the invite link.": the link, selected, Copied; Starting Claude Code.
6. 14.2-18.0 s "Ben pastes it.": Ben's terminal joins the task.
7. 18.0-21.3 s "Both Claudes, live in one task.": the task in the app, two live contexts; the timer stops at 0:15 and turns teal.
8. 21.3-24.5 s end card: `$collab`, "One line. That's the setup.", "Link in bio".
