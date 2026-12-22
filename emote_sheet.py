"""Bounded, on-demand previews for Bilibili's public emote artwork."""
import base64
import hashlib
from io import BytesIO
import os
from pathlib import Path
import time

import httpx
from PIL import Image, ImageDraw, ImageFont

PAGE = 16
CACHE_BYTES = 64 * 1024 * 1024


def comment_tokens(content):
    """Only trust the platform's mapping for tokens actually in the visible text."""
    mapping = content.get("emote")
    if not isinstance(mapping, dict):
        return []
    text = content.get("message", "")[:500]
    items = []
    for name, raw in mapping.items():
        if not name or len(name) > 100 or name not in text or not isinstance(raw, dict):
            continue
        ident, pid = raw.get("id"), raw.get("package_id")
        if type(ident) is int and ident > 0 and type(pid) is int and pid > 0:
            items.append(dict(id=ident, pack_id=pid, name=name, url=raw.get("url")))
    return sorted(items, key=lambda item: text.find(item["name"]))[:64]


def image_dir(folder):
    root = Path(os.getenv("CACHE_DIRECTORY", folder)) / "emotes"
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def prune(root):
    now = time.time()
    size = 0
    files = []
    for path in root.glob("*.png"):
        try:
            stat = path.stat()
            files.append((stat.st_mtime, stat.st_size, path))
        except FileNotFoundError:
            continue
    for stamp, count, path in sorted(files, reverse=True):
        if now - stamp > 30 * 86400 or size + count > CACHE_BYTES:
            path.unlink(missing_ok=True)
        else:
            size += count


def thumbnail(src, root, folder, fetch, hits, deadline):
    from observation import picture_url, save
    if not isinstance(src, str):
        raise ValueError("missing emote artwork")
    url = picture_url(src)
    key = hashlib.sha256(url.encode()).hexdigest()
    cache = root / (key + ".png")
    try:
        with Image.open(cache, formats=["PNG"]) as im:
            result = im.convert("RGBA")
        hits.add("emote_images")
        return result
    except (OSError, ValueError):
        cache.unlink(missing_ok=True)
    if time.monotonic() >= deadline:
        raise TimeoutError()
    tmp = folder / f"emote-{key}-{os.getpid()}.part"
    try:
        fetch(url, tmp, 1_500_000, deadline=deadline)
        with Image.open(tmp, formats=["PNG", "WEBP", "GIF", "JPEG", "AVIF"]) as raw:
            if raw.width * raw.height > 4_000_000:
                raise ValueError("oversize emote")
            im = raw.convert("RGBA")
            im.thumbnail((152, 116), Image.Resampling.LANCZOS)
        buf = BytesIO()
        im.save(buf, "PNG")
        save(cache, buf.getvalue())
        return im
    finally:
        tmp.unlink(missing_ok=True)


def font(size):
    for path, idx in (("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
                      ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
                      ("msyh.ttc", 0)):
        try:
            return ImageFont.truetype(path, size, index=idx)
        except OSError:
            pass
    return ImageFont.load_default(size=size)


def render(out, items, folder, fetch, hits):
    """One JPEG, no Bilibili cookies, no user-supplied URLs. Strip URLs even in text-only mode."""
    sources = [item.pop("url", None) for item in items]
    if not items:
        return
    root = image_dir(folder)
    cols = min(len(items), 4)
    w, h = 214, 178
    sheet = Image.new("RGB", (cols*w, ((len(items)+cols-1)//cols)*h), "#eef2f7")
    draw = ImageDraw.Draw(sheet)
    fonts = {size: font(size) for size in (14, 16, 18, 21)}
    deadline = time.monotonic() + 10
    cached = 0
    for i, (item, url) in enumerate(zip(items, sources)):
        x, y = (i % cols)*w, (i // cols)*h
        draw.rounded_rectangle((x+4, y+4, x+w-4, y+h-4), radius=12, fill="white")
        draw.text((x+12, y+10), f"#{item['number']}", font=fonts[16], fill="#315f97", anchor="lt")
        if item.get("text_only"):
            draw.text((x+w//2, y+75), item["name"][:10], font=fonts[18], fill="#24374b", anchor="mm")
        else:
            try:
                im = thumbnail(url, root, folder, fetch, hits, deadline)
                # Upscale small 50px originals for inspection.
                scale = min(152/im.width, 116/im.height)
                if scale > 1:
                    im = im.resize((max(1, round(im.width*scale)), max(1, round(im.height*scale))), Image.Resampling.LANCZOS)
                sheet.paste(im, (x+(w-im.width)//2, y+75-im.height//2), im)
                cached += 1
            except (ValueError, OSError, httpx.HTTPError, Image.DecompressionBombError):
                item["image_failed"] = True
                draw.text((x+w//2, y+75), "?", font=fonts[21], fill="#7d8894", anchor="mm")
        label = " ".join(item["name"].split())
        for size in (21, 18, 16, 14):
            if draw.textlength(label, font=fonts[size]) <= w-18:
                break
        else:
            label = label[:12]+"…"
        draw.text((x+w//2, y+151), label, font=fonts[size], fill="#172638", anchor="mm")
    if cached:
        prune(root)
    buf = BytesIO()
    sheet.save(buf, "JPEG", quality=90, optimize=True)
    out["emote_sheet"] = base64.b64encode(buf.getvalue()).decode("ascii")


def attach(job, out, key, folder, fetch, hits):
    data = out[key]
    unique = {}
    for row in data["sample"]:
        tokens = row.pop("_emotes", [])
        if not job.get("comment_emotes"):
            continue
        for token in tokens:
            ident = token["id"]
            if ident not in unique:
                unique[ident] = dict(token, number=len(unique)+1, refs=[])
            refs = unique[ident]["refs"]
            ref = row["number"] if key == "comments" else row["id"]
            if ref not in refs:
                refs.append(ref)
    if not job.get("comment_emotes"):
        return
    offset = job.get("emote_offset", 0)
    items = list(unique.values())[offset:offset+PAGE]
    data["emotes"] = dict(items=items, total=len(unique), refs="comment_number" if key == "comments" else "reply_id",
                          next_offset=offset+PAGE if offset+PAGE < len(unique) else None)
    render(out, items, folder, fetch, hits)
