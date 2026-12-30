(() => {
  "use strict";

  let manifest = null;
  let afCatalog = null;

  const state = {
    mode: "darkroom",
    tab: "library",
    fmt: "clk",
    group: "all",
    brand: "all",
    source: "all",
    sort: "default",
    query: "",
    collected: new Set(),
    af: { category: "all", selectedId: null },
  };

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

  /* ==================== THEME MODE (darkroom / paper) ==================== */
  function applyMode(mode) {
    const valid = mode === "paper" ? "paper" : "darkroom";
    state.mode = valid;
    document.documentElement.dataset.mode = valid;
    try {
      localStorage.setItem("a7iv-mode-v3", valid);
    } catch {
      // Ignore storage errors
    }
    document.querySelectorAll(".mode-btn[data-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === valid);
    });
  }

  /* ==================== TAB & FORMAT SWITCHING ==================== */
  function switchTab(tabName) {
    let target = tabName;
    if (tabName === "clk" || tabName === "cube") {
      setFormat(tabName);
      target = "library";
    }
    if (!["library", "converter", "af"].includes(target)) {
      target = "library";
    }
    state.tab = target;
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      const active = btn.dataset.tab === target;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      const active = panel.id === `panel-${target}`;
      panel.hidden = !active;
      panel.classList.toggle("active", active);
    });
    const hash = target === "library" ? `#${state.fmt}` : `#${target}`;
    if (location.hash !== hash) {
      history.replaceState(null, "", hash);
    }
  }

  function setFormat(fmt) {
    const next = fmt === "cube" ? "cube" : "clk";
    state.fmt = next;
    document.querySelectorAll(".fmt-btn[data-fmt]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.fmt === next);
    });
    const sdMeta = $("lib-sd-meta");
    const copyBtn = $("btn-copy-lib-sd");
    if (sdMeta) {
      sdMeta.innerHTML =
        next === "clk"
          ? "当前输出：拍照机内直出 <code>.clk</code> · SD 卡 <code>/PRIVATE/SONY/PRO/CLK/</code> · CFA 卡 <code>/SONY/PRO/CLK/</code>"
          : "当前输出：视频 17³ <code>.cube</code> (S-Log3 → Rec.709) · SD 卡 <code>/PRIVATE/SONY/PRO/LUT/</code> · CFA 卡 <code>/SONY/PRO/LUT/</code>";
    }
    if (copyBtn) {
      copyBtn.dataset.copy = next === "clk" ? "/PRIVATE/SONY/PRO/CLK/" : "/PRIVATE/SONY/PRO/LUT/";
    }
    if (state.tab === "library" && location.hash !== `#${next}`) {
      history.replaceState(null, "", `#${next}`);
    }
    renderGallery();
  }

  /* ==================== FILTER DATA HELPERS ==================== */
  function getGroupList() {
    const total = manifest ? manifest.counts.total : 0;
    const byGroup = (manifest && manifest.counts && manifest.counts.by_group) || {};
    const list = [{ id: "all", label: "全部", count: total }];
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
            list.push({ id: s.id, label: s.name || s.short_name || s.id, count: c });
          }
        });
    }
    return list;
  }

  function getBrandList() {
    if (!manifest) return [{ id: "all", label: "全部品牌", count: 0 }];
    const pool = manifest.filters.filter((f) => {
      if (state.group !== "all" && (f.group || "community") !== state.group) return false;
      if (state.group === "community" && state.source !== "all" && f.source_id !== state.source) return false;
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

  function getFiltered() {
    if (!manifest) return [];
    const q = state.query.trim().toLowerCase();

    let list = manifest.filters.filter((f) => {
      if (state.group !== "all" && (f.group || "community") !== state.group) return false;
      if (state.brand !== "all" && f.brand !== state.brand) return false;
      if (state.source !== "all" && f.source_id !== state.source) return false;
      if (q) {
        const hay = `${f.name} ${f.clk_name || ""} ${f.icon_label || ""} ${f.clk_filename || ""} ${f.id} ${f.brand_label} ${f.description} ${f.source_label} ${f.group_label || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (state.sort === "de-asc") {
      list = [...list].sort((a, b) => (a.delta_e_mean ?? 99) - (b.delta_e_mean ?? 99));
    } else if (state.sort === "p95-asc") {
      list = [...list].sort((a, b) => (a.delta_e_p95 ?? 99) - (b.delta_e_p95 ?? 99));
    } else if (state.sort === "name-asc") {
      list = [...list].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
    }
    return list;
  }

  /* ==================== GALLERY RENDERING ==================== */
  function renderGroupTabs() {
    const container = $("lib-group-tabs");
    if (!container || !manifest) return;
    container.innerHTML = getGroupList()
      .map((g) => {
        const active = state.group === g.id ? "active" : "";
        return `<button class="f-chip ${active}" type="button" role="tab" aria-selected="${active ? "true" : "false"}" data-group="${escapeHtml(g.id)}">${escapeHtml(g.label)}<span class="f-count">${g.count}</span></button>`;
      })
      .join("");

    container.querySelectorAll(".f-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.group = btn.dataset.group;
        if (state.group !== "community") state.source = "all";
        const validBrands = getBrandList().map((b) => b.id);
        if (!validBrands.includes(state.brand)) state.brand = "all";
        renderGroupTabs();
        renderCommunityTabs();
        renderBrandPills();
        renderGallery();
      });
    });
  }

  function renderCommunityTabs() {
    const container = $("lib-community-tabs");
    if (!container || !manifest) return;
    const sources = getCommunitySources();
    if (state.group !== "community" || sources.length <= 2) {
      container.hidden = true;
      container.innerHTML = "";
      return;
    }
    container.hidden = false;
    const tabsHtml = sources
      .map((s) => {
        const active = state.source === s.id ? "active" : "";
        return `<button class="f-chip ${active}" type="button" role="tab" aria-selected="${active ? "true" : "false"}" data-source="${escapeHtml(s.id)}">${escapeHtml(s.label)}<span class="f-count">${s.count}</span></button>`;
      })
      .join("");
    container.innerHTML = `<span class="sub-group-label">仓库作者</span>${tabsHtml}`;
    container.querySelectorAll(".f-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.source = btn.dataset.source;
        const validBrands = getBrandList().map((b) => b.id);
        if (!validBrands.includes(state.brand)) state.brand = "all";
        renderCommunityTabs();
        renderBrandPills();
        renderGallery();
      });
    });
  }

  function renderBrandPills() {
    const container = $("lib-brand-pills");
    if (!container || !manifest) return;
    container.innerHTML = getBrandList()
      .map((b) => {
        const active = state.brand === b.id ? "active" : "";
        return `<button class="f-chip ${active}" type="button" data-brand="${escapeHtml(b.id)}">${escapeHtml(b.label)}<span class="f-count">${b.count}</span></button>`;
      })
      .join("");

    container.querySelectorAll(".f-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.brand = btn.dataset.brand;
        renderBrandPills();
        renderGallery();
      });
    });
  }

  function updateCollectBar() {
    const bar = $("collect-bar");
    const countEl = $("collect-count");
    if (!bar || !countEl) return;
    const n = state.collected.size;
    bar.hidden = n === 0;
    countEl.textContent = String(n);
  }

  function getOriginalPreviewPath(item) {
    const previews = item.previews || [];
    const cam = previews.find((p) => p.role === "camera");
    return cam ? cam.path : "assets/reference_st.jpg";
  }

  function renderGallery() {
    const grid = $("lib-grid");
    if (!grid || !manifest) return;
    const items = getFiltered();

    const zipBtn = $("btn-zip-lib");
    if (zipBtn && !zipBtn.disabled) {
      zipBtn.textContent = `打包当前 ${items.length} 款 (.zip)`;
    }

    if (!items.length) {
      grid.innerHTML = `<div class="empty-result" style="grid-column:1/-1">没有找到符合条件的滤镜，试试切换分区或更换关键词。</div>`;
      return;
    }

    const isClk = state.fmt === "clk";
    grid.innerHTML = items
      .map((item) => {
        const dlPath = isClk ? item.clk_path : item.cube_path;
        const cubeSize = item.cube_size || 17;
        const dlLabel = isClk ? "下载 .clk" : `下载 ${cubeSize}³ .cube`;
        const isAuthor = (item.group || "community") === "author";
        const starred = state.collected.has(item.id);
        const origPath = getOriginalPreviewPath(item);
        const deText = item.delta_e_mean != null ? `ΔE00 ${item.delta_e_mean.toFixed(2)}` : item.brand_short;

        const swatchHero = Array.isArray(item.swatches) && item.swatches.length
          ? `<div class="swatch-hero-grid" title="24 色卡色彩预览">${item.swatches
              .map((hex) => `<span class="swatch-hero-cell" style="background:${hex}"></span>`)
              .join("")}</div>`
          : `<div class="card-media-placeholder">暂无样张预览</div>`;

        const mediaHtml = item.thumb
          ? `<img src="${escapeHtml(item.thumb)}" data-look-src="${escapeHtml(item.thumb)}" data-orig-src="${escapeHtml(origPath)}" alt="${escapeHtml(item.name)} 样张预览" loading="lazy" />
             <span class="hold-hint">按住看原图</span>`
          : swatchHero;

        return `
          <article class="card ${starred ? "selected" : ""}" data-id="${escapeHtml(item.id)}">
            <div class="card-mat" data-inspect-id="${escapeHtml(item.id)}">
              ${mediaHtml}
            </div>
            <div class="card-body">
              <div class="card-top">
                <h3 class="card-title">${escapeHtml(item.name)}</h3>
                <button class="star-btn ${starred ? "active" : ""}" type="button" data-star="${escapeHtml(item.id)}" title="${starred ? "移出收藏打包" : "加入收藏打包"}">${starred ? "★" : "☆"}</button>
              </div>
              <div class="card-meta-line">
                <span class="src-dot" title="${escapeHtml(item.source_label)}">
                  <span class="${isAuthor ? "dot-author" : "dot-comm"}"></span>${escapeHtml(item.source_label)}
                </span>
                <span>${escapeHtml(deText)}</span>
              </div>
              <div class="card-actions">
                <a class="btn btn-jade" href="${escapeHtml(dlPath)}" download>${dlLabel}</a>
                <button class="btn" type="button" data-open-modal="${escapeHtml(item.id)}">对比</button>
              </div>
            </div>
          </article>`;
      })
      .join("");

    // Bind Hold-to-Compare (long-press swaps to original Sony ST, quick tap opens modal)
    grid.querySelectorAll(".card-mat").forEach((mat) => {
      const img = mat.querySelector("img");
      const hint = mat.querySelector(".hold-hint");
      let pressTimer = null;
      let held = false;

      const showOrig = () => {
        if (!img || !img.dataset.origSrc) return;
        held = true;
        img.src = img.dataset.origSrc;
        mat.classList.add("showing-orig");
        if (hint) hint.textContent = "原图 · Sony ST";
      };

      const restoreLook = () => {
        clearTimeout(pressTimer);
        pressTimer = null;
        if (held && img && img.dataset.lookSrc) {
          img.src = img.dataset.lookSrc;
          mat.classList.remove("showing-orig");
          if (hint) hint.textContent = "按住看原图";
        }
      };

      mat.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 && e.pointerType === "mouse") return;
        held = false;
        pressTimer = setTimeout(showOrig, 140);
      });
      mat.addEventListener("pointerup", () => {
        const wasHeld = held;
        restoreLook();
        if (!wasHeld) {
          openModal(mat.dataset.inspectId);
        }
      });
      mat.addEventListener("pointerleave", restoreLook);
      mat.addEventListener("pointercancel", restoreLook);
    });

    grid.querySelectorAll("[data-open-modal]").forEach((el) => {
      el.addEventListener("click", () => openModal(el.dataset.openModal));
    });

    grid.querySelectorAll("[data-star]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.dataset.star;
        if (state.collected.has(id)) state.collected.delete(id);
        else state.collected.add(id);
        updateCollectBar();
        renderGallery();
      });
    });
  }

  /* ==================== CUSTOM AF MODELS (AFM1 v1) ==================== */
  function renderAfCategoryPills() {
    const container = $("af-cat-pills");
    if (!container || !afCatalog) return;
    const models = afCatalog.models || [];
    const counts = {};
    models.forEach((m) => {
      counts[m.category] = (counts[m.category] || 0) + 1;
    });
    const list = [{ id: "all", label: "全部模型", count: models.length }];
    (afCatalog.categories || []).forEach((c) => {
      if (counts[c.id]) list.push({ id: c.id, label: c.label, count: counts[c.id] });
    });

    container.innerHTML = list
      .map((c) => {
        const active = state.af.category === c.id ? "active" : "";
        return `<button class="f-chip ${active}" type="button" data-af-cat="${escapeHtml(c.id)}">${escapeHtml(c.label)}<span class="f-count">${c.count}</span></button>`;
      })
      .join("");

    container.querySelectorAll(".f-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.af.category = btn.dataset.afCat;
        renderAfCategoryPills();
        renderAfGrid();
      });
    });
  }

  function selectAfModel(modelId) {
    if (!afCatalog) return;
    const model = (afCatalog.models || []).find((m) => m.id === modelId) || (afCatalog.models || [])[0];
    if (!model) return;
    state.af.selectedId = model.id;

    if ($("af-menu-badge")) $("af-menu-badge").textContent = model.badge || "AF";
    if ($("af-menu-name")) $("af-menu-name").textContent = model.name || "";
    if ($("af-menu-help")) $("af-menu-help").textContent = model.menu_desc || "";

    const stageImg = $("af-stage-img");
    if (stageImg) {
      if (model.preview_image) {
        stageImg.src = model.preview_image;
        stageImg.alt = `${model.name || "AF"} 对焦演示`;
        stageImg.style.opacity = "1";
      } else {
        stageImg.removeAttribute("src");
        stageImg.style.opacity = "0";
      }
    }

    const bodyBox = $("af-body-box");
    const eyeBox = $("af-eye-box");
    if (bodyBox && model.box) {
      bodyBox.style.left = `${model.box.left}%`;
      bodyBox.style.top = `${model.box.top}%`;
      bodyBox.style.width = `${model.box.width}%`;
      bodyBox.style.height = `${model.box.height}%`;
    }
    if (eyeBox && model.eye) {
      eyeBox.style.left = `${model.eye.left}%`;
      eyeBox.style.top = `${model.eye.top}%`;
      eyeBox.style.width = `${model.eye.width}%`;
      eyeBox.style.height = `${model.eye.height}%`;
      eyeBox.classList.toggle("tag-left", (model.eye.left + model.eye.width) > 76);
    }
    if ($("af-hud-tag")) $("af-hud-tag").textContent = model.hud_tag || "";
    if ($("af-eye-tag")) $("af-eye-tag").textContent = (model.eye && model.eye.label) || "LOCK";
    if ($("af-hud-mode")) $("af-hud-mode").textContent = model.hud_mode || "";
    if ($("af-hud-metrics")) $("af-hud-metrics").textContent = model.hud_metrics || "";

    if ($("af-detail-cat")) $("af-detail-cat").textContent = model.category_label || "";
    if ($("af-detail-host")) $("af-detail-host").textContent = `${model.host_slot || "AED2"} 宿主`;
    if ($("af-detail-name")) $("af-detail-name").textContent = model.name || "";
    if ($("af-detail-desc")) $("af-detail-desc").textContent = model.description || "";
    const metricsEl = $("af-detail-metrics");
    if (metricsEl) {
      const metrics = model.training_metrics || [];
      if (metrics.length) {
        metricsEl.hidden = false;
        metricsEl.innerHTML = `
          <div class="af-train-head">
            <strong>${escapeHtml(model.training_metrics_title || "训练与评估结果")}</strong>
            ${model.training_pipeline ? `<code>${escapeHtml(model.training_pipeline)}</code>` : ""}
          </div>
          <div class="af-train-grid">
            ${metrics
              .map(
                (m) => `
                  <div class="af-train-item">
                    <span>${escapeHtml(m.label)}</span>
                    <strong>${escapeHtml(m.value)}</strong>
                  </div>`
              )
              .join("")}
          </div>
        `;
      } else {
        metricsEl.hidden = true;
        metricsEl.innerHTML = "";
      }
    }
    if ($("af-detail-specs")) {
      $("af-detail-specs").innerHTML = `
        <div class="af-spec-item"><span>宿主通道</span><strong>${escapeHtml(model.host_slot)} · ${escapeHtml(model.host_route)}</strong></div>
        <div class="af-spec-item"><span>载荷体积</span><strong>${escapeHtml(model.size_label)}</strong></div>
        <div class="af-spec-item"><span>机内图标</span><strong>${escapeHtml(model.icon_spec)}</strong></div>
        <div class="af-spec-item"><span>当前状态</span><strong>${escapeHtml(model.status_label)}</strong></div>
      `;
    }
    if ($("af-detail-actions")) {
      if (model.download_url) {
        $("af-detail-actions").innerHTML = `<a class="btn btn-jade" href="${escapeHtml(model.download_url)}" download>下载 .afm 模型</a>`;
      } else {
        $("af-detail-actions").innerHTML = `<button class="btn" type="button" disabled>${escapeHtml(model.status_label)}</button>`;
      }
    }

    renderAfGrid();
  }

  function renderAfGrid() {
    const grid = $("af-grid");
    if (!grid || !afCatalog) return;
    const models = (afCatalog.models || []).filter(
      (m) => state.af.category === "all" || m.category === state.af.category
    );
    if (!models.length) {
      grid.innerHTML = `<div class="empty-result" style="grid-column:1/-1">当前分类暂无对焦模型。</div>`;
      return;
    }

    grid.innerHTML = models
      .map((m) => {
        const active = state.af.selectedId === m.id ? "active" : "";
        return `
          <article class="af-card ${active}" data-af-id="${escapeHtml(m.id)}">
            <div class="af-card-top">
              <span class="source-chip">${escapeHtml(m.category_label)} · ${escapeHtml(m.host_slot)}</span>
              <span class="af-status-badge">${escapeHtml(m.status_label)}</span>
            </div>
            <h3>${escapeHtml(m.name)}</h3>
            <p>${escapeHtml(m.description)}</p>
            <div class="af-card-meta">
              <span>徽章：${escapeHtml(m.badge)} · ${escapeHtml(m.target)}</span>
              <span>${escapeHtml(m.size_label)}</span>
            </div>
          </article>`;
      })
      .join("");

    grid.querySelectorAll(".af-card").forEach((card) => {
      card.addEventListener("click", () => selectAfModel(card.dataset.afId));
    });
  }

  function wireAfToggles() {
    const bindToggle = (chkId, targetId) => {
      const chk = $(chkId);
      const target = $(targetId);
      if (chk && target) {
        chk.addEventListener("change", () => {
          target.style.opacity = chk.checked ? "1" : "0";
        });
      }
    };
    bindToggle("af-chk-menu", "af-sony-menu");
    bindToggle("af-chk-body", "af-body-box");
    bindToggle("af-chk-eye", "af-eye-box");
    bindToggle("af-chk-hud", "af-hud-bar");
  }

  /* ==================== SWATCHES, SLIDER & MODAL ==================== */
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

  /* ==================== BATCH ZIP PACKAGER ==================== */
  async function downloadZipItems(items, btn, prefix) {
    if (!window.JSZip) {
      alert("JSZip 尚未加载完成，请稍后重试。");
      return;
    }
    if (!items.length) return;

    const origText = btn.textContent;
    btn.disabled = true;

    try {
      const zip = new window.JSZip();
      const isClk = state.fmt === "clk";
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        btn.textContent = `打包中 (${i + 1}/${items.length})...`;
        const path = isClk ? item.clk_path : item.cube_path;
        const resp = await fetch(path);
        if (!resp.ok) throw new Error(`下载失败: ${path}`);
        const buf = await resp.arrayBuffer();
        const folder = isClk ? "PRIVATE/SONY/PRO/CLK" : "PRIVATE/SONY/PRO/LUT";
        const fname = path.split("/").pop();
        zip.file(`${folder}/${fname}`, buf);
      }
      const blob = await zip.generateAsync({ type: "blob" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${prefix}-${isClk ? "clk" : "lut"}-${items.length}.zip`;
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

  /* ==================== INIT ==================== */
  async function init() {
    let savedMode = "darkroom";
    try {
      savedMode = localStorage.getItem("a7iv-mode-v3") || "darkroom";
    } catch {
      savedMode = "darkroom";
    }
    applyMode(savedMode);

    document.querySelectorAll(".mode-btn[data-mode]").forEach((btn) => {
      btn.addEventListener("click", () => applyMode(btn.dataset.mode));
    });

    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.querySelectorAll("[data-tab-link]").forEach((a) => {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        switchTab(a.dataset.tabLink);
      });
    });

    document.querySelectorAll(".fmt-btn[data-fmt]").forEach((btn) => {
      btn.addEventListener("click", () => setFormat(btn.dataset.fmt));
    });

    const initialHash = location.hash.replace("#", "");
    if (["library", "clk", "cube", "converter", "af"].includes(initialHash)) {
      switchTab(initialHash);
    }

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

    $("lib-sort").addEventListener("change", (e) => {
      state.sort = e.target.value;
      renderGallery();
    });
    $("lib-search").addEventListener("input", (e) => {
      state.query = e.target.value;
      renderGallery();
    });
    $("btn-zip-lib").addEventListener("click", () => {
      downloadZipItems(getFiltered(), $("btn-zip-lib"), "a7iv-filtered");
    });
    $("btn-zip-selected").addEventListener("click", () => {
      if (!manifest) return;
      const selected = manifest.filters.filter((f) => state.collected.has(f.id));
      downloadZipItems(selected, $("btn-zip-selected"), "a7iv-selected");
    });
    $("btn-clear-collect").addEventListener("click", () => {
      state.collected.clear();
      updateCollectBar();
      renderGallery();
    });

    $("modal-close").addEventListener("click", closeModal);
    $("detail-modal").addEventListener("click", (e) => {
      if (e.target === $("detail-modal")) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("detail-modal").hidden) closeModal();
    });

    wireAfToggles();

    // Load AF models catalog
    try {
      const afResp = await fetch("af-models.json");
      if (afResp.ok) {
        afCatalog = await afResp.json();
        const totalEl = $("stat-af-total-label");
        if (totalEl) totalEl.textContent = `共 ${(afCatalog.models || []).length} 个模型条目`;
        renderAfCategoryPills();
        if (afCatalog.models && afCatalog.models.length) {
          selectAfModel(afCatalog.models[0].id);
        }
      }
    } catch {
      // Non-blocking
    }

    // Load Color Look / LUT manifest
    try {
      const resp = await fetch("manifest.json");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      manifest = await resp.json();
      window.__A7IV_MANIFEST__ = manifest;

      const byGroup = (manifest.counts && manifest.counts.by_group) || {};
      const authorCount = byGroup.author ?? 0;
      const communityCount = byGroup.community ?? manifest.counts.total;
      const countsEl = $("lib-counts-meta");
      if (countsEl) {
        countsEl.textContent = `${manifest.counts.total} 款 · ${authorCount} 作者转换 · ${communityCount} 第三方社区`;
      }

      renderGroupTabs();
      renderCommunityTabs();
      renderBrandPills();
      renderGallery();
    } catch (err) {
      $("lib-grid").innerHTML = `<div class="empty-result" style="grid-column:1/-1">无法加载 manifest.json（${escapeHtml(err.message)}）。请先运行 <code>python -B site/scripts/build_catalog.py</code> 并通过本地 HTTP 服务打开。</div>`;
    }
  }

  window.__A7IV_UI__ = { renderDualSwatches, bindSlider, switchTab };
  document.addEventListener("DOMContentLoaded", init);
})();
