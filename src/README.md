# 主分支核心源码（`main` · 6.04 全特性 + 统一插件加载器 + 对焦模型训练工具链）

简体中文 | [English](README_EN.md) | [返回首页](../README.md) | [技术原理手册](../docs/technical/README.md)

本目录公开 **A7 IV Video Extensions** 稳定主分支（`main`）的完整 **共享 ABI、AP 固件补丁、CP 固件补丁、统一插件加载器（`liba7iv_loader.so`）、USB-C SSD 视频 RAW 录制插件（`librawrec.so`）、创意外观+ 插件（`libclk.so`）、自定义对焦模型插件（`libaf.so`）与 SA07 离线训练工具链（`sa07_af`）** 源码、构建脚本与离线回归测试用例，供社区审阅、复现与二次研究。

> **说明 / Scope**：本目录涵盖全部 7 档扩展格式（`5.8K>4K 1.2x`、`5.8K>HD 1.2x`、`3.5K>4K FF`、`3.5K OG` / `3.5K S35`、`3.5K>HD FF`、`S35 4K 3:2`、`3.2K 100p` + 100p 陀螺仪）、双原生 ISO `800 / 3200` Cine EI / Cine EI Quick、全扩展格式坏点重投影、EVF 3:2 焦点图/跟踪框修复、原生 17³ VFX MLUT、副厂电池与副厂镜头解限、以及全部 4 份原创开源 AArch64 插件（`liba7iv_loader.so` / `librawrec.so` / `libclk.so` / `libaf.so`），**不包含任何 Sony 官方固件原件**。

---

## 目录与文件职责

### 1. 共享 ABI 契约（`src/abi/`）与通用构建库（`src/common/`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [wire_format_abi.h](abi/wire_format_abi.h) / [abi_constants.py](abi/abi_constants.py) | AP ↔ CP `0x4000` 扩展格式令牌（`0xA5..0xAC`）、协议 ABI 138 与 `libmpr` 共享常量单一真源 |
| [lut_uipc_abi.h](abi/lut_uipc_abi.h) | `'LUT1'` 56 B UIPC 帧、Cine EI `EIGAIN` 与 DMM `0x62A` 协议头 |
| [raw_bridge_abi.h](abi/raw_bridge_abi.h) | `appFw.so` ↔ `liba7iv_loader.so` ↔ 业务插件跨模块桥接 ABI（`0x8F60F00`） |
| [clk_abi.h](abi/clk_abi.h) / [af_abi.h](abi/af_abi.h) | 创意外观+（`.clk`）与自定义对焦模型（`.afm` / `AED2` + `BED`）AP/CP 共享 ABI 契约 |
| [cp_diag_abi.h](abi/cp_diag_abi.h) | CP 64 B 诊断区布局定义 |
| [common/](common/) | 无 SSH 的二进制差分、路径/WSL 辅助、单体插件公共编译校验与 SRAW v3 校验库 |

### 2. AP 侧源码（`src/ap/`，Linux / AArch64，`appFw.so` + `libmpr.so`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [ext_menu/ap_ext_menu.c](ap/ext_menu/ap_ext_menu.c) / [ap_ext_icons.h](ap/ext_menu/ap_ext_icons.h) / [icons/](ap/ext_menu/icons/) | 零 UXC 7 档「扩展格式」菜单与 28 枚原生菜单/HUD/Main1 图标、Screen 749 / 212 / Fn SubBelt 融合列表、3.2K 100p 码率与余量对齐、Setup > USB 菜单与插件入口桥接、照片/直接录像隔离、`0x4000` 令牌与 `/dev/mem` 运行期 `AV-CAM.BIN` 幂等热补丁 |
| [lut/ap_lut_uipc.c](ap/lut/ap_lut_uipc.c) | `'LUT1'` UIPC 发送器、DMM `0x62A` 传递、双原生 ISO `800 / 3200` Cine EI / Cine EI Quick 菜单/HUD/Fn/自定义键解锁与 PPLUT 开机重放 |
| [open_gate/](ap/open_gate/) | `3.5K OG` / `S35 4K 3:2` 补丁表（JSON）及 `libmpr_gyro_100p.c`（3.2K 100p 陀螺仪/RTMD 全链路支持） |
| [build_ap.py](ap/build_ap.py) | 交叉编译并基于官方 6.02 基线生成 `appFw.so`（含 `--lut-storage cert-link`、统一插件桥接与副厂电池 4 处绕过）与 `libmpr.so` |
| [tests/](ap/tests/) | AP Unicorn 与双 ASLR QEMU 离线回归套件（`test_ap.py`、`test_ap_ext_menu.py`、`test_ap_hs58k.py`、`test_ap_open_gate_35k.py`、`test_cine_ei_contract.py`） |

