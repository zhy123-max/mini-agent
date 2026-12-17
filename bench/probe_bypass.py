# -*- coding: utf-8 -*-
"""反爬绕过方案探测"""
import subprocess
import sys

import requests

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# A. curl (schannel TLS 指纹) 抓 UNESCO
r = subprocess.run(
    ["curl", "-sL", "--max-time", "20", "-A",
     "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
     "https://whc.unesco.org/en/list/1714/"],
    capture_output=True, text=True, encoding="utf-8", errors="ignore")
out = r.stdout or ""
print("A. curl unesco:", r.returncode, "len=", len(out))
i = out.lower().find("inscribed")
print("   inscribed:", out[max(0, i - 60):i + 120].replace("\n", " ") if i >= 0 else "(未找到)")

# B. 知乎 API
try:
    r = requests.get(
        "https://www.zhihu.com/api/v4/members/zhao-ling-72-86",
        params={"include": "answer_count,articles_count,follower_count"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0"},
        timeout=15)
    print("B. zhihu api:", r.status_code, r.text[:200])
except Exception as e:
    print("B. zhihu api ERR:", e)

# C. 百度搜索
try:
    r = requests.get(
        "https://www.baidu.com/s",
        params={"wd": "赵泠 知乎 回答数"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0",
                 "Accept-Language": "zh-CN,zh;q=0.9"},
        timeout=15)
    print("C. baidu:", r.status_code, "len=", len(r.text))
    print("   命中结果块:", r.text.count("result c-container") or r.text.count("c-container"))
except Exception as e:
    print("C. baidu ERR:", e)
