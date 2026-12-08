"""
Meetup -> Instagram poster for @stuttgart.languageexchange

Every run:
  1. Reads upcoming events of both Meetup groups (Meetup Pro API, JWT auth).
  2. Merges identical events (same date, time and venue) posted in both groups.
  3. For each new event: renders a Story image (+ a feed image for parties),
     sends them to Telegram with "Post" / "Skip" buttons.
  4. Reads Telegram button presses; approved events are published to Instagram.
State lives in state.json, images in posts/ (both committed by the workflow).
"""
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import jwt
import requests
from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- config ----
GROUPS = [
    "stuttgart-german-practice",
    "stuttgart-spanische-sprache-und-kulturaustausch",
]
MEETUP_MEMBER_ID = "288344250"
MEETUP_CLIENT_KEY = "m4340vb668pf18s1incsai44nl"
MEETUP_SIGNING_KEY_ID = "YJAFqVBsS7QVjusf6rQO_T3ZtDBC8VMj9GntVopRzRk"
IG_USER_ID = "17841423735641286"
PARTY_WORDS = ("party", "fiesta", "party!")
HASHTAGS = ("#stuttgart #languageexchange #sprachaustausch #intercambiodeidiomas "
            "#stuttgartevents #deutschlernen #aprenderespañol #stuttgartlife #languageparty")

