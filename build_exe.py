"""
build_exe.py —— 用 PyInstaller 把 voxfigura-local 打成 Windows 免安装 exe 目录

用法：  <python> build_exe.py
产物：  dist/voxfigura-local/voxfigura-local.exe  （双击即可，会自动开浏览器）
需要：  PyInstaller；同级有 ../NewIPATTS-main（界面与推導器）与 ../voxfigura（引擎+模型）

打包内容：
  ui/          界面静态文件：web、src、reference、engine(espeakng 占位)、vendor(tshet-uinh)、derivers、texts 种子
  voxfigura/   VoxFigura engine（去掉 reference_library / tests / __pycache__）
"""
from __future__ import annotations
import os, shutil, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WS = ROOT.parent
IPATTS = WS / "NewIPATTS-main"
VOX = Path(os.environ.get("VOXFIGURA_ROOT") or (WS / "voxfigura"))
BUNDLE = ROOT / "_bundle"
UI = BUNDLE / "ui"
VENDOR = UI / "vendor"


def _copy(src: Path, dst: Path, ignore=None):
    if not src.is_dir():
        raise SystemExit(f"找不到目录：{src}")
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=ignore)


def _ignore_engine(dir_, names):
    return [n for n in names if n in ("reference_library", "tests", "__pycache__") or n.endswith(".pyc")]


def stage():
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    UI.mkdir(parents=True)

    for sub in ("web", "src", "reference", "engine"):
        _copy(IPATTS / sub, UI / sub)
    VENDOR.mkdir()
    shutil.copy2(IPATTS / "node_modules" / "tshet-uinh" / "index.js", VENDOR / "tshet-uinh.js")
    shutil.copy2(IPATTS / "node_modules" / "tshet-uinh-deriver-tools" / "dist" / "index.js", VENDOR / "deriver-tools.js")

    # 种子优先用 exe 旁边 data/ 里用户当前那份（删过/改过的不被 NewIPATTS-main 旧副本带回）
    live = ROOT / "dist" / "voxfigura-local" / "data"
    seed_d = live / "derivers" if (live / "derivers").is_dir() else IPATTS / "derivers"
    seed_t = live / "texts" if (live / "texts").is_dir() else IPATTS / "texts"
    (UI / "derivers").mkdir()
    for f in sorted(seed_d.glob("*.txt")):
        shutil.copy2(f, UI / "derivers" / f.name)
    (UI / "texts").mkdir()
    for f in sorted(seed_t.glob("*.txt")):
        shutil.copy2(f, UI / "texts" / f.name)

    _copy(VOX / "engine", BUNDLE / "voxfigura" / "engine", ignore=_ignore_engine)

    # WebView2 窗口宿主（C# WebForms，无 pythonnet 依赖）
    hostdir = ROOT / "host"
    hostexe, hostcs = hostdir / "webview_host.exe", hostdir / "webview_host.cs"
    if not hostexe.exists() or hostexe.stat().st_mtime < hostcs.stat().st_mtime:
        csc = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
        subprocess.check_call([
            csc, "/nologo", "/target:winexe", "/out:webview_host.exe",
            "/r:Microsoft.Web.WebView2.Core.dll", "/r:Microsoft.Web.WebView2.WinForms.dll",
            "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
            "/r:System.Core.dll", "/r:System.Net.Http.dll", "webview_host.cs",
        ], cwd=str(hostdir))
    _copy(hostdir, BUNDLE / "host")
    print("staged:", BUNDLE)


def build():
    # PyInstaller --noconfirm 会整个重建 dist/voxfigura-local，把用户改过的 data/ 与 WebView2Data/ 先存起来，建完再放回去
    dist_dir = ROOT / "dist" / "voxfigura-local"
    data_dir = dist_dir / "data"
    udf_dir = dist_dir / "WebView2Data"
    saved = ROOT / "_saved_data"
    saved_udf = ROOT / "_saved_webview2data"
    if data_dir.is_dir():
        if saved.exists():
            shutil.rmtree(saved)
        shutil.copytree(data_dir, saved)
    if udf_dir.is_dir():
        if saved_udf.exists():
            shutil.rmtree(saved_udf)
        shutil.copytree(udf_dir, saved_udf)
    eng = str(VOX / "engine")
    kf = str(VOX / "engine" / "model_bundle" / "packages" / "kf_ipa_synth")
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onedir", "--name", "voxfigura-local",
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build"),
        "--specpath", str(ROOT / "build"),
        "--paths", eng, "--paths", kf,
        "--add-data", f"{UI};ui",
        "--add-data", f"{BUNDLE / 'voxfigura'};voxfigura",
        "--add-data", f"{BUNDLE / 'host'};host",
        "--hidden-import", "ipa_say",
        "--noconsole",
        # pythonnet/pywebview 只作源码模式的兜底，打包版用 host/webview_host.exe，不需要它们
        "--exclude-module", "pythonnet", "--exclude-module", "clr", "--exclude-module", "clr_loader",
        "--exclude-module", "webview",
        # 用不到的重量级依赖（torch 等是本项目明确不用的，PyInstaller 顺着可选 import 拉进来了）
        "--exclude-module", "torch", "--exclude-module", "torchaudio",
        "--exclude-module", "numba", "--exclude-module", "llvmlite",
        "--exclude-module", "IPython", "--exclude-module", "jedi",
        "--exclude-module", "sphinx", "--exclude-module", "babel",
        "--exclude-module", "docutils", "--exclude-module", "black",
        "--exclude-module", "yapf", "--exclude-module", "blib2to3",
        "--exclude-module", "PyQt5", "--exclude-module", "matplotlib",
        "--exclude-module", "pandas", "--exclude-module", "pytest",
        str(ROOT / "desktop.py"),
    ]
    print("run:", " ".join(cmd[:12]), "...")
    try:
        rc = subprocess.call(cmd, cwd=str(ROOT))
        if rc != 0:
            raise SystemExit(f"PyInstaller 失败，exit={rc}")
    finally:
        # 不管成功失败都要把用户 data/ 与 WebView2Data/ 放回去（失败时 dist 可能被删掉一半）
        if saved.is_dir():
            if data_dir.exists():
                shutil.rmtree(data_dir)
            data_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(saved, data_dir)
            shutil.rmtree(saved)
            print("restored user data:", data_dir)
        if saved_udf.is_dir():
            if udf_dir.exists():
                shutil.rmtree(udf_dir)
            udf_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(saved_udf, udf_dir)
            shutil.rmtree(saved_udf)
            print("restored WebView2Data:", udf_dir)
    exe = dist_dir / "voxfigura-local.exe"
    print("done:", exe)
    if exe.exists():
        size = sum(f.stat().st_size for f in dist_dir.rglob("*")
                   if f.is_file() and udf_dir not in f.parents)
        print("size MB:", round(size / 1e6, 1))


if __name__ == "__main__":
    stage()
    build()
