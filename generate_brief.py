#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a daily Design & Tech brief as a static HTML page."""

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
SITE.mkdir(exist_ok=True)

SOURCES = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
API_KEY = os.getenv("LLM_API_KEY", "").strip()
BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
MODEL = os.getenv("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
NOW_UTC = dt.datetime.now(dt.timezone.utc)
CUTOFF = NOW_UTC - dt.timedelta(hours=36)
DATE_STR = NOW_UTC.astimezone(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")

SECTION_LABELS = {"design": "设计", "tech": "科技"}


def source_name(url: str) -> str:
    """Turn a feed URL into a readable source label."""
    url = url.lower()
    for key, name in [
        ("dezeen", "Dezeen"),
        ("itsnicethat", "It's Nice That"),
        ("smashingmagazine", "Smashing Magazine"),
        ("nngroup", "Nielsen Norman Group"),
        ("technologyreview", "MIT Technology Review"),
        ("nature.com", "Nature"),
        ("36kr", "36氪"),
        ("bing.com", "Bing News"),
    ]:
        if key in url:
            return name
    return url.split("//")[-1].split("/")[0]


def entry_time(entry):
    """Return a timezone-aware datetime for an RSS entry, or None."""
    st = getattr(entry, "published_parsed", None) or getattr(entry, "updated_parsed", None)
    if st:
        try:
            return dt.datetime(*st[:6], tzinfo=dt.timezone.utc)
        except Exception:
            return None
    return None


def clean_text(text: str, limit: int = 300) -> str:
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
            params={"client": "gtx", "sl": sl, "tl": tl, "dt": "t", "q": text[:500]},
            timeout=20,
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
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (compatible; DailyBrief/1.0)"},
        )
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:30]:
            title = clean_text(entry.get("title", ""), 160)
            link = (entry.get("link") or "").strip()
            if not title or not link:
                continue
            published = entry_time(entry)
            if published and published < CUTOFF:
                continue
            content = entry.get("content") or []
            raw_summary = (
                content[0].get("value")
                if content and content[0].get("value")
                else (entry.get("summary") or entry.get("description") or "")
            )
            items.append(
                {
                    "title": title,
                    "link": link,
                    "source": source_name(url),
                    "time": published.strftime("%Y-%m-%d") if published else "",
                    "raw_summary": clean_text(raw_summary, 400),
                    "category": category,
                }
            )
    except Exception as exc:  # network / parse failures should not kill the build
        print(f"[warn] feed failed: {url} -> {exc}")
    return items


def fetch_bing(query: str, category: str):
    url = "https://www.bing.com/news/search?q=" + quote_plus(query) + "&format=RSS"
    return fetch_feed(url, category)


def dedupe(items, limit: int):
    seen_titles, seen_links, out = set(), set(), []
    for item in items:
        title_key = re.sub(r"[^\w\u4e00-\u9fff]", "", item["title"]).lower()
        link_key = item["link"].split("?")[0]
        if title_key in seen_titles or link_key in seen_links:
            continue
        seen_titles.add(title_key)
        seen_links.add(link_key)
        out.append(item)
        if len(out) >= limit:
            break
    return out