# secrets (GitHub Actions -> Settings -> Secrets)
MEETUP_PRIVATE_KEY = os.environ.get("MEETUP_PRIVATE_KEY", "")
IG_TOKEN = os.environ.get("IG_TOKEN", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID") or "1562355617"

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state.json"
POSTS = ROOT / "posts"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")

# ---------------------------------------------------------------- design ----
CREAM = (254, 243, 226)
DARK = (42, 26, 16)
ORANGE = (212, 98, 26)
TEXT = (45, 40, 35)
F_BOLD = str(ROOT / "fonts/Poppins-Bold.ttf")
F_MED = str(ROOT / "fonts/Poppins-Medium.ttf")
F_REG = str(ROOT / "fonts/Poppins-Regular.ttf")
DAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
MONTHS_LONG = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- meetup ----
def meetup_token():
    now = int(time.time())
    assertion = jwt.encode(
        {"sub": MEETUP_MEMBER_ID, "iss": MEETUP_CLIENT_KEY,
         "aud": "api.meetup.com", "exp": now + 120},
        MEETUP_PRIVATE_KEY.replace("\\n", "\n"),
        algorithm="RS256",
        headers={"kid": MEETUP_SIGNING_KEY_ID},
    )
    r = requests.post("https://secure.meetup.com/oauth2/access", data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": assertion}, timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


EVENTS_QUERY = """
query($urlname: String!) {
  groupByUrlname(urlname: $urlname) {
    name
    events(first: 20, filter: {status: [ACTIVE]}) {
      edges { node {
        id title eventUrl dateTime
        venues { name address city }
        feeSettings { required amount currency }
      } }
    }
  }
}"""


def fetch_events():
    token = meetup_token()
    out = []
    for g in GROUPS:
        r = requests.post("https://api.meetup.com/gql-ext",
                          json={"query": EVENTS_QUERY, "variables": {"urlname": g}},
                          headers={"Authorization": f"Bearer {token}"}, timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get("errors"):
            raise RuntimeError(f"Meetup API error for {g}: {data['errors']}")
        group = data["data"]["groupByUrlname"]
        for e in group["events"]["edges"]:
            n = e["node"]
            v = (n.get("venues") or [{}])[0] or {}
            fee = n.get("feeSettings") or {}
            venue = (v.get("name") or "").strip()
            address = (v.get("address") or "").strip()
            if address and (address.lower() in venue.lower() or venue.lower() in address.lower()):
                venue, address = address, ""
            out.append({
                "id": n["id"], "title": n["title"], "url": n["eventUrl"],
                "dt": n["dateTime"], "group": g,
                "venue": venue,
                "address": address,
                "city": (v.get("city") or "").strip(),
                "paid": bool(fee.get("required")),
            })
    log(f"Meetup: {len(out)} active events")
    return out


def slug(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:30] or "venue"


def merge_events(events):
    """Same date+time+venue in both groups -> one post."""
    merged = {}
    now = datetime.now(timezone.utc)
    for e in events:
        dt = datetime.fromisoformat(e["dt"])
        if dt <= now:
            continue
        key = f"{dt:%Y%m%d-%H%M}-{slug(e['venue'])}"
        m = merged.setdefault(key, {**e, "ids": [], "urls": [], "titles": []})
        m["ids"].append(e["id"])
        m["urls"].append(e["url"])
        m["titles"].append(e["title"])
    return merged


def is_party(ev):
    return any(w in t.lower() for t in ev["titles"] for w in PARTY_WORDS)


# ---------------------------------------------------------------- images ----
def font(path, size):
    return ImageFont.truetype(path, size)


def fit_lines(draw, text, path, max_w, start, min_size, max_lines=2):
    """Largest font size (<= start) at which text wraps into max_lines."""
    for size in range(start, min_size - 1, -2):
        f = font(path, size)
        words, lines, cur = text.split(), [], ""
        for w in words:
            t = f"{cur} {w}".strip()
            if draw.textlength(t, font=f) <= max_w:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) <= max_lines and all(draw.textlength(l, font=f) <= max_w for l in lines):
            return f, lines
    return f, lines[:max_lines]


def centered(draw, y, text, f, fill, W):
    w = draw.textlength(text, font=f)
    draw.text(((W - w) / 2, y), text, font=f, fill=fill)


def cover(img, w, h):
    r = max(w / img.width, h / img.height)
    img = img.resize((round(img.width * r), round(img.height * r)), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def texts(ev):
    dt = datetime.fromisoformat(ev["dt"])
    date_line = f"{DAYS[dt.weekday()]} {dt.day} {MONTHS[dt.month - 1]} · FROM {dt:%H:%M}"
    venue_line = " · ".join(x for x in (ev["venue"], ev["address"]) if x)
    extra = ("Come alone · All levels welcome" if ev["paid"]
             else "Free entry · Come alone · All levels welcome")
    if is_party(ev):
        title = [("LANGUAGE EXCHANGE", DARK), ("PARTY", ORANGE)]
    else:
        title = None
    return date_line, venue_line, extra, title


def draw_title(d, ev, title, y0, y1, W):
    if title:
        f = font(F_BOLD, 88)
        while d.textlength(title[0][0], font=f) > W - 120:
            f = font(F_BOLD, f.size - 2)
        h = f.size * 1.12
        y = y0 + ((y1 - y0) - 2 * h) / 2 - 8
        for i, (t, c) in enumerate(title):
            centered(d, y + i * h, t, f, c, W)
    else:
        name = max(ev["titles"], key=len) if len(set(ev["titles"])) == 1 else ev["titles"][0]
        f, lines = fit_lines(d, name.upper(), F_BOLD, W - 120, 76, 44, 3)
        h = f.size * 1.15
        y = y0 + ((y1 - y0) - len(lines) * h) / 2 - 8
        for i, l in enumerate(lines):
            centered(d, y + i * h, l, f, DARK if i == 0 else ORANGE, W)


def render_feed(ev, path):
    W, H = 1080, 1350
    img = Image.new("RGB", (W, H), CREAM)
    img.paste(cover(Image.open(ROOT / "assets/photo.jpg").convert("RGB"), W, 760), (0, 295))
    d = ImageDraw.Draw(img)
    date_line, venue_line, extra, title = texts(ev)
    draw_title(d, ev, title, 40, 295, W)
    f, _ = fit_lines(d, date_line, F_BOLD, W - 100, 56, 36, 1)
    centered(d, 1110, date_line, f, ORANGE, W)
    f, _ = fit_lines(d, venue_line, F_REG, W - 100, 34, 24, 1)
    centered(d, 1192, venue_line, f, TEXT, W)
    centered(d, 1246, extra, font(F_REG, 34), TEXT, W)
    img.save(path, "JPEG", quality=92)


def render_story(ev, path):
    W, H = 1080, 1920
    img = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(img)
    # STUTTGART pill
    pf = font(F_BOLD, 36)
    tw = d.textlength("STUTTGART", font=pf)
    pw, ph, py = tw + 90, 74, 170
    d.rounded_rectangle(((W - pw) / 2, py, (W + pw) / 2, py + ph), radius=ph / 2, fill=ORANGE)
    centered(d, py + 12, "STUTTGART", pf, CREAM, W)
    date_line, venue_line, extra, title = texts(ev)
    draw_title(d, ev, title, 260, 520, W)
    img.paste(cover(Image.open(ROOT / "assets/photo.jpg").convert("RGB"), W, 860), (0, 540))
    f, _ = fit_lines(d, date_line, F_BOLD, W - 100, 56, 36, 1)
    centered(d, 1450, date_line, f, ORANGE, W)
    f, _ = fit_lines(d, venue_line, F_REG, W - 100, 36, 24, 1)
    centered(d, 1535, venue_line, f, TEXT, W)
    centered(d, 1590, extra, font(F_REG, 34), TEXT, W)
    centered(d, 1665, "RSVP on Meetup · link in bio", font(F_MED, 34), ORANGE, W)
    img.save(path, "JPEG", quality=92)


def caption(ev):
    dt = datetime.fromisoformat(ev["dt"])
    day = f"{DAYS[dt.weekday()].capitalize()}, {dt.day} {MONTHS_LONG[dt.month - 1]}"
    head = "🎉 Language Exchange Party" if is_party(ev) else f"🗣️ {ev['titles'][0]}"
    place = ", ".join(x for x in (ev["venue"], ev["address"], ev["city"] or "Stuttgart") if x)
    fee = "" if ev["paid"] else "💸 Free entry · all levels welcome\n"
    return (f"{head}\n\n📅 {day} · from {dt:%H:%M}\n📍 {place}\n{fee}\n"
            f"🇩🇪 Deutsch üben · 🇪🇸 practicar español · 🌍 meet people from all over the world\n\n"
            f"RSVP on Meetup – link in bio 🔗\n\n{HASHTAGS}")


# -------------------------------------------------------------- telegram ----
def tg(method, **kw):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", timeout=60, **kw)
    if not r.ok:
        log(f"Telegram {method} failed: {r.text}")
    return r.json() if r.ok else {}


def tg_send_for_approval(key, ev, files):
    for p in files:
        with open(p, "rb") as fh:
            tg("sendPhoto", data={"chat_id": TG_CHAT}, files={"photo": fh})
    kinds = "Story + feed post" if len(files) == 2 else "Story"
    text = (f"New Meetup event → Instagram ({kinds})\n\n{caption(ev)}\n\n"
            + "\n".join(ev["urls"]))
    tg("sendMessage", json={
        "chat_id": TG_CHAT, "text": text[:4000],
        "reply_markup": {"inline_keyboard": [[
            {"text": "✅ Post", "callback_data": f"ok:{key}"},
            {"text": "❌ Skip", "callback_data": f"no:{key}"}]]}})


def tg_read_decisions(state):
    res = tg("getUpdates", json={"offset": state["tg_offset"], "timeout": 0,
                                 "allowed_updates": ["callback_query", "message"]})
    for u in res.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        if not TG_CHAT and "message" in u:
            log(f"Telegram chat id: {u['message']['chat']['id']}  <- put this into TELEGRAM_CHAT_ID")
        cq = u.get("callback_query")
        if not cq or str(cq["message"]["chat"]["id"]) != str(TG_CHAT):
            continue
        action, _, key = cq["data"].partition(":")
        ev = state["events"].get(key)
        if not ev or ev["status"] != "pending":
            tg("answerCallbackQuery", json={"callback_query_id": cq["id"], "text": "Already handled"})
            continue
        ev["status"] = "approved" if action == "ok" else "skipped"
        tg("answerCallbackQuery", json={"callback_query_id": cq["id"],
                                        "text": "Will be posted within 15 min" if action == "ok" else "Skipped"})
        tg("editMessageReplyMarkup", json={"chat_id": TG_CHAT, "message_id": cq["message"]["message_id"],
                                           "reply_markup": {"inline_keyboard": []}})
        tg("sendMessage", json={"chat_id": TG_CHAT, "reply_to_message_id": cq["message"]["message_id"],
                                "text": "✅ Approved – posting within 15 min" if action == "ok" else "❌ Skipped"})
        log(f"{key}: {ev['status']}")


# ------------------------------------------------------------- instagram ----
def ig_base():
    host = "graph.instagram.com" if IG_TOKEN.startswith("IG") else "graph.facebook.com"
    return f"https://{host}/v23.0"


def ig_publish(image_url, story, text=None):
    base = ig_base()
    params = {"image_url": image_url, "access_token": IG_TOKEN}
    if story:
        params["media_type"] = "STORIES"
    else:
        params["caption"] = text
    r = requests.post(f"{base}/{IG_USER_ID}/media", data=params, timeout=60)
    if not r.ok:
        raise RuntimeError(f"IG create container failed: {r.text}")
    cid = r.json()["id"]
    for _ in range(30):
        s = requests.get(f"{base}/{cid}", params={"fields": "status_code", "access_token": IG_TOKEN},
                         timeout=30).json()
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") == "ERROR":
            raise RuntimeError(f"IG processing error: {s}")
        time.sleep(4)
    r = requests.post(f"{base}/{IG_USER_ID}/media_publish",
                      data={"creation_id": cid, "access_token": IG_TOKEN}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"IG publish failed: {r.text}")
    return r.json()["id"]


def raw_url(rel):
    return f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{rel}"


def setup_check():
    """Verifies Meetup + Instagram access without posting anything."""
    try:
        evs = fetch_events()
        for e in evs:
            log(f"  {e['dt']}  {e['title']}  @ {e['venue']}")
        log("Meetup: OK")
    except Exception as e:
        log(f"Meetup: FAILED -> {e}")
    try:
        r = requests.get(f"{ig_base()}/{IG_USER_ID}", params={"fields": "username", "access_token": IG_TOKEN}, timeout=30)
        log(f"Instagram: {'OK ' + r.json().get('username', '') if r.ok else 'FAILED -> ' + r.text}")
    except Exception as e:
        log(f"Instagram: FAILED -> {e}")


# ------------------------------------------------------------------ main ----
def main():
    state = json.loads(STATE_FILE.read_text())
    try:
        if TG_TOKEN:
            tg_read_decisions(state)
        if not TG_CHAT:
            log("TELEGRAM_CHAT_ID not set yet: send any message to your bot, then check this log.")
            setup_check()
            return

        # 1) new events -> images -> Telegram
        merged = merge_events(fetch_events())
        seen = set(state["seen_ids"])
        for key, ev in sorted(merged.items()):
            if key in state["events"] or seen & set(ev["ids"]):
                continue
            folder = POSTS / key
            folder.mkdir(parents=True, exist_ok=True)
            files = [folder / "story.jpg"]
            render_story(ev, files[0])
            if is_party(ev):
                files.append(folder / "feed.jpg")
                render_feed(ev, files[1])
            state["events"][key] = {
                "status": "pending", "dt": ev["dt"], "titles": ev["titles"],
                "caption": caption(ev),
                "files": [str(p.relative_to(ROOT)) for p in files], "posted": []}
            state["seen_ids"].extend(ev["ids"])
            tg_send_for_approval(key, ev, files)
            log(f"{key}: sent for approval")

        # 2) approved -> Instagram (images were pushed by an earlier run)
        now = datetime.now(timezone.utc)
        for key, ev in state["events"].items():
            if ev["status"] != "approved":
                continue
            if datetime.fromisoformat(ev["dt"]) <= now:
                ev["status"] = "expired"
                continue
            try:
                for rel in ev["files"]:
                    if rel in ev["posted"]:
                        continue
                    story = rel.endswith("story.jpg")
                    ig_publish(raw_url(rel), story, None if story else ev["caption"])
                    ev["posted"].append(rel)
                ev["status"] = "posted"
                tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"📸 Posted on Instagram: {ev['titles'][0]}"})
                log(f"{key}: posted")
            except Exception as e:  # keep state, retry next run
                log(f"{key}: {e}")
                tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"⚠️ Instagram post failed ({key}):\n{e}"[:4000]})
    finally:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--preview":
        # local preview without any API: python poster.py --preview
        demo = merge_events([
            {"id": "1", "title": "Language Exchange Party @ VO BAR", "url": "https://meetup.com/x",
             "dt": "2030-01-15T19:00:00+01:00", "group": GROUPS[0], "venue": "VO BAR",
             "address": "Lange Str. 9", "city": "Stuttgart", "paid": False},
            {"id": "2", "title": "Fiesta de intercambio – Language Exchange Party", "url": "https://meetup.com/y",
             "dt": "2030-01-15T19:00:00+01:00", "group": GROUPS[1], "venue": "VO BAR",
             "address": "Lange Str. 9", "city": "Stuttgart", "paid": False},
            {"id": "3", "title": "Deutsch üben im Café – Sprachaustausch für alle Niveaus", "url": "https://meetup.com/z",
             "dt": "2030-01-20T18:30:00+01:00", "group": GROUPS[0], "venue": "Café Kaiserbau",
             "address": "Marienstraße 28", "city": "Stuttgart", "paid": False},
        ])
        Path("preview").mkdir(exist_ok=True)
        for k, ev in demo.items():
            render_story(ev, f"preview/{k}_story.jpg")
            if is_party(ev):
                render_feed(ev, f"preview/{k}_feed.jpg")
            print(k, ev["ids"], "party" if is_party(ev) else "story only")
            print(caption(ev), "\n")
    else:
        main()
