# -*- coding: utf-8 -*-
"""通过 ConPTY 伪终端执行 harness-bench 登录并自动输入 User ID"""
import sys
import time

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from winpty import PtyProcess

USER_ID = sys.argv[1]
CMD = r"C:\Users\MECHREV\Downloads\harness-bench.exe login https://bench.ainami.tech:3072"

p = PtyProcess.spawn(CMD, dimensions=(30, 120))
out = ""
prompted = False
deadline = time.time() + 120
while time.time() < deadline and p.isalive():
    try:
        chunk = p.read(4096)
    except Exception:
        break
    if chunk:
        out += chunk
        sys.stdout.write(chunk)
        sys.stdout.flush()
        if not prompted and ("ID" in out or "输入" in out or "User" in out):
            time.sleep(0.6)
            p.write(USER_ID + "\r")
            prompted = True
# 进程结束后继续把残留输出读完
time.sleep(1)
while True:
    try:
        chunk = p.read(4096)
    except Exception:
        break
    if not chunk:
        break
    out += chunk
    sys.stdout.write(chunk)

open(r"E:\2026-12-03-09-10-35\mini-agent\bench\login_result.log", "w",
     encoding="utf-8").write(out)
print(f"\n=== login process ended, exitcode={p.exitstatus if not p.isalive() else 'alive'} ===")
