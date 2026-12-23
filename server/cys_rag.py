#!/usr/bin/env python3
"""CYS RAG — يجاوب من ملفات الأرشيف.

POST /cys/chat    نفس شكل /api/chat حق Ollama (بث NDJSON)، بس قبل الجواب
                  يدوّر في المقاطع ويعطي الموديل أقربها، وأول سطر في البث
                  فيه {"sources": [...]}.
GET  /cys/search?q=...   يرجّع أقرب المقاطع (للفحص)
GET  /cys/health

الفهرس: Saqr_chunks.jsonl + Saqr_emb/emb_*.npy (multilingual-e5-base, مطبّع).
"""
import glob, json, os, threading, time, urllib.parse, urllib.request, uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

BASE = os.path.expanduser(os.environ.get("CYS_RAG_DIR", "~/rag"))
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
PORT = int(os.environ.get("CYS_RAG_PORT", "11436"))
TOP_K = int(os.environ.get("CYS_TOP_K", "3"))
CHUNK_CHARS = int(os.environ.get("CYS_CHUNK_CHARS", "650"))
MIN_SCORE = float(os.environ.get("CYS_MIN_SCORE", "0.84"))

print("loading chunks…", flush=True)
META = []
with open(f"{BASE}/Saqr_chunks.jsonl", encoding="utf-8") as fh:
    for line in fh:
        o = json.loads(line)
        META.append((o.get("src", ""), str(o.get("page", "")), o.get("text", "")))
print("loading embeddings…", flush=True)
E = np.concatenate([np.load(f) for f in sorted(glob.glob(f"{BASE}/Saqr_emb/emb_*.npy"))]).astype(np.float16)
assert len(E) == len(META), (len(E), len(META))

tok = Tokenizer.from_file(f"{BASE}/e5/tokenizer.json")
tok.enable_truncation(max_length=256)
so = ort.SessionOptions()
so.intra_op_num_threads = 2
sess = ort.InferenceSession(f"{BASE}/e5/model.onnx", so, providers=["CPUExecutionProvider"])
INPUTS = {i.name for i in sess.get_inputs()}
emb_lock = threading.Lock()
print(f"ready: {len(META)} chunks", flush=True)


def embed_query(q):
    enc = tok.encode("query: " + q)
    ids = np.array([enc.ids], dtype=np.int64)
    mask = np.array([enc.attention_mask], dtype=np.int64)
    feed = {"input_ids": ids, "attention_mask": mask}
    if "token_type_ids" in INPUTS:
        feed["token_type_ids"] = np.zeros_like(ids)
    with emb_lock:
        out = sess.run(None, feed)[0][0]
    m = mask[0][:, None].astype(np.float32)
    v = (out * m).sum(0) / m.sum()
    return (v / np.linalg.norm(v)).astype(np.float16)


def _key(text):
    return "".join(text.split())[:300]


def search(q, k=TOP_K):
    s = E @ embed_query(q)
    m = min(k * 6, len(s) - 1)
    pool = np.argpartition(-s, m)[:m + 1]
    pool = pool[np.argsort(-s[pool])]
    out, seen = [], set()
    for i in pool:          # نشيل المقاطع المكررة (نفس الكراسة بأكثر من نسخة)
        key = _key(META[i][2])
        if key in seen:
            continue
        seen.add(key)
        out.append({"src": META[i][0], "page": META[i][1], "text": META[i][2], "score": round(float(s[i]), 3)})
        if len(out) == k:
            break
    return out


def build_context(hits):
    return "\n\n".join(f"[{n}] ({h['src']}، صفحة {h['page']})\n{h['text'][:CHUNK_CHARS]}" for n, h in enumerate(hits, 1))


GREETINGS = ("مرحبا", "مرحباً", "هلا", "اهلا", "أهلا", "أهلاً", "السلام", "سلام", "صباح", "مساء", "شكرا", "شكراً", "كيف حالك", "شلونك", "هاي", "hi", "hello")


def needs_archive(q):
    q = q.strip()
    if len(q.split()) < 3:          # تحية أو كلمة قصيرة: بدون بحث، الرد يصير فوري
        return False
    return not any(q.startswith(g) and len(q.split()) <= 4 for g in GREETINGS)


RAG_RULES = ("أجب عن السؤال اعتماداً على المقاطع التالية من الأرشيف فقط، واذكر رقم المقطع بين قوسين مثل [1] بعد كل معلومة. "
             "لا تضف معلومات من خارج المقاطع، ولا تخترع أسماء أو أرقاماً. "
             "إذا لم تتضمن المقاطع إجابة عن السؤال فقل بوضوح: «لا تتوفر معلومات عن ذلك في الأرشيف».\n\n")


