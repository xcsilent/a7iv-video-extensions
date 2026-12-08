# SplitEE 坏点重投影（DDX）与四层黑电平校正管线

简体中文 | [English](en/splitee-ddx-and-black-level.md) | [技术索引](README.md)

本文说明 CP 侧 `hs4k_ddx.c` 如何在 `0x5002` SplitEE 双路前端中实时重投影本机出厂与用户坏点表，并梳理 BIONZ XR 的四层黑电平闭环。

---

## 1. SplitEE DDX 坏点重投影过程架构图

```mermaid
flowchart TD
    CAL["本机校准对象: 出厂表 0x012762A4 + 用户表 0x01278394 (idx0: 7032x4688 全幅网格)"] --> PHASE["2x2 保相位投影: phase(p) = (p // 4) * 2 + (p & 1)"]
    PHASE --> LEFT["左路 SplitEE (side=1, flags=0x01): 窗口 (0, 0, 2024, 2344), x_off=0"]
    PHASE --> RIGHT["右路 SplitEE (side=2, flags=0x02): 窗口 (1368, 0, 2148, 2344), 局部 x -= 1368"]
    LEFT --> SORT["无递归原地堆排序 O(1) 栈 -> 按 (y, x>>2) 合并 4 像素掩码"]
    RIGHT --> SORT
    SORT --> PAD["8 B 对齐 + 0x3FFEFFE0 哨兵 + 16 B DMA 对齐 (单侧上限 192 KB)"]
    PAD --> CACHE["0x56DED8 执行 L1+L2 D-Cache 清理 (DCCIMVAC + L2C Clean + DSB/ISB)"]
    CACHE --> DMA["0x24D4EC DMA 提交至 HeadDdx SRAM (0x00000000..0x80000000 1:1 映射)"]
    INV["0x7DDA94 校准表目录写入器 (含 Pixel Mapping 保存/清除)"] --> INVALID["触发缓存失效 -> 下次切入动态重算四表"]
```

---

## 2. 问题根因与原厂查表链

在 `0x5002` SplitEE 模式下，原厂出厂坏点对象（`0x012762A4`）与用户追加坏点对象（`0x01278394`）均未收录 `mode = 0x5002, flags = 0x01 / 0x02` 的条目，导致 `0x319BD8` 精确查表返回 `300`（缺失）并跳过静态坏点加载。

关键原厂入口：
- `0x7D9DA2`：顶层加载协调器，构造窗口并在唯一调用点 `0x7D9EA6` 调用 `0x7D9472`；
- `0x7DD994`：表基址解析（`idx0` 直接返回对象 `base + 0x08`）；
- `0x24D4EC`：DMA 地址转换与提交（`0x00000000..0x80000000` 为 1:1 恒等映射，CP 堆分配内存可直接供 DMA 访问）；
- `0x7DDA94`：**所有 5 条**修改出厂/用户坏点表的原厂路径（开机重载、Pixel Mapping 保存 `0x7DBBAC`、清除 `0x7DBEE8`）的唯一汇聚入口。

---

## 3. 保相位投影算法与内存安全约束（`src/cp/hs4k_ddx.c`）

运行时完全基于**当前机身自身的 `idx0`（`7032×4688` 全幅标定网格）**动态生成四张表（左出厂、左追加、右出厂、右追加），绝不硬编码单机坐标：

1. **2×2 保相位投影**：对 `x` 与 `y` 分别施加 `phase(p) = (p // 4) * 2 + (p & 1)`，保证 Bayer RGGB 相位与 `0x5002` 2×2 读出严格对齐。
2. **双窗口裁剪与重叠区保留**：
   - 左路（`side = 1`）：`(0, 0, 2024, 2344)`，描述符 `x = 0`；
   - 右路（`side = 2`）：`(1368, 0, 2148, 2344)`，描述符 `x = 1368`，表内局部坐标减去 `1368`；
   - 中间重叠区域（`1368 <= x < 2024`）的坏点在左右两路同时保留，确保 TDL 拼合接缝处零遗漏。
3. **O(1) 栈排序与哨兵打包**：
   - 采用无递归原地堆排序按 `(y, x >> 2)` 排序并合并同 4 像素块的低 4 位掩码；
   - 逻辑长度按 8 字节对齐并附加 `0x3FFEFFE0` 哨兵，DMA 长度向 16 字节上取整，单侧双表总上限受 `0x30000`（192 KB）硬约束；
   - 提交 DMA 前调用 `0x56DED8` 执行 L1 + L2 D-Cache 清理，确保 DMAC 读取主存最新数据。
4. **实测效果**：在 4K Full 与 3.5K HD 的 ISO 3200 270 帧暗场测试中，左独享、重叠区与右独享三区超阈固定亮点全部降至 **`0`**。

---

## 4. 四层黑电平（Black Level）闭环概览

扩展格式完整沿用 BIONZ XR 原厂四层黑电平闭环，无额外黑电平漂移：

1. **Sensor Clamp**：`Stg>Exp1stBofLv`（`0x405B0C`）→ `YC:ImagerClamp`（`0x41F514`），由 `*(prepared + 0x61C)` 维护四态机（`NOTYET / D_OK / A_OK / A_D_OK`）；
2. **OPB 光学黑区**：`SetOpbInputOutput`（`0x3F6830`），官方 6.02 基准返回 `100 (0x64)`；
3. **Layer 0 `CamHead` OLC / KRO**：`sub_808594` 计算 14-bit 标准黑电平 `512`（及按 ISO 插值的 19-bit `16384`），写入 `CamHead +0x4800..+0x4C94` 扣除暗电平与 2D 暗电流；
4. **下游 6 级 `*Ofst` + `Clp`**：`sub_805E00` 将统一黑电平对称写入左右两路 `Arc/Cas/Nrv/Sig/Nrs/Lrc/Dev` 6 组 `*OfstSetter`，并由 `DevelopingMain Clp` 与 `PQD [Black]` 完成 Picture Profile Master Black 调制。
