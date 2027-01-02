# 版本说明

简体中文 | [English](CHANGELOG_EN.md)

> **交付方式说明**：本仓库**不分发任何预构建 `BODYDATA.DAT` 固件包**，仅公开全分类 JSON 补丁差分（[patch/](patch/)）、完整主分支源码（[src/](src/README.md)）与技术文档（[docs/technical/](docs/technical/README.md)）。请使用 AI 智能体按 [AGENTS.md](AGENTS.md) 基于用户自备的 Sony 官方 Ver. 6.02 离线重建三组件并本地封装全量 SD 包。

---

## 6.04 全特性重封：静音电子快门 1/12800 & 1/25600、NTSC 47.952p、UASP 32-Stream 与 SRAW v3.1 STLV（2027-01-02）

以统一发行号 **`6.04`** 同步主分支最新真机验证特性、零未归类 JSON 差分清单、4 份单体开源插件与 2 份 UASP 内核模块：

### 本次新增与修复

1. **静态静音电子快门高速解限（`1/12800` 14-bit & `1/25600` 12-bit）**：
   - CP（`0x2CC412` 1 处 BL Hook，[src/cp/eshutter/cp_eshutter_hooks.S](src/cp/eshutter/cp_eshutter_hooks.S)）：严格门控静态照片 + 静音模式（纯电子快门），按实时 14-bit / 12-bit 读出位深与 EV 步进动态开放至 **`1/12800` s（14-bit 1/3 EV；`1/12000` s 1/2 EV）** 与 **`1/25600` s（12-bit 1/3 EV；`1/16000` s 1/2 EV）**，异常回退 14-bit；零 NVRAM / `SHR_min` 改动，机械快门、EFCS、视频与闪光灯 X-Sync 严格锁定原厂 `≤ 1/8000` s；
   - AP（[src/ap/build_ap.py](src/ap/build_ap.py)）：仅开启 `ShutterSpeed_opt` 7 字节 col19 可见位（`1/10000`..`1/25600`，`1/32000` 保持关闭），由原厂 `ap_ShutterSpeed_IsValueInRange` 对齐 CP 实时上限与步进。
2. **NTSC 制式 `47.952p`（`48000/1001`，严格 2× 23.976p 慢放）全链路支持**：
   - 为 **`XAVC HS 5.8K>4K 1.2x`**（`0xAD`）、**`XAVC S 5.8K>HD 1.2x`**（`0xAE`）与 **`XAVC HS 4K 3:2 1.39x`**（原 `S35 4K 3:2`，同步统一 3.2K 菜单标签为 `3.2K 1.1x`）新增 NTSC `47.952p` 支持；
   - CP `SYS_V mode 2`（`47.952 Hz`）+ 零误差 `SGC1` 分频 + `AV-CAM.BIN` 音视频 `StartTbl`/VFC 协同覆写 + `libmpr.so` 独立标志位封装与 NRT XML / RTMD / 2000 Hz 陀螺仪闭环，配套新增 4 枚原生 `48p` OSD/Main1 图标，并加固 `reader_entry` 窗口、UI 1327/1335 通知、EC 帧率白名单与 `ENC_OPEN` 状态清理。
3. **外置 USB-C SSD UASP 32-Stream 内核模块（`/usr/kmod/`）与 `librawrec.so` 大帧满速写入**：
   - 新增基于官方 4.9.337-scel 内核源码构建的 GPLv2 开源模块 [patch/plugins/uas.ko](patch/plugins/uas.ko) 与 [patch/plugins/usb-storage.ko](patch/plugins/usb-storage.ko)（移除 RTL9210 误封黑名单，构建脚本位于 [src/raw_rec/build_uasp_kmod.py](src/raw_rec/build_uasp_kmod.py)），支持开机零竞态自动移交 UASP 32-stream（`qd=30`）；
   - `librawrec.so` 升级支持 UASP `QD=2` 双槽并发（实测 943.6 MB/s）、单 20 MiB DMM 内 4-Stripe × 6 槽大帧流水线、CP Port-7 SplitEE 真实 RDC 步长对齐、持续欠速自动停录保护、REC 计时器防跳秒以及 `0.98` 测速门禁。
4. **SRAW v3.1 防毒化 `STLV` 扩展头、UTC 时钟锚点与消费端（SRAW Studio / `decode_sraw.py`）修复**：
   - 在保持 `version = 3`、`0..415` 基础头与 `64 B FRM3` 向后兼容的前提下，写入扇区对齐 `STLV`（`TCMX` / `GEOM` 重力矢量 / 真实 UTC `CLKA` / `HLTH`）并升级单调 `seq_mode=1` 掉帧跳号；
   - 同步更新 [tools/sraw_studio/](tools/sraw_studio/README.md)（`sraw.rs` / `dng.rs` / `gyro.rs` / `trim.rs` / `srawfs.rs` / `audio.rs` / `app.rs`）、[src/common/sraw_v3.py](src/common/sraw_v3.py) 与 [src/raw_rec/host/decode_sraw.py](src/raw_rec/host/decode_sraw.py)：新增 `mode_crop_origin`、`ActiveArea`/`DefaultCrop`、解耦 `BaselineExposure`、SMPTE DF / ST 12-3 时间码、BWF `bext` `clip_uid` 配对校验与重力门控 EXIF `274` 方向。
