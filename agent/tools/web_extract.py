# -*- coding: utf-8 -*-
"""web_extract: 通过阅读服务提取网页正文

定位: web_fetch 的补充。部分站点是 JS 壳页、强反爬或有地区访问限制,
直接抓 HTML 拿不到正文。本模块两条路径:
  1. Tavily Extract 云阅读服务(有 key 且额度可用时优先);
  2. 本地无头浏览器渲染(Edge --headless --dump-dom)兜底, 不依赖任何额度。
属于通用网页阅读能力, 不针对任何特定站点做特判。
"""
import os
import re
import shutil
import subprocess
import tempfile

import requests

import config

_ENDPOINT = "https://api.tavily.com/extract"
_MAX_URLS = 4
_MAX_CHARS = 30000


def _edge_path() -> str:
    """查找本机 Edge/Chrome 可执行文件(用于无头渲染兜底)"""
    cands = [os.environ.get("EDGE_PATH") or "",
             r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Google\Chrome\Application\chrome.exe",
             r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    for name in ("msedge", "chrome"):
        p = shutil.which(name)
        if p:
            return p
    return ""


def _edge_render(url: str) -> str:
    """用本机浏览器的无头模式渲染页面并导出 DOM, 提取纯文本(Markdown 风格)"""
    exe = _edge_path()
    if not exe:
        return ""
    prof = tempfile.mkdtemp(prefix="wb_edge_")
    try:
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run",
               "--no-default-browser-check", "--hide-scrollbars",
               "--mute-audio", "--disable-extensions",
               f"--user-data-dir={prof}",
               "--virtual-time-budget=9000",
               "--window-size=1366,900",
               "--dump-dom", url]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=22,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as e:
            html = (e.stdout or b"").decode("utf-8", "ignore")
            r = None
        else:
            html = (r.stdout or b"").decode("utf-8", "ignore")
        if not html or len(html) < 200:
            return ""
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
                tag.decompose()
            title = (soup.title.get_text(strip=True) if soup.title else "")[:100]
            text = soup.get_text("\n", strip=True)
        except Exception:
            text = re.sub(r"<[^>]+>", "\n", html)
        lines = [ln for ln in (s.strip() for s in text.splitlines()) if ln]
        out = "\n".join(lines)
        if not out.strip():
            return ""
        head = f"[本地渲染] {url}\n"
        if title:
            head = f"[本地渲染] 标题: {title}\n{url}\n"
        return head + out
    except Exception:
        return ""
    finally:
        shutil.rmtree(prof, ignore_errors=True)


def _split_urls(urls) -> list[str]:
    if isinstance(urls, str):
        cand = re.split(r"[\s,，;；]+", urls)
    elif isinstance(urls, (list, tuple)):
        cand = [str(u) for u in urls]
    else:
        cand = []
    out = []
    for u in cand:
        u = (u or "").strip().strip("<>\"'")
        if re.match(r"^https?://", u) and u not in out:
            out.append(u)
    return out[:_MAX_URLS]


def extract(url: str = "", max_chars: int | None = None) -> str:
    """提取一个或多个 URL 的正文 Markdown; 失败返回说明文本"""
    urls = _split_urls(url)
    if not urls:
        return "web_extract 需要至少一个 http(s) 链接"
    key = (config.get("tavily_api_key") or "").strip()
    max_chars = int(max_chars or _MAX_CHARS)
    blocks: list[str] = []
    for u in urls:
        body, err = _extract_one(u, key) if (key and not _QUOTA_DEAD) else ("", "")
        if body:
            blocks.append(f"[阅读服务正文] {u}\n{body[:max_chars]}")
            continue
        # 云阅读不可用/失败: 可选本地无头浏览器渲染兜底(默认关闭: 单页耗时 5~28s, 易拖慢预算)
        rendered = ""
        if config.as_dict().get("extract_local_render"):
            rendered = _edge_render(u)
        if rendered:
            blocks.append(rendered[:max_chars])
        else:
            blocks.append(f"[阅读服务] {u} 提取失败: {err or '本地渲染也未获取到内容'}")
    return "\n\n".join(blocks)


_QUOTA_DEAD = False   # 本进程内额度耗尽(432/433)后直接提示, 不再重复请求


def _extract_one(u: str, key: str) -> tuple[str, str]:
    """对单个 URL 调用阅读服务(advanced 深度优先, 失败/无权限时退回 basic)"""
    global _QUOTA_DEAD
    if _QUOTA_DEAD:
        return "", "阅读服务额度已用尽(本进程内不再重试), 请改用 web_fetch 或其他来源"
    s = requests.Session()
    s.trust_env = False       # 独立直连, 不受平台代理/临时 CA 影响
    last = ""
    for depth in ("advanced", "basic"):
        try:
            r = s.post(_ENDPOINT, json={"api_key": key, "urls": [u],
                                        "extract_depth": depth},
                       timeout=(5, 18))
        except requests.RequestException as e:
            last = f"{type(e).__name__}: {e}"
            continue
        if r.status_code != 200:
            last = f"HTTP {r.status_code}: {r.text[:160]}"
            if r.status_code in (432, 433):
                _QUOTA_DEAD = True
                last = ("阅读服务额度已用尽(HTTP %d), 本进程内不再重试; "
                        "请改用 web_fetch 或其他来源" % r.status_code)
                break
            if r.status_code in (401, 403, 429):
                break         # 鉴权/限流类错误, 换深度重试没有意义
            continue
        try:
            data = r.json()
        except ValueError:
            last = "响应不是 JSON"
            continue
        for it in data.get("results") or []:
            c = it.get("raw_content") or ""
            if c.strip():
                return c.strip(), ""
        for f in data.get("failed_results") or []:
            last = str(f.get("error") or f)[:200]
        if not last:
            last = "返回内容为空"
    return "", last or "未知错误"
