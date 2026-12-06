"""命令行入口。

常用命令::

    # 抓 B 站视频评论并落盘
    python -m bclens crawl BV1xx411c7mD --pages 5 --out data/

    # 分析本地语料并生成 HTML 报告
    python -m bclens analyze data/BV1xx411c7mD.jsonl --report report.html

    # 只跑情绪判定，看单条文本的判定依据
    python -m bclens explain "太典了，这波优化我直接绷不住了"

    # 从语料里挖掘词典尚未收录的新黑话
    python -m bclens mine data/ --top 60

    # 词库体检
    python -m bclens lexicon --review docs/词库审阅稿.md
"""

from __future__ import annotations

import argparse
import glob
import json
import pathlib
import sys
from typing import List, Optional, Sequence

from . import config


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
def setup_console() -> None:
    """把 Windows 控制台切到 UTF-8。

    不设置的话，打包成 exe 后在默认的 GBK 代码页下中文全是乱码
    （``中文`` 显示成 ``����``）。这里同时改代码页与 Python 流的编码，
    两者缺一不可：只改代码页，Python 仍按旧编码写字节；
    只改流编码，控制台仍按旧代码页解释字节。
    """
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)   # type: ignore[attr-defined]
        ctypes.windll.kernel32.SetConsoleCP(65001)         # type: ignore[attr-defined]
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def _collect_inputs(patterns: Sequence[str]) -> List[pathlib.Path]:
    """把命令行给的路径/通配符展开成文件列表。"""
    files: List[pathlib.Path] = []
    for pattern in patterns:
        p = pathlib.Path(pattern)
        if p.is_dir():
            for suffix in ("*.jsonl", "*.json", "*.csv", "*.txt"):
                files.extend(sorted(p.glob(suffix)))
        elif p.is_file():
            files.append(p)
        else:
            files.extend(sorted(pathlib.Path(x) for x in glob.glob(pattern)))
    # 去重且保持顺序
    seen, out = set(), []
    for f in files:
        if f not in seen:
            seen.add(f)
            out.append(f)
    return out


def _progress(message: str) -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------
# crawl：抓 B 站评论
# --------------------------------------------------------------------------
def cmd_crawl(args: argparse.Namespace) -> int:
    from .fetch.bili import BiliClient
    from .store.corpus import save_corpus

    client = BiliClient(
        cookie=args.cookie,
        delay=args.delay,
        jitter=args.jitter,
        include_replies=not args.no_replies,
        max_replies_per_root=args.max_replies,
        verbose=True,
    )

    meta = client.get_video_meta(args.video)
    print(f"视频：{meta.title}")
    print(f"UP主：{meta.owner_name} | 播放 {meta.view} | 评论数 {meta.reply}")
    if not meta.bvid:
        print("！未能解析出 BV 号，请检查输入")
        return 2

    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{meta.bvid}.jsonl"
    meta_path = out_dir / f"{meta.bvid}.meta.json"

    print(f"开始抓取（最多 {args.pages} 页一级评论"
          f"{'，含楼中楼' if not args.no_replies else '，不含楼中楼'}）…")

    saved = 0
    buffer = []
    try:
        for comment in client.iter_comments(
                meta.bvid, max_pages=args.pages, mode=args.mode,
                max_comments=args.limit):
            comment.bvid = meta.bvid
            buffer.append(comment)
            saved += 1
            if len(buffer) >= 100:
                save_corpus(buffer, target, append=True)
                buffer.clear()
    except KeyboardInterrupt:
        print("\n已中断，正在保存已抓取的数据…")
    finally:
        if buffer:
            save_corpus(buffer, target, append=True)

    meta_path.write_text(json.dumps(meta.to_dict(), ensure_ascii=False, indent=2),
                         encoding="utf-8")
    print(f"\n完成：{saved} 条评论 -> {target}")
    print(f"元信息 -> {meta_path}")
    print(f"请求 {client.http.request_count} 次，错误 {client.http.error_count} 次")
    if saved and meta.reply:
        print(f"覆盖率：约 {saved / meta.reply:.1%}"
              f"（B 站会过滤掉部分评论，抓取率通常达不到 100%）")
    if not saved:
        print("\n提示：一条也没抓到。可能原因：视频无评论、被风控、或接口变动。"
              "\n     可尝试 --cookie 提供 SESSDATA 后重试。")
        return 1

    print(f"\n下一步：python -m bclens analyze {target} --report report.html")
    return 0