5. **自定义 AF 插件防脑裂修复与 Loader 测试加固**：
   - [src/af_plugin/src/af_core.c](src/af_plugin/src/af_core.c) 修复异步主体切换竞态，等待 S1/AF-ON 释放并消除切体状态脑裂（创意外观+ `clk_profile_import.py` 色彩硬化已于前序提交 `9afeaf8` 先行发布）。

### 核心组件、原生插件与 UASP 内核模块校验信息（`6.04`，全分类 0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `f618942d5e9325d633325e76c296d70b566fcc4cba34c1c96f17278248df2e9e` | `1827` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `1adbd2bb1e6b3c35b638a8242ba5b41550b7c03cbbaf35a9f838314621c225e7` | `1527` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `7cf403a60b0c4f0695343b5de89df594230aeb25b17c6c7c04a24ec75a5ab2e7` | `347` |

| 配套开源插件 / 内核模块（`.so` 放 `dev/nflasha15/lib/`，`.ko` 放 `dev/nflasha15/kmod/`） | 版本 | 大小 | SHA-256 |
| --- | --- | ---: | --- |
| [patch/plugins/liba7iv_loader.so](patch/plugins/liba7iv_loader.so) | `v1` | `7,416` B | `27032e1ce9ac9bcfffb77590cb7920daeb56c9580bc9bc0ffd9c4290f286916d` |
| [patch/plugins/librawrec.so](patch/plugins/librawrec.so) | `v1` | `161,296` B | `d759fb209788dd783b5e46597f86358a8ba165b1d250822be005a9e32b8eaf45` |
| [patch/plugins/libclk.so](patch/plugins/libclk.so) | `v1` | `82,368` B | `8697e8ea6fa044fc3812ae498f057d4a5acfb521456fc6b3acd243a150929c48` |
| [patch/plugins/libaf.so](patch/plugins/libaf.so) | `v1` | `80,264` B | `8e17c7185a7b0ce9f475f0b390d70a1d10f25e2f8a572be48e45ffccc9134176` |
| [patch/plugins/uas.ko](patch/plugins/uas.ko) | `4.9.337-scel` | `31,432` B | `516b8432b749d2278f3401e248fea81fa0fbca995dcf9289953d4e9cc1a4d6bf` |
| [patch/plugins/usb-storage.ko](patch/plugins/usb-storage.ko) | `4.9.337-scel` | `53,280` B | `ab7bcb600405d8b4690d9dd17b1eb4d1c5f8588887ca650b7c586c8d5e3c58bf` |

---

## 6.04 全特性源码、全分类差分与统一插件加载器（4 单体开源插件）同步（2026-12-30）

同步 `main` 主分支全部新开发特性源码、零未归类项 JSON 差分清单及统一插件架构下的 4 份 100% 原创开源 `.so` 插件：

### 本次重大同步

1. **第 7 档扩展格式 `3.2K 100p`（`0x5220`，令牌 `0xAC`）与 100p 陀螺仪/RTMD 全链路**：
   - 全画幅无裁切 `3200×1800` PAL 100p 10-bit 4:2:2 HEVC 录制（读出时间 `8.96 ms`，原生 `280M / 200M` 码率与剩余时长对齐），同步解锁 CP `k58_lmb_100p_bridge` + `libmpr.so` `libmpr_gyro_100p` 100p 陀螺仪/RTMD 封装与 `SRAW Studio`（`src/gyro.rs` / `src/bin/srawfs.rs`）各模式自动读出时长查表。
   - 同步补齐 7 档扩展格式 28 枚原生菜单/HUD/Main1 图标与 Fn SubBelt / Screen 212 预览取消保护。
2. **双原生 ISO `800 / 3200` Cine EI / Cine EI Quick 与副厂电池解限**：
   - 在 `appFw.so`（`AP_LUT_EI_SLOT` / `AP_LUT_EI2_SLOT`、HAITA、Fn/HUD/Main1/自定义键解锁）与 `CPAPP-B.BIN` 硬件 `VFX MLUT EIGAIN` 完整实现双原生 ISO Cine EI 监看增益补偿（不改变录制 MP4 物理宽容度与噪点）。
   - 新增 4 处副厂 NP-FZ100 电池认证绕过指令（`battery-bypass`，无弹窗且正常显示剩余电量）。
