# voxfigura-local

用 **VoxFigura**（<https://github.com/Nephelium/VoxFigura>，GPL-3.0-or-later）的语音合成内核，把 IPA 串合成 wav 的本地小服务。
配合 NewIPATTS 的推導器（老國音 / 古汉语拟音 / 方言方案）使用：推導器出 IPA + 調值，这里出声音。

## 文件

| 文件 | 作用 |
|---|---|
| `ipa_say.py` | 核心：IPA → `text2ipa` 时间线 → `IPA2Tract-Lite` → `Tract2Vox` 24 kHz 声码器 |
| `desktop.py` | 桌面窗口入口：起本地服务 + 用 WebView2 原生窗口打开界面（不弹浏览器） |
| `host/webview_host.cs` | 极简 C# WebView2 窗口宿主源码（`host/webview_host.exe` 由 csc 编译，不依赖 pythonnet） |
| `server.py` | 本地 HTTP 服务（`127.0.0.1:8766`）：界面静态文件、`/api/texts` `/api/derivers` `/api/save`、`/health` `/synth` `/synth_batch` |
| `web/index.html` | 旧测试页面（`/test`） |
| `启动.bat` | Windows 双击：以桌面窗口启动（pythonw desktop.py） |
| `停止.bat` | 停掉 8766 服务 |
| `build_exe.py` | PyInstaller 打包成免安装 exe（`dist/voxfigura-local/`） |
| `scripts/export-voxfigura-lexicon.mjs` | 把推導器字→IPA 导成 VoxFigura BYOD 用的 TSV（带五度调号） |

## 已做的处理

- 复韵母：「主元音 + 短滑音（ɪ/ʊ/ʏ/ɤ，30% 时长）」；介音滑音 `j/w/ɥ/ɰ` 压到 35%；送韵律模型时把「元音 + 尾滑音」并成一个复韵母符号（aɪ/aʊ/…），避免模型按两个音段各算一份时长把复韵母拉长
- 塞擦音：`closure + release + 60ms 摩擦段`
- 入声塞尾 `p/t/k` 自动加 `̚`（不成阻）；韵尾 `j/w/y/ɯ` 转 `ɪ/ʊ/ʏ/ɤ`
- 调类附标：切韻风格的 `上ˀ / 去ʰ`（`oˀ`、`ŋʰ` 这类）在合成前剥掉——引擎会把 `ˀ` 当成整段嘎裂声（DP≈0.25、SHIM≈35，听起来像掐喉咙），把 `ŋʰ` 当成送气鼻音。声调由五度调值表现；`ˀ` 改在音节末尾加一个很短的 `ʔ` 收尾（见下条）；要真嘎裂声请写 `̰`
- 喉塞 `ʔ`：字首零声母 `ʔ` 压到 40% 时长；韵尾 `ʔ` 一律转 `closure`（含零声母字 `iʔ` 的韵尾）并压到 20%（默认语速约 25–35ms）；上声 `ˀ` 追加的收尾 `ʔ` 只压到 10%（约 10–20ms，比入声更短），避免半秒长的「掐喉」或拖长成 `ʔə`
- 介音 `i/u/y/ɯ` 转近音 `j/w/ɥ/ɰ`；`ɿ→ɹ̩`、`ʅ→ɻ̍`、`ʮ→ɹ̩ʷ`、`ʯ→ɻ̍ʷ`（后两个是姿势库没有的圆唇舌尖元音，用 `ʷ` 附加符重新组姿势）
- 零声母：元音开头自动前加喉塞 `ʔ`
- 声调：五度调值（42/55/34/4 或 平上去入）→ F0 曲线
- 时长 / 语速：`Text2Prosody-Lite` 的 `ipa_syllables` 接口（模型只认普通话四调，所以 F0 仍用我们的调值曲线）；接口 `speed_scale` 限制在 0.5–2.0，语速更慢时按比例补拉目标时长
- 音色切换：界面「音色」下拉框列出可用 Vox2Spk 512 维声纹；引擎自带 `default-male`、`default-female`、`jingjing-lecture` 三款，另外自动扫描自定义声纹目录里的 `*.spk.json`（打包版：exe 旁 `data/speakers/`，源码模式：`voxfigura-local/speakers/`，也可用环境变量 `VOXFIGURA_SPEAKER_DIR` 指定）。换音色时「音高」滑条会自动对到该声纹的中位 F0（男 117 / 女 249，上限 240）
- `GET /api/voices` 列出音色；`/synth`、`/synth_batch` 的 `voice` 参数即声纹 id（未知音色返回 400 并列出可用值）

## 依赖

1. **VoxFigura 仓库**（含 `engine/` 与模型）放在本目录同级 `../voxfigura`，或设环境变量 `VOXFIGURA_ROOT`；当前按 **VoxFigura v1.2.0（Core 2.3 M33，commit `f39b93b`）** 验证
2. 模型需要就位：`engine/model_bundle/models/<Slot>/<lowercase>.onnx`（从 VoxFigura v1.2.0 的 `assets/web-synthesis/*.onnx` 改名拷入；6 个升级模型与 `engine/model_bundle/models/manifest.json` 的 sha256 核对一致）与 `engine/model_bundle/speakers/*.spk.json`（VoxFigura 发布版里提取）
3. Python 包：`numpy`、`onnxruntime`、`soundfile`、`scipy`

## 启动

```
python desktop.py           # 原生桌面窗口（WebView2），不开浏览器
python server.py            # 纯 HTTP 服务，浏览器打开 http://127.0.0.1:8766/
curl -X POST http://127.0.0.1:8766/synth -H "Content-Type: application/json" -d '{"ipa":"t ʂ ʅ42 a55"}'
```

## 许可

**GPL-3.0-or-later**（见 `LICENSE`）。依赖的 VoxFigura 同为 GPL-3.0-or-later；本项目的模型/引擎来自 VoxFigura。

## 推導器與文本快照（`schemes/`）

`schemes/derivers/` 與 `schemes/texts/` 是 `../NewIPATTS-main` 對應目錄的**留檔快照**（2026-12-22 修音後）。
**以 `NewIPATTS-main` 為準**——界面（derive.html）讀寫的都是 `NewIPATTS-main/derivers/`，
改完後跑 `python scripts/sync_schemes.py` 即可刷新這份快照。

## 打包成 exe（Windows 免安装）

```
python build_exe.py
```

需要：本机 PyInstaller、同级 `../NewIPATTS-main`（界面与推導器）、同级 `../voxfigura`（引擎+模型）。
产物在 `dist/voxfigura-local/voxfigura-local.exe`（整个 `dist/voxfigura-local` 目录一起拷走即可，约 390 MB）：
双击 exe → 启动 http://127.0.0.1:8766/ 并打开**原生桌面窗口**（WebView2，不弹浏览器）。
需要系统有 WebView2 Runtime（Windows 10/11 自带）。

- `server.py` 同时负责界面静态文件、`/api/texts`、`/api/derivers`、`/api/save`、`/synth`、`/synth_batch`，**不需要 Node**
- 首次运行会在 exe 旁边生成 `data/derivers`、`data/texts`（可写，用来改推導方案与文本）
- 重新打包前请先关掉正在运行的 exe（否则旧 exe / WebView2 锁文件会覆盖失败）；`build_exe.py` 会先把 `dist/voxfigura-local/data/` 与 `WebView2Data/` 存到 `_saved_data` / `_saved_webview2data`，打完（失败也会）放回
- 打包时排除 torch/numba/IPython 等用不到的依赖（体积从 1.07 GB 降到 386 MB）
