# 离线仿真验证手册（Unicorn + QEMU 双 ASLR）

简体中文 | [English](en/offline-emulation-testing.md) | [技术索引](README.md)

为了在不连接真机的前提下快速验证 CP（ARM Thumb-2）与 AP（AArch64）代码改动，[src/tests/](../../src/tests/) 提供了完整的离线仿真回归测试套件。任何社区开发者在修改源码后，均应先在电脑上跑通对应离线回归，再考虑上机测试。

---

## 1. 离线验证流水线架构图

```mermaid
flowchart LR
    SRC["修改 src/ap/ 或 src/cp/ 源码"] --> BUILD["交叉编译并链接到官方 6.02 基线"]
    BUILD --> CPUT["CP 回归 (Unicorn ARM Thumb-2): SplitEE / 呼吸补偿 L2 / 3.5K OG / DDX / VFX MLUT 尾帧"]
    BUILD --> APUT["AP 回归 (Unicorn AArch64): 菜单 / 帧率 / 照片与直接录像隔离 / S-Log3 Base ISO"]
    BUILD --> QEMU["AP 菜单双 ASLR 回归 (qemu-aarch64): 两种随机基址复现菜单注册表行为"]
    CPUT --> DIFF["生成分类 patch/*.json (要求 0 未归类项)"]
    APUT --> DIFF
    QEMU --> DIFF
    DIFF --> APPLY["python patch/apply.py 零依赖逐字节重建核验"]
```

---

## 2. 环境依赖

| 工具 / 库 | 用途 | 适用测试 |
| --- | --- | --- |
| **Python 3.10+** | 运行构建与测试脚本 | 全部 |
| **`unicorn`**（`pip install unicorn`） | 指令级仿真 ARM Thumb-2（CP）与 AArch64（AP）真实机器码 | `test_hs4k_cp.py`、`test_hs4k_ap.py`、`test_hs4k_ddx.py` 等 |
| **`pyelftools`**（`pip install pyelftools`） | 解析 ELF `PT_LOAD`、符号表与节边界 | `build_hs4k_cp.py`、`build_hs4k_ap.py` |
| **`arm-none-eabi-gcc` / `aarch64-linux-gnu-gcc`** | 交叉编译 CP（Thumb-2）与 AP（AArch64）C/汇编源码 | 从 `src/` 重编二进制时 |
| **`qemu-aarch64`**（Linux / WSL） | 以两组不同 ASLR 基址实际运行 `test_hs4k_ap_ext_menu.c` 菜单注册表测试 | `test_hs4k_ap_ext_menu.py` |
| **官方 Ver. 6.02 只读提取原件** | 提供真实原厂 ROM/SO 指令供仿真调用（`CPAPP-B.BIN`、`appFw.so`、`libmpr.so`、`AV-CAM.BIN`） | 全部 |

---

## 3. 核心测试套件与覆盖范围

### CP 侧（Unicorn ARM Thumb-2）

| 测试脚本 | 核心验证场景 |
| --- | --- |
| [test_hs4k_cp.py](../../src/tests/test_hs4k_cp.py) | 完整 CP 主线回归：SplitEE 双路构造与绑定、**呼吸效应补偿 L2 主描述符矩形重配**、Pin 0–3 多路 Sink 校验、VFX MLUT 初始化/124 B 网格 DMA/**S-Log3 `a9` 尾帧排空保持** |
| [test_hs4k_cp_profiles.py](../../src/tests/test_hs4k_cp_profiles.py) | 三档扩展格式（4K Full / 3.5K OG / 3.5K HD）切档等价性拦截、目标尺寸、65×31 ZPD 焦点图与后屏触摸跟踪框映射 |
| [test_hs4k_ddx.py](../../src/tests/test_hs4k_ddx.py) | `0x5002` SplitEE 左右窗口 2×2 保相位坏点重投影、重叠区保留、堆排序合并、哨兵填充与缓存失效 |
| [test_hs4k_35k_cp.py](../../src/tests/test_hs4k_35k_cp.py) / [test_hs4k_canvas_cp.py](../../src/tests/test_hs4k_canvas_cp.py) / [test_opengate_lcd_refresh.py](../../src/tests/test_opengate_lcd_refresh.py) | 3.5K OG 几何、中间画布尺寸策略与回放/LiveView LCD 3:2 自愈刷新 |

### AP 侧（Unicorn AArch64 + QEMU 双 ASLR）

| 测试脚本 | 核心验证场景 |
| --- | --- |
| [test_hs4k_ap.py](../../src/tests/test_hs4k_ap.py) | `appFw.so` 菜单、帧率约束、**照片模式与直接录像（Direct Rec）禁用扩展格式与 Log 拍摄**、Movie→Still `pre-0x3003` 保活、延迟恢复防 APS-C 闪屏、S-Log3 Base ISO 800（`0x4029`）与 PPLUT 开机重放 |
| [test_hs4k_ap_ext_menu.py](../../src/tests/test_hs4k_ap_ext_menu.py) + [test_hs4k_ap_ext_menu.c](../../src/tests/test_hs4k_ap_ext_menu.c) | 通过 `qemu-aarch64` 在双 ASLR 地址下验证零 UXC 菜单注册表插入、显示回调与原厂格式退出 |

---

## 4. 关键安全边界说明

- **离线仿真 ≠ 物理成像验收**：Unicorn / QEMU 能 100% 捕捉 ABI 破坏、栈溢出、空指针解引用、状态机竞态与寄存器破坏，但无法替代真机上的传感器读出、实际码流解码与长时间热稳定性测试。
- **严禁弱化断言**：改动补丁代码后，应优先新增针对性的失败复现用例，再做最小侵入修复，确保原有全部回归用例无条件通过。