3. **统一 AArch64 插件加载器与 4 份单体原生插件（均回归为 `v1`，统一装入 `/usr/lib/`）**：
   - 公开 [src/plugin_loader/](src/plugin_loader/)、`src/raw_rec/`（重构为单体 `librawrec.so`，移除旧双文件 `librawrec_core.so`）、[src/clk/](src/clk/)（创意外观+ `.clk` 插件与转换/拟合套件）、[src/af_plugin/](src/af_plugin/)（自定义对焦模型 `.afm` 插件与 `pack_afm.py`）与 [src/sa07_af/](src/sa07_af/README.md)（CXD90057 SA07 离线训练与量化导出工具链，含 `Car 2026` 与 `Airplane 2026`）。
   - 将旧 `patch/raw-rec/` 升级为 [patch/plugins/](patch/plugins/manifest.json)，`python patch/apply.py` 一键重建 3 份核心固件并校验输出全部 4 份原创开源插件。

### 核心组件与原生插件校验信息（全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `0d7ef7d9c2e6805dbabef91ba4e843b43fe2fbd62d197d6025ef2aa8bfe39537` | `1753` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `216ddefe0269c8ff525517602f2a878b05adb98a00e2d29851e0eb913ac2e91e` | `1411` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `2e2532d5051336a993a6ab66f3ce7224fef78cace5a603b0fd8be138071d31f4` | `278` |

| 配套原生开源插件（封包至 `dev/nflasha15/lib/` 即 `/usr/lib/`） | 版本 | 大小 | SHA-256 |
| --- | --- | ---: | --- |
| [patch/plugins/liba7iv_loader.so](patch/plugins/liba7iv_loader.so) | `v1` | `7,416` B | `27032e1ce9ac9bcfffb77590cb7920daeb56c9580bc9bc0ffd9c4290f286916d` |
| [patch/plugins/librawrec.so](patch/plugins/librawrec.so) | `v1` | `143,736` B | `517d9e60a6cc13e8289dbc8cb890f5b848223b2b2b9d67471c96ee037d15ba85` |
| [patch/plugins/libclk.so](patch/plugins/libclk.so) | `v1` | `82,368` B | `8697e8ea6fa044fc3812ae498f057d4a5acfb521456fc6b3acd243a150929c48` |
| [patch/plugins/libaf.so](patch/plugins/libaf.so) | `v1` | `79,840` B | `232a938c0752561e3d761e38d0f964204bd66078fb2c2126255f15624ba734c4` |

---

## 上线在线滤镜模型库 A7 IV Color & AF Lab（GitHub Pages）与文档焕新（2026-12-30）

正式通过 GitHub Pages 发布 **[A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/)** 纯静态在线站，并同步更新中英文首页文档：

1. **A7 IV Color & AF Lab 在线滤镜与对焦模型库（[site/](site/README.md)）**：
   - 收录 **208 套创意外观+（`.clk`）**（10 套作者转换官方富士 F-Log2 胶片模拟 + 166 套 Hearts-Ace `#m4` + 32 套 Erlla）及 **1:1 配套 17³ `S-Log3 → Rec.709` 视频 `.cube` LUT**，内置 Pyodide WebAssembly 纯浏览器本地双向格式转换器（`.clk ⇄ .xmp / .dcp / .xml / .cube / .json / .bin`）与本地样张实时对比。
   - 上架两套自定义对焦模型：**`Car 2026 · AED2 v1`**（`car_aed2_2026.afm`，`1,029,916 B`，SHA-256 `5555e8b3042ab354d1416555f139c291794d42da36579a753866ccdd459b6dd1`）与 **`Airplane 2026 · AED2 v1`**（`airplane_aed2_2026.afm`，`1,029,928 B`，SHA-256 `81e492cf49b5fa42d87fb94cfbd99c242ee4af03dc5e72234037ff4143f51dc6`），均采用 `AFM1 v1` 容器并提供取景器 HUD / 机内 Fn 融合菜单交互预览与离线训练评估指标面板。
   - 新增 `.github/workflows/deploy-pages.yml` 自动部署流程，推送 `main` 即自动发布至 GitHub Pages。
2. **中英文首页文档调整（[README.md](README.md) / [README_EN.md](README_EN.md)）**：
   - 补齐 3.2K 100p、双原生 ISO Cine EI、创意外观+（`.clk` v1）、自定义对焦模型（`.afm`）、副厂电池解限说明与 SD / CFA 卡导入路径速查表，并直链在线滤镜模型库。

---

## SRAW Studio v0.11 与 Android USB 工具箱 v0.21（2026-12-27）

同步桌面工作站 **SRAW Studio `v0.11`** 与原生 **Android USB-C OTG 工具箱 `v0.21`** 的最新源码、安全加固与版本升级：

