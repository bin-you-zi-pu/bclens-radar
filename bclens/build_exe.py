"""一键把 bclens 打包成 Windows exe。

用法::

    python build_exe.py            # 打包图形界面版（推荐普通用户）
    python build_exe.py --cli      # 只打包命令行版
    python build_exe.py --both     # 两个都打
    python build_exe.py --console  # 图形版也保留控制台窗口（排错用）

产物在 ``dist/`` 下：

    bclens-gui.exe   图形界面，双击即用
    bclens.exe       命令行版，供脚本/批处理调用

关于词典
--------
默认词典会被打进 exe，开箱即用。想改词典有两种方式（都不需要重新打包）：

1. 在 ``%USERPROFILE%\\.bclens\\`` 下放 ``slang_custom.json`` / ``userdict.txt``；
2. 运行一次 exe（会把词典释放到输出目录），或手动把 ``bclens/nlp/data``
   复制成 exe 同级的 ``bclens_data/`` 目录，程序会优先读取它。
"""

from __future__ import annotations

import argparse
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"

# 需要随包分发的数据（源目录 -> 包内路径）
DATA_FILES = [
    ("bclens/nlp/data", "bclens/nlp/data"),
    ("bclens/report/assets", "bclens/report/assets"),
    # 机器学习模型（约 420 KB）。它**不是默认路径**——实测在 5000 条同领域
    # 标注上，模型 67.2% 低于规则 77.5%，所以默认走纯规则；带上它是为了
    # 让 `--ml` 开关可用，使用者可以自己复现这个对比。
    ("bclens/ml/data", "bclens/ml/data"),
]


def check_pyinstaller() -> bool:
    try:
        import PyInstaller  # noqa: F401
        return True
    except ImportError:
        print("未安装 PyInstaller。请先执行：")
        print("    python -m pip install pyinstaller")
        return False


#: 带模型版（--with-bert）需要打进包的东西
BERT_DATA = [
    ("bclens/ml/bert", "bclens/ml/bert"),
]
#: torch 里体积大又用不到的部分（CUDA / 测试 / 分布式）
TORCH_TRIM = [
    "torch.cuda", "torch.test", "torch.distributed", "torch.utils.tensorboard",
    "torchvision", "torchaudio", "torch._dynamo", "torch._inductor",
    "torch.onnx", "torch.jit", "torch.fx",
]


def sep() -> str:
    """--add-data 的分隔符（Windows 用分号）。"""
    return ";" if sys.platform.startswith("win") else ":"


def _torch_lib_dir() -> pathlib.Path | None:
    """返回 torch 的 DLL 目录（``torch/lib``），找不到返回 None。"""
    try:
        import torch
    except Exception:
        return None
    lib = pathlib.Path(torch.__file__).resolve().parent / "lib"
    return lib if lib.is_dir() else None


def clean_dist(keep=("输出", "bclens_data", ".bclens", "bclens_ml",
                     "使用说明.txt", "带模型版.bat")) -> None:
    """清理 dist / build，但**保留用户的产物**。

    这里有个踩过的坑：开发时为了重新打包直接 ``Remove-Item dist -Recurse``，
    会把用户在 exe 同级生成的「输出」目录（语料 + 报告）一并删除，
    而且 ``Remove-Item`` 不进回收站，删了就找不回来。

    所以清理时把这类目录移到临时位置，打完包再移回。
    用这个函数取代手写 Remove-Item。
    """
    stash = ROOT / ".dist_keep"
    saved = []
    if DIST.exists() and keep:
        stash.mkdir(exist_ok=True)
        for name in keep:
            src = DIST / name
            if src.exists():
                dst = stash / name
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                shutil.move(str(src), str(dst))
                saved.append(name)
                print(f"  暂存 {name}/（打包后还原）")
    for path in (DIST, BUILD):
        shutil.rmtree(path, ignore_errors=True)
    if saved:
        DIST.mkdir(parents=True, exist_ok=True)
        for name in saved:
            shutil.move(str(stash / name), str(DIST / name))
        shutil.rmtree(stash, ignore_errors=True)
        print(f"  已还原 {len(saved)} 个目录到 dist/")