def prepare(body):
    """يضيف مقاطع الأرشيف للرسائل إذا احتاج السؤال."""
    msgs = list(body.get("messages") or [])
    q = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
    hits = [h for h in search(q) if h["score"] >= MIN_SCORE] if needs_archive(q) else []
    if hits:
        ctx = {"role": "system", "content": RAG_RULES + "المقاطع:\n" + build_context(hits)}
        last = max(i for i, m in enumerate(msgs) if m.get("role") == "user")
        msgs = msgs[:last] + [ctx] + msgs[last:]
    body = dict(body, messages=msgs, stream=True)
    src = [{"n": n, "src": h["src"], "page": h["page"], "score": h["score"]} for n, h in enumerate(hits, 1)]
    return body, src


# ---- الردود كمهام على السيرفر: تكمل حتى لو طلع المستخدم من الصفحة ----
JOBS, JLOCK = {}, threading.Lock()


def run_job(job, body):
    t0 = time.time()
    try:
        body, job["sources"] = prepare(body)
        job["status"] = "writing"
        req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        first = None
        with urllib.request.urlopen(req, timeout=900) as res:
            for line in res:
                if job["cancel"]:
                    break
                try:
                    p = json.loads(line)
                except ValueError:
                    continue
                if p.get("error"):
                    job["error"] = str(p["error"]); break
                piece = (p.get("message") or {}).get("content") or ""
                if piece:
                    first = first or time.time()
                    with JLOCK:
                        job["content"] += piece; job["tokens"] += 1
                        el = time.time() - first
                        job["tps"] = round(job["tokens"] / el, 1) if el > 0.3 else None
                if p.get("done"):
                    break
    except Exception as e:  # noqa: BLE001
        job["error"] = f"{type(e).__name__}: {e}"
    finally:
        job["elapsed"] = round(time.time() - t0, 1)
        job["done"] = True


def cleanup_jobs():
    now = time.time()
    with JLOCK:
        for k in [k for k, j in JOBS.items() if now - j["created"] > 6 * 3600]:
            JOBS.pop(k, None)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def send_json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/cys/health":
            return self.send_json(200, {"ok": True, "chunks": len(META)})
        if u.path.startswith("/cys/jobs/"):
            job = JOBS.get(u.path.split("/")[3])
            if not job:
                return self.send_json(404, {"error": "not found"})
            try:
                start = max(0, int(urllib.parse.parse_qs(u.query).get("from", ["0"])[0]))
            except ValueError:
                start = 0
            with JLOCK:
                return self.send_json(200, {"text": job["content"][start:], "length": len(job["content"]),
                                            "done": job["done"], "error": job["error"], "status": job["status"],
                                            "sources": job["sources"], "tokens": job["tokens"], "tps": job["tps"],
                                            "elapsed": job["elapsed"], "cancelled": job["cancel"]})
        if u.path == "/cys/search":
            q = urllib.parse.parse_qs(u.query).get("q", [""])[0]
            if not q:
                return self.send_json(400, {"error": "q"})
            t = time.time()
            hits = search(q)
            return self.send_json(200, {"ms": int((time.time() - t) * 1000), "hits": hits})
        return self.send_json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        if path.startswith("/cys/jobs/") and path.endswith("/cancel"):
            job = JOBS.get(path.split("/")[3])
            if job:
                job["cancel"] = True
            return self.send_json(200, {"ok": bool(job)})
        if path not in ("/cys/chat", "/cys/jobs"):
            return self.send_json(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send_json(400, {"error": "bad json"})
        if path == "/cys/jobs":
            cleanup_jobs()
            jid = uuid.uuid4().hex[:16]
            job = {"content": "", "done": False, "error": None, "cancel": False, "status": "searching",
                   "sources": [], "tokens": 0, "tps": None, "elapsed": None, "created": time.time()}
            with JLOCK:
                JOBS[jid] = job
            threading.Thread(target=run_job, args=(job, body), daemon=True).start()
            return self.send_json(200, {"id": jid})
        body, src_list = prepare(body)
        hits = src_list

        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            self.chunk((json.dumps({"sources": hits}, ensure_ascii=False) + "\n").encode())
            req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=900) as res:
                while True:
                    line = res.readline()
                    if not line:
                        break
                    self.chunk(line)
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            try:
                self.chunk((json.dumps({"error": str(e)}) + "\n").encode())
                self.wfile.write(b"0\r\n\r\n")
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
