# -*- coding: utf-8 -*-
"""解析平台轨迹: 每题的 问题/工具调用/最终回答"""
import json
import sys
import glob

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

files = ["trace.json", "trace (1).json", "trace (2).json",
         "trace (3).json", "trace (4).json"]
base = r"C:/Users/MECHREV/Downloads/"

for fn in files:
    data = json.loads(open(base + fn, encoding="utf-8").read())
    question = answer = ""
    tools_used = []
    for ev in data:
        role = ev.get("role")
        if role == "user":
            c = ev.get("content")
            if isinstance(c, list):
                c = c[0].get("text", "")
            question = str(c)[:150].replace("\n", " ")
        elif role == "tool":
            tools_used.append(f"{ev.get('name')}({json.dumps(ev.get('arguments', {}), ensure_ascii=False)[:70]})")
        elif role == "assistant":
            content = ev.get("content") or ""
            if content and not content.startswith("["):
                answer = content
    print(f"===== {fn} =====")
    print(f"Q: {question}")
    print(f"工具: {tools_used}")
    print(f"A: {answer[:600]}")
    print()
