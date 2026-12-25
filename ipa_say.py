"""
ipa_say.py —— 用 VoxFigura 的「原厂」路径合成本地 IPA

原厂链路（照 engine/tests/test_female_voice_and_coartic.py 的 _synth_m33）：
  IPA 串 → kf_ipa_synth.text2ipa.convert_text_to_timeline()  （原厂时长/塞音相位/送气）
        → 200Hz payload（articulation_spans + tract_frames 用标准声道姿势）
        → keyframe_lite.apply_annotation_trajectory()        （IPA2Tract 预测 + 协同发音）
        → normalize_m33 → synthesize_tract2vox_m33_24k_session（Tract2Vox 声码器 24kHz）

本版修正（2026-12-22）：
  · 复韵母合并：a+i → aɪ、a+u → aʊ、e+i → eɪ、o+u → oʊ、ɔ+i → ɔɪ（姿势库里的写法）
  · 塞擦音合并：t+s → ts、t+ʂ → tʂ、t+ɕ+ʰ → tɕʰ 等（姿势库 257 符号里的写法）
  · 符号替换：ɿ → ɹ̩、ʅ → ɻ̍（香港语言学学会/切韵拼音写法 → 原厂姿态库写法）
  · tract_frames 按每个音填标准 19 维声道姿势（原来全填同一个中性姿势）
  · 新增 say_batch：一次请求合成整段（时间线拼接 + 原厂 10s 分块并行）
"""
from __future__ import annotations
import sys, json, threading
from pathlib import Path
import numpy as np

import os
if getattr(sys, "frozen", False) and not os.environ.get("VOXFIGURA_ROOT"):
    os.environ["VOXFIGURA_ROOT"] = str(Path(getattr(sys, "_MEIPASS", ".")) / "voxfigura")
ROOT = Path(os.environ.get("VOXFIGURA_ROOT") or (Path(__file__).resolve().parent.parent / "voxfigura"))
ENG = ROOT / "engine"
KF = ENG / "model_bundle" / "packages" / "kf_ipa_synth"
for p in (str(ENG), str(KF)):
    if p not in sys.path:
        sys.path.insert(0, p)

import keyframe_lite as kl                              # noqa: E402
import m33_onnx_runtime as rt                           # noqa: E402
from onnx_inference import load_speaker_profile_embedding  # noqa: E402
from kf_ipa_synth.text2ipa import convert_text_to_timeline  # noqa: E402

# 音色（512 维 Vox2Spk 声纹）查找目录：自定义目录（环境变量 VOXFIGURA_SPEAKER_DIR，多个用 ; 分隔）优先，
# 找不到再回退到引擎自带的 model_bundle/speakers/。自定义目录由 server.py 指向 data/speakers（打包版）
# 或 voxfigura-local/speakers（源码模式）。同名时自定义优先。
SPK_BUILTIN = ENG / "model_bundle" / "speakers"
SPK_DIRS = [Path(p) for p in os.environ.get("VOXFIGURA_SPEAKER_DIR", "").split(os.pathsep) if p]
SPK_DIRS.append(SPK_BUILTIN)
_SPK_CACHE = {}
_SPK_LOCK = threading.Lock()


def list_speaker_ids():
    ids = []
    for d in SPK_DIRS:
        if d.is_dir():
            for p in sorted(d.glob("*.spk.json"), key=lambda x: x.name):
                sid = p.name[:-len(".spk.json")]
                if sid not in ids:
                    ids.append(sid)
    return ids


def _speaker_path(spk_name):
    """音色名（或 .spk.json 路径）→ 声纹档案路径。"""
    p = Path(str(spk_name))
    if p.is_file():
        return p
    name = p.name
    if name.endswith(".spk.json"):
        name = name[:-len(".spk.json")]
    for d in SPK_DIRS:
        cand = d / f"{name}.spk.json"
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"找不到音色聲紋：{name}（可用：{', '.join(list_speaker_ids()) or '無'}）")


def _load_speaker(spk_name):
    """读声纹（按路径+修改时间缓存，批量分块合成时不用反复解析 JSON）。"""
    path = _speaker_path(spk_name)
    try:
        key = (str(path), path.stat().st_mtime_ns)
    except OSError:
        key = (str(path), 0)
    with _SPK_LOCK:
        emb = _SPK_CACHE.get(key)
    if emb is None:
        emb = load_speaker_profile_embedding(path)
        with _SPK_LOCK:
            _SPK_CACHE[key] = emb
    return emb

LEVEL_FACTOR = {1: 0.70, 2: 0.85, 3: 1.00, 4: 1.15, 5: 1.30}
CLASS_TONE = {"平": "42", "上": "55", "去": "34", "入": "4"}
HZ = 200
PHASES = {"closure", "release", "aspiration", "silence"}

