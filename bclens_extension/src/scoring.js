/**
 * BCLens 本地评分模块（浏览器版）
 *
 * 评分公式、信号采集与圈层聚合移植自 bclens_web/app.py 与 bclens_web/audit.py，
 * 词库直接读取 bclens_web/data/trigger_lexicon.json。
 *
 * 说明：原项目语义打分依赖 Python 侧的 bclens 规则引擎（jieba、结构规则等），
 * 浏览器扩展不引入该引擎，改用同一套词库信号 + 少量通用正负向线索近似
 * sentiment，再套用 app.py 的 compute_score 公式。冲突词权重和封顶值完全一致。
 *
 * 所有计算在本地完成，不发送、不存储评论内容。
 */
(function (global) {
  "use strict";

  var CATEGORY_ORDER = [
    "aggression",
    "identity",
    "irony",
    "rhetoric",
    "generalization",
    "meta",
    "emoji",
    "structure",
  ];

  // 与 app.py LEVELS 保持一致。
  var LEVELS = [
    { min: 70, key: "extreme", label: "极高", color: "#b91c1c", badge: "极高风险" },
    { min: 45, key: "high", label: "高", color: "#dc2626", badge: "高风险" },
    { min: 25, key: "watch", label: "关注", color: "#d97706", badge: "需关注" },
    { min: 0, key: "low", label: "低", color: "#0f766e", badge: "低风险" },
  ];

  var INTENSITY_LABELS = {
    mild: "轻微",
    medium: "中等",
    strong: "强烈",
    extreme: "极端",
  };

  var CJK_RE = /[\u3400-\u9fff]/;
  var ALNUM_RE = /[\p{L}\p{N}]/u;
  var DEGREE_CHARS = new Set("太真很好就又纯最更挺怪属实有点难别满".split(""));
  var SUFFIX_CHARS = new Set("了死子味中到爆完麻".split(""));

  // 与 app.py 一致：命中即抬到高风险 / 极高风险下限。
  var SLUR_TERMS = new Set([
    "nmsl", "cnm", "mdzz", "傻逼", "煞笔", "sb", "脑残", "弱智", "智障",
    "去死", "杂种", "死妈", "4000+", "婊", "狗东西", "畜生", "唐氏", "司马",
  ]);
  var SEVERE_TERMS = new Set([
    "开盒", "盒武器", "塔照", "人肉搜索",
    "体重卡车", "金针菇", "偷井盖", "捞翔", "广坎达",
  ]);

  // 语义近似用的通用线索（多字词，避免单字误报）。
  var NEG_CUES = [
    "垃圾", "恶心", "讨厌", "无语", "离谱", "逆天", "服了", "崩溃", "绝望",
    "难受", "生气", "愤怒", "吵架", "对线", "拉踩", "挂人", "破防", "退钱",
    "劝退", "失望", "嘲讽", "阴阳怪气", "呵呵", "孝子", "急了",
    "典中典", "绷不住", "麻了", "赢麻", "寄了", "太差", "难看", "浪费",
    "弱智", "脑残", "傻逼", "煞笔", "喷子", "黑子", "水军", "洗地",
    "恶心人", "下头", "不适", "反感",
  ];
  var POS_CUES = [
    "喜欢", "支持", "感谢", "牛逼", "厉害", "优秀", "好评", "好看", "好玩",
    "有意思", "感动", "泪目", "可爱", "爱了", "神作", "满分", "真香",
    "点赞", "太强", "太棒", "不错", "值得", "舒服", "精彩",
  ];

  var GROUP_LABELS = {
    gender: "性别/婚恋",
    fandom: "饭圈",
    acg: "二次元/游戏",
    region: "地域",
    edu: "学历/职业",
    general: "通用冲突",
    other: "其他",
  };
  var CIRCLE_ORDER = ["gender", "fandom", "acg", "region", "edu", "general", "other"];

  // 与 audit.py 的圈层兜底词表保持一致，仅用于聚合展示，不参与打分。
  var GENDER_TERMS = new Set([
    "集美", "小仙女", "小仙男", "普信男", "普信女", "龟男", "龟楠", "女拳",
    "男拳", "拳师", "田园女", "田园女权", "婚驴", "娇妻", "雌竞", "下头男",
    "下头女", "国男", "国女", "幕刃", "母狗", "直男癌", "凤凰男", "扶弟魔",
    "孔雀女", "绿茶婊", "白莲花", "娘炮", "沸羊羊", "体重卡车", "金针菇",
    "男凝", "女凝", "顺直", "打拳", "彩礼", "生育机器", "子宫", "绝育",
    "普信", "媚男", "厌女", "男宝", "女宝",
  ]);
  var FANDOM_TERMS = new Set([
    "毒唯", "私生饭", "控评", "反黑", "打投", "拉踩", "提纯", "虐粉", "撕番",
    "塌房", "披皮", "对家", "粉籍", "开除粉籍", "挂黑", "数据女工", "饭圈",
    "唯粉", "团粉", "CP粉", "站姐", "代拍", "应援", "集资", "番位", "蹭热度",
  ]);
  var ACG_TERMS = new Set([
    "原批", "米孝子", "米卫兵", "粥批", "舟卫兵", "农批", "库狗", "鸣批",
    "麻辣仙人", "结晶粉", "查成分", "开盒", "盒武器", "塔照", "岁月史书",
    "赛博猎巫", "策划飞马", "二游", "二次元", "游戏", "玩家", "抽卡", "卡池",
    "米哈游", "库洛", "鹰角", "原神", "明日方舟", "鸣潮", "崩坏", "绝区零",
  ]);
  var REGION_TERMS = new Set([
    "地域黑", "地图炮", "偷井盖", "捞翔", "沙东", "东百", "白完", "京爷",
    "沪爷", "广坎达", "硬盘", "南蛮", "北佬", "乡巴佬", "小地方", "外地人",
  ]);
  var EDU_TERMS = new Set([
    "做题家", "985废物", "学历歧视", "第一学历", "厂妹", "厂狗", "工贼",
    "精神资本家", "砖家", "叫兽", "高华", "润人", "香蕉人", "三和大神",
    "全职儿女", "小镇做题家", "大专", "本科", "研究生", "考公", "考研",
  ]);

  var lexicon = null;
  var categories = {};
  var entries = [];
  var patterns = [];

  function init(data) {
    lexicon = data || {};
    categories = lexicon.categories || {};
    entries = Array.isArray(lexicon.entries) ? lexicon.entries : [];
    patterns = (Array.isArray(lexicon.patterns) ? lexicon.patterns : []).map(function (p) {
      var re = null;
      try {
        re = new RegExp(p.regex, "gi");
      } catch (err) {
        re = null;
      }
      return Object.assign({}, p, { _re: re });
    });
    return api;
  }

  function isCjk(ch) {
    return !!ch && CJK_RE.test(ch);
  }

  function isAscii(str) {
    return /^[\x00-\x7F]*$/.test(str);
  }

  function isAlnumChar(ch) {
    if (!ch) return false;
    if (ch === "_") return true;
    return ALNUM_RE.test(ch);
  }

  /**
   * 与 app.py _find_literal 等价：返回 term 在 text 中的 [start, end)。
   * boundary 用于单字梗和英文缩写。
   */
  function findLiteral(text, term, boundary) {
    var hits = [];
    if (!term) return hits;
    var ascii = isAscii(term);
    var haystack = ascii ? text.toLowerCase() : text;
    var needle = ascii ? term.toLowerCase() : term;
    var start = 0;
    while (true) {
      var idx = haystack.indexOf(needle, start);
      if (idx < 0) break;
      var end = idx + needle.length;
      if (boundary) {
        var prev = idx > 0 ? text.charAt(idx - 1) : "";
        var next = end < text.length ? text.charAt(end) : "";
        if (ascii) {
          if (prev && isAlnumChar(prev)) {
            start = idx + 1;
            continue;
          }
          if (next && isAlnumChar(next)) {
            start = idx + 1;
            continue;
          }
        } else {
          if (isCjk(prev) && !DEGREE_CHARS.has(prev)) {
            start = idx + 1;
            continue;
          }
          if (isCjk(next) && !SUFFIX_CHARS.has(next)) {
            start = idx + 1;
            continue;
          }
        }
      }
      hits.push([idx, end]);
      start = idx + 1;
    }
    return hits;
  }

  /** 与 app.py collect_signals 等价（长词优先、重叠去重）。 */
  function collectSignals(text) {
    var found = [];

    for (var i = 0; i < entries.length; i += 1) {
      var entry = entries[i];
      var category = entry.category;
      if (!category || !categories[category]) continue;
      var weight = entry.weight == null
        ? Number(categories[category].weight || 1)
        : Number(entry.weight);
      var hits = findLiteral(text, String(entry.term || ""), !!entry.boundary);
      for (var h = 0; h < hits.length; h += 1) {
        var start = hits[h][0];
        var end = hits[h][1];
        found.push({
          term: text.slice(start, end),
          label: entry.term,
          category: category,
          weight: weight,
          start: start,
          end: end,
          note: entry.note || "",
          group: entry.group || "",
          origin: entry.origin || "lexicon",
        });
      }
    }

    for (var p = 0; p < patterns.length; p += 1) {
      var pattern = patterns[p];
      if (!pattern._re || !pattern.category || !categories[pattern.category]) continue;
      var pw = pattern.weight == null
        ? Number(categories[pattern.category].weight || 1)
        : Number(pattern.weight);
      var maxHits = Number(pattern.max_hits || 0);
      pattern._re.lastIndex = 0;
      var match;
      var count = 0;
      while ((match = pattern._re.exec(text)) !== null) {
        if (maxHits && count >= maxHits) break;
        count += 1;
        var s = match.index;
        var e = s + match[0].length;
        if (e <= s) continue;
        found.push({
          term: match[0],
          label: pattern.label || match[0],
          category: pattern.category,
          weight: pw,
          start: s,
          end: e,
          note: pattern.note || "",
          group: pattern.group || "",
          origin: pattern.origin || "pattern",
        });
      }
    }

    found.sort(function (a, b) {
      return a.start - b.start || (b.end - b.start) - (a.end - a.start);
    });

    var accepted = [];
    for (var k = 0; k < found.length; k += 1) {
      var item = found[k];
      var overlaps = false;
      for (var j = 0; j < accepted.length; j += 1) {
        if (item.start < accepted[j].end && item.end > accepted[j].start) {
          overlaps = true;
          break;
        }
      }
      if (!overlaps) accepted.push(item);
    }
    return accepted;
  }

  function groupForSignal(signal) {
    var explicit = String(signal.group || "").trim();
    if (GROUP_LABELS[explicit] && explicit !== "other") return explicit;

    var term = String(signal.label || signal.term || "");
    var note = String(signal.note || "");
    if (GENDER_TERMS.has(term)) return "gender";
    if (FANDOM_TERMS.has(term)) return "fandom";
    if (ACG_TERMS.has(term)) return "acg";
    if (REGION_TERMS.has(term)) return "region";
    if (EDU_TERMS.has(term)) return "edu";

    var blob = term + " " + note;
    if (/性别|女性|男性|婚恋|彩礼|生育|厌女|媚男/.test(blob)) return "gender";
    if (/饭圈|粉丝|偶像|爱豆|应援|番位/.test(blob)) return "fandom";
    if (/游戏|玩家|二次元|动漫|抽卡|卡池/.test(blob)) return "acg";
    if (/地域|省份|地图炮|外地|本地/.test(blob)) return "region";
    if (/学历|职业|学校|考研|考公|工厂|白领/.test(blob)) return "edu";
    var category = signal.category;
    if (category === "identity" || category === "generalization" || category === "rhetoric") {
      return "general";
    }
    return "other";
  }

  function countCues(text, cues) {
    var hits = [];
    var seen = new Set();
    for (var i = 0; i < cues.length; i += 1) {
      var cue = cues[i];
      if (!cue || seen.has(cue)) continue;
      if (text.indexOf(cue) >= 0) {
        seen.add(cue);
        hits.push(cue);
      }
    }
    return hits;
  }

  /** 语义近似：替代 Python 规则引擎的 sentiment 部分。 */
  function approxSentiment(text, signals) {
    var cats = new Set(signals.map(function (s) { return s.category; }));
    var strongNeg = signals.some(function (s) {
      return SLUR_TERMS.has(s.term) || SLUR_TERMS.has(s.label) ||
        SEVERE_TERMS.has(s.term) || SEVERE_TERMS.has(s.label);
    });
    var negHits = countCues(text, NEG_CUES);
    var posHits = countCues(text, POS_CUES);
    var ironySignals = signals.filter(function (s) { return s.category === "irony"; });
    var identityCount = signals.filter(function (s) { return s.category === "identity"; }).length;
    // 单个身份词（如“我是集美”）不直接判负面，避免把普通自我介绍误报成冲突。
    var conflict = cats.has("aggression") || cats.has("generalization") ||
      cats.has("rhetoric") || cats.has("meta") || identityCount >= 2;

    var label = "neu";
    if (strongNeg || conflict || negHits.length >= 2 ||
        (ironySignals.length > 0 && posHits.length === 0)) {
      label = "neg";
    } else if (posHits.length > negHits.length && posHits.length > 0) {
      label = "pos";
    } else if (negHits.length > 0) {
      label = "neg";
    }

    var normalized = 0;
    if (label === "neg") {
      normalized = -Math.min(0.9, 0.28 + negHits.length * 0.09 +
        (strongNeg ? 0.25 : 0) + (cats.has("aggression") ? 0.2 : 0) +
        (identityCount >= 2 ? 0.08 : 0));
    } else if (label === "pos") {
      normalized = Math.min(0.8, 0.25 + posHits.length * 0.08);
    }

    var irony = 0;
    if (label === "neg" || ironySignals.length) {
      irony = Math.min(0.95, (ironySignals.length ? 0.45 : 0.12) +
        ironySignals.length * 0.12 + (cats.has("rhetoric") ? 0.08 : 0));
    }

    var level = "mild";
    if (label === "neg") {
      if (normalized <= -0.6) level = "strong";
      else if (normalized <= -0.35) level = "medium";
    } else if (label === "pos") {
      level = "medium";
    }

    return {
      label: label,
      normalized: normalized,
      irony: irony,
      level: level,
      confidence: 0.6,
    };
  }

  /** 与 app.py compute_score 等价（语义部分由 approxSentiment 提供）。 */
  function computeScore(text, sentiment, signals, irony) {
    var semantic;
    if (sentiment.label === "neg") {
      semantic = 12 + Math.abs(sentiment.normalized) * 16;
    } else if (sentiment.label === "pos") {
      semantic = 2 + (irony >= 0.5 ? 8 : 0);
    } else {
      semantic = 3;
    }
    semantic = Math.min(semantic, 28);

    var byCategory = new Map();
    signals.forEach(function (signal) {
      if (!byCategory.has(signal.category)) byCategory.set(signal.category, []);
      byCategory.get(signal.category).push(Number(signal.weight) || 0);
    });

    var parts = {};
    var score = semantic + irony * 14;
    byCategory.forEach(function (weights, category) {
      var cap = Number((categories[category] || {}).cap || 20);
      var part = Math.min(cap, weights.reduce(function (a, b) { return a + b; }, 0) * 2.2);
      parts[category] = part;
      score += part;
    });

    score += Math.min(8, Math.max(0, byCategory.size - 1) * 2);
    if (byCategory.has("aggression")) score += 10;
    if (signals.filter(function (s) { return s.category === "identity"; }).length >= 2) score += 8;
    if (byCategory.has("identity") && byCategory.has("rhetoric")) score += 6;
    if (sentiment.label === "pos" && irony >= 0.5 && byCategory.has("rhetoric")) score += 4;
    if (text.length <= 50 && signals.length) score += 3;

    if (signals.some(function (s) { return SLUR_TERMS.has(s.term); })) {
      score = Math.max(score, 50);
    }
    if (signals.some(function (s) { return SEVERE_TERMS.has(s.term); })) {
      score = Math.max(score, 60);
    }

    return {
      score: Math.round(Math.max(2, Math.min(97, score))),
      parts: parts,
    };
  }

  function levelForScore(score) {
    for (var i = 0; i < LEVELS.length; i += 1) {
      if (score >= LEVELS[i].min) return Object.assign({}, LEVELS[i]);
    }
    return Object.assign({}, LEVELS[LEVELS.length - 1]);
  }

  function topTerms(signals, category, limit) {
    var items = signals.filter(function (s) { return s.category === category; });
    items.sort(function (a, b) { return b.weight - a.weight || a.start - b.start; });
    var seen = [];
    for (var i = 0; i < items.length && seen.length < (limit || 3); i += 1) {
      if (seen.indexOf(items[i].term) < 0) seen.push(items[i].term);
    }
    return seen;
  }

  function truncate(text, limit) {
    var value = String(text || "").replace(/\s+/g, " ").trim();
    return value.length <= limit ? value : value.slice(0, limit) + "…";
  }

  function analyzeText(text) {
    var value = String(text || "").trim();
    if (!value) return null;

    var signals = collectSignals(value);
    var sentiment = approxSentiment(value, signals);
    var hasIronySignal = signals.some(function (s) { return s.category === "irony"; });
    // 与 app.py 一致：无依据时不采信引擎的反讽值。
    var irony = (sentiment.label === "neg" || hasIronySignal) ? sentiment.irony : 0;
    var scored = computeScore(value, sentiment, signals, irony);
    var level = levelForScore(scored.score);

    var outputSignals = signals.map(function (signal) {
      return {
        term: signal.term,
        label: signal.label,
        category: signal.category,
        categoryLabel: (categories[signal.category] || {}).label || signal.category,
        color: (categories[signal.category] || {}).color || "#64748b",
        weight: Math.round(Number(signal.weight) * 100) / 100,
        start: signal.start,
        end: signal.end,
        note: signal.note,
        group: groupForSignal(signal),
        origin: signal.origin,
      };
    });

    var categoriesPresent = {};
    CATEGORY_ORDER.forEach(function (key) {
      if (signals.some(function (s) { return s.category === key; })) {
        var meta = categories[key] || {};
        categoriesPresent[key] = {
          label: meta.label || key,
          color: meta.color || "#64748b",
        };
      }
    });

    var blockTerms = [];
    outputSignals
      .filter(function (s) { return s.category !== "structure"; })
      .slice()
      .sort(function (a, b) { return b.weight - a.weight || a.start - b.start; })
      .forEach(function (s) {
        if (blockTerms.indexOf(s.term) < 0 && blockTerms.length < 8) blockTerms.push(s.term);
      });

    return {
      score: scored.score,
      level: level,
      sentiment: {
        label: sentiment.label,
        normalized: Math.round(sentiment.normalized * 1000) / 1000,
        irony: Math.round(irony * 1000) / 1000,
        intensityLabel: INTENSITY_LABELS[sentiment.level] || "中等",
      },
      signals: outputSignals,
      categories: categoriesPresent,
      blockTerms: blockTerms,
    };
  }

  function analyzeComments(comments, meta) {
    var rows = [];
    var skipped = 0;
    var list = Array.isArray(comments) ? comments : [];

    list.forEach(function (comment, index) {
      var text = String(comment.content || comment.message || "").trim();
      if (!text) {
        skipped += 1;
        return;
      }
      var result = analyzeText(text);
      if (!result) {
        skipped += 1;
        return;
      }
      var rpid = Number(comment.rpid || 0) || -(index + 1);
      rows.push({
        rpid: rpid,
        root: Number(comment.root || 0),
        parent: Number(comment.parent || 0),
        mid: Number(comment.mid || 0),
        uname: String(comment.uname || ""),
        content: text,
        ctime: Number(comment.ctime || 0),
        like: Number(comment.like || 0),
        rcount: Number(comment.rcount || 0),
        score: result.score,
        level: result.level,
        irony: result.sentiment.irony,
        signals: result.signals,
      });
    });

    if (!rows.length) {
      return {
        empty: true,
        analyzed: 0,
        skipped: skipped,
        totalInPage: Number((meta || {}).total || 0),
      };
    }

    var byId = new Map();
    rows.forEach(function (row) {
      if (row.rpid > 0 && !byId.has(row.rpid)) byId.set(row.rpid, row);
    });

    var groups = new Map();
    rows.forEach(function (row) {
      var tid = row.root > 0 ? row.root : (row.parent > 0 ? row.parent : row.rpid);
      if (!groups.has(tid)) groups.set(tid, []);
      groups.get(tid).push(row);
    });

    var threads = [];
    groups.forEach(function (items, tid) {
      var rootRow = byId.get(tid) || items.filter(function (r) { return !r.root && !r.parent; })[0] || items[0];
      var scores = items.map(function (r) { return r.score; });
      var sum = scores.reduce(function (a, b) { return a + b; }, 0);
      var maxScore = Math.max.apply(null, scores);
      var high = scores.filter(function (s) { return s >= 45; }).length;
      var extreme = scores.filter(function (s) { return s >= 70; }).length;

      var termCount = new Map();
      var groupCount = new Map();
      items.forEach(function (row) {
        row.signals.forEach(function (signal) {
          if (signal.category !== "structure") {
            var key = signal.label || signal.term;
            if (key) termCount.set(key, (termCount.get(key) || 0) + 1);
          }
          var group = signal.group;
          if (["gender", "fandom", "acg", "region", "edu"].indexOf(group) >= 0) {
            groupCount.set(group, (groupCount.get(group) || 0) + 1);
          }
        });
      });

      var hottest = items.slice().sort(function (a, b) {
        return b.score - a.score || b.like - a.like;
      })[0];

      threads.push({
        rootId: tid,
        rootText: truncate(rootRow.content, 120),
        rootUname: rootRow.uname,
        rootLike: rootRow.like,
        total: items.length,
        replies: Math.max(0, items.length - 1),
        maxScore: maxScore,
        avgScore: Math.round((sum / items.length) * 10) / 10,
        high: high,
        extreme: extreme,
        likes: items.reduce(function (a, b) { return a + b.like; }, 0),
        terms: Array.from(termCount.entries())
          .sort(function (a, b) { return b[1] - a[1]; })
          .slice(0, 5)
          .map(function (pair) { return { term: pair[0], count: pair[1] }; }),
        groups: Array.from(groupCount.entries())
          .sort(function (a, b) { return b[1] - a[1]; })
          .slice(0, 3)
          .map(function (pair) { return pair[0]; }),
        sample: truncate(hottest.content, 80),
      });
    });

    threads.sort(function (a, b) {
      return b.maxScore - a.maxScore || b.high - a.high ||
        b.total - a.total || b.likes - a.likes;
    });
    threads.forEach(function (thread, index) {
      thread.rank = index + 1;
    });

    var highThreads = threads.filter(function (t) { return t.maxScore >= 45; });
    var disputed = highThreads.length
      ? highThreads.slice(0, 8)
      : threads.filter(function (t) { return t.maxScore >= 25; }).slice(0, 8);

    var scores = rows.map(function (r) { return r.score; });
    var peakScore = Math.max.apply(null, scores);
    var avgScore = Math.round((scores.reduce(function (a, b) { return a + b; }, 0) / scores.length) * 10) / 10;
    var high = scores.filter(function (s) { return s >= 45; }).length;
    var extreme = scores.filter(function (s) { return s >= 70; }).length;
    var low = scores.filter(function (s) { return s < 25; }).length;

    var tagSource = disputed.length ? disputed : threads.slice(0, 5);
    var tagCount = new Map();
    tagSource.forEach(function (thread) {
      thread.terms.forEach(function (item) {
        tagCount.set(item.term, (tagCount.get(item.term) || 0) + item.count);
      });
    });
    var topTags = Array.from(tagCount.entries())
      .sort(function (a, b) { return b[1] - a[1]; })
      .slice(0, 6)
      .map(function (pair) { return pair[0]; });

    var circleCount = new Map();
    var focusIds = disputed.length
      ? new Set(disputed.map(function (t) { return t.rootId; }))
      : null;
    rows.forEach(function (row) {
      var tid = row.root > 0 ? row.root : (row.parent > 0 ? row.parent : row.rpid);
      if (focusIds && !focusIds.has(tid)) return;
      row.signals.forEach(function (signal) {
        if (["gender", "fandom", "acg", "region", "edu"].indexOf(signal.group) >= 0) {
          circleCount.set(signal.group, (circleCount.get(signal.group) || 0) + 1);
        }
      });
    });
    var circles = Array.from(circleCount.entries())
      .sort(function (a, b) { return b[1] - a[1] || CIRCLE_ORDER.indexOf(a[0]) - CIRCLE_ORDER.indexOf(b[0]); })
      .slice(0, 4)
      .map(function (pair) {
        return { key: pair[0], label: GROUP_LABELS[pair[0]] || pair[0], count: pair[1] };
      });

    return {
      empty: false,
      analyzed: rows.length,
      skipped: skipped,
      totalInPage: Number((meta || {}).total || rows.length),
      peakScore: peakScore,
      avgScore: avgScore,
      high: high,
      extreme: extreme,
      low: low,
      level: levelForScore(peakScore),
      threads: threads.slice(0, 10),
      disputedThreads: disputed,
      topTags: topTags,
      circles: circles,
    };
  }

  var api = {
    init: init,
    analyzeText: analyzeText,
    analyzeComments: analyzeComments,
    collectSignals: collectSignals,
    computeScore: computeScore,
    groupForSignal: groupForSignal,
    levelForScore: levelForScore,
    LEVELS: LEVELS,
    CATEGORY_ORDER: CATEGORY_ORDER,
    GROUP_LABELS: GROUP_LABELS,
    get lexicon() { return lexicon; },
  };

  global.BCLensScoring = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