def build(name: str, entry: str, windowed: bool, console_keep: bool,
          icon: pathlib.Path | None, with_bert: bool = False,
          onedir: bool = False) -> pathlib.Path:
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        # onefile 把 DLL 塞进压缩包、运行时解到临时目录，torch 的
        # c10.dll 在那个环境下会报 WinError 1114（初始化例程失败）。
        # onedir 让 DLL 就躺在程序旁边，torch 能正常加载。
        *([] if onedir else ["--onefile"]),
        "--name", name,
        "--paths", str(ROOT),
        # bclens/__init__.py 用的是惰性导入（__getattr__），
        # 静态分析看不到那些子模块，必须显式收集，否则运行时会 ImportError。
        "--collect-submodules", "bclens",
        # 显式排除重型可选依赖，理由：
        # 1) 核心链路（爬取→判定→词云→报告）是**零第三方依赖**的标准库实现；
        # 2) 融合引擎用的 torch / transformers 是**可选**的，且都是函数内惰性
        #    import。默认不打包，exe 保持 30MB 的绿色版形态；
        #    需要融合能力时用 `--with-bert`（见下），会把这些一并收进去。
        # 3) 实测不排除时，PyInstaller 会顺着 torch → sklearn 的 hook 链
        #    卡死（日志零增长），根本打不出包来。所以 --with-bert 模式下
        #    必须显式排除 CUDA 相关的大块头。
        "--exclude-module", "sklearn",
        "--exclude-module", "scipy",
        "--exclude-module", "pytest",
        "--exclude-module", "pandas",
        "--exclude-module", "PIL",
        "--exclude-module", "matplotlib",
        "--exclude-module", "IPython",
    ]
    if with_bert:
        # 带模型版：打进 torch + transformers + 微调模型，
        # 让 exe 自己就能跑 `--engine by_class` 分车道融合
        # （实测负面召回 21.6% → 37.8%）。
        #
        # 注意**不要用 --collect-all transformers**，也**不要**收
        # `transformers.models` 整包：后者会把几百个模型实现（bamba、
        # camembert……）全部收进来，实测分析阶段就卡几分钟。
        # 我们只用 BertForSequenceClassification，所以只收 bert/roberta 两个。
        for mod in ("transformers",
                    "transformers.models.bert",
                    "transformers.models.roberta",
                    "transformers.tokenization_utils",
                    "transformers.tokenization_utils_fast",
                    "transformers.modeling_utils",
                    "transformers.configuration_utils",
                    "transformers.utils"):
            cmd += ["--collect-submodules", mod]
        cmd += ["--collect-submodules", "torch",
                "--hidden-import", "safetensors",
                "--hidden-import", "tokenizers",
                "--hidden-import", "huggingface_hub"]
        # torch 的 DLL 必须**显式带上**：PyInstaller 只收集 Python 代码，
        # 而 torch 在 __init__ 里用 _load_dll_libraries() 动态加载
        # torch/lib 下的 c10.dll / torch_cpu.dll（291MB）等。
        # 不带就会在 import torch 时抛 OSError（实测踩过，traceback 定位）。
        torch_lib = _torch_lib_dir()
        if torch_lib is not None:
            # 用 --collect-binaries 让 PyInstaller 走**二进制**收集流程（会处理
            # 依赖关系）；单用 --add-data 只是把 DLL 当数据丢进去，实测会在
            # `_load_dll_libraries()` 处报 WinError 1114（初始化例程失败）。
            cmd += ["--collect-binaries", "torch"]
            for dll in sorted(torch_lib.glob("*.dll")):
                cmd += ["--add-binary", f"{dll}{sep()}torch/lib"]
            print(f"  附带 torch DLL {len(list(torch_lib.glob('*.dll')))} 个：{torch_lib}")
        else:
            print("  !! 未找到 torch/lib，带模型版可能无法运行")
        cmd += [x for m in TORCH_TRIM for x in ("--exclude-module", m)]
        # numpy **不能排除**：transformers 的模型实现会 import numpy，
        # 排除它会让 from_pretrained 在 exe 里抛 OSError（实测踩过）。
        cmd += ["--exclude-module", "torchgen",
                "--exclude-module", "transformers.tests",
                "--exclude-module", "transformers.commands"]
    else:
        cmd += ["--exclude-module", "torch",
                "--exclude-module", "transformers",
                "--exclude-module", "numpy"]
    cmd.append("--console" if (console_keep and windowed) else
               ("--windowed" if windowed else "--console"))
    if windowed and not console_keep:
        pass                       # 已在上面处理
    data = list(DATA_FILES) + (list(BERT_DATA) if with_bert else [])
    for src, dst in data:
        cmd += ["--add-data", f"{ROOT / src}{sep()}{dst}"]
    if icon and icon.is_file():
        cmd += ["--icon", str(icon)]
    cmd.append(str(ROOT / entry))

    print("\n" + "=" * 68)
    print(f"打包 {name}")
    print("=" * 68)
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(f"打包失败（退出码 {result.returncode}）")

    suffix = ".exe" if sys.platform.startswith("win") else ""
    target = (DIST / name / (name + suffix)) if onedir else (DIST / (name + suffix))
    if not target.is_file():
        raise SystemExit(f"未找到产物：{target}")
    return target


