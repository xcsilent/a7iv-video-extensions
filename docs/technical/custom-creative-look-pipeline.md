# 创意外观+（`.clk` v1）跨核色彩管线、容器格式与离线拟合架构

简体中文 | [English](en/custom-creative-look-pipeline.md) | [返回技术索引](README.md)

> [!NOTE]
> 本实现已完成真机照片/视频全场景验证与 CP/AP 离线回归（[test_cp_clk.py](../../src/cp/tests/test_cp_clk.py)、[test_clk.py](../../src/clk/test_clk.py)、[test_clk_plugin.py](../../src/clk/test_clk_plugin.py)），对应插件 `libclk.so`（`v1`）已内置于 [patch/plugins/](../../patch/plugins/manifest.json)。

本文阐述 **创意外观+（Custom Creative Look，`.clk` v1）** 的跨核软件架构：包括 `2,560 B` 二进制配方容器与 `1,312 B` 图标块规范、AP 单体插件 `libclk.so` 的菜单融合与存储机制、`'CLK1'` 分片 UIPC 传输协议、CP 侧 3-Bank 环形无撕裂色彩管线注入，以及离线/浏览器端色彩拟合转换工具链。

---

## 1. 全链路数据流

```mermaid
flowchart LR
    CARD["SD / CFA 卡<br/>PRIVATE/SONY/PRO/CLK/<br/>或 SONY/PRO/CLK/"] --> PLUGIN["AP: libclk.so (v1)<br/>校验 CRC-32 并导入 /cert/clk/<br/>融合原厂创意外观菜单 + Fn + Main1"]
    PLUGIN -->|"64 x 40 B 分片 'CLK1' UIPC<br/>OP_CHUNK -> OP_COMMIT / OP_OFF"| SHM["CP: 3-Bank 环形控制块 (CLKB)<br/>奇偶 Seqlock + 8 槽 Per-TCB 影子池"]
    SHM --> CC1["CC1 3x8 色度相角/增益偏移"]
    SHM --> LMX["DevLmx 3 光源 x 16 扇区矩阵<br/>+ 黑白单色抑制"]
    SHM --> GMA["DevGma 572 B 影调曲线"]
    SHM --> LUT["DevLut 5x9x9 YCbCr 3D-LUT<br/>(Slot 3 钳位提交)"]
```

---

## 2. `.clk` v1 二进制容器规范（[clk_abi.h](../../src/abi/clk_abi.h)）

单个 `.clk` 文件为固定 **`2,560 B`**（`0xA00`，精确 5 个扇区）的 `CLK1` 配方体，可选追加 **`1,312 B`**（`0x520`）的 `CLKI` 自定义图标块（总上限 `3,872 B`）：

### 2.1 `CLK1` 主容器（`a7iv_clk_recipe_v1_t`，`2,560 B`）

| 偏移 | 大小 | 字段 | 说明 |
| --- | ---: | :--- | :--- |
| `+0x000` | `8 B` | `magic / version / flags` | 魔数 `"CLK1"`、版本 `1`、位掩码（`bit0..7` 依次控制 `DevGma / DevLmx / DevLut / DevLut_SD / CC1 / 3 光源独立 LMX / 单色抑制 / 默认滑块`） |
| `+0x008` | `24 B` | `name[24]` | UTF-8 机内显示名称（NUL 填充） |
| `+0x020` | `15 B` | `hw_profile / base_look_id / gain_y / gain_c / default_strength / slider_mask / sliders[8]` | 目标机型 `0x0704`（A7 IV）、回退原生外观与 EXIF 基线、Q7 亮度/色度增益、默认强度及 8 项原厂微调滑块默认值 |
| `+0x03C` | `4 B` | `crc32` | 覆盖 `[0..0x3C)` 与 `[0x40..0xA00)` 的 IEEE CRC-32 |
| `+0x040` | `48 B` | `cc1[3][8]` | 3 光源（`B`、`A1-B`、`A2-B`）× 8 项 `int16` 色度相角与增益增量 |
| `+0x070` | `576 B` | `devlmx[3][96]` | 3 光源 × 16 色相扇区 × 6 项 `int16`（Q10）色彩矩阵 |
| `+0x2B0` | `572 B` | `devgma[572]` | 129 节点影调查找表、12 字节区段移位表与 44 字节尾部元数据 |
| `+0x4EC` | `1,215 B` | `devlut[3][405]` | `5×9×9` 平面布局 `dY / dCb / dCr` 有符号偏移（每项钳位至 `[-64, +63]`） |