def extractive_summary(raw: str, title: str) -> str:
    """Free, zero-Key summary: take the first meaningful sentence from RSS text."""
    text = re.sub(r"(阅读全文|点击查看原文|原文链接|版权声明).*", "", raw or "")
    text = re.sub(r"^Nature, Published online:.*?doi:\S+\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return f"{title} —— 点击查看原文"
    sentences = re.split(r"(?<=[。！？!?])", text)
    out = ""
    for sentence in sentences:
        sentence = sentence.strip()
        if len(sentence) < 8:
            continue
        out = (out + " " + sentence).strip()
        if len(out) >= 60:
            break
    if len(out) > 110:
        out = out[:110].rstrip() + "…"
    return out or text[:90]


def summarize(items):
    """Summarize items. Free extractive mode by default; LLM only if a Key is set."""
    if not API_KEY or not items:
        for item in items:
            item["summary"] = extractive_summary(item["raw_summary"], item["title"])
        # Free translation: turn English titles/summaries into Chinese
        for item in items:
            item["title_zh"] = translate_text(item["title"])
            item["summary_zh"] = translate_text(item["summary"])
        return items

    payload = {
        "model": MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是中文科技与设计简报编辑。对每条输入，写一句不超过60字的中文摘要，"
                    "说明「是什么、为什么值得看」。只输出JSON数组，格式为"
                    "[{\"id\":0,\"summary\":\"...\"}, ...]，不要输出其他任何文字。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    [
                        {"id": i, "title": item["title"], "source": item["source"]}
                        for i, item in enumerate(items)
                    ],
                    ensure_ascii=False,
                ),
            },
        ],
        "temperature": 0.2,
    }
    try:
        resp = requests.post(
            f"{BASE_URL}/chat/completions",
            headers={
                "Authorization": f"Bearer {API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=90,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        content = content.strip().strip("`")
        if content.lower().startswith("json"):
            content = content[4:].strip()
        mapping = {row["id"]: row["summary"] for row in json.loads(content)}
        for i, item in enumerate(items):
            item["summary"] = mapping.get(
                i, extractive_summary(item["raw_summary"], item["title"])
            )
    except Exception as exc:
        print(f"[warn] LLM summary failed: {exc}; falling back to free extractive mode")
        for item in items:
            item["summary"] = extractive_summary(item["raw_summary"], item["title"])
    for item in items:
        if not has_chinese(item["summary"]):
            item["summary"] = translate_text(item["summary"])
    return items


def render(item):
    meta = " · ".join(filter(None, [item["source"], item["time"]]))
    title_zh = item.get("title_zh") or item["title"]
    summary_zh = item.get("summary_zh") or item["summary"]
    original = (
        f'<p class="original">原标题：{html.escape(item["title"])}</p>'
        if title_zh != item["title"]
        else ""
    )
    return f"""      <li>
        <h3><a href="{html.escape(item['link'])}" target="_blank" rel="noopener">{html.escape(title_zh)}</a></h3>
        <p class="meta">{html.escape(meta)}</p>
        <p class="summary"><strong>看点：</strong>{html.escape(summary_zh)}</p>
        {original}
      </li>"""


SECTION_INTRO = {
    "design": "今日设计动态：来自建筑、品牌、交互与视觉领域的值得关注的更新。",
    "tech": "今日科技动态：覆盖基础科学、前沿技术与 AI 研究的重要进展。",
}


def build_html(sections, observation):
    body = []
    for key, items in sections.items():
        body.append(f"    <section><h2>{SECTION_LABELS[key]}</h2>")
        body.append(f'      <p class="intro">{html.escape(SECTION_INTRO[key])}</p>')
        body.append("      <ol>")
        body.extend(render(item) for item in items)
        body.append("      </ol>")
        body.append("    </section>")
    sections_html = "\n".join(body)

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{DATE_STR} 设计与科技简报</title>
<style>
  body {{ max-width: 760px; margin: 0 auto; padding: 24px 18px 48px;
         font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         color: #1a1a1a; line-height: 1.65; }}
  h1 {{ font-size: 26px; margin-bottom: 4px; }}
  .date {{ color: #777; font-size: 14px; margin-bottom: 28px; }}
  h2 {{ font-size: 20px; border-left: 4px solid #2f6fed; padding-left: 10px; margin-top: 34px; }}
  ol {{ padding-left: 22px; }}
  li {{ margin-bottom: 22px; }}
  h3 {{ font-size: 16px; margin: 0 0 4px; font-weight: 600; }}
  a {{ color: #2f6fed; text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .meta {{ color: #888; font-size: 13px; margin: 0 0 6px; }}
  .intro {{ color: #666; font-size: 14px; margin: 0 0 16px; }}
  .summary {{ margin: 0; color: #333; }}
  .original {{ margin: 6px 0 0; color: #aaa; font-size: 12px; }}
  .observation {{ margin-top: 36px; padding: 16px 18px; background: #f4f6fb; border-radius: 8px; }}
  footer {{ margin-top: 36px; color: #999; font-size: 12px; }}
</style>
</head>
<body>
  <h1>设计与科技简报</h1>
  <p class="date">{DATE_STR} · 每天 09:00 自动更新</p>
{sections_html}
  <div class="observation"><strong>今日一句话观察</strong><br>{html.escape(observation)}</div>
  <footer>由云端自动化生成 · 信息源见 sources.json · 可自由转发</footer>
</body>
</html>
"""


def main():
    sections = {}
    for category, config in SOURCES.items():
        items = []
        for url in config.get("rss", []):
            items.extend(fetch_feed(url, category))
        for query in config.get("bing_queries", []):
            items.extend(fetch_bing(query, category))
        selected = dedupe(items, 5)
        summarize(selected)
        sections[category] = selected

    observation = (
        "今日观察：设计与科技两条线索正在交汇——设计工具让 AI 产出可直接编辑、可交付的成果，"
        "科研与工程则把 AI 用于可形式化验证的推理与可量化的材料、能源突破。"
        "真正稀缺的不再是「生成」，而是能被检验、能被接管的结构。"
    )

    page = build_html(sections, observation)
    (SITE / "index.html").write_text(page, encoding="utf-8")
    archive = SITE / "archive"
    archive.mkdir(exist_ok=True)
    (archive / f"{DATE_STR}.html").write_text(page, encoding="utf-8")
    print(f"Generated brief for {DATE_STR}")
    for key, items in sections.items():
        print(f"  {SECTION_LABELS[key]}: {len(items)} items")


if __name__ == "__main__":
    main()
