#!/usr/bin/env python3
"""Fetch real store deals (RSS) and optional Facebook Marketplace listings.

Uses only the Python standard library so GitHub Actions runs with zero pip installs.
"""
import html
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

RSS_FEEDS = [
    ("Slickdeals Frontpage", "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Popular", "https://slickdeals.net/newsearch.php?mode=popdeals&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Feedburner", "https://feeds.feedburner.com/SlickdealsnetFP"),
    ("Slickdeals Hot", "https://feeds.feedburner.com/SlickdealsnetHT"),
    ("Slickdeals Amazon", "https://slickdeals.net/newsearch.php?q=amazon&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Walmart", "https://slickdeals.net/newsearch.php?q=walmart&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Target", "https://slickdeals.net/newsearch.php?q=target&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Best Buy", "https://slickdeals.net/newsearch.php?q=best+buy&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Tech", "https://slickdeals.net/newsearch.php?q=tech&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Tools", "https://slickdeals.net/newsearch.php?q=tools&searcharea=deals&searchin=first&rss=1"),
    ("Slickdeals Gaming", "https://slickdeals.net/newsearch.php?q=gaming&searcharea=deals&searchin=first&rss=1"),
    ("TechBargains", "https://www.techbargains.com/rss.xml"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SnagRadarBot/1.0; +https://pages.github.com)"
}

CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
MEDIA_NS = "{http://search.yahoo.com/mrss/}"


def normalize_url(u):
    if not u:
        return ""
    u = html.unescape(u.strip())
    if u.startswith("//"):
        return "https:" + u
    return u if u.startswith(("http://", "https://")) else ""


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


def extract_original_price(text, sale_price):
    if sale_price is None or sale_price <= 0:
        return None
    patterns = [
        r"(?:was|reg\.?|regularly|orig\.?|originally|msrp|list(?:\s+price)?|retail|normally|valued\s+at)\s*[:\s]*\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)",
        r"\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)\s*value\b",
        r"(?:vs\.?|instead\s+of|down\s+from)\s*\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            val = float(m.group(1).replace(",", ""))
            if sale_price < val <= sale_price * 10:
                return round(val, 2)
    m_save = re.search(
        r"(?:save\s+\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)|\$([0-9]{1,4}(?:,[0-9]{3})*(?:\.[0-9]{2})?)\s+off\b)",
        text,
        re.IGNORECASE,
    )
    if m_save:
        raw = m_save.group(1) or m_save.group(2)
        saved = float(raw.replace(",", ""))
        if 0 < saved <= sale_price * 9:
            return round(sale_price + saved, 2)
    return None


def extract_code(text):
    m = re.search(r"(?:code|coupon|promo)[:\s]+([A-Z0-9]{4,18})\b", text, re.IGNORECASE)
    if not m:
        return ""
    candidate = m.group(1).upper()
    if candidate in ("FROM", "WITH", "ONLY", "FREE", "THIS", "YOUR", "SAVE"):
        return ""
    return candidate


def find_img_in_html(raw):
    if not raw:
        return ""
    for pat in (
        r'data-src=["\']([^"\']+)["\']',
        r'<img[^>]+src=["\']([^"\']+)["\']',
    ):
        for m in re.finditer(pat, raw, re.IGNORECASE):
            u = normalize_url(m.group(1))
            if u and not any(bad in u.lower() for bad in ("1x1", "pixel", "spacer", "badge", "sprite")):
                return u
    return ""


def extract_image(item, raw_desc, raw_content):
    for tag in (f"{MEDIA_NS}content", f"{MEDIA_NS}thumbnail", "enclosure"):
        node = item.find(tag)
        if node is not None and node.attrib.get("url"):
            u = normalize_url(node.attrib["url"])
            if u:
                return u
    return find_img_in_html(raw_content) or find_img_in_html(raw_desc)


def fetch_og_image(url):
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=8) as resp:
            chunk = resp.read(65536).decode("utf-8", errors="ignore")
        m = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            chunk,
            re.IGNORECASE,
        )
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                chunk,
                re.IGNORECASE,
            )
        return normalize_url(m.group(1)) if m else ""
    except Exception:
        return ""


def strip_html(text):
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def fetch_rss_deals():
    deals = []
    seen = set()
    og_budget = 60

    for feed_name, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
            items = root.findall(".//item")
            print(f"[ok] {feed_name}: {len(items)} items")
        except Exception as exc:
            print(f"[warn] Skipping {feed_name}: {exc}")
            continue

        for item in items[:600]:
            title = strip_html(item.findtext("title") or "")
            link = (item.findtext("link") or "").strip()
            raw_desc = item.findtext("description") or ""
            raw_content = item.findtext(f"{CONTENT_NS}encoded") or ""
            desc = strip_html(raw_desc or raw_content)[:260]
            if not title or not link or link in seen:
                continue
            seen.add(link)

            img_url = extract_image(item, raw_desc, raw_content)
            if not img_url and og_budget > 0:
                img_url = fetch_og_image(link)
                og_budget -= 1

            combined = f"{title} {desc} {link}"
            price = extract_price(title) or extract_price(desc)
            original_price = extract_original_price(f"{title} {desc}", price)
            pub_raw = (item.findtext("pubDate") or "").strip()
            published_at = datetime.now(timezone.utc).isoformat()
            if pub_raw:
                try:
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
                "originalPrice": original_price,
                "code": extract_code(combined),
                "url": link,
                "image": img_url,
                "publishedAt": published_at,
                "votesWorks": 0,
                "votesExpired": 0,
            })
    return deals


def fetch_marketplace_optional():
    """Pulls Facebook Marketplace listings only if SERPAPI_KEY is set in GitHub Secrets."""
    api_key = os.environ.get("SERPAPI_KEY", "").strip()
    if not api_key:
        return []
    location = os.environ.get("FB_LOCATION", "Menifee, CA").strip()
    query = os.environ.get("FB_QUERY", "tools electronics furniture").strip()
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
    for i, item in enumerate(payload.get("marketplace_results", [])[:25]):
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


def push_to_cloudflare(deals):
    worker_url = os.environ.get("CF_WORKER_URL", "").strip()
    sync_key = os.environ.get("CF_SYNC_KEY", "").strip()
    if not worker_url or not sync_key:
        print("[info] CF_WORKER_URL or CF_SYNC_KEY not set; skipping Cloudflare sync")
        return
    for i in range(0, len(deals), 150):
        chunk = deals[i:i + 150]
        body = json.dumps({"deals": chunk}).encode("utf-8")
        req = urllib.request.Request(
            worker_url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {sync_key}",
                "User-Agent": HEADERS["User-Agent"],
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                print(f"[ok] Synced {len(chunk)} deals to Cloudflare ({resp.status})")
        except Exception as exc:
            print(f"[warn] Cloudflare sync failed: {exc}")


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
    push_to_cloudflare(deals)


if __name__ == "__main__":
    main()
