(() => {
  "use strict";

  let manifest = null;

  const state = {
    tab: "clk",
    clk: { group: "all", brand: "all", source: "all", sort: "default", query: "" },
    cube: { group: "all", brand: "all", source: "all", sort: "default", query: "" },
  };

  function getGroupList() {
    const total = manifest ? manifest.counts.total : 0;
    const byGroup = (manifest && manifest.counts && manifest.counts.by_group) || {};
    const list = [{ id: "all", label: "全部滤镜", count: total }];
    if (manifest && Array.isArray(manifest.groups)) {
      manifest.groups.forEach((g) => {
        list.push({
          id: g.id,
          label: g.short_label || g.label,
          count: byGroup[g.id] ?? g.count ?? 0,
        });
      });
    } else {
      list.push({ id: "author", label: "作者转换", count: byGroup.author || 0 });
      list.push({ id: "community", label: "第三方社区", count: byGroup.community || 0 });
    }
    return list;
  }

  function getCommunitySources() {
    if (!manifest) return [];
    const bySource = (manifest.counts && manifest.counts.by_source) || {};
    const communityTotal = (manifest.counts && manifest.counts.by_group && manifest.counts.by_group.community) || 0;
    const list = [{ id: "all", label: "全部社区仓库", count: communityTotal }];
    if (Array.isArray(manifest.sources)) {
      manifest.sources
        .filter((s) => s.group === "community")
        .forEach((s) => {
          const c = bySource[s.id] ?? s.count ?? 0;
          if (c > 0) {
            list.push({ id: s.id, label: s.name || s.short_name || s.id, count: c, url: s.site_url || s.repo_url });
          }
        });
    }
    return list;
  }

  function getBrandList(mode) {
    if (!manifest) return [{ id: "all", label: "全部", count: 0 }];
    const activeGroup = state[mode].group;
    const activeSource = state[mode].source;
    const pool = manifest.filters.filter((f) => {
      if (activeGroup !== "all" && (f.group || "community") !== activeGroup) return false;
      if (activeGroup === "community" && activeSource !== "all" && f.source_id !== activeSource) return false;
      return true;
    });

    const counts = {};
    pool.forEach((f) => {
      counts[f.brand] = (counts[f.brand] || 0) + 1;
    });

    const list = [{ id: "all", label: "全部品牌", count: pool.length }];
    if (Array.isArray(manifest.brands)) {
      manifest.brands.forEach((b) => {
        const c = counts[b.id] || 0;
        if (c > 0) list.push({ id: b.id, label: b.label, count: c });
      });
    }
    return list;
  }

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

  function switchTab(tabName) {
    state.tab = tabName;
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.hidden = panel.id !== `panel-${tabName}`;
      panel.classList.toggle("active", panel.id === `panel-${tabName}`);
    });
    if (location.hash !== `#${tabName}`) {
      history.replaceState(null, "", `#${tabName}`);
    }
  }

  function getFiltered(mode) {
    if (!manifest) return [];
    const cfg = state[mode];
    const q = cfg.query.trim().toLowerCase();

    let list = manifest.filters.filter((f) => {
      if (cfg.group !== "all" && (f.group || "community") !== cfg.group) return false;
      if (cfg.brand !== "all" && f.brand !== cfg.brand) return false;
      if (cfg.source !== "all" && f.source_id !== cfg.source) return false;
      if (q) {
        const hay = `${f.name} ${f.clk_name || ""} ${f.icon_label || ""} ${f.clk_filename || ""} ${f.id} ${f.brand_label} ${f.description} ${f.source_label} ${f.group_label || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (cfg.sort === "de-asc") {
      list = [...list].sort((a, b) => (a.delta_e_mean ?? 99) - (b.delta_e_mean ?? 99));
    } else if (cfg.sort === "p95-asc") {
      list = [...list].sort((a, b) => (a.delta_e_p95 ?? 99) - (b.delta_e_p95 ?? 99));
    } else if (cfg.sort === "name-asc") {
      list = [...list].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
    }
    return list;
  }

  function renderGroupTabs(mode) {
    const container = $(`${mode}-group-tabs`);
    if (!container || !manifest) return;

    const html = getGroupList()
      .map((g) => {
        const active = state[mode].group === g.id ? "active" : "";
        return `<button class="group-tab ${active}" type="button" role="tab" aria-selected="${active ? "true" : "false"}" data-group="${escapeHtml(g.id)}">${escapeHtml(g.label)}<span class="group-tab-count">${g.count}</span></button>`;
      })
      .join("");

    container.innerHTML = html;
    container.querySelectorAll(".group-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state[mode].group = btn.dataset.group;
        if (state[mode].group !== "community") {
          state[mode].source = "all";
        }
        // Reset brand if it has no items in the selected group/source
        const validBrands = getBrandList(mode).map((b) => b.id);
        if (!validBrands.includes(state[mode].brand)) {
          state[mode].brand = "all";
        }
        renderGroupTabs(mode);
        renderCommunityTabs(mode);
        renderBrandPills(mode);
        renderGallery(mode);
      });
    });
  }

  function renderCommunityTabs(mode) {
    const container = $(`${mode}-community-tabs`);
    if (!container || !manifest) return;
    const sources = getCommunitySources();
    if (state[mode].group !== "community" || sources.length <= 2) {
      container.hidden = true;
      container.innerHTML = "";
      return;
    }
    container.hidden = false;
    const tabsHtml = sources
      .map((s) => {
        const active = state[mode].source === s.id ? "active" : "";
        return `<button class="sub-group-tab ${active}" type="button" role="tab" aria-selected="${active ? "true" : "false"}" data-source="${escapeHtml(s.id)}">${escapeHtml(s.label)}<span class="sub-group-count">${s.count}</span></button>`;
      })
      .join("");
    container.innerHTML = `<span class="sub-group-label">仓库作者</span><div class="sub-group-list">${tabsHtml}</div>`;
    container.querySelectorAll(".sub-group-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state[mode].source = btn.dataset.source;
        const validBrands = getBrandList(mode).map((b) => b.id);
        if (!validBrands.includes(state[mode].brand)) {
          state[mode].brand = "all";
        }
        renderCommunityTabs(mode);
        renderBrandPills(mode);
        renderGallery(mode);
      });
    });
  }

  function renderBrandPills(mode) {
    const container = $(`${mode}-brand-pills`);
    if (!container || !manifest) return;

    const html = getBrandList(mode)
      .map((b) => {
        const active = state[mode].brand === b.id ? "active" : "";
        return `<button class="pill ${active}" type="button" data-brand="${escapeHtml(b.id)}">${escapeHtml(b.label)}<span class="pill-count">${b.count}</span></button>`;
      })
      .join("");

    container.innerHTML = html;
    container.querySelectorAll(".pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        state[mode].brand = btn.dataset.brand;
        renderBrandPills(mode);
        renderGallery(mode);
      });
    });
  }

  function renderSwatchBar(swatches) {
    if (!Array.isArray(swatches) || !swatches.length) return "";
    return `<div class="swatch-bar" title="24 色卡色彩预览">${swatches
      .map((hex) => `<span class="swatch-cell" style="background:${hex}"></span>`)
      .join("")}</div>`;
  }

  function renderGallery(mode) {
    const grid = $(`${mode}-grid`);
    if (!grid || !manifest) return;
    const items = getFiltered(mode);

    if (!items.length) {
      grid.innerHTML = `<div class="empty-result" style="grid-column:1/-1">没有找到符合条件的滤镜，试试切换分区或更换关键词。</div>`;
      return;
    }

    const isClk = mode === "clk";
    grid.innerHTML = items
      .map((item) => {
        const dlPath = isClk ? item.clk_path : item.cube_path;
        const cubeSize = item.cube_size || 17;
        const dlLabel = isClk ? "下载 .clk" : `下载 ${cubeSize}³ .cube`;
        const fileMeta = isClk
          ? `${(item.clk_bytes / 1024).toFixed(1)} KB`
          : `${Math.round(item.cube_bytes / 1024)} KB`;
        const deBadge =
          item.delta_e_mean != null
            ? `<span class="de-chip">ΔE00 ${item.delta_e_mean.toFixed(2)}</span>`
            : "";
        const isAuthor = (item.group || "community") === "author";
        const groupBadge = `<span class="group-chip ${isAuthor ? "group-author" : "group-community"}">${escapeHtml(item.group_label || (isAuthor ? "作者转换" : "第三方社区"))}</span>`;
        const swatchHero = Array.isArray(item.swatches) && item.swatches.length
          ? `<div class="swatch-hero-grid" title="24 色卡色彩预览">${item.swatches
              .map((hex) => `<span class="swatch-hero-cell" style="background:${hex}"></span>`)
              .join("")}</div>`
          : `<div class="card-media-placeholder">暂无样张预览</div>`;
        const thumbHtml = item.thumb
          ? `<img src="${escapeHtml(item.thumb)}" alt="${escapeHtml(item.name)} 样张预览" loading="lazy" />`
          : swatchHero;

        return `
          <article class="filter-card" data-id="${escapeHtml(item.id)}">
            <div class="card-media" data-open-modal="${escapeHtml(item.id)}">
              ${thumbHtml}
              <div class="media-badges">
                <div class="media-badges-left">
                  ${groupBadge}
                  <span class="brand-chip">${escapeHtml(item.brand_short)}</span>
                </div>
                ${deBadge}
              </div>
            </div>
            ${item.thumb ? renderSwatchBar(item.swatches) : ""}
            <div class="card-body">
              <div class="card-title-row">
                <h3 class="card-title">${escapeHtml(item.name)}</h3>
                <a class="source-chip" href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener" title="查看原始来源">
                  ${escapeHtml(item.source_label)} ↗
                </a>
              </div>
              <p class="card-desc">${escapeHtml(item.description || (isClk ? "适用于 α7 IV 机内直出的创意外观滤镜" : "适用于 S-Log3 视频监看与后期调色的 3D-LUT"))}</p>
              <div class="card-metrics">
                <span>95% 色差 <strong>${item.delta_e_p95 != null ? item.delta_e_p95.toFixed(2) : "—"}</strong></span>
                <span>大小 <strong>${fileMeta}</strong></span>
                <span>更新 <strong>${escapeHtml(item.updated_at)}</strong></span>
              </div>
              <div class="card-actions">
                <a class="btn btn-primary" href="${escapeHtml(dlPath)}" download>${dlLabel}</a>
                <button class="btn btn-secondary" type="button" data-open-modal="${escapeHtml(item.id)}">查看对比</button>
              </div>
            </div>
          </article>`;
      })
      .join("");

    grid.querySelectorAll("[data-open-modal]").forEach((el) => {
      el.addEventListener("click", () => openModal(el.dataset.openModal));
    });
  }

  function renderDualSwatches(container, baseSwatches, targetSwatches) {
    if (!container || !Array.isArray(targetSwatches)) return;
    container.innerHTML = targetSwatches
      .map((hex, i) => {
        const base = (baseSwatches && baseSwatches[i]) || "#777777";
        return `<div class="swatch-pair" title="Patch #${i + 1}: ST ${base} -> Look ${hex}">
          <span style="background:${base}"></span>
          <span style="background:${hex}"></span>
        </div>`;
      })
      .join("");
  }

  function bindSlider(rangeEl, clipEl, handleEl) {
    if (!rangeEl || !clipEl || !handleEl) return;
    const update = () => {
      const pct = Number(rangeEl.value);
      clipEl.style.clipPath = `inset(0 ${100 - pct}% 0 0)`;
      handleEl.style.left = `${pct}%`;
    };
    rangeEl.oninput = update;
    rangeEl.value = "50";
    update();
  }

  function openModal(filterId) {
    if (!manifest) return;
    const item = manifest.filters.find((f) => f.id === filterId);
    if (!item) return;

    const modalGroup = $("modal-group");
    if (modalGroup) {
      const isAuthor = (item.group || "community") === "author";
      modalGroup.textContent = item.group_label || (isAuthor ? "作者转换" : "第三方社区");
      modalGroup.className = `group-chip ${isAuthor ? "group-author" : "group-community"}`;
    }

    $("modal-brand").textContent = item.brand_label;
    const srcLink = $("modal-source-link");
    srcLink.textContent = `${item.source_label} ↗`;
    srcLink.href = item.source_url;
    $("modal-title").textContent = item.name;

    // Previews
    const previews = item.previews || [];
    const camImgs = previews.filter((p) => p.role === "camera");
    const refImgs = previews.filter((p) => p.role === "reference");
    const tabsEl = $("modal-preview-tabs");
    const sliderWrap = $("modal-slider-wrap");
    const singleWrap = $("modal-single-wrap");
    tabsEl.innerHTML = "";

    if (camImgs.length && refImgs.length) {
      sliderWrap.hidden = false;
      singleWrap.hidden = true;

      const setSliderPair = (camImg, refImg) => {
        $("modal-img-left").src = camImg.path;
        $("modal-img-right").src = refImg.path;
        $("modal-tag-left").textContent = camImg.label;
        $("modal-tag-right").textContent = refImg.label;
        bindSlider($("modal-slider-range"), $("modal-before-clip"), $("modal-slider-handle"));
      };

      setSliderPair(camImgs[0], refImgs[0]);

      if (camImgs.length > 1) {
        camImgs.forEach((ci, idx) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = `pill ${idx === 0 ? "active" : ""}`;
          btn.textContent = `样张 #${idx + 1}`;
          btn.addEventListener("click", () => {
            tabsEl.querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
            btn.classList.add("active");
            setSliderPair(ci, refImgs[idx] || refImgs[0]);
          });
          tabsEl.appendChild(btn);
        });
      }
    } else if (previews.length) {
      sliderWrap.hidden = true;
      singleWrap.hidden = false;
      $("modal-single-img").src = previews[0].path;
    } else {
      sliderWrap.hidden = true;
      singleWrap.hidden = true;
    }

    // Metadata
    $("modal-kv").innerHTML = `
      <div class="kv-item"><span>机内名称 / 图标</span><strong>${escapeHtml(item.clk_name || item.name)}${item.icon_label ? ` [${escapeHtml(item.icon_label)}]` : ""}</strong></div>
      <div class="kv-item"><span>平均色差 (ΔE00)</span><strong>${item.delta_e_mean != null ? item.delta_e_mean.toFixed(2) : "—"}</strong></div>
      <div class="kv-item"><span>95% 极值色差</span><strong>${item.delta_e_p95 != null ? item.delta_e_p95.toFixed(2) : "—"}</strong></div>
      <div class="kv-item"><span>文件大小</span><strong>${item.clk_bytes} B${item.clk_bytes === 3872 ? " (含高清图标)" : ""}</strong></div>
      <div class="kv-item"><span>更新日期</span><strong>${escapeHtml(item.updated_at)}</strong></div>
    `;
    $("modal-flags").innerHTML = (item.clk_flags || [])
      .map((fl) => `<span class="flag-chip">${escapeHtml(fl)}</span>`)
      .join("");
    $("modal-source-note").textContent = item.source_note || "";

    renderDualSwatches($("modal-swatch-dual"), manifest.baseline_swatches, item.swatches);

    $("modal-dl-clk").href = item.clk_path;
    $("modal-dl-cube").href = item.cube_path;
    $("modal-dl-cube").textContent = `下载 ${item.cube_size || 17}³ .cube`;
    const openConvBtn = $("modal-open-converter");
    if (openConvBtn) {
      openConvBtn.onclick = () => {
        closeModal();
        switchTab("converter");
        if (window.__A7IV_CONVERTER__ && window.__A7IV_CONVERTER__.loadClkFromLibrary) {
          window.__A7IV_CONVERTER__.loadClkFromLibrary(item);
        }
      };
    }

    $("detail-modal").hidden = false;
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    $("detail-modal").hidden = true;
    document.body.style.overflow = "";
  }

  async function downloadBatchZip(mode) {
    if (!window.JSZip) {
      alert("JSZip 尚未加载完成，请稍后重试。");
      return;
    }
    const items = getFiltered(mode);
    if (!items.length) return;

    const btn = $(`btn-zip-${mode}`);
    const origText = btn.textContent;
    btn.disabled = true;

    try {
      const zip = new window.JSZip();
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        btn.textContent = `打包中 (${i + 1}/${items.length})...`;
        const path = mode === "clk" ? item.clk_path : item.cube_path;
        const resp = await fetch(path);
        if (!resp.ok) throw new Error(`下载失败: ${path}`);
        const buf = await resp.arrayBuffer();
        const folder = mode === "clk" ? "PRIVATE/SONY/PRO/CLK" : "PRIVATE/SONY/PRO/LUT";
        const fname = path.split("/").pop();
        zip.file(`${folder}/${fname}`, buf);
      }
      const blob = await zip.generateAsync({ type: "blob" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = mode === "clk" ? `a7iv-clk-pack-${items.length}.zip` : `a7iv-video-lut-pack-${items.length}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    } catch (err) {
      alert(`打包失败：${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }

  function wireControls(mode) {
    const srcFilter = $(`${mode}-source-filter`);
    if (srcFilter) {
      srcFilter.addEventListener("change", (e) => {
        state[mode].source = e.target.value;
        renderGallery(mode);
      });
    }
    $(`${mode}-sort`).addEventListener("change", (e) => {
      state[mode].sort = e.target.value;
      renderGallery(mode);
    });
    $(`${mode}-search`).addEventListener("input", (e) => {
      state[mode].query = e.target.value;
      renderGallery(mode);
    });
    $(`btn-zip-${mode}`).addEventListener("click", () => downloadBatchZip(mode));
  }

  const THEME_CYCLE = ["auto", "dark", "light"];
  const THEME_LABELS = { auto: "◐ 跟随系统", dark: "● 纯黑", light: "○ 浅色" };

  function applyTheme(mode) {
    const valid = THEME_CYCLE.includes(mode) ? mode : "auto";
    document.documentElement.dataset.theme = valid;
    localStorage.setItem("a7iv-theme", valid);
    const btn = $("btn-theme-toggle");
    if (btn) btn.textContent = THEME_LABELS[valid];
  }

  async function init() {
    // Theme toggle (auto -> dark -> light)
    applyTheme(localStorage.getItem("a7iv-theme") || "auto");
    const themeBtn = $("btn-theme-toggle");
    if (themeBtn) {
      themeBtn.addEventListener("click", () => {
        const cur = document.documentElement.dataset.theme || "auto";
        const next = THEME_CYCLE[(THEME_CYCLE.indexOf(cur) + 1) % THEME_CYCLE.length];
        applyTheme(next);
      });
    }

    // Tab navigation
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.querySelectorAll("[data-tab-link]").forEach((a) => {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        switchTab(a.dataset.tabLink);
      });
    });

    const initialHash = location.hash.replace("#", "");
    if (["clk", "cube", "converter"].includes(initialHash)) {
      switchTab(initialHash);
    }

    // Copy SD path buttons
    document.querySelectorAll(".copy-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(btn.dataset.copy);
          const old = btn.textContent;
          btn.textContent = "已复制 ✓";
          setTimeout(() => (btn.textContent = old), 1500);
        } catch {
          // Ignore clipboard errors on non-HTTPS local preview
        }
      });
    });

    // Modal close handlers
    $("modal-close").addEventListener("click", closeModal);
    $("detail-modal").addEventListener("click", (e) => {
      if (e.target === $("detail-modal")) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("detail-modal").hidden) closeModal();
    });

    wireControls("clk");
    wireControls("cube");

    try {
      const resp = await fetch("manifest.json");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      manifest = await resp.json();
      window.__A7IV_MANIFEST__ = manifest;

      const byGroup = (manifest.counts && manifest.counts.by_group) || {};
      const authorCount = byGroup.author ?? 0;
      const communityCount = byGroup.community ?? manifest.counts.total;

      $("stat-clk-total").textContent = manifest.counts.total;
      if ($("stat-clk-author")) $("stat-clk-author").textContent = authorCount;
      if ($("stat-clk-community")) $("stat-clk-community").textContent = communityCount;

      $("stat-cube-total").textContent = manifest.counts.total;
      if ($("stat-cube-author")) $("stat-cube-author").textContent = authorCount;
      if ($("stat-cube-community")) $("stat-cube-community").textContent = communityCount;

      renderGroupTabs("clk");
      renderGroupTabs("cube");
      renderCommunityTabs("clk");
      renderCommunityTabs("cube");
      renderBrandPills("clk");
      renderBrandPills("cube");
      renderGallery("clk");
      renderGallery("cube");
    } catch (err) {
      const msg = `<div class="empty-result" style="grid-column:1/-1">无法加载 manifest.json（${escapeHtml(err.message)}）。请先运行 <code>python -B site/scripts/build_catalog.py</code> 并通过本地 HTTP 服务打开。</div>`;
      $("clk-grid").innerHTML = msg;
      $("cube-grid").innerHTML = msg;
    }
  }

  window.__A7IV_UI__ = { renderDualSwatches, bindSlider, switchTab };
  document.addEventListener("DOMContentLoaded", init);
})();
