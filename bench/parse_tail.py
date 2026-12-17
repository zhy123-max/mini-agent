# -*- coding: utf-8 -*-
"""看每份轨迹最后 3 个事件的完整内容"""
import json
import sys

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

base = r"C:/Users/MECHREV/Downloads/"
files = ["trace.json", "trace (1).json", "trace (2).json",
         "trace (3).json", "trace (4).json"]

for fn in files:
    data = json.loads(open(base + fn, encoding="utf-8").read())
    print(f"===== {fn} (共{len(data)}事件) =====")
    for ev in data[-3:]:
        role = ev.get("role")
        c = ev.get("content")
        if isinstance(c, list):
            c = str(c)[:200]
        rc = (ev.get("reasoning_content") or "")[:100]
        print(f"--- seq{ev.get('seq')} role={role}")
        if rc:
            print(f"    reasoning: {rc}")
        print(f"    content: {str(c)[:500]}")
    print()
