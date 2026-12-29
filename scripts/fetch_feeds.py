#!/usr/bin/env python3
"""Fetch latest RSS/Atom items defined in feeds.json and update data/briefing.json.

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
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEEDS_FILE = ROOT / "feeds.json"
OUT_FILE = ROOT / "data" / "briefing.json"

USER_AGENT = "DailyRadarBot/1.0 (+https://github.com/aziozy/daily-radar)"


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

    root_name = local_name(root.tag)
    if root_name == "rss" or root_name == "RDF":
        entries = [el for el in root.iter() if local_name(el.tag) == "item"]
        for entry in entries[:limit]:
            title = strip_html(child_text(entry, "title"))
            link = child_text(entry, "link")
            if not title or not link:
                continue
            desc = child_text(entry, "description", "encoded", "summary")
            pub = child_text(entry, "pubDate", "date", "updated")
            items.append(
                {
                    "id": make_id(link),
                    "topic": feed_meta["topic"],
                    "platform": feed_meta["platform"],
                    "source": feed_meta["name"],
                    "date": parse_date(pub),
                    "duration": "RSS 订阅",
                    "title": title,
                    "summary": short_summary(desc) or f"来自 {feed_meta['name']} 的最新内容，点击原文查看详情。",
                    "tags": [feed_meta["platform"]],
                    "url": link,
                }
            )
    elif root_name == "feed":
        entries = [el for el in root if local_name(el.tag) == "entry"]
        for entry in entries[:limit]:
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
            desc = child_text(entry, "summary", "content")
            if not desc:
                for sub in entry.iter():
                    if local_name(sub.tag) == "description" and text_of(sub):
                        desc = text_of(sub)
                        break
            pub = child_text(entry, "published", "updated")
            items.append(
                {
                    "id": make_id(link),
                    "topic": feed_meta["topic"],
                    "platform": feed_meta["platform"],
                    "source": feed_meta["name"],
                    "date": parse_date(pub),
                    "duration": "视频更新" if feed_meta["platform"] == "YouTube" else "RSS 订阅",
                    "title": title,
                    "summary": short_summary(desc) or f"来自 {feed_meta['name']} 的最新更新，点击直达原文。",
                    "tags": [feed_meta["platform"]],
                    "url": link,
                }
            )

    return items


def main() -> int:
    config = json.loads(FEEDS_FILE.read_text(encoding="utf-8"))
    per_feed = int(config.get("max_items_per_feed", 4))
    max_total = int(config.get("max_total_items", 60))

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
                print(f"[ok] {name}: {len(parsed)} items")
            else:
                failed_sources.append(name)
                print(f"[empty] {name}")
        except (urllib.error.URLError, ET.ParseError, TimeoutError, Exception) as exc:
            failed_sources.append(name)
            print(f"[fail] {name}: {exc}", file=sys.stderr)

    if not fetched:
        print("[warn] no fresh items fetched; keeping existing briefing.json")
        return 0

    # Deduplicate by URL, keeping freshly fetched items first, then preserving older curated items
    seen: set[str] = set()
    merged: list[dict] = []
    for item in fetched + existing_data.get("items", []):
        url = item.get("url", "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        merged.append(item)

    merged.sort(key=lambda x: x.get("date", ""), reverse=True)
    merged = merged[:max_total]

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
    print(f"[done] wrote {len(merged)} items to {OUT_FILE} (ok={len(ok_sources)}, fail={len(failed_sources)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