# --------------------------------------------------------------------------
# analyze：分析语料并生成报告
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# analyze：分析并出报告
# --------------------------------------------------------------------------
def cmd_analyze(args: argparse.Namespace) -> int:
    from .analysis.pipeline import analyze_comments
    from .models import VideoMeta
    from .store.corpus import load_corpus, merge_dedupe

    files = _collect_inputs(args.inputs)
    if not files:
        print("没有找到任何输入文件。请检查路径，或用 python -m bclens crawl 先抓数据。")
        return 2
    print(f"输入文件 {len(files)} 个：")
    for f in files:
        print(f"  · {f}")

    comments = merge_dedupe(files) if len(files) > 1 else load_corpus(files[0])
    print(f"载入评论 {len(comments)} 条（已去重）")
    if not comments:
        print("语料为空，无法分析。")
        return 1

    # 若同目录有 meta 文件则一并读入
    meta = None
    meta_path = files[0].with_suffix(".meta.json")
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            meta = None

    print("判定情绪中…")
    engine = None
    strategy = getattr(args, "engine", None) or ("blend" if getattr(args, "ml", False) else None)
    if strategy and strategy != "rule":
        from .ml.hybrid import HybridEngine
        engine = HybridEngine(strategy=strategy)
        print("引擎：" + str(getattr(engine, "describe", lambda: engine)()))
        if not engine.has_model:
            print("!! 模型不可用，已退回纯规则判定")
            print("   启用融合：把微调模型放到程序同级的 bclens_ml/bert/ 目录，"
                  "并安装 torch + transformers")
    result = analyze_comments(comments, meta=meta, top_words=args.top_words,
                              include_general=not args.lexicon_only,
                              engine=engine)
    if engine is not None:
        st = engine.stats_dict()
        if strategy != "rule":
            print(f"判定路由：模型改判 {st.get('by_model', 0)} 条"
                  f"（{st.get('model_override_ratio', 0):.1%}），"
                  f"与规则一致 {st.get('agree', 0)} 条，"
                  f"分歧 {st.get('conflict', 0)} 条")
    print()
    print(result.summary())

    if args.json:
        out = pathlib.Path(args.json)
        out.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
                       encoding="utf-8")
        print(f"\n结构化结果 -> {out}")

    if args.report:
        from .report.builder import build_report

        out = build_report(result, args.report, title=args.title)
        print(f"HTML 报告 -> {out}")

    if args.export:
        from .store.corpus import save_corpus

        labeled = [a.comment for a in result.comments]
        out = save_corpus(labeled, args.export)
        print(f"已导出评论 -> {out}")

    return 0


# --------------------------------------------------------------------------
# explain：单条文本判定依据
# --------------------------------------------------------------------------
def cmd_explain(args: argparse.Namespace) -> int:
    from .analysis.pipeline import default_engine

    engine = default_engine()
    engine_name = getattr(args, "engine", None)
    if engine_name and engine_name != "rule":
        from .ml.hybrid import HybridEngine
        engine = HybridEngine(strategy=engine_name)
    texts = args.texts
    if not texts and not sys.stdin.isatty():
        texts = [line.strip() for line in sys.stdin if line.strip()]
    if not texts:
        print("请提供要分析的文本，例如：")
        print('  python -m bclens explain "太典了，这波优化我直接绷不住了"')
        return 2

    for i, text in enumerate(texts):
        if i:
            print()
        print(engine.explain(text))
    return 0


