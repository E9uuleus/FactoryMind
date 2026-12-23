"""从发布前的合成观测逐行重算 S7。保留当时的运行器指纹，绝不把新采集混入历史批次。"""

from hashlib import sha256
import json

from contracts.s7.metrics import context, groups, routes
from contracts.s7.protocol import GROUPS, ROOT, cases
from contracts.s7.regrade import fingerprint_scoring, read_group
from contracts.s7.summary import markdown


MANIFEST = "abf85b3fc3dc118c0ed2d73476b9effcb8bcf076c9147148fec2787105ddcebc"


def check(condition, label):
    if not condition:
        raise ValueError("历史观测与记录不一致 " + str(label))


def digest(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def verify(folder, expected):
    manifest = folder / "manifest.json"
    check(digest(manifest) == expected, manifest)
    saved = json.loads(manifest.read_bytes())
    check(saved["scoring"] == fingerprint_scoring(), "评分器")
    for name, checksum in {**saved["artifacts"], **saved["evidence"]}.items():
        check(digest(folder / name) == checksum, name)

    # read_group 同时检查题库、评分代码、原始文件摘要和每条记录的顺序。
    table = cases()
    runs = {}
    for group in GROUPS:
        if group in saved["groups"]:
            metadata, runs[group] = read_group(folder, group, table)
            check(metadata == saved["groups"][group], group)
    rows = [r for batch in runs.values() for r in batch]
    check(len({r["observation_id"] for r in rows}) == len(rows) == saved["trials"], "样本数")
    for name, data in (("results", rows), ("failures", [r for r in rows if not r["passed"]])):
        records = (folder / (name + ".jsonl")).read_text(encoding="utf-8").splitlines()
        check(data == [json.loads(line) for line in records], name)
    metrics = dict(
        groups={name: groups(batch) for name, batch in runs.items()},
        splits={name: {s: groups([r for r in batch if r["split"] == s]) for s in ("dev", "holdout")}
                for name, batch in runs.items() if name not in ("live", "context")},
        routes=routes(runs["live"]),
        context=context(runs["context"]),
    )
    check(metrics == json.loads((folder / "metrics.json").read_bytes()), "指标")
    check(markdown(saved, metrics, rows) == (folder / "summary.md").read_text(encoding="utf-8"), "摘要")
    print(folder.name, len(rows), "observations,", len(runs["live"]), "live trials verified")
    if "confirmation/manifest.json" in saved["evidence"]:
        verify(folder / "confirmation", saved["evidence"]["confirmation/manifest.json"])


if __name__ == "__main__":
    folder = ROOT / "evals/history"
    verify(folder if folder.is_dir() else ROOT / "evals/s7", MANIFEST)
