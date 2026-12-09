"""Turn tips/<nnn-slug>/tip.json into 5 slides (1080x1350) + caption.txt."""
import json, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
FONTS = ROOT.parent / "fonts"

W, H = 1080, 1350
BG = (18, 22, 38)
ORANGE = (255, 122, 26)
WHITE = (255, 255, 255)
GREY = (170, 176, 196)
CARD = (34, 40, 62)
HANDLE = "@stuttgart.languageexchange"
HASHTAGS = "#languagelearning #deutschlernen #learngerman #aprenderespañol #languageexchange #stuttgart #studytips"


def font(weight, size):
    return ImageFont.truetype(str(FONTS / f"Poppins-{weight}.ttf"), size)


def wrap(d, text, f, maxw):
    lines = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            t = (cur + " " + word).strip()
            if d.textlength(t, font=f) <= maxw:
                cur = t
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


def block(d, x, y, text, f, fill, maxw, gap=1.3):
    for ln in wrap(d, text, f, maxw):
        d.text((x, y), ln, font=f, fill=fill)
        y += int(f.size * gap)
    return y


def rich(d, x, y, text, f, maxw, gap=1.45):
    """Text where [brackets] are orange. Wraps word by word."""
    words, inside = [], False
    for w in text.split(" "):
        if w.startswith("["):
            inside = True
        words.append((w, ORANGE if inside else WHITE))
        if "]" in w:
            inside = False
    cx, line_h = x, int(f.size * gap)
    space = d.textlength(" ", font=f)
    for w, c in words:
        if w == "\n":
            continue
        wl = d.textlength(w, font=f)
        if cx > x and cx + wl > x + maxw:
            cx, y = x, y + line_h
        d.text((cx, y), w, font=f, fill=c)
        cx += wl + space
    return y + line_h


def base(label, n, total=5):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    pf = font("Bold", 30)
    tw = d.textlength(label, font=pf)
    d.rounded_rectangle((80, 80, 80 + tw + 56, 140), 30, fill=ORANGE)
    d.text((108, 90), label, font=pf, fill=WHITE)
    d.text((W - 80, 95), f"{n}/{total}", font=font("Medium", 30), fill=GREY, anchor="ra")
    d.text((80, H - 90), HANDLE, font=font("Medium", 28), fill=GREY)
    if n == 1:  # swipe cue only on the first slide
        d.text((W - 80, H - 90), "swipe for more", font=font("Medium", 28), fill=ORANGE, anchor="ra")
    return im, d


def render(folder):
    folder = Path(folder)
    t = json.loads((folder / "tip.json").read_text(encoding="utf-8"))
    out = folder / "slides"
    out.mkdir(exist_ok=True)
    label = f"LANGUAGE TIP #{t['number']}"
    files = []

    # 1 hook
    im, d = base(label, 1)
    y = 330
    for line in t["hook"]:
        y = block(d, 80, y, line["text"], font("Bold", 96), ORANGE if line.get("accent") else WHITE, 920, 1.15)
    block(d, 80, y + 60, t["hook_sub"], font("Medium", 42), GREY, 900, 1.35)
    files.append(("1_hook.png", im))

    # 2 research
    r = t["research"]
    im, d = base(label, 2)
    d.text((80, 200), r.get("title", "What research says"), font=font("Bold", 60), fill=WHITE)
    y = block(d, 80, 310, r["intro"], font("Medium", 42), GREY, 920, 1.35) + 30
    stats = r.get("stats") or []
    if stats:
        cw = (W - 160 - 40) // 2 if len(stats) == 2 else W - 160
        for i, s in enumerate(stats):
            x0 = 80 + i * (cw + 40)
            d.rounded_rectangle((x0, y, x0 + cw, y + 430), 32, fill=ORANGE if i == 0 else CARD)
            d.text((x0 + cw // 2, y + 60), s["value"], font=font("Bold", 130), fill=WHITE, anchor="ma")
            block(d, x0 + 35, y + 255, s["label"], font("Medium", 36), WHITE if i == 0 else GREY, cw - 70, 1.3)
        y += 430 + 50
    y = block(d, 80, y + (0 if stats else 40), r["text"], font("Bold", 44 if stats else 58), WHITE, 920, 1.35)
    block(d, 80, max(y + 40, 1150), "Source: " + r["source"], font("Medium", 30), GREY, 920)
    files.append(("2_research.png", im))

    # 3 how to
    im, d = base(label, 3)
    d.text((80, 200), "How to do it", font=font("Bold", 60), fill=WHITE)
    y = 340
    for i, step in enumerate(t["steps"], 1):
        d.ellipse((80, y, 170, y + 90), fill=ORANGE)
        d.text((125, y + 45), str(i), font=font("Bold", 50), fill=WHITE, anchor="mm")
        yy = block(d, 210, y + 8, step, font("Medium", 46), WHITE, 790, 1.35)
        y = max(yy, y + 110) + 60
    files.append(("3_how.png", im))

    # 4 prompt
    im, d = base(label, 4)
    d.text((80, 200), t.get("prompt_title", "Let AI help you"), font=font("Bold", 60), fill=WHITE)
    d.rounded_rectangle((80, 320, W - 80, 980), 32, fill=CARD)
    y = 380
    for para in t["prompt_short"]:
        y = rich(d, 130, y, para, font("Medium", 44), 820) + 25
    block(d, 80, 1030, "Copy the full prompt from the caption", font("Bold", 38), ORANGE, 920)
    files.append(("4_prompt.png", im))

    # 5 call to action
    im, d = base(label, 5)
    y = 360
    y = block(d, 80, y, t.get("cta_a", "Practise at home."), font("Bold", 84), WHITE, 920, 1.2)
    y = block(d, 80, y, t.get("cta_b", "Speak at our meetup."), font("Bold", 84), ORANGE, 920, 1.2)
    y = block(d, 80, y + 60, "Join our language exchange in Stuttgart. Link in bio.", font("Medium", 44), GREY, 900, 1.35)
    block(d, 80, y + 60, "Save this. Send it to a friend.", font("Bold", 40), WHITE, 920)
    files.append(("5_cta.png", im))

    for name, img in files:
        img.save(out / name, optimize=True)

    caption = (
        f"{t['caption_intro']}\n\n"
        f"📋 COPY THIS PROMPT (works in ChatGPT, Claude, any AI):\n\n{t['prompt_full']}\n\n"
        f"📚 Source: {r['source']}\n\n"
        "🗣 Practise at home, then speak with real people at our language exchange in Stuttgart. Link in bio.\n\n"
        "💾 Save this. 📲 Send it to a friend who is learning a language.\n\n"
        f"{HASHTAGS}"
    )
    (folder / "caption.txt").write_text(caption, encoding="utf-8")
    return [out / n for n, _ in files], caption


if __name__ == "__main__":
    for f in sys.argv[1:] or sorted(p for p in ROOT.iterdir() if (p / "tip.json").exists()):
        paths, _ = render(f)
        print(f, "->", len(paths), "slides")