PATHS = rt.resolve_m33_model_paths()
VOC_SESS = rt._get_session(PATHS["vocoder"], "cpu")
NSF = rt.get_nsf_params(PATHS["vocoder_nsf"])
try:
    from prosody_bridge import ProsodyBridge as _ProsodyBridge
    _PB = _ProsodyBridge()
except Exception:
    _PB = None
BANK = rt.load_canonical_m33_poses()
BANK_SYMS = set(BANK.get("syms") or [])
POSE_A = [0.55, -4.75, -0.1, -4.5, 0.28, 0.62, 0.5, 0.0, 0.55, -1.2, 3.65, -0.8, 2.15, 0.45, -0.75, -1.85, 0.12, 0.08, 0.05]
GLOT = [0.04, 0.04, 0.02, 1.222044, 0.85, 0.5, 10.0, 0.0]

# 我们的写法 → 原厂姿势库写法
SYM_FIX = {"ɿ": "ɹ̩", "ʅ": "ɻ̍", "ʮ": "ɹ̩ʷ", "ʯ": "ɻ̍ʷ"}
# 复韵母：第二个元音在姿势库里写 ɪ/ʊ；j/w 作韵尾时也并入复韵母
_DIPH_V2 = {"i": "ɪ", "u": "ʊ", "j": "ɪ", "w": "ʊ", "y": "ʏ", "ɯ": "ɤ"}
VOWELS = set("aeiouyæɑɒɛɜəɤɪʊɨʉɯɐʌɔɵøœ")
# 入声塞尾（p/t/k）在姿势库里要加 U+031A 不成阻符号：p̚ t̚ k̚（只 closure、不除阻）
CODA_STOPS = {"p", "t", "k"}
DIPH_SYMS = {"aɪ", "aʊ", "eɪ", "oʊ", "ɔɪ", "ɑʊ"}
FRIC = {"ts": "s", "tʂ": "ʂ", "tʃ": "ʃ", "tɕ": "ɕ", "dz": "z", "dʐ": "ʐ", "dʒ": "ʒ", "dʑ": "ʑ", "pf": "f"}
CODA_GLIDES = ("ɪ", "ʊ", "ʏ", "ɤ")      # 复韵母的尾滑音（短）
MEDIAL_GLIDES = ("j", "w", "ɥ", "ɰ")    # 复韵母的介音滑音（短）
_SONORANT_START = set(VOWELS) | set("mnŋɲɳɴlrɹɻɾɽjwɥɰ")


def _clean_phone(sym):
    """去掉贴在音节尾的「调类附标」：ˀ（上声类）、元音/响音后的 ʰ（去声类）。

    VoxFigura 的 ˀ 会触发整段嘎裂声（creaky voice：DP≈0.25、SHIM≈35、LAG≈1.5，
    听起来像有人掐住喉咙）；ŋʰ 会被当成送气鼻音。我们的 切韻 推導器把 ˀ/ʰ 当
    调类标记（上ˀ 去ʰ + 五度），所以合成前把它们剥掉，声调只由五度调值表现。
    真要嘎裂声应写 `̰`（U+0330），不要用 ˀ。
    """
    s = str(sym)
    if not s:
        return s
    t = s.replace("\u02c0", "")
    if t.endswith("ʰ") and len(t) > 1 and t[0] in _SONORANT_START:
        t = t[:-1]
    return t or s


def _prosody_phones(syms):
    """韵律模型用：把「元音 + 尾滑音」并成一个复韵母符号（aɪ/aʊ/eɪ/oʊ/əɪ/…）。
    模型是按每个 phone 各算一段时长的，拆开送会把复韵母算成两段→整体拉长；
    并成一个 2 字符元音后（phonetics 里按 0.55/0.45 混合音色），只算一段时长。"""
    out = []
    for s in syms:
        if out and s in CODA_GLIDES and out[-1][-1] in VOWELS:
            out[-1] = out[-1] + s
        else:
            out.append(s)
    return out or list(syms)


def is_voiced(ipa: str) -> bool:
    core = "".join(ch for ch in ipa.strip()
                   if not ("\u0300" <= ch <= "\u036f") and ch not in "ʰʲˠˤʷ̥̩̯̪̃̚")
    if not core:
        return True
    if "ʱ" in ipa:
        return True
    if core[0] in "bdgɖɡɢβðvzʒʐʑɣʁɦmnŋɲɳɴmlrɹɻɾɽjwɥ":
        return True
    if core[0] in "ptkqʔcʈfθsʃʂɕçxhχħhʍ":
        return False
    return True


