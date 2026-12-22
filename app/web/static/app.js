"use strict";
/* Array view: tree of Category → [Subcategory] → Metric → Objects on the left,
   a stack of chart panels in the center, a shared time range on top.
   Screen state lives in one object and is mirrored to the URL (?v=base64url(JSON)). */

(() => {
  const root = document.getElementById("app");
  const ARRAY_ID = Number(root.dataset.arrayId);
  const DATA_FROM = root.dataset.from; // "YYYY-MM-DDTHH:MM:SS", array local time
  const DATA_TO = root.dataset.to;
  const API = `/api/arrays/${ARRAY_ID}`;
  const SEP = "\u0001";
  const GROUP = "pm-panels";
  // More objects than this (PM_TOPN_THRESHOLD) → object picker with paging, sorting and Select top N.
  const PICKER_THRESHOLD = Number(root.dataset.topnThreshold) || 10;
  const PAGE_SIZES = [10, 25, 50];
  const PAGE_SIZE_DEFAULT = 25;
  const STAGE_LIMIT = 10; // more selected objects than this: staged until "Add to panel"
  const SELECT_ALL_CAP = 50;
  const TOP_NS = [5, 10, 20];
  const TOP_N = 10; // default of "Select top N"
  // Chart layout (px): legend row, then axis names, then the plot grid.
  const LEGEND_TOP = 4;
  const LEGEND_HEIGHT = 20;
  const AXIS_NAME_GAP = 10;
  const GRID_TOP = 58;
  const TOAST_MS = 8000;
  const NEAREST_PX = 12;
  // Panel view: "lines" one line per object; "stacked" stacked areas whose top is the
  // sum; "total" one sum line per metric group. Only additive units are stacked or summed.
  const VIEWS = ["lines", "stacked", "total"];
  const VIEW_LABELS = { lines: "Lines", stacked: "Stacked", total: "Total" };
  const ADDITIVE_UNITS = new Set(["IOPS", "KB/s"]);

  // ---------------------------------------------------------------- state & URL

  /** @type {{range: null|{from:string,to:string}, active:number, panels:{id:number,title:string,series:{c:string,s:string,m:string,o:string}[]}[]}} */
  let state = { range: null, active: 0, panels: [] };
  let nextPanelId = 1;
  const unitCache = new Map(); // "source|c|m" → unit|null

  // Export format of a series: `f` is set only for Export Tool 1,
  // so ET2 keys, URL state and saved tabs from before ET1 support stay valid.
  const ET1 = "et1";
  const srcOf = (x) => x.f || "et2";
  const srcTag = (x) => (srcOf(x) === ET1 ? ET1 + SEP : "");
  const keyOf = (x) => srcTag(x) + [x.c, x.s, x.m, x.o].join(SEP);
  const unitKey = (x) => `${srcOf(x)}|${x.c}|${x.m}`;
  const withSrc = (src) => (src === ET1 ? { f: ET1 } : {});
  // Display names: LDEVEachOfCU is the ET1 LDEV category.
  const CAT_NAMES = { et1: { LDEVEachOfCU: "LDEV" } };
  const catName = (c, src) => (CAT_NAMES[src] || {})[c] || c;
  const catLabel = (x) => (srcOf(x) === ET1 ? "ET1 " : "") + catName(x.c, srcOf(x));

  function b64urlEncode(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = "";
    bytes.forEach((b) => (bin += String.fromCharCode(b)));
    return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function b64urlDecode(s) {
    const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/"));
    return new TextDecoder().decode(Uint8Array.from(bin, (ch) => ch.charCodeAt(0)));
  }

  function saveUrl() {
    const compact = {
      r: state.range ? [state.range.from, state.range.to] : null,
      a: state.active,
      p: state.panels.map((p) => ({
        t: p.title,
        s: p.series.map((x) => (srcOf(x) === ET1 ? [x.c, x.s, x.m, x.o, ET1] : [x.c, x.s, x.m, x.o])),
        ...(p.view && p.view !== "lines" ? { w: p.view } : {}),
        ...(p.ax && Object.keys(p.ax).length ? { x: p.ax } : {}),
      })),
    };
    const v = b64urlEncode(JSON.stringify(compact));
    const url = new URL(location.href);
    url.searchParams.set("v", v);
    history.replaceState(null, "", url);
    if (window.PMTabs) PMTabs.update(ARRAY_ID, { v }); // keep the tab's state for switching back
  }

  // View state: from the URL, else from this array's saved tab (opened from the array list).
  function loadUrl() {
    let v = new URL(location.href).searchParams.get("v");
    if (!v && window.PMTabs) v = (PMTabs.get(ARRAY_ID) || {}).v;
    if (!v) return false;
    try {
      const c = JSON.parse(b64urlDecode(v));
      state.range = c.r ? { from: c.r[0], to: c.r[1] } : null;
      state.panels = (c.p || []).map((p) => ({
        id: nextPanelId++,
        title: p.t || "",
        view: VIEWS.includes(p.w) ? p.w : "lines",
        ax: p.x && typeof p.x === "object" ? p.x : {},
        series: (p.s || []).map(([c1, s, m, o, f]) => ({ c: c1, s, m, o, ...withSrc(f) })),
      }));
      state.active = Math.min(Math.max(0, c.a || 0), Math.max(0, state.panels.length - 1));
      return true;
    } catch (err) {
      console.warn("Bad view state in URL, ignored", err);
      return false;
    }
  }

  // ---------------------------------------------------------------- helpers

  async function getJSON(url) {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`${resp.status} ${await resp.text()}`);
    return resp.json();
  }

  const qs = (params) => new URLSearchParams(params).toString();
  const el = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v);
    }
    children.flat().forEach((ch) => ch != null && node.append(ch));
    return node;
  };

  function debounce(fn, ms) {
    let t;
    return (...args) => {
      clearTimeout(t);
      t = setTimeout(() => fn(...args), ms);
    };
  }

  // Local ("wall clock") time helpers. Strings never carry a zone; Date objects are local.
  const pad = (n) => String(n).padStart(2, "0");
  function toIso(d) {
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:00`;
  }
  const parseIso = (s) => new Date(s.length === 16 ? `${s}:00` : s);
  const fmtShort = (s) => s.replace("T", " ").slice(0, 16);

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const HOUR = 3600 * 1000;
  const fmtFull = (ms) => {
    const d = new Date(ms);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };

  // X-axis tick labels by visible span: > 2 days "Nov 10", > 6 h "Nov 10 14:00",
  // shorter "14:05". A tick at midnight always names the day so the date stays visible.
  function tickFormatter(spanMs) {
    return (ms) => {
      const d = new Date(ms);
      const day = `${MONTHS[d.getMonth()]} ${d.getDate()}`;
      const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
      const midnight = d.getHours() === 0 && d.getMinutes() === 0;
      if (spanMs > 48 * HOUR) return midnight ? day : `${day} ${time}`;
      if (spanMs > 6 * HOUR) return `${day} ${time}`;
      return midnight ? day : time;
    };
  }

  function fmtBucket(sec) {
    if (sec % 86400 === 0) return `${sec / 86400} d`;
    if (sec % 3600 === 0) return `${sec / 3600} h`;
    return `${sec / 60} min`;
  }

  function fmtNum(v) {
    const a = Math.abs(v);
    if (a >= 1e9) return `${(v / 1e9).toFixed(1)}G`;
    if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
    if (a >= 1e4) return `${(v / 1e3).toFixed(0)}k`;
    return Number.isInteger(v) ? String(v) : v.toFixed(2);
  }

  function currentRange() {
    return state.range || { from: DATA_FROM, to: DATA_TO };
  }

  // ---------------------------------------------------------------- panels: model ops

  function newPanel(series = []) {
    return { id: nextPanelId++, title: "", view: "lines", ax: {}, series };
  }

  function activePanel() {
    if (!state.panels.length) state.panels.push(newPanel());
    state.active = Math.min(state.active, state.panels.length - 1);
    return state.panels[state.active];
  }

  const unitOf = (x) => {
    const u = unitCache.get(unitKey(x));
    return u === undefined ? undefined : u || "";
  };

  function panelUnits(panel) {
    const units = [];
    for (const x of panel.series) {
      const u = unitOf(x);
      if (u !== undefined && !units.includes(u)) units.push(u);
    }
    return units;
  }

  function addSeries(item) {
    const panel = activePanel();
    if (panel.series.some((x) => keyOf(x) === keyOf(item))) return;
    const units = panelUnits(panel);
    const u = unitOf(item);
    if (u !== undefined && units.length >= 2 && !units.includes(u)) {
      const shown = units.map((x) => x || "no unit").join(", ");
      const ok = confirm(
        `This panel already uses two units (${shown}). ` +
          `"${item.m}" is in ${u || "no unit"}.\n\nMove to new panel?`,
      );
      if (!ok) return syncCheckboxes();
      state.panels.splice(state.active + 1, 0, newPanel([item]));
      state.active += 1;
      renderPanels();
      return changed();
    }
    panel.series.push(item);
    changed([panel]);
  }

  // Make the active panel's series of one (category, subcategory, metric) group exactly `objs`.
  // Returns false if the user declined moving a third unit to a new panel.
  function setGroup(c, s, m, objs, src = "et2") {
    const panel = activePanel();
    const want = new Set(objs);
    const inGroup = (x) => x.c === c && x.s === s && x.m === m && srcOf(x) === src;
    const kept = panel.series.filter((x) => !inGroup(x) || want.has(x.o));
    const have = new Set(kept.filter(inGroup).map((x) => x.o));
    const fresh = objs.filter((o) => !have.has(o)).map((o) => ({ c, s, m, o, ...withSrc(src) }));
    if (fresh.length) {
      const units = panelUnits({ series: kept });
      const u = unitOf(fresh[0]);
      if (u !== undefined && units.length >= 2 && !units.includes(u)) {
        const shown = units.map((x) => x || "no unit").join(", ");
        const ok = confirm(
          `This panel already uses two units (${shown}). "${m}" is in ${u || "no unit"}.\n\nMove to new panel?`,
        );
        if (!ok) return false;
        panel.series = kept;
        state.panels.splice(state.active + 1, 0, newPanel(fresh));
        state.active += 1;
        renderPanels();
        changed();
        return true;
      }
    }
    panel.series = [...kept, ...fresh];
    changed([panel]);
    return true;
  }

  function removeSeries(item) {
    const panel = activePanel();
    panel.series = panel.series.filter((x) => keyOf(x) !== keyOf(item));
    changed([panel]);
  }

  function setActive(i) {
    state.active = i;
    document.querySelectorAll(".panel").forEach((n, j) => n.classList.toggle("active", j === i));
    syncCheckboxes();
    saveUrl();
  }

  // Called after any state change. `panels` = which panels need a data refresh (default all).
  function changed(panels) {
    syncCheckboxes();
    saveUrl();
    (panels || state.panels).forEach((p) => refreshPanel(p));
  }

  // ---------------------------------------------------------------- panels: series groups, removal

  const groupKey = (x) => srcTag(x) + [x.c, x.s, x.m].join(SEP);

  // Y axis (0 left, 1 right) of each metric group, in panel order. Two units: by unit,
  // the first unit left. One unit and several groups: the first group left, the others right, so
  // e.g. MPU utilization 60 % and write pending 5 % each get their own scale. The chip's L/R button
  // moves a group (panel.ax, kept in the URL). Returns {axes, movable}.
  function groupAxes(panel, groups) {
    const units = [];
    for (const g of groups) {
      const u = unitOf(g);
      if (u !== undefined && !units.includes(u)) units.push(u);
    }
    if (units.length > 1) {
      return { axes: groups.map((g) => Math.max(0, Math.min(units.indexOf(unitOf(g)), 1))), movable: false };
    }
    if (groups.length < 2) return { axes: groups.map(() => 0), movable: false };
    const ax = panel.ax || {};
    const axes = groups.map((g, i) => {
      const k = groupKey(g);
      return k in ax ? ax[k] : i === 0 ? 0 : 1;
    });
    return { axes: axes.includes(0) ? axes : axes.map(() => 0), movable: true };
  }

  // Header chips "Category/Subcategory · Metric (N objects)", × removes the whole group.
  function renderGroups(panel, node) {
    const groups = new Map();
    for (const x of panel.series) {
      const k = groupKey(x);
      if (!groups.has(k)) groups.set(k, { c: x.c, s: x.s, m: x.m, ...withSrc(x.f), n: 0 });
      groups.get(k).n += 1;
    }
    const { axes, movable } = groupAxes(panel, [...groups.values()]);
    const chips = [...groups.entries()].map(([k, g], i) => {
      const label = `${catLabel(g)}${g.s ? "/" + g.s : ""} · ${g.m.replace(/_/g, " ")} (${g.n} object${g.n === 1 ? "" : "s"})`;
      const side = axes[i] ? "right" : "left";
      return el(
        "span",
        { class: "chip", title: label },
        movable
          ? el("button", {
              class: "chip-axis",
              text: axes[i] ? "R" : "L",
              title: `Y axis: ${side}. Click to move this metric to the ${axes[i] ? "left" : "right"} axis.`,
              "aria-label": `Move ${label} to the ${axes[i] ? "left" : "right"} axis`,
              onclick: (e) => {
                e.stopPropagation();
                panel.ax = { ...(panel.ax || {}), [k]: axes[i] ? 0 : 1 };
                changed([panel]);
              },
            })
          : null,
        el("span", { class: "chip-label", text: label }),
        el("button", {
          class: "chip-x",
          text: "×",
          title: "Remove this group from the panel",
          "aria-label": `Remove ${label}`,
          onclick: (e) => {
            e.stopPropagation();
            panel.series = panel.series.filter((x) => groupKey(x) !== k);
            changed([panel]);
          },
        }),
      );
    });
    node.querySelector(".panel-groups").replaceChildren(...chips);
  }

  function removeOne(panel, item) {
    panel.series = panel.series.filter((x) => keyOf(x) !== keyOf(item));
    changed([panel]);
  }

  // Right-click on a line or a legend item: a small menu with "Remove". ECharts does not emit
  // contextmenu for legend items, so the zrender target's legend index is used for those.
  let menu = null;
  function closeMenu() {
    if (menu) menu.remove();
    menu = null;
  }
  document.addEventListener("click", closeMenu);
  document.addEventListener("keydown", (e) => e.key === "Escape" && closeMenu());

  function openMenu(x, y, panel, item) {
    closeMenu();
    menu = el(
      "div",
      { class: "ctx-menu", style: `left:${x}px;top:${y}px` },
      el("button", {
        text: item.group ? `Remove ${item.name} (all ${item.n} objects)` : `Remove ${item.name}`,
        onclick: (e) => {
          e.stopPropagation();
          closeMenu();
          if (item.group) {
            const k = groupKey(item);
            panel.series = panel.series.filter((x) => groupKey(x) !== k);
            changed([panel]);
          } else removeOne(panel, item);
        },
      }),
      item.c === "Port" && srcOf(item) !== ET1 && !item.group && window.PMSettings
        ? el("button", {
            class: "neutral",
            text: `Set link speed of ${item.o}…`,
            onclick: (e) => {
              e.stopPropagation();
              closeMenu();
              PMSettings.openPortSpeeds(ARRAY_ID, [item.o], () => changed());
            },
          })
        : null,
    );
    document.body.append(menu);
  }

  // ---------------------------------------------------------------- save as image / PDF

  const ARRAY_NAME = root.dataset.arrayName || `Array ${ARRAY_ID}`;
  const fileSafe = (s) => s.replace(/[^\w.-]+/g, "_").replace(/^_+|_+$/g, "");
  const stamp = (ms) => fmtFull(ms).replace(/[-: ]/g, "").replace(/^(\d{8})(\d{4})$/, "$1-$2");

  // What a saved panel shows: the chart as drawn (visible zoom window, legend toggles) under a header
  // with the title, array, visible time range, resolution, view and metric groups.
  function exportItem(panel) {
    const chart = charts.get(panel.id);
    const node = document.getElementById(`panel-${panel.id}`);
    if (!chart || !node || !panel.series.length) return null;
    const [lo, hi] = chart.getModel().getComponent("xAxis", 0).axis.scale.getExtent();
    const view = panel.view && panel.view !== "lines" ? ` · ${VIEW_LABELS[panel.view]} view` : "";
    const info = node.querySelector(".panel-info").textContent;
    const groups = [...node.querySelectorAll(".chip-label")].map((n) => n.textContent);
    return {
      chart,
      lo,
      hi,
      title: panel.title || autoTitle(panel),
      lines: [`${ARRAY_NAME} · ${fmtFull(lo)} – ${fmtFull(hi)} · ${info}${view}`, groups.join("; ")],
    };
  }

  const exportName = (title, lo, hi) => fileSafe(`${ARRAY_NAME} ${title} ${stamp(lo)}_${stamp(hi)}`);

  async function runExport(format, items, name) {
    try {
      await PMExport.save(format, items, name);
    } catch (err) {
      showToast(`Save failed: ${err.message || err}`, "OK", () => {});
    }
  }

  function savePanel(panel, format) {
    const item = exportItem(panel);
    if (!item) return showToast("Nothing to save: the panel is empty.", "OK", () => {});
    runExport(format, [item], exportName(item.title, item.lo, item.hi));
  }

  function saveAllPdf() {
    const items = state.panels.map(exportItem).filter(Boolean);
    if (!items.length) return showToast("Nothing to export: all panels are empty.", "OK", () => {});
    const lo = Math.min(...items.map((x) => x.lo));
    const hi = Math.max(...items.map((x) => x.hi));
    runExport("pdf", items, exportName("panels", lo, hi));
  }

  function openSaveMenu(button, panel) {
    closeMenu();
    const r = button.getBoundingClientRect();
    const entry = (format, text) =>
      el("button", {
        class: "neutral",
        text,
        onclick: (e) => {
          e.stopPropagation();
          closeMenu();
          savePanel(panel, format);
        },
      });
    menu = el(
      "div",
      { class: "ctx-menu", style: `left:${r.right}px;top:${r.bottom + 2}px;transform:translateX(-100%)` },
      entry("png", "PNG image"),
      entry("jpg", "JPG image"),
      entry("pdf", "PDF"),
    );
    document.body.append(menu);
  }

  // Index of the series whose line passes closest (vertically) to a point in the plot, within
  // NEAREST_PX; lines are too thin to hit reliably with the mouse.
  function nearestSeries(chart, x, y) {
    if (!chart.containPixel({ gridIndex: 0 }, [x, y])) return undefined;
    const t = chart.convertFromPixel({ gridIndex: 0 }, [x, y])[0];
    let best;
    let bestDist = NEAREST_PX;
    chart.getOption().series.forEach((s, i) => {
      const pts = s.data || [];
      let lo = 0;
      let hi = pts.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (parseIso(pts[mid][0]).getTime() < t) lo = mid + 1;
        else hi = mid;
      }
      for (const p of [pts[lo - 1], pts[lo]]) {
        if (!p || p[1] == null) continue;
        const px = chart.convertToPixel({ seriesIndex: i }, [parseIso(p[0]).getTime(), p[1]]);
        const d = Math.abs(px[1] - y);
        if (d < bestDist) {
          bestDist = d;
          best = i;
        }
      }
    });
    return best;
  }

  function wireSeriesMenu(panel, chart) {
    chart.getZr().on("contextmenu", (e) => {
      let idx;
      if (e.target) {
        for (let t = e.target; t; t = t.parent) {
          if (t.__legendDataIndex !== undefined) {
            const legend = chart.getModel().getComponent("legend");
            const name = legend && legend.getData()[t.__legendDataIndex].get("name");
            idx = (panel._drawn || []).findIndex((d) => d.name === name);
            break;
          }
        }
      }
      if (idx === undefined) idx = nearestSeries(chart, e.offsetX, e.offsetY);
      const item = idx !== undefined && idx >= 0 ? (panel._drawn || [])[idx] : null;
      if (!item) return;
      e.event.preventDefault();
      openMenu(e.event.clientX, e.event.clientY, panel, item);
    });
  }

  // Remove a panel without a confirm dialog; a toast offers Undo for a few seconds.
  let toastTimer = null;
  function removePanel(i) {
    const [removed] = state.panels.splice(i, 1);
    const wasActive = state.active;
    if (state.active >= i && state.active > 0) state.active -= 1;
    let placeholder = null;
    if (!state.panels.length) state.panels.push((placeholder = newPanel()));
    renderPanels();
    syncCheckboxes();
    saveUrl();
    showToast(`Panel “${removed.title || autoTitle(removed)}” removed.`, "Undo", () => {
      if (placeholder && !placeholder.series.length) state.panels.splice(state.panels.indexOf(placeholder), 1);
      state.panels.splice(Math.min(i, state.panels.length), 0, removed);
      state.active = wasActive;
      renderPanels();
      changed([removed]);
    });
  }

  function showToast(text, actionText, action) {
    document.querySelectorAll(".toast").forEach((t) => t.remove());
    clearTimeout(toastTimer);
    const toast = el(
      "div",
      { class: "toast", role: "status" },
      el("span", { text }),
      el("button", {
        class: "linkish",
        text: actionText,
        onclick: () => {
          toast.remove();
          action();
        },
      }),
    );
    document.body.append(toast);
    toastTimer = setTimeout(() => toast.remove(), TOAST_MS);
  }

  // ---------------------------------------------------------------- panels: DOM & charts

  const charts = new Map(); // panel.id → echarts instance
  const panelsBox = document.getElementById("panels");

  function autoTitle(panel) {
    if (!panel.series.length) return "Empty panel";
    const metrics = [...new Set(panel.series.map((x) => x.m.replace(/_/g, " ")))];
    return metrics.slice(0, 3).join(" + ") + (metrics.length > 3 ? " …" : "");
  }

  function renderPanels() {
    for (const [id, chart] of charts) {
      if (!state.panels.some((p) => p.id === id)) {
        chart.dispose();
        charts.delete(id);
      }
    }
    const nodes = state.panels.map((panel, i) => {
      let node = document.getElementById(`panel-${panel.id}`);
      if (!node) node = buildPanelNode(panel);
      node.classList.toggle("active", i === state.active);
      node.querySelector(".up").disabled = i === 0;
      node.querySelector(".down").disabled = i === state.panels.length - 1;
      return node;
    });
    panelsBox.replaceChildren(...nodes);
    for (const panel of state.panels) {
      if (!charts.has(panel.id)) {
        const chart = echarts.init(document.getElementById(`chart-${panel.id}`));
        chart.group = GROUP;
        chart.on("datazoom", () => onZoom(chart));
        wireSeriesMenu(panel, chart);
        charts.set(panel.id, chart);
        refreshPanel(panel);
      } else {
        charts.get(panel.id).resize();
      }
    }
    echarts.connect(GROUP);
  }

  function buildPanelNode(panel) {
    const idx = () => state.panels.findIndex((p) => p.id === panel.id);
    const title = el("input", {
      class: "panel-title",
      type: "text",
      value: panel.title,
      placeholder: autoTitle(panel),
      "aria-label": "Panel title",
      onchange: (e) => {
        panel.title = e.target.value.trim();
        saveUrl();
      },
    });
    const move = (delta) => {
      const i = idx();
      const j = i + delta;
      if (j < 0 || j >= state.panels.length) return;
      [state.panels[i], state.panels[j]] = [state.panels[j], state.panels[i]];
      if (state.active === i) state.active = j;
      else if (state.active === j) state.active = i;
      renderPanels();
      saveUrl();
    };
    const view = el(
      "select",
      {
        class: "panel-view",
        "aria-label": "Panel view",
        title: "Lines: one line per object. Stacked / Total: IOPS and transfer rates of the objects summed.",
        onchange: (e) => {
          panel.view = e.target.value;
          changed([panel]);
        },
      },
      ...VIEWS.map((v) => el("option", { value: v, text: VIEW_LABELS[v] })),
    );
    view.value = panel.view || "lines";
    const node = el(
      "div",
      { class: "panel", id: `panel-${panel.id}`, onmousedown: () => idx() !== state.active && setActive(idx()) },
      el(
        "div",
        { class: "panel-head" },
        el("span", { class: "active-dot", title: "Active panel: tree checkboxes edit this panel" }),
        title,
        el("span", { class: "panel-info muted" }),
        view,
        el("button", {
          class: "btn small",
          title: "Save this chart as PNG, JPG or PDF",
          text: "Save ▾",
          onclick: (e) => {
            e.stopPropagation();
            openSaveMenu(e.currentTarget, panel);
          },
        }),
        el("button", { class: "btn small up", title: "Move up", text: "↑", onclick: () => move(-1) }),
        el("button", { class: "btn small down", title: "Move down", text: "↓", onclick: () => move(1) }),
        el("button", {
          class: "btn small",
          title: "Remove panel",
          text: "✕",
          onclick: (e) => {
            e.stopPropagation();
            removePanel(idx());
          },
        }),
      ),
      el("div", { class: "panel-groups" }),
      el("div", { class: "chart", id: `chart-${panel.id}` }),
      el("div", { class: "panel-empty muted", text: "Check objects in the tree to add series to this panel." }),
    );
    return node;
  }

  let zoomSilence = 0; // ignore datazoom events caused by our own setOption

  async function refreshPanel(panel) {
    const chart = charts.get(panel.id);
    const node = document.getElementById(`panel-${panel.id}`);
    if (!chart || !node) return;
    node.querySelector(".panel-title").placeholder = autoTitle(panel);
    renderGroups(panel, node);
    const wasEmpty = node.classList.contains("is-empty");
    node.classList.toggle("is-empty", panel.series.length === 0);
    // The chart box height depends on is-empty (60 px vs 340 px); ECharts keeps its old size until told.
    if (wasEmpty !== node.classList.contains("is-empty")) chart.resize();
    const range = currentRange();
    if (!panel.series.length || !range.from) {
      chart.clear();
      node.querySelector(".panel-info").textContent = "";
      return;
    }
    const token = (panel._token = (panel._token || 0) + 1);
    const groups = new Map();
    for (const x of panel.series) {
      const g = groupKey(x);
      if (!groups.has(g)) groups.set(g, { c: x.c, s: x.s, m: x.m, ...withSrc(x.f), objs: [] });
      groups.get(g).objs.push(x.o);
    }
    chart.showLoading("default", { text: "", maskColor: "rgba(255,255,255,0.4)" });
    const maxPoints = Math.max(200, Math.min(4000, Math.round(chart.getWidth() * 1.5)));
    let results;
    try {
      results = await Promise.all(
        [...groups.values()].map((g) =>
          getJSON(
            `${API}/series?${qs({
              category: g.c,
              subcategory: g.s,
              metric: g.m,
              objects: g.objs.join("|"),
              from: range.from,
              to: range.to,
              max_points: maxPoints,
              source: srcOf(g),
            })}`,
          ).then((r) => ({ g, r })),
        ),
      );
    } catch (err) {
      chart.hideLoading();
      node.querySelector(".panel-info").textContent = `Error: ${err.message}`;
      return;
    }
    if (token !== panel._token) return; // a newer refresh superseded this one
    chart.hideLoading();
    for (const { g, r } of results) unitCache.set(unitKey(g), r.unit);
    if (splitExtraUnits(panel)) return;
    const canSum = results.some(({ r }) => ADDITIVE_UNITS.has(r.unit));
    const viewSel = node.querySelector(".panel-view");
    viewSel.value = panel.view || "lines";
    viewSel.disabled = !canSum && viewSel.value === "lines";
    viewSel.title = canSum
      ? "Lines: one line per object. Stacked / Total: the objects' IOPS and transfer rates summed."
      : "Stacked and Total views apply to IOPS and transfer rates only.";
    renderGroups(panel, node); // units are known now: L/R buttons for same-unit groups
    drawPanel(panel, chart, results, range);
    // Resolution per tier: a range reaching past the raw retention mixes hourly rollups and raw data.
    const segs = results.flatMap(({ r }) => r.resolution || []);
    const steps = [...new Set(segs.length ? segs.map((x) => x.sec) : results.map(({ r }) => r.bucket_sec))];
    steps.sort((a, b) => b - a);
    const info = node.querySelector(".panel-info");
    info.textContent = `${panel.series.length} series · ${steps.map(fmtBucket).join(" + ")}`;
    info.title = segs.some((x) => x.tier === "hourly")
      ? "Data older than the raw retention is shown from hourly rollups (avg/min/max per hour)."
      : "";
    updateResolution();
  }

  // A panel has at most two units (left and right axis). Series that reach a panel with a third
  // unit by a path without the interactive check (URL state, bulk adds) move to a new panel below.
  function splitExtraUnits(panel) {
    const units = panelUnits(panel);
    if (units.length <= 2) return false;
    const keep = new Set(units.slice(0, 2));
    const extra = panel.series.filter((x) => !keep.has(unitOf(x)));
    panel.series = panel.series.filter((x) => keep.has(unitOf(x)));
    const i = state.panels.indexOf(panel);
    state.panels.splice(i + 1, 0, newPanel(extra));
    renderPanels();
    changed([panel]);
    return true;
  }

  // ---------------------------------------------------------------- threshold & link lines

  const OVERLAY = {
    warning: "#d99a00",
    alert: "#d0342c",
    link: "#7b5cd6",
    warningBand: "rgba(240, 180, 0, 0.08)",
    alertBand: "rgba(208, 52, 44, 0.07)",
  };
  const BIG = 1e15; // open end of a band; mark areas are clipped to the grid

  function niceCeil(v) {
    if (!(v > 0)) return v;
    const exp = 10 ** Math.floor(Math.log10(v));
    const f = v / exp;
    return [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((n) => n >= f - 1e-9) * exp;
  }

  const fmtVal = (v) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 });
  const shortMetric = (m) => m.replace(/_/g, " ");

  function hline(y, color, dashed, label) {
    return {
      yAxis: y,
      lineStyle: { color, type: dashed ? "dashed" : "solid", width: 1 },
      label: { formatter: label, position: "insideEndTop", color, fontSize: 11 },
    };
  }

  // One invisible helper series per axis carries the mark lines and bands, so they do not depend on
  // which data series are toggled in the legend. Returns per axis {series, needMax}.
  // Summed groups: the data max is the total, per-object threshold rules are left out, and the
  // link line is the sum of the ports' maxima.
  function buildOverlays(results, axisOf, nAxes) {
    const axes = [0, 1].map(() => ({ rules: new Map(), links: new Map(), dataMax: -Infinity }));
    for (const [ri, { g, r, agg }] of results.entries()) {
      const a = axes[axisOf[ri]];
      if (!a) continue;
      const pts = agg ? agg.total : r.series.flatMap((s) => s.points);
      for (const p of pts) if (p[1] != null && p[1] > a.dataMax) a.dataMax = p[1];
      if (agg) {
        const withSpeed = r.series.filter((s) => s.link && s.link.max);
        if (!withSpeed.length) continue;
        const sum = (k) => withSpeed.reduce((acc, s) => acc + s.link[k], 0);
        const warn = withSpeed.every((s) => s.link.warn) ? sum("warn") : null;
        a.links.set(`total|${g.c}|${g.s}|${g.m}`, {
          total: true,
          max: sum("max"),
          max_mbps: sum("max_mbps"),
          warn,
          ports: withSpeed.map((s) => s.object),
          of: r.series.length,
        });
        continue;
      }
      const t = r.threshold;
      if (t) {
        const key = [t.direction, t.warning, t.alert].join("|");
        if (!a.rules.has(key)) a.rules.set(key, { ...t, metrics: new Set() });
        a.rules.get(key).metrics.add(g.m);
      }
      for (const s of r.series) {
        const l = s.link;
        if (!l || !l.max) continue;
        const key = `${l.max}|${l.warn}`;
        if (!a.links.has(key)) a.links.set(key, { ...l, ports: [] });
        a.links.get(key).ports.push(s.object);
      }
    }
    // Rules on both axes (e.g. MPU % left, write pending % right): name the metric on each line, put
    // each axis's labels on its own side, and leave out the bands, which would overlap.
    const bothRules = axes.filter((a, j) => j < nAxes && a.rules.size).length > 1;
    return axes.map((a, i) => {
      const lines = [];
      const areas = [];
      const rules = [...a.rules.values()];
      let needMax = null;
      for (const t of rules) {
        const who = rules.length > 1 || bothRules ? `${[...t.metrics].map(shortMetric).join(", ")}: ` : "";
        if (t.warning != null) lines.push(hline(t.warning, OVERLAY.warning, true, `${who}warning ${fmtVal(t.warning)}`));
        if (t.alert != null) lines.push(hline(t.alert, OVERLAY.alert, true, `${who}alert ${fmtVal(t.alert)}`));
        const top = t.direction === "above" ? (t.warning != null ? t.warning : t.alert) : t.warning;
        if (top != null && top > 0 && a.dataMax < top) needMax = Math.max(needMax || 0, niceCeil(top * 1.1));
      }
      if (rules.length === 1 && !bothRules) {
        // Shaded bands only when the axis has a single rule; several would just stack up.
        const t = rules[0];
        if (t.direction === "above") {
          if (t.warning != null) areas.push([{ yAxis: t.warning, itemStyle: { color: OVERLAY.warningBand } }, { yAxis: t.alert != null ? t.alert : BIG }]);
          if (t.alert != null) areas.push([{ yAxis: t.alert, itemStyle: { color: OVERLAY.alertBand } }, { yAxis: BIG }]);
        } else {
          if (t.warning != null) areas.push([{ yAxis: t.alert != null ? t.alert : -BIG, itemStyle: { color: OVERLAY.warningBand } }, { yAxis: t.warning }]);
          if (t.alert != null) areas.push([{ yAxis: -BIG, itemStyle: { color: OVERLAY.alertBand } }, { yAxis: t.alert }]);
        }
      }
      const links = [...a.links.values()];
      for (const l of links) {
        const who = links.length > 1 ? ` · ${l.ports.length} port${l.ports.length > 1 ? "s" : ""}` : "";
        if (l.total) {
          const n = l.ports.length;
          const of = n < l.of ? `${n} of ${l.of} ports have a speed` : `${n} port${n > 1 ? "s" : ""}`;
          lines.push(hline(l.max, OVERLAY.link, false, `total max ${fmtVal(l.max_mbps)} MB/s (${of})`));
        } else {
          lines.push(hline(l.max, OVERLAY.link, false, `max ${fmtVal(l.max_mbps)} MB/s (${fmtVal(l.speed_gbps)} Gb/s ${l.type})${who}`));
        }
        if (l.warn) lines.push(hline(l.warn, OVERLAY.link, true, `link warning ${fmtVal((l.max_mbps * l.warn) / l.max)} MB/s`));
        // The max line is the reference for the whole chart: keep it in view.
        if (a.dataMax < l.max) needMax = Math.max(needMax || 0, niceCeil(l.max * 1.05));
      }
      if (!lines.length || i >= nAxes) return { series: null, needMax: null };
      if (i === 0 && nAxes > 1) lines.forEach((l) => (l.label.position = "insideStartTop"));
      return {
        needMax,
        series: {
          name: `__overlay${i}`,
          type: "line",
          yAxisIndex: i,
          data: [],
          silent: true,
          tooltip: { show: false },
          markLine: { silent: true, symbol: "none", animation: false, data: lines },
          markArea: { silent: true, animation: false, data: areas },
        },
      };
    });
  }

  // Align a group's series on the union of their timestamps for stacking and summing. Where
  // some object has a value, a missing or null value counts as 0; where none has one (a gap in the
  // data), everything stays null so the line breaks.
  function alignGroup(list) {
    const times = [...new Set(list.flatMap((s) => s.points.map((p) => p[0])))].sort();
    const maps = list.map((s) => new Map(s.points.map((p) => [p[0], p[1]])));
    const total = times.map((t) => {
      let sum = null;
      for (const m of maps) {
        const v = m.get(t);
        if (v != null) sum = (sum || 0) + v;
      }
      return sum;
    });
    return {
      total: times.map((t, i) => [t, total[i]]),
      layers: maps.map((m) => times.map((t, i) => [t, total[i] == null ? null : (m.get(t) ?? 0)])),
    };
  }

  function drawPanel(panel, chart, results, range) {
    const axisOf = groupAxes(panel, results.map(({ g }) => g)).axes;
    const nAxes = Math.max(0, ...axisOf) + 1;
    const multiCat = new Set(panel.series.map((x) => `${srcOf(x)}/${x.c}/${x.s}`)).size > 1;
    const multiMetric = new Set(panel.series.map((x) => x.m)).size > 1;
    const view = panel.view || "lines";
    const series = [];
    const seriesUnits = [];
    const seriesStack = []; // series index → stack id (stacked view), for the tooltip's total row
    const stackNames = new Map();
    panel._drawn = []; // series index → panel item, for right-click "Remove"
    const lo = parseIso(range.from).getTime();
    const hi = parseIso(range.to).getTime();
    const base = (axis) => ({
      type: "line",
      yAxisIndex: axis,
      showSymbol: false,
      connectNulls: false,
      emphasis: { focus: "series" },
    });
    for (const [ri, res] of results.entries()) {
      const { g, r } = res;
      const axis = axisOf[ri];
      const where = multiCat ? ` (${catLabel(g)}${g.s ? "/" + g.s : ""})` : "";
      res.agg = view !== "lines" && ADDITIVE_UNITS.has(r.unit) && r.series.length ? alignGroup(r.series) : null;
      const n = r.series.length;
      const noun = g.c === "Port" || g.c === "BackendPort" ? "port" : "object";
      const totalName = `Σ ${shortMetric(g.m)} (${n} ${noun}${n === 1 ? "" : "s"})${where}`;
      if (res.agg && view === "total") {
        seriesUnits.push(r.unit || "");
        seriesStack.push(null);
        panel._drawn.push({ c: g.c, s: g.s, m: g.m, ...withSrc(g.f), o: null, name: totalName, group: true, n });
        series.push({ ...base(axis), name: totalName, sampling: "lttb", lineStyle: { width: 2 }, data: res.agg.total });
        continue;
      }
      const stack = res.agg ? groupKey(g) : null;
      if (stack) stackNames.set(stack, totalName);
      r.series.forEach((s, j) => {
        let name = s.object;
        if (multiMetric) name += ` · ${g.m}`;
        name += where;
        seriesUnits.push(r.unit || "");
        seriesStack.push(stack);
        panel._drawn.push({ c: g.c, s: g.s, m: g.m, ...withSrc(g.f), o: s.object, name });
        series.push(
          stack
            ? { ...base(axis), name, stack, areaStyle: { opacity: 0.4 }, lineStyle: { width: 1 }, data: res.agg.layers[j] }
            : { ...base(axis), name, sampling: "lttb", lineStyle: { width: 1.5 }, data: s.points },
        );
      });
    }
    const legendNames = series.map((s) => s.name);
    const overlays = buildOverlays(results, axisOf, nAxes);
    overlays.forEach((o) => o.series && series.push(o.series));
    // Axis name: the unit; with the same unit on both sides, also the metric when an axis has one.
    const sameUnit = new Set(results.map(({ r }) => r.unit || "")).size === 1;
    const axisNames = [0, 1].slice(0, nAxes).map((i) => {
      const on = results.filter((_, j) => axisOf[j] === i);
      const u = on.length ? on[0].r.unit || "" : "";
      const metric = nAxes > 1 && sameUnit && on.length === 1 ? shortMetric(on[0].g.m) : "";
      return [u, metric].filter(Boolean).join(" · ");
    });
    const yAxis = axisNames.map((u, i) => ({
      type: "value",
      name: u,
      nameGap: AXIS_NAME_GAP,
      nameTextStyle: { color: "#6b7484", align: i === 0 ? "left" : "right" },
      position: i === 0 ? "left" : "right",
      scale: false,
      splitLine: { show: i === 0 },
      axisLabel: { formatter: fmtNum },
      // Keep the warning line in view even while the data stays below it.
      max: overlays[i] && overlays[i].needMax ? overlays[i].needMax : null,
    }));
    zoomSilence++;
    chart.setOption(
      {
        animation: false,
        // Layout, top to bottom: one scrolling legend row, axis names, plot. GRID_TOP leaves room for
        // both, so the axis names and top ticks never overlap legend items.
        grid: { left: 56, right: nAxes > 1 ? 56 : 20, top: GRID_TOP, bottom: 64 },
        legend: { type: "scroll", top: LEGEND_TOP, left: 8, right: 8, height: LEGEND_HEIGHT, data: legendNames },
        tooltip: {
          trigger: "axis",
          confine: true,
          formatter: (params) => {
            const list = Array.isArray(params) ? params : [params];
            if (!list.length) return "";
            const esc = echarts.format.encodeHTML;
            const fmt = (v, u) => (v == null ? "—" : `${Number(v).toLocaleString()}${u ? " " + u : ""}`);
            const row = (marker, name, txt) => `${marker}${esc(name)} <b style="float:right;margin-left:16px">${esc(txt)}</b>`;
            const totals = new Map(); // stack id → {sum, u}
            const rows = list.map((p) => {
              const v = p.value && p.value[1];
              const u = seriesUnits[p.seriesIndex];
              const k = seriesStack[p.seriesIndex];
              if (k && v != null) {
                if (!totals.has(k)) totals.set(k, { sum: 0, u });
                totals.get(k).sum += v;
              }
              return row(p.marker, p.seriesName, fmt(v, u));
            });
            // Stacked view: the sum of the shown layers (objects hidden in the legend are left out).
            for (const [k, t] of totals) rows.push(row("", stackNames.get(k), fmt(Math.round(t.sum * 1000) / 1000, t.u)));
            return [`<b>${fmtFull(list[0].axisValue)}</b>`, ...rows].join("<br>");
          },
        },
        xAxis: {
          type: "time",
          min: lo,
          max: hi,
          axisLabel: { formatter: tickFormatter(hi - lo), hideOverlap: true },
        },
        yAxis,
        dataZoom: [
          { type: "inside", xAxisIndex: 0, filterMode: "none", start: 0, end: 100 },
          { type: "slider", xAxisIndex: 0, filterMode: "none", start: 0, end: 100, height: 20, bottom: 12 },
        ],
        series,
      },
      { replaceMerge: ["series", "yAxis"] },
    );
    setTimeout(() => zoomSilence--, 0);
  }

  // ---------------------------------------------------------------- range & zoom

  const fromInput = document.getElementById("from");
  const toInput = document.getElementById("to");

  function setRange(range) {
    if (range && range.from <= DATA_FROM && range.to >= DATA_TO) range = null;
    state.range = range;
    if (window.PMTabs) PMTabs.setRange(range);
    syncRangeInputs();
    changed();
    // Object values in pickers are computed over the range, so refresh them too.
    tree.querySelectorAll(".children").forEach((box) => box._pickerLoad && box._pickerLoad());
  }

  function syncRangeInputs() {
    const r = currentRange();
    fromInput.value = r.from ? r.from.slice(0, 16) : "";
    toInput.value = r.to ? r.to.slice(0, 16) : "";
  }

  function updateResolution() {
    const r = currentRange();
    document.getElementById("resolution").textContent = r.from
      ? `${fmtShort(r.from)} – ${fmtShort(r.to)}${state.range ? "" : " (full period)"}`
      : "";
  }

  const applyZoom = debounce((from, to) => {
    if (to - from < 5 * 60 * 1000) return;
    setRange({ from: toIso(new Date(from)), to: toIso(new Date(to)) });
  }, 300);

  function onZoom(chart) {
    if (zoomSilence > 0) return;
    const opt = chart.getOption();
    const dz = opt.dataZoom && opt.dataZoom[0];
    if (!dz) return;
    const range = currentRange();
    const lo = parseIso(range.from).getTime();
    const hi = parseIso(range.to).getTime();
    const from = dz.startValue ?? lo + ((hi - lo) * dz.start) / 100;
    const to = dz.endValue ?? lo + ((hi - lo) * dz.end) / 100;
    if (Math.abs(from - lo) < 1000 && Math.abs(to - hi) < 1000) return;
    applyZoom(from, to);
  }

  function initRangeBar() {
    for (const input of [fromInput, toInput]) {
      input.min = DATA_FROM.slice(0, 16);
      input.max = DATA_TO.slice(0, 16);
    }
    const onInput = () => {
      if (!fromInput.value || !toInput.value || fromInput.value >= toInput.value) return;
      setRange({ from: `${fromInput.value}:00`, to: `${toInput.value}:00` });
    };
    fromInput.addEventListener("change", onInput);
    toInput.addEventListener("change", onInput);
    document.querySelectorAll("[data-preset]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const p = btn.dataset.preset;
        if (p === "all") return setRange(null);
        const to = parseIso(DATA_TO);
        const from = new Date(to.getTime() - Number(p) * 3600 * 1000);
        setRange({ from: toIso(from) < DATA_FROM ? DATA_FROM : toIso(from), to: DATA_TO });
      }),
    );
    document.getElementById("reset").addEventListener("click", () => setRange(null));
    document.getElementById("zoom-out").addEventListener("click", () => {
      if (!state.range) return;
      const lo = parseIso(state.range.from).getTime();
      const hi = parseIso(state.range.to).getTime();
      const half = (hi - lo) / 2;
      const from = toIso(new Date(lo - half));
      const to = toIso(new Date(hi + half));
      setRange({ from: from < DATA_FROM ? DATA_FROM : from, to: to > DATA_TO ? DATA_TO : to });
    });
    syncRangeInputs();
  }

  // ---------------------------------------------------------------- tree

  const tree = document.getElementById("tree");
  const search = document.getElementById("search");

  function syncCheckboxes() {
    const panel = state.panels[state.active];
    const keys = new Set(panel ? panel.series.map(keyOf) : []);
    tree.querySelectorAll("input[type=checkbox][data-key]").forEach((cb) => {
      cb.checked = keys.has(cb.dataset.key);
    });
    tree.querySelectorAll(".children").forEach((box) => box._pickerSync && box._pickerSync());
  }

  // A tree node that loads its children on first open. `path` identifies it in the tab's UI state,
  // so open nodes are restored when coming back to the tab or reloading.
  function lazyDetails(summaryChildren, loader, cls, path) {
    const children = el("div", { class: "children" });
    const node = el("details", { class: `node ${cls}`, "data-path": path }, el("summary", {}, summaryChildren), children);
    let loading = null;
    const load = () => {
      if (!loading) {
        loading = (async () => {
          children.replaceChildren(el("div", { class: "muted small", text: "Loading…" }));
          try {
            await loader(children);
          } catch (err) {
            loading = null;
            children.replaceChildren(el("div", { class: "error small", text: err.message }));
          }
        })();
      }
      return loading;
    };
    node.addEventListener("toggle", () => {
      rememberOpen(path, node.open);
      if (node.open) load();
    });
    node._open = () => {
      node.open = true;
      return load();
    };
    node._reload = () => {
      loading = null;
      if (node.open) load();
    };
    return node;
  }

  // ---- per-tab UI state: open tree nodes and picker settings, kept in localStorage via PMTabs.
  const ui = (() => {
    const saved = window.PMTabs && (PMTabs.get(ARRAY_ID) || {}).ui;
    return { open: (saved && saved.open) || [], pickers: (saved && saved.pickers) || {} };
  })();
  const saveUi = debounce(() => window.PMTabs && PMTabs.update(ARRAY_ID, { ui }), 200);
  const nodePath = (...parts) => parts.join(SEP);
  // Tree paths of ET1 nodes carry the format; ET2 paths stay as before (saved open state).
  const srcPath = (src, kind, ...parts) => nodePath(kind, ...(src === ET1 ? [ET1] : []), ...parts);
  const SOURCE_LABELS = { et2: "Export Tool 2", et1: "Export Tool 1" };

  function rememberOpen(path, isOpen) {
    if (!path) return;
    const has = ui.open.includes(path);
    if (isOpen && !has) ui.open.push(path);
    if (!isOpen && has) ui.open.splice(ui.open.indexOf(path), 1);
    saveUi();
  }

  async function restoreTree() {
    const depth = (p) => p.split(SEP).length;
    for (const p of [...ui.open].sort((a, b) => depth(a) - depth(b))) {
      const node = [...tree.querySelectorAll("details[data-path]")].find((n) => n.dataset.path === p);
      if (node && !node.open) await node._open();
    }
  }

  // Tree: Array → Source (only when the array has data from both export tools) → Category → …
  async function loadCategories() {
    const { sources = [] } = await getJSON(API);
    if (!sources.length) {
      tree.replaceChildren(el("p", { class: "muted", text: "No data loaded for this array." }));
      return;
    }
    if (sources.length === 1) return loadSourceCategories(tree, sources[0]);
    tree.replaceChildren(
      ...sources.map((src) =>
        lazyDetails([SOURCE_LABELS[src] || src], (box) => loadSourceCategories(box, src), "source", nodePath("src", src)),
      ),
    );
  }

  async function loadSourceCategories(box, src) {
    const cats = await getJSON(`${API}/categories?${qs({ source: src })}`);
    box.replaceChildren(
      ...cats.map((c) =>
        lazyDetails(
          [catName(c.category, src), el("span", { class: "count", text: c.objects })],
          (inner) =>
            c.has_subcategories ? loadSubcategories(inner, c.category, src) : loadMetrics(inner, c.category, "", src),
          "cat",
          srcPath(src, "cat", c.category),
        ),
      ),
    );
  }

  async function loadSubcategories(box, category, src) {
    const subs = await getJSON(`${API}/subcategories?${qs({ category, source: src })}`);
    box.replaceChildren(
      ...subs.map((s) =>
        lazyDetails(
          [s.subcategory || "(none)", el("span", { class: "count", text: s.objects })],
          (inner) => loadMetrics(inner, category, s.subcategory, src),
          "sub",
          srcPath(src, "sub", category, s.subcategory),
        ),
      ),
    );
  }

  // Metric list of a category/subcategory: visible metrics first; hidden ones behind
  // "Show all", each with a one-click "Show". "Metrics…" opens the visibility dialog.
  async function loadMetrics(box, category, subcategory, src = "et2") {
    const params = { category, source: src };
    if (subcategory) params.subcategory = subcategory;
    const mets = await getJSON(`${API}/metrics?${qs(params)}`);
    box._reloadMetrics = () => loadMetrics(box, category, subcategory, src);
    const metricNode = (m) => {
      unitCache.set(unitKey({ c: category, m: m.metric, ...withSrc(src) }), m.unit);
      const show = m.visible
        ? null
        : el("button", {
            class: "btn small show-metric",
            text: "Show",
            title: "Make this metric visible (for all arrays)",
            onclick: async (e) => {
              e.preventDefault();
              e.stopPropagation();
              await putVisibility([{ category, subcategory, metric: m.metric, visible: true }], src);
              box._reloadMetrics();
            },
          });
      return lazyDetails(
        [
          el("span", { class: "metric-name", text: m.metric.replace(/_/g, " ") }),
          m.derived ? el("span", { class: "derived", text: "calc", title: "Derived: computed from other metrics" }) : null,
          m.unit ? el("span", { class: "unit", text: m.unit }) : null,
          show,
        ],
        (inner) => loadObjects(inner, category, subcategory, m.metric, m.objects, src),
        m.visible ? "metric" : "metric is-hidden",
        srcPath(src, "met", category, subcategory, m.metric),
      );
    };
    const shown = mets.filter((m) => m.visible);
    const hidden = mets.filter((m) => !m.visible);
    const hiddenBox = el("div", { class: "hidden-metrics", hidden: !box._showAll }, hidden.map(metricNode));
    const toggle = el("button", {
      class: "linkish small",
      onclick: (e) => {
        e.preventDefault();
        box._showAll = !box._showAll;
        hiddenBox.hidden = !box._showAll;
        setToggleText();
      },
    });
    const setToggleText = () =>
      (toggle.textContent = box._showAll ? `Hide ${hidden.length} hidden` : `Show all (${hidden.length} hidden)`);
    setToggleText();
    const tools = el(
      "div",
      { class: "metric-tools" },
      hidden.length ? toggle : el("span"),
      el("button", {
        class: "linkish small",
        text: "Metrics…",
        title: "Choose which metrics are shown (saved for all arrays)",
        onclick: (e) => {
          e.preventDefault();
          openMetricsDialog(category, subcategory, src).catch((err) => console.error(err));
        },
      }),
    );
    box.replaceChildren(
      tools,
      ...shown.map(metricNode),
      ...(shown.length ? [] : [el("div", { class: "muted small", text: "No visible metrics." })]),
      hiddenBox,
    );
  }

  async function putVisibility(items, src = "et2") {
    const resp = await fetch(`/api/metric-visibility?${qs({ format: src })}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(items),
    });
    if (!resp.ok) throw new Error(`${resp.status} ${await resp.text()}`);
  }

  function reloadAllMetricLists() {
    tree.querySelectorAll(".children").forEach((b) => b._reloadMetrics && b._reloadMetrics());
  }

  // "Metrics…" dialog: checkboxes for every metric of the category/subcategory, Save writes DB
  // overrides, Reset removes them (category or all), Export downloads the effective YAML.
  async function openMetricsDialog(category, subcategory, src = "et2") {
    const rows = await getJSON(`/api/metric-visibility?${qs({ category, subcategory, format: src })}`);
    const name = (src === ET1 ? "ET1 " : "") + catName(category, src);
    const where = subcategory ? `${name} / ${subcategory}` : name;
    const boxes = rows.map((r) =>
      el(
        "label",
        { class: "vis-row" },
        el("input", { type: "checkbox", checked: r.visible, "data-metric": r.metric }),
        el("span", { text: r.metric.replace(/_/g, " ") }),
        r.source === "override" ? el("span", { class: "vis-src", text: "custom", title: "Changed in the UI (DB override)" }) : null,
      ),
    );
    const dlg = el("dialog", { class: "vis-dialog" });
    const close = () => {
      dlg.close();
      dlg.remove();
    };
    const finish = () => {
      close();
      reloadAllMetricLists();
    };
    const post = async (body) => {
      const resp = await fetch("/api/metric-visibility/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, format: src }),
      });
      if (!resp.ok) throw new Error(await resp.text());
      finish();
    };
    const setAll = (v) => boxes.forEach((b) => (b.querySelector("input").checked = v));
    dlg.append(
      el("h2", { text: `Metrics · ${where}` }),
      el("p", { class: "muted small", text: "Checked metrics are listed in the tree for every array. Others stay under “Show all”." }),
      el(
        "div",
        { class: "vis-bulk" },
        el("button", { class: "linkish small", text: "All", onclick: () => setAll(true) }),
        el("button", { class: "linkish small", text: "None", onclick: () => setAll(false) }),
      ),
      el("div", { class: "vis-list" }, boxes),
      el(
        "div",
        { class: "vis-actions" },
        el("button", {
          class: "btn small",
          text: `Reset ${category} to defaults`,
          title: `Remove UI changes for ${category} (all subcategories) and use config/metrics.yaml`,
          onclick: () => post({ category }),
        }),
        el("button", {
          class: "btn small",
          text: "Reset all",
          title: "Remove UI changes for every category",
          onclick: () => post({}),
        }),
        el("a", {
          class: "btn small",
          href: "/api/metric-visibility/export.yaml",
          download: "metrics.yaml",
          text: "Export YAML",
          title: "Download the effective settings in the config/metrics.yaml format",
        }),
        el("span", { class: "spacer" }),
        el("button", { class: "btn small", text: "Cancel", onclick: close }),
        el("button", {
          class: "btn small primary",
          text: "Save",
          onclick: async () => {
            const items = rows
              .map((r, i) => ({ r, v: boxes[i].querySelector("input").checked }))
              .filter(({ r, v }) => r.visible !== v)
              .map(({ r, v }) => ({ category, subcategory, metric: r.metric, visible: v }));
            if (items.length) await putVisibility(items);
            finish();
          },
        }),
      ),
    );
    dlg.addEventListener("cancel", (e) => {
      e.preventDefault();
      close();
    });
    document.body.append(dlg);
    dlg.showModal();
  }

  function valueBadge(v, unit) {
    if (v === undefined) return null;
    const txt = v == null ? "—" : `${fmtNum(Math.abs(v) >= 100 ? Math.round(v) : v)}${unit ? " " + unit : ""}`;
    return el("span", { class: "obj-value", text: txt, title: v == null ? "No data in the range" : String(v) });
  }

  function objectRow(item, extra) {
    return el(
      "label",
      { class: "obj" },
      el("input", {
        type: "checkbox",
        "data-key": keyOf(item),
        onchange: (e) => (e.target.checked ? addSeries(item) : removeSeries(item)),
      }),
      el("span", { class: "obj-name", text: item.o }),
      extra,
    );
  }

  // Metrics with few objects: a plain checkbox list. More than PICKER_THRESHOLD: the object picker.
  async function loadObjects(box, category, subcategory, metric, count, src = "et2") {
    if (count > PICKER_THRESHOLD) return buildPicker(box, category, subcategory, metric, src);
    const q = search.value.trim();
    const params = { category, subcategory, metric, limit: PICKER_THRESHOLD, source: src };
    if (q) params.q = q;
    const res = await getJSON(`${API}/objects?${qs(params)}`);
    const rows = res.objects.map((x) =>
      objectRow({ c: category, s: subcategory, m: metric, o: x.object, ...withSrc(src) }),
    );
    const footer = [];
    if (!res.objects.length) footer.push(el("div", { class: "muted small", text: q ? "No match." : "No objects." }));
    box.replaceChildren(...rows, ...footer);
    syncCheckboxes();
  }

  // Object picker: server-side search, paging and sorting; a selection set that
  // persists across pages and searches. Changes apply to the active panel at once while at most
  // STAGE_LIMIT objects are selected; above that they are staged until "Add to panel" or Enter.
  function buildPicker(box, category, subcategory, metric, src = "et2") {
    const path = srcPath(src, "met", category, subcategory, metric);
    const saved = ui.pickers[path] || {};
    const st = { page: 0, size: PAGE_SIZE_DEFAULT, sort: "value", stat: "avg", order: "desc", ...saved, total: 0 };
    st.q = search.value.trim() || saved.q || "";
    const sel = new Set();
    let staged = false;
    let pageObjs = [];
    let token = 0;
    const inGroup = (x) => x.c === category && x.s === subcategory && x.m === metric && srcOf(x) === src;
    const list = el("div", { class: "picker-list" });
    const counter = el("span", { class: "picker-count muted" });
    const selCount = el("span", { class: "picker-selected" });
    const hint = el("div", { class: "picker-hint muted small" });
    const prev = el("button", { class: "btn small", text: "‹", title: "Previous page", onclick: (e) => go(e, -1) });
    const next = el("button", { class: "btn small", text: "›", title: "Next page", onclick: (e) => go(e, 1) });
    const btn = (text, title, fn) =>
      el("button", {
        class: "btn small",
        text,
        title,
        onclick: (e) => {
          e.preventDefault();
          Promise.resolve(fn()).catch((err) => (hint.textContent = err.message));
        },
      });
    const addBtn = el("button", {
      class: "btn small primary picker-add",
      hidden: true,
      onclick: (e) => {
        e.preventDefault();
        apply();
      },
    });
    const qInput = el("input", {
      type: "search",
      class: "picker-q",
      placeholder: "Search objects…",
      value: st.q,
      "aria-label": "Search objects",
      oninput: debounce(() => {
        st.q = qInput.value.trim();
        st.page = 0;
        load();
      }, 250),
    });
    const sizeSel = el(
      "select",
      {
        class: "picker-size",
        title: "Page size",
        onchange: () => {
          st.size = Number(sizeSel.value);
          st.page = 0;
          load();
        },
      },
      PAGE_SIZES.map((n) => el("option", { value: n, text: `${n} / page`, selected: n === st.size })),
    );

    // Sort: by name (natural order) or by the metric's avg / peak over the current range.
    const sortSel = el(
      "select",
      {
        class: "picker-size",
        title: "Sort objects",
        onchange: () => {
          const v = sortSel.value;
          st.sort = v === "name" ? "name" : "value";
          st.stat = v === "name" ? "avg" : v;
          st.order = st.sort === "name" ? "asc" : "desc";
          st.page = 0;
          syncOrder();
          load();
        },
      },
      [["avg", "Sort: avg"], ["max", "Sort: peak"], ["name", "Sort: name"]].map(([v, t]) =>
        el("option", { value: v, text: t, selected: v === (st.sort === "name" ? "name" : st.stat) }),
      ),
    );
    const orderBtn = el("button", {
      class: "btn small",
      onclick: (e) => {
        e.preventDefault();
        st.order = st.order === "asc" ? "desc" : "asc";
        st.page = 0;
        syncOrder();
        load();
      },
    });
    const syncOrder = () => {
      orderBtn.textContent = st.order === "asc" ? "↑" : "↓";
      orderBtn.title = st.order === "asc" ? "Ascending (click for descending)" : "Descending (click for ascending)";
    };
    syncOrder();

    const topSel = el(
      "select",
      { class: "picker-size", title: "How many objects Select top picks" },
      TOP_NS.map((n) => el("option", { value: n, text: `Top ${n}`, selected: n === TOP_N })),
    );

    function go(e, delta) {
      e.preventDefault();
      const last = Math.max(0, Math.ceil(st.total / st.size) - 1);
      st.page = Math.min(last, Math.max(0, st.page + delta));
      load();
    }

    // ---- selection
    function reseed() {
      sel.clear();
      const panel = state.panels[state.active];
      (panel ? panel.series : []).filter(inGroup).forEach((x) => sel.add(x.o));
      staged = false;
    }

    function renderSel() {
      list.querySelectorAll("input[data-pick]").forEach((cb) => (cb.checked = sel.has(cb.dataset.pick)));
      selCount.textContent = `${sel.size} selected`;
      addBtn.hidden = !staged;
      addBtn.textContent = `Add to panel (${sel.size})`;
    }

    function commit() {
      if (sel.size > STAGE_LIMIT) {
        staged = true;
        renderSel();
      } else {
        apply();
      }
    }

    function apply() {
      staged = false;
      if (!setGroup(category, subcategory, metric, [...sel], src)) reseed();
      renderSel();
    }

    async function fetchObjects(extra) {
      const r = currentRange();
      const params = { category, subcategory, metric, stat: st.stat, from: r.from, to: r.to, source: src, ...extra };
      if (st.q) params.q = st.q;
      return getJSON(`${API}/objects?${qs(params)}`);
    }

    async function selectAllFiltered() {
      const res = await fetchObjects({ sort: st.sort, order: st.order, limit: SELECT_ALL_CAP });
      res.objects.forEach((x) => sel.add(x.object));
      hint.textContent =
        res.total > SELECT_ALL_CAP
          ? `Cap applied: selected the first ${SELECT_ALL_CAP} of ${res.total} in the current order.`
          : "";
      commit();
    }

    async function selectTop() {
      const n = Number(topSel.value);
      const stat = st.sort === "value" ? st.stat : "avg";
      const res = await fetchObjects({ sort: "value", order: "desc", stat, limit: n });
      sel.clear();
      res.objects.forEach((x) => sel.add(x.object));
      const match = st.q ? `, matching "${st.q}"` : "";
      hint.textContent = `Top ${n} by ${stat === "max" ? "peak" : "avg"} over the current range${match}.`;
      commit();
    }

    box._pickerSync = () => {
      if (!staged) reseed();
      renderSel();
    };
    box._pickerLoad = () => load();
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && staged) {
        e.preventDefault();
        apply();
      }
    });

    async function load() {
      const my = ++token;
      const res = await fetchObjects({ limit: st.size, offset: st.page * st.size, sort: st.sort, order: st.order });
      if (my !== token) return;
      ui.pickers[path] = { q: st.q, page: st.page, size: st.size, sort: st.sort, stat: st.stat, order: st.order };
      saveUi();
      st.total = res.total;
      pageObjs = res.objects.map((x) => x.object);
      const first = res.total ? st.page * st.size + 1 : 0;
      counter.textContent = `${first}–${st.page * st.size + res.objects.length} of ${res.total}`;
      prev.disabled = st.page === 0;
      next.disabled = (st.page + 1) * st.size >= res.total;
      const unit = unitCache.get(unitKey(category, metric));
      list.replaceChildren(
        ...res.objects.map((x) =>
          el(
            "label",
            { class: "obj" },
            el("input", {
              type: "checkbox",
              "data-pick": x.object,
              onchange: (e) => {
                if (e.target.checked) sel.add(x.object);
                else sel.delete(x.object);
                commit();
              },
            }),
            el("span", { class: "obj-name", text: x.object }),
            valueBadge(x.value, unit),
          ),
        ),
      );
      if (!res.objects.length) list.append(el("div", { class: "muted small", text: st.q ? "No match." : "No objects." }));
      renderSel();
    }

    reseed();
    box.replaceChildren(
      el("div", { class: "picker-bar" }, qInput, sizeSel),
      el(
        "div",
        { class: "picker-bar" },
        sortSel,
        orderBtn,
        topSel,
        btn("Select top", "Replace the selection with the top N objects by value over the current range", selectTop),
      ),
      el(
        "div",
        { class: "picker-bar" },
        btn("Select page", "Add the objects on this page to the selection", () => {
          pageObjs.forEach((o) => sel.add(o));
          commit();
        }),
        btn("Select all filtered", `Add every object matching the search (at most ${SELECT_ALL_CAP})`, selectAllFiltered),
        btn("Clear", "Unselect all objects of this metric", () => {
          sel.clear();
          hint.textContent = "";
          commit();
        }),
      ),
      el("div", { class: "picker-status" }, selCount, addBtn),
      hint,
      list,
      el("div", { class: "picker-pager" }, prev, counter, next),
    );
    return load();
  }

  search.addEventListener(
    "input",
    debounce(() => tree.querySelectorAll("details.metric").forEach((n) => n._reload && n._reload()), 300),
  );

  // "Sync time range across tabs": take the range last set in any tab, clipped to this array's data.
  function applySyncedRange() {
    const r = window.PMTabs ? PMTabs.syncRange() : null;
    if (!r) return;
    if (r === "all") {
      state.range = null;
      return;
    }
    const from = r.from < DATA_FROM ? DATA_FROM : r.from;
    const to = r.to > DATA_TO ? DATA_TO : r.to;
    if (from < to) state.range = from <= DATA_FROM && to >= DATA_TO ? null : { from, to };
  }

  // ---------------------------------------------------------------- boot

  document.getElementById("export-all").addEventListener("click", saveAllPdf);
  document.getElementById("thresholds").addEventListener("click", () =>
    PMSettings.openThresholds(() => changed()),
  );
  document.getElementById("port-speeds").addEventListener("click", () =>
    PMSettings.openPortSpeeds(ARRAY_ID, [], () => changed()),
  );

  document.getElementById("add-panel").addEventListener("click", () => {
    state.panels.push(newPanel());
    state.active = state.panels.length - 1;
    renderPanels();
    syncCheckboxes();
    saveUrl();
    panelsBox.lastElementChild.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });

  window.addEventListener(
    "resize",
    debounce(() => charts.forEach((c) => c.resize()), 150),
  );

  if (!DATA_FROM) {
    document.querySelector(".workspace").hidden = true;
    return;
  }
  if (window.PMTabs) PMTabs.open(ARRAY_ID, root.dataset.arrayName || `Array ${ARRAY_ID}`);
  loadUrl();
  applySyncedRange();
  if (!state.panels.length) state.panels.push(newPanel());
  initRangeBar();
  renderPanels();
  saveUrl();
  updateResolution();
  loadCategories()
    .then(restoreTree)
    .catch((err) => {
    tree.replaceChildren(el("p", { class: "error", text: `Failed to load: ${err.message}` }));
  });
})();
