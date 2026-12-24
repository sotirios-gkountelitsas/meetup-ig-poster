"""Language tips: send the next tip to Telegram, publish it on Instagram (and Facebook) after ✅.

The GitHub workflow starts this script every ~90 seconds. Each run:
  1. reads your ✅ / ❌ taps from Telegram
  2. publishes approved tips as an Instagram carousel and, if FB_PAGE_ID/FB_PAGE_TOKEN are set,
     as a multi-photo post on the Facebook page
  3. if no tip is waiting and the last one was sent >= MIN_DAYS ago, sends the next tip
"""
import json, os, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from render import render

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"
MIN_DAYS = float(os.environ.get("TIPS_MIN_DAYS") or "3")  # 3 days -> about 2 tips per week

TG_TOKEN = os.environ.get("TIPS_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID") or "1562355617"
IG_TOKEN = os.environ.get("IG_TOKEN", "")
IG_DM_TOKEN = os.environ.get("IG_DM_TOKEN") or IG_TOKEN  # the system-user token also covers comments + messages
IG_USER_ID = os.environ.get("IG_USER_ID") or "17841423735641286"
TG_GROUP_ID = os.environ.get("TG_GROUP_ID", "")  # Telegram community group; gets the IG link every GROUP_DAYS
TG_GROUP_TOPIC_ID = os.environ.get("TG_GROUP_TOPIC_ID", "")  # forum topic inside the group (e.g. study tips)
GROUP_DAYS = float(os.environ.get("TIPS_GROUP_DAYS") or "14")  # 14 days -> about 2 tips per month
FB_PAGE_ID = os.environ.get("FB_PAGE_ID", "")
FB_PAGE_TOKEN = os.environ.get("FB_PAGE_TOKEN", "")
FB_LINK = os.environ.get("FB_LINK", "")  # on Facebook, replaces "Link in bio." in the caption
REPO = os.environ.get("GITHUB_REPOSITORY", "")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")


def log(*a):
    print("[tips]", *a, flush=True)


def now():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------- telegram ----
def tg(method, **kw):
    r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", timeout=60, **kw)
    if not r.ok:
        log("telegram error", method, r.text)
    return r.json()


def tg_send_tip(slug, slides, caption):
    files = {f"p{i}": open(p, "rb") for i, p in enumerate(slides)}
    media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(slides))]
    tg("sendMediaGroup", data={"chat_id": TG_CHAT, "media": json.dumps(media)}, files=files)
    for f in files.values():
        f.close()
    tg("sendMessage", json={
        "chat_id": TG_CHAT,
        "text": f"🗣 New language tip: {slug}\n\n{caption}"[:4000],
        "reply_markup": {"inline_keyboard": [[
            {"text": "✅ Post", "callback_data": f"ok:{slug}"},
            {"text": "❌ Skip", "callback_data": f"no:{slug}"}]]},
    })


def tg_read_decisions(state):
    info = tg("getWebhookInfo").get("result", {})
    log("telegram status: webhook=%r pending=%s allowed=%s last_error=%r" % (
        info.get("url"), info.get("pending_update_count"), info.get("allowed_updates"),
        info.get("last_error_message")))
    if info.get("url"):  # a webhook blocks getUpdates; remove it so taps reach this bot
        tg("deleteWebhook", json={"drop_pending_updates": False})
    # No stored offset: Telegram may restart update ids at a random (lower) number, and an
    # offset above them silently deletes the taps. Read everything unconfirmed, then confirm.
    res = tg("getUpdates", json={"timeout": 0,
                                 "allowed_updates": ["callback_query", "message", "my_chat_member"]})
    updates = res.get("result", [])
    log("telegram: %d update(s)%s" % (len(updates), " ids %s" % [u["update_id"] for u in updates] if updates else ""))
    if updates:
        last = max(u["update_id"] for u in updates)
        state["tg_offset"] = last
    for u in updates:
        cq = u.get("callback_query")
        if not cq or ":" not in cq.get("data", ""):
            for key in ("message", "my_chat_member"):
                if u.get(key):
                    c = u[key]["chat"]
                    log("chat id:", c["id"], c.get("type"), c.get("title", ""),
                        "| topic id:", u[key].get("message_thread_id", "-"))
            continue
        action, slug = cq["data"].split(":", 1)
        tip = state["tips"].get(slug)
        tg("answerCallbackQuery", json={"callback_query_id": cq["id"]})
        if not tip or tip["status"] != "pending":
            continue
        tip["status"] = "approved" if action == "ok" else "skipped"
        tg("editMessageReplyMarkup", json={"chat_id": TG_CHAT, "message_id": cq["message"]["message_id"],
                                           "reply_markup": {"inline_keyboard": []}})
        tg("sendMessage", json={"chat_id": TG_CHAT, "reply_to_message_id": cq["message"]["message_id"],
                                "text": "✅ Approved. Posting in a few minutes." if action == "ok" else "❌ Skipped."})
        log(slug, tip["status"])
    if updates:  # confirm, so the same taps are not read again
        tg("getUpdates", json={"offset": state["tg_offset"] + 1, "timeout": 0})


