# Custom SA07 AF Model Training Knowledge Base (Architecture, Quantization, Pitfalls & End-to-End SOP)

[简体中文](../sa07-af-training-guide.md) | English | [Back to Technical Index](README.md) | [Plugin Container & Hot-Reload Architecture](custom-af-model-sa07.md)

> **Target Baseline**: Sony ILCE-7M4 (CXD90057 / Official Ver. 6.02)  
> **Public Source**: [src/sa07_af/](../../../src/sa07_af/README.md) (training, codec & verification) + [src/af_plugin/pack_afm.py](../../../src/af_plugin/pack_afm.py) (`AFM1 v1` packing & invariant checks)

This knowledge base is a practical handbook for developers training **brand-new custom subject-detection models** (cars, airplanes, trains, motorcycles, insects, wildlife, etc.) for ILCE-7M4. It covers **SA07 neural-network topology, fixed-point quantization rules, the proven `SA_AED2_SA07 v1` QAT training recipe, battle-tested pitfall root causes, verified reference metrics, end-to-end reproduction commands, and a 4-step checklist for adapting new subject classes**.

---

## 1. On-Camera SA07 AF Architecture & Host Slot Selection

Real-time subject/eye detection on ILCE-7M4 runs on the CP-scheduled **`SA07` neural-network engine**, dynamically loading quantized fixed-point dictionaries from `/usr/sabin/*.bin` and evaluating multi-scale sliding windows over the LiveView luma pyramid:

```mermaid
flowchart LR
    LV["ISP LiveView<br/>5-Level YUV422 Pyramid (8-bit Luma Y)"] --> AED2["Primary Custom Host: SA_AED2_SA07<br/>Dual-Dict Parallel (dicA 3 cores / dicB 2 cores)<br/>OV1..OV8 HardSwish + T3 SE + 9 Heads<br/>ARM s2f LUT + OV9 Q7 Stage-2"]
    LV --> BED["Lightweight Custom Host: SA_BED__SA07<br/>Single-Dict 40-Scale Sliding Window<br/>OV1..OV7 LReLU + 5 Passthrough Heads<br/>OV8 Q11 Stage-2"]
    AED2 --> GATE["CP Gating & Tracking<br/>Init >= 0.98 · Track >= 0.60<br/>Anchor >= 0.80 · Symmetry Ratio"]
    BED --> GATE
    GATE --> AFC["AF-C Continuous Tracking & EVF/LCD Box Rendering"]
```

### 1.1 `AED2` (Primary Recommended) vs. `BED` (Lightweight)

> **Clarification**: Both Bird (`BED`) and Animal (`AED2`) run **full-frame multi-scale sliding-window CNNs** with no fixed upstream detector. Both coexist via [libaf.so](custom-af-model-sa07.md); choose based on capacity, multi-view specialization, and threshold tuning flexibility:

| Dimension | `SA_AED2_SA07` (Animal Host — **Primary**) | `SA_BED__SA07` (Bird Host — **Lightweight**) |
| :--- | :--- | :--- |
| Payload Size | `1,029,192 B` (4 files: `2×84` tensors + `OV9` + dual `s2f`) | `538,860 B` (2 files: `76` tensors + `OV8`) |
| Multi-View Capacity | **Dual-dictionary specialization** (`dicA` front/rear/3-4, `dicB` side/3-4) | Single dictionary covering 360° |
| Activations & Attention | **`HardSwish`** + **per-channel `T3` SE shifts** + 9 output heads | `LeakyReLU(0.01 / 0.30)` + layer SE + 5 output heads |
| Stage-2 Output Scale | `OV9` `FA` in **`Q7` (`128 = 1.0`)** | `OV8` `FA` in **`Q11` (`2048 = 1.0`)** |
| Threshold Calibration | **Independent dual `s2f` LUTs**: retune day/night lock thresholds without retraining | No `s2f`; raw sigmoid probabilities go straight to CP |
| Packer Flag | `pack_afm.py --slot aed2` (`host_slot = 4`) | `pack_afm.py --slot bed` (`host_slot = 1`) |

### 1.2 Mandatory CP Runtime Gates

- **Zero-Tolerance Clamp Error (`clampErr`)**: The on-camera runtime enforces zero tolerance for intermediate saturation—**any layer hitting `int16`/table clamp triggers `clampErr` and zeroes out the detection score**. This is the #1 cause of models with high offline AUC failing to lock on-camera.
- **Typical Tracking Thresholds**:
  - Initial acquisition: `face_score >= 0.98` (raw logit `>= +3.89` without `s2f`);
  - Continuous tracking hold: `face_score >= 0.60`;
  - Left/right anchor (eye/headlight/nose) score: `l_score / r_score >= 0.80` (logit `>= +1.39`);
  - Symmetry check: `min(dist(el, nose), dist(er, nose)) / max(dist(el, nose), dist(er, nose))` governs tracking box stability.

