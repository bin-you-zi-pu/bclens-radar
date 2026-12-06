/**
 * BCLens 争议雷达 · 内容脚本
 *
 * 流程：
 *   页面加载 -> 注入 MAIN world 桥 -> 读取热门评论 -> 本地评分
 *   -> 右下角轻量提示（冲突程度 / 争议楼 / 标签）
 *   -> 用户点击“一键折叠”后才隐藏争议楼；随时可“一键恢复”。
 *
 * 不自动操作评论区，不上传、不持久化任何评论内容。
 */
(function () {
  "use strict";

  if (window.top !== window.self) return;

  var HOST_ID = "bclens-radar-host";
  var BRIDGE_ID = "bclens-page-bridge";
  var REQ_SOURCE = "bclens-ext";
  var RES_SOURCE = "bclens-page";
  var DISPUTE_MIN = 25;
  var POLL_INTERVAL = 1500;
  var POLL_LIMIT = 40;

  var state = {
    bvid: "",
    shadow: null,
    panel: null,
    els: {},
    lexiconReady: false,
    loading: false,
    analysis: null,
    disputed: [],
    error: "",
    folded: false,
    foldedMap: new Map(),
    pollTimer: null,
    pollTicks: 0,
    bridgeReady: false,
    reqSeq: 0,
    waiters: new Map(),
    minimized: false,
    bootSeq: 0,
  };

  var cssPromise = null;

  // ---------------------------------------------------------------------
  // MAIN world 桥
  // ---------------------------------------------------------------------
  window.addEventListener("message", function (event) {
    if (event.source !== window || event.origin !== location.origin) return;
    var data = event.data;
    if (!data || data.source !== RES_SOURCE) return;

    if (data.type === "ready") {
      state.bridgeReady = true;
      return;
    }

    if (data.reqId && state.waiters.has(data.reqId)) {
      var waiter = state.waiters.get(data.reqId);
      state.waiters.delete(data.reqId);
      clearTimeout(waiter.timer);
      waiter.resolve(data);
    }
  });

  function injectBridge() {
    if (document.getElementById(BRIDGE_ID)) return;
    var script = document.createElement("script");
    script.id = BRIDGE_ID;
    script.src = chrome.runtime.getURL("src/page_bridge.js");
    script.onload = function () { script.remove(); };
    (document.head || document.documentElement).appendChild(script);
  }

  function waitForBridge(timeout) {
    if (state.bridgeReady) return Promise.resolve();
    return new Promise(function (resolve) {
      var started = Date.now();
      var timer = setInterval(function () {
        if (state.bridgeReady || Date.now() - started > (timeout || 3000)) {
          clearInterval(timer);
          resolve();
        }
      }, 80);
    });
  }

  function requestBridge(type, payload, timeout) {
    return new Promise(function (resolve, reject) {
      var reqId = "r" + (++state.reqSeq);
      var timer = setTimeout(function () {
        state.waiters.delete(reqId);
        reject(new Error("请求超时"));
      }, timeout || 12000);

      state.waiters.set(reqId, { resolve: resolve, reject: reject, timer: timer });
      window.postMessage(
        Object.assign({ source: REQ_SOURCE, type: type, reqId: reqId }, payload || {}),
        location.origin
      );
    });
  }

  // ---------------------------------------------------------------------
  // 词库 / 面板
  // ---------------------------------------------------------------------
  function ensureLexicon() {
    if (state.lexiconReady) return Promise.resolve();
    return fetch(chrome.runtime.getURL("data/trigger_lexicon.json"))
      .then(function (res) { return res.json(); })
      .then(function (data) {
        BCLensScoring.init(data);
        state.lexiconReady = true;
      });
  }

  function loadPanelCss() {
    if (!cssPromise) {
      cssPromise = fetch(chrome.runtime.getURL("src/panel.css"))
        .then(function (res) { return res.text(); })
        .catch(function () { return ""; });
    }
    return cssPromise;
  }

  function ensurePanel() {
    if (document.getElementById(HOST_ID)) return Promise.resolve();
    return loadPanelCss().then(function (css) {
      if (document.getElementById(HOST_ID)) return;

      var host = document.createElement("div");
      host.id = HOST_ID;
      host.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:2147483000;";
      var shadow = host.attachShadow({ mode: "open" });

      var style = document.createElement("style");
      style.textContent = css;
      shadow.appendChild(style);

      var panel = document.createElement("div");
      panel.className = "bc-panel";
      panel.innerHTML = [
        '<div class="bc-head">',
        '  <div class="bc-brand"><i></i><span>BCLens 争议雷达</span></div>',
        '  <div class="bc-head-right">',
        '    <span class="bc-pill" data-ref="pill">分析中</span>',
        '    <button type="button" class="bc-icon" data-act="refresh" title="重新分析">刷新</button>',
        '    <button type="button" class="bc-icon" data-act="min" title="收起">−</button>',
        "  </div>",
        "</div>",
        '<div class="bc-body">',
        '  <div class="bc-loading" data-ref="loading"><span class="bc-spinner"></span>正在本地分析评论区…</div>',
        '  <div class="bc-content" data-ref="content" hidden></div>',
        '  <div class="bc-footer">本地计算 · 评论不上传 · 仅提示不自动操作</div>',
        "</div>",
      ].join("");
      shadow.appendChild(panel);

      (document.body || document.documentElement).appendChild(host);

      state.shadow = shadow;
      state.panel = panel;
      state.els = {
        pill: shadow.querySelector('[data-ref="pill"]'),
        loading: shadow.querySelector('[data-ref="loading"]'),
        content: shadow.querySelector('[data-ref="content"]'),
      };
      panel.classList.toggle("collapsed", state.minimized);
      panel.addEventListener("click", onPanelClick);
    });
  }

  function onPanelClick(event) {
    var target = event.target;
    var actionEl = target && target.closest ? target.closest("[data-act]") : null;
    if (!actionEl) return;
    var action = actionEl.getAttribute("data-act");

    if (action === "refresh" || action === "retry") {
      runAnalysis();
      return;
    }
    if (action === "min") {
      state.minimized = !state.minimized;
      state.panel.classList.toggle("collapsed", state.minimized);
      actionEl.textContent = state.minimized ? "+" : "−";
      actionEl.title = state.minimized ? "展开" : "收起";
      return;
    }
    if (action === "fold") {
      startFold();
      return;
    }
    if (action === "restore") {
      restoreAll();
    }
  }

  function setPill(text, color) {
    var pill = state.els.pill;
    if (!pill) return;
    pill.textContent = text;
    if (color) {
      pill.style.color = color;
      pill.style.background = hexToRgba(color, 0.12);
    } else {
      pill.style.color = "";
      pill.style.background = "";
    }
  }

  function hexToRgba(hex, alpha) {
    var value = String(hex || "").replace("#", "");
    if (value.length !== 6) return "rgba(100,116,139," + alpha + ")";
    var r = parseInt(value.slice(0, 2), 16);
    var g = parseInt(value.slice(2, 4), 16);
    var b = parseInt(value.slice(4, 6), 16);
    return "rgba(" + r + "," + g + "," + b + "," + alpha + ")";
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function renderLoading() {
    setPill("分析中", null);
    if (state.els.loading) state.els.loading.hidden = false;
    if (state.els.content) {
      state.els.content.hidden = true;
      state.els.content.replaceChildren();
    }
  }

  function renderError(message) {
    setPill("不可用", "#b91c1c");
    if (state.els.loading) state.els.loading.hidden = true;
    var content = state.els.content;
    if (!content) return;
    content.hidden = false;
    content.replaceChildren();

    content.appendChild(el("div", "bc-error", message || "暂时无法分析这个视频的评论区。"));
    var button = el("button", "bc-btn", "重试");
    button.type = "button";
    button.setAttribute("data-act", "retry");
    button.style.marginTop = "8px";
    content.appendChild(button);
  }

  function renderEmpty(meta) {
    setPill("暂无", null);
    if (state.els.loading) state.els.loading.hidden = true;
    var content = state.els.content;
    if (!content) return;
    content.hidden = false;
    content.replaceChildren();

    content.appendChild(el("div", "bc-empty", "没有读到可分析的评论，评论区可能尚未开放。"));
    var button = el("button", "bc-btn", "重新分析");
    button.type = "button";
    button.setAttribute("data-act", "retry");
    button.style.marginTop = "8px";
    content.appendChild(button);
  }

  function renderPanel() {
    var analysis = state.analysis;
    if (!analysis || analysis.empty) return;

    var level = analysis.level;
    setPill(level.label + " · " + analysis.peakScore, level.color);

    if (state.els.loading) state.els.loading.hidden = true;
    var content = state.els.content;
    if (!content) return;
    content.hidden = false;
    content.replaceChildren();

    var summary = "本地分析 " + analysis.analyzed + " 条热门评论";
    if (analysis.totalInPage && analysis.totalInPage > analysis.analyzed) {
      summary += "（评论区共 " + analysis.totalInPage + " 条）";
    }
    content.appendChild(el("div", "bc-summary", summary));

    var stat = el("div", "bc-stat");
    stat.appendChild(el("span", "bc-stat-item", "高冲突 " + analysis.high));
    stat.appendChild(el("span", "bc-stat-item", "极端 " + analysis.extreme));
    stat.appendChild(el("span", "bc-stat-item", "均分 " + analysis.avgScore));
    content.appendChild(stat);

    // 争议楼：只在确实有争议楼时展示，低风险时保持轻量。
    if (state.disputed.length) {
      content.appendChild(el("div", "bc-section-title", "集中在 " + state.disputed.length + " 栋楼"));

      var list = el("div", "bc-threads");
      state.disputed.slice(0, 3).forEach(function (thread) {
        var row = el("div", "bc-thread");

        var rank = el("span", "bc-rank", String(thread.rank || ""));
        row.appendChild(rank);

        var score = el("span", "bc-tscore", String(thread.maxScore));
        score.style.color = scoreColor(thread.maxScore);
        row.appendChild(score);

        var text = el("span", "bc-ttext", thread.rootText || "（根评论未包含）");
        text.title = thread.rootText || "";
        row.appendChild(text);

        var meta = el("span", "bc-tmeta", thread.replies ? thread.replies + " 回复" : thread.total + " 条");
        row.appendChild(meta);
        list.appendChild(row);
      });
      content.appendChild(list);
    }

    // 标签：只在有争议楼时展示，避免低风险页面被标签噪音打扰。
    var tags = [];
    if (state.disputed.length) {
      analysis.circles.forEach(function (circle) {
        tags.push({ text: circle.label, circle: true });
      });
      analysis.topTags.forEach(function (term) {
        if (!tags.some(function (t) { return t.text === term; })) {
          tags.push({ text: term, circle: false });
        }
      });
    }
    if (tags.length) {
      content.appendChild(el("div", "bc-section-title", "围绕什么标签"));
      var tagBox = el("div", "bc-tags");
      tags.slice(0, 8).forEach(function (tag) {
        tagBox.appendChild(el("span", tag.circle ? "bc-tag circle" : "bc-tag", tag.text));
      });
      content.appendChild(tagBox);
    }

    // 操作区
    var actions = el("div", "bc-actions");
    if (state.disputed.length) {
      var button;
      if (state.folded) {
        button = el("button", "bc-btn restore", "一键恢复（" + state.foldedMap.size + "）");
        button.setAttribute("data-act", "restore");
      } else {
        button = el("button", "bc-btn", "一键折叠争议楼（" + state.disputed.length + "）");
        button.setAttribute("data-act", "fold");
      }
      button.type = "button";
      actions.appendChild(button);
    } else {
      actions.appendChild(el("div", "bc-note", "冲突较低，保持正常浏览即可。"));
    }

    var note = el("div", "bc-note");
    if (state.folded) {
      var pending = Math.max(0, state.disputed.length - state.foldedMap.size);
      if (pending > 0) {
        note.textContent = "已折叠 " + state.foldedMap.size + " 栋；另有 " +
          pending + " 栋会在评论区加载后自动折叠。";
      } else {
        note.textContent = "已折叠 " + state.foldedMap.size + " 栋争议楼，点“一键恢复”原样显示。";
      }
    } else {
      note.textContent = "默认只提示，不会自动修改评论区。";
    }
    actions.appendChild(note);
    content.appendChild(actions);
  }

  function scoreColor(score) {
    if (score >= 70) return "#b91c1c";
    if (score >= 45) return "#dc2626";
    if (score >= 25) return "#d97706";
    return "#0f766e";
  }

  // ---------------------------------------------------------------------
  // 分析
  // ---------------------------------------------------------------------
  function getBvid() {
    var match = location.pathname.match(/\/video\/(BV[0-9A-Za-z]+)/);
    return match ? match[1] : "";
  }

  function normalizeText(text) {
    return String(text || "")
      .replace(/\[[^\]\n]{1,10}\]/g, "")
      .replace(/[\s\u200b-\u200f\u202a-\u202e]+/g, "")
      .replace(/[，。！？、,.!?：:；;（）()【】\[\]“”"'‘’…~～]+/g, "")
      .toLowerCase();
  }

  function makeNeedle(text) {
    var cleaned = normalizeText(text);
    return cleaned.length >= 6 ? cleaned.slice(0, 24) : "";
  }

  function runAnalysis() {
    var bvid = getBvid();
    if (!bvid) return Promise.resolve();

    state.bootSeq += 1;
    var seq = state.bootSeq;
    state.bvid = bvid;
    state.loading = true;
    state.error = "";
    state.analysis = null;
    state.disputed = [];
    state.folded = false;

    stopPolling();
    restoreAllFolds(true);

    return ensurePanel()
      .then(function () {
        renderLoading();
        return ensureLexicon();
      })
      .then(function () {
        injectBridge();
        return waitForBridge(3000);
      })
      .then(function () {
        return requestBridge("fetch-comments", {}, 18000);
      })
      .then(function (response) {
        if (seq !== state.bootSeq || getBvid() !== state.bvid) return;
        var result = response && response.result;
        if (!result || !result.ok) {
          state.loading = false;
          state.error = (result && (result.error || result.message)) || "暂时读不到评论。";
          renderError(state.error);
          return;
        }

        var analysis = BCLensScoring.analyzeComments(result.comments || [], {
          total: result.total || result.fetched || 0,
        });
        if (!analysis || analysis.empty) {
          state.loading = false;
          renderEmpty(result);
          return;
        }

        state.analysis = analysis;
        state.disputed = analysis.disputedThreads
          .filter(function (thread) { return thread.maxScore >= DISPUTE_MIN; })
          .map(function (thread) {
            return Object.assign({}, thread, { needle: makeNeedle(thread.rootText) });
          });
        state.loading = false;
        renderPanel();
      })
      .catch(function (err) {
        if (seq !== state.bootSeq) return;
        state.loading = false;
        state.error = "分析失败：" + (err && err.message ? err.message : String(err));
        renderError(state.error);
      });
  }

  // ---------------------------------------------------------------------
  // 折叠 / 恢复
  // ---------------------------------------------------------------------
  function collectThreadElements() {
    var out = [];
    var seen = new Set();

    function walk(root, depth) {
      if (!root || depth > 15) return;
      var nodes;
      try {
        nodes = root.querySelectorAll("*");
      } catch (err) {
        return;
      }
      for (var i = 0; i < nodes.length; i += 1) {
        var node = nodes[i];
        var isNew = node.tagName === "BILI-COMMENT-THREAD-RENDERER";
        var isOld = node.classList && node.classList.contains("reply-item") &&
          !node.classList.contains("sub-reply-item");
        if ((isNew || isOld) && !seen.has(node)) {
          seen.add(node);
          out.push(node);
        }
        if (node.shadowRoot) walk(node.shadowRoot, depth + 1);
      }
    }

    walk(document, 0);
    return out;
  }

  function readRpid(element) {
    var attrs = ["data-bclens-rpid", "data-rpid", "data-id", "data-root-id", "data-comment-id"];
    for (var i = 0; i < attrs.length; i += 1) {
      var value = element.getAttribute ? element.getAttribute(attrs[i]) : "";
      if (value && /^\d{5,}$/.test(value)) return Number(value);
    }
    try {
      var data = element.data || element.__data;
      var rpid = data && (data.rpid_str || data.rpid);
      if (rpid) return Number(rpid);
    } catch (err) {
      /* 隔离世界里可能读不到页面属性，忽略 */
    }
    return 0;
  }

  function deepNeedle(element) {
    var parts = [];
    function walk(node, depth) {
      if (!node || depth > 20) return;
      if (node.nodeType === 3) {
        parts.push(node.nodeValue || "");
        return;
      }
      if (node.nodeType !== 1 && node.nodeType !== 11) return;
      if (node.nodeType === 1) {
        // 组件的 shadow DOM 里有 <style>，必须跳过，否则正文会被样式文本淹没。
        var tag = node.tagName;
        if (tag === "STYLE" || tag === "SCRIPT" || tag === "LINK" || tag === "NOSCRIPT") return;
      }
      if (node.shadowRoot) walk(node.shadowRoot, depth + 1);
      var children = node.childNodes;
      if (!children) return;
      for (var i = 0; i < children.length; i += 1) walk(children[i], depth + 1);
    }
    walk(element, 0);
    return normalizeText(parts.join("")).slice(0, 8000);
  }

  function matchThread(element) {
    var rpid = readRpid(element);
    if (rpid) {
      for (var i = 0; i < state.disputed.length; i += 1) {
        if (state.disputed[i].rootId === rpid) return state.disputed[i];
      }
    }
    var text = deepNeedle(element);
    if (!text) return null;
    for (var j = 0; j < state.disputed.length; j += 1) {
      var needle = state.disputed[j].needle;
      if (needle && text.indexOf(needle) >= 0) return state.disputed[j];
    }
    return null;
  }

  function hideThread(element, thread) {
    if (element.getAttribute("data-bclens-folded") === "1") return;

    element.setAttribute("data-bclens-prev-display", element.style.display || "");
    element.setAttribute("data-bclens-folded", "1");
    element.style.display = "none";

    var placeholder = document.createElement("div");
    placeholder.setAttribute("data-bclens-placeholder", "1");
    placeholder.style.cssText = [
      "margin:10px 0",
      "padding:9px 12px",
      "border:1px dashed #f0b429",
      "border-radius:8px",
      "background:#fff8e6",
      "color:#8a5a00",
      "font-size:12px",
      "line-height:1.5",
      "display:flex",
      "align-items:center",
      "justify-content:space-between",
      "gap:10px",
      "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif",
    ].join(";");

    var label = document.createElement("span");
    label.textContent = "BCLens 已折叠一栋争议楼 · 风险 " + thread.maxScore +
      " 分 · " + thread.total + " 条评论";
    placeholder.appendChild(label);

    var button = document.createElement("button");
    button.type = "button";
    button.textContent = "展开这栋";
    button.style.cssText = [
      "flex:none",
      "border:1px solid #f0b429",
      "background:#fff",
      "color:#8a5a00",
      "border-radius:6px",
      "padding:2px 8px",
      "font-size:12px",
      "cursor:pointer",
    ].join(";");
    button.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      unfoldElement(element);
    });
    placeholder.appendChild(button);

    var parent = element.parentNode;
    if (parent) parent.insertBefore(placeholder, element);
    state.foldedMap.set(element, { placeholder: placeholder, thread: thread });
  }

  function unfoldElement(element, silent) {
    var record = state.foldedMap.get(element);
    if (!record) return;
    var previous = element.getAttribute("data-bclens-prev-display") || "";
    element.style.display = previous;
    element.removeAttribute("data-bclens-prev-display");
    element.removeAttribute("data-bclens-folded");
    if (record.placeholder && record.placeholder.parentNode) {
      record.placeholder.parentNode.removeChild(record.placeholder);
    }
    state.foldedMap.delete(element);
    if (!silent) renderPanel();
  }

  function restoreAllFolds(silent) {
    Array.from(state.foldedMap.keys()).forEach(function (element) {
      unfoldElement(element, true);
    });
    if (!silent) renderPanel();
  }

  function applyFold() {
    if (!state.folded) return;
    var elements = collectThreadElements();
    for (var i = 0; i < elements.length; i += 1) {
      var element = elements[i];
      if (element.getAttribute("data-bclens-folded") === "1") {
        // 防止页面重新渲染时把 display 改回来。
        element.style.display = "none";
        var record = state.foldedMap.get(element);
        if (record && record.placeholder && !record.placeholder.isConnected && element.parentNode) {
          element.parentNode.insertBefore(record.placeholder, element);
        }
        continue;
      }
      var thread = matchThread(element);
      if (thread) hideThread(element, thread);
    }
    if (state.foldedMap.size >= state.disputed.length) stopPolling();
  }

  function startFold() {
    if (!state.disputed.length) return;
    state.folded = true;
    state.pollTicks = 0;

    requestBridge("tag-threads", {}, 5000)
      .catch(function () { return null; })
      .then(function () {
        if (!state.folded) return;
        applyFold();
        renderPanel();
      });

    applyFold();
    startPolling();
    renderPanel();

    if (state.foldedMap.size === 0) {
      var anchor = document.querySelector("#commentapp") || document.querySelector("bili-comments");
      if (anchor && anchor.scrollIntoView) {
        try {
          anchor.scrollIntoView({ behavior: "smooth", block: "center" });
        } catch (err) {
          anchor.scrollIntoView();
        }
      }
    }
  }

  function restoreAll() {
    state.folded = false;
    stopPolling();
    restoreAllFolds(true);
    renderPanel();
  }

  function startPolling() {
    stopPolling();
    state.pollTimer = setInterval(function () {
      if (!state.folded) {
        stopPolling();
        return;
      }
      state.pollTicks += 1;
      if (state.pollTicks > POLL_LIMIT) {
        stopPolling();
        return;
      }

      requestBridge("tag-threads", {}, 5000)
        .catch(function () { return null; })
        .then(function () {
          if (!state.folded) return;
          applyFold();
          renderPanel();
        });
    }, POLL_INTERVAL);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  // ---------------------------------------------------------------------
  // SPA 适配 / 启动
  // ---------------------------------------------------------------------
  function teardown() {
    state.bootSeq += 1;
    stopPolling();
    restoreAllFolds(true);
    state.folded = false;
    state.analysis = null;
    state.disputed = [];
    var host = document.getElementById(HOST_ID);
    if (host && host.parentNode) host.parentNode.removeChild(host);
    state.shadow = null;
    state.panel = null;
    state.els = {};
  }

  function watchUrl() {
    setInterval(function () {
      var bvid = getBvid();
      if (bvid && bvid !== state.bvid) {
        state.bvid = bvid;
        runAnalysis();
      } else if (!bvid && state.bvid) {
        state.bvid = "";
        teardown();
      }
    }, 1000);
  }

  function boot() {
    injectBridge();
    var bvid = getBvid();
    if (!bvid) return;
    state.bvid = bvid;
    runAnalysis();
    watchUrl();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot, { once: true });
  } else {
    boot();
  }
})();
