# 主分支核心源码（`main` / `v6.03-beta2`）

[返回首页](../README.md) | [技术原理手册](../docs/technical/README.md) | [English Docs](../docs/technical/en/README.md)

本目录公开 **A7 IV Video Extensions** 稳定主分支（`main`，对应 `v6.03-beta2`）的完整 AP/CP 扩展源码、构建脚本与离线回归测试用例，供社区审阅、复现与二次研究。

> **说明 / Scope**：本目录收录稳定主分支（`main`）对应的 AP/CP 扩展核心源码、构建脚本与离线回归测试（涵盖 XAVC HS 4K Full / 3.5K OG / 3.5K HD、坏点重投影、原生 17³ VFX MLUT、呼吸效应补偿 L2 重配修复、照片/直接录像隔离与 S-Log3 尾帧排空修复），**不包含任何 Sony 官方固件原件**。

---

## 目录与文件职责

### 1. AP 侧源码（`src/ap/`，Linux / AArch64，`appFw.so` + `libmpr.so`）

| 文件 | 职责说明 |
| --- | --- |
| [ap_ext_menu.c](ap/ap_ext_menu.c) | 零 UXC 独立「扩展格式」菜单（`menu 1567`）、持久化恢复、照片/直接录像隔离、`0x4000` 尾字节令牌与 `/dev/mem` 运行期 `AV-CAM.BIN` 幂等热补丁 |
| [ap_lut_uipc.c](ap/ap_lut_uipc.c) | `'LUT1'` 56 B UIPC 发送器、DMM `0x62A` 共享内存传递、S-Log3 Base ISO 800（`0x4029`）与 PPLUT 开机自动重放 |
| [hs4k_menu_format.S](ap/hs4k_menu_format.S) | AP 侧 AArch64 菜单与格式钩子汇编桥接 |
| [build_hs4k_ap.py](ap/build_hs4k_ap.py) | 交叉编译、链接进 `0-xref` 死槽并基于官方 6.02 基线生成 `appFw.so` 与 `libmpr.so` |
| [plans/](ap/plans/) | 3.5K Open Gate 的 `libmpr.so` 与 `AV-CAM.BIN` 补丁偏移表（JSON） |

### 2. CP 侧源码（`src/cp/`，RTOS / ARM Thumb-2，`CPAPP-B.BIN`）

| 文件 | 职责说明 |
| --- | --- |
| [cp_boot.S](cp/cp_boot.S) | CP 启动初始化搬运器（装载 `.text` 跳板区与 `.stream` 常驻区） |
| [hs4k_splitee.c](cp/hs4k_splitee.c) / [hs4k_splitee.h](cp/hs4k_splitee.h) | `0x5002` SplitEE 双路对构造与绑定、私有 16 KB 栈管理、呼吸效应补偿 L2 主描述符（`0xBF5EC8/0xBF6A80`）填充 |
| [hs4k_pipeline.c](cp/hs4k_pipeline.c) | 扩展档位选档、PFR DMM 扩容、Pin 0–3 Sink 接管、3.5K OG 几何/双屏布局/ZPD 65×31 焦点图与后屏触摸跟踪框映射 |
| [hs4k_ddx.c](cp/hs4k_ddx.c) / [hs4k_ddx.h](cp/hs4k_ddx.h) | `0x5002` SplitEE 左右窗口本机坏点表重投影与缓存失效 |
| [vfx_mlut.c](cp/vfx_mlut.c) / [vfx_mlut_hooks.S](cp/vfx_mlut_hooks.S) | 原生 17³ VFX MLUT 硬件驱动、Task 160 / DMAC-5 激活、`MLUT_CONFIG_ENABLE` 124 B 网格 DMA、VSYNC 路由与 S-Log3 `a9` 尾帧排空保护 |
| [hs4k_format.S](cp/hs4k_format.S) / [hs4k_hooks.S](cp/hs4k_hooks.S) / [hs4k_trace_hooks.S](cp/hs4k_trace_hooks.S) | CP Thumb-2 ROM Hook 跳板与寄存器保存桥接 |
| [build_hs4k_cp.py](cp/build_hs4k_cp.py) | 交叉编译、链接并基于官方 6.02 `CPAPP-B.BIN` 生成目标固件（`--format-profiles` 开启完整三档 + Custom LUT） |

### 3. 离线回归测试（`src/tests/`）

包含基于 **Unicorn（ARM Thumb-2 / AArch64）** 与 **QEMU（双 ASLR）** 的定向回归脚本：
- CP 侧：`test_hs4k_cp.py`、`test_hs4k_cp_profiles.py`、`test_hs4k_ddx.py`、`test_hs4k_35k_cp.py`、`test_hs4k_canvas_cp.py`、`test_opengate_lcd_refresh.py`
- AP 侧：`test_hs4k_ap.py`、`test_hs4k_ap_ext_menu.py`、`test_hs4k_ap_ext_menu.c`

---

## 构建依赖与复现说明

- 若仅需基于官方 6.02 复现三份目标二进制并核对 SHA-256，推荐使用零第三方依赖的 [patch/apply.py](../patch/apply.py)（无需交叉编译器）。
- 若需从 `src/` C/汇编源码重新编译：
  - **工具链**：`arm-none-eabi-gcc`（CP Thumb-2）与 `aarch64-linux-gnu-gcc`（AP AArch64），Python 3（需 `pyelftools`；运行离线回归测试另需 `unicorn` / `qemu-aarch64`）。
  - **官方基线**：需自备并提取 Sony 官方 Ver. 6.02 原件（`CPAPP-B.BIN`、`appFw.so`、`libmpr.so`、`AV-CAM.BIN`），脚本内默认路径按原工程相对路径配置，按需调整路径参数即可。
  - **架构与原理对照**：详见 [docs/technical/README.md](../docs/technical/README.md) 中的各专题代码原理解析与过程架构图。
