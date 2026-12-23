"""python -m evals.run --mode replay。默认在临时目录创建一份新实验。"""

import argparse
import asyncio
from pathlib import Path
import tempfile

from contracts.s7.protocol import GROUPS, ROOT, sources
from contracts.s7.regrade import summarize
from contracts.s7.summary import render


def main():
    parser = argparse.ArgumentParser(description="FactoryMind S7 离线回归与本机模型对照")
    parser.add_argument("--mode", choices=(*GROUPS, "check", "summarize"), default="replay")
    parser.add_argument("--out", type=Path, help="同一实验的原始记录和结果目录")
    parser.add_argument("--model", type=Path, help="仅用于校验本机服务所用 GGUF 的 SHA-256")
    parser.add_argument("--engine", type=Path, help="仅用于校验 llama.cpp 原始 ZIP 的 SHA-256")
    args = parser.parse_args()
    directory = args.out
    if directory is None:
        if args.mode == "check":
            directory = ROOT / "evals/s7"
        elif args.mode in ("initial", "replay"):
            directory = Path(tempfile.mkdtemp(prefix="factorymind-s7-"))
        else:
            parser.error("该模式需要提供已有的 --out 实验目录")
    if args.mode != "check" and directory.resolve() == (ROOT / "evals/s7").resolve():
        parser.error("内置成绩只读，请使用其他输出目录")
    if args.mode in GROUPS:
        from contracts.s7.collect import collect

        if args.mode in ("live", "context"):
            manifest, _, _ = summarize(directory)
            baseline = manifest["baseline"]
            if baseline == "initial" or sources() != manifest["groups"][baseline]["code"]:
                parser.error("请先在同一目录完成当前版本的离线回放")
        print("记录目录", directory, flush=True)
        asyncio.run(collect(args.mode, directory, model=args.model, engine=args.engine))
    render(directory, check=args.mode == "check")


if __name__ == "__main__":
    main()