USAGE_DOC = """bclens · 视频评论情绪分析
================================================================

一、最省事的用法（图形界面）
----------------------------------------------------------------
双击 bclens-gui.exe → 粘贴 B站视频链接或 BV 号 → 点「开始分析」
报告会自动在浏览器打开。

二、命令行用法
----------------------------------------------------------------
  bclens.exe --help                                   看全部命令
  bclens.exe crawl BV1xxxxxxxxx --pages 10 --out data    抓评论
  bclens.exe analyze 输出\\BV1xxx.jsonl --report r.html   分析并出报告
  bclens.exe explain "太典了，这波优化我直接绷不住了"       看单条判定依据
  bclens.exe mine data --top 20                       挖词典没收录的新梗

三、五种判定引擎（默认纯规则，零依赖）
----------------------------------------------------------------
  --engine rule        纯规则（默认，开箱即用）
  --engine by_class    分车道：模型判负面即采信，其余照规则  ← 实测收益最大
  --engine blend       规则与模型加权融合
  --engine bert        纯模型
  --engine bert_first  模型有把握（>=0.80）才采信

  例：bclens.exe analyze 输出\\BV1xxx.jsonl --engine by_class --report r.html

三之二、节奏雷达（报告里自动出现，不需要模型与标注）
----------------------------------------------------------------
把「带节奏」变成数字：  节奏指数 = 对抗密度 × 时间集中度

  · 对抗密度  ：群体指称词（某些群体/对面/孝子/串子/开盒/网暴…）
                与阵营并提的共现率
  · 时间集中度：对抗是均匀散布，还是集中在少数时段（基尼 + 过度离散度）

关键区别：对抗评论多但散布全程是「日常互撕」，集中爆发才是「被带节奏」。
版块内含：指数与分档、对手盘（谁跟谁在打）、爆发时段、时间线柱状图、
爆发窗口内的高赞原话。

单独跑（可对任意新语料批量排名）：
  python tools/eval_rhythm.py                   全语料节奏排名
  python tools/eval_rhythm.py --detail BV1xxxx  看某个视频的时间线
  python tools/eval_rhythm.py --json out.json   导出完整结果

实测：BV1uFh86CEcV 指数 5.87（有组织对抗，爆发于 09-23，对手盘
原神×崩铁 / 原神×鸣潮），其余视频全部低于 1.5（基本无对抗）。

四、想启用模型融合？需要额外两步
----------------------------------------------------------------
exe 里**不带**模型（模型 390MB，塞进去会让程序从 11MB 涨到几百 MB），
也不带 torch / transformers。所以双击 exe 时默认走纯规则，这完全正常。

要启用融合：
  1. 保持 bclens_ml 目录与本 exe 在同一层（见目录结构），
     模型会自动被发现——不需要任何配置；
  2. 在装有 Python 的机器上装依赖后运行源码版：

        python -m pip install torch transformers
        python -m bclens analyze 输出\\BV1xxx.jsonl --engine by_class

     （exe 内部没有 torch，因此 exe 本身跑不了融合；这是刻意的取舍：
      保 11MB 单文件绿色版，还是保融合功能，二选一。）

五、目录结构
----------------------------------------------------------------
  bclens-gui.exe          图形界面（推荐，双击即用）
  bclens.exe              命令行版
  bclens_ml\\bert\\         微调好的判定模型（390MB，供源码版融合使用）
  输出\\                    运行后生成的语料与报告都放这里

想让 exe 读外部词典：把 bclens\\nlp\\data 复制成同级的 bclens_data\\ 即可。

六、实测数字（同一批 500 条人工标注，折外预测，2026-10-10）
----------------------------------------------------------------
  多数类基线（全判中性）                     准确率 66.2%
  rule        纯规则            准确率 70.0%  宏F1 0.523  负面召回 21.6%
  bert        纯模型            准确率 68.4%  宏F1 0.517  负面召回 27.0%
  by_class    分车道（推荐）     准确率 66.0%  宏F1 0.543  负面召回 37.8%
  blend       加权融合          准确率 70.0%  宏F1 0.523  负面召回 21.6%

**这些数字要打折看**：500 条样本的 bootstrap 95% 置信区间是准确率 ±4.1
个百分点（[61.8%, 70.0%]）、宏F1 ±0.05，所以**小于 4 个百分点的差异都在
噪声范围内**，不能据此判定谁更好。同一批标注上人机 Cohen's Kappa 只有
0.154，说明评测标准与人工一致性本就弱。

唯一超过噪声的差异是 by_class 的负面召回（21.6% → 37.8%）。

怎么选：
  · 只看整体准确率 -> rule / blend（两者在噪声内无差别）
  · 怕漏掉差评     -> by_class（负面召回 37.8%，是规则的 1.75 倍）

复现：python tools/eval_rigor.py      （置信区间与显著性）
      python tools/eval_fusion.py     （策略对比）

七、反讽识别（本轮新增，有外部基准）
----------------------------------------------------------------
反讽判定现在覆盖两类构式，依据是**外部标注语料统计**而非拍脑袋：

  · 「褒义 + 负面遭遇」：餐城挂了，很好 / 可以再烂一点，这优化真是绝了
  · 「反问 + 第二人称」：你敢再假一点吗 / 亏你想得出来 / 你以为你是谁

实测（NTU Irony Corpus 1005 条确认反讽）：识别率 1.6% → 41.4%
实测（Ciron 微博 8766 条 5 级标注）：召回 7.2% → 27.3%，
      平衡准确率 59.4%，**超过 SnowNLP 基线（58.4%）**

能力边界（如实说明）：对「处处是商机😌 / 还行😏」这类靠态度和 emoji
语义的冷嘲，规则判不了（Comment1000 上召回仅 2.5%），这类需要模型。
"""


