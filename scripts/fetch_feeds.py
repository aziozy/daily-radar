#!/usr/bin/env python3
"""Fetch latest RSS/Atom items (including cover images) defined in feeds.json and update data/briefing.json.

Uses Python standard library only so GitHub Actions runs fast with zero extra dependencies.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEEDS_FILE = ROOT / "feeds.json"
OUT_FILE = ROOT / "data" / "briefing.json"

USER_AGENT = "DailyRadarBot/1.2 (+https://github.com/aziozy/daily-radar)"
IMG_RE = re.compile(r"""<img[^>]+src=["']([^"']+)["']""", re.IGNORECASE)
YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})")

GOSSIP_KEYWORDS = (
    "divorce", "dating", "wedding", "arrest", "lawsuit", "sued", "charged",
    "scandal", "apologiz", "red carpet", "outfit", "fashion", "makeup",
    "pregnant", "baby bump", "breakup", "boyfriend", "girlfriend", "feud",
    "obituary", "dies at", "dead at", "funeral", "sex abuse", "sexual assault",
    "rape", "extradit", "gayo daejeon", "circle chart", "box office lawsuit",
    "interview:", "talks about", "responds to", "slams", "claps back",
    "离婚", "恋情", "绯闻", "红毯", "穿搭", "被捕", "起诉", "道歉", "去世",
)

UPCOMING_RE = re.compile(
    r"(trailer|teaser|upcoming|premiere|release date|first look|lineup|slate|"
    r"coming soon|season \d+ announcement|2027|renewed for|in theaters soon|"
    r"预告|即将上线|定档|新片单|开播|前瞻)",
    re.IGNORECASE,
)

CLASSIC_RE = re.compile(
    r"(classic|great movie|criterion|retrospective|anniversary|rewatch|"
    r"throwback|masterpiece|timeless|underrated|hidden gem|forgotten|"
    r"\b19[2-9]\d\b|\b200\d\b|\b201[0-9]\b|老片|老剧|经典|重温|冷门佳作)",
    re.IGNORECASE,
)


def is_gossip(title: str, summary: str) -> bool:
    blob = f"{title} {summary}".lower()
    return any(kw in blob for kw in GOSSIP_KEYWORDS)


def classify_drama(title: str, summary: str) -> str:
    blob = f"{title} {summary}"
    if UPCOMING_RE.search(blob):
        return "即将上线"
    if CLASSIC_RE.search(blob):
        return "老片/老剧"
    return "热映/热播"


CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def is_mostly_chinese(text: str) -> bool:
    if not text:
        return True
    cjk = len(CJK_RE.findall(text))
    alpha = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return cjk >= 4 and cjk >= alpha * 0.25


def translate_to_zh(text: str, timeout: int = 8) -> str:
    text = (text or "").strip()
    if not text or is_mostly_chinese(text):
        return text
    try:
        q = urllib.parse.quote(text[:500])
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=auto&tl=zh-CN&dt=t&q={q}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        translated = "".join(part[0] for part in (payload[0] or []) if part and part[0])
        return translated.strip() or text
    except Exception:
        return text


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def short_summary(text: str, limit: int = 160) -> str:
    text = strip_html(text)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def parse_date(raw: str | None) -> str:
    if not raw:
        return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    raw = raw.strip()
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
    except Exception:
        pass
    m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    if m:
        return m.group(1)
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def make_id(url: str) -> str:
    return "rss-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def text_of(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return (elem.text or "").strip()


def local_name(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def clean_image_url(url: str) -> str:
    url = html.unescape((url or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    if not url.startswith(("https://", "http://")):
        return ""
    # Skip tiny tracking pixels / avatar icons
    low = url.lower()
    if any(skip in low for skip in ("1x1", "pixel", "spacer", "gravatar", "feedburner")):
        return ""
    return url


def youtube_thumb(url: str) -> str:
    if "youtube.com" in url or "youtu.be" in url:
        m = YT_ID_RE.search(url)
        if m:
            return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
    return ""


def extract_image(entry: ET.Element, link: str, raw_html_candidates: list[str]) -> str:
    # 1. Explicit media:thumbnail / media:content / enclosure
    for el in entry.iter():
        ln = local_name(el.tag)
        if ln == "thumbnail":
            cand = clean_image_url(el.attrib.get("url", ""))
            if cand:
                return cand
        elif ln == "content" and ("url" in el.attrib):
            mtype = el.attrib.get("type", "").lower()
            medium = el.attrib.get("medium", "").lower()
            if not mtype or mtype.startswith("image/") or medium == "image":
                cand = clean_image_url(el.attrib.get("url", ""))
                if cand:
                    return cand
        elif ln == "enclosure":
            mtype = el.attrib.get("type", "").lower()
            if mtype.startswith("image/"):
                cand = clean_image_url(el.attrib.get("url", ""))
                if cand:
                    return cand

    # 2. First <img> in description/content HTML
    for blob in raw_html_candidates:
        if not blob:
            continue
        m = IMG_RE.search(html.unescape(blob))
        if m:
            cand = clean_image_url(m.group(1))
            if cand:
                return cand

    # 3. YouTube deterministic high-res thumbnail fallback
    return youtube_thumb(link)


def fetch_xml(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed(xml_bytes: bytes, feed_meta: dict, limit: int) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items: list[dict] = []

    def child_text(parent: ET.Element, *names: str) -> str:
        name_set = set(names)
        for ch in parent:
            if local_name(ch.tag) in name_set:
                val = text_of(ch)
                if val:
                    return val
        return ""

    def all_child_texts(parent: ET.Element, *names: str) -> list[str]:
        name_set = set(names)
        return [text_of(ch) for ch in parent if local_name(ch.tag) in name_set and text_of(ch)]

    def build_item(title: str, link: str, raw_blobs: list[str], pub: str, entry: ET.Element, default_dur: str) -> dict | None:
        desc = raw_blobs[0] if raw_blobs else ""
        summary_en = short_summary(desc)
        if feed_meta["topic"] == "drama" and is_gossip(title, summary_en):
            return None

        subtag = ""
        tags = [feed_meta["platform"]]
        if feed_meta["topic"] == "drama":
            subtag = classify_drama(title, summary_en)
            tags.append(subtag)

        zh_title = translate_to_zh(title)
        zh_summary = (
            translate_to_zh(summary_en)
            if summary_en
            else f"来自 {feed_meta['name']} 的最新内容，点击原文查看详情。"
        )

        image = extract_image(entry, link, raw_blobs)
        item = {
            "id": make_id(link),
            "topic": feed_meta["topic"],
            "platform": feed_meta["platform"],
            "source": feed_meta["name"],
            "date": parse_date(pub),
            "duration": subtag or default_dur,
            "title": zh_title,
            "summary": zh_summary,
            "tags": tags,
            "url": link,
        }
        if subtag:
            item["subtag"] = subtag
        if image:
            item["image"] = image
        return item

    scan_cap = limit * 4 if feed_meta["topic"] == "drama" else limit * 2
    root_name = local_name(root.tag)
    if root_name in ("rss", "RDF"):
        entries = [el for el in root.iter() if local_name(el.tag) == "item"]
        for entry in entries[:scan_cap]:
            if len(items) >= limit:
                break
            title = strip_html(child_text(entry, "title"))
            link = child_text(entry, "link")
            if not title or not link:
                continue
            raw_blobs = all_child_texts(entry, "description", "encoded", "summary", "content")
            pub = child_text(entry, "pubDate", "date", "updated")
            built = build_item(title, link, raw_blobs, pub, entry, "RSS 订阅")
            if built:
                items.append(built)

    elif root_name == "feed":
        entries = [el for el in root if local_name(el.tag) == "entry"]
        for entry in entries[:scan_cap]:
            if len(items) >= limit:
                break
            title = strip_html(child_text(entry, "title"))
            link = ""
            for ch in entry:
                if local_name(ch.tag) == "link":
                    href = ch.attrib.get("href", "").strip()
                    rel = ch.attrib.get("rel", "alternate")
                    if href and (rel == "alternate" or not link):
                        link = href
            if not title or not link:
                continue
            raw_blobs = all_child_texts(entry, "summary", "content")
            if not raw_blobs:
                for sub in entry.iter():
                    if local_name(sub.tag) == "description" and text_of(sub):
                        raw_blobs.append(text_of(sub))
                        break
            pub = child_text(entry, "published", "updated")
            default_dur = "视频更新" if feed_meta["platform"] == "YouTube" else "RSS 订阅"
            built = build_item(title, link, raw_blobs, pub, entry, default_dur)
            if built:
                items.append(built)

    return items


def main() -> int:
    config = json.loads(FEEDS_FILE.read_text(encoding="utf-8"))
    per_feed = int(config.get("max_items_per_feed", 4))
    max_total = int(config.get("max_total_items", 72))

    existing_data = {"items": [], "digest": [], "issue": 1}
    if OUT_FILE.exists():
        try:
            existing_data = json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[warn] could not read existing briefing: {exc}", file=sys.stderr)

    fetched: list[dict] = []
    ok_sources: list[str] = []
    failed_sources: list[str] = []

    for meta in config.get("feeds", []):
        name = meta["name"]
        url = meta["url"]
        try:
            raw = fetch_xml(url, timeout=15)
            parsed = parse_feed(raw, meta, per_feed)
            if parsed:
                fetched.extend(parsed)
                ok_sources.append(name)
                with_img = sum(1 for x in parsed if x.get("image"))
                print(f"[ok] {name}: {len(parsed)} items ({with_img} with images)")
            else:
                failed_sources.append(name)
                print(f"[empty] {name}")
        except (urllib.error.URLError, ET.ParseError, TimeoutError, Exception) as exc:
            failed_sources.append(name)
            print(f"[fail] {name}: {exc}", file=sys.stderr)

    if not fetched:
        print("[warn] no fresh items fetched; keeping existing briefing.json")
        return 0

    # Backfill thumbnails, filter old gossip, and translate any untranslated existing items
    existing_items = []
    for it in existing_data.get("items", []):
        if it.get("topic") == "drama" and is_gossip(it.get("title", ""), it.get("summary", "")):
            continue
        if not it.get("image"):
            yt_img = youtube_thumb(it.get("url", ""))
            if yt_img:
                it["image"] = yt_img
        if it.get("topic") == "drama" and not it.get("subtag"):
            it["subtag"] = classify_drama(it.get("title", ""), it.get("summary", ""))
            tags = list(it.get("tags") or [])
            if it["subtag"] not in tags:
                tags.append(it["subtag"])
            it["tags"] = tags
        existing_items.append(it)

    # Deduplicate by URL, preferring freshly fetched items (so images & translations stay fresh)
    seen: set[str] = set()
    merged: list[dict] = []
    for item in fetched + existing_items:
        url = item.get("url", "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        merged.append(item)

    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    merged = merged[:max_total]

    # Translate any remaining English items carried over from earlier runs
    for item in merged:
        if not is_mostly_chinese(item.get("title", "")):
            item["title"] = translate_to_zh(item["title"])
        if not is_mostly_chinese(item.get("summary", "")):
            item["summary"] = translate_to_zh(item["summary"])

    now_cst = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    issue = int(existing_data.get("issue", 1))
    last_date = existing_data.get("updated_date", "")
    today_str = now_cst.strftime("%Y-%m-%d")
    if last_date and last_date != today_str:
        issue += 1

    output = {
        "issue": issue,
        "updated_date": today_str,
        "updated_at": now_cst.strftime("%Y-%m-%d %H:%M CST"),
        "ok_sources": ok_sources,
        "failed_sources": failed_sources,
        "digest": existing_data.get("digest", []),
        "items": merged,
    }

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    total_img = sum(1 for x in merged if x.get("image"))
    print(f"[done] wrote {len(merged)} items ({total_img} with images) to {OUT_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
