"use strict";
/* Array workspaces as tabs. Loaded on every page.

   localStorage["pm.tabs"] = {
     order: [arrayId, ...],
     tabs: {arrayId: {name, v, ui}},   // v: the tab's ?v= view state, ui: tree/picker state
     sync: bool,                       // "Sync time range across tabs"
     range: {from, to} | "all" | null, // last range set in any tab (used when sync is on)
   }
   The array page (app.js) writes its state through window.PMTabs; this file draws the tab bar. */

(() => {
  const KEY = "pm.tabs";
  const empty = () => ({ order: [], tabs: {}, sync: false, range: null });

  function load() {
    try {
      const s = JSON.parse(localStorage.getItem(KEY) || "null");
      if (s && Array.isArray(s.order) && s.tabs) return { ...empty(), ...s };
    } catch (err) {
      /* storage blocked or corrupt: start empty */
    }
    return empty();
  }

  function save(s) {
    try {
      localStorage.setItem(KEY, JSON.stringify(s));
    } catch (err) {
      /* private mode or quota: tabs simply do not persist */
    }
  }

  const currentId = () => {
    const app = document.getElementById("app");
    return app ? String(app.dataset.arrayId) : null;
  };

  function tabUrl(id, tab) {
    return `/arrays/${encodeURIComponent(id)}${tab && tab.v ? `?v=${tab.v}` : ""}`;
  }

  function render() {
    const bar = document.getElementById("tabbar");
    if (!bar) return;
    const s = load();
    const active = currentId();
    bar.replaceChildren();
    bar.hidden = s.order.length === 0;
    for (const id of s.order) {
      const tab = s.tabs[id] || {};
      const a = document.createElement("a");
      a.className = `tab${id === active ? " active" : ""}`;
      a.href = tabUrl(id, tab);
      a.title = tab.name || `Array ${id}`;
      const label = document.createElement("span");
      label.className = "tab-name";
      label.textContent = tab.name || `Array ${id}`;
      const x = document.createElement("button");
      x.className = "tab-x";
      x.type = "button";
      x.textContent = "×";
      x.title = "Close tab";
      x.setAttribute("aria-label", `Close ${label.textContent}`);
      x.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        close(id);
      });
      a.append(label, x);
      bar.append(a);
    }
    const sync = document.createElement("label");
    sync.className = "tab-sync";
    sync.title = "Opening another tab applies the last time range (e.g. for a replication pair)";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !!s.sync;
    cb.addEventListener("change", () => {
      const cur = load();
      cur.sync = cb.checked;
      save(cur);
    });
    sync.append(cb, " Sync time range across tabs");
    bar.append(sync);
  }

  function close(id) {
    const s = load();
    const i = s.order.indexOf(id);
    if (i < 0) return;
    s.order.splice(i, 1);
    delete s.tabs[id];
    save(s);
    if (id === currentId()) {
      const next = s.order[Math.min(i, s.order.length - 1)];
      location.href = next ? tabUrl(next, s.tabs[next]) : "/";
    } else {
      render();
    }
  }

  window.PMTabs = {
    /** Make sure the array has a tab (called when an array page opens). */
    open(id, name) {
      id = String(id);
      const s = load();
      if (!s.order.includes(id)) s.order.push(id);
      s.tabs[id] = { ...(s.tabs[id] || {}), name };
      save(s);
      render();
    },
    get(id) {
      return load().tabs[String(id)] || null;
    },
    /** Merge fields (v, ui) into the tab's saved state. */
    update(id, patch) {
      id = String(id);
      const s = load();
      if (!s.tabs[id]) return;
      s.tabs[id] = { ...s.tabs[id], ...patch };
      save(s);
    },
    /** Last range set in any tab when sync is on: {from, to}, "all", or null. */
    syncRange() {
      const s = load();
      return s.sync ? s.range : null;
    },
    setRange(range) {
      const s = load();
      s.range = range || "all";
      save(s);
    },
  };

  render();
})();