---

## 2. SA07 Fixed-Point Arithmetic & Tensor Layout Contracts

### 2.1 Fixed-Point Math & Zero-Saturation Rules
- **Numeric Types**: Activations, weights, and biases are signed **`int16` (`[-32768, 32767]`)** with signed **`int32`** MAC accumulators. Exported weights MUST satisfy:
  1. Zero `int32` accumulator overflow;
  2. Zero intermediate `int16` / `T2` clamp saturation (**`0.000000%`** across bit-exact `int64` simulation).
- **Conv / FC Fixed-Point Kernel**:
  $$\text{acc} = \sum (x \cdot w) + (b \ll b_{\text{sh}}), \quad y = \left\lfloor \frac{\text{acc} + 2^{o_{\text{sh}}-1}}{2^{o_{\text{sh}}}} \right\rfloor, \quad \text{out} = \operatorname{clamp}(\operatorname{act}(y), \text{cl}_{\text{lo}}, \text{cl}_{\text{hi}})$$
- **Fixed-Point Activations**:
  - `LeakyReLU(0.01)` (`BED` backbone & `BED/AED2` Stage-2): `(y * 41943 + 2^21) >> 22`;
  - `LeakyReLU(0.30)` (`BED OV7` 5-branch): `(y * 39322 + 2^16) >> 17`;
  - **`HardSwish` (`AED2 OV1..OV8`)**: $y_{\text{hs}} = (y \cdot \operatorname{clamp}(y + a,\ 0,\ b_2)) \gg s$.
    > **Critical PyTorch Pitfall**: `torch.clamp(y + a, 0, b2)` is already differentiable (derivative 1 inside, 0 outside). **Never** wrap this clamp in an STE—doing so injects large sign-inverted gradients from the `y < -a` dead zone and ruins convergence (see [aed2_stage1.py](../../../src/sa07_af/sa07/aed2_stage1.py)).
- **Zero-Padding Alignment Invariants** (enforced by `pack_afm.py --check-invariants`):
  - `3×3` kernels use `PAD4` (`[OC, IC, 3, 4]`): column 3 MUST be `0`;
  - `5×5` kernels use `PAD8` (`[OC, IC, 5, 8]`): columns 5..7 MUST be `0`;
  - Unused padding lanes on non-4/8-aligned biases and `1×1`/FC tensors (`6/8`, `18/20`, `30/32`, `42/44`, `60/64`, `150/152`, `1350/1352`) MUST be `0`.

---

## 3. `AED2` vs. `BED` Binary Layouts & Head Polarity

### 3.1 `SA_AED2_SA07` Dual-Dictionary Layout (`1,028,032 B` + dual `580 B` `s2f`)

```text
0x000000 ┌──────────────────────────────────────────────────────────────┐
         │ dicA Stage-1: 84 weight/bias tensors (mode=2, 3 cores)       │  482,840 B
0x075E18 ├──────────────────────────────────────────────────────────────┤
         │ dicA metadata tables: T2 (clamp) + T3 (ch-shift) + T4 (shift)│    4,422 B
0x076F5E ├──────────────────────────────────────────────────────────────┤
         │ dicB Stage-1: 84 weight/bias tensors (mode=3, 2 cores)       │  482,840 B
0x0ECD76 ├──────────────────────────────────────────────────────────────┤
         │ dicB metadata tables: T2 + T3 + T4 (may reuse dicA Q12 table)│    4,422 B
0x0EDEBC ├──────────────────────────────────────────────────────────────┤
         │ Stage-2 (OV9): 15 tensors (L0..L4, ID_k, FA[Q7], FB) + 696 B │   53,432 B
0x0FAF74 ├──────────────────────────────────────────────────────────────┤
         │ Tail padding (76 B, keep unmodified)                         │       76 B
0x0FAFC0 └──────────────────────────────────────────────────────────────┘
```

