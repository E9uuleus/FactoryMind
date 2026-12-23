"""用于采集和复算的同一协议。路径相对仓库根目录，源文件换行统一为 LF。"""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
BASE = "ccdeb13cdce6be2252a364e899d5969f42633cb4"
PINNED = {
    "evals/s7_cases.jsonl": "32a06ca96946e6926f3a21951b3276ee98c4d3f2e164b643c468b89846620896",
    "evals/s7_manifest.json": "a38da2cdc7ff99b3a61a9e583af1ce160ea959e5182a35ba87546f650bf4f23c",
    "contracts/s7/protocol.json": "934ca55ceac938ea6610f2ee1a14b44dc2dd1376256137d1a10054bd67cfda83",
}
PROTOCOL = json.loads((ROOT / "contracts/s7/protocol.json").read_bytes())
LIVE = PROTOCOL["live"]
VARIANTS = PROTOCOL["replay"]["variants"]
GROUPS = ("initial", "replay", "retest", "live", "context")


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fingerprint(*patterns):
    paths = sorted({p.relative_to(ROOT).as_posix() for glob in patterns for p in ROOT.glob(glob) if p.is_file()})
    if not paths:
        raise ValueError(f"未找到输入 {patterns}")
    hashes = {p: sha256((ROOT / p).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for p in paths}
    return sha256(encode(hashes).encode()).hexdigest()


def sources():
    return dict(backend=fingerprint("backend/**/*.py"),
                prompt=fingerprint("backend/modules/manufacturing/single_agent.py",
                                   "backend/modules/manufacturing/templates.py"),
                fixture=fingerprint("fixtures/FM-001/*.json", "backend/modules/bacs/fixtures.py",
                                    "contracts/s7/scenarios.py"),
                runner=fingerprint("contracts/s7/collect.py", "contracts/s7/controls.py", "contracts/s7/context.py",
                                   "contracts/s7/execute.py", "contracts/s7/scenarios.py", "contracts/s7/protocol.py",
                                   "contracts/s5/verify.py", "contracts/s5/scenarios.py"),
                grader=fingerprint("contracts/s7/rubric.py", "contracts/s7/audit.py"),
                requirements=fingerprint("requirements*.txt"))


def cases():
    for path, digest in PINNED.items():
        if sha256((ROOT / path).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != digest:
            raise ValueError("冻结文件已改变 " + path)
    samples = [json.loads(line) for line in (ROOT / PROTOCOL["source"]).read_bytes().splitlines()]
    table = {c["id"]: c for c in samples}
    if len(table) != 50 or Counter(c["split"] for c in samples) != {"dev": 40, "holdout": 10}:
        raise ValueError("S1 题目缺失或重复")
    return table


def schedule(group, table):
    """(题号, 执行方式, 第几轮, 历史窗口)。三组执行记录不会增加独立题数。"""
    if group in {"initial", "replay", "retest"}:
        for key, case in table.items():
            if group != "initial" or case["split"] == "dev":
                for variant in VARIANTS:
                    yield key, variant, 1, None
    elif group == "live":
        for repeat, order in enumerate(LIVE["batches"], 1):
            for tasks in LIVE["sample"].values():
                for key in tasks:
                    for variant in order:
                        yield key, variant, repeat, None
    elif group == "context":
        for repeat, windows in enumerate(LIVE["context_order"], 1):
            for key in LIVE["context"]:
                for window in windows.split(","):
                    yield key, LIVE["context_variant"], repeat, window
    else:
        raise ValueError("未知实验组")


def family(key):
    for name, tasks in LIVE["sample"].items():
        if key in tasks:
            return name
    return None
