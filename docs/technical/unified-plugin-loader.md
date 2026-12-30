# 统一 AArch64 插件加载器（`liba7iv_loader.so`）与单体插件架构

简体中文 | [English](en/unified-plugin-loader.md) | [返回技术索引](README.md)

> [!NOTE]
> 本架构已通过 4 插件多门禁 QEMU / ELF 离线回归（[test_loader.py](../../src/plugin_loader/test_loader.py)）及真机冷重启验收，全部 4 份 100% 原创开源 `.so` 已随 [patch/plugins/](../../patch/plugins/manifest.json) 分发。

本文阐述 **统一插件加载器（`liba7iv_loader.so`，`v1`）** 如何将视频 RAW 录制（`librawrec.so`）、创意外观+（`libclk.so`）与自定义对焦模型（`libaf.so`）整合在同一套零冲突、可独立裁剪的 AArch64 插件体系中，取代早期仅服务于单一功能的双文件热重载结构。

---

## 1. 总体架构与启动时序

```mermaid
sequenceDiagram
    participant AP as appFw.so (ext_load_raw_plugin)
    participant LD as /usr/lib/liba7iv_loader.so (v1)
    participant RAW as librawrec.so (v1)
    participant CLK as libclk.so (v1)
    participant AF as libaf.so (v1)

    AP->>AP: 完成扩展格式初始化 (ext_ready == 1)
    AP->>LD: dlopen(RTLD_NOW | RTLD_LOCAL)
    Note over AP,LD: 零 .init_array 构造器，dlopen 返回后再执行初始化
    AP->>LD: a7iv_loader_init(appfw_base, bridge)
    LD->>LD: 检查 /log/disable_plugins 与 ext_ready == 1
    LD->>RAW: a7iv_plugin_init(appfw_base, bridge)
    LD->>CLK: a7iv_plugin_init(appfw_base, bridge)
    LD->>AF: a7iv_plugin_init(appfw_base, bridge)
    Note over RAW,AF: 任一插件缺席或禁用均静默跳过，零残留
```

---

## 2. 核心设计契约（[a7iv_plugin_abi.h](../../src/plugin_loader/include/a7iv_plugin_abi.h)）

### 2.1 零构造器原则（防 `_dl_load_lock` 死锁）
- 加载器及所有业务插件（`librawrec.so` / `libclk.so` / `libaf.so`）均通过构建脚本强制校验：**不包含任何 `.init_array` / `.fini_array` 静态构造或析构器**，且仅链接官方 `GLIBC ≤ 2.25` 基础库（`libc.so.6` / `libpthread.so.0` / `libdl.so.2`）。
- `appFw.so` 先调用 `dlopen()` 完成符号装载并退出 glibc 动态加载器内部锁，随后再显式调用 `a7iv_loader_init(appfw_base, bridge)`；加载器内部再按固定白名单顺序依次以 `RTLD_NOW | RTLD_LOCAL` 装载并调用各插件唯一导出符号 `a7iv_plugin_init(appfw_base, bridge)`。该设计彻底消除插件初始化期间再次调用 `dlopen()` 或线程创建引发的死锁风险。

### 2.2 生产驻留 `/usr/lib/` 与开发覆写/止损开关
- **正式发布统一驻留只读 `/usr/lib/`（`dev/nflasha15/lib/`）**：4 份 `.so` 与 `appFw.so` 同处只读系统分区，不依赖 `/log`，刷入无 SSH 纯净版全量包即可开箱启用全部功能。
- **确定性加载优先级与止损开关**（见 [a7iv_loader.c](../../src/plugin_loader/src/a7iv_loader.c)）：
  - **总开关**：若存在 `/log/disable_plugins`，加载器立即置位返回，跳过全部业务插件；
  - **单插件开关**：若存在 `/log/disable_<name>`（如 `disable_rawrec`、`disable_clk`、`disable_af`），仅跳过对应插件；
  - **开发覆写语义**：对每个白名单插件 `<name>`，若 `/log/lib<name>.so` 存在，**严格只加载 `/log` 下的测试版**（若该测试版损坏不会静默回退到 `/usr/lib/`，避免开发者误以为测试版已生效）；若 `/log` 不存在该文件，则正常加载 `/usr/lib/lib<name>.so`；若两处均不存在，则静默跳过，天然支持子集封包（如仅打包部分插件）且不产生任何残留菜单或 Hook。

---

## 3. 共享桥接与插件间无冲突协作

### 3.1 `RawPluginBridge` 共享枢纽（[raw_bridge_abi.h](../../src/abi/raw_bridge_abi.h)）
- 位于 `appFw.so` 自有 BSS 尾部的 `0x8F60F00` 区域充当宿主与所有插件的统一通信枢纽；即便在省略 `librawrec.so` 的子集构建中，加载器也会确保 `bridge->magic` 初始化到位，保证后续 `libclk.so` 与 `libaf.so` 正常注册。
- **级联回调链**：各插件通过保存前序指针并链式调用（如 `bridge->on_layout_clk`），在不互相覆盖的前提下按确定顺序向原厂菜单树插入各自管理入口，并各自占有互不重叠的菜单页 ID、UI ID、选项行 ID 与动态字符串 ID 区间：

| 插件 | 菜单页 ID 区间 | 动态字符串 ID 区间 | 持久化目录 |
| :--- | :--- | :--- | :--- |
| `librawrec.so` | `1591..1595` | `0x0200FFD0..0x0200FFEF` | 外接 USB-C SSD `/A7IV_RAW/` |
| `libclk.so` | `1596..1602` | `0x0200FF80..0x0200FFCF` | `/cert/clk/` |
| `libaf.so` | 融合原厂 `537` + 管理页 | 独立动态串池 | `/cert/af/`（运行时展开至 `/tmp_wbshd/af_active/`） |

### 3.2 统一编译与多门禁离线回归
- 4 份插件复用公共构建校验库 [src/common/plugin_build.py](../../src/common/plugin_build.py)，每次编译自动产出 `schema=2` 的 `manifest.json`，核对输入源码哈希、ELF `PT_LOAD` / `GLIBC <= 2.25` 符号版本与零 `.init_array` 约束。
- [test_loader.py](../../src/plugin_loader/test_loader.py) 在无需真机的前提下执行多门禁离线验证：检查全部 4 份 `.so` 的 ELF 契约、20 槽 RELRO/菜单协作冒烟、`/log` 覆写优先、子集缺席零残留与 `disable_*` 开关行为。
