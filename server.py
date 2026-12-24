"""
voxfigura-local/server.py —— 本地合成 + 界面服务（127.0.0.1:8766）

  GET  /                 → 推導界面（NewIPATTS-main/web/derive.html）
  GET  /derive /ipa /chart、/src/*、/reference/*、/vendor/*、/engine/*  → 界面静态资源
  GET  /api/texts        → 列出 texts/ 里的文本
  GET  /api/derivers     → 列出 derivers/ 里的方案
  POST /api/save         → {dir, name, content} 写回 texts/ 或 derivers/
  POST /synth            → {ipa, dur, f0, voice} → audio/wav
  POST /synth_batch      → {items:[{ipa, gap_ms}], dur, f0, voice} → audio/wav
  GET  /health           → {"ok": true}

启动：python server.py   （打包后：voxfigura-local.exe）
"""
from __future__ import annotations
import io, json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    STATIC_ROOT = Path(getattr(sys, "_MEIPASS", HERE)) / "ui"
    DATA_ROOT = Path(sys.executable).resolve().parent / "data"
    # 首次运行：把打包在 ui/ 里的 derivers、texts 拷到 exe 旁边的 data/（可写）
    for _kind in ("derivers", "texts"):
        _src, _dst = STATIC_ROOT / _kind, DATA_ROOT / _kind
        if _src.is_dir() and not _dst.exists():
            import shutil
            _dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(_src, _dst)
    SPEAKER_DIR = DATA_ROOT / "speakers"
else:
    STATIC_ROOT = HERE.parent / "NewIPATTS-main"
    DATA_ROOT = STATIC_ROOT
    SPEAKER_DIR = HERE / "speakers"
# 自定义音色声纹目录（*.spk.json）放到哪儿；引擎自带音色仍从 model_bundle/speakers/ 读
os.environ["VOXFIGURA_SPEAKER_DIR"] = str(SPEAKER_DIR)

import ipa_say  # noqa: E402

TONE_CHARS = set("˥˦˧˨˩ˑː˘ˈˌ")
CHAO_TONE = set("˥˦˧˨˩")
TONE_SUFFIX = set("12345平上去入⁰¹²³⁴⁵") | CHAO_TONE
TONE_DIGIT_CHARS = set("12345平上去入⁰¹²³⁴⁵")

ROUTES = {
    "/": "web/derive.html",
    "/derive": "web/derive.html",
    "/ipa": "web/index.html",
    "/chart": "web/chart.html",
    "/reference/site-fallback-table.json": "reference/site-fallback-table.json",
    "/reference/site-variant-table.json": "reference/site-variant-table.json",
}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".wav": "audio/wav",
    ".wasm": "application/wasm",
    ".data": "application/octet-stream",
}

SAVE_DIRS = {"texts": (".txt", ".md"), "derivers": (".js", ".txt", ".mjs")}
MAX_SAVE = 4 * 1024 * 1024

# 合成是共享 ONNX 会话，串行化避免并发竞态
_SYNTH_LOCK = threading.Lock()


def tokenize(ipa: str):
    """把 IPA 串拆成 (符号, 调值串|None) 列表。

    调值写法：贴着写的数字（tʂʅ42）、调类字（平上去入）、五度调号（˥˦˧˨˩，如 quŋʔ˦˥）。
    五度调号既可以贴在最后一个符号上，也可能被页面拆成单独 token 跟在后面，两种都认。
    """
    s = (ipa or "").strip()
    if not s:
        return []
    if " " in s:
        raw = s.split()
    else:
        raw, cur = [], ""
        for ch in s:
            if cur and (not ("\u0300" <= ch <= "\u036f" or ch in "ʰʲˠˤʷ̥̩̯̪̃̚\u02c0" or ch in TONE_SUFFIX)):
                raw.append(cur); cur = ch
            else:
                cur += ch
        if cur:
            raw.append(cur)
    out = []
    for t in raw:
        if not t:
            continue
        if all(c in TONE_CHARS for c in t) or all(c in TONE_DIGIT_CHARS for c in t):
            # 整个 token 都是调号（如单独的 "˦" / "˦˥" / "42" / "平"）：挂到上一个符号上
            if out:
                sym, old = out[-1]
                out[-1] = (sym, (old or "") + t)
            continue
        tail = ""
        while t and t[-1] in TONE_SUFFIX:
            tail = t[-1] + tail
            t = t[:-1]
        if t == "\u02c0" and out:
            # 小喉塞 ˀ（上聲韻尾）不是獨立音素：附着到前一個符號上（如 ɯˀ）
            sym, old = out[-1]
            out[-1] = (sym + "\u02c0", old or (tail or None))
            continue
        if t:
            out.append((t, tail or None))
    return out


