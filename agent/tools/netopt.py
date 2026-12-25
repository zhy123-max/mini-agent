# -*- coding: utf-8 -*-
"""netopt: 网络层小优化(进程级, 幂等)

本机到部分双栈站点(Cloudflare 等)的 IPv6 出口不通, 而系统解析会把 AAAA 排在 A 前面,
requests/urllib3 逐个地址尝试, 每个 IPv6 地址都要先等满 connect timeout 才回退到 IPv4,
一次请求白白多花 5~15s(多地址时成倍). 这里把 getaddrinfo 的结果按 IPv4 优先排序,
IPv6 保留在后备位置: 纯 IPv6 站点仍可访问, IPv4 可达的站点不再被 IPv6 卡住.
"""
import socket

_PATCHED = False


def prefer_ipv4() -> None:
    global _PATCHED
    if _PATCHED or getattr(socket, "_minia_prefer_ipv4", False):
        return
    _orig = socket.getaddrinfo

    def _gai(host, port, family=0, type=0, proto=0, flags=0):
        res = _orig(host, port, family, type, proto, flags)
        try:
            if len(res) > 1 and (family == 0 or family == socket.AF_UNSPEC):
                res = sorted(res, key=lambda x: 0 if x[0] == socket.AF_INET else 1)
        except Exception:
            pass
        return res

    socket.getaddrinfo = _gai
    socket._minia_prefer_ipv4 = True
    _PATCHED = True
