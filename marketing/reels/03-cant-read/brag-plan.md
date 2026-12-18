# Brag plan: collab lite, reel 3 "The server can't read a word"

## The angle
Trust, for engineers. A chat message turns into ciphertext on Ana's laptop, travels down a wire to the server, which stores only noise plus the metadata it needs, and turns back into words only on Ben's laptop. Emotion: safety, confidence.

## Hook (0-1.5 s)
Formula: contrarian claim. "The server can't read a word." over Ana's message, which locks and starts scrambling into ciphertext at 1.3 s.

## Claims (all from the README's security model)
- Encrypted on the laptop before it is sent; XChaCha20-Poly1305 (libsodium via PyNaCl); device keys in the OS keychain.
- The server stores ciphertext. It can read ids, timestamps and sizes (the README's metadata list also has membership and who wrote a message; the reel shows only a subset and claims nothing beyond it).
- Only task members' laptops can decrypt: the task key reaches the server only sealed to devices.
- The ciphertext on screen is seeded random bytes in base64, illustrative; the message is fictional.

## Format: 1080x1920, 30 fps, 20 s. Text inside x 72-960, y 236-1490.

## Audio
Our own bed, assets/music/bed.wav from tools/compose_music.py: calm and steady in A major at 100 BPM, the end card (16.6 s) on a downbeat. SFX: a lock switch, faint glitch ticks while characters scramble, a slide and a drop when the packet travels and lands, a select tick on the ciphertext box, a bell on the end card. No audio-reactive visuals (by choice).

## Storyboard
1. 0-3.2 s hook: headline, Ana's laptop card, the lock closes, the message scrambles into ciphertext.
2. 3.2-6.0 s "Encrypted on your laptop.": spec line "XChaCha20-Poly1305 · keys in the OS keychain".
3. 6.0-8.9 s "The server stores ciphertext.": a packet goes down the wire; a new row lands in the server's table.
4. 8.9-12.4 s "It sees ids, times, sizes. Not one word.": the data column is boxed and labelled ciphertext.
5. 12.4-16.3 s "Only your teammates' laptops can read it.": the camera follows the wire down to Ben's laptop; the packet arrives, the lock opens, the ciphertext turns back into the message.
6. 16.3-20 s end card: `$collab`, "Encrypted on your laptop.", "Link in bio".
