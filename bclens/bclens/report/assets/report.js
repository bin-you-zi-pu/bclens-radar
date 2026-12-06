/* ==========================================================================
   bclens 舆情分析报告 · 前端渲染脚本
   --------------------------------------------------------------------------
   设计要点
   1. 普通脚本（非 ES module），整体包在 IIFE 内，不污染全局命名空间。
   2. 页面结构全部由本脚本生成，宿主 HTML 只需一个空的 #app 容器。
   3. 数据来源 window.__BCLENS_DATA__；契约里任何字段都可能是空数组或 0，
      因此所有取值一律经过 num()/arr()/ratioOf() 容错，绝不因缺字段抛错。
   4. 所有图形用原生 Canvas 2D 或 DOM 手绘，不依赖任何图表库、CDN 或外部字体。
   5. 每个版块独立 try/catch：单块渲染失败只影响该块，不会整页白屏。
   6. 该文件会被 Python 模板原样内联进 script 标签，因此正文中不可出现
      脚本闭合标签的字面量。
   ========================================================================== */
(function () {
  'use strict';

  /* ======================================================================
     0. 常量
     ====================================================================== */

  /* 语义色（与 report.css 中的 CSS 变量保持一致） */
  var C = {
    pos: '#2e9e5b',
    neg: '#d9534f',
    neu: '#8a8f98',
    irony: '#8b5cf6',
    warn: '#d97706',
    mixed: '#0891b2',
    ink: '#1f2329',
    ink2: '#565d66',
    ink3: '#8a8f98',
    ink4: '#aeb3ba',
    line: '#e7e9ec',
    lineSoft: '#f1f2f4',
    accent: '#3f6fa8'
  };

  var TONE_ZH = { pos: '正面', neg: '负面', neu: '中性', irony: '阴阳怪气',
                  extreme: '极端情感', mixed: '褒贬并存' };

  /* Canvas 内绘制文字时使用的字体栈，需与 CSS 一致以保证测量准确 */
  var FONT = '-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",' +
             '"Hiragino Sans GB","Microsoft YaHei","Source Han Sans SC",sans-serif';

  /* 代表性评论的标签页顺序 */
  var SAMPLE_TABS = ['pos', 'neg', 'neu', 'irony', 'extreme', 'mixed'];

  /* ======================================================================
     1. 通用工具函数
     ====================================================================== */

  /** HTML 转义：所有插入 DOM 的动态文本都必须先过这里，防止正文里的尖括号破坏结构 */
  var ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  function esc(v) {
    return str(v).replace(/[&<>"']/g, function (ch) { return ESC_MAP[ch]; });
  }

  /** 任意值 → 字符串（null/undefined → 空串） */
  function str(v) {
    return (v === null || v === undefined) ? '' : String(v);
  }

  /** 容错取数：非有限数一律退化为默认值，避免 NaN 污染整页 */
  function num(v, dflt) {
    var d = (dflt === undefined) ? 0 : dflt;
    if (typeof v === 'number') return isFinite(v) ? v : d;
    if (typeof v === 'string' && v.trim() !== '') {
      var n = Number(v);
      if (isFinite(n)) return n;
    }
    return d;
  }

  /** 容错取数组：不是数组一律退化为空数组 */
  function arr(v) {
    return Array.isArray(v) ? v : [];
  }

  /** 千分位整数 */
  function fmtInt(v) {
    var n = Math.round(num(v, 0));
    var sign = n < 0 ? '-' : '';
    return sign + String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  /** 0~1 的小数 → 百分比字符串 */
  function fmtPct(v, digits) {
    var d = (digits === undefined) ? 1 : digits;
    return (num(v, 0) * 100).toFixed(d) + '%';
  }

  /** 带正负号的数值（极性指数、情绪分） */
  function fmtSigned(v, digits) {
    var d = (digits === undefined) ? 2 : digits;
    var n = num(v, 0);
    return (n >= 0 ? '+' : '') + n.toFixed(d);
  }

  /**
   * 容错取比例。
   * 后端理论上会给 *_ratio 字段，但契约允许它缺失或为 0；
   * 若缺失则用 部分/总数 现算，避免界面出现 NaN 或永远显示 0%。
   */
  function ratioOf(raw, part, whole) {
    if (typeof raw === 'number' && isFinite(raw)) return raw;
    var p = num(part, 0), w = num(whole, 0);
    return w > 0 ? p / w : 0;
  }

  /** 数值裁剪到 [lo, hi] */
  function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
  }

  /** 确定性伪随机：同一个下标永远得到同一个值，保证重绘时配色不闪烁 */
  function hash01(n) {
    var x = Math.sin(n * 127.1 + 311.7) * 43758.5453;
    return x - Math.floor(x);
  }

  /** 语义色：正数偏绿、负数偏红、接近 0 用灰 */
  function scoreColor(score) {
    var s = num(score, 0);
    if (s > 0.05) return C.pos;
    if (s < -0.05) return C.neg;
    return C.neu;
  }

  /** 语义类名后缀：is-pos / is-neg / is-neu */
  function scoreTone(score) {
    var s = num(score, 0);
    if (s > 0.05) return 'pos';
    if (s < -0.05) return 'neg';
    return 'neu';
  }

  /** 单个字面量数组 → 去重后的字符串数组 */
  function uniq(list) {
    var seen = {}, out = [];
    for (var i = 0; i < list.length; i++) {
      var k = str(list[i]);
      if (k && !seen[k]) { seen[k] = 1; out.push(k); }
    }
    return out;
  }

  /** unix 时间戳（秒或毫秒）→ YYYY-MM-DD HH:MM */
  function fmtTs(v) {
    var n = num(v, 0);
    if (n <= 0) return '';
    var ms = n > 1e11 ? n : n * 1000;
    var d = new Date(ms);
    if (isNaN(d.getTime())) return '';
    function p(x) { return (x < 10 ? '0' : '') + x; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  /* ======================================================================
     2. Tooltip（图表与词云共用）
     ====================================================================== */

  var tipEl = null;

  function ensureTip() {
    if (tipEl && tipEl.parentNode) return tipEl;
    tipEl = document.createElement('div');
    tipEl.className = 'bc-tip';
    document.body.appendChild(tipEl);
    return tipEl;
  }

  /** 把 tooltip 摆到鼠标附近，靠近视口边缘时自动翻边，避免被裁掉 */
  function placeTip(ev) {
    if (!tipEl) return;
    var pad = 14;
    var w = tipEl.offsetWidth || 120;
    var h = tipEl.offsetHeight || 32;
    var x = ev.clientX + pad;
    var y = ev.clientY + pad;
    if (x + w > window.innerWidth - 8) x = ev.clientX - w - pad;
    if (y + h > window.innerHeight - 8) y = ev.clientY - h - pad;
    tipEl.style.left = Math.max(8, x) + 'px';
    tipEl.style.top = Math.max(8, y) + 'px';
  }

  function showTip(html, ev) {
    var t = ensureTip();
    t.innerHTML = html;
    t.classList.add('is-on');
    placeTip(ev);
  }

  function hideTip() {
    if (tipEl) tipEl.classList.remove('is-on');
  }

  /* ======================================================================
     3. Canvas 通用工具
     ====================================================================== */

  /**
   * 按 devicePixelRatio 配置画布并返回「CSS 像素坐标系」下的绘图上下文。
   *
   * canvas.width/height 是设备像素，CSS 宽高是逻辑像素。高清屏下若只按逻辑
   * 尺寸设置会糊，因此物理尺寸乘以 dpr，再用 setTransform 把坐标系缩放回逻辑
   * 像素——这样后续所有绘图代码都能直接以 CSS 像素为单位书写。
   */
  function prepCanvas(canvas, cssHeight) {
    var dpr = window.devicePixelRatio || 1;
    if (dpr > 3) dpr = 3; // 限制到 3x，避免 4K 屏上画布内存过大
    var w = canvas.clientWidth;
    if (!w && canvas.parentNode) w = canvas.parentNode.clientWidth;
    if (!w) w = 640; // 尚未布局时的兜底宽度
    var h = Math.max(80, Math.round(cssHeight));
    canvas.style.height = h + 'px';
    var pw = Math.max(1, Math.round(w * dpr));
    var ph = Math.max(1, Math.round(h * dpr));
    if (canvas.width !== pw) canvas.width = pw;
    if (canvas.height !== ph) canvas.height = ph;
    var ctx = canvas.getContext ? canvas.getContext('2d') : null;
    if (!ctx) return null;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx: ctx, w: w, h: h, dpr: dpr };
  }

  /**
   * 绑定尺寸变化重绘。
   * 优先用 ResizeObserver 观察父容器（canvas 自身宽度是 100%，父容器变化才是
   * 真正的布局变化）；window.resize 作为兜底，覆盖 dpr 变化等场景。
   * 重绘经 requestAnimationFrame 合并，避免连续触发时重复计算。
   */
  function bindResize(canvas, draw) {
    var pending = false;
    function schedule() {
      if (pending) return;
      pending = true;
      var raf = window.requestAnimationFrame || function (fn) { return setTimeout(fn, 16); };
      raf(function () { pending = false; draw(); });
    }
    if (typeof ResizeObserver !== 'undefined') {
      try {
        new ResizeObserver(schedule).observe(canvas.parentNode || canvas);
      } catch (e) {
        window.addEventListener('resize', schedule);
      }
    } else {
      window.addEventListener('resize', schedule);
    }
    window.addEventListener('resize', schedule);
    draw(); // 首次绘制
  }

  /** 圆角矩形路径（旧浏览器没有 ctx.roundRect，自己画保证兼容） */
  function roundRect(ctx, x, y, w, h, r) {
    var rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.arcTo(x + w, y, x + w, y + rr, rr);
    ctx.lineTo(x + w, y + h - rr);
    ctx.arcTo(x + w, y + h, x + w - rr, y + h, rr);
    ctx.lineTo(x + rr, y + h);
    ctx.arcTo(x, y + h, x, y + h - rr, rr);
    ctx.lineTo(x, y + rr);
    ctx.arcTo(x, y, x + rr, y, rr);
    ctx.closePath();
  }

  /** 绘制占位文案（画布内的空状态） */
  function drawPlaceholder(ctx, w, h, text) {
    ctx.save();
    ctx.fillStyle = C.ink3;
    ctx.font = '13px ' + FONT;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, w / 2, h / 2);
    ctx.restore();
  }

  /* ======================================================================
     4. 数据访问（全部走容错）
     ====================================================================== */

  var DATA = null;

  /** 取一级子对象，非对象则返回空对象 */
  function sec(name) {
    var v = DATA ? DATA[name] : null;
    return (v && typeof v === 'object' && !Array.isArray(v)) ? v : {};
  }

  function meta() { return sec('meta'); }
  function overview() { return sec('overview'); }

  /** 构建一个可复用的 DOM 版块节点 */
  function sectionNode(html) {
    var d = document.createElement('div');
    d.className = 'bc-section';
    d.innerHTML = html;
    return d;
  }

  /* ======================================================================
     5. 版块 1：页头
     ====================================================================== */

  function renderHeader() {
    var m = meta();
    var o = overview();
    var title = str(m.title) || '语料情绪分析报告';
    var url = str(m.url);
    var source = str(m.source).toLowerCase();

    /* 来源徽标 */
    var badge = '';
    if (source === 'bilibili' || source === 'bili') {
      badge = '<span class="bc-badge bc-badge-bili">B 站</span>';
    } else if (source) {
      badge = '<span class="bc-badge bc-badge-plain">' + esc(source) + '</span>';
    }

    /* 标题：有链接时可点击跳回原页面 */
    var titleHtml = url
      ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(title) + '</a>'
      : esc(title);

    /* meta 信息行：只渲染有值的项 */
    var items = [];
    function addItem(key, val, raw) {
      if (val === '' || val === null || val === undefined) return;
      items.push('<span class="bc-meta-item"><span class="bc-meta-key">' + esc(key) +
                 '</span><span class="bc-meta-val">' + (raw ? val : esc(val)) + '</span></span>');
    }

    addItem('UP 主', str(m.owner_name));
    if (num(m.view, 0) > 0) addItem('播放量', fmtInt(m.view));
    if (num(m.reply, 0) > 0) addItem('平台评论数', fmtInt(m.reply));
    if (str(m.bvid)) addItem('BV 号', str(m.bvid));
    if (num(m.pubdate, 0) > 0) addItem('发布时间', fmtTs(m.pubdate));
    addItem('生成时间', str(DATA.generated_at));
    addItem('分词后端', str(DATA.backend));
    if (num(o.with_location, 0) > 0) addItem('带地区评论', fmtInt(o.with_location));
    if (num(o.with_medal, 0) > 0) addItem('带粉丝牌', fmtInt(o.with_medal));

    return sectionNode(
      '<div class="bc-header">' +
        '<div class="bc-header-top">' + badge + '</div>' +
        '<h1 class="bc-title">' + titleHtml + '</h1>' +
        (items.length ? '<div class="bc-meta">' + items.join('') + '</div>' : '') +
      '</div>'
    );
  }

  /* ======================================================================
     6. 版块 2：概览卡片行
     ====================================================================== */

  /** 生成一张概览卡：大数字 + 小标签 + 脚注 */
  function statCard(label, valueHtml, footHtml, tone) {
    return '<div class="bc-stat' + (tone ? ' is-' + tone : '') + '">' +
             '<div class="bc-stat-label">' + esc(label) + '</div>' +
             '<div class="bc-stat-value">' + valueHtml + '</div>' +
             (footHtml ? '<div class="bc-stat-foot">' + footHtml + '</div>' : '') +
           '</div>';
  }

  function renderOverview() {
    var o = overview();
    var total = num(o.total, 0);
    var pos = num(o.pos, 0), neg = num(o.neg, 0), neu = num(o.neu, 0);
    var posR = ratioOf(o.pos_ratio, pos, total);
    var negR = ratioOf(o.neg_ratio, neg, total);
    var neuR = ratioOf(o.neu_ratio, neu, total);

    var cards = [];

    /* 评论总数 */
    cards.push(statCard(
      '评论总数',
      fmtInt(total) + '<span class="bc-unit">条</span>',
      '一级 ' + fmtInt(o.roots) + ' · 回复 ' + fmtInt(o.replies),
      ''
    ));

    /* 三类情绪占比 */
    cards.push(statCard('正面占比', fmtPct(posR), fmtInt(pos) + ' 条', 'pos'));
    cards.push(statCard('负面占比', fmtPct(negR), fmtInt(neg) + ' 条', 'neg'));
    cards.push(statCard('中性占比', fmtPct(neuR), fmtInt(neu) + ' 条', 'neu'));

    /* 判定覆盖率 —— 必须紧跟中性占比出现。
       这里用的是**有效证据**口径：命中且带来非零贡献。
       旧口径把「命中」当「有证据」，但 hits 里混着贡献为 0 的命中
       （引号内引用、字面豁免、专名/领域词/认知词），会让覆盖率虚高一倍多。
       实测 9,371 条真实语料：有效证据 3,288（35.1%）、
       命中但无极性 1,628（17.4%）、完全无命中 4,455（47.5%）。 */
    var covered = num(o.covered, 0);
    var weak = num(o.neutral_hit_count, 0);
    var noHit = num(o.no_hit_count, total - covered - weak);
    var covR = ratioOf(o.coverage, covered, total);
    cards.push(statCard(
      '判定覆盖率',
      fmtPct(covR),
      weak + noHit > 0
        ? '有效证据 ' + fmtInt(covered) + ' · 命中无极性 ' + fmtInt(weak) +
          ' · 完全无命中 ' + fmtInt(noHit)
        : '全部评论都有有效证据',
      covR < 0.5 ? 'neu' : ''
    ));

    /* 极性指数：-1 ~ +1，按点赞加权的整体情绪 */
    var pi = num(o.polarity_index, 0);
    cards.push(statCard(
      '极性指数',
      fmtSigned(pi, 3),
      '只看正负时正面占 ' + fmtPct(ratioOf(o.pos_ratio_of_polar, pos, pos + neg)),
      scoreTone(pi)
    ));

    /* 疑似阴阳怪气 */
    var ironyCount = num(o.irony_count, 0);
    cards.push(statCard(
      '疑似阴阳怪气',
      fmtInt(ironyCount) + '<span class="bc-unit">条</span>',
      '占全部 ' + fmtPct(ratioOf(o.irony_ratio, ironyCount, total)),
      'irony'
    ));

    /* 情感强度：强度是独立维度，与方向无关。
       「有点喜欢」和「爱到疯狂」都是正面，但舆情价值完全不同。 */
    var ld = o.level_dist || {};
    var extreme = num(o.extreme_count, num(ld.extreme, 0));
    cards.push(statCard(
      '极端情感',
      fmtInt(extreme) + '<span class="bc-unit">条</span>',
      '强烈 ' + fmtInt(num(ld.strong, 0)) + ' · 中等 ' + fmtInt(num(ld.medium, 0)) +
      ' · 轻微 ' + fmtInt(num(ld.mild, 0)),
      extreme > 0 ? 'irony' : ''
    ));

    /* 参与用户数 */
    cards.push(statCard(
      '参与用户数',
      fmtInt(o.unique_users) + '<span class="bc-unit">人</span>',
      total > 0 ? '人均 ' + (num(o.unique_users, 0) > 0
        ? (total / num(o.unique_users, 1)).toFixed(1) : '0') + ' 条' : '',
      ''
    ));

    /* 累计点赞 */
    var likes = num(o.total_likes, 0);
    var ls = sec('overview').like_share || {};
    cards.push(statCard(
      '累计点赞',
      fmtInt(likes),
      likes > 0
        ? '正 ' + fmtPct(num(ls.pos, 0)) + ' · 负 ' + fmtPct(num(ls.neg, 0))
        : '',
      ''
    ));

    return sectionNode('<div class="bc-stats">' + cards.join('') + '</div>');
  }

  /* ======================================================================
     7. 版块 3：情绪分布环形图（Canvas）
     ====================================================================== */

  /* ======================================================================
     4.5 版块：简易分析（高频词 + 评论者集中度）

     位置紧跟概览：用户看完总数和情绪占比后，最想知道的下一件事是
     「大家在聊什么」和「是不是几个人在带节奏」。这两件事都不需要
     复杂图表，纯数字和标签就够，所以叫简易分析。
     ====================================================================== */

  function renderQuickScan() {
    var o = overview();
    var conc = o.user_concentration || {};
    var words = arr(DATA.words);

    /* ---- 高频词 Top 15 ---- */
    var topWords = words.slice(0, 15);
    var tagHtml = topWords.map(function (d) {
      return '<span class="bc-tag">' + esc(d.word) +
             '<b style="margin-left:4px">' + fmtInt(d.count) + '</b></span>';
    }).join('');

    /* ---- 评论者集中度 ---- */
    var stats = '';
    var verdict = '';
    var users = num(conc.users, 0);
    if (users > 0) {
      var top10 = num(conc.top10_share, 0);
      var top20 = num(conc.top20_share, 0);
      var hold = !!conc.pareto_holds;
      var gap = Math.max(0, 0.8 - top20);
      stats =
        '<div class="bc-stats">' +
          statCard('参与用户', fmtInt(users),
                   '人均 ' + (num(conc.avg_per_user, 0) || 0) + ' 条') +
          statCard('Top 1 用户', fmtPct(num(conc.top1_share, 0)),
                   fmtInt(num(conc.top1_count, 0)) + ' 条', 'neu') +
          statCard('前 10% 用户', fmtPct(top10),
                   fmtInt(num(conc.top10_users, 0)) + ' 人') +
          statCard('前 20% 用户', fmtPct(top20),
                   '离 80% 差 ' + (gap * 100).toFixed(1) + ' 个百分点', 'neu') +
        '</div>';

      /* 只报数字，不下「帕累托成立/不成立」的结论。
         同一批数据在「跨几个月的累计」和「争议爆发的那一小时」下，
         集中度完全是两回事；该不该按二八定律解读，取决于这批评论
         是不是围绕一个争议议题在短时间内密集产生的——那是使用者
         自己的判断，不是这份报告能替人下的。 */
      var sing = num(conc.singleton_share, 0);
      verdict = '整体累计：' + fmtInt(users) + ' 人，前 20% 贡献 ' +
        fmtPct(top20) + '，只发过 1 条的人占 ' + fmtPct(sing) + '。';
      var ph = conc.peak_hour || {};
      if (num(ph.users, 0) > 0) {
        verdict += ' 峰值小时（' + str(ph.label) + '）：' + fmtInt(ph.users) +
          ' 人共 ' + fmtInt(ph.comments) + ' 条，前 20% 贡献 ' +
          fmtPct(num(ph.top20_share, 0)) + '。';
      }
      verdict += ' 若这批评论并非围绕同一议题密集产生，整体集中度天然偏低，' +
        '不适合用于二八定律的解读。';
    }

    if (!tagHtml && !stats) return null;

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head">' +
          '<h2 class="bc-card-title">简易分析</h2>' +
          '<span class="bc-card-sub">一眼看完：聊什么、是否少数人刷屏</span>' +
        '</div>' +
        (tagHtml
          ? '<div style="margin-bottom:18px">' +
              '<div style="font-size:12px;opacity:.62;margin-bottom:9px">' +
                '高频词 Top ' + topWords.length + '</div>' +
              '<div class="bc-tag-list">' + tagHtml + '</div>' +
            '</div>'
          : '') +
        stats +
        (verdict
          ? '<div style="margin-top:14px;font-size:13px;line-height:1.75;' +
              'padding:11px 14px;background:rgba(0,0,0,.035);' +
              'border-left:3px solid rgba(0,0,0,.18)">' +
              esc(verdict) + '</div>'
          : '') +
      '</div>'
    );
  }

  function renderDonut() {
    var o = overview();
    var segs = [
      { key: 'pos', name: '正面', value: num(o.pos, 0), color: C.pos },
      { key: 'neg', name: '负面', value: num(o.neg, 0), color: C.neg },
      { key: 'neu', name: '中性', value: num(o.neu, 0), color: C.neu }
    ];
    var total = 0;
    for (var i = 0; i < segs.length; i++) total += segs[i].value;
    if (total <= 0) total = num(o.total, 0);

    var legend = segs.map(function (s) {
      var r = total > 0 ? s.value / total : 0;
      return '<span class="bc-legend-item"><i class="bc-dot d-' + s.key + '"></i>' +
             esc(s.name) + ' <span class="bc-legend-val">' + fmtPct(r) + '</span>' +
             '<span style="color:#aeb3ba">' + fmtInt(s.value) + '</span></span>';
    }).join('');

    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title">情绪分布</h2>' +
      '<span class="bc-card-sub">共 ' + fmtInt(total) + ' 条</span></div>' +
      /* 没有任何计数时刻意不画空圆环，直接用 DOM 占位，视觉与文案都更清楚 */
      (total > 0
        ? '<div class="bc-chart-wrap"><canvas class="bc-canvas" id="bc-donut"></canvas></div>' +
          '<div class="bc-legend">' + legend + '</div>'
        : '<div class="bc-empty">暂无情绪分布数据（正面 / 负面 / 中性计数均为 0）</div>') +
      '</div>';

    return {
      node: sectionNode(html),
      init: function (root) {
        var canvas = root.querySelector('#bc-donut');
        if (!canvas) return;
        initDonutChart(canvas, segs, total);
      }
    };
  }

  function initDonutChart(canvas, segs, total) {
    var hoverIdx = -1;
    var geo = null; // 记录圆心与半径，供鼠标命中检测复用

    function windowH() {
      return (window.innerWidth < 720) ? 210 : 246;
    }

    function draw() {
      var p = prepCanvas(canvas, windowH());
      if (!p) return;
      var ctx = p.ctx, w = p.w, h = p.h;
      var cx = w / 2, cy = h / 2;
      var outer = Math.max(30, Math.min(w, h) / 2 - 14);
      var inner = outer * 0.62;
      geo = { cx: cx, cy: cy, inner: inner, outer: outer };

      var sum = 0, i;
      for (i = 0; i < segs.length; i++) sum += segs[i].value;

      if (sum <= 0) {
        /* 空数据：画一个灰色空环 + 占位文案 */
        ctx.beginPath();
        ctx.arc(cx, cy, (outer + inner) / 2, 0, Math.PI * 2);
        ctx.lineWidth = outer - inner;
        ctx.strokeStyle = C.lineSoft;
        ctx.stroke();
        drawPlaceholder(ctx, w, h, '暂无情绪分布数据');
        return;
      }

      /* 从 12 点方向开始，顺时针绘制 */
      var a0 = -Math.PI / 2;
      for (i = 0; i < segs.length; i++) {
        var frac = segs[i].value / sum;
        var a1 = a0 + frac * Math.PI * 2;
        /* 悬停时该段整体外扩 6px，形成「弹出」强调 */
        var grow = (i === hoverIdx) ? 6 : 0;
        ctx.beginPath();
        ctx.arc(cx, cy, outer + grow, a0, a1);
        ctx.arc(cx, cy, inner, a1, a0, true);
        ctx.closePath();
        ctx.fillStyle = segs[i].color;
        ctx.globalAlpha = (hoverIdx < 0 || hoverIdx === i) ? 1 : 0.42;
        ctx.fill();
        ctx.globalAlpha = 1;
        /* 段与段之间用背景色描边分隔，避免同色相邻时糊成一片 */
        if (frac > 0.004) {
          ctx.strokeStyle = '#ffffff';
          ctx.lineWidth = 1.5;
          ctx.stroke();
        }
        a0 = a1;
      }

      /* 圆心文字：总数 + 单位 */
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = C.ink;
      ctx.font = '700 ' + Math.max(18, Math.round(inner * 0.52)) + 'px ' + FONT;
      ctx.fillText(fmtInt(sum), cx, cy - inner * 0.12);
      ctx.fillStyle = C.ink3;
      ctx.font = '12px ' + FONT;
      ctx.fillText('条评论', cx, cy + inner * 0.3);
    }

    /** 鼠标位置 → 扇区下标（-1 表示未命中） */
    function hitTest(mx, my) {
      if (!geo) return -1;
      var dx = mx - geo.cx, dy = my - geo.cy;
      var dist = Math.sqrt(dx * dx + dy * dy);
      if (dist < geo.inner - 2 || dist > geo.outer + 8) return -1;
      var sum = 0, i;
      for (i = 0; i < segs.length; i++) sum += segs[i].value;
      if (sum <= 0) return -1;
      /* atan2 得到的角度归一到「从 12 点方向顺时针」的 0~2π 区间 */
      var ang = Math.atan2(dy, dx) + Math.PI / 2;
      while (ang < 0) ang += Math.PI * 2;
      while (ang >= Math.PI * 2) ang -= Math.PI * 2;
      var acc = 0;
      for (i = 0; i < segs.length; i++) {
        var next = acc + (segs[i].value / sum) * Math.PI * 2;
        if (ang >= acc && ang < next) return i;
        acc = next;
      }
      return segs.length - 1;
    }

    function handleMove(ev) {
      var rect = canvas.getBoundingClientRect();
      var idx = hitTest(ev.clientX - rect.left, ev.clientY - rect.top);
      if (idx !== hoverIdx) {
        hoverIdx = idx;
        draw();
      }
      if (idx >= 0) {
        var sum = 0, i;
        for (i = 0; i < segs.length; i++) sum += segs[i].value;
        var s = segs[idx];
        showTip(
          '<b>' + esc(s.name) + '</b> ' + fmtInt(s.value) + ' 条 ' +
          '<span class="bc-tip-dim">(' + fmtPct(sum > 0 ? s.value / sum : 0) + ')</span>',
          ev
        );
        canvas.style.cursor = 'pointer';
      } else {
        hideTip();
        canvas.style.cursor = 'default';
      }
    }

    canvas.addEventListener('mousemove', handleMove);
    canvas.addEventListener('mouseleave', function () {
      hoverIdx = -1;
      hideTip();
      canvas.style.cursor = 'default';
      draw();
    });

    bindResize(canvas, draw);
  }

  /* ======================================================================
     8. 版块 4：情绪走势折线图（Canvas）
     ====================================================================== */

  function renderTimeline() {
    var tl = sec('timeline');
    var points = arr(tl.points);
    var gran = str(tl.granularity);
    var granZh = gran === 'week' ? '周' : (gran === 'day' ? '天' : '');

    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title">情绪走势</h2>' +
      '<span class="bc-card-sub">' +
        (points.length
          ? '按' + (granZh || '时间') + '聚合 · ' + esc(str(tl.start)) + ' ~ ' + esc(str(tl.end)) +
            (num(tl.span_days, 0) > 0 ? ' · 跨度 ' + fmtInt(tl.span_days) + ' 天' : '')
          : '无时间数据') +
      '</span></div>' +
      /* 没有时间点时用 DOM 占位替代空白画布 */
      (points.length
        ? '<div class="bc-chart-wrap"><canvas class="bc-canvas" id="bc-timeline"></canvas></div>' +
          '<div class="bc-legend">' +
            '<span class="bc-legend-item"><i class="bc-dot d-bar" style="background:#5b8cc4"></i>评论量（左轴）</span>' +
            '<span class="bc-legend-item"><i class="bc-dot d-neg"></i>负面占比（右轴）</span>' +
          '</div>'
        : '<div class="bc-empty">该语料没有可用的时间信息，无法绘制走势</div>') +
      '</div>';

    return {
      node: sectionNode(html),
      init: function (root) {
        var canvas = root.querySelector('#bc-timeline');
        if (!canvas) return;
        initTimelineChart(canvas, points);
      }
    };
  }

  function initTimelineChart(canvas, points) {
    var hoverIdx = -1;
    var geo = null;

    function draw() {
      var height = (window.innerWidth < 720) ? 220 : 262;
      var p = prepCanvas(canvas, height);
      if (!p) return;
      var ctx = p.ctx, w = p.w, h = p.h;

      if (!points.length) {
        drawPlaceholder(ctx, w, h, '该语料没有可用的时间信息，无法绘制走势');
        geo = null;
        return;
      }

      var padL = 44, padR = 46, padT = 14, padB = 28;
      var plotW = Math.max(10, w - padL - padR);
      var plotH = Math.max(10, h - padT - padB);
      var n = points.length;

      /* x 轴：点少时居中分布，点多时铺满 */
      function xAt(i) {
        return n <= 1 ? padL + plotW / 2 : padL + (plotW * i) / (n - 1);
      }

      /* 左轴：评论量；右轴：负面占比固定 0~1，便于跨语料横向比较 */
      var maxTotal = 0, i;
      for (i = 0; i < n; i++) maxTotal = Math.max(maxTotal, num(points[i].total, 0));
      if (maxTotal <= 0) maxTotal = 1;
      /* 向上取整到「好看」的刻度，避免轴标签出现 137 这种数字 */
      var step = Math.pow(10, Math.floor(Math.log(maxTotal) / Math.LN10));
      var niceMax = Math.ceil(maxTotal / step) * step;
      if (niceMax <= 0) niceMax = 1;

      function yTotal(v) { return padT + plotH - (num(v, 0) / niceMax) * plotH; }
      function yRatio(v) { return padT + plotH - clamp(num(v, 0), 0, 1) * plotH; }

      geo = { padL: padL, padT: padT, plotW: plotW, plotH: plotH, n: n, xAt: xAt };

      /* ---- 网格与左轴刻度 ---- */
      ctx.save();
      ctx.strokeStyle = C.lineSoft;
      ctx.lineWidth = 1;
      ctx.fillStyle = C.ink3;
      ctx.font = '11px ' + FONT;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      var ticks = 4;
      for (i = 0; i <= ticks; i++) {
        var y = padT + (plotH * i) / ticks;
        ctx.beginPath();
        ctx.moveTo(padL, Math.round(y) + 0.5);
        ctx.lineTo(padL + plotW, Math.round(y) + 0.5);
        ctx.stroke();
        ctx.fillText(fmtInt(niceMax * (1 - i / ticks)), padL - 8, y);
      }
      /* ---- 右轴刻度（负面占比）---- */
      ctx.textAlign = 'left';
      for (i = 0; i <= ticks; i++) {
        var yr = padT + (plotH * i) / ticks;
        ctx.fillText(Math.round((1 - i / ticks) * 100) + '%', padL + plotW + 8, yr);
      }
      ctx.restore();

      /* ---- 评论量：面积 + 折线（浅蓝）---- */
      ctx.save();
      var grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
      grad.addColorStop(0, 'rgba(91,140,196,.28)');
      grad.addColorStop(1, 'rgba(91,140,196,.02)');
      ctx.beginPath();
      for (i = 0; i < n; i++) {
        var xt = xAt(i), yt = yTotal(points[i].total);
        if (i === 0) ctx.moveTo(xt, yt); else ctx.lineTo(xt, yt);
      }
      /* 闭合到基线形成面积 */
      ctx.lineTo(xAt(n - 1), padT + plotH);
      ctx.lineTo(xAt(0), padT + plotH);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();

      ctx.beginPath();
      for (i = 0; i < n; i++) {
        var x2 = xAt(i), y2 = yTotal(points[i].total);
        if (i === 0) ctx.moveTo(x2, y2); else ctx.lineTo(x2, y2);
      }
      ctx.strokeStyle = '#5b8cc4';
      ctx.lineWidth = 1.8;
      ctx.lineJoin = 'round';
      ctx.stroke();
      ctx.restore();

      /* ---- 负面占比：折线（红）---- */
      ctx.save();
      ctx.beginPath();
      for (i = 0; i < n; i++) {
        var xr = xAt(i), yr2 = yRatio(points[i].neg_ratio);
        if (i === 0) ctx.moveTo(xr, yr2); else ctx.lineTo(xr, yr2);
      }
      ctx.strokeStyle = C.neg;
      ctx.lineWidth = 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.stroke();

      /* 数据点很多时只画线不画点（点会糊成一片），少于 40 个点才标注 */
      if (n <= 40) {
        ctx.fillStyle = C.neg;
        for (i = 0; i < n; i++) {
          ctx.beginPath();
          ctx.arc(xAt(i), yRatio(points[i].neg_ratio), 2.4, 0, Math.PI * 2);
          ctx.fill();
        }
      }
      ctx.restore();

      /* ---- 悬停参考线 ---- */
      if (hoverIdx >= 0 && hoverIdx < n) {
        ctx.save();
        ctx.strokeStyle = 'rgba(31,35,41,.28)';
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        var xh = Math.round(xAt(hoverIdx)) + 0.5;
        ctx.beginPath();
        ctx.moveTo(xh, padT);
        ctx.lineTo(xh, padT + plotH);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.arc(xAt(hoverIdx), yRatio(points[hoverIdx].neg_ratio), 4, 0, Math.PI * 2);
        ctx.fillStyle = C.neg;
        ctx.fill();
        ctx.strokeStyle = '#fff';
        ctx.lineWidth = 1.5;
        ctx.stroke();
        ctx.restore();
      }

      /* ---- x 轴日期标签：按宽度决定数量，避免文字挤在一起 ---- */
      ctx.save();
      ctx.fillStyle = C.ink3;
      ctx.font = '11px ' + FONT;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      var labelCount = clamp(Math.floor(w / 96), 2, 6);
      var seen = {};
      for (i = 0; i < labelCount; i++) {
        var idx = labelCount === 1 ? 0 : Math.round((n - 1) * i / (labelCount - 1));
        if (seen[idx]) continue;
        seen[idx] = 1;
        var label = str(points[idx].date) || fmtTs(points[idx].ts);
        if (label.length >= 10) label = label.slice(5); // 2026-01-01 → 01-01
        /* 首尾标签贴边对齐，避免超出画布 */
        var tx = xAt(idx);
        ctx.textAlign = (idx === 0 && n > 1) ? 'left'
                     : (idx === n - 1 && n > 1) ? 'right' : 'center';
        if (tx < padL) tx = padL;
        if (tx > padL + plotW) tx = padL + plotW;
        ctx.fillText(label, tx, padT + plotH + 8);
      }
      ctx.restore();
    }

    /** 鼠标 x → 最近的数据点下标 */
    function hitTest(mx) {
      if (!geo) return -1;
      var rel = mx - geo.padL;
      if (geo.n <= 1) return 0;
      var idx = Math.round((rel / geo.plotW) * (geo.n - 1));
      return clamp(idx, 0, geo.n - 1);
    }

    canvas.addEventListener('mousemove', function (ev) {
      var rect = canvas.getBoundingClientRect();
      var idx = hitTest(ev.clientX - rect.left);
      if (idx !== hoverIdx) {
        hoverIdx = idx;
        draw();
      }
      if (idx >= 0) {
        var pt = points[idx];
        var dateLabel = str(pt.date) || fmtTs(pt.ts);
        showTip(
          '<b>' + esc(dateLabel) + '</b><br>' +
          '<span class="bc-tip-dim">评论</span> ' + fmtInt(pt.total) + ' 条<br>' +
          '<span class="bc-tip-dim">负面占比</span> ' + fmtPct(pt.neg_ratio) + '<br>' +
          '<span class="bc-tip-dim">正 ' + fmtInt(pt.pos) + ' / 负 ' + fmtInt(pt.neg) +
          ' / 中 ' + fmtInt(pt.neu) + '</span>',
          ev
        );
      } else {
        hideTip();
      }
    });

    canvas.addEventListener('mouseleave', function () {
      hoverIdx = -1;
      hideTip();
      draw();
    });

    bindResize(canvas, draw);
  }

  /* ======================================================================
     9. 版块 5：词云（Canvas）—— 阿基米德螺旋 + 矩形碰撞
     ====================================================================== */

  /** 取词云数据；若 wordcloud 为空则退化为用 words 派生，保证有图可看 */
  function cloudItems() {
    var wc = arr(DATA.wordcloud).filter(function (d) { return d && str(d.word); });
    if (wc.length) return wc;

    var ws = arr(DATA.words).filter(function (d) { return d && str(d.word); });
    if (!ws.length) return [];
    var maxC = 1;
    ws.forEach(function (d) { maxC = Math.max(maxC, num(d.count, 0)); });
    return ws.slice(0, 80).map(function (d, i) {
      var tilt = num(d.tilt, 0);
      return {
        word: str(d.word),
        count: num(d.count, 0),
        weight: maxC > 0 ? num(d.count, 0) / maxC : 0,
        tone: tilt > 0.05 ? 'pos' : (tilt < -0.05 ? 'neg' : 'neu'),
        rank: i + 1
      };
    });
  }

  function renderWordcloud() {
    var items = cloudItems();
    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title">高频词云</h2>' +
      '<span class="bc-card-sub">字号正比于词权重 · 颜色代表情感倾向 · 悬停查看次数</span></div>' +
      (items.length
        ? '<div class="bc-chart-wrap"><canvas class="bc-canvas" id="bc-cloud"></canvas></div>'
        : '<div class="bc-empty">词云需要至少一个高频词，当前语料没有可用词条</div>') +
      '<div class="bc-legend">' +
        '<span class="bc-legend-item"><i class="bc-dot d-pos"></i>正面语境</span>' +
        '<span class="bc-legend-item"><i class="bc-dot d-neg"></i>负面语境</span>' +
        '<span class="bc-legend-item"><i class="bc-dot d-neu"></i>中性</span>' +
      '</div></div>';

    return {
      node: sectionNode(html),
      init: function (root) {
        var canvas = root.querySelector('#bc-cloud');
        if (!canvas || !items.length) return;
        initWordcloud(canvas, items);
      }
    };
  }

  /**
   * 词云绘制。
   *
   * 布局：阿基米德螺旋 + 轴对齐矩形碰撞检测
   * ---------------------------------------------------------------------
   * 1) 先按权重（即字号）从大到小排序。大词优先布局，而每个词都从画布中心
   *    出发向外搜索，于是大词天然落在中心区域，满足「rank 靠前的词放中心」。
   * 2) 单个词的搜索路径是阿基米德螺旋 r = a·θ（a 为线距系数）：
   *       x = cx + r·cosθ·xStretch
   *       y = cy + r·sinθ
   *    xStretch 按画布宽高比把螺旋横向拉伸成椭圆螺旋，使宽屏容器的左右两侧
   *    也能被有效利用，而不是留下大片空白。
   * 3) 采样点密度：弧长微元 ds = r·dθ，取 dθ = step / r 即可让相邻采样点的
   *    弧长恒为 step。这样中心附近不会漏掉缝隙，外围也不会浪费算力。
   *    r 极小时分母钳制为常数，防止一步跨过中心。
   * 4) 碰撞检测：把已放置的词块（含外边距）视为轴对齐矩形，两个矩形不相交
   *    的判定为 a.x+a.w <= b.x || b.x+b.w <= a.x || a.y+a.h <= b.y ||
   *    b.y+b.h <= a.y。直接两两比较是 O(n²)，这里用均匀网格（cell）建索引，
   *    只比较落在同一格里的矩形，实测 90 个词、每词上千次采样仍在几毫秒内。
   * 5) 单个词最多采样 maxProbe 次，超过就判定「放不下」并丢弃，
   *    避免小词在拥挤画布上把时间耗光。
   */
  function initWordcloud(canvas, items) {
    var laid = [];      // 布局结果：{word, count, tone, x, y, w, h, font, color}
    var hoverIdx = -1;
    var measureCtx = document.createElement('canvas').getContext('2d');

    /** 同一 tone 内做确定性色相/明度抖动，让词云色彩更自然 */
    function toneColor(tone, i) {
      var j = hash01(i * 7 + 3);
      if (tone === 'pos') {
        return 'hsl(' + (142 + (j - 0.5) * 24).toFixed(1) + ',' +
               (40 + j * 20).toFixed(1) + '%,' + (30 + j * 12).toFixed(1) + '%)';
      }
      if (tone === 'neg') {
        return 'hsl(' + (4 + (j - 0.5) * 18).toFixed(1) + ',' +
               (52 + j * 18).toFixed(1) + '%,' + (42 + j * 10).toFixed(1) + '%)';
      }
      return 'hsl(' + (215 + (j - 0.5) * 30).toFixed(1) + ',' +
             (7 + j * 10).toFixed(1) + '%,' + (38 + j * 14).toFixed(1) + '%)';
    }

    /** 颜色加深（悬停高亮用）：把 hsl 的亮度降低一档 */
    function darken(hsl, factor) {
      return String(hsl).replace(/([\d.]+)%\)$/, function (mm, lit) {
        return Math.max(8, num(lit, 40) * factor).toFixed(1) + '%)';
      });
    }

    function draw() {
      var isNarrow = window.innerWidth < 720;
      /* 高度跟随容器宽度：宽屏下若用固定高度，画布会过于扁平（例如 1180×404，
         宽高比接近 2.9），20 个词只能挤在中间一小条里。canvas 的 CSS 高度
         不会反过来影响容器宽度，所以这样取值不会与 ResizeObserver 形成回环。 */
      var cw = canvas.clientWidth ||
               (canvas.parentNode && canvas.parentNode.clientWidth) || 640;
      var height = isNarrow ? 320 : clamp(Math.round(cw * 0.42), 340, 440);
      var p = prepCanvas(canvas, height);
      if (!p) return;
      var ctx = p.ctx, W = p.w, H = p.h;

      /* ---- 只在画布尺寸变化时重新布局，悬停切换只重绘 ---- */
      var sig = W + 'x' + H;
      if (canvas.__bcCloudSig !== sig) {
        canvas.__bcCloudSig = sig;
        laid = layoutCloud(items, W, H, measureCtx);
        canvas.__bcCloud = laid;
      } else {
        laid = canvas.__bcCloud || [];
      }

      if (!laid.length) {
        drawPlaceholder(ctx, W, H, '词云布局失败：当前画布容不下任何词条');
        return;
      }

      /* ---- 绘制：先画普通词，最后画悬停词，保证高亮在最上层 ---- */
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      var i, d;
      for (i = 0; i < laid.length; i++) {
        d = laid[i];
        if (i === hoverIdx) continue;
        ctx.font = d.font;
        ctx.fillStyle = d.color;
        ctx.fillText(d.word, d.cx, d.cy);
      }
      if (hoverIdx >= 0 && hoverIdx < laid.length) {
        d = laid[hoverIdx];
        ctx.save();
        /* 高亮底衬：浅色圆角矩形，让被选中的词从密集文字中跳出来 */
        ctx.fillStyle = 'rgba(255,255,255,.92)';
        roundRect(ctx, d.hx - 5, d.hy - 3, d.hw + 10, d.hh + 6, 5);
        ctx.fill();
        ctx.strokeStyle = 'rgba(31,35,41,.18)';
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.font = d.font;
        ctx.fillStyle = darken(d.color, 0.78);
        ctx.fillText(d.word, d.cx, d.cy);
        ctx.restore();
      }
    }

    /** 执行布局，返回可直接绘制的词块列表 */
    function layoutCloud(list, W, H, mctx) {
      /* 1) 排序：按权重降序，权重相同按次数、再按词长（长的更难放，优先） */
      var sorted = list.slice().sort(function (a, b) {
        var wa = num(a.weight, 0), wb = num(b.weight, 0);
        if (wb !== wa) return wb - wa;
        var ca = num(a.count, 0), cb = num(b.count, 0);
        if (cb !== ca) return cb - ca;
        return str(b.word).length - str(a.word).length;
      });

      var maxWeight = 0;
      sorted.forEach(function (d) { maxWeight = Math.max(maxWeight, num(d.weight, 0)); });
      if (maxWeight <= 0) maxWeight = 1;

      /* 2) 布局容量：按画布面积限制参与布局的词数，避免小画布被塞爆后大面积丢弃 */
      var capacity = clamp(Math.round((W * H) / 4600), 12, 90);
      var candidates = sorted.slice(0, capacity);

      /* 3) 字号区间：由「画布面积 ÷ 词数」反推平均字号，再据此给出上下限。
            这样词少的语料字号大、词多的语料字号小，画布都能填得比较饱满；
            上限同时受画布短边与宽度约束，避免单个词大到根本放不下。
            2.784 ≈ 平均词宽（2.4 个汉字）× 行高系数 1.16。

            注意字号的实际公式是 min + (max-min)·norm^0.8，权重近似均匀时
            其平均值落在区间的 0.75 处而不是中点，也就是实际平均字号约为
            区间基准的 1.36 倍、实际面积约为基准的 1.84 倍。下面的 FILL
            已把这层折算考虑进去。

            另外，螺旋布局铺出来的是「椭圆形」分布，内接椭圆最多只能占矩形
            面积的 π/4 ≈ 78.5%，因此横向铺满率 ≈ √(1.84·FILL / 0.785)。
            FILL 取 0.20 时约为 68%，再往上调字号会明显变大、开始丢词，
            所以这里在「填得饱满」和「不丢词」之间取了 0.20。 */
      var FILL = 0.20;
      var n = Math.max(1, candidates.length);
      var avgFont = Math.sqrt((W * H * FILL) / n / 2.784);
      var maxFont = clamp(avgFont * 1.6, 16, Math.min(64, H * 0.24, W * 0.16));
      var minFont = clamp(avgFont * 0.62, 10, 20);
      if (minFont > maxFont) minFont = Math.max(10, maxFont * 0.6);

      var pad = W < 420 ? 2 : 3;        // 词块之间的最小间距
      var step = 2.5;                    // 螺旋采样步长（像素）
      var tightness = 1.6;               // 螺旋线距系数：r = tightness · θ
      var maxProbe = 3200;               // 单次搜索的最大采样次数

      /* 螺旋椭圆化：横向按画布宽高比拉伸成椭圆螺旋。
         拉伸强度必须大体跟随宽高比——否则宽屏容器（如 1142×440，比值 2.6）
         下每个词都挤在中心附近，左右会留下大片空白。
         这里的分母 1.05 与指数 0.9 是实测调出来的：词云团的外接框能占到
         画布宽度的 85% 以上，同时不至于被拉成一条扁平的细带。 */
      var xStretch = clamp(Math.pow((W / Math.max(1, H)) / 1.05, 0.9), 0.72, 2.8);

      /* 4) 均匀网格索引，加速矩形碰撞查询 */
      var CELL = 36;
      var grid = Object.create(null);

      function cellKey(ix, iy) { return ix + ',' + iy; }

      function gridInsert(r) {
        var x0 = Math.floor(r.x / CELL), x1 = Math.floor((r.x + r.w) / CELL);
        var y0 = Math.floor(r.y / CELL), y1 = Math.floor((r.y + r.h) / CELL);
        for (var ix = x0; ix <= x1; ix++) {
          for (var iy = y0; iy <= y1; iy++) {
            var k = cellKey(ix, iy);
            if (!grid[k]) grid[k] = [];
            grid[k].push(r);
          }
        }
      }

      /** 轴对齐矩形相交（含外边距，因为 w/h 已把 pad 计入） */
      function overlaps(a, b) {
        return !(a.x + a.w <= b.x || b.x + b.w <= a.x ||
                 a.y + a.h <= b.y || b.y + b.h <= a.y);
      }

      function gridHit(r) {
        var x0 = Math.floor(r.x / CELL), x1 = Math.floor((r.x + r.w) / CELL);
        var y0 = Math.floor(r.y / CELL), y1 = Math.floor((r.y + r.h) / CELL);
        for (var ix = x0; ix <= x1; ix++) {
          for (var iy = y0; iy <= y1; iy++) {
            var bucket = grid[cellKey(ix, iy)];
            if (!bucket) continue;
            for (var k = 0; k < bucket.length; k++) {
              if (overlaps(r, bucket[k])) return true;
            }
          }
        }
        return false;
      }

      var cx = W / 2, cy = H / 2;
      var maxR = Math.sqrt(W * W + H * H) / 2 + 40; // 螺旋搜索半径上限
      var out = [];

      for (var i = 0; i < candidates.length; i++) {
        var item = candidates[i];
        var word = str(item.word);
        if (!word) continue;

        /* 5) 字号：用幂函数轻微压缩权重差，既保证「字号随权重单调递增」，
              又避免最低频的词小到看不清。指数取 0.8，接近线性。 */
        var norm = Math.pow(num(item.weight, 0) / maxWeight, 0.8);
        var fontSize = minFont + (maxFont - minFont) * norm;

        var weightCss = norm > 0.55 ? '700' : (norm > 0.25 ? '600' : '500');
        var font = weightCss + ' ' + fontSize.toFixed(1) + 'px ' + FONT;
        mctx.font = font;
        var textW = mctx.measureText(word).width;
        var textH = fontSize * 1.16;

        /* 词块尺寸 = 文字尺寸 + 左右/上下外边距 */
        var bw = textW + pad * 2;
        var bh = textH + pad * 2;
        if (bw > W || bh > H) continue; // 单字就超过画布，直接跳过

        /* 6) 沿阿基米德螺旋向外搜索第一个不碰撞且在画布内的位置 */
        var theta = 0;
        var placedAt = null;
        var probes = 0;
        while (probes < maxProbe) {
          probes++;
          var r = tightness * theta;
          if (r > maxR) break;
          var px = cx + r * Math.cos(theta) * xStretch - bw / 2;
          var py = cy + r * Math.sin(theta) - bh / 2;
          if (px >= 0 && py >= 0 && px + bw <= W && py + bh <= H) {
            var cand = { x: px, y: py, w: bw, h: bh };
            if (!gridHit(cand)) { placedAt = cand; break; }
          }
          /* 恒定弧长推进：dθ = step / r；r 过小时钳制，防止跳过中心区域 */
          theta += step / Math.max(r, 6);
        }
        if (!placedAt) continue; // 放不下就丢弃，不影响其它词

        gridInsert(placedAt);

        /* 记录绘制与命中检测所需的信息（命中区用不含 pad 的紧致矩形，手感更准） */
        out.push({
          word: word,
          count: num(item.count, 0),
          tone: str(item.tone) || 'neu',
          font: font,
          color: toneColor(str(item.tone) || 'neu', i),
          cx: placedAt.x + bw / 2,          // 文字中心（绘制锚点）
          cy: placedAt.y + bh / 2,
          hx: placedAt.x + pad,             // 命中矩形
          hy: placedAt.y + pad,
          hw: textW,
          hh: textH
        });
      }
      return out;
    }

    /** 画布坐标（CSS 像素）→ 命中的词下标 */
    function hitTest(mx, my) {
      for (var i = laid.length - 1; i >= 0; i--) {
        var d = laid[i];
        if (mx >= d.hx && mx <= d.hx + d.hw && my >= d.hy && my <= d.hy + d.hh) return i;
      }
      return -1;
    }

    canvas.addEventListener('mousemove', function (ev) {
      var rect = canvas.getBoundingClientRect();
      var idx = hitTest(ev.clientX - rect.left, ev.clientY - rect.top);
      if (idx !== hoverIdx) {
        hoverIdx = idx;
        draw();
      }
      if (idx >= 0) {
        var d = laid[idx];
        showTip('<b>' + esc(d.word) + '</b> 出现 ' + fmtInt(d.count) + ' 次' +
                '<br><span class="bc-tip-dim">' + esc(TONE_ZH[d.tone] || d.tone) + '语境</span>', ev);
        canvas.style.cursor = 'pointer';
      } else {
        hideTip();
        canvas.style.cursor = 'default';
      }
    });

    canvas.addEventListener('mouseleave', function () {
      hoverIdx = -1;
      hideTip();
      canvas.style.cursor = 'default';
      draw();
    });

    bindResize(canvas, draw);
  }

  /* ======================================================================
     10. 版块 6：主题词对比（正面 / 负面语境高频词）
     ====================================================================== */

  function renderContrast() {
    var ct = sec('contrast');
    var posList = arr(ct.positive);
    var negList = arr(ct.negative);
    if (!posList.length && !negList.length) return null;

    function col(list, title, cls) {
      if (!list.length) {
        return '<div><h3 class="bc-col-title">' + esc(title) + '</h3>' +
               '<div class="bc-empty">暂无数据</div></div>';
      }
      var top = list.slice(0, 15);
      var max = 1;
      top.forEach(function (d) { max = Math.max(max, num(d.count, 0)); });
      var rows = top.map(function (d) {
        var pctW = clamp((num(d.count, 0) / max) * 100, 1.5, 100);
        return '<div class="bc-bar-row">' +
          '<span class="bc-bar-name" title="' + esc(d.word) + '">' + esc(d.word) + '</span>' +
          '<span class="bc-bar-track"><i class="bc-bar-fill ' + cls + '" style="width:' +
            pctW.toFixed(1) + '%"></i></span>' +
          '<span class="bc-bar-count">' + fmtInt(d.count) + '</span>' +
        '</div>';
      }).join('');
      return '<div><h3 class="bc-col-title">' +
             '<i class="bc-dot ' + (cls === 'f-pos' ? 'd-pos' : 'd-neg') + '"></i>' +
             esc(title) + '</h3><div class="bc-bars">' + rows + '</div></div>';
    }

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">主题词对比</h2>' +
        '<span class="bc-card-sub">条形长度表示该词在本语境下的出现次数（各自归一化）</span></div>' +
        '<div class="bc-cols">' +
          col(posList, '正面语境高频词', 'f-pos') +
          col(negList, '负面语境高频词', 'f-neg') +
        '</div>' +
      '</div>'
    );
  }

  /* ======================================================================
     11. 版块 7：高频词表
     ====================================================================== */

  function renderWords() {
    var words = arr(DATA.words);
    if (!words.length) return null;

    var TOP = 80;
    var list = words.slice(0, TOP);
    var rows = list.map(function (d) {
      var tilt = num(d.tilt, 0);
      var markPct = clamp((tilt + 1) / 2 * 100, 0, 100);
      var tone = scoreTone(tilt);
      return '<tr>' +
        '<td class="bc-td-main">' + esc(d.word) + '</td>' +
        '<td class="bc-td-num">' + fmtInt(d.count) + '</td>' +
        '<td class="bc-td-num bc-c-pos">' + fmtInt(d.pos) + '</td>' +
        '<td class="bc-td-num bc-c-neg">' + fmtInt(d.neg) + '</td>' +
        '<td><span class="bc-tilt"><i class="bc-tilt-mark" style="left:' +
          markPct.toFixed(1) + '%"></i></span></td>' +
        '<td class="bc-td-num bc-c-' + tone + '" style="width:4.5em">' +
          fmtSigned(tilt, 2) + '</td>' +
      '</tr>';
    }).join('');

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">高频词表</h2>' +
        '<span class="bc-card-sub">共 ' + fmtInt(words.length) + ' 个词' +
          (words.length > TOP ? ' · 仅显示前 ' + TOP + ' 个' : '') +
        '</span></div>' +
        '<div class="bc-tbl-scroll"><table class="bc-tbl">' +
          '<thead><tr>' +
            '<th>词</th><th class="bc-th-num">总次数</th>' +
            '<th class="bc-th-num">正面次数</th><th class="bc-th-num">负面次数</th>' +
            '<th>情感倾向</th><th class="bc-th-num">倾向值</th>' +
          '</tr></thead>' +
          '<tbody>' + rows + '</tbody>' +
        '</table></div>' +
      '</div>'
    );
  }

  /* ======================================================================
     12. 版块 8：黑话命中排行（带分类筛选）
     ====================================================================== */

  function renderSlang() {
    var slang = arr(DATA.slang);
    if (!slang.length) return null;

    /* 按分类统计，用于筛选 chip */
    var cats = [];
    var catCount = Object.create(null);
    slang.forEach(function (d) {
      var c = str(d.category) || '未分类';
      if (!catCount[c]) { catCount[c] = 0; cats.push(c); }
      catCount[c]++;
    });

    var chips = ['<button type="button" class="bc-chip is-active" data-cat="*">全部' +
                 '<span class="bc-chip-n">' + slang.length + '</span></button>'];
    cats.forEach(function (c) {
      chips.push('<button type="button" class="bc-chip" data-cat="' + esc(c) + '">' +
                 esc(c) + '<span class="bc-chip-n">' + catCount[c] + '</span></button>');
    });

    var rows = slang.map(function (d) {
      var irony = d.irony === true;
      var polarity = num(d.polarity, 0);
      var pTone = scoreTone(polarity);
      /* 强度 weight 归一到 0~1，用迷你条展示 */
      var strength = clamp(num(d.weight, 0), 0, 1);
      return '<tr class="bc-slang-row" data-cat="' + esc(str(d.category) || '未分类') + '">' +
        '<td class="bc-td-main"><span class="bc-tag ' + (irony ? 't-irony' : 't-' + pTone) + '">' +
          esc(d.term) + '</span></td>' +
        '<td class="bc-c-muted">' + esc(str(d.category) || '未分类') + '</td>' +
        '<td class="bc-td-num bc-c-' + pTone + '">' + fmtSigned(polarity, 2) + '</td>' +
        '<td><span class="bc-mini"><i class="m-' +
          (strength > 0.66 ? 's3' : (strength > 0.33 ? 's2' : 's1')) +
          '" style="width:' + (strength * 100).toFixed(0) + '%"></i></span></td>' +
        '<td class="bc-td-num">' + fmtInt(d.count) + '</td>' +
        '<td class="bc-td-num">' + fmtInt(d.likes) + '</td>' +
      '</tr>';
    }).join('');

    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title bc-t-irony">关键词命中排行</h2>' +
      '<span class="bc-card-sub">带紫色星形标记的词被判定为疑似阴阳怪气</span></div>' +
      '<div class="bc-chips">' + chips.join('') + '</div>' +
      '<div class="bc-tbl-scroll"><table class="bc-tbl">' +
        '<thead><tr>' +
          '<th>命中词</th><th>分类</th><th class="bc-th-num">极性</th>' +
          '<th>强度</th><th class="bc-th-num">出现次数</th><th class="bc-th-num">累计点赞</th>' +
        '</tr></thead>' +
        '<tbody>' + rows + '</tbody>' +
      '</table></div>' +
      '<div class="bc-legend" id="bc-slang-empty" style="display:none">' +
        '<span>该分类下没有命中的词</span></div>' +
      '</div>';

    return {
      node: sectionNode(html),
      init: function (root) {
        var chipsBox = root.querySelector('.bc-chips');
        var tableRows = root.querySelectorAll('.bc-slang-row');
        var emptyEl = root.querySelector('#bc-slang-empty');
        if (!chipsBox) return;
        /* 事件委托：点击 chip 过滤表格行（避免给每个按钮单独绑事件） */
        chipsBox.addEventListener('click', function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest('.bc-chip') : null;
          if (!btn) return;
          var cat = btn.getAttribute('data-cat') || '*';
          var btns = chipsBox.querySelectorAll('.bc-chip');
          for (var i = 0; i < btns.length; i++) {
            btns[i].classList.toggle('is-active', btns[i] === btn);
          }
          var shown = 0;
          for (var j = 0; j < tableRows.length; j++) {
            var match = (cat === '*') || (tableRows[j].getAttribute('data-cat') === cat);
            tableRows[j].style.display = match ? '' : 'none';
            if (match) shown++;
          }
          if (emptyEl) emptyEl.style.display = shown ? 'none' : '';
        });
      }
    };
  }

  /* ======================================================================
     13. 版块 9：热议游戏 / 角色 / 厂商
     ====================================================================== */

  /* ======================================================================
     话题情绪（方面级分析）

     把情绪归因到具体话题上——「负面占 8%」没法行动，但「谈到长生的评论
     负面 30%」可以直接指出问题在哪。这是从统计到洞察的关键一步。
     只有提及次数足够的话题才显示，避免小样本噪声。
     ====================================================================== */
  function renderAspects() {
    var list = arr(DATA.aspects).filter(function (d) {
      return num(d.count, 0) >= 6;
    });
    if (!list.length) return null;

    var byScore = list.slice().sort(function (a, b) {
      return num(a.avg_score, 0) - num(b.avg_score, 0);
    });
    var worst = byScore.slice(0, 6);
    var best = byScore.slice(-6).reverse();

    function chip(d) {
      var score = num(d.avg_score, 0);
      var tone = scoreTone(score);
      var kind = d.is_entity ? '专名' : '话题';
      return '<div class="bc-aspect">' +
        '<div class="bc-aspect-head">' +
          '<span class="bc-aspect-name">' + esc(str(d.name)) + '</span>' +
          '<span class="bc-aspect-kind">' + kind + '</span>' +
        '</div>' +
        '<div class="bc-aspect-score" style="color:' + esc(scoreColor(score)) + '">' +
          fmtSigned(score, 2) + '</div>' +
        '<div class="bc-aspect-meta">' + fmtInt(d.count) + ' 条提及 · ' +
          '正 ' + fmtPct(num(d.pos_ratio, 0)) + ' / 负 ' + fmtPct(num(d.neg_ratio, 0)) +
        '</div>' +
        '<div class="bc-stack bc-aspect-bar">' +
          '<i class="s-pos" style="width:' + (num(d.pos_ratio, 0) * 100).toFixed(1) + '%"></i>' +
          '<i class="s-neg" style="width:' + (num(d.neg_ratio, 0) * 100).toFixed(1) + '%"></i>' +
          '<i class="s-neu" style="width:' + ((1 - num(d.pos_ratio, 0) - num(d.neg_ratio, 0)) * 100).toFixed(1) + '%"></i>' +
        '</div>' +
      '</div>';
    }

    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title">话题情绪</h2>' +
      '<span class="bc-card-sub">把情绪归因到**具体话题**上——' +
      '「聊聊什么的时候大家在夸 / 在骂」。提及少于 6 条的不显示，避免小样本噪声。</span></div>' +
      '<div class="bc-aspect-cols">' +
        '<div class="bc-aspect-col">' +
          '<h3 class="bc-aspect-h bc-h-neg">需要关注（情绪偏负）</h3>' +
          worst.map(chip).join('') +
        '</div>' +
        '<div class="bc-aspect-col">' +
          '<h3 class="bc-aspect-h bc-h-pos">表现良好（情绪偏正）</h3>' +
          best.map(chip).join('') +
        '</div>' +
      '</div>' +
    '</div>';

    return sectionNode(html);
  }

  function renderEntities() {
    var ents = sec('entities');
    var keys = Object.keys(ents).filter(function (k) {
      return arr(ents[k]).length > 0;
    });
    if (!keys.length) return null;

    /* 排序偏好：游戏/角色/厂商优先，其余按字母序排在后面 */
    var pref = ['游戏', '角色', '厂商'];
    keys.sort(function (a, b) {
      var ia = pref.indexOf(a), ib = pref.indexOf(b);
      if (ia < 0) ia = 99;
      if (ib < 0) ib = 99;
      return ia - ib;
    });

    var cols = keys.map(function (k) {
      var list = arr(ents[k]).slice(0, 12);
      var rows = list.map(function (d) {
        /* 提及次数过少时**不显示**情绪均值：那只是少数几条评论的情绪，
           把它读成「对该对象的评价」会严重误导（例如某个游戏只被提过 2 次、
           恰好那 2 条在抱怨，就会显示成一个很负的分数）。 */
        var lowSample = d.low_sample === true || d.avg_score === null ||
                        typeof d.avg_score === 'undefined';
        var score = lowSample ? 0 : num(d.avg_score, 0);
        var tone = scoreTone(score);
        var markPct = clamp((score + 1) / 2 * 100, 0, 100);
        var negR = ratioOf(d.neg_ratio, d.neg, num(d.count, 0));
        var scoreHtml = lowSample
          ? '<span class="bc-gauge-val" style="color:#9aa0a6">样本过少</span>'
          : '<span class="bc-gauge-val" style="color:' + esc(scoreColor(score)) + '">' +
            fmtSigned(score, 2) + '</span>';
        return '<div class="bc-entity">' +
          '<div class="bc-entity-head">' +
            '<span class="bc-entity-name" title="' + esc(d.name) + '">' + esc(d.name) + '</span>' +
            '<span class="bc-entity-count">提及 ' + fmtInt(d.count) + ' 次</span>' +
          '</div>' +
          (lowSample ? '' :
            '<div class="bc-gauge"><i class="bc-gauge-mark g-' + tone + '" style="left:' +
              markPct.toFixed(1) + '%"></i></div>') +
          '<div class="bc-entity-foot">' +
            '<span>评论情绪 ' + scoreHtml + '</span>' +
            '<span>负面占比 ' + fmtPct(negR) + '</span>' +
            (num(d.neg_likes, 0) > 0 ? '<span>负面赞 ' + fmtInt(d.neg_likes) + '</span>' : '') +
          '</div>' +
        '</div>';
      }).join('');
      var iconCls = k === '游戏' ? 'd-neg' : (k === '角色' ? 'd-pos' : 'd-neu');
      return '<div><h3 class="bc-col-title"><i class="bc-dot ' + iconCls + '"></i>' +
             esc(k) + '</h3>' + rows + '</div>';
    }).join('');

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">热议实体</h2>' +
        '<span class="bc-card-sub">「评论情绪」= <b>提到该词的那些评论</b>平均有多正/多负，' +
        '反映的是评论者的情绪，<b>不是对该对象本身的评价</b>' +
        '（专名本身不带褒贬，词库中极性恒为 0）。提及次数过少时不显示均值。</span></div>' +
        '<div class="bc-cols">' + cols + '</div>' +
      '</div>'
    );
  }

  /* ======================================================================
     14b. 版块 10：话题聚类（社区在聊什么）
     ====================================================================== */

  /** 一条「引文」式样的小块：情绪标签 + 正文 + 可选点赞数 */
  function quoteLine(label, text, like) {
    return '<div class="bc-quote">' +
             '<span class="bc-quote-tag">' + esc(TONE_ZH[label] || label) + '</span>' +
             esc(str(text)) +
             (num(like, 0) > 0
               ? '<span class="bc-quote-like">' + fmtInt(like) + ' 赞</span>' : '') +
           '</div>';
  }

  /** 一条横向占比条（宽度与颜色都由数据决定，不依赖颜色类名） */
  function ratioBar(name, ratio, color) {
    var pct = Math.max(0, Math.min(1, num(ratio, 0))) * 100;
    return '<div class="bc-bar-row">' +
             '<span class="bc-bar-name">' + esc(name) + '</span>' +
             '<span class="bc-bar-track"><i class="bc-bar-fill" style="width:' +
               pct.toFixed(1) + '%;background:' + color + '"></i></span>' +
             '<span class="bc-bar-count">' + fmtPct(ratio) + '</span>' +
           '</div>';
  }

  function renderTopics() {
    var list = arr(DATA.topics);
    if (!list.length) return null;
    var blocks = list.map(function (t) {
      var words = arr(t.words).slice(0, 8).map(function (w) {
        return '<span class="bc-chip">' + esc(w.word) + '</span>';
      }).join('');
      var samples = arr(t.samples).map(function (s) {
        return quoteLine(s.label, s.text, s.like);
      }).join('');
      return '<div class="bc-topic">' +
               '<div class="bc-topic-head">' +
                 '<b class="bc-topic-name">' + esc(t.label) + '</b>' +
                 '<span class="bc-topic-meta">' + fmtInt(t.size) + ' 条 · 占比 ' +
                   fmtPct(t.share) + ' · 情绪均分 ' + fmtSigned(t.avg_score, 3) + '</span>' +
               '</div>' +
               '<div class="bc-bars">' +
                 ratioBar('正面', t.pos_ratio, C.pos) +
                 ratioBar('负面', t.neg_ratio, C.neg) +
               '</div>' +
               '<div class="bc-chips">' + words + '</div>' +
               samples +
             '</div>';
    }).join('');
    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">话题聚类</h2>' +
        '<span class="bc-card-sub">按用词相似度把评论聚成若干话题（TF-IDF + K-Means，纯本地计算）。' +
        '词频表只说得出「某词出现多少次」，话题聚类能看出<b>有哪几拨人在聊不同的事、各自情绪如何</b>。</span></div>' +
        blocks +
      '</div>'
    );
  }

  /* ======================================================================
     14b2. 版块：节奏（集体对抗行为）

     与「情绪分布」的区别：情绪判定回答「这条评论是正是负」，节奏回答
     「这个评论区有没有被带节奏、对手盘是谁、从哪一刻开始」。
     它的信号全部来自群体指称词、阵营并提与时间聚集，**不经过情绪模型**，
     因此不受标注量限制（见 bclens/analysis/rhythm.py）。
     ====================================================================== */

  function renderRhythm() {
    var r = DATA.rhythm || {};
    if (!r.conflict_count) return null;

    var lvColor = r.index >= 3 ? C.neg : (r.index >= 1.5 ? '#d98c00' : C.neu);
    var pairs = arr(r.opponent_pairs).map(function (p) {
      return '<span class="bc-chip">' + esc(p.a) + ' × ' + esc(p.b) +
             ' <b>' + fmtInt(p.count) + '</b></span>';
    }).join('');
    var hours = arr(r.burst_hours).slice(0, 4).map(function (b) {
      return '<div class="bc-topic">' +
               '<div class="bc-topic-head">' +
                 '<b class="bc-topic-name">' + esc(b.hour) + '</b>' +
                 '<span class="bc-topic-meta">该时段 ' + fmtInt(b.total) +
                 ' 条中对抗 ' + fmtInt(b.conflict) + ' 条 · 基线期望 ' +
                 num(b.expected, 0).toFixed(1) + ' · 抬升 ' +
                 num(b.lift, 0).toFixed(1) + ' 倍</span>' +
               '</div></div>';
    }).join('');
    var samples = arr(r.samples).slice(0, 6).map(function (s) {
      return quoteLine(s.hour, s.text, s.like);
    }).join('');

    // 时间线：对抗占比的柱状图，高亮超过基线的桶（这正是"节奏窗口"）
    var tl = arr(r.timeline);
    var W = 760, H = 130, barW, bars = '', hot = 0, i, d, hgt, ratio;
    if (tl.length) {
      barW = W / tl.length;
      for (i = 0; i < tl.length; i += 1) {
        d = tl[i];
        ratio = num(d.ratio, 0);
        if (ratio > num(r.density, 0) * 1.5 && num(d.conflict, 0) >= 2) { hot += 1; }
        hgt = Math.min(H, ratio * H * 6);
        bars += '<rect x="' + (i * barW).toFixed(2) + '" y="' +
                (H - hgt).toFixed(2) + '" width="' +
                Math.max(0.8, barW - 0.4).toFixed(2) + '" height="' +
                hgt.toFixed(2) + '" fill="' +
                (num(d.conflict, 0) >= 3 ? C.neg : '#c9ccd2') + '"></rect>';
      }
    }
    var tlTitle = tl.length
      ? '<div class="bc-topic-meta" style="margin-top:10px">对抗占比时间线（按' +
        (r.time_bucket === 'day' ? '天' : '小时') + '，共 ' + fmtInt(tl.length) +
        ' 个时间点' + (hot ? '，其中 ' + fmtInt(hot) + ' 个时段明显高于基线' : '') +
        '）</div>'
      : '';

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">节奏雷达</h2>' +
        '<span class="bc-card-sub">把「带节奏」量化：<b>对抗密度</b>（群体指称与阵营并提）×' +
        '<b>时间集中度</b>（对抗是均匀散布还是集中在少数时段）。' +
        '关键区别——对抗评论多但散布全程是<b>日常互撕</b>，' +
        '对抗评论集中爆发才是<b>被带节奏</b>。</span></div>' +
        '<div style="font-size:26px;font-weight:700;color:' + lvColor + '">' +
          num(r.index, 0).toFixed(2) +
          '<span style="font-size:14px;font-weight:400;margin-left:8px">' +
          esc(r.level || '') + '</span></div>' +
        '<div class="bc-bars">' +
          ratioBar('对抗密度', r.density, C.neg) +
          ratioBar('时间集中度', r.concentration, '#d98c00') +
        '</div>' +
        '<div class="bc-topic-meta">阵营 ' + fmtInt(r.diversity) + ' 个 ｜ 峰值时段是均值的 ' +
          num(r.peak_lift, 0).toFixed(1) + ' 倍 ｜ 基尼系数 ' +
          num(r.gini, 0).toFixed(2) + ' ｜ 对抗型 ' + fmtInt(r.conflict_count) +
          ' 条 / 共 ' + fmtInt(r.total) + ' 条</div>' +
        tlTitle +
        (bars ? '<svg viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
                '" preserveAspectRatio="none" style="display:block;margin-top:6px">' +
                bars + '</svg>' : '') +
        '<div class="bc-chips" style="margin-top:10px">' + pairs + '</div>' +
        hours + samples +
      '</div>'
    );
  }

  /* ======================================================================
     14c. 版块 11：争议楼（哪里吵起来了）
     ====================================================================== */

  function renderControversy() {
    var list = arr(DATA.controversy);
    if (!list.length) return null;
    var blocks = list.map(function (c) {
      var replies = arr(c.top_replies).map(function (s) {
        return quoteLine(s.label, s.text, s.like);
      }).join('');
      return '<div class="bc-topic">' +
               '<div class="bc-topic-head">' +
                 '<b class="bc-topic-name">' + esc(str(c.root_text) || '（一级评论缺失）') + '</b>' +
                 '<span class="bc-topic-meta">' + fmtInt(c.reply_count) + ' 条回复 · 对立度 ' +
                   (num(c.opposition, 0) * 100).toFixed(0) + '% · 争议分 ' +
                   num(c.controversy, 0).toFixed(2) + '</span>' +
               '</div>' +
               '<div class="bc-topic-meta">正面 ' + fmtInt(c.pos) +
                 ' ｜ 负面 ' + fmtInt(c.neg) + ' ｜ 中性 ' + fmtInt(c.neu) +
                 ' ｜ 楼内情绪均分 ' + fmtSigned(c.avg_score, 3) + '</div>' +
               replies +
             '</div>';
    }).join('');
    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">争议楼</h2>' +
        '<span class="bc-card-sub">争议分 = 对立度 × log(1 + 回复数)，其中对立度取 ' +
        'min(正, 负) / (正 + 负)。一条一级评论下正负回复都有，说明这里存在<b>真实分歧</b>，' +
        '比全局「负面占 5%」这类数字更有行动价值。</span></div>' +
        blocks +
      '</div>'
    );
  }

  /* ======================================================================
     14d. 版块 12：情绪突变点（何时翻车 / 好转）
     ====================================================================== */

  function renderShifts() {
    var list = arr(DATA.shifts);
    if (!list.length) return null;
    var blocks = list.map(function (s) {
      var worsen = str(s.direction) === 'worsen';
      var before = num(s.before_neg_ratio, 0);
      var after = num(s.after_neg_ratio, 0);
      var samples = arr(s.samples).map(function (x) {
        return quoteLine(x.label, x.text, x.like);
      }).join('');
      return '<div class="bc-topic">' +
               '<div class="bc-topic-head">' +
                 '<b class="bc-topic-name">' + esc(str(s.time)) + '</b>' +
                 '<span class="bc-topic-meta">' +
                   (worsen ? '负面占比上升' : '负面占比下降') + ' ' +
                   fmtPct(before) + ' → ' + fmtPct(after) +
                   '（z = ' + num(s.z, 0).toFixed(2) + '，' +
                   fmtInt(s.before_count) + ' → ' + fmtInt(s.after_count) + ' 条）' +
                 '</span>' +
               '</div>' +
               '<div class="bc-bars">' +
                 ratioBar('变化前', before, C.neg) +
                 ratioBar('变化后', after, C.neg) +
               '</div>' +
               samples +
             '</div>';
    }).join('');
    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">情绪突变点</h2>' +
        '<span class="bc-card-sub">按时间等频分箱后比较相邻窗口的负面占比，' +
        '用两比例检验判定显著性（幅度 ≥ 2% 且 |Δ| ≥ 2 个标准误）。' +
        '用来定位<b>口碑反转 / 翻车</b>发生在哪一刻。</span></div>' +
        blocks +
      '</div>'
    );
  }

  /* ======================================================================
     14. 版块 10：代表性评论（标签页）
     ====================================================================== */

  /** 渲染一条评论文本块：url 非空时可点击跳转 */
  function commentBody(d) {
    var content = str(d.content) || '（正文为空）';
    var url = str(d.url);
    if (url) {
      return '<a class="bc-cmt-body" href="' + esc(url) +
             '" target="_blank" rel="noopener noreferrer">' + esc(content) + '</a>';
    }
    return '<div class="bc-cmt-body">' + esc(content) + '</div>';
  }

  function renderSamples() {
    var samples = sec('samples');
    var tabs = [];
    var panels = [];

    SAMPLE_TABS.forEach(function (key, idx) {
      var list = arr(samples[key]);
      var zh = TONE_ZH[key];
      tabs.push('<button type="button" class="bc-tab' + (idx === 0 ? ' is-active tab-' + key : '') +
                '" data-tab="' + key + '">' + esc(zh) +
                '<span class="bc-tab-n">' + list.length + '</span></button>');
    });

    var hasAny = false;
    SAMPLE_TABS.forEach(function (key, idx) {
      var list = arr(samples[key]);
      if (list.length) hasAny = true;
      var body;
      if (!list.length) {
        body = '<div class="bc-empty">该类别暂无代表性评论</div>';
      } else {
        body = list.map(function (d) {
          var score = num(d.score, 0);
          var irony = num(d.irony, 0);
          var hits = arr(d.hits);
          var tags = hits.length
            ? '<div class="bc-tag-list" style="margin-top:8px">' +
              hits.map(function (t) { return '<span class="bc-tag t-irony">' + esc(t) + '</span>'; }).join('') +
              '</div>'
            : '';
          var explain = str(d.explain)
            ? '<div class="bc-explain"><span class="bc-explain-key">判定依据：</span>' +
              esc(d.explain) + '</div>'
            : '';
          return '<div class="bc-cmt bc-edge e-' + key + '">' +
            commentBody(d) +
            '<div class="bc-cmt-meta">' +
              '<span class="bc-cmt-user">' + esc(str(d.uname) || '匿名用户') + '</span>' +
              '<span class="bc-cmt-like">' + fmtInt(d.like) + '</span>' +
              '<span class="bc-cmt-score" style="color:' + esc(scoreColor(score)) + '">情绪 ' +
                fmtSigned(score, 2) + '</span>' +
              (num(d.intensity, 0) > 0
                ? '<span style="color:' + C.warn + '">强度 ' +
                  fmtPct(num(d.intensity, 0)) + '</span>' : '') +
              (irony > 0 ? '<span style="color:' + C.irony + '">阴阳度 ' + fmtSigned(irony, 2) + '</span>' : '') +
              (str(d.time) ? '<span>' + esc(d.time) + '</span>' : '') +
            '</div>' +
            tags + explain +
          '</div>';
        }).join('');
      }
      panels.push('<div class="bc-tab-panel' + (idx === 0 ? ' is-active' : '') +
                  '" data-panel="' + key + '">' + body + '</div>');
    });

    if (!hasAny) return null;

    var html = '<div class="bc-card">' +
      '<div class="bc-card-head"><h2 class="bc-card-title">代表性评论</h2>' +
      '<span class="bc-card-sub">按情绪强度与点赞数挑选 · 点击正文可跳转原帖</span></div>' +
      '<div class="bc-tabs">' + tabs.join('') + '</div>' +
      panels.join('') +
      '</div>';

    return {
      node: sectionNode(html),
      init: function (root) {
        var tabsBox = root.querySelector('.bc-tabs');
        if (!tabsBox) return;
        tabsBox.addEventListener('click', function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest('.bc-tab') : null;
          if (!btn) return;
          var key = btn.getAttribute('data-tab');
          var allTabs = tabsBox.querySelectorAll('.bc-tab');
          for (var i = 0; i < allTabs.length; i++) {
            var on = allTabs[i] === btn;
            allTabs[i].classList.toggle('is-active', on);
            /* 激活态的语义色类需要同步切换 */
            allTabs[i].className = 'bc-tab' + (on ? ' is-active tab-' + allTabs[i].getAttribute('data-tab') : '');
          }
          var allPanels = root.querySelectorAll('.bc-tab-panel');
          for (var j = 0; j < allPanels.length; j++) {
            allPanels[j].classList.toggle('is-active', allPanels[j].getAttribute('data-panel') === key);
          }
        });
      }
    };
  }

  /* ======================================================================
     15. 版块 11：高赞评论榜
     ====================================================================== */

  function renderTopLiked() {
    var list = arr(DATA.top_liked);
    if (!list.length) return null;

    /* 后端一般已排序，这里再排一次保证顺序稳定 */
    var sorted = list.slice().sort(function (a, b) { return num(b.like, 0) - num(a.like, 0); });

    var rows = sorted.slice(0, 30).map(function (d, i) {
      var label = str(d.label);
      var tone = (label === 'pos' || label === 'neg' || label === 'neu') ? label : scoreTone(d.score);
      var rankCls = i < 3 ? ' r' + (i + 1) : '';
      return '<div class="bc-rank bc-edge e-' + tone + '">' +
        '<span class="bc-rank-no' + rankCls + '">' + (i + 1) + '</span>' +
        '<div class="bc-rank-main">' +
          '<div class="bc-rank-text">' + esc(str(d.content) || '（正文为空）') + '</div>' +
          '<div class="bc-rank-meta">' +
            '<span>' + esc(str(d.uname) || '匿名用户') + '</span>' +
            '<span class="bc-cmt-like">' + fmtInt(d.like) + '</span>' +
            '<span class="bc-tag t-' + tone + '">' + esc(TONE_ZH[tone] || tone) + '</span>' +
            '<span style="color:' + esc(scoreColor(d.score)) + '">' + fmtSigned(d.score, 2) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>';
    }).join('');

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">高赞评论榜</h2>' +
        '<span class="bc-card-sub">按点赞数降序 · 共 ' + fmtInt(list.length) + ' 条</span></div>' +
        rows +
      '</div>'
    );
  }

  /* ======================================================================
     16. 版块 12：数据来源分布（多于 1 项才显示）
     ====================================================================== */

  function renderSources() {
    var list = arr(DATA.sources);
    if (list.length <= 1) return null;

    var rows = list.map(function (d) {
      var pos = num(d.pos, 0), neg = num(d.neg, 0), neu = num(d.neu, 0);
      var total = num(d.total, 0);
      var base = total > 0 ? total : (pos + neg + neu);
      if (base <= 0) base = 1;
      var negR = ratioOf(d.neg_ratio, neg, total || base);
      var score = num(d.avg_score, 0);
      var src = str(d.source).toLowerCase();
      var srcZh = (src === 'bilibili' || src === 'bili') ? 'B 站'
                : (src === 'tieba' ? '贴吧' : src);
      return '<div class="bc-src">' +
        '<div class="bc-src-head">' +
          '<span class="bc-src-name" title="' + esc(d.container) + '">' +
            esc(str(d.container) || '未命名容器') +
            (srcZh ? ' <span class="bc-badge bc-badge-plain" style="height:18px;font-size:11px">' +
                     esc(srcZh) + '</span>' : '') +
          '</span>' +
          '<span class="bc-src-total">' + fmtInt(total || base) + ' 条</span>' +
        '</div>' +
        '<div class="bc-stack">' +
          '<i class="s-pos" style="width:' + ((pos / base) * 100).toFixed(2) + '%"></i>' +
          '<i class="s-neg" style="width:' + ((neg / base) * 100).toFixed(2) + '%"></i>' +
          '<i class="s-neu" style="width:' + ((neu / base) * 100).toFixed(2) + '%"></i>' +
        '</div>' +
        '<div class="bc-src-foot">' +
          '<span>负面占比 <b style="color:' + C.neg + '">' + fmtPct(negR) + '</b></span>' +
          '<span>平均情绪 <b style="color:' + esc(scoreColor(score)) + '">' +
            fmtSigned(score, 2) + '</b></span>' +
          '<span>正 ' + fmtInt(pos) + ' / 负 ' + fmtInt(neg) + ' / 中 ' + fmtInt(neu) + '</span>' +
        '</div>' +
      '</div>';
    }).join('');

    return sectionNode(
      '<div class="bc-card">' +
        '<div class="bc-card-head"><h2 class="bc-card-title">数据来源分布</h2>' +
        '<span class="bc-card-sub">本次分析合并了 ' + list.length + ' 个来源容器</span></div>' +
        rows +
      '</div>'
    );
  }

  /* ======================================================================
     17. 版块 13：页脚（词库规模 + 免责声明）
     ====================================================================== */

  function renderFooter() {
    var ls = sec('lexicon_stats');
    var stats = [];
    /* 判定口径必须写在页脚：不同语料类型用的阈值不同，
       不放出来，两份报告的数字就不能直接比较。 */
    var presetLabels = {
      discussion: '讨论 / 争议 / 黑话',
      review: '评价 / 商品 / 服务'
    };
    if (str(DATA.preset)) {
      var th = DATA.thresholds || {};
      stats.push('判定口径 <b>' + esc(presetLabels[DATA.preset] || DATA.preset) +
        '</b>' +
        (num(th.neg, 0) > 0
          ? '（阈值 负 ' + Number(th.neg).toFixed(3) +
            ' / 正 ' + Number(th.pos || 0).toFixed(3) + '）'
          : ''));
    }
    if (num(ls.entries, 0) > 0) stats.push('词条 <b>' + fmtInt(ls.entries) + '</b>');
    if (num(ls.forms, 0) > 0) stats.push('词形 <b>' + fmtInt(ls.forms) + '</b>');
    if (num(ls.irony, 0) > 0) stats.push('阴阳怪气 <b>' + fmtInt(ls.irony) + '</b>');
    if (num(ls.positive, 0) > 0) stats.push('正面 <b>' + fmtInt(ls.positive) + '</b>');
    if (num(ls.negative, 0) > 0) stats.push('负面 <b>' + fmtInt(ls.negative) + '</b>');
    if (num(ls.neutral, 0) > 0) stats.push('中性 <b>' + fmtInt(ls.neutral) + '</b>');
    if (str(DATA.backend)) stats.push('分词后端 <b>' + esc(DATA.backend) + '</b>');
    if (str(DATA.generated_at)) stats.push('生成于 <b>' + esc(DATA.generated_at) + '</b>');

    /* 分类词数：按数量降序取前 12 个，用标签云形式展示 */
    var cats = sec('lexicon_stats').categories || {};
    var catKeys = Object.keys(cats);
    var catTags = '';
    if (catKeys.length) {
      catKeys.sort(function (a, b) { return num(cats[b], 0) - num(cats[a], 0); });
      catTags = '<div class="bc-tag-list" style="margin-bottom:12px">' +
        catKeys.slice(0, 12).map(function (k) {
          return '<span class="bc-tag">' + esc(k) +
                 '<b style="margin-left:2px">' + fmtInt(cats[k]) + '</b></span>';
        }).join('') + '</div>';
    }

    return sectionNode(
      '<div class="bc-footer">' +
        (stats.length ? '<div class="bc-foot-stats">' +
          stats.map(function (s) { return '<span>' + s + '</span>'; }).join('') +
          '</div>' : '') +
        catTags +
        '<div class="bc-disclaimer">' +
          '<strong>免责声明：</strong>本工具仅用于公开语料的语言学与舆情研究，' +
          '所有情绪判定均由本地词库与规则自动完成，可能存在误判，结论仅供参考。' +
          '请遵守目标平台的使用条款，不要将分析结果用于人身攻击、人肉搜索或任何侵犯他人权益的用途。' +
        '</div>' +
      '</div>'
    );
  }

  /* ======================================================================
     18. 渲染调度
     ====================================================================== */

  /** 单块渲染失败时只记录日志，不影响其它版块 */
  function guard(name, fn) {
    try {
      return fn();
    } catch (e) {
      if (window.console && console.error) {
        console.error('[bclens] 版块渲染失败：' + name, e);
      }
      return null;
    }
  }

  /**
   * 数据完全缺失时的友好提示（替代白屏）。
   * 容器元素必须由调用方显式传入——如果在这里引用外层的 app 变量，
   * 一旦该变量未在当前作用域声明就会抛 ReferenceError，
   * 反而把「友好提示」变成真正的白屏。
   */
  function renderFatal(appEl, message, detail) {
    if (!appEl) return;
    appEl.innerHTML =
      '<div class="bc-fatal">' +
        '<h1>报告数据未就绪</h1>' +
        '<p>' + esc(message) + '</p>' +
        (detail ? '<p style="margin-top:10px;color:#aeb3ba">' + esc(detail) + '</p>' : '') +
      '</div>';
  }

  function boot() {
    var app = document.getElementById('app');
    if (!app) return;

    DATA = window.__BCLENS_DATA__;
    if (!DATA || typeof DATA !== 'object' || Array.isArray(DATA)) {
      renderFatal(app, '没有在页面中找到分析数据（window.__BCLENS_DATA__）。',
                  '请通过 bclens 生成的报告文件打开本页面。');
      return;
    }

    var wrap = document.createElement('div');
    wrap.className = 'bc-wrap';
    app.appendChild(wrap);

    /**
     * 挂载一个版块。
     * 图表类版块需要在「已插入文档」之后再初始化，因为 Canvas 的 clientWidth
     * 只有布局完成后才可知；因此这里把 node 挂载与 init 绑定在一起。
     */
    function add(name, built) {
      if (!built) return;
      var node = built.node || built;
      if (!node) return;
      wrap.appendChild(node);
      if (built.init) guard(name + '·初始化', function () { built.init(node); });
    }

    guard('页头', function () { add('页头', renderHeader()); });
    guard('概览', function () { add('概览', renderOverview()); });
    guard('简易分析', function () { add('简易分析', renderQuickScan()); });
    guard('环形图', function () { add('环形图', renderDonut()); });
    guard('走势图', function () { add('走势图', renderTimeline()); });
    guard('词云', function () { add('词云', renderWordcloud()); });
    guard('主题词对比', function () { add('主题词对比', renderContrast()); });
    guard('高频词表', function () { add('高频词表', renderWords()); });
    guard('关键词排行', function () { add('关键词排行', renderSlang()); });
    guard('话题情绪', function () { add('话题情绪', renderAspects()); });
    guard('实体', function () { add('实体', renderEntities()); });
    guard('话题聚类', function () { add('话题聚类', renderTopics()); });
    guard('争议楼', function () { add('争议楼', renderControversy()); });
    guard('情绪突变点', function () { add('情绪突变点', renderShifts()); });
    guard('节奏雷达', function () { add('节奏雷达', renderRhythm()); });
    guard('代表性评论', function () { add('代表性评论', renderSamples()); });
    guard('高赞榜', function () { add('高赞榜', renderTopLiked()); });
    guard('来源分布', function () { add('来源分布', renderSources()); });
    guard('页脚', function () { add('页脚', renderFooter()); });
  }

  /**
   * 启动入口：即使 boot 内部出现意料之外的异常，也要保证页面上出现可读的
   * 错误提示，而不是一片空白。
   */
  function start() {
    try {
      boot();
    } catch (e) {
      if (window.console && console.error) {
        console.error('[bclens] 报告初始化失败', e);
      }
      var appEl = null;
      try { appEl = document.getElementById('app'); } catch (e2) { appEl = null; }
      if (appEl && !appEl.innerHTML) {
        renderFatal(appEl, '报告初始化时发生意外错误，无法渲染版块。',
                    String((e && e.message) ? e.message : e));
      }
    }
  }

  /* 脚本可能被内联到 head 或 body，统一等 DOM 就绪后再渲染 */
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start);
  } else {
    start();
  }
})();
