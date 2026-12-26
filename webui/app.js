/* Douyin-Fetch 桌面版 — 前端逻辑（无依赖） */
(() => {
  "use strict";

  // ---------------------------------------------------------------- 工具

  const $ = (id) => document.getElementById(id);

  const el = {
    env: $("env"),
    openOut: $("openOut"),
    links: $("links"),
    detect: $("detect"),
    pasteBtn: $("pasteBtn"),
    clearBtn: $("clearBtn"),
    optSkipExisting: $("optSkipExisting"),
    optCover: $("optCover"),
    optAudio: $("optAudio"),
    optGif: $("optGif"),
    optKeepMp4: $("optKeepMp4"),
    optShow: $("optShow"),
    optWidth: $("optWidth"),
    optFps: $("optFps"),
    outDir: $("outDir"),
    cookies: $("cookies"),
    parseBtn: $("parseBtn"),
    startBtn: $("startBtn"),
    jobs: $("jobs"),
    empty: $("empty"),
    clearDone: $("clearDone"),
    toast: $("toast"),
    modal: $("modal"),
    modalTitle: $("modalTitle"),
    modalBody: $("modalBody"),
    modalMeta: $("modalMeta"),
    modalActions: $("modalActions"),
    modalClose: $("modalClose"),
  };

  const LS_OPTS = "dydl.opts.v2";

  const S = {
    seq: 0,
    jobs: new Map(),     // id -> job
    es: null,
    connChip: null,
    loading: new Set(),  // 正在补拉的 job id
    previewJob: null,
  };

  const pollers = new Map(); // job id -> interval（兜底轮询，防 SSE 漏事件）

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [key, val] of Object.entries(attrs)) {
        if (val === null || val === undefined || val === false) continue;
        if (key === "class") node.className = val;
        else if (key === "text") node.textContent = val;
        else if (key === "dataset") Object.assign(node.dataset, val);
        else if (key === "style" && typeof val === "object") Object.assign(node.style, val);
        else if (key.startsWith("on") && typeof val === "function") {
          node.addEventListener(key.slice(2).toLowerCase(), val);
        } else {
          node.setAttribute(key, val === true ? "" : String(val));
        }
      }
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const byteUnits = ["B", "KB", "MB", "GB", "TB"];

  function fmtSize(n) {
    if (!n && n !== 0) return "";
    let v = Number(n);
    if (!isFinite(v) || v <= 0) return "0 B";
    let i = 0;
    while (v >= 1024 && i < byteUnits.length - 1) { v /= 1024; i += 1; }
    return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${byteUnits[i]}`;
  }

  function fmtTime(ts) {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return "";
    const p = (x) => String(x).padStart(2, "0");
    return `${p(d.getHours())}:${p(d.getMinutes())}`;
  }

  function fmtDur(ms) {
    if (!ms) return "";
    const total = Math.round(ms / 1000);
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function fmtCount(n) {
    n = Number(n) || 0;
    if (n >= 100000000) return `${(n / 100000000).toFixed(1)}亿`;
    if (n >= 10000) return `${(n / 10000).toFixed(1)}万`;
    return String(n);
  }

  function shortText(text, max) {
    text = String(text || "");
    return text.length > max ? `${text.slice(0, max - 1)}…` : text;
  }

  // ---------------------------------------------------------------- API

  async function apiJson(url, options) {
    const resp = await fetch(url, options);
    let data = {};
    try { data = await resp.json(); } catch (_) { /* ignore */ }
    if (!resp.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (HTTP ${resp.status})`);
    }
    return data;
  }

  function fileUrl(jobId, relPath, download) {
    let url = `/api/jobs/${jobId}/file?p=${encodeURIComponent(relPath || "")}`;
    if (download) url += "&download=1";
    return url;
  }

  // ---------------------------------------------------------------- Toast

  let toastTimer = 0;

  function toast(msg, isErr) {
    el.toast.textContent = msg;
    el.toast.classList.toggle("err", !!isErr);
    el.toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.remove("show"), 3200);
  }

  // ---------------------------------------------------------------- 选项记忆

  function icon(name) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const use = document.createElementNS(svg.namespaceURI, "use");
    use.setAttribute("href", "#i-" + name);
    svg.setAttribute("class", "icon");
    svg.append(use);
    return svg;
  }

  async function loadOptions() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(LS_OPTS) || "{}") || {}; } catch (_) { saved = {}; }

    try {
      const { settings } = await apiJson("/api/settings");
      if (Object.keys(settings).length) saved = settings;
    } catch (_) { $("saveStatus").textContent = "使用本地缓存"; }
    el.optSkipExisting.checked = saved.skip_existing === true;
    if (typeof saved.cover === "boolean") el.optCover.checked = saved.cover;
    if (typeof saved.audio === "boolean") el.optAudio.checked = saved.audio;
    if (typeof saved.gif === "boolean") el.optGif.checked = saved.gif;
    if (typeof saved.keep_mp4 === "boolean") el.optKeepMp4.checked = saved.keep_mp4;
    if (typeof saved.show === "boolean") el.optShow.checked = saved.show;
    if (saved.width) el.optWidth.value = saved.width;
    if (saved.fps) el.optFps.value = saved.fps;
    if (typeof saved.out === "string") el.outDir.value = saved.out;
    if (typeof saved.cookies === "string") el.cookies.value = saved.cookies;
  }

  function collectOptions() {
    let width = parseInt(el.optWidth.value, 10);
    let fps = parseInt(el.optFps.value, 10);
    if (!isFinite(width)) width = 400;
    if (!isFinite(fps)) fps = 12;
    width = Math.min(1600, Math.max(80, width));
    fps = Math.min(30, Math.max(5, fps));

    const opts = {
      skip_existing: el.optSkipExisting.checked,
      cover: el.optCover.checked,
      audio: el.optAudio.checked,
      gif: el.optGif.checked,
      keep_mp4: el.optKeepMp4.checked,
      show: el.optShow.checked,
      width,
      fps,
      out: el.outDir.value.trim(),
      cookies: el.cookies.value.trim(),
    };

    return opts;
  }

  let timer;
  let writes = Promise.resolve();
  function refreshOptions() {
    for (const input of [el.optWidth, el.optFps, el.optKeepMp4]) input.disabled = !el.optGif.checked;
    for (const input of [el.outDir, el.cookies]) input.title = input.value;
  }

  function flushOptions() {
    clearTimeout(timer);
    timer = null;
    const body = JSON.stringify(collectOptions());
    try { localStorage.setItem(LS_OPTS, body); } catch (_) { /* optional cache */ }
    writes = writes.then(() => apiJson("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true,
    })).then(() => { $("saveStatus").textContent = ""; })
      .catch(() => { $("saveStatus").textContent = "设置未写入磁盘"; });
    return writes;
  }

  function optionsChanged() {
    refreshOptions();
    clearTimeout(timer);
    timer = setTimeout(flushOptions, 250);
  }

  // ---------------------------------------------------------------- 链接识别

  const DETECT_RE = /https?:\/\/[^\s"'<>()（）【】「」《》，。；！？、]+|\b\d{19}\b/g;

  function detectItems() {
    const text = el.links.value;
    const found = new Set();
    for (const match of text.matchAll(DETECT_RE)) {
      let value = match[0];
      if (/^https?:\/\//i.test(value)) {
        if (!/^https?:\/\/([^/]+\.)?(douyin|iesdouyin)\.com(\/|$)/i.test(value)) continue;
        value = value.replace(/[.,;:!?)\]]+$/, "");
      } else {
        // 裸 id：只认以 7 开头的 19 位（抖音的 id 基本都这样）
        if (!/^7\d{18}$/.test(value)) continue;
      }
      found.add(value);
    }
    return [...found];
  }

  function refreshDetect() {
    const count = detectItems().length;
    el.detect.textContent = count ? `识别到 ${count} 条` : "识别到 0 条";
    el.detect.style.opacity = count ? "1" : "0.55";
    el.parseBtn.disabled = el.startBtn.disabled = count === 0 || S.starting;
  }

  // ---------------------------------------------------------------- 任务卡片

  const STATUS_TEXT = {
    queued: "排队中",
    running: "下载中",
    cancelling: "正在取消",
    done: "完成",
    error: "失败",
    cancelled: "已取消",
  };

  function normalizeJob(data) {
    const items = Array.isArray(data.items) ? data.items.slice() : [];
    const itemStates = Array.isArray(data.item_states) && data.item_states.length === items.length
      ? data.item_states.slice()
      : items.map(() => "queued");
    return {
      id: data.id,
      kind: data.kind,
      items,
      item_states: itemStates,
      item_errors: data.item_errors || {},
      status: data.status || "queued",
      created: data.created || 0,
      started: data.started || null,
      finished: data.finished || null,
      out_root: data.out_root || null,
      folder: data.folder || null,
      options: data.options || {},
      results: Array.isArray(data.results) ? data.results.slice() : [],
      error_items: Array.isArray(data.error_items) ? data.error_items.slice() : [],
      logs: Array.isArray(data.logs) ? data.logs.slice() : [],
      progress: data.progress || null,
      ui: null,
    };
  }

  function buildCard(job) {
    const pillText = h("span", { text: STATUS_TEXT[job.status] || job.status });
    const pill = h("span", { class: `pill ${job.status}` }, h("i"), pillText);

    const name = (job.kind === "parse" ? "解析预览" : "下载任务")
      + (job.items.length > 1 ? " · " + job.items.length + " 条链接" : "");

    const cancelBtn = h("button", {
      class: "btn tiny danger", text: "取消",
      onclick: () => cancelJob(job),
    });
    const openBtn = h("button", {
      class: "btn tiny", text: "打开文件夹",
      onclick: () => openJobFolder(job),
    });
    const delBtn = h("button", {
      class: "btn tiny ghost", text: "删除",
      onclick: () => deleteJob(job),
    });

    const allBtn = h("button", {
      class: "btn tiny", text: "全部下载", hidden: true,
      onclick: () => saveParsed(job, {}, allBtn),
    });
    const top = h("div", { class: "job-top" },
      pill,
      h("span", { class: "job-name", text: name, title: job.items.join("\n") }),
      h("span", { class: "job-time", text: fmtTime(job.created) }),
      h("span", { class: "spacer" }),
      allBtn, cancelBtn, openBtn, delBtn,
    );

    const barInner = h("i");
    const bar = h("div", { class: "bar" }, barInner);
    const barText = h("div", { class: "bar-text" });

    const itemsBox = h("div", { class: "items" });
    const rows = job.items.slice(0, 40).map((src, idx) => {
      const row = h("div", { class: "item", dataset: { idx: String(idx) } },
        h("span", { class: "dot" }),
        h("span", { class: "src", text: shortText(src.replace(/^https?:\/\//, ""), 64), title: src }),
        h("span", { class: "msg", text: "等待" }),
      );
      itemsBox.append(row);
      return row;
    });
    if (job.items.length > 40) {
      itemsBox.append(h("div", { class: "item" },
        h("span", { class: "dot" }),
        h("span", { class: "src", text: `…还有 ${job.items.length - 40} 条` })));
    }

    const logLines = h("div", { class: "log" });
    const logBox = h("div", { hidden: true }, logLines);
    const logSum = h("button", {
      class: "btn tiny ghost", text: "日志", "aria-expanded": "false",
      onclick: () => {
        logBox.hidden = !logBox.hidden;
        logSum.setAttribute("aria-expanded", String(!logBox.hidden));
      },
    });
    top.insertBefore(logSum, delBtn);

    const results = h("div", { class: "results" });

    const card = h("article", { class: "job", id: `job-${job.id}` },
      top, bar, barText, itemsBox, logBox, results);

    job.ui = {
      card, pill, pillText, name, time: top.querySelector(".job-time"),
      allBtn, cancelBtn, openBtn, delBtn, bar, barInner, barText,
      itemsBox, rows, logBox, logSum, logLines, results,
    };
    return card;
  }

  function updateStatusUI(job) {
    const ui = job.ui;
    if (!ui) return;
    ui.card.classList.toggle("finished", job.status === "done" && !job.error_items.length);
    ui.pill.className = `pill ${job.status}`;
    const parse = job.kind === "parse";
    ui.allBtn.hidden = !(parse && job.results.length > 1 && ["done", "cancelled"].includes(job.status));
    ui.pillText.textContent = parse && job.status === "running" ? "解析中" : STATUS_TEXT[job.status] || job.status;
    ui.card.classList.toggle("running", job.status === "running");

    const active = job.status === "queued" || job.status === "running";
    ui.cancelBtn.hidden = !(active || job.status === "cancelling");
    ui.cancelBtn.disabled = job.status === "cancelling";
    ui.cancelBtn.textContent = job.status === "cancelling" ? "取消中…" : "取消";
    ui.delBtn.hidden = active || job.status === "cancelling";
    ui.openBtn.hidden = !job.out_root;

    if (job.status === "done") {
      ui.bar.classList.remove("indeterminate");
      ui.barInner.style.width = "100%";
      const ok = job.item_states.filter((s) => s === "ok").length;
      ui.barText.textContent = `全部完成 · ${ok} 条成功${job.error_items.length ? ` · ${job.error_items.length} 条失败` : ""}`;
    } else if (job.status === "error") {
      ui.bar.classList.remove("indeterminate");
      ui.barInner.style.width = "100%";
      ui.barInner.style.background = "linear-gradient(90deg, #ff6b81, #ff9aab)";
      const first = job.error_items[0];
      ui.barText.textContent = first ? shortText(String(first.error || ""), 120) : "任务失败";
      ui.logBox.hidden = false;
      ui.logSum.setAttribute("aria-expanded", "true");
    } else if (job.status === "cancelled") {
      ui.bar.classList.remove("indeterminate");
      ui.barText.textContent = "已取消";
    } else if (job.status === "queued") {
      ui.barText.textContent = "等待开始";
    }
    updateBar(job);
  }

  function updateBar(job) {
    const ui = job.ui;
    if (!ui) return;
    if (job.status !== "running") return;

    const total = job.items.length;
    const prog = job.progress;
    ui.bar.classList.remove("indeterminate");

    if (prog && prog.total > 0 && prog.done >= 0) {
      const pct = Math.min(100, Math.max(0, (prog.done / prog.total) * 100));
      ui.barInner.style.width = `${pct.toFixed(1)}%`;
      const label = prog.label ? `${shortText(prog.label, 40)} · ` : "";
      ui.barText.textContent = `${label}${pct.toFixed(0)}% · ${fmtSize(prog.done)} / ${fmtSize(prog.total)}`;
    } else {
      const idx = prog && typeof prog.index === "number" ? prog.index : 0;
      const label = prog && prog.label ? ` · ${shortText(prog.label, 36)}` : "";
      ui.barText.textContent = `第 ${Math.min(idx + 1, total)}/${total} 条${label}`;
      if (!ui.bar.classList.contains("indeterminate")) {
        ui.bar.classList.add("indeterminate");
        ui.barInner.style.width = "";
      }
    }
  }

  const ITEM_TEXT = {
    queued: "等待",
    running: "处理中…",
    ok: "完成",
    skipped: "已跳过",
    fail: "失败",
    cancelled: "已取消",
  };

  function updateItemRow(job, idx, state, error) {
    const row = job.ui && job.ui.rows[idx];
    if (!row) return;
    row.className = `item ${state}`;
    const msg = row.querySelector(".msg");
    if (state === "fail" && error) {
      msg.textContent = shortText(error, 60);
      msg.title = error;
    } else {
      msg.textContent = ITEM_TEXT[state] || state;
      msg.removeAttribute("title");
    }
  }

  function addLog(job, entry) {
    const ui = job.ui;
    if (!ui) return;
    const line = h("div", { class: `log-line${entry.level === "error" ? " err" : ""}` },
      h("span", { class: "t", text: fmtTime(entry.t) }),
      h("span", { class: "m", text: entry.text }),
    );
    const nearBottom = ui.logLines.scrollTop + ui.logLines.clientHeight >= ui.logLines.scrollHeight - 30;
    ui.logLines.append(line);
    while (ui.logLines.childElementCount > 500) ui.logLines.firstElementChild.remove();
    ui.logSum.title = `日志 · ${ui.logLines.childElementCount} 行`;
    if (nearBottom) ui.logLines.scrollTop = ui.logLines.scrollHeight;
  }

  function resultSubtitle(res) {
    const bits = [];
    if (res.author) bits.push(`@${res.author}`);

    if (res.duration_ms) bits.push(fmtDur(res.duration_ms));
    const size = (res.files || []).reduce((acc, f) => acc + (f.size || 0), 0);
    if (size) bits.push(fmtSize(size));
    const digg = res.statistics && res.statistics.digg_count;
    if (digg) bits.push(`点赞 ${fmtCount(digg)}`);
    return bits.join(" · ");
  }

  async function saveParsed(job, selection, button) {
    button.disabled = true;
    try {
      const data = await apiJson(`/api/jobs/${job.id}/download`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...selection, options: collectOptions() }),
      });
      showHistory(false);
      addJob(data.job);
      toast("已加入下载队列");
    } catch (err) {
      toast(err.message, true);
    } finally {
      button.disabled = false;
    }
  }

  function buildPreviewCard(job, res) {
    const album = res.type === "album";
    const grid = h("div", { class: album ? "preview-grid" : "preview-video" });
    const checks = [];
    const counter = h("span", { class: "counter" });
    const gallery = [];
    const save = h("button", {
      class: "btn primary small", text: album ? "下载所选" : "保存到本地",
      onclick: () => {
        const selection = { aweme_id: res.aweme_id };
        if (album) selection.indices = checks.filter(c => c.checked).map(c => Number(c.value));
        saveParsed(job, selection, save);
      },
    });
    const update = () => {
      const count = checks.filter(c => c.checked).length;
      save.disabled = !count;
      counter.textContent = "已选 " + count + " / " + checks.length;
    };
    for (const item of res.media) {
      const video = item.kind !== "image";
      const proxy = (role, stream) => "/api/proxy?" + new URLSearchParams({
        job_id: job.id, aweme_id: res.aweme_id, role, index: item.index, stream,
      });
      gallery.push([job, null, item.filename, null, { url: proxy("media", video ? "video" : "image"), video }]);
      const thumb = h("button", {
        class: "preview-thumb", title: "预览 " + item.filename,
        onclick: () => showGallery(gallery, item.index - 1),
      }, item.cover_url ? h("img", { loading: "lazy", src: proxy("cover", "image"), alt: item.filename }) : icon("image"),
      video && h("span", {}, icon("play"), album ? "动图" : "播放"));
      const tile = h("div", null, thumb);
      if (album) {
        const check = h("input", { type: "checkbox", checked: true, value: item.index, onchange: update });
        checks.push(check);
        tile.append(h("label", null, check, String(item.index).padStart(2, "0")));
      }
      grid.append(tile);
    }
    const actions = h("div", { class: "btn-row" });
    const tools = h("div", { class: "selection" });
    if (album) {
      tools.append(counter);
      for (const text of ["全选", "反选", "清空选择"]) {
        tools.append(h("button", {
          class: "btn tiny ghost", text,
          onclick: () => {
            checks.forEach(c => { c.checked = text === "反选" ? !c.checked : text === "全选"; });
            update();
          },
        }));
      }
      update();
    }
    if (res.cover_url) {
      const coverBtn = h("button", {
        class: "btn small save-cover", text: "下载封面", title: "只保存 " + res.cover_filename,
        onclick: () => saveParsed(job, { aweme_id: res.aweme_id, cover_only: true }, coverBtn),
      });
      actions.append(coverBtn);
    }
    actions.append(save);
    return h("section", { class: "result preview-card" },
      h("div", { class: "result-head" },
        h("span", { class: "kind", text: album ? "图文" : "视频" }),
        h("strong", { class: "rtitle", text: res.desc || res.title, title: res.desc }),
        h("span", { class: "rsub", text: resultSubtitle(res) }),
        previousBadge(res.aweme_id, res.downloaded_before)),
      grid, h("div", { class: "result-foot" }, tools, actions));
  }

  function buildResultCard(job, res) {
    if (job.kind === "parse") return buildPreviewCard(job, res);
    if (res.skipped) return h("div", { class: "result" },
      h("span", { class: "kind", text: "已跳过" }),
      h("span", { class: "rtitle", text: res.title }), previousBadge(res.aweme_id, res));
    const rel = (res.rel_dir || "").replace(/^\/+|\/+$/g, "");
    const join = (name) => (rel ? `${rel}/${name}` : name);
    const files = Array.isArray(res.files) ? res.files : [];

    const cover = h("div", { class: "cover" });
    if (res.cover) {
      const coverPath = join(res.cover);
      cover.style.backgroundImage = `url("${fileUrl(job.id, coverPath)}")`;
      cover.style.cursor = "zoom-in";
      cover.title = "查看封面";
      const coverName = res.cover_filename || res.cover;
      cover.addEventListener("click", () => openPreview(job, coverPath, coverName));
    } else {
      cover.append(icon(res.type === "album" ? "image" : "play"));
    }

    const gallery = res.type === "album"
      ? files.map(f => [job, join(f.name), f.name, f]) : [];
    const chips = h("div", { class: "chips" });
    const shown = files.slice(0, 6);
    for (const file of shown) {
      const path = join(file.name);
      chips.append(h("button", {
        class: "file-chip",
        text: file.name,
        title: `${file.name} · ${fmtSize(file.size)}`,
        onclick: () => gallery.length ? showGallery(gallery, files.indexOf(file)) : openPreview(job, path, file.name, file),
      }));
    }
    if (files.length > shown.length) {
      chips.append(h("span", { class: "file-chip", text: `+${files.length - shown.length}` }));
    }
    chips.append(h("button", {
      class: "file-chip folder-chip",
      text: "文件夹",
      title: "在资源管理器中显示",
      onclick: () => reveal(job, files[0] ? join(files[0].name) : ""),
    }));

    const subtitle = resultSubtitle(res);
    const body = h("div", { class: "rbody" },
      h("div", { class: "rtitle", text: res.desc || res.title || "(无标题)", title: res.desc || res.title || "" }),
      h("div", { class: "rsub", text: subtitle, title: subtitle }),
      chips,
    );

    return h("div", { class: "result" }, cover, body);
  }

  function addResult(job, res) {
    if (!res) return;
    const dup = job.results.some((r) => r
      && res.aweme_id && r.aweme_id === res.aweme_id
      && (r.folder || "") === (res.folder || ""));
    if (dup) return;
    job.results.push(res);
    if (job.ui) {
      job.ui.results.append(buildResultCard(job, res));
      updateStatusUI(job);
    }
  }

  function renderCard(job, prepend) {
    const card = buildCard(job);
    const ui = job.ui;

    for (let i = 0; i < job.item_states.length; i += 1) {
      const state = job.item_states[i];
      updateItemRow(job, i, state, job.item_errors[i] || job.item_errors[String(i)]);
    }

    for (const entry of job.logs) addLog(job, entry);
    for (const res of job.results) ui.results.append(buildResultCard(job, res));

    updateStatusUI(job);
    updateBar(job);

    if (prepend && el.jobs.firstChild) el.jobs.firstChild.before(card);
    else el.jobs.append(card);

    el.empty.style.display = S.jobs.size ? "none" : "";
    return card;
  }

  function addJob(data, opts = {}) {
    const existing = S.jobs.get(data.id);
    if (existing) {
      // 已有卡片：只把前端还没有的结果补上
      const known = new Set(existing.results.map((r) => r.aweme_id));
      for (const res of data.results || []) {
        if (!known.has(res.aweme_id)) addResult(existing, res);
      }
      watchJob(existing);
      return existing;
    }
    const job = normalizeJob(data);
    S.jobs.set(job.id, job);
    renderCard(job, opts.prepend !== false);
    watchJob(job);
    return job;
  }

  function removeJobCard(job) {
    S.jobs.delete(job.id);
    stopWatch(job.id);
    if (job.ui) job.ui.card.remove();
    el.empty.style.display = S.jobs.size ? "none" : "";
  }

  // ---------------------------------------------------------------- 操作

  async function startJob(parse = true) {
    if (S.starting) return;
    const items = detectItems();
    if (!items.length) {
      toast("先粘一个抖音链接进来", true);
      el.links.focus();
      return;
    }
    const options = collectOptions();

    S.starting = true;
    refreshDetect();
    const button = parse ? el.parseBtn : el.startBtn;
    const oldText = button.textContent;
    button.textContent = "正在创建…";
    try {
      const data = await apiJson(parse ? "/api/parse" : "/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: el.links.value, options }),
      });
      showHistory(false);
      addJob(data.job, { prepend: true });
      el.links.value = "";
      refreshDetect();
      const card = $(`job-${data.job.id}`);
      if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
      toast(`已开始${parse ? "解析" : "下载"} ${data.job.items.length} 条`);
    } catch (err) {
      toast(err.message || "创建任务失败", true);
    } finally {
      S.starting = false;
      button.textContent = oldText;
      refreshDetect();
    }
  }

  async function cancelJob(job) {
    if (job.ui) job.ui.cancelBtn.disabled = true;
    try {
      await apiJson(`/api/jobs/${job.id}/cancel`, { method: "POST" });
      setStatus(job, "cancelling");
    } catch (err) {
      toast(err.message || "取消失败", true);
      if (job.ui) job.ui.cancelBtn.disabled = false;
    }
  }

  async function openJobFolder(job) {
    try {
      const data = await apiJson("/api/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: job.id }),
      });
      if (data.path) toast(`已打开：${data.path}`);
    } catch (err) {
      toast(err.message || "打开文件夹失败", true);
    }
  }

  async function deleteJob(job) {
    try {
      await apiJson(`/api/jobs/${job.id}`, { method: "DELETE" });
      removeJobCard(job);
      toast("已从列表移除（文件还在硬盘上）");
    } catch (err) {
      toast(err.message || "删除失败", true);
    }
  }

  async function reveal(job, relPath) {
    try {
      await apiJson("/api/reveal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: job.id, p: relPath || "" }),
      });
    } catch (err) {
      toast(err.message || "定位失败", true);
    }
  }

  // ---------------------------------------------------------------- 预览

  function mediaKind(name) {
    const ext = String(name || "").split(".").pop().toLowerCase();
    if (["mp4", "mov", "webm", "m4v", "mkv"].includes(ext)) return "video";
    if (["mp3", "m4a", "wav", "aac", "ogg", "flac"].includes(ext)) return "audio";
    return "image";
  }

  let navigate;
  function showGallery(list, index) {
    openPreview(...list[index]);
    if (list.length < 2) return;
    $("prev").hidden = $("next").hidden = false;
    $("position").textContent = (index + 1) + " / " + list.length;
    navigate = step => showGallery(list, (index + step + list.length) % list.length);
  }

  function openPreview(job, relPath, name, file, remote) {
    if (S.previewJob) el.modalBody.querySelector("audio,video")?.pause();
    const url = remote ? remote.url : fileUrl(job.id, relPath);
    const kind = remote ? (remote.video ? "video" : "image") : mediaKind(name);

    let media;
    if (kind === "video") media = h("video", { src: url, controls: true, playsinline: true });
    else if (kind === "audio") media = h("audio", { src: url, controls: true });
    else media = h("img", { src: url, alt: name });

    el.modalTitle.textContent = name;
    el.modalBody.replaceChildren(media);

    const meta = [];
    if (file && file.size) meta.push(fmtSize(file.size));
    if (relPath) meta.push(relPath);
    el.modalMeta.textContent = meta.join(" · ");

    if (remote) el.modalActions.replaceChildren();
    else el.modalActions.replaceChildren(
      h("button", {
        class: "btn small", text: "下载",
        onclick: () => {
          const a = document.createElement("a");
          a.href = fileUrl(job.id, relPath, true);
          a.download = name;
          document.body.append(a);
          a.click();
          a.remove();
        },
      }),
      h("button", {
        class: "btn small ghost", text: "在文件夹中显示",
        onclick: () => reveal(job, relPath),
      }),
    );

    S.previewJob = job;
    el.modal.classList.add("show");
    el.modal.setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
  }

  function closePreview() {
    navigate = null;
    $("prev").hidden = $("next").hidden = true;
    $("position").textContent = "";
    const media = el.modalBody.querySelector("video, audio");
    if (media) {
      try { media.pause(); } catch (_) { /* ignore */ }
      media.removeAttribute("src");
      try { media.load(); } catch (_) { /* ignore */ }
    }
    el.modal.classList.remove("show");
    el.modal.setAttribute("aria-hidden", "true");
    el.modalBody.replaceChildren();
    document.body.style.overflow = "";
    S.previewJob = null;
  }

  // ---------------------------------------------------------------- 事件

  const LIVE = ["queued", "running", "cancelling"];

  function stopWatch(id) {
    const timer = pollers.get(id);
    if (timer) clearInterval(timer);
    pollers.delete(id);
  }

  // SSE 偶尔会把「任务刚创建」时的 status 事件丢掉（卡片还不存在），
  // 所以给未结束的任务加一层轻量轮询兜底，顺便补回漏掉的结果/日志。
  function watchJob(job) {
    if (!job || !S.jobs.has(job.id)) return;
    if (!LIVE.includes(job.status)) {
      stopWatch(job.id);
      return;
    }
    if (pollers.has(job.id)) return;

    const timer = setInterval(async () => {
      if (S.jobs.get(job.id) !== job) {
        stopWatch(job.id);
        return;
      }
      try {
        const data = await apiJson(`/api/jobs/${job.id}`);
        if (S.jobs.get(job.id) !== job) {
          stopWatch(job.id);
          return;
        }
        syncJob(job, data.job || data);
        if (!LIVE.includes(job.status)) stopWatch(job.id);
      } catch (_) {
        /* 下一轮再试 */
      }
    }, 1800);
    pollers.set(job.id, timer);
  }

  function syncJob(job, fresh) {
    if (!job || !fresh) return;
    const final = ["done", "error", "cancelled"];

    if (fresh.status && fresh.status !== job.status
      && !(final.includes(job.status) && !final.includes(fresh.status))) {
      setStatus(job, fresh.status);
    }

    const states = Array.isArray(fresh.item_states) ? fresh.item_states : [];
    for (let i = 0; i < states.length; i += 1) {
      if (states[i] === job.item_states[i]) continue;
      job.item_states[i] = states[i];
      const err = fresh.item_errors
        ? (fresh.item_errors[i] != null ? fresh.item_errors[i] : fresh.item_errors[String(i)])
        : null;
      if (err) job.item_errors[i] = err;
      updateItemRow(job, i, states[i], err || job.item_errors[i]);
    }

    if (fresh.out_root && !job.out_root) {
      job.out_root = fresh.out_root;
      job.folder = fresh.folder || job.folder;
      updateStatusUI(job);
    }

    if (fresh.progress) {
      job.progress = fresh.progress;
      updateBar(job);
    }

    if (Array.isArray(fresh.error_items)) job.error_items = fresh.error_items;

    const logs = Array.isArray(fresh.logs) ? fresh.logs : [];
    if (logs.length > job.logs.length) {
      for (const entry of logs.slice(job.logs.length)) {
        job.logs.push(entry);
        addLog(job, entry);
      }
    }

    for (const res of fresh.results || []) addResult(job, res);

    if (final.includes(job.status)) stopWatch(job.id);
  }

  function setStatus(job, status) {
    if (!status) return;
    job.status = status;
    if (status === "running" && !job.started) job.started = Date.now() / 1000;
    if (["done", "error", "cancelled"].includes(status)) job.finished = Date.now() / 1000;
    updateStatusUI(job);
    if (LIVE.includes(status)) watchJob(job);
    else stopWatch(job.id);
  }

  function handleEvent(ev) {
    if (ev.type === "history_updated") {
      scheduleHistory();
      return;
    }
    const job = S.jobs.get(ev.job);
    if (!job) {
      // 本页没见过的任务（比如别的标签页创建的）：补拉一次
      if (ev.job && !S.loading.has(ev.job)) {
        S.loading.add(ev.job);
        apiJson(`/api/jobs/${ev.job}`)
          .then((data) => addJob(data.job))
          .catch(() => { /* ignore */ })
          .finally(() => S.loading.delete(ev.job));
      }
      return;
    }

    switch (ev.type) {
      case "log":
        job.logs.push({ text: ev.text, level: ev.level, t: ev.t });
        if (job.logs.length > 800) job.logs.splice(0, 200);
        addLog(job, ev);
        break;
      case "status":
        setStatus(job, ev.status);
        break;
      case "item":
        job.item_states[ev.index] = ev.state;
        if (ev.error) job.item_errors[ev.index] = ev.error;
        updateItemRow(job, ev.index, ev.state, ev.error);
        if (job.status === "running") updateBar(job);
        break;
      case "progress":
        job.progress = { index: ev.index, done: ev.done, total: ev.total, label: ev.label };
        updateBar(job);
        break;
      case "result":
        if (ev.result) addResult(job, ev.result);
        break;
      case "job_done":
        setStatus(job, ev.status);
        break;
      case "job_created":
        break;
      default:
        break;
    }
  }

  function setConnChip(ok, text) {
    el.env.title = text;
    el.env.classList.toggle("offline", !ok);
  }

  function connectEvents() {
    if (S.es) {
      S.es.close();
      S.es = null;
    }
    setConnChip(true, "实时连接");
    const es = new EventSource(`/api/events?since=${S.seq}`);
    S.es = es;

    es.onopen = () => setConnChip(true, "实时连接");

    es.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      if (data && typeof data.seq === "number") {
        if (data.seq <= S.seq && data.seq !== 0) return;
        S.seq = Math.max(S.seq, data.seq);
      }
      handleEvent(data);
    };

    es.onerror = () => {
      setConnChip(false, "重连中…");
      if (es.readyState === EventSource.CLOSED) {
        S.es = null;
        setTimeout(() => {
          if (!S.es) connectEvents();
        }, 2000);
      }
    };
  }

  // ---------------------------------------------------------------- 环境

  async function loadEnv() {
    try {
      const { env } = await apiJson("/api/env");
      $("version").textContent = "v" + env.version;
      const browser = /msedge/i.test(env.browser) ? "Edge" : "Chrome";
      for (const [label, value] of [[browser, env.browser], ["FFmpeg", env.ffmpeg],
                                    ["Playwright", env.playwright && (env.playwright_version || "就绪")]]) {
        el.env.append(h("span", { class: value ? "ok" : "warn", text: label,
          title: value || "未检测到 " + label }));
      }
    } catch (_) { el.env.textContent = "环境检测失败"; }
  }

  function setupPickers() {
    const api = window.pywebview?.api;
    for (const [id, input, method] of [
      ["pickOutBtn", el.outDir, "pick_output_dir"],
      ["pickCookiesBtn", el.cookies, "pick_cookies_file"],
    ]) {
      if (typeof api?.[method] !== "function") continue;
      const button = $(id);
      button.hidden = false;
      button.onclick = async () => {
        button.disabled = true;
        try {
          const path = await api[method](input.value.trim());
          if (path) {
            input.value = path;
            refreshOptions();
            flushOptions();
          }
        } catch (err) {
          toast(err.message || "无法打开选择窗口", true);
        } finally {
          button.disabled = false;
        }
      };
    }
  }

  // Local download history
  function historyDate(seconds) {
    const d = new Date(seconds * 1000);
    const two = n => String(n).padStart(2, "0");
    return [d.getFullYear(), two(d.getMonth() + 1), two(d.getDate())].join("-")
      + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }

  function folderButton(row, text) {
    return h("button", {
      class: "btn tiny", text, title: row.folder, disabled: !row.exists_on_disk,
      onclick: async () => {
        try {
          await apiJson("/api/history/" + row.id + "/open", { method: "POST" });
        } catch (err) {
          toast(err.message, true);
          scheduleHistory();
        }
      },
    });
  }

  function previousBadge(aid, row) {
    const badge = h("div", { class: "previous", dataset: { aid }, hidden: !row });
    if (row) badge.append(h("span", {
      class: row.exists_on_disk ? "saved" : "moved",
      text: "已下载过 · " + historyDate(row.updated_at).slice(0, 10),
      title: row.exists_on_disk ? row.folder : "文件已移动",
    }), folderButton(row, "打开已有目录"));
    return badge;
  }

  function historyRow(row) {
    const remove = h("button", {
      class: "btn tiny ghost", text: "移除", title: "只移除记录，保留本地文件",
      onclick: async () => {
        try {
          await apiJson("/api/history/" + row.id, { method: "DELETE" });
          scheduleHistory();
        } catch (err) { toast(err.message, true); }
      },
    });
    return h("div", { class: "history-row" },
      h("div", { class: "history-work", title: row.work_stem },
        h("strong", { text: row.title || row.work_stem }),
        h("span", { text: "@" + row.author + "  ·  " + row.aweme_id })),
      h("span", { class: "kind " + row.type, text: ({video:"视频", album:"图文", cover:"封面"})[row.type] || row.type }),
      h("span", { text: row.file_count }),
      h("time", { text: historyDate(row.updated_at) }),
      h("span", { class: row.exists_on_disk ? "saved" : "moved",
        text: row.exists_on_disk ? "已保存" : "文件已移动" }),
      h("div", { class: "btn-row" }, folderButton(row, "打开目录"), remove));
  }

  let historyTimer, historySeq = 0;
  async function refreshHistory(updateBadges = false) {
    const seq = ++historySeq;
    const query = $("historySearch").value.trim();
    const limit = $("historyPanel").hidden ? 0 : 100;
    try {
      const data = await apiJson("/api/history?" + new URLSearchParams({ q: query, limit }));
      if (seq !== historySeq) return;
      $("historyCount").textContent = data.total;
      $("clearHistory").disabled = !data.total;
      if (limit) {
        const rows = data.items.map(historyRow);
        if (!rows.length) rows.push(h("div", { class: "empty", text: query ? "未找到匹配记录" : "暂无下载记录" }));
        $("historyList").replaceChildren(...rows);
      }
      if (!updateBadges) return;
      const badges = [...document.querySelectorAll(".previous")];
      if (!badges.length) return;
      const { matches } = await apiJson("/api/history/check", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ aweme_ids: badges.map(b => b.dataset.aid) }),
      });
      if (seq === historySeq) for (const badge of badges) {
        const aid = badge.dataset.aid;
        badge.replaceWith(previousBadge(aid, matches[aid]));
      }
    } catch (err) { toast("无法读取历史记录 · " + err.message, true); }
  }

  function scheduleHistory() {
    clearTimeout(historyTimer);
    historyTimer = setTimeout(() => refreshHistory(true), 120);
  }

  function showHistory(active) {
    $("currentTab").setAttribute("aria-pressed", String(!active));
    $("historyTab").setAttribute("aria-pressed", String(active));
    $("currentPanel").hidden = el.clearDone.hidden = active;
    $("historyPanel").hidden = $("historyTools").hidden = !active;
    if (active) refreshHistory();
  }

  function setupHistory() {
    $("currentTab").onclick = () => showHistory(false);
    $("historyTab").onclick = () => showHistory(true);
    $("historySearch").oninput = scheduleHistory;
    $("clearHistory").onclick = async () => {
      if (!confirm("清空全部下载历史？仅移除历史记录，保留磁盘上的所有文件。")) return;
      try {
        await apiJson("/api/history/clear", { method: "POST" });
        $("historySearch").value = "";
        scheduleHistory();
      } catch (err) { toast(err.message, true); }
    };
    refreshHistory();
  }

  async function boot() {
    window.addEventListener("pywebviewready", setupPickers);
    setupPickers();
    setupHistory();
    await loadOptions();
    refreshOptions();
    const panel = document.querySelector(".options-card");
    panel.addEventListener("input", optionsChanged);
    panel.addEventListener("change", () => {
      const opts = collectOptions();
      el.optWidth.value = opts.width;
      el.optFps.value = opts.fps;
      refreshOptions();
      flushOptions();
    });
    window.addEventListener("pagehide", () => { if (timer) flushOptions(); });
    refreshDetect();

    el.links.addEventListener("input", refreshDetect);

    el.parseBtn.addEventListener("click", () => startJob());
    el.startBtn.addEventListener("click", () => startJob(false));
    el.links.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        startJob();
      }
    });

    el.clearBtn.addEventListener("click", () => {
      el.links.value = "";
      refreshDetect();
      el.links.focus();
    });

    el.pasteBtn.addEventListener("click", async () => {
      try {
        const text = await navigator.clipboard.readText();
        if (!text) return toast("剪贴板是空的");
        el.links.value = el.links.value ? `${el.links.value.replace(/\s*$/, "")}\n${text}` : text;
        refreshDetect();
        toast("已从剪贴板粘贴");
      } catch (_) {
        toast("无法读取剪贴板，点一下输入框按 Ctrl+V 吧", true);
        el.links.focus();
      }
    });

    el.openOut.addEventListener("click", async () => {
      await (timer ? flushOptions() : writes);
      apiJson("/api/open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      }).catch((err) => toast(err.message, true));
    });

    el.clearDone.addEventListener("click", async () => {
      try {
        await apiJson("/api/clear", { method: "POST" });
        for (const job of [...S.jobs.values()]) {
          if (!["queued", "running", "cancelling"].includes(job.status)) removeJobCard(job);
        }
        toast("已清理结束的任务");
      } catch (err) {
        toast(err.message || "清理失败", true);
      }
    });

    $("prev").onclick = () => navigate?.(-1);
    $("next").onclick = () => navigate?.(1);
    el.modalClose.addEventListener("click", closePreview);
    el.modal.addEventListener("click", (event) => {
      if (event.target === el.modal) closePreview();
    });
    document.addEventListener("keydown", (event) => {
      if (navigate && ["ArrowLeft", "ArrowRight"].includes(event.key)) {
        event.preventDefault();
        navigate(event.key === "ArrowLeft" ? -1 : 1);
      }
      if (event.key === "Escape") {
        if (el.modal.classList.contains("show")) closePreview();
      }
    });

    // 拖文本进页面
    const card = document.querySelector(".input-card");
    if (card) {
      let depth = 0;
      card.addEventListener("dragenter", (event) => {
        if (!event.dataTransfer || ![...event.dataTransfer.types].includes("text/plain")) return;
        event.preventDefault();
        depth += 1;
        document.body.classList.add("dragging");
      });
      card.addEventListener("dragover", (event) => event.preventDefault());
      card.addEventListener("dragleave", () => {
        depth = Math.max(0, depth - 1);
        if (!depth) document.body.classList.remove("dragging");
      });
      card.addEventListener("drop", (event) => {
        event.preventDefault();
        depth = 0;
        document.body.classList.remove("dragging");
        const text = event.dataTransfer && event.dataTransfer.getData("text/plain");
        if (!text) return;
        el.links.value = el.links.value ? `${el.links.value.replace(/\s*$/, "")}\n${text}` : text;
        refreshDetect();
        toast("已放进链接框");
      });
    }

    // 环境 + 建连
    loadEnv().then(() => {
      apiJson("/api/ping")
        .then((data) => {
          if (typeof data.seq === "number") S.seq = data.seq;
        })
        .catch(() => { /* ignore */ })
        .finally(connectEvents);
    });

    // 已有任务
    try {
      const { jobs } = await apiJson("/api/jobs");
      const sorted = jobs.slice().sort((a, b) => (b.created || 0) - (a.created || 0));
      for (const summary of sorted) {
        try {
          const { job } = await apiJson(`/api/jobs/${summary.id}`);
          addJob(job, { prepend: false });
        } catch (_) {
          addJob(summary, { prepend: false });
        }
      }
    } catch (err) {
      toast(`读取任务列表失败：${err.message}`, true);
    }

    refreshDetect();
  }

  boot();
})();
