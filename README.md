# Alderwick poster

Publishes approved posts to Instagram @beyondalderwick through Meta's official API. Free, no scheduling service.

The rules it follows are in [RULES.md](RULES.md), which the poster reads every time it runs.

- **Only approved posts go out.** Each post folder needs an `approval.json` whose fingerprint matches the words, time and pictures. Change anything afterwards and it stops being approved.
- **Never twice.** The record in `state/` is saved before publishing. A post that fails while publishing is not retried.
- **Never back to back.** At least 3 hours pass between two posts, even if the timer runs late.
- **Late posts are held.** More than 12 hours late means it is marked missed instead of posted.
- It never replies, comments or sends DMs.

This repository must be public, because Instagram downloads the pictures and videos from it. Reels also need GitHub Pages on (Settings > Pages > Deploy from a branch > main, / (root)). Add a post here only once it is approved.

## Secrets (Settings > Secrets and variables > Actions)

| Name | What |
|---|---|
| `IG_TOKEN` | Access token from the Meta app. Unified Login and Instagram Login tokens both work. |
| `SECRETS_TOKEN` | Only for Instagram Login tokens, which last 60 days. GitHub fine-grained token for this repository only, with Secrets: read and write. Stores the renewed Instagram token each week. |

## Post format

`posts/<name>/post.json` next to its JPEG files:

```json
{"publish_at": "2027-01-01T17:00", "timezone": "America/Chicago", "caption": "...", "images": [{"file": "1.jpg", "alt": "..."}]}
```

A Reel uses `"video": "reel.mp4"` instead of `images`, plus `"ai_generated": true` or `false` (true adds Instagram's AI label, required for a realistic AI voice) and an optional `"cover_ms"` (the moment used as the cover). It must be a 9:16 MP4 with sound (H.264 and AAC, faststart), 3 to 60 seconds, under 95 MB. Approving checks all of that and needs ffprobe.

`python3 poster.py list` shows the queue. `python3 -m unittest discover tests` runs the tests. To stop everything, disable the workflows in the Actions tab.