def write_usage(dest: pathlib.Path) -> pathlib.Path:
    """把使用说明写到 dist 目录。

    踩过的坑：早先把说明文件手工放进 dist/，结果重新打包时被
    ``clean_dist`` 清掉了。所以改成打包时**自动生成**，不再依赖手工放置。
    """
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "使用说明.txt"
    path.write_text(USAGE_DOC, encoding="utf-8-sig")   # BOM：记事本正确识别
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 bclens 为可执行文件")
    parser.add_argument("--cli", action="store_true", help="只打包命令行版")
    parser.add_argument("--gui", action="store_true", help="只打包图形界面版")
    parser.add_argument("--both", action="store_true", help="两个都打包")
    parser.add_argument("--console", action="store_true",
                        help="图形版也保留控制台（排错用）")
    parser.add_argument("--icon", default="packaging/icon.ico",
                        help="图标文件（可选）")
    parser.add_argument("--no-clean", action="store_true",
                        help="不清理 dist/build（保留上次产物）")
    parser.add_argument("--with-bert", dest="with_bert", action="store_true",
                        default=True,
                        help="（默认开启）打进 torch + transformers + 微调模型，"
                             "让程序自带分车道融合判定（--engine by_class）")
    parser.add_argument("--no-bert", dest="with_bert", action="store_false",
                        help="不打模型（**功能会残缺**，仅用于快速冒烟测试）")
    parser.add_argument("--onedir", dest="onedir", action="store_true",
                        default=True,
                        help="（默认开启）目录模式：DLL 就在程序旁边，torch 能正常"
                             "加载。单文件模式实测报 WinError 1114")
    parser.add_argument("--onefile", dest="onedir", action="store_false",
                        help="单文件模式（体积小但 torch 起不来，不推荐）")
    args = parser.parse_args()

    if not check_pyinstaller():
        return 1

    if not args.no_clean:
        print("清理构建目录…")
        clean_dist()

    do_gui = args.gui or args.both or not (args.cli or args.gui)
    do_cli = args.cli or args.both
    icon = ROOT / args.icon
    if args.with_bert:
        print("模式：带模型（torch + transformers + 微调模型一并打包）")

    t0 = time.time()
    built = []
    if do_gui:
        built.append(build("bclens-gui", "packaging/entry_gui.py",
                           windowed=True, console_keep=args.console, icon=icon,
                           with_bert=args.with_bert, onedir=args.onedir))
    if do_cli:
        built.append(build("bclens", "packaging/entry_cli.py",
                           windowed=False, console_keep=True, icon=icon,
                           with_bert=args.with_bert, onedir=args.onedir))

    print("\n" + "=" * 68)
    print("打包完成，用时 %.0f 秒" % (time.time() - t0))
    print("=" * 68)
    for path in built:
        size = path.stat().st_size / 1024 / 1024
        print(f"  {path.name:<16} {size:6.1f} MB   {path}")

    doc = write_usage(DIST)
    print(f"  {doc.name:<16} {'':>6}      {doc}")

    # 外部模型目录（不打进 exe，由用户放在同级目录）
    multi = DIST / "bclens_ml" / "bert" / "model.safetensors"
    if multi.is_file():
        print(f"  {'bclens_ml/bert':<16} {multi.stat().st_size / 1024 / 1024:6.1f} MB"
              f"   {multi.parent}（源码版融合用）")

    print("\n分发提示：")
    print("  · 单个 exe 即可独立运行，目标机器无需安装 Python。")
    print("  · 首次运行会在 exe 同级创建「输出」目录放语料与报告。")
    print("  · 想让用户能自行改词典，把 bclens/nlp/data 一并分发为 "
          "exe 同级的 bclens_data/ 目录。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