CHAO_DIGITS = {"˥": 5, "˦": 4, "˧": 3, "˨": 2, "˩": 1}
SUP_DIGITS = {"⁰": 0, "¹": 1, "²": 2, "³": 3, "⁴": 4, "⁵": 5}


def parse_tone(tone):
    """调值 → 五度数字列表。支持：数字（42）、调类字（平上去入）、五度调号（˦˥ / ˦）。"""
    if not tone:
        return []
    t = tone.strip()
    if t and all(c in CLASS_TONE for c in t):
        return [int(c) for c in CLASS_TONE[t[0]]]
    out = []
    for c in t:
        if c in "12345":
            out.append(int(c))
        elif c in CHAO_DIGITS:
            out.append(CHAO_DIGITS[c])
        elif c in SUP_DIGITS:
            out.append(SUP_DIGITS[c])
        elif c in CLASS_TONE:
            out.extend(int(x) for x in CLASS_TONE[c])
    return out


def tone_curve(tone, nf):
    digits = parse_tone(tone)
    if not digits:
        return None
    facs = np.array([LEVEL_FACTOR.get(d, 1.0) for d in digits], dtype=np.float32)
    if len(facs) == 1:
        return np.full(nf, facs[0], dtype=np.float32)
    xs = np.linspace(0, len(facs) - 1, nf, dtype=np.float32)
    return np.interp(xs, np.arange(len(facs), dtype=np.float32), facs).astype(np.float32)


def normalize_symbols(tokens):
    """(符号, 调值) 列表 → 原厂符号：替换 ɿ/ʅ，合并塞擦音与复韵母。"""
    # 上声附标 ˀ：不交给引擎（会把整段变嘎裂声），改成音节末尾一个很短的 ʔ 收尾
    has_up_mark = any("\u02c0" in str(s) for s, _ in tokens)
    # 韵尾改写：元音后面的 i/u 当滑音 → j/w（ai→aj、au→aw、ei→ej、eu→ew），
    # 之后统一按「元音 + 滑音」合成原厂复韵母（aɪ aʊ eɪ oʊ ɔɪ）
    base = [(_clean_phone(SYM_FIX.get(s, s)), t) for s, t in tokens]
    MED = {"i": "j", "u": "w", "y": "ɥ", "ɯ": "ɰ"}
    CODA2 = {"i": "j", "u": "w", "y": "y", "ɯ": "ɯ"}
    toks = []
    n0 = len(base)
    for idx, (s, tone) in enumerate(base):
        nxt = base[idx + 1][0] if idx + 1 < n0 else ""
        prev = toks[-1][0][-1] if toks and toks[-1][0] else ""
        if s in MED and nxt and nxt[0] in VOWELS and prev not in VOWELS:
            toks.append((MED[s], tone)); continue
        if s in CODA2 and prev in VOWELS:
            toks.append((CODA2[s], tone)); continue
        toks.append((s, tone))
    tokens = toks
    out = []
    i = 0
    n = len(tokens)
    while i < n:
        sym, tone = tokens[i]
        s = SYM_FIX.get(sym, sym)
        # 塞擦音：塞音 + 擦音(+ʰ) 合并
        if i + 1 < n:
            nxt, nxt_tone = tokens[i + 1]
            n2 = SYM_FIX.get(nxt, nxt)
            cand = s + n2
            if cand in BANK_SYMS:
                out.append((cand, tone or nxt_tone)); i += 2; continue
            if i + 2 < n and cand + "ʰ" in BANK_SYMS:
                out.append((cand + "ʰ", tone or tokens[i + 2][1])); i += 3; continue
        # 复韵母：元音 + (元音/j/w) → aɪ / aʊ / eɪ / oʊ / ɔɪ
        if i + 1 < n and s in VOWELS:
            nxt, nxt_tone = tokens[i + 1]
            n2 = SYM_FIX.get(nxt, nxt)
            if (n2 in VOWELS or n2 in ("j", "w")):
                g = _DIPH_V2.get(n2, n2)
                if g in ("ɪ", "ʊ", "ʏ", "ɤ") and g in BANK_SYMS:
                    # 一律拆成「主元音 + 短滑音」：滑音段之后压到 30%，靠 IPA2Tract 过渡出滑动
                    out.append((s, tone)); out.append((g, nxt_tone)); i += 2; continue
        out.append((s, tone)); i += 1
    # 入声塞尾：词尾的 p/t/k 加 ̚（不成阻、只 closure，不除阻）
    if len(out) > 1 and out[-1][0] in CODA_STOPS:
        out[-1] = (out[-1][0] + "\u031a", out[-1][1])
    # 零声母：元音开头的字前面加喉塞音 ʔ（和 espeak 版的「前加喉塞」一样）
    if out and out[0][0] and out[0][0][0] in VOWELS:
        out.insert(0, ("\u0294", None))
    # 上声 ˀ 的轻量表现：末尾加一个很短的喉塞收尾（renders as closure，时长另压到比入声 ʔ 更短）
    if has_up_mark and (not out or out[-1][0] != "\u0294"):
        out.append(("\u0294", None))
    return out


