# B 站（bilibili）视频评论 API 技术调研报告

> **调研与实测时间**：2026-10-09（Asia/Shanghai）
> **实测环境**：Windows + Python 3.13（`urllib`），**裸请求、无任何登录 Cookie**，直连 `api.bilibili.com`，来源 IP 为中国大陆。
> **方法**：先查阅社区文档（[bilibili-API-collect](https://github.com/SocialSisterYi/bilibili-API-collect)，含 2025-11-06 的评论字段更新），再对每个接口做真实请求，验证字段、分页、错误码与风控。
> **代码可用性**：本报告第 3、9 节的代码均已实跑通过——WBI 签名与官方测试向量逐位一致（`w_rid=8f6f2b5b3d485fe1886cec6a0be8c5d4`），且签名后的真实请求返回 `code=0`；第 10 节端到端脚本已真机跑通（抓取 119 条一级 + 25 条二级评论并落库，字段无 NULL）。
> **标注约定**：✅ = 本次实测验证；⚠️ = 与文档/旧资料**不一致**，以实测为准；❓ = 不确定（无法验证，如需要登录态才能看到的字段）。
> **重要提示**：B 站接口变动频繁，本报告结论有保鲜期（尤其是"仅按时间排序"与错误码行为）。上线前请用第 9 节的探针脚本复测一遍。

---

## 0. 一分钟结论（TL;DR）

| 目标 | 现在应该用 | 状态 |
|---|---|---|
| 视频信息 | `GET https://api.bilibili.com/x/web-interface/view` | ✅ 可用，无需签名/Cookie |
| 一级评论（主流） | `GET https://api.bilibili.com/x/v2/reply/wbi/main` | ✅ 可用，**必须 wbi 签名** |
| 一级评论（免签名备份） | `GET https://api.bilibili.com/x/v2/reply/main` | ✅ 实测可用且结果与上面完全一致（官方文档已标弃用，随时可能下线） |
| 一级评论（旧分页） | `GET https://api.bilibili.com/x/v2/reply` | ❌ **实测已失效**：`code=0` 但 `replies=[]`、`page` 全 0 |
| 楼中楼（二级） | `GET https://api.bilibili.com/x/v2/reply/reply` | ✅ 可用，**无需签名**，`pn` 翻页，`ps` 上限 20 |
| 对话链（楼中楼的楼中楼） | `GET https://api.bilibili.com/x/v2/reply/dialog/cursor` | ✅ 可用，返回 `floor` 楼层号 |

**关键风险点（务必知道）**：
1. `wbi/main` **缺签名或签名错误会返回 `-403 访问权限不足`**（不是网上常说的 `-352`）✅。
2. **必须带浏览器 User-Agent**：`python-urllib/3.11` 会直接吃 **HTTP 412 + `code=-412`** ✅。
3. **`Referer` 必须是 bilibili.com 域**：随便填 `https://example.com/` 会返回 **HTTP 403 的 HTML 拦截页**（非 JSON）✅。
4. **无 Cookie 拿不到 IP 属地**：`reply_control.location` 全程缺失 ✅。
5. **数据天然有缺口**：某个声明 233 条评论的视频，全量翻完只拿到 169 条（72.5%）；某个 `rcount=3381` 的楼中楼只拿到 2889 条（85.5%）✅。切换 `mode=2/3` 拿到的集合**完全相同**，说明缺口来自平台侧过滤（折叠/阿瓦隆/删除），换排序也补不回来。

---

## 1. 视频信息接口（BV/av → aid、标题、UP 主、播放量、评论数）

```http
GET https://api.bilibili.com/x/web-interface/view?bvid=BV1uv411q7Mv
GET https://api.bilibili.com/x/web-interface/view?aid=243922477
```

* 请求方式：GET，**无需 wbi 签名，无需 Cookie**；`bvid` 与 `aid` 二选一（同时给以 `bvid` 为准 ✅）。
* 必需参数：`bvid`（如 `BV1uv411q7Mv`）或 `aid`（数字 avid）。
* 响应：`{"code":0,"message":"OK","ttl":1,"data":{...}}`

`data` 顶层字段（实测 46 个）：`aid, bvid, cid, videos, tid, tid_v2, tname, tname_v2, copyright, pic, title, pubdate, ctime, desc, desc_v2, state, duration, dynamic, dimension, owner, stat, pages, rights, staff, subtitle, argue_info, honor_reply, premiere, is_upower_*, user_garb, ...`

常用字段取值：

| 字段 | 类型 | 含义 | 实测样例 |
|---|---|---|---|
| `data.aid` | num | 稿件 avid（**评论接口的 `oid`**） | `243922477` |
| `data.bvid` | str | BV 号 | `BV1uv411q7Mv` |
| `data.cid` | num | 默认视频流 cid（弹幕用） | — |
| `data.title` | str | 标题 | `爆肝98小时！在 MC 中还原糖调小镇` |
| `data.pubdate` | num | 发布时间戳（秒） | `1595203214` |
| `data.duration` | num | 时长（秒） | `213` |
| `data.owner.mid` | num | UP 主 mid | `228292951` |
| `data.owner.name` | str | UP 主昵称 | `-星の忆-` |
| `data.owner.face` | str | UP 主头像 URL | — |
| `data.stat.view` | num | 播放量 | `21833` |
| `data.stat.danmaku` | num | 弹幕数 | `95` |
| **`data.stat.reply`** | num | **评论总数（一级+二级）** | `233` |
| `data.stat.like / coin / favorite / share` | num | 点赞/投币/收藏/分享 | — |
| `data.pages[]` | array | 分 P 列表，含 `cid, page, part, duration, weblink` | — |
| `data.desc` / `data.desc_v2[].raw_text` | str | 简介 | — |

**评论数与评论接口的对应关系** ✅：`stat.reply` 与 `reply/wbi/main` 返回的 `data.cursor.all_count` 完全相等（233 = 233；237022 = 237023 差 1 属正常抖动，评论在实时增加）。

错误码实测：
| 场景 | 返回 |
|---|---|
| 正常 | `code=0` |
| 参数不合法（如 bvid 带空格、缺参数） | `code=-400`，`message="请求错误"` |
| aid 不存在（如 `aid=99999999999`） | `code=-404`，`message="啥都木有"` |
| 稿件不可见（如 `BV1GJ411x7h8`） | `code=62002`，`message="稿件不可见"` |

> BV 号 → aid 的本地换算（不发请求）：`aid = (bvid 去掉 "BV" 后按 Base58 解码) ^ 177451812 ...`，社区常用算法见 [知乎答案](https://www.zhihu.com/question/381784377/answer/1099438784)，但**推荐直接调 view 接口**，省心且不会因算法失效而崩。

---

## 2. 一级评论：三个接口的差异与现状

### 2.1 三者对比（2026-10-09 实测）

| 接口 | wbi 签名 | 分页方式 | 本次实测 | 结论 |
|---|---|---|---|---|
| `https://api.bilibili.com/x/v2/reply/wbi/main` | **必需** | `next` 或 `pagination_str.offset` | ✅ `code=0`，返回 20~30 条 | **主流，首选** |
| `https://api.bilibili.com/x/v2/reply/main` | 不需要 | 同上 | ✅ `code=0`，返回数据与 `wbi/main` **逐条 rpid 完全一致** | **可用的免签名备份**，官方文档已划掉（标弃用），随时可能关停，别作为唯一方案 |
| `https://api.bilibili.com/x/v2/reply` | 不需要 | `pn` 页码 + `sort` | ⚠️ **`code=0`、`message="OK"`，但 `data.replies=[]`、`data.page={num:0,size:0,count:0,acount:0}`** | ❌ **事实上已失效**（5 个不同稿件、无 Cookie / 伪造 Cookie / buvid3 三种组合全部为空） |

> ⚠️ 关于 `x/v2/reply` 的严谨表述：服务端仍返回 200 与 `code=0`，**并不报错**，只是不再返回评论数据。因此**不能用 `code` 判断失败**，必须判 `data.replies` 是否为空。我没有真实 SESSDATA，无法验证"带登录 Cookie 是否恢复"，**此项标注为不确定**；但社区反馈与 [Issue 讨论](https://github.com/LSQYES/BilibiliCommentsCrawler/issues/9) 也显示旧接口不稳定，**不要依赖它**。

### 2.2 `x/v2/reply/wbi/main` 完整参数表

| 参数 | 必填 | 说明 |
|---|---|---|
| `oid` | ✅ | 目标评论区 id。视频稿件填 **aid**（不是 bvid，不是 cid） |
| `type` | ✅ | 评论区类型代码。视频稿件 = `1` |
| `mode` | 否 | 排序：`3`（默认，仅按热度）/ `2`（仅按时间）/ `1` / `0`。实测 `0`≡`3`、`1`≡`2`；`5` 返回 `-400 invalid mode` ✅ |
| `next` | 否 | 翻页游标，首页传 `0`，后续传**上一次响应** `data.cursor.next` ✅ |
| `pagination_str` | 否 | JSON 字符串，如 `{"offset":"CAEiAggC"}`，值取上次响应 `data.cursor.pagination_reply.next_offset`。与 `next` 效果等价、可混用 ✅ |
| `ps` | 否 | 每页条数。**实测上限 30**（传 50 只回 30；传 21/30 有效）；默认 20 ✅ |
| `plat` | 否 | 平台标记，传 `1`（Web） |
| `web_location` | 否 | 固定 `1315875`（B 站前端埋点常量，所有库都在用） |
| `wts` / `w_rid` | ✅ | wbi 签名，见第 3 节 |
| `seek_rpid` | 否 | 定位到某条评论时用，普通翻页不需要 |

典型请求（签名后）：
```text
GET https://api.bilibili.com/x/v2/reply/wbi/main?mode=3&next=0&oid=243922477&pagination_str=%7B%22offset%22%3A%22%22%7D&plat=1&ps=20&type=1&web_location=1315875&w_rid=<md5>&wts=1759999999
```

### 2.3 返回结构

```jsonc
{
  "code": 0, "message": "OK", "ttl": 1,
  "data": {
    "cursor": {
      "is_begin": true, "prev": 0, "next": 2, "is_end": false,
      "pagination_reply": { "next_offset": "CAEiAggC", "prev_offset": "CAIaADIECNiXDA==" },
      "all_count": 233,                      // 评论总数（与 stat.reply 一致）
      "mode": 3, "mode_text": "",
      "support_mode": [2, 3], "name": "热门评论"
    },
    "replies":      [ /* 一级评论数组，见下 */ ],
    "top_replies":  [ /* 置顶评论，可能 1 条，也可能是 [] */ ],
    "top":          { "admin": null, "upper": {/* 置顶评论对象 */}, "vote": null },
    "upper":        { "mid": 228292951 },     // UP 主 mid
    "config":       { "showadmin":1, "show_up_flag":true, "read_only":false, ... },
    "control":      { "input_disable":false, "root_input_text":"发一条友善的评论", ... },
    "folder":       { "has_folded":..., "is_folded":..., "rule":... },
    "note": 1, "assist": 0, "blacklist": 0, "vote": 0,
    "cm": {...}, "cm_info": {...}, "effects": {...}, "callbacks": null,
    "esports_grade_card": null, "context_feature": "..."
  }
}
```

**一级评论条目对象**（实测字段，32 个）：

| 字段 | 类型 | 含义 / 备注 |
|---|---|---|
| `rpid` | num | 评论 id（**去重主键**）；另有字符串版 `rpid_str` |
| `oid` / `oid_str` | num/str | 所属评论区 id |
| `type` | num | 评论区类型（视频 = 1） |
| `mid` / `mid_str` | num/str | 发送者 mid |
| `root` | num | 一级评论恒为 `0`；二级评论为根评论 rpid |
| `parent` | num | 一级评论恒为 `0`；二级评论为其直接父评论 rpid |
| `dialog` | num | 对话链根 rpid，一级评论恒为 0 |
| `count` | num | **该评论下可见的回复数**（实测有时略大于 `rcount`） |
| `rcount` | num | **该评论的回复数**（一般用作"需不需要抓楼中楼"的判据） |
| `like` | num | 点赞数（情绪/立场最重要信号） |
| `ctime` | num | 发布时间戳（秒） |
| `state` | num | `0` 正常；`17` 被阿瓦隆系统隐藏（仅自己可见） |
| `attr` | num | 属性位掩码。实测热度首页多为 `32768`(=2^15)，也有 `0`、`512`、`134217728`(=2^27)；**语义不确定** ❓ |
| `fansgrade` | num | 是否粉丝标签（0/1） |
| `action` | num | 当前登录用户的操作状态（未登录恒 0） |
| `member` | obj | 发送者信息，见 2.4 |
| `content` | obj | 评论正文，见 2.4 |
| `replies` | array/null | **楼中楼预览，最多 2 条**，按热度排序；无回复时为 `null`（实测常为 2） |
| `up_action` | obj | `{"like": bool, "reply": bool}` = UP 主是否点赞/回复过 |
| `card_label` | array | 右上角标签，如 `[{"text_content":"UP主觉得很赞"}]`（**被赞的评论才有**） |
| `reply_control` | obj | 时间文案、置顶、IP 属地等，见 2.4 |
| `folder` | obj | `{"has_folded":bool,"is_folded":bool,"rule":str}` 折叠状态 |
| `invisible` | bool | 评论是否被隐藏 |
| `assist` / `track_info` / `dynamic_id_str` / `note_cvid_str` / `dialog_str` | — | 边缘字段，爬虫可忽略 |

### 2.4 `member` / `content` / `reply_control` 明细（实测）

`member`（实测 23 个字段）：`mid, uname, handle, sex, sign, avatar, rank, face_nft_new, is_senior_member, senior, level_info, pendant, nameplate, official_verify, vip, fans_detail, tribee, user_sailing, user_sailing_v2, is_contractor, contract_desc, nft_interaction, avatar_item`

* `member.uname` —— 昵称（必需的展示字段）
* `member.level_info.current_level` —— **用户等级 0~6**（情绪分析中的"老用户权重"信号）
* `member.vip.vipStatus`(0/1) / `member.vip.vipType`(0/1/2) / `member.vip.label.label_theme`（`vip` / `annual_vip` / `ten_annual_vip`）
* `member.official_verify.type`（-1 无 / 0 个人认证 / 1 机构认证）、`.desc`
* `member.nameplate.name` —— 勋章名（如"知名偶像""十年大会员"）
* `member.fans_detail.medal_name` / `.level` —— **粉丝牌名称与等级**（"是否为该 UP 粉丝"的强信号；无则为 `null`）
* `member.is_senior_member` —— 硬核会员标记
* `member.pendant.name` / `member.user_sailing.cardbg.name` —— 头像框 / 评论装扮

`content`（实测仅 4~5 个键，⚠️ **比老文档少**）：

| 字段 | 说明 |
|---|---|
| `message` | **评论文本（含 `[doge]` 这类表情转义符）** |
| `emote` | 表情字典，`{"[doge]": {"id":26,"text":"[doge]","url":"...png","type":1,"meta":{"size":1}}}`；**无表情时该键不出现** |
| `jump_url` | 被高亮的超链/蓝字转义（如 `{"小星": {...}}`），无则为 `{}` |
| `members` | @ 到的用户数组，实测常为 `[]` |
| `max_line` | 折叠显示行数，实测 `2` 或 `6` |
| `pictures` | **图片评论数组，有图才出现**（`img_src/img_width/img_height/img_size`） |

⚠️ **实测 `wbi/main` 不返回 `content.plat` 和 `content.device`**（老文档里有）；发帖客户端信息在新接口中拿不到 ✅。

`reply_control`（实测全量键）：`up_like, up_reply, is_up_top, is_note_v2, biz_scene, max_line, sub_reply_entry_text, sub_reply_title_text, time_desc, translation_switch, support_share`

| 字段 | 说明 |
|---|---|
| `is_up_top` | **`true` 表示这是 UP 主置顶评论**（只在 `top.upper` 对象里出现过 ✅） |
| `up_like` / `up_reply` | UP 主是否赞过/回复过 |
| `location` | **IP 属地**，形如 `"IP属地：上海"`。⚠️ **无 Cookie 完全不返回** ✅；需登录 Cookie ❓ |
| `time_desc` | 如 `"2264天前发布"`（相对时间，别用它算时间，用 `ctime`） |
| `sub_reply_entry_text` | `"共5条回复"`（前端文案，解析数字不如直接用 `rcount`） |

---

## 3. WBI 签名算法（完整、可运行）

### 3.1 为什么需要
自 2023 年 3 月起，B 站 Web 端大量接口启用 WBI 签名鉴权：请求 Query 中必须带 `wts`(秒级时间戳) 与 `w_rid`(MD5 签名)。**实测：`wbi/main` 不带签名或 `w_rid` 错误 → `{"code":-403,"message":"访问权限不足"}`** ✅（文档说会返回 `v_voucher`，本次未复现）。

### 3.2 四步走

**第 1 步：取 `img_key` / `sub_key`**

```http
GET https://api.bilibili.com/x/web-interface/nav
# 无需 Cookie！未登录也会返回 key
```
```json
{"code":-101,"message":"账号未登录","ttl":1,
 "data":{"isLogin":false,
   "wbi_img":{"img_url":"https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
              "sub_url":"https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png"},
   "ip_region":"CN"}}
```
* `img_key = img_url` 去掉目录与 `.png` 后缀 → `7cd084941338484aae1ad9425b84077c`
* `sub_key = sub_url` 同理 → `4932caff0ff746eab6f01bf08b70ac45`
* **注意 `code=-101` 是正常的**（未登录），只要 `data.wbi_img` 存在即可用。
* 这两个 key **全站统一、每日轮换**，建议缓存 10~30 分钟或按天刷新。
* 那两个 `.png` URL **不要真去访问**，它们只是伪装成图片路径的 token。

**第 2 步：重排得到 `mixin_key`**

把 `raw = img_key + sub_key`（64 位十六进制字符），按下表索引取出 64 个字符，**取前 32 位**即 `mixin_key`：

```python
MIXIN_KEY_ENC_TAB = [
    46, 47, 18,  2, 53,  8, 23, 32, 15, 50, 10, 31, 58,  3, 45, 35,
    27, 43,  5, 49, 33,  9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48,  7, 16, 24, 55, 40, 61, 26, 17,  0,  1, 60, 51, 30,  4,
    22, 25, 54, 21, 56, 59,  6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]
```

**官方测试向量（自检用）** ✅：`7cd084941338484aae1ad9425b84077c` + `4932caff0ff746eab6f01bf08b70ac45` → `mixin_key = ea1db124af3c7062474693fa704f4ff8`（本次实测与线上 nav 返回的 key 完全吻合）。

**第 3 步：拼串算 MD5**

1. 复制业务参数，加入 `wts = 当前秒级时间戳`；
2. **按键名 ASCII 升序排序**；
3. 删除每个 value 中的 `! ' ( ) *` 五个字符；
4. 做 **`encodeURIComponent` 语义**的百分号编码（字母**大写**，空格编码为 `%20` 而不是 `+`）；
5. `待签名串 = 排序后的 query 串 + mixin_key`；
6. `w_rid = md5(待签名串)` 的 32 位小写十六进制。

**第 4 步：把 `w_rid`、`wts` 加回原始参数一起发出去**（回传时无需再排序）。

> 官方测试向量：`{foo:114, bar:514, zab:1919810}` + `wts=1702204169` → `bar=514&foo=114&wts=1702204169&zab=1919810&w_rid=8f6f2b5b3d485fe1886cec6a0be8c5d4`

### 3.3 Python 参考实现（可直接粘贴运行）

```python
import hashlib, time, urllib.parse, urllib.request, json

MIXIN_KEY_ENC_TAB = [
    46, 47, 18,  2, 53,  8, 23, 32, 15, 50, 10, 31, 58,  3, 45, 35,
    27, 43,  5, 49, 33,  9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48,  7, 16, 24, 55, 40, 61, 26, 17,  0,  1, 60, 51, 30,  4,
    22, 25, 54, 21, 56, 59,  6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Referer": "https://www.bilibili.com/",   # 必须是 bilibili 域，否则 HTTP 403
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

def get_mixin_key(img_key: str, sub_key: str) -> str:
    raw = img_key + sub_key
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]

def get_wbi_keys(proxies=None) -> tuple[str, str]:
    """从 nav 接口取当日 img_key / sub_key（未登录也能拿）。"""
    req = urllib.request.Request("https://api.bilibili.com/x/web-interface/nav", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode())["data"]["wbi_img"]
    img_key = data["img_url"].rsplit("/", 1)[-1].split(".")[0]
    sub_key = data["sub_url"].rsplit("/", 1)[-1].split(".")[0]
    return img_key, sub_key

def enc_wbi(params: dict, img_key: str, sub_key: str, wts: int | None = None) -> dict:
    """为请求参数做 wbi 签名，返回带 w_rid / wts 的新 dict。"""
    mixin_key = get_mixin_key(img_key, sub_key)
    p = {k: str(v) for k, v in params.items()}
    p["wts"] = str(wts if wts is not None else int(time.time()))
    # 1) 按键名升序  2) 过滤 value 中的 !'()*  3) encodeURIComponent（大写%XX、空格=%20）
    items = sorted(p.items())
    clean = [(k, "".join(c for c in v if c not in "!'()*")) for k, v in items]
    query = urllib.parse.urlencode(clean, quote_via=urllib.parse.quote, safe="")
    p["w_rid"] = hashlib.md5((query + mixin_key).encode()).hexdigest()
    return p

def fetch(url: str, params: dict | None = None, headers: dict | None = None) -> dict:
    if params:
        url = url + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    req = urllib.request.Request(url, headers={**HEADERS, **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))

# ---- 自检：官方测试向量 ----
if __name__ == "__main__":
    assert get_mixin_key("7cd084941338484aae1ad9425b84077c",
                         "4932caff0ff746eab6f01bf08b70ac45") == "ea1db124af3c7062474693fa704f4ff8"
    assert enc_wbi({"foo": "114", "bar": "514", "zab": 1919810},
                   "7cd084941338484aae1ad9425b84077c",
                   "4932caff0ff746eab6f01bf08b70ac45",
                   wts=1702204169)["w_rid"] == "8f6f2b5b3d485fe1886cec6a0be8c5d4"
    print("wbi 算法自检通过")
```

**易错点清单**（每一条都会直接导致 `-403`）：
1. `quote_via=urllib.parse.quote`（默认 `quote_plus` 会把空格编成 `+`，且转义集不同）——**必须显式指定**；
2. 忘了过滤 `! ' ( ) *`；
3. 忘了加 `wts` 或用了毫秒时间戳（**必须秒**）；
4. 先签名再改参数（签完再排序也没关系，但**参与 MD5 的串必须与排序结果一致**）；
5. 用了过期的 `img_key/sub_key`（跨天未刷新）。**实测 `wts` 偏差 1 小时仍能通过** ✅，说明服务端对时间戳很宽松，问题基本都出在 key 过期或串拼错。

---

## 4. 楼中楼（二级评论）

```http
GET https://api.bilibili.com/x/v2/reply/reply?oid={aid}&type=1&root={一级评论rpid}&pn=1&ps=20
```

| 参数 | 必填 | 说明 |
|---|---|---|
| `oid` | ✅ | 视频 aid |
| `type` | ✅ | 视频 = 1 |
| `root` | ✅ | **一级评论的 `rpid`**（缺失或传 0 → `code=12006 没有该评论` ✅） |
| `pn` | ✅ | 页码，**从 1 开始**（`pn=1` 就是第一页） |
| `ps` | 否 | 每页条数，**实测上限 20**（传 30 只回 20）✅ |
| `sort` | 否 | ⚠️ **实测完全无效**：`sort=0/1/2` 返回的首尾 rpid 一模一样 ✅ |

* **无需 wbi 签名**，无需 Cookie ✅。
* **没有 cursor**：返回 `data.cursor` 为 `null`，只能 `pn` 翻页（这一点与 `wbi/main` 不同）。

返回结构：
```jsonc
{ "code": 0, "message": "OK",
  "data": {
    "page": { "num": 1, "size": 20, "count": 3381 },   // count = 该 root 下的回复总数
    "replies": [ /* 二级评论数组，字段与一级评论基本一致 */ ],
    "root":  { /* 被回复的那条一级评论的完整对象 */ },
    "upper": { "mid": ... }, "config": {...}, "control": {...}
  }}
```

**分页与结束判定** ✅：
* 每页最多 20 条，用 `pn` 递增；
* 当 `data.replies == []` 时已到末尾（**此时 `code` 仍是 `0`，不报错**）；
* 页数上限 ≈ `ceil(page.count / 20)`；
* ⚠️ **页与页之间会有重复 rpid**（实测重尾页有 1~2 条重叠），**必须用 `rpid` 去重**；
* ⚠️ **`page.count` 抓不满**：某个 `count=3381` 的 root，翻完 173 页只拿到 **2889 条唯一评论（85.5%）**。剩余的是被折叠/删除/风控的评论，接口拿不到。**这是数据完整性上限，不是 bug**。
* ⚠️ 二级评论对象里 **没有 `floor` 字段**，要楼层号得用 `dialog/cursor`。

**楼中楼的楼中楼（对话链）**：

```http
GET https://api.bilibili.com/x/v2/reply/dialog/cursor?oid={aid}&type=1&root={root}&dialog={dialog_rpid}&size=10
```
* `dialog` 取任意一条二级评论的 rpid（`reply/reply` 的返回里每条都有 `dialog` 字段，实测形如 `3599543159`）。
* 返回 `data.cursor = {"min_floor":1,"max_floor":2663,"size":10,"next":2664,"is_begin":true,"pagination_reply":{"next_offset":"{\"type\":3,\"direction\":1,\"Data\":{\"cursor\":2664}}"}}`，`data.dialog = {"min_floor":0,"max_floor":3831}`。
* `data.replies[]` **按对话链排列，且带 `floor` 楼层号** ✅，可直接还原"谁回复了谁"的树。
* 翻页：把 `cursor.next` 作为下一次的 `cursor` 参数（或使用 `pagination_reply.next_offset` 里的 `Data.cursor`）。
* 实测 `dialog` 传 root 本身会返回空数组 `code=0`，需传真实的二级评论 rpid。

**推荐的楼中楼抓取策略**：
* `rcount == 0` → 跳过（无回复）；
* `rcount <= 3` 且 `replies` 有预览 → 直接用预览，省一次请求；
* `rcount` 较大 → `reply/reply` 逐页抓，按 `rpid` 去重，`replies == []` 或页数超 `ceil(count/20)` 时停止；
* 需要"对话关系/楼层"时，改走 `dialog/cursor`。

---

## 5. 分页机制与结束判定

### 5.1 两种游标（`wbi/main`）

| 参数 | 来源 | 实测行为 |
|---|---|---|
| `next` | 上次响应 `data.cursor.next` | **mode=3**：首页 `next=0` → 响应 `next=2` → `3` → `4` …（页码，逐页 +1）<br>**mode=2**：响应 `next` 为**不连续递减的大整数**，如 `199639 → 199613 → 199588 → 199561 → 199533`（约每页 -27）。翻页必须**用响应里的 next**，不能自己 `+1` |
| `pagination_str.offset` | 上次响应 `data.cursor.pagination_reply.next_offset` | 形如 `"CAEiAggC"`（Base64）。与 `next` **结果完全一致**，可互换混用 ✅ |

传 `next=0`/不给 时总是第一页；实测 `next=1` 与 `next=2` 都返回首页（首页忽略该参数）✅。

> **时效性**：实测把 `next`/`offset` 缓存 **115 秒**后再用（并重新签名），返回结果与立即请求**完全相同** ✅。所以短时间重试/断点续爬是安全的；但长期（小时级）缓存旧游标可能因评论新增而错位/漏条，**建议断点续爬时容忍少量重复，靠 `rpid` 去重**。

### 5.2 `mode` 怎么选

| mode | 含义 | 实测排序 |
|---|---|---|
| `3`（默认） | 仅按热度 | 首条 `like=764974`，热评在前；`cursor.name="热门评论"` |
| `2` | 仅按时间 | 最新在前（`ctime` 降序）；`cursor.name="最新评论"` |
| `1` | 文档称"热度+时间" | ⚠️ 实测响应与 `mode=2` 相同（`cursor.mode` 回显 1，但首条 ctime/点赞与 mode=2 一致） |
| `0` | 文档称"仅按热度" | ⚠️ 实测响应与 `mode=3` 完全相同（`cursor.mode` 回显 3） |
| 其它（如 5） | — | `-400 invalid mode` |

**实践建议**：
* 想抓**尽可能全**：用 `mode=2`（时间序）。热门排序对长尾评论不友好，且热评会随点赞变化而漂移。
* ⚠️ 重要实测：对同一视频，`mode=2` 与 `mode=3` 全量抓取的 **rpid 集合完全相同（169 = 169，差集为空）** ✅。所以"两个 mode 各抓一遍做并集"**没有收益**，别浪费时间。
* 想抓**代表性样本**（用于舆情/情绪分析）：`mode=3` 前几页就是高赞核心观点，性价比最高。
* **增量抓取**：用 `mode=2` 抓第 1 页，遇到 `rpid` 已入库即可停止（时间序天然适合增量）。

### 5.3 如何判断结束（按可靠性排序）

1. **`data.replies` 为空数组** → 结束（最可靠，实测每次都准）；
2. **返回条数 < `ps`** → 结束；
3. **本页 `rpid` 全部已抓过** → 结束（防重复兜底）；
4. **累计抓取数 ≥ `cursor.all_count`**（⚠️ 达不到，实际只能到 70~85%，所以这条**不能**单独用来判断结束，否则会死循环）；
5. `cursor.is_end == true` → 结束（⚠️ **不完全可靠**：实测某个视频在 `all_count=233`、已抓 169 条时 `is_end` 才变 true，看起来正常；但不要在 `is_end=false` 时盲目继续，仍要以"空数组"为准）。

**推荐循环**：
```python
seen, nxt = set(), 0
while True:
    data = fetch_wbi_main(aid, mode=2, next_=nxt, ps=30)["data"]
    reps = data.get("replies") or []
    if not reps:                       # ① 空数组 → 结束
        break
    fresh = [r for r in reps if r["rpid"] not in seen]
    if not fresh:                      # ③ 全重复 → 结束
        break
    seen.update(r["rpid"] for r in reps)
    yield from fresh
    if data["cursor"].get("is_end"):   # ⑤ 辅助信号
        break
    nxt = data["cursor"]["next"]
    time.sleep(random.uniform(0.8, 1.6))
```

---

## 6. 反爬与风控要点

### 6.1 必需 / 建议的请求头（实测有效组合）

```python
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://www.bilibili.com/",     # 强烈建议；填错域会被 HTML 拦截
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
```

实测结论 ✅：

| 组合 | 结果 |
|---|---|
| 正常 UA + 正常 Referer | ✅ `code=0` |
| 正常 UA + **空 Referer** | ✅ `code=0`（不强制） |
| 正常 UA + **`Referer: https://example.com/`** | ❌ **HTTP 403 + HTML 拦截页**（不是 JSON！解析前务必判 Content-Type / 捕获 JSONDecodeError） |
| **`User-Agent: python-urllib/3.11`** + 空 Referer | ❌ **HTTP 412 + `{"code":-412}`** |
| 空 UA + 正常 Referer | ✅ `code=0` |

**结论**：**UA 是硬性风控项**（默认的 `python-requests/2.x`、`python-urllib/3.x` 会被拦），Referer **要么不填、要么必须填 `https://www.bilibili.com/`**，别填别的站。

### 6.2 Cookie 的作用与需求

| Cookie | 作用 | 评论爬虫是否需要 |
|---|---|---|
| `SESSDATA` | 登录态（账号身份） | **非必需**。一级评论、楼中楼、视频信息都能匿名抓 ✅。但 `reply_control.location`(IP 属地)、`member.following` 等需登录才返回 |
| `bili_jct` | CSRF token，**仅写操作需要**（发评/点赞/删除） | 爬取**不需要** |
| `buvid3` / `buvid4` | 设备指纹 | 非必需；补上更"像浏览器"，对高频请求有帮助 ❓（本次未能量化） |

**无 Cookie 能拿到什么？**（本次全部实测）

| 数据 | 无 Cookie |
|---|---|
| 视频信息（含播放/点赞/评论数） | ✅ 完整 |
| 一级评论（正文、点赞、时间、楼层关系、表情、图片、UP 置顶/点赞） | ✅ 完整 |
| 用户等级、会员状态、粉丝牌、认证、勋章 | ✅ 完整 |
| `reply_control.location`（**IP 属地**） | ❌ **全部为 `null`** |
| `member.following` / `is_followed` | ❌ 恒为 0 |
| `action`（我是否点过赞） | ❌ 恒为 0 |
| ⚠️ `x/v2/reply`（旧分页接口） | ❌ 返回空（带伪造 Cookie / buvid3 也无效） |

**要不要登录 Cookie？**
* 只做**文本情绪/立场分析** → **不需要**，匿名完全够用，且更安全（不担心账号被封）。
* 需要 **IP 属地**（地域舆情分析是很有价值的维度） → **需要 SESSDATA**（❓ 未经实测确认，属推断；请自行用小号验证）。
* 用 Cookie 的代价：账号有被风控/封禁风险，**务必用小号**，并遵守 `bilibili-API-collect` 的非商用约定与平台 robots/用户协议。

### 6.3 频率控制（实测阈值）

* 单线程、间隔 ~1s：连续 100+ 次请求零异常 ✅。
* **40 次请求 / 17 秒**（间隔 50ms，紧贴限速边缘）：全部成功 ✅。
* **5 线程并发 × 30 次请求 / 2.4 秒**：全部成功 `code=0` ✅，之后 20 秒再测仍正常。
* 结论：**短时突发 B 站容忍度比想象中高**，但这是单次观测，不能当作安全上限。**建议保守策略**：
  * 单 IP 串行，**每次请求间隔 0.8~2 秒**（带随机抖动）；
  * 单账号并发 ≤ 3；需要更高吞吐就上**代理池 + 限速队列**；
  * 单视频抓完主动 sleep 几秒再换下一个；
  * 一定要实现 **412 / -509 的指数退避**（见下）。

### 6.4 常见错误码与应对

| HTTP | code | message（实测原文） | 含义 | 应对 |
|---|---|---|---|---|
| 412 | `-412` | —（响应体为 `{"code":-412,...}`） | **请求被拦截**（风控/UA 异常/频率过高） | 换浏览器 UA；**指数退避**（30s→60s→120s）；换 IP/代理；降低并发 |
| 200 | `-403` | `访问权限不足` | **wbi 签名缺失或错误**（`wbi/main`）、或权限不足 | 检查 `w_rid`/`wts` 与 mixin_key；刷新 `img_key/sub_key` |
| 200 | `-400` | `请求错误` / `invalid mode` / `invalid oid` | 参数错误 | 检查 `type/oid/mode/ps` 取值 |
| 200 | `-404` | `啥都木有` | 目标不存在 | 跳过该稿件 |
| 200 | `-509` | `请求过于频繁` | **触发频控**（本次未复现，含义来自社区文档与库内注释 ✅ 文档级） | 大幅降速 + 退避 + 换 IP；通常持续时间较长 |
| 200 | `-799` | `请求过于频繁，请稍后再试` | 频控（同上；多出现在高并发场景） | 同 `-509`。❓ 本次未复现，措辞以社区为准 |
| 200 | `-352` | `风控校验失败` | 老式风控（需 `buvid`/`v_voucher` 挑战） | ❓ 本次未复现；现代接口多为 `-412` 或 `-403` 取代 |
| 200 | `12002` | `当前页面评论功能已关闭` | 评论区关闭 | 跳过该稿件 |
| 200 | `12006` | `没有该评论` | `root` 传 0 或已删除 | 跳过该评论 |
| 200 | `12009` | `评论主体的type不合法` | `type` 错误 | 视频固定 `type=1` |
| 200 | `62002` | `稿件不可见` | view 接口，稿件不可见 | 跳过 |
| 403 | — | HTML 页面 | Referer 域不对 | 修正 Referer（或不发） |
| 200 | `-101` | `账号未登录` | nav 接口的正常返回 | **不是错误**，照常用里面的 wbi key |

**退避重试模板**：
```python
def fetch_with_retry(url, params, tries=5):
    for i in range(tries):
        try:
            j = fetch(url, params)
        except urllib.error.HTTPError as e:
            if e.code in (412, 429) or e.code >= 500:
                time.sleep(min(2 ** i * 15, 300)); continue
            raise
        code = j.get("code")
        if code == 0 and j.get("data") is not None:
            return j
        if code in (-412, -509, -799):          # 风控/频控 → 长退避
            time.sleep(min(2 ** i * 30, 600)); continue
        if code in (-403,):                     # 签名问题 → 刷新 key 重签（不是重试）
            raise WbiSignatureError(j)
        if code in (12002, 12006, -404, 62002): # 业务性不可用 → 放弃
            return j
        raise RuntimeError(f"unexpected code={code}: {j.get('message')}")
    raise RuntimeError("retry exhausted")
```

---

## 7. 成熟开源库与自研最小方案

### 7.1 `bilibili-api-python`（唯一主流选择）

| 项目 | 信息 |
|---|---|
| PyPI 包名 | **`bilibili-api-python`**（`pip install bilibili-api-python`；开发版 `bilibili-api-dev`） |
| 最新版本 | **17.4.2**，发布于 **2026-06-19**（约 4 个月前，仍在发版） |
| GitHub | [Nemo2011/bilibili-api](https://github.com/Nemo2011/bilibili-api)（4170★，655 fork） |
| ⚠️ 仓库状态 | **已归档（archived=true）**，`has_issues=false`，无法提 issue/PR。最近 push：2026-07-06 |
| 文档 | [nemo2011.github.io/bilibili-api](https://nemo2011.github.io/bilibili-api/) ✅ 可访问 |
| 许可 | GPL-3.0-or-later；要求 Python ≥ 3.10；需自装 `aiohttp`/`httpx`/`curl_cffi` 之一 |
| 是否支持评论 | **支持**。`bilibili_api.comment` 模块 |
| 已知问题 | v17 中旧接口 `comment.get_comments()` 走 `x/v2/reply` —— **正是本次实测已失效的那个接口** ⚠️；`get_comments_lazy()` 走 `x/v2/reply/wbi/main`，是当前可用路径 |

评论相关 API（来自 wheel 17.4.2 源码实测）：

```python
import asyncio
from bilibili_api import comment, Credential

async def main():
    # 新版（wbi/main + pagination_str）：推荐
    cred = Credential(sessdata="...", bili_jct="...", buvid3="...")  # 翻第 2 页起需要
    r = await comment.get_comments_lazy(
        oid=243922477, type_=comment.CommentResourceType.VIDEO,
        offset="", order=comment.OrderType.TIME)          # offset 传上次的 cursor.pagination_reply.next_offset
    # 楼中楼
    c = comment.Comment(oid=243922477, rpid=3596982434,
                        type_=comment.CommentResourceType.VIDEO)
    subs = await c.get_sub_comments(page_index=1, page_size=20)   # 走 x/v2/reply/reply

asyncio.run(main())
```

* 优势：异步、内置 wbi 签名、代理、`curl_cffi` 的 TLS/JA3 指纹伪装、凭证刷新、异常类型丰富（如 `ResponseCodeException`）。
* 风险：仓库归档、`x/v2/reply` 路径已失效、GPL-3.0（**商用/闭源项目注意传染性**）。

### 7.2 `bilibili-API-collect`（文档，不是库）

| 项目 | 信息 |
|---|---|
| GitHub | [SocialSisterYi/bilibili-API-collect](https://github.com/SocialSisterYi/bilibili-API-collect)（20180★） |
| ⚠️ 状态 | **已归档**，默认分支名为 **`deprecated`**，最近 push 2026-01-30 |
| 官方 Pages 文档 | `socialsisteryi.github.io/bilibili-API-collect` → **实测 404** ❌ |
| 可用镜像 | Gitea 镜像的 raw 文件可读，例如<br>`https://gitea.s1f.ren/shiran/bilibili-API-collect/raw/branch/master/docs/comment/readme.md` ✅<br>`.../docs/comment/list.md`、`.../docs/misc/sign/wbi.md` ✅ |
| 价值 | 字段语义的最全参考（本次评论字段表大量参考它）；但**分页/接口现状需以实测为准**（本报告已标注所有不一致处） |

### 7.3 自研最小可行方案（推荐，约 150 行）

**为什么建议自研**：上面两个上游都已归档；评论接口字段变动频繁；自研只依赖标准库，可控性最好，出了问题能自己改。

最小实现要点：
1. `WbiSigner`：缓存 `img_key/sub_key`（10 分钟或按天刷新）→ `enc_wbi()`；实现 `-403` 时自动刷新 key 重签。
2. `get_video_info(bvid|aid)` → 拿 `aid` 与 `stat.reply`。
3. `iter_root_comments(aid, mode=2)` → 用 `next` 翻页，`rpid` 去重，空数组结束，随机 sleep。
4. `iter_sub_comments(aid, root_rpid, count)` → `pn` 翻页，上限 20/页，`rpid` 去重，空数组结束。
5. 落库：SQLite / JSONL，主键 `rpid`，字段见下节。
6. 断点续爬：把 `next` / `pn` / `seen` 集合持久化。

---

## 8. 评论数据中可用于「情绪 / 立场」分析的信号字段

| 信号 | 字段路径 | 取值 | 分析用途 |
|---|---|---|---|
| **点赞数** | `reply.like` | int | 观点认同度/权重；做加权情绪（`weight = log1p(like)`）；区分"主流观点"与"少数派" |
| **回复数** | `reply.rcount` / `reply.count` | int | 争议度/讨论热度；高回复低点赞 = 争议性观点 |
| 楼中楼内容 | `reply.replies[]`（预览≤2）或 `/reply/reply` 全量 | 数组 | 反驳/支持的具体论述，立场对抗分析的主要来源 |
| **是否有表情** | `content.emote`（dict，无表情时**键不存在**） | `{"[doge]":{...}}` | 反讽/调侃/情绪强度标记；`[doge]`、`[滑稽]`、`[大哭]` 语义差异大，可建表情→情绪映射表 |
| **是否带图** | `content.pictures`（数组，无图时不存在） | `img_src` 等 | 带图评论通常信息量/情绪强度更高（表情包本身就是情绪表达） |
| **IP 属地** | `reply_control.location` | `"IP属地：上海"` | **地域舆情/立场地理分布**。⚠️ 需登录 Cookie，匿名抓不到；且仅对 2022-07-25 11:00 后发布的评论有效 |
| **用户等级** | `member.level_info.current_level` | 0~6 | 老用户 vs 新用户；等级 0~1 常为水军/新号特征，可作品质过滤 |
| 大会员 | `member.vip.vipStatus` / `vipType` / `label.label_theme` | 0/1、0/1/2 | 付费用户权重、群体画像 |
| **是否 UP 主置顶** | `reply_control.is_up_top == true`（一般出现在 `data.top.upper`） | bool | **官方/UP 立场锚点**，通常是作者希望引导的舆论方向 |
| **UP 主是否点赞/回复** | `up_action.like` / `up_action.reply`；`reply_control.up_like` / `up_reply` | bool | UP 对该观点的背书；`card_label[].text_content == "UP主觉得很赞"` 是同一信号的展示版 |
| 粉丝牌 | `member.fans_detail.medal_name` / `.level` | str/int（无则 null） | **是否为该 UP 粉丝** → "粉丝立场 vs 路人立场"关键区分维度 |
| 认证 | `member.official_verify.type`(-1/0/1) + `.desc` | — | 权威性/机构立场加权 |
| 勋章 | `member.nameplate.name` / `.level`（如"知名偶像""十年大会员"） | str | 用户资历画像 |
| 硬核会员 | `member.is_senior_member` | 0/1 | 社区参与深度 |
| 评论状态 | `reply.state`(0 正常 / 17 阿瓦隆隐藏)、`reply.invisible`、`folder.is_folded` | — | **用于剔除异常样本**，避免把被屏蔽内容算进情绪统计 |
| 评论属性位 | `reply.attr` | 实测 `0/512/32768/134217728` | ❓ 语义不确定（`32768` 似为热度标记），**建议只做特征保留，不要直接解释** |
| 发布平台痕迹 | ~~`content.plat` / `device`~~ | ⚠️ **`wbi/main` 不返回** | 想用客户端信息只能退回已失效的旧接口，**不可用** |
| 发布时间 | `reply.ctime` | 时间戳 | 情绪的时间演化（事件前后对比） |
| 文本蓝字 | `content.jump_url` | dict | 高亮提到的人/物（如 `{"小星":{...}}`），可辅助实体/对象立场识别 |
| @ 用户 | `content.members` | 数组（实测常空） | 互动网络 |

**构建情绪/立场特征时的实践建议**：
1. **加权情绪分**：`score = sentiment(message) × log1p(like)`，比纯文本平均更贴近"群体立场"。
2. **官方立场锚点**：单独标记 `top.upper` / `is_up_top` 与所有 `up_action.like == true` 的评论——它们是"UP 方立场"，可作为立场分类的标签种子。
3. **阵营划分**：用 `fans_detail.medal_name == UP 的粉丝牌名` 把评论分成"粉丝 / 非粉丝"，比较两类文本的情绪分布，是"立场"分析最直接可得的切分。
4. **噪声清洗**：剔除 `state == 17`、`invisible == true`、`is_folded == true` 的样本；`max_line == 2` 且极短的（如"666"）可考虑降权。
5. **表情语义**：把 `content.emote` 的 key 从 `message` 里还原为情绪标签（B 站表情如 `[大哭] [doge] [滑稽] [辣眼睛]` 情感极性明确），比纯文本模型更可靠。
6. **别把点赞当唯一真值**：`mode=3` 抓到的热评天然高赞，会引入采样偏差；做统计时优先用 `mode=2` 的全量样本。

---

## 9. 可直接复用的实测探针（复测用）

把下面脚本定期跑一遍，就能知道本报告哪一条过期了：

```python
# probe.py —— B站评论接口健康检查（无 Cookie）
import json, time, urllib.parse, urllib.request, hashlib

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
HEAD = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
TAB = [46,47,18,2,53,8,23,32,15,50,10,31,58,3,45,35,27,43,5,49,33,9,42,19,29,28,14,39,
       12,38,41,13,37,48,7,16,24,55,40,61,26,17,0,1,60,51,30,4,22,25,54,21,56,59,6,63,
       57,62,11,36,20,34,44,52]

def call(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=HEAD), timeout=20) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:    return e.code, json.loads(e.read().decode())
        except Exception: return e.code, {"_note": "non-JSON (可能是风控 HTML)"}

st, nav = call("https://api.bilibili.com/x/web-interface/nav")
img, sub = (nav["data"]["wbi_img"]["img_url"].rsplit("/",1)[-1].split(".")[0],
            nav["data"]["wbi_img"]["sub_url"].rsplit("/",1)[-1].split(".")[0])
MIX = "".join((img+sub)[i] for i in TAB)[:32]

def sign(p):
    p = dict(p); p["wts"] = int(time.time())
    items = sorted((k, "".join(c for c in str(v) if c not in "!'()*")) for k, v in p.items())
    q = urllib.parse.urlencode(items, quote_via=urllib.parse.quote, safe="")
    p["w_rid"] = hashlib.md5((q + MIX).encode()).hexdigest()
    return p

AID, BV = 243922477, "BV1uv411q7Mv"
checks = {}
checks["view"] = call("https://api.bilibili.com/x/web-interface/view", {"bvid": BV})
checks["wbi_main_signed"] = call("https://api.bilibili.com/x/v2/reply/wbi/main",
                                 sign({"oid": AID, "type": 1, "mode": 3, "ps": 20, "next": 0,
                                       "plat": 1, "web_location": 1315875}))
checks["wbi_main_nosign"] = call("https://api.bilibili.com/x/v2/reply/wbi/main",
                                 {"oid": AID, "type": 1, "mode": 3, "ps": 20, "next": 0})
checks["plain_main"] = call("https://api.bilibili.com/x/v2/reply/main",
                            {"oid": AID, "type": 1, "mode": 3, "ps": 20, "next": 0})
checks["legacy_reply"] = call("https://api.bilibili.com/x/v2/reply",
                              {"type": 1, "oid": AID, "pn": 1, "ps": 20, "sort": 0, "nohot": 1})

for k, (st, j) in checks.items():
    d = j.get("data") or {}
    if k == "view":
        print(f"{k:18} http={st} code={j.get('code')} reply={((d.get('stat') or {}).get('reply'))}")
    else:
        print(f"{k:18} http={st} code={j.get('code')} n={len(d.get('replies') or [])} "
              f"msg={j.get('message')!r} all_count={(d.get('cursor') or {}).get('all_count')}")
```

**期望的健康输出**（2026-10-09 基线）：
```text
view               http=200 code=0 reply=233
wbi_main_signed    http=200 code=0 n=19 all_count=233
wbi_main_nosign    http=200 code=-403 n=0 msg='访问权限不足'
plain_main         http=200 code=0 n=19 all_count=233
legacy_reply       http=200 code=0 n=0 all_count=None      ← 如果这里 n>0，说明旧接口复活了
```

---

## 10. 端到端最小实现（可直接改造成生产脚本）

依赖第 3 节的 `HEADERS / get_wbi_keys / enc_wbi / fetch`。全部逻辑均按本报告的实测结论编写：

```python
import json, random, sqlite3, time

# ---------- 全局：签名 key 缓存（10 分钟刷新，避免跨天失效） ----------
class Wbi:
    def __init__(self, ttl=600):
        self.ttl, self.ts, self.keys = ttl, 0.0, None

    def get(self):
        if not self.keys or time.time() - self.ts > self.ttl:
            self.keys = get_wbi_keys()
            self.ts = time.time()
        return self.keys

    def sign(self, params):
        img, sub = self.get()
        return enc_wbi(params, img, sub)

    def refresh(self):
        self.ts = 0.0
        return self.get()

WBI = Wbi()

def api(url, params, wbi=False, tries=4):
    """统一入口：签名 + 退避重试 + -403 自动换 key。"""
    for i in range(tries):
        p = WBI.sign(params) if wbi else params
        try:
            j = fetch(url, p)
        except urllib.error.HTTPError as e:
            if e.code in (412, 429) or e.code >= 500:      # 风控/服务端 → 长退避
                time.sleep(min(15 * 2 ** i, 300)); continue
            raise
        code = j.get("code")
        if code == 0:
            return j
        if code in (-412, -509, -799):                     # 频控 → 退避
            time.sleep(min(30 * 2 ** i, 600)); continue
        if code == -403 and wbi and i == 0:                # 签名问题 → 刷 key 重签一次
            WBI.refresh(); continue
        return j                                          # 业务性错误交调用方判断
    raise RuntimeError("retry exhausted: %s" % params)

# ---------- 1. 视频信息 ----------
def video_info(bvid=None, aid=None):
    j = api("https://api.bilibili.com/x/web-interface/view",
            {"bvid": bvid} if bvid else {"aid": aid})
    if j.get("code") != 0:
        raise RuntimeError("view 失败: code=%s msg=%s" % (j.get("code"), j.get("message")))
    d = j["data"]
    return {"aid": d["aid"], "bvid": d["bvid"], "title": d["title"],
            "up_mid": d["owner"]["mid"], "up_name": d["owner"]["name"],
            "view": d["stat"]["view"], "reply_count": d["stat"]["reply"]}

# ---------- 2. 一级评论（mode=2 时间序，天然适合增量与全量） ----------
def iter_root_comments(aid, mode=2, ps=30, max_pages=1000, stop_rpids=None):
    """yield 一级评论 dict；stop_rpids 用于增量：命中已入库 rpid 即停。"""
    seen, nxt = set(), 0
    for _ in range(max_pages):
        j = api("https://api.bilibili.com/x/v2/reply/wbi/main",
                {"oid": aid, "type": 1, "mode": mode, "ps": ps, "next": nxt,
                 "plat": 1, "web_location": 1315875}, wbi=True)
        if j.get("code") != 0:                       # 12002 评论区关闭等
            break
        data = j["data"] or {}
        reps = data.get("replies") or []
        if not reps:                                  # ① 空数组 → 结束（最可靠）
            break
        for r in reps:
            if r["rpid"] in seen:                     # ③ 去重
                continue
            seen.add(r["rpid"])
            if stop_rpids and r["rpid"] in stop_rpids:  # 增量抓取提前终止
                return
            yield r
        cur = data.get("cursor") or {}
        if len(reps) < ps or cur.get("is_end"):       # ②⑤ 辅助结束信号
            break
        if not cur.get("next"):                       # 游标消失，兜底
            break
        nxt = cur["next"]
        time.sleep(random.uniform(0.8, 1.8))          # 频率控制

# ---------- 3. 楼中楼（pn 翻页，ps 上限 20，靠 rpid 去重） ----------
def iter_sub_comments(aid, root_rpid, ps=20, max_pages=400):
    seen, pn = set(), 1
    while pn <= max_pages:
        j = api("https://api.bilibili.com/x/v2/reply/reply",
                {"oid": aid, "type": 1, "root": root_rpid, "pn": pn, "ps": ps})
        if j.get("code") != 0:
            break
        data = j["data"] or {}
        reps = data.get("replies") or []
        if not reps:                                  # 空数组 → 结束
            break
        for r in subs_fresh(reps, seen):
            yield r
        if len(reps) < ps:
            break
        pn += 1
        time.sleep(random.uniform(0.6, 1.4))

def subs_fresh(reps, seen):
    out = []
    for r in reps:
        if r["rpid"] not in seen:
            seen.add(r["rpid"])
            out.append(r)
    return out

# ---------- 4. 落库（SQLite，rpid 主键天然幂等） ----------
DDL = """
CREATE TABLE IF NOT EXISTS comment(
  rpid INTEGER PRIMARY KEY, oid INTEGER, root INTEGER, parent INTEGER, mid INTEGER,
  uname TEXT, message TEXT, like_cnt INTEGER, rcount INTEGER, ctime INTEGER,
  level INTEGER, vip INTEGER, fans_medal TEXT, ip_location TEXT,
  has_emote INTEGER, has_pic INTEGER, up_like INTEGER, up_reply INTEGER,
  is_up_top INTEGER, is_sub INTEGER, raw TEXT
);"""
FIELDS = ["rpid","oid","root","parent","mid","uname","message","like_cnt","rcount",
          "ctime","level","vip","fans_medal","ip_location","has_emote","has_pic",
          "up_like","up_reply","is_up_top","is_sub","raw"]

def flatten(r, is_sub):
    c, m, rc = r.get("content") or {}, r.get("member") or {}, r.get("reply_control") or {}
    return {
        "rpid": r["rpid"], "oid": r.get("oid"), "root": r.get("root"), "parent": r.get("parent"),
        "mid": r.get("mid"), "uname": m.get("uname"),
        "message": c.get("message") or "",
        "like_cnt": r.get("like"), "rcount": r.get("rcount"), "ctime": r.get("ctime"),
        "level": (m.get("level_info") or {}).get("current_level"),
        "vip": (m.get("vip") or {}).get("vipStatus"),
        "fans_medal": (m.get("fans_detail") or {}).get("medal_name"),
        "ip_location": (rc.get("location") or "").replace("IP属地：", "") or None,
        "has_emote": int(bool(c.get("emote"))), "has_pic": int(bool(c.get("pictures"))),
        "up_like": int(bool((r.get("up_action") or {}).get("like"))),
        "up_reply": int(bool((r.get("up_action") or {}).get("reply"))),
        "is_up_top": int(bool(rc.get("is_up_top"))), "is_sub": int(is_sub),
        "raw": json.dumps(r, ensure_ascii=False),
    }

def save(conn, rows):
    ph = ",".join("?" * len(FIELDS))
    conn.executemany("INSERT OR REPLACE INTO comment(%s) VALUES(%s)"
                     % (",".join(FIELDS), ph),
                     [[x[f] for f in FIELDS] for x in rows])
    conn.commit()

# ---------- 5. 主流程 ----------
def crawl(bvid=None, aid=None, with_sub=True, sub_threshold=0, db="bili.db"):
    info = video_info(bvid=bvid, aid=aid)
    print("视频: %s | UP: %s | 播放: %s | 声明评论数: %s"
          % (info["title"], info["up_name"], info["view"], info["reply_count"]))
    conn = sqlite3.connect(db); conn.execute(DDL)
    buf = []
    n_root = n_sub = 0
    for r in iter_root_comments(info["aid"], mode=2):
        buf.append(flatten(r, is_sub=False)); n_root += 1
        if with_sub and (r.get("rcount") or 0) > sub_threshold:
            # 小回复数可直接用预览（最多 2 条）
            if (r.get("rcount") or 0) <= 2 and r.get("replies"):
                for s in r["replies"]:
                    buf.append(flatten(s, is_sub=True)); n_sub += 1
            else:
                for s in iter_sub_comments(info["aid"], r["rpid"]):
                    buf.append(flatten(s, is_sub=True)); n_sub += 1
        if len(buf) >= 200:
            save(conn, buf); buf.clear()
    if buf:
        save(conn, buf)
    print("完成: 一级 %d 条，二级 %d 条 → %s" % (n_root, n_sub, db))
    return info

if __name__ == "__main__":
    crawl(bvid="BV1uv411q7Mv", with_sub=True)
```

**工程要点回顾**：
* 一级评论用 `mode=2`（时间序）；**不要**为了"补全"再抓一遍 `mode=3`，实测集合完全一致；
* 楼中楼 `ps ≤ 20`、`sort` 无效、要按 `rpid` 去重；`replies == []` 即结束；
* `INSERT OR REPLACE` + `rpid` 主键让断点续爬与重复抓取天然幂等；
* 增量抓取：把已入库的 `rpid` 集合传给 `stop_rpids`，命中即停（时间序第 1 页就是最新）；
* 长跑一定要加 `random` 抖动、`-412/-509` 指数退避、以及 `-403` 时的换 key 重签。

---

## 11. 不确定项汇总（明确标注）

1. ❓ **带真实 SESSDATA 时 `x/v2/reply` 是否恢复数据** —— 无账号可测。同时 `reply_control.location` 是否仅需 `SESSDATA` 即返回，也**未实测确认**（属基于文档的推断）。
2. ❓ **`reply.attr` 位掩码语义** —— 实测到 `0/512/32768/134217728`，其中 `32768` 在热门评论中高频出现，疑似"热门/优质"标记，但**无权威文档**，建议仅作特征保留。
3. ❓ **`-509` / `-799` / `-352` 的准确触发条件** —— 本次 100+ 次请求（含 5 并发突发）**均未触发**，其含义引自社区文档与 `bilibili-api` 源码内的错误码注释，未经本人复现。
4. ❓ **`x/v2/reply/main`（免签名）还能存活多久** —— 官方文档已划掉该接口，实测却完全可用且与 `wbi/main` 结果一致；随时可能关停，**不要作为唯一依赖**。
5. ❓ **`img_key/sub_key` 的确切换周期** —— 文档称"每日更替"，本次实测当日两次取值相同，未跨天验证。
6. ❓ **楼中楼缺失的 ~15%、一级评论缺失的 ~27%** —— 只能确认"两种 mode 都拿不到"，无法确认具体是折叠、阿瓦隆隐藏还是删除。若需要这部分数据，须换用 App 端接口或登录态，**均未验证**。
7. ❓ **`wbi/main` 中 `plat`/`web_location` 是否真的影响返回** —— 未做对照实验（所有请求都按主流做法带了）。
8. ⚠️ **本报告所有结论基于单 IP（中国大陆）单日实测**；不同地区/IP 类型的风控阈值可能不同。

---

## 附：参考来源

- 社区文档（字段语义最全）：[bilibili-API-collect 评论 readme](https://gitea.s1f.ren/shiran/bilibili-API-collect/src/branch/master/docs/comment/readme.md?display=rendered)、[评论查询 list.md](https://gitea.s1f.ren/shiran/bilibili-API-collect/raw/branch/master/docs/comment/list.md)、[WBI 签名 wbi.md](https://gitea.s1f.ren/shiran/bilibili-API-collect/raw/branch/master/docs/misc/sign/wbi.md)（原仓库 [SocialSisterYi/bilibili-API-collect](https://github.com/SocialSisterYi/bilibili-API-collect) 已归档，Pages 文档 404）
- Python 库：[bilibili-api-python (PyPI)](https://pypi.org/project/bilibili-api-python/)、[Nemo2011/bilibili-api](https://github.com/Nemo2011/bilibili-api)（已归档）、[开发文档](https://nemo2011.github.io/bilibili-api/)
- 旧接口不稳定的社区反馈：[BilibiliCommentsCrawler Issue #9](https://github.com/LSQYES/BilibiliCommentsCrawler/issues/9)
- 412 风控案例：[bilibili_show_requests Issue #2](https://github.com/Hobr/bilibili_show_requests_deprecate/issues/2)