def synth(ipa: str, dur=0.16, f0=120.0, voice="default-male"):
    tokens = tokenize(ipa)
    if not tokens:
        raise ValueError("没有可合成的 IPA 符号")
    with _SYNTH_LOCK:
        wav, sr, info = ipa_say.say_tokens(tokens, dur=dur, f0=f0, spk_name=voice)
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, wav, sr, format="WAV")
    buf.seek(0)
    return buf.read(), len(tokens), sr, info


def _resolve_static(path: str):
    """URL path → 磁盘文件（限定在 STATIC_ROOT 内）。"""
    # 用户可改的 derivers / texts：打包版读 exe 旁边的 data/（不是 _MEIPASS 的种子）
    if path.startswith("/derivers/") or path.startswith("/texts/"):
        base = DATA_ROOT.resolve()
        fp = (base / path.lstrip("/")).resolve()
        try:
            fp.relative_to(base)
        except ValueError:
            return None
        return fp if fp.is_file() else None
    # 源碼模式下 vendor 直接映射到 node_modules
    if not FROZEN:
        if path == "/vendor/tshet-uinh.js":
            p = STATIC_ROOT / "node_modules" / "tshet-uinh" / "index.js"
            return p if p.is_file() else None
        if path == "/vendor/deriver-tools.js":
            p = STATIC_ROOT / "node_modules" / "tshet-uinh-deriver-tools" / "dist" / "index.js"
            return p if p.is_file() else None
        # 源碼模式沒有 ui/vendor/ 這個目錄；其他靜態直接按 STATIC_ROOT 解析
    rel = ROUTES.get(path)
    if rel is None:
        rel = path.lstrip("/")
    if not rel:
        return None
    base = STATIC_ROOT.resolve()
    fp = (base / rel).resolve()
    try:
        fp.relative_to(base)
    except ValueError:
        return None
    return fp if fp.is_file() else None


def _list_dir(kind: str):
    exts = SAVE_DIRS[kind]
    base = DATA_ROOT / kind
    files = []
    if base.is_dir():
        for f in sorted(base.iterdir(), key=lambda x: x.name):
            if f.is_file() and f.suffix.lower() in exts:
                files.append({"name": f.name, "url": "/" + kind + "/" + quote(f.name), "size": f.stat().st_size})
    return files


_VOICE_ORDER = ("default-male", "default-female", "jingjing-lecture")