1. **SRAW Studio 升级至 `v0.11`（`0.11.0`）**：
   - **S-Gamut3 广色域调色管线、局部色调映射（Local Tone）与高光削波重建（Highlight Recovery）**：重构 GPU 着色器与色彩数学，在传感器 RAW 域平滑重建单通道饱和高光，新增局部色调强度与高光重建控制并持久化至 `.sraw.json` 侧车文件；优化 Adobe `.dcp`/`.xmp` 管线预处理旁路。
   - **Windows 原生系统托盘后台挂载（`src/tray.rs`）**：支持挂载 CinemaDNG 虚拟盘时一键最小化至系统托盘或关闭窗口自动隐藏到托盘（保持 `srawfs` 后台挂载不占任务栏），支持托盘菜单恢复窗口、卸载虚拟盘与安全退出，并完成 Win32 托盘句柄与后台轮询加固。
2. **Android USB-C OTG 工具箱升级至 `v0.21`（`versionCode = 3`）**：
   - 整合 `cnflasha*` 关键分区备份与说明、`/setting` 挂载状态预检，以及相机端 Worker / SquashFS / FAT / ELF / USB / UI 全链路安全加固，更新应用版本号、界面标题与构建脚本输出为 `A7IV-USB-Tool-v0.21-release.apk`。

---

## 回放内嵌 LUT 对齐原厂开关、`0x0822` 升级至 5.0K（1.395×）与 `0x0823` 3.5K S35 切换（2026-12-22）

同步主分支最新两项核心功能更新及 SRAW Studio 色彩修复：

### 本次更新与修复

1. **回放内嵌 LUT 与原厂 A7C II「显示 LUT」控制对齐（`50a898a`）**：
   - 在 `appFw.so`（`AP_PB_LUT_SLOT` `0x315A9A4` 及 `0x321C5A0 / 0x35BF0D4 / 0x35BF0E4 / 0x35BF0F4`）与 `CPAPP-B.BIN` VFX MLUT 驱动中同步对齐回放模式下的内嵌 LUT 还原与「显示 LUT」开关控制，行为与原厂 A7C II 保持一致。
2. **S35 4K 3:2（`0x0822`）升级至 `5024×3350`（1.395×）并新增 `0x0823` 3.5K OG APS-C 切换（`60ec571`）**：
   - 将 `XAVC HS 4K 3:2 S35`（`0x0822`，PAL 50p，令牌 `0xAB`）源有效读出由 `4672×3114` 升级为 **`5024×3350`**（`1.395×` 裁切，理论读出约 `16.57 ms`，`Z=69 / E=14`），进一步扩大视角并提升超采样解析力。
   - 新增 `0x0823`（`4672×3114` 精确 `1.50×` S35 3:2 → `3456×2304` PAL 50p / NTSC 60p，令牌 `0xA5`），并在 `XAVC HS 3.5K OG` 下接入机身「APS-C S35 拍摄」菜单与自定义键实时切换（`0x1BA2D98`，持久化至 `/log/ext_fmt.bin`，HUD 自动区分 `3.5K OG` / `3.5K S35`）。
3. **SRAW Studio 色彩管线修复（`f82194d`）**：
   - 修复视窗双重 Gamma、S-Log3 色域/亮度映射、导出 VUI 标记与 Adobe DCP Bradford 色适应转换。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `9a1a0e03906a6a3fe473959603146118177f0b9d0d18ee11c04a80ce959645db` | `1244` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `0de401914d89f772c695b72c7d43a0d93c819050fbd19dfaa067018e4f8034b3` | `963` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |

---

## S35 4K 3:2（`0x0822`）、USB-C SSD 视频 sRAW 插件与 SRAW Studio v0.1（2026-12-21）

同步主分支最新全量固件补丁、重构后源码（含共享 `src/abi/` 与 `src/raw_rec/`）及跨平台桌面工作站 **SRAW Studio `v0.1`**：

### 本次重大更新

1. **新增第 6 档扩展格式 — S35 4K 3:2（`XAVC HS 4K 3:2 S35`，`0x0822`，令牌 `0xAB`）与 EVF 3:2 修复**：
   - CP 私有前端目录扩至 32 项（Row 31 = `0x0822`，克隆自原厂 S35 `0x0821` 保持 `H=356 / 4.945 µs` 行时），以 `4672×3114`（理论读出约 `15.40 ms`）经 SplitEE `4336×2890` 输出 **`3840×2560` 3:2 PAL 50p HEVC**，配齐 ZafSgcTable、31 行 S35 ZPD 相位对焦网格与 4 边 DDX（表 `29/30`），新增 0 个 ROM Hook。
   - 同步修复 **EVF 3:2 焦点图与 EVF 跟踪框布局**（`cp_VdfRecalcLcdLayout(dev=2)` + `0x129930`，同步惠及 `3.5K OG` 与 `S35 4K 3:2`）；AP 与 `libmpr.so` 支持 `3840×2560` 机内 3:2 回放（`mpr_og_flag=2`）、3:2 代理录制与 APS-C S35 状态显示。
