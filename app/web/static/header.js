"use strict";

// Header badge on every page: database size (file + WAL). Details: Storage card on the Arrays page.
(() => {
  const badge = document.getElementById("db-size");
  if (!badge) return;
  const size = (b) =>
    b >= 2 ** 30
      ? `${(b / 2 ** 30).toFixed(2)} GB`
      : `${(b / 2 ** 20).toLocaleString("en-US", { maximumFractionDigits: 0 })} MB`;
  fetch("/api/admin/db-size")
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (!d) return;
      badge.textContent = `DB ${size(d.db_bytes)}`;
      badge.hidden = false;
    })
    .catch(() => {});
})();
