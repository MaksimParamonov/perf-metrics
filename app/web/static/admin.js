"use strict";

// Array list page: storage info, retention cleanup and data deletion.
(() => {
  const info = document.getElementById("storage-info");
  const sizeInfo = document.getElementById("storage-size");
  const cleanupBtn = document.getElementById("run-cleanup");
  const cleanupMsg = document.getElementById("cleanup-msg");

  const day = (iso) => (iso ? iso.slice(0, 10) : "");
  const stamp = (iso) => (iso ? iso.replace("T", " ").slice(0, 16) : "");
  const num = (n) => Number(n).toLocaleString("en-US");
  const size = (b) =>
    b >= 2 ** 30
      ? `${(b / 2 ** 30).toFixed(2)} GB`
      : `${(b / 2 ** 20).toLocaleString("en-US", { maximumFractionDigits: 1 })} MB`;

  async function api(method, url, body) {
    const resp = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!resp.ok) {
      let detail = `${resp.status}`;
      try {
        detail = (await resp.json()).detail || detail;
      } catch (_) {
        /* not JSON */
      }
      throw new Error(detail);
    }
    return resp.json();
  }

  // Retention counts from when an upload was loaded, not from the data's own dates.
  function tier(label, days, cutoff) {
    return days > 0
      ? `${label}: kept ${days} days after upload (uploads loaded before ${day(cutoff)} lose it).`
      : `${label}: kept forever.`;
  }

  function removed(r) {
    return `${num(r.raw_rows)} raw rows, ${num(r.hourly_rows)} hourly rows, ${num(r.series)} series removed`;
  }

  async function loadStorage() {
    try {
      const s = await api("GET", "/api/admin/storage");
      const auto = s.cleanup_interval_hours > 0
        ? `Automatic cleanup at startup and every ${s.cleanup_interval_hours} h.`
        : "Automatic cleanup is off.";
      const last = s.last_cleanup
        ? ` Last cleanup ${stamp(s.last_cleanup.finished_at)}: ${removed(s.last_cleanup)}.`
        : "";
      const free = s.free_bytes > 0
        ? ` ${size(s.free_bytes)} of it is free space left by deletions: reused by later` +
          " uploads, or returned to the disk by the CLI command compact (server stopped)."
        : "";
      sizeInfo.textContent =
        `Database ${size(s.db_bytes)} (${s.db_file}): data ${size(s.used_bytes)}, ` +
        `${num(s.raw_rows)} raw rows, ${num(s.hourly_rows)} hourly rows.${free} ` +
        `DuckDB memory limit ${s.memory_limit}.`;
      info.textContent =
        `${tier("Raw per-minute data", s.raw_retention_days, s.cutoffs.raw)} ` +
        `${tier("Hourly rollups", s.hourly_retention_days, s.cutoffs.hourly)} ${auto}${last}`;
      document.querySelectorAll("[data-size-array]").forEach((td) => {
        const a = s.arrays[td.dataset.sizeArray];
        td.textContent = a ? size(a.est_bytes) : "0 MB";
        if (a) td.title = `${num(a.raw_rows)} raw rows, ${num(a.hourly_rows)} hourly rows`;
      });
    } catch (err) {
      sizeInfo.textContent = `Storage info unavailable: ${err.message}`;
    }
  }

  // Destructive buttons ask for a second click instead of a browser dialog.
  function confirmClick(btn, label, action) {
    const idle = btn.textContent;
    let timer = null;
    btn.addEventListener("click", async () => {
      if (!btn.classList.contains("armed")) {
        btn.classList.add("armed");
        btn.textContent = label();
        timer = setTimeout(() => {
          btn.classList.remove("armed");
          btn.textContent = idle;
        }, 5000);
        return;
      }
      clearTimeout(timer);
      btn.classList.remove("armed");
      btn.textContent = idle;
      btn.disabled = true;
      try {
        await action();
      } finally {
        btn.disabled = false;
      }
    });
  }

  function forgetTab(arrayId) {
    // Drop the array's workspace tab (static/tabs.js storage) so it does not point to nothing.
    try {
      const tabs = JSON.parse(localStorage.getItem("pm.tabs") || "null");
      if (tabs && tabs.tabs && tabs.tabs[arrayId]) {
        delete tabs.tabs[arrayId];
        tabs.order = (tabs.order || []).filter((id) => String(id) !== String(arrayId));
        localStorage.setItem("pm.tabs", JSON.stringify(tabs));
      }
    } catch (_) {
      /* storage unavailable */
    }
  }

  document.querySelectorAll("[data-delete-array]").forEach((btn) => {
    const id = btn.dataset.deleteArray;
    confirmClick(btn, () => "Delete all its data?", async () => {
      try {
        await api("DELETE", `/api/arrays/${id}`);
        forgetTab(id);
        location.reload();
      } catch (err) {
        btn.title = err.message;
        btn.textContent = "Failed";
      }
    });
  });

  const purgeBtn = document.getElementById("purge");
  if (purgeBtn) {
    const before = document.getElementById("purge-before");
    const which = document.getElementById("purge-array");
    const msg = document.getElementById("purge-msg");
    confirmClick(
      purgeBtn,
      () => (before.value ? `Delete before ${before.value}?` : "Pick a date"),
      async () => {
        if (!before.value) return;
        msg.textContent = "Deleting…";
        try {
          const body = { before: `${before.value}T00:00:00` };
          if (which.value) body.array_id = Number(which.value);
          const r = await api("POST", "/api/admin/purge", body);
          msg.textContent = `Done: ${removed(r)}.`;
          setTimeout(() => location.reload(), 1500);
        } catch (err) {
          msg.textContent = `Delete failed: ${err.message}`;
        }
      },
    );
  }

  cleanupBtn.addEventListener("click", async () => {
    cleanupBtn.disabled = true;
    cleanupMsg.textContent = "Running…";
    try {
      const r = await api("POST", "/api/admin/retention");
      cleanupMsg.textContent = `Done: ${removed(r)}.`;
      if (r.uploads || r.series) setTimeout(() => location.reload(), 1500);
    } catch (err) {
      cleanupMsg.textContent = `Cleanup failed: ${err.message}`;
    } finally {
      cleanupBtn.disabled = false;
      loadStorage();
    }
  });

  loadStorage();
})();
