# AP/CP 通信协议、零 UXC 菜单注入与模式隔离

简体中文 | [English](en/ap-cp-protocol-and-menu.md) | [技术索引](README.md)

本文说明 `appFw.so` 如何在**不修改任何 UXC 菜单资源文件**的前提下注入独立「扩展格式」菜单、经 `0x4000` 消息向 CP 传递档位标记，以及在 `v6.03-beta2` 中如何实现照片模式与直接录像（Direct Rec）的严格隔离。

---

## 1. 零 UXC 动态菜单注入与跨核过程架构图

```mermaid
flowchart LR
    INIT["菜单工厂初始化 (0x17379B0)"] --> BUILD["构造 menu=1567 / rows 5593..5596 @ ext_state (0x8F60000)"]
    BUILD --> REG["调用原厂 7 组注册表插入电影图像质量页"]
    REG --> USER["用户选档 (4K Full / 3.5K OG / 3.5K HD)"]
    USER --> CHK{"ext_is_movie_mode() ? (拨盘=电影 && 非DirectRec)"}
    CHK -- "否 (照片/DirectRec/S&Q)" --> STOCK["保持原厂格式与原厂 Log (selected=0)"]
    CHK -- "是 (Movie)" --> LAZY["边界延迟恢复 ext_active_movie_or_restore()"]
    LAZY --> W1["下发 0x4063 / 0x40A2=非裁切 & 0x40A3=0"]
    W1 --> W2["下发 0x4000 + 尾字节令牌 (0xA6 / 0xA7 / 0xA8)"]
    W2 --> CP["CP 捕获令牌 -> 递增 mode_epoch -> 切入 0x5002 管线"]
```

### 实现要点

传统改菜单方案需要解包、重编并校验庞大的 UXC 资源包，风险高且难以逐字节差分审阅。本项目采用**纯运行期注册（Zero-UXC）**方案：

- **复用原厂底层容器格式**：
  - `XAVC HS 4K Full`（`ITEM_FULL = 5594`）与 `XAVC HS 3.5K OG`（`ITEM_OG = 5595`）复用原厂 `format = 6`（XAVC HS 4K，HEVC 10-bit 5 档码率）；
  - `XAVC S 3.5K HD`（`ITEM_FHD = 5596`）复用原厂 `format = 8`（XAVC S HD，H.264 50M 4:2:2 10b / 50M 4:2:0 8b / 25M 4:2:0 8b），使其记录设置、HUD 图标、MP4 封装与机内回放 100% 走原厂路径。
- **动态注册菜单页与选项行**：
  - 在 `appFw.so` 菜单工厂初始化阶段（VA `0x17379B0` / `0x1C15C18`），基于原厂页面模板 `ext_page_template[24]` 与行模板 `ext_row_template[16]`，在自有 BSS 结构体 `ext_state`（`@ 0x8F60000`，`<= 4096 B`）中构造独立页面 `menu = 1567`（`raw_page = 1589`）及 4 行选项（`5593` 隐藏箭头占位 + `5594..5596` 三档扩展格式），调用原厂 `ext_insert_page` / `ext_insert_item` / `ext_insert_parent` 等 7 个注册表插入函数挂入电影模式「图像质量」页。
  - 原厂「文件格式」（`menu = 34`）的 5 行原厂选项保持原样不动；当任一扩展档位激活时，主菜单中「文件格式」行显示原厂 `>` 箭头（`0x0200871F`），用户一旦进入并确认任一原厂格式（VA `0x1CD2F40`），立即清除 `ext_state.selected` 与持久化偏好，平滑退回原厂。

```c
typedef struct {
    u32 ready;         /* 0=未初始化, 2=菜单与状态就绪 */
    u32 av_patched;    /* AV-CAM.BIN 内存热补丁完成标记 */
    u32 selected;      /* 当前生效扩展档位: 0=原厂, 1=4K Full, 2=3.5K OG, 3=3.5K HD */
    u32 preference;    /* 持久化的用户偏好档位（跨照片/S&Q 切换保留） */
    u64 mpr_og_flag;   /* 经 GOT + ELF PH1.p_memsz 校验后的 libmpr+0x45EE80 指针 */
    u64 page[24];      /* 动态构造的 menu=1567 页面描述符 */
    u64 rows[4][16];   /* 4 个菜单项描述符 (5593..5596) */
} State;               /* 固定驻留于 PT_LOAD[1] 尾 BSS 0x8F60000 */
```

---

## 2. AP → CP 跨核 `0x4000` 扩展标记协议

