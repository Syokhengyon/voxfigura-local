"""
voxfigura-local/server.py —— 本地合成服务（127.0.0.1:8766）
  GET  /          → web/index.html
  POST /synth     → body {"ipa": "t ʂ ʅ a", "dur": 0.16, "f0": 120, "voice": "default-male"} → audio/wav
用 Anaconda 的 python 跑：D:\\Program Files\\Anaconda\\python.exe server.py
"""
from __future__ import annotations
import io, json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ipa_say  # noqa: E402

TONE_CHARS = set("˥˦˧˨˩ˑː˘ˈˌ")


def tokenize(ipa: str):
    """把 IPA 串拆成 (符号, 调值串|None) 列表：符号与调值可以贴着写（tʂʅ42）。"""
    s = (ipa or "").strip()
    if not s:
        return []
    if " " in s:
        raw = s.split()
    else:
        raw, cur = [], ""
        for ch in s:
            if cur and (not ("\u0300" <= ch <= "\u036f" or ch in "ʰʲˠˤʷ̥̩̯̪̃̚")):
                raw.append(cur); cur = ch
            else:
                cur += ch
        if cur:
            raw.append(cur)
    out = []
    for t in raw:
        if not t or all(c in TONE_CHARS for c in t):
            continue
        tail = ""
        while t and t[-1] in "12345平上去入":
            tail = t[-1] + tail
            t = t[:-1]
        if t:
            out.append((t, tail or None))
    return out


def synth(ipa: str, dur=0.16, f0=120.0, voice="default-male"):
    tokens = tokenize(ipa)
    if not tokens:
        raise ValueError("没有可合成的 IPA 符号")
    wav, sr, info = ipa_say.say_tokens(tokens, dur=dur, f0=f0, spk_name=voice)
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, wav, sr, format="WAV")
    buf.seek(0)
    return buf.read(), len(tokens), sr, info


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            html = (HERE / "web" / "index.html").read_bytes()
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif self.path == "/health":
            self._send(200, json.dumps({"ok": True}).encode())
        else:
            self._send(404, b'{"ok":false}')

    def _wav_bytes(self, wav, sr):
        import soundfile as sf
        buf = io.BytesIO()
        sf.write(buf, wav, sr, format="WAV")
        return buf.getvalue()

    def _send_wav(self, wav, sr, nph, info=None):
        data = self._wav_bytes(wav, sr)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-Symbols", str(nph))
        if info and "f0_min" in info:
            self.send_header("X-F0", f"{info['f0_min']:.0f}-{info['f0_max']:.0f}")
        self.send_header("X-Samples", str(len(wav)))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path not in ("/synth", "/synth_batch"):
            return self._send(404, b'{"ok":false}')
        n = int(self.headers.get("Content-Length") or 0)
        try:
            p = json.loads(self.rfile.read(n) or b"{}")
            dur = float(p.get("dur", 0.16)); f0 = float(p.get("f0", 120.0))
            voice = p.get("voice", "default-male")
            if self.path == "/synth":
                tokens = tokenize(p.get("ipa", ""))
                if not tokens:
                    raise ValueError("没有可合成的 IPA 符号")
                wav, sr, info = ipa_say.say_tokens(tokens, dur=dur, f0=f0, spk_name=voice)
                return self._send_wav(wav, sr, len(tokens), info)
            # /synth_batch
            items = []
            for it in p.get("items", []):
                if isinstance(it, dict):
                    toks = tokenize(it.get("ipa", ""))
                    items.append((toks, float(it.get("gap_ms", 40))))
                else:
                    items.append((tokenize(str(it)), float(p.get("gap_ms", 40))))
            if not items:
                raise ValueError("items 为空")
            wav, sr, info = ipa_say.say_batch(items, dur=dur, f0=f0, spk_name=voice)
            self._send_wav(wav, sr, len(items), info)
        except Exception as e:  # 返回 JSON 错误，方便页面显示
            self._send(400, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    host, port = "127.0.0.1", 8766
    if len(sys.argv) > 1:
        port = int(sys.argv[1])
    print(f"voxfigura-local 已启动：http://{host}:{port}  （Ctrl+C 结束）")
    ThreadingHTTPServer((host, port), H).serve_forever()
