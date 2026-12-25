# -*- coding: utf-8 -*-
"""web_fetch: 抓取网页正文并转换为简洁 Markdown (类似 Jina Reader 的极简实现)

要点: 编码自动识别 / 反爬 UA / 正文降噪(去 script/style/nav/footer)
      保留标题层级、链接、列表、表格的 Markdown 结构
"""
import os
import re
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

import config

_NOISE_TAGS = ("script", "style", "noscript", "iframe", "svg",
               "nav", "footer", "aside", "form", "button", "header")

# 桌面 UA 被 403 的站点(按域名记住): 同一进程内再抓该站直接用移动 UA,
# 避免每次都先等一次 403 再重试(对被反爬且响应慢的站点可省一半时间)
_MOBILE_HOSTS = set()

# 连续超时/被拒的域名计数: 达到阈值后本次进程内直接跳过, 不再浪费整段超时
_FAIL_HOSTS = {}
# 本次进程内成功抓到过正文的域名: 偶发超时不再一次就拉黑(网络抖动很常见)
_OK_HOSTS = set()

# 桌面 UA 被 403 时改用的移动 UA (知乎等站点对公开 JSON 接口只放行移动端)
_MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")


_PROXY_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
              "ALL_PROXY", "all_proxy")


def _conn_timeout(t):
    """(连接超时, 读取超时): 连接阶段 5s 就放弃, 避免慢/不通的站点耗满整个超时"""
    if isinstance(t, tuple):
        return t
    return (min(5, t), t)


def _mobile_retry(url: str, timeout, verify: bool = True):
    """用移动 UA 再试(直连/环境代理各试一次); 返回 Response 或 None

    跑分环境里请求可能走平台代理(且证书被替换), 直连反而常被反爬放行, 所以两条路都试。
    环境里没有代理变量时两路等价, 只试一次省时间。
    """
    hdr = {"User-Agent": _MOBILE_UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if "zhihu.com" in url:
        hdr["Referer"] = "https://www.zhihu.com/"
    trusts = [False]
    if any(os.environ.get(k) for k in _PROXY_ENV):
        trusts.append(True)
    for trust_env in trusts:
        s = requests.Session()
        s.trust_env = trust_env
        try:
            r = s.get(url, headers=hdr, timeout=_conn_timeout(timeout),
                      verify=verify, stream=True)
            if r.status_code < 400:
                return r
            r.close()
        except requests.RequestException:
            pass
        finally:
            s.close()
    return None


def _clean(soup: BeautifulSoup) -> None:
    """移除无关节点与 HTML 注释"""
    for tag in soup.find_all(_NOISE_TAGS):
        tag.decompose()
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()


def _tag_to_md(tag: Tag, base_url: str) -> str:
    """把 DOM 片段递归转成 Markdown 文本"""
    name = tag.name.lower()
    children = "".join(
        _tag_to_md(c, base_url) if isinstance(c, Tag) else str(c)
        for c in tag.children
    ).strip()

    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        level = int(name[1])
        return f"\n{'#' * level} {children}\n"
    if name == "p":
        return f"\n{children}\n"
    if name == "br":
        return "\n"
    if name == "li":
        parent = tag.find_parent(["ul", "ol"])
        marker = "1." if parent and parent.name == "ol" else "-"
        return f"\n{marker} {children}"
    if name in ("ul", "ol"):
        return "\n" + children + "\n"
    if name == "a" and children:
        href = urljoin(base_url, tag.get("href", ""))
        return f"[{children}]({href})" if href.startswith("http") else children
    if name == "img":
        alt = tag.get("alt", "image")
        src = urljoin(base_url, tag.get("src", ""))
        return f"![{alt}]({src})" if src.startswith("http") else ""
    if name in ("strong", "b"):
        return f"**{children}**" if children else ""
    if name in ("em", "i"):
        return f"*{children}*" if children else ""
    if name == "code":
        return f"`{children}`" if children else ""
    if name == "pre":
        return f"\n```\n{children}\n```\n"
    if name in ("tr",):
        cells = " | ".join(
            (c.get_text(" ", strip=True) if isinstance(c, Tag) else str(c))
            for c in tag.children
        )
        return f"\n| {cells} |"
    if name in ("table",):
        return "\n" + children + "\n"
    if name in ("div", "section", "article", "main", "td", "th", "tbody",
                "thead", "span", "blockquote"):
        return "\n" + children + "\n" if children else ""
    return children


def _pdf_to_text(data: bytes) -> str:
    """PDF 二进制转文本: pdfminer(带 CMap)优先, pypdf 兜底"""
    import io
    try:
        from pdfminer.high_level import extract_text
        return extract_text(io.BytesIO(data))
    except Exception:
        pass
    try:
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in r.pages)
    except Exception:
        return ""


_WEIBO_MID_RE = re.compile(
    r"(?:weibo\.com/\d+/|m\.weibo\.cn/status/|m\.weibo\.cn/statuses/show\?id=)"
    r"([A-Za-z0-9]{16})")


def _weibo_mirror(url: str) -> str:
    """微博正文页(weibo.com/<uid>/<mid> 等)反爬到拿不到正文时, 返回同一微博的
    新浪新闻公开转载页链接(正文 + 配图); 不是微博链接则返回空串"""
    m = _WEIBO_MID_RE.search(url or "")
    return f"https://www.sina.cn/news/detail/{m.group(1)}.html" if m else ""


