# 主分支核心源码（`main` · 6 档扩展格式 + 视频 sRAW + Custom LUT）

简体中文 | [English](README_EN.md) | [返回首页](../README.md) | [技术原理手册](../docs/technical/README.md)

本目录公开 **A7 IV Video Extensions** 稳定主分支（`main`）的完整 **共享 ABI、AP 固件补丁、CP 固件补丁、机内 USB-C SSD 视频 RAW 录制插件（`raw_rec`）** 源码、构建脚本与离线回归测试用例，供社区审阅、复现与二次研究。

> **说明 / Scope**：本目录涵盖全部 6 档扩展格式（`5.8K>4K 1.2x`、`5.8K>HD 1.2x`、`3.5K>4K FF`、`3.5K OG`、`3.5K>HD FF`、`S35 4K 3:2`）、全扩展格式坏点重投影、EVF 3:2 焦点图/跟踪框修复、原生 17³ VFX MLUT、副厂镜头型号过滤 4 字节绕过、以及外接 USB-C SSD `RAW6`（SRAW v3）机内录制插件，**不包含任何 Sony 官方固件原件**。

---

## 目录与文件职责

### 1. 共享 ABI 契约（`src/abi/`）

| 文件 | 职责说明 |
| --- | --- |
| [wire_format_abi.h](abi/wire_format_abi.h) / [abi_constants.py](abi/abi_constants.py) | AP ↔ CP `0x4000` 扩展格式令牌（`0xA6..0xAB`）、协议 ABI 138 与 `libmpr` 共享常量单一真源 |
| [lut_uipc_abi.h](abi/lut_uipc_abi.h) | `'LUT1'` 56 B UIPC 帧与 DMM `0x62A` 协议头 |
| [raw_bridge_abi.h](abi/raw_bridge_abi.h) | `appFw.so` ↔ `librawrec.so` 跨模块桥接 ABI（`0x8F60F00`） |
| [cp_diag_abi.h](abi/cp_diag_abi.h) | CP 64 B 诊断区布局定义 |

### 2. AP 侧源码（`src/ap/`，Linux / AArch64，`appFw.so` + `libmpr.so`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [ext_menu/ap_ext_menu.c](ap/ext_menu/ap_ext_menu.c) | 零 UXC 6 档「扩展格式」菜单（`menu 1567`）、Main1 瓷贴、Screen 749 / Screen 212 合并列表、Setup > USB 4 行菜单与 `RAW Rec` 互锁、照片/直接录像隔离、`0x4000` 令牌（`0xA6..0xAB`）与 `/dev/mem` 运行期 `AV-CAM.BIN` 幂等热补丁 |
| [lut/ap_lut_uipc.c](ap/lut/ap_lut_uipc.c) | `'LUT1'` 56 B UIPC 发送器、DMM `0x62A` 传递、S-Log3 Base ISO 800（`0x4029`）与 PPLUT 开机重放 |
| [open_gate/](ap/open_gate/) | `3.5K OG` 与 `S35 4K 3:2` 的 `libmpr.so` 与 `AV-CAM.BIN` 补丁偏移表（JSON） |
| [build_ap.py](ap/build_ap.py) | 交叉编译并基于官方 6.02 基线生成 `appFw.so`（默认开启 `--raw-plugin`，公开补丁使用 `--lut-storage cert-link`）与 `libmpr.so` |
| [tests/](ap/tests/) | AP Unicorn 与双 ASLR QEMU 离线回归套件（`test_ap.py`、`test_ap_ext_menu.py`、`test_ap_hs58k.py`、`test_ap_open_gate_35k.py`） |

