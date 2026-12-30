(function () {
  "use strict";

  const TOKEN = window.__APP_TOKEN__ || "";
  const wv = window.chrome && window.chrome.webview;

  const $ = (id) => document.getElementById(id);
  const state = {
    view: "main",
    data: null,
    dirtyFields: false,
    pollTimer: null,
    calTarget: null,
    calYear: new Date().getFullYear(),
    calMonth: new Date().getMonth(),
    pickCallbacks: new Map(),
    pickSeq: 0,
    lastHeight: 0,
  };

  function postHost(msg) {
    if (!wv) return;
    try { wv.postMessage(JSON.stringify(msg)); } catch (_) {}
  }

  async function api(path, body) {
    const opts = {
      method: body === undefined ? "GET" : "POST",
      headers: { "X-Auth-Token": TOKEN },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    return resp.json();
  }

  function hideSurface(el) {
    if (!el) return;
    if (document.activeElement && el.contains(document.activeElement)) {
      try { document.activeElement.blur(); } catch (_) {}
    }
    el.hidden = true;
  }

  function showModal(title, body) {
    $("modal-title").textContent = title || "详情";
    $("modal-body").textContent = body || "";
    $("modal-mask").hidden = false;
  }

  function syncHeight(force) {
    requestAnimationFrame(() => {
      const shell = $("shell");
      const activeView = document.querySelector(".view:not([hidden])");
      if (!shell || !activeView) return;
      const h = Math.ceil(46 + activeView.scrollHeight + 22);
      const clamped = Math.max(280, Math.min(h, 860));
      if (force || Math.abs(clamped - state.lastHeight) > 4) {
        state.lastHeight = clamped;
        postHost({ type: "resize", width: 620, height: clamped, minWidth: 580, minHeight: 280 });
      }
    });
  }

  function switchView(name) {
    state.view = name;
    for (const [id, key] of [["view-main", "main"], ["view-settings", "settings"], ["view-setup", "setup"]]) {
      if (key === name) {
        const el = $(id);
        el.hidden = false;
        el.scrollTop = 0;
      } else {
        hideSurface($(id));
      }
    }
    hideSurface($("calendar-pop"));
    if (name === "settings") loadSettings();
    if (name === "setup") loadSetupRoots();
    syncHeight(true);
  }

  function renderMain(d) {
    state.data = d;
    $("version-badge").textContent = `V${d.version || "0.5.2"}`;
    if (!state.dirtyFields) {
      if (document.activeElement !== $("input-dest")) $("input-dest").value = d.dest || "";
      if (document.activeElement !== $("input-from")) $("input-from").value = d.frm || "";
      if (document.activeElement !== $("input-to")) $("input-to").value = d.to || "";
    }

    const primary = $("btn-primary");
    if (d.busy) {
      primary.disabled = true;
      primary.textContent = d.retrying ? "补导中…" : "导出中…";
    } else if (d.env_ready) {
      primary.disabled = false;
      primary.textContent = "导出";
    } else {
      primary.disabled = false;
      primary.textContent = "初始化本机环境";
    }

    $("prog-wrap").hidden = !d.busy;
    if (d.busy) {
      const p = d.progress || {};
      const bar = $("prog-bar");
      const fill = $("prog-fill");
      const rest = $("prog-rest");
      if (p.indeterminate || !p.max) {
        bar.classList.add("is-indeterminate");
        fill.style.width = "38%";
        rest.style.display = "none";
      } else {
        bar.classList.remove("is-indeterminate");
        const pct = Math.max(0, Math.min(100, Math.round((p.value / p.max) * 100)));
        fill.style.width = `${pct}%`;
        rest.style.display = pct >= 100 ? "none" : "block";
      }
    }

    const stEl = $("state-btn");
    stEl.textContent = d.state_text || "";
    stEl.className = "state-text" + (d.state_level ? ` tone-${d.state_level}` : "");
    $("info-btn").hidden = !d.env_message;
    $("btn-retry").hidden = !(d.hint_visible && d.has_folder && !d.busy);
    $("btn-open").hidden = !d.has_folder;
    $("btn-open-folder").hidden = !d.has_folder;

    $("panel").hidden = !d.panel_visible;
    if (d.panel_visible) {
      const order = ["index", "export", "report", "done"];
      const idx = order.indexOf(d.phase || "");
      document.querySelectorAll(".phase-pill").forEach((el) => {
        const k = el.dataset.phase;
        const ki = order.indexOf(k);
        el.classList.toggle("is-done", d.phase === "done" || (idx >= 0 && ki < idx));
        el.classList.toggle("is-now", d.phase !== "done" && ki === idx);
      });

      const stats = d.stats || {};
      for (const g of ["image", "video", "other"]) {
        const row = stats[g] || { total: 0, ok: 0, failed: 0 };
        $(`kpi-${g}-total`).textContent = String(row.total || 0);
        $(`kpi-${g}-ok`).textContent = String(row.ok || 0);
        const failEl = $(`kpi-${g}-fail`);
        failEl.textContent = String(row.failed || 0);
        failEl.classList.toggle("tone-err", Number(row.failed || 0) > 0);
      }

      const list = d.failed || [];
      let title = `未取到原件 ${d.failed_count || 0}`;
      if (d.pack_failed_count) title += ` · 打包失败 ${d.pack_failed_count}`;
      const ft = $("fail-title");
      ft.textContent = title;
      ft.classList.toggle("tone-err", list.length > 0);

      if (list.length > 0) {
        $("fail-empty").hidden = true;
        const fl = $("fail-list");
        fl.hidden = false;
        fl.innerHTML = "";
        for (const it of list) {
          const div = document.createElement("div");
          div.className = "fail-item";
          const n = document.createElement("span");
          n.className = "fail-item-name";
          n.textContent = it.name || "";
          n.title = it.name || "";
          const r = document.createElement("span");
          r.className = "fail-item-reason";
          r.textContent = it.reason || "";
          r.title = it.reason || "";
          div.appendChild(n);
          div.appendChild(r);
          fl.appendChild(div);
        }
      } else {
        $("fail-list").hidden = true;
        const fe = $("fail-empty");
        fe.hidden = false;
        fe.textContent = d.busy ? "暂无未取到原件" : "全部条目已就绪，无未取到原件";
        fe.classList.toggle("tone-ok", !d.busy);
      }
      $("retry-hint").hidden = !d.hint_visible;
    }

    if (state.view === "main") syncHeight(false);
  }

  async function poll() {
    try {
      const d = await api("/api/state");
      renderMain(d);
    } catch (_) {}
    const delay = state.data && state.data.busy ? 180 : 600;
    state.pollTimer = setTimeout(poll, delay);
  }

  async function loadSettings() {
    const res = await api("/api/settings/status");
    if (!res || !res.ok) return;
    $("mcp-cmd").value = res.command || "";
    $("mcp-fragment").textContent = res.fragment || "";
    const ins = res.inspect || {};
    if (ins.ok) {
      let s = ins.has_wx ? "已配置" : "未配置";
      if (ins.has_wx && !ins.command_matches) s = "已配置（路径与当前程序不一致）";
      $("mcp-inspect").textContent = `${s} · 另有 ${ins.other_count || 0} 个连接器 · ${ins.path || ""}`;
    } else {
      $("mcp-inspect").textContent = `配置文件读取失败：${ins.error || ""}`;
    }
    renderEnvDetails(res.env || {});
    syncHeight(true);
  }

  function renderEnvDetails(env) {
    const set = (id, text, cls) => {
      const el = $(id);
      el.textContent = text;
      el.className = "env-val" + (cls ? ` ${cls}` : "");
    };
    set("env-root", env.account_root || "未找到", env.account_root ? "" : "tone-err");
    set("env-db", env.db_keys ? "已就绪" : "缺失 all_keys.json", env.db_keys ? "tone-ok" : "tone-err");
    set("env-img", env.image_key ? "已就绪" : "缺失 image_aes_key", env.image_key ? "tone-ok" : "tone-err");
    set("env-ready", env.ready ? "就绪" : (env.message || "未就绪"), env.ready ? "tone-ok" : "");
  }

  async function loadSetupRoots() {
    $("setup-msg").textContent = "正在扫描微信账号目录…";
    const res = await api("/api/setup/candidates", {});
    const sel = $("setup-roots");
    sel.innerHTML = "";
    const roots = (res && res.roots) || [];
    for (const r of roots) {
      const opt = document.createElement("option");
      opt.value = r.path || "";
      opt.textContent = r.label || r.path || "";
      sel.appendChild(opt);
    }
    $("setup-msg").textContent = roots.length
      ? `找到 ${roots.length} 个账号目录，请确认后点击「提取数据库密钥」。`
      : "未自动发现微信账号目录，请确认本机微信 4.x 已登录。";
    syncHeight(true);
  }

  function pickFolder(title, initial) {
    if (!wv) return Promise.resolve("");
    const id = `pick-${++state.pickSeq}`;
    return new Promise((resolve) => {
      state.pickCallbacks.set(id, resolve);
      postHost({ type: "pick-folder", id, title, initial });
    });
  }

  if (wv) {
    wv.addEventListener("message", (ev) => {
      let msg = ev.data;
      if (typeof msg === "string") {
        try { msg = JSON.parse(msg); } catch (_) { return; }
      }
      if (msg && msg.type === "pick-folder-result") {
        const cb = state.pickCallbacks.get(msg.id);
        if (cb) {
          state.pickCallbacks.delete(msg.id);
          cb(msg.path || "");
        }
      }
    });
  }

  function renderCalendar() {
    const y = state.calYear;
    const m = state.calMonth;
    $("cal-title").textContent = `${y} 年 ${m + 1} 月`;
    const grid = $("cal-grid");
    grid.innerHTML = "";
    const first = new Date(y, m, 1);
    const startOffset = (first.getDay() + 6) % 7;
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const prevDays = new Date(y, m, 0).getDate();
    const curVal = state.calTarget ? $(state.calTarget).value.trim() : "";

    const cells = [];
    for (let i = startOffset - 1; i >= 0; i--) cells.push({ d: new Date(y, m - 1, prevDays - i), dim: true });
    for (let i = 1; i <= daysInMonth; i++) cells.push({ d: new Date(y, m, i), dim: false });
    while (cells.length % 7 !== 0) cells.push({ d: new Date(y, m + 1, cells.length - startOffset - daysInMonth + 1), dim: true });

    for (const c of cells) {
      const iso = `${c.d.getFullYear()}-${String(c.d.getMonth() + 1).padStart(2, "0")}-${String(c.d.getDate()).padStart(2, "0")}`;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "cal-day" + (c.dim ? " is-dim" : "") + (iso === curVal ? " is-selected" : "");
      b.textContent = String(c.d.getDate());
      b.addEventListener("click", () => {
        if (state.calTarget) {
          $(state.calTarget).value = iso;
          state.dirtyFields = true;
        }
        hideSurface($("calendar-pop"));
      });
      grid.appendChild(b);
    }
  }

  function openCalendar(targetId, anchor) {
    const pop = $("calendar-pop");
    if (!pop.hidden && state.calTarget === targetId) {
      hideSurface(pop);
      return;
    }
    state.calTarget = targetId;
    const val = $(targetId).value.trim();
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(val);
    const base = match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : new Date();
    state.calYear = base.getFullYear();
    state.calMonth = base.getMonth();
    renderCalendar();
    const rect = anchor.getBoundingClientRect();
    pop.style.left = `${Math.max(12, Math.min(window.innerWidth - 260, rect.right - 240))}px`;
    pop.style.top = `${Math.min(window.innerHeight - 250, rect.bottom + 6)}px`;
    pop.hidden = false;
  }

  // 事件绑定
  $("titlebar").addEventListener("mousedown", (e) => {
    if (e.target.closest("button")) return;
    postHost({ type: "drag" });
  });
  $("btn-min").addEventListener("click", () => postHost({ type: "minimize" }));
  $("btn-close").addEventListener("click", () => postHost({ type: "request-close" }));
  $("modal-ok").addEventListener("click", () => { hideSurface($("modal-mask")); });
  $("modal-mask").addEventListener("click", (e) => {
    if (e.target === $("modal-mask")) hideSurface($("modal-mask"));
  });

  $("input-dest").addEventListener("input", () => { state.dirtyFields = true; });
  $("input-from").addEventListener("input", () => { state.dirtyFields = true; });
  $("input-to").addEventListener("input", () => { state.dirtyFields = true; });

  $("btn-browse").addEventListener("click", async () => {
    const p = await pickFolder("选择目标文件夹", $("input-dest").value.trim());
    if (p) {
      $("input-dest").value = p;
      state.dirtyFields = true;
    }
  });

  $("btn-primary").addEventListener("click", async () => {
    if (state.data && !state.data.env_ready) {
      switchView("setup");
      return;
    }
    const res = await api("/api/export", {
      dest: $("input-dest").value.trim(),
      frm: $("input-from").value.trim(),
      to: $("input-to").value.trim(),
    });
    state.dirtyFields = false;
    if (!res.ok) showModal("无法导出", res.error || "导出失败");
    else pollOnce();
  });

  $("btn-retry").addEventListener("click", async () => {
    const res = await api("/api/retry", {});
    if (!res.ok) showModal("无法补导", res.error || "补导失败");
    else pollOnce();
  });
  $("btn-open").addEventListener("click", async () => {
    const res = await api("/api/open-folder", { mode: "gallery" });
    if (res && !res.ok) showModal("无法浏览文件", res.error || "打开失败");
  });
  $("btn-open").addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    api("/api/open-folder", { mode: "explorer" });
  });
  $("btn-open-folder").addEventListener("click", async () => {
    const res = await api("/api/open-folder", { mode: "explorer" });
    if (res && !res.ok) showModal("无法打开文件夹", res.error || "打开失败");
  });
  $("state-btn").addEventListener("click", () => {
    if (state.data && state.data.full_state) showModal("状态详情", state.data.full_state);
  });
  $("info-btn").addEventListener("click", () => {
    if (state.data && state.data.env_message) showModal("环境提示", state.data.env_message);
  });

  $("btn-settings").addEventListener("click", () => switchView("settings"));
  $("btn-settings-back").addEventListener("click", () => switchView("main"));
  $("btn-setup-back").addEventListener("click", () => switchView("main"));

  $("btn-mcp-copy").addEventListener("click", async () => {
    const text = $("mcp-fragment").textContent || "";
    try { await navigator.clipboard.writeText(text); } catch (_) { postHost({ type: "copy-text", text }); }
    $("settings-state").textContent = "已复制配置片段";
    $("settings-state").className = "sub-hint tone-ok";
  });
  $("btn-mcp-write").addEventListener("click", async () => {
    $("btn-mcp-write").disabled = true;
    const res = await api("/api/settings/write-mcp", {});
    $("btn-mcp-write").disabled = false;
    if (res.ok) {
      $("settings-state").textContent = `${res.action || "写入"}成功 · 保留 ${res.preserved_count || 0} 个已有连接器`;
      $("settings-state").className = "sub-hint tone-ok";
      loadSettings();
    } else {
      $("settings-state").textContent = `写入失败：${res.error || ""}`;
      $("settings-state").className = "sub-hint tone-err";
    }
  });
  $("btn-mcp-test").addEventListener("click", async () => {
    $("btn-mcp-test").disabled = true;
    $("settings-state").textContent = "正在测试连接…";
    const res = await api("/api/settings/test-mcp", {});
    $("btn-mcp-test").disabled = false;
    if (res.ok) {
      $("settings-state").textContent = `连接正常 · ${(res.tools || []).length} 个工具 · ${res.elapsed_ms || 0} ms`;
      $("settings-state").className = "sub-hint tone-ok";
    } else {
      $("settings-state").textContent = `连接失败：${res.error || res.message || ""}`;
      $("settings-state").className = "sub-hint tone-err";
    }
  });
  $("btn-env-refresh").addEventListener("click", async () => {
    $("btn-env-refresh").disabled = true;
    const res = await api("/api/settings/refresh-env", {});
    $("btn-env-refresh").disabled = false;
    if (res && res.env) renderEnvDetails(res.env);
    $("settings-state").textContent = "环境检查完成";
    $("settings-state").className = "sub-hint";
  });

  $("btn-setup-scan").addEventListener("click", loadSetupRoots);
  $("btn-setup-db").addEventListener("click", async () => {
    const root = $("setup-roots").value;
    $("btn-setup-db").disabled = true;
    $("setup-msg").textContent = "正在提取数据库密钥…";
    const res = await api("/api/setup/db-keys", { root });
    $("btn-setup-db").disabled = false;
    $("setup-msg").textContent = res.ok ? "数据库密钥提取完成。" : (res.error || "提取失败");
    pollOnce();
  });
  $("btn-setup-img").addEventListener("click", async () => {
    const root = $("setup-roots").value;
    $("btn-setup-img").disabled = true;
    $("setup-msg").textContent = "正在捕获图片密钥，请确保已在微信里打开过收藏图片…";
    const res = await api("/api/setup/image-key", { root });
    $("btn-setup-img").disabled = false;
    $("setup-msg").textContent = res.ok ? "图片密钥捕获完成。" : (res.error || "捕获失败");
    pollOnce();
  });

  document.querySelectorAll(".cal-trigger").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openCalendar(btn.dataset.target, btn);
    });
  });
  $("cal-prev").addEventListener("click", () => {
    state.calMonth -= 1;
    if (state.calMonth < 0) { state.calMonth = 11; state.calYear -= 1; }
    renderCalendar();
  });
  $("cal-next").addEventListener("click", () => {
    state.calMonth += 1;
    if (state.calMonth > 11) { state.calMonth = 0; state.calYear += 1; }
    renderCalendar();
  });
  $("cal-today").addEventListener("click", () => {
    const d = new Date();
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (state.calTarget) { $(state.calTarget).value = iso; state.dirtyFields = true; }
    hideSurface($("calendar-pop"));
  });
  document.addEventListener("click", (e) => {
    const pop = $("calendar-pop");
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest(".cal-trigger")) {
      hideSurface(pop);
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (!$("modal-mask").hidden) hideSurface($("modal-mask"));
      else if (!$("calendar-pop").hidden) hideSurface($("calendar-pop"));
      else if (state.view !== "main") switchView("main");
    }
  });

  async function pollOnce() {
    try { renderMain(await api("/api/state")); } catch (_) {}
  }

  poll();
})();