2. **默认启用外接 USB-C SSD 视频 sRAW（`RAW6` / SRAW v3）插件桥接与独立 USB 菜单**：
   - `appFw.so` 默认启用 `RawPluginBridge`（`0x8F60F00`），开机按 `/log/librawrec.so` → `/usr/lib/librawrec.so` 回退加载，并集成 Setup > USB 4 行菜单与 `RAW Rec` 互锁。
   - 完整公开 [src/raw_rec/](src/raw_rec/build_raw_rec.py) 插件与主机工具源码，支持机身 USB-C 直连 exFAT 外接 SSD 零二次拷贝直写 `/A7IV_RAW/*.SRAW`（12-bit `RDC6`）+ 帧对齐 BWF `.WAV` + 逐帧陀螺仪与帧级 EXIF。
3. **开源跨平台桌面工作站 — [SRAW Studio `v0.1`](tools/sraw_studio/README.md)**：
   - 并入 [tools/sraw_studio/](tools/sraw_studio/README.md) 完整 Rust + `wgpu`/`egui` 源码与专属黑色光圈图标，提供全 GPU 零拷贝回放、CinemaDNG 1.4 + Gyroflow `.gcsv` 虚拟挂载（`srawfs`）、时域 + AI 混合降噪、三选一互斥色彩管线（含 Adobe `.xmp`/`.dcp`）、无损头尾裁切与一键实况图导出，并支持从 `ffmpeg/` 子目录优先调用 `ffmpeg`。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `3958cdc8df854e7c8a8843b82df7db08f789894f9f55b7c9de07809b1c5c983f` | `1251` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `73cec00238853a0b0b59e98f2cd4d56888720fa3631f37b498a498b629dde4ce` | `923` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |

---

## 副厂镜头对焦过滤绕过、全特性默认必编重构与 Android 工具箱 v0.2 升级（2026-12-17）

同步主分支最新改动至公开仓库：

### 本次更新与升级

1. **副厂镜头对焦与能力过滤 4 字节绕过（`lens-af`，默认启用）**：
   - 在 `CPAPP-B.BIN` 的 `cp_Mount_IsModelIdFiltered`（VA `0x997618`，文件偏移 `0x88F618`）应用 4 字节指令替换（`43f27470 → 00207047`，即 `MOVS r0, #0; BX lr`），自冷启动起解除全机身 12 处针对 `model_id >= 0xC000` 副厂镜头的协议回包改写（`0x07`/`0x08`/`0x3D`/`0x09`）与命令位图过滤；同步公开离线 Unicorn 回归测试 [src/cp/tests/test_cp_lens_unfiltered.py](src/cp/tests/test_cp_lens_unfiltered.py)。
2. **主线全特性默认必编重构（零额外字节开销）**：
   - 将 4K60 FULL、3.5K Open Gate / HD、5.8K 1.2x 前端与 6 行菜单、Custom LUT 与副厂镜头过滤绕过统一收敛为默认必编，移除历史过时的实验开关与失效测试（`test_hs4k_35k_cp.py`、`test_hs4k_canvas_cp.py`），保持编译产物与既有回归逐字节一致。
3. **Android USB-C OTG 工具箱升级至 `v0.2`**：
   - 升级相机端 AArch64 Worker、Bootstrap、LZSS 辅助头与 Android 端 `WorkerClient`，新增 **SD 卡热插拔 A→B→C 滚动挂载检测与详细诊断**，同步更新 QEMU 回归测试并将应用版本提升至 **`v0.2`**（`versionCode = 2`）。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `c4619153de992083f45e0a14c1633aada3dac2acf2e4a365d2eabb0323225468` | `1256` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `09a408a997a4efec9bc4c86010a5e3bed580f217de4cad785d43d19852333342` | `870` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 新增 Android USB-C OTG 工具箱与 `v0.1-release` 预发布（2026-12-15）