### 3. CP 侧源码（`src/cp/`，RTOS / ARM Thumb-2，`CPAPP-B.BIN`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [boot/cp_boot.S](cp/boot/cp_boot.S) / [boot/cp_mem_utils.h](cp/boot/cp_mem_utils.h) | CP 启动搬运器（装载 `.text` 跳板区与 `.stream` 常驻区）与无依赖内存工具 |
| [splitee/cp_splitee.c](cp/splitee/cp_splitee.c) / [cp_pipeline.c](cp/splitee/cp_pipeline.c) / [cp_ddx.c](cp/splitee/cp_ddx.c) / [cp_hooks.S](cp/splitee/cp_hooks.S) | `0x5002` / `0x0882` / `0x0822` SplitEE 双路管线、呼吸效应补偿 L2 重配、3.5K OG 与 S35 4K 3:2 几何/EVF 3:2 自动布局/ZPD 焦点图/跟踪框及全格式静态坏点重投影（DDX） |
| [hs58k/cp_hs58k_catalog.c](cp/hs58k/cp_hs58k_catalog.c) / [cp_hs58k_hooks.S](cp/hs58k/cp_hs58k_hooks.S) | 32 项私有前端目录（Row 30 = `0x0882` 5.8K 1.2x；Row 31 = `0x0822` S35 4K 3:2）、ZafSgcTable、PDAF 偏移校正与 SLVS-EC ESD 兜底 |
| [vfx_mlut/cp_vfx_mlut.c](cp/vfx_mlut/cp_vfx_mlut.c) / [cp_vfx_mlut_hooks.S](cp/vfx_mlut/cp_vfx_mlut_hooks.S) | 原生 17³ VFX MLUT 硬件驱动、124 B 网格 DMA、VSYNC 路由与 S-Log3 尾帧排空保护 |
| [profiles/cp_profiles.S](cp/profiles/cp_profiles.S) | `0x4000` 跨核令牌截获与模式切换同步汇编桥接 |
| [build_cp.py](cp/build_cp.py) | 交叉编译并基于官方 6.02 `CPAPP-B.BIN` 生成目标固件（默认全量必编 6 档扩展格式 + Custom LUT + 副厂镜头过滤 4 字节绕过） |
| [tests/](cp/tests/) | CP ARM Thumb-2 Unicorn 离线回归套件（`test_cp.py`、`test_cp_ddx.py`、`test_cp_hs58k_full.py`、`test_cp_lens_unfiltered.py` 等） |

### 4. 机内视频 RAW 录制子系统（`src/raw_rec/`，AArch64 插件 + 主机工具）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [build_raw_rec.py](raw_rec/build_raw_rec.py) | 交叉编译 `librawrec.so`（常驻薄壳）与 `librawrec_core.so`（可热重载核心，默认 USB-C SSD exFAT 后端与 `RAW6` 压缩拜耳） |
| [include/](raw_rec/include/) / [src/](raw_rec/src/) | `RawPluginBridge` UI/REC 接管、CP DDR→AP DMM 零拷贝采集、4 MiB 环形缓冲、用户态 `O_DIRECT` exFAT 引擎、伴随 BWF `.WAV` 同步与逐帧陀螺仪/EXIF 打包 |
| [host/decode_sraw.py](raw_rec/host/decode_sraw.py) / [host/raw_rec_ctl.py](raw_rec/host/raw_rec_ctl.py) | SRAW v3 命令行解码/DNG+GCSV 导出工具与控制脚本 |
| [tests/test_raw_rec_offline.py](raw_rec/tests/test_raw_rec_offline.py) | SRAW v3 P0/P1/P2、断电恢复、DNG EXIF、Gyroflow GCSV、exFAT 与 USB SSD 状态机离线回归 |

---

## 构建依赖与复现说明

- 若仅需基于官方 6.02 复现 `appFw.so`、`libmpr.so` 与 `CPAPP-B.BIN`，推荐使用零第三方依赖的 [patch/apply.py](../patch/apply.py)。
- 若需从 `src/` 重新编译（含 `librawrec.so` 与 `librawrec_core.so`）：
  - **工具链**：`arm-none-eabi-gcc`（CP Thumb-2）与 `aarch64-linux-gnu-gcc`（AP & RAW 插件 AArch64），Python 3（`pyelftools`；运行离线回归另需 `unicorn` / `qemu-aarch64`）。
  - **官方基线**：需自备并提取 Sony 官方 Ver. 6.02 原件（`CPAPP-B.BIN`、`appFw.so`、`libmpr.so`、`AV-CAM.BIN`）。
  - **架构与原理对照**：详见 [docs/technical/README.md](../docs/technical/README.md)。
