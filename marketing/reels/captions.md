# Captions for the three collab lite reels

Not published. Each caption puts its hook in the first 125 characters (the part Instagram shows before "more"). Set the matching cover PNG as the reel's cover when posting.

## 01-blind-claudes.mp4

Your Claude and your teammate's Claude can't see each other. So both write refunds.py, with two different rules.

collab lite links them into one task.

Each teammate's Claude Code shares its context with the task: the conversation and the code, after every turn.
Ask AI starts a fresh Claude on your laptop that answers from all of them.
It's encrypted on your laptop before it leaves, and the server can't read it.

Link in bio: paste one line in your project folder to start.

#claudecode #aicoding #devtools #pairprogramming

## 02-one-line.mp4

One line in a terminal. That's the whole setup for connecting your team's Claude Code.

Open your collab server's page, copy the line, paste it in your project folder.
It installs what's missing (uv, Claude Code, collab), asks for your name and a task name, and prints an invite link.
Your teammate opens the link and pastes its line the same way. Now both Claudes are in one task, with one chat and Ask AI across both.

No sign-up and no Jira: your laptop's keys are the account. Mac or Linux.
(Downloads are sped up in the video.)

Link in bio.

#claudecode #devtools #aicoding #terminal

## 03-cant-read.mp4

The collab server stores your team's Claude context. It can't read a word of it.

Everything is encrypted on your laptop before it's sent: conversations, chat, names.
XChaCha20-Poly1305 through libsodium, with device keys in your OS keychain.
The server keeps the ciphertext plus what it needs to route it: ids, timestamps, sizes.
Only your teammates' laptops hold the task key, so only they can decrypt it.
Code snapshots go to your own git remote, never to the collab server.

The full security model is in the README. Link in bio.

#claudecode #e2ee #devtools #infosec
