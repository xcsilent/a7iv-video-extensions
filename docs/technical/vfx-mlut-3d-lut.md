# 原生 17³ VFX MLUT 硬件 3D-LUT 驱动与尾帧排空原理

简体中文 | [English](en/vfx-mlut-3d-lut.md) | [技术索引](README.md)

CXD90057 硬件原生内置 **17×17×17 RGB 3D-LUT 引擎（VFX MLUT）**，且 α7 IV 6.02 固件已自带绝大部分菜单与 DMA 基础设施，仅因机型分级被软件屏蔽。本文按 AP→CP 四层链路拆解其完整激活代码原理。

---

## 0. 原生 17³ VFX MLUT 全链路过程架构图

```mermaid
flowchart TD
    SD["SD 卡 /PRIVATE/SONY/PRO/LUT/*.cube"] --> STOR["AP 导入持久化 -> /setting/lut (重定向自 /usr/data/lut)"]
    STOR --> DMM["装载至 DMM 0x62A: 48,000 B (17^3 表) + 124 B (非均匀网格)"]
    MENU["AP 菜单解锁 (menu_col=19 / 11 HAITA / PPLUT1-4)"] --> ISP["S-Log3 ISP 同步: DRO=OFF, CL=OFF, Base ISO=800 (0x4029)"]
    DMM --> UIPC["AP 发送 56 B 'LUT1' UIPC (QID 0x92AE085A)"]
    UIPC --> T160["CP Task 160 + DMAC-5 (清除屏蔽字 0x0143C9F5)"]
    T160 --> STEP1["1. DMA 48,000 B LUT 表"]
    STEP1 --> STEP2["2. 加载 Look 模板 (含 Look 5 SG3CTOSG3)"]
    STEP2 --> STEP3["3. MLUT_CONFIG_ENABLE (0x4C334443): DMA 124 B -> MLUT+0x400 后使能"]
    STEP3 --> VSYNC["VSYNC 逐帧输出路由 k60_mlut_frame_apply()"]
    ISP --> VSYNC
    VSYNC --> LOG["Log 模式: Out0 旁路纯 S-Log3 | Out1..3 监看套 LUT"]
    VSYNC --> PPLUT["PPLUT1-4: Out0..3 四路烘焙直出"]
    VSYNC --> DRAIN["退场排空 (drain_hold): 按逐帧 a9[0..3] 保持至尾帧排空"]
```

## 1. AP 侧解锁：菜单、HAITA 与 `/setting/lut` 重定向

1. **菜单与权限表解锁**：
   - 将机型列 `menu_col = 19` 对应的 9 组 LUT 菜单描述符、33 行选项及 11 项 HAITA 权限检查表项全部启用（含 `PPLUT1–4` 槽位索引越界防护）；
   - 在图片配置文件表（VA `0x4AB7CBC..0x4AB7CBF`）中开放 `PPLUT1–PPLUT4`。
2. **持久路径重定向**：
   - α7 IV 未挂载原厂写死的 `/usr/data/lut` 分区；补丁在 `appFw.so`（VA `0x4B95C59`、`0x4B95C6B`、`0x313A8E8`、`0x313A938`）将路径重定向至机身持久可写的 `/setting/lut` 并自动建目录，使 `User1–User16` 跨关机/换卡持久化，且原厂 MP4 `ELUT` / `SONYBCUB` 内嵌逻辑无需重写即可工作。

---

## 2. AP → CP `'LUT1'` UIPC 协议与 S-Log3 ISP 同步

原厂 `appFw.so` 中 `SetDisplayLut`（`0x35E7A60`）、`SetLutParam`（`0x35E7A68`）、`ApplyLut`（`0x35E7A70`）、`SetUserLut`（`0x35E7A78`）被编译为空桩。`ap_lut_uipc.c` 链接进 `model_user_lut_files.cpp` 的 16 块已核 `0-xref` 死槽（`0x3137FE0..0x313B8BC`），实现两套协同机制：

### A. 56 字节 `'LUT1'` 控制帧（发往 CP Task 160 队列 `0x92AE085A`）

```c
/* 56 字节（14 x u32）UIPC 消息格式 */
m[0] = 0x4C555431u; /* Magic: 'LUT1' */
m[1] = op;          /* op=1: SetLutParam, op=2: ApplyMode (0=PPLUT, 1=Log监看, 2=旁路), op=3: SetUserLut */
m[2..13] = payload; /* op=3 时传递 DMM 0x62A 物理基址 qword_8A8B100 + offset 与长度 (48000 B) */
```

### B. 实时模型驱动的 S-Log3 ISP 与 Base ISO 800 同步

直接读取 AP 实时全局变量（`g_shoot_mode`、`g_direct_rec`、`g_still_movie_switch`、`g_log_shooting`、`g_picture_prof`、`g_select_lut`），零缓存竞态地同步单命令更新与批量 `0x4063` 重放（冷开机 / 唤醒 / 回放返回）：

