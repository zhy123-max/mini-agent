# -*- coding: utf-8 -*-
"""crawler: 广度优先(BFS)站点爬虫 —— Agent 的第三个工具

特性: 同域限制 / 深度+页数双限制 / 并发抓取 / robots.txt 遵守
输出: 每页的标题 + URL + 正文摘要, 适合让 LLM 快速了解一个站点全貌
"""
import concurrent.futures as cf
import re
from collections import deque
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

import config
from agent.tools.web_fetch import _clean

_SKIP_EXT = re.compile(
    r"\.(jpg|jpeg|png|gif|webp|svg|css|js|json|xml|zip|rar|pdf|docx?|xlsx?|pptx?|mp[34]|avi|woff2?)$",
    re.I,
)


def _same_domain(url: str, base_host: str) -> bool:
    try:
        return urlparse(url).netloc.lower() == base_host.lower()
    except Exception:
        return False


def _fetch_page(url: str) -> tuple[str, str, list[str]]:
    """抓单页, 返回 (url, title, 站内链接列表); 失败返回空标题"""
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": config.get("user_agent")},
            timeout=config.get("fetch_timeout"),
        )
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            resp.encoding = resp.apparent_encoding or "utf-8"
    except Exception:
        return url, "", []

    soup = BeautifulSoup(resp.text, "html.parser")
    title = (soup.title.get_text(strip=True) if soup.title else "")[:80]
    links = []
    for a in soup.find_all("a", href=True):
        absolute = urljoin(url, a["href"])
        absolute, _ = urldefrag(absolute)  # 去掉 #fragment
        if absolute.startswith("http"):
            links.append(absolute)
    return url, title, links


def _page_summary(url: str) -> str:
    """抓取一页并输出 标题/URL/正文前 200 字符"""
    md = _light_text(url)
    return md


def _light_text(url: str) -> str:
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": config.get("user_agent")},
            timeout=config.get("fetch_timeout"),
        )
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            resp.encoding = resp.apparent_encoding or "utf-8"
        soup = BeautifulSoup(resp.text, "html.parser")
        title = (soup.title.get_text(strip=True) if soup.title else "")[:80]
        _clean(soup)
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:200]
        return f"- [{title or '(无标题)'}] {url}\n  {text}"
    except Exception as e:
        return f"- (抓取失败) {url}\n  {e}"


def _load_robots(start_url: str, parsed) -> RobotFileParser:
    """抓取并解析 robots.txt; 抓取失败/4xx 视为允许 (很多站点对默认 UA 返回 4xx)"""
    rp = RobotFileParser()
    base = f"{parsed.scheme}://{parsed.netloc}"
    try:
        resp = requests.get(f"{base}/robots.txt",
                            headers={"User-Agent": config.get("user_agent")},
                            timeout=8)
        if resp.status_code >= 400:
            rp.allow_all = True   # 无有效 robots.txt → 允许 (4xx)
        else:
            rp.parse(resp.text.splitlines())
    except Exception:
        rp.allow_all = True       # 网络异常 → 放行, 由页面级抓取自行容错
    return rp


def crawl_site(start_url: str, max_pages: int | None = None,
               max_depth: int | None = None) -> str:
    """BFS 爬取同域站点, 返回格式化摘要"""
    max_pages = max_pages or config.get("crawl_max_pages")
    max_depth = max_depth or config.get("crawl_max_depth")

    parsed = urlparse(start_url)
    if parsed.scheme not in ("http", "https"):
        return f"错误: 仅支持 http/https, 收到 {start_url!r}"
    base_host = parsed.netloc

    rp = _load_robots(start_url, parsed)

    queue = deque([(start_url, 0)])
    visited = {start_url}
    results, fetched = [], 0

    while queue and fetched < max_pages:
        url, depth = queue.popleft()
        if not rp.can_fetch("*", url):
            results.append(f"- (robots.txt 禁止) {url}")
            continue

        _, title, links = _fetch_page(url)
        results.append(_light_text(url))
        fetched += 1

        if depth >= max_depth:
            continue
        for link in links:
            if (_same_domain(link, base_host)
                    and not _SKIP_EXT.search(link)
                    and link not in visited):
                visited.add(link)
                queue.append((link, depth + 1))

    return (
        f"站点爬取完成: 起点 {start_url} | 共抓取 {fetched} 页 "
        f"(深度限制 {max_depth}, 页数限制 {max_pages})\n" + "\n".join(results)
    )


if __name__ == "__main__":  # 单测: python agent/tools/crawler.py <url>
    import sys
    print(crawl_site(sys.argv[1] if len(sys.argv) > 1 else "https://example.com"))
