# 原生自定义 3D-LUT

简体中文 | [English](en/custom-lut.md) | [返回首页](../README.md)

启用 α7 IV 芯片内置的 **17×17×17 RGB 硬件 3D-LUT 引擎（VFX MLUT）**与原厂被隐藏的 LUT 菜单，支持从 SD 卡导入自定义 `.cube` 文件至 **User1–User16**，也可直接使用机内 **s709** 和 **709(800%)**。支持全部原厂视频格式以及本项目的全部五档扩展格式。

## 使用流程与核心特性

### 第一步：导入 `.cube` 文件

1. 将标准 **17³ 或 33³ `.cube`** 文件拷入 **SD 卡 `/PRIVATE/SONY/PRO/LUT/`** 或 **CFexpress Type A（CFA 卡）`/SONY/PRO/LUT/`** 目录（英文数字文件名，遵循索尼标准 LUT 命名）。
2. 在机身菜单进入 `拍摄 → 图像质量 → 管理用户 LUT`，选择 `User1–User16` 任一空槽位导入。
3. 导入后的 LUT 会通过 `/usr/data/lut -> /cert/lut` 符号链接持久化保存在机身内部 `/cert/lut`，换卡、关机重启或拔电池都不会丢失（本地封装全量包时须按 [AGENTS.md](../AGENTS.md) 在 `dev/nflasha15` 内创建并校验 `data/lut -> /cert/lut`）。

### 第二步：按后期/交付需求选用工作模式

| 拍摄工作流 | 机身设置方式 | 后屏 / 目镜画面 | 主录制文件 | MP4 内嵌 LUT |
| --- | --- | --- | --- | --- |
| **Log 拍摄 + LUT 监看（推荐后期调色）** | 开启「Log 拍摄（灵活 ISO）」→ 选定 LUT → 开启「显示 LUT」 | 实时套用 3D-LUT 监看（关闭「显示 LUT」即时切回灰片） | **纯 10-bit S-Log3 灰片**（可选 `S-Gamut3` 或 `S-Gamut3.Cine`） | 开启「内置 LUT 文件」时，自动将所用用户 `.cube` 写入 MP4 与 `M01.XML` |
| **PPLUT 烘焙直出（免后期直交）** | 关闭「Log 拍摄」→ 图片配置文件选 **`PPLUT1–PPLUT4`**（在配置内关联所需 LUT） | 实时套用 3D-LUT | **已烘焙 3D-LUT 的直出画面**（后期切勿重复套同一 LUT） | 不写入 |

### 关键运行特性

- **S-Log3 自动锁定 Base ISO 800**：开启 Log 拍摄后自动同步关闭 DRO 与创意风格、下发 S-Log3 参数并将基础 ISO 对齐至 ISO 800，测光与原厂 PP8 一致。
- **直出亮度精准对齐**：同步加载硬件非均匀采样节点配置（124 B 配置表），实拍恒等 LUT 亮度斜率为 **`0.996`**，ASTIA LUT 与离线套表亮度平均绝对误差仅 **`0.43%`**。
- **关机重启自动恢复**：关机再开机、休眠唤醒或回放返回拍摄后，PPLUT 直出与 Log 模式「显示 LUT」均会自动重新载入当前绑定的 LUT，无需每次手动重选。
- **自定键一键切换与选表**：已在动态影像（及回放的显示 LUT 开关）自定键/转盘设置中解锁「显示 LUT 开关」与「选择 LUT」，可将常用 LUT 切换直接绑到实体按键，静止影像模式保持原生隔离。

## 补丁位置与作用细节