公开原生 Android USB-C OTG 工具箱源码（[tools/a7iv_android_tool/](tools/a7iv_android_tool/README.md)），并同步上传已签名 R8 精简预发布包 `A7IV-USB-Tool-v0.1-release.apk` 至 GitHub Release [`v0.1-release`](https://github.com/xcsilent/a7iv-video-extensions/releases/tag/v0.1-release)：

- **核心功能**：免手机 Root、免相机进 Fastboot，支持分区高速直写 SD 卡 / USB 流式备份、`/setting/updater/dat4` 固件版本号原子修改、`/dev/cnflasha1` 更新器校验器与自定义 RSA-2048 签名公钥修改及还原（含差异窗口提交、遇错自动逆序回滚与全分区 SHA-256 核验）。
- **参考与致谢**：USB 通信、Senser/Jiritsu 握手及更新器补丁逻辑参考了 [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) 与 [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test) 仓库构建。
- **预发布产物校验**：`A7IV-USB-Tool-v0.1-release.apk`（`1,791,117` B，SHA-256：`8c38ba279f708076f62322557993b5cbcef526a67c5c379e93c69f1d941d4b29`）。

---

## LUT 自定键快捷解锁 + 可选开放 SSH 与一键修改签名/版本号工具（2026-12-14）

同步最新 `main` 主干改动，并新增可选开放 SSH 与 SSH 一键维护工具链：

### 本次更新与修复

1. **解锁 LUT 自定键/转盘快捷设置（`DisplayLUTSwitch 0x59C` & `SelectLUT 0x1F5`）**：
   - 在 `appFw.so` 自定键/转盘设置表（`dword_3F1DBC8`）中开启 `col19` 标志位：`DisplayLUTSwitch`（`0x3F9E6CA`，动态影像 + 回放启用）与 `SelectLUT`（`0x3F44F9E`，动态影像启用），静止影像位全部保持 `0` 严格隔离，零额外代码槽占用，已通过真机验证及 Unicorn 遍历原厂 `sub_1C17B78` 回归测试（`lut_custom_key_col19_verified`）。
2. **新增本地构建内置「可选开放 SSH」补丁方案与一键修改签名/版本号脚本**：
   - 公开完整自包含的可选开放 SSH 补丁与注入工具：[patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json)（目标 `68a6a1c4...`，43 项）、[patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json)（目标 `0a6c8be0...`，11 项）、[tools/ssh_boot_hook.S](tools/ssh_boot_hook.S) 及零第三方依赖脚本 [tools/build_optional_ssh.py](tools/build_optional_ssh.py)（支持本地交互设定密码、生成独立 ECDSA 主机密钥、注入 `dev/nflasha15` 并自动通过 `e2fsck -fn` 与 5 文件全量 SHA-256 回读校验）。
   - 公开 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) 与离线单元测试 [tools/test_ssh_maintain_version_sig.py](tools/test_ssh_maintain_version_sig.py)：开启开放 SSH 后，可在机身开机状态下**一键修改固件签名校验器公钥（`/dev/nflasha1`）与机身显示版本号（`/setting/updater/dat4`）**，支持只读检查（`inspect`）、预演（`--dry-run`）、一键合并更新（`apply`）、恢复官方 `initrd.img`、自动本地快照备份与全量 SFTP 回读校验。
   - 在 [README.md](README.md) / [AGENTS.md](AGENTS.md)（及英文版）中约定：本地封装全量包前，智能体须主动提醒并询问用户是否选择加入开放 SSH 功能（默认关闭，仅建议备用测试机按需开启），若启用则严格使用本仓库内置 `tools/build_optional_ssh.py` 完成注入与校验。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `48387d8668b4ba840e2190721df3382150f0fb04c8e2c5e2f3fabc70952e29f2` | `1255` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `09a408a997a4efec9bc4c86010a5e3bed580f217de4cad785d43d19852333342` | `870` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K 相位对焦坐标修复与 LUT `cert-link` 存储路径重构（2026-12-14）

在 5.8K/50p 完成版基础上修复两项核心问题，并同步更新补丁 JSON、主分支源码与 `dev/nflasha15` 打包校验规程：

### 本次修复

1. **修复 5.8K（`0x0882`）相位对焦（PDAF）离中心坐标偏移（CP `0x4B3236ED`）**：
   - 新增第 65 个 CP ROM Hook `k58_zpd_scale_bridge`（`0x91238A`），将 5.8K `0x0882` 离中心读出窗口（`left = 448`）下的 `rc_sensor` 坐标正确映射至 PDAF `640×428` 坐标系（中心点 `rev_640x480 = [319, 239]`），同步通过 `0x0882`、防抖裁切态与原厂 `0x0880` 负控离线回归测试。
2. **修复 LUT 共享 UX 图层名 `AAA` 破坏并切换为 `cert-link` 存储方案**：
   - 定位并修复原厂 `appFw.so` 中 `0x4B95C67`（`/usr/data/lut/AAA\0` 末尾的 `AAA\0`）被 `ux::core::ID::genID("AAA")` 复用为首个 UX 图层 ID 的隐藏约束：先前直接改写为 `/setting/lut` 或左对齐短路径会破坏 `0x4B95C67`，导致 UX 校验异常或循环重启。
   - 现默认采用经真机验证的 **`cert-link`** 方案：逐字节保留原厂 `0x4B95C59..0x4B95C78`（`/usr/data/lut/AAA\0` 与 `/usr/data/lut\0`），开机挂载钩子（`0x313A8E8`）在机身原 `/cert` 分区自动创建 `/cert/lut` 与 `/cert/lut/AAA`，并由 `dev/nflasha15`（ext2）内的符号链接 `data/lut -> /cert/lut` 承载持久存储。
   - 在 [AGENTS.md](AGENTS.md) / [AGENTS_EN.md](AGENTS_EN.md) 中新增强制打包与刷前终检约束：本地封装 `BODYDATA.DAT` 时必须在 `dev/nflasha15` 创建并校验 `data/lut -> /cert/lut`（`e2fsck -fn` + `stat` 类型/目标双检），且**严禁修改或覆盖 `dev/nflasha12`（`/cert` 单机校准分区）**。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `48387d8668b4ba840e2190721df3382150f0fb04c8e2c5e2f3fabc70952e29f2` | `1255` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `933388ce678633b273a901588a12afa700a5fc3452ca6348716e59fbc2ebfaeb` | `866` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K 缓存键碰撞修复、XAVC S 5.8K>HD 与 Main1 菜单融合（2026-12-14）

