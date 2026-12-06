"""全局配置与常量。"""

from __future__ import annotations

import os
import pathlib
import sys
from typing import Any, Dict

# --------------------------------------------------------------------------
# 路径
# --------------------------------------------------------------------------
PACKAGE_DIR = pathlib.Path(__file__).resolve().parent


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包出来的 exe 里。"""
    return bool(getattr(sys, "frozen", False))


def _bundle_dir() -> pathlib.Path:
    """PyInstaller 解包目录（onefile 模式下每次启动都不同）。"""
    return pathlib.Path(getattr(sys, "_MEIPASS", PACKAGE_DIR))


def _external_dir(name: str) -> pathlib.Path | None:
    """exe 同级的可选外部目录。

    打包后的词典是只读的，但「能改词典」恰恰是这个工具的核心用法，
    所以约定：如果 exe 旁边存在 ``bclens_data/``，就优先用它，
    用户可以把它解压出来随意增删词条。
    """
    if not is_frozen():
        return None
    candidate = pathlib.Path(sys.executable).resolve().parent / name
    return candidate if candidate.is_dir() else None


def _resolve_data_dir() -> pathlib.Path:
    external = _external_dir("bclens_data")
    if external is not None:
        return external
    if is_frozen():
        bundled = _bundle_dir() / "bclens" / "nlp" / "data"
        if bundled.is_dir():
            return bundled
    return PACKAGE_DIR / "nlp" / "data"


def _resolve_assets_dir() -> pathlib.Path:
    external = _external_dir("bclens_assets")
    if external is not None:
        return external
    if is_frozen():
        bundled = _bundle_dir() / "bclens" / "report" / "assets"
        if bundled.is_dir():
            return bundled
    return PACKAGE_DIR / "report" / "assets"


DATA_DIR = _resolve_data_dir()
ASSETS_DIR = _resolve_assets_dir()

# 用户自定义词典目录（优先级高于内置）：
#   - 环境变量 BCLENS_HOME 指定的目录
#   - 当前工作目录下的 .bclens/
#   - 用户主目录下的 .bclens/
#   - exe 同级目录下的 .bclens/（便携模式）
#
# 注意：这里**刻意不在 import 期求值**。原实现把 candidates 建成模块级列表，
# 导致两件事：① `Path.cwd()` 被固化成「首次 import 时」的目录，程序运行中
# 切换工作目录后自定义词典就找不到了；② `Path.home()` 在没有 HOME/USERPROFILE
# 的环境里会抛 RuntimeError，整个包连 import 都过不去（打包后的便携环境
# 实测踩到过）。改成每次调用时现算。
def safe_home() -> pathlib.Path | None:
    """取用户主目录；取不到返回 None，绝不抛异常。"""
    try:
        return pathlib.Path.home()
    except (RuntimeError, OSError):
        pass
    for name in ("USERPROFILE", "HOME", "HOMEDRIVE"):
        raw = os.environ.get(name)
        if not raw:
            continue
        try:
            return pathlib.Path(raw)
        except (RuntimeError, OSError):
            continue
    return None


def custom_dir_candidates() -> list[pathlib.Path | None]:
    """候选的自定义目录（每次调用重新计算）。"""
    home = safe_home()
    return [
        pathlib.Path(os.environ["BCLENS_HOME"]) if os.environ.get("BCLENS_HOME") else None,
        pathlib.Path.cwd() / ".bclens",
        (home / ".bclens") if home is not None else None,
        (pathlib.Path(sys.executable).resolve().parent / ".bclens") if is_frozen() else None,
    ]


def custom_dirs() -> list[pathlib.Path]:
    """返回存在的用户自定义词典目录列表。"""
    seen, out = set(), []
    for p in custom_dir_candidates():
        if p is None or not p.is_dir():
            continue
        key = str(p.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


# --------------------------------------------------------------------------
# 情绪标签
# --------------------------------------------------------------------------
LABEL_POS = "pos"
LABEL_NEG = "neg"
LABEL_NEU = "neu"

LABEL_NAMES_ZH = {
    LABEL_POS: "正面",
    LABEL_NEG: "负面",
    LABEL_NEU: "中性",
}

# 判定阈值：归一化得分绝对值小于该值判为中性。
#
# **正负两侧用不同阈值**，这是实测出来的结论，不是拍脑袋：
# 在 500 条独立标注上，规则的错误里 91 条是「正面被漏判成中性」（占近一半），
# 而负面方向反而容易误抓。原因不难理解——**中文的正面评价普遍更含蓄**
# （「感觉可以当c了」「读音超级美味」），负面表达则直白得多
# （「垃圾」「退环境」「劝退」）。
#
# 用同一阈值必然顾此失彼。在「一半调参、一半验证」的实验中，非对称阈值
# （正 0.105 / 负 0.15）在**未参与调参**的验证集上：
#
#   ============  ========  ========
#   配置          准确率    宏F1
#   ============  ========  ========
#   原对称 0.15    61.6%     0.451
#   对称 0.105     59.6%     0.498
#   非对称         65.6%     0.532   ← 准确率与宏F1 同时提升
#   ============  ========  ========
NEUTRAL_THRESHOLD = 0.15      # 负面方向（同时也是兼容用的默认值）
POSITIVE_THRESHOLD = 0.105    # 正面方向：更低，因为正面表达更含蓄
# 得分归一化时的软饱和尺度
SCORE_SATURATION = 3.2

# --------------------------------------------------------------------------
# 语料类型预设
# --------------------------------------------------------------------------
# 决定阈值的**不是领域，而是语料里中性的比例**。两类语料的分布根本不同：
#
# * **讨论型**（争议话题、黑话社区）：60~80% 是提问、玩梗、纯表态，反讽密度高。
#   门槛放低会把「典」「急了」这类梗全打成负面。
#   实测二游 500 条标注（中性 66.2%）：neg=0.15 宏F1 0.539，降到 0.09 掉到 0.504、
#   降到 0.05 掉到 0.504，且严格准确率从 66.8% 掉到 59.2%。
#
# * **评价型**（商品 / 外卖 / 酒店）：用户主动打分，几乎不存在中性文本——
#   waimai_10k 11987 条里 0 条中性，ChnSentiCorp 7765 条里 0 条中性。
#   这类语料用低阈值更划算：waimai 上 neg=0.09 宏F1 0.691，
#   而 neg=0.15 只有 0.681。
#
# .. warning::
#   **不能用二分类评价集去调讨论型的阈值**。那批数据没有中性样本可误判，
#   调出来的低阈值套到 B 站评论区，会把大量中性评论打成负面。
#   这是 2026-10 那次阈值扫描踩过的坑。
THRESHOLD_PRESETS: Dict[str, Dict[str, Any]] = {
    "discussion": {"neg": 0.15, "pos": 0.105, "label": "讨论 / 争议 / 黑话"},
    "review": {"neg": 0.09, "pos": 0.080, "label": "评价 / 商品 / 服务"},
}
#: 默认预设。讨论型覆盖本项目的主要场景，所以默认它。
DEFAULT_PRESET = "discussion"


def preset_thresholds(name: str | None) -> Dict[str, float]:
    """取某个预设的阈值；未知名字回落到默认预设。"""
    p = THRESHOLD_PRESETS.get(name or DEFAULT_PRESET)
    if p is None:
        p = THRESHOLD_PRESETS[DEFAULT_PRESET]
    return {"neg": float(p["neg"]), "pos": float(p["pos"])}


def suggest_preset(neu_ratio: float) -> str | None:
    """按中性比例给一句建议：语料偏哪一类，就该用哪套阈值。

    返回 ``"review"`` / ``"discussion"`` 表示「建议切到这个」，
    返回 ``None`` 表示当前口径没问题。
    """
    if neu_ratio < 0.40:
        return "review"
    if neu_ratio > 0.55:
        return "discussion"
    return None

# --------------------------------------------------------------------------
# 网络
# --------------------------------------------------------------------------
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

API_VIEW = "https://api.bilibili.com/x/web-interface/view"
API_NAV = "https://api.bilibili.com/x/web-interface/nav"
API_FINGER_SPI = "https://api.bilibili.com/x/frontend/finger/spi"
API_REPLY_MAIN = "https://api.bilibili.com/x/v2/reply/main"
API_REPLY_WBI_MAIN = "https://api.bilibili.com/x/v2/reply/wbi/main"
API_REPLY_LIST = "https://api.bilibili.com/x/v2/reply"
API_REPLY_SUB = "https://api.bilibili.com/x/v2/reply/reply"

# 默认请求间隔（秒）。B 站对高频访问敏感，请勿调得过低。
DEFAULT_DELAY = 0.55
DEFAULT_DELAY_JITTER = 0.15
DEFAULT_TIMEOUT = 15
DEFAULT_RETRIES = 3

# 触发限流时的退避基准（秒）
BACKOFF_BASE = 6.0

# 评论排序模式
MODE_HOT = 3   # 热度排序
MODE_TIME = 2  # 时间排序

# 单页评论数上限（B 站服务端限制 20）
PAGE_SIZE = 30
