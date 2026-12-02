"""Fetch allowlisted public UOWD website page text into the website RAG index.

Usage: python scripts/ingest_uowd_pages.py
Rules: strict www.uowdubai.ac.ae HTTPS host, manual allowlist, no redirects outside the host,
small excerpts, no paywalled/intranet pages, and preserve fetched_at + URL for provenance.
Do not ship scraped pages as invented "verified" data when fetch fails.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html.parser
import json
import pathlib
import sys
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCE = ROOT / "data" / "curated" / "website_seeds.json"
OUTPUT = ROOT / "data" / "processed" / "website_pages.jsonl"
HOST = "www.uowdubai.ac.ae"

class TextExtractor(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden = 0
        self.pieces = []
        self.title = []
        self.in_title = False
        self.tags = {"script", "style", "noscript", "nav", "footer", "header", "form"}

    def handle_starttag(self, tag, attrs):
        if tag in self.tags:
            self.hidden += 1
        if tag == "title":
            self.in_title = True
        if tag in ("p", "h1", "h2", "h3", "li") and self.hidden == 0:
            self.pieces.append("\n")

    def handle_endtag(self, tag):
        if tag in self.tags and self.hidden:
            self.hidden -= 1
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        value = " ".join(data.split())
        if value and self.in_title:
            self.title.append(value)
        if value and not self.hidden:
            self.pieces.append(value + " ")


def safe_url(url: str) -> bool:
    p = urllib.parse.urlparse(url)
    return (p.scheme == "https" and p.hostname == HOST and not p.username and not p.password
            and p.port in (None, 443) and not p.path.startswith("/admin") and not p.fragment)

class GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl):
            raise ValueError("Redirect outside approved host")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(row: dict, opener=None) -> dict:
    url = row["url"]
    if not safe_url(url):
        raise ValueError("URL not allowlisted")
    opener = opener or urllib.request.build_opener(GuardedRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "UOWD-MAAI904-classroom-research/1.0"})
    with opener.open(req, timeout=12) as resp:
        final_url = resp.url
        if not safe_url(final_url):
            raise ValueError("Unapproved response host")
        if "text/html" not in resp.headers.get("Content-Type", ""):
            raise ValueError("Not an HTML page")
        raw = resp.read(300_000).decode("utf-8", "replace")
    ex = TextExtractor()
    ex.feed(raw)
    text = " ".join("".join(ex.pieces).split())[:7000]
    if len(text) < 140:
        raise ValueError("Too little visible text to index")
    return {"id": "WEB-" + hashlib.sha256(url.encode()).hexdigest()[:12], "url": final_url,
            "title": " ".join(ex.title)[:180] or row["title"], "department": row["department"],
            "text": text, "verified": True, "audience": ["visitor", "student", "staff"],
            "fetched_at": dt.date.today().isoformat(), "source_type": "public_web_page"}


def main():
    rows = json.loads(SOURCE.read_text(encoding="utf-8"))
    done = []
    for row in rows:
        try:
            item = fetch(row)
            # Short source-grounded chunks improve retrieval and let the agent cite a specific excerpt.
            words = item.pop("text").split()
            for start in range(0, len(words), 160):
                fragment = " ".join(words[start:start+190])
                if len(fragment) < 100:
                    continue
                chunk = {**item, "id": item["id"] + "-" + str(start // 160), "text": fragment}
                done.append(chunk)
            print("FETCHED", item["url"])
        except Exception as exc:
            print("SKIPPED", row["url"], type(exc).__name__, str(exc)[:120])
    if not done:
        print("No pages fetched. Existing index is unchanged; website agent will report missing evidence.")
        return 1
    OUTPUT.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in done), encoding="utf-8")
    print(f"Indexed {len(done)} public page excerpts into {OUTPUT}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
