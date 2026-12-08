# Meetup → Instagram poster

Every 15 minutes GitHub Actions checks both Meetup groups. New event →
Story image (+ feed post for parties) → sent to Telegram with **✅ Post / ❌ Skip**.
Approve, and it's published on @stuttgart.languageexchange within 15 minutes.
The same party posted in both groups (same date, time and venue) is posted once.

## Secrets (Settings → Secrets and variables → Actions → New repository secret)

| Name | Value |
|---|---|
| `MEETUP_PRIVATE_KEY` | full content of the downloaded Meetup `.pem` key file (incl. BEGIN/END lines) |
| `IG_TOKEN` | the Instagram token from Meta |
| `TELEGRAM_BOT_TOKEN` | token from @BotFather |
| `TELEGRAM_CHAT_ID` | your chat id (see below) |

Telegram chat id: send any message to your bot, run the workflow manually
(Actions → Meetup → Instagram → Run workflow) and read the id in the log.

## Change things
- Photo: replace `assets/photo.jpg`.
- Groups, hashtags, party keywords: top of `poster.py`.
- Local preview without APIs: `python poster.py --preview` → `preview/`.
