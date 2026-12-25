"""
desktop.py —— 原生桌面窗口版（WebView2 / pywebview），不弹浏览器

  起本地服务（127.0.0.1:8766 / server.py），再用原生窗口装 derive.html。
  双击 exe 或 `python desktop.py` 即可；窗口关掉程序就退出。
"""
from __future__ import annotations
import sys, os, threading, time, urllib.request
from pathlib import Path

# --noconsole 打包时 stdout/stderr 是 None，先兜住，免得 print 报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import server  # noqa: E402

PORT = 8766
URL = f"http://127.0.0.1:{PORT}/"


def _fix_pythonnet_path():
    """ClrLoader 在非 ASCII 路径下解析不到 Python.Runtime.dll：把 runtime 拷到 ASCII 临时目录再加载。"""
    try:
        import pythonnet
        p = Path(pythonnet.__file__).resolve()
        if all(ord(c) < 128 for c in str(p)):
            return
        import shutil, tempfile
        cands = [Path(tempfile.gettempdir())]
        for k in ("LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE"):
            v = os.environ.get(k)
            if v:
                cands.append(Path(v))
        cands.append(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp")
        cands.append(Path("C:/voxfigura-tmp"))
        for c in cands:
            if not all(ord(ch) < 128 for ch in str(c)):
                continue
            try:
                tmp = c / "voxfigura-local" / "pythonnet"
                (tmp / "runtime").mkdir(parents=True, exist_ok=True)
                for f in (p.parent / "runtime").iterdir():
                    shutil.copy2(f, tmp / "runtime" / f.name)
                pythonnet.__file__ = str(tmp / "__init__.py")
                return
            except Exception:
                continue
    except Exception:
        pass


def _wait_ready(url: str, secs: float = 90.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < secs:
        try:
            with urllib.request.urlopen(url + "health", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def _find_host():
    """打包好的 WebView2 窗口宿主（host/webview_host.exe）。"""
    bases = []
    if getattr(sys, "frozen", False):
        bases.append(Path(getattr(sys, "_MEIPASS", HERE)) / "host")
    bases.append(HERE / "host")
    for b in bases:
        p = b / "webview_host.exe"
        if p.is_file():
            return p
    return None


TITLE = "音系合成 · 本地（VoxFigura 内核）"


def main():
    httpd = None
    try:
        httpd = server.make_server("127.0.0.1", PORT)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    except OSError:
        pass  # 8766 已被占用：直接用已经在跑的服务
    if not _wait_ready(URL, 90):
        print("本地服务没有就绪：", URL)
        if httpd:
            httpd.shutdown()
        return 1

    host = _find_host()
    if host:
        import subprocess
        try:
            # WebView2 的用户数据（localStorage 等）放 exe 旁边 / 源码目录，不能放进 _internal（打包更新会被占用）
            app_root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else HERE
            subprocess.run([str(host), URL, TITLE, str(app_root / "WebView2Data")])
        finally:
            if httpd:
                httpd.shutdown()
        return 0

    try:
        _fix_pythonnet_path()
        import webview  # pywebview 兜底
        webview.create_window(TITLE, URL, width=1320, height=880, min_size=(900, 600))
        webview.start()
        if httpd:
            httpd.shutdown()
        return 0
    except Exception:
        pass

    # 最后兜底：开系统浏览器并保持服务运行
    import webbrowser
    webbrowser.open(URL)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    return 0


def _write_err(tb: str):
    try:
        base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else HERE
        (base / "desktop-error.log").write_text(tb, encoding="utf-8")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        code = main() or 0
    except BaseException:
        import traceback
        _write_err(traceback.format_exc())
        code = 1
    sys.exit(code)