# -------------------------------------------------------------- instagram ----
def ig_base():
    host = "graph.instagram.com" if IG_TOKEN.startswith("IG") else "graph.facebook.com"
    return f"https://{host}/v23.0"


def ig_wait(cid):
    for _ in range(30):
        s = requests.get(f"{ig_base()}/{cid}", params={"fields": "status_code", "access_token": IG_TOKEN},
                         timeout=30).json()
        if s.get("status_code") == "FINISHED":
            return
        if s.get("status_code") == "ERROR":
            raise RuntimeError(f"IG processing error: {s}")
        time.sleep(4)


def ig_post(url, **data):
    r = requests.post(url, data={**data, "access_token": IG_TOKEN}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"IG error: {r.text}")
    return r.json()["id"]


def ig_publish_carousel(image_urls, caption):
    base = f"{ig_base()}/{IG_USER_ID}"
    children = []
    for u in image_urls:
        cid = ig_post(f"{base}/media", image_url=u, is_carousel_item="true")
        ig_wait(cid)
        children.append(cid)
    parent = ig_post(f"{base}/media", media_type="CAROUSEL", children=",".join(children), caption=caption)
    ig_wait(parent)
    return ig_post(f"{base}/media_publish", creation_id=parent)


# --------------------------------------------------------------- facebook ----
def fb_post(path, **data):
    r = requests.post(f"https://graph.facebook.com/v23.0/{path}",
                      data={**data, "access_token": FB_PAGE_TOKEN}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"FB error: {r.text}")
    return r.json()["id"]


def fb_caption(caption):
    if FB_LINK:
        return caption.replace("Link in bio.", f"Join us: {FB_LINK}")
    return caption.replace(" Link in bio.", "")


def fb_publish_album(image_urls, caption):
    """Multi-photo post on the page: upload photos unpublished, then attach them to one feed post."""
    ids = [fb_post(f"{FB_PAGE_ID}/photos", url=u, published="false") for u in image_urls]
    media = {f"attached_media[{i}]": json.dumps({"media_fbid": pid}) for i, pid in enumerate(ids)}
    return fb_post(f"{FB_PAGE_ID}/feed", message=fb_caption(caption), **media)


def ig_permalink(media_id):
    try:
        r = requests.get(f"{ig_base()}/{media_id}", params={"fields": "permalink", "access_token": IG_TOKEN},
                         timeout=30).json()
        return r.get("permalink", "")
    except Exception as e:
        log("permalink failed", e)
        return ""


def share_to_group(state, slug, tip, hook_slide):
    """Post slide 1 + the Instagram link in the community group, at most every GROUP_DAYS."""
    if not TG_GROUP_ID or not tip.get("ig_link"):
        return
    last = state.get("group_shared_at")
    if last and (now() - datetime.fromisoformat(last)).total_seconds() < GROUP_DAYS * 86400:
        return
    t = json.loads((ROOT / slug / "tip.json").read_text(encoding="utf-8"))
    hook = " ".join(h["text"] for h in t["hook"])
    text = f"🗣 Language tip #{t['number']}: {hook}\n\nSwipe through the tip on Instagram 👇\n{tip['ig_link']}"
    with open(hook_slide, "rb") as f:
        data = {"chat_id": TG_GROUP_ID, "caption": text}
        if TG_GROUP_TOPIC_ID:
            data["message_thread_id"] = TG_GROUP_TOPIC_ID
        res = tg("sendPhoto", data=data, files={"photo": f})
    if res.get("ok"):
        state["group_shared_at"] = now().isoformat()
        tip["group_shared"] = 1
        log("shared to group", slug)


