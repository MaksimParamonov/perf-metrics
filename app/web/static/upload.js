"use strict";

(() => {
  const form = document.getElementById("upload-form");
  const input = document.getElementById("files");
  const drop = document.getElementById("drop");
  const picked = document.getElementById("picked");
  const submit = document.getElementById("submit");
  const msg = document.getElementById("form-msg");
  const batchBox = document.getElementById("batch");
  const batchRows = document.getElementById("batch-rows");
  const batchBar = document.getElementById("batch-bar");
  const batchSummary = document.getElementById("batch-summary");
  const recentRows = document.getElementById("recent-rows");
  let files = [];

  const STATUS_LABEL = {
    queued: "Queued",
    processing: "Processing…",
    done: "Done",
    failed: "Failed",
    skipped: "Skipped",
    needs_array: "Needs array",
    deleted: "Data deleted",
  };

  function setFiles(list) {
    files = Array.from(list);
    submit.disabled = files.length === 0;
    picked.textContent = files.length
      ? `${files.length} file(s): ${files.map((f) => f.name).join(", ")}`
      : "";
  }

  input.addEventListener("change", () => setFiles(input.files));
  ["dragenter", "dragover"].forEach((ev) =>
    drop.addEventListener(ev, (e) => {
      e.preventDefault();
      drop.classList.add("over");
    }),
  );
  ["dragleave", "drop"].forEach((ev) =>
    drop.addEventListener(ev, (e) => {
      e.preventDefault();
      drop.classList.remove("over");
    }),
  );
  drop.addEventListener("drop", (e) => setFiles(e.dataTransfer.files));

  function fmtPeriod(u) {
    if (!u.period_from) return "";
    const f = (s) => s.replace("T", " ").slice(0, 16);
    return `${f(u.period_from)} – ${f(u.period_to)}`;
  }

  function cell(text, cls) {
    const td = document.createElement("td");
    td.textContent = text ?? "";
    if (cls) td.className = cls;
    return td;
  }

  function uploadRow(u, withId) {
    const tr = document.createElement("tr");
    if (withId) tr.append(cell(u.upload_id));
    tr.append(cell(u.filename));
    const st = cell(STATUS_LABEL[u.status] || u.status);
    st.className = `status status-${u.status}`;
    tr.append(st);
    tr.append(cell(u.points ? u.points.toLocaleString() : "", "num"));
    tr.append(cell(fmtPeriod(u)));
    tr.append(cell(u.error || ""));
    return tr;
  }

  async function loadRecent() {
    const resp = await fetch("/api/uploads");
    if (!resp.ok) return;
    const rows = (await resp.json()).slice(0, 30);
    recentRows.replaceChildren(...rows.map((u) => uploadRow(u, true)));
  }

  async function poll(batchId) {
    const resp = await fetch(`/api/batches/${batchId}`);
    if (!resp.ok) return;
    const b = await resp.json();
    const pct = b.files_total ? Math.round((100 * b.finished) / b.files_total) : 100;
    batchBar.style.width = `${pct}%`;
    const parts = Object.entries(b.counts).map(([k, v]) => `${v} ${STATUS_LABEL[k] || k}`);
    batchSummary.textContent = `${b.finished} of ${b.files_total} finished · ${parts.join(", ")}`;
    batchRows.replaceChildren(...b.uploads.map((u) => uploadRow(u, false)));
    if (!b.complete) {
      setTimeout(() => poll(batchId), 2000);
    } else {
      loadRecent();
    }
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!files.length) return;
    const data = new FormData();
    files.forEach((f) => data.append("files", f, f.name));
    const arrayId = document.getElementById("array-id").value;
    if (arrayId) data.append("array_id", arrayId);
    submit.disabled = true;
    msg.textContent = "Sending files…";
    try {
      const resp = await fetch("/api/uploads", { method: "POST", body: data });
      if (!resp.ok) throw new Error(`${resp.status} ${await resp.text()}`);
      const body = await resp.json();
      msg.textContent = "";
      batchBox.hidden = false;
      setFiles([]);
      input.value = "";
      poll(body.batch_id);
    } catch (err) {
      msg.textContent = `Upload failed: ${err.message}`;
      submit.disabled = false;
    }
  });

  loadRecent();
})();
