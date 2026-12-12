#!/usr/bin/env python3
"""CYS relay — يكمّل توليد الرد على السيرفر حتى لو طلع المستخدم من الصفحة.

يشتغل قدّام Ollama على المنفذ 11435:
  POST /cys/jobs              يبدأ رد جديد ويرجع {"id": ...}
  GET  /cys/jobs/<id>?from=N   يرجع النص من الحرف N + حالة الرد
  POST /cys/jobs/<id>/cancel   يوقف الرد
  GET  /cys/health             فحص
وأي طلب ثاني (مثل /api/tags) يمرّ مثل ما هو لـ Ollama.
بدون مكتبات خارجية: Python 3.9+ بس.
"""
import json, os, threading, time, uuid, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
PORT = int(os.environ.get("CYS_PORT", "11435"))
JOB_TTL = 6 * 3600          # نحذف الردود الأقدم من ٦ ساعات
MAX_JOBS = 200

jobs = {}
lock = threading.Lock()


def cleanup():
    now = time.time()
    with lock:
        old = [k for k, j in jobs.items() if now - j["created"] > JOB_TTL]
        for k in old:
            jobs.pop(k, None)
        if len(jobs) > MAX_JOBS:
            for k in sorted(jobs, key=lambda k: jobs[k]["created"])[: len(jobs) - MAX_JOBS]:
                jobs.pop(k, None)


def run_job(job, body):
    body = dict(body, stream=True)
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    first = None
    try:
        with urllib.request.urlopen(req, timeout=900) as res:
            for raw in res:
                if job["cancel"]:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    p = json.loads(line)
                except ValueError:
                    continue
                if p.get("error"):
                    job["error"] = str(p["error"])
                    break
                piece = (p.get("message") or {}).get("content") or ""
                if piece:
                    if first is None:
                        first = time.time()
                    with lock:
                        job["content"] += piece
                        job["tokens"] += 1
                        el = time.time() - first
                        job["tps"] = round(job["tokens"] / el, 1) if el > 0.3 else None
                if p.get("done"):
                    break
    except Exception as e:  # noqa: BLE001
        job["error"] = f"{type(e).__name__}: {e}"
    finally:
        job["elapsed"] = round(time.time() - t0, 1)
        job["done"] = True
        job["cancelled"] = job["cancel"]


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path, _, qs = self.path.partition("?")
        if path == "/cys/health":
            return self.send_json(200, {"ok": True, "jobs": len(jobs)})
        if path.startswith("/cys/jobs/"):
            jid = path.split("/")[3]
            job = jobs.get(jid)
            if not job:
                return self.send_json(404, {"error": "not found"})
            start = 0
            for kv in qs.split("&"):
                if kv.startswith("from="):
                    try:
                        start = max(0, int(kv[5:]))
                    except ValueError:
                        pass
            with lock:
                return self.send_json(200, {
                    "id": jid, "text": job["content"][start:], "length": len(job["content"]),
                    "done": job["done"], "error": job["error"], "cancelled": job.get("cancelled", False),
                    "tokens": job["tokens"], "tps": job["tps"], "elapsed": job["elapsed"],
                })
        return self.proxy("GET")

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/cys/jobs":
            try:
                body = json.loads(self.body() or b"{}")
            except ValueError:
                return self.send_json(400, {"error": "bad json"})
            cleanup()
            jid = uuid.uuid4().hex[:16]
            job = {"content": "", "done": False, "error": None, "cancel": False,
                   "tokens": 0, "tps": None, "elapsed": None, "created": time.time()}
            with lock:
                jobs[jid] = job
            threading.Thread(target=run_job, args=(job, body), daemon=True).start()
            return self.send_json(200, {"id": jid})
        if path.startswith("/cys/jobs/") and path.endswith("/cancel"):
            job = jobs.get(path.split("/")[3])
            if job:
                job["cancel"] = True
            return self.send_json(200, {"ok": bool(job)})
        return self.proxy("POST")

    def proxy(self, method):
        data = self.body() if method == "POST" else None
        req = urllib.request.Request(OLLAMA + self.path, data=data, method=method,
                                     headers={"Content-Type": self.headers.get("Content-Type", "application/json")})
        try:
            res = urllib.request.urlopen(req, timeout=900)
            code = res.status
        except urllib.error.HTTPError as e:
            res, code = e, e.code
        except Exception as e:  # noqa: BLE001
            return self.send_json(502, {"error": str(e)})
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", res.headers.get("Content-Type", "application/json"))
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while True:
                chunk = res.read1(65536) if hasattr(res, "read1") else res.read(65536)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            res.close()


if __name__ == "__main__":
    print(f"CYS relay on :{PORT} -> {OLLAMA}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
