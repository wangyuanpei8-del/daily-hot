#!/usr/bin/env python3
"""每日全球热点：抓取各大平台公开热榜，生成中文简报（Markdown + 网页）。

只用 Python 标准库，不需要任何 API key。
任何一个来源失败都不会影响其他来源。
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ = dt.timezone(dt.timedelta(hours=8))  # 北京时间
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = 20
N = 15  # 每个来源最多条数
TRANSLATE = os.environ.get("TRANSLATE", "1") == "1"


def fetch(url, headers=None, raw=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                                               **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read()
    return data if raw else data.decode("utf-8", "replace")


def fetch_json(url, headers=None):
    return json.loads(fetch(url, {"Accept": "application/json", **(headers or {})}))


def item(title, url, hot="", extra=""):
    return {"title": (title or "").strip(), "url": url, "hot": hot, "extra": extra}


def fmt_num(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n or "")
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    return str(n)


# ---------------- 各来源 ----------------
def rss(url, limit=N):
    """解析 RSS / Atom；XML 不规范时退回正则。"""
    raw = fetch(url, raw=True)
    out = []
    try:
        root = ET.fromstring(raw)
        for it in root.iter():
            tag = it.tag.split("}")[-1]
            if tag not in ("item", "entry"):
                continue
            t = link = src = ""
            for ch in it:
                ct = ch.tag.split("}")[-1]
                if ct == "title":
                    t = "".join(ch.itertext())
                elif ct == "link":
                    link = ch.get("href") or (ch.text or "")
                elif ct == "source":
                    src = ch.text or ""
            out.append(item(html.unescape(t), link.strip(), extra=src))
            if len(out) >= limit:
                break
    except ET.ParseError:
        text = raw.decode("utf-8", "replace")
        for blk in re.findall(r"<item>(.*?)</item>", text, re.S)[:limit]:
            t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", blk, re.S)
            link = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", blk, re.S)
            if t and link:
                out.append(item(html.unescape(t.group(1)), link.group(1).strip()))
    return out


def s_google_news():
    items = rss("https://news.google.com/rss/headlines/section/topic/WORLD?hl=zh-CN&gl=CN&ceid=CN:zh-Hans")
    for i in items:  # 标题形如 "xxx - 来源"
        if i["extra"] and i["title"].endswith(" - " + i["extra"]):
            i["title"] = i["title"][: -len(i["extra"]) - 3]
    return items


def s_bbc_world():
    return rss("https://feeds.bbci.co.uk/news/world/rss.xml")


def s_hn():
    d = fetch_json("https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=40")
    hits = sorted(d.get("hits", []), key=lambda h: h.get("points") or 0, reverse=True)
    return [item(h.get("title"), h.get("url") or f"https://news.ycombinator.com/item?id={h['objectID']}",
                 f"{h.get('points') or 0} 分", f"{h.get('num_comments') or 0} 评论 · "
                 f"[讨论](https://news.ycombinator.com/item?id={h['objectID']})") for h in hits[:N]]


def s_nyt_world():
    return rss("https://rss.nytimes.com/services/xml/rss/nyt/World.xml")


def s_techcrunch():
    return rss("https://techcrunch.com/feed/")


def s_verge():
    return rss("https://www.theverge.com/rss/index.xml")


def s_lobsters():
    d = fetch_json("https://lobste.rs/hottest.json")
    return [item(p.get("title"), p.get("url") or p.get("comments_url"), f"{p.get('score', 0)} 分",
                 f"{p.get('comment_count', 0)} 评论 · [讨论]({p.get('comments_url')})") for p in d[:N]]


def s_github_trending():
    page = fetch("https://github.com/trending?since=daily")
    out = []
    for art in re.findall(r'<article class="Box-row">(.*?)</article>', page, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', art, re.S)
        if not m:
            continue
        repo = m.group(1).strip()
        desc = re.search(r'<p class="col-9[^"]*">(.*?)</p>', art, re.S)
        desc = html.unescape(re.sub(r"<[^>]+>", "", desc.group(1))).strip() if desc else ""
        today = re.search(r"([\d,]+)\s+stars? today", art)
        lang = re.search(r'itemprop="programmingLanguage">([^<]+)<', art)
        out.append(item(repo + (f"：{desc}" if desc else ""), f"https://github.com/{repo}",
                        f"今日 +{today.group(1)} ⭐" if today else "", lang.group(1) if lang else ""))
    return out[:N]


def s_v2ex():
    d = fetch_json("https://www.v2ex.com/api/topics/hot.json")
    return [item(t.get("title"), t.get("url"), f"{t.get('replies', 0)} 回复",
                 (t.get("node") or {}).get("title", "")) for t in d[:N]]


def s_weibo():
    d = fetch_json("https://weibo.com/ajax/side/hotSearch", {"Referer": "https://weibo.com/"})
    out = []
    for r in d.get("data", {}).get("realtime", []):
        if r.get("is_ad"):
            continue
        w = r.get("word") or r.get("note", "")
        out.append(item(w, "https://s.weibo.com/weibo?q=" + urllib.parse.quote(f"#{w}#"),
                        fmt_num(r.get("num")), r.get("label_name", "")))
        if len(out) >= N:
            break
    return out


def s_zhihu():
    d = fetch_json("https://api.zhihu.com/topstory/hot-list?limit=50")
    out = []
    for r in d.get("data", []):
        t = r.get("target", {})
        url = t.get("url", "").replace("api.zhihu.com/questions", "www.zhihu.com/question")
        out.append(item(t.get("title"), url, r.get("detail_text", "")))
    return out[:N]


def s_baidu():
    page = fetch("https://top.baidu.com/board?tab=realtime")
    m = re.search(r"<!--s-data:(.*?)-->", page, re.S)
    cards = json.loads(m.group(1))["data"]["cards"]
    out = []
    for c in cards[0].get("content", []):
        out.append(item(c.get("word") or c.get("query"), c.get("url") or c.get("rawUrl"),
                        fmt_num(c.get("hotScore")), (c.get("desc") or "")[:60]))
    return out[:N]


def s_bilibili():
    d = fetch_json("https://api.bilibili.com/x/web-interface/popular?ps=20&pn=1",
                   {"Referer": "https://www.bilibili.com/"})
    return [item(v.get("title"), f"https://www.bilibili.com/video/{v.get('bvid')}",
                 f"{fmt_num((v.get('stat') or {}).get('view'))} 播放", (v.get("owner") or {}).get("name", ""))
            for v in d.get("data", {}).get("list", [])[:N]]


def s_ithome():
    return rss("https://www.ithome.com/rss/")


def s_36kr():
    return rss("https://36kr.com/feed")


# (key, 名称, 分组, 函数, 是否英文需翻译)
SOURCES = [
    ("bbc", "BBC 国际新闻", "🌍 世界大事", s_bbc_world, True),
    ("nyt", "纽约时报 · 国际", "🌍 世界大事", s_nyt_world, True),
    ("google_news", "Google 新闻 · 国际", "🌍 世界大事", s_google_news, False),
    ("hn", "Hacker News", "💻 科技", s_hn, True),
    ("github", "GitHub Trending", "💻 科技", s_github_trending, True),
    ("techcrunch", "TechCrunch", "💻 科技", s_techcrunch, True),
    ("verge", "The Verge", "💻 科技", s_verge, True),
    ("lobsters", "Lobsters", "💻 科技", s_lobsters, True),
    ("ithome", "IT之家", "💻 科技", s_ithome, False),
    ("36kr", "36氪", "💻 科技", s_36kr, False),
    ("v2ex", "V2EX 最热", "💻 科技", s_v2ex, False),
    ("weibo", "微博热搜", "🔥 中文社区热榜", s_weibo, False),
    ("zhihu", "知乎热榜", "🔥 中文社区热榜", s_zhihu, False),
    ("baidu", "百度热搜", "🔥 中文社区热榜", s_baidu, False),
    ("bilibili", "B站热门", "🔥 中文社区热榜", s_bilibili, False),
]


# ---------------- 免 key 翻译（失败就保留原文） ----------------
TRANS_ERR = []


def translate_lines(lines):
    """一次请求翻译多行，返回同样行数的列表；对不上就抛错。"""
    import time
    body = urllib.parse.urlencode({"q": "\n".join(lines)}).encode()
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=body, headers={
                "User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                d = json.loads(r.read().decode("utf-8"))
            out = "".join(seg[0] for seg in d[0] if seg and seg[0]).split("\n")
            out = [x.strip() for x in out]
            if len(out) != len(lines):
                raise ValueError(f"行数不一致 {len(out)} != {len(lines)}")
            return out
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def add_translations(items):
    todo = [i for i in items if i["title"]]
    chunk, size = [], 0
    chunks = []
    for i in todo:
        t = i["title"].replace("\n", " ")[:300]
        if size + len(t) > 1800 and chunk:
            chunks.append(chunk)
            chunk, size = [], 0
        chunk.append((i, t))
        size += len(t) + 1
    if chunk:
        chunks.append(chunk)
    for ch in chunks:
        try:
            zh = translate_lines([t for _, t in ch])
        except Exception as e:
            TRANS_ERR.append(repr(e))
            continue
        for (i, t), z in zip(ch, zh):
            if z and z != t:
                i["zh"] = z


# ---------------- 主流程 ----------------
def run_source(s):
    key, name, group, fn, en = s
    try:
        items = [i for i in fn() if i["title"]]
        return {"key": key, "name": name, "group": group, "items": items, "error": None}
    except Exception as e:
        print(f"[warn] {name} 失败: {e!r}", file=sys.stderr)
        return {"key": key, "name": name, "group": group, "items": [], "error": str(e)[:200]}


def md_escape(s):
    return s.replace("|", "\\|").replace("[", "［").replace("]", "］").replace("\n", " ")


def to_markdown(data, archive_links):
    now = data["updated"]
    lines = [f"# 🌐 每日全球热点 · {data['date']}", "",
             f"> 每天自动抓取世界新闻、科技社区和中文热榜，最后更新：**{now}（北京时间）**。",
             "> 🖥️ 网页版更好看：见仓库右侧 About 里的链接。", ""]
    groups = []
    for s in data["sources"]:
        if s["group"] not in groups:
            groups.append(s["group"])
    lines.append("**目录：** " + " · ".join(
        f"[{s['name']}](#{re.sub(r'[^0-9a-z一-龥 -]', '', s['name'].lower()).strip().replace(' ', '-')})"
        for s in data["sources"] if s["items"]))
    lines.append("")
    for g in groups:
        lines += [f"## {g}", ""]
        for s in data["sources"]:
            if s["group"] != g or not s["items"]:
                continue
            lines += [f"### {s['name']}", ""]
            for n, i in enumerate(s["items"], 1):
                title = md_escape(i.get("zh") or i["title"])
                meta = " · ".join(x for x in [i["hot"], i["extra"]] if x)
                line = f"{n}. [{title}]({i['url']})"
                if i.get("zh"):
                    line += f"  \n   <sub>{md_escape(i['title'])}</sub>"
                if meta:
                    line += f"  \n   <sub>{meta}</sub>"
                lines.append(line)
            lines.append("")
    failed = [s["name"] for s in data["sources"] if not s["items"]]
    if failed:
        lines += [f"<sub>本次未抓到：{'、'.join(failed)}（网站临时限制，下次会自动重试）</sub>", ""]
    if archive_links:
        lines += ["## 📚 往期", "", " · ".join(archive_links), ""]
    return "\n".join(lines)


def esc(s):
    return html.escape(s or "", quote=True)


def md_links_to_html(s):
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", lambda m: f'<a href="{esc(m.group(2))}" target="_blank">{esc(m.group(1))}</a>', esc(s).replace("&amp;", "&")) if "](" in s else esc(s)


def to_html(data, dates, depth=0):
    pre = "../" * depth
    tabs, panels = [], []
    groups = []
    for s in data["sources"]:
        if s["group"] not in groups:
            groups.append(s["group"])
    for g in groups:
        cards = []
        for s in data["sources"]:
            if s["group"] != g or not s["items"]:
                continue
            lis = []
            for i in s["items"]:
                sub = f'<div class="orig">{esc(i["title"])}</div>' if i.get("zh") else ""
                meta = " · ".join(x for x in [esc(i["hot"]), md_links_to_html(i["extra"])] if x)
                lis.append(f'<li><a href="{esc(i["url"])}" target="_blank" rel="noopener">{esc(i.get("zh") or i["title"])}</a>'
                           f'{sub}{f"<div class=meta>{meta}</div>" if meta else ""}</li>')
            cards.append(f'<section class="card"><h3>{esc(s["name"])}</h3><ol>{"".join(lis)}</ol></section>')
        if cards:
            panels.append(f'<h2>{esc(g)}</h2><div class="grid">{"".join(cards)}</div>')
    opts = "".join(f'<option value="{pre}archive/{d}.html"{" selected" if d == data["date"] else ""}>{d}</option>' for d in dates)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>每日全球热点 · {data['date']}</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--fg:#1d2129;--sub:#86909c;--line:#e5e6eb;--acc:#3a6ff7}}
@media (prefers-color-scheme:dark){{:root{{--bg:#101114;--card:#1b1d22;--fg:#e8e9ec;--sub:#8a8f98;--line:#2a2d33;--acc:#7b9dff}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif}}
header{{padding:28px 20px 8px;max-width:1280px;margin:auto;display:flex;flex-wrap:wrap;gap:12px;align-items:end;justify-content:space-between}}
h1{{margin:0;font-size:26px}}.upd{{color:var(--sub);font-size:13px;margin-top:4px}}
select{{padding:6px 10px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg)}}
main{{max-width:1280px;margin:auto;padding:0 20px 40px}}h2{{margin:28px 0 12px;font-size:20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}}
.card h3{{margin:0 0 8px;font-size:16px}}ol{{margin:0;padding-left:22px}}li{{margin:7px 0}}
li a{{color:var(--fg);text-decoration:none}}li a:hover{{color:var(--acc);text-decoration:underline}}
.orig,.meta{{color:var(--sub);font-size:12px}}.meta a{{color:var(--sub)}}
footer{{text-align:center;color:var(--sub);font-size:12px;padding:20px}}
</style></head><body>
<header><div><h1>🌐 每日全球热点 · {data['date']}</h1>
<div class="upd">最后更新 {data['updated']}（北京时间）· 每天自动更新 · 英文标题为机器翻译</div></div>
<label>往期 <select onchange="location.href=this.value">{opts}</select></label></header>
<main>{"".join(panels)}</main>
<footer>数据来自各平台公开热榜，点击标题查看原文 · <a href="https://github.com/{os.environ.get('GITHUB_REPOSITORY', '')}">GitHub 仓库</a></footer>
</body></html>"""