### 2.2 可选 `CLKI` 图标块（`a7iv_clk_icon_chunk_v1_t`，`1,312 B`）
- 尺寸 `70×35`（居中绘制于 `80` 像素对齐位图，`xoff = 5`），采用 4-bit 16 色双 RGBA4444 调色板（`pal_norm[16]` 常规态 + `pal_sel[16]` 选中态），内置独立 IEEE CRC-32。若 `.clk` 不含 `CLKI`，AP 自动回退使用清晰的高对比度名称徽标。

---

## 3. AP 侧单体插件（`libclk.so` v1）

- **菜单无缝融合与上限**：[clk_core.c](../../src/clk/plugin/src/clk_core.c) 由 `liba7iv_loader.so` 在开机阶段加载，将已导入 `/cert/clk/` 的最多 **47 套** `.clk` 风格直接并入原厂「创意外观」列表（`raw_page=498 / ui_id=486`，原厂 18 项之后紧接自定义外观镜像行），使主菜单、Main1 瓷贴、Fn 菜单与自定义键全部自动共享同一入口，并额外挂载「管理创意外观」（导入卡槽 1 / 卡槽 2、同步、删除）。
- **无损借用原厂滑块槽**：激活自定义 `.clk` 时借用 `ST` 槽位（Slot 0）承载原厂 8 项微调滑块，并在切换前自动备份、切回原厂 `ST` 时无损还原；原厂 `FL2 / FL3`（Slot 16/17）全程零触碰。
- **双卡槽导入与断电持久**：扫描卡槽 1 与卡槽 2 的 `PRIVATE/SONY/PRO/CLK/`（SD）与 `SONY/PRO/CLK/`（CFA），逐文件校验魔数、大小与 CRC-32 后持久化保存至 `/cert/clk/` 与 `active.state`，拔卡或冷重启后自动重放当前生效配方。

---

## 4. AP ↔ CP 分片协议与 CP 无撕裂色彩引擎

### 4.1 `'CLK1'` 分片 UIPC 传输
AP 复用 Task 160 UIPC 队列（`0x92AE085A`），将 `2,560 B` 配方切分为精确 **64 帧 × 40 B** 的 `OP_CHUNK` 消息写入 CP 后台备用槽，全部写完后发送 `OP_COMMIT`（附带 `crc32` 与 `flags`）原子翻页；停用或切回原厂创意外观时发送 `OP_OFF`。

### 4.2 CP 侧 4 级管线注入与并发保护（[cp_clk.c](../../src/cp/clk/cp_clk.c)）
- **3-Bank 环形缓冲 + 奇偶 Seqlock**：CP 在动态分配的控制块 `a7iv_clk_cp_shm_t`（`"CLKB"`）中维护 3 个完整配方槽与奇偶序列锁（偶数稳定、奇数提交中），确保连续快速切换风格时读端永不读到半截配方；`DevGma` 另配 **8 槽每任务（Per-TCB）影子池**，消除多任务并发读竞争。
- **4 级管线注入点**：
  1. **CC1（`0x6A4E76`）**：在原厂传感器基线色度参数上叠加 `3×8` 偏移量；
  2. **DevGma（`0x3D0726`）**：按当前输出列模式校验区段移位并在需要时自动重采样，保留原厂尾部结构；
  3. **DevLmx（`0x6A3EFE`）**：按当前白平衡光源插值应用 16 扇区 Q10 色彩矩阵，支持单色标志的纯净去色；
  4. **DevLut（`0x6A0742`）**：将经 `[-64, +63]` 预钳位的 `5×9×9` YCbCr 3D-LUT 提交至原厂未占用的 Slot 3（当 `CP_DEVLUT_SLOT3_EN == 0` 时自动安全旁路）。
- **自动隔离保护**：未提交配方时每帧仅 1 次指针判空；当机身处于 **Picture Profile / S-Log3 / Log 拍摄**（`color_mode == 0xFF`）时 CP 自动完全旁路，确保 Log 与自定义 3D-LUT 链路零串扰。

---

## 5. 离线转换与浏览器本地拟合工具链

- **源码工具（[src/clk/](../../src/clk/)）**：[clk_format.py](../../src/clk/clk_format.py) 实现 `.clk` 容器编解码与校验，[clk_fit.py](../../src/clk/clk_fit.py) / [clk_convert.py](../../src/clk/clk_convert.py) / [clk_profile_import.py](../../src/clk/clk_profile_import.py) 实现从 `.cube`（3D LUT）、Adobe `.xmp` / `.dcp` / `.xml` 与社区 `.json` / `.bin` 色彩配方到 `DevGma + DevLmx + DevLut` 四级参数的数学拟合与双向转换。
- **在线零上传运行**：[A7 IV Color & AF Lab](https://xcsilent.github.io/a7iv-video-extensions/)（源码位于 [site/](../../site/README.md)）通过 Pyodide WebAssembly 在用户浏览器本地直接执行同一套 Python 转换引擎，并支持导入本地样张实时滑块对比。
