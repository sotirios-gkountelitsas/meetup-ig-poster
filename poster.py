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
from PIL import Image, ImageDraw, ImageFont, ImageOps

# ---------------------------------------------------------------- config ----
GROUPS = [
    "stuttgart-german-practice",
    "stuttgart-spanische-sprache-und-kulturaustausch",
]
MEETUP_MEMBER_ID = "288344250"
MEETUP_CLIENT_KEY = "m4340vb668pf18s1incsai44nl"
MEETUP_SIGNING_KEY_ID = "YJAFqVBsS7QVjusf6rQO_T3ZtDBC8VMj9GntVopRzRk"
IG_USER_ID = "17841423735641286"
# Small line under the date (image) and in the caption, per Meetup group. "" = no line.
GROUP_TAGLINE = {
    "stuttgart-german-practice": "Newcomers welcome · All levels",
    "stuttgart-spanische-sprache-und-kulturaustausch": "Solo en español · Apúntate por DM",
}
PARTY_TAGLINE = "Newcomers welcome · All levels"
# Hashtags per group (combined when an event is in both groups).
GROUP_HASHTAGS = {
    "stuttgart-german-practice": "#stuttgart #deutschlernen #deutschüben #sprachaustausch #languageexchange #stuttgartevents #stuttgartlife",
    "stuttgart-spanische-sprache-und-kulturaustausch": "#stuttgart #hispanosenstuttgart #latinosenalemania #hispanosenalemania #comunidadhispana #stuttgartevents #stuttgartlife",
}
PARTY_HASHTAGS = "#stuttgart #languageexchange #languageparty #sprachaustausch #intercambiodeidiomas #stuttgartevents #stuttgartlife"
# Language line in the Instagram caption, per group.
GROUP_LANG_LINE = {
    "stuttgart-german-practice": "🇩🇪 Deutsch üben · practise German · 🌍 meet people from all over the world",
    "stuttgart-spanische-sprache-und-kulturaustausch": (
        "🇪🇸 El encuentro es 100% en español – ideal si lo hablas con fluidez.\n"
        "(EN: This meetup is held entirely in Spanish.)"),
}
# Call to action at the end of the caption, per group.
GROUP_CTA = {
    "stuttgart-german-practice": "RSVP on Meetup – link in bio 🔗",
    "stuttgart-spanische-sprache-und-kulturaustausch": (
        "📩 ¿Te apuntas? Escríbenos un DM para confirmar tu plaza.\n"
        "(EN: DM us to confirm your spot.)"),
}
DEFAULT_CTA = "RSVP on Meetup – link in bio 🔗"
PARTY_WORDS = ("party", "fiesta", "party!")
HASHTAGS = ("#stuttgart #languageexchange #sprachaustausch #intercambiodeidiomas "
            "#stuttgartevents #deutschlernen #aprenderespañol #stuttgartlife #languageparty")

