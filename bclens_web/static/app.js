/* global fetch, AbortController */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const nf = new Intl.NumberFormat("zh-CN");
  const pct = (value, digits = 1) => `${(Number(value || 0) * 100).toFixed(digits)}%`;
  const num = (value, digits = 0) => Number(value || 0).toFixed(digits);
  const signed = (value, digits = 1, suffix = "") => {
    const n = Number(value || 0);
    return `${n > 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`;
  };
  const clamp = (n, min, max) => Math.max(min, Math.min(max, n));

  // 云端出口 IP 会被 B 站 412 风控，BV 抓取与导出只在本机开放。
  const IS_LOCAL = (() => {
    const host = location.hostname;
    return host === "localhost" || host === "127.0.0.1" || host === "::1"
      || host === "[::1]"
      || /^10\./.test(host)
      || /^192\.168\./.test(host)
      || /^172\.(1[6-9]|2\d|3[01])\./.test(host);
  })();

  function toast(message) {
    const node = $("toast");
    if (!node) return;
    node.textContent = message;
    node.classList.add("show");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => node.classList.remove("show"), 3200);
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function setHidden(node, hidden) {
    if (node) node.classList.toggle("hidden", hidden);
  }

  // -----------------------------------------------------------------------
  // 主题：纸白（默认）/ 工业黄
  // -----------------------------------------------------------------------
  const THEME_KEY = "bclens-theme";

  function applyTheme(theme) {
    const value = theme === "industrial" ? "industrial" : "paper";
    document.documentElement.dataset.theme = value;
    document.querySelectorAll(".theme-btn").forEach((button) => {
      const active = button.dataset.themeChoice === value;
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", String(active));
    });
  }

  function initTheme() {
    let saved = "";
    try { saved = localStorage.getItem(THEME_KEY) || ""; } catch (_) { saved = ""; }
    applyTheme(saved);
    document.querySelectorAll(".theme-btn").forEach((button) => {
      button.addEventListener("click", () => {
        const value = button.dataset.themeChoice === "industrial" ? "industrial" : "paper";
        applyTheme(value);
        try { localStorage.setItem(THEME_KEY, value); } catch (_) { /* 隐私模式忽略 */ }
      });
    });
  }

  // -----------------------------------------------------------------------
  // 视图切换
  // -----------------------------------------------------------------------
  function switchView(view) {
    const isAudit = view === "audit";
    const isPrinciple = view === "principle";
    document.querySelectorAll(".mode-btn").forEach((button) => {
      button.classList.toggle("active", button.dataset.view === view);
    });
    setHidden($("auditView"), !isAudit);
    setHidden($("principleView"), !isPrinciple);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  // -----------------------------------------------------------------------
  // 评论区体检
  // -----------------------------------------------------------------------
  const auditState = {
    source: "bv",
    fileText: "",
    fileName: "",
    result: null,
    loading: false,
    exporting: false,
  };

  const BUILTIN_SAMPLE = [
    { rpid: 1, root: 0, parent: 0, uname: "路过的观众", content: "原批差不多得了，米桑给你发多少钱？这也能吹？", ctime: 1792500000, like: 128 },
    { rpid: 2, root: 1, parent: 1, uname: "玩了两年的老登", content: "上来就扣帽子，这游戏确实有问题，但你说得像全世界都收钱一样。", ctime: 1792500600, like: 42 },
    { rpid: 3, root: 1, parent: 1, uname: "米卫兵本兵", content: "笑死，库狗又来团建了，主页破案，懂的都懂。", ctime: 1792501800, like: 67 },
    { rpid: 4, root: 0, parent: 0, uname: "只看不说话", content: "女玩家就别来教人玩游戏了吧，小仙女真的很难沟通。", ctime: 1792560000, like: 31 },
    { rpid: 5, root: 4, parent: 4, uname: "反驳一下", content: "这跟性别有什么关系？你这不就是典型的地图炮吗。", ctime: 1792561200, like: 18 },
    { rpid: 6, root: 0, parent: 0, uname: "吃瓜群众", content: "集美们差不多得了😅，你们这些孝子真是典中典，不会吧不会吧。", ctime: 1792620000, like: 90 },
    { rpid: 7, root: 6, parent: 6, uname: "纯路人", content: "纯路人，理性讨论，某些人别急着扣帽子。", ctime: 1792620600, like: 12 },
    { rpid: 8, root: 0, parent: 0, uname: "河南网友", content: "又开始偷井盖了是吧，地域黑能不能收收味。", ctime: 1792680000, like: 55 },
    { rpid: 9, root: 8, parent: 8, uname: "隔壁老哥", content: "地图炮确实该骂，但你也别一棍子打死所有讨论的人。", ctime: 1792681200, like: 9 },
    { rpid: 10, root: 0, parent: 0, uname: "考研人", content: "985废物这个标签真离谱，学历歧视都这么理直气壮了。", ctime: 1792740000, like: 23 },
    { rpid: 11, root: 0, parent: 0, uname: "饭圈观察员", content: "毒唯又在控评了，对家一有动静就撕番，真的看累了。", ctime: 1792800000, like: 38 },
    { rpid: 12, root: 11, parent: 11, uname: "追星路人", content: "别什么都饭圈饭圈的，我只是觉得这次舞台确实一般。", ctime: 1792801800, like: 7 },
  ];

  function initAudit() {
    document.querySelectorAll(".mode-btn").forEach((button) => {
      button.addEventListener("click", () => switchView(button.dataset.view));
    });

    document.querySelectorAll(".source-tab").forEach((button) => {
      button.addEventListener("click", () => setAuditSource(button.dataset.source));
    });

    $("auditBtn")?.addEventListener("click", startAudit);
    $("exportBtn")?.addEventListener("click", exportAudit);
    $("exportJsonlBtn")?.addEventListener("click", exportBvJsonl);
    $("sampleBtn")?.addEventListener("click", loadBuiltinSample);

    if (!IS_LOCAL) {
      setHidden($("cloudBvNotice"), false);
      setHidden($("exportRow"), true);
    }

    const fileInput = $("jsonlInput");
    fileInput?.addEventListener("change", () => {
      const file = fileInput.files?.[0];
      if (file) readJsonlFile(file);
    });

    const dropzone = $("dropzone");
    if (dropzone) {
      ["dragenter", "dragover"].forEach((eventName) => {
        dropzone.addEventListener(eventName, (event) => {
          event.preventDefault();
          dropzone.classList.add("dragover");
        });
      });
      ["dragleave", "drop"].forEach((eventName) => {
        dropzone.addEventListener(eventName, (event) => {
          event.preventDefault();
          dropzone.classList.remove("dragover");
        });
      });
      dropzone.addEventListener("drop", (event) => {
        const file = event.dataTransfer?.files?.[0];
        if (file) readJsonlFile(file);
      });
    }
  }

  function setAuditSource(source) {
    auditState.source = source === "jsonl" ? "jsonl" : "bv";
    document.querySelectorAll(".source-tab").forEach((button) => {
      const active = button.dataset.source === auditState.source;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    setHidden($("bvPane"), auditState.source !== "bv");
    setHidden($("jsonlPane"), auditState.source !== "jsonl");
  }

  async function readJsonlFile(file) {
    if (file.size > 32 * 1024 * 1024) {
      toast("JSONL 超过 32 MB，请先截取一部分");
      return;
    }
    try {
      auditState.fileText = await file.text();
      auditState.fileName = file.name;
      const lines = auditState.fileText.split(/\r?\n/).filter((line) => line.trim()).length;
      $("fileMeta").textContent = `${file.name} · ${nf.format(lines)} 行 · ${(file.size / 1024).toFixed(1)} KB`;
    } catch (_) {
      toast("文件读取失败");
    }
  }

  function loadBuiltinSample() {
    auditState.fileText = BUILTIN_SAMPLE.map((item) => JSON.stringify(item)).join("\n");
    auditState.fileName = "内置示例.jsonl";
    $("fileMeta").textContent = `内置示例 · ${BUILTIN_SAMPLE.length} 条 · 含楼中楼`;
    setAuditSource("jsonl");
  }

  function auditLoading(message) {
    auditState.loading = true;
    setHidden($("auditEmpty"), true);
    setHidden($("auditResult"), true);
    setHidden($("auditLoading"), false);
    $("auditLoadingText").textContent = message;
    const button = $("auditBtn");
    button.disabled = true;
    button.innerHTML = "<span>体检中…</span><kbd>请稍候</kbd>";
  }

  function auditIdle() {
    auditState.loading = false;
    setHidden($("auditLoading"), true);
    const button = $("auditBtn");
    button.disabled = false;
    button.innerHTML = "<span>开始体检</span><kbd>整片评论区</kbd>";
  }

  function readBvNumber() {
    const raw = ($("bvInput")?.value || "").trim();
    const match = raw.match(/BV[0-9A-Za-z]{10}/);
    return match ? match[0] : "";
  }

  async function exportBvJsonl() {
    if (auditState.exporting) return;
    if (!IS_LOCAL) {
      toast("导出需要在本机运行项目后进行");
      return;
    }
    const bv = readBvNumber();
    if (!bv) {
      toast("请输入有效的 BV 号");
      $("bvInput")?.focus();
      return;
    }
    const pages = Number($("pagesSelect")?.value || 20);
    const includeReplies = Boolean($("includeReplies")?.checked);
    const maxComments = Number($("maxCommentsSelect")?.value || 10000);
    const button = $("exportJsonlBtn");
    const hint = $("exportHint");
    const original = button.textContent;

    auditState.exporting = true;
    button.disabled = true;
    button.textContent = "正在抓取并导出…";
    if (hint) {
      hint.textContent = `正在抓取 ${pages} 页${includeReplies ? "（含楼中楼）" : ""}，20 页大评论区约 2–3 分钟。`;
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 300000);
    try {
      const response = await fetch("/api/export_bv", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bv,
          pages,
          include_replies: includeReplies,
          max_comments: maxComments,
        }),
        signal: controller.signal,
      });
      const rawText = await response.text();
      let data = {};
      try {
        data = rawText ? JSON.parse(rawText) : {};
      } catch (_) {
        data = {};
      }
      if (!response.ok) throw new Error(data.error || "导出失败");
      if (!data.content) throw new Error("没有抓到评论，无法导出");

      const blob = new Blob([data.content], {
        type: "application/x-ndjson;charset=utf-8",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = data.filename || `bclens-${bv}-${pages}p.jsonl`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);

      const note = data.truncated ? "（已达上限）" : "";
      toast(`已导出 ${nf.format(data.count)} 条评论${note}`);
      if (hint) {
        hint.textContent = `已导出 ${nf.format(data.count)} 条`
          + `${data.title ? " · " + data.title : ""}，可在云端 JSONL 页上传。`;
      }
    } catch (error) {
      const message = error.name === "AbortError"
        ? "导出超时，请减少页数或关闭楼中楼。"
        : error.message;
      toast(message || "导出失败");
      if (hint) {
        hint.textContent = "用当前 BV、页数和楼中楼设置导出，生成的文件可直接上传云端。";
      }
    } finally {
      clearTimeout(timer);
      auditState.exporting = false;
      button.disabled = false;
      button.textContent = original;
    }
  }

  async function startAudit() {
    if (auditState.loading) return;
    let payload;
    if (auditState.source === "bv") {
      const bv = readBvNumber();
      if (!bv) {
        toast("请输入有效的 BV 号");
        $("bvInput")?.focus();
        return;
      }
      if (!IS_LOCAL) {
        toast("云端不能直接抓取 B 站评论，请用本地导出的 JSONL 上传");
        $("cloudBvNotice")?.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      payload = {
        mode: "bv",
        bv,
        pages: Number($("pagesSelect")?.value || 1),
        max_comments: Number($("maxCommentsSelect")?.value || 2000),
        include_replies: Boolean($("includeReplies")?.checked),
      };
    } else {
      if (!auditState.fileText.trim()) {
        toast("请先选择 JSONL 文件，或载入内置示例");
        return;
      }
      payload = {
        mode: "jsonl",
        content: auditState.fileText,
        name: auditState.fileName || "上传的 JSONL",
      };
    }

    auditLoading(auditState.source === "bv"
      ? "正在抓取评论并逐条判定，20 页大评论区可能需要 2–3 分钟；超时会先返回已抓到的部分。"
      : "正在逐条判定并聚合情绪、时间线与对立结构。");

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 300000);
    try {
      const response = await fetch("/api/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      const rawText = await response.text();
      let data = {};
      try {
        data = rawText ? JSON.parse(rawText) : {};
      } catch (_) {
        data = {};
      }
      if (!response.ok) {
        let message = data.error;
        if (!message) {
          if (response.status === 504) {
            message = "请求超时：云端网关 60 秒内没有返回结果。请减少页数、关闭楼中楼，或改用 JSONL。";
          } else if (response.status === 502) {
            message = "服务端返回 502：上游抓取失败。BV 模式可能被 B 站风控，请改用 JSONL。";
          } else if (response.status === 413) {
            message = "上传内容过大，请减少评论数量。";
          } else {
            const text = rawText.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
            message = `请求失败（HTTP ${response.status}）${text ? "：" + text.slice(0, 120) : ""}`;
          }
        }
        throw new Error(message);
      }
      auditState.result = data;
      renderAudit(data);
      auditIdle();
      setHidden($("auditResult"), false);
      animateReport();

    } catch (error) {
      auditIdle();
      setHidden($("auditEmpty"), false);
      const message = error.name === "AbortError" ? "请求超时，请减少页数或改用 JSONL。" : error.message;
      toast(message || "体检失败");
    } finally {
      clearTimeout(timer);
    }
  }

  const SHORT_GROUP = {
    gender: "性别", fandom: "饭圈", acg: "二游", region: "地域", edu: "学历",
    general: "通用", other: "其他",
  };
  const shortGroup = (key, fallback) => SHORT_GROUP[key] || fallback || "未识别";
  const shareOf = (metrics, key, fallback) => {
    const value = metrics?.[key];
    return Number.isFinite(Number(value)) ? Number(value) : Number(fallback || 0);
  };

  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function rollNumber(node, duration = 760) {
    if (!node) return;
    const finalText = node.textContent;
    const match = String(finalText).match(/^(\d+(?:\.\d+)?)(.*)$/);
    if (reduceMotion || !match) return;
    const target = Number(match[1]);
    const suffix = match[2];
    const decimals = (match[1].split(".")[1] || "").length;
    const start = performance.now();
    const tick = (now) => {
      const progress = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      node.textContent = `${(target * eased).toFixed(decimals)}${suffix}`;
      if (progress < 1) requestAnimationFrame(tick);
      else node.textContent = finalText;
    };
    node.textContent = `${(0).toFixed(decimals)}${suffix}`;
    requestAnimationFrame(tick);
  }

  function animateReport() {
    [$("kpiNeg"), $("kpiPos"), $("kpiVolume")].forEach((node) => rollNumber(node));
  }

  function buildConclusion(data) {
    const overview = data.overview || {};
    const metrics = overview.metrics || {};
    const emotion = data.emotion || {};
    const opposition = data.opposition || {};
    const neg = shareOf(metrics, "negative_share", emotion.shares?.neg);
    const pos = shareOf(metrics, "positive_share", emotion.shares?.pos);
    const edge = (opposition.edges || [])[0];
    const parts = [];

    if (neg >= 0.4) parts.push(`这片评论区整体偏负面，负面占 ${pct(neg, 0)}。`);
    else if (neg >= 0.25) parts.push(`情绪偏混杂，负面占 ${pct(neg, 0)}，正面占 ${pct(pos, 0)}。`);
    else parts.push(`整体情绪不算负面，负面只占 ${pct(neg, 0)}。`);

    if (edge) {
      parts.push(`最明显的对立是「${shortGroup(edge.from, edge.from_label)}」和「${shortGroup(edge.to, edge.to_label)}」之间，有 ${edge.count} 条不同阵营的回复。`);
    } else if (opposition.labeled_replies) {
      parts.push("能识别的回复大多发生在同一阵营内部，跨阵营对线不多。");
    } else {
      parts.push("样本里能识别阵营的评论较少，对立结构证据有限。");
    }

    if (shareOf(metrics, "irony_ratio", 0) >= 0.15) {
      parts.push(`反讽占 ${pct(metrics.irony_ratio, 0)}，不少负面是“笑着骂”。`);
    }
    if ((emotion.uncertain_count || 0) > 0) {
      parts.push(`其中 ${emotion.uncertain_count} 条证据不足，已在样本里单独标出。`);
    }
    return parts.join("");
  }

  function renderAudit(data) {
    const meta = data.meta || {};
    const overview = data.overview || {};
    const metrics = overview.metrics || {};
    const emotion = data.emotion || {};
    const opposition = data.opposition || {};
    const baseline = data.baseline;
    const title = meta.source === "bilibili" ? `${meta.bvid || "BV"} 评论区` : (meta.name || "上传的评论区");
    $("auditTitle").textContent = title;
    $("auditMeta").textContent = [
      meta.title || "",
      `${nf.format(overview.total || 0)} 条评论`,
      `${nf.format(overview.participants || 0)} 位参与者`,
      `${nf.format(overview.replies || 0)} 条回复`,
      `${nf.format(meta.elapsed_ms || 0)} ms`,
      meta.generated_at || "",
    ].filter(Boolean).join(" · ");

    const neg = shareOf(metrics, "negative_share", emotion.shares?.neg);
    const pos = shareOf(metrics, "positive_share", emotion.shares?.pos);
    $("kpiNeg").textContent = pct(neg, 1);
    $("kpiPos").textContent = pct(pos, 1);
    $("kpiVolume").textContent = nf.format(overview.total || 0);
    $("kpiVolumeDelta").textContent = `${nf.format(overview.participants || 0)} 位参与者 · ${nf.format(emotion.uncertain_count || 0)} 条需复核`;

    const topEdge = (opposition.edges || [])[0];
    if (topEdge) {
      $("kpiOpposition").textContent =
        `${shortGroup(topEdge.from, topEdge.from_label)} ↔ ${shortGroup(topEdge.to, topEdge.to_label)}`;
      $("kpiOppositionNote").textContent =
        `${topEdge.count} 条不同阵营回复 · 跨阵营 ${pct(opposition.cross_ratio, 0)}`;
    } else {
      $("kpiOpposition").textContent = "证据不足";
      $("kpiOppositionNote").textContent = opposition.labeled_replies
        ? "主要是同阵营讨论"
        : "能识别阵营的回复较少";
    }

    renderDelta($("kpiNegDelta"), baseline?.deltas?.negative_share, "pp", "无基线", true, true);
    renderDelta($("kpiPosDelta"), baseline?.deltas?.positive_share, "pp", "无基线", true, false);
    $("auditSummary").textContent = buildConclusion(data);

    renderTimeline(data.timeline || {});
    renderEmotion(emotion);
    renderCircles(data.circles || {});
    renderOpposition(opposition);
    renderIrony(data.irony || {});
    renderBaseline(baseline);
    renderSamples(data.samples || []);
    renderThreads(data.threads || []);
    renderAuditNotes(data);
  }

  function renderDelta(node, value, suffix, emptyText, isRatio = false, invert = false) {
    if (value === undefined || value === null) {
      node.textContent = emptyText;
      node.className = "kpi-delta";
      return;
    }
    const shown = isRatio ? signed(Number(value) * 100, 1, suffix) : signed(value, 1, suffix);
    node.textContent = `较基线 ${shown}`;
    const good = invert ? Number(value) < 0 : Number(value) > 0;
    const bad = invert ? Number(value) > 0 : Number(value) < 0;
    node.className = `kpi-delta ${good ? "good" : bad ? "bad" : ""}`;
  }

  function renderTimeline(timeline) {
    const target = $("timelineChart");
    const meta = $("timelineMeta");
    target.textContent = "";
    const points = timeline.points || [];
    meta.textContent = points.length
      ? `${timeline.start} → ${timeline.end} · ${timeline.granularity === "hour" ? "按小时" : timeline.granularity === "day" ? "按天" : timeline.granularity === "week" ? "按周" : "按月"}`
      : "没有可用的 ctime";
    if (!points.length) {
      target.appendChild(element("div", "timeline-empty", "评论没有时间字段，无法生成时间线。"));
      return;
    }

    const width = 760;
    const height = 248;
    const pad = { left: 38, right: 16, top: 16, bottom: 36 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;
    const maxTotal = Math.max(...points.map((p) => p.total), 1);
    const slot = plotW / points.length;
    const barW = Math.max(3, Math.min(20, slot * 0.62));
    const xAt = (index) => pad.left + slot * index + slot / 2;
    const yPct = (value) => pad.top + plotH - (clamp(value, 0, 100) / 100) * plotH;

    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "情绪时间线");

    [0, 50, 100].forEach((value) => {
      const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
      label.setAttribute("x", String(pad.left - 5));
      label.setAttribute("y", String(yPct(value) + 3));
      label.setAttribute("text-anchor", "end");
      label.setAttribute("class", "timeline-axis-label");
      label.textContent = `${value}%`;
      svg.appendChild(label);
    });

    [
      { x1: pad.left, y1: pad.top, x2: pad.left, y2: pad.top + plotH },
      { x1: pad.left, y1: pad.top + plotH, x2: width - pad.right, y2: pad.top + plotH },
    ].forEach((coords) => {
      const axis = document.createElementNS("http://www.w3.org/2000/svg", "line");
      Object.entries(coords).forEach(([key, value]) => axis.setAttribute(key, String(value)));
      axis.setAttribute("class", "timeline-axis");
      svg.appendChild(axis);
    });

    const negPath = [];
    const ironyPath = [];
    points.forEach((point, index) => {
      const x = xAt(index);
      let baseY = pad.top + plotH;
      const segments = [
        { value: Number(point.pos || 0), cls: "timeline-seg-pos", label: "正面" },
        { value: Number(point.neu || 0), cls: "timeline-seg-neu", label: "中性" },
        { value: Number(point.neg || 0), cls: "timeline-seg-neg", label: "负面" },
      ];
      segments.forEach((segment, segIndex) => {
        const h = (segment.value / maxTotal) * plotH;
        if (h <= 0) return;
        const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        rect.setAttribute("x", String(x - barW / 2));
        rect.setAttribute("y", String(baseY - h));
        rect.setAttribute("width", String(barW));
        rect.setAttribute("height", String(h));
        rect.setAttribute("class", segment.cls);
        rect.style.animationDelay = `${Math.min(520, index * 26 + segIndex * 35)}ms`;
        const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
        title.textContent = `${point.label} · ${segment.label} ${segment.value} 条 · 负面占比 ${pct(point.neg_share, 0)}`;
        rect.appendChild(title);
        svg.appendChild(rect);
        baseY -= h;
      });

      negPath.push(`${index === 0 ? "M" : "L"}${x},${yPct(Number(point.neg_share || 0) * 100)}`);
      ironyPath.push(`${index === 0 ? "M" : "L"}${x},${yPct(Number(point.irony_ratio || 0) * 100)}`);

      const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      dot.setAttribute("cx", String(x));
      dot.setAttribute("cy", String(yPct(Number(point.neg_share || 0) * 100)));
      dot.setAttribute("r", "2.4");
      dot.setAttribute("class", "timeline-dot");
      svg.appendChild(dot);
    });

    const makePath = (d, cls, delay) => {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", d);
      path.setAttribute("class", cls);
      path.setAttribute("pathLength", "1");
      path.style.animationDelay = `${delay}ms`;
      svg.appendChild(path);
    };
    makePath(ironyPath.join(" "), "timeline-line-high", 260);
    makePath(negPath.join(" "), "timeline-line", 180);

    const labelEvery = Math.max(1, Math.ceil(points.length / 7));
    points.forEach((point, index) => {
      if (index % labelEvery !== 0 && index !== points.length - 1) return;
      const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
      text.setAttribute("x", String(xAt(index)));
      text.setAttribute("y", String(height - 10));
      text.setAttribute("text-anchor", "middle");
      text.setAttribute("class", "timeline-axis-label");
      text.textContent = point.label;
      svg.appendChild(text);
    });

    const last = points[points.length - 1];
    const direct = document.createElementNS("http://www.w3.org/2000/svg", "text");
    direct.setAttribute("x", String(width - pad.right));
    direct.setAttribute("y", String(Math.max(pad.top + 8, yPct(Number(last.neg_share || 0) * 100) - 7)));
    direct.setAttribute("text-anchor", "end");
    direct.setAttribute("class", "timeline-direct-label");
    direct.textContent = `负面 ${pct(last.neg_share, 0)}`;
    svg.appendChild(direct);

    target.appendChild(svg);
  }

  function renderEmotion(emotion) {
    const target = $("emotionBody");
    target.textContent = "";
    const shares = emotion.shares || {};
    const counts = emotion.counts || {};
    const labels = emotion.labels || { neg: "负面", neu: "中性", pos: "正面" };
    const colors = { neg: "#111110", neu: "#b9b6aa", pos: "#f0e600" };
    const keys = ["neg", "neu", "pos"];

    const stack = element("div", "emotion-stack");
    keys.forEach((key) => {
      const share = Number(shares[key] || 0);
      const seg = element("div", `emotion-seg emotion-seg-${key}`);
      seg.style.width = `${Math.max(0, share * 100)}%`;
      seg.style.background = colors[key] || "#999";
      seg.title = `${labels[key]} ${nf.format(counts[key] || 0)} 条 · ${pct(share)}`;
      if (share >= 0.08) {
        seg.appendChild(element("span", "emotion-seg-label", `${labels[key]} ${pct(share, 0)}`));
      }
      stack.appendChild(seg);
    });
    target.appendChild(stack);

    const legend = element("div", "emotion-legend");
    keys.forEach((key) => {
      const item = element("span", "emotion-legend-item");
      const dot = element("i", `emotion-dot emotion-dot-${key}`);
      dot.style.background = colors[key] || "#999";
      item.appendChild(dot);
      item.appendChild(element("span", "", `${labels[key]} ${nf.format(counts[key] || 0)} 条`));
      item.appendChild(element("b", "", pct(shares[key])));
      legend.appendChild(item);
    });
    target.appendChild(legend);

    target.appendChild(element(
      "p", "panel-sub",
      `平均情绪值 ${num(emotion.avg_sentiment, 2)} · 平均强度 ${pct(emotion.avg_intensity, 0)} · `
      + `需复核 ${nf.format(emotion.uncertain_count || 0)} 条（${pct(emotion.uncertain_share || 0, 1)}）`,
    ));

    const intensity = emotion.intensity || [];
    if (intensity.length) {
      const box = element("div", "emotion-intensity");
      intensity.forEach((item) => {
        const row = element("div", "emotion-intensity-row");
        row.appendChild(element("span", "emotion-intensity-label", item.label || item.key));
        const track = element("div", "emotion-intensity-track");
        const fill = element("div", "emotion-intensity-fill");
        fill.style.width = `${Math.max(2, Number(item.share || 0) * 100)}%`;
        track.appendChild(fill);
        row.appendChild(track);
        row.appendChild(element("span", "emotion-intensity-value", `${nf.format(item.count || 0)} 条`));
        box.appendChild(row);
      });
      target.appendChild(box);
    }

    const terms = element("div", "circle-terms");
    (emotion.negative_terms || []).slice(0, 8).forEach((term) => {
      const chip = element("span", "circle-term");
      chip.appendChild(document.createTextNode(`${term.term} `));
      chip.appendChild(element("b", "", `×${term.count}`));
      terms.appendChild(chip);
    });
    if (terms.childNodes.length) {
      const title = element("h4", "oppo-title", "负面高频词");
      target.appendChild(title);
      target.appendChild(terms);
    }
  }

  function renderOpposition(opposition) {
    const target = $("oppositionBody");
    const meta = $("oppositionMeta");
    target.textContent = "";
    const nodes = opposition.nodes || [];
    const matrix = opposition.matrix || [];
    const edges = opposition.edges || [];
    const pairs = opposition.term_pairs || [];
    meta.textContent = opposition.labeled_replies
      ? `可识别双方的回复 ${nf.format(opposition.labeled_replies)} 条 · 跨阵营 ${pct(opposition.cross_ratio, 0)} · 同阵营 ${nf.format(opposition.same_group)} 条`
      : "回复双方都能识别阵营时，才计入矩阵";

    if (!nodes.length && !pairs.length) {
      target.appendChild(element("p", "muted", "样本里能识别阵营的评论太少，暂时拼不出稳定的对立结构。"));
      return;
    }

    if (nodes.length) {
      const counts = new Map(matrix.map((edge) => [`${edge.from}|${edge.to}`, Number(edge.count || 0)]));
      const max = Math.max(1, ...matrix.map((edge) => Number(edge.count || 0)));
      const wrap = element("div", "oppo-matrix-wrap");
      const table = element("table", "oppo-matrix");
      const thead = element("thead");
      const headRow = element("tr");
      headRow.appendChild(element("th", "oppo-corner", "回复方 ↓ / 被回复方 →"));
      nodes.forEach((node) => headRow.appendChild(element("th", "", shortGroup(node.key, node.label))));
      thead.appendChild(headRow);
      table.appendChild(thead);

      const tbody = element("tbody");
      nodes.forEach((from) => {
        const row = element("tr");
        row.appendChild(element("th", "oppo-row-head", shortGroup(from.key, from.label)));
        nodes.forEach((to) => {
          const count = counts.get(`${from.key}|${to.key}`) || 0;
          const cell = element("td", from.key === to.key ? "oppo-same" : "", count ? String(count) : "·");
          if (count && from.key !== to.key) {
            const alpha = 0.18 + 0.82 * (count / max);
            cell.classList.add("oppo-cell-hit");
            cell.style.setProperty("--hit-alpha", alpha.toFixed(2));
            cell.style.fontWeight = "700";
          }
          cell.title = `${from.label} → ${to.label}：${count} 条`;
          row.appendChild(cell);
        });
        tbody.appendChild(row);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      const title = element("h4", "oppo-title", "阵营对立表");
      target.appendChild(title);
      target.appendChild(wrap);
    }

    if (edges.length) {
      const max = Math.max(1, ...edges.map((edge) => Number(edge.count || 0)));
      const box = element("div", "oppo-edges");
      edges.slice(0, 6).forEach((edge) => {
        const row = element("div", "oppo-edge");
        row.appendChild(element(
          "span", "oppo-edge-label",
          `${shortGroup(edge.from, edge.from_label)} → ${shortGroup(edge.to, edge.to_label)}`,
        ));
        const track = element("div", "oppo-edge-track");
        const fill = element("div", "oppo-edge-fill");
        fill.style.width = `${Math.max(4, (Number(edge.count || 0) / max) * 100)}%`;
        track.appendChild(fill);
        row.appendChild(track);
        row.appendChild(element("b", "oppo-edge-value", `${edge.count} 条`));
        box.appendChild(row);
      });
      target.appendChild(element("h4", "oppo-title", "对立方向排行"));
      target.appendChild(box);
    } else if (nodes.length) {
      target.appendChild(element("p", "muted", "暂无可识别的跨阵营回复，主要是同阵营讨论。"));
    }

    if (pairs.length) {
      const box = element("div", "oppo-pairs");
      pairs.slice(0, 10).forEach((pair) => {
        const chip = element("span", "oppo-pair");
        chip.appendChild(element("span", "oppo-pair-terms", `${pair.a} ↔ ${pair.b}`));
        chip.appendChild(element("b", "", `×${pair.count}`));
        chip.title = `${pair.group_a_label} × ${pair.group_b_label} · ${pair.scopes?.includes("thread") ? "回复与根评论" : "同条评论"}`;
        box.appendChild(chip);
      });
      target.appendChild(element("h4", "oppo-title", "高频对立词对"));
      target.appendChild(box);
    }
  }

  function renderThreads(threads) {
    const target = $("threadList");
    target.textContent = "";
    if (!threads.length) {
      target.appendChild(element("p", "muted", "没有可聚合的楼层。"));
      return;
    }
    threads.forEach((thread) => {
      const item = element("div", "thread-item");
      item.appendChild(element("span", "thread-rank", `#${thread.rank}`));
      item.appendChild(element("span", "thread-score", String(thread.max_score)));

      const body = element("div", "thread-body");
      body.appendChild(element("p", "thread-text", thread.root_text));
      const meta = element("div", "thread-meta");
      [
        `${thread.total} 条`,
        `${thread.reply_count} 回复`,
        `${thread.participants} 人`,
        `平均 ${thread.avg_score}`,
        `高风险 ${thread.high_count}`,
        `赞 ${nf.format(thread.likes)}`,
      ].forEach((text) => meta.appendChild(element("span", "", text)));
      body.appendChild(meta);

      const terms = element("div", "thread-terms");
      (thread.top_terms || []).slice(0, 4).forEach((term) => {
        terms.appendChild(element("span", "thread-term", `${term.term} ×${term.count}`));
      });
      body.appendChild(terms);
      item.appendChild(body);
      target.appendChild(item);
    });
  }

  function renderCircles(circles) {
    const target = $("circleBars");
    const termsTarget = $("circleTerms");
    target.textContent = "";
    termsTarget.textContent = "";
    const items = (circles.items || []).filter((item) => !["other", "general"].includes(item.key));
    const labeled = circles.labeled_total || 0;
    $("circleMeta").textContent = labeled
      ? `可识别 ${nf.format(labeled)} / ${nf.format(circles.total || 0)} 条 · 覆盖率 ${pct(circles.coverage)}`
      : "样本里没有识别出明确圈层标签";

    if (!items.length) {
      target.appendChild(element("p", "muted", "这份语料里圈层标签很少，可能只是普通表态或情绪对骂。"));
      return;
    }

    const maxShare = Math.max(...items.map((item) => item.share), 0.01);
    items.forEach((item, index) => {
      const row = element("div", index === 0 ? "circle-row circle-row-top" : "circle-row");
      row.appendChild(element("span", "circle-label", item.label));
      const track = element("div", "circle-track");
      const fill = element("div", "circle-fill");
      fill.style.width = `${Math.max(2, (item.share / maxShare) * 100)}%`;
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(element("span", "circle-value", `${pct(item.share)}`));
      target.appendChild(row);
    });

    const top = items[0];
    items.slice(0, 3).forEach((item) => {
      (item.top_terms || []).slice(0, 4).forEach((term) => {
        const chip = element("span", "circle-term");
        chip.appendChild(document.createTextNode(`${item.label} · ${term.term} `));
        chip.appendChild(element("b", "", `×${term.count}`));
        termsTarget.appendChild(chip);
      });
    });
    if (!termsTarget.childNodes.length && top) {
      termsTarget.appendChild(element("span", "muted", "暂无高频词。"));
    }
  }

  function renderIrony(irony) {
    const target = $("ironyBody");
    target.textContent = "";
    const hero = element("div", "irony-hero");
    hero.appendChild(element("span", "irony-num", pct(irony.ratio)));
    hero.appendChild(element("span", "irony-copy", `${nf.format(irony.count || 0)} 条被判为反讽/阴阳怪气`));
    target.appendChild(hero);
    target.appendChild(element(
      "p", "panel-sub",
      `平均反讽概率 ${pct(irony.avg_score)} · 带反讽信号评论 ${pct(irony.signal_comment_ratio)}`,
    ));

    const terms = element("div", "circle-terms");
    (irony.top_terms || []).slice(0, 8).forEach((term) => {
      const chip = element("span", "circle-term");
      chip.appendChild(document.createTextNode(`${term.term} `));
      chip.appendChild(element("b", "", `×${term.count}`));
      terms.appendChild(chip);
    });
    target.appendChild(terms);

    const samples = element("div", "irony-samples");
    (irony.samples || []).forEach((sample) => {
      const box = element("div", "irony-sample", sample.content);
      box.appendChild(element("small", "", `${sample.uname || "匿名"} · 争议 ${sample.score} · 反讽 ${pct(sample.irony)}`));
      samples.appendChild(box);
    });
    target.appendChild(samples);
  }

  function renderBaseline(baseline) {
    const target = $("baselineBody");
    target.textContent = "";
    if (!baseline) {
      target.appendChild(element("p", "muted", "尚未生成历史基线文件。"));
      return;
    }
    const base = baseline.metrics || {};
    const deltas = baseline.deltas || {};
    const current = auditState.result?.overview?.metrics || {};
    const rows = [
      ["负面占比", "negative_share", "percent", true],
      ["正面占比", "positive_share", "percent", false],
      ["平均情绪值", "avg_sentiment", "signed2", null],
      ["反讽占比", "irony_ratio", "percent", true],
      ["跨阵营对立", "cross_group_ratio", "percent", true],
      ["需复核占比", "uncertain_share", "percent", true],
      ["圈层覆盖率", "circle_coverage", "percent", false],
    ];
    const fmt = (value, kind) => {
      if (value === undefined || value === null) return "—";
      return kind === "signed2" ? signed(value, 2) : pct(value);
    };

    const table = element("table", "baseline-table");
    const thead = element("thead");
    const head = element("tr");
    ["指标", "当前", "基线", "差值"].forEach((label) => head.appendChild(element("th", "", label)));
    thead.appendChild(head);
    table.appendChild(thead);

    const tbody = element("tbody");
    rows.forEach(([label, key, kind, invert]) => {
      const tr = element("tr");
      tr.appendChild(element("td", "", label));
      tr.appendChild(element("td", "", fmt(current[key], kind)));
      tr.appendChild(element("td", "", fmt(base[key], kind)));
      const delta = deltas[key];
      let cls = "";
      if (delta !== undefined && delta !== null && invert !== null) {
        const good = invert ? Number(delta) < 0 : Number(delta) > 0;
        const bad = invert ? Number(delta) > 0 : Number(delta) < 0;
        cls = good ? "delta-down" : bad ? "delta-up" : "";
      }
      const deltaText = delta === undefined || delta === null
        ? "—"
        : (kind === "signed2" ? signed(delta, 2) : signed(delta * 100, 1, "pp"));
      tr.appendChild(element("td", cls, deltaText));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    target.appendChild(table);
    target.appendChild(element("p", "baseline-note",
      `基线：${baseline.name} · ${nf.format(baseline.total || 0)} 条 · ${baseline.updated || ""}。差值为当前减基线；不同题材视频的绝对值差异较大，优先看方向。`));
  }

  function renderSamples(samples) {
    const target = $("sampleList");
    target.textContent = "";
    if (!samples.length) {
      target.appendChild(element("p", "muted", "没有可展示的样本。"));
      return;
    }
    samples.forEach((sample) => {
      const card = element("div", "sample-item");
      const head = element("div", "sample-head");
      head.appendChild(element("span", "sample-user", `${sample.uname || "匿名"}${sample.time ? " · " + sample.time : ""}`));

      const meta = element("span", "sample-meta");
      meta.appendChild(element(
        "span", `sample-badge ${sample.sentiment || ""}`,
        `${sample.sentiment_label || "—"} · ${sample.intensity_label || ""}`,
      ));
      if (Number(sample.uncertainty || 0) >= 0.6) {
        meta.appendChild(element("span", "sample-badge warn", "需复核"));
      }
      head.appendChild(meta);
      card.appendChild(head);

      card.appendChild(element("p", "sample-text", sample.content));
      const tags = element("div", "sample-tags");
      (sample.signals || []).forEach((signal) => {
        tags.appendChild(element("span", "thread-term", signal.term));
      });
      card.appendChild(tags);

      const foot = [
        `争议 ${sample.score}`,
        `反讽 ${pct(sample.irony)}`,
        sample.reported ? "含引用" : "",
        `赞 ${nf.format(sample.like || 0)}`,
      ].filter(Boolean).join(" · ");
      card.appendChild(element("div", "sample-foot", foot));
      target.appendChild(card);
    });
  }

  function renderAuditNotes(data) {
    const target = $("auditNotes");
    target.textContent = "";
    const list = element("ul");
    const notes = [
      "情绪按最终立场分为负面/中性/正面；强度取引擎输出，证据不足的评论单独统计为“需复核”。",
      "情绪时间线按评论 ctime 分桶，柱形是三类评论量，折线是负面占比与反讽占比。",
      "对立矩阵只统计双方都能识别圈层的回复：回复方 → 根评论方；同阵营与跨阵营分开计数。",
      "高频词对来自同一条评论内的跨阵营共现，或回复与根评论的跨阵营组合。",
      "圈层只统计性别/婚恋、饭圈、二次元/游戏、地域、学历/职业五类；其他/通用不进入占比分母。",
      "争议分与争议楼降级为辅助参考，主报告优先看情绪分布与对立结构。",
      ...(data.warnings || []),
    ];
    notes.forEach((note) => list.appendChild(element("li", "", note)));
    target.appendChild(list);
  }

  function exportAudit() {
    if (!auditState.result) {
      toast("还没有可导出的体检结果");
      return;
    }
    const blob = new Blob([JSON.stringify(auditState.result, null, 2)], {
      type: "application/json;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const name = auditState.result.meta?.bvid || auditState.result.meta?.name || "评论区体检";
    link.href = url;
    link.download = `bclens-audit-${String(name).replace(/[\\/:*?"<>|]/g, "_")}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  initTheme();
  initAudit();
})();
