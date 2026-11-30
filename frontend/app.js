(() => {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const STATUS_LABELS = {
    unmarked: "待标注",
    annotated: "已标注",
    generated: "待挑选",
    needs_review: "需复核",
    approved: "已通过",
    skipped: "已跳过",
  };

  const state = {
    settings: null,
    project: null,
    stage: "annotate", // annotate | generate | review | export
    filter: "all",
    currentImageId: null,
    activeBoxId: null,

    // Annotate tool state
    annotateTool: "box", // box | pan
    dragMode: null, // draw | move | resize | pan | mask
    dragStart: null,
    dragBoxSnapshot: null,
    resizeCorner: null,
    draftBox: null,

    // Review view state
    compareMode: "composite", // composite | split | original
    splitRatio: 0.5,
    spaceHeld: false,
    maskTool: "none", // none | erase | paint
    maskBrushSize: 28,
    maskCanvas: null, // offscreen canvas for active box mask (box.w x box.h)
    maskDirty: false,
    cursorImgPos: null,

    // Canvas viewport
    zoom: 1,
    panX: 0,
    panY: 0,
    origImgEl: null,
    compImgEl: null,
    compositeCacheBuster: 0,

    // Job polling
    jobPollTimer: null,
    lastJobRunning: false,
  };

  // ---------------- API Helpers ----------------

  async function api(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!res.ok) {
      let msg = `请求失败 (${res.status})`;
      try {
        const data = await res.json();
        if (data.detail) msg = data.detail;
      } catch (_) {}
      throw new Error(msg);
    }
    return res.json();
  }

  let toastTimer = null;
  function showToast(msg, duration = 2600) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), duration);
  }

  function currentImage() {
    if (!state.project || !state.currentImageId) return null;
    return state.project.images.find((i) => i.id === state.currentImageId) || null;
  }

  function filteredImages() {
    if (!state.project) return [];
    if (state.filter === "all") return state.project.images;
    return state.project.images.filter((i) => i.status === state.filter);
  }

  function computeTargetDim(w, h) {
    let tw = Math.max(64, Math.round(w / 64) * 64);
    let th = Math.max(64, Math.round(h / 64) * 64);
    const limit = state.settings ? state.settings.opus_free_limit : true;
    const maxPx = 1024 * 1024;
    if (limit && tw * th > maxPx) {
      const s = Math.sqrt(maxPx / (tw * th));
      tw = Math.max(64, Math.floor((tw * s) / 64) * 64);
      th = Math.max(64, Math.floor((th * s) / 64) * 64);
    }
    return [tw, th];
  }

  // ---------------- Initialization ----------------

  async function init() {
    bindEvents();
    await loadSettings();
    await loadRecentProjects();
    pollJobStatus();
  }

  async function loadSettings() {
    state.settings = await api("/api/settings");
    $("#gen-num-candidates").value = state.settings.default_num_candidates;
    $("#gen-defry").value = state.settings.default_defry;
    $("#gen-prompt").value = state.settings.default_prompt;
    applyBackgroundFromSettings();
  }

  function applyBackgroundFromSettings(cacheBust = false) {
    if (!state.settings) return;
    const enabled = !!state.settings.bg_image_enabled;
    const opacity =
      typeof state.settings.bg_opacity === "number"
        ? state.settings.bg_opacity
        : 0.35;
    const blurPx =
      typeof state.settings.bg_blur_px === "number"
        ? state.settings.bg_blur_px
        : 4;

    const bgEl = $("#bg-layer");
    document.documentElement.style.setProperty("--bg-opacity", String(opacity));
    document.documentElement.style.setProperty("--bg-blur", `${blurPx}px`);
    $("#bg-opacity-slider").value = Math.round(opacity * 100);
    $("#bg-opacity-val").textContent = `${Math.round(opacity * 100)}%`;
    $("#bg-blur-slider").value = blurPx;
    $("#bg-blur-val").textContent = `${blurPx} px`;

    if (enabled) {
      const url = `/api/background?t=${cacheBust ? Date.now() : "1"}`;
      bgEl.style.backgroundImage = `url("${url}")`;
      bgEl.classList.remove("hidden");
      document.body.classList.add("has-custom-bg");
    } else {
      bgEl.style.backgroundImage = "";
      bgEl.classList.add("hidden");
      document.body.classList.remove("has-custom-bg");
    }
  }

  async function loadRecentProjects() {
    const data = await api("/api/projects");
    const list = data.projects || [];
    const wrap = $("#recent-projects-wrap");
    const container = $("#recent-projects-list");
    if (!list.length) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    container.innerHTML = "";
    list.slice(0, 6).forEach((p) => {
      const div = document.createElement("div");
      div.className = "recent-item";
      div.innerHTML = `
        <div>
          <div style="font-weight:600">${escapeHtml(p.name)}</div>
          <div class="muted-xs">${escapeHtml(p.input_dir)}</div>
        </div>
        <span class="muted-xs">${p.image_count} 张图</span>
      `;
      div.addEventListener("click", () => openProjectByPath(p.input_dir, false));
      container.appendChild(div);
    });
  }

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---------------- Folder Open & Browser ----------------

  async function openFolderModal() {
    $("#modal-folder").classList.remove("hidden");
    const startPath = $("#input-folder-path").value.trim() || "~";
    await browseDir(startPath);
  }

  async function browseDir(path) {
    try {
      const data = await api(`/api/browse-dirs?path=${encodeURIComponent(path)}`);
      $("#dir-browser-current").textContent = data.current;
      if (path !== "__DRIVES__") {
        $("#input-folder-path").value = data.current;
      }
      $("#btn-dir-up").disabled = !data.parent;
      $("#btn-dir-up").dataset.parent = data.parent || "";

      const listEl = $("#dir-browser-list");
      listEl.innerHTML = "";
      if (!data.dirs.length) {
        listEl.innerHTML = `<div class="muted-xs" style="padding:12px">无子文件夹</div>`;
        return;
      }
      data.dirs.forEach((d) => {
        const el = document.createElement("div");
        el.className = "dir-entry";
        el.innerHTML = `<span>📁</span><span>${escapeHtml(d.name)}</span>`;
        el.addEventListener("click", () => browseDir(d.path));
        listEl.appendChild(el);
      });
    } catch (e) {
      showToast(e.message);
    }
  }

  async function openProjectByPath(inputDir, recursive, outputDir) {
    try {
      const proj = await api("/api/projects/open", {
        method: "POST",
        body: JSON.stringify({
          input_dir: inputDir,
          recursive,
          output_dir: outputDir || null,
        }),
      });
      setProject(proj);
      $("#modal-folder").classList.add("hidden");
      showToast(`已导入「${proj.name}」共 ${proj.images.length} 张图片`);
    } catch (e) {
      showToast(e.message);
    }
  }

  function setProject(proj, keepSelection = false) {
    state.project = proj;
    $("#project-name-badge").textContent = `${proj.name} (${proj.images.length})`;
    $("#project-name-badge").classList.remove("hidden");
    $("#export-output-dir").value = proj.output_dir;

    if (!keepSelection || !proj.images.some((i) => i.id === state.currentImageId)) {
      state.currentImageId = proj.images.length ? proj.images[0].id : null;
      state.activeBoxId = null;
    }

    updateStageCounts();
    renderSidebar();
    renderCurrentView();
    if (state.currentImageId && (state.stage === "annotate" || state.stage === "review")) {
      loadImageAssets(keepSelection);
    }
  }

  function updateStageCounts() {
    if (!state.project) return;
    const s = state.project.stats || {};
    $("#count-annotate").textContent = (s.unmarked || 0) + (s.annotated || 0);
    $("#count-generate").textContent = s.annotated || 0;
    $("#count-review").textContent = (s.generated || 0) + (s.needs_review || 0);
    $("#count-export").textContent = s.approved || 0;
  }

  // ---------------- Sidebar ----------------

  function renderSidebar() {
    const listEl = $("#image-list");
    if (!state.project) {
      listEl.innerHTML = `<div class="empty-hint">请先点击左上角「打开文件夹」导入图片</div>`;
      $("#sidebar-counter").textContent = "0 / 0";
      return;
    }
    const items = filteredImages();
    $("#sidebar-counter").textContent = `${items.length} / ${state.project.images.length}`;
    listEl.innerHTML = "";
    if (!items.length) {
      listEl.innerHTML = `<div class="empty-hint">当前筛选条件下没有图片</div>`;
      return;
    }

    items.forEach((img) => {
      const el = document.createElement("div");
      el.className = `img-item ${img.id === state.currentImageId ? "active" : ""}`;
      el.dataset.id = img.id;
      const thumbUrl = `/api/projects/${state.project.id}/images/${img.id}/thumb`;
      const boxInfo = img.boxes.length ? `${img.boxes.length}框` : "无框";
      el.innerHTML = `
        <img class="img-thumb" src="${thumbUrl}" loading="lazy" />
        <div class="img-meta">
          <div class="img-name" title="${escapeHtml(img.rel_path)}">${escapeHtml(img.filename)}</div>
          <div class="img-sub">
            <span class="status-pill st-${img.status}">${STATUS_LABELS[img.status] || img.status}</span>
            <span>${boxInfo}</span>
            <span>${escapeHtml(img.ext)}</span>
          </div>
        </div>
      `;
      el.addEventListener("click", () => selectImage(img.id));
      listEl.appendChild(el);
    });
  }

  function selectImage(imageId) {
    if (state.currentImageId === imageId) return;
    state.currentImageId = imageId;
    const img = currentImage();
    state.activeBoxId = img && img.boxes.length ? img.boxes[0].id : null;
    state.maskTool = "none";
    state.maskCanvas = null;
    updateMaskToolUI();
    renderSidebar();
    renderInspector();
    loadImageAssets(false);
  }

  function stepImage(delta) {
    const items = filteredImages();
    if (!items.length) return;
    const idx = items.findIndex((i) => i.id === state.currentImageId);
    const nextIdx = idx < 0 ? 0 : (idx + delta + items.length) % items.length;
    selectImage(items[nextIdx].id);
  }

  // ---------------- Stage Switching & Views ----------------

  function switchStage(stage) {
    state.stage = stage;
    $$(".stage-tab").forEach((b) =>
      b.classList.toggle("active", b.dataset.stage === stage)
    );
    state.maskTool = "none";
    updateMaskToolUI();
    renderCurrentView();
    if (state.project && (stage === "annotate" || stage === "review")) {
      loadImageAssets(true);
    }
  }

  function renderCurrentView() {
    $("#view-empty").classList.add("hidden");
    $("#view-canvas").classList.add("hidden");
    $("#view-generate").classList.add("hidden");
    $("#view-export").classList.add("hidden");
    $("#inspector").classList.add("hidden");

    if (!state.project) {
      $("#view-empty").classList.remove("hidden");
      return;
    }

    if (state.stage === "annotate" || state.stage === "review") {
      $("#view-canvas").classList.remove("hidden");
      $("#inspector").classList.remove("hidden");
      $("#annotate-tools").classList.toggle("hidden", state.stage !== "annotate");
      $("#review-tools").classList.toggle("hidden", state.stage !== "review");
      $("#inspector-annotate").classList.toggle("hidden", state.stage !== "annotate");
      $("#inspector-review").classList.toggle("hidden", state.stage !== "review");
      updateSplitHandleUI();
      renderInspector();
      resizeCanvas();
      drawCanvas();
    } else if (state.stage === "generate") {
      $("#view-generate").classList.remove("hidden");
      renderGeneratePanel();
    } else if (state.stage === "export") {
      $("#view-export").classList.remove("hidden");
      renderExportPanel();
    }
  }

  // ---------------- Image Loading & Canvas ----------------

  function loadImageAssets(keepViewport) {
    const img = currentImage();
    if (!img || !state.project) {
      state.origImgEl = null;
      state.compImgEl = null;
      drawCanvas();
      return;
    }

    const origEl = new Image();
    origEl.onload = () => {
      if (state.currentImageId !== img.id) return;
      state.origImgEl = origEl;
      if (!keepViewport) fitViewport();
      drawCanvas();
    };
    origEl.src = `/api/projects/${state.project.id}/images/${img.id}/original`;

    if (state.stage === "review") {
      refreshCompositePreview();
      loadActiveBoxMask();
    }
  }

  function refreshCompositePreview() {
    const img = currentImage();
    if (!img || !state.project) return;
    state.compositeCacheBuster += 1;
    const compEl = new Image();
    compEl.onload = () => {
      if (state.currentImageId !== img.id) return;
      state.compImgEl = compEl;
      drawCanvas();
    };
    compEl.src = `/api/projects/${state.project.id}/images/${img.id}/composite?max_dim=2048&t=${state.compositeCacheBuster}`;
  }

  async function loadActiveBoxMask() {
    const img = currentImage();
    if (!img || !state.activeBoxId) {
      state.maskCanvas = null;
      return;
    }
    const box = img.boxes.find((b) => b.id === state.activeBoxId);
    if (!box) {
      state.maskCanvas = null;
      return;
    }

    const c = document.createElement("canvas");
    c.width = Math.max(1, box.w);
    c.height = Math.max(1, box.h);
    const ctx = c.getContext("2d");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, c.width, c.height);

    if (box.has_custom_mask) {
      const mImg = new Image();
      mImg.onload = () => {
        ctx.clearRect(0, 0, c.width, c.height);
        ctx.drawImage(mImg, 0, 0, c.width, c.height);
        state.maskCanvas = c;
      };
      mImg.onerror = () => {
        state.maskCanvas = c;
      };
      mImg.src = `/api/projects/${state.project.id}/images/${img.id}/masks/${box.id}?t=${Date.now()}`;
    } else {
      state.maskCanvas = c;
    }
  }

  function resizeCanvas() {
    const stage = $("#canvas-stage");
    const canvas = $("#main-canvas");
    if (!stage || !canvas) return;
    const rect = stage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    drawCanvas();
  }

  function fitViewport() {
    const stage = $("#canvas-stage");
    if (!stage || !state.origImgEl) return;
    const rect = stage.getBoundingClientRect();
    const pad = 28;
    const scaleX = (rect.width - pad * 2) / state.origImgEl.naturalWidth;
    const scaleY = (rect.height - pad * 2) / state.origImgEl.naturalHeight;
    state.zoom = Math.min(scaleX, scaleY, 1.5);
    if (state.zoom <= 0.05) state.zoom = 0.5;
    state.panX = (rect.width - state.origImgEl.naturalWidth * state.zoom) / 2;
    state.panY = (rect.height - state.origImgEl.naturalHeight * state.zoom) / 2;
    updateZoomLabel();
    drawCanvas();
  }

  function updateZoomLabel() {
    $("#zoom-label").textContent = `${Math.round(state.zoom * 100)}%`;
  }

  function screenToImage(clientX, clientY) {
    const rect = $("#main-canvas").getBoundingClientRect();
    const sx = clientX - rect.left;
    const sy = clientY - rect.top;
    return {
      x: (sx - state.panX) / state.zoom,
      y: (sy - state.panY) / state.zoom,
      sx,
      sy,
    };
  }

  function drawCanvas() {
    const canvas = $("#main-canvas");
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    const W = canvas.width / dpr;
    const H = canvas.height / dpr;

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, W, H);

    const img = currentImage();
    if (!img || !state.origImgEl) {
      ctx.restore();
      return;
    }

    const iw = state.origImgEl.naturalWidth;
    const ih = state.origImgEl.naturalHeight;

    ctx.save();
    ctx.translate(state.panX, state.panY);
    ctx.scale(state.zoom, state.zoom);

    if (state.stage === "review") {
      const showOrigOnly = state.spaceHeld || state.compareMode === "original";
      if (showOrigOnly || !state.compImgEl) {
        ctx.drawImage(state.origImgEl, 0, 0, iw, ih);
      } else if (state.compareMode === "split") {
        // Left: Original, Right: Composited
        const splitScreenX = W * state.splitRatio;
        const splitImgX = (splitScreenX - state.panX) / state.zoom;
        ctx.drawImage(state.compImgEl, 0, 0, iw, ih);
        ctx.save();
        ctx.beginPath();
        ctx.rect(0, 0, Math.max(0, Math.min(iw, splitImgX)), ih);
        ctx.clip();
        ctx.drawImage(state.origImgEl, 0, 0, iw, ih);
        ctx.restore();
      } else {
        ctx.drawImage(state.compImgEl, 0, 0, iw, ih);
      }

      // Draw subtle outline of active box when mask tool is active
      if (state.maskTool !== "none" && state.activeBoxId) {
        const box = img.boxes.find((b) => b.id === state.activeBoxId);
        if (box) {
          ctx.strokeStyle = "rgba(91, 124, 250, 0.85)";
          ctx.lineWidth = 1.5 / state.zoom;
          ctx.setLineDash([6 / state.zoom, 4 / state.zoom]);
          if (box.mask_shape === "rectangle") {
            ctx.strokeRect(box.x, box.y, box.w, box.h);
          } else {
            ctx.beginPath();
            ctx.ellipse(
              box.x + box.w / 2,
              box.y + box.h / 2,
              box.w / 2,
              box.h / 2,
              0,
              0,
              Math.PI * 2
            );
            ctx.stroke();
          }
          ctx.setLineDash([]);

          if (state.cursorImgPos) {
            ctx.beginPath();
            ctx.arc(
              state.cursorImgPos.x,
              state.cursorImgPos.y,
              state.maskBrushSize / 2,
              0,
              Math.PI * 2
            );
            ctx.strokeStyle =
              state.maskTool === "erase"
                ? "rgba(248, 113, 113, 0.95)"
                : "rgba(74, 222, 128, 0.95)";
            ctx.lineWidth = 1.8 / state.zoom;
            ctx.stroke();
          }
        }
      }
    } else {
      // Annotate stage: draw original + boxes
      ctx.drawImage(state.origImgEl, 0, 0, iw, ih);

      const allBoxes = [...img.boxes];
      if (state.draftBox) allBoxes.push(state.draftBox);

      allBoxes.forEach((b, idx) => {
        const isDraft = b === state.draftBox;
        const isActive = !isDraft && b.id === state.activeBoxId;
        ctx.fillStyle = isActive
          ? "rgba(91, 124, 250, 0.18)"
          : "rgba(56, 189, 248, 0.12)";
        ctx.fillRect(b.x, b.y, b.w, b.h);

        ctx.strokeStyle = isDraft
          ? "#fbbf24"
          : isActive
          ? "#5b7cfa"
          : "#38bdf8";
        ctx.lineWidth = (isActive ? 2.5 : 1.8) / state.zoom;
        ctx.strokeRect(b.x, b.y, b.w, b.h);

        // Label
        const [tw, th] = computeTargetDim(b.w, b.h);
        const label = isDraft
          ? `${b.w}×${b.h}`
          : `#${idx + 1} (${b.w}×${b.h} → ${tw}×${th})`;
        ctx.font = `${Math.max(10, 12 / state.zoom)}px sans-serif`;
        const padX = 5 / state.zoom;
        const textW = ctx.measureText(label).width;
        const textH = 17 / state.zoom;
        const ly = Math.max(0, b.y - textH - 2 / state.zoom);
        ctx.fillStyle = isActive ? "#5b7cfa" : "rgba(15, 17, 23, 0.85)";
        ctx.fillRect(b.x, ly, textW + padX * 2, textH);
        ctx.fillStyle = "#fff";
        ctx.fillText(label, b.x + padX, ly + 12.5 / state.zoom);

        // Resize handles on active box
        if (isActive) {
          const hs = 8 / state.zoom;
          ctx.fillStyle = "#fff";
          ctx.strokeStyle = "#5b7cfa";
          ctx.lineWidth = 1.5 / state.zoom;
          const corners = [
            [b.x, b.y],
            [b.x + b.w, b.y],
            [b.x, b.y + b.h],
            [b.x + b.w, b.y + b.h],
          ];
          corners.forEach(([cx, cy]) => {
            ctx.fillRect(cx - hs / 2, cy - hs / 2, hs, hs);
            ctx.strokeRect(cx - hs / 2, cy - hs / 2, hs, hs);
          });
        }
      });
    }

    ctx.restore();
    ctx.restore();

    // Top-left canvas badge
    const badge = $("#canvas-badge");
    if (state.stage === "review") {
      if (state.spaceHeld || state.compareMode === "original") {
        badge.textContent = "原图 (Original)";
        badge.classList.remove("hidden");
      } else if (state.compareMode === "split") {
        badge.textContent = "左：原图  |  右：无缝合成";
        badge.classList.remove("hidden");
      } else if (state.maskTool === "erase") {
        badge.textContent = "橡皮擦模式：涂抹区域将还原为原图";
        badge.classList.remove("hidden");
      } else if (state.maskTool === "paint") {
        badge.textContent = "画笔模式：涂抹区域将恢复 AI 去码内容";
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    } else if (img.skipped) {
      badge.textContent = "已标记跳过（无码，不导出）";
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }

  // ---------------- Canvas Mouse / Pointer Interaction ----------------

  function hitTestCorner(box, ix, iy) {
    const tol = 10 / state.zoom;
    const corners = [
      ["nw", box.x, box.y],
      ["ne", box.x + box.w, box.y],
      ["sw", box.x, box.y + box.h],
      ["se", box.x + box.w, box.y + box.h],
    ];
    for (const [name, cx, cy] of corners) {
      if (Math.abs(ix - cx) <= tol && Math.abs(iy - cy) <= tol) return name;
    }
    return null;
  }

  function paintMaskPoint(ix, iy) {
    const img = currentImage();
    if (!img || !state.activeBoxId || !state.maskCanvas) return;
    const box = img.boxes.find((b) => b.id === state.activeBoxId);
    if (!box) return;

    const lx = ix - box.x;
    const ly = iy - box.y;
    const ctx = state.maskCanvas.getContext("2d");
    ctx.beginPath();
    ctx.arc(lx, ly, state.maskBrushSize / 2, 0, Math.PI * 2);
    ctx.fillStyle = state.maskTool === "erase" ? "#000000" : "#ffffff";
    ctx.fill();
    state.maskDirty = true;
  }

  async function flushMaskUpload() {
    if (!state.maskDirty || !state.maskCanvas || !state.activeBoxId || !state.project) return;
    const img = currentImage();
    if (!img) return;
    state.maskDirty = false;
    const dataUrl = state.maskCanvas.toDataURL("image/png");
    try {
      await api(
        `/api/projects/${state.project.id}/images/${img.id}/masks/${state.activeBoxId}`,
        {
          method: "PUT",
          body: JSON.stringify({ data_url: dataUrl }),
        }
      );
      const box = img.boxes.find((b) => b.id === state.activeBoxId);
      if (box) box.has_custom_mask = true;
      refreshCompositePreview();
    } catch (e) {
      showToast(e.message);
    }
  }

  function onCanvasPointerDown(e) {
    const img = currentImage();
    if (!img || !state.origImgEl) return;
    const canvas = $("#main-canvas");
    canvas.setPointerCapture(e.pointerId);

    const pos = screenToImage(e.clientX, e.clientY);

    // Middle click or Space+drag or Pan tool -> pan
    if (
      e.button === 1 ||
      state.spaceHeld ||
      (state.stage === "annotate" && state.annotateTool === "pan")
    ) {
      state.dragMode = "pan";
      state.dragStart = { x: e.clientX, y: e.clientY, panX: state.panX, panY: state.panY };
      return;
    }

    if (state.stage === "review") {
      if (state.maskTool !== "none" && state.activeBoxId) {
        state.dragMode = "mask";
        paintMaskPoint(pos.x, pos.y);
        drawCanvas();
      } else {
        state.dragMode = "pan";
        state.dragStart = { x: e.clientX, y: e.clientY, panX: state.panX, panY: state.panY };
      }
      return;
    }

    // Annotate stage
    const activeBox = img.boxes.find((b) => b.id === state.activeBoxId);
    if (activeBox) {
      const corner = hitTestCorner(activeBox, pos.x, pos.y);
      if (corner) {
        state.dragMode = "resize";
        state.resizeCorner = corner;
        state.dragStart = pos;
        state.dragBoxSnapshot = { ...activeBox };
        return;
      }
    }

    // Check if clicking inside an existing box
    for (let i = img.boxes.length - 1; i >= 0; i--) {
      const b = img.boxes[i];
      if (pos.x >= b.x && pos.x <= b.x + b.w && pos.y >= b.y && pos.y <= b.y + b.h) {
        state.activeBoxId = b.id;
        state.dragMode = "move";
        state.dragStart = pos;
        state.dragBoxSnapshot = { ...b };
        renderInspector();
        drawCanvas();
        return;
      }
    }

    // Start drawing a new box
    const iw = state.origImgEl.naturalWidth;
    const ih = state.origImgEl.naturalHeight;
    const sx = Math.max(0, Math.min(iw, Math.round(pos.x)));
    const sy = Math.max(0, Math.min(ih, Math.round(pos.y)));
    state.dragMode = "draw";
    state.dragStart = { x: sx, y: sy };
    state.draftBox = { x: sx, y: sy, w: 0, h: 0 };
    drawCanvas();
  }

  function onCanvasPointerMove(e) {
    const img = currentImage();
    if (!img || !state.origImgEl) return;
    const pos = screenToImage(e.clientX, e.clientY);
    state.cursorImgPos = pos;

    if (!state.dragMode) {
      if (state.stage === "review" && state.maskTool !== "none") {
        drawCanvas();
      }
      return;
    }

    const iw = state.origImgEl.naturalWidth;
    const ih = state.origImgEl.naturalHeight;

    if (state.dragMode === "pan") {
      state.panX = state.dragStart.panX + (e.clientX - state.dragStart.x);
      state.panY = state.dragStart.panY + (e.clientY - state.dragStart.y);
      drawCanvas();
      return;
    }

    if (state.dragMode === "mask") {
      paintMaskPoint(pos.x, pos.y);
      drawCanvas();
      return;
    }

    if (state.dragMode === "draw") {
      const cx = Math.max(0, Math.min(iw, Math.round(pos.x)));
      const cy = Math.max(0, Math.min(ih, Math.round(pos.y)));
      state.draftBox = {
        x: Math.min(state.dragStart.x, cx),
        y: Math.min(state.dragStart.y, cy),
        w: Math.abs(cx - state.dragStart.x),
        h: Math.abs(cy - state.dragStart.y),
      };
      drawCanvas();
      return;
    }

    const box = img.boxes.find((b) => b.id === state.activeBoxId);
    if (!box || !state.dragBoxSnapshot) return;
    const snap = state.dragBoxSnapshot;

    if (state.dragMode === "move") {
      const dx = Math.round(pos.x - state.dragStart.x);
      const dy = Math.round(pos.y - state.dragStart.y);
      box.x = Math.max(0, Math.min(iw - snap.w, snap.x + dx));
      box.y = Math.max(0, Math.min(ih - snap.h, snap.y + dy));
      drawCanvas();
    } else if (state.dragMode === "resize") {
      const cx = Math.max(0, Math.min(iw, Math.round(pos.x)));
      const cy = Math.max(0, Math.min(ih, Math.round(pos.y)));
      let x1 = snap.x;
      let y1 = snap.y;
      let x2 = snap.x + snap.w;
      let y2 = snap.y + snap.h;
      if (state.resizeCorner.includes("w")) x1 = Math.min(x2 - 16, cx);
      if (state.resizeCorner.includes("e")) x2 = Math.max(x1 + 16, cx);
      if (state.resizeCorner.includes("n")) y1 = Math.min(y2 - 16, cy);
      if (state.resizeCorner.includes("s")) y2 = Math.max(y1 + 16, cy);
      box.x = x1;
      box.y = y1;
      box.w = x2 - x1;
      box.h = y2 - y1;
      drawCanvas();
    }
  }

  async function onCanvasPointerUp() {
    const mode = state.dragMode;
    state.dragMode = null;

    if (mode === "mask") {
      await flushMaskUpload();
      return;
    }

    const img = currentImage();
    if (!img) return;

    if (mode === "draw") {
      const d = state.draftBox;
      state.draftBox = null;
      if (d && d.w >= 16 && d.h >= 16) {
        const newBox = {
          id: "box_" + Math.random().toString(36).slice(2, 8),
          x: d.x,
          y: d.y,
          w: d.w,
          h: d.h,
          prompt: null,
          defry: null,
          blend_mode: state.settings ? state.settings.default_blend_mode : "feather",
          mask_shape: state.settings ? state.settings.default_mask_shape : "ellipse",
          feather_px: state.settings ? state.settings.default_feather_px : 16,
          has_custom_mask: false,
          candidates: [],
          selected_candidate_id: null,
        };
        img.boxes.push(newBox);
        state.activeBoxId = newBox.id;
        await saveBoxesForCurrentImage();
      } else {
        drawCanvas();
      }
    } else if (mode === "move" || mode === "resize") {
      await saveBoxesForCurrentImage();
    }
  }

  async function saveBoxesForCurrentImage() {
    const img = currentImage();
    if (!img || !state.project) return;
    try {
      const proj = await api(
        `/api/projects/${state.project.id}/images/${img.id}/boxes`,
        {
          method: "PUT",
          body: JSON.stringify({ boxes: img.boxes }),
        }
      );
      setProject(proj, true);
    } catch (e) {
      showToast(e.message);
    }
  }

  // ---------------- Inspector Rendering ----------------

  function renderInspector() {
    const img = currentImage();
    if (!img) return;

    if (state.stage === "annotate") {
      renderAnnotateInspector(img);
    } else if (state.stage === "review") {
      renderReviewInspector(img);
    }
  }

  function renderAnnotateInspector(img) {
    $("#ann-img-name").textContent = img.filename;
    $("#ann-img-meta").textContent = `${img.width}×${img.height} · ${img.format}`;

    const skipBtn = $("#btn-toggle-skip");
    skipBtn.textContent = img.skipped ? "取消跳过" : "跳过此图(无码)";
    skipBtn.classList.toggle("btn-active", img.skipped);

    const listEl = $("#box-list");
    listEl.innerHTML = "";
    if (!img.boxes.length) {
      listEl.innerHTML = `<div class="muted-xs">尚未画框</div>`;
      $("#active-box-editor").classList.add("hidden");
      return;
    }

    if (!img.boxes.some((b) => b.id === state.activeBoxId)) {
      state.activeBoxId = img.boxes[0].id;
    }

    img.boxes.forEach((b, idx) => {
      const row = document.createElement("div");
      row.className = `box-row ${b.id === state.activeBoxId ? "active" : ""}`;
      const [tw, th] = computeTargetDim(b.w, b.h);
      row.innerHTML = `
        <div>
          <div style="font-weight:600">框 #${idx + 1}</div>
          <div class="muted-xs">${b.w}×${b.h} → API ${tw}×${th} · ${b.candidates.length}候选</div>
        </div>
        <button class="btn-icon" title="删除框">✕</button>
      `;
      row.addEventListener("click", () => {
        state.activeBoxId = b.id;
        renderAnnotateInspector(img);
        drawCanvas();
      });
      row.querySelector(".btn-icon").addEventListener("click", async (ev) => {
        ev.stopPropagation();
        img.boxes = img.boxes.filter((x) => x.id !== b.id);
        if (state.activeBoxId === b.id) {
          state.activeBoxId = img.boxes.length ? img.boxes[0].id : null;
        }
        await saveBoxesForCurrentImage();
      });
      listEl.appendChild(row);
    });

    const activeBox = img.boxes.find((b) => b.id === state.activeBoxId);
    if (activeBox) {
      $("#active-box-editor").classList.remove("hidden");
      $("#box-prompt-input").value = activeBox.prompt ?? "";
      $("#box-defry-input").value = activeBox.defry ?? "";
    } else {
      $("#active-box-editor").classList.add("hidden");
    }
  }

  function renderReviewInspector(img) {
    $("#rev-img-name").textContent = img.filename;
    const badge = $("#rev-status-badge");
    badge.className = `status-pill st-${img.status}`;
    badge.textContent = STATUS_LABELS[img.status] || img.status;
    $("#rev-note-input").value = img.review_note || "";

    const tabsEl = $("#rev-box-tabs");
    tabsEl.innerHTML = "";
    if (!img.boxes.length) {
      tabsEl.innerHTML = `<span class="muted-xs">此图尚无框选区域</span>`;
      $("#candidate-grid").innerHTML = `<div class="muted-xs">请先返回「标注框选」画框并生成</div>`;
      $("#rev-cand-count").textContent = "0 张";
      return;
    }

    if (!img.boxes.some((b) => b.id === state.activeBoxId)) {
      state.activeBoxId = img.boxes[0].id;
      loadActiveBoxMask();
    }

    img.boxes.forEach((b, idx) => {
      const btn = document.createElement("button");
      btn.className = `box-tab ${b.id === state.activeBoxId ? "active" : ""}`;
      btn.textContent = `框 #${idx + 1} (${b.candidates.length})`;
      btn.addEventListener("click", () => {
        state.activeBoxId = b.id;
        loadActiveBoxMask();
        renderReviewInspector(img);
        drawCanvas();
      });
      tabsEl.appendChild(btn);
    });

    const box = img.boxes.find((b) => b.id === state.activeBoxId);
    if (!box) return;

    $("#rev-cand-count").textContent = `${box.candidates.length} 张`;
    $("#rev-mask-shape").value = box.mask_shape || "ellipse";
    $("#rev-blend-mode").value = box.blend_mode || "feather";
    $("#rev-feather-slider").value = box.feather_px ?? 16;
    $("#rev-feather-val").textContent = `${box.feather_px ?? 16} px`;

    $("#rev-reroll-prompt").value =
      box.prompt !== null && box.prompt !== undefined
        ? box.prompt
        : state.settings
        ? state.settings.default_prompt
        : "";
    $("#rev-reroll-defry").value =
      box.defry !== null && box.defry !== undefined
        ? box.defry
        : state.settings
        ? state.settings.default_defry
        : 3;
    $("#rev-reroll-count").value = state.settings
      ? state.settings.default_num_candidates
      : 4;

    const grid = $("#candidate-grid");
    grid.innerHTML = "";
    if (!box.candidates.length) {
      grid.innerHTML = `<div class="muted-xs" style="grid-column:1/-1">此框尚未生成候选图，点击下方「追加生成」即可生成。</div>`;
      return;
    }

    box.candidates.forEach((c, idx) => {
      const card = document.createElement("div");
      const isSel = c.id === box.selected_candidate_id;
      card.className = `cand-card ${isSel ? "selected" : ""}`;
      const url = `/api/projects/${state.project.id}/images/${img.id}/candidates/${box.id}/${c.filename}`;
      card.innerHTML = `
        <img src="${url}" loading="lazy" />
        <span class="cand-badge">${isSel ? "✓ #" + (idx + 1) : "#" + (idx + 1)}</span>
      `;
      card.addEventListener("click", () => selectCandidate(box.id, c.id));
      grid.appendChild(card);
    });
  }

  async function selectCandidate(boxId, candidateId, extra = {}) {
    const img = currentImage();
    if (!img || !state.project) return;
    try {
      const proj = await api(
        `/api/projects/${state.project.id}/images/${img.id}/select`,
        {
          method: "POST",
          body: JSON.stringify({
            box_id: boxId,
            candidate_id: candidateId,
            ...extra,
          }),
        }
      );
      setProject(proj, true);
      refreshCompositePreview();
    } catch (e) {
      showToast(e.message);
    }
  }

  function updateMaskToolUI() {
    $$("#mask-tool-seg .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.maskTool === state.maskTool)
    );
    $("#mask-brush-controls").classList.toggle("hidden", state.maskTool === "none");
  }

  function updateSplitHandleUI() {
    const show = state.stage === "review" && state.compareMode === "split";
    const handle = $("#split-handle");
    handle.classList.toggle("hidden", !show);
    if (show) {
      handle.style.left = `${state.splitRatio * 100}%`;
    }
  }

  // ---------------- Stage 2: Batch Generate ----------------

  function renderGeneratePanel() {
    if (!state.project) return;
    const s = state.project.stats || {};
    const totalBoxes = state.project.images.reduce(
      (acc, i) => acc + (i.skipped ? 0 : i.boxes.length),
      0
    );
    const pendingBoxes = state.project.images.reduce(
      (acc, i) =>
        acc +
        (i.skipped ? 0 : i.boxes.filter((b) => b.candidates.length === 0).length),
      0
    );

    $("#gen-stats-grid").innerHTML = `
      <div class="stat-card"><div class="stat-val">${s.annotated || 0}</div><div class="stat-lbl">待生成图片</div></div>
      <div class="stat-card"><div class="stat-val">${pendingBoxes} / ${totalBoxes}</div><div class="stat-lbl">未生成框 / 总框数</div></div>
      <div class="stat-card"><div class="stat-val">${s.needs_review || 0}</div><div class="stat-lbl">需复核图片</div></div>
      <div class="stat-card"><div class="stat-val">${s.skipped || 0}</div><div class="stat-lbl">已跳过(无码)</div></div>
    `;
  }

  let jobPillDismissedId = null;

  function openJobDrawer() {
    $("#bg-popover").classList.add("hidden");
    $("#job-drawer").classList.remove("hidden");
  }

  function showImmediateJobError(errMsg) {
    const fakeJob = {
      job_id: "err_" + Date.now(),
      running: false,
      cancelled: false,
      total_tasks: 1,
      completed_tasks: 0,
      failed_tasks: 1,
      current_label: "启动生成失败",
      errors: [errMsg],
    };
    jobPillDismissedId = null;
    updateProgressBox(fakeJob);
    renderJobPill(fakeJob);
    openJobDrawer();
  }

  function renderJobPill(job) {
    const pill = $("#job-pill");
    const icon = $("#job-pill-icon");
    const text = $("#job-pill-text");
    const cancelMini = $("#btn-cancel-job-mini");
    const dismissMini = $("#btn-dismiss-job-pill");

    pill.classList.remove("is-error", "is-done");

    if (job.running) {
      pill.classList.remove("hidden");
      icon.className = "spinner";
      icon.textContent = "";
      text.textContent = `${job.completed_tasks}/${job.total_tasks} · ${job.current_label}`;
      cancelMini.classList.remove("hidden");
      dismissMini.classList.add("hidden");
      return;
    }

    if (!job.total_tasks || jobPillDismissedId === job.job_id) {
      pill.classList.add("hidden");
      return;
    }

    pill.classList.remove("hidden");
    cancelMini.classList.add("hidden");
    dismissMini.classList.remove("hidden");

    if (job.failed_tasks > 0 || (job.errors && job.errors.length > 0)) {
      pill.classList.add("is-error");
      icon.className = "";
      icon.textContent = "⚠";
      text.textContent = `失败 ${job.failed_tasks} / 成功 ${job.completed_tasks} · 查看报错`;
    } else if (job.cancelled) {
      icon.className = "";
      icon.textContent = "■";
      text.textContent = `已取消 (${job.completed_tasks}/${job.total_tasks})`;
    } else {
      pill.classList.add("is-done");
      icon.className = "";
      icon.textContent = "✓";
      text.textContent = `生成完成 ${job.completed_tasks}/${job.total_tasks}`;
    }
  }

  async function triggerGeneration(payload) {
    if (!state.project) return;
    try {
      const job = await api(`/api/projects/${state.project.id}/generate`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      jobPillDismissedId = null;
      showToast("已开始调用 Colorize 生成...");
      // When triggered outside Stage 2 (e.g. Annotate / Review), auto-open floating progress drawer
      if (state.stage !== "generate") {
        openJobDrawer();
      }
      if (job) {
        updateProgressBox(job);
        renderJobPill(job);
      }
      pollJobStatus();
    } catch (e) {
      showToast(e.message, 4500);
      showImmediateJobError(e.message);
    }
  }

  async function pollJobStatus() {
    clearTimeout(state.jobPollTimer);
    try {
      const job = await api("/api/jobs/current");
      const box = $("#gen-progress-box");

      if (job.running) {
        state.lastJobRunning = true;
        jobPillDismissedId = null;
        $("#btn-cancel-batch-gen").classList.remove("hidden");
        box.classList.remove("hidden");
        updateProgressBox(job);
        renderJobPill(job);

        // Periodically refresh project so newly generated candidates appear live
        if (state.project) {
          const proj = await api(`/api/projects/${state.project.id}`);
          setProject(proj, true);
        }
        state.jobPollTimer = setTimeout(pollJobStatus, 1800);
      } else {
        $("#btn-cancel-batch-gen").classList.add("hidden");
        if (job.total_tasks > 0) {
          box.classList.remove("hidden");
          updateProgressBox(job);
        }
        renderJobPill(job);

        if (state.lastJobRunning) {
          state.lastJobRunning = false;
          if (state.project) {
            const proj = await api(`/api/projects/${state.project.id}`);
            setProject(proj, true);
            if (state.stage === "review") refreshCompositePreview();
          }
          if (job.failed_tasks > 0 || (job.errors && job.errors.length > 0)) {
            openJobDrawer();
            showToast(
              `生成结束：成功 ${job.completed_tasks}，失败 ${job.failed_tasks}（请查看右上角报错详情）`,
              5000
            );
          } else {
            showToast(
              job.cancelled
                ? "生成任务已取消"
                : `生成完成：成功 ${job.completed_tasks} 张`
            );
          }
        }
      }
    } catch (_) {}
  }

  function updateProgressBox(job) {
    const pct =
      job.total_tasks > 0
        ? Math.round(((job.completed_tasks + job.failed_tasks) / job.total_tasks) * 100)
        : 0;
    const labelText = job.current_label || "";
    const ratioText = `${job.completed_tasks} 成功 / ${job.failed_tasks} 失败 (共 ${job.total_tasks})`;

    // Stage 2 progress box
    $("#gen-progress-label").textContent = labelText;
    $("#gen-progress-ratio").textContent = ratioText;
    $("#gen-progress-fill").style.width = `${pct}%`;

    // Global floating drawer
    $("#drawer-progress-label").textContent = labelText;
    $("#drawer-progress-ratio").textContent = ratioText;
    $("#drawer-progress-fill").style.width = `${pct}%`;
    $("#btn-cancel-job-drawer").classList.toggle("hidden", !job.running);

    const badge = $("#job-drawer-badge");
    if (job.running) {
      badge.className = "status-pill st-annotated";
      badge.textContent = "运行中";
    } else if (job.failed_tasks > 0 || (job.errors && job.errors.length > 0)) {
      badge.className = "status-pill st-needs_review";
      badge.textContent = job.completed_tasks > 0 ? "部分失败" : "执行失败";
    } else if (job.cancelled) {
      badge.className = "status-pill st-skipped";
      badge.textContent = "已取消";
    } else {
      badge.className = "status-pill st-approved";
      badge.textContent = "已完成";
    }

    const errHtml =
      job.errors && job.errors.length
        ? job.errors.map((e) => `<div>• ${escapeHtml(e)}</div>`).join("")
        : "";

    for (const sel of ["#gen-errors", "#drawer-errors"]) {
      const errEl = $(sel);
      if (errHtml) {
        errEl.classList.remove("hidden");
        errEl.innerHTML = errHtml;
      } else {
        errEl.classList.add("hidden");
        errEl.innerHTML = "";
      }
    }
  }

  // ---------------- Stage 4: Export ----------------

  function renderExportPanel() {
    if (!state.project) return;
    const s = state.project.stats || {};
    const selectedCount = state.project.images.filter(
      (i) => !i.skipped && i.boxes.some((b) => b.selected_candidate_id)
    ).length;

    $("#export-stats-grid").innerHTML = `
      <div class="stat-card"><div class="stat-val" style="color:var(--success)">${s.approved || 0}</div><div class="stat-lbl">已通过复核</div></div>
      <div class="stat-card"><div class="stat-val">${selectedCount}</div><div class="stat-lbl">已选定候选图</div></div>
      <div class="stat-card"><div class="stat-val" style="color:var(--warn)">${s.needs_review || 0}</div><div class="stat-lbl">仍需复核</div></div>
      <div class="stat-card"><div class="stat-val">${s.skipped || 0}</div><div class="stat-lbl">已跳过(不导出)</div></div>
    `;
  }

  async function runExport() {
    if (!state.project) return;
    const mode = $("#export-mode").value;
    const outputDir = $("#export-output-dir").value.trim();
    const btn = $("#btn-run-export");
    btn.disabled = true;
    btn.textContent = "正在合成并导出...";
    try {
      const res = await api(`/api/projects/${state.project.id}/export`, {
        method: "POST",
        body: JSON.stringify({ mode, output_dir: outputDir || null }),
      });
      const box = $("#export-result-box");
      box.classList.remove("hidden");
      box.innerHTML = `
        <div style="font-weight:600; margin-bottom:6px; color:var(--success)">
          导出完成：成功输出 ${res.exported_count} 张图片
        </div>
        <div class="muted-xs" style="margin-bottom:6px">
          输出目录：${escapeHtml(res.output_dir)}<br/>
          已跳过无码图（未输出）：${res.skipped_count} 张 · 未就绪/未通过：${res.unready_count} 张
        </div>
        ${
          res.errors.length
            ? `<div class="error-log">${res.errors.map((e) => escapeHtml(e)).join("<br/>")}</div>`
            : ""
        }
      `;
      showToast(`已导出 ${res.exported_count} 张图片`);
    } catch (e) {
      showToast(e.message, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "开始批量合成并导出";
    }
  }

  // ---------------- Event Bindings ----------------

  function bindEvents() {
    window.addEventListener("resize", resizeCanvas);

    // Stage tabs
    $$(".stage-tab").forEach((btn) =>
      btn.addEventListener("click", () => switchStage(btn.dataset.stage))
    );

    // Sidebar filter
    $("#status-filter").addEventListener("change", (e) => {
      state.filter = e.target.value;
      renderSidebar();
    });

    // Folder modal
    $("#btn-open-folder").addEventListener("click", openFolderModal);
    $("#btn-welcome-open").addEventListener("click", openFolderModal);
    $("#btn-dir-up").addEventListener("click", (e) => {
      const parent = e.currentTarget.dataset.parent;
      if (parent) browseDir(parent);
    });
    $("#btn-native-pick").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder");
        if (res.path) {
          $("#input-folder-path").value = res.path;
          browseDir(res.path);
        }
      } catch (e) {
        showToast(e.message);
      }
    });
    $("#btn-pick-input-output").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder?purpose=output");
        if (res.path) $("#input-output-dir").value = res.path;
      } catch (e) {
        showToast(e.message);
      }
    });
    $("#btn-confirm-open-folder").addEventListener("click", () => {
      const p = $("#input-folder-path").value.trim();
      if (!p) return showToast("请输入或选择文件夹路径");
      const rec = $("#input-folder-recursive").checked;
      const out = $("#input-output-dir").value.trim();
      openProjectByPath(p, rec, out);
    });

    // Settings modal
    const openSettings = () => {
      if (!state.settings) return;
      $("#set-api-base-url").value = state.settings.api_base_url || "https://image.novelai.net";
      $("#set-api-token").value = state.settings.api_token || "";
      $("#set-proxy-url").value = state.settings.proxy_url || "";
      $("#set-num-candidates").value = state.settings.default_num_candidates;
      $("#set-defry").value = state.settings.default_defry;
      $("#set-prompt").value = state.settings.default_prompt || "";
      $("#set-delay").value = state.settings.request_delay_sec;
      $("#set-feather").value = state.settings.default_feather_px;
      $("#set-mask-shape").value = state.settings.default_mask_shape || "ellipse";
      $("#set-output-root").value = state.settings.output_root || "./output";
      $("#set-opus-limit").checked = !!state.settings.opus_free_limit;
      $("#modal-settings").classList.remove("hidden");
    };
    $("#btn-settings").addEventListener("click", openSettings);
    $("#btn-welcome-settings").addEventListener("click", openSettings);
    $("#btn-pick-output-root").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder?purpose=output");
        if (res.path) $("#set-output-root").value = res.path;
      } catch (e) {
        showToast(e.message);
      }
    });

    $("#btn-save-settings").addEventListener("click", async () => {
      const payload = {
        ...state.settings,
        api_base_url: $("#set-api-base-url").value.trim() || "https://image.novelai.net",
        api_token: $("#set-api-token").value.trim(),
        proxy_url: $("#set-proxy-url").value.trim(),
        default_num_candidates: parseInt($("#set-num-candidates").value, 10) || 4,
        default_defry: parseInt($("#set-defry").value, 10) || 0,
        default_prompt: $("#set-prompt").value.trim(),
        request_delay_sec: parseFloat($("#set-delay").value) || 0,
        default_feather_px: parseInt($("#set-feather").value, 10) || 16,
        default_mask_shape: $("#set-mask-shape").value || "ellipse",
        output_root: $("#set-output-root").value.trim() || "./output",
        opus_free_limit: $("#set-opus-limit").checked,
      };
      try {
        state.settings = await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        $("#gen-num-candidates").value = state.settings.default_num_candidates;
        $("#gen-defry").value = state.settings.default_defry;
        $("#gen-prompt").value = state.settings.default_prompt;
        $("#modal-settings").classList.add("hidden");
        showToast("设置已保存");
      } catch (e) {
        showToast(e.message);
      }
    });

    // Close modals
    $$(".modal-close, .modal-backdrop").forEach((el) =>
      el.addEventListener("click", () => {
        $$(".modal").forEach((m) => m.classList.add("hidden"));
      })
    );

    // Canvas events
    const canvas = $("#main-canvas");
    canvas.addEventListener("pointerdown", onCanvasPointerDown);
    canvas.addEventListener("pointermove", onCanvasPointerMove);
    canvas.addEventListener("pointerup", onCanvasPointerUp);
    canvas.addEventListener(
      "wheel",
      (e) => {
        if (!state.origImgEl) return;
        e.preventDefault();
        const rect = canvas.getBoundingClientRect();
        const sx = e.clientX - rect.left;
        const sy = e.clientY - rect.top;
        const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        const nextZoom = Math.max(0.1, Math.min(8, state.zoom * factor));
        state.panX = sx - ((sx - state.panX) / state.zoom) * nextZoom;
        state.panY = sy - ((sy - state.panY) / state.zoom) * nextZoom;
        state.zoom = nextZoom;
        updateZoomLabel();
        drawCanvas();
      },
      { passive: false }
    );

    // Annotate toolbar
    $("#tool-box").addEventListener("click", () => {
      state.annotateTool = "box";
      $("#tool-box").classList.add("btn-active");
      $("#tool-pan").classList.remove("btn-active");
    });
    $("#tool-pan").addEventListener("click", () => {
      state.annotateTool = "pan";
      $("#tool-pan").classList.add("btn-active");
      $("#tool-box").classList.remove("btn-active");
    });
    $("#btn-clear-boxes").addEventListener("click", async () => {
      const img = currentImage();
      if (!img) return;
      img.boxes = [];
      state.activeBoxId = null;
      await saveBoxesForCurrentImage();
    });
    $("#btn-toggle-skip").addEventListener("click", toggleSkipCurrent);
    $("#btn-zoom-in").addEventListener("click", () => {
      state.zoom = Math.min(8, state.zoom * 1.2);
      updateZoomLabel();
      drawCanvas();
    });
    $("#btn-zoom-out").addEventListener("click", () => {
      state.zoom = Math.max(0.1, state.zoom / 1.2);
      updateZoomLabel();
      drawCanvas();
    });
    $("#btn-zoom-fit").addEventListener("click", fitViewport);
    $("#btn-prev-img").addEventListener("click", () => stepImage(-1));
    $("#btn-next-img").addEventListener("click", () => stepImage(1));

    // Per-box parameter edits in Stage 1
    $("#box-prompt-input").addEventListener("change", async (e) => {
      const img = currentImage();
      const box = img && img.boxes.find((b) => b.id === state.activeBoxId);
      if (!box) return;
      box.prompt = e.target.value.trim() || null;
      await saveBoxesForCurrentImage();
    });
    $("#box-defry-input").addEventListener("change", async (e) => {
      const img = currentImage();
      const box = img && img.boxes.find((b) => b.id === state.activeBoxId);
      if (!box) return;
      box.defry = e.target.value === "" ? null : parseInt(e.target.value, 10);
      await saveBoxesForCurrentImage();
    });
    $("#btn-delete-active-box").addEventListener("click", async () => {
      const img = currentImage();
      if (!img || !state.activeBoxId) return;
      img.boxes = img.boxes.filter((b) => b.id !== state.activeBoxId);
      state.activeBoxId = img.boxes.length ? img.boxes[0].id : null;
      await saveBoxesForCurrentImage();
    });
    $("#btn-gen-current-img").addEventListener("click", () => {
      const img = currentImage();
      if (!img) return;
      triggerGeneration({
        image_ids: [img.id],
        only_missing: false,
        append: false,
      });
    });

    // Stage 2 batch buttons
    $("#btn-start-batch-gen").addEventListener("click", () => {
      triggerGeneration({
        num_candidates: parseInt($("#gen-num-candidates").value, 10) || 4,
        defry: parseInt($("#gen-defry").value, 10),
        prompt: $("#gen-prompt").value.trim(),
        only_missing: $("#gen-only-missing").checked,
        append: false,
      });
    });
    $("#btn-regen-needs-review").addEventListener("click", () => {
      if (!state.project) return;
      const ids = state.project.images
        .filter((i) => i.status === "needs_review")
        .map((i) => i.id);
      if (!ids.length) return showToast("当前没有标记为「需复核」的图片");
      triggerGeneration({
        image_ids: ids,
        num_candidates: parseInt($("#gen-num-candidates").value, 10) || 4,
        defry: parseInt($("#gen-defry").value, 10),
        prompt: $("#gen-prompt").value.trim(),
        only_missing: false,
        append: true,
      });
    });
    const cancelJob = async (ev) => {
      if (ev) ev.stopPropagation();
      await api("/api/jobs/cancel", { method: "POST" });
      showToast("正在取消任务...");
    };
    $("#btn-cancel-batch-gen").addEventListener("click", cancelJob);
    $("#btn-cancel-job-mini").addEventListener("click", cancelJob);
    $("#btn-cancel-job-drawer").addEventListener("click", cancelJob);

    // Floating Job Drawer toggle & dismiss
    $("#job-pill").addEventListener("click", () => {
      const drawer = $("#job-drawer");
      if (drawer.classList.contains("hidden")) {
        openJobDrawer();
      } else {
        drawer.classList.add("hidden");
      }
    });
    $("#btn-close-job-drawer").addEventListener("click", () => {
      $("#job-drawer").classList.add("hidden");
    });
    $("#btn-dismiss-job-pill").addEventListener("click", async (ev) => {
      ev.stopPropagation();
      try {
        const job = await api("/api/jobs/current");
        jobPillDismissedId = job.job_id || "dismissed";
      } catch (_) {
        jobPillDismissedId = "dismissed";
      }
      $("#job-pill").classList.add("hidden");
      $("#job-drawer").classList.add("hidden");
    });

    // Custom Background Popover & Controls
    $("#btn-bg-settings").addEventListener("click", () => {
      $("#job-drawer").classList.add("hidden");
      $("#bg-popover").classList.toggle("hidden");
    });
    $("#btn-close-bg-popover").addEventListener("click", () => {
      $("#bg-popover").classList.add("hidden");
    });
    $("#btn-upload-bg").addEventListener("click", () => {
      $("#bg-file-input").click();
    });
    $("#bg-file-input").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await fetch("/api/background", { method: "POST", body: fd });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          throw new Error(data.detail || "上传背景失败");
        }
        state.settings.bg_image_enabled = true;
        applyBackgroundFromSettings(true);
        showToast("已应用自定义背景");
      } catch (err) {
        showToast(err.message, 4000);
      } finally {
        e.target.value = "";
      }
    });
    $("#btn-clear-bg").addEventListener("click", async () => {
      try {
        await api("/api/background", { method: "DELETE" });
        state.settings.bg_image_enabled = false;
        applyBackgroundFromSettings(false);
        showToast("已清除自定义背景");
      } catch (err) {
        showToast(err.message);
      }
    });

    let bgSaveTimer = null;
    const persistBgSettings = () => {
      clearTimeout(bgSaveTimer);
      bgSaveTimer = setTimeout(async () => {
        if (!state.settings) return;
        try {
          await api("/api/settings", {
            method: "PUT",
            body: JSON.stringify(state.settings),
          });
        } catch (_) {}
      }, 250);
    };
    $("#bg-opacity-slider").addEventListener("input", (e) => {
      const pct = parseInt(e.target.value, 10);
      $("#bg-opacity-val").textContent = `${pct}%`;
      if (state.settings) state.settings.bg_opacity = pct / 100;
      document.documentElement.style.setProperty("--bg-opacity", String(pct / 100));
      persistBgSettings();
    });
    $("#bg-blur-slider").addEventListener("input", (e) => {
      const px = parseInt(e.target.value, 10);
      $("#bg-blur-val").textContent = `${px} px`;
      if (state.settings) state.settings.bg_blur_px = px;
      document.documentElement.style.setProperty("--bg-blur", `${px}px`);
      persistBgSettings();
    });

    // Stage 3 Compare Mode
    $$("#compare-mode-seg .seg-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.compareMode = btn.dataset.mode;
        $$("#compare-mode-seg .seg-btn").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        updateSplitHandleUI();
        drawCanvas();
      })
    );

    // Split slider dragging
    const splitHandle = $("#split-handle");
    let draggingSplit = false;
    splitHandle.addEventListener("pointerdown", (e) => {
      draggingSplit = true;
      splitHandle.setPointerCapture(e.pointerId);
    });
    splitHandle.addEventListener("pointermove", (e) => {
      if (!draggingSplit) return;
      const rect = $("#canvas-stage").getBoundingClientRect();
      state.splitRatio = Math.max(
        0.02,
        Math.min(0.98, (e.clientX - rect.left) / rect.width)
      );
      updateSplitHandleUI();
      drawCanvas();
    });
    splitHandle.addEventListener("pointerup", () => {
      draggingSplit = false;
    });

    // Stage 3 Blend, Mask Shape & Feather
    $("#rev-mask-shape").addEventListener("change", (e) => {
      if (!state.activeBoxId) return;
      selectCandidate(state.activeBoxId, undefined, { mask_shape: e.target.value });
    });
    $("#rev-blend-mode").addEventListener("change", (e) => {
      if (!state.activeBoxId) return;
      selectCandidate(state.activeBoxId, undefined, { blend_mode: e.target.value });
    });

    let featherTimer = null;
    $("#rev-feather-slider").addEventListener("input", (e) => {
      const val = parseInt(e.target.value, 10);
      $("#rev-feather-val").textContent = `${val} px`;
      clearTimeout(featherTimer);
      featherTimer = setTimeout(() => {
        if (!state.activeBoxId) return;
        selectCandidate(state.activeBoxId, undefined, { feather_px: val });
      }, 160);
    });

    // Stage 3 Mask Tools
    $$("#mask-tool-seg .seg-btn").forEach((btn) =>
      btn.addEventListener("click", () => {
        state.maskTool = btn.dataset.maskTool;
        updateMaskToolUI();
        drawCanvas();
      })
    );
    $("#mask-brush-size").addEventListener("input", (e) => {
      state.maskBrushSize = parseInt(e.target.value, 10);
      $("#mask-brush-val").textContent = `${state.maskBrushSize} px`;
      drawCanvas();
    });
    $("#btn-reset-mask").addEventListener("click", async () => {
      const img = currentImage();
      if (!img || !state.activeBoxId || !state.project) return;
      await api(
        `/api/projects/${state.project.id}/images/${img.id}/masks/${state.activeBoxId}`,
        { method: "DELETE" }
      );
      const box = img.boxes.find((b) => b.id === state.activeBoxId);
      if (box) box.has_custom_mask = false;
      await loadActiveBoxMask();
      refreshCompositePreview();
      showToast("已重置该框的自定义蒙版");
    });

    // Stage 3 Re-roll & Re-box
    const reroll = (append) => {
      const img = currentImage();
      if (!img || !state.activeBoxId) return;
      triggerGeneration({
        image_ids: [img.id],
        box_id: state.activeBoxId,
        prompt: $("#rev-reroll-prompt").value.trim(),
        defry: parseInt($("#rev-reroll-defry").value, 10),
        num_candidates: parseInt($("#rev-reroll-count").value, 10) || 4,
        append,
        only_missing: false,
      });
    };
    $("#btn-reroll-append").addEventListener("click", () => reroll(true));
    $("#btn-reroll-replace").addEventListener("click", () => reroll(false));
    $("#btn-back-rebox").addEventListener("click", () => switchStage("annotate"));

    // Stage 3 Review Decisions
    $("#btn-mark-needs-review").addEventListener("click", async () => {
      await updateCurrentImageState({
        review_state: "needs_review",
        review_note: $("#rev-note-input").value.trim(),
      });
      showToast("已标记为「需复核」");
    });
    $("#btn-mark-approved").addEventListener("click", async () => {
      await updateCurrentImageState({
        review_state: "approved",
        review_note: $("#rev-note-input").value.trim(),
      });
      showToast("已确认通过");
      stepImage(1);
    });

    // Stage 4 Export
    $("#btn-run-export").addEventListener("click", runExport);
    $("#btn-pick-export-dir").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder?purpose=output");
        if (res.path) $("#export-output-dir").value = res.path;
      } catch (e) {
        showToast(e.message);
      }
    });
    $("#btn-open-output-finder").addEventListener("click", async () => {
      const p = $("#export-output-dir").value.trim();
      if (!p) return;
      await api("/api/open-output-folder", {
        method: "POST",
        body: JSON.stringify({ path: p }),
      });
    });

    // Keyboard shortcuts
    window.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;

      if (e.code === "Space") {
        e.preventDefault();
        if (!state.spaceHeld) {
          state.spaceHeld = true;
          drawCanvas();
        }
      } else if (e.key === "[") {
        stepImage(-1);
      } else if (e.key === "]") {
        stepImage(1);
      } else if (e.key.toLowerCase() === "s" && state.stage === "annotate") {
        toggleSkipCurrent();
      } else if (
        (e.key === "Delete" || e.key === "Backspace") &&
        state.stage === "annotate" &&
        state.activeBoxId
      ) {
        const img = currentImage();
        if (img) {
          img.boxes = img.boxes.filter((b) => b.id !== state.activeBoxId);
          state.activeBoxId = img.boxes.length ? img.boxes[0].id : null;
          saveBoxesForCurrentImage();
        }
      }
    });

    window.addEventListener("keyup", (e) => {
      if (e.code === "Space") {
        state.spaceHeld = false;
        drawCanvas();
      }
    });
  }

  async function toggleSkipCurrent() {
    const img = currentImage();
    if (!img) return;
    const willSkip = !img.skipped;
    await updateCurrentImageState({ skipped: willSkip });
    if (willSkip) {
      stepImage(1);
    }
  }

  async function updateCurrentImageState(patch) {
    const img = currentImage();
    if (!img || !state.project) return;
    try {
      const proj = await api(
        `/api/projects/${state.project.id}/images/${img.id}/state`,
        {
          method: "PATCH",
          body: JSON.stringify(patch),
        }
      );
      setProject(proj, true);
    } catch (e) {
      showToast(e.message);
    }
  }

  init();
})();