# secrets (GitHub Actions -> Settings -> Secrets)
MEETUP_PRIVATE_KEY = os.environ.get("MEETUP_PRIVATE_KEY", "")
IG_TOKEN = os.environ.get("IG_TOKEN", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID") or "1562355617"
LISTEN_SECONDS = int(os.environ.get("LISTEN_SECONDS", "0"))  # workflow sets ~280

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
        featuredEventPhoto { id baseUrl PHOTO_EXTRA }
      } }
    }
  }
}"""


def fetch_events():
    token = meetup_token()
    out = []
    for g in GROUPS:
        data = None
        for extra in ("highResUrl", ""):
            q = EVENTS_QUERY.replace("PHOTO_EXTRA", extra)
            r = requests.post("https://api.meetup.com/gql-ext",
                              json={"query": q, "variables": {"urlname": g}},
                              headers={"Authorization": f"Bearer {token}"}, timeout=30)
            r.raise_for_status()
            data = r.json()
            if not (data.get("errors") and extra and extra in json.dumps(data["errors"])):
                break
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
                "photo": photo_url(n.get("featuredEventPhoto")),
            })
    log(f"Meetup: {len(out)} active events")
    return out


def photo_url(ph):
    if not ph:
        return ""
    if ph.get("highResUrl"):
        return ph["highResUrl"]
    if ph.get("baseUrl") and ph.get("id"):
        return f"{ph['baseUrl'].rstrip('/')}/highres_{ph['id']}.jpeg"
    return ""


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
        m = merged.setdefault(key, {**e, "ids": [], "urls": [], "titles": [], "groups": []})
        m["ids"].append(e["id"])
        m["urls"].append(e["url"])
        m["titles"].append(e["title"])
        m["groups"].append(e["group"])
        m["photo"] = m.get("photo") or e.get("photo", "")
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


def cover(img, w, h, fx=0.5):
    r = max(w / img.width, h / img.height)
    img = img.resize((round(img.width * r), round(img.height * r)), Image.LANCZOS)
    x, y = int((img.width - w) * fx), (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


# venue matching: (substring of venue/address, display name, photo, horizontal focus 0=left 1=right)
VENUES = [
    ("breitscheid", "Begegnungsraum", "assets/begegnungsraum.jpg", 0.92),
    ("lange str", "VO BAR", "assets/vobar.jpg", 0.5),
    ("vo bar", "VO BAR", "assets/vobar.jpg", 0.5),
    ("ché", "Café Ché", "assets/cafeche.jpg", 0.62),
    ("che ", "Café Ché", "assets/cafeche.jpg", 0.62),
]
DEFAULT_PHOTO = "assets/begegnungsraum.jpg"
ACCENT = (244, 174, 82)
MONTHS_UP = [m.upper() for m in MONTHS_LONG]


def short_venue(name):
    name = re.split(r"\s[–—|-]\s|,", name)[0].strip()
    return name[:28].rstrip()


def short_address(addr):
    return re.sub(r",\s*(Germany|Deutschland)\s*$", "", addr.strip())


def blur_faces(src, dst):
    """Blurs every detected face (YuNet; 2x pass for small faces at the back)."""
    import cv2
    import numpy as np
    im = np.array(ImageOps.exif_transpose(Image.open(src)).convert("RGB"))[:, :, ::-1].copy()
    h, w = im.shape[:2]
    det = cv2.FaceDetectorYN.create(str(ROOT / "assets/yunet.onnx"), "", (w, h), 0.6, 0.3, 5000)
    faces = []
    for sc in (1.0, 2.0):
        img = im if sc == 1 else cv2.resize(im, None, fx=sc, fy=sc)
        det.setInputSize((img.shape[1], img.shape[0]))
        _, f = det.detect(img)
        if f is not None:
            faces += [(x / sc, y / sc, fw / sc, fh / sc) for x, y, fw, fh in f[:, :4]]
    for x, y, fw, fh in faces:
        cx, cy, r = x + fw / 2, y + fh / 2, max(fw, fh) * 0.75
        x0, y0 = int(max(cx - r, 0)), int(max(cy - r * 1.1, 0))
        x1, y1 = int(min(cx + r, w)), int(min(cy + r, h))
        if x1 <= x0 or y1 <= y0:
            continue
        roi = im[y0:y1, x0:x1]
        k = max(15, (int(r * 0.6) // 2) * 2 + 1)
        mask = np.zeros(roi.shape[:2], np.uint8)
        cv2.ellipse(mask, ((x1 - x0) // 2, (y1 - y0) // 2), ((x1 - x0) // 2, (y1 - y0) // 2), 0, 0, 360, 255, -1)
        mask = cv2.GaussianBlur(mask, (21, 21), 0)[..., None] / 255.0
        im[y0:y1, x0:x1] = (cv2.GaussianBlur(roi, (k, k), 0) * mask + roi * (1 - mask)).astype(np.uint8)
    Image.fromarray(im[:, :, ::-1]).save(dst, "JPEG", quality=90)
    log(f"  blurred {len(faces)} faces")


def prepare_photo(ev, folder):
    """Meetup event photo (faces blurred) -> ev['photo_local']; falls back to venue photo."""
    if not ev.get("photo"):
        return
    try:
        r = requests.get(ev["photo"], timeout=60)
        r.raise_for_status()
        raw = folder / "meetup_photo_raw.jpg"
        raw.write_bytes(r.content)
        blur_faces(raw, folder / "meetup_photo.jpg")
        raw.unlink()
        ev["photo_local"] = str((folder / "meetup_photo.jpg").relative_to(ROOT))
    except Exception as e:
        log(f"  Meetup photo not usable ({e}), using venue photo")


def venue_info(ev):
    hay = f"{ev['venue']} {ev['address']}".lower()
    for key, name, photo, fx in VENUES:
        if key in hay:
            addr = ev["address"] or (ev["venue"] if ev["venue"].lower() != name.lower() else "")
            return name, short_address(addr), photo, fx
    return short_venue(ev["venue"]), short_address(ev["address"]), DEFAULT_PHOTO, 0.92


def title_lines(ev):
    if is_party(ev):
        return "LANGUAGE EXCHANGE", "PARTY"
    groups = set(ev.get("groups") or [ev.get("group", "")])
    if groups == {GROUPS[0]}:
        return "GERMAN", "MEETUP"
    if groups == {GROUPS[1]}:
        return "SPANISH", "MEETUP"
    return "LANGUAGE", "MEETUP"


GENERIC_WORDS = ("meetup", "practi", "üben", "intercambio", "stammtisch", "sprachaustausch", "language exchange")


def clean_title(t):
    t = re.sub(r"[^\w\s&'’.,!?¡¿-]", "", t.split("|")[0]).strip(" -–")
    return re.sub(r"\s+", " ", t)


def tagline(ev):
    if is_party(ev):
        return PARTY_TAGLINE
    lines = {GROUP_TAGLINE.get(g, "") for g in (ev.get("groups") or [ev.get("group", "")])}
    return lines.pop() if len(lines) == 1 else ""


def subtitle(ev):
    """Bracket text of the Meetup title ('(Christmas Edition)'), or the title itself
    when it names a special event ('Cena mexicana | ...')."""
    for t in ev["titles"]:
        m = re.search(r"\(+([^()]+?)\)+", t)
        if m:
            return m.group(1).strip().upper()
    t = clean_title(ev["titles"][0])
    if t and not any(w in t.lower() for w in GENERIC_WORDS):
        return t.upper()
    return ""


def fit(d, text, path, size, max_w):
    f = font(path, size)
    while d.textlength(text, font=f) > max_w and size > 20:
        size -= 2
        f = font(path, size)
    return f


def render(ev, path, W, H, k, top):
    """Full-bleed photo, dark overlay, left-aligned text block (k = scale)."""
    name, addr, photo, fx = venue_info(ev)
    if ev.get("photo_local"):
        photo, fx = ev["photo_local"], 0.5
    img = cover(ImageOps.exif_transpose(Image.open(ROOT / photo)).convert("RGB"), W, H, fx)
    shade = Image.new("L", (1, H))
    for y in range(H):  # darker where the text sits, lighter at the bottom
        t = y / H
        shade.putpixel((0, y), int(115 if t < 0.72 else 115 - (t - 0.72) / 0.28 * 75))
    img = Image.composite(Image.new("RGB", (W, H), (20, 14, 8)), img, shade.resize((W, H)))
    d = ImageDraw.Draw(img)
    x, maxw, y = 80, W - 150, top
    dt = datetime.fromisoformat(ev["dt"])

    pf = font(F_BOLD, int(44 * k))
    pw, ph = d.textlength("STUTTGART", font=pf) + 64 * k, 76 * k
    d.rounded_rectangle((x, y, x + pw, y + ph), radius=ph / 2, fill=ORANGE)
    d.text((x + 32 * k, y + ph / 2), "STUTTGART", font=pf, fill=CREAM, anchor="lm")
    y += ph + 70 * k

    l1, l2 = title_lines(ev)
    f1 = fit(d, l1, F_BOLD, int(200 * k), maxw)
    f2 = fit(d, l2, F_BOLD, int(200 * k), maxw)
    d.text((x, y), l1, font=f1, fill=ACCENT, anchor="lt")
    y += f1.size * 0.95
    d.text((x, y), l2, font=f2, fill=CREAM, anchor="lt")
    y += f2.size * 0.95 + 20 * k
    sub = subtitle(ev)
    if sub:
        fs = fit(d, sub, F_BOLD, int(78 * k), maxw)
        d.text((x, y), sub, font=fs, fill=ACCENT, anchor="lt")
        y += fs.size * 1.1
    y += 25 * k

    fv = fit(d, f"@ {name.upper()}", F_MED, int(72 * k), maxw)
    d.text((x, y), f"@ {name.upper()}", font=fv, fill=CREAM, anchor="lt")
    y += fv.size * 1.15
    if addr:
        fa = fit(d, addr, F_MED, int(46 * k), maxw)
        d.text((x, y), addr, font=fa, fill=CREAM, anchor="lt")
        y += fa.size * 1.3
    y += 50 * k

    day = f"{DAYS[dt.weekday()]} {dt.day} {MONTHS_UP[dt.month - 1]}"
    fd = fit(d, day, F_BOLD, int(72 * k), maxw)
    d.text((x, y), day, font=fd, fill=CREAM, anchor="lt")
    y += fd.size * 1.1
    d.text((x, y), f"FROM {dt:%H:%M}", font=fd, fill=CREAM, anchor="lt")
    y += fd.size * 1.1 + 45 * k

    extra = tagline(ev)
    if extra:
        fe = fit(d, extra, F_MED, int(50 * k), maxw)
        d.text((x, y), extra, font=fe, fill=CREAM, anchor="lt")
    img.save(path, "JPEG", quality=92)


def render_story(ev, path):
    render(ev, path, 1080, 1920, 1.0, 330)


def render_feed(ev, path):
    render(ev, path, 1080, 1350, 0.78, 100)


def lang_line(ev):
    groups = set(ev.get("groups") or [ev.get("group", "")])
    parts = [GROUP_LANG_LINE[g] for g in GROUPS if g in groups and GROUP_LANG_LINE.get(g)]
    return "\n".join(parts)


def hashtags(ev):
    if is_party(ev):
        return PARTY_HASHTAGS
    tags = []
    for g in GROUPS:
        if g in set(ev.get("groups") or [ev.get("group", "")]):
            tags += [t for t in GROUP_HASHTAGS.get(g, "").split() if t not in tags]
    return " ".join(tags)


def cta(ev):
    if is_party(ev):
        return DEFAULT_CTA
    ctas = {GROUP_CTA.get(g, DEFAULT_CTA) for g in (ev.get("groups") or [ev.get("group", "")])}
    return ctas.pop() if len(ctas) == 1 else DEFAULT_CTA


def caption(ev):
    dt = datetime.fromisoformat(ev["dt"])
    day = f"{DAYS[dt.weekday()].capitalize()}, {dt.day} {MONTHS_LONG[dt.month - 1]}"
    head = "🎉 Language Exchange Party" if is_party(ev) else "🗣️ " + " ".join(title_lines(ev)).title() + (f" – {subtitle(ev).title()}" if subtitle(ev) else "")
    name, addr, _, _ = venue_info(ev)
    city = ev["city"] or "Stuttgart"
    place = ", ".join(x for x in (name, addr, "" if city.lower() in addr.lower() else city) if x)
    tl = tagline(ev)
    fee = f"✨ {tl}\n" if tl and "DM" not in tl else ""  # DM hint is spelled out in the CTA
    return (f"{head}\n\n📅 {day} · from {dt:%H:%M}\n📍 {place}\n{fee}\n"
            f"{lang_line(ev)}\n\n"
            f"{cta(ev)}\n\n{hashtags(ev)}")


# -------------------------------------------------------------- telegram ----
def tg(method, **kw):
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", timeout=60, **kw)
            break
        except requests.RequestException as e:
            log(f"Telegram {method}: {e} (attempt {attempt + 1}/3)")
            for v in (kw.get("files") or {}).values():
                v.seek(0)
            time.sleep(5)
    else:
        return {}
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


def tg_read_decisions(state, wait=0):
    """Reads button presses. wait>0 = long polling: returns as soon as a tap arrives."""
    res = tg("getUpdates", json={"offset": state["tg_offset"], "timeout": wait,
                                 "allowed_updates": ["callback_query", "message"]})
    updates = res.get("result", [])
    if updates:
        log(f"Telegram: {len(updates)} update(s)")
    decided = 0
    for u in updates:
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
                                        "text": "Approved" if action == "ok" else "Skipped"})
        tg("editMessageReplyMarkup", json={"chat_id": TG_CHAT, "message_id": cq["message"]["message_id"],
                                           "reply_markup": {"inline_keyboard": []}})
        tg("sendMessage", json={"chat_id": TG_CHAT, "reply_to_message_id": cq["message"]["message_id"],
                                "text": ("✅ Approved – posting to Instagram now…" if action == "ok"
                                         else "❌ Skipped – this event will NOT be posted on Instagram.")})
        log(f"{key}: {ev['status']}")
        decided += 1
    return decided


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
    media_id = r.json()["id"]
    try:
        link = requests.get(f"{base}/{media_id}", params={"fields": "permalink", "access_token": IG_TOKEN},
                            timeout=30).json().get("permalink", "")
    except requests.RequestException:
        link = ""
    return link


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
def push_now(msg):
    """Commit + push state/images immediately (only inside GitHub Actions)."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    import subprocess
    sh = lambda *c: subprocess.run(c, cwd=ROOT, capture_output=True, text=True)
    sh("git", "add", "state.json", "posts")
    if sh("git", "diff", "--cached", "--quiet").returncode:
        sh("git", "commit", "-q", "-m", msg)
        sh("git", "pull", "-q", "--rebase")
        r = sh("git", "push", "-q")
        log("pushed" if r.returncode == 0 else f"push failed: {r.stderr.strip()}")


