/* 光伏层压台 · 层压批（pv03：叠片锁写 + 冻结血缘 + 影子账册） */
(function () {
  const api = "/api/batches";
  const title = "层压批";
  let stackBid = null;

  async function refresh() {
    const rows = await PV.get(api);
    PV.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await PV.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    PV.stackBusy && PV.stackBusy("stack-busy-strip");
  }

  function ledgerTable(d) {
    const rows = d.ledger || [];
    if (!rows.length) return '<p class="muted">暂无账册记录</p>';
    return '<div class="stack-ledger-wrap"><table><thead><tr>' +
      ["id", "channel", "track", "verdict", "from", "to", "operator", "created_at"].map(k => `<th>${k}</th>`).join("") +
      "</tr></thead><tbody>" + rows.map(r => "<tr>" + [
        r.id, PV.esc(r.channel), PV.esc(r.track), PV.esc(r.verdict),
        r.from_pcs ?? "", r.to_pcs ?? "", PV.esc(r.operator || r.actor || ""), PV.esc(r.created_at || "")
      ].map(v => `<td>${v}</td>`).join("") + "</tr>").join("") + "</tbody></table></div>";
  }

  function shadowTable(d) {
    const rows = d.shadows || [];
    if (!rows.length) return '<p class="muted">暂无影子叠片包</p>';
    return '<div class="stack-ledger-wrap"><table><thead><tr>' +
      ["id", "ledger", "base冻结", "shadow意图", "状态", "operator", "archived_at"].map(k => `<th>${k}</th>`).join("") +
      "</tr></thead><tbody>" + rows.map(s => "<tr>" + [
        s.id, s.ledger_id, s.base_pcs, s.shadow_pcs,
        `<span class="chip ${s.status === "archived" ? "ok" : "warn"}">${PV.esc(s.status)}</span>`,
        PV.esc(s.operator || ""), PV.esc(s.archived_at || "")
      ].map(v => `<td>${v}</td>`).join("") + "</tr>").join("") + "</tbody></table></div>";
  }

  function renderStackDetail(d) {
    const el = document.getElementById("stack-detail");
    if (!el || !d || !d.batch) return;
    const c = d.canvas || {};
    const lock = d.lock || {};
    const f = d.freeze;
    el.innerHTML =
      '<div class="stack-detail-grid">' +
        `<div class="stack-kv"><b>批次 / 跑态</b>${PV.esc(d.batch.batch_no)} · ${PV.esc(d.batch.status)}（id=${d.batch.id}）</div>` +
        `<div class="stack-kv"><b>主档叠片计数（主轨）</b>${d.batch.stack_pcs} 片</div>` +
        `<div class="stack-kv"><b>起跑冻结叠片（固化读集合）</b>${f ? f.stack_pcs + " 片 · " + PV.esc(f.run_no) + " · " + PV.esc(f.status) : "未冻结"}</div>` +
        `<div class="stack-kv"><b>齐套/锁灯</b>${PV.lampChip(c.lamp, c.ready ? "可进入固化" : (c.code || c.lamp))}</div>` +
      "</div>" +
      `<div class="stack-kv"><b>锁写理由（写回层压详情）</b>${PV.esc(lock.reason || "—")}</div>` +
      (f ? `<div class="stack-kv" style="margin-top:8px"><b>冻结血缘边（主边计数 ↔ 冻结边同写不动）</b><code class="mono">${PV.esc(f.lineage_edge)}</code></div>` : "") +
      `<ul class="stack-reasons">${(c.reasons || []).map(r => `<li>${PV.esc(r)}</li>`).join("")}</ul>` +
      '<h4 style="margin:10px 0 4px">旁路账册（stack_change_ledger）</h4>' + ledgerTable(d) +
      '<h4 style="margin:10px 0 4px">影子叠片包（stack_shadow_package，双写两轨）</h4>' + shadowTable(d);
  }

  async function loadStackBoard() {
    const b = await PV.get("/api/lamstack/locks");
    const el = document.getElementById("stack-board");
    if (!el) return;
    if (!b.items || !b.items.length) { el.innerHTML = '<p class="muted">暂无层压批</p>'; return; }
    const summary = `<div class="stack-busy-row" style="margin-bottom:8px">` +
      PV.lampChip(b.lamp, `叠片锁总灯：${b.lamp}`) +
      `<span class="chip ${b.locked_count ? "warn" : "ok"}">运行锁写 ${b.locked_count}</span>` +
      `<span class="chip ${b.mismatch_count ? "bad" : "ok"}">对账不符 ${b.mismatch_count}</span>` +
      `<span class="chip warn">活跃影子 ${b.active_shadow_count}</span>` +
      `<span class="chip">已归档 ${b.archived_shadow_count}</span>` +
      `<span class="chip">锁写挡回 ${b.blocked_count}</span>` +
      `<span class="chip">争用回滚 ${b.conflict_count}</span></div>`;
    const rows = b.items.slice().reverse().map(i => `<tr>
      <td>${i.batch_id}</td>
      <td>${PV.esc(i.batch_no)}</td>
      <td>${PV.esc(i.status)}</td>
      <td>${i.main_stack_pcs ?? ""}</td>
      <td>${i.frozen_stack_pcs ?? "—"}</td>
      <td>${i.locked ? '<span class="chip warn">锁写示忙</span>' : '<span class="chip ok">未锁/已结案</span>'}</td>
      <td>${PV.lampChip(i.lamp, i.code)}</td>
      <td class="muted">${PV.esc(i.message || "")}</td>
      <td><button type="button" class="stack-load-btn" data-bid="${i.batch_id}">载入</button></td>
    </tr>`).join("");
    el.innerHTML = summary + '<div class="stack-ledger-wrap"><table><thead><tr>' +
      ["ID", "批号", "状态", "主档叠片", "冻结叠片", "锁态", "灯", "说明", ""].map(k => `<th>${k}</th>`).join("") +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";
    el.querySelectorAll(".stack-load-btn").forEach(btn => {
      btn.onclick = () => loadStackDetail(Number(btn.dataset.bid)).catch(e => PV.flash(e, true));
    });
  }

  async function loadStackDetail(bid) {
    if (!bid) throw new Error("请输入批次ID");
    stackBid = bid;
    const input = document.getElementById("stack-batch-id");
    if (input) input.value = bid;
    const d = await PV.get(`/api/lamstack/batch/${bid}`);
    renderStackDetail(d);
  }

  function flashStackError(ex) {
    const reason = ex && ex.data && ex.data.lock_reason;
    PV.flash(reason ? ("已挡回（" + (ex.data.code || "STACK_LOCKED") + "）：" + reason) : ex, true);
  }

  function bindStack() {
    const refreshAll = async () => {
      await loadStackBoard();
      if (stackBid) await loadStackDetail(stackBid);
      await refresh();
    };
    document.getElementById("btn-stack-refresh").onclick = () => refreshAll().catch(e => PV.flash(e, true));
    document.getElementById("btn-stack-load").onclick = () => {
      const v = Number(document.getElementById("stack-batch-id").value);
      loadStackDetail(v).catch(e => PV.flash(e, true));
    };

    document.getElementById("stack-edit-form").onsubmit = async (e) => {
      e.preventDefault();
      if (!stackBid) { PV.flash("请先在锁看板载入目标层压批", true); return; }
      const fd = new FormData(e.target);
      const body = { stack_pcs: fd.get("stack_pcs"), reason: fd.get("reason") || "" };
      const expected = fd.get("expected_pcs");
      if (expected !== "" && expected != null) body.expected_pcs = expected;
      try {
        await PV.post(`/api/batches/${stackBid}/stack`, body);
        PV.flash("甲路：主档改数已提交（未开跑窗口 CAS 生效）", false);
        e.target.reset();
        await refreshAll();
      } catch (ex) {
        flashStackError(ex);
        await loadStackDetail(stackBid).catch(() => {});
        await loadStackBoard().catch(() => {});
      }
    };

    document.getElementById("stack-intent-form").onsubmit = async (e) => {
      e.preventDefault();
      if (!stackBid) { PV.flash("请先在锁看板载入目标层压批", true); return; }
      const fd = new FormData(e.target);
      const body = { stack_pcs: fd.get("stack_pcs"), reason: fd.get("reason") || "" };
      try {
        await PV.post(`/api/batches/${stackBid}/stack-intent`, body);
        PV.flash("乙路：改数意图已双写旁路账册 + 影子包；主轨叠片不动", false);
        e.target.reset();
        await refreshAll();
      } catch (ex) {
        flashStackError(ex);
        await loadStackDetail(stackBid).catch(() => {});
        await loadStackBoard().catch(() => {});
      }
    };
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
        await loadStackBoard().catch(() => {});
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
    bindStack();
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await PV.boot(title);
        await refresh();
        await loadStackBoard();
      } catch (e) { PV.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
