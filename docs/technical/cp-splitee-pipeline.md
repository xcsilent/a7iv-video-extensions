# CP `0x5002` SplitEE 双路管线、呼吸效应补偿与坏点重投影

简体中文 | [English](en/cp-splitee-pipeline.md) | [技术索引](README.md)

本文剖析 CP 固件（`CPAPP-B.BIN`，ARM Thumb-2，`VA = file_offset + 0x108000`）如何绕开原厂 4K 50p/60p 的 Super 35 裁切、在私有栈上构建 `0x5002` 双路 SplitEE 前端、修复呼吸效应补偿 L2 矩形重配，并实现扩展格式硬件坏点重投影。

---

## 1. `0x5002` SplitEE 管线过程架构图

```mermaid
flowchart TD
    TOK["AP 0x4000 令牌 (0xA6 / 0xA7 / 0xA8)"] --> EQ["0x449902 等价性拦截 (令牌变化强制重建)"]
    EQ --> STK["私有 16 KB 栈: k60_split5002_build()"]
    STK --> BLDR["调用原厂双路构造器 0x6CCDBF -> config[0..1]"]
    BLDR --> L2["填充 L2 主描述符 (+4 = 0xBF5EC8 / 0xBF6A80)"]
    L2 --> RECONF["呼吸效应补偿 / 变焦矩形重配 (0x6CE7A2 安全读取 +0x250)"]
    L2 --> BIND["k60_split5002_bind() -> 绑定父控制器 (0x11CC B)"]
    BIND --> CANVAS["左右 SplitEE 拼合 -> 4352x2904 中间画布"]
    BPC["本机出厂/用户坏点表 -> SplitEE 双窗口坐标重投影 + 缓存失效"] --> CANVAS
    CANVAS --> RC["RC 缩放输出 (3840x2160 / 3456x2304 / 1920x1080)"]
    RC --> DMM["PFR DMM 双槽扩容 (0x25B480 -> 0x303600 @ 0xAFF302)"]
    DMM --> PIN0["Pin 0 主录 (unit 729, 校验 13,271,040 B)"]
    DMM --> PIN13["Pin 1/2/3 多路预览 (LCD / EVF / HDMI / Proxy / UVC)"]
```

## 2. 常驻代码布局与启动搬运

CP ROM 尾部存在一段已核验的全零初始化数据扩展缝隙（`0x1044110..0x1046000`）及可预留的 `.stream` RAM 区（`0x1564410..0x1568000`，`15,344 B`）：

- **`.text` 跳板与短函数区（`0x10441E0..0x1046000`，`7,712 B`）**：通过启动辅助搬运器（`0x1044110..0x10441E0`）随官方初始化段加载，承载所有 ROM Hook 的 Thumb-2 `BL`/`B` 目标桥接。当前占用 `4,540 / 7,712 B`。
- **`.stream` 主逻辑与状态区（`0x1564410..0x1568000`，`15,344 B`）**：承载 `hs4k_splitee.c`、`hs4k_pipeline.c` 与 `vfx_mlut.c` 的主体逻辑及受控诊断字。当前占用 `11,936 / 15,344 B`。

---

## 2. `0x5002` SplitEE 双路构造与私有 16 KB 工作栈

### 为什么需要 SplitEE？

内部传感器模式 `0x5002`（理论读出约 `11.55 ms`）输出宽视场高吞吐帧流，需由左右对称的两路 EE（SplitEE）分别接收半幅重叠窗口，再拼合为中间画布（默认 **`4352×2904`**），供后续 RC 缩放模块生成最终视频尺寸：
- `4K Full (0xA6)` → `3840×2160`（16:9）
- `3.5K OG (0xA7)` → `3456×2304`（3:2）
- `3.5K HD (0xA8)` → `1920×1080`（16:9）

### 核心构造接口（`hs4k_splitee.c`）

`k60_split5002_build()` 在私有 16 KB 工作栈上校验 592 字节输入结构 `k60_split5002_inputs` 并调用原厂双路构造器 `0x6CCDBF`，生成 6,352 字节的 `k60_split5002_pair`：

