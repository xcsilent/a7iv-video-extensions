# CP 模式决策、状态副本与无撕裂切换时序

简体中文 | [English](en/cp-mode-decision-and-sync.md) | [技术索引](README.md)

本文解析 AP 下发录像格式（`0x4000`）后，CP 侧如何经过**表驱动校验 → 全局期望态（`DesiredState`）→ 事务副本（`Snapshot`）→ 完成应答回调 → RC 几何生产**实现无撕裂模式切换。

---

## 1. 模式决策与状态同步时序图

```mermaid
flowchart TD
    AP["AP 0x35F8E30 -> 0x35ED6E0: 发送 20 B 0x4000 (8 B 头 + 12 B 载荷)"] --> DISP["CP 分派表 0xFB0748 (317 项) -> 命中 0x4000 -> Thumb 0x3042E9"]
    DISP --> CHK["校验组合表 0xE1124B (索引 size*7 + 内部频率档) + raw 门控"]
    CHK --> G["写入全局 DesiredState G (0x10FE5D0): size / 频率档 / raw / yuvbit"]
    G --> PEND["0x304558 登记 pending 完成回调 0x30461D @ 0x10FF2F8+0x0C"]
    PEND --> COPY["VSYNC/任务边界 0x7D50DA: 整体复制 0xD14 B -> Snapshot B (0x11CF8B8)"]
    COPY --> ACT["迁移 pending -> active 回调槽 (0x10FF2E8+0x0C)"]
    ACT --> EQ["模式计划比对 0x449902: 检测扩展令牌变化强制返回不等价"]
    EQ --> RC["RC 几何生产 CalcRC (0x445A38) + 0x4455A4 (查询 0x6C618C / 0x6C5DAC)"]
    RC --> ACK["条件全部满足 -> 0x30461D 写 response+8 = 0xF000 返回 AP"]
```

---

## 2. `0x4000` 命令分派与组合表校验

1. **AP 发送（`appFw.so` `0x35F8E30 → 0x35ED6E0`）**：
   发送目标 `0x90030001`、总长 `20 B`（8 B 消息头 + 12 B 载荷）、命令号 `0x4000`，期待 12 字节应答中 `+8` 处返回 `0xF000`。
2. **CP 分派与校验（`0xFB0748` → `0x3042E9`）**：
   - CP 命令注册表起于 `VA 0xFB0748`（stride `20 B`，共 317 条），第 0 项即 `0x4000 → 0x3042E9`；
   - `sysfr / ilmode` 经跳表映射为内部频率档 `0..6`，再以 `size * 7 + 内部档` 查询静态组合表 `VA 0xE1124B`；非零表项且满足 `raw` 约束时放行。

---

## 3. `DesiredState (G)` → `Snapshot (B)` 双缓冲状态契约

为避免模式切换中途被 VSYNC 读到“半改写”状态，CP 采用两级状态结构：

| 结构 | CP VA | 大小 | 职责 |
| --- | --- | ---: | --- |
| **`DesiredState (G)`** | `0x10FE5D0` | `0xD14` B | 接收 AP IPC 写入的最新期望配置（`+0x28 size`、`+0x2C 频率档`、`+0x34 内部模式`、`+0x58 raw`、`+0x5C yuvbit`，以及自定义 LUT 状态 `+0xB94..+0xBA4`） |
| **`Snapshot (B)`** | `0x11CF8B8` | `0xD14` B | 在受保护的事务点（`0x7D50DA` / `0xA21E3A`）从 `G` 整体拷贝 `0xD14` B 形成当前代次工作快照，供模式选择、RC 与 VSYNC 读取 |

**完成应答机制（`0x30461D`）**：
- `0x304558` 先将回调 `0x30461D` 登记到 `pending` 槽（`0x10FF2F8+0x0C`）；
- `0x7D50DA` 完成 `G → B` 拷贝后将其迁移至 `active` 槽（`0x10FF2E8+0x0C`）；
- 仅当 `B` 内所有模式与缓冲就绪条件全部满足时，`0x30461D` 才向 `response+8` 写入 `0xF000` 并经 `0x7D4DA2` 回复 AP。

---

## 4. RC 几何生产与同代约束

- **RC 生产者（`0x445A38` `CalcRC`）**与前置准备（`0x4455A4`）分别经 `0x6C618C` 和 `0x6C5DAC`（`cp_QueryRcDstInputGeometry`）从 ROM 模式描述符查出原始几何：
  - 原生 `0x0880`（FF 4K30）→ 双描述符 `0xBF5EC8 / 0xBF6A80`（`7008×3942`）；
  - 原生 `0x0821`（S35 4K60）→ 双描述符 `0xBF4758 / 0xBF5310`（`4672×2628`）；
  - 内部 `0x5002` 原厂预设 → 单描述符 `0xC01A48`（`1280×854`）。
- **扩展管线的关键拦截点**：
  1. `0x449902`（`k60_mode_plans_equivalent_bridge`）：4K Full / 3.5K OG / 3.5K HD 共用 `0x5002`，令牌变化时强制返回不等价，触发完整重建；
  2. `0x431890` / `0x4456B4`：按当前扩展令牌覆盖 `prepared` 与 RC 输出目标宽高（`3840×2160` / `3456×2304` / `1920×1080`），同时保持 `B` 快照同代一致。
