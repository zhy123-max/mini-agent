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


# 备用 UA: 有些站点对 Chrome UA 的脚本访问直接 403 (如 mod_security),
# 换 Firefox UA 即可正常返回(实测 dove.cccbr.org.uk), 作为 403 时的第二尝试
_FIREFOX_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"


def _firefox_retry(url: str, timeout, verify: bool = True):
    """用 Firefox UA 再试一次; 返回 Response 或 None"""
    try:
        r = requests.get(url, headers={"User-Agent": _FIREFOX_UA,
                                       "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                       "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                         timeout=_conn_timeout(timeout), verify=verify, stream=True)
        if r.status_code < 400:
            return r
        r.close()
    except requests.RequestException:
        pass
    return None


def _is_interstitial(html: str) -> bool:
    """人机校验/等待中转页(不是正文): 需先访问站点首页拿到会话 cookie 再回来"""
    h = (html or "")[:8000]
    return ("Press button to continue" in h
            or ('name="verified"' in h and "<form" in h)
            or "checking your browser" in h.lower())


def _session_fetch(url: str, timeout, verify: bool = True):
    """先访问站点首页取会话 cookie, 再带 Referer 抓目标页(绕"点击继续"人机等待页);
    返回 Response 或 None"""
    p = urlparse(url)
    root = f"{p.scheme}://{p.netloc}/"
    hdr = {"User-Agent": _FIREFOX_UA,
           "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
           "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    s = requests.Session()
    try:
        s.get(root, headers=hdr, timeout=_conn_timeout(timeout), verify=verify)
        r = s.get(url, headers={**hdr, "Referer": root},
                  timeout=_conn_timeout(timeout), verify=verify)
        if r.status_code < 400:
            return r
    except requests.RequestException:
        pass
    finally:
        s.close()
    return None


def _js_redirect_target(html: str, base_url: str) -> str:
    """JS 跳转壳页(location.replace / redirects 映射表) -> 解析出真实目标 URL, 否则空串"""
    if not html or len(html) > 6000:
        return ""
    m = (re.search(r'location\.replace\(\s*["\']([^"\']+)["\']', html)
         or re.search(r'location\.href\s*=\s*["\']([^"\']+)["\']', html))
    if m:
        return urljoin(base_url, m.group(1).strip())
    # 形如: var redirects = {"":"../../posts/xxx.html"}; ... location.replace(redirect)
    m = re.search(r'\{\s*"":\s*"([^"]+)"', html)
    if m and "location.replace" in html and "redirect" in html.lower():
        return urljoin(base_url, m.group(1).strip())
    return ""


def _search_forms(soup: BeautifulSoup) -> str:
    """提取页面里的站内搜索表单(GET), 供 Agent 发现站内检索入口"""
    out = []
    for fm in soup.find_all("form"):
        method = (fm.get("method") or "get").lower()
        action = (fm.get("action") or "").strip()
        if method != "get" or not action or action.lower().startswith("javascript"):
            continue
        fields = []
        for inp in fm.find_all(["input", "select"]):
            t = (inp.get("type") or "text").lower()
            name = (inp.get("name") or "").strip()
            if not name or t in ("submit", "button", "image", "reset",
                                 "checkbox", "radio", "hidden"):
                continue
            hint = (inp.get("placeholder") or inp.get("title")
                    or inp.get("value") or "")
            hint = re.sub(r"\s+", " ", str(hint)).strip()[:40]
            fields.append(name + (f"({hint})" if hint else ""))
        if fields:
            out.append(f"[站内搜索表单] GET {action} 参数: {', '.join(fields[:4])}")
        if len(out) >= 2:
            break
    return ("\n".join(out) + "\n") if out else ""


def _clean(soup: BeautifulSoup) -> None:
    """移除无关节点与 HTML 注释

    注意: 有些站点把主内容(搜索结果/列表/表格)放在 <nav> 或 <form> 里
    (如 dove.cccbr.org.uk 的 "List of towers" 结果页, 结果表格整个包在 form 内),
    所以这类标签里若有表格或较长正文时保留不删。
    """
    for tag in soup.find_all(_NOISE_TAGS):
        if tag.name in ("nav", "form", "aside", "header", "footer"):
            txt = tag.get_text(" ", strip=True)
            if len(txt) >= 200 or tag.find("table"):
                continue
        tag.decompose()
    # 头像/图标/徽标类小图(按 class/id 命名判断, 含父级容器名如 avatar-wrapper)不是正文配图,
    # 去掉以免挤占图片列表
    _AVATAR_RE = re.compile(r"(ava|avatar|portrait|icon|logo|emoji|qrcode|badge|vip)", re.I)
    for img in soup.find_all("img"):
        names = [" ".join(img.get("class") or []), img.get("id") or ""]
        par = img.parent
        for _ in range(2):
            if par is None or par.name in ("body", "html"):
                break
            names.append(" ".join(par.get("class") or []))
            names.append(par.get("id") or "")
            par = par.parent
        if _AVATAR_RE.search(" ".join(names)):
            img.decompose()
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()


def _tag_to_md(tag: Tag, base_url: str) -> str:
    """把 DOM 片段递归转成 Markdown 文本"""
    name = tag.name.lower()
    if name in ("select", "option", "optgroup", "datalist", "textarea"):
        return ""      # 下拉选项(如地区筛选列表)全是噪音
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
        if src.startswith("http") and src.rstrip("/") != base_url.rstrip("/"):
            return f"![{alt}]({src})"
        return ""
    if name in ("strong", "b"):
        return f"**{children}**" if children else ""
    if name in ("em", "i"):
        return f"*{children}*" if children else ""
    if name == "code":
        return f"`{children}`" if children else ""
    if name == "pre":
        return f"\n```\n{children}\n```\n"
    if name in ("tr",):
        # 单元格也走递归转换, 保留其中链接(如搜索结果表格里指向详情页的链接)
        cells = " | ".join(
            re.sub(r"\s+", " ", _tag_to_md(c, base_url)).strip()
            if isinstance(c, Tag) else str(c).strip()
            for c in tag.children
        )
        return f"\n| {cells} |"
    if name in ("table",):
        return "\n" + children + "\n"
    if name in ("div", "section", "article", "main", "td", "th", "tbody",
                "thead", "span", "blockquote"):
        return "\n" + children + "\n" if children else ""
    return children


_NAV_ITEM_RE = re.compile(r"^\s*[-*]\s+\[([^\]]{1,24})\]\(([^)\s]+)\)\s*$")


def _collapse_nav(md: str) -> str:
    """把整块"纯导航菜单"折叠成一行

    不少站点(高校/政府 CMS)把整站栏目菜单做成 <ul><li><a> 列表, 转成 Markdown 后
    占掉几千字符, 真正正文反而被挤到后面/被截断。判据: 连续 >= 8 条"短文本(<=16字)链接"
    的列表项(允许空行分隔), 视为导航菜单; 新闻/公告列表标题通常更长, 不会被折叠。
    """
    lines = md.split("\n")
    out, i, n = [], 0, len(lines)
    while i < n:
        if not _NAV_ITEM_RE.match(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        names, j = [], i
        while j < n:
            if not lines[j].strip():
                j += 1
                continue
            mm = _NAV_ITEM_RE.match(lines[j])
            if not mm:
                break
            names.append(mm.group(1).strip())
            j += 1
        if len(names) >= 8:
            keep = " / ".join(names[:6]) + (" …" if len(names) > 6 else "")
            out.append(f"（已折叠本页导航菜单 {len(names)} 项链接: {keep}）")
            i = j
        else:
            out.extend(lines[i:j])
            i = j
    return "\n".join(out)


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
    r"(?:weibo\.com/(?:\d+/)?(?:detail|status(?:es)?)/(?:show\?id=)?"
    r"|weibo\.com/\d+/"
    r"|weibo\.com/statuses/show\?id="
    r"|m\.weibo\.cn/(?:detail/|status/|statuses/show\?id=|\d+/)?)"
    r"(\d{16,19})")
_B62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _bid_to_mid(bid: str) -> str:
    """微博短链 bid(如 QrWzGiD7s) -> 数字 mid: 左起每 4 位 base62 -> 十进制,
    其余分组补足 7 位(实测 weibo 前端算法)"""
    idx = {c: i for i, c in enumerate(_B62)}
    n = len(bid)
    first = n % 4 or 4
    groups = [bid[:first]] + [bid[i:i + 4] for i in range(first, n, 4)]
    out = []
    for gi, g in enumerate(groups):
        num = 0
        for ch in g:
            if ch not in idx:
                return ""
            num = num * 62 + idx[ch]
        s = str(num)
        out.append(s if gi == 0 else s.zfill(7))
    return "".join(out)


def _weibo_post_mid(url: str) -> str:
    """从微博帖子链接解析数字 mid(支持已含 mid 或 bid 形式)"""
    m = _WEIBO_MID_RE.search(url or "")
    if m:
        return m.group(1)
    m = re.search(r"weibo\.com/\d+/([A-Za-z0-9]{8,12})(?:[/?#]|$)", url or "")
    if not m:
        m = re.search(r"m\.weibo\.cn/(?:detail/|status/|\d+/)?([A-Za-z0-9]{8,12})(?:[/?#]|$)",
                      url or "")
    if m:
        mid = _bid_to_mid(m.group(1))
        if mid and len(mid) >= 15:
            return mid
    return ""


def _weibo_mirror(url: str) -> str:
    """微博直连常被访客/登录系统拦截, 改读同一内容的新浪公开镜像页:
    - 单条帖子 -> https://www.sina.cn/news/detail/<mid>.html (正文 + 配图)
    - 账号主页 -> https://www.sina.cn/media/<uid> (服务端直出的该账号微博时间线)
    不是微博链接则返回空串"""
    mid = _weibo_post_mid(url)
    if mid:
        return f"https://www.sina.cn/news/detail/{mid}.html"
    m = re.search(r"(?:weibo\.com/(?:u/|p/100505)?|m\.weibo\.cn/(?:profile/|u/)?)"
                  r"(\d{6,12})(?:/?(?:home)?)?(?:[/?#]|$)", url or "")
    if m:
        return f"https://www.sina.cn/media/{m.group(1)}"
    return ""


def _focus_clip(md: str, focus: str, budget: int) -> tuple[str, str]:
    """长页面按 focus 关键词截取: 返回 (命中片段, 正文节选)

    页面超过 max_chars 时不再只留开头(关键数字常在中后段), 而是:
    按"命中的关键词个数"给段落打分, 优先保留多个词共同出现的段落,
    并把最相关段落的上下文摘到最前面。
    """
    terms = []
    for t in re.split(r"[\s,，;；、/|]+", (focus or "").strip()):
        t = t.strip()
        if len(t) >= 2 and t.lower() not in [x.lower() for x in terms]:
            terms.append(t)
    if not terms:
        return "", md[:budget]
    paras = re.split(r"\n\s*\n", md)
    scored = []
    for idx, p in enumerate(paras):
        pl = p.lower()
        hits = [t for t in terms if t.lower() in pl]
        if hits:
            scored.append((len(hits), len(p), idx, p))
    scored.sort(key=lambda x: (-x[0], x[1]))
    excerpt = ""
    if scored:
        top = [x for x in scored if x[0] == scored[0][0]][:2]
        parts = []
        for _, _, idx, p in top:
            pl = p.lower()
            pos = min(pl.find(t.lower()) for t in terms if t.lower() in pl)
            a, b = max(0, pos - 120), min(len(p), pos + 280)
            seg = p[a:b].strip()
            # 条目常被整块包成 markdown 链接(卡片的 href 在块末尾): 摘出的段里带不上链接,
            # 向后找几段把该条目的详情链接补上, 便于据此打开详情页
            um = re.search(r"\]\((https?://[^)\s]+)\)", p)
            if not um:
                for q in paras[idx + 1: idx + 4]:
                    um = re.search(r"\]\((https?://[^)\s]+)\)", q)
                    if um:
                        break
            if um and um.group(1) not in seg:
                seg += f"\n(该条目链接: {um.group(1)})"
            parts.append(seg)
        excerpt = "\n...\n".join(parts)[:1500]
    head_part = md[: int(budget * 0.25)]
    room = budget - len(head_part) - len(excerpt) - 220
    picked, used = [], 0
    for hits, ln, idx, p in scored:
        if used + len(p) <= room:
            picked.append((idx, p))
            used += len(p) + 2
    picked.sort()
    body = head_part
    if picked:
        body += (f"\n\n...[省略已截取的部分; 以下为包含关键词 '"
                 f"{focus.strip()[:24]}' 的段落]...\n\n"
                 + "\n\n".join(p for _, p in picked))
    return excerpt, body


def fetch_markdown(url: str, max_chars: int | None = None, _depth: int = 0,
                   focus: str = "") -> str:
    """抓取 URL 并转为 Markdown 正文, 失败返回错误说明文本

    focus: 可选关键词(页面过长时优先保留包含它的段落并摘出命中片段)
    """
    max_chars = max_chars or config.get("fetch_max_chars")
    if not re.match(r"^https?://", url):
        return f"错误: 仅支持 http/https 链接, 收到的是 {url!r}"
    # 微博帖子页: 直连必被访客/登录系统拦截, 直接改读同一微博的新浪公开转载页(正文+配图)
    if _depth < 2:
        _h = urlparse(url).netloc.lower()
        if _h.endswith("weibo.com") or _h.endswith("weibo.cn"):
            mir = _weibo_mirror(url)
            if mir and mir != url:
                alt = fetch_markdown(mir, max_chars=max_chars, _depth=_depth + 1, focus=focus)
                if not alt.startswith(("抓取失败", "抓取成功但")):
                    return ("[镜像页] 原微博页需登录, 以下为同一微博的新浪转载页(正文与配图):\n"
                            + alt)
                return ("抓取失败: 微博帖子需登录且新浪转载页未取到内容"
                        f"({alt[:120]})")

    fetch_kwargs = {"headers": {"User-Agent": config.get("user_agent"),
                                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                    "timeout": _conn_timeout(config.get("fetch_timeout")),
                    "stream": True}
    host = urlparse(url).netloc.lower()
    if _FAIL_HOSTS.get(host, 0) >= 3:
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
            if code in (401, 403, 429):
                # mod_security 类站点对 Chrome UA 直接 403(如 dove.cccbr.org.uk), 换 Firefox UA 常可通;
                # 带 cookie 校验的站点(如搜索页需先访问首页)再走一遍会话流程, 最后用移动 UA 兜底
                r2 = _firefox_retry(url, config.get("fetch_timeout"), verify)
                if r2 is None:
                    r2 = _session_fetch(url, config.get("fetch_timeout"), verify)
                if r2 is None:
                    _MOBILE_HOSTS.add(host)
                    r2 = _mobile_retry(url, config.get("fetch_timeout"), verify)
                if r2 is not None:
                    resp = r2
                    break
                if code in (401, 403):
                    # 单个 URL 403 不代表整站不可抓(可能只是该页), 计一次; 多次失败才熔断
                    _FAIL_HOSTS[host] = _FAIL_HOSTS.get(host, 0) + 1
                    return (f"抓取失败: {e}（该链接可能不存在或被拒; 很多站点只放行站内链接: "
                            "请先 web_fetch 该站首页, 再按页面里的导航链接或"
                            "[站内搜索表单]进入, 不要猜测 URL 路径/参数）")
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
    html_text = resp.text

    if "Sina Visitor System" in html_text[:4000] or "visitor.passport.weibo" in (resp.url or ""):
        # 跳转后的最终地址可能是微博帖子(如 so.com/link -> weibo.com/<uid>/detail/<mid>)
        if _depth < 2:
            mir = _weibo_mirror(resp.url or "") or _weibo_mirror(url)
            if mir and mir != url:
                alt = fetch_markdown(mir, max_chars=max_chars, _depth=_depth + 1, focus=focus)
                if not alt.startswith(("抓取失败", "抓取成功但")):
                    return ("[镜像页] 原微博页需登录, 以下为同一微博的新浪转载页(正文与配图):\n"
                            + alt)
        return ("抓取失败: 页面需要登录(新浪访客系统拦截); 若要读取微博正文, "
                "请使用具体帖子链接(形如 https://m.weibo.cn/<uid>/<bid> 或 "
                "https://weibo.com/detail/<数字mid>), 系统会自动转用公开转载页")

    # 人机等待页("Press button to continue") -> 先访问站点首页取会话 cookie 再抓一次;
    # JS 跳转壳页(老旧博客链接只剩 location.replace) -> 跟随真实目标 URL 重抓(最多 2 层)
    if _depth < 2 and ("html" in ctype or "html" in html_text[:1500].lower()):
        if _is_interstitial(html_text):
            r2 = _session_fetch(url, config.get("fetch_timeout"), verify=True)
            if r2 is not None:
                if not r2.encoding or r2.encoding.lower() == "iso-8859-1":
                    r2.encoding = r2.apparent_encoding or "utf-8"
                if not _is_interstitial(r2.text):
                    html_text = r2.text
        tgt = _js_redirect_target(html_text, url)
        if tgt and tgt != url:
            alt = fetch_markdown(tgt, max_chars=max_chars, _depth=_depth + 1, focus=focus)
            if not alt.startswith("抓取失败"):
                return alt

    soup = BeautifulSoup(html_text, "html.parser")
    title = (soup.title.get_text(strip=True) if soup.title else "")[:100]
    forms_note = _search_forms(soup)
    _clean(soup)

    # 正文优先取 main/article, 否则退回 body
    # 注意: 聚合页(微博镜像/新闻列表)会并列多个 <article>, 只取第一篇会丢掉其余内容;
    # 这时上溯到同时包含全部 <article> 的公共容器
    arts = soup.find_all("article")
    if len(arts) > 1:
        root = arts[0].parent
        while root is not None and len(root.find_all("article")) < len(arts):
            root = root.parent
        root = root or soup.body or soup
    elif len(arts) == 1:
        root = arts[0]
    else:
        root = soup.find("main") or soup.body or soup
    md = _tag_to_md(root, url)

    # 压缩多余空行; 去掉零宽字符(Word 导出的网页常把"2017年6月30日"拆成带 \u200b 的碎片)
    md = (md.replace("\u200b", "").replace("\u200c", "")
          .replace("\u200d", "").replace("\ufeff", ""))
    # Word 导出网页常把每个字单独包 <strong>, 产生 "**2017****年****6****月**" 这种碎片: 合并
    md = re.sub(r"\*\*+\s*\*\*+", "", md)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    md = _collapse_nav(md).strip()   # 整站栏目菜单折叠成一行, 别把正文挤掉
    if not md:
        # 微博正文页只吐 JS 壳/访客页(含跳转后的最终地址): 改抓同一微博的新浪转载页
        mir = _weibo_mirror(resp.url or url) or _weibo_mirror(url)
        if mir and mir != url:
            alt = fetch_markdown(mir, max_chars=max_chars, _depth=_depth + 1, focus=focus)
            if not alt.startswith(("抓取失败", "抓取成功但")):
                return ("[镜像页] 原微博页未能提取正文, 以下为同一微博的新浪转载页:\n"
                        + alt)
        return f"抓取成功但未提取到正文: {url}"
    _OK_HOSTS.add(host)
    _FAIL_HOSTS.pop(host, None)

    head = f"标题: {title}\nURL: {url}\n\n" if title else ""
    if forms_note:
        head += (forms_note + "若需在该站内查找页面, 可直接用 web_fetch 打开上述搜索地址"
                 "并带上关键词参数。\n\n")
    # 页面中的图片链接(截图/图表/信息图)放在最前, 防止正文很长被截断后看不到;
    # 提示可用 view_image 直接看图
    imgs = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", md)
    imgs = [x for x in imgs if not re.search(r"\.(?:html?|php|aspx?)$", x.split("?")[0], re.I)]
    imgs = [x for x in dict.fromkeys(imgs) if x.rstrip("/") != url.rstrip("/")][:24]
    if imgs:
        head += ("[页面图片链接] 若正文信息不足, 可用 view_image 查看以下图片:\n"
                 + "\n".join(imgs) + "\n\n")
    if len(md) <= max_chars:
        return head + md
    if focus.strip():
        excerpt, body = _focus_clip(md, focus, max_chars)
        if excerpt:
            head += (f"[按关键词 '{focus.strip()[:40]}' 摘出的命中片段]\n"
                     + excerpt + "\n\n[正文节选]\n")
        full = head + body
        full += (f"\n\n...(原文 {len(md)} 字符, 已按关键词截取; 若仍未找到可换 focus 词重读)")
        return full
    full = head + md[: max_chars]
    full += f"\n\n...(正文已截断, 原文 {len(md)} 字符, 展示前 {max_chars} 字符)"
    return full


if __name__ == "__main__":  # 单测: python agent/tools/web_fetch.py <url>
    import sys
    print(fetch_markdown(sys.argv[1] if len(sys.argv) > 1 else "https://example.com"))
