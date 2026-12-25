# -*- coding: utf-8 -*-
"""agent 包"""
from agent.tools.netopt import prefer_ipv4 as _prefer_ipv4

_prefer_ipv4()   # 进程级: 解析结果 IPv4 优先, 避免双栈站点的 IPv6 出口卡满连接超时