- **Reusing `dicA` Q12 Tables for `dicB`**: Stock `dicB` uses tighter `OV8 FC1` shift/clamp tables that saturate easily when fine-tuning new classes. Because `dicA` and `dicB` execute identical inference code, copying `dicA`'s clean Q12 `T2/T3/T4` tables to `dicB` is 100% valid and eliminates `dicB OV8 FC1` saturation.
- **`OV9` (Q7) vs. `BED OV8` (Q11)**: `AED2 OV9` outputs `FA` in **`Q7` (`128 = 1.0`)**, `16×` smaller than `BED OV8` (`Q11 = 2048`). Always set `fa_q_out = 7` when training `OV9`.
- **Dual `s2f` Calibration LUTs (`580 B` each)**: `8 × (float32 thr, uint16 start, uint16 n_steps)` (`64 B`) + `129 × float32 lut` (`516 B`), verified monotonic non-decreasing across all `65,537` Q16 input points via `fit_s2f_table()` and `eval_s2f_exact()`.

### 3.2 Output Head Polarity Comparison (Critical!)

| Meaning | `SA_AED2_SA07` (Primary) | `SA_BED__SA07` (Lightweight) |
| :--- | :--- | :--- |
| Overall confidence `face_score` | **`H0`** (mapped via `s2f`) | **`Head4`** (direct sigmoid) |
| Viewer-LEFT anchor score `l_score` | **`H1`** | **`Head1[1]`** (second) |
| Viewer-RIGHT anchor score `r_score` | **`H2`** | **`Head1[0]`** (first) |
| Left/Right anchor coordinates | **`H3 = [elx, ely, erx, ery]`** (**LEFT first, RIGHT second**) | **`Head0 = [erx, ery, elx, ely]`** (**RIGHT first, LEFT second**) |
| Center / nose anchor | **`H5 = [nx, ny]`** | **`Head2 = [nx, ny]`** + `Head3 = [n_score]` |
| Pose / unused heads | `H6..H8` (roll/yaw/pitch); zero-clamp `H4` | None |

---

## 4. Proven `SA_AED2_SA07 v1` QAT Training Methodology (8 Core Rules)

Validated end-to-end on both **`Car 2026`** and **`Airplane 2026`**:

1. **Viewer-Space Symmetric 3-Anchor Geometry + Dual-View Overlap**:
   - Define `el` (viewer-left), `er` (viewer-right), and `nose` (center) so `elx < erx` and `dist(el, nose) / dist(er, nose) ≈ 1.0`;
   - Specialize `dicA` (3 cores) on compact/front/rear/3-4 views and `dicB` (2 cores) on elongated/profile/3-4 views with **~35%–38% aspect-ratio overlap** for seamless handoff during turns.
2. **Zero-Leak 3-Way Split & Cross-Class Biological Washing**:
   - Split strictly by source image ID into `tr / va / locked_test` with crop-level **MD5 deduplication (0 overlap)**;
   - Always include 4 negative classes: ① same-scene background (`IoU < 0.05`); ② shifted/cropped partial objects (forces unimodal peak); ③ verified zero-target scenes; ④ **cross-class biological washing negatives** (animals/birds/faces) to erase residual stock activations.
3. **Three Polarity Safeguards**:
   - Run `_verify_official_polarity()` at startup to verify `mean(elx) < mean(erx)`;
   - Horizontal flips MUST mirror `x' = 1 - x` **and swap `(el, H1) ↔ (er, H2)`** (`lr_order_ok ≈ 1.0`);
   - Apply 15% single-side half-image occlusion with decoupled `H1/H2` supervision (`0` for occluded side, `1` for visible side) so left/right heads remain independent.
4. **Anti-Shortcut Low-Light & Dual-Bright-Spot Hardening**:
   - Adding headlight/strobe blooms only to night positives teaches the CNN a "dual bright dot" shortcut that false-locks onto streetlights and windows;
   - Inject synthetic 1–3 bright spots/lamps into **35% of dark negatives** and enforce **`0.0%` false-lock rate (`s2f >= 0.98`)** on a dedicated 500-image dark-dual-dot adversarial test suite.
5. **3-Round Persistent Zero-Target Sliding-Window Hard-Negative Mining**:
   - `R1 (12 ep)` → `Mine1 (20k)` → `R2 (10 ep)` → `Mine2 (20k)` → `R3 (8 ep)`;
   - **Strict Rule**: Mine **only** from verified zero-target negative images (multi-scale, border-straddling, darkened)—never from images containing the target class (prevents unlabeled background instances from poisoning negatives).
6. **Exact QAT & Per-Tensor Scaled Learning Rates**:
   - Disable TF32 (`allow_tf32 = False`), use `AdamW(weight_decay=0.0)` with per-tensor amplitude-scaled learning rates, and interleave extreme synthetic stress inputs (black/white/checkerboard/stripes/dual-lamps/noise) every 5 steps with layerwise saturation-margin penalties.