在 5.8K/50p 完成版基础上，合并四项关键修复与界面体验升级，并同步最新编译且全套离线回归通过的补丁 JSON 与源码：

### 本次修复与更新

1. **修复 `0x0882` / `0x5002` SplitEE 预览缓存键碰撞（CP `0x4B3236EC`）**：
   - `hs4k_pipeline.c` 中的 `k60_preview_cache_key` 此前仅返回私有 `family` 指针，在 5.8K（`0x0882`）与 3.5K 族（`0x5002`）共用同一槽位跨模式切换时可能触发 Receiver / IPL0 / IPL1 / IPL2 SplitEE 缓存键碰撞；现改为混入模式码（`(u32)f ^ word(r + 0x20)`），零额外段容量开销并新增 4 路径离线回归验证通过。
2. **修复并切换 `5.8K>HD` 为原生 `XAVC S HD`（`format = 8`）**：
   - 将 `0xAA` 档位由早期 `XAVC S-I HD`（`format = 10`）切换为与 `3.5K>HD` 一致的原生 `XAVC S HD`（`format = 8`）H.264 Long-GOP 编码/码率后端，复用原生 XAVC S HD 菜单图标（`0x4007970`）与非 50p 帧率拦截链，实机验收通过并释放扩展代码槽空间。
3. **新增 Main1 扩展格式瓷贴与主标签 Screen 749 自动合并**：
   - 在电影模式主界面（Main1）渲染当前激活的扩展格式两行瓷贴（`0x18A5AFC`），并在从「主」标签打开文件格式列表（Screen 749 / menu 34）时自动合并显示全部 5 档扩展格式；同时严格保持拍摄菜单、我的菜单、照片、S&Q、延时摄影与直接录像（Direct Rec）原生隔离。
4. **统一扩展格式菜单与 Main1 简明文案**：
   - 将扩展格式列表与 Main1 瓷贴中的 `->` 统一调整为 `>` 风格：`XAVC HS 3.5K>4K FF`、`XAVC HS 3.5K OG`、`XAVC S 3.5K>HD FF`、`XAVC HS 5.8K>4K 1.2x`、`XAVC S 5.8K>HD 1.2x`；同步补齐 CP/AP 全套回归测试（Unicorn + 双 ASLR QEMU + `--strict-budget` 全部通过）。

### 核心组件校验信息（已全分类，0 未归类项，`patch/apply.py` 逐字节验证通过）

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `2658199212270e04487a9a95d9344281b0743ca5a17525b5d4cb2ab46f6d4fbd` | `1253` |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `f6b3db1511b517b62c2842b25094b1fce4a0e814f05ff86768e4c27ad8124ca7` | `869` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` | `161` |

---

## 5.8K 超采样开发完成（2026-12-13）

基于 **Sony α7 IV（ILCE-7M4）官方固件 Ver. 6.02**，**已完成 5.8K/50p 超采样（`0x0882`，`5760×3240` → 4K/HD）核心代码开发并合入 `main` 主分支**，同步开放完整源码、全分类补丁 JSON 与 5.8K 功能说明，并全面清理预构建 `BODYDATA.DAT` 固件包内容，统一采用智能体辅助本地构建流程。

- 独立 `0x0882` 模式目录动态挂载（不改动原厂 0..29 项）、全屏相位检测自动对焦、原生 4K 焦点图边界留白对齐（`0x9452C4`）、`0x0882` 专用长录链路异常防护（`0x3459BC`）；
- **零新增 ROM Hook 补齐 `0x0882` 1:1 SplitEE 动态坏点映射（`0x4B3236EB`）**：复用既有 `0x7D9EA6` / `0x7DDA94` / `0x7DA8B2` Hook，动态跟随左右 SplitEE 窗口执行 1:1 局部裁剪（私有索引 `27/28`、`attr=0, rm=1`、零 scratch 分配、常驻堆约 `6.9 KB`）。实机暗场 336 帧 HEVC 10-bit 实拍验证：ROI 内全部 `1,566` 个出厂+用户标定坏点 3×3 残差均 **`<= 1.125 LSB`**，重叠区与右独享区 `0` 超阈亮点，零中缝（`0.151`）与零右缘色偏。
- **历史组件 SHA-256（2026-12-13）**：
  - `CPAPP-B.BIN`：`8a62c9c8db22bec2d0bf963f0d5a5b8f17d51c6b0459f524d71985819bca3e8b`
  - `appFw.so`：`400462a62c65bb85d18a02230a801acf4d786748dae6e4e607eeef7a2300b5d8`
  - `libmpr.so`：`9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

---

## XAVC 6.03-beta2（2026-12-08）

