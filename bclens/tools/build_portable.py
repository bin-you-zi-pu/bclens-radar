# -*- coding: utf-8 -*-
"""构建「免安装绿色包」：自带 Python + torch + 模型，解压即用。

为什么用它替代 PyInstaller
--------------------------
PyInstaller 打包后的环境里 torch 的 DLL 反复初始化失败
（WinError 1114，试了 onefile/onedir 与三种 DLL 收集方式）。
而**正常的 Python 进程里 torch 工作得非常好**——所以直接把 Python 环境
一起搬过去，而不是把 Python 塞进一个 exe。

原则：**保守复制**。宁可包大一点，也不为瘦身删掉可能被 import 的文件——
省 100MB 却让用户遇到 ImportError 是得不偿失的。
"""
from __future__ import annotations

import pathlib
import shutil
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "portable" / "bclens-portable"

PY_PREFIX = pathlib.Path(sys.base_prefix)
PY_DLLS = pathlib.Path(sys.base_prefix) / "DLLs"

#: 需要的包（含它们的运行期依赖）——不用 pip 解析，直接按名字复制
PACKAGES = [
    "torch", "transformers", "tokenizers", "safetensors", "huggingface_hub",
    "jieba", "numpy", "opencc", "sklearn", "scipy", "snownlp",
    # PIL 是**必须**的：界面用 Pillow 画渐变、阴影、抗锯齿环形图，
    # 少了它 GUI 直接起不来（早期便携包就是因为漏了它）
    "PIL",
    "regex", "requests", "tqdm", "yaml", "packaging", "filelock", "fsspec",
    "typing_extensions", "joblib", "threadpoolctl", "_yaml", "charset_normalizer",
    "idna", "urllib3", "certifi", "hf_xet", "hf_transfer",
]
#: 项目代码 / 数据（packaging 不进包：里面是构建期脚本和 exe 产物，运行期用不到）
PROJECT = ["bclens"]


def size_of(p: pathlib.Path) -> tuple:
    if not p.exists():
        return 0, 0
    files = [f for f in p.rglob("*") if f.is_file()]
    return len(files), sum(f.stat().st_size for f in files)


def copy_tree(src: pathlib.Path, dst: pathlib.Path, label: str) -> tuple:
    if not src.exists():
        print(f"  !! 跳过（不存在）：{src}")
        return 0, 0
    n, s = size_of(src)
    print(f"  复制 {label:<22}{n:>6} 文件 {s / 1048576:>7.0f} MB")
    shutil.copytree(src, dst, dirs_exist_ok=True)
    return n, s


