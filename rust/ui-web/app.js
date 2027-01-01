(() => {
  const { invoke } = window.__TAURI__.core;
  const { listen } = window.__TAURI__.event;
  const { getCurrentWindow } = window.__TAURI__.window;
  const currentWin = getCurrentWindow();

  const GITHUB_URL = "https://github.com/Oicooo/OnelapStravaSync";

  // ============ Customizable Columns Registry ============
  const DEFAULT_COLUMNS = ["time", "title", "distance", "duration", "avg_speed", "status"];

  const ALL_COLUMNS = [
    {
      id: "time",
      label: "时间",
      thClass: "col-time",
      tdClass: "col-time",
      locked: false,
      render: (row) => esc(formatTime(row.onelap.start_time_str)),
    },
    {
      id: "title",
      label: "记录",
      thClass: "col-title",
      tdClass: "col-title",
      locked: true,
      render: (row) => esc(row.onelap.display_title),
      titleAttr: (row) => row.onelap.display_title,
    },
    {
      id: "distance",
      label: "距离",
      thClass: "col-num",
      tdClass: "col-num",
      locked: false,
      render: (row) => `${Number(row.onelap.distance_km || 0).toFixed(2)} km`,
    },
    {
      id: "duration",
      label: "时长",
      thClass: "col-num",
      tdClass: "col-num muted",
      locked: false,
      render: (row) => formatDuration(row.onelap.duration_sec),
    },
    {
      id: "avg_speed",
      label: "均速",
      thClass: "col-num",
      tdClass: "col-num muted",
      locked: false,
      render: (row) =>
        row.onelap.avg_speed_kmh > 0
          ? `${Number(row.onelap.avg_speed_kmh).toFixed(1)} km/h`
          : `<span class="empty-val">—</span>`,
    },
    {
      id: "avg_hr",
      label: "均心率",
      thClass: "col-num",
      tdClass: "col-num muted",
      locked: false,
      render: (row) =>
        row.onelap.avg_heart_bpm > 0
          ? `${Math.round(row.onelap.avg_heart_bpm)} bpm`
          : `<span class="empty-val">—</span>`,
    },
    {
      id: "avg_power",
      label: "均功",
      thClass: "col-num",
      tdClass: "col-num muted",
      locked: false,
      render: (row) =>
        row.onelap.avg_power_w > 0
          ? `${Math.round(row.onelap.avg_power_w)} W`
          : `<span class="empty-val">—</span>`,
    },
    {
      id: "load_tss",
      label: "负荷 TSS",
      thClass: "col-num",
      tdClass: "col-num muted",
      locked: false,
      render: (row) =>
        row.onelap.load_tss > 0
          ? `${Math.round(row.onelap.load_tss)}`
          : `<span class="empty-val">—</span>`,
    },
    {
      id: "sport_type",
      label: "类型",
      thClass: "col-type",
      tdClass: "col-type",
      locked: false,
      render: (row) => {
        const indoor = Boolean(row.onelap.is_indoor);
        const label = row.onelap.sport_type_label || (indoor ? "室内骑行" : "室外骑行");
        return `<span class="type-badge ${indoor ? "indoor" : ""}">${esc(label)}</span>`;
      },
    },
    {
      id: "status",
      label: "状态",
      thClass: "col-status",
      tdClass: "col-status",
      locked: false,
      render: (row) => statusHtml(row),
    },
  ];

  const COL_MAP = Object.fromEntries(ALL_COLUMNS.map((c) => [c.id, c]));

  const DATE_PRESET_LABELS = {
    all: "全部日期",
    "7d": "近 7 天",
    "30d": "近 30 天",
    "90d": "近 90 天",
    year: "今年",
    custom: "自定义日期",
  };

  const state = {
    app: null,
    rows: [],
    totalCount: 0,
    filter: "all", // "all" | "not_uploaded" | "uploaded"
    searchQuery: "",
    datePreset: "all", // "all" | "7d" | "30d" | "90d" | "year" | "custom"
    dateFrom: "",
    dateTo: "",
    columnOrder: ALL_COLUMNS.map((c) => c.id),
    visibleCols: new Set(DEFAULT_COLUMNS),
    selectedIds: new Set(),
    maxPages: 2,
    fetching: false,
    uploading: false,
    stravaTab: "web",
    ctxRow: null,
    pendingUploadDrafts: [], // [{ activity, custom_name, trainer }]
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function setStatus(text) {
    $("status-text").textContent = text;
  }

  function formatTime(s) {
    if (!s) return "—";
    return s.length >= 16 ? s.slice(0, 16) : s;
  }

  function formatShortDate(s) {
    if (!s) return "—";
    return s.length >= 16 ? s.slice(5, 16) : s;
  }

  function formatDuration(sec) {
    const total = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function isoDate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function extractRowDateStr(row) {
    const s = row.onelap?.start_time_str || "";
    return s.length >= 10 ? s.slice(0, 10).replace(/\//g, "-") : "";
  }

  // ============ Window Controls ============
  $("btn-min").addEventListener("click", () => currentWin.minimize());
  $("btn-max").addEventListener("click", async () => {
    await currentWin.toggleMaximize();
    updateMaxIcon();
  });
  $("btn-close").addEventListener("click", () => currentWin.close());
  $("titlebar").addEventListener("dblclick", async (e) => {
    if (e.target.closest(".win-controls")) return;
    await currentWin.toggleMaximize();
    updateMaxIcon();
  });

  async function updateMaxIcon() {
    try {
      const maxed = await currentWin.isMaximized();
      $("icon-max").innerHTML = maxed
        ? '<rect x="1.5" y="3.5" width="7" height="7" rx="1" stroke="currentColor" stroke-width="1.2"/><path d="M3.5 3.5V2a.5.5 0 0 1 .5-.5h6a.5.5 0 0 1 .5.5v6a.5.5 0 0 1-.5.5H8.5" stroke="currentColor" stroke-width="1.2"/>'
        : '<rect x="1.5" y="1.5" width="9" height="9" rx="1" stroke="currentColor" stroke-width="1.2"/>';
    } catch (_) {}
  }

  // ============ Columns State & Persistence ============
  function loadVisibleColumnsFromSettings(savedCols) {
    const valid = (Array.isArray(savedCols) ? savedCols : []).filter((id) => COL_MAP[id]);
    const activeList = valid.length ? valid : [...DEFAULT_COLUMNS];
    if (!activeList.includes("title")) activeList.splice(1, 0, "title");

    state.visibleCols = new Set(activeList);
    // Order: saved visible columns first (preserving user's custom order), followed by remaining columns
    const rest = ALL_COLUMNS.map((c) => c.id).filter((id) => !state.visibleCols.has(id));
    state.columnOrder = [...activeList, ...rest];
    renderColumnsPopover();
  }

  function getActiveColumns() {
    return state.columnOrder
      .filter((id) => state.visibleCols.has(id))
      .map((id) => COL_MAP[id])
      .filter(Boolean);
  }

  function persistVisibleColumns() {
    const orderedActive = state.columnOrder.filter((id) => state.visibleCols.has(id));
    invoke("save_visible_columns", { columns: orderedActive }).catch(() => {});
  }

  function renderColumnsPopover() {
    const list = $("cols-list");
    const len = state.columnOrder.length;
    list.innerHTML = state.columnOrder
      .map((id, idx) => {
        const col = COL_MAP[id];
        if (!col) return "";
        const checked = state.visibleCols.has(id);
        return `
          <div class="col-toggle-row" data-col-row="${id}">
            <div class="col-toggle-label ${col.locked ? "locked" : ""}" data-col-toggle="${id}">
              <span class="cb-box ${checked ? "checked" : ""} ${col.locked ? "disabled" : ""}">
                <svg class="icon-check" viewBox="0 0 12 12" fill="none"><path d="M2.2 6.3L4.8 8.9L9.8 3.2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
              </span>
              <span>${esc(col.label)}</span>
            </div>
            <div class="col-order-btns">
              <button class="col-move-btn" type="button" data-col-move="${id}" data-dir="-1" title="左移一列" ${idx === 0 ? "disabled" : ""}>↑</button>
              <button class="col-move-btn" type="button" data-col-move="${id}" data-dir="1" title="右移一列" ${idx === len - 1 ? "disabled" : ""}>↓</button>
            </div>
          </div>`;
      })
      .join("");
  }

  $("cols-list").addEventListener("click", (e) => {
    e.stopPropagation();
    const moveBtn = e.target.closest("[data-col-move]");
    if (moveBtn && !moveBtn.disabled) {
      const id = moveBtn.dataset.colMove;
      const dir = Number(moveBtn.dataset.dir);
      const idx = state.columnOrder.indexOf(id);
      const target = idx + dir;
      if (idx >= 0 && target >= 0 && target < state.columnOrder.length) {
        [state.columnOrder[idx], state.columnOrder[target]] = [
          state.columnOrder[target],
          state.columnOrder[idx],
        ];
        renderColumnsPopover();
        renderTable();
        persistVisibleColumns();
      }
      return;
    }

    const tog = e.target.closest("[data-col-toggle]");
    if (!tog) return;
    const id = tog.dataset.colToggle;
    const col = COL_MAP[id];
    if (!col || col.locked) return;
    if (state.visibleCols.has(id)) {
      state.visibleCols.delete(id);
    } else {
      state.visibleCols.add(id);
    }
    renderColumnsPopover();
    renderTable();
    persistVisibleColumns();
  });

  $("btn-cols-reset").addEventListener("click", (e) => {
    e.stopPropagation();
    state.visibleCols = new Set(DEFAULT_COLUMNS);
    state.columnOrder = ALL_COLUMNS.map((c) => c.id);
    renderColumnsPopover();
    renderTable();
    persistVisibleColumns();
  });

  // ============ Account & Settings UI Sync ============
  function syncAppUI(info) {
    state.app = info;

    $("dot-onelap").classList.toggle("online", info.onelap_logged_in);
    $("sub-onelap").textContent = info.onelap_logged_in
      ? info.onelap_nickname || info.onelap_account || "已登录"
      : "未登录";

    $("dot-strava").classList.toggle("online", info.strava_logged_in);
    $("sub-strava").textContent = info.strava_logged_in
      ? info.strava_athlete_name || "已连接"
      : "未连接";

    const pages = info.settings?.default_load_pages || 2;
    setRangePages(pages, false);

    if (info.settings?.visible_columns) {
      loadVisibleColumnsFromSettings(info.settings.visible_columns);
    }

    $("version-tag").textContent = `v${info.version || "1.1.0"}`;
    $("set-cfg-path").textContent = `本地配置文件（唯一本地文件）：${info.config_path}`;

    updateEmptyState();
    updateUploadButton();
  }

  function setRangePages(pages, triggerFetch) {
    state.maxPages = pages;
    let matchedLabel = `最近 ${pages * 20} 条`;
    document.querySelectorAll(".range-option").forEach((btn) => {
      const p = Number(btn.dataset.pages);
      const sel = p === pages;
      btn.classList.toggle("selected", sel);
      if (sel) matchedLabel = btn.dataset.label;
    });
    $("range-label").textContent = matchedLabel;
    if (triggerFetch && state.app?.onelap_logged_in && !state.fetching && !state.uploading) {
      fetchActivities();
    }
  }

  // ============ Desaturated Orange Halftone Edge Loader + L-Frame Spillover ============
  const halftoneLoader = (() => {
    const canvas = $("halftone-loader");
    const shell = $("app-shell");
    const contentHost = $("main-canvas");
    const ctx = canvas.getContext("2d");

    // Fast deterministic 2D smooth value noise with domain warping (nebula clouds)
    const PERM = new Uint8Array(512);
    const VALS = new Float32Array(256);
    {
      let seed = 1337;
      const nextRand = () => {
        seed = (seed * 16807) % 2147483647;
        return (seed - 1) / 2147483646;
      };
      const p = new Uint8Array(256);
      for (let i = 0; i < 256; i++) {
        p[i] = i;
        VALS[i] = nextRand();
      }
      for (let i = 255; i > 0; i--) {
        const j = Math.floor(nextRand() * (i + 1));
        const tmp = p[i];
        p[i] = p[j];
        p[j] = tmp;
      }
      for (let i = 0; i < 512; i++) PERM[i] = p[i & 255];
    }

    function noise2D(x, y) {
      const xi = Math.floor(x) & 255;
      const yi = Math.floor(y) & 255;
      const xf = x - Math.floor(x);
      const yf = y - Math.floor(y);
      const u = xf * xf * (3 - 2 * xf);
      const v = yf * yf * (3 - 2 * yf);
      const aa = VALS[PERM[PERM[xi] + yi]];
      const ab = VALS[PERM[PERM[xi] + yi + 1]];
      const ba = VALS[PERM[PERM[xi + 1] + yi]];
      const bb = VALS[PERM[PERM[xi + 1] + yi + 1]];
      const x1 = aa + u * (ba - aa);
      const x2 = ab + u * (bb - ab);
      return x1 + v * (x2 - x1);
    }

    function fbm(x, y) {
      return (
        noise2D(x, y) * 0.56 +
        noise2D(x * 2.03 + 11.7, y * 2.03 - 7.3) * 0.29 +
        noise2D(x * 4.07 - 4.1, y * 4.07 + 19.2) * 0.15
      );
    }

    // Desaturated, translucent warm terracotta-apricot halftone palette (soft & airy)
    const BUCKET_COLORS = [
      "rgba(232, 166, 134, 0.08)",
      "rgba(228, 148, 112, 0.15)",
      "rgba(224, 132, 92, 0.23)",
      "rgba(218, 116, 76, 0.32)",
      "rgba(210, 102, 62, 0.41)",
    ];
    const buckets = BUCKET_COLORS.map(() => []);

    let winW = 0;
    let winH = 0;
    let cx = 204;
    let cy = 44;
    let cw = 800;
    let ch = 600;
    let dpr = 1;
    let rafId = null;
    let active = false;
    let reveal = 0;
    let lastTs = 0;
    let timeAcc = 0;

    function resize() {
      if (!shell || !contentHost || !canvas) return;
      const sRect = shell.getBoundingClientRect();
      const cRect = contentHost.getBoundingClientRect();
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      winW = Math.max(1, Math.round(sRect.width));
      winH = Math.max(1, Math.round(sRect.height));
      cx = Math.round(cRect.left - sRect.left);
      cy = Math.round(cRect.top - sRect.top);
      cw = Math.max(1, Math.round(cRect.width));
      ch = Math.max(1, Math.round(cRect.height));
      canvas.width = Math.round(winW * dpr);
      canvas.height = Math.round(winH * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }

    if (window.ResizeObserver && shell) {
      new ResizeObserver(resize).observe(shell);
    }
    window.addEventListener("resize", resize);
    resize();

    function drawFrame(ts) {
      const dt = lastTs ? Math.min((ts - lastTs) / 1000, 0.05) : 0.016;
      lastTs = ts;
      timeAcc += dt;

      if (active) {
        reveal = Math.min(1, reveal + dt * 2.4);
      } else {
        reveal = Math.max(0, reveal - dt * 1.85);
      }

      ctx.clearRect(0, 0, winW, winH);

      if (!active && reveal <= 0.002) {
        reveal = 0;
        rafId = null;
        lastTs = 0;
        return;
      }

      const ease = active
        ? 1 - Math.pow(1 - reveal, 3)
        : reveal * reveal * (3 - 2 * reveal);

      const step = 5.0;
      const maxBand = Math.min(86, Math.min(cw, ch) * 0.16);
      const curBand = Math.max(1, maxBand * ease);

      // L-frame spillover depth: ~30% of sidebar width (~62px) on left, balanced ~26px into topbar
      const spillLeftMax = Math.max(36, Math.round(cx * 0.30)) * ease;
      const spillTopMax = Math.max(18, Math.round(cy * 0.60)) * ease;
      const cornerR = 10;

      const driftX = timeAcc * 0.32;
      const driftY = timeAcc * 0.20;
      const warpT = timeAcc * 0.26;
      const scale = 0.0125;

      for (let i = 0; i < buckets.length; i++) buckets[i].length = 0;

      // Bounding region to iterate: skip far-left sidebar & far-top edge outside spillover
      const startX = Math.max(0, cx - spillLeftMax * 1.32 - 8);
      const startY = Math.max(0, cy - spillTopMax * 1.32 - 8);
      const innerLeft = cx + curBand + 34;
      const innerRight = cx + cw - curBand - 34;
      const innerTop = cy + curBand + 34;
      const innerBottom = cy + ch - curBand - 34;

      const firstY = Math.floor(startY / step) * step + step * 0.5;
      const firstX = Math.floor(startX / step) * step + step * 0.5;

      for (let y = firstY; y < winH; y += step) {
        const inVertInnerBand = y < innerTop || y > innerBottom;

        for (let x = firstX; x < winW; x += step) {
          // Fast-skip hollow center of right canvas
          if (!inVertInnerBand && y >= cy && innerRight > innerLeft && x > innerLeft && x < innerRight) {
            x = Math.max(x, Math.floor(innerRight / step) * step - step * 0.5);
            continue;
          }

          // Determine whether point is inside the rounded-top-left .canvas or in the L-frame spillover
          let insideCanvas = x >= cx && y >= cy;
          let spillRatio = 0; // > 0 means outside .canvas, normalized distance into L-frame

          if (insideCanvas && x < cx + cornerR && y < cy + cornerR) {
            const cDist = Math.hypot(cx + cornerR - x, cy + cornerR - y);
            if (cDist > cornerR) {
              insideCanvas = false;
              const dCorner = cDist - cornerR;
              const maxSpill = Math.min(spillLeftMax, spillTopMax) * 1.15;
              if (maxSpill <= 0.5 || dCorner > maxSpill) continue;
              spillRatio = dCorner / maxSpill;
            }
          } else if (!insideCanvas) {
            if (x < cx && y >= cy + cornerR) {
              // Left sidebar spillover (adjacent to canvas left border)
              const d = cx - x;
              if (spillLeftMax <= 0.5 || d > spillLeftMax * 1.28) continue;
              spillRatio = d / spillLeftMax;
            } else if (y < cy && x >= cx + cornerR) {
              // Top bar spillover (adjacent to canvas top border)
              const d = cy - y;
              if (spillTopMax <= 0.5 || d > spillTopMax * 1.28) continue;
              spillRatio = d / spillTopMax;
            } else {
              // Top-left quadrant outside rounded corner (x < cx + r && y < cy + r)
              const dxC = Math.max(0, cx + cornerR - x);
              const dyC = Math.max(0, cy + cornerR - y);
              const dCorner = Math.hypot(dxC, dyC) - cornerR;
              const maxSpill = Math.min(spillLeftMax, spillTopMax) * 1.2;
              if (maxSpill <= 0.5 || dCorner < 0 || dCorner > maxSpill) continue;
              spillRatio = dCorner / maxSpill;
            }
          }

          const nx = x * scale;
          const ny = y * scale;
          const q = fbm(nx + warpT * 0.65, ny - warpT * 0.45);
          const cloud = fbm(nx + q * 1.15 + driftX, ny - q * 0.85 - driftY);

          let intensity = 0;

          if (insideCanvas) {
            const dx = Math.min(x - cx, cx + cw - x);
            const dy = Math.min(y - cy, cy + ch - y);
            const edgeDist = Math.min(dx, dy);

            const cornerBoost =
              dx < curBand * 1.15 && dy < curBand * 1.15
                ? (1 - Math.hypot(dx, dy) / (curBand * 1.65)) * 0.28
                : 0;

            const localDepth = curBand * (0.46 + cloud * 0.82);
            if (edgeDist > localDepth && cornerBoost <= 0.02) continue;

            const edgeFactor = Math.max(0, 1 - edgeDist / Math.max(1, localDepth));
            const smoothEdge = edgeFactor * edgeFactor * (3 - 2 * edgeFactor);

            intensity = Math.min(
              1,
              Math.max(0, (smoothEdge * 0.86 + Math.max(0, cornerBoost)) * (0.34 + cloud * 1.02) * ease)
            );
          } else {
            // Soft bleed onto the #F5F5F7 L-frame: organically modulated, visibly lush yet softer than inside
            const organicLimit = 0.62 + cloud * 0.65;
            if (spillRatio > organicLimit) continue;
            const fade = Math.max(0, 1 - spillRatio / organicLimit);
            const smoothFade = Math.pow(fade, 1.55);
            intensity = Math.min(0.86, smoothFade * (0.36 + cloud * 0.78) * ease * 0.85);
          }

          if (intensity < 0.075) continue;

          const dotSize = 0.85 + intensity * (step - 1.65);
          const bIdx = Math.min(buckets.length - 1, Math.floor(intensity * buckets.length));
          buckets[bIdx].push(x - dotSize * 0.5, y - dotSize * 0.5, dotSize);
        }
      }

      for (let b = 0; b < buckets.length; b++) {
        const arr = buckets[b];
        if (!arr.length) continue;
        ctx.fillStyle = BUCKET_COLORS[b];
        for (let i = 0; i < arr.length; i += 3) {
          ctx.fillRect(arr[i], arr[i + 1], arr[i + 2], arr[i + 2]);
        }
      }

      rafId = requestAnimationFrame(drawFrame);
    }

    function setActive(isOn) {
      active = Boolean(isOn);
      if (active) {
        resize();
        if (!rafId) {
          lastTs = 0;
          rafId = requestAnimationFrame(drawFrame);
        }
      } else if (!rafId && reveal > 0) {
        lastTs = 0;
        rafId = requestAnimationFrame(drawFrame);
      }
    }

    return { setActive };
  })();

  function setProgress(mode) {
    halftoneLoader.setActive(mode !== "idle");
  }

  // ============ Search & Date Filtering ============
  function hasActiveToolbarFilter() {
    return Boolean(state.searchQuery.trim() || state.datePreset !== "all" || state.dateFrom || state.dateTo);
  }

  function getDateBounds() {
    const today = new Date();
    if (state.datePreset === "7d") {
      const start = new Date(today);
      start.setDate(start.getDate() - 6);
      return { from: isoDate(start), to: isoDate(today) };
    }
    if (state.datePreset === "30d") {
      const start = new Date(today);
      start.setDate(start.getDate() - 29);
      return { from: isoDate(start), to: isoDate(today) };
    }
    if (state.datePreset === "90d") {
      const start = new Date(today);
      start.setDate(start.getDate() - 89);
      return { from: isoDate(start), to: isoDate(today) };
    }
    if (state.datePreset === "year") {
      return { from: `${today.getFullYear()}-01-01`, to: isoDate(today) };
    }
    if (state.datePreset === "custom") {
      return { from: state.dateFrom, to: state.dateTo };
    }
    return { from: "", to: "" };
  }

  function applySearchAndDateFilter(rows) {
    const q = state.searchQuery.trim().toLowerCase();
    const { from, to } = getDateBounds();

    return rows.filter((r) => {
      if (from || to) {
        const d = extractRowDateStr(r);
        if (!d) return false;
        if (from && d < from) return false;
        if (to && d > to) return false;
      }
      if (q) {
        const ol = r.onelap;
        const haystack = [
          ol.display_title,
          ol.title,
          ol.start_time_str,
          `${Number(ol.distance_km || 0).toFixed(2)} km`,
          ol.sport_type_label,
          ol.avg_speed_kmh ? `${ol.avg_speed_kmh}` : "",
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });
  }

  function getVisibleRows() {
    let list = state.rows;
    if (state.filter === "uploaded") {
      list = list.filter((r) => r.status === "uploaded");
    } else if (state.filter === "not_uploaded") {
      list = list.filter((r) => r.status !== "uploaded");
    }
    return applySearchAndDateFilter(list);
  }

  function syncFilterBarUI() {
    const active = hasActiveToolbarFilter();
    $("btn-search-clear").classList.toggle("visible", Boolean(state.searchQuery));
    $("btn-filter-reset").classList.toggle("visible", active);
    $("date-preset-label").textContent = DATE_PRESET_LABELS[state.datePreset] || "全部日期";
    $("btn-date-preset").classList.toggle("active", state.datePreset !== "all");
    $("date-inputs-pill").style.display = state.datePreset === "custom" ? "inline-flex" : "none";

    document.querySelectorAll("[data-date-preset]").forEach((opt) => {
      opt.classList.toggle("selected", opt.dataset.datePreset === state.datePreset);
    });
  }

  function updateFooterCount() {
    if (state.fetching || state.uploading) return;
    if (state.rows.length === 0) {
      setStatus("就绪");
      return;
    }
    const visible = getVisibleRows();
    if (hasActiveToolbarFilter() || state.filter !== "all") {
      setStatus(`显示 ${visible.length} / ${state.rows.length} 条（账号共 ${state.totalCount} 条）`);
    } else {
      setStatus(`已同步 ${state.rows.length} / ${state.totalCount} 条记录`);
    }
  }

  // ============ Rendering ============
  function updateCounts() {
    const scoped = applySearchAndDateFilter(state.rows);
    const total = scoped.length;
    const up = scoped.filter((r) => r.status === "uploaded").length;
    const notUp = total - up;
    $("cnt-all").textContent = total;
    $("cnt-up").textContent = up;
    const elNot = $("cnt-not");
    elNot.textContent = notUp;
    elNot.classList.toggle("highlight", notUp > 0);
  }

  function updateSelectAllBox() {
    const cb = $("cb-select-all");
    if (!cb) return;
    const visible = getVisibleRows();
    const selectable = visible.filter((r) => r.status !== "uploaded" && r.status !== "uploading");
    const checkedInSelectable = selectable.filter((r) => state.selectedIds.has(r.onelap.activity_id));
    cb.classList.remove("checked", "indeterminate", "disabled");
    if (selectable.length === 0 || state.uploading) {
      cb.classList.add("disabled");
      return;
    }
    if (checkedInSelectable.length === selectable.length) {
      cb.classList.add("checked");
    } else if (checkedInSelectable.length > 0) {
      cb.classList.add("indeterminate");
    }
  }

  function updateUploadButton() {
    const btn = $("btn-upload-selected");
    if (state.uploading) {
      btn.disabled = false;
      btn.classList.add("stop-mode");
      btn.textContent = "停止上传";
      return;
    }
    btn.classList.remove("stop-mode");
    const n = state.selectedIds.size;
    btn.disabled = n === 0 || state.fetching;
    btn.textContent = n > 0 ? `上传已选 (${n})` : "上传已选";
  }

  function updateEmptyState() {
    const visible = getVisibleRows();
    const empty = $("empty-state");
    const table = $("activity-table");
    if (visible.length > 0) {
      empty.style.display = "none";
      table.style.display = "table";
      return;
    }
    table.style.display = state.rows.length > 0 ? "table" : "none";
    empty.style.display = "flex";
    if (!state.app?.onelap_logged_in) {
      $("empty-title").textContent = "请先登录 Onelap 账号";
      $("empty-sub").textContent = "点击左下角 Onelap 卡片登录，再连接 Strava 即可开始同步";
    } else if (state.fetching) {
      $("empty-title").textContent = "正在同步骑行记录...";
      $("empty-sub").textContent = "纯内存拉取与状态核对中，请稍候";
    } else if (state.rows.length === 0) {
      $("empty-title").textContent = "暂无骑行记录";
      $("empty-sub").textContent = "点击左侧“刷新”从顽鹿云端拉取记录";
    } else if (hasActiveToolbarFilter()) {
      $("empty-title").textContent = "没有匹配筛选条件的记录";
      $("empty-sub").textContent = "请尝试调整搜索关键词或日期范围，或点击“重置”";
    } else if (state.filter === "not_uploaded") {
      $("empty-title").textContent = "全部记录均已同步";
      $("empty-sub").textContent = "当前时间范围内没有待上传的记录";
    } else {
      $("empty-title").textContent = "当前筛选下暂无记录";
      $("empty-sub").textContent = "可切换左侧筛选视图或增大拉取数量";
    }
  }

  function statusHtml(row) {
    switch (row.status) {
      case "uploaded":
        return '<span class="st-uploaded">• 已上传</span>';
      case "not_uploaded":
        return '<span class="st-not_uploaded">• 未上传</span>';
      case "uploading":
        return '<span class="st-uploading">• 上传中...</span>';
      case "failed":
        return `<span class="st-failed" title="${esc(row.error_message || "上传失败")}">• 失败</span>`;
      default:
        return '<span class="st-unknown">• 待核对</span>';
    }
  }

  function actionHtml(row) {
    const id = esc(row.onelap.activity_id);
    if (row.status === "uploaded") {
      if (row.strava_id) {
        return `<button class="row-btn view" data-action="view" data-strava="${esc(row.strava_id)}">查看 ↗</button>`;
      }
      return `<button class="row-btn view" disabled>已同步</button>`;
    }
    if (row.status === "uploading") {
      return `<button class="row-btn upload" disabled>同步中</button>`;
    }
    return `<button class="row-btn upload" data-action="upload" data-id="${id}" ${state.uploading ? "disabled" : ""}>上传</button>`;
  }

  function renderTable() {
    syncFilterBarUI();
    updateCounts();

    const cols = getActiveColumns();
    const visible = getVisibleRows();

    // Render dynamic table header
    $("activity-thead").innerHTML = `
      <tr>
        <th class="col-check">
          <span class="cb-box" id="cb-select-all" title="全选 / 取消全选当前可见未上传记录">
            <svg class="icon-check" viewBox="0 0 12 12" fill="none"><path d="M2.2 6.3L4.8 8.9L9.8 3.2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
            <svg class="icon-dash" viewBox="0 0 12 12" fill="none"><line x1="2.5" y1="6" x2="9.5" y2="6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>
          </span>
        </th>
        ${cols.map((c) => `<th class="${c.thClass}">${esc(c.label)}</th>`).join("")}
        <th class="col-act"></th>
      </tr>`;

    // Render rows
    $("activity-tbody").innerHTML = visible
      .map((row) => {
        const id = esc(row.onelap.activity_id);
        const checked = state.selectedIds.has(row.onelap.activity_id);
        const cbDisabled = state.uploading || row.status === "uploading";
        const cells = cols
          .map((c) => {
            const title = c.titleAttr ? ` title="${esc(c.titleAttr(row))}"` : "";
            return `<td class="${c.tdClass}"${title}>${c.render(row)}</td>`;
          })
          .join("");
        return `
          <tr data-id="${id}">
            <td class="col-check">
              <span class="cb-box ${checked ? "checked" : ""} ${cbDisabled ? "disabled" : ""}" data-cb-id="${id}">
                <svg class="icon-check" viewBox="0 0 12 12" fill="none"><path d="M2.2 6.3L4.8 8.9L9.8 3.2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>
              </span>
            </td>
            ${cells}
            <td class="col-act">${actionHtml(row)}</td>
          </tr>`;
      })
      .join("");

    updateEmptyState();
    updateSelectAllBox();
    updateUploadButton();
    updateFooterCount();
  }

  // ============ Toolbar & Popover Interactions ============
  function closeAllPopovers(exceptEl = null) {
    [$("range-picker"), $("date-preset-wrap"), $("cols-wrap")].forEach((el) => {
      if (el && el !== exceptEl) el.classList.remove("open");
    });
    $("ctx-menu").classList.remove("visible");
  }

  $("search-input").addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderTable();
  });

  $("btn-search-clear").addEventListener("click", () => {
    state.searchQuery = "";
    $("search-input").value = "";
    $("search-input").focus();
    renderTable();
  });

  $("btn-date-preset").addEventListener("click", (e) => {
    e.stopPropagation();
    const wrap = $("date-preset-wrap");
    const willOpen = !wrap.classList.contains("open");
    closeAllPopovers(wrap);
    wrap.classList.toggle("open", willOpen);
  });

  document.querySelectorAll("[data-date-preset]").forEach((opt) => {
    opt.addEventListener("click", (e) => {
      e.stopPropagation();
      const preset = opt.dataset.datePreset;
      state.datePreset = preset;
      if (preset !== "custom") {
        state.dateFrom = "";
        state.dateTo = "";
        $("date-from").value = "";
        $("date-to").value = "";
      }
      $("date-preset-wrap").classList.remove("open");
      renderTable();
    });
  });

  $("date-from").addEventListener("change", (e) => {
    state.datePreset = "custom";
    state.dateFrom = e.target.value;
    renderTable();
  });

  $("date-to").addEventListener("change", (e) => {
    state.datePreset = "custom";
    state.dateTo = e.target.value;
    renderTable();
  });

  $("btn-filter-reset").addEventListener("click", () => {
    state.searchQuery = "";
    state.datePreset = "all";
    state.dateFrom = "";
    state.dateTo = "";
    $("search-input").value = "";
    $("date-from").value = "";
    $("date-to").value = "";
    renderTable();
  });

  $("btn-cols").addEventListener("click", (e) => {
    e.stopPropagation();
    const wrap = $("cols-wrap");
    const willOpen = !wrap.classList.contains("open");
    closeAllPopovers(wrap);
    wrap.classList.toggle("open", willOpen);
  });

  $("cols-popover").addEventListener("click", (e) => e.stopPropagation());

  // ============ Sidebar & Table Interactions ============
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.filter = btn.dataset.filter;
      renderTable();
    });
  });

  $("range-btn").addEventListener("click", (e) => {
    e.stopPropagation();
    const picker = $("range-picker");
    const willOpen = !picker.classList.contains("open");
    closeAllPopovers(picker);
    picker.classList.toggle("open", willOpen);
  });

  document.querySelectorAll(".range-option").forEach((opt) => {
    opt.addEventListener("click", () => {
      $("range-picker").classList.remove("open");
      const pages = Number(opt.dataset.pages);
      if (pages !== state.maxPages) {
        setRangePages(pages, true);
      }
    });
  });

  document.addEventListener("click", () => closeAllPopovers());

  // Table header Select-All checkbox (delegated because thead re-renders dynamically)
  $("activity-thead").addEventListener("click", (e) => {
    if (!e.target.closest("#cb-select-all")) return;
    if (state.uploading) return;
    const visible = getVisibleRows();
    const selectable = visible.filter((r) => r.status !== "uploaded" && r.status !== "uploading");
    if (selectable.length === 0) return;
    const allChecked = selectable.every((r) => state.selectedIds.has(r.onelap.activity_id));
    if (allChecked) {
      selectable.forEach((r) => state.selectedIds.delete(r.onelap.activity_id));
    } else {
      selectable.forEach((r) => state.selectedIds.add(r.onelap.activity_id));
    }
    renderTable();
  });

  // Table row click delegation
  $("activity-tbody").addEventListener("click", (e) => {
    const cb = e.target.closest("[data-cb-id]");
    if (cb && !cb.classList.contains("disabled")) {
      const id = cb.dataset.cbId;
      if (state.selectedIds.has(id)) state.selectedIds.delete(id);
      else state.selectedIds.add(id);
      renderTable();
      return;
    }

    const btn = e.target.closest("[data-action]");
    if (!btn || btn.disabled) return;
    const action = btn.dataset.action;
    if (action === "view") {
      const sid = btn.dataset.strava;
      if (sid) invoke("open_url", { url: `https://www.strava.com/activities/${sid}` });
    } else if (action === "upload") {
      const row = state.rows.find((r) => r.onelap.activity_id === btn.dataset.id);
      if (row) openUploadConfirmModal([row.onelap]);
    }
  });

  // Right-click context menu on table rows
  $("activity-tbody").addEventListener("contextmenu", (e) => {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    e.preventDefault();
    const row = state.rows.find((r) => r.onelap.activity_id === tr.dataset.id);
    if (!row) return;
    state.ctxRow = row;
    $("ctx-open-strava").style.display = row.strava_id ? "block" : "none";
    const menu = $("ctx-menu");
    menu.style.left = `${Math.min(e.clientX, window.innerWidth - 180)}px`;
    menu.style.top = `${Math.min(e.clientY, window.innerHeight - 90)}px`;
    menu.classList.add("visible");
  });

  $("ctx-reupload").addEventListener("click", () => {
    $("ctx-menu").classList.remove("visible");
    if (state.ctxRow && !state.uploading) {
      openUploadConfirmModal([state.ctxRow.onelap]);
    }
  });

  $("ctx-open-strava").addEventListener("click", () => {
    $("ctx-menu").classList.remove("visible");
    if (state.ctxRow?.strava_id) {
      invoke("open_url", { url: `https://www.strava.com/activities/${state.ctxRow.strava_id}` });
    }
  });

  // ============ Pre-Upload Confirm & Metadata Editor Modal ============
  function openUploadConfirmModal(activities) {
    if (state.uploading) return;
    if (!state.app?.onelap_logged_in) {
      openModal("modal-onelap");
      return;
    }
    if (!state.app?.strava_logged_in) {
      openModal("modal-strava");
      return;
    }
    if (!activities.length) return;

    state.pendingUploadDrafts = activities.map((act) => ({
      activity: act,
      custom_name: act.title ? act.title.trim() : "",
      trainer: Boolean(act.is_indoor),
    }));

    const isSingle = state.pendingUploadDrafts.length === 1;
    $("uc-title").textContent = isSingle ? "上传设置" : `批量上传设置（${state.pendingUploadDrafts.length} 条）`;
    $("btn-uc-confirm").textContent = isSingle
      ? "确认上传"
      : `确认上传 (${state.pendingUploadDrafts.length})`;

    renderUploadDraftsBody();
    openModal("modal-upload-confirm");
  }

  function renderUploadDraftsBody() {
    const body = $("uc-body");
    const drafts = state.pendingUploadDrafts;
    const isWeb = state.app?.strava_auth_mode === "web";
    const webLimit = Number(state.app?.strava_web_upload_limit || 0);

    const quotaWarnHtml =
      isWeb && webLimit === 1 && drafts.length > 1
        ? `<div class="modal-warn">检测到当前 Strava 免费账号受网页端配额限制（<strong>每日仅限上传 1 个文件</strong>）。本次共选 ${drafts.length} 条，第 1 条上传后其余记录将触发 HTTP 429 限流并自动暂停，需待次日配额重置后再传（或切换官方 API 模式）。</div>`
        : "";

    const footerNote = $("uc-footer-note");
    if (footerNote) {
      footerNote.textContent =
        isWeb && webLimit === 1
          ? "网页模式配额：1 个文件/天 · 名称留空保持默认"
          : "名称留空则保持 Strava 默认标题";
    }

    if (drafts.length === 1) {
      const d = drafts[0];
      const act = d.activity;
      const spd = act.avg_speed_kmh > 0 ? ` · ${Number(act.avg_speed_kmh).toFixed(1)} km/h` : "";
      body.innerHTML = `
        <div class="modal-note">
          <strong>${esc(formatTime(act.start_time_str))}</strong> · ${Number(act.distance_km || 0).toFixed(2)} km · ${formatDuration(act.duration_sec)}${spd}
        </div>
        <div class="field">
          <label for="uc-single-name">自定义 Strava 活动名称（可选）</label>
          <input type="text" id="uc-single-name" value="${esc(d.custom_name)}" placeholder="${esc(act.display_title)}（留空则保持 Strava 默认标题）" />
        </div>
        <label class="check-row">
          <input type="checkbox" id="uc-single-trainer" ${d.trainer ? "checked" : ""} />
          <span>标记为室内骑行台 (Indoor Trainer)</span>
        </label>
      `;
      $("uc-single-name").addEventListener("input", (e) => {
        drafts[0].custom_name = e.target.value;
      });
      $("uc-single-name").addEventListener("keydown", (e) => {
        if (e.key === "Enter") $("btn-uc-confirm").click();
      });
      $("uc-single-trainer").addEventListener("change", (e) => {
        drafts[0].trainer = e.target.checked;
      });
      setTimeout(() => $("uc-single-name")?.focus(), 40);
      return;
    }

    body.innerHTML = `
      ${quotaWarnHtml}
      <div class="upload-batch-bar">
        <span class="upload-batch-summary">可逐条自定义名称或切换室内骑行台标记</span>
        <div class="upload-batch-actions">
          <button class="mini-pill-btn" id="btn-uc-all-trainer" type="button">全部标为室内台</button>
          <button class="mini-pill-btn" id="btn-uc-clear-trainer" type="button">取消室内台</button>
        </div>
      </div>
      <div class="upload-editor-list">
        ${drafts
          .map((d, idx) => {
            const act = d.activity;
            return `
              <div class="upload-editor-row">
                <div class="upload-editor-meta">
                  <span class="upload-editor-date">${esc(formatShortDate(act.start_time_str))}</span>
                  <span class="upload-editor-stat">${Number(act.distance_km || 0).toFixed(1)} km · ${formatDuration(act.duration_sec)}</span>
                </div>
                <input class="upload-editor-input" type="text" data-draft-name="${idx}" value="${esc(d.custom_name)}" placeholder="${esc(act.display_title)}" />
                <button class="trainer-toggle-pill ${d.trainer ? "active" : ""}" type="button" data-draft-trainer="${idx}">室内台</button>
              </div>`;
          })
          .join("")}
      </div>
    `;

    $("btn-uc-all-trainer").addEventListener("click", () => {
      drafts.forEach((d) => (d.trainer = true));
      renderUploadDraftsBody();
    });
    $("btn-uc-clear-trainer").addEventListener("click", () => {
      drafts.forEach((d) => (d.trainer = false));
      renderUploadDraftsBody();
    });

    body.querySelectorAll("[data-draft-name]").forEach((inp) => {
      inp.addEventListener("input", (e) => {
        const i = Number(e.target.dataset.draftName);
        if (drafts[i]) drafts[i].custom_name = e.target.value;
      });
    });

    body.querySelectorAll("[data-draft-trainer]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const i = Number(e.currentTarget.dataset.draftTrainer);
        if (drafts[i]) {
          drafts[i].trainer = !drafts[i].trainer;
          e.currentTarget.classList.toggle("active", drafts[i].trainer);
        }
      });
    });
  }

  $("btn-uc-confirm").addEventListener("click", () => {
    const items = state.pendingUploadDrafts.map((d) => ({
      activity: d.activity,
      custom_name: (d.custom_name || "").trim(),
      trainer: Boolean(d.trainer),
    }));
    closeModal("modal-upload-confirm");
    if (items.length > 0) triggerUpload(items);
  });

  // ============ Core Actions: Fetch & Upload ============
  async function fetchActivities() {
    if (state.fetching || state.uploading) return;
    if (!state.app?.onelap_logged_in) {
      openModal("modal-onelap");
      return;
    }

    state.fetching = true;
    $("btn-refresh").disabled = true;
    setProgress("indeterminate");
    setStatus("正在从顽鹿与 Strava 同步状态...");
    updateEmptyState();
    updateUploadButton();

    try {
      const res = await invoke("fetch_activities", { maxPages: state.maxPages });
      state.rows = res.rows || [];
      state.totalCount = res.total_count || state.rows.length;
      if (state.app && typeof res.strava_web_upload_limit === "number") {
        state.app.strava_web_upload_limit = res.strava_web_upload_limit;
      }
      state.selectedIds.clear();
      if (res.strava_warning) {
        showToast(res.strava_warning);
      }
    } catch (err) {
      setStatus("刷新失败");
      showToast(String(err));
    } finally {
      state.fetching = false;
      $("btn-refresh").disabled = false;
      setProgress("idle");
      renderTable();
    }
  }

  async function triggerUpload(items) {
    if (state.uploading || !items.length) return;

    state.uploading = true;
    $("btn-refresh").disabled = true;
    setProgress("determinate", 3);
    setStatus(`正在上传 0 / ${items.length} 条记录...`);
    updateUploadButton();
    renderTable();

    try {
      await invoke("start_upload", { items });
    } catch (err) {
      state.uploading = false;
      $("btn-refresh").disabled = false;
      setProgress("idle");
      showToast(String(err));
      renderTable();
    }
  }

  $("btn-refresh").addEventListener("click", fetchActivities);
  $("btn-log").addEventListener("click", () => invoke("open_log_window").catch((e) => showToast(String(e))));

  $("btn-upload-selected").addEventListener("click", () => {
    if (state.uploading) {
      invoke("stop_upload");
      return;
    }
    const chosen = state.rows
      .filter((r) => state.selectedIds.has(r.onelap.activity_id))
      .map((r) => r.onelap);
    if (chosen.length > 0) openUploadConfirmModal(chosen);
  });

  // ============ Backend Events ============
  listen("upload-item-started", ({ payload }) => {
    const row = state.rows.find((r) => r.onelap.activity_id === payload.activity_id);
    if (row) {
      row.status = "uploading";
      row.error_message = "";
      renderTable();
    }
  });

  listen("upload-item-finished", ({ payload }) => {
    const row = state.rows.find((r) => r.onelap.activity_id === payload.activity_id);
    if (row) {
      row.status = payload.status;
      if (payload.strava_id) row.strava_id = payload.strava_id;
      row.error_message = payload.status === "failed" ? payload.message : "";
      if (payload.status === "failed" && payload.message && payload.message.includes("配额")) {
        showToast("已达 Strava 今日网页上传配额（1 个文件/天），请次日再试");
      }
      if (payload.status === "uploaded") {
        state.selectedIds.delete(payload.activity_id);
      }
      renderTable();
    }
  });

  listen("upload-progress", ({ payload }) => {
    const pct = payload.total > 0 ? (payload.done / payload.total) * 100 : 100;
    setProgress("determinate", pct);
    setStatus(`正在上传 ${payload.done} / ${payload.total} 条记录...`);
  });

  listen("upload-all-finished", ({ payload }) => {
    state.uploading = false;
    $("btn-refresh").disabled = false;
    setProgress("idle");
    const msg = payload.stopped
      ? `已停止：成功 ${payload.success} 条，失败 ${payload.failed} 条`
      : `上传完成：成功 ${payload.success} 条，失败 ${payload.failed} 条`;
    setStatus(msg);
    showToast(msg);
    renderTable();
  });

  // ============ Modals ============
  function openModal(id) {
    $(id).classList.add("open");
  }
  function closeModal(id) {
    $(id).classList.remove("open");
  }

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });
  document.querySelectorAll(".modal-backdrop").forEach((bg) => {
    bg.addEventListener("click", (e) => {
      if (e.target === bg) bg.classList.remove("open");
    });
  });

  // Onelap Modal
  $("card-onelap").addEventListener("click", () => {
    $("ol-account").value = state.app?.onelap_account || "";
    $("ol-password").value = "";
    $("ol-error").textContent = "";
    $("btn-ol-logout").style.display = state.app?.onelap_logged_in ? "inline-flex" : "none";
    openModal("modal-onelap");
  });

  $("ol-show-pwd").addEventListener("change", (e) => {
    $("ol-password").type = e.target.checked ? "text" : "password";
  });
  $("ol-password").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("btn-ol-submit").click();
  });

  $("btn-ol-submit").addEventListener("click", async () => {
    const account = $("ol-account").value.trim();
    const password = $("ol-password").value;
    if (!account || !password) {
      $("ol-error").textContent = "请输入顽鹿账号和密码";
      return;
    }
    const btn = $("btn-ol-submit");
    btn.disabled = true;
    btn.textContent = "登录中...";
    $("ol-error").textContent = "";
    try {
      const info = await invoke("onelap_login", { account, password });
      syncAppUI(info);
      closeModal("modal-onelap");
      showToast(`已登录顽鹿：${info.onelap_nickname}`);
      fetchActivities();
    } catch (err) {
      $("ol-error").textContent = String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = "登录顽鹿";
    }
  });

  $("btn-ol-logout").addEventListener("click", async () => {
    const info = await invoke("onelap_logout");
    state.rows = [];
    state.selectedIds.clear();
    syncAppUI(info);
    renderTable();
    closeModal("modal-onelap");
    showToast("已退出顽鹿账号");
  });

  // Strava Modal
  function switchStravaTab(tab) {
    state.stravaTab = tab;
    document.querySelectorAll("[data-strava-tab]").forEach((b) => {
      b.classList.toggle("active", b.dataset.stravaTab === tab);
    });
    $("strava-pane-web").style.display = tab === "web" ? "flex" : "none";
    $("strava-pane-api").style.display = tab === "api" ? "flex" : "none";
    $("btn-st-submit").textContent = tab === "web" ? "验证并保存" : "使用授权码完成连接";
    $("st-error").textContent = "";
  }

  document.querySelectorAll("[data-strava-tab]").forEach((b) => {
    b.addEventListener("click", () => switchStravaTab(b.dataset.stravaTab));
  });

  $("card-strava").addEventListener("click", () => {
    $("st-cookie").value = "";
    $("st-client-id").value = state.app?.strava_client_id || "";
    $("st-client-secret").value = "";
    $("st-manual-code").value = "";
    $("st-error").textContent = "";
    $("btn-st-logout").style.display = state.app?.strava_logged_in ? "inline-flex" : "none";
    switchStravaTab(state.app?.strava_auth_mode === "api" ? "api" : "web");
    openModal("modal-strava");
  });

  $("btn-open-strava-web").addEventListener("click", () => {
    invoke("open_url", { url: "https://www.strava.com/upload/select" });
  });
  $("btn-st-open-api").addEventListener("click", () => {
    invoke("open_url", { url: "https://www.strava.com/settings/api" });
  });

  $("btn-st-oauth").addEventListener("click", async () => {
    const clientId = $("st-client-id").value.trim();
    const clientSecret = $("st-client-secret").value.trim();
    if (!clientId || !clientSecret) {
      $("st-error").textContent = "请先填写 Client ID 和 Client Secret";
      return;
    }
    const btn = $("btn-st-oauth");
    btn.disabled = true;
    btn.textContent = "等待浏览器授权...";
    $("st-error").textContent = "";
    try {
      const info = await invoke("strava_start_oauth", { clientId, clientSecret });
      syncAppUI(info);
      closeModal("modal-strava");
      showToast(`Strava 已连接：${info.strava_athlete_name}`);
      if (state.app?.onelap_logged_in) fetchActivities();
    } catch (err) {
      $("st-error").textContent = String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = "浏览器一键授权";
    }
  });

  $("btn-st-submit").addEventListener("click", async () => {
    const btn = $("btn-st-submit");
    btn.disabled = true;
    $("st-error").textContent = "";
    try {
      let info;
      if (state.stravaTab === "web") {
        const rawCookie = $("st-cookie").value.trim();
        if (!rawCookie) throw "请先粘贴 Strava cURL 或 Cookie";
        btn.textContent = "验证中...";
        info = await invoke("strava_verify_cookie", { rawCookie });
      } else {
        const clientId = $("st-client-id").value.trim();
        const clientSecret = $("st-client-secret").value.trim();
        const rawCode = $("st-manual-code").value.trim();
        btn.textContent = "换取 Token...";
        info = await invoke("strava_exchange_code", { clientId, clientSecret, rawCode });
      }
      syncAppUI(info);
      closeModal("modal-strava");
      showToast(`Strava 已连接：${info.strava_athlete_name}`);
      if (state.app?.onelap_logged_in) fetchActivities();
    } catch (err) {
      $("st-error").textContent = String(err);
    } finally {
      btn.disabled = false;
      btn.textContent = state.stravaTab === "web" ? "验证并保存" : "使用授权码完成连接";
    }
  });

  $("btn-st-logout").addEventListener("click", async () => {
    const info = await invoke("strava_logout");
    syncAppUI(info);
    closeModal("modal-strava");
    showToast("已断开 Strava 连接");
  });

  // Settings Modal
  function toggleProxyUrlVisibility() {
    const mode = $("set-proxy-mode").value;
    $("proxy-url-field").style.display = mode === "system" ? "none" : "flex";
  }

  $("set-proxy-mode").addEventListener("change", toggleProxyUrlVisibility);

  $("btn-settings").addEventListener("click", () => {
    const s = state.app?.settings || {};
    $("set-proxy-mode").value = s.proxy_mode || "system";
    $("set-proxy-url").value = s.proxy_url || "";
    $("set-gcj02").checked = Boolean(s.convert_gcj02);
    toggleProxyUrlVisibility();
    openModal("modal-settings");
  });

  $("btn-save-settings").addEventListener("click", async () => {
    try {
      const info = await invoke("save_settings", {
        proxyMode: $("set-proxy-mode").value,
        proxyUrl: $("set-proxy-url").value.trim(),
        convertGcj02: $("set-gcj02").checked,
        defaultLoadPages: state.maxPages,
      });
      syncAppUI(info);
      closeModal("modal-settings");
      showToast("设置已保存");
    } catch (err) {
      showToast(String(err));
    }
  });

  $("btn-reset-cfg").addEventListener("click", async () => {
    if (!confirm("确认清除本地 config.json 并退出顽鹿与 Strava 登录吗？")) return;
    const info = await invoke("reset_config");
    state.rows = [];
    state.selectedIds.clear();
    syncAppUI(info);
    renderTable();
    closeModal("modal-settings");
    showToast("已清除本地配置");
  });

  $("btn-github").addEventListener("click", () => {
    invoke("open_url", { url: GITHUB_URL });
  });

  // ============ Bootstrap ============
  async function init() {
    renderColumnsPopover();
    try {
      const info = await invoke("get_initial_state");
      syncAppUI(info);
      renderTable();
      if (info.onelap_logged_in) {
        fetchActivities();
      }
    } catch (err) {
      showToast("初始化失败：" + String(err));
    }
  }

  init();
})();
