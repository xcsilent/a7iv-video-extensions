# 3.2K 100p（`0x5220`）与 100p 陀螺仪/RTMD 全链路管线

简体中文 | [English](en/k32-100p-and-gyro-pipeline.md) | [返回技术索引](README.md)

> [!NOTE]
> 本实现已完成真机验收、CP/AP Unicorn 与 QEMU 离线回归，并同步至当前公开仓库 `patch/*.json` 与 [src/](../../src/README.md)。

本文阐述 **3.2K 100p（`XAVC HS 3.2K 100p`，模式码 `0x5220`，跨核令牌 `0xAC`）** 的端到端软件管线：如何在 PAL 100p 制式下输出近全画幅 **`3200×1792` 10-bit 4:2:2 HEVC**（理论读出约 `8.96 ms`，裁切约 `1.095×`），同步打通 AP 码率/剩余时长/图标菜单、CP `k58_lmb_100p_bridge` 桥接、`libmpr.so` 的 **50 Hz → 100 fps 陀螺仪/RTMD 半槽拆分**，以及后期 `SRAW Studio` 的自动读出时长查表。

---

## 1. 全链路数据流

```mermaid
flowchart LR
    AP["AP: menu 1567 第 7 档<br/>令牌 0xAC · 280M/200M<br/>28 枚原生菜单/HUD 图标"] --> CP["CP: 模式 0x5220 (PAL 100p)<br/>6400x3584 2x2 -> 3200x1792<br/>2x2 保相位 DDX + k58_lmb_100p_bridge"]
    CP --> ENC["Imola2 HEVC 编码<br/>3200x1792 100p 4:2:2 10-bit<br/>mpr_og_flag = 3"]
    CP --> LMB["50 Hz (20 ms) LMB 环<br/>4 组 IMU Burst + OIS/IBIS"]
    LMB --> MPR["libmpr.so: libmpr_gyro_100p<br/>4 处 PIC Hook (sub_25D6D4)<br/>奇/偶帧 10 ms 半槽合成"]
    MPR --> RTMD["MP4 RTMD 轨<br/>100 fps 完整陀螺仪元数据"]
```

---

## 2. AP 侧菜单、码率对齐与原生图标

### 2.1 扩展格式第 7 档与制式约束
- **菜单入口**：[ap_ext_menu.c](../../src/ap/ext_menu/ap_ext_menu.c) 在零 UXC 动态菜单（`menu 1567`）、Main1 文件格式瓷贴与 Screen 212 / Fn SubBelt 合并列表中挂载 `XAVC HS 3.2K 100p`，并要求机身处于 **PAL** 制式；切换到 NTSC、照片模式、直接录像或 S&Q 时自动隔离或退出。
- **28 枚原生位图图标**：通过 [gen_ext_icons.py](../../src/ap/ext_menu/gen_ext_icons.py) 将 7 档扩展格式的菜单、HUD、Main1 常规与选中态 PNG（位于 [src/ap/ext_menu/icons/](../../src/ap/ext_menu/icons/)）打包至 [ap_ext_icons.h](../../src/ap/ext_menu/ap_ext_icons.h)，在运行期按统一比例渲染，消除占位文本割裂感。
- **Fn SubBelt / Screen 212 预览保护**：在 `0x1C15604` 与多处选中项查询入口补齐 `ext_bb_cancel_guard` / `ext_bb_selected_item` 回调，防止在 Fn 子菜单按 `MENU` 取消时误回退到原厂格式。

### 2.2 录制设置（`280M / 200M`）与剩余可录时长对齐
- 3.2K 100p 激活时，AP 在「录制设置」菜单拦截并呈现与实际编码码率匹配的 **`100p 280M 4:2:2 10bit`** / **`100p 200M 4:2:0 10bit`** 档位，并同步校正顶部状态栏的帧率标注与存储卡剩余可录时长计算，使 UI 展示、码率控制与实际写入 MP4 保持一致。
- 通过 `mpr_og_flag` 共享状态字节（`libmpr.so` `+0x45EE80`）写入 **`3`**，向 `libmpr.so` 明确标识当前处于 3.2K 100p 录制会话（区别于 `0 = 常规`、`1 = 3.5K OG`、`2 = S35 4K 3:2`）。

---

## 3. CP 侧 `0x5220` 管线与 LMB 桥接