```c
_Static_assert(sizeof(struct k60_split5002_inputs) == 592, "inputs ABI");
_Static_assert(sizeof(struct k60_split5002_pair)   == 6352, "pair ABI");
_Static_assert(sizeof(struct k60_split5002_scope)  == 20,   "scope ABI");

/* 调用原厂 SplitEE 构造器 0x6CCDBF 生成左右两路配置 config[0] / config[1] */
static const u32 aux[2] = { 1u, 0u };
u32 rc = ((builder_fn)(uintptr_t)0x6ccdbfu)(
    p->config[0], in->source80, in->signal80, 0u, 0u,
    in->control36, in->parameters12, aux,
    in->coefficients20, in->target, p->config[1]);
```

随后通过 `k60_split5002_bind()` 将构建好的双路对绑定至原厂控制器父对象（`0x11CC B`），同时进行严格的不重叠区间检查（`separate()`）与 `dmb ish` 内存屏障，防止栈/堆越界污染。

---

## 3. 呼吸效应补偿 / 电子变焦 L2 矩形重配修复（`v6.03-beta2`）

### 根因定位

在 `0x5002` SplitEE 路径下，开启「呼吸效应补偿（Focus Breathing Compensation）」、电子变焦或防抖动态裁切时，CP 运行期会调用 **Layer 2 动态矩形重配函数（`0x6CE7A2`）**。该函数从 `p->config[i] + 4` 读取主通道描述符指针（并进一步读取 `+0x250` 处的 `control36`）。

原厂 `0x6CCDBF` 构造 `p->config[0..1]` 时未填充 `+4` 偏移的主描述符指针（保持为 `NULL`），导致呼吸效应补偿触发 L2 重配时出现空指针解引用或重配失效。

### 修复实现

在 `k60_split5002_build()` 校验左右两路配置有效后，显式写入原厂 `0x0880` 对应的 `cam14` / `cam26` 静态主描述符指针（其 `+0x250` 正是指向 `0xBF6118` 的 `control36` 表）：

```c
static const u32 main_desc[2] = { 0xbf5ec8u, 0xbf6a80u };
for (u32 i = 0; i < 2u; ++i) {
    if (!word(p->config[i] + 0xcu + 45u * 4u) ||
        word(p->config[i] + 0xcu + 130u * 4u) == UINT32_MAX)
        return K60_SPLIT_INVALID;
    /* 填充 cam14 / cam26 主描述符指针，确保 0x6CE7A2 动态 L2 矩形重配不解引用 NULL */
    copy(p->config[i] + 4u, (const u8 *)&main_desc[i], 4u);
}
```

---

## 4. 高吞吐缓冲扩容、多路 Sink 分发与等价性拦截

1. **PFR DMM 双槽扩容（VA `0xAFF302`）**：将 PFR DMM 双槽帧缓冲容量由原厂 `0x25B480` 扩容至 `0x303600`，满足 50p/59.94p 宽画幅高吞吐需求。
2. **Pin 0–3 多路 Sink 接管（VA `0xA20550` / `0xA20582` / `0xA2073C`）**：
   - `Pin 0`（`unit 729`）：校验 `13,271,040 B` 主录缓冲与目标尺寸后安全取引用移交编码链路；
   - `Pin 1 / 2 / 3`：保持后屏 LCD、目镜 EVF、HDMI、代理流与 UVC 预览多路分发，保障录像期间双屏与自动对焦持续工作。
3. **同模式跨档位切档拦截（VA `0x449902`）**：4K Full、3.5K OG 与 3.5K HD 共用 `0x5002` 传感器模式。当 `k60_mode_plans_equivalent_bridge` 检测到新旧计划的扩展档位令牌不一致时，强制返回 `0`（不等价），迫使 CP 重建输出尺寸与对焦网格。

---

## 5. 扩展格式硬件坏点重投影（Bad-Pixel Mapping）

### 问题与实现原理

- **失配原因**：SplitEE 左右窗口将传感器有效区域拆分为两个带重叠区的子窗口，原厂单路静态坏点表坐标直接套用会产生偏移，导致暗场 ISO 3200 下出现固定亮点。
- **重投影与缓存失效**：
  - 不内置任何固定坏点坐标，而是直接读取**本机自身的出厂坏点表与用户像素映射表**；
  - 按 `0x5002` SplitEE 左右窗口的实际裁剪起点、重叠宽度与缩放系数，将本机坏点实时重投影到左右子窗口坐标系；
  - 在切入或切出扩展格式时主动失效坏点校准缓存，强制硬件重新装载映射表（实测 4K Full / 3.5K HD ISO 3200 暗场 270 帧为 `0` 超阈亮点）。
