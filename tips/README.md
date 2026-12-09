# Language tips → Instagram

About 2 times a week, the tips bot sends you the next tip on Telegram (5 slides + caption).
Tap **✅ Post** and it goes on Instagram within 15 minutes. Tap **❌ Skip** to skip it.

## Folder structure

```
tips/
  001-test-yourself/
    tip.json      <- all the text (edit this)
    slides/       <- made automatically
    caption.txt   <- made automatically
  002-hints-not-answers/
  ...
  state.json      <- what was sent / posted (don't edit)
```

Tips go out in folder order (001, 002, 003 …). To add a tip: add a new folder with a `tip.json`.

## Writing rules (keep it easy to read)

- Short sentences. Max about 12 words.
- Everyday words. No "retrieval", "acquisition", "proficiency".
- One idea per slide.
- Talk to the reader: "you", not "learners".
- Numbers only if they are simple (80% vs 36%).
- Always a real source.

## One-time setup

1. **New Telegram bot for tips:** in Telegram, open @BotFather → `/newbot` → copy the token.
   Then open your new bot and press **Start**.
   (A separate bot, so it doesn't mix with the Meetup bot.)
2. In the repo: Settings → Secrets and variables → Actions → New repository secret:
   - `TELEGRAM_BOT_TOKEN_LANGUAGE_TIPS` = the new bot token
   - `TELEGRAM_CHAT_ID` and `IG_TOKEN` are already there from the Meetup bot.
3. Actions → "Language tips → Instagram" → **Run workflow**. Tip #1 arrives on Telegram.

Interval: set a repository variable `TIPS_MIN_DAYS` (default 3 days ≈ 2 tips per week).
Preview without posting: `cd tips && python tips_bot.py --preview`.