### 3. CP 侧源码（`src/cp/`，RTOS / ARM Thumb-2，`CPAPP-B.BIN`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [boot/cp_boot.S](cp/boot/cp_boot.S) / [boot/cp_mem_utils.h](cp/boot/cp_mem_utils.h) | CP 启动搬运器（装载 `.text` 跳板、`.ext_code` 与 `.stream` 常驻区）与无依赖内存工具 |
| [splitee/](cp/splitee/) | `0x5002` / `0x5220` / `0x0882` / `0x0822` / `0x0823` SplitEE 双路管线、呼吸效应补偿 L2 重配、3:2 几何/EVF 自动布局/ZPD 焦点图/跟踪框及全格式静态坏点重投影（DDX） |
| [hs58k/](cp/hs58k/) | 32 项私有前端目录（Row 30 = `0x0882` 5.8K 1.2x；Row 31 = `0x0822` S35 4K 3:2）、`0x5220` 3.2K 100p LMB 桥接、ZafSgcTable、PDAF 偏移校正与 SLVS-EC ESD 兜底 |
| [vfx_mlut/](cp/vfx_mlut/) | 原生 17³ VFX MLUT 硬件驱动、`EIGAIN` 监看补偿、124 B 网格 DMA、VSYNC 路由与 S-Log3 尾帧排空保护 |
| [clk/cp_clk.c](cp/clk/cp_clk.c) / [cp_clk_hooks.S](cp/clk/cp_clk_hooks.S) | 创意外观+（`.clk`）CP 侧色彩矩阵、3D-LUT 与曲线/色相/对比度硬件管线驱动 |
| [profiles/cp_profiles.S](cp/profiles/cp_profiles.S) | `0x4000` 跨核令牌截获与模式切换同步汇编桥接 |
| [build_cp.py](cp/build_cp.py) | 交叉编译并基于官方 6.02 `CPAPP-B.BIN` 生成目标固件（默认编全量 7 档扩展格式 + Cine EI / Custom LUT + Custom Creative Look + 副厂镜头 4 字节绕过） |
| [tests/](cp/tests/) | CP ARM Thumb-2 Unicorn 离线回归套件（`test_cp.py`、`test_cp_boot_mmu.py`、`test_cp_clk.py`、`test_cp_ddx.py`、`test_cp_hs58k_full.py`、`test_cp_lens_unfiltered.py` 等） |

### 4. 统一 AArch64 插件加载器（`src/plugin_loader/`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [include/](plugin_loader/include/) / [src/a7iv_loader.c](plugin_loader/src/a7iv_loader.c) | 统一加载器（`liba7iv_loader.so`，`v1`），自动从 `/usr/lib/` 装载 `librawrec.so`、`libclk.so` 与 `libaf.so`，提供通用 RELRO 菜单/事件 Hook 与隔离注册表 |
| [build_loader.py](plugin_loader/build_loader.py) / [test_loader.py](plugin_loader/test_loader.py) | 构建脚本与 4 插件多门禁 QEMU/ELF 离线回归测试 |