# --------------------------------------------------------------------------
# mine：新词发现
# --------------------------------------------------------------------------
def cmd_mine(args: argparse.Namespace) -> int:
    from .analysis.newword import NewWordMiner
    from .nlp.lexicon import load_default_lexicon
    from .nlp.tokenizer import build_default_tokenizer
    from .store.corpus import load_corpus

    files = _collect_inputs(args.inputs)
    if not files:
        print("没有找到输入文件。")
        return 2

    texts: List[str] = []
    for f in files:
        for comment in load_corpus(f):
            if comment.content:
                texts.append(comment.content)
    print(f"语料 {len(texts)} 条，开始统计 n-gram…")

    # 已知词集合要尽量全：黑话词典 + 专名表 + 分词器词表 + 停用词。
    # 只传黑话词典的话，像「死亡」「孤独」这种普通词也会被当成「新词」冒出来。
    lexicon = load_default_lexicon()
    tokenizer = build_default_tokenizer()
    known = set(getattr(lexicon, "_index", {}) or {})
    known |= set(getattr(tokenizer, "words", set()) or set())
    known |= set(tokenizer.stopwords)

    miner = NewWordMiner(min_freq=args.min_freq)
    miner.fit(texts)
    candidates = miner.known_filter(known) if known else miner.mine(top_k=args.top)

    print(f"\n发现 {len(candidates)} 个候选（词典未收录），Top {args.top}：\n")
    print("%-14s %6s %10s %10s %10s %9s" %
          ("候选词", "频次", "凝固度", "左熵", "右熵", "得分"))
    print("-" * 66)
    for c in candidates[:args.top]:
        print("%-14s %6d %10.3f %10.3f %10.3f %9.3f" %
              (c.word, c.freq, c.cohesion, c.left_entropy, c.right_entropy, c.score))

    if args.out:
        out = pathlib.Path(args.out)
        out.write_text(json.dumps([c.to_dict() for c in candidates[:args.top]],
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n候选词已写出 -> {out}")
        print("提示：这份结果需要**人工筛选**。挖出的词里既有真正的新梗/新角色"
              "（如「遐蝶」「黄金裔」），也会有普通词（如「死亡」「主线」）——"
              "后者只是不在你的黑话词典里而已。")
        print("确认的新词：写进 bclens/nlp/data/slang_custom.json（黑话）"
              "或 entities.json（专名）即可被后续分析使用。")
    return 0


# --------------------------------------------------------------------------
# lexicon：词库信息 / 生成审阅稿
# --------------------------------------------------------------------------
def cmd_lexicon(args: argparse.Namespace) -> int:
    from .nlp.lexicon import load_default_lexicon

    lexicon = load_default_lexicon()
    stats = lexicon.stats()
    print("=" * 56)
    print("词库概况")
    print("=" * 56)
    print(f"词目数    : {stats['entries']}")
    print(f"写法数    : {stats['forms']}（含变体）")
    print(f"正面/负面/中性: {stats['positive']} / {stats['negative']} / {stats['neutral']}")
    print(f"反讽标记词: {stats['irony']}")
    print("\n分类分布：")
    for cat, n in sorted(stats["categories"].items(), key=lambda x: -x[1]):
        print(f"  {cat:<10} {n:>4}")

    if args.review:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
        from tools.render_lexicon_review import load, render

        paths = [config.DATA_DIR / name for name in
                 ("slang_negative.json", "slang_positive.json", "slang_override.json")]
        entries = load([str(p) for p in paths if p.is_file()])
        render(entries, args.review)
        print(f"\n审阅稿 -> {args.review}")
    return 0


# --------------------------------------------------------------------------
# 参数
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bclens",
        description="视频评论情绪分析与词云统计",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--version", action="version", version="bclens 0.1.0")
    sub = parser.add_subparsers(dest="command")

    # crawl
    p = sub.add_parser("crawl", help="抓取 B 站视频评论")
    p.add_argument("video", help="BV 号 / av 号 / 视频链接 / b23.tv 短链")
    p.add_argument("--pages", type=int, default=10, help="抓取页数，每页 20 条（默认 10）")
    p.add_argument("--limit", type=int, default=0, help="最多抓多少条（0 表示不限）")
    p.add_argument("--mode", type=int, default=config.MODE_HOT,
                   choices=[config.MODE_HOT, config.MODE_TIME],
                   help="3=热度排序（默认），2=时间排序")
    p.add_argument("--no-replies", action="store_true", help="不抓楼中楼")
    p.add_argument("--max-replies", type=int, default=60,
                   help="每条根评论最多抓多少楼中楼（默认 60）")
    p.add_argument("--cookie", default=None, help="Cookie 字符串或文件路径")
    p.add_argument("--delay", type=float, default=config.DEFAULT_DELAY,
                   help=f"请求间隔秒数（默认 {config.DEFAULT_DELAY}）")
    p.add_argument("--jitter", type=float, default=config.DEFAULT_DELAY_JITTER)
    p.add_argument("--out", default="data", help="输出目录（默认 data/）")
    p.set_defaults(func=cmd_crawl)

    # analyze
    p = sub.add_parser("analyze", help="分析语料并生成报告")
    p.add_argument("inputs", nargs="+", help="语料文件或目录（支持 *.jsonl 等）")
    p.add_argument("--report", default=None, help="输出 HTML 报告路径")
    p.add_argument("--json", default=None, help="输出结构化 JSON 结果")
    p.add_argument("--export", default=None, help="把带情绪标注的评论另存一份")
    p.add_argument("--title", default=None, help="报告标题")
    p.add_argument("--top-words", type=int, default=120, help="词频取前多少")
    p.add_argument("--lexicon-only", action="store_true",
                   help="仅用核心词典（快、但残缺：连「好看」「诋毁」「好吃」这类"
                        "基础评价词都不认识）。默认加载完整词典，"
                        "包含通用情感词与评论口语词")
    p.add_argument("--ml", action="store_true",
                   help="（兼容别名）等价于 --engine blend")
    p.add_argument("--engine", default=None,
                   choices=["rule", "bert", "bert_first", "by_class", "blend"],
                   help="判定引擎：rule=纯规则（默认）；bert=纯预训练模型；"
                        "bert_first=模型有把握就采信模型；"
                        "by_class=分车道（模型判负面即采信，其余照规则）；"
                        "blend=规则与模型加权融合。"
                        "模型文件位于 bclens/ml/bert 或 exe 同级的 bclens_ml/bert，"
                        "缺失或未装 torch/transformers 时自动退回纯规则")
    p.set_defaults(func=cmd_analyze)

    # explain
    p = sub.add_parser("explain", help="查看单条文本的判定依据")
    p.add_argument("texts", nargs="*", help="要分析的文本（可多条）")
    p.add_argument("--engine", default=None,
                   choices=["rule", "bert", "bert_first", "by_class", "blend"],
                   help="用哪个引擎解释：rule=纯规则（默认）；blend 等会额外"
                        "打印模型概率与最终由谁裁定")
    p.set_defaults(func=cmd_explain)

    # mine
    p = sub.add_parser("mine", help="从语料中挖掘词典未收录的新词 / 新梗")
    p.add_argument("inputs", nargs="+")
    p.add_argument("--top", type=int, default=60)
    p.add_argument("--min-freq", type=int, default=5)
    p.add_argument("--out", default=None, help="把候选词写出为 JSON")
    p.set_defaults(func=cmd_mine)

    # lexicon
    p = sub.add_parser("lexicon", help="查看词库概况 / 生成审阅稿")
    p.add_argument("--review", default=None, help="生成 Markdown 审阅稿的路径")
    p.set_defaults(func=cmd_lexicon)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"\n执行失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        if "--debug" in (argv or sys.argv):
            raise
        return 1


if __name__ == "__main__":
    sys.exit(main())