def prompt_dm_text(tip):
    if tip.get("dm_text"):  # prompt too long for one DM: send a link to a page instead
        return tip["dm_text"].replace("{link}", tip.get("dm_link", ""))[:990]
    return (f"Hi! 👋 Here is the full prompt for Language Tip #{tip['number']}:\n\n{tip['prompt_full']}\n\n"
            "Copy it into ChatGPT, Claude or any AI app. Then come and practise with real people "
            "at our language exchange in Stuttgart! 🗣")[:990]


def dm_base():
    host = "graph.instagram.com" if IG_DM_TOKEN.startswith("IG") else "graph.facebook.com"
    return f"https://{host}/v23.0"


def handle_prompt_comments(state):
    """Comment PROMPT on a tip post -> the full prompt by DM (Instagram private reply, max 7 days)."""
    if not IG_DM_TOKEN:
        return
    errors = []
    for slug, st in state["tips"].items():
        if st.get("status") != "posted" or not st.get("ig_id") or not st.get("posted_at"):
            continue
        if (now() - datetime.fromisoformat(st["posted_at"])).total_seconds() > 6.5 * 86400:
            continue
        tip = json.loads((ROOT / slug / "tip.json").read_text(encoding="utf-8"))
        if not (tip.get("prompt_by_dm") or tip.get("dm_test")):
            continue
        done = set(st.get("dm_done", []))
        fails = st.setdefault("dm_fails", {})  # comment id -> [tries, time of last try]
        url = f"{dm_base()}/{st['ig_id']}/comments"
        params = {"fields": "id,text,username", "limit": 50, "access_token": IG_DM_TOKEN}
        while url:
            r = requests.get(url, params=params, timeout=30).json()
            if "error" in r:
                raise RuntimeError(f"read comments: {r['error'].get('message')}")
            log("comments read", slug, len(r.get("data", [])))
            for c in r.get("data", []):
                if c["id"] in done or "prompt" not in (c.get("text") or "").lower():
                    continue
                tries, last = fails.get(c["id"], [0, None])
                if tries >= 3 or (last and (now() - datetime.fromisoformat(last)).total_seconds() < 600):
                    continue
                res = requests.post(f"{dm_base()}/{IG_USER_ID}/messages", params={"access_token": IG_DM_TOKEN},
                                    json={"recipient": {"comment_id": c["id"]},
                                          "message": {"text": prompt_dm_text(tip)}}, timeout=30).json()
                if "error" in res:
                    fails[c["id"]] = [tries + 1, now().isoformat()]
                    errors.append(f"{slug}: {res['error'].get('message')} (code {res['error'].get('code')}/{res['error'].get('error_subcode')})")
                    continue
                fails.pop(c["id"], None)
                try:
                    requests.post(f"{dm_base()}/{c['id']}/replies", params={"access_token": IG_DM_TOKEN}, data={"message": "Sent you a DM 📩"}, timeout=30)
                except Exception as e:
                    log("public reply failed", c["id"], e)
                done.add(c["id"])
                st["dm_done"] = sorted(done)
                log("prompt DM sent", slug)
            url, params = r.get("paging", {}).get("next"), None
        if not fails:
            st.pop("dm_fails", None)
    if errors:
        raise RuntimeError("; ".join(errors))


def raw_url(path):
    rel = path.resolve().relative_to(ROOT.parent).as_posix()
    return f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{rel}"


# ------------------------------------------------------------------- main ----
def tip_folders():
    return sorted(p for p in ROOT.iterdir() if (p / "tip.json").exists())


