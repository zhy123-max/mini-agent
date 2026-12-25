# -*- coding: utf-8 -*-
"""本地自测评分 (不消耗 harness-bench 平台每日 10 次跑分额度)

用本机 config.json 的 DeepSeek API 当模型后端, 在 127.0.0.1 起一个本地中转
(等价于平台网关: 注入 model 字段并复用长连接), 让 dsh.exe 真实跑完 15 道 v2 题,
对照 answers_local.json 评分并统计每题用时。确认正确率有把握 >50% 再上传平台。

用法 (在 mini-agent 目录下):
  python bench/local_eval.py
  python bench/local_eval.py --only V2_DOVE,V2_SCUT
  python bench/local_eval.py --timeout 190
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import auto_train as at  # noqa: E402

HOME = Path.home()
DSH = Path(os.environ.get("DSH_EXE") or (HOME / "Downloads" / "dsh.exe"))
CFG_FILE = HOME / "Downloads" / "config.json"
GATEWAY_FILE = HOME / ".dsh_gateway.json"
WORK = HOME / "Downloads" / "dsh_local_eval"
QUESTIONS_FILE = HERE / "questions_local.json"
REPORT = HERE / "local_eval_report.json"

_RESULT_RE = re.compile(r"<hb_result>\s*(\{.*?\})\s*</hb_result>", re.S)
_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
               "ALL_PROXY", "all_proxy")


# ---------------------------------------------------------------- 本地模型中转
class _Relay:
    def __init__(self, upstream, api_key, model):
        self.upstream = upstream
        self.api_key = api_key
        self.model = model
        self.lock = threading.Lock()
        import requests
        self.session = requests.Session()
        self.session.trust_env = False
        self.server = None

    def forward(self, raw: bytes):
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception as e:
            return 400, json.dumps({"error": {"message": f"bad json: {e}"}}).encode()
        payload.setdefault("model", self.model)
        hdr = {"Authorization": "Bearer " + self.api_key,
               "Content-Type": "application/json"}
        with self.lock:
            try:
                r = self.session.post(self.upstream, json=payload, headers=hdr,
                                      timeout=(10, 120))
                return r.status_code, r.content
            except Exception as e:
                msg = {"error": {"message": "relay upstream error: " + str(e)}}
                return 502, json.dumps(msg).encode()

    def start(self):
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                code, body = relay.forward(raw)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        th = threading.Thread(target=self.server.serve_forever, daemon=True)
        th.start()
        return self.server.server_address[1]

    def warmup(self):
        t = time.time()
        code, body = self.forward(json.dumps({
            "messages": [{"role": "user", "content": "只回复OK"}],
            "max_tokens": 5, "temperature": 0, "stream": False}).encode())
        print(f"[local_eval] 中转预热: HTTP {code} 用时 {time.time() - t:.1f}s",
              flush=True)


def load_cfg():
    cfg = json.loads(CFG_FILE.read_text(encoding="utf-8"))
    base = (cfg.get("llm_base_url") or "https://api.deepseek.com/v1").rstrip("/")
    key = cfg.get("llm_api_key") or ""
    model = cfg.get("llm_model") or "deepseek-chat"
    if not key:
        raise SystemExit("config.json 缺少 llm_api_key")
    upstream = base if base.endswith("/chat/completions") else base + "/chat/completions"
    return upstream, key, model


def run_one(q, baseurl, relay_key, timeout=190):
    WORK.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for k in _PROXY_KEYS:
        env.pop(k, None)
    out_f = WORK / "_stdout.txt"
    err_f = WORK / "_stderr.txt"
    t0 = time.time()
    timed_out = False
    with open(out_f, "wb") as fo, open(err_f, "wb") as fe:
        proc = subprocess.Popen(
            [str(DSH), "--baseurl", baseurl, "--key", relay_key,
             "prompt", q["prompt"]],
            cwd=str(WORK), stdout=fo, stderr=fe, env=env)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            # PyInstaller onefile 有引导父进程+Worker 子进程, 必须连进程树一起杀
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=15)
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        code = proc.returncode
    # 等文件句柄释放后读取(避免管道被残留子进程占住导致阻塞)
    for _ in range(20):
        try:
            out = out_f.read_text(encoding="utf-8", errors="replace")
            err = err_f.read_text(encoding="utf-8", errors="replace")
            break
        except OSError:
            time.sleep(0.2)
    else:
        out, err = "", ""
    elapsed = round(time.time() - t0, 1)
    ans, trace_path = "", ""
    m = _RESULT_RE.search(out)
    if m:
        try:
            res = json.loads(m.group(1))
            ans = (res.get("answer") or "").strip()
            trace_path = res.get("trace") or ""
        except Exception:
            pass
    kq = at._match_question(q["prompt"])
    if kq:
        ok, missing = at.grade_answer(kq, ans)
    else:
        ok, missing = False, ["<无标准答案>"]
    cls = at.classify_answer(ans)
    passed = bool(ok and cls == "ok" and ans)
    return {
        "name": q["name"], "pass": passed, "elapsed": elapsed,
        "status": ("timeout" if timed_out else
                   ("ok" if m else f"no_result(exit={code})")),
        "answer": ans[:400], "missing": missing, "class": cls,
        "trace": trace_path,
        "stderr_tail": err.strip()[-300:],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只跑指定题名, 逗号分隔")
    ap.add_argument("--timeout", type=int, default=190)
    a = ap.parse_args()

    qs = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))
    if a.only:
        want = {x.strip() for x in a.only.split(",") if x.strip()}
        qs = [q for q in qs if q["name"] in want]
    if not qs:
        raise SystemExit("没有匹配的题目")

    upstream, api_key, model = load_cfg()
    relay = _Relay(upstream, api_key, model)
    port = relay.start()
    baseurl = f"http://127.0.0.1:{port}/v1"
    print(f"[local_eval] dsh={DSH} 模型中转={baseurl} (上游 {upstream}, {model}) "
          f"题数={len(qs)}", flush=True)
    relay.warmup()

    # 本地自测会覆盖 ~/.dsh_gateway.json, 结束后恢复(不影响平台跑分凭据)
    gw_backup = GATEWAY_FILE.read_text(encoding="utf-8") if GATEWAY_FILE.exists() else None
    results = []
    try:
        for i, q in enumerate(qs, 1):
            r = run_one(q, baseurl, "local-relay", a.timeout)
            results.append(r)
            mark = "PASS" if r["pass"] else "FAIL"
            print(f"[{i}/{len(qs)}] [{mark}] {r['name']:14s} {r['elapsed']:6.1f}s "
                  f"status={r['status']} class={r['class']}", flush=True)
            print(f"      答: {r['answer'][:160]!r}", flush=True)
            if not r["pass"]:
                print(f"      缺: {r['missing']}", flush=True)
                if r["stderr_tail"]:
                    print(f"      stderr: {r['stderr_tail'][:160]!r}", flush=True)
    finally:
        try:
            if gw_backup is not None:
                GATEWAY_FILE.write_text(gw_backup, encoding="utf-8")
        except OSError:
            pass
        relay.server.shutdown()

    npass = sum(1 for r in results if r["pass"])
    rate = 100.0 * npass / len(results) if results else 0.0
    print(f"\n[local_eval] 本地自测: {npass}/{len(results)} = {rate:.1f}%")
    REPORT.write_text(json.dumps({
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "pass": npass,
        "total": len(results), "rate": round(rate, 1), "results": results,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[local_eval] 报告: {REPORT}")


if __name__ == "__main__":
    main()
