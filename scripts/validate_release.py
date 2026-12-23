"""离线套件须实际跑完三组 50 题，并且每一条都通过评分。"""

from collections import Counter
from pathlib import Path
import sys

from contracts.s7.protocol import cases
from contracts.s7.regrade import read_group


def verify(folder):
    table = cases()
    _, rows = read_group(folder, "replay", table)
    counts = Counter((r["case"], r["variant"]) for r in rows)
    expected = Counter((case, variant) for case in table for variant in "ABC")
    failed = [(r["case"], r["variant"], r["cause"]) for r in rows if not r["passed"]]
    if len(table) != 50 or counts != expected or failed:
        raise ValueError(f"回放不完整或未通过，收到 {len(counts)} 组，失败 {failed}")
    print(f"FM-001 replay: {len(rows)}/{len(expected)} passed, no skipped cases")


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("evals/s7"))