def _item_spans(tokens, dur, f0):
    """单个 item → (spans(相对帧), f0 列表)。声调铺在整个音节的所有 normal 段上。"""
    has_up_mark = any("\u02c0" in str(s) for s, _ in tokens)
    norm = normalize_symbols(tokens)
    syms = [s for s, _ in norm]
    tone = next((t for _, t in norm if t), None)
    bpm = max(40.0, min(220.0, 96.0 * 0.145 / max(0.05, float(dur))))
    tl = convert_text_to_timeline("[ " + " ".join(syms) + " ]", lang="auto",
                                  bpm=bpm, base_f0=float(f0), tone_sandhi=False)
    kfs = tl.get("keyframes") or []
    spans, cur = [], 0
    seen_phone = 0
    for k in kfs:
        ipa = str(k.get("ipa", "")).strip()
        role = str(k.get("role", "normal"))
        nf = max(1, int(round(float(k.get("duration_ms", 100.0)) * HZ / 1000.0)))
        if ipa in DIPH_SYMS:                     # 复韵母拉长一点，滑音才听得出来
            nf = int(round(nf * 1.8))
        phase = role if role in PHASES else "normal"
        # 韻尾 ʔ（上聲/入聲的喉塞尾）當「成阻不收尾」處理：避免被當可除阻音念成 ʔə 一樣。
        # 判斷靠「是不是這個字的音」，不能只看 syms[0]（零聲母加的字首 ʔ 會讓韻尾 ʔ 漏判）。
        if phase != "silence":
            if ipa == "ʔ" and phase == "normal" and seen_phone > 0:
                phase = "closure"
            seen_phone += 1
        voiced = False if (phase == "silence" or ipa == "sil") else is_voiced(ipa)
        spans.append({"start_frame": cur, "end_frame": cur + nf,
                      "ipa": "sil" if phase == "silence" else ipa,
                      "phase": phase, "voiced": bool(voiced), "pose_source": "model"})
        cur += nf
        if phase == "release" and ipa in FRIC:      # 塞擦音补摩擦段
            nfx = max(2, int(round(0.06 * HZ)))
            spans.append({"start_frame": cur, "end_frame": cur + nfx, "ipa": FRIC[ipa],
                          "phase": "normal", "voiced": is_voiced(FRIC[ipa]), "pose_source": "model"})
            cur += nfx
    # 库里没有的复韵母（eu 之类）已拆成「元音 + ɪ/ʊ」：把滑音段压到 30%，听感上就是滑过去
    # 介音 j/w/ɥ/ɰ 也压到 35%：它们是过渡滑音，不该按一个完整音的长度念
    # 喉塞 ʔ：字首的零声母喉塞压到 40%，韵尾的成阻段压到 20%（十几到几十毫秒即可，别拖成半秒）
    glide_ids = set()
    first_phone_idx = next((i for i, x in enumerate(spans) if x["phase"] != "silence"), None)
    for idx, s in enumerate(spans):
        if s["phase"] == "silence" or not s["ipa"]:
            continue
        n = s["end_frame"] - s["start_frame"]
        if s["ipa"] == "ʔ":
            if s["phase"] == "closure":
                # 上声的 ʔ 收尾只有入声 ʔ 的一半：10%（约 10–20ms，默认语速） vs 20%
                s["end_frame"] = s["start_frame"] + max(2, int(round(n * (0.10 if has_up_mark else 0.20))))
            elif s["phase"] == "normal" and idx == first_phone_idx:
                s["end_frame"] = s["start_frame"] + max(2, int(round(n * 0.40)))
            cur -= n - (s["end_frame"] - s["start_frame"])
            continue
        if idx == 0 or s["phase"] != "normal":
            continue
        prev = spans[idx - 1]
        if prev["phase"] not in ("normal", "release", "aspiration") or not prev["ipa"]:
            continue
        if s["ipa"] in CODA_GLIDES and prev["ipa"][-1] in VOWELS:
            new_n = max(2, int(round(n * 0.30)))
            s["end_frame"] = s["start_frame"] + new_n
            cur -= (n - new_n)
            glide_ids.add(id(s))
        elif s["ipa"] in MEDIAL_GLIDES:
            new_n = max(2, int(round(n * 0.35)))
            s["end_frame"] = s["start_frame"] + new_n
            cur -= (n - new_n)
            glide_ids.add(id(s))
    # 统一每个音节的长度（原来：塞音+元音 ~250ms，复韵母两段 290ms → 长短差太大）
    target = max(20, int(round(float(dur) * 1.9 * HZ)))
    body = sum(s["end_frame"] - s["start_frame"] for s in spans if s["phase"] != "silence")
    if body > 0:
        k = target / body
        k = 1 + (k - 1) * 0.55                  # 温和归一：只拉太短/压太长，保留自然长短差异
        k = max(0.85, min(1.25, k))             # 别把每字拉成一样长（那是一字一顿的主因）
        cur = 0
        for s in spans:
            n = s["end_frame"] - s["start_frame"]
            if s["phase"] == "silence":
                nn = n
            else:
                mult = 1.5 if (s["ipa"] == "ɪ" and id(s) not in glide_ids) else 1.0  # 单独 ɪ 拉长，免得听成 ɨ
                nn = max(2, int(round(n * k * mult)))
            s["start_frame"], s["end_frame"] = cur, cur + nn
            cur += nn
    f0s = [float(f0)] * cur
    # 声调：不算「哪个符号带调」，而是把整条曲线按顺序铺满这个音节的 normal 段
    # （不再依赖符号名匹配——复韵母合并/塞音相位后也不会漏）
    if tone:
        ranges = [(s["start_frame"], s["end_frame"]) for s in spans if s["phase"] == "normal" and s.get("voiced", True)]
        total = sum(b - a for a, b in ranges)
        if total > 0:
            fr = tone_curve(tone, total)
            if fr is not None:
                vals = (float(f0) * fr).tolist()
                p = 0
                for a, b in ranges:
                    for i in range(a, b):
                        f0s[i] = vals[p]; p += 1
    return spans, f0s