- **传感器与输出几何**：`0x5220` 读取 `6400×3584` 有效区域并以 `2×2` 保相位模式输出 `3200×1792`（16:9，约 `1.095×` 裁切），在 PAL 100p（帧间隔 `10.00 ms`）内理论有效行读出时间约 **`8.96 ms`**。
- **坏点映射**：复用 `0x5002` 同源的 **2×2 保相位静态坏点重投影（DDX）** 链路，结合当前裁切窗口坐标对本机坏点表执行重投影与校准缓存失效，确保 100p 下无新增固定亮/暗点。
- **LMB 100p 桥接（`k58_lmb_100p_bridge`）**：在 [cp_hs58k_hooks.S](../../src/cp/hs58k/cp_hs58k_hooks.S)（`0x476066`）建立桥接，确保 `0x5220` 100p 模式下 CP 侧仍按 50 Hz（20 ms 周期）持续向共享 LMB（Lens/Motion Buffer）通道推送完整 4 组 IMU Burst 与 OIS/IBIS 姿态采样，为 AP 侧 `libmpr.so` 拆分 100 fps 帧级 RTMD 提供数据源。

---

## 4. `libmpr.so` 100p 陀螺仪/RTMD 半槽拆分引擎

官方 `libmpr.so` 仅在 `≤ 60p` 帧率打开 LMB 通道 0，原厂 FHD 100p/120p 默认关闭陀螺仪封装。[libmpr_gyro_100p.c](../../src/ap/open_gate/libmpr_gyro_100p.c) 编译为纯位置无关（PIC）、零重定位代码（`1,272 B`），直接链接进已验证 `0-xref` 死函数 `sub_25D6D4`（`0x25D6D4..0x25E718`，容量 `4,164 B`，零 ELF 段头改动），通过 4 处精准 Hook 实现 100 fps 陀螺仪封装：

| Hook 函数与位点 | 职责与安全边界 |
| :--- | :--- |
| **`mpr_hook_lmb_fps_gate`**（`0x109CD0`） | 当 `fps == 100` 且 `og_flag == 3`（或当前会话 `lmb_state != 0`）时放行 LMB 通道 0 开关；检查 `lmb_state` 确保即便 AP 抢先切换模式（`og_flag -> 0`），停录时仍会安全释放通道与映射，原厂 FHD 100p 零改动。 |
| **`mpr_hook_lmb_sync_vfc`**（`0x1093E0`） | 当 `FrameRate == 8`（100p）时清除批次起止 VFC 的最低位（`bit 0`），使相邻偶/奇两帧 `(sysv_vfc<<8)|0` 与 `(sysv_vfc<<8)|1` 精确对齐至同一个 50 Hz LMB 槽。 |
| **`mpr_hook_fetch_lmb_100p`**（`0x109404`） | 读取 50 Hz `20 ms` LMB 槽（含单槽丢奇帧追赶机制），在实例内未占用的缓冲 `xavcsMovieMeta+0xF0` 中合成标准 `10 ms` 半槽：将 `frame_ms` 折半（`20.0 → 10.0 ms`），偶帧取 IMU Burst `0..1` 与 OIS/IBIS `0..1`，奇帧取 Burst `2..3` 与偏移 `-10000 µs` 的 OIS/IBIS `2..3`，并精确合成经边界钳位的奇帧 VSYNC 采样标记，杜绝下游插值出现除零 NaN。 |
| **`mpr_hook_lmb_pop_100p`**（`0x10A924`） | 在 100p 偶帧写入元数据时跳过队头弹出，保留该 50 Hz 槽位直至配对奇帧消费完毕再出队，实现严格 1 槽 → 2 帧无漏采样映射。 |

---

## 5. 后期工具链联动

- **Gyroflow / Catalyst**：MP4 内封装的 RTMD 轨道符合索尼原生元数据格式，可直接导入 Gyroflow 或 Catalyst Browse 进行 100p 防抖处理。
- **SRAW Studio 自动读出查表**：[tools/sraw_studio/src/gyro.rs](../../tools/sraw_studio/src/gyro.rs) 中的 `default_readout_ms()` 与 [srawfs.rs](../../tools/sraw_studio/src/bin/srawfs.rs) 已按模式 ID 内置全系列传感器理论读出时长（`0x5220 = 8.961 ms`、`0x5002 = 11.551/11.563 ms`、`0x0882 = 18.898 ms`、`0x0822 = 16.566/16.586 ms`、`0x0823 = 15.398/15.414 ms`），挂载或导出 `.gcsv` 时自动填入对应果冻补偿参数。
