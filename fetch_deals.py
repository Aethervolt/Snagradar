#!/usr/bin/env python3
"""Fetch real store deals (RSS) and optional Facebook Marketplace listings into deals.json.

Uses only the Python standard library so GitHub Actions runs it with zero pip installs.
"""
import html
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

RSS_FEEDS = [
    ("Slickdeals Frontpage", "https://feeds.feedburner.com/SlickdealsnetFP"),
    ("DealNews Recent", "https://www.dealnews.com/rss/"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SnagRadarBot/1.0; +https://pages.github.com)"
}


def detect_source(text):
    t = text.lower()
    if "amazon" in t or "amzn" in t:
        return "Amazon"
    if "walmart" in t:
        return "Walmart"
    if "target" in t:
        return "Target"
    if "best buy" in t or "bestbuy" in t:
        return "Best Buy"
    return "Other Store"


def detect_category(text):
    t = text.lower()
    if any(k in t for k in ("laptop", "tv", "headphone", "airpod", "ssd", "monitor", "tablet", "phone", "usb", "charger")):
        return "Electronics"
    if any(k in t for k in ("xbox", "playstation", "ps5", "nintendo", "switch", "steam", "gaming", "controller")):
        return "Gaming"
    if any(k in t for k in ("drill", "saw", "dewalt", "milwaukee", "makita", "ryobi", "tool", "wrench")):
        return "Tools"
    if any(k in t for k in ("air fryer", "coffee", "blender", "pan", "instant pot", "kitchen", "microwave")):
        return "Kitchen"
    if any(k in t for k in ("bike", "ebike", "tent", "cooler", "patio", "grill", "outdoor", "camp")):
        return "Bikes & Outdoor"
    if any(k in t for k in ("sofa", "desk", "chair", "sheet", "pillow", "vacuum", "lamp", "mattress", "rug")):
        return "Home"
    return "Deals"


def extract_price(text):
    m = re.search(r"\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)", text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def extract_code(text):
    m = re.search(r"(?:code|coupon|promo)[:\s]+([A-Z0-9]{4,18})\b", text, re.IGNORECASE)
    if not m:
        return ""
    candidate = m.group(1).upper()
    if candidate in ("FROM", "WITH", "ONLY", "FREE", "THIS", "YOUR", "SAVE"):
        return ""
    return candidate


def extract_image(item, raw_desc):
    ns_media = "{http://search.yahoo.com/mrss/}"
    for tag in (f"{ns_media}content", f"{ns_media}thumbnail", "enclosure"):
        node = item.find(tag)
        if node is not None and node.attrib.get("url"):
            u = node.attrib["url"]
            if u.startswith("http"):
                return u
    img_match = re.search(r'<img[^>]+src=["\'](https?://[^"\']+)["\']', raw_desc or "", re.IGNORECASE)
    return img_match.group(1) if img_match else ""


def strip_html(text):
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def fetch_rss_deals():
    deals = []
    seen = set()
    for feed_name, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
        except Exception as exc:
            print(f"[warn] Skipping {feed_name}: {exc}")
            continue

        for item in root.findall(".//item")[:25]:
            title = strip_html(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            raw_desc = item.findtext("description") or ""
            desc = strip_html(raw_desc)[:220]
            if not title or not link or link in seen:
                continue
            seen.add(link)

            combined = f"{title} {desc} {link}"
            price = extract_price(title) or extract_price(desc)
            pub_raw = (item.findtext("pubDate") or "").strip()
            published_at = datetime.now(timezone.utc).isoformat()
            if pub_raw:
                try:
                    from email.utils import parsedate_to_datetime
                    published_at = parsedate_to_datetime(pub_raw).astimezone(timezone.utc).isoformat()
                except Exception:
                    pass

            deals.append({
                "id": f"rss-{abs(hash(link)) % 10**10}",
                "source": detect_source(combined),
                "isMarketplace": False,
                "category": detect_category(combined),
                "title": title,
                "description": desc,
                "price": price,
                "originalPrice": None,
                "code": extract_code(combined),
                "url": link,
                "image": extract_image(item, raw_desc),
                "publishedAt": published_at,
                "votesWorks": 0,
                "votesExpired": 0,
            })
    return deals


def fetch_marketplace_optional():
    """Optional: pulls Facebook Marketplace listings only if SERPAPI_KEY is set in GitHub Secrets."""
    api_key = os.environ.get("SERPAPI_KEY", "").strip()
    if not api_key:
        return []
    location = os.environ.get("FB_LOCATION", "Menifee, CA").strip()
    query = os.environ.get("FB_QUERY", "deals").strip()
    params = urllib.parse.urlencode({
        "engine": "facebook_marketplace",
        "q": query,
        "location": location,
        "api_key": api_key,
    })
    url = f"https://serpapi.com/search.json?{params}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[warn] Marketplace fetch skipped: {exc}")
        return []

    out = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for i, item in enumerate(payload.get("marketplace_results", [])[:20]):
        title = item.get("title") or ""
        link = item.get("link") or ""
        if not title:
            continue
        price_val = None
        raw_p = str(item.get("price") or "")
        m = re.search(r"([0-9]+(?:,[0-9]{3})*(?:\.[0-9]{2})?)", raw_p)
        if m:
            price_val = float(m.group(1).replace(",", ""))
        out.append({
            "id": f"fb-{i}-{abs(hash(link or title)) % 10**8}",
            "source": "Facebook Marketplace",
            "isMarketplace": True,
            "category": detect_category(title),
            "title": title,
            "description": item.get("location") or location,
            "price": price_val,
            "originalPrice": None,
            "code": "",
            "condition": item.get("condition") or "Used",
            "city": item.get("location") or location,
            "distanceMi": None,
            "url": link,
            "image": item.get("thumbnail") or "",
            "publishedAt": now_iso,
            "votesWorks": 0,
            "votesExpired": 0,
        })
    return out


def main():
    deals = fetch_marketplace_optional() + fetch_rss_deals()
    output = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "count": len(deals),
        "deals": deals,
    }
    with open("deals.json", "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)
    print(f"Wrote {len(deals)} real deals to deals.json")


if __name__ == "__main__":
    main()
