/* 光伏层压台 · 固化温区（pv03：固化依赖画布只绑起跑冻结读集合） */
(function () {
  const api = "/api/cures";
  const title = "固化温区";

  async function refresh() {
    const rows = await PV.get(api);
    PV.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await PV.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    PV.stackBusy && PV.stackBusy("cure-stack-strip");
  }

  function shadowTable(c) {
    const rows = c.active_shadows || [];
    if (!rows.length) {
      return `<p class="muted">活跃影子意图 0 条；已归档 ${c.archived_shadow_count || 0} 条（只读，不进固化读轨）</p>`;
    }
    return '<div class="stack-ledger-wrap"><table><thead><tr>' +
      ["影子id", "账册", "冻结基准", "意图层数", "操作人", "理由"].map(k => `<th>${k}</th>`).join("") +
      "</tr></thead><tbody>" + rows.map(s => "<tr>" + [
        s.id, s.ledger_id, s.base_pcs,
        `<b>${s.shadow_pcs}</b>（影子轨，非固化读集合）`,
        PV.esc(s.operator || ""), PV.esc(s.reason || "")
      ].map(v => `<td>${v}</td>`).join("") + "</tr>").join("") +
      "</tbody></table></div>" +
      `<p class="muted">另有已归档影子 ${c.archived_shadow_count || 0} 条，仅进只读归档。</p>`;
  }

  function renderCanvas(c) {
    const el = document.getElementById("cure-canvas-box");
    if (!el || !c) return;
    const readyChip = c.ready
      ? '<span class="chip ok">齐套 · 可进入固化</span>'
      : '<span class="chip bad">不齐套 · 禁止假绿放行</span>';
    const consistChip = c.consistent === true
      ? '<span class="chip ok">主档＝冻结，账实一致</span>'
      : c.consistent === false
        ? '<span class="chip bad">主档≠冻结，活参污染</span>'
        : '<span class="chip">尚无冻结基准</span>';
    el.innerHTML =
      '<div class="stack-busy-row" style="margin-bottom:8px">' +
        PV.lampChip(c.lamp, `${c.code} · ${c.lamp}`) + readyChip + consistChip +
      "</div>" +
      '<div class="stack-detail-grid">' +
        `<div class="stack-kv"><b>引用 / 批次</b>${PV.esc(c.ref || "—")} · ${PV.esc(c.batch_no || "—")} · 态=${PV.esc(c.status || "—")}</div>` +
        `<div class="stack-kv"><b>官方主档叠片（main）</b>${c.official_stack_pcs ?? "—"} 片</div>` +
        `<div class="stack-kv"><b>起跑冻结叠片（freeze）</b>${c.frozen_stack_pcs ?? "—"} 片 · run=${PV.esc(c.run_no || "—")}</div>` +
        `<div class="stack-kv"><b>固化席实际读集合</b><b>${c.cure_read_stack_pcs ?? "—"}</b> 片（来源表 <code class="mono">${PV.esc((c.read_track || {}).table || "lam_stack_freeze")}.${PV.esc((c.read_track || {}).column || "stack_pcs")}</code>）</div>` +
      "</div>" +
      (c.lineage_edge ? `<div class="stack-kv" style="margin-top:8px"><b>冻结血缘边</b><code class="mono">${PV.esc(c.lineage_edge)}</code></div>` : "") +
      (c.lock_reason ? `<div class="stack-kv" style="margin-top:8px"><b>叠片锁写理由</b>${PV.esc(c.lock_reason)}</div>` : "") +
      `<ul class="stack-reasons">${(c.reasons || []).map(r => `<li>${PV.esc(r)}</li>`).join("")}</ul>` +
      '<h4 style="margin:10px 0 4px">旁路影子意图审计（双写两轨，不混入正式读轨）</h4>' + shadowTable(c);
  }

  async function loadCanvas(ref) {
    const q = ref ? "?batch_no=" + encodeURIComponent(ref) : "";
    const c = await PV.get("/api/cures/stack-canvas" + q);
    renderCanvas(c);
    return c;
  }

  function bindCanvas() {
    const reload = () => {
      const ref = (document.getElementById("canvas-ref").value || "").trim() || "LAM-RUN-STACK";
      loadCanvas(ref).catch(e => PV.flash(e, true));
    };
    document.getElementById("btn-canvas-load").onclick = reload;
    document.getElementById("btn-canvas-refresh").onclick = () => {
      reload();
      refresh().catch(() => {});
    };
    document.getElementById("canvas-ref").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); reload(); }
    });
  }

  function bind() {
    PV.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => PV.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await PV.post(api, body);
        PV.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { PV.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await PV.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        PV.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { PV.flash(ex, true); }
    };
    bindCanvas();
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await PV.boot(title);
        await refresh();
        await loadCanvas((document.getElementById("canvas-ref").value || "").trim() || "LAM-RUN-STACK");
      } catch (e) { PV.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