| 组件与位置（VA） | 补丁职责与实现细节 |
| --- | --- |
| `appFw.so` · `0x5928AB0`、`0x5907342`、`0x5904962`、`0x5910A3A`、`0x560C110` | 解锁机型列 `menu_col=19` 对应的 9 组 LUT 菜单描述符、33 行选项及 11 项 HAITA 权限检查（含 `PPLUT1–4` 越界防护）。 |
| `appFw.so` · `0x3F9E6CA`、`0x3F44F9E` | 解锁自定键/转盘设置表（`dword_3F1DBC8`）中 `col19` 的「显示 LUT 开关（`0x59C`，动态影像 + 回放）」与「选择 LUT（`0x1F5`，动态影像）」，静止影像位严格保持关闭。 |
| `appFw.so` · `0x313A8E8`、`0x313A938`（保留原厂 `0x4B95C59..0x4B95C78`） | 完整保留原厂 `/usr/data/lut/AAA\0` 与 `/usr/data/lut\0` 字符串以守护被 `ux::core::ID::genID("AAA")` 复用的 `0x4B95C67` 图层 ID；开机挂载钩子在机身原 `/cert` 自动创建 `/cert/lut` 与 `/cert/lut/AAA`，配合 `dev/nflasha15`（ext2）符号链接 `data/lut -> /cert/lut` 支撑导入持久保存与 MP4 `ELUT`/`SONYBCUB` 原生内嵌。 |
| `appFw.so` · `0x35E7A60`、`0x35E7A68`、`0x35E7A70`、`0x35E7A78` | 替换原厂被编译为空桩的 4 个 LUT 接口（`SetDisplayLut` / `SetLutParam` / `ApplyLut` / `SetUserLut`），经 `'LUT1'` UIPC 消息将槽位、显示开关与 DMM `0x62A` 共享缓冲物理地址实时发往 CP。 |
| `appFw.so` · `0x35F4A74`、`0x35F66FC`、`0x35EEE70`、`0x359EFB4` | 同步 S-Log3 ISP（DRO/CL 关闭 + PP8/9 参数）、Base ISO 800（`0x4029`）与冷开机/唤醒/回放返回重放；在 PPLUT 模式下令 ISP 源固定为 S-Log3 / SG3.Cine，使 `S-Gamut3` 用户槽由 CP Look 5 `SG3CTOSG3` 完成单次色域转换，并在批量回复后重载 48,000 + 124 B 完整用户表实现开机自动恢复。 |
| `appFw.so` · `0x4AB7CBC..0x4AB7CBF` | 开放图片配置文件表中的 `PPLUT1–PPLUT4` 四个槽位。 |
| `CPAPP-B.BIN` · `0x150A66`、`0xA64ACA`、`0xA94A0C..0xA94AA4` | 启动时清除出厂屏蔽字节 `0x0143C9F5`、激活 Task 160 并开启 DMAC-5；替换 5 个空桩 `ddl_VfxSetMlut*`；在 `0xA94A7E` 与 `0xA64ACA` 新增 `MLUT_CONFIG_ENABLE (0x4C334443)` 命令，通过原厂 DMA 描述符链将用户表尾部 **124 字节（31 字）非均匀采样网格配置**传输至 `MLUT+0x400` 后再启用 3D-LUT。 |
| `CPAPP-B.BIN` · `0xA9520A`、`0xA97E7A`、`0xA97EA0` | VSYNC 帧级输出路由：Log 模式下保持 `Out0` 主录旁路（纯灰片）、按「显示 LUT」单帧无闪烁翻转 `Out1..3` 监看（FHD 同步拆通道），PPLUT 模式下四路全开；保护 `bit21/bit28` 不被次级重载覆盖，并在 `v6.03-beta2` 通过逐帧 `a9` 状态在 S-Log3 尾帧排空阶段保持 VFX MLUT 路由，消除尾帧闪灰/色偏（详见 [VFX MLUT 硬件 3D-LUT 实现原理](../docs/technical/vfx-mlut-3d-lut.md)）。 |

**实机验证范围**：用户 `.cube` 导入、S-Log3 Base ISO 800、主录/监看双路分流、双色域实拍切换、MP4 `SONYBCUB` 内嵌、PPLUT 烘焙直出（恒等与 ASTIA 亮度对齐）以及关机重启自动恢复均已真机通过；PPLUT `S-Gamut3` 用户槽的实拍色块对照仍待完成。
