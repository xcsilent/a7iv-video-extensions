# A7 IV Video Extensions

简体中文 | [English](README_EN.md)

> [!WARNING]
> **禁止在工作机上刷入本固件。** 凡承担商业拍摄、客户交付、直播或任何不可中断任务的机身，请勿安装。仅在能够接受永久损坏的备用测试机上使用。刷写实验性固件存在循环重启、无法开机（变砖）、录像中断或素材丢失风险，详读文末[安全须知与免责声明](#安全须知与免责声明)。

面向 **Sony α7 IV（ILCE-7M4，基于官方固件 Ver. 6.02）** 的视频功能扩展项目，提供三档扩展录制格式、3:2 Open Gate、扩展格式坏点校正与原生自定义 3D-LUT。

**公开版统一采用基于官方 6.02 补丁后的全量 SD 刷机包（一步刷入 CP 与 AP，不含 SSH 也不采用 CP 单刷分步部署）。** 配合 Releases 或发布渠道提供「**常规 6.03**」与「**回官方 6.01**」两份完整 `BODYDATA.DAT` 及其签名文件（`.sig` 与公钥）；本仓库同时公开全部字节级 JSON 差分、纯 Python 重建脚本与[核心代码实现原理文档](docs/technical/README.md)，供社区离线核验、审阅或自行构建全量包。

---

## 核心功能一览

| 功能 | 拍摄体验与成片变化 | 摄影上手与补丁细节 |
| --- | --- | --- |
| **扩展格式菜单** | 电影模式新增独立「扩展格式」菜单，记住选择并支持冷开机恢复；切回原厂格式自动退出，照片 / S&Q 模式自动隐藏 | [选档、切换与开机恢复](features/extended-format.md) |
| **XAVC HS 4K Full** | 经 `0x5002` 路径录制 **3840×2160（16:9，HEVC）**，支持 PAL 50p / NTSC 59.94p，可配合 S-Log3 与自定义 LUT | [4K 录制与实测边界](features/4k-full.md) |
| **XAVC HS 3.5K OG** | **3456×2304（3:2，HEVC）** Open Gate 主录，支持 3:2 后屏/目镜取景、机内 3:2 满屏回放、XML 同步、65×31 全高焦点图与后屏触摸跟踪框 | [Open Gate 拍摄、构图与回放](features/open-gate.md) |
| **XAVC S 3.5K HD** | 由 3.5K 路径缩放输出 **1920×1080（16:9，H.264）** 50p / 59.94p，三档记录设置开箱即用 | [HD 直出录制](features/3k5-hd.md) |
| **扩展格式坏点校正** | 自动将本机出厂与用户校准表映射到左右分路窗口，消除暗部固定亮点（无需手动设置） | [暗场实测与坏点映射](features/bad-pixels.md) |
| **原生自定义 3D-LUT** | 支持导入 `.cube`（User1–User16）与内置 s709 / 709(800%)，涵盖 Log 监看分流、MP4 内嵌 LUT、PPLUT 烘焙直出、Base ISO 800 对齐与开机自动恢复 | [LUT 导入、监看与直出指南](features/custom-lut.md) |

> 想深入了解 AP/CP 协议与零 UXC 菜单注入、`0x5002` SplitEE 管线（含呼吸效应补偿 L2 矩形重配）、3:2 Open Gate 六环全链路、坏点重投影、硬件 17³ VFX MLUT（含 124 B 网格 DMA 与尾帧 `a9` 排空）以及照片/直接录像状态机隔离的代码实现细节，请阅读 **[核心代码实现原理与技术架构（docs/technical/）](docs/technical/README.md)**：
> [AP/CP 协议与模式隔离](docs/technical/ap-cp-protocol-and-menu.md) · [CP SplitEE 与坏点重投影](docs/technical/cp-splitee-pipeline.md) · [3.5K Open Gate 六环全链路](docs/technical/open-gate-3k5.md) · [VFX MLUT 硬件 3D-LUT](docs/technical/vfx-mlut-3d-lut.md)

### 理论传感器读出时间对照

下图按传感器有效行数和行时计算各录制模式的理论读出时间（尚未经独立实测）。以 59.94p 为例，原生 S35 4K 约为 12.99 ms，本项目的 4K Full、3.5K OG 和 3.5K HD 均约为 11.55 ms。图中下半部分 4K / 5.7K Open Gate 数据来自 ArcaneLantern 项目供对照。

![Sony α7 IV 原生与扩展录制模式的理论读出时间对照表](./assets/a7iv-recording-mode-readout-times.jpg)

### 仓库目录结构

```text
a7iv-video-extensions/
├── README.md / README_EN.md       # 项目首页、离线重建与部署总览
├── AGENTS.md / AGENTS_EN.md       # AI Agent 安全上机部署规程
├── CHANGELOG.md / CHANGELOG_EN.md # 版本说明、包哈希与验证状态
├── assets/                        # 图表与静态资源
├── features/                      # 面向摄影师的功能上手指南（含 en/ 英文版）
├── docs/technical/                # 面向开发者的核心代码实现原理与过程架构图（含 en/ 英文版）
├── src/                           # 稳定主分支核心源码（AP / CP C 与汇编、构建脚本、离线回归测试）
└── patch/                         # 零依赖重建脚本 apply.py 与全分类 JSON 差分
```

---

## 首次安装的两种全量 SD 包选择（当前版本：6.03）

每次正式发布在 Releases / 发布渠道提供**两份功能载荷完全一致的完整 SD 刷机包**（均沿用官方 6.02 的启动、认证与更新器，不集成 SSH），供首次安装二选一：

| 发布变体 | 安装后显示版本 | 文件大小 | 适用场景 |
| --- | --- | ---: | --- |
| **常规版（6.03）** | `6.03` | 757,480,856 B | 长期体验当前扩展功能；需要后续继续更新时再按当期说明升级 |
| **回官方版（6.01）** | `6.01` | 757,480,856 B | 体验与 6.03 完全相同的全部扩展功能，但机身版本号低于官方 6.02 且已恢复原厂校验器，**可直接从相机菜单安装 Sony 官方 6.02 退回原厂**（需机身仍能进入更新菜单；回官方链路待备用机实测封验） |

> 完整包 SHA-256、分离签名（`BODYDATA.DAT.sig`）校验和、公钥指纹与实测状态均记录在 [版本说明（CHANGELOG）](CHANGELOG.md)。

---

## 在备用测试机上部署（全量 SD 包一步刷入）

推荐使用 **Codex、WorkBuddy 或 Antigravity** 打开本仓库，直接将以下提示发给智能体，由智能体按 [AGENTS.md](AGENTS.md) 逐步核验并指导操作。**所有机身实操与设备写入均由使用者本人确认并手动执行。**

> 请先完整阅读 `README.md`、`AGENTS.md`、`CHANGELOG.md` 以及 Erlla 固定版本的备份、固件构建与校验器 patch 文档。先向我说明风险、确认这是备用测试机，并询问我是否具备 Multi 刷机硬件（若无硬件，请明确说明风险并征得我同意后再继续）。然后协助我完成本机分区备份与双份哈希核验，让我选择「常规 6.03」或「回官方 6.01」全量 SD 包（并说明下载校验或基于官方 6.02 离线重建），说明公版证书与私有签名证书的区别并由我选定，再依次指导完成校验器 patch、全量 `BODYDATA.DAT` 验签与哈希核对，最后一步刷入全量 SD 包并按流程冷启动测试。任何写入操作前都必须先列出改动范围等我确认。

### 核心部署四步总览

1. **先备份再动机身**：优先使用 Multi 接口刷机线 + RP2040-Zero 启动桥 + Fastboot 备份完整 eMMC、boot0、boot1、分区表及物理 CP NOR，并做离线副本哈希对照；无 Multi 硬件时，经风险告知与明确同意后按 Erlla 文档完成当前条件下可获取的分区备份。[Agent 操作规程](AGENTS.md)
2. **准备并核验全量 `BODYDATA.DAT`**：
   - **直接核验发布包**：从发布渠道取得 `BODYDATA.DAT`、`BODYDATA.DAT.sig` 与 `A7M4_updater_public.pem`，核对 SHA-256 与 OpenSSL 分离签名（与 [CHANGELOG.md](CHANGELOG.md) 一致）。
   - **或自行离线构建全量包**：按下方[在电脑上离线核验与重建组件](#在电脑上离线核验与重建组件)从官方 6.02 生成三份组件，再参照 [Erlla 固定版本](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) 说明将其打包回完整 SD 更新包并核验分区校验和与签名。
3. **选定签名证书并完成校验器 patch**：自签全量包要求机身更新器信任对应公钥。由智能体说明**公版证书**与**私有签名证书**差异并由用户选定后，作为独立步骤完成更新器 patch。
4. **一步刷入并冷启动验收**：将校验无误的全量 `BODYDATA.DAT` 拷入 SD 卡根目录，通过相机菜单「设置 → 设置选项 → 版本 → 软件更新」一步刷入（同时更新 CP 固件与 `/usr/lib` 两份 AP 库）。更新结束后**正常关机、断开所有外接供电、拆装电池冷重启**，再用备用卡测试取景、短录、停录、回放及电脑解码。

---

## 在电脑上离线核验与重建组件（无需连接相机）

任何读者都可以仅凭 Python 3（零第三方依赖）与官方 **Ver. 6.02** 原件在电脑上独立复现本次发布的三个核心组件，逐字节核对哈希以确认补丁内容公开透明：

1. 从 [Sony 官方支持页](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505) 下载 ILCE-7M4 **Ver. 6.02** `BODYDATA.DAT`（官方大小 `757,480,856` 字节）。
2. 参照 [Erlla 6.02 原件提取说明](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/methods/03-fl2-fl3/README.md) 中的 `decode` 与 `extract-target` 离线提取 `appFw.so` 和 `CPAPP-B.BIN`。
3. 从同一明文镜像的 `0700_part_image/dev/nflasha15` 分区以只读方式提取 `lib/libmpr.so`（可用 7-Zip、Linux `debugfs` 或 Python `dissect.extfs`）。将三个原件放入同一目录（或保留下表子路径）并核对输入 SHA-256：

| 官方 6.02 提取路径 | 输入 SHA-256 |
| --- | --- |
| `nflasha15/lib/appFw.so` | `1e1b9202eaa69198f20df03dbfdab2f103b206cc4ebcd2e7bd817e6a710018a2` |
| `nflasha15/lib/libmpr.so` | `1a7a8007828810f948eb4fb95b9a269176355553a69977f6d8f2ae59516f5532` |
| `nflasha8/CPAPP-B.BIN` | `7b9b137d696e5972d20db7f9119076172ed8e0730805d7f0b4c31b87689e2c2b` |

在仓库根目录执行（`--out` 须为不存在的新目录）：

```sh
python patch/apply.py --base "official-6.02" --out "xavc-patched-components"
```

脚本会校验输入原件、按偏移应用差分并校验全部输出哈希。通过后输出如下三份文件（当前对应 **`v6.03-beta2`**）：

| 差分清单 | 输出组件 | 输出 SHA-256 |
| --- | --- | --- |
| [patch/appFw.so.json](patch/appFw.so.json) | `appFw.so` | `e7565081344ea1dfe4928bbda8d13f26114363b99c68e54a54fa3a50ca87dca2` |
| [patch/libmpr.so.json](patch/libmpr.so.json) | `libmpr.so` | `9d59305aaae7dfb3b741f12abf562890e9081c82f5cbd938318110fdf6fa2dc3` |
| [patch/CPAPP-B.BIN.json](patch/CPAPP-B.BIN.json) | `CPAPP-B.BIN` | `a9431ae69b98137afbb41ef093c16783433edaba8b0b884ca3c1a9c74a75c437` |

### 独立核验发布包分离签名（OpenSSL）

```sh
openssl dgst -sha256 -verify A7M4_updater_public.pem -signature BODYDATA.DAT.sig BODYDATA.DAT
```

> 预期输出 `Verified OK`。请同时对照 [CHANGELOG.md](CHANGELOG.md) 核实公钥 PEM 文件与 `BODYDATA.DAT` 自身的 SHA-256。

### 如何审阅 JSON 补丁位置

三份 JSON 差分中的每一项均记录一段连续字节替换（`offset` 为相对原文件起始的十六进制偏移，`hex` 为新字节，`feature` 为功能分类），**已全部分类，无未归类项**：

- `recording-profiles`：三档扩展格式菜单、帧率/画质配置、AP→CP 标记传递与 CP 管线选档。
- `open-gate`：3.5K OG 3:2 几何、MP4/XML 封装、机内回放、全高焦点图、目镜比例与后屏触摸跟踪框。
- `bad-pixels`：`0x5002` SplitEE 左右窗口静态坏点映射与校准缓存失效。
- `lut`：原生自定义 3D-LUT 菜单、HAITA、`/setting/lut` 存储、S-Log3 Base ISO 800 同步、CP 硬件驱动与 124 B 采样网格配置。
- `shared-runtime`：扩展代码/数据段、CP 启动搬运装载与公用运行态框架。

各功能页中的补丁表均以 **VA（虚拟地址）** 标出关键位置：`CPAPP-B.BIN` 按 `文件偏移 = VA - 0x108000` 换算，`appFw.so` / `libmpr.so` 按各自 ELF `PT_LOAD` 段换算。

---

## 常见使用问题（FAQ）

- **「扩展格式」菜单在哪里？怎么退回原厂格式？**
  将模式拨盘拨到「电影（Movie）」，在拍摄菜单的「图像质量 → 文件格式」同级即可看到「扩展格式」。任选原厂「文件格式」（如 XAVC S 4K / XAVC HS 4K）即可退出扩展格式；切到照片或 S&Q 模式时扩展菜单会自动隐藏，切回电影模式自动恢复。
- **自定义 `.cube` 文件要放在 SD 卡哪里？支持什么尺寸？**
  放在 SD 卡的 `/PRIVATE/SONY/PRO/LUT/` 目录，通过机身菜单「管理用户 LUT」导入至 `User1–User16`（导入后会持久化保存于机身 `/setting/lut`，换卡或关机重启不会丢失）。支持标准 17³ / 33³ `.cube` 文件，机身会自动转为内部 17³ 硬件表。
- **安装了 6.03 常规包或 6.01 回官方包后，如何装回 Sony 官方 6.02？**
  全量 SD 包会写回原厂更新校验器：若装的是 **6.01 回官方版**，因机身显示版本低于官方 6.02，只需将 Sony 官方 6.02 `BODYDATA.DAT` 拷入 SD 卡根目录即可通过相机菜单升级回原厂（请以备用机实测结论为准）；若装的是 **6.03 常规版**，因版本号高于 6.02，无法直接经原厂菜单降级，需重新通过更新器 patch 或 Fastboot 恢复备份。
- **3.5K Open Gate 的 3456×2304 素材剪辑软件能直接打开吗？**
  主文件为标准 10-bit HEVC（H.265）MP4，附带原厂 `M01.XML`（`<VideoLayout>` 已同步为 `3456×2304 3:2`），DaVinci Resolve、Premiere Pro、Final Cut Pro 等均按 3:2 画幅直接识别，可在时间线中自由裁切为 16:9 横屏或 9:16 竖屏。
- **当前还有哪些已知限制？**
  ① 4K Full 相对原厂全画幅 4K30 的水平视角差、59.94p 独立曝光帧率与长时间连录稳定性仍在量化中；② 3.5K OG 的代理文件画面比例及停录后自动切回后屏待实拍复核；③ PPLUT `S-Gamut3` 用户槽的色域映射已离线验证，实拍色块对照待完成。

---

## 安全须知与免责声明

1. **禁止工作机使用**：本项目为非营利独立研究项目，按现状提供。刷写第三方固件可能导致循环重启、永久无法开机（变砖）、校准数据丢失、拍摄中断或素材损坏；即使持有备份亦不能保证救回。在适用法律允许的范围内，刷写和使用产生的一切设备损坏、维修费用、素材丢失与误工后果由使用者自行承担。
2. **先确认恢复能力再刷机**：仅在自有设备或经所有者明确同意的备用机上操作。不同机身校准数据互不通用，切勿混用他人备份。写入全量包涉及多个分区及 CP NOR / eMMC 同步，**全程务必保证原厂满电电池供电稳定**；若进度停滞或异常，先保留屏幕提示与日志，切勿反复强刷或贸然拔电拔卡。[Sony 官方 6.02 更新注意事项](https://www.sony.com/electronics/support/e-mount-body-ilce-7-series/ilce-7m4/software/00280505)
3. **第三方与防冒名声明**：A7 IV Video Extensions 是独立的社区研究项目；Sony、α、XAVC 等名称仅用于说明适配机型与录制规格。本项目公开补丁与文档，**不授权也不为任何收费代刷、远程恢复或第三方保修承诺提供担保**；付款或交付设备前请务必核实对方身份。

---

## 鸣谢

感谢以下项目的作者与贡献者公开研究成果，为本项目提供重要参考：

| 项目 | 参考内容 |
| --- | --- |
| [Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware/tree/79c3663b1ac4fda98047c2c4f5769b9d60d25920) | 固件解包、FAT 处理、全量/自定义更新包封装工具、校验器 patch 与官方 6.02 校验资料。[上游许可](https://github.com/Erlla/sony-a7m4-custom-firmware/blob/79c3663b1ac4fda98047c2c4f5769b9d60d25920/LICENSE) |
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

本仓库中的重建脚本、JSON 补丁清单与文档采用 **[Apache License 2.0](LICENSE)** 开源发布。本协议不授予使用项目或贡献者名义进行商业背书的权利，亦不涵盖 Sony 官方固件原件（相关版权归原权利人所有）。