- **激活条件**：仅在电影 / S&Q 模式且非照片直接录像（`g_still_movie_switch != 0 && g_direct_rec != 0 && 3 <= shoot_mode <= 6`）下，且开启 Log 拍摄或选中 `PPLUT1–4`（`12 <= pp <= 15`）时生效；
- **ISP 对齐**：强制关闭 DRO（`0x4010 = 0`）与创意风格（`0x402F = 0xFF`），下发 48 B 原厂 PP8/PP9 S-Log3 载荷（`gamma = 12`、`detail = -7`、`knee_slope = +5`），并在 `0x4029` 中将 `pp_min = 20`（ISO 800）/ `pp_max = 41`（ISO 102400），使 CP 曝光控制与原厂 PP8 完全一致（消除 Base ISO 100 导致的 `+3.0 EV` 过曝）；
- **PPLUT 色域策略**：PPLUT 模式下锁定 ISP 源为 S-Log3 / `S-Gamut3.Cine`，使 `S-Gamut3` 用户槽经 CP Look 5 `SG3CTOSG3` 完成单次精确色域转换。

---

## 3. CP 硬件驱动与 124 B 非均匀采样网格 DMA

CP 侧 `vfx_mlut.c` 在启动期清除屏蔽字节 `0x0143C9F5`、激活 Task 160（队列 `0x02AE085A`）、打开 DMAC-5 与 IRQ `0x17F`，并替换 5 个空桩 `ddl_VfxSetMlut*`。

### 解决亮度非线性偏差的关键：`MLUT_CONFIG_ENABLE (0x4C334443)`

A7M4 的 17³ 用户表在 DMM `0x62A` 共享内存中包含两段连续区域：
1. 前 **`48,000 B`（`12,000` 个 `u32` 字）**：17×17×17 RGB 查表数据；
2. 紧随其后的 **`124 B`（`31` 个 `u32` 字）**：硬件非均匀采样节点配置（写入寄存器 `MLUT+0x400`）。

A7M4 原厂 Task 160 分发器缺少独立搬运这 124 B 的分支；若跳过该配置，硬件按默认网格采样会导致直出对比度与暗部曲线严重偏离。`vfx_mlut.c` 在 `mlut_user_lut_ch()` 中依次投递三条序列化 UIPC 任务，并由 `k60_mlut_config_enable()` 在 Task 160 上下文中调用原厂 DMA 描述符链构建器（`0x0049BE95`）与执行器（`0x00A64CA9`）完成搬运后再启用 3D-LUT：

```c
/* 1. 通过 DDR 映射表 0x00B9B5B0 将 AP 物理地址转为 CP 物理地址，并校验 48000+124 B 连续性 */
mlut_uipc_post(1u, 0u, ch, 0u, cp_addr, MLUT_USER_WORDS, 0u);             /* 搬运 48000 B LUT 表 */
mlut_uipc_post(0u, lookname, ch, 0u, 0u, 0u, 0u);                         /* 加载 Look 模板 */
mlut_uipc_post(MLUT_CONFIG_ENABLE, 0u, ch, cb, cp_addr + 0xBB80u, 31u, 1u); /* DMA 124 B 至 MLUT+0x400 后使能 */
```

实拍验证：恒等 LUT 亮度斜率 **`0.996`**，ASTIA LUT 直出与离线套表平均绝对误差仅 **`0.43%`**。

---

## 4. VSYNC 帧级输出分流与 S-Log3 尾帧排空保护（`v6.03-beta2`）

每帧 VSYNC 期间，`k60_mlut_frame_apply()`（挂接于 `0xA9520A` / `0xA97E7A` / `0xA97EA0`）决定 4 路输出（`Out0` 主录、`Out1..3` 后屏/目镜/HDMI/代理）是否旁路 VFX MLUT：

- **常规态（`ready_on`）**：
  - `g_apply == 0`（`PPLUT1–4`）：全部活跃输出 `v13[i] = 0`（烘焙直出）；
  - `g_apply == 1`（Log 拍摄 + 显示 LUT 开）：**永不触碰 `Out0`**（主录保持纯净 10-bit S-Log3 灰片），仅对 `i >= 1` 的监看通道置 `v13[i] = 0` 实现单帧无闪烁切换。
- **尾帧排空保护（`drain_hold`，`v6.03-beta2` 新增）**：
  当停止录像、关闭 Log 或 Movie→Still 切换时，AP 下发 `0x4063`（`pp_enable = 0`）与 `LUT1` 关闭命令早于管线中残余 S-Log3 尾帧排空。若立刻全路旁路，最后 1–2 帧会出现闪灰/色偏。`v6.03-beta2` 在 `k60_mlut_frame_apply()` 中检测当前帧预备槽自带的逐帧标记 `a9[i]`（`a1[active_off[i] + 27u]`）：

```c
/* 仅当管线处于关闭/退场排空（look==11 或 pp_enable==0）且硬件尚未全路旁路时启用；
 * 不影响正常电影模式手动关闭「显示 LUT」（此时 pp_enable==1 && look!=11） */
u32 drain_hold = (!ready_on &&
                  want_lookname == 0u &&
                  *MLUT_FW_LOOK != 0u &&
                  !all_bypassed &&
                  *MLUT_DBG_OVERRIDE != 0xFFu &&
                  (g[0xB94u / 4u] == 11u || g[0x200u / 4u] == 0u)) ? 1u : 0u;

for (u32 i = 0; i < 4u; ++i) {
    if (a1[active_off[i]] == 0u)
        continue;
    if (ready_on ? (g_apply == 0u || i >= 1u) : (a1[active_off[i] + 27u] != 0u)) {
        v13[i] = 0u;
        any = 1u;
    }
}
```

由此保证在 S-Log3 尾帧完全排空前按每帧自身属性保持 VFX MLUT 路由，排空结束后自动平滑切回旁路。
