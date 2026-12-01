"use strict";
/* Settings dialogs for chart lines:
   - Thresholds: warning/alert rules per metric, global (config/thresholds.yaml + DB overrides).
   - Port speeds: per-array default link speed per port type, per-port overrides, bulk edit.
   window.PMSettings.openThresholds(onChange), .openPortSpeeds(arrayId, preselect, onChange). */

(() => {
  const el = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "value") node.value = v;
      else if (k === "checked") node.checked = !!v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v);
    }
    children.flat().forEach((ch) => ch != null && node.append(ch));
    return node;
  };

  async function call(method, url, body) {
    const resp = await fetch(url, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!resp.ok) {
      let msg = await resp.text();
      try {
        const j = JSON.parse(msg);
        msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      } catch (_) {
        /* plain text */
      }
      throw new Error(msg);
    }
    return resp.json();
  }

  const num = (input) => (input.value.trim() === "" ? null : Number(input.value));

  function openDialog(title, intro) {
    const dlg = el("dialog", { class: "set-dialog" });
    const error = el("div", { class: "set-error", role: "alert" });
    const close = () => {
      dlg.close();
      dlg.remove();
    };
    dlg.addEventListener("cancel", (e) => {
      e.preventDefault();
      close();
    });
    dlg.append(el("h2", { text: title }), el("p", { class: "muted small", text: intro }));
    document.body.append(dlg);
    return { dlg, error, close, fail: (err) => (error.textContent = err.message || String(err)) };
  }

  // ---------------------------------------------------------------- thresholds

  async function openThresholds(onChange) {
    const rules = await call("GET", "/api/thresholds");
    const { dlg, error, close, fail } = openDialog(
      "Thresholds",
      "Warning and alert lines drawn on charts, for every array. Values are in the chart's unit (response times in ms). " +
        "Category “*” means any category; the metric may be a pattern such as *Response_Time.",
    );
    const body = el("tbody");
    const addRow = (r = { category: "", metric: "", warning: null, alert: null, direction: "above", source: "new" }) => {
      const tr = el(
        "tr",
        {},
        el("td", {}, el("input", { type: "text", value: r.category, "data-f": "category", "aria-label": "Category" })),
        el("td", {}, el("input", { type: "text", value: r.metric, "data-f": "metric", "aria-label": "Metric" })),
        el(
          "td",
          {},
          el(
            "select",
            { "data-f": "direction", "aria-label": "Direction" },
            el("option", { value: "above", text: "above" }),
            el("option", { value: "below", text: "below" }),
          ),
        ),
        el("td", {}, el("input", { type: "number", step: "any", value: r.warning ?? "", "data-f": "warning", "aria-label": "Warning" })),
        el("td", {}, el("input", { type: "number", step: "any", value: r.alert ?? "", "data-f": "alert", "aria-label": "Alert" })),
        el("td", { class: "muted small", text: r.source === "custom" ? "custom" : r.source === "file" ? "default" : "new" }),
        el("td", {}, el("button", { class: "linkish small", text: "Remove", onclick: () => tr.remove() })),
      );
      tr.querySelector("select").value = r.direction;
      body.append(tr);
      return tr;
    };
    rules.forEach((r) => addRow(r));
    const collect = () =>
      [...body.children].map((tr) => {
        const f = (name) => tr.querySelector(`[data-f=${name}]`);
        return {
          category: f("category").value.trim(),
          metric: f("metric").value.trim(),
          direction: f("direction").value,
          warning: num(f("warning")),
          alert: num(f("alert")),
        };
      });
    const finish = () => {
      close();
      onChange();
    };
    dlg.append(
      el(
        "div",
        { class: "set-table-wrap" },
        el(
          "table",
          { class: "set-table" },
          el("thead", {}, el("tr", {}, ...["Category", "Metric", "Direction", "Warning", "Alert", "", ""].map((h) => el("th", { text: h })))),
          body,
        ),
      ),
      el("div", { class: "set-bulk" }, el("button", { class: "btn small", text: "+ Add rule", onclick: () => addRow().querySelector("input").focus() })),
      error,
      el(
        "div",
        { class: "vis-actions" },
        el("button", {
          class: "btn small",
          text: "Reset to defaults",
          title: "Remove UI changes and use config/thresholds.yaml",
          onclick: () => call("POST", "/api/thresholds/reset").then(finish, fail),
        }),
        el("a", {
          class: "btn small",
          href: "/api/thresholds/export.yaml",
          download: "thresholds.yaml",
          text: "Export YAML",
          title: "Download the effective rules in the config/thresholds.yaml format",
        }),
        el("span", { class: "spacer" }),
        el("button", { class: "btn small", text: "Cancel", onclick: close }),
        el("button", {
          class: "btn small primary",
          text: "Save",
          onclick: () => call("PUT", "/api/thresholds", collect()).then(finish, fail),
        }),
      ),
    );
    dlg.showModal();
  }

  // ---------------------------------------------------------------- port speeds

  async function openPortSpeeds(arrayId, preselect, onChange) {
    const api = `/api/arrays/${arrayId}`;
    let data = await call("GET", `${api}/port-speeds`);
    const selected = new Set(preselect);
    let dirty = false;
    const { dlg, error, close, fail } = openDialog(
      "Port speeds",
      "Max line on Port transfer-rate charts = link speed × 100 MB/s per Gb/s for FC (factor below for iSCSI). " +
        "The export does not tell FC from iSCSI, so set the array's usual type and override single ports as exceptions.",
    );
    const done = () => {
      close();
      if (dirty) onChange();
    };
    dlg.addEventListener("cancel", () => dirty && onChange());

    // Array defaults
    const s = data.settings;
    const typeSel = (value, withKeep) =>
      el(
        "select",
        {},
        withKeep ? el("option", { value: "", text: "keep type" }) : null,
        el("option", { value: "FC", text: "FC" }),
        el("option", { value: "iSCSI", text: "iSCSI" }),
      );
    const dType = typeSel();
    dType.value = s.default_type;
    const dFc = el("input", { type: "number", step: "any", min: "0", value: s.fc_gbps ?? "", placeholder: "none", list: "pm-fc-speeds" });
    const dIscsi = el("input", { type: "number", step: "any", min: "0", value: s.iscsi_gbps ?? "", placeholder: "none", list: "pm-eth-speeds" });
    const dFactor = el("input", { type: "number", step: "any", min: "0", value: s.iscsi_mbps_per_gbps });
    const dWarn = el("input", { type: "number", step: "1", min: "0", max: "99", value: s.warn_pct });
    const saveDefaults = () =>
      call("PUT", `${api}/port-settings`, {
        default_type: dType.value,
        fc_gbps: num(dFc),
        iscsi_gbps: num(dIscsi),
        iscsi_mbps_per_gbps: num(dFactor) ?? 100,
        warn_pct: num(dWarn) ?? 0,
      }).then(reload, fail);

    // Ports table
    const search = el("input", { type: "search", placeholder: "Filter ports…", "aria-label": "Filter ports" });
    const onlyOverrides = el("input", { type: "checkbox" });
    const tbody = el("tbody");
    const all = el("input", { type: "checkbox", "aria-label": "Select all shown ports" });
    const count = el("span", { class: "muted" });
    const bType = typeSel("", true);
    const bSpeed = el("input", { type: "number", step: "any", min: "0", placeholder: "Gb/s", list: "pm-fc-speeds", "aria-label": "Speed in Gb/s" });
    const visible = () => {
      const q = search.value.trim().toLowerCase();
      return data.ports.filter((p) => (!q || p.port.toLowerCase().includes(q)) && (!onlyOverrides.checked || p.override));
    };
    const render = () => {
      const rows = visible();
      tbody.replaceChildren(
        ...rows.map((p) =>
          el(
            "tr",
            {},
            el(
              "td",
              {},
              el("input", {
                type: "checkbox",
                checked: selected.has(p.port),
                "aria-label": `Select ${p.port}`,
                onchange: (e) => {
                  e.target.checked ? selected.add(p.port) : selected.delete(p.port);
                  render();
                },
              }),
            ),
            el("td", { text: p.port }),
            el("td", { text: p.type }),
            el("td", { class: "num", text: p.speed_gbps ? `${p.speed_gbps} Gb/s` : "—" }),
            el("td", { class: "num", text: p.max_mbps ? `${p.max_mbps.toLocaleString()} MB/s` : "—" }),
            el("td", { class: "muted small", text: p.override ? "override" : p.speed_gbps ? "array default" : "" }),
          ),
        ),
      );
      all.checked = rows.length > 0 && rows.every((p) => selected.has(p.port));
      count.textContent = `${selected.size} selected · ${rows.length} of ${data.ports.length} shown`;
    };
    all.addEventListener("change", () => {
      visible().forEach((p) => (all.checked ? selected.add(p.port) : selected.delete(p.port)));
      render();
    });
    search.addEventListener("input", render);
    onlyOverrides.addEventListener("change", render);
    async function reload() {
      data = await call("GET", `${api}/port-speeds`);
      dirty = true;
      error.textContent = "";
      render();
    }
    const needSelection = () => {
      if (selected.size) return true;
      fail(new Error("Select one or more ports first."));
      return false;
    };
    const setSpeed = () => {
      if (!needSelection()) return;
      call("PUT", `${api}/port-speeds`, { ports: [...selected], speed_gbps: num(bSpeed), port_type: bType.value || null }).then(reload, fail);
    };
    const clearSel = () => {
      if (!needSelection()) return;
      call("POST", `${api}/port-speeds/clear`, { ports: [...selected] }).then(reload, fail);
    };
    if (preselect.length) search.value = preselect.length === 1 ? preselect[0] : "";

    const speeds = (id, list) => el("datalist", { id }, ...list.map((v) => el("option", { value: v })));
    dlg.append(
      speeds("pm-fc-speeds", [8, 16, 32, 64]),
      speeds("pm-eth-speeds", [1, 10, 25, 40, 100]),
      el("h3", { text: "Array defaults" }),
      el(
        "div",
        { class: "set-grid" },
        el("label", {}, "Usual port type", dType),
        el("label", {}, "FC speed, Gb/s", dFc),
        el("label", {}, "iSCSI speed, Gb/s", dIscsi),
        el("label", {}, "iSCSI MB/s per Gb/s", dFactor),
        el("label", {}, "Warning line, % of max (0 = none)", dWarn),
        el("button", { class: "btn small", text: "Save defaults", onclick: saveDefaults }),
      ),
      el("h3", { text: "Ports" }),
      el("div", { class: "set-bulk" }, search, el("label", { class: "muted" }, onlyOverrides, " Overrides only"), count),
      el(
        "div",
        { class: "set-table-wrap" },
        el(
          "table",
          { class: "set-table" },
          el("thead", {}, el("tr", {}, el("th", {}, all), ...["Port", "Type", "Speed", "Max", "Source"].map((h) => el("th", { text: h })))),
          tbody,
        ),
      ),
      el(
        "div",
        { class: "set-bulk" },
        el("span", { text: "Selected ports:" }),
        bType,
        bSpeed,
        el("button", { class: "btn small", text: "Set speed", onclick: setSpeed }),
        el("button", { class: "btn small", text: "Clear override", onclick: clearSel }),
      ),
      error,
      el("div", { class: "vis-actions" }, el("span", { class: "spacer" }), el("button", { class: "btn small primary", text: "Done", onclick: done })),
    );
    render();
    dlg.showModal();
  }

  window.PMSettings = { openThresholds, openPortSpeeds };
})();
