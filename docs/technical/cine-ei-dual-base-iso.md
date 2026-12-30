# 双原生 ISO `800 / 3200` Cine EI / Cine EI Quick 与副厂电池解限架构

简体中文 | [English](en/cine-ei-dual-base-iso.md) | [返回技术索引](README.md)

> [!NOTE]
> 本实现已完成真机验收与 Unicorn / QEMU 离线合同验证（[test_cine_ei_contract.py](../../src/ap/tests/test_cine_ei_contract.py)、[test_ap.py](../../src/ap/tests/test_ap.py)、[test_cp.py](../../src/cp/tests/test_cp.py)），并同步至公开仓库 `patch/*.json` 与 [src/](../../src/README.md)。

本文阐述 **Cine EI / Cine EI Quick 双原生基础 ISO（`800 / 3200`）** 在 AP 与 CP 之间的完整软件契约、监看增益与录制分流保护机制，以及同版本引入的 **副厂 NP-FZ100 电池软认证解限** 的隔离设计边界。

---

## 1. Cine EI 全链路架构

```mermaid
flowchart LR
    UI["AP 菜单 / Fn / HUD / 自定义键<br/>Log 拍摄 (4 档) · Base ISO (800/3200)<br/>Exposure Index (160..51200, 26 档)"] --> EI["AP 逻辑层<br/>AP_LUT_EI_SLOT / EI2_SLOT<br/>HAITA 互斥规则 + ISO 0x4029"]
    EI -->|"物理基础 ISO (800 或 3200)"| REC["CP 录制主通路<br/>固定物理增益录制 MP4<br/>不叠加任何 EI 监看增益"]
    EI -->|"'LUT1' op=4 (SetEiGain)<br/>active / ei / base_iso"| MON["CP 实时监看通路 (VFX MLUT)<br/>按 log2(EI / BaseISO) 补偿监看亮度<br/>退出/回放自动复位 1.0x"]
```

---

## 2. AP 侧菜单、HAITA 互斥与基础 ISO 映射

### 2.1 完整解锁四档「Log 拍摄」与操控入口
原厂 Ver. 6.02 仅在部分机型的机型列开放完整 Log 拍摄菜单。在 [build_ap.py](../../src/ap/build_ap.py) 中，通过在官方 ILCE-7M4 机型列（`col=19`）与 HAITA 规则表进行最小侵入解锁，完整激活所有原厂 UI 资源：
- **主菜单与选项表**：解锁「Log 拍摄」（`关 / 灵活 ISO / Cine EI Quick / Cine EI`）、「基础 ISO」（`800 / 3200`）、「基础感光度切换」、「曝光指数（EI）」与相关色域/LUT 选项（`menu_col19` / `menu_opt_col19`）。
- **快捷入口全打通**：同步开放 Fn 菜单项（`ISO/EI`、`Base ISO`、`选择 LUT`、`显示 LUT`）、Main1 主屏瓷贴、取景器 HUD 控件，以及自定义键/拨轮绑定（`ISO_EI_0x542`、`BaseISOSwitch_0x543`），同时刻意保留原厂短片 ISO（`0x1C0`）按键映射，避免升级后破坏用户既有 NVRAM 拨轮习惯。
- **HAITA 规则边界**：在 `HAITA_PRMID_LIMITS` 中放行 `setting_log_shooting`（4 项）、`setting_base_iso`（3 项）、`setting_base_iso_switch_ei`（15 项）、`setting_exposure_index_base_iso_{auto,low,high}`（26 / 14 / 26 项）与 `setting_base_sensitivity`（3 项）等状态约束，维持原厂互斥逻辑完整。

### 2.2 双原生基础 ISO `800 / 3200` 与 26 档 EI 契约
- **物理录制增益锁定**：在 `Cine EI` 与 `Cine EI Quick` 下，传感器物理增益严格锁定在 ILCE-7M4 的 **ISO 800（低基础）** 或 **ISO 3200（高基础）**（对应 `cine_ei_base3200` 适配与 `ISO4029Post` 回调）；拍摄者调节曝光指数 `EI`（`160..51200`，共 26 档，见 [test_cine_ei_contract.py](../../src/ap/tests/test_cine_ei_contract.py)）时，录制 MP4 的物理感光度与动态范围保持恒定。
- **隔离死槽实现**：新增 AP 端 Cine EI 状态同步与参数桥接代码全部链接进已验证 `0-xref` 死槽 `AP_LUT_EI_SLOT`（`0x3196A54`）与 `AP_LUT_EI2_SLOT`（`0x3185F4C`），零 `.rela.dyn` 增项。

---

## 3. AP ↔ CP `'LUT1'` `SetEiGain` 跨核协议与防烧录护栏

在 [lut_uipc_abi.h](../../src/abi/lut_uipc_abi.h) 中，复用既有 56 字节 `'LUT1'` UIPC 通道（远端队列 `0x92AE085A` / 本地队列 `0x02AE085A`），扩展 `op = 4`（`A7M4_MLUT_OP_SET_EI_GAIN`）：

| 字段位置 | 含义 | 取值范围 |
| :--- | :--- | :--- |
| `msg[0]` | 协议魔数 | `'LUT1'`（`0x4C555431`） |
| `msg[1]` | 操作码 | `4`（`A7M4_MLUT_OP_SET_EI_GAIN`） |
| `msg[2]` | 激活标志 `active` | `0`（复位中性 `1.0×`）/ `1`（启用 EI 补偿） |
| `msg[3]` | 曝光指数 `ei` | `160 .. 51200` |
| `msg[4]` | 当前基础 ISO `base_iso` | `800` 或 `3200` |

### CP 侧严格防烧录与自动复位策略
在 [cp_vfx_mlut.c](../../src/cp/vfx_mlut/cp_vfx_mlut.c) 中，监看增益补偿遵循三条硬性不变量：
1. **录制主通路绝对免疫**：当主输出通道处于烧录模式（例如 PPLUT 直出或非 Log 分流）时，CP 强制拒绝启用非 `1.0×` 的 EIGAIN，确保录制文件绝不会被意外叠加监看亮度偏移。
2. **S-Log3 直通配合监看增益**：当用户在 Cine EI 下选择「显示 LUT 关 / S-Log3」查看灰片时，驱动将监看查找表设为直通模式同时保持 EIGAIN 生效，使灰片监看亮度同样随 EI 实时响应。
3. **退出与回放自动归零**：退出 Cine EI、切换照片/回放模式或接收 `active = 0` 时，CP 立即将监看增益恢复至 `1.0×`（`ei = base_iso = 800`）中性状态，杜绝残留偏亮或偏暗。

---

## 4. 副厂电池认证解限（`battery-bypass`）的软件边界

为解决部分副厂 NP-FZ100 电池弹出未认证提示或隐藏电量百分比的问题，[build_ap.py](../../src/ap/build_ap.py) 在 AP 侧电源回调 `infra_wrapper_upm_callback_battery_level`（`0x3642438`）中仅做 **4 处单指令（共 16 字节）软认证状态替换**：

- **覆盖范围**：同时覆盖机身单电池（主/副读点 `0x3642634`、`0x3642738`）与竖拍手柄双槽位（主/副读点 `0x36427E4`、`0x36428E4`），将软认证状态读取替换为 `BL_CERTIFICATION_STATUS_OK`（`1`）。
- **保留全部底层安全保护**：完整保留共享尾部通知逻辑（含竖拍手柄通知标志）以及 Linux 内核 `upm.ko` 中的电池电压、温度、过流欠压关机与充电保护机制，仅解除 UI 层的软件认证弹窗与电量隐藏限制。
