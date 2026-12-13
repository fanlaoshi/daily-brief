#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a daily Design / Tech / Research brief as a static HTML page.

Free by default: RSS + Bing News + a scraped curated link page, extractive summaries,
and free Google translation. No API key required. LLM summaries remain optional.
"""

import datetime as dt
import html
import json
import os
import re
from pathlib import Path
from urllib.parse import quote_plus

import feedparser
import requests

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
ARCHIVE = SITE / "archive"
SITE.mkdir(exist_ok=True)
ARCHIVE.mkdir(exist_ok=True)

SOURCES = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
API_KEY = os.getenv("LLM_API_KEY", "").strip()
BASE_URL = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/")
MODEL = os.getenv("LLM_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
NOW_UTC = dt.datetime.now(dt.timezone.utc)
DATE_STR = NOW_UTC.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")


def cutoff_for(category):
    """Research moves slower (and arXiv is quiet on weekends) — give it a wider window."""
    days = SOURCES.get(category, {}).get("days", 3)
    return NOW_UTC - dt.timedelta(days=days)

SECTION_LABELS = {
    "design": "设计",
    "tech": "科技",
    "research": "研究前沿 · 参数曲线曲面",
    "interests": "我的关注 · 持续追踪",
}
RESEARCH_PROFILE = SOURCES.get("research", {}).get("profile", "")
SECTION_INTRO = {
    "design": "今日设计动态：建筑、品牌、交互与视觉文化里有味道的东西。",
    "tech": "今日科技动态：基础科学、前沿技术与 AI 研究的重要进展。",
    "research": (
        "研究方向：计算机图形学中的参数曲线曲面（CAGD / 样条 / 等几何分析）。"
        + (RESEARCH_PROFILE if RESEARCH_PROFILE else "")
        + " 末尾附常用期刊、会议入口，便于拓展视野。"
    ),
    "interests": "你标记过感兴趣的主题，这里持续追踪它们的最新进展。想加新的？直接告诉我。",
}
ITEMS_PER_SECTION = 10
PER_SOURCE_CAP = 3  # no single source may dominate

SOURCE_NAMES = [
    ("dezeen", "Dezeen"),
    ("creativeboom", "Creative Boom"),
    ("smashingmagazine", "Smashing Magazine"),
    ("nngroup", "Nielsen Norman Group"),
    ("designboom", "Designboom"),
    ("itsnicethat", "It's Nice That"),
    ("technologyreview", "MIT Technology Review"),
    ("nature.com", "Nature"),
    ("sciencedaily", "ScienceDaily"),
    ("arstechnica", "Ars Technica"),
    ("theverge", "The Verge"),
    ("36kr", "36氪"),
    ("arxiv.org", "arXiv"),
    ("bing.com", "Bing News"),
    ("anyway.fm", "Anyway.FM"),
]


def source_name(url: str) -> str:
    url = (url or "").lower()
    for key, name in SOURCE_NAMES:
        if key in url:
            return name
    return url.split("//")[-1].split("/")[0] or "来源"


def entry_time(entry):
    st = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
    if st:
        try:
            return dt.datetime(*st[:6], tzinfo=dt.timezone.utc)
        except Exception:
            return None
    return None


def clean_text(text: str, limit: int = 1200) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def has_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def translate_text(text: str, sl: str = "auto", tl: str = "zh-CN") -> str:
    """Free translation via Google's public endpoint; returns original text on failure."""
    if not text or not text.strip() or has_chinese(text):
        return text
    try:
        resp = requests.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text[:800]},
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DailyBrief/1.0)"},
        )
        resp.raise_for_status()
        parts = resp.json()[0]
        out = "".join(p[0] for p in parts if p and p[0])
        return out.strip() or text
    except Exception as exc:
        print(f"[warn] translation failed: {exc}")
        return text


def fetch_feed(url: str, category: str):
    items = []
    try:
        resp = requests.get(
            url,
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DailyBrief/1.0)"},
        )
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:40]:
            title = clean_text(entry.get("title", ""), 200)
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue
            published = entry_time(entry)
            if published and published < cutoff_for(category):
                continue
            content = entry.get("content") or []
            raw_summary = (
                content[0].get("value")
                if content and content[0].get("value")
                else (entry.get("summary") or entry.get("description") or "")
            )
            items.append({
                "title": title,
                "link": link,
                "source": source_name(url),
                "time": published.strftime("%Y-%m-%d") if published else "",
                "raw_summary": clean_text(raw_summary, 1200),
                "category": category,
            })
    except Exception as exc:
        print(f"[warn] feed failed: {url} -> {exc}")
    return items


def fetch_bing(query: str, category: str):
    url = "https://www.bing.com/news/search?q=" + quote_plus(query) + "&format=RSS"
    return fetch_feed(url, category)


