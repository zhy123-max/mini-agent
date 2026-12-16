# -*- coding: utf-8 -*-
"""多后端搜索融合模块 (本项目的核心亮点之一)

内置三个搜索后端:
  1. ddgs      —— DuckDuckGo 官方库(轻量 API 方式)
  2. ddg_html  —— 直接爬取 html.duckduckgo.com/html/ 的搜索结果页(纯爬虫实现)
  3. bing_html —— 直接爬取 Bing 搜索结果页(纯爬虫实现)

融合策略 (fuse_results):
  a) 各后端并发查询, 取每个后端 top_k 条
  b) 按 URL 归一化去重(去掉 utm 等跟踪参数)
  c) 轮流交错合并(round-robin), 保证各引擎结果公平混排
  d) 对混合结果做简单重排: 标题/摘要与查询词的重叠度 + 多引擎命中加分
"""
import concurrent.futures as cf
import re
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

import config

_HEADERS = {
    "User-Agent": config.get("user_agent"),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

# ---------------------------------------------------------------- 后端实现

def _search_ddgs(query: str, top_k: int) -> list[dict]:
    """后端 1: DuckDuckGo 库 (pip 包 ddgs)"""
    try:
        from ddgs import DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS  # 旧包名兜底
        except ImportError:
            return []
    try:
        raw = DDGS().text(query, max_results=top_k)
        return [
            {"title": r.get("title", ""), "url": r.get("href") or r.get("url", ""),
             "snippet": r.get("body", ""), "backend": "ddgs"}
            for r in raw
        ]
    except Exception:
        return []


def _search_ddg_html(query: str, top_k: int) -> list[dict]:
    """后端 2: 爬取 DuckDuckGo HTML 版结果页 (不依赖任何搜索库)"""
    url = "https://html.duckduckgo.com/html/"
    try:
        resp = requests.post(url, data={"q": query}, headers=_HEADERS,
                             timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for item in soup.select("div.result"):
            a = item.select_one("a.result__a")
            if not a or not a.get("href"):
                continue
            link = a["href"]
            # ddg html 版链接是 //duckduckgo.com/l/?uddg=<真实url> 需要解码
            if "uddg=" in link:
                m = re.search(r"uddg=([^&]+)", link)
                if m:
                    from urllib.parse import unquote
                    link = unquote(m.group(1))
            sn = item.select_one(".result__snippet")
            out.append({"title": a.get_text(strip=True), "url": link,
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "ddg_html"})
        return out[:top_k]
    except Exception:
        return []


def _clean_snippet(s: str) -> str:
    """清理搜索引擎摘要里的噪声 (日期前缀/阅读更多/多余空白)"""
    s = re.sub(r"\s+", " ", s or "")
    s = re.sub(r"^[\d]{4}年[\d]{1,2}月[\d]{1,2}日\s*·\s*", "", s)
    return s.replace("阅读更多", "").replace("…", "").strip()


def _search_bing_html(query: str, top_k: int) -> list[dict]:
    """后端 3: 爬取 Bing 搜索结果页 (不依赖任何搜索库)"""
    url = "https://www.bing.com/search?" + urlencode({"q": query, "setmkt": "zh-CN"})
    try:
        resp = requests.get(url, headers=_HEADERS,
                            timeout=config.get("fetch_timeout"))
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a")
            if not a or not a.get("href"):
                continue
            link = a["href"]
            # 过滤 Bing 广告/跳转链接 (bing.com/ck/a), 并尝试解出真实 URL
            if "bing.com/ck/a" in link:
                real = _decode_bing_redirect(link)
                if not real:
                    continue
                link = real
            sn = li.select_one(".b_caption p") or li.select_one("p")
            out.append({"title": a.get_text(strip=True), "url": link,
                        "snippet": _clean_snippet(sn.get_text(" ", strip=True)) if sn else "",
                        "backend": "bing_html"})
        return out[:top_k]
    except Exception:
        return []


def _decode_bing_redirect(link: str) -> str:
    """解码 Bing /ck/a 跳转链接里的真实 URL (u=a1<base64url>)"""
    try:
        m = re.search(r"[?&]u=a1([^&]+)", link)
        if not m:
            return ""
        b64 = m.group(1).replace("-", "+").replace("_", "/")
        b64 += "=" * (-len(b64) % 4)
        import base64
        return base64.b64decode(b64).decode("utf-8", "ignore")
    except Exception:
        return ""


_BACKENDS = {
    "ddgs": _search_ddgs,
    "ddg_html": _search_ddg_html,
    "bing_html": _search_bing_html,
}

# 文档类查询触发词 -> 触发检索增强(query rewriting)
_DOC_HINTS = ("documentation", "docs", "官方文档", "文档")
_DOC_STOP = {"python", "library", "lib", "docs", "documentation", "api",
             "tutorial", "guide", "package", "module", "the", "of", "for", "and"}

# ---------------------------------------------------------------- 融合逻辑

_TRACKING_PARAMS = re.compile(r"^(utm_|spm|from|ref|gclid|fbclid)")

def _normalize_url(url: str) -> str:
    """URL 归一化: 小写域名 + 去掉跟踪参数, 用于跨引擎去重"""
    try:
        p = urlparse(url)
        q = [(k, v) for k, v in parse_qs(p.query).items()
             if not _TRACKING_PARAMS.match(k)]
        return urlunparse((p.scheme.lower(), p.netloc.lower(),
                           p.path.rstrip("/") or "/", p.params,
                           urlencode(q, doseq=True), ""))
    except Exception:
        return url


def fuse_results(all_results: list[list[dict]], query: str) -> list[dict]:
    """多引擎融合: 去重 -> 轮流交错合并 -> 关键词重叠重排"""
    # 1) 轮流交错合并 + URL 去重
    seen, merged = set(), []
    max_len = max((len(r) for r in all_results), default=0)
    for i in range(max_len):
        for results in all_results:
            if i < len(results):
                item = results[i]
                key = _normalize_url(item["url"])
                if key in seen or not key.startswith("http"):
                    continue
                seen.add(key)
                item["engines"] = 1
                merged.append(item)

    # 2) 简单重排: 查询词重叠度 + 多引擎命中加分 + URL 命中加分
    tokens = set(re.findall(r"\w+", query.lower()))
    def score(it: dict) -> float:
        text = (it["title"] + " " + it["snippet"]).lower()
        overlap = sum(1 for t in tokens if t in text) / max(len(tokens), 1)
        url_hit = sum(1 for t in tokens if t in it["url"].lower())
        return overlap * 2 + it["engines"] * 1.5 + url_hit * 1.0

    merged.sort(key=score, reverse=True)
    return merged


# ---------------------------------------------------------------- 对外入口

def web_search_items(query: str, top_k: int | None = None) -> list[dict]:
    """多后端融合搜索, 返回结构化结果列表 (问答/评测使用)"""
    import time

    top_k = top_k or config.get("search_top_k")
    backends = [b for b in config.get("search_backends") if b in _BACKENDS]
    jobs = [(b, _BACKENDS[b], query) for b in backends]

    # 检索增强: 文档类查询自动追加改写查询, 帮助命中官方文档/PyPI
    # 包名选择: 取查询中非停用词的第一个英文词 (如 "Python requests documentation" -> requests)
    cands = [t for t in re.findall(r"[A-Za-z][A-Za-z0-9._\-]{2,}", query)
             if t.lower() not in _DOC_STOP]
    if cands and any(h in query.lower() for h in _DOC_HINTS):
        pkg = cands[0]
        jobs.append(("rewrite", _search_bing_html, f"{pkg} python library docs"))

    # 并发调用各后端, 单个失败不影响整体; 15s 截止时间内谁完成谁参与融合
    used, all_results = [], []
    pool = cf.ThreadPoolExecutor(max_workers=len(jobs))
    futs = {pool.submit(fn, q, top_k): b for b, fn, q in jobs}
    deadline = time.time() + 15
    pending = set(futs)
    while pending and time.time() < deadline:
        done, pending = cf.wait(pending, timeout=2,
                                return_when=cf.FIRST_COMPLETED)
        for f in done:
            try:
                r = f.result(timeout=1)
            except Exception:
                r = []
            if r:
                used.append(futs[f])
            all_results.append(r)
    pool.shutdown(wait=False, cancel_futures=True)

    fused = fuse_results(all_results, query)[: top_k * 2]
    for it in fused:
        it["_backends_used"] = used
    return fused


def web_search(query: str, top_k: int | None = None) -> str:
    """多后端融合搜索, 返回格式化文本(供 Agent 工具/CLI 使用)"""
    fused = web_search_items(query, top_k)

    if not fused:
        return f"搜索 [{query}] 无结果 (所有后端均失败)"

    used = fused[0].get("_backends_used", [])
    lines = [f"搜索 [{query}] 共 {len(fused)} 条 (后端融合: {', '.join(used)})"]
    for i, it in enumerate(fused, 1):
        lines.append(f"{i}. {it['title']}")
        lines.append(f"   链接: {it['url']}")
        if it["snippet"]:
            lines.append(f"   摘要: {it['snippet'][:150]}")
    return "\n".join(lines)