def main() -> int:
    if OUT.exists():
        print(f"清掉旧目录 {OUT}")
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"目标目录：{OUT}\n")

    total_files = total_bytes = 0

    # ---- 1) Python 运行时 ----
    print("=== 1) Python 运行时 ===")
    for name in ("python.exe", "pythonw.exe"):
        src = PY_PREFIX / name
        if src.is_file():
            shutil.copy2(src, OUT / name)
            print(f"  复制 {name}")
    for dll in PY_PREFIX.glob("*.dll"):
        shutil.copy2(dll, OUT / dll.name)
    print(f"  复制 {len(list(PY_PREFIX.glob('*.dll')))} 个 DLL")

    # 标准库（整份复制，保守）
    n, s = copy_tree(PY_PREFIX / "Lib", OUT / "Lib", "标准库")
    total_files += n
    total_bytes += s
    # DLLs 目录（.pyd 扩展模块）
    n, s = copy_tree(PY_DLLS, OUT / "DLLs", "DLLs (.pyd)")
    total_files += n
    total_bytes += s
    # tcl/tk 运行时 —— **必须复制**。
    # 少了它 tkinter 会抛 `TclError: Can't find a usable init.tcl`，
    # 图形界面直接起不来（早期便携包就是漏了这 6.6 MB，还要用户手工补）。
    n, s = copy_tree(PY_PREFIX / "tcl", OUT / "tcl", "tcl/tk 运行时")
    total_files += n
    total_bytes += s

    # ---- 2) site-packages：按名单复制 ----
    print("\n=== 2) 第三方依赖 ===")
    sp_src = PY_PREFIX / "Lib" / "site-packages"
    sp_dst = OUT / "Lib" / "site-packages"
    sp_dst.mkdir(parents=True, exist_ok=True)
    for pkg in PACKAGES:
        src = sp_src / pkg
        if src.exists():
            n, s = copy_tree(src, sp_dst / pkg, pkg)
            total_files += n
            total_bytes += s
        else:
            # 可能是单文件模块
            for ext in (".py", ".pyd"):
                f = sp_src / (pkg + ext)
                if f.is_file():
                    shutil.copy2(f, sp_dst / f.name)
                    total_files += 1
                    total_bytes += f.stat().st_size
                    print(f"  复制 {pkg}{ext}")
                    break
    # 顶层单文件模块（*.py/*.pyd，不含包目录）
    extra = 0
    for f in sp_src.iterdir():
        if f.is_file() and f.suffix in (".py", ".pyd"):
            shutil.copy2(f, sp_dst / f.name)
            extra += 1
    print(f"  另复制顶层模块 {extra} 个")

    # ---- 3) 项目代码 + 模型 ----
    print("\n=== 3) 项目与模型 ===")
    for name in PROJECT:
        src = ROOT / name
        if src.is_dir():
            n, s = copy_tree(src, OUT / name, name)
            total_files += n
            total_bytes += s
    # 模型（放在包内 bclens/ml/bert，程序会自动找到）
    model_src = ROOT / "bclens" / "ml" / "bert"
    if model_src.is_dir():
        n, s = copy_tree(model_src, OUT / "bclens" / "ml" / "bert", "微调模型")
        total_files += n
        total_bytes += s

    # ---- 4) 启动器与说明 ----
    print("\n=== 4) 启动器 ===")
    exe = ROOT / "packaging" / "dist" / "BCLENS.exe"
    if exe.is_file():
        shutil.copy2(exe, OUT / "BCLENS.exe")
        print(f"  已放入 BCLENS.exe"
              f"（{exe.stat().st_size / 1048576:.1f} MB，无控制台，双击即用）")
        total_files += 1
        total_bytes += exe.stat().st_size
    else:
        print("  !! 缺少 packaging/dist/BCLENS.exe，先编译启动器：")
        print("     python -m PyInstaller --onefile --windowed --name BCLENS "
              "--icon packaging\\icon.ico --distpath packaging\\dist "
              "--workpath build\\_launcher packaging\\launcher.py")

    # 命令行入口保留（要控制台，所以用 bat；双击走 BCLENS.exe 不会出现它）
    ps1 = '''# bclens 命令行入口（自带 Python，无需安装任何东西）
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $PSScriptRoot
$homeDir = Join-Path $PSScriptRoot ".home"
if (-not (Test-Path $homeDir)) { New-Item -ItemType Directory -Path $homeDir -Force | Out-Null }
if (-not $env:USERPROFILE) { $env:USERPROFILE = $homeDir }
if (-not $env:HOME) { $env:HOME = $env:USERPROFILE }
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$env:PYTHONNOUSERSITE = "1"
$env:HF_ENDPOINT = "https://hf-mirror.com"
$env:BCLENS_BERT_DIR = Join-Path $PSScriptRoot "bclens\\ml\\bert"

$py = Join-Path $PSScriptRoot "python.exe"

if ($args.Count -eq 0) {
    Write-Host ""
    Write-Host "bclens 命令行 —— 图形界面请双击 BCLENS.exe" -ForegroundColor Cyan
    Write-Host ("=" * 62)
    Write-Host ""
    Write-Host "用法："
    Write-Host '  分析语料   .\\启动.bat analyze "语料.jsonl" --report r.html'
    Write-Host '  单条解释   .\\启动.bat explain "可以再烂一点，这优化真是绝了"'
    Write-Host '  抓取评论   .\\启动.bat fetch BV1xxxxxxx --pages 10'
    Write-Host ""
    Read-Host "按回车退出"
    exit 0
}

& $py -m bclens @args
Write-Host ""
Read-Host "按回车退出"
'''
    (OUT / "run-bclens.ps1").write_text(ps1, encoding="utf-8-sig")
    bat = [
        "@echo off",
        "chcp 65001 >nul",
        'cd /d "%~dp0"',
        'powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-bclens.ps1" %*',
        "exit /b %errorlevel%",
    ]
    (OUT / "启动.bat").write_text("\r\n".join(bat) + "\r\n", encoding="ascii")

    usage = '''BCLENS · 视频评论情绪分析（免安装版）
========================================================

【怎么用】双击 BCLENS.exe —— 就这一步。

  1. 窗口里粘贴 B 站视频链接，或直接输入 BV 号
     （支持 bilibili.com 链接、b23.tv 短链、BV/av 号）
  2. 点「开始分析」
  3. 等它跑完，报告会自动打开

报告和抓到的原始评论都放在「输出」文件夹里。


【第一次用注意】
  * 不要只把 BCLENS.exe 单独拷走。它要和 pythonw.exe、Lib、DLLs、
    bclens 这些文件夹待在一起，单独拿走是跑不起来的。
  * 解压路径别带空格或特殊符号，比如放到 D:\\BCLENS 就很好。
  * 第一次启动会慢几秒（要加载词典和模型），之后就快了。


【想要更快 / 更准】
  * 抓取页数：默认 10 页（约 200 条）。想分析更多就把页数调大，
    但 B 站对高频访问有限制，调太大容易触发风控。
  * 填 Cookie（设置里）：能拿到 IP 属地，也更不容易被拦。
  * 引擎：设置里可切换。默认纯规则（快、无需显卡）；
    带模型版会额外加载 BERT，慢一些但能识别更隐晦的阴阳怪气。


【结果怎么看】
  * 情绪分布：正面 / 负面 / 中性 的比例
  * 阴阳怪气：字面褒义、实际嘲讽的条数
  * 极性指数：-1 全负 ~ +1 全正（按点赞加权）
  * 情绪构成环：三段占比，中心是评论总数
  * 运行状态：每一步的耗时与进度


【常见问题】
  Q: 双击没反应？
  A: 多半是解压不完整，或杀毒软件隔离了文件。重新完整解压，
     必要时把整个文件夹加入杀软白名单。

  Q: 提示「找不到 Python 运行环境」？
  A: BCLENS.exe 必须和 pythonw.exe 在同一个文件夹里。

  Q: 抓不到评论？
  A: 视频可能关闭了评论区，或被风控。到设置里填 Cookie 再试，
     或把抓取页数调小一点。

  Q: 命令行怎么用？
  A: 双击「启动.bat」，按提示操作。图形界面永远走 BCLENS.exe。


【卸载】
  不用卸载 —— 整个文件夹删掉就干净了，不写注册表、不改系统设置。
'''
    (OUT / "使用说明.txt").write_text(usage, encoding="utf-8-sig")
    print("  已生成 使用说明.txt / 启动.bat（命令行入口）/ run-bclens.ps1")

    # ---- 汇总 ----
    n, s = size_of(OUT)
    print(f"\n{'=' * 62}")
    print(f"免安装包构建完成：{OUT}")
    print(f"  {n} 个文件，{s / 1048576:.0f} MB（未压缩）")
    print(f"{'=' * 62}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
