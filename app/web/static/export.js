"use strict";
/* Save charts as PNG / JPG / PDF. Everything runs in the browser: ECharts renders the
   chart, a header (title, array, time range, metric groups) is drawn above it on a canvas, and the
   small PDF writer below puts one JPEG per A4 landscape page (DCTDecode), so no PDF library is needed.
   window.PMExport.save(format, items, baseName), items: [{chart, title, lines: [string]}];
   format "png" | "jpg" use the first item, "pdf" writes a page per item. */

(() => {
  const SCALE = 2; // pixel ratio of the exported image
  const PAD = 16;
  const TITLE_PX = 16;
  const LINE_PX = 18;
  const JPEG_QUALITY = 0.92;
  const COLORS = { text: "#1f2430", muted: "#6b7484", background: "#ffffff" };
  const FONT = '-apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif';
  // A4 landscape in PDF points, margin around the image.
  const PAGE_W = 842;
  const PAGE_H = 595;
  const MARGIN = 24;
  // PDF pages redraw the chart off-screen at this CSS width, with the height that fills the page.
  const PDF_CHART_W = 1200;

  function fit(ctx, text, width) {
    if (ctx.measureText(text).width <= width) return text;
    let lo = 0;
    let hi = text.length;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (ctx.measureText(text.slice(0, mid) + "…").width <= width) lo = mid;
      else hi = mid - 1;
    }
    return text.slice(0, lo) + "…";
  }

  const loadImage = (url) =>
    new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = reject;
      img.src = url;
    });

  const headHeight = (lines) => PAD + TITLE_PX + 8 + lines.length * LINE_PX;
  const IMAGE_OPTS = { type: "png", pixelRatio: SCALE, backgroundColor: COLORS.background, excludeComponents: ["dataZoom"] };

  // The chart as an image: as shown on screen, or (PDF) redrawn off-screen at a page-shaped size
  // from the same option, so the chart fills the page instead of a thin strip.
  function chartImage(chart, size) {
    if (!size) return chart.getDataURL(IMAGE_OPTS);
    const box = document.createElement("div");
    box.style.cssText = `position:fixed;left:-20000px;top:0;width:${size.w}px;height:${size.h}px`;
    document.body.append(box);
    const copy = echarts.init(box, null, { width: size.w, height: size.h });
    try {
      copy.setOption({ ...chart.getOption(), animation: false });
      return copy.getDataURL(IMAGE_OPTS);
    } finally {
      copy.dispose();
      box.remove();
    }
  }

  // Header + chart on one white canvas. The dataZoom slider is left out of the image.
  async function compose({ chart, title, lines }, pageShaped) {
    let size = null;
    if (pageShaped) {
      const pageAspect = (PAGE_H - 2 * MARGIN) / (PAGE_W - 2 * MARGIN);
      size = { w: PDF_CHART_W, h: Math.round(PDF_CHART_W * pageAspect) - headHeight(lines) };
    }
    const img = await loadImage(chartImage(chart, size));
    const head = headHeight(lines) * SCALE;
    const canvas = document.createElement("canvas");
    canvas.width = img.width;
    canvas.height = head + img.height;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = COLORS.background;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.scale(SCALE, SCALE);
    const width = img.width / SCALE - 2 * PAD;
    ctx.textBaseline = "top";
    ctx.fillStyle = COLORS.text;
    ctx.font = `600 ${TITLE_PX}px ${FONT}`;
    ctx.fillText(fit(ctx, title, width), PAD, PAD);
    ctx.fillStyle = COLORS.muted;
    ctx.font = `13px ${FONT}`;
    lines.forEach((line, i) => ctx.fillText(fit(ctx, line, width), PAD, PAD + TITLE_PX + 8 + i * LINE_PX));
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(img, 0, head);
    return canvas;
  }

  function jpegBytes(canvas) {
    const bin = atob(canvas.toDataURL("image/jpeg", JPEG_QUALITY).split(",")[1]);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  // Minimal PDF 1.4: catalog, page tree, and per page a page object, a content stream and a JPEG
  // image XObject, followed by the cross-reference table. Images are scaled to fit, top-aligned.
  function pdf(canvases) {
    const enc = new TextEncoder();
    const parts = [];
    const offsets = [];
    let size = 0;
    const push = (x) => {
      const bytes = typeof x === "string" ? enc.encode(x) : x;
      parts.push(bytes);
      size += bytes.length;
    };
    const obj = (id, body) => {
      offsets[id] = size;
      push(`${id} 0 obj\n`);
      body();
      push("\nendobj\n");
    };
    push("%PDF-1.4\n%âãÏÓ\n"); // binary marker: bytes above 127
    const pageIds = canvases.map((_, i) => 3 + i * 3);
    obj(1, () => push("<< /Type /Catalog /Pages 2 0 R >>"));
    obj(2, () => push(`<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(" ")}] /Count ${canvases.length} >>`));
    canvases.forEach((c, i) => {
      const id = pageIds[i];
      const k = Math.min((PAGE_W - 2 * MARGIN) / c.width, (PAGE_H - 2 * MARGIN) / c.height);
      const w = c.width * k;
      const h = c.height * k;
      const x = (PAGE_W - w) / 2;
      const y = PAGE_H - MARGIN - h;
      const content = `q ${w.toFixed(2)} 0 0 ${h.toFixed(2)} ${x.toFixed(2)} ${y.toFixed(2)} cm /Im0 Do Q`;
      const jpg = jpegBytes(c);
      obj(id, () =>
        push(
          `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PAGE_W} ${PAGE_H}] ` +
            `/Resources << /XObject << /Im0 ${id + 2} 0 R >> >> /Contents ${id + 1} 0 R >>`,
        ),
      );
      obj(id + 1, () => push(`<< /Length ${content.length} >>\nstream\n${content}\nendstream`));
      obj(id + 2, () => {
        push(
          `<< /Type /XObject /Subtype /Image /Width ${c.width} /Height ${c.height} /ColorSpace /DeviceRGB ` +
            `/BitsPerComponent 8 /Filter /DCTDecode /Length ${jpg.length} >>\nstream\n`,
        );
        push(jpg);
        push("\nendstream");
      });
    });
    const count = 3 + canvases.length * 3;
    const xref = size;
    push(`xref\n0 ${count}\n0000000000 65535 f \n`);
    for (let id = 1; id < count; id++) push(`${String(offsets[id]).padStart(10, "0")} 00000 n \n`);
    push(`trailer\n<< /Size ${count} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`);
    return new Blob(parts, { type: "application/pdf" });
  }

  function download(blob, name) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }

  async function build(format, items) {
    const canvases = [];
    for (const item of format === "pdf" ? items : items.slice(0, 1)) canvases.push(await compose(item, format === "pdf"));
    if (format === "pdf") return pdf(canvases);
    const type = format === "jpg" ? "image/jpeg" : "image/png";
    return new Promise((resolve) => canvases[0].toBlob(resolve, type, JPEG_QUALITY));
  }

  async function save(format, items, baseName) {
    download(await build(format, items), `${baseName}.${format}`);
  }

  window.PMExport = { save, build };
})();
