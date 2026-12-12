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
import json, os, re, subprocess, threading, time, uuid, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
PORT = int(os.environ.get("CYS_PORT", "11435"))
# الصوت (اختياري): Piper للنطق و whisper.cpp للاستماع
PIPER_BIN = os.environ.get("PIPER_BIN", "/opt/piper/piper/piper")
PIPER_VOICE = os.environ.get("PIPER_VOICE", "/opt/piper/voices/ar_JO-kareem-medium.onnx")
WHISPER_URL = os.environ.get("WHISPER_URL", "http://127.0.0.1:8178")
TTS_MAX_CHARS = 2000
STT_MAX_BYTES = 25 * 1024 * 1024
tts_lock = threading.Semaphore(2)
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


def tts_ready():
    return os.path.exists(PIPER_BIN) and os.path.exists(PIPER_VOICE)


def stt_ready():
    try:
        with urllib.request.urlopen(WHISPER_URL + "/", timeout=2) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except Exception:  # noqa: BLE001
        return False


def clean_for_speech(text):
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[`*_#>|]+", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()[:TTS_MAX_CHARS]


def synth(text):
    with tts_lock:
        out = subprocess.run([PIPER_BIN, "--model", PIPER_VOICE, "--output_file", "-"],
                             input=text.encode("utf-8"), capture_output=True, timeout=120)
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError(out.stderr.decode("utf-8", "replace")[-300:] or "piper failed")
    return out.stdout


def transcribe(wav_bytes):
    boundary = "----cys" + uuid.uuid4().hex
    parts = []
    for name, val in (("response_format", "json"), ("language", "ar"), ("temperature", "0.0")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{val}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
                  'Content-Type: audio/wav\r\n\r\n').encode() + wav_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(WHISPER_URL + "/inference", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read() or b"{}")
    return (d.get("text") or "").strip()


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
            return self.send_json(200, {"ok": True, "jobs": len(jobs), "tts": tts_ready(), "stt": stt_ready()})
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

    def send_bytes(self, code, data, ctype):
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/cys/tts":
            if not tts_ready():
                return self.send_json(503, {"error": "tts not installed"})
            try:
                text = clean_for_speech(json.loads(self.body() or b"{}").get("text", ""))
            except ValueError:
                return self.send_json(400, {"error": "bad json"})
            if not text:
                return self.send_json(400, {"error": "empty text"})
            try:
                return self.send_bytes(200, synth(text), "audio/wav")
            except Exception as e:  # noqa: BLE001
                return self.send_json(500, {"error": str(e)})
        if path == "/cys/stt":
            n = int(self.headers.get("Content-Length") or 0)
            if not n or n > STT_MAX_BYTES:
                self.rfile.read(n) if n and n <= STT_MAX_BYTES * 2 else None
                return self.send_json(400, {"error": "bad audio size"})
            audio = self.rfile.read(n)
            try:
                return self.send_json(200, {"text": transcribe(audio)})
            except Exception as e:  # noqa: BLE001
                return self.send_json(503, {"error": str(e)})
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