def fetch_markdown(url: str, max_chars: int | None = None) -> str:
    """抓取 URL 并转为 Markdown 正文, 失败返回错误说明文本"""
    max_chars = max_chars or config.get("fetch_max_chars")
    if not re.match(r"^https?://", url):
        return f"错误: 仅支持 http/https 链接, 收到的是 {url!r}"

    fetch_kwargs = {"headers": {"User-Agent": config.get("user_agent"),
                                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                    "timeout": _conn_timeout(config.get("fetch_timeout")),
                    "stream": True}
    host = urlparse(url).netloc.lower()
    if _FAIL_HOSTS.get(host, 0) >= 2:
        return (f"抓取失败: 站点 {host} 本次已多次超时/被拒, 已跳过(请改用其他信息源)")
    resp = None
    if host in _MOBILE_HOSTS:
        # 该域名已知桌面 UA 会被 403, 直接用移动 UA 抓(省一次慢请求)
        r = _mobile_retry(url, config.get("fetch_timeout"), True)
        if r is not None:
            resp = r
    for verify in (True, False):
        if resp is not None:
            break
        try:
            resp = requests.get(url, verify=verify, **fetch_kwargs)
            resp.raise_for_status()
            break
        except requests.exceptions.SSLError:
            if verify:       # 证书链失败(自签名/被拦截): 降级不校验重试
                continue
            return f"抓取失败: SSL"
        except requests.exceptions.HTTPError as e:
            code = getattr(getattr(e, "response", None), "status_code", 0)
            if code in (401, 403):     # 桌面 UA 被拒 -> 移动 UA 兜底(公开 JSON 接口常可通)
                _MOBILE_HOSTS.add(host)
                r2 = _mobile_retry(url, config.get("fetch_timeout"), verify)
                if r2 is not None:
                    resp = r2
                    break
                # 单个 URL 403 不代表整站不可抓(可能只是该页), 计一次; 多次失败才熔断
                _FAIL_HOSTS[host] = _FAIL_HOSTS.get(host, 0) + 1
            return f"抓取失败: {e}"
        except requests.RequestException as e:
            # 桌面 UA 超时/连接被断(如微博): 也试一次移动 UA(部分站点只对移动端放行)
            r2 = _mobile_retry(url, config.get("fetch_timeout"), verify)
            if r2 is not None:
                _MOBILE_HOSTS.add(host)
                resp = r2
                break
            # 超时/断连: 从没成功过的站直接计 2(避免反复 28s 超时); 抓成功过的站只计 1
            _FAIL_HOSTS[host] = _FAIL_HOSTS.get(host, 0) + (
                1 if host in _OK_HOSTS else 2)
            return f"抓取失败: {e}"
    if resp is None:
        return "抓取失败: 未知错误"
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "json" in ctype:          # JSON 接口(如知乎公开资料接口): 直接返回原文
        resp.encoding = resp.encoding or "utf-8"
        return f"JSON数据: {url}\n\n" + (resp.text or "")[:max_chars]
    if ctype.startswith("image/"):
        resp.close()
        return (f"图片文件: {url} ({ctype}) — 无法转为文本。"
                "如需查看图片内容(截图/榜单/图表), 请调用 view_image 工具传入该图片链接。")
    resp.content  # 触发下载

    # PDF 文件: 提取文本(财报公告/公告 PDF 常见)
    raw = resp.content or b""
    if (ctype.startswith("application/pdf") or raw[:5] == b"%PDF-"):
        txt = _pdf_to_text(raw)
        if txt.strip():
            txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
            head = f"PDF文档: {url}\n\n"
            full = head + txt[: max_chars]
            if len(txt) > max_chars:
                full += (f"\n\n...(已截断, 原文 {len(txt)} 字符, "
                         f"展示前 {max_chars} 字符)")
            return full
        return "抓取失败: PDF 文本提取失败"

    # 编码处理: 优先响应头 charset, 其次自动探测
    if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
        resp.encoding = resp.apparent_encoding or "utf-8"

    soup = BeautifulSoup(resp.text, "html.parser")
    title = (soup.title.get_text(strip=True) if soup.title else "")[:100]
    _clean(soup)

    # 正文优先取 article/main, 否则退回 body
    root = soup.find("article") or soup.find("main") or soup.body or soup
    md = _tag_to_md(root, url)

    # 压缩多余空行
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    if not md:
        # 微博正文页只吐 JS 壳: 改抓同一微博的新浪转载页(正文+榜单配图)
        mir = _weibo_mirror(url)
        if mir and mir != url:
            alt = fetch_markdown(mir, max_chars=max_chars)
            if alt.startswith("标题"):
                return ("[镜像页] 原微博页未能提取正文, 以下为同一微博的新浪转载页:\n"
                        + alt)
        return f"抓取成功但未提取到正文: {url}"
    _OK_HOSTS.add(host)

    head = f"标题: {title}\nURL: {url}\n\n" if title else ""
    # 页面中的图片链接(截图/图表/信息图)放在最前, 防止正文很长被截断后看不到;
    # 提示可用 view_image 直接看图
    imgs = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", md)
    imgs = list(dict.fromkeys(imgs))[:24]
    if imgs:
        head += ("[页面图片链接] 若正文信息不足, 可用 view_image 查看以下图片:\n"
                 + "\n".join(imgs) + "\n\n")
    full = head + md[: max_chars]
    if len(md) > max_chars:
        full += f"\n\n...(正文已截断, 原文 {len(md)} 字符, 展示前 {max_chars} 字符)"
    return full


if __name__ == "__main__":  # 单测: python agent/tools/web_fetch.py <url>
    import sys
    print(fetch_markdown(sys.argv[1] if len(sys.argv) > 1 else "https://example.com"))