### 5. 机内视频 RAW 录制子系统（`src/raw_rec/`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [build_raw_rec.py](raw_rec/build_raw_rec.py) | 交叉编译单体 `librawrec.so`（默认 USB-C SSD exFAT 后端与 `RAW6` 压缩拜耳，已由 `liba7iv_loader.so` 统一加载） |
| [include/](raw_rec/include/) / [src/](raw_rec/src/) | `RawPluginBridge` UI/REC 接管、CP DDR→AP DMM 零拷贝采集、4 MiB 环形缓冲、用户态 `O_DIRECT` exFAT 引擎、伴随 BWF `.WAV` 同步与逐帧陀螺仪/EXIF 打包 |
| [host/decode_sraw.py](raw_rec/host/decode_sraw.py) / [host/raw_rec_ctl.py](raw_rec/host/raw_rec_ctl.py) | SRAW v3 命令行解码/DNG+GCSV 导出工具与控制脚本 |
| [tests/test_raw_rec_offline.py](raw_rec/tests/test_raw_rec_offline.py) | SRAW v3 P0/P1/P2、断电恢复、DNG EXIF、Gyroflow GCSV、exFAT 与 USB SSD 状态机离线回归 |

### 6. 创意外观+ 子系统（`src/clk/`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [plugin/](clk/plugin/) / [build_clk_plugin.py](clk/build_clk_plugin.py) | 单体 `libclk.so`（`v1`）机内插件源码与构建脚本（SD/CFA 双路径扫描 `.clk`、实时菜单集成与 CP 管线通信） |
| [clk_format.py](clk/clk_format.py) / [clk_convert.py](clk/clk_convert.py) / [clk_fit.py](clk/clk_fit.py) / [clk_profile_import.py](clk/clk_profile_import.py) / [convert_flog2_cube.py](clk/convert_flog2_cube.py) | `.clk` 二进制格式编解码、`.xmp`/`.dcp`/`.xml`/`.cube`/`.json`/`.bin` 双向拟合转换与富士 F-Log2 转换脚本 |
| [test_clk.py](clk/test_clk.py) / [test_clk_plugin.py](clk/test_clk_plugin.py) / [test_clk_profile_import.py](clk/test_clk_profile_import.py) | `.clk` 格式、转换精度与 `libclk.so` QEMU 离线回归 |

### 7. 自定义对焦模型插件（`src/af_plugin/`）与 SA07 离线训练工具链（`src/sa07_af/`）

| 文件 / 目录 | 职责说明 |
| --- | --- |
| [af_plugin/src/af_core.c](af_plugin/src/af_core.c) / [build_af_plugin.py](af_plugin/build_af_plugin.py) | 单体 `libaf.so`（`v1`）机内插件源码与构建脚本（原厂「脸/眼摄体检测」融合菜单、`AED2`/`BED` 双宿主无撕裂热重载与 16 槽持久库） |
| [af_plugin/pack_afm.py](af_plugin/pack_afm.py) / [test_afm.py](af_plugin/test_afm.py) / [test_af_plugin.py](af_plugin/test_af_plugin.py) | `AFM1 v1` 打包校验工具与 `libaf.so` QEMU 离线回归 |
| [sa07_af/](sa07_af/README.md) | 面向 CXD90057 SA07 硬件加速器的 PyTorch 离线训练、量化导出（`sa07/codec.py`）与验证套件（含 `Car 2026` 与 `Airplane 2026` `AED2` 数据准备与训练脚本） |

---

## 构建依赖与复现说明

- 若仅需基于官方 6.02 复现 `appFw.so`、`libmpr.so`、`CPAPP-B.BIN` 并校验获取全部 4 份原生开源 `.so` 插件，推荐使用零第三方依赖的 [patch/apply.py](../patch/apply.py)。
- 若需从 `src/` 重新编译全部固件与插件：
  - **工具链**：`arm-none-eabi-gcc`（CP Thumb-2）与 `aarch64-linux-gnu-gcc`（AP 与 4 份 AArch64 插件），Python 3（`pyelftools`；运行离线回归另需 `unicorn` / `qemu-aarch64`）。
  - **官方基线**：需自备并提取 Sony 官方 Ver. 6.02 原件（`CPAPP-B.BIN`、`appFw.so`、`libmpr.so`、`AV-CAM.BIN` 及 `nflasha7/lib/libc-2.25.so` 等链接库）。
  - **架构与原理对照**：详见 [docs/technical/README.md](../docs/technical/README.md)。