def fetch_curated(url: str, category: str):
    """Scrape a curated links page (e.g. anyway.fm) into feed-like items."""
    items = []
    try:
        resp = requests.get(
            url,
            timeout=25,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DailyBrief/1.0)"},
        )
        resp.raise_for_status()
        page = resp.text
        # anyway.fm link pages look like: <a href="/links/1604">TITLE</a>
        matches = re.findall(
            r'<a[^>]+href="(/links/\d+)"[^>]*>(.*?)</a>', page, flags=re.S | re.I
        )
        for path, raw_title in matches[:12]:
            title = clean_text(re.sub(r"<[^>]+>", "", raw_title), 200)
            if not title:
                continue
            items.append({
                "title": title,
                "link": "https://anyway.fm" + path,
                "source": "Anyway.FM",
                "time": "",
                "raw_summary": "",
                "category": category,
            })
    except Exception as exc:
        print(f"[warn] curated page failed: {url} -> {exc}")
    return items


def load_interests():
    path = ROOT / "interests.json"
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] interests.json failed: {exc}")
        return []


def fetch_interest(item, per_interest=3):
    """Track one user-marked interest via Bing News search."""
    items = []
    for query in item.get("queries", []):
        items.extend(fetch_bing(query, "interests"))
    selected = select_balanced(items, per_interest, per_interest)
    for it in selected:
        it["interest_id"] = item.get("id", "")
        it["interest_title"] = item.get("title", "")
    return selected


def normalize_link(url: str) -> str:
    """Canonical URL for cross-day de-dup: strip scheme, query, fragment, trailing slash."""
    u = html.unescape(url or "").split("?")[0].split("#")[0].rstrip("/").lower()
    u = re.sub(r"^https?://(www\.)?", "", u)
    return u


def load_seen_links() -> set:
    """Collect article links from all previous local archives (not today's)."""
    seen = set()
    for path in sorted(ARCHIVE.glob("*.html")):
        if path.stem == DATE_STR:  # exclude today so re-runs can regenerate
            continue
        try:
            page = path.read_text(encoding="utf-8")
        except Exception:
            continue
        for m in re.finditer(r'<h3>\s*<a href="([^"]+)"', page):
            seen.add(normalize_link(m.group(1)))
        for m in re.finditer(r'<li>\s*<a href="([^"]+)"', page):
            seen.add(normalize_link(m.group(1)))
    return seen


def select_balanced(items, limit: int = ITEMS_PER_SECTION, cap: int = PER_SOURCE_CAP, seen_links: set = None):
    """Round-robin across sources so no single source dominates."""
    by_source = {}
    for item in items:
        by_source.setdefault(item["source"], []).append(item)
    for src in by_source:
        # de-dup within source by normalized title
        seen, unique = set(), []
        for it in by_source[src]:
            key = re.sub(r"[^\w\u4e00-\u9fff]", "", it["title"]).lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append(it)
        by_source[src] = unique[:cap]

    sources = list(by_source.keys())
    out, idx = [], 0
    seen_links = set(seen_links or set())
    while len(out) < limit and sources:
        src = sources[idx % len(sources)]
        if by_source[src]:
            it = by_source[src].pop(0)
            lk = normalize_link(it["link"])
            if lk not in seen_links:
                seen_links.add(lk)
                out.append(it)
        else:
            sources.remove(src)
            idx -= 1
        idx += 1
    return out