def main():
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {"tg_offset": 0, "tips": {}}
    for f in tip_folders():
        state["tips"].setdefault(f.name, {"status": "new"})
    try:
        if not TG_TOKEN:
            log("TIPS_BOT_TOKEN missing"); return
        tg_read_decisions(state)
        if not TG_CHAT:
            log("TELEGRAM_CHAT_ID missing: send any message to the tips bot, then check this log."); return

        # publish approved tips
        for slug, tip in state["tips"].items():
            if tip["status"] != "approved" or (tip.get("retry_after") and now() < datetime.fromisoformat(tip["retry_after"])):
                continue
            folder = ROOT / slug
            slides = sorted((folder / "slides").glob("*.png"))
            caption = (folder / "caption.txt").read_text(encoding="utf-8")
            urls = [raw_url(p) for p in slides]
            try:
                tip["ig_id"] = ig_publish_carousel(urls, caption)
                tip["status"] = "posted"
                tip["posted_at"] = now().isoformat()
                tip.pop("error", None)
                tip.pop("retry_after", None)
            except Exception as e:
                log("publish failed", slug, e)
                tip["retry_after"] = (now() + timedelta(minutes=30)).isoformat()
                tip["error"] = str(e)[:500]
                tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"⚠️ Could not post {slug}:\n{str(e)[:500]}"})
                continue
            try:  # a notice that fails must never stop Facebook or the group share
                tip["ig_link"] = ig_permalink(tip["ig_id"])
                tg("sendMessage", json={"chat_id": TG_CHAT, "disable_web_page_preview": True,
                                        "text": f"📸 Posted on Instagram: {slug}\n{tip['ig_link']}\n\n"
                                                "Forward this link to WhatsApp if you like."})
            except Exception as e:
                log("instagram notice failed", slug, e)

        # Facebook: one attempt per tip after Instagram succeeded; a failure here never blocks Instagram
        for slug, tip in state["tips"].items():
            if tip.get("status") != "posted" or tip.get("fb_id") or tip.get("fb_error"):
                continue
            folder = ROOT / slug
            urls = [raw_url(p) for p in sorted((folder / "slides").glob("*.png"))]
            cap_file = folder / "caption_fb.txt"
            caption = (cap_file if cap_file.exists() else folder / "caption.txt").read_text(encoding="utf-8")
            if FB_PAGE_ID and FB_PAGE_TOKEN:
                try:
                    tip["fb_id"] = fb_publish_album(urls, caption)
                    tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"📘 Posted on Facebook: {slug}"})
                except Exception as e:
                    log("facebook failed", slug, e)
                    tip["fb_error"] = str(e)[:500]
                    tg("sendMessage", json={"chat_id": TG_CHAT,
                                            "text": f"⚠️ Instagram OK, but Facebook failed for {slug}:\n{str(e)[:500]}"})

        # Comment PROMPT -> full prompt by DM; an error here never blocks the rest
        try:
            handle_prompt_comments(state)
        except Exception as e:
            log("prompt DMs failed", e)
            warned = state.get("dm_error_warned_at")  # at most one warning per day
            if not warned or (now() - datetime.fromisoformat(warned)).total_seconds() > 86400:
                tg("sendMessage", json={"chat_id": TG_CHAT, "text": f"⚠️ Prompt DMs are not working:\n{str(e)[:500]}"})
                state["dm_error_warned_at"] = now().isoformat()

        # share the newest posted tip in the community group (at most every GROUP_DAYS)
        posted = [(t["posted_at"], s) for s, t in state["tips"].items() if t.get("status") == "posted" and t.get("posted_at")]
        if posted:
            slug = max(posted)[1]
            tip = state["tips"][slug]
            if not tip.get("group_shared"):
                try:
                    if not tip.get("ig_link") and tip.get("ig_id"):
                        tip["ig_link"] = ig_permalink(tip["ig_id"])
                    share_to_group(state, slug, tip, sorted((ROOT / slug / "slides").glob("*.png"))[0])
                except Exception as e:
                    log("group share failed", slug, e)

        # send the next tip
        if any(t["status"] in ("pending", "approved") for t in state["tips"].values()):
            return
        sent = [t["posted_at"] for t in state["tips"].values() if t.get("posted_at")]  # skipped tips don't count
        if sent and (now() - datetime.fromisoformat(max(sent))).total_seconds() < MIN_DAYS * 86400:
            return
        nxt = next((f for f in tip_folders() if state["tips"][f.name]["status"] == "new"), None)
        if not nxt:
            if not state.get("empty_warned"):
                tg("sendMessage", json={"chat_id": TG_CHAT, "text": "📭 No new language tips left. Time to add more."})
                state["empty_warned"] = True
            return
        state["empty_warned"] = False
        slides, caption = render(nxt)  # slides are committed by the workflow, so IG can fetch them later
        tg_send_tip(nxt.name, slides, caption)
        state["tips"][nxt.name].update(status="pending", sent_at=now().isoformat())
        log("sent", nxt.name)
    finally:
        STATE_FILE.write_text(json.dumps(state, indent=2))


if __name__ == "__main__":
    if "--preview" in sys.argv:
        for f in tip_folders():
            render(f)
        print("rendered", len(tip_folders()), "tips")
    else:
        main()