7. **`OV9` Q7 Stage-2 Refinement + Split-Pool `s2f` Calibration**:
   - Mine ~28k real Stage-1 hard-negative anchor patches alongside day/night positives to train `OV9` (`fa_q_out = 7`);
   - Calibrate dual `s2f` LUTs on an independent day + night-streetlight full-frame validation pool and verify monotonicity across all 65,537 Q16 codes.
8. **Bit-Exact `int64` & Physical-Degradation Blind Gates**:
   - Exported binaries must pass [verify_2026_exports.py](../../../src/sa07_af/verify_2026_exports.py) and `pack_afm.py verify --check-invariants --strict-filename` with zero `int64` overflow, `0.000000%` saturation, and orthogonal noise/defocus/JPEG/vignetting blind tests.

---

## 5. Pitfall Troubleshooting Matrix

| Symptom | Root Cause | Built-In Fix / Safeguard |
| :--- | :--- | :--- |
| Reversed L/R boxes or stalled transfer | `AED2 H3` is Left-first while `BED Head0` is Right-first, or `hflip` missed `H1/H2` swap | `_verify_official_polarity()` startup assert + `lr_order_ok == 1.0` |
| Exploding gradients in early epochs | Wrapped `HardSwish`'s `torch.clamp` in STE (inverted dead-zone gradients) | Use native differentiable `torch.clamp` directly (never STE) |
| High offline AUC but zero boxes on camera | Intermediate layer exceeded `±32768` or T2 clamp, triggering `clampErr` score zeroing | 5-suite bit-exact `int64` `0.000000%` saturation gate + `dicB` reusing `dicA` Q12 tables |
| False-locks onto streetlights/windows at night | Added bright blooms only to night positives ("dual-dot shortcut") | Inject bright blobs into 35% dark negatives + 500-image `0%` adversarial gate |
| AUC drops sharply after hard-negative mining | Mined sliding windows from images containing unlabeled target instances | **Mine exclusively from verified zero-target negative images** |
| Struggles to cross `0.98` acquisition bar | Quadratic penalty on hard negatives compressed head logit scale | Linear hinge margin loss + split-pool `s2f` calibration |
| `AED2` Stage-2 over-confirms at night | Trained `OV9` with `BED` Q11 (`2048`) target scale or lacked Stage-1 hard-neg patches | Lock `fa_q_out = 7` (`128`) + 28k Stage-1 hard-neg patches |

---

## 6. Published Reference Model Benchmarks (Locked Blind Test Sets)

| Metric | **`Car 2026 · AED2 v1`** (`car_aed2_2026.afm`) | **`Airplane 2026 · AED2 v1`** (`airplane_aed2_2026.afm`) |
| :--- | :--- | :--- |
| Blind Clean AUC (`dicA / dicB`) | `0.9533 / 0.9455` | `0.9685 / 0.9770` |
| Low-Light / Dusk + Defocus AUC | `0.8830 / 0.8856` | `0.9000 / 0.9413` |
| Anchor Localization Error (MAE) | `3.10 px / 2.95 px` | `2.78 px / 2.76 px` |
| Full-Frame Tracking Rate (Day / Low-Light) | `96% / 94%` | `96.3% / 96.3%` |
| 500 Dark-Dual-Dot False Lock (`s2f >= 0.98`) | **`0.0%`** (0/500) | **`0.0%`** (0/500) |
| Bit-Exact `int64` Overflow / Saturation | **`0 / 0.000000%`** | **`0 / 0.000000%`** |
| Package Size / SHA-256 Prefix | `1,029,916 B` / `5555e8b3042a...` | `1,029,928 B` / `81e492cf49b5...` |

---

## 7. End-to-End Reproduction & `.afm` Packaging SOP

> **Prerequisites**: Windows / Linux with a CUDA GPU (≥ 8 GB VRAM recommended) and your own read-only Sony Ver. 6.02 `nflasha15/sabin/` extraction (9 stock dictionaries placed under `build/official/extracted/nflasha15/sabin/` or configured via `src/sa07_af/paths.py`). Large runtime directories live under `build/af_trainer/` (overridable via `SA07_AF_WORK_ROOT`).

### Step 1: Initialize Environment & Verify 0-Byte Lossless Codec Round-Trip
```powershell
.\src\sa07_af\setup_env.ps1
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\sa07\codec.py --verify-all
```

