"""Collect AI news from the feeds in sources.json and write site/index.html.

Run:  pip install feedparser
      python build.py
"""
import calendar
import html
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

import feedparser

# ---- Settings you may want to change ----
PAGE_TITLE = "AI News Daily"
DAYS_TO_SHOW = 7        # how far back the page goes
MAX_PER_SOURCE = 5      # stops one busy site filling the page
SUMMARY_LENGTH = 260    # characters per brief
# -----------------------------------------

HERE = Path(__file__).parent
SOURCES_FILE = HERE / "sources.json"
STORE_FILE = HERE / "news.json"       # remembers stories between runs
OUTPUT_FILE = HERE / "site" / "index.html"
NOW = datetime.now(timezone.utc)
USER_AGENT = "Mozilla/5.0 (compatible; AINewsDaily/1.0; RSS reader)"
AI_WORDS = re.compile(
    r"\b(AI|A\.I\.|artificial intelligence|machine learning|deep learning|"
    r"neural networks?|LLMs?|language models?|chatbots?|generative|"
    r"ChatGPT|OpenAI|Anthropic|Claude|Gemini|Copilot)\b", re.I)


def download(url, limit=8_000_000):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=25) as response:
        return response.read(limit)


def plain_text(value):
    """Turn feed HTML into one line of plain text."""
    value = re.sub(r"(?is)<(script|style).*?</\1>", " ", value or "")
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    value = re.sub(r"\s+", " ", value).strip()
    return re.sub(r"\s*The post .{1,300} appeared first on .*$", "", value)


def shorten(text, limit=SUMMARY_LENGTH):
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    if end > limit * 0.4:
        return cut[:end + 1]
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"


class DescriptionFinder(HTMLParser):
    description = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        kind = (attrs.get("property") or attrs.get("name") or "").lower()
        if tag == "meta" and kind in ("og:description", "description"):
            self.description = self.description or attrs.get("content") or ""


def description_from_page(url):
    """For feeds with no summary: use the article's own description."""
    try:
        finder = DescriptionFinder()
        finder.feed(download(url, 400_000).decode("utf-8", "replace"))
        return plain_text(finder.description)
    except Exception:
        return ""


def read_source(source):
    """Return (stories, error message or None)."""
    try:
        feed = feedparser.parse(download(source["feed"]))
        if not feed.entries:
            return [], "no stories found at this feed address"
        stories = []
        for entry in feed.entries:
            when = entry.get("published_parsed") or entry.get("updated_parsed")
            link = entry.get("link", "")
            title = plain_text(entry.get("title"))
            if not when or not title or not link.startswith(("https://", "http://")):
                continue
            date = datetime.fromtimestamp(calendar.timegm(when), timezone.utc)
            if not NOW - timedelta(days=DAYS_TO_SHOW) <= date <= NOW + timedelta(hours=12):
                continue
            summary = plain_text(entry.get("summary"))
            if source.get("ai_only") and not AI_WORDS.search(f"{title} {summary}"):
                continue
            stories.append({"title": title, "link": link, "date": date.isoformat(),
                            "summary": summary, "source": source["name"]})
        stories.sort(key=lambda s: s["date"], reverse=True)
        stories = stories[:MAX_PER_SOURCE]
        for story in stories:
            text = story["summary"]
            if len(text) < 40:
                text = description_from_page(story["link"]) or text
            story["summary"] = "" if text == story["title"] else shorten(text)
        return stories, None
    except Exception as error:
        return [], f"{type(error).__name__}: {error}"[:160]


def merge(old, new, sources):
    """Keep earlier stories so a site being down for a day leaves no gap."""
    known = {s["name"] for s in sources}
    oldest = (NOW - timedelta(days=DAYS_TO_SHOW)).isoformat()
    by_link = {s["link"]: s for s in old + new}
    ordered = sorted(by_link.values(), key=lambda s: s["date"], reverse=True)
    kept, count = [], {}
    for story in ordered:
        name = story["source"]
        if name not in known or story["date"] < oldest or count.get(name, 0) >= MAX_PER_SOURCE:
            continue
        count[name] = count.get(name, 0) + 1
        kept.append(story)
    return kept


def render(stories, sources, errors):
    esc = html.escape
    group_of = {s["name"]: s["group"] for s in sources}
    groups = list(dict.fromkeys(s["group"] for s in sources))

    days = {}
    for story in stories:
        days.setdefault(story["date"][:10], []).append(story)

    sections = []
    for day, items in days.items():
        label = f"{datetime.fromisoformat(day):%A} {int(day[8:])} {datetime.fromisoformat(day):%B}"
        rows = "".join(
            f'<li data-group="{esc(group_of[s["source"]])}">'
            f'<p class="source">{esc(s["source"])}</p><div>'
            f'<h3><a href="{esc(s["link"])}" target="_blank" rel="noopener noreferrer">{esc(s["title"])}</a></h3>'
            + (f'<p class="brief">{esc(s["summary"])}</p>' if s["summary"] else "")
            + "</div></li>" for s in items)
        sections.append(f'<section class="day"><h2>{label}</h2><ul>{rows}</ul></section>')

    buttons = '<button aria-pressed="true" data-show="">All</button>' + "".join(
        f'<button aria-pressed="false" data-show="{esc(g)}">{esc(g)}</button>' for g in groups)
    source_list = "".join(
        f'<li><a href="{esc(s["site"])}" target="_blank" rel="noopener noreferrer">{esc(s["name"])}</a>'
        + (' <span class="down">not reached in the last update</span>' if s["name"] in errors else "")
        + "</li>" for s in sources)

    values = {
        "TITLE": esc(PAGE_TITLE),
        "UPDATED": f"{NOW.day} {NOW:%B %Y, %H:%M} UTC",
        "UPDATED_ISO": NOW.isoformat(),
        "BUTTONS": buttons,
        "STORIES": "".join(sections) or f"<p>No AI stories in the last {DAYS_TO_SHOW} days.</p>",
        "SOURCES": source_list,
    }
    template = (HERE / "template.html").read_text(encoding="utf-8")
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def main():
    sources = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(read_source, sources))

    fresh, errors = [], {}
    for source, (stories, error) in zip(sources, results):
        if error:
            errors[source["name"]] = error
        fresh += stories
        print(f'{"FAILED" if error else "ok":7}{source["name"]:32}{error or f"{len(stories)} recent stories"}')

    if len(errors) == len(sources):
        sys.exit("Every source failed, so the page was left as it was.")

    old = json.loads(STORE_FILE.read_text(encoding="utf-8")) if STORE_FILE.exists() else []
    stories = merge(old, fresh, sources)
    STORE_FILE.write_text(json.dumps(stories, indent=1, ensure_ascii=False), encoding="utf-8")
    OUTPUT_FILE.parent.mkdir(exist_ok=True)
    OUTPUT_FILE.write_text(render(stories, sources, errors), encoding="utf-8")
    print(f"\nWrote {len(stories)} stories to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