def _tract_pose(ipa, phase):
    try:
        p = kl._lookup_m33_default_tract19(ipa, phase == "closure")
        if p is not None:
            return [float(x) for x in np.asarray(p).reshape(-1)[:19]]
    except Exception:
        pass
    return POSE_A


def _render(spans, f0s, cur, spk_name):
    tract_frames = []
    for sp in spans:
        pose = POSE_A if sp["phase"] == "silence" else _tract_pose(sp["ipa"], sp["phase"])
        tract_frames.extend([pose] * (sp["end_frame"] - sp["start_frame"]))
    payload = {
        "speaker": "JD2", "step_hz": HZ, "sample_count": cur * 240,
        "f0_hz": f0s, "pressure_pa": [800.0] * cur,
        "tract_frames": tract_frames, "glottis_frames": [GLOT] * cur,
        "predict_articulation": True, "articulation_spans": spans,
        "synth_mode": "neural", "device": "cpu", "audio_gain": "original",
    }
    out, _rows, _art = kl.apply_annotation_trajectory(payload)
    m_phys = np.asarray(out["_m33_50hz_phys"], dtype=np.float32)
    m_norm = rt.normalize_m33(m_phys)
    f0_50 = np.asarray(out["_m33_50hz_f0"], dtype=np.float32)
    v_50 = np.asarray(out["_m33_50hz_voiced"], dtype=np.float32)
    spk = _load_speaker(spk_name)
    wav = rt.synthesize_tract2vox_m33_24k_session(VOC_SESS, NSF, m_norm, f0_50, v_50, spk, seed=20261203)
    return np.asarray(wav, dtype=np.float32).reshape(-1)


def say_tokens(tokens, dur=0.16, f0=120.0, spk_name="default-male"):
    norm = normalize_symbols(tokens)
    spans, f0s = _item_spans(tokens, dur, f0)
    cur = spans[-1]["end_frame"] if spans else 0
    wav = _render(spans, f0s, cur, spk_name)
    info = {"frames": int(cur), "f0_min": float(np.min(f0s)) if f0s else f0,
            "f0_max": float(np.max(f0s)) if f0s else f0, "phones": len(norm),
            "samples": int(wav.size), "spans": len(spans), "syms": [s for s, _ in norm]}
    return wav, 24000, info