def _list_voices():
    """可用音色（Vox2Spk 512 维声纹）：自定义目录优先，其次引擎自带三款。"""
    seen = {}
    for d, builtin in ((SPEAKER_DIR, False), (ipa_say.SPK_BUILTIN, True)):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.spk.json"), key=lambda x: x.name):
            vid = p.name[:-len(".spk.json")]
            if vid in seen:
                continue
            meta, label = {}, vid
            try:
                meta = json.loads(p.read_text(encoding="utf-8"))
                label = str(meta.get("label") or meta.get("name") or vid)
            except Exception:
                pass
            item = {"id": vid, "label": label, "builtin": builtin}
            f0 = meta.get("median_f0_hz")
            if isinstance(f0, (int, float)) and not isinstance(f0, bool) and f0 > 0:
                item["median_f0_hz"] = round(float(f0), 1)
            seen[vid] = item

    def _key(v):
        i = _VOICE_ORDER.index(v["id"]) if v["id"] in _VOICE_ORDER else len(_VOICE_ORDER)
        return (i, 0 if v["builtin"] else 1, v["label"])

    return sorted(seen.values(), key=_key)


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

    def _send_file(self, fp: Path):
        data = fp.read_bytes()
        ctype = MIME.get(fp.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = unquote(self.path.split("?")[0])
        if path == "/health":
            return self._send(200, json.dumps({"ok": True}).encode())
        if path == "/api/texts":
            return self._send(200, json.dumps(_list_dir("texts"), ensure_ascii=False).encode("utf-8"))
        if path == "/api/derivers":
            return self._send(200, json.dumps(_list_dir("derivers"), ensure_ascii=False).encode("utf-8"))
        if path == "/api/voices":
            return self._send(200, json.dumps(_list_voices(), ensure_ascii=False).encode("utf-8"))
        # 旧测试页（voxfigura-local/web/index.html）放在 /test
        if path == "/test":
            p = HERE / "web" / "index.html"
            if p.is_file():
                return self._send_file(p)
        # UI 根路由：有 derive.html 就服务它，否则退回本地测试页
        if path == "/" and not (STATIC_ROOT / "web" / "derive.html").is_file():
            p = HERE / "web" / "index.html"
            if p.is_file():
                return self._send_file(p)
        fp = _resolve_static(path)
        if fp is not None:
            return self._send_file(fp)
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

    def _handle_save(self, p):
        d = str(p.get("dir") or "")
        name = str(p.get("name") or "").strip()
        content = p.get("content", "")
        if not isinstance(content, str):
            content = str(content)
        if d not in SAVE_DIRS:
            raise ValueError("目錄不允許：" + d)
        if not name:
            raise ValueError("檔名為空")
        if any(ch in name for ch in "\\/") or ".." in name or name.startswith("."):
            raise ValueError("檔名不合法")
        if len(content.encode("utf-8")) > MAX_SAVE:
            raise ValueError("內容過大（上限 4 MB）")
        ext = os.path.splitext(name)[1].lower()
        if ext not in SAVE_DIRS[d]:
            raise ValueError(f"{d}/ 只收 {' '.join(SAVE_DIRS[d])}")
        base = (DATA_ROOT / d).resolve()
        abs_ = (base / name).resolve()
        try:
            abs_.relative_to(base)
        except ValueError:
            raise ValueError("路徑越界")
        base.mkdir(parents=True, exist_ok=True)
        abs_.write_text(content, encoding="utf-8")
        self._send(200, json.dumps({"ok": True, "dir": d, "name": name,
                                    "bytes": len(content.encode("utf-8"))}, ensure_ascii=False).encode("utf-8"))

    def do_POST(self):
        path = unquote(self.path.split("?")[0])
        if path not in ("/synth", "/synth_batch", "/api/save"):
            return self._send(404, b'{"ok":false}')
        n = int(self.headers.get("Content-Length") or 0)
        try:
            p = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, json.dumps({"ok": False, "error": "請求不是合法 JSON"}, ensure_ascii=False).encode("utf-8"))
        try:
            if path == "/api/save":
                return self._handle_save(p)
            dur = float(p.get("dur", 0.16)); f0 = float(p.get("f0", 120.0))
            voice = str(p.get("voice") or "default-male")
            voices = {v["id"] for v in _list_voices()}
            if voice not in voices:
                raise ValueError(f"未知音色：{voice}（可用：{', '.join(sorted(voices)) or '無'}）")
            if path == "/synth":
                tokens = tokenize(p.get("ipa", ""))
                if not tokens:
                    raise ValueError("没有可合成的 IPA 符号")
                with _SYNTH_LOCK:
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
            with _SYNTH_LOCK:
                wav, sr, info = ipa_say.say_batch(items, dur=dur, f0=f0, spk_name=voice)
            self._send_wav(wav, sr, len(items), info)
        except Exception as e:  # 返回 JSON 错误，方便页面显示
            self._send(400, json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False).encode("utf-8"))


def make_server(host="127.0.0.1", port=8766):
    return ThreadingHTTPServer((host, port), H)


def main():
    host, port = "127.0.0.1", 8766
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if args:
        port = int(args[0])
    url = f"http://{host}:{port}/"
    print(f"voxfigura-local 已启动：{url}  （Ctrl+C 结束）")
    if "--no-browser" not in sys.argv:
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        make_server(host, port).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