AP 侧在构建发往 CP 的 20 字节 `0x4000`（`SetMovieFormat`）配置消息时（VA `0x35F8DF8`），不改变原有字段偏移，仅在尾部预留字节写入档位令牌：

| 扩展档位 | AP 基础格式 | `0x4000` 尾字节令牌 | CP 目标输出 |
| --- | --- | --- | --- |
| 原厂格式 | 原厂值 | `0x00`（未标记） | 原厂管线 |
| `XAVC HS 4K Full` | `format = 6` (HEVC) | `0xA6` | `3840×2160` (16:9) |
| `XAVC HS 3.5K OG` | `format = 6` (HEVC) | `0xA7` | `3456×2304` (3:2) |
| `XAVC S 3.5K HD` | `format = 8` (H.264) | `0xA8` | `1920×1080` (16:9) |

CP 侧在 `0x4000` 解析起止点（VA `0x30448A`、`0x3044F8`、`0x7D50FA`、`0xA21E3A`）同时兼容 NTSC（`sysfr = 0`）与 PAL（`sysfr = 1`），捕获令牌后递增 `mode_epoch` 并同步至 VSYNC 工作快照。

---

## 3. 照片模式与直接录像（Direct Rec）隔离状态机（`v6.03-beta2`）

### 曾经存在的两类竞态问题

1. **Still → Movie / Direct Rec 时序反转**：
   进入照片模式会清空 `ext_state.selected`（但保留 `preference` 以便回到电影模式恢复）。当用户在照片模式下按 REC 触发**直接录像（Direct Rec）**或拨回电影模式时，原厂 `enter_rec_movie_mode_proc` 会先发送 `0x4063`（内含 `0x40A2 SetAPSCMode`），**后**发送 `0x4000`（`SetMovieFormat`）。若 `ext_apsc_wire` 读取到尚未恢复的 `selected == 0`，原厂 4K60 排他规则会先向 CP 推送 `0x40A2 = 2`（APS-C ON），导致 CP 提前自注入 `0x40A3 = 1` 引发瞬态裁切闪屏。
2. **照片模式直接录像串扰**：
   在照片模式下按 REC 直接录像时，用户期望的是标准原厂直接录像，不应静默套用电影模式下的扩展格式或 Log 拍摄参数。

### `v6.03-beta2` 核心实现逻辑

在 `ap_ext_menu.c` 中引入双全局变量判定函数 `ext_is_movie_mode()`，结合模式拨盘与直接录像状态位：

```c
/* 全局实时模型变量（经 appFw.so 构造函数与 getter 核实）:
 *   ext_still_movie_switch @ 0x8002328: 0 = 照片拨盘, 1 = 电影/S&Q 拨盘
 *   ext_direct_rec         @ 0x7FE28D8: 0 = 处于照片直接录像, 1 = 非直接录像
 *   ext_exposure_mode      @ 0x8002E68: 电影曝光模式位掩码 0x83E0 */
static u32 ext_is_movie_mode(void) {
    u32 exp = ext_exposure_mode;
    return ext_still_movie_switch != 0U &&
           ext_direct_rec != 0U &&
           exp <= 15U && (((0x83E0U >> exp) & 1U) != 0U);
}
```

配合三条状态机护栏：

1. **照片与直接录像彻底关闭扩展格式与 Log**：
   - 开机加载侧车配置 `ext_load_sidecar()` 仅在 `ext_is_movie_mode()` 为真时恢复扩展档位；
   - `ap_lut_uipc.c` 的 `is_log_isp_active()` 同样校验 `g_still_movie_switch != 0 && g_direct_rec != 0`，确保照片模式与直接录像绝不注入 S-Log3 ISP / Base ISO 800 或 LUT。
2. **Movie → Still `pre-0x3003` 过渡期保活**：
   在电影切照片尚未完成 `0x3003` 切换前的窗口内保留 `0x4000` 扩展标记，避免中途发包将正在排空的电影管线切回 S35。
3. **低频配置边界延迟恢复（`ext_active_movie_or_restore()`）**：
   在低频配置边界钩子（`ext_apsc_wire`、`ext_frame_size_wire`、`ext_prepare_format_input`）中，若 `ready == 2` 且 `ext_is_movie_mode()` 为真而 `selected == 0`、但 `preference != 0`，则先就地恢复 `selected`，确保 `0x4063/0x40A2` 与 `0x40A3` 下发时即携带正确的全画幅非裁切状态；同时保持逐帧钩子无副作用。