### Step 2: Prepare Datasets (Car or Airplane Example)
```powershell
# Car pipeline: download COCO vehicles + zero-car negatives & build AED2 dual-view NPZs
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_bed_car_2026.py download --n-car 3800 --n-truck 700 --n-neg 1500 --workers 32
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_aed2_car_2026.py

# Airplane pipeline: download COCO aircraft + sky/bird distractors & build AED2 dual-view NPZs
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\datasets\fetch_aed2_airplane_2026.py
```

### Step 3: Run `SA_AED2_SA07 v1` QAT Training & `s2f` Calibration
```powershell
# Car dual-dict (supports --stage dicA / dicB / finish and --recalibrate-s2f)
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\train\sa07_aed2_car_2026.py --r1-epochs 12 --r2-epochs 10 --r3-epochs 8 --s2-epochs 36 --batch-size 256 --lr 0.0045

# Airplane dual-dict
.\build\af_trainer\.venv\Scripts\python.exe src\sa07_af\train\sa07_aed2_airplane_2026.py --r1-epochs 12 --r2-epochs 10 --r3-epochs 8 --s2-epochs 36 --batch-size 256 --lr 0.0045
```

### Step 4: Pack `.afm` (`AFM1 v1`) & Run Strict Invariant Checks
```powershell
python -B src/af_plugin/pack_afm.py pack `
  --slot aed2 `
  --aed2-dic1 build/af_trainer/exports/aed2_dic1_car_2026_qat.bin `
  --aed2-dic2 build/af_trainer/exports/aed2_dic2_car_2026_qat.bin `
  --aed2-dica-s2f build/af_trainer/exports/aed2_dica_s2f_car_2026.bin `
  --aed2-dicb-s2f build/af_trainer/exports/aed2_dicb_s2f_car_2026.bin `
  --name "Car" --desc "Detects cars and vehicles (AED2 v1)." `
  --badge "CAR" --author "YourName" --model-ver "1.0" `
  --subject-class car_train --prefer-stock-icon `
  --name-sc "汽车" --desc-sc "检测汽车与车辆目标（AED2 v1 双字典）。" `
  --name-tc "汽車" --desc-tc "偵測汽車與車輛目標（AED2 v1 雙字典）。" `
  --name-ja "車" --desc-ja "自動車・車両を検出します（AED2 v1）。" `
  --out build/af_trainer/exports/car_aed2_2026.afm `
  --manifest build/af_trainer/exports/car_aed2_2026.afm.json

# Verify CRC-32, SA07 zero-padding & table invariants, s2f range, and ASCII filename
python -B src/af_plugin/pack_afm.py verify build/af_trainer/exports/car_aed2_2026.afm --check-invariants --strict-filename
```

### Step 5: Copy to Card & Import On-Camera
1. Copy the verified `*.afm` file to **SD `/PRIVATE/SONY/PRO/AF/`** or **CFexpress Type A `/SONY/PRO/AF/`**;
2. Open `Focus → Manage AF Models → Import` on-camera to store it in `/cert/af/` (up to 16 models);
3. Select the imported model directly inside Sony's native **Subject Detection Target** list, Fn menu, or custom key; switch back to stock options anytime to restore factory dictionaries immediately.

---

## 8. 4-Step Checklist for Adapting Any New Subject Class

Use [fetch_aed2_car_2026.py](../../../src/sa07_af/datasets/fetch_aed2_car_2026.py) or [fetch_aed2_airplane_2026.py](../../../src/sa07_af/datasets/fetch_aed2_airplane_2026.py) as a template for trains, motorcycles/helmets, insects, boats, or specific pets by modifying just 4 parts:

1. **Class IDs & Pure-Negative Exclusion**: Update positive category IDs and exclude both the target class and visually similar classes from `role == "neg"` images;
2. **3-Anchor Geometry & Aspect Split**: Preserve viewer-space `elx < erx` and `~1.0` symmetry ratio, splitting `dicA` (compact/front-rear) and `dicB` (elongated/profile) with a `~35%` aspect overlap band;
3. **Cross-Class Washing + Domain Distractors**: Keep animal/bird/face washing negatives and add domain-specific distractors (e.g., birds/kites in sky for aircraft, trackside signals for trains, streetlights for cars);
4. **Icon & Metadata Binding**: `--prefer-stock-icon` binds stock `70×60` icons for `car_train`, `airplane`, and `insect`; other classes can embed custom `AFMI` artwork via `--icon <png>` or auto-synthesize an on-camera badge via `--badge <1..3 ASCII>`.
