/* 光伏层压台 · 串焊排版（pv03：叠片策略附页只显起跑冻结层数） */
(function () {
  const api = "/api/strings";
  const title = "串焊排版";

  async function refresh() {
    const rows = await PV.get(api);
    PV.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await PV.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    PV.stackBusy && PV.stackBusy("stack-busy-strip");
  }

  function renderLayout(v) {
    const el = document.getElementById("layout-view-box");
    if (!el || !v) return;
    if (!v.found) {
      el.innerHTML = '<p class="muted">排版 ' + PV.esc(v.layout_no) + " 尚无关联层压批：串焊排版不显示任何层数。</p>";
      return;
    }
    const shadows = (v.shadow_intent_pcs || []).map(x => Number(x));
    el.innerHTML =
      '<div class="stack-detail-grid">' +
        `<div class="stack-kv"><b>排版键 / 关联批</b>${PV.esc(v.layout_no)} · ${PV.esc(v.batch_no || "—")} · 态=${PV.esc(v.status || "—")}</div>` +
        `<div class="stack-kv"><b>附页展示叠片数（正式排版）</b><b style="font-size:18px">${v.display_stack_pcs ?? "—"}</b> 片</div>` +
        `<div class="stack-kv"><b>起跑冻结层数</b>${v.frozen_stack_pcs ?? "—"} 片</div>` +
        `<div class="stack-kv"><b>主档当前值（可能被偷改，不作排版依据）</b>${v.main_stack_pcs ?? "—"} 片</div>` +
      "</div>" +
      `<div class="stack-kv" style="margin-top:8px"><b>官方读轨</b><code class="mono">${PV.esc(v.official_read_track || "—")}</code> · 串焊排版只认冻结快照，不显示虚构新层数</div>` +
      (shadows.length
        ? `<div class="stack-kv" style="margin-top:8px"><span class="chip warn">旁路影子意图 ${shadows.length} 条：${shadows.join(" / ")} 片</span> <span class="muted">仅存账册/影子包（结案后只读归档），不进入本附页展示值</span></div>`
        : '<div class="stack-kv" style="margin-top:8px"><span class="chip ok">无影子改数意图</span></div>') +
      `<p class="muted" style="margin-top:8px">${PV.esc(v.note || "")}</p>`;
  }

  async function loadLayout() {
    const no = (document.getElementById("layout-no").value || "").trim() || "LAYO-LAMRUN";
    const v = await PV.get("/api/lamstack/layout?layout_no=" + encodeURIComponent(no));
    renderLayout(v);
    return v;
  }

  function bindLayout() {
    const reload = () => loadLayout().catch(e => PV.flash(e, true));
    document.getElementById("btn-layout-load").onclick = reload;
    document.getElementById("btn-layout-refresh").onclick = () => { reload(); refresh().catch(() => {}); };
    document.getElementById("layout-no").addEventListener("keydown", (e) => {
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
    bindLayout();
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await PV.boot(title);
        await refresh();
        await loadLayout();
      } catch (e) { PV.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
