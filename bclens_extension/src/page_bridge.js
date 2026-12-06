/**
 * BCLens 页面桥（MAIN world）
 *
 * 运行在 B 站页面自身上下文里，只做两件事：
 *  1. 调用 B 站自己的公开评论接口，把评论数据交给内容脚本做本地分析；
 *  2. 给新版评论区组件打上 data-bclens-rpid 标记，方便内容脚本精确折叠。
 *
 * 不向任何第三方地址发送数据，不写 cookie / localStorage / chrome.storage。
 */
(function () {
  "use strict";

  if (window.__BCLENS_PAGE_BRIDGE__) return;
  window.__BCLENS_PAGE_BRIDGE__ = true;

  var REQ_SOURCE = "bclens-ext";
  var RES_SOURCE = "bclens-page";
  var MAX_PAGES = 3;

  function post(type, payload) {
    try {
      window.postMessage(
        Object.assign({ source: RES_SOURCE, type: type }, payload || {}),
        location.origin
      );
    } catch (err) {
      /* 忽略 postMessage 失败 */
    }
  }

  function currentBvid() {
    var match = location.pathname.match(/\/video\/(BV[0-9A-Za-z]+)/);
    return match ? match[1] : "";
  }

  function videoInfo() {
    var state = window.__INITIAL_STATE__ || {};
    var video = state.videoData || {};
    var urlBvid = currentBvid();
    var stateBvid = state.bvid || video.bvid || "";
    var sameVideo = !stateBvid || !urlBvid || stateBvid === urlBvid;
    return {
      aid: sameVideo ? Number(state.aid || video.aid || 0) : 0,
      bvid: urlBvid || stateBvid,
    };
  }

  function resolveAid(bvid) {
    return fetch(
      "https://api.bilibili.com/x/web-interface/view?bvid=" + encodeURIComponent(bvid),
      { credentials: "include" }
    )
      .then(function (res) { return res.json(); })
      .then(function (json) {
        return Number((json && json.data && json.data.aid) || 0);
      })
      .catch(function () { return 0; });
  }

  function normalize(raw) {
    if (!raw || typeof raw !== "object") return null;
    var content = raw.content && typeof raw.content === "object"
      ? raw.content.message
      : raw.content;
    if (typeof content !== "string") content = "";
    content = content.trim();
    if (!content) return null;

    var member = raw.member || {};
    var rpid = Number(raw.rpid_str || raw.rpid || 0);
    if (!rpid) return null;

    return {
      rpid: rpid,
      root: Number(raw.root_str || raw.root || 0) || 0,
      parent: Number(raw.parent_str || raw.parent || 0),
      mid: Number(member.mid || raw.mid || 0),
      uname: String(member.uname || ""),
      content: content,
      ctime: Number(raw.ctime || 0),
      like: Number(raw.like || 0),
      rcount: Number(raw.rcount || 0),
      replies: Array.isArray(raw.replies) ? raw.replies : [],
    };
  }

  function errorMessage(code, message) {
    if (code === -404) return "评论区未开放或视频不存在。";
    if (code === -352) return "B 站风控拦截，暂时读不到评论。";
    if (code === -403) return "没有权限读取该视频评论。";
    return message || "评论接口返回异常";
  }

  function fetchComments() {
    var info = videoInfo();
    var bvid = info.bvid || currentBvid();
    var ready = info.aid
      ? Promise.resolve(info.aid)
      : (bvid ? resolveAid(bvid) : Promise.resolve(0));

    return ready.then(function (aid) {
      if (!aid) {
        return { ok: false, error: "未找到视频 aid，无法读取评论。" };
      }

      var seen = new Map();
      var total = 0;
      var pages = 0;

      function add(raw) {
        var item = normalize(raw);
        if (!item) return;
        if (!seen.has(item.rpid)) seen.set(item.rpid, item);
        item.replies.forEach(function (reply) {
          var child = normalize(reply);
          if (!child) return;
          if (!child.root) child.root = item.rpid;
          if (!child.parent) child.parent = item.rpid;
          if (!seen.has(child.rpid)) seen.set(child.rpid, child);
        });
      }

      function loadPage(next) {
        var url = "https://api.bilibili.com/x/v2/reply/main?type=1&oid=" +
          encodeURIComponent(aid) + "&mode=3&next=" + encodeURIComponent(next);
        return fetch(url, { credentials: "include" })
          .then(function (res) { return res.json(); })
          .then(function (json) {
            if (!json || json.code !== 0 || !json.data) {
              if (seen.size) return { done: true };
              return {
                done: true,
                error: errorMessage(json && json.code, json && json.message),
                code: json && json.code,
              };
            }

            var data = json.data;
            if (data.cursor && data.cursor.all_count) total = data.cursor.all_count;
            if (data.top && typeof data.top === "object") add(data.top);
            (data.top_replies || []).forEach(add);
            (data.replies || []).forEach(add);
            pages += 1;

            var cursor = data.cursor || {};
            if (cursor.is_end || pages >= MAX_PAGES) return { done: true };
            var nextCursor = cursor.next;
            if (nextCursor == null || nextCursor === next) return { done: true };

            return new Promise(function (resolve) {
              setTimeout(resolve, 160);
            }).then(function () { return loadPage(nextCursor); });
          });
      }

      return loadPage(0)
        .then(function (result) {
          if (result && result.error && !seen.size) {
            return { ok: false, error: result.error, code: result.code };
          }
          return {
            ok: true,
            aid: aid,
            bvid: bvid,
            total: total,
            fetched: seen.size,
            pages: pages,
            comments: Array.from(seen.values()),
          };
        })
        .catch(function (err) {
          return {
            ok: false,
            error: "读取评论失败：" + (err && err.message ? err.message : String(err)),
          };
        });
    });
  }

  /**
   * 新版评论区是 open shadow DOM 的 Web Components。
   * bili-comment-thread-renderer.data 里有 rpid，页面上下文里读取后写到属性上，
   * 内容脚本就能用普通 DOM 属性精确匹配，不依赖脆弱的内部 class。
   */
  function tagThreads() {
    var tagged = 0;
    var visited = new Set();

    function visit(root, depth) {
      if (!root || depth > 12 || visited.has(root)) return;
      visited.add(root);

      var nodes;
      try {
        nodes = root.querySelectorAll("*");
      } catch (err) {
        return;
      }

      for (var i = 0; i < nodes.length; i += 1) {
        var el = nodes[i];
        if (el.tagName === "BILI-COMMENT-THREAD-RENDERER") {
          var data = null;
          try { data = el.data; } catch (err) { data = null; }
          var rpid = data && (data.rpid_str || data.rpid);
          if (rpid) {
            el.setAttribute("data-bclens-rpid", String(rpid));
            tagged += 1;
          }
        }
        if (el.shadowRoot) visit(el.shadowRoot, depth + 1);
      }
    }

    visit(document, 0);
    return tagged;
  }

  window.addEventListener("message", function (event) {
    if (event.source !== window || event.origin !== location.origin) return;
    var data = event.data;
    if (!data || data.source !== REQ_SOURCE) return;

    if (data.type === "ping") {
      post("ready", { reqId: data.reqId });
      return;
    }

    if (data.type === "fetch-comments") {
      fetchComments().then(function (result) {
        post("comments", { reqId: data.reqId, result: result });
      });
      return;
    }

    if (data.type === "tag-threads") {
      var count = 0;
      try { count = tagThreads(); } catch (err) { count = 0; }
      post("tagged", { reqId: data.reqId, count: count });
    }
  });

  post("ready", {});
})();