def say_batch(items, dur=0.16, f0=120.0, spk_name="default-male",
              _drop_lead_sil=False, _drop_trail_sil=False):
    """整段一次送进原厂时间线（连续语流），再按每个 item 的调值铺 F0。
    音节数超限（韵律模型 ≤400 音节、单窗 ≤60 秒）时自动拆小段合成，再把 wav 拼成一条。"""
    _n_tok = sum(1 for toks, _g in items if toks)
    _limit = int(max(30, min(250, 100 * 0.16 / max(0.05, float(dur)))))
    if _n_tok > _limit:
        parts, cur_part, cnt = [], [], 0
        for it in items:
            if it[0] and cnt >= _limit and cur_part:
                parts.append(cur_part); cur_part = []; cnt = 0
            cur_part.append(it)
            if it[0]:
                cnt += 1
        if cur_part:
            parts.append(cur_part)
        if len(parts) > 1:
            # 各段互不依赖：线程池并行合成（3 线程，实测 180 音节 8.8s → 4.4s）
            from concurrent.futures import ThreadPoolExecutor

            def _one(kp):
                k, part = kp
                return say_batch(part, dur=dur, f0=f0, spk_name=spk_name,
                                 _drop_lead_sil=(k > 0), _drop_trail_sil=(k < len(parts) - 1))

            nw = min(3, len(parts))
            with ThreadPoolExecutor(max_workers=nw) as ex:
                results = list(ex.map(_one, list(enumerate(parts))))
            wavs = [r[0] for r in results]
            frames = sum(int(r[2].get("frames", 0)) for r in results)
            samples = sum(len(w) for w in wavs)
            pros = all(bool(r[2].get("prosody", False)) for r in results)
            return np.concatenate(wavs), 24000, {"frames": frames, "samples": samples,
                                                  "spans": 0, "prosody": pros, "chunks": len(parts)}
    flat = []      # (符号, item_idx, 调值)
    item_syms, item_tone, item_order = {}, {}, []
    item_start = {}  # item_idx → 它在 flat 里的起始下标（判断字首 ʔ 用）
    up_items = set()  # 带 ˀ（上声附标）的 item：末尾 ʔ 收尾用更短时长
    gaps = {}      # 字符 item_idx → 它后面的停顿 ms（标点/换行/分段）
    last_char = None
    for idx, (tokens, gap) in enumerate(items):
        if not tokens:
            # 空 ipa 的 item 就是页面传来的停顿（逗号 130 / 换行 320 / 分段 520）
            if gap and gap >= 80 and last_char is not None:
                gaps[last_char] = gaps.get(last_char, 0.0) + float(gap)
            continue
        if any("\u02c0" in str(s) for s, _ in tokens):
            up_items.add(idx)
        norm = normalize_symbols(tokens)
        tone = next((t for _, t in norm if t), None)
        item_syms[idx] = [s for s, _ in norm]
        item_start[idx] = len(flat)
        _td = parse_tone(tone)
        if _td: item_tone[idx] = "".join(str(d) for d in _td)
        item_order.append(idx)
        for s, _ in norm:
            flat.append((s, idx, tone))
        if gap and gap >= 80:
            gaps[idx] = float(gap)
        last_char = idx
    if not flat:
        raise ValueError("没有可合成的内容")
    bpm = max(40.0, min(220.0, 96.0 * 0.145 / max(0.05, float(dur))))
    tl = convert_text_to_timeline("[ " + " ".join(s for s, _, _ in flat) + " ]", lang="auto",
                                  bpm=bpm, base_f0=float(f0), tone_sandhi=False)
    kfs = tl.get("keyframes") or []
    if _drop_lead_sil and kfs and str(kfs[0].get("role", "")) == "silence":
        kfs = kfs[1:]
    if _drop_trail_sil and kfs and str(kfs[-1].get("role", "")) == "silence":
        kfs = kfs[:-1]
    spans, cur, pos, last_item, last_tone, prev_item = [], 0, 0, 0, None, None
    for k in kfs:
        ipa = str(k.get("ipa", "")).strip()
        role = str(k.get("role", "normal"))
        nf = max(1, int(round(float(k.get("duration_ms", 100.0)) * HZ / 1000.0)))
        if ipa in DIPH_SYMS:                     # 复韵母拉长一点（别和单元音一样短）
            nf = int(round(nf * 1.8))
        phase = role if role in PHASES else "normal"
        if phase == "silence":
            spans.append({"start_frame": cur, "end_frame": cur + nf, "ipa": "sil",
                          "phase": "silence", "voiced": False, "pose_source": "model"})
            cur += nf; continue
        item_idx, tone = last_item, last_tone
        matched = False
        if pos < len(flat) and ipa == flat[pos][0]:
            item_idx, tone = flat[pos][1], flat[pos][2]
            matched = True
            last_item, last_tone = item_idx, tone
        # 换字了 → 若上一字后面有停顿，插一段静音（小间隙 40ms 不插，直接连）
        if prev_item is not None and item_idx != prev_item and prev_item in gaps:
            nfg = max(1, int(round(gaps[prev_item] * HZ / 1000.0)))
            spans.append({"start_frame": cur, "end_frame": cur + nfg, "ipa": "sil",
                          "phase": "silence", "voiced": False, "pose_source": "model"})
            cur += nfg
        if ipa == "ʔ" and phase == "normal":
            # 字首的 ʔ 是零聲母加的（可除阻）；同一字後面的 ʔ 是韻尾 → 成阻不收尾
            at_start = matched and item_start.get(item_idx) == pos
            if not at_start:
                phase = "closure"
        if matched:
            pos += 1
        voiced = is_voiced(ipa)
        spans.append({"start_frame": cur, "end_frame": cur + nf, "ipa": ipa, "phase": phase,
                      "voiced": bool(voiced), "pose_source": "model", "_item": item_idx, "_tone": tone})
        cur += nf
        if phase == "release" and ipa in FRIC:      # 塞擦音补摩擦段（60ms）
            nfx = max(2, int(round(0.06 * HZ)))
            spans.append({"start_frame": cur, "end_frame": cur + nfx, "ipa": FRIC[ipa],
                          "phase": "normal", "voiced": is_voiced(FRIC[ipa]), "pose_source": "model",
                          "_item": item_idx, "_tone": None})
            cur += nfx
        prev_item = item_idx
    # 句末若还有标点/换行/分段的停顿，补插入
    if prev_item is not None and prev_item in gaps:
        nfg = max(1, int(round(gaps[prev_item] * HZ / 1000.0)))
        spans.append({"start_frame": cur, "end_frame": cur + nfg, "ipa": "sil",
                      "phase": "silence", "voiced": False, "pose_source": "model"})
        cur += nfg
    # 短滑音/短喉塞（同字内才压）：
    #   复韵母尾滑音 ɪ/ʊ/ʏ/ɤ → 30%；介音滑音 j/w/ɥ/ɰ → 35%；
    #   韵尾喉塞 ʔ（closure）→ 20%；字首零声母喉塞 ʔ → 40%
    for idx, s in enumerate(spans):
        if s["phase"] == "silence" or not s["ipa"]:
            continue
        n = s["end_frame"] - s["start_frame"]
        prev = spans[idx - 1] if idx > 0 else None
        same_item = bool(prev is not None and s.get("_item") is not None
                         and prev.get("_item") == s.get("_item"))
        if s["ipa"] == "ʔ":
            if s["phase"] == "closure":
                # 上声的 ʔ 收尾只有入声 ʔ 的一半：10% vs 20%（默认语速约 10–20ms vs 25–35ms）
                fac = 0.10 if s.get("_item") in up_items else 0.20
                s["end_frame"] = s["start_frame"] + max(2, int(round(n * fac)))
            elif s["phase"] == "normal" and not same_item:
                s["end_frame"] = s["start_frame"] + max(2, int(round(n * 0.40)))
            continue
        if not same_item or s["phase"] != "normal" or prev["phase"] not in ("normal", "release", "aspiration"):
            continue
        if s["ipa"] in CODA_GLIDES and prev["ipa"] and prev["ipa"][-1] in VOWELS:
            s["end_frame"] = s["start_frame"] + max(2, int(round(n * 0.30)))
        elif s["ipa"] in MEDIAL_GLIDES:
            s["end_frame"] = s["start_frame"] + max(2, int(round(n * 0.35)))
    cur2 = 0
    for s in spans:
        n = max(1, s["end_frame"] - s["start_frame"])
        s["start_frame"], s["end_frame"] = cur2, cur2 + n
        cur2 += n
    cur = cur2
    # 韵律：Text2Prosody-Lite —— 只取 keyframes 的时长（F0 仍用我们的调值曲线）
    prosody_ok = False
    trend_by_j, global_scale = {}, 1.0
    if _PB is not None and item_order:
        try:
            def _pb_phones(i):
                ps = _prosody_phones(item_syms[i])
                # 上声末尾的短 ʔ 只是轻收尾，不让韵律模型按一个完整音段给它算时长
                if i in up_items and len(ps) > 1 and ps[-1] == "ʔ":
                    ps = ps[:-1]
                return ps
            syls = [{"text": "".join(item_syms[i]), "phones": _pb_phones(i),
                     "tone": item_tone.get(i, ""), "lang_hint": "ipa",
                     "pause_ms": float(gaps.get(i, 0.0)), "phrase_end": i in gaps}
                    for i in item_order]
            # 韵律接口的 speed_scale 被钳在 0.5–2.0；语速再慢 / 再快时，用目标时长补回（否则慢速档没区别）
            _s_des = 0.16 / max(0.05, float(dur))
            _s_pb = max(0.5, min(2.0, _s_des))
            _speed_comp = _s_pb / _s_des
            pres = _PB.predict({"text": " ".join("".join(item_syms[i]) for i in item_order),
                                "lang": "ipa", "base_f0": float(f0), "ipa_syllables": syls,
                                "tone_sandhi": False, "speed_scale": _s_pb, "pitch_scale": 1.0})
            kfs2 = pres.get("keyframes") or []
            dur_by_syl = {}
            for kf in kfs2:
                sid = kf.get("syl_id") or ""
                dur_by_syl[sid] = dur_by_syl.get(sid, 0.0) + float(kf.get("duration_ms", 0.0))
            changed = False
            for j, idx in enumerate(item_order):
                td = dur_by_syl.get(f"ipa_{j+1:02d}", 0.0)
                if td <= 0:
                    continue
                tgt = max(2, int(round(td * _speed_comp * HZ / 1000.0)))
                sp_i = [sp for sp in spans if sp.get("_item") == idx]
                cur_i = sum(sp["end_frame"] - sp["start_frame"] for sp in sp_i)
                if cur_i <= 0:
                    continue
                k = tgt / cur_i
                for sp in sp_i:
                    n = sp["end_frame"] - sp["start_frame"]
                    sp["end_frame"] = sp["start_frame"] + max(2, int(round(n * k)))
                changed = True
            if changed:
                cur2 = 0
                for sp in spans:
                    n = max(1, sp["end_frame"] - sp["start_frame"])
                    sp["start_frame"], sp["end_frame"] = cur2, cur2 + n
                    cur2 += n
                cur = cur2
            # 句调趋势：模型给的是普通话四调的 F0 —— 只借它的「相对音高」和「整体音高」
            syl_f0 = {}
            for kf in kfs2:
                sid = kf.get("syl_id") or ""
                hz = kf.get("f0_hz")
                if sid and hz:
                    syl_f0.setdefault(sid, []).append(float(hz))
            syl_means = {sid: sum(v) / len(v) for sid, v in syl_f0.items() if v}
            if syl_means:
                med = float(np.median(list(syl_means.values())))
                for j in range(len(item_order)):
                    m = syl_means.get(f"ipa_{j+1:02d}", med)
                    trend_by_j[j] = float(min(1.25, max(0.75, m / med)))
                global_scale = med / float(f0)
            prosody_ok = True
        except Exception:
            prosody_ok = False
    # 声调：按 item 铺五度调值曲线（模型只认普通话四调，我们的调值不能被它覆盖）
    f0s = [float(f0)] * cur
    by_item = {}
    for sp in spans:
        if sp.get("_item") is not None and sp["phase"] == "normal" and sp.get("voiced", True):
            by_item.setdefault(sp["_item"], []).append((sp["start_frame"], sp["end_frame"]))
    for item_idx, ranges in by_item.items():
        tone = None
        for sp in spans:
            if sp.get("_item") == item_idx:
                tone = sp.get("_tone"); break
        if not tone:
            continue
        total = sum(b - a for a, b in ranges)
        fr = tone_curve(tone, total)
        if fr is None:
            continue
        vals = (float(f0) * fr).tolist(); p2 = 0
        for a, b in ranges:
            for i in range(a, b):
                f0s[i] = vals[p2]; p2 += 1
    if prosody_ok:
        # 整体音高对齐模型（全局系数）；相对音高按音节乘到我们的调值曲线上（保调形）
        if global_scale != 1.0:
            f0s = [v * global_scale for v in f0s]
        for j, idx in enumerate(item_order):
            k = trend_by_j.get(j, 1.0) ** 0.5
            if k == 1.0:
                continue
            for sp in spans:
                if sp.get("_item") == idx and sp["phase"] != "silence":
                    for i in range(sp["start_frame"], sp["end_frame"]):
                        f0s[i] *= k
    for s in spans:
        s.pop("_item", None); s.pop("_tone", None)
    wav = _render(spans, f0s, cur, spk_name)
    return wav, 24000, {"frames": int(cur), "samples": int(wav.size), "spans": len(spans), "prosody": prosody_ok}


def say(phones, dur=0.16, f0=120.0, spk_name="default-male"):
    """兼容旧接口：phones 里可带调值后缀（'tʂʅ42'）或调类字（'tʂʅ去'）。"""
    toks = []
    for s in phones:
        s = s.strip()
        tail = ""
        while s and s[-1] in "12345平上去入":
            tail = s[-1] + tail
            s = s[:-1]
        toks.append((s, tail or None))
    return say_tokens(toks, dur, f0, spk_name)


if __name__ == "__main__":
    import soundfile as sf
    wav, sr, info = say(["t", "ʂ", "ʅ42", "a55"])
    out = Path(__file__).with_name("test_ipa.wav")
    sf.write(str(out), wav, sr)
    print("wrote", out, "sr", sr, "samples", len(wav), "rms", float(np.sqrt((wav ** 2).mean())), "info", info)
