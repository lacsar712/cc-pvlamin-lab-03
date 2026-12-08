window.PV = {
  tokenKey: "pvlamin_token",
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Pvlamin-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = .5;
        el.querySelectorAll("input,button,select").forEach(i => i.disabled = true);
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = `<p class="muted">共 ${data.count} 条</p><ul>` +
        data.items.slice(0, 12).map(i => `<li><span class="chip warn">${i.kind}</span> ${i.ref} · ${i.text}</li>`).join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = `<p>${readiness.summary_zh || ""}</p>` + (readiness.checks || []).map(c =>
      `<div class="chip ${c.ok ? "ok" : "warn"}">${c.title}: ${c.ok ? "可继续" : "阻断"}</div> <span class="muted">${c.detail}</span><br/>`
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error((data && data.error) || ("HTTP " + r.status));
      err.status = r.status;
      err.data = data || {};
      throw err;
    }
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set([...prefer, ...Object.keys(rows[0])])] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map(k => `<th>${k}</th>`).join("") + "</tr></thead><tbody>" +
      rows.map(r => "<tr>" + keys.map(k => `<td>${r[k] ?? ""}</td>`).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  }
};
PV.wireChrome();

// ---- pv03 叠片锁：跨页同步示忙/灯态公共件 ----
PV.esc = function (s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
};

PV.lampChip = function (lamp, text) {
  const label = text || ({
    green: "绿·可进入固化",
    amber: "黄·示忙",
    red: "红·对账不符",
    gray: "灰·未开跑",
  }[lamp] || String(lamp || "?"));
  return `<span class="lamp-chip lamp-${PV.esc(lamp || "gray")}">${PV.esc(label)}</span>`;
};

// 抽真空/EL/边框等巡游页顶部的叠片锁同步示忙条（只读总览，数据源与层压批册/固化画布/闸机同源）
PV.stackBusy = async function (elId) {
  const el = document.getElementById(elId);
  if (!el) return;
  try {
    const b = await PV.get("/api/lamstack/locks");
    if (!b || !b.total_batches) {
      el.innerHTML = '<span class="muted">叠片锁：暂无层压批</span>';
      return;
    }
    const parts = [
      PV.lampChip(b.lamp, `叠片锁总灯 ${b.lamp}`),
      `<span class="chip ${b.locked_count ? "warn" : "ok"}">运行锁写 ${b.locked_count}</span>`,
    ];
    if (b.mismatch_count) parts.push(`<span class="chip bad">叠片对账不符 ${b.mismatch_count}</span>`);
    if (b.active_shadow_count) parts.push(`<span class="chip warn">影子意图 ${b.active_shadow_count}</span>`);
    if (b.blocked_count) parts.push(`<span class="chip">锁写挡回 ${b.blocked_count}</span>`);
    parts.push('<a class="stack-link" href="/batches.html#stack-lock-card">层压批叠片锁 →</a>');
    el.innerHTML = `<div class="stack-busy-row">${parts.join("")}</div>`;
  } catch (e) {
    el.innerHTML = `<span class="muted">叠片锁态加载失败：${PV.esc(e.message || e)}</span>`;
  }
};