def main():
    now = dt.datetime.now(TZ)
    date = now.strftime("%Y-%m-%d")
    with cf.ThreadPoolExecutor(len(SOURCES)) as ex:
        results = list(ex.map(run_source, SOURCES))
    if TRANSLATE:
        en_items = [i for r, src in zip(results, SOURCES) if src[4] for i in r["items"]]
        add_translations(en_items)
    data = {"date": date, "updated": now.strftime("%Y-%m-%d %H:%M"), "sources": results}
    ok = sum(1 for r in results if r["items"])
    print(f"成功 {ok}/{len(results)} 个来源")
    if TRANS_ERR:
        print(f"[warn] 翻译失败 {len(TRANS_ERR)} 次，例如: {TRANS_ERR[0]}", file=sys.stderr)
    if ok == 0:
        sys.exit("全部来源失败，不更新文件")

    os.makedirs(f"{ROOT}/data", exist_ok=True)
    with open(f"{ROOT}/data/{date}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)

    dates = sorted((fn[:-5] for fn in os.listdir(f"{ROOT}/data") if re.fullmatch(r"\d{4}-\d\d-\d\d\.json", fn)),
                   reverse=True)
    # Markdown：归档 + README
    month_dir = f"{ROOT}/archive/{date[:7]}"
    os.makedirs(month_dir, exist_ok=True)
    with open(f"{month_dir}/{date}.md", "w", encoding="utf-8") as f:
        f.write(to_markdown(data, []))
    links = [f"[{d}](archive/{d[:7]}/{d}.md)" for d in dates[:30]]
    with open(f"{ROOT}/README.md", "w", encoding="utf-8") as f:
        f.write(to_markdown(data, links))
    # 网页：docs/index.html + docs/archive/日期.html（所有日期都重建，往期下拉框才完整）
    os.makedirs(f"{ROOT}/docs/archive", exist_ok=True)
    for d in dates:
        with open(f"{ROOT}/data/{d}.json", encoding="utf-8") as f:
            dd = json.load(f)
        with open(f"{ROOT}/docs/archive/{d}.html", "w", encoding="utf-8") as f:
            f.write(to_html(dd, dates, depth=1))
    with open(f"{ROOT}/docs/index.html", "w", encoding="utf-8") as f:
        f.write(to_html(data, dates))
    open(f"{ROOT}/docs/.nojekyll", "w").close()


if __name__ == "__main__":
    main()
