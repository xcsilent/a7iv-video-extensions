# A7 IV Video Extensions

简体中文 | [English](README_EN.md)

[在线滤镜模型库](#在线滤镜模型库a7-iv-color--af-lab) · [解锁功能与选型](#解锁功能与模式选型) · [快速上手](#快速上手四步路线) · [Android 刷入工具](#刷入与维护android-usb-c-otg-工具箱) · [SRAW Studio](#配套后期工作站sraw-studio) · [开发者与离线复现](#离线复现可选-ssh-与开发者参考) · [常见问题](#常见问题faq) · [安全须知](#安全须知与免责声明)

> [!WARNING]
> **仅限备用测试机使用，严禁刷入工作机。** 刷写实验性固件存在循环重启、永久变砖、录像中断或素材丢失风险，操作前请务必阅读[安全须知与免责声明](#安全须知与免责声明)。
> **救砖边界**：无 Multi 刷机线 + RP2040-Zero 启动桥时，仅靠软件备份关键分区**不等于**具备硬件级救砖能力。
> **透明与合规声明**：本仓库**不分发**任何包含 Sony 官方二进制的预构建 `BODYDATA.DAT`，仅公开全分类 JSON 补丁差分、开源源码、配套工具与技术文档，需自备官方 Ver. 6.02 原件本地离线重建。

**A7 IV Video Extensions** 是一套面向 **Sony α7 IV（ILCE-7M4，基于官方固件 Ver. 6.02）** 的开源视频扩展、智能对焦、刷机维护与色彩/RAW 后期闭环方案：包含 **7 档扩展视频（含 3.2K 100p）、USB-C SSD sRAW、双原生 ISO Cine EI、创意外观+（`.clk`）与自定义对焦识别模型（`.afm`）固件补丁**、跨平台原生桌面工作站 **[SRAW Studio](tools/sraw_studio/README.md)**（Rust + `wgpu`/`egui`）、免 Root / 免 Fastboot 的 **[Android USB-C OTG 工具箱](tools/a7iv_android_tool/README.md)**，以及在线滤镜与模型库 **[A7 IV Color & AF Lab](site/README.md)**。

> [!TIP]
> **🎨 在线滤镜模型库｜[A7 IV Color & AF Lab（`site/`）](site/README.md)**（详见[下方完整介绍](#在线滤镜模型库a7-iv-color--af-lab)）
> - **208 套机内滤镜 + 1:1 配套视频 LUT**：含 10 套官方富士 F-Log2 胶片模拟、Hearts-Ace 166 套与 Erlla 32 套 `.clk` 及对应 17³ `S-Log3 → Rec.709` `.cube`，内置浏览器本地双向转换器（`.clk ⇄ .xmp / .dcp / .xml / .cube / .json / .bin`）与本地样张实时对比。
> - **自定义对焦识别模型库（`.afm` / `AFM1 v1`）**：支持 `AED2`（四文件双字典主力）与 `BED`（双文件轻量）双宿主共存、机身持久库上限 16 套，导入后直接融入原厂「脸/眼摄体检测」列表（含汽车/火车、飞机、昆虫等方向）。
> - **存储卡导入路径速查**：`.clk` 放 **SD `/PRIVATE/SONY/PRO/CLK/`** · **CFA `/SONY/PRO/CLK/`**；`.cube` LUT 放 **SD `/PRIVATE/SONY/PRO/LUT/`** · **CFA `/SONY/PRO/LUT/`**；`.afm` 对焦模型放 **SD `/PRIVATE/SONY/PRO/AF/`** · **CFA `/SONY/PRO/AF/`**。

| 视野对比：3.5K 全画幅 vs 5.8K 超采样（1.22× 裁切） | 锐度细节对比：3.5K 全画幅 vs 5.8K 超采样 50p |
| :---: | :---: |
| ![3.5K 全画幅与 5.8K 1.22x 视野对比](assets/3k5-vs-5k8-fov-comparison.jpg) | ![3.5K 与 5.8K 超采样细节锐度对比](assets/3k5-vs-5k8-detail-comparison.png) |

*以上为实机拍摄对比，更多画质与噪点测试见 [5.8K 超采样指南](features/5k8-oversampled.md)。*

---

## 解锁功能与模式选型

下表将常用拍摄模式按制式门槛、裁切视角与理论果冻（读出时间）整理，并与原厂及开源竞品基准横向对照，方便快速选型：

| 拍摄模式 | 制式与帧率 | 裁切与输出规格 | 理论读出 | 适用题材与详细指南 |
| --- | --- | --- | ---: | --- |
| **5.8K 超采样 4K / HD** | **PAL 50p 专属** | `1.22×`（`5760×3240` → 4K HEVC / 1080p H.264） | **18.90 ms** | 追求最高 50p 锐度且裁切远小于原厂 S35 1.5× · [实拍指南](features/5k8-oversampled.md) |
| **全画幅无裁切 4K** | PAL 50p / NTSC 59.94p | `1.00×` 全幅（`3504×2336` → `3840×2160` 16:9） | **11.55 ms** | 告别 4K60 APS-C 裁切，广角与低果冻运动跟拍 · [实测指南](features/4k-full.md) |
| **3.5K Open Gate（3:2）** | PAL 50p / NTSC 59.94p | `1.00×` 3:2（`3456×2304`，可一键切 `1.50×` S35 3:2 `0x0823`） | **11.55 / 15.40 ms** | 横竖屏二次构图、变形宽银幕，支持机内 3:2 回放 · [拍摄指南](features/open-gate.md) |
| **S35 4K 3:2** | **PAL 50p 专属** | `1.395×` 3:2（`5024×3350` → `3840×2560` HEVC） | **16.57 ms** | S35 视角下真 4K 横向解析力 + 3:2 构图余量与 EVF 3:2 · [拍摄指南](features/s35-4k-32.md) |
| **3.2K 100p 升格** | **PAL 100p 专属** | `1.095×` 16:9（`6400×3584` 2×2 → `3200×1792`，含完整陀螺仪/RTMD） | **8.96 ms** | 近全幅视角高帧率慢动作与超低果冻（实机 RTMD 实测 `8.961 ms`，支持 Cine EI） |
| **全画幅 3.5K 超采样 HD** | PAL 50p / NTSC 59.94p | `1.00×` 全幅（`3504×2336` → `1920×1080` H.264） | **11.55 ms** | 兼顾全幅广角视野与轻量高帧率交付 · [直出指南](features/3k5-hd.md) |
| **USB-C SSD 视频 sRAW** | 50p / 59.94p（见指南） | 12-bit 压缩拜耳 `RDC6`（`.SRAW`）+ `.WAV` + 逐帧陀螺仪 | 随前端模式 | 极限后期宽容度，直连 SRAW Studio 闭环 · [sRAW 指南](features/sraw-video.md) |
| *基准：原厂全幅 4K 30p* | 29.97p | `1.00×` 16:9（`7008×3942` → 4K，`0x0880`） | 26.73 ms | 原厂 4K30 基准（果冻效应较明显） |
| *基准：原厂 S35 4K 60p* | 59.94p | `1.50×` 16:9（`4672×2628` → 4K，`0x0821`） | 12.99 ms | 原厂高帧率 4K 基准 |
| *对照：开源 4K/5.7K OG* | 23.98p / 25p | `1.00×` 3:2（`7008×4672`，[ArcaneLantern](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820)） | 31.76 / 31.67 ms | 开源低帧率全像素 Open Gate 对照 |

<details>
<summary><b>展开查看：完整 9 列理论传感器读出时间工程表（含模式 ID、行时与边界行）</b></summary>

| 录像模式 | 理论读出时间 (ms) | 帧率 (p) | 录像尺寸 | 源有效几何 | 模式 ID | 行时 (µs) | 含边界行 (ms) | 帧间隔 (ms) |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |
| 原生全幅 4K | **26.73 ms** | 29.97 | 3840×2160 | 7008×3942 | `0x0880` | 6.782 µs | 27.26 ms | 33.37 ms |
| 原生 S35 4K | **12.99 ms** | 59.94 | 3840×2160 | 4672×2628 | `0x0821` | 4.945 µs | 13.38 ms | 16.68 ms |
| 原生全幅 1080 | **8.91 ms** | 59.94 | 1920×1080 | 2334×1314 | `0x0B20` | 6.782 µs | 9.24 ms | 16.68 ms |
| 原生 1080 高帧率 | **6.52 ms** | 119.88 | 1920×1080 | 2334×1314 | `0x0AE0` | 4.965 µs | 6.76 ms | 8.34 ms |
| **扩展 5.8K>4K 1.2x** | **18.90 ms** | 50.00 | 3840×2160 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **扩展 5.8K>HD 1.2x** | **18.90 ms** | 50.00 | 1920×1080 | 5760×3240 | `0x0882` | 5.833 µs | 19.36 ms | 20.00 ms |
| **扩展 S35 4K 3:2** | **16.57 ms** | 50.00 | 3840×2560 | 5024×3350 | `0x0822` | 4.945 µs | — | 20.00 ms |
| **扩展 3.5K S35 3:2** | **15.40 ms** | 50.00 / 59.94 | 3456×2304 | 4672×3114 | `0x0823` | 4.945 µs | — | 20.00 / 16.68 ms |
| **扩展 4K Full** | **11.55 ms** | 59.94 | 3840×2160 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **扩展 3.5K OG** | **11.55 ms** | 59.94 | 3456×2304 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **扩展 3.5K HD** | **11.55 ms** | 59.94 | 1920×1080 | 3504×2336 | `0x5002` | 4.945 µs | 11.81 ms | 16.68 ms |
| **扩展 3.2K 100p** | **8.96 ms** | 100.00 | 3200×1792 | 6400×3584 (2×2) | `0x5220` | — | — | 10.00 ms |
| 对照：ArcaneLantern 4K/5.7K OG | **31.76 ms** | 23.976 | 3840×2560 / 5760×3840 | 7008×4672 | `0x08C0` | 6.797 µs | 32.37 ms | 41.71 ms |
| 对照：ArcaneLantern 4K/5.7K OG | **31.67 ms** | 25.00 | 3840×2560 / 5760×3840 | 7008×4672 | `0x0880` | 6.780 µs | 32.28 ms | 40.00 ms |

> 除 `0x5220`（实机 RTMD 实测读出 `8.961 ms`）外，其余均为固件 SGC 时序推算值、尚无独立物理标定；`—` 表示当前未单列行时或边界行统计。

</details>

**同步解锁的六项机身基础增强：**
- **7 档扩展格式菜单、坏点校正与退档防跳变**：覆盖全部 **7 档扩展格式**（含 5.8K `0x0882` 1:1 裁剪、`0x5002` / `0x5220` 2×2 保相位投影及 `0x0822`/`0x0823` S35 3:2 静态坏点表），自动映射本机出厂与用户坏点表消除暗部亮点，并修复退出扩展格式切回 HD / 24p–30p 时的瞬态 `1.5×` 视野跳变（[扩展格式总览](features/extended-format.md) · [坏点实测与映射](features/bad-pixels.md)）。
- **Cine EI / Cine EI Quick（双原生 ISO 800 / 3200）**：解锁「Log 拍摄」完整菜单（`关 / 灵活 ISO / Cine EI Quick / Cine EI`），支持手动或按阈值自动切换 `800 / 3200` 基础 ISO，通过硬件 `VFX MLUT EIGAIN` 实现 `< 1 ms` 实时监看补偿而不改变录制 MP4 的物理基础 ISO 噪点与宽容度，退出与 MP4 回放自动恢复 `1.0×` 中性增益；已完成 4K60 / 5.8K / 3.2K 100p 冷启动与 WBI 热唤醒实机验证。
- **创意外观+（Creative Look+，`.clk` v1）**：支持照片与视频通用的自定义 `.clk` 风格文件，放入 **SD 卡 `/PRIVATE/SONY/PRO/CLK/`** 或 **CFA 卡（CFexpress Type A）`/SONY/PRO/CLK/`**（建议 ASCII 文件名，双卡槽均自动扫描这两条路径）即可在快捷入口、Main1 与 Fn 菜单（照片/视频双用图标 `U+E662`）直接调用，可与 **[A7 IV Color & AF Lab](site/README.md)** 配套使用。
- **自定义对焦识别模型（Custom AF，`.afm` / `AFM1 v1`）**：基于 SA07 片上神经网络硬件的插件化识别模型框架，支持 **`AED2`（四文件双字典 + 双 `s2f` 主力宿主）**与 **`BED`（双文件单字典轻量宿主）**共存及无撕裂热重载；将单文件 `*.afm`（上限 `1.5 MiB`，内置权重、`70×60` 图标与多语言说明）拷入 **SD 卡 `/PRIVATE/SONY/PRO/AF/`** 或 **CFA 卡 `/SONY/PRO/AF/`** 导入机身持久库（上限 **16 套**）后，直接融入原厂「脸/眼摄体检测」、Fn 菜单与自定义键列表，拔卡冷重启自动恢复。已完成 `SA_AED2 v3` 双字典与 `SA_BED` 轻量汽车识别模型的全量 `int64` 零饱和门禁与 α7 IV 实机锁框验真。
- **原生自定义 3D-LUT**：支持导入 `.cube`（`User1–User16`）与内置 `s709 / 709(800%)`，涵盖 Log 监看分流、MP4 内嵌 LUT、回放内嵌 LUT 与原厂「显示 LUT」开关对齐、PPLUT 烧录直出、自定义按键切换及 Base ISO 800 对齐（[LUT 导入与直出指南](features/custom-lut.md)）。
- **副厂镜头对焦协议解限**：默认解除 CP 对第三方 E 卡口镜头（`model_id >= 0xC000`）的协议回包改写与命令位图过滤（[离线回归验证](src/cp/tests/test_cp_lens_unfiltered.py)）。

---

## 快速上手（四步路线）

完整部署分为 **“机身端准备（推荐用 Android USB 工具箱）”** 与 **“电脑端离线封包（推荐用 AI 智能体按 [AGENTS.md](AGENTS.md) 辅助）”** 两部分：

1. **第一步｜先做本机备份**
   - **免拆机方案（推荐）**：用 **[Android USB-C OTG 工具箱](#刷入与维护android-usb-c-otg-工具箱)** 将 `cnflasha1`、`nflasha2` 等关键分区备份至相机 SD 卡并留存离线副本（请知悉：无 Multi 硬件时软件备份无法替代硬件救砖）。
   - **硬件级救砖备份（有硬件强烈推荐）**：具备 Multi 刷机线 + RP2040-Zero 启动桥的用户，优先按 [Erlla 固定版本](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) 备份完整 eMMC、`boot0`/`boot1` 与物理 CP NOR，并做双份 SHA-256 核验。
2. **第二步｜电脑端离线重建并封包 `BODYDATA.DAT`**
   - 从 Sony 官方下载 Ver. 6.02 原件，在电脑上用零依赖 `python patch/apply.py` 重建 `appFw.so`、`libmpr.so` 与 `CPAPP-B.BIN` 并核对 SHA-256（开发者也可从 `src/` 自行交叉编译）。
   - 借助 AI 智能体按 [AGENTS.md](AGENTS.md) 与 Erlla 文档封装完整 6.02 底包：选定包头版本（常规 **`6.03`** 或便于直退官方的 **`6.01`**），强制在 `dev/nflasha15` 创建并校验 **`data/lut -> /cert/lut`** 软链（**严禁改动机身校准与证书分区 `dev/nflasha12`**），按需决定是否加入可选开放 SSH，并用选定的 **私有（推荐）或公版 RSA-2048 证书**本地签名。
3. **第三步｜刷入校验器公钥 / 调整版本号**
   - 手机 USB-C 直连相机，在 **Android USB 工具箱** 中刷入第二步配对的 RSA-2048 `.pem` 公钥，必要时将机身显示版本号改为低于待刷包版本（如 `6.01`）后重启相机。（亦可全程在电脑端按 Erlla 文档完成。）
4. **第四步｜SD 卡一步刷入与冷启动验收**
   - 将本地校验通过的 `BODYDATA.DAT` 拷入备用 SD 卡根目录插槽 1，在相机菜单执行「设置 → 设置选项 → 版本 → 软件更新」。
   - 更新完成后务必**正常关机 → 断开所有外接供电与 USB → 拆装电池冷重启**（彻底断电复位 AP/CP 待机供电与共享运行态），再用备用卡验收扩展格式录制、Cine EI、创意外观+ 与 3D-LUT。

### 一键发给 AI 智能体的提示词（点击右上角复制）

用 **Codex、WorkBuddy 或 Antigravity** 打开本仓库后，直接复制下方提示词发给智能体；智能体会严格按 [AGENTS.md](AGENTS.md) 逐步核验，**任何写入前先列出范围等你确认**：

```text
请先完整阅读 README.md、AGENTS.md、CHANGELOG.md（以及 tools/a7iv_android_tool/README.md 和 Erlla 固定版本文档），按以下顺序分步协助我完成构建与部署，任何写入操作前都必须先列出改动范围等我确认：

1. 风险与方案确认：先向我说明风险并确认这是备用测试机；询问我机身端采用 Android USB-C OTG 工具箱（推荐）、Multi 硬件级备份 还是 纯电脑端 Erlla 流程（若无 Multi 硬件，先明确说明软件备份≠硬件级救砖并征得我同意）。
2. 备份与原件核验：确认我已完成关键分区备份与哈希核验后，指导我从官方 Ver. 6.02 提取原件，运行 python patch/apply.py 重建核心组件并逐项核对 SHA-256。
3. 选项确认与本地封包：由我选择包头版本（常规 6.03 或回官方 6.01）、私有（推荐）或公版 RSA-2048 签名证书，并主动询问是否通过 tools/build_optional_ssh.py 加入开放 SSH（默认纯净版）。封包时强制在 dev/nflasha15 创建并校验 data/lut -> /cert/lut 软链，严禁改动机身校准/证书分区 dev/nflasha12；完成后输出离线解包、验签与哈希终检报告，并给出配对的 .pem 公钥路径。
4. 上机准备与冷启动验收：指导我刷入校验器公钥与调整版本号，经 SD 卡一步更新 BODYDATA.DAT，更新后提醒我断电拆装电池冷重启并逐项验收。
```

---

## 刷入与维护：Android USB-C OTG 工具箱

内置原生 Android 应用 **[A7IV USB 工具箱（`v0.21`）](tools/a7iv_android_tool/README.md)** 无需手机 Root、无需相机进 Fastboot，一根可靠的双头 USB-C 数据线即可接管机身端准备：

- **获取与源码**：前往 **[GitHub Releases](https://github.com/xcsilent/a7iv-video-extensions/releases)** 直接下载预编译 APK，或在 **[tools/a7iv_android_tool/](tools/a7iv_android_tool/README.md)** 查看完整源码与 WSL 构建脚本（最新 `v0.21` 已完成 `cnflasha*` 分区说明、`/setting` 挂载预检及全链路安全加固）。
- **三大核心能力**：① **高速分区备份**（相机端 Worker 直写 SD 卡 `A7IV_BACKUP/` 并生成 `.sha256`）；② **更新器校验器刷入 / 一键还原**（差异窗口分片写入 + 读写双校验 + 遇错自动逆序回滚）；③ **固件版本号原子修改**（`/setting/updater/dat4`，首次自动留存 `dat4.orig`，方便升级或退回官方 6.02）。
- **连接防翻车要点**：相机电量 **≥ 50%**、USB 模式设为 **大容量存储（Mass Storage）**、直连不经无源 Hub；首次点「连接相机」会切换服务模式并**第二次弹出 USB 权限框**，点允许后再点一次「连接相机」即可握手。改动前务必先备份 `cnflasha1` 与 `nflasha2`。
- **签名模式安全边界**：**强烈推荐导入自有私有 RSA-2048 `.pem` 公钥**（保留完整密码学来源与完整性校验）；工具亦提供「免签 + 跨版本 4 点放行」，但该模式会关闭签名校验、允许刷入任意构造或损坏包，**仅限离线调试使用**。

> **设备节点说明**：Android 工具箱中的 `/dev/cnflasha1` 与相机 Linux/SSH 环境中的 `/dev/nflasha1` 指向**同一物理更新器分区（p1）**，仅因访问环境不同而命名有异。

---

## 配套后期工作站：SRAW Studio

<img src="assets/sraw-studio-icon.png" alt="SRAW Studio Icon" width="64" align="right" />

配合机内 **USB-C SSD 视频 sRAW（SRAW v3）** 录制，本仓库内置跨平台原生桌面工作站 **[SRAW Studio（`v0.11`，Rust + `wgpu` + `egui`）](tools/sraw_studio/README.md)**，免转码打通 DaVinci Resolve / Premiere / Lightroom / Gyroflow 闭环：

![SRAW Studio v0.11 实机运行界面：3504×2336 50p RDC6 实时回放、DirectML GPU AI 降噪 A/B 分屏对比、帧级 EXIF HUD、WinFsp CinemaDNG 挂载与 GPU 波形示波器](assets/sraw-studio-ui-demo.jpg)

> **外录硬件硬门槛**：机内录制 `.SRAW` 需使用 **exFAT 格式高速外接 SSD** 与 **USB 3.2 Gen 2（10 Gbps）短数据线**（切勿使用充电线或无源 Hub）；持续写入带宽需求随模式约 **490–933 MB/s**，具体档位与机身 USB 菜单前提见 [视频 sRAW 指南](features/sraw-video.md)。

- **全 GPU 零拷贝回放与 `v0.11` 广色域调色**：原生解码 12-bit `RDC6` / `RAW16`，内置 GPU 示波器、S-Gamut3 广色域管线、局部色调映射（Local Tone）、RAW 域高光削波重建（Highlight Recovery），以及「内置 709 / `.cube` / Adobe `.xmp`·`.dcp`」三选一互斥色彩管线。
- **免转码虚拟挂载（`srawfs`）与后台托盘**：支持 WinFsp / FUSE-T · macFUSE / libfuse2 一键挂载为 **CinemaDNG 1.4 序列 + `.WAV` + Gyroflow `.gcsv`**，`v0.11` 新增 Windows 系统托盘后台挂载。
- **降噪、无损裁切与实况图**：支持 GPU 时域 + 本地 ONNX SCUNet AI 混合降噪、零重编码头尾裁切，以及一键导出 Apple Live Photo / Android Motion Photo。
- **完整文档与开放规范**：**[功能详解与构建指南](tools/sraw_studio/README.md)** · **[SRAW v3 二进制规范](tools/sraw_studio/docs/SRAW_V3_SPEC.md)** · **[系统架构](tools/sraw_studio/docs/ARCHITECTURE.md)**

---

## 在线滤镜模型库：A7 IV Color & AF Lab

配合机内 **创意外观+（`.clk`）**、**自定义 3D-LUT（`.cube`）** 与 **自定义对焦识别模型（`.afm`）**，本项目提供可直接在线访问的 **[A7 IV Color & AF Lab](site/README.md)**（纯静态页面，转换全程在浏览器本地离线运行）：

- **创意外观+（`.clk`）精选滤镜库**：收录 **10 套作者转换的官方富士 F-Log2 胶片模拟**、**Hearts-Ace（`#m4`）166 套**与 **Erlla（M4 Color Lab）32 套**创意外观；拷入 **SD 卡 `/PRIVATE/SONY/PRO/CLK/`** 或 **CFA 卡（CFexpress Type A）`/SONY/PRO/CLK/`** 即可机内照片/视频通用加载。
- **1:1 配套视频 `.cube` LUT**：为滤镜库同步提供 17³ `S-Log3 / S-Gamut3.Cine → Rec.709` 视频监看与直出 LUT；拷入 **SD 卡 `/PRIVATE/SONY/PRO/LUT/`** 或 **CFA 卡 `/SONY/PRO/LUT/`** 即可在「管理用户 LUT」导入，打通静态照片 `.clk` 与 S-Log3 视频色彩统一。
- **浏览器本地双向转换器（Pyodide WebAssembly）**：无需安装 Python 或上传文件到服务器，在浏览器本地直接完成 **`.clk ⇄ .xmp / .dcp / .xml / .cube / .json / .bin`** 双向转换，并支持加载本地样张滑块实时预览。
- **自定义对焦识别模型库（`.afm` / `AFM1 v1`）**：提供 `AED2` / `BED` 双宿主模型目录、机内 Fn 融合菜单与取景器 HUD 交互预览，覆盖汽车/火车、飞机、昆虫及其他自定义方向；拷入 **SD 卡 `/PRIVATE/SONY/PRO/AF/`** 或 **CFA 卡 `/SONY/PRO/AF/`** 导入机身持久库即可使用。

| 导入类型 | SD 卡路径 | CFA 卡（CFexpress Type A）路径 | 备注 |
| --- | --- | --- | --- |
| **创意外观+（`.clk`）** | `/PRIVATE/SONY/PRO/CLK/` | `/SONY/PRO/CLK/` | 建议 ASCII 文件名；插件双卡槽均兼容扫描两条路径 |
| **自定义 3D-LUT（`.cube`）** | `/PRIVATE/SONY/PRO/LUT/` | `/SONY/PRO/LUT/` | 遵循索尼原厂卡槽路径规范，导入后持久化于机身 |
| **自定义对焦模型（`.afm`）** | `/PRIVATE/SONY/PRO/AF/` | `/SONY/PRO/AF/` | 单文件上限 1.5 MiB、机身持久库上限 16 套；双卡槽均自动扫描 |

> **创意外观+（`.clk`）格式兼容与致谢**：本项目的 `.clk` 插件与转换器采用不同的架构与实现；为便于社区滤镜互通，转换器结合公开仓库的色彩配方格式（`.json` / `.bin`）提供了兼容转换支持。感谢 **Hearts-Ace** 与 **Erlla** 公开分享色彩格式资料与丰富的社区滤镜。

---

## 离线复现、可选 SSH 与开发者参考

> **开发者直达入口**：**[核心代码实现原理与管线手册（docs/technical/，12 篇含 Mermaid 架构图）](docs/technical/README.md)** · **[AP/CP 主分支完整源码与仿真测试（src/）](src/README.md)** · **[AI 构建规程（AGENTS.md）](AGENTS.md)** · **[版本演进与哈希（CHANGELOG.md）](CHANGELOG.md)**

无需连接相机，仅凭 Python 3（零第三方依赖）与官方 **Ver. 6.02** 原件即可独立离线复现核心组件：

1. 从 [Sony 官方支持页](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505) 下载 ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT`（官方大小 `757,480,856` 字节）。
2. 按 [Erlla 6.02 原件提取说明](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) 提取 `appFw.so`、`CPAPP-B.BIN`，并从明文 `0700_part_image/dev/nflasha15` 只读提取 `lib/libmpr.so`。
3. 放入 `official-6.02/` 后在仓库根目录执行（脚本自动核对全部输入/输出 SHA-256）：

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

<details>
<summary><b>展开查看：官方 6.02 输入与目标输出 SHA-256 信任锚（自动核验基准）</b></summary>

> 注：下表哈希对应当前仓库 `patch/*.json` 的落盘差分；3.2K 100p、Cine EI、创意外观+、自定义对焦模型（`.afm`）及统一插件加载器（`liba7iv_loader.so`）对应的 `6.04` 差分清单将在封包同步后刷新。

**官方 6.02 输入原件**

| 官方 6.02 提取路径 | 输入 SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

**重建目标输出（当前落盘 `patch/*.json` 6 档扩展格式 + RAW6 桥接完整版）**

| 差分清单 | 输出组件 | 输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `0de401914d89f772c695b72c7d43a0d93c819050fbd19dfaa067018e4f8034b3` | `963` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `27de47c38d7c8b89cbf54168c25a568b3985d2542c01d9ac424b0e770dc7abe7` | `179` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `9a1a0e03906a6a3fe473959603146118177f0b9d0d18ee11c04a80ce959645db` | `1244` |

**配套机内视频 sRAW 插件（纯原创开源，运行 `patch/apply.py` 自动校验并输出，封包时放入 `dev/nflasha15/lib/`）**

| 组件（也可由 `src/raw_rec/build_raw_rec.py` 从源码编译） | 大小 | SHA-256 |
| --- | ---: | --- |
| [patch/raw-rec/librawrec.so](patch/raw-rec/librawrec.so)（常驻薄壳） | `71,472` B | `8ca8372b1b018123f9984a3a0d829f5c0f12435e3e42b9a6fc91f0fced49be50` |
| [patch/raw-rec/librawrec_core.so](patch/raw-rec/librawrec_core.so)（`RAW6` + exFAT 核心） | `146,664` B | `0bf9aa952f7e0ffc194b30fb7d03739fa1a06d037da52da8ff7d9fc4b732804d` |

</details>

<details>
<summary><b>展开查看：如何审阅 JSON 补丁分类（全分类，0 未归类项）</b></summary>

三份 JSON 差分均记录连续字节替换（`offset` 为文件偏移，`hex` 为新字节，`feature` 为功能分类）。各功能页补丁表按 **VA** 标出：`CPAPP-B.BIN` 按 `文件偏移 = VA - 0x108000` 换算，`appFw.so` / `libmpr.so` 按各自 ELF `PT_LOAD` 段换算。

- `hs58k`：5.8K 超采样（`0x0882`，`5760×3240` → 4K/HD 50p）目录挂载、全屏相位对焦与离中心坐标映射（`0x91238A`）、焦点图留白与长录防护。
- `recording-profiles`：扩展格式菜单（含 S35 4K 3:2 `0x0822`、3.5K S35 `0x0823` 及后续 3.2K 100p `0x5220`）、帧率/画质配置、照片/直接录像隔离与 CP 管线选档。
- `raw-recorder`：外接 USB-C SSD 视频 sRAW 插件桥接（`RawPluginBridge` @ `0x8F60F00`）、开机加载回退、Setup > USB 4 行菜单与 `RAW Rec` 互锁。
- `open-gate`：3.5K OG 3:2 几何、MP4/XML 封装、机内回放、全高焦点图、EVF 比例与后屏触摸跟踪框。
- `bad-pixels`：`0x5002` / `0x5220`（2×2 保相位）、`0x0882` 5.8K（1:1 裁剪）及 S35 3:2 模式静态坏点映射与校准缓存失效。
- `lut`：原生自定义 3D-LUT 菜单、HAITA、自定键解锁、`/usr/data/lut -> /cert/lut` 持久化、Base ISO 800 同步、CP 硬件驱动与尾帧排空保护。
- `lens-af`：副厂 E 卡口镜头型号过滤 4 字节绕过（`cp_Mount_IsModelIdFiltered` @ `0x997618`）。
- `shared-runtime`：扩展代码/数据段、CP 启动搬运装载与公用运行态框架。

</details>

<details>
<summary><b>展开查看：可选开放 SSH 补丁与维护脚本（仅限备用机受控内网）</b></summary>

默认构建为**无 SSH 纯净版**；备用机可按需通过 [patch/optional-ssh/](patch/optional-ssh/) 与 [tools/ssh_boot_hook.S](tools/ssh_boot_hook.S) 复用官方 6.02 内置 `/usr/sbin/sshd`（零硬编码密码/密钥）：

> **网络安全警示**：开启 SSH 后机身会在所连网络开放 `sshd`（`service` 账号具备高权限维护能力）。**请仅连接受控离线/家庭内网、严禁接入公共 Wi-Fi、务必设置高强度密码**，调试完毕建议刷回无 SSH 纯净版。

| 可选 SSH 差分清单 | 原厂 6.02 输入路径 | 目标输出 SHA-256 | 差分项数 |
| --- | --- | --- | ---: |
| [patch/optional-ssh/bootin.elf.json](patch/optional-ssh/bootin.elf.json) | `nflasha15/bin/bootin.elf` | `68a6a1c4555a50b3878ca5be85c7ddc02569fa3556ae271d15771ad177ddba0e` | `43` |
| [patch/optional-ssh/libnss_ssh.so.2.json](patch/optional-ssh/libnss_ssh.so.2.json) | `nflasha15/lib/libnss_ssh.so.2` | `0a6c8be0e1e01298a2ce174e828e70022a5d437b2c0276ed15301c3ce64d68c2` | `11` |

```sh
# 1. 本地生成补丁组件、自定密码 SHA-256 哈希与独立 ECDSA 主机密钥（交互输入，不落盘明文）
python tools/build_optional_ssh.py prepare --base "official-6.02" --out "xavc-optional-ssh"

# 2. 注入本地 dev/nflasha15 镜像并跑 e2fsck -fn 与 5 文件全量 SHA-256 回读校验
python tools/build_optional_ssh.py inject --nflasha15 "<path/to/nflasha15>" --ssh-dir "xavc-optional-ssh"
```

连网后可运行 [tools/ssh_maintain_version_sig.py](tools/ssh_maintain_version_sig.py) 修改更新器校验器公钥（`/dev/nflasha1`，即 Android 工具箱中的 `/dev/cnflasha1`）与机身版本号（`/setting/updater/dat4`），完整规程见 [AGENTS.md 第五节](AGENTS.md#五可选开放-ssh-后一键修改固件签名与版本号)：

```sh
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service inspect
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM> --dry-run
python tools/ssh_maintain_version_sig.py --host <CAMERA_IP> --user service apply --version 6.01 --public-key <YOUR_PUBLIC_PEM>
```

</details>

<details>
<summary><b>展开查看：仓库目录结构</b></summary>

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # 项目首页、模式选型与快速上手指南
├── AGENTS.md / AGENTS_EN.md       # AI 智能体辅助构建与安全上机规程
├── CHANGELOG.md / CHANGELOG_EN.md # 版本演进、组件哈希与验证状态
├── assets/                        # 实拍对比图与静态资源
├── features/                      # 扩展格式、5.8K/4K/OG/S35/sRAW/LUT/坏点指南（含 en/）
├── docs/technical/                # 面向开发者的核心代码实现原理与架构图（含 en/）
├── site/                          # A7 IV Color Lab 纯静态 GitHub Pages 滤镜库与 .clk 转换器
├── src/                           # 稳定主分支核心源码（AP/CP、构建脚本、离线回归测试）
├── tools/                         # SRAW Studio（sraw_studio/）、Android 工具箱（a7iv_android_tool/）、SSH 与维护脚本
└── patch/                         # 零依赖重建脚本 apply.py、主线全分类 JSON 差分及 optional-ssh/ 补丁
```

</details>

---

## 常见问题（FAQ）

- **Android 工具箱和电脑各自负责什么？没有安卓手机能用吗？**
  **电脑**负责从官方 6.02 离线重建核心组件并封装 `BODYDATA.DAT`；**Android 工具箱**负责机身端分区备份、刷入公钥与修改版本号。没有安卓手机也可全程在电脑端按 Erlla 文档完成机身端步骤。
- **「扩展格式」菜单在哪里？为什么看不到 5.8K、S35 4K 3:2 或 3.2K 100p？**
  拨盘切至「电影（Movie）」，在「图像质量 → 文件格式」同级即可看到「扩展格式」，也可经 Main1 瓷贴、Fn 菜单或自定义键（Screen 212）快速切换。**`5.8K>4K 1.2x`、`5.8K>HD 1.2x`、`S35 4K 3:2` 与 `3.2K 100p` 均需先将机身切换为 PAL 制式**。任选原厂格式即可退出；切到照片/直接录像/S&Q 时自动隔离关闭。
- **自定义 `.cube` LUT、`.clk` 创意外观+ 与 `.afm` 对焦模型在 SD 卡 / CFA 卡分别放哪里？换卡或拆电池会丢吗？**
  `.cube` 视频 LUT 放 **SD 卡 `/PRIVATE/SONY/PRO/LUT/`** 或 **CFA 卡（CFexpress Type A）`/SONY/PRO/LUT/`**，导入 `User1–User16` 后持久化于机身（需封包时按 [AGENTS.md](AGENTS.md) 建立 `/usr/data/lut -> /cert/lut` 软链）。`.clk` 创意外观+ 放 **SD 卡 `/PRIVATE/SONY/PRO/CLK/`** 或 **CFA 卡 `/SONY/PRO/CLK/`**（建议 ASCII 文件名，双卡槽均自动扫描）。`.afm` 对焦模型放 **SD 卡 `/PRIVATE/SONY/PRO/AF/`** 或 **CFA 卡 `/SONY/PRO/AF/`**，导入机身持久库（上限 16 套）后拔卡与断电冷重启均自动保留恢复。三类资源均可在 **[A7 IV Color & AF Lab](site/README.md)** 浏览或转换。
- **自定义对焦模型（`.afm`）会影响原厂人/动物/鸟类识别吗？**
  不会。导入后的 `.afm` 模型直接融合到原厂「脸/眼摄体检测」列表与 Fn / 自定义键中，与原厂人、动物、鸟类并列自由切换；支持 `AED2`（四文件双字典）与 `BED`（双文件轻量）双宿主共存与无撕裂热重载，切回原厂选项即刻恢复原生字典。
- **Cine EI 调整曝光指数（EI）会影响录制 MP4 的噪点或动态范围吗？**
  不会。Cine EI / Cine EI Quick 将物理录制锁定在 `800 / 3200` 双原生基础 ISO，EI 变化仅通过硬件 `VFX MLUT EIGAIN` 在 `< 1 ms` 内补偿实时监看亮度，不改变录制 MP4 的传感器物理增益与宽容度，退出或回放时自动恢复 `1.0×` 中性状态。
- **以后如何升级自定义包或退回 Sony 官方 6.02？**
  推荐用 **Android 工具箱** 一键将版本号改为 `6.01`（回官方时同步一键还原 `cnflasha1` 原始校验器），重启后即可经 SD 卡直接安装新包或官方 6.02；若为无 SSH 纯净版且打包时包头版本已设为 `6.01` 并保留原厂校验器，也可直接菜单安装官方 6.02。
- **3.5K Open Gate 与 S35 4K 3:2 有什么区别？剪辑软件能直接识别吗？**
  两者均输出标准 10-bit HEVC MP4 与同步 `<VideoLayout>` 的原厂 `M01.XML`，DaVinci Resolve / Premiere / FCPX 均可直接按 3:2 识别。`3.5K Open Gate` 为全画幅 3:2 读出（`11.55 ms`，可经「APS-C S35 拍摄」一键切至 `1.50×` `0x0823`，`15.40 ms`）；`S35 4K 3:2`（`0x0822`）则是 `1.395×` 超采样真 4K 横向输出 `3840×2560` PAL 50p（`16.57 ms`）。
- **视频 `.SRAW` 进剪辑软件需要转码占双倍硬盘吗？**
  不需要。使用内置 **[SRAW Studio](tools/sraw_studio/README.md)**（`srawfs`）即可一键将 `.SRAW` 挂载为虚拟盘，直接把标准 **CinemaDNG 1.4 序列 + `.WAV` + Gyroflow `.gcsv`** 拖入剪辑软件或 Lightroom。

---

## 安全须知与免责声明

1. **禁止工作机使用**：本项目为非营利独立研究项目，按现状提供。刷写第三方固件可能导致循环重启、永久无法开机（变砖）、校准数据丢失、拍摄中断或素材损坏；即使持有备份亦不能保证救回。在适用法律允许的范围内，刷写和使用产生的一切设备损坏、维修费用、素材丢失与误工后果由使用者自行承担。
2. **先确认恢复能力再刷机**：仅在自有设备或经所有者明确同意的备用机上操作。不同机身校准数据互不通用，切勿混用他人备份。写入全量包涉及多个分区及 CP NOR / eMMC 同步，**全程务必保证原厂满电电池供电稳定**；若进度停滞或异常，先保留屏幕提示与日志，切勿反复强刷或贸然拔电拔卡。[Sony 官方 6.02 更新注意事项](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **第三方与防冒名声明**：A7 IV Video Extensions 是独立的社区研究项目；Sony、α、XAVC 等名称仅用于说明适配机型与录制规格。本项目公开补丁、源码与文档，**不授权也不为任何收费代刷、远程恢复或第三方保修承诺提供担保**；付款或交付设备前请务必核实对方身份。

---

## 鸣谢

感谢以下上游项目作者与贡献者公开研究成果（Android 工具箱的 USB OTG 通信协议、Senser/Jiritsu 握手及校验器补丁逻辑亦参考自 Erlla 与 ArcaneLantern 仓库）：

| 项目 | 参考内容 |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | 固件解包、FAT 处理、更新包封装、校验器 patch、官方 6.02 校验资料、USB OTG/握手与机内 USB 菜单参考；感谢公开 M4 Color Lab 色彩格式与 32 套社区风格（本项目 `.clk` 采用不同架构实现，支持格式兼容转换）。[上游许可](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
| [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware) | 感谢公开色彩格式资料与 `#m4` 系列 166 套社区创意外观风格（本项目 `.clk` 采用不同架构实现，支持格式兼容转换）。 |
| [ArcaneLantern/a7iv-open-gate-test](https://github.com/ArcaneLantern/a7iv-open-gate-test/tree/2f2a02190808797a01b31a27d5eb17cfea3d4820) | α7 IV 23.98p / 25p Open Gate 实验、非标准画幅封装、理论读出时间对照及校验器逻辑参考。[上游许可](https://github.com/ArcaneLantern/a7iv-open-gate-test/blob/2f2a02190808797a01b31a27d5eb17cfea3d4820/LICENSE) |
| [YuuLuo/a7c2-camera-tools](https://github.com/YuuLuo/a7c2-camera-tools) | 免 Fastboot 安装方案的研究与实现思路。 |
| [DavidBuchanan314/ILCE-7M4-RE](https://github.com/DavidBuchanan314/ILCE-7M4-RE) | 串行启动、RP2040 桥、Fastboot payload 与 eMMC 访问。 |
| [DavidBuchanan314/fwtool.py](https://github.com/DavidBuchanan314/fwtool.py) 与 [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py) | 固件容器格式与解包方法。 |
| [ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) | 索尼相机协议与固件研究。 |
| [q19032/Sony-firmware-unpacker](https://github.com/q19032/Sony-firmware-unpacker) | 固件解密与密钥推导研究。 |
| [DavidBuchanan314/Sony-ILCE-7M4-Linux](https://github.com/DavidBuchanan314/Sony-ILCE-7M4-Linux) | 平台 Linux 参考源码。 |
| [Sony ILCE-7M4 开源代码与 Linux 内核贡献者](https://oss.sony.net/Products/Linux/DI/ILCE-7M4_Ver600.html) | Sony 发布的 ILCE-7M4 Ver.6.00 内核源码（处理器通信、DMA 与内存映射参考）。 |

---

## 开源协议

本仓库中的源代码、重建脚本、JSON 补丁清单与文档采用 **[Apache License 2.0](LICENSE)** 开源发布。本协议不授予使用项目或贡献者名义进行商业背书的权利，亦不涵盖 Sony 官方固件原件（相关版权归原权利人所有）。各子工具依赖的第三方开源组件许可详见对应子目录文档。

---

## 赞助开发 / 请我喝杯咖啡

本项目的所有逆向成果、补丁清单、源码、SRAW Studio、Android 工具箱、A7 IV Color & AF Lab 与构建文档均**完全免费开源**。如果你喜欢 **A7 IV Video Extensions**，或者这些扩展功能（5.8K 超采样、全画幅 4K60、3.5K Open Gate、S35 4K 3:2、3.2K 100p、双原生 ISO Cine EI、创意外观+、自定义对焦模型 `.afm` 与在线滤镜模型库、外接 SSD 视频 sRAW 与 SRAW Studio、原生自定义 3D-LUT、副厂镜头解限及安卓 USB 工具箱）在你的创作或折腾中帮到了你，欢迎请作者喝杯咖啡，支持后续的真机测试、固件逆向与持续维护。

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
