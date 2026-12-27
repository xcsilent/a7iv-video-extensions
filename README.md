# A7 IV Video Extensions

简体中文 | [English](README_EN.md)

[核心功能](#它能为你的-α7-iv-解锁什么) · [配套后期工作站：SRAW Studio](#配套后期工作站sraw-studio) · [推荐刷入工具：Android USB 工具箱](#推荐刷入工具android-usb-c-otg-工具箱) · [快速上手流程](#快速上手流程) · [离线复现与开发参考](#离线复现可选-ssh-与开发参考) · [常见问题](#常见问题faq) · [安全须知](#安全须知与免责声明)

> [!WARNING]
> **仅限备用测试机使用，严禁刷入工作机。** 凡承担商业拍摄、客户交付、直播或任何不可中断任务的机身，请勿安装。刷写实验性固件存在循环重启、永久变砖、录像中断或素材丢失风险，操作前请务必阅读文末[安全须知与免责声明](#安全须知与免责声明)。

**A7 IV Video Extensions** 是一套面向 **Sony α7 IV（ILCE-7M4，基于官方固件 Ver. 6.02）** 的开源视频扩展、刷机维护与 RAW 后期闭环方案，由三部分组成：

1. **固件视频与 RAW 扩展补丁**：为 α7 IV 解锁 **5.8K 超采样 4K/HD 50p（约 1.22× 裁切）**、**全画幅无裁切 4K 50p/60p**、**3.5K 3:2 Open Gate**、**S35 4K 3:2（50p）**、**外接 USB-C SSD 视频 sRAW（SRAW v3）**、**全扩展格式坏点校正**、**原生自定义 3D-LUT** 与**副厂 E 卡口镜头协议限制解除**。
2. **跨平台原生桌面工作站 — [SRAW Studio](tools/sraw_studio/README.md)**（Windows / macOS / Linux，Rust + `wgpu`/`egui`）：面向 `.SRAW`（SRAW v3）视频的全 GPU 零拷贝实时回放、CinemaDNG 1.4 + Gyroflow `.gcsv` 虚拟挂载（`srawfs`）、混合时域/AI 降噪、Adobe `.xmp`/`.dcp` 色彩管线、无损头尾裁切与一键实况图导出。
3. **原生 Android USB-C OTG 工具箱（`v0.21`，推荐机身端刷入工具）**：免电脑环境、免手机 Root、免相机进 Fastboot，一根 USB-C 数据线直连安卓手机与相机，即可一站式完成**分区高速备份、更新器校验器与签名公钥刷入/还原、机身版本号修改**。

> **透明与合规声明**：本仓库**不分发**任何包含 Sony 官方二进制的预构建 `BODYDATA.DAT`，仅公开全分类 JSON 补丁差分、完整 AP/CP 主分支源码、SRAW Studio 桌面端源码、Android 工具箱源码/预编译 APK 与技术文档。用户需自备官方 Ver. 6.02 原件，在本地离线重建并封装。

---

## 它能为你的 α7 IV 解锁什么？

| 功能 | 实际拍摄体验与提升 | 详细指南 / 验证 |
| --- | --- | --- |
| **5.8K 超采样 50p** | PAL 制式下以 `5760×3240`（约 **`1.22×` 裁切**）超采样录制 **4K 50p HEVC**（`5.8K>4K 1.2x`）与 **1080p 50p H.264**（`5.8K>HD 1.2x`），锐度明显优于 3.5K 且裁切远小于原厂 S35 1.5× | [5.8K 超采样指南（含实拍对比）](features/5k8-oversampled.md) |
| **全画幅无裁切 4K 50p/60p** | 告别原厂 4K 50p/60p 的 APS-C 1.5× 裁切，以全画幅视野录制 **3840×2160 16:9 HEVC**（PAL 50p / NTSC 59.94p） | [全画幅 4K 实测指南](features/4k-full.md) |
| **3.5K Open Gate（3:2）** | 以全画幅 3:2 传感器比例录制 **3456×2304 HEVC**（50p / 59.94p），支持机内 3:2 回放与「APS-C S35 拍摄」菜单/自定键切换（开启后以 `4672×3114` 精确 `1.50×` S35 3:2 `0x0823` 录制，HUD 显示 `3.5K S35`） | [Open Gate 拍摄与回放](features/open-gate.md) |
| **S35 4K 3:2（50p）** | PAL 制式下以 `5024×3350`（约 **`1.395×` 裁切**）超采样录制 **3840×2560 3:2 HEVC 50p**（理论读出约 `16.57 ms`），支持 3:2 机内回放、3:2 代理与 EVF 3:2 焦点图/跟踪框 | [S35 4K 3:2 指南](features/s35-4k-32.md) |
| **外接 USB-C SSD 视频 sRAW** | 机身 USB-C 直连 exFAT 外接 SSD 录制开放 **SRAW v3（`.SRAW`）** 12-bit 压缩拜耳（`RDC6`），同步采集帧对齐 `.WAV`、逐帧陀螺仪与帧级 EXIF，直连 **SRAW Studio** 后期闭环 | [视频 sRAW 指南](features/sraw-video.md) · [SRAW Studio](tools/sraw_studio/README.md) |
| **全画幅 3.5K 超采样 HD** | 全画幅 3.5K 超采样直出 **1920×1080 H.264**（50p / 59.94p），兼顾全画幅视角与轻量高帧率交付 | [HD 直出指南](features/3k5-hd.md) |
| **全扩展格式坏点校正** | 覆盖全部 5 档扩展格式（含 5.8K `0x0882` 1:1 裁剪与 `0x5002` 2×2 保相位投影），自动映射本机出厂与用户坏点表，消除暗部固定亮点 | [暗场实测与映射说明](features/bad-pixels.md) |
| **原生自定义 3D-LUT** | 支持导入 `.cube`（`User1–User16`）及内置 `s709 / 709(800%)`，涵盖 Log 监看分流、MP4 内嵌 LUT、回放内嵌 LUT 与原厂「显示 LUT」开关对齐、PPLUT 烧录直出、自定义按键切换与 Base ISO 800 对齐 | [LUT 导入与直出指南](features/custom-lut.md) |
| **副厂镜头对焦协议解限** | 默认解除 CP 对第三方 E 卡口镜头（`model_id >= 0xC000`）的协议回包改写与命令位图过滤 | [离线回归验证](src/cp/tests/test_cp_lens_unfiltered.py) |

> **开发者入口**：如需查阅 AP/CP 跨核协议、零 UXC 菜单注入、5.8K / S35 3:2 / `0x5002` SplitEE 管线、3:2 Open Gate 六环全链路、SRAW v3 二进制规范与 USB-C SSD 录制架构、硬件 17³ VFX MLUT 与 Unicorn/QEMU 离线仿真验证，请直接阅读 **[核心代码实现原理与管线手册（docs/technical/）](docs/technical/README.md)**（共 12 篇含 Mermaid 架构图）或浏览 **[主分支完整源码（src/）](src/README.md)**。

### 理论传感器读出时间对照

下表按传感器完整前端有效行与行时推算各录制模式的理论读出时间（`ms` = 毫秒，`µs` = 微秒，尚未经独立物理标定）。高帧率下，原厂 S35 4K 约 **12.99 ms**，本项目的全幅 4K / 3.5K OG / 3.5K HD 均约 **11.55 ms**，**5.8K 超采样 50p（1.22×）** 约 **18.90 ms**：

| 录像模式 | 理论读出时间 (ms) | 帧率 (p) | 录像尺寸 | 源有效几何 | 模式 ID | 行时 (µs) | 含边界行 (ms) | 帧间隔 (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| 原生全幅 4K | **26.73 ms** | 29.97 | 3840×2160 | 7008×3942 | `0x0880` | 6.782 µs | 27.26 ms | 33.37 ms |
| 原生 S35 4K | **12.99 ms** | 59.94 | 3840×2160 | 4672×2628 | `0x0821` | 4.945 µs | 13.38 ms | 16.68 ms |
| 原生全幅 1080 | **8.91 ms** | 59.94 | 1920×1080 | 2334×1314 | `0x0B20` | 6.782 µs | 9.24 ms | 16.68 ms |
| 原生 1080 高帧率 | **6.52 ms** | 119.88 | 1920×1080 | 2334×1314 | `0x0AE0` | 4.965 µs | 6.76 ms | 8.34 ms |
| **扩展 5.8K>4K 1.2x** | **18.90 ms** | 50.00 | 3840×2160 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **扩展 5.8K>HD 1.2x** | **18.90 ms** | 50.00 | 1920×1080 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **扩展 S35 4K 3:2** | **16.57 ms** | 50.00 | 3840×2560 | 5024×3350 | `0x0822` | 4.945 µs | — | 20.00 ms |
| **扩展 3.5K S35 3:2** | **15.40 ms** | 59.94 | 3456×2304 | 4672×3114 | `0x0823` | 4.945 µs | — | 16.68 ms |
| **扩展 4K Full** | **11.55 ms** | 59.94 | 3840×2160 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **扩展 3.5K OG** | **11.55 ms** | 59.94 | 3456×2304 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **扩展 3.5K HD** | **11.55 ms** | 59.94 | 1920×1080 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |

**对照：开源 Open Gate（[ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820)）**

| 录像模式 | 理论读出时间 (ms) | 帧率 (p) | 录像尺寸 | 源有效几何 | 模式 ID | 行时 (µs) | 含边界行 (ms) | 帧间隔 (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| 4K / 5.7K OG | **31.76 ms** | 23.976 | 3840×2560 / 5760×3840 | 7008×4672 | `0x08C0` | 6.797 µs | 32.37 ms | 41.71 ms |
| 4K / 5.7K OG | **31.67 ms** | 25.00 | 3840×2560 / 5760×3840 | 7008×4672 | `0x0880` | 6.780 µs | 32.28 ms | 40.00 ms |

> 以上均为固件 SGC 时序推算值，假定运行时采用对应制式的 SGC 时序表，尚无独立物理标定。

---

## 配套后期工作站：SRAW Studio

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="72" align="right" />

配合机内 **USB-C SSD 视频 sRAW（SRAW v3）** 录制，本仓库内置了跨平台原生桌面工作站 **[SRAW Studio（`v0.11`，`tools/sraw_studio/`，Rust + `wgpu` + `egui`）](tools/sraw_studio/README.md)**，打通从机身直录到主流 NLE 剪辑、防抖与社交实况图分享的完整闭环（[查看界面分区详解与使用指南](tools/sraw_studio/README.md#界面导览与功能详解)）：

![SRAW Studio v0.1 实机运行界面：3504×2336 50p RDC6 实时回放、DirectML GPU AI 降噪 A/B 分屏对比、帧级 EXIF HUD、WinFsp CinemaDNG 挂载与 GPU 波形示波器](assets/sraw-studio-ui-demo.jpg)

```mermaid
flowchart LR
    CAM["α7 IV USB-C 直连 SSD<br/>/A7IV_RAW/*.SRAW + .WAV"] --> STUDIO["SRAW Studio<br/>全 GPU 零拷贝实时回放 / 调色 / 降噪"]
    STUDIO --> VFS["srawfs 虚拟挂载<br/>CinemaDNG 1.4 + WAV + Gyroflow .gcsv"]
    STUDIO --> TRIM["无损头尾裁切 & 一键实况图<br/>Apple Live Photo / Android Motion Photo"]
    VFS --> NLE["DaVinci Resolve / Premiere / Lightroom / Gyroflow"]
```

- **六大核心能力**：
  1. **全 GPU 零拷贝回放与专业监看**：原生解码 `RDC6`（128 B 块压缩 12-bit 拜耳）与 `RAW16`，内置 GPU 示波器（波形 / RGB 分量 / 矢量 / 直方图）、对焦峰值、伪彩、斑马纹、零延迟 `B` 键分屏 A/B 对比与 `H` 键逐帧 EXIF HUD。
  2. **CinemaDNG + Gyroflow 虚拟挂载（`srawfs`）**：自动识别 WinFsp（Windows）/ FUSE-T · macFUSE（macOS）/ libfuse2（Linux），免转码一键挂载为标准 **CinemaDNG 1.4 序列 + `.WAV` + Gyroflow `.gcsv`**，直接拖入 DaVinci Resolve / Premiere / Lightroom / Gyroflow。
  3. **三选一互斥色彩管线**：在「内置 709 / 外部 `.cube` 3D LUT / 纯 Rust 解析 Adobe `.xmp`·`.dcp`」间严格互斥切换，杜绝曲线双重叠加，毫秒级烧录为 `33³ RGBA16F` GPU 3D LUT。
  4. **时域 + AI 混合降噪**：回放时运行纯 GPU 3/5 帧运动自适应时域降噪（懒加载显存，关闭即释放）；定格预览、批量导出与实况图导出可叠加本地 ONNX SCUNet AI 降噪（DirectML / CoreML / CPU 自动回退）。
  5. **iOS 风格无损头尾裁切**：零重编码裁切 `.SRAW` 并同步裁切伴随 `.WAV` / BWF 时间码、陀螺仪统计与 `.sraw.json` 侧车（仅裁尾走零额外空间极速截断）。
  6. **一键导出实况图**：支持 **Apple Live Photo**（`.JPG` + `.MOV`）与 **Android Motion Photo**（单文件 `GCamera:MotionPhoto`），支持拖动封面帧平移窗口与封面/全帧 AI 降噪。
- **源码与开放格式标准**：
  - 桌面端完整源码与构建指南：**[tools/sraw_studio/README.md](tools/sraw_studio/README.md)**（`cargo build --release` 同时产出 `sraw_studio` 与 `srawfs`）
  - 开放容器格式标准：**[SRAW v3 二进制格式与解析开发标准](tools/sraw_studio/docs/SRAW_V3_SPEC.md)** · **[系统架构文档](tools/sraw_studio/docs/ARCHITECTURE.md)**

---

## 推荐刷入工具：Android USB-C OTG 工具箱

相比在电脑上配置 USB 驱动或反复接线进 Fastboot，本仓库内置的原生 Android 应用 **[A7IV USB 工具箱（`v0.21`）](tools/a7iv_android_tool/README.md)** 是**推荐的机身端刷入与维护工具**——无需手机 Root、无需相机进 Fastboot，一根可靠的双头 USB-C 数据线即可接管所有机身端准备工作：

- **获取方式**：
  - **直接安装（推荐）**：前往本仓库 **[GitHub Releases](https://github.com/xcsilent/a7iv-video-extensions/releases)** 下载预编译测试版 APK。
  - **开发者自编译**：完整源码（Kotlin + Jetpack Compose + NDK `squashfs-tools-ng` + 相机端无依赖 AArch64 Worker）与 WSL 一键构建脚本位于 **[tools/a7iv_android_tool/](tools/a7iv_android_tool/README.md)**。
- **三大核心功能**：
  1. **高速分区读回备份（推荐直写相机 SD 卡）**：相机端 Worker 直接将 `/dev/cnflasha1`、`nflasha2`、`nflasha15` 等分区高速备份至相机 SD 卡 `A7IV_BACKUP/` 并生成 `.sha256` 校验文件（`v0.2` 新增 SD 卡热插拔 A→B→C 滚动挂载检测与详细诊断）；也支持经 USB 流式读回手机本地。
  2. **更新器校验器与签名公钥刷入 / 还原（`/dev/cnflasha1`）**：自动保存不可覆盖的原始备份 `p1_orig_*.bin`，支持导入自定义 **RSA-2048 `.pem` 公钥**（在手机端由 NDK 原地重建 `boot/initrd.img`）或启用 **免签 + 跨版本 4 点放行**，亦可一键还原。写入采用差异窗口分片提交 + 读写双校验，遇错自动逆序回滚。
  3. **固件版本号原子修改（`/setting/updater/dat4`）**：快捷切换 `6.01` / `6.02` / `0.00` 或自定义 `X.YY`，自动留存首次 `dat4.orig` 备份，重启生效，方便随时升级自定义包或退回官方 6.02。
- **连接与操作要点**：
  1. 相机电池电量 **≥ 50%**，将相机 USB 连接模式设为 **大容量存储（Mass Storage）**，用可靠 USB-C 线直连手机（不经无源 Hub）。
  2. 点击「连接相机」后，工具会先将相机从 MSC 模式切换为服务模式，此时手机会**第二次弹出 USB 权限框**；点允许后再点一次「连接相机」即可完成握手。
  3. 改动校验器或版本号前，**务必先在「分区备份」页备份 `cnflasha1` 与 `nflasha2`** 并留存副本。

> **参考与致谢**：本工具箱的 USB OTG 通信协议、Senser/Jiritsu 握手及更新器校验器补丁逻辑参考了 [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware) 与 [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test) 仓库构建。

---

## 快速上手流程

完整的部署分为 **“机身端准备（推荐用 Android USB 工具箱）”** 与 **“电脑端离线打包（推荐用 AI 智能体按 [AGENTS.md](AGENTS.md) 辅助）”** 两部分，共四步完成：

1. **第一步｜先做本机备份**
   - **推荐（免拆机免硬件）**：用 **Android USB-C OTG 工具箱**将 `cnflasha1`、`nflasha2` 等关键分区高速备份至相机 SD 卡并留存离线副本（若无 Multi 硬件，请充分了解缺少硬件级救砖条件的风险后再继续）。
   - **完整硬件级救砖备份（有硬件强烈推荐）**：具备 Multi 刷机线 + RP2040-Zero 启动桥的用户，优先按 [Erlla 固定版本](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) 文档备份完整 eMMC、`boot0`/`boot1` 与物理 CP NOR，并做双份 SHA-256 核验。
2. **第二步｜电脑端离线重建并打包全量 `BODYDATA.DAT`**
   - 从 Sony 官方下载 Ver. 6.02 原件，在电脑上用零依赖的 `python patch/apply.py` 重建 `appFw.so`、`libmpr.so` 与 `CPAPP-B.BIN` 并核对 SHA-256（开发者也可从 `src/` 自行交叉编译）。
   - 借助 AI 智能体按 [AGENTS.md](AGENTS.md) 与 Erlla 文档封装完整 6.02 底包：选定包头版本（常规 **`6.03`** 或便于直退官方的 **`6.01`**）、强制在 `dev/nflasha15` 创建并校验 **`data/lut -> /cert/lut`** 软链（严禁改动 `dev/nflasha12`）、按需决定是否加入可选开放 SSH，并用选定的 **私有（推荐）或公版 RSA-2048 证书**完成本地签名。
3. **第三步｜用 Android USB 工具箱刷入校验器公钥 / 调整版本号**
   - 手机 USB-C 直连相机，在 **Android USB-C OTG 工具箱** 中刷入与第二步配对的 RSA-2048 `.pem` 公钥（或按需选择免签放行），必要时将机身显示版本号调整为低于待刷包版本（如 `6.01`），完成后重启相机。（亦可在电脑端按 Erlla 文档完成。）
4. **第四步｜SD 卡一步刷入与冷启动验收**
   - 将本地校验通过的 `BODYDATA.DAT` 拷入备用 SD 卡根目录，插入卡槽 1，在相机菜单执行「设置 → 设置选项 → 版本 → 软件更新」。
   - 更新完成后，务必**正常关机 → 断开所有外接供电与 USB → 拆装电池冷重启**，再用备用卡验证 5.8K/4K/Open Gate 录制、机内回放与自定义 3D-LUT。

### 一键发给 AI 智能体的提示词（电脑端构建与核验推荐）

用 **Codex、WorkBuddy 或 Antigravity** 打开本仓库后，直接将下方提示词发给智能体。智能体会严格按 [AGENTS.md](AGENTS.md) 逐步核验，**任何设备写入与关键改动前都会先列出范围等你确认**：

> 请先完整阅读 `README.md`、`AGENTS.md`、`CHANGELOG.md`（以及 `tools/a7iv_android_tool/README.md` 和 Erlla 固定版本文档），按以下顺序分步协助我完成构建与部署，**任何写入操作前都必须先列出改动范围等我确认**：
>
> 1. **风险与方案确认**：先向我说明风险并确认这是备用测试机；询问我机身端准备采用 **Android USB-C OTG 工具箱（推荐）**、**Multi 硬件级备份** 还是 **纯电脑端 Erlla 流程**（若无 Multi 硬件，先明确说明缺少硬件救砖条件的风险并征得我同意）。
> 2. **备份与原件核验**：确认我已完成对应路径的本机关键分区备份与哈希核验后，指导我从官方 Ver. 6.02 提取原件，运行 `python patch/apply.py` 重建三份核心组件并逐项核对 SHA-256。
> 3. **选项确认与本地封包**：由我选择包头版本（**常规 `6.03`** 或 **回官方 `6.01`**）、**私有（推荐）或公版 RSA-2048 签名证书**，并主动询问我是否通过 `tools/build_optional_ssh.py` 加入**开放 SSH**（默认纯净版）。本地封装全量 `BODYDATA.DAT` 时，强制在 `dev/nflasha15` 创建并校验 `data/lut -> /cert/lut` 软链（严禁改动 `dev/nflasha12`），完成后输出离线解包、验签与哈希终检报告，并把配对的 `.pem` 公钥路径交给我（便于导入 Android 工具箱）。
> 4. **上机准备与冷启动验收**：指导我在机身端完成校验器公钥刷入与版本号调整，再经 SD 卡一步更新 `BODYDATA.DAT`，并在更新完成后提醒我按规范断电拆装电池冷重启与验收。

---

## 离线复现、可选 SSH 与开发参考

### 在电脑上独立离线重建组件（无需连接相机）

任何读者与开发者都可以仅凭 Python 3（零第三方依赖）与官方 **Ver. 6.02** 原件独立复现三份核心组件：

1. 从 [Sony 官方支持页](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505) 下载 ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT`（官方大小 `757,480,856` 字节）。
2. 按 [Erlla 6.02 原件提取说明](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) 提取 `appFw.so` 与 `CPAPP-B.BIN`，并从明文镜像 `0700_part_image/dev/nflasha15` 中只读提取 `lib/libmpr.so`（可用 7-Zip、Linux `debugfs` 或 Python `dissect.extfs`）。
3. 将三份原件放入 `official-6.02/` 目录，在仓库根目录运行（`--out` 须为不存在的新目录）：

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

脚本会自动核对全部输入与输出 SHA-256（也可按 [src/README.md](src/README.md) 使用交叉编译器从源码自行构建）。

<details>
<summary><b>展开查看：官方 6.02 输入与目标输出 SHA-256 校验表</b></summary>

**官方 6.02 输入原件**

| 官方 6.02 提取路径 | 输入 SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

**重建目标输出（当前主线 6 档扩展格式 + RAW6 桥接完整版）**

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `0de401914d89f772c695b72c7d43a0d93c819050fbd19dfaa067018e4f8034b3` | `963` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `9a1a0e03906a6a3fe473959603146118177f0b9d0d18ee11c04a80ce959645db` | `1244` |

**配套机内视频 sRAW 插件（纯原创开源，已内置于 [patch/raw-rec/](patch/raw-rec/)，运行 `python patch/apply.py` 自动校验并一并输出，封装时放入 `dev/nflasha15/lib/` 与 `appFw.so` 同目录）**

| 组件（也可由 `src/raw_rec/build_raw_rec.py` 从源码自行编译） | 大小 | SHA-256 |
| --- | ---: | --- |
| [patch/raw-rec/librawrec.so](patch/raw-rec/librawrec.so)（常驻薄壳） | `71,472` B | `8ca8372b1b018123f9984a3a0d829f5c0f12435e3e42b9a6fc91f0fced49be50` |
| [patch/raw-rec/librawrec_core.so](patch/raw-rec/librawrec_core.so)（`RAW6` + exFAT 核心） | `146,664` B | `0bf9aa952f7e0ffc194b30fb7d03739fa1a06d037da52da8ff7d9fc4b732804d` |

</details>

<details>
<summary><b>展开查看：如何审阅 JSON 补丁分类（全分类，0 未归类项）</b></summary>

三份 JSON 差分中的每一项均记录一段连续字节替换（`offset` 为相对文件起始的十六进制偏移，`hex` 为新字节，`feature` 为功能分类）。各功能页中的补丁表均以 **VA（虚拟地址）** 标出：`CPAPP-B.BIN` 按 `文件偏移 = VA - 0x108000` 换算，`appFw.so` / `libmpr.so` 按各自 ELF `PT_LOAD` 段换算。

- `hs58k`：5.8K 超采样（`0x0882`，`5760×3240` → 4K/HD 50p）独立目录挂载、全屏相位对焦与离中心坐标映射（`0x91238A`）、原生 4K 焦点图留白与长录链路防护。
- `recording-profiles`：六档扩展格式菜单（含 S35 4K 3:2 `0x0822`）、帧率/画质配置、照片/直接录像隔离、AP→CP 标记传递与 CP 管线选档。
- `raw-recorder`：外接 USB-C SSD 视频 sRAW 插件桥接（`RawPluginBridge` @ `0x8F60F00`）、开机加载 `/log/librawrec.so` → `/usr/lib/librawrec.so` 回退、Setup > USB 4 行菜单与 `RAW Rec` 互锁。
- `open-gate`：3.5K OG 3:2 几何、MP4/XML 封装、机内回放、全高焦点图、目镜比例与后屏触摸跟踪框。
- `bad-pixels`：`0x5002`（2×2 保相位）与 `0x0882` 5.8K（1:1 裁剪）SplitEE 左右窗口静态坏点映射与校准缓存失效。
- `lut`：原生自定义 3D-LUT 菜单、HAITA、自定键「显示LUT开关 / 选择LUT」解锁、保留原厂 `/usr/data/lut` 与共享 `AAA` 图层 ID（经 `nflasha15` 软链至 `/cert/lut`）、S-Log3 Base ISO 800 同步、CP 硬件驱动、124 B 采样网格配置与尾帧排空保护。
- `lens-af`：副厂 E 卡口镜头型号过滤 4 字节绕过（`cp_Mount_IsModelIdFiltered` @ `0x997618`），解除 12 处协议回包改写与命令位图过滤。
- `shared-runtime`：扩展代码/数据段、CP 启动搬运装载与公用运行态框架。

</details>

<details>
<summary><b>展开查看：可选开放 SSH 补丁与一键修改签名/版本号脚本（仅限备用测试机）</b></summary>

默认构建为**无 SSH 纯净版**；备用测试机可按需通过 [patch/optional-ssh/](patch/optional-ssh/) 与 [tools/ssh_boot_hook.S](tools/ssh_boot_hook.S) 复用官方 6.02 内置 `/usr/sbin/sshd`（补丁 `bin/bootin.elf` 与 `lib/libnss_ssh.so.2`，零硬编码密码/密钥）：

| 可选 SSH 差分清单 | 原厂 6.02 输入路径 | 目标输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json) | `nflasha15/bin/bootin.elf` | `68a6a1c4555a50b3878ca5be85c7ddc02569fa3556ae271d15771ad177ddba0e` | `43` |
| [patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json) | `nflasha15/lib/libnss_ssh.so.2` | `0a6c8be0e1e01298a2ce174e828e70022a5d437b2c0276ed15301c3ce64d68c2` | `11` |

```sh
# 1. 本地生成补丁组件、自定密码 SHA-256 哈希与独立 ECDSA 主机密钥（交互输入密码，不落盘明文）
python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"

# 2. 注入本地 dev/nflasha15 镜像，并自动跑 e2fsck -fn 与 5 文件全量 SHA-256 回读校验
python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
```

开启 SSH 并连网后，可直接运行 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) **一键修改固件签名校验器公钥（`/dev/nflasha1`）与机身显示版本号（`/setting/updater/dat4`）**（完整安全检查见 [AGENTS.md 第五节](AGENTS.md#五可选开放-ssh-后一键修改固件签名与版本号)）：

```sh
# 只读检查当前版本号与校验器状态
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service inspect

# 预演并一键修改版本号与签名公钥（自动备份 + SquashFS 往返校验 + SFTP 回读校验）
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>
```

</details>

<details>
<summary><b>展开查看：仓库目录结构</b></summary>

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # 项目首页、Android 刷入工具与快速上手指南
├── AGENTS.md / AGENTS_EN.md       # AI 智能体辅助构建与安全上机规程
├── CHANGELOG.md / CHANGELOG_EN.md # 版本演进、组件哈希与验证状态
├── assets/                        # 实拍对比图与静态资源
├── features/                      # 功能使用说明与补丁细节（含 en/ 英文版）
├── docs/technical/                # 面向开发者的核心代码实现原理与架构图（含 en/ 英文版）
├── src/                           # 稳定主分支核心源码（AP/CP 含 5.8K、构建脚本、离线回归测试）
├── tools/                         # SRAW Studio 桌面工作站（sraw_studio/）、Android USB-C 工具箱（a7iv_android_tool/）、可选 SSH 与维护脚本
└── patch/                         # 零依赖重建脚本 apply.py、主线全分类 JSON 差分及 optional-ssh/ 补丁
```

</details>

---

## 常见问题（FAQ）

- **Android USB-C 工具箱和电脑各自负责什么？没有安卓手机能用吗？**
  **电脑**负责从官方 6.02 离线重建三份补丁组件并打包 `BODYDATA.DAT`；**Android USB-C 工具箱**是推荐的机身端工具，用手机直连即可完成分区备份、更新器校验器/签名公钥刷入与版本号修改（无需 Root 与 Fastboot）。如果没有安卓手机，也可以全程在电脑端参照 Erlla 文档完成机身端操作。
- **为什么不直接提供 `BODYDATA.DAT` 固件包下载？**
  为确保透明合规与降低传播风险，本仓库仅公开纯补丁差分（`patch/*.json`）、开源代码（`src/`）与工具。你可以结合 [AGENTS.md](AGENTS.md) 与官方 6.02 原件在本地离线复现。
- **「扩展格式」菜单在哪里？怎么开启 5.8K？怎么退回原厂格式？**
  将模式拨盘拨到「电影（Movie）」，在「图像质量 → 文件格式」同级即可看到「扩展格式」，也可在「主（Main1）」界面点击文件格式瓷贴，或通过 **Fn 菜单 / 自定义键**打开文件格式列表（Screen 212）快速切换。其中 **`5.8K>4K 1.2x` / `5.8K>HD 1.2x`** 需先将机身切换为 **PAL 制式（50p）**。任选任意原厂「文件格式」即可退出扩展格式；切到照片、直接录像或 S&Q 模式时会自动隔离关闭，切回电影模式自动恢复。
- **自定义 `.cube` 文件要放在 SD 卡哪里？换卡或拆电池会丢吗？**
  放在 SD 卡 `/PRIVATE/SONY/PRO/LUT/` 目录，通过机身菜单「管理用户 LUT」导入至 `User1–User16`（支持标准 17³ / 33³ `.cube`，机身会自动转为内部 17³ 硬件表）。导入后经 `/usr/data/lut -> /cert/lut` 持久化保存于机身 `/cert/lut`，换卡或关机重启不会丢失（本地封包时须按 [AGENTS.md](AGENTS.md) 在 `dev/nflasha15` 创建并校验该符号链接）。
- **以后想升级自定义包或退回 Sony 官方 6.02 怎么办？**
  - **推荐方式（Android USB 工具箱）**：手机 USB-C 直连相机，一键将版本号改为 `6.01`（如需回官方可同时一键还原 `cnflasha1` 原始校验器），重启后即可直接经 SD 卡安装新包或官方 6.02。
  - **无 SSH 纯净版**：打包时将包头版本设为 **`6.01`** 并保留原厂校验器，后续可直接通过相机菜单安装未修改的官方 6.02。
  - **已开启开放 SSH**：连网后直接运行 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) 一键修改版本号与校验器公钥。
- **3.5K Open Gate（`3456×2304`）素材剪辑软件能直接打开吗？**
  可以。主文件为标准 10-bit HEVC（H.265）MP4，附带 `<VideoLayout>` 已同步为 `3456×2304 3:2` 的原厂 `M01.XML`，DaVinci Resolve、Premiere Pro、Final Cut Pro 等均可直接按 3:2 画幅识别。
- **S35 4K 3:2（`3840×2560`）和 3.5K Open Gate 有什么区别？**
  `3.5K Open Gate` 是全画幅整个传感器 3:2 读出（`3504×2336` → `3456×2304`，理论读出约 `11.55 ms`），并支持通过「APS-C S35 拍摄」一键切换至精确 `1.50×` S35 3:2（`0x0823`，`4672×3114` → `3456×2304`，约 `15.40 ms`）；**S35 4K 3:2**（`0x0822`）则采用 `5024×3350`（`1.395×` 裁切）超采样输出 `3840×2560` PAL 50p（约 `16.57 ms`），不属于全画幅 Open Gate，但在 S35 视角下具备真 4K 横向解析力与 3:2 构图余量。
- **视频 `.SRAW` 素材怎么进 DaVinci Resolve / Premiere 剪辑？需要转码占双倍硬盘吗？**
  不需要转码。使用仓库内置的 **[SRAW Studio](tools/sraw_studio/README.md)**（内置 `srawfs`）一键将 `.SRAW` 目录挂载为虚拟盘，即可直接把标准 **CinemaDNG 1.4 序列 + `.WAV` 音频 + Gyroflow `.gcsv` 防抖数据**拖入剪辑软件或 Lightroom；也可以在 SRAW Studio 内直接完成调色、无损头尾裁切、AI 降噪与硬件加速导出。

---

## 安全须知与免责声明

1. **禁止工作机使用**：本项目为非营利独立研究项目，按现状提供。刷写第三方固件可能导致循环重启、永久无法开机（变砖）、校准数据丢失、拍摄中断或素材损坏；即使持有备份亦不能保证救回。在适用法律允许的范围内，刷写和使用产生的一切设备损坏、维修费用、素材丢失与误工后果由使用者自行承担。
2. **先确认恢复能力再刷机**：仅在自有设备或经所有者明确同意的备用机上操作。不同机身校准数据互不通用，切勿混用他人备份。写入全量包涉及多个分区及 CP NOR / eMMC 同步，**全程务必保证原厂满电电池供电稳定**；若进度停滞或异常，先保留屏幕提示与日志，切勿反复强刷或贸然拔电拔卡。[Sony 官方 6.02 更新注意事项](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **第三方与防冒名声明**：A7 IV Video Extensions 是独立的社区研究项目；Sony、α、XAVC 等名称仅用于说明适配机型与录制规格。本项目公开补丁、源码与文档，**不授权也不为任何收费代刷、远程恢复或第三方保修承诺提供担保**；付款或交付设备前请务必核实对方身份。

---

## 鸣谢

感谢以下项目的作者与贡献者公开研究成果，为本项目提供重要参考：

| 项目 | 参考内容 |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | 固件解包、FAT 处理、全量/自定义更新包封装工具、校验器 patch、官方 6.02 校验资料，以及机内 USB 菜单代码参考。[上游许可](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | α7 IV 23.98p / 25p Open Gate 实验，非标准画幅缓冲与封装参考，以及理论读出时间对照数据。[上游许可](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | 免 Fastboot 安装方案的研究与实现思路。 |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | 串行启动、RP2040 桥、Fastboot payload 与 eMMC 访问。 |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) 与 [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | 固件容器格式与解包方法。 |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | 索尼相机协议与固件研究。 |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | 固件解密与密钥推导研究。 |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | 平台 Linux 参考源码。 |
| [Sony ILCE-7M4 开源代码与 Linux 内核贡献者](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | Sony 发布的 ILCE-7M4 Ver.6.00 内核源码（处理器通信、DMA 与内存映射参考）。 |

---

## 开源协议

本仓库中的源代码、重建脚本、JSON 补丁清单与文档采用 **[Apache License 2.0](LICENSE)** 开源发布。本协议不授予使用项目或贡献者名义进行商业背书的权利，亦不涵盖 Sony 官方固件原件（相关版权归原权利人所有）。

---

## 赞助开发 / 请我喝杯咖啡

本项目的所有逆向成果、补丁清单、源码、Android 工具箱与构建文档均**完全免费开源**。如果你喜欢 **A7 IV Video Extensions**，或者这些扩展功能（全画幅 4K60、5.8K 超采样、3.5K Open Gate、原生自定义 3D-LUT 与安卓 USB 工具箱等）在你的创作或折腾中帮到了你，欢迎请作者喝杯咖啡，支持后续的真机测试、固件逆向与持续维护。

> 赞助完全自愿，不影响本仓库任何开源内容的使用，亦不构成任何形式的付费服务、代刷或商业担保。感谢每一份认可与鼓励！

<table>
  <tr>
    <td align="center">
      <img src="assets/sponsor-wechat.jpg" alt="微信赞赏收款码" width="220" /><br />
      <b>微信支付（WeChat Pay）</b>
    </td>
    <td align="center">
      <img src="assets/sponsor-alipay.jpg" alt="支付宝收款码" width="220" /><br />
      <b>支付宝（Alipay）</b>
    </td>
  </tr>
</table>
