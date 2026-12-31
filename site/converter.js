(() => {
  "use strict";

  const PYODIDE_INDEX = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/";
  const PY_MODULES = [
    "__init__.py",
    "clk_icon.py",
    "clk_format.py",
    "rom_tables.py",
    "camdev_sim.py",
    "clk_fit.py",
    "clk_convert.py",
    "clk_profile_import.py",
  ];

  let pyodide = null;
  let pyLoadingPromise = null;
  let convMode = "to-clk"; // "to-clk" | "from-clk"
  let selectedFile = null;
  let lastClkBytes = null;
  let lastClkStem = "custom_look";
  let lastPreviewFile = null;
  let lastPreviewBeforeUrl = null;

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function appendLog(line) {
    const el = $("conv-log");
    if (!el) return;
    el.textContent = (el.textContent === "等待选择文件..." ? "" : el.textContent + "\n") + line;
    el.scrollTop = el.scrollHeight;
  }

  function setEngineBadge(state, text, hint) {
    const badge = $("py-status-badge");
    badge.className = `engine-badge ${state}`;
    badge.textContent = text;
    if (hint) $("py-status-desc").textContent = hint;
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      if (document.querySelector(`script[src="${src}"]`)) return resolve();
      const s = document.createElement("script");
      s.src = src;
      s.onload = resolve;
      s.onerror = () => reject(new Error(`加载脚本失败: ${src}`));
      document.head.appendChild(s);
    });
  }

  function setConvMode(mode) {
    convMode = mode === "from-clk" ? "from-clk" : "to-clk";
    const isRev = convMode === "from-clk";

    $("mode-to-clk").classList.toggle("active", !isRev);
    $("mode-from-clk").classList.toggle("active", isRev);
    $("conv-opts-forward").hidden = isRev;
    $("conv-opts-reverse").hidden = !isRev;
    $("btn-dcp-to-xml").hidden = isRev;

    $("conv-drop-title").innerHTML = isRev
      ? "点击选择，或把 α7 IV 的 <code>.clk</code> 滤镜拖到这里（拖入其他格式会自动切换为做成相机滤镜）"
      : "点击选择，或把 <code>.xmp</code> / <code>.dcp</code> / <code>.xml</code> / <code>.cube</code> / <code>.json</code> / <code>.bin</code> 拖到这里";

    $("btn-run-convert").textContent = isRev ? "开始导出所选格式" : "开始生成相机 .clk";
    updateActionButtons();
  }

  function updateActionButtons() {
    const runBtn = $("btn-run-convert");
    const xmlBtn = $("btn-dcp-to-xml");
    if (!selectedFile) {
      runBtn.disabled = true;
      xmlBtn.disabled = true;
      return;
    }
    const ext = selectedFile.name.split(".").pop().toLowerCase();
    if (convMode === "from-clk") {
      runBtn.disabled = ext !== "clk";
      xmlBtn.disabled = true;
    } else {
      runBtn.disabled = ext === "clk";
      xmlBtn.disabled = ext !== "dcp";
    }
  }

  async function ensurePyodide() {
    if (pyodide) return pyodide;
    if (pyLoadingPromise) return pyLoadingPromise;

    pyLoadingPromise = (async () => {
      const initBtn = $("btn-init-pyodide");
      initBtn.disabled = true;
      setEngineBadge("loading", "正在加载本地组件...", "正在下载浏览器端计算与图像处理组件，请稍候...");
      appendLog("[初始化] 正在加载浏览器计算环境 (Pyodide v0.26.4)...");

      await loadScript(`${PYODIDE_INDEX}pyodide.js`);
      const py = await window.loadPyodide({ indexURL: PYODIDE_INDEX });

      appendLog("[初始化] 正在加载 NumPy 与图像处理库...");
      await py.loadPackage(["numpy", "pillow"]);

      appendLog("[初始化] 正在载入本地色彩转换模块...");
      py.FS.mkdirTree("/work/tools/clk");
      py.FS.writeFile("/work/tools/__init__.py", "");
      for (const mod of PY_MODULES) {
        const resp = await fetch(`py/clk/${mod}`);
        if (!resp.ok) throw new Error(`无法加载 py/clk/${mod} (HTTP ${resp.status})`);
        const code = await resp.text();
        py.FS.writeFile(`/work/tools/clk/${mod}`, code);
      }

      await py.runPythonAsync(`
import sys, io, json, math, re, base64
from pathlib import Path
if "/work" not in sys.path:
    sys.path.insert(0, "/work")

import numpy as np
from PIL import Image
from tools.clk.clk_format import (
    ClkRecipe, FLAG_ENABLE_CC1, FLAG_ENABLE_DEVGMA, FLAG_ENABLE_DEVLMX,
    FLAG_ENABLE_DEVLUT, FLAG_HAS_SLIDERS, FLAG_LMX_3ILLUM, FLAG_MONOCHROME,
)
from tools.clk.camdev_sim import (
    default_daylight_illum,
    simulate_clk_on_linear_srgb,
    simulate_clk_on_st_srgb,
)
from tools.clk.clk_convert import convert_erlla_json, convert_r5cust4_bin
from tools.clk.clk_fit import fit_clk_recipe, load_cube_3d
from tools.clk.clk_profile_import import (
    export_clk_to_cube,
    export_clk_to_dcp,
    export_clk_to_xml,
    export_clk_to_xmp,
    export_dcptool_xml,
    load_and_fit_profile,
    load_dcp,
    load_dcptool_xml,
)

COLORCHECKER_24_SRGB = np.array([
    [115, 82, 68],   [194, 150, 130], [98, 122, 157],  [87, 108, 67],
    [133, 128, 177], [103, 189, 170], [214, 126, 44],  [80, 91, 166],
    [193, 90, 99],   [94, 60, 108],   [157, 188, 64],  [224, 163, 46],
    [56, 61, 150],   [70, 148, 73],   [175, 54, 60],   [231, 199, 31],
    [187, 86, 149],  [8, 133, 161],   [243, 243, 242], [200, 200, 200],
    [160, 160, 160], [122, 122, 121], [85, 85, 85],    [52, 52, 52],
], dtype=np.float64) / 255.0

def _rgb_to_xyz(r, g, b, w):
    def xy2XYZ(x, y): return np.array([x/y, 1.0, (1.0-x-y)/y], dtype=np.float64)
    P = np.column_stack([xy2XYZ(*r), xy2XYZ(*g), xy2XYZ(*b)])
    W = xy2XYZ(*w)
    return P * np.linalg.solve(P, W)[None, :]

_M_SG3C = np.linalg.inv(_rgb_to_xyz((0.640,0.330),(0.300,0.600),(0.150,0.060),(0.3127,0.3290))) @ _rgb_to_xyz((0.766,0.275),(0.225,0.800),(0.089,-0.087),(0.3127,0.3290))

def _slog3_to_lin(x):
    c = x * 1023.0
    hi = np.power(10.0, (c - 420.0) / 261.5) * 0.19 - 0.01
    lo = (c - 95.0) * 0.01125 / (171.2102946929 - 95.0)
    return np.where(c >= 171.2102946929, hi, lo)

def _recipe_to_cube_str(recipe, title, size=17):
    ax = np.linspace(0.0, 1.0, size, dtype=np.float64)
    b, g, r = np.meshgrid(ax, ax, ax, indexing="ij")
    # Out-of-sRGB-gamut negative channels are clamped to 0.0 inside linear_srgb_to_camera_linear()
    lin_srgb = _slog3_to_lin(np.stack([r, g, b], axis=-1).reshape(-1, 3)) @ _M_SG3C.T
    day_illum = default_daylight_illum(recipe.flags)
    out = np.clip(simulate_clk_on_linear_srgb(lin_srgb, recipe, illum=day_illum), 0.0, 1.0)
    if recipe.flags & FLAG_MONOCHROME:
        y = 0.2126 * out[:, 0] + 0.7152 * out[:, 1] + 0.0722 * out[:, 2]
        out = np.stack([y, y, y], axis=-1)
    safe = re.sub(r'["\\r\\n]+', " ", title).strip()
    head = [
        "# Generated in-browser by A7 IV Color Lab",
        "# Input: Sony S-Log3 / S-Gamut3.Cine -> Output: Rec.709 / sRGB",
        f'TITLE "{safe}"',
        f"LUT_3D_SIZE {size}",
        "DOMAIN_MIN 0.0 0.0 0.0",
        "DOMAIN_MAX 1.0 1.0 1.0",
        "",
    ]
    body = [f"{rv:.6f} {gv:.6f} {bv:.6f}" for rv, gv, bv in out]
    return "\\n".join(head + body) + "\\n"

def _swatches_hex(recipe):
    day_illum = default_daylight_illum(recipe.flags)
    out = np.clip(simulate_clk_on_st_srgb(COLORCHECKER_24_SRGB, recipe, illum=day_illum), 0.0, 1.0)
    if recipe.flags & FLAG_MONOCHROME:
        y = 0.2126 * out[:, 0] + 0.7152 * out[:, 1] + 0.0722 * out[:, 2]
        out = np.stack([y, y, y], axis=-1)
    u8 = np.round(out * 255.0).astype(np.uint8)
    return [f"#{r:02x}{g:02x}{b:02x}" for r, g, b in u8]

def run_browser_convert(in_path, look_name, base_dcp_path, export_cube, orig_stem=""):
    p = Path(in_path)
    ext = p.suffix.lower()
    raw_in_stem = (orig_stem or "").strip() or p.stem
    metrics = {}
    warnings_list = []

    def _add_warns(ws):
        for w in (ws or []):
            if w and w not in warnings_list:
                warnings_list.append(w)

    if ext in (".dcp", ".xml", ".xmp"):
        recipe, report = load_and_fit_profile(
            p,
            name=look_name or None,
            base_dcp_path=Path(base_dcp_path) if base_dcp_path else None,
        )
        if not look_name and recipe.name == p.stem and raw_in_stem != p.stem:
            recipe.name = raw_in_stem[:24]
        if isinstance(report, dict):
            if isinstance(report.get("metrics"), dict):
                metrics = report["metrics"]
            elif isinstance(report.get("metrics_daylight"), dict):
                metrics = report["metrics_daylight"]
            _add_warns(report.get("warnings"))
            _add_warns(report.get("notes"))
        recipes = [recipe]
    elif ext == ".cube":
        lut = load_cube_3d(p)
        log_kw = re.search(
            r"(s-?log[23]?|f-?log2?|v-?log|c-?log[23]?|d-?log|l-?log|logc[34]?|n-?log|redlog|log3g10|acescct|davinci.*intermediate|sgamut)",
            f"{raw_in_stem} {lut.title or ''}",
            re.IGNORECASE,
        )
        if log_kw:
            _add_warns([
                f"检测到文件名或标题包含 Log 关键词（{log_kw.group(0)}）：在线 .cube 导入默认按 sRGB / Rec.709 色彩空间拟合，"
                "若输入为 Log 转换 LUT（如 S-Log3 / F-Log2 / V-Log），生成的机内 .clk 会出现严重灰雾或反差偏差，请确认输入是否为 sRGB .cube。"
            ])
        recipe, report = fit_clk_recipe(lut.evaluate, name=look_name or raw_in_stem)
        if isinstance(report, dict) and isinstance(report.get("metrics"), dict):
            metrics = report["metrics"]
        recipes = [recipe]
    elif ext == ".json":
        recipe = convert_erlla_json(p, name=look_name or None)
        if not look_name and recipe.name == p.stem and raw_in_stem != p.stem:
            recipe.name = raw_in_stem[:24]
        recipes = [recipe]
    elif ext == ".bin":
        recipes = convert_r5cust4_bin(p)
    else:
        raise ValueError(f"不支持的文件格式: {ext}")

    out_items = []
    for rec in recipes:
        if rec.icon is None:
            rec.with_default_icon()
        clk_bytes = rec.to_bytes()
        cube_text = _recipe_to_cube_str(rec, f"{rec.name} (A7M4 SLog3)", size=17) if export_cube else None
        out_items.append({
            "name": rec.name,
            "clk_b64": base64.b64encode(clk_bytes).decode("ascii"),
            "cube_text": cube_text,
            "swatches": _swatches_hex(rec),
            "flags": int(rec.flags),
        })

    return json.dumps({
        "items": out_items,
        "metrics": metrics,
        "warnings": warnings_list,
    }, ensure_ascii=False)

def run_browser_export_clk(clk_path, formats_json, camera_model, base_dcp_path):
    p = Path(clk_path)
    raw = p.read_bytes()
    recipe = ClkRecipe.from_bytes(raw)
    formats = json.loads(formats_json)
    cam = (camera_model or "Sony ILCE-7M4").strip() or "Sony ILCE-7M4"

    base_dcp = None
    if base_dcp_path:
        bp = Path(base_dcp_path)
        base_dcp = load_dcptool_xml(bp) if bp.suffix.lower() == ".xml" else load_dcp(bp)

    stem = re.sub(r"[^0-9A-Za-z_\\-\\u4e00-\\u9fff]+", "_", recipe.name or p.stem).strip("_") or "custom_look"
    raw_in_stem = p.stem[3:] if p.stem.startswith("in_") else p.stem
    cam_src = recipe.name if (recipe.name and recipe.name.isascii()) else raw_in_stem
    cam_stem = re.sub(r"[^0-9A-Za-z_\\-]+", "_", cam_src or "").strip("_") or "custom_look"
    exports = []
    warnings_seen = []
    primary_metrics = {}

    def _add_warn(ws):
        for w in (ws or []):
            if w not in warnings_seen:
                warnings_seen.append(w)

    for fmt in formats:
        if fmt == "xmp":
            out_p = Path(f"/tmp/{stem}.xmp")
            try:
                _, rep = export_clk_to_xmp(recipe, out_p, divisions=33, camera_model=cam)
                data = out_p.read_bytes()
            finally:
                out_p.unlink(missing_ok=True)
            m = rep.get("metrics") or {}
            _add_warn(rep.get("warnings"))
            if not primary_metrics:
                primary_metrics = m
            exports.append({
                "fmt": "xmp",
                "label": "Lightroom / ACR .xmp (33³)",
                "filename": f"{stem}.xmp",
                "mime": "application/rdf+xml",
                "b64": base64.b64encode(data).decode("ascii"),
                "bytes": len(data),
                "metrics": m,
            })
        elif fmt == "dcp":
            out_p = Path(f"/tmp/{stem}.dcp")
            try:
                _, rep = export_clk_to_dcp(recipe, out_p, base_dcp=base_dcp, camera_model=cam)
                data = out_p.read_bytes()
            finally:
                out_p.unlink(missing_ok=True)
            m = rep.get("metrics_daylight") or {}
            mw = rep.get("metrics_warm") or None
            _add_warn(rep.get("warnings"))
            if not primary_metrics:
                primary_metrics = m
            exports.append({
                "fmt": "dcp",
                "label": "Adobe .dcp" + (" (双光源)" if rep.get("dual_illuminant") else ""),
                "filename": f"{stem}.dcp",
                "mime": "application/octet-stream",
                "b64": base64.b64encode(data).decode("ascii"),
                "bytes": len(data),
                "metrics": m,
                "metrics_warm": mw,
            })
        elif fmt == "xml":
            out_p = Path(f"/tmp/{stem}.xml")
            try:
                _, rep = export_clk_to_xml(recipe, out_p, base_dcp=base_dcp, camera_model=cam)
                data = out_p.read_bytes()
            finally:
                out_p.unlink(missing_ok=True)
            m = rep.get("metrics_daylight") or {}
            mw = rep.get("metrics_warm") or None
            _add_warn(rep.get("warnings"))
            if not primary_metrics:
                primary_metrics = m
            exports.append({
                "fmt": "xml",
                "label": "dcpTool .xml" + (" (双光源)" if rep.get("dual_illuminant") else ""),
                "filename": f"{stem}.xml",
                "mime": "application/xml",
                "b64": base64.b64encode(data).decode("ascii"),
                "bytes": len(data),
                "metrics": m,
                "metrics_warm": mw,
            })
        elif fmt == "cube_srgb":
            out_p = Path(f"/tmp/{stem}_sRGB_33.cube")
            try:
                _, rep = export_clk_to_cube(recipe, out_p, size=33)
                data = out_p.read_bytes()
            finally:
                out_p.unlink(missing_ok=True)
            m = rep.get("metrics") or {}
            _add_warn(rep.get("warnings"))
            if not primary_metrics:
                primary_metrics = m
            exports.append({
                "fmt": "cube_srgb",
                "label": "sRGB 3D-LUT .cube (33³)",
                "filename": f"{stem}_sRGB_33.cube",
                "mime": "text/plain",
                "b64": base64.b64encode(data).decode("ascii"),
                "bytes": len(data),
                "metrics": m,
            })
        elif fmt == "cube_slog3":
            txt = _recipe_to_cube_str(recipe, f"{recipe.name} (A7M4 SLog3)", size=17)
            data = txt.encode("utf-8")
            exports.append({
                "fmt": "cube_slog3",
                "label": "S-Log3 视频 .cube (17³)",
                "filename": f"{cam_stem}_SLog3_17.cube",
                "mime": "text/plain",
                "b64": base64.b64encode(data).decode("ascii"),
                "bytes": len(data),
                "metrics": {},
            })

    return json.dumps({
        "recipe_name": recipe.name or p.stem,
        "stem": stem,
        "clk_b64": base64.b64encode(raw).decode("ascii"),
        "swatches": _swatches_hex(recipe),
        "flags": int(recipe.flags),
        "primary_metrics": primary_metrics,
        "exports": exports,
        "warnings": warnings_seen,
    }, ensure_ascii=False)

def run_dcp_to_xml(dcp_path):
    out_p = Path("/tmp/exported.xml")
    try:
        export_dcptool_xml(load_dcp(Path(dcp_path)), out_p)
        return out_p.read_text(encoding="utf-8")
    finally:
        out_p.unlink(missing_ok=True)

def run_browser_preview(clk_b64, img_path):
    clk_bytes = base64.b64decode(clk_b64)
    recipe = ClkRecipe.from_bytes(clk_bytes)
    im = Image.open(img_path).convert("RGB")
    im.thumbnail((1400, 1400))
    arr = np.asarray(im, dtype=np.float64) / 255.0
    day_illum = default_daylight_illum(recipe.flags)
    out = np.clip(simulate_clk_on_st_srgb(arr, recipe, illum=day_illum), 0.0, 1.0)
    if recipe.flags & FLAG_MONOCHROME:
        y = 0.2126 * out[..., 0] + 0.7152 * out[..., 1] + 0.0722 * out[..., 2]
        out = np.stack([y, y, y], axis=-1)
    out_im = Image.fromarray(np.round(out * 255.0).astype(np.uint8), mode="RGB")
    buf = io.BytesIO()
    out_im.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode("ascii")
`);

      pyodide = py;
      setEngineBadge("ready", "已就绪（纯本地运行）", "计算组件已加载完成，所有转换均在浏览器本地执行，文件不会上传。");
      appendLog("[就绪] 本地转换工具已准备好。");
      return py;
    })().catch((err) => {
      pyLoadingPromise = null;
      $("btn-init-pyodide").disabled = false;
      setEngineBadge("", "组件加载失败", err.message);
      appendLog(`[错误] ${err.message}`);
      throw err;
    });

    return pyLoadingPromise;
  }

  function b64ToBlob(b64, mime) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Blob([bytes], { type: mime });
  }

  function triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }

  function toAsciiFilenameStem(primary, fallback, defaultStem = "custom_look") {
    const clean = (s, stripExt) => {
      let str = String(s || "");
      if (stripExt) {
        str = str.replace(/\.(cube|dcp|xml|xmp|json|bin|clk)$/i, "");
      }
      return str
        .replace(/[^0-9A-Za-z_-]+/g, "_")
        .replace(/^[_-]+|[_-]+$/g, "")
        .replace(/_+/g, "_");
    };
    return clean(primary, false) || clean(fallback, true) || defaultStem;
  }

  function formatBytes(n) {
    if (n >= 1024 * 1024) return `${(n / 1024 / 1024).toFixed(2)} MB`;
    if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${n} B`;
  }

  function setSelectedFile(file) {
    selectedFile = file;
    const ext = file.name.split(".").pop().toLowerCase();
    // Auto-switch direction based on file extension
    if (ext === "clk" && convMode !== "from-clk") {
      setConvMode("from-clk");
    } else if (ext !== "clk" && convMode !== "to-clk") {
      setConvMode("to-clk");
    }
    $("conv-file-meta").textContent = `已选择：${file.name} (${formatBytes(file.size)})`;
    updateActionButtons();
    appendLog(`[已选文件] ${file.name}（${ext === "clk" ? "导出后期格式" : "转为相机 .clk"}）`);
  }

  function renderMetricsTiles(m) {
    const fmt = (v) => (typeof v === "number" && Number.isFinite(v) ? v.toFixed(2) : "—");
    $("conv-metrics").innerHTML = `
      <div class="metric-tile"><strong>${fmt(m.de2000_mean ?? m.mean_de ?? m.delta_e_mean)}</strong><span>平均色差 (ΔE00)</span></div>
      <div class="metric-tile"><strong>${fmt(m.de2000_p95 ?? m.p95_de ?? m.delta_e_p95)}</strong><span>95% 极值色差</span></div>
      <div class="metric-tile"><strong>${fmt(m.neutral_gray_de2000_mean ?? m.neutral_de2000_mean ?? m.gray_de)}</strong><span>灰阶色差</span></div>
      <div class="metric-tile"><strong>${fmt(m.skin_tone_de2000_mean ?? m.skin_de2000_mean ?? m.skin_de)}</strong><span>肤色色差</span></div>
    `;
  }

  function safeUnlinkFs(py, path) {
    if (!py || !path) return;
    try {
      py.FS.unlink(path);
    } catch (_) {
      // ignore if already removed
    }
  }

  function safeUploadFilename(filename, fallbackBase = "upload") {
    const dot = filename.lastIndexOf(".");
    const ext = dot > 0 ? filename.slice(dot).replace(/[^0-9A-Za-z.]/g, "") : "";
    const stemRaw = dot > 0 ? filename.slice(0, dot) : filename;
    const stemSafe = stemRaw
      .replace(/[^0-9A-Za-z._-]+/g, "_")
      .replace(/^[._-]+|[._-]+$/g, "")
      .replace(/_+/g, "_");
    return `${stemSafe || fallbackBase}${ext}`;
  }

  function renderWarnings(warnings) {
    const warnEl = $("conv-warnings");
    if (warnings && warnings.length) {
      warnEl.hidden = false;
      warnEl.innerHTML = `<strong>提示：</strong><br/>${warnings.map((w) => `• ${escapeHtml(w)}`).join("<br/>")}`;
    } else {
      warnEl.hidden = true;
    }
  }

  async function handleForwardConvert(py) {
    appendLog(`[转换中] 正在解析并计算 ${selectedFile.name}...`);

    py.FS.mkdirTree("/tmp/in");
    const safeInName = safeUploadFilename(selectedFile.name, "upload");
    const origStem = selectedFile.name.replace(/\.[^.]+$/, "").trim();
    const inPath = `/tmp/in/${safeInName}`;
    py.FS.writeFile(inPath, new Uint8Array(await selectedFile.arrayBuffer()));

    let basePath = "";
    const baseInput = $("conv-base-dcp");
    if (baseInput.files && baseInput.files[0]) {
      const bf = baseInput.files[0];
      basePath = `/tmp/base_${safeUploadFilename(bf.name, "base")}`;
      py.FS.writeFile(basePath, new Uint8Array(await bf.arrayBuffer()));
    }

    const lookName = $("conv-look-name").value.trim();
    const exportCube = $("conv-export-cube").checked;

    let rawJson;
    try {
      py.globals.set("_in_path", inPath);
      py.globals.set("_look_name", lookName);
      py.globals.set("_base_path", basePath);
      py.globals.set("_export_cube", exportCube);
      py.globals.set("_orig_stem", origStem);

      rawJson = await py.runPythonAsync(
        `run_browser_convert(_in_path, _look_name, _base_path, _export_cube, _orig_stem)`
      );
    } finally {
      safeUnlinkFs(py, inPath);
      safeUnlinkFs(py, basePath);
    }
    const res = JSON.parse(rawJson);
    const items = res.items || [];
    if (!items.length) throw new Error("未生成任何 .clk 配方");

    const first = items[0];
    lastClkBytes = first.clk_b64;
    // Enforce camera-safe pure ASCII English filename for .clk while keeping UTF-8/Chinese in recipe.name
    lastClkStem = toAsciiFilenameStem(first.name, selectedFile.name, "custom_look");

    $("conv-empty-result").hidden = true;
    $("conv-result-box").hidden = false;
    $("conv-export-summary").hidden = true;

    renderMetricsTiles(res.metrics || {});
    renderWarnings(res.warnings);

    const baseSwatches = (window.__A7IV_MANIFEST__ && window.__A7IV_MANIFEST__.baseline_swatches) || null;
    window.__A7IV_UI__.renderDualSwatches($("conv-swatch-dual"), baseSwatches, first.swatches);

    const dlRow = $("conv-downloads");
    dlRow.innerHTML = "";
    if (items.length === 1) {
      const clkBlob = b64ToBlob(first.clk_b64, "application/octet-stream");
      const clkBtn = document.createElement("button");
      clkBtn.type = "button";
      clkBtn.className = "btn btn-primary";
      clkBtn.textContent = `下载 ${lastClkStem}.clk (${clkBlob.size.toLocaleString()} B)`;
      clkBtn.onclick = () => triggerDownload(clkBlob, `${lastClkStem}.clk`);
      dlRow.appendChild(clkBtn);

      if (first.cube_text) {
        const cubeBtn = document.createElement("button");
        cubeBtn.type = "button";
        cubeBtn.className = "btn btn-secondary";
        cubeBtn.textContent = `下载 ${lastClkStem}.cube (17³)`;
        cubeBtn.onclick = () => triggerDownload(new Blob([first.cube_text], { type: "text/plain" }), `${lastClkStem}.cube`);
        dlRow.appendChild(cubeBtn);
      }
    } else if (window.JSZip) {
      const zipBtn = document.createElement("button");
      zipBtn.type = "button";
      zipBtn.className = "btn btn-primary";
      zipBtn.textContent = `打包下载全部 ${items.length} 款 .clk (ZIP)`;
      zipBtn.onclick = async () => {
        const zip = new window.JSZip();
        items.forEach((it, i) => {
          const stem = `${String(i + 1).padStart(2, "0")}_${toAsciiFilenameStem(it.name, `look_${i + 1}`, `look_${i + 1}`)}`;
          zip.file(`PRIVATE/SONY/PRO/CLK/${stem}.clk`, it.clk_b64, { base64: true });
          if (it.cube_text) zip.file(`PRIVATE/SONY/PRO/LUT/${stem}.cube`, it.cube_text);
        });
        const blob = await zip.generateAsync({ type: "blob" });
        triggerDownload(blob, `${lastClkStem}_bundle.zip`);
      };
      dlRow.appendChild(zipBtn);
    } else {
      appendLog("[提示] JSZip 组件未加载（可能因 CDN 不可用），已自动降级为单文件下载按钮。");
      items.forEach((it, i) => {
        const stem = `${String(i + 1).padStart(2, "0")}_${toAsciiFilenameStem(it.name, `look_${i + 1}`, `look_${i + 1}`)}`;
        const clkBtn = document.createElement("button");
        clkBtn.type = "button";
        clkBtn.className = i === 0 ? "btn btn-primary" : "btn btn-secondary";
        clkBtn.textContent = `下载 ${stem}.clk`;
        clkBtn.onclick = () => triggerDownload(b64ToBlob(it.clk_b64, "application/octet-stream"), `${stem}.clk`);
        dlRow.appendChild(clkBtn);
        if (it.cube_text) {
          const cubeBtn = document.createElement("button");
          cubeBtn.type = "button";
          cubeBtn.className = "btn btn-secondary";
          cubeBtn.textContent = `下载 ${stem}.cube`;
          cubeBtn.onclick = () => triggerDownload(new Blob([it.cube_text], { type: "text/plain" }), `${stem}.cube`);
          dlRow.appendChild(cubeBtn);
        }
      });
    }

    appendLog(`[完成] 已生成 ${items.length} 款相机滤镜（${first.name}）`);
    if (lastPreviewFile) {
      await handlePreviewUpload(lastPreviewFile, { autoRefresh: true });
    } else {
      $("conv-preview-stage").hidden = true;
    }
  }

  async function handleReverseExport(py) {
    const formats = ["exp-fmt-xmp", "exp-fmt-dcp", "exp-fmt-xml", "exp-fmt-cube-srgb", "exp-fmt-cube-slog3"]
      .map((id) => $(id))
      .filter((el) => el && el.checked)
      .map((el) => el.value);

    if (!formats.length) {
      alert("请至少勾选一种要导出的格式（如 .xmp / .dcp / .xml）。");
      return;
    }

    appendLog(`[导出中] 正在将 ${selectedFile.name} 导出为 ${formats.join(" / ")}...`);

    const clkPath = `/tmp/in_${safeUploadFilename(selectedFile.name, "look")}`;
    py.FS.writeFile(clkPath, new Uint8Array(await selectedFile.arrayBuffer()));

    let basePath = "";
    const baseInput = $("conv-rev-base-dcp");
    if (baseInput.files && baseInput.files[0]) {
      const bf = baseInput.files[0];
      basePath = `/tmp/rev_base_${safeUploadFilename(bf.name, "base")}`;
      py.FS.writeFile(basePath, new Uint8Array(await bf.arrayBuffer()));
    }

    const camModel = $("conv-camera-model").value.trim() || "Sony ILCE-7M4";

    let rawJson;
    try {
      py.globals.set("_rev_clk_path", clkPath);
      py.globals.set("_rev_formats", JSON.stringify(formats));
      py.globals.set("_rev_cam", camModel);
      py.globals.set("_rev_base_path", basePath);

      rawJson = await py.runPythonAsync(
        `run_browser_export_clk(_rev_clk_path, _rev_formats, _rev_cam, _rev_base_path)`
      );
    } finally {
      safeUnlinkFs(py, clkPath);
      safeUnlinkFs(py, basePath);
    }
    const res = JSON.parse(rawJson);
    const exportsList = res.exports || [];
    if (!exportsList.length) throw new Error("未生成任何导出文件");

    lastClkBytes = res.clk_b64;
    lastClkStem = res.stem || "custom_look";

    $("conv-empty-result").hidden = true;
    $("conv-result-box").hidden = false;

    renderMetricsTiles(res.primary_metrics || {});
    renderWarnings(res.warnings);

    // Per-format calibration summary
    const summaryEl = $("conv-export-summary");
    summaryEl.hidden = false;
    summaryEl.innerHTML = exportsList
      .map((ex) => {
        const m = ex.metrics || {};
        const mw = ex.metrics_warm || null;
        let deStr = "直出采样";
        if (typeof m.de2000_mean === "number") {
          deStr = `ΔE00 ${m.de2000_mean.toFixed(2)} (P95 ${(m.de2000_p95 ?? 0).toFixed(2)})`;
          if (mw && typeof mw.de2000_mean === "number") {
            deStr += ` · 暖光 ${mw.de2000_mean.toFixed(2)}`;
          }
        }
        return `<div class="export-summary-row"><span><strong>${escapeHtml(ex.label)}</strong> · ${formatBytes(ex.bytes)}</span><span>${deStr}</span></div>`;
      })
      .join("");

    const baseSwatches = (window.__A7IV_MANIFEST__ && window.__A7IV_MANIFEST__.baseline_swatches) || null;
    window.__A7IV_UI__.renderDualSwatches($("conv-swatch-dual"), baseSwatches, res.swatches);

    // Download buttons
    const dlRow = $("conv-downloads");
    dlRow.innerHTML = "";
    exportsList.forEach((ex, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = idx === 0 ? "btn btn-primary" : "btn btn-secondary";
      btn.textContent = `下载 ${ex.filename} (${formatBytes(ex.bytes)})`;
      btn.onclick = () => triggerDownload(b64ToBlob(ex.b64, ex.mime), ex.filename);
      dlRow.appendChild(btn);
    });

    if (exportsList.length > 1 && window.JSZip) {
      const zipBtn = document.createElement("button");
      zipBtn.type = "button";
      zipBtn.className = "btn btn-secondary";
      zipBtn.textContent = `打包下载全部 (${exportsList.length} 个文件 ZIP)`;
      zipBtn.onclick = async () => {
        const zip = new window.JSZip();
        exportsList.forEach((ex) => zip.file(ex.filename, ex.b64, { base64: true }));
        const blob = await zip.generateAsync({ type: "blob" });
        triggerDownload(blob, `${lastClkStem}_exported.zip`);
      };
      dlRow.appendChild(zipBtn);
    }

    appendLog(`[完成] 已导出「${res.recipe_name}」→ ${exportsList.map((e) => e.filename).join("、")}`);
    if (lastPreviewFile) {
      await handlePreviewUpload(lastPreviewFile, { autoRefresh: true });
    } else {
      $("conv-preview-stage").hidden = true;
    }
  }

  async function handleConvert() {
    if (!selectedFile) return;
    const btn = $("btn-run-convert");
    btn.disabled = true;

    try {
      const py = await ensurePyodide();
      if (convMode === "from-clk") {
        await handleReverseExport(py);
      } else {
        await handleForwardConvert(py);
      }
    } catch (err) {
      appendLog(`[失败] ${err.message}`);
      alert(`处理失败：${err.message}`);
    } finally {
      updateActionButtons();
    }
  }

  async function handleDcpToXml() {
    if (!selectedFile) return;
    const btn = $("btn-dcp-to-xml");
    btn.disabled = true;
    let py = null;
    let inPath = "";
    try {
      py = await ensurePyodide();
      inPath = `/tmp/dcp_${safeUploadFilename(selectedFile.name, "profile")}`;
      py.FS.writeFile(inPath, new Uint8Array(await selectedFile.arrayBuffer()));
      py.globals.set("_dcp_path", inPath);
      const xmlStr = await py.runPythonAsync(`run_dcp_to_xml(_dcp_path)`);
      const outName = selectedFile.name.replace(/\.dcp$/i, ".xml");
      triggerDownload(new Blob([xmlStr], { type: "application/xml" }), outName);
      appendLog(`[完成] 已导出 ${outName}`);
    } catch (err) {
      appendLog(`[失败] DCP -> XML 导出失败：${err.message}`);
    } finally {
      safeUnlinkFs(py, inPath);
      updateActionButtons();
    }
  }

  async function handlePreviewUpload(file, opts = {}) {
    if (!lastClkBytes || !file) return;
    let py = null;
    const imgPath = "/tmp/preview_src";
    try {
      py = await ensurePyodide();
      lastPreviewFile = file;
      appendLog(
        opts.autoRefresh
          ? `[预览] 已随新滤镜自动刷新 ${file.name} 试看效果...`
          : `[预览] 正在将滤镜效果应用到 ${file.name}...`
      );
      py.FS.writeFile(imgPath, new Uint8Array(await file.arrayBuffer()));
      py.globals.set("_clk_b64", lastClkBytes);
      py.globals.set("_img_path", imgPath);
      const outB64 = await py.runPythonAsync(`run_browser_preview(_clk_b64, _img_path)`);

      if (lastPreviewBeforeUrl) {
        URL.revokeObjectURL(lastPreviewBeforeUrl);
      }
      lastPreviewBeforeUrl = URL.createObjectURL(file);
      $("conv-img-before").src = lastPreviewBeforeUrl;
      $("conv-img-after").src = `data:image/jpeg;base64,${outB64}`;
      $("conv-preview-stage").hidden = false;
      window.__A7IV_UI__.bindSlider($("conv-slider-range"), $("conv-before-clip"), $("conv-slider-handle"));
      appendLog("[预览] 渲染完成，拖动滑块即可对比原图与滤镜效果。");
    } catch (err) {
      appendLog(`[预览失败] ${err.message}`);
    } finally {
      safeUnlinkFs(py, imgPath);
    }
  }

  async function loadClkFromLibrary(item) {
    try {
      setConvMode("from-clk");
      const resp = await fetch(item.clk_path);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const buf = await resp.arrayBuffer();
      const fname = item.clk_path.split("/").pop() || `${item.id}.clk`;
      const file = new File([buf], fname, { type: "application/octet-stream" });
      setSelectedFile(file);
      appendLog(`[已载入] 已从滤镜库载入「${item.name}」(${fname})，点击「开始导出所选格式」即可生成 .xmp / .dcp / .xml。`);
    } catch (err) {
      appendLog(`[失败] 无法载入滤镜文件：${err.message}`);
    }
  }

  function initConverter() {
    const dz = $("conv-dropzone");
    const fi = $("conv-file-input");

    $("mode-to-clk").addEventListener("click", () => setConvMode("to-clk"));
    $("mode-from-clk").addEventListener("click", () => setConvMode("from-clk"));

    dz.addEventListener("click", () => fi.click());
    dz.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") fi.click();
    });
    dz.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      if (e.dataTransfer.files && e.dataTransfer.files[0]) {
        setSelectedFile(e.dataTransfer.files[0]);
      }
    });
    fi.addEventListener("change", () => {
      if (fi.files && fi.files[0]) setSelectedFile(fi.files[0]);
      fi.value = "";
    });

    $("btn-init-pyodide").addEventListener("click", () => ensurePyodide());
    $("btn-run-convert").addEventListener("click", handleConvert);
    $("btn-dcp-to-xml").addEventListener("click", handleDcpToXml);
    $("conv-preview-input").addEventListener("change", (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) handlePreviewUpload(f);
      e.target.value = "";
    });

    setConvMode("to-clk");
  }

  window.__A7IV_CONVERTER__ = { loadClkFromLibrary, setConvMode };
  document.addEventListener("DOMContentLoaded", initConverter);
})();