def extractive_summary(raw: str, title: str) -> str:
    """Free, zero-Key summary: 2-4 meaningful sentences, ~200 Chinese chars."""
    text = re.sub(r"(阅读全文|点击查看原文|原文链接|版权声明|订阅.*? newsletter).*", "", raw or "", flags=re.I)
    text = re.sub(r"^Nature, Published online:.*?doi:\S+\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return f"{title}。这条来自编辑精选，去看看原文了解来龙去脉。"
    sentences = re.split(r"(?<=[。！？!?])", text)
    picked = []
    for sentence in sentences:
        sentence = sentence.strip()
        if len(sentence) < 12:
            continue
        picked.append(sentence)
        if sum(len(s) for s in picked) >= 220:
            break
    out = " ".join(picked)
    if len(out) > 260:
        out = out[:260].rstrip() + "…"
    return out or text[:240]


def free_summarize(items):
    """Zero-Key fallback: machine translate title + extractive summary."""
    for item in items:
        item["summary"] = extractive_summary(item["raw_summary"], item["title"])
        item["title_zh"] = translate_text(item["title"])
        if not has_chinese(item["summary"]):
            item["summary"] = translate_text(item["summary"])
        item["summary_zh"] = item["summary"]
    return items


def summarize(items):
    if not API_KEY or not items:
        return free_summarize(items)

    system_prompt = (
        "你是一位有品味的中文科技与设计编辑，风格参考 anyway.fm："
        "不写新闻腔、不做字面直译，而是替读者判断「这条为什么值得点开」。\n"
        "对每条输入产出两项：\n"
        "1. title：一个吸引人、有信息量的中文标题（15-28字）。"
        "抓住这条最反直觉、最有趣或最重要的点，可适度口语化，但不要标题党、不要夸大。\n"
        "2. summary：一段中文看点（80-150字），交代关键细节、背景脉络和值得看的理由，"
        "有自己的判断，不要复述原文、不要「本文介绍了」这类套话。\n"
        "严格只输出JSON数组：[{\"id\":0,\"title\":\"...\",\"summary\":\"...\"}]，不要任何多余文字。"
    )
    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(
                [{"id": i, "title": it["title"], "source": it["source"],
                  "raw": it["raw_summary"][:700]} for i, it in enumerate(items)],
                ensure_ascii=False,
            )},
        ],
        "temperature": 0.5,
    }
    try:
        resp = requests.post(
            f"{BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
            json=payload, timeout=120,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip().strip("`")
        if content.lower().startswith("json"):
            content = content[4:].strip()
        mapping = {r["id"]: r for r in json.loads(content)}
        for i, item in enumerate(items):
            r = mapping.get(i, {})
            item["title_zh"] = r.get("title") or translate_text(item["title"])
            item["summary"] = r.get("summary") or extractive_summary(item["raw_summary"], item["title"])
            if not has_chinese(item["summary"]):
                item["summary"] = translate_text(item["summary"])
            item["summary_zh"] = item["summary"]
        print(f"[llm] rewrote {len(items)} items with model {MODEL}")
    except Exception as exc:
        print(f"[warn] LLM summary failed: {exc}; falling back to free mode")
        free_summarize(items)
    return items


def render(item):
    meta = " · ".join(filter(None, [item["source"], item["time"]]))
    title_zh = item.get("title_zh") or item["title"]
    summary_zh = item.get("summary_zh") or item["summary"]
    original = (
        f'<p class="original">原题：{html.escape(item["title"])}</p>'
        if title_zh != item["title"] else ""
    )
    return f"""      <li>
        <h3><a href="{html.escape(item['link'])}" target="_blank" rel="noopener">{html.escape(title_zh)}</a></h3>
        <p class="meta">{html.escape(meta)}</p>
        <p class="summary">{html.escape(summary_zh)}</p>
        {original}
      </li>"""


def render_curated(category, links):
    if not links:
        return ""
    rows = " · ".join(
        f'<a href="{html.escape(l["url"])}" target="_blank" rel="noopener">{html.escape(l["name"])}</a>'
        for l in links
    )
    return f'      <p class="curated"><strong>常用入口：</strong>{rows}</p>'


def render_interest_block(interest, items):
    links = " · ".join(
        f'<a href="{html.escape(l["url"])}" target="_blank" rel="noopener">{html.escape(l["name"])}</a>'
        for l in interest.get("links", [])
    )
    fixed = f'<p class="curated"><strong>资料：</strong>{links}</p>' if links else ""
    heading = f'    <div class="interest"><h3>◎ {html.escape(interest.get("title", ""))}</h3>{fixed}'
    if items:
        rows = "".join(
            f'<li><a href="{html.escape(it["link"])}" target="_blank" rel="noopener">{html.escape(it.get("title_zh") or it["title"])}</a>'
            f'<span class="meta"> · {html.escape(it["source"])}</span></li>'
            for it in items
        )
        heading += f'<ul>{rows}</ul>'
    else:
        heading += '<p class="meta">今日暂无新进展。</p>'
    return heading + "</div>"


def build_html(sections, curated, interests=[]):
    body = []
    for key, items in sections.items():
        body.append(f"    <section><h2>{SECTION_LABELS[key]}</h2>")
        body.append(f'      <p class="intro">{html.escape(SECTION_INTRO[key])}</p>')
        body.append("      <ol>")
        body.extend(render(item) for item in items)
        body.append("      </ol>")
        body.append(render_curated(key, curated.get(key, [])))
        body.append("    </section>")
    sections_html = "\n".join(body)

    interest_blocks = []
    for interest, items in interests:
        interest_blocks.append(render_interest_block(interest, items))
    interests_html = ""
    if interest_blocks:
        interests_html = (
            '    <section><h2>我的关注 · 持续追踪</h2>'
            f'      <p class="intro">{html.escape(SECTION_INTRO["interests"])}</p>'
            + "\n".join(interest_blocks)
            + "    </section>"
        )
    archive_dates = sorted(
        [p.stem for p in ARCHIVE.glob("*.html")], reverse=True
    )
    archive_html = "\n".join(
        f'        <li><a href="archive/{d}.html">{d}</a></li>' for d in archive_dates
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{DATE_STR} 设计与科技简报</title>
<style>
  body {{ max-width: 780px; margin: 0 auto; padding: 24px 18px 48px;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         color: #1a1a1a; line-height: 1.7; }}
  h1 {{ font-size: 26px; margin-bottom: 4px; }}
  .date {{ color: #777; font-size: 14px; margin-bottom: 18px; }}
  nav {{ font-size: 14px; margin-bottom: 26px; padding-bottom: 12px; border-bottom: 1px solid #eee; }}
  nav a {{ margin-right: 14px; }}
  h2 {{ font-size: 20px; border-left: 4px solid #2f6fed; padding-left: 10px; margin-top: 36px; }}
  ol {{ padding-left: 22px; }}
  li {{ margin-bottom: 26px; }}
  h3 {{ font-size: 16px; margin: 0 0 6px; font-weight: 600; }}
  a {{ color: #2f6fed; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .meta {{ color: #888; font-size: 13px; margin: 0 0 8px; }}
  .intro {{ color: #666; font-size: 14px; margin: 0 0 16px; }}
  .summary {{ margin: 0; color: #333; }}
  .original {{ margin: 8px 0 0; color: #aaa; font-size: 12px; }}
  .curated {{ margin: 18px 0 0; font-size: 14px; color: #555; }}
  .interest {{ margin: 20px 0; padding: 16px 18px; background: #fff8f2; border-left: 3px solid #e07b39; border-radius: 6px; }}
  .interest h3 {{ margin: 0 0 8px; font-size: 15px; }}
  .interest ul {{ margin: 10px 0 0; padding-left: 20px; }}
  .interest li {{ margin-bottom: 6px; }}
  .archive {{ margin-top: 40px; padding: 16px 18px; background: #fafafa; border-radius: 8px; }}
  .archive ul {{ margin: 10px 0 0; padding-left: 20px; columns: 2; }}
  footer {{ margin-top: 32px; color: #999; font-size: 12px; }}
</style>
</head>
<body>
  <h1>设计与科技简报</h1>
  <p class="date">{DATE_STR} · 每天 09:00 自动更新</p>
  <nav><a href="index.html">今日</a><a href="archive.html">往期归档</a></nav>
{sections_html}
{interests_html}
  <div class="archive"><strong>往期归档</strong>
    <ul>
{archive_html}
    </ul>
  </div>
  <footer>由云端自动化生成 · 完全免费 · 可自由转发</footer>
</body>
</html>
"""


def build_archive_index():
    dates = sorted([p.stem for p in ARCHIVE.glob("*.html")], reverse=True)
    rows = "\n".join(
        f'        <li><a href="archive/{d}.html">{d}</a></li>' for d in dates
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>往期归档 · 设计与科技简报</title>
<style>
  body {{ max-width: 700px; margin: 0 auto; padding: 30px 18px;
         font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
         line-height: 1.8; color: #1a1a1a; }}
  a {{ color: #2f6fed; text-decoration: none; }}
  li {{ margin-bottom: 4px; }}
  nav a {{ margin-right: 14px; }}
</style>
</head>
<body>
  <nav><a href="../index.html">← 返回今日</a></nav>
  <h1>往期归档</h1>
  <ul>
{rows}
  </ul>
</body>
</html>
"""


def main():
    sections, curated = {}, {}
    seen_links = load_seen_links()
    print(f"[dedup] {len(seen_links)} previously seen links from {len(list(ARCHIVE.glob('*.html')))} archives")
    for category, config in SOURCES.items():
        items = []
        for url in config.get("rss", []):
            items.extend(fetch_feed(url, category))
        for query in config.get("bing_queries", []):
            items.extend(fetch_bing(query, category))
        for link in config.get("curated_links", []):
            items.extend(fetch_curated(link["url"], category))
        selected = select_balanced(items, ITEMS_PER_SECTION, PER_SOURCE_CAP, seen_links)
        summarize(selected)
        sections[category] = selected
        curated[category] = config.get("curated_links", [])

    interest_pairs = []
    for interest in load_interests():
        found = fetch_interest(interest)
        summarize(found)
        interest_pairs.append((interest, found))

    page = build_html(sections, curated, interest_pairs)
    (SITE / "index.html").write_text(page, encoding="utf-8")
    (ARCHIVE / f"{DATE_STR}.html").write_text(page, encoding="utf-8")
    (SITE / "archive.html").write_text(build_archive_index(), encoding="utf-8")
    print(f"Generated brief for {DATE_STR}")
    for key, items in sections.items():
        sources = sorted({i["source"] for i in items})
        print(f"  {SECTION_LABELS[key]}: {len(items)} items from {', '.join(sources)}")


if __name__ == "__main__":
    main()