在初版基础上合入两项核心稳定性修复，并新增中英双语技术手册与主分支源码开放：

1. **呼吸效应补偿 / 电子变焦矩形重配修复（CP `SplitEE`）**：在 `0x5002` SplitEE 管线的 L2 主描述符构建路径完整填充几何矩形参数，解决开启「呼吸效应补偿」或变焦矩形变化触发运行期重配时的画面异常。
2. **照片模式 / 直接录像（Direct Rec）隔离与 S-Log3 尾帧排空修复（AP + CP）**：
   - 照片模式及照片模式下按 REC 触发的直接录像强制禁用扩展格式与 Log 拍摄；
   - Movie→Still `pre-0x3003` 过渡期保留 `0x4000` 扩展标记，并在返程配置边界延迟恢复，消除瞬态 APS-C 裁切闪屏；
   - CP 侧经逐帧 `a9` 状态在 S-Log3 尾帧排空阶段保持 VFX MLUT 硬件路由，消除尾帧闪灰/色偏。

- **历史组件 SHA-256**：
  - `CPAPP-B.BIN`：`a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437`
  - `appFw.so`：`e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2`
  - `libmpr.so`：`9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

---

## XAVC 6.03（2026-12-05，公开初版）

适用于 **Sony α7 IV（ILCE-7M4）官方固件 Ver. 6.02**。包含三档扩展录制格式（XAVC HS 4K Full / XAVC HS 3.5K OG / XAVC S 3.5K HD）、扩展格式坏点校正与原生自定义 3D-LUT。

- **历史组件 SHA-256**：
  - `CPAPP-B.BIN`：`10bdecdd989b7ff0aa0f8f43c538ac2b23d73668f9742257814fe25e94c63476`
  - `appFw.so`：`7c7a85ba94e6a59ffd7f72c09dcab0bff8b1625a525e21040e78cb0dabb5e6cc`
  - `libmpr.so`：`9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3`

### 当前验证状态总表

| 项目 | 已核实（开发机实测 / 离线验证） | 待持续验证 |
| --- | --- | --- |
| **离线重建与预算门禁** | 官方 6.02 经 `patch/apply.py` 重建三组件逐字节一致（`0` 未归类项）；CP/AP Unicorn 与双 ASLR QEMU 回归及 `--strict-budget` 全部通过 | 用户自建全量 SD 包与 `6.01 → 官方 6.02` 回退链路 |
| **XAVC HS 5.8K 超采样** | `5760×3240` → `3840×2160` PAL 50p 连续 648 帧 0 瑕疵实拍、全屏相位对焦、原生 4K 焦点图留白对齐、SLVS-EC 异常兜底、**`0x0882` 1:1 SplitEE 坏点补偿（336 帧暗场全部 `1,566` 标定坏点 `<= 1.125 LSB`，零中缝零色偏）**与自定义 LUT 并发 | 多分钟长录热稳定性与全模式切换终验 |
| **XAVC HS 4K Full** | 可解码 UHD HEVC 原片（含暗场 270 帧）；双屏取景、半按合焦、呼吸效应补偿、S-Log3 双色域及 LUT 监看 | 独立 59.94p/50p 曝光帧率、相对原厂全画幅 4K30 的水平视角量化、长录稳定性 |
| **XAVC HS 3.5K OG** | 3456×2304 主录制、机内 3:2 满屏回放、XML `<VideoLayout>` 同步、65×31 全高焦点图、目镜 3:2 比例与后屏触摸跟踪框 | 代理文件实际画面比例复核、停录后自动切回后屏、长录稳定性 |
| **XAVC S 3.5K HD** | 50M 4:2:2 10-bit / 50M 4:2:0 8-bit / 25M 4:2:0 8-bit 三档录制与机内回放 | 长录稳定性 |
| **扩展格式坏点校正** | `0x0882` 5.8K 暗场 336 帧全部 `1,566` 标定坏点 `<= 1.125 LSB`（重叠/右独享 0 超阈）；`0x5002` 4K Full 与 3.5K HD 暗场 ISO 3200 270 帧 0 超阈固定亮点 | 3.5K OG 专项暗场统计、机内「像素映射」后的实时刷新流程 |
| **原生自定义 3D-LUT** | `.cube` 导入、S-Log3 Base ISO 800、录制/监看分流、MP4 `SONYBCUB` 内嵌、用户 LUT 直出亮度（恒等斜率 `0.996`，ASTIA MAE `0.43%`）、S-Log3 尾帧排空保护与关机重启自动恢复 | PPLUT `S-Gamut3` 用户槽实拍色块对照 |

各功能的拍摄说明与补丁位置详见功能页：[扩展格式](features/extended-format.md) · [5.8K 超采样](features/5k8-oversampled.md) · [4K Full](features/4k-full.md) · [Open Gate](features/open-gate.md) · [3.5K HD](features/3k5-hd.md) · [坏点校正](features/bad-pixels.md) · [自定义 LUT](features/custom-lut.md)。