def publish_approved(state, skip=()):
    """Publishes approved events. Events created in this run wait until their images are pushed."""
    now = datetime.now(timezone.utc)
    for key, ev in state["events"].items():
        if ev["status"] != "approved" or key in skip:
            continue
        if datetime.fromisoformat(ev["dt"]) <= now:
            ev["status"] = "expired"
            continue
        try:
            links = ev.setdefault("links", {})
            for rel in ev["files"]:
                if rel in ev["posted"]:
                    continue
                story = rel.endswith("story.jpg")
                links[rel] = ig_publish(raw_url(rel), story, None if story else ev["caption"])
                ev["posted"].append(rel)
            ev["status"] = "posted"
            lines = [f"✅ Successfully posted on Instagram: {ev['titles'][0]}"]
            for rel in ev["files"]:
                kind = "Story" if rel.endswith("story.jpg") else "Feed post"
                lines.append(f"• {kind}: {links.get(rel) or 'live'}")
            tg("sendMessage", json={"chat_id": TG_CHAT, "text": "\n".join(lines),
                                    "disable_web_page_preview": True})
            log(f"{key}: posted")
        except Exception as e:  # keep state, retry next run
            log(f"{key}: {e}")
            tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"⚠️ NOT posted – Instagram error for {ev['titles'][0]}. I'll retry automatically.\n\n{e}"[:4000]})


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
        new_keys = set()
        for key, ev in sorted(merged.items()):
            if key in state["events"] or seen & set(ev["ids"]):
                continue
            folder = POSTS / key
            folder.mkdir(parents=True, exist_ok=True)
            prepare_photo(ev, folder)
            files = [folder / "story.jpg", folder / "feed.jpg"]
            render_story(ev, files[0])
            render_feed(ev, files[1])
            state["events"][key] = {
                "status": "pending", "dt": ev["dt"], "titles": ev["titles"],
                "caption": caption(ev),
                "files": [str(p.relative_to(ROOT)) for p in files], "posted": []}
            state["seen_ids"].extend(ev["ids"])
            tg_send_for_approval(key, ev, files)
            new_keys.add(key)
            log(f"{key}: sent for approval")

        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))
        if new_keys:
            push_now("poster: new event images")  # so Instagram can fetch them right away
            new_keys = set() if os.environ.get("GITHUB_ACTIONS") else new_keys

        # 2) approved -> Instagram (incl. retries of earlier failures, once per Meetup check)
        publish_approved(state, skip=new_keys)
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))

        # 3) listen for taps until the next Meetup check -> react within seconds
        end = time.time() + LISTEN_SECONDS
        while TG_TOKEN and time.time() < end - 5:
            if tg_read_decisions(state, wait=int(min(50, end - time.time()))):
                publish_approved(state, skip=new_keys)
                STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))
                push_now("poster: update state")
    finally:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--preview":
        # local preview without any API: python poster.py --preview
        demo = merge_events([
            {"id": "1", "title": "Language Exchange Party", "url": "u1", "dt": "2030-01-15T19:00:00+01:00",
             "group": GROUPS[0], "venue": "VO BAR", "address": "Lange Str. 9", "city": "Stuttgart", "paid": False},
            {"id": "2", "title": "Language Exchange Party", "url": "u2", "dt": "2030-01-15T19:00:00+01:00",
             "group": GROUPS[1], "venue": "VO BAR", "address": "Lange Str. 9", "city": "Stuttgart", "paid": False},
            {"id": "3", "title": "Begegnungsraum Practise German Meetup (Christmas Edition))", "url": "u3", "dt": "2030-01-17T17:00:00+01:00",
             "group": GROUPS[0], "venue": "Breitscheidstraße 2f", "address": "", "city": "Stuttgart", "paid": False},
            {"id": "4", "title": "Intercambio de español", "url": "u4", "dt": "2030-01-20T19:00:00+01:00",
             "group": GROUPS[1], "venue": "Café Ché", "address": "Tübinger Str. 10", "city": "Stuttgart", "paid": False},
        ])
        Path("preview").mkdir(exist_ok=True)
        for k, ev in demo.items():
            render_story(ev, f"preview/{k}_story.jpg")
            render_feed(ev, f"preview/{k}_feed.jpg")
            print(k, ev["ids"], "party" if is_party(ev) else "story only")
            print(caption(ev), "\n")
    else:
        main()
