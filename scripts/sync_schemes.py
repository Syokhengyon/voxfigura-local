"""把 ../NewIPATTS-main 的推導器與文本快照到 schemes/（以 NewIPATTS-main 為準，这里只是留档副本）"""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT.parent / "NewIPATTS-main"
DST = ROOT / "schemes"

def sync():
    for sub, pat in (("derivers", "*.txt"), ("texts", "*.txt")):
        s, d = SRC / sub, DST / sub
        if not s.is_dir():
            print("skip (missing):", s); continue
        d.mkdir(parents=True, exist_ok=True)
        n = 0
        for f in sorted(s.glob(pat)):
            shutil.copy2(f, d / f.name); n += 1
        print(f"{sub}: {n} files -> {d}")

if __name__ == "__main__":
    sync()
