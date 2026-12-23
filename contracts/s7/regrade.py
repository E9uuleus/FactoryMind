"""只读解包、验清单、逐题复算。先检查矩阵，绝不以缺少的行作为分母。"""

import gzip
from hashlib import sha256
import json
from pathlib import Path

from .metrics import context, groups, routes
from .protocol import BASE, GROUPS, LIVE, PINNED, PROTOCOL, cases, family, fingerprint, schedule, sources
from .rubric import grade


def failure_kind(case, row, scores):
    if scores["passed"]:
        return None
    run = row.get("execution", {})
    if case.startswith("AC-") or row["state"] in {"cancelled", "budget_exhausted"}:
        return "调度与权限"
    if row["state"] in {"interrupted", "timed_out"} or run.get("reason") in {
        "model_error", "missing_tool", "repeated_call", "stream_replay", "model_requests",
    }:
        return "模型"
    if case.startswith("CT-"):
        return "上下文"
    if scores["query"] is False:
        return "工具选择与范围"
    if case in {"TR-04", "AL-07", "AL-10"} or scores["issues"]:
        return "上游口径与证据"
    return "呈现与终态"


def result(group, line, record, table):
    row, key, variant = record["observation"], record["case"], record["variant"]
    ex = row.get("execution", {})
    if ex and (ex["state"] != row["state"] or ex["variant"] != variant or ex["case"] != key):
        raise ValueError("运行与登记不符 " + key)
    live = group in ("live", "context")
    if ex and (ex["mode"] != ("live" if live else "replay") or live and ex["model"] != LIVE["model"]):
        raise ValueError("执行方式或模型混入其他分组")
    scores = grade(table[key], row)
    audit = row.get("attempts", []) if ex else []
    attempts = ex.get("attempts", 0)
    logical = ex.get("logical", 0)
    retries = sum(a["attempt_ordinal"] > 1 for a in audit)
    if key == "AC-06":
        attempts, logical = row["attempts"], row["logical"]
    elif key == "AC-05":
        attempts = sum(p["target"]["attempts"] for p in row["phases"])
        logical = sum(p["target"]["logical"] for p in row["phases"])
    # 控制探针没有真实模型成本。断流或任何一次 usage 缺失均不以预留量代替。
    usage = ex.get("charged_tokens") if live and ex and not ex["estimated_tokens"] else None
    if usage is not None and usage != sum(c[-1] for c in ex["model_calls"]):
        raise ValueError("模型用量不相符 " + key)
    run_id = row.get("run_id")
    if key == "AC-05":
        run_id = row["phases"][-1]["target"]["run_id"]
    return dict(group=group, line=line, case=key, category=table[key]["category"], split=table[key]["split"],
                family=family(key), mode="live" if live else "replay", variant=variant, repeat=record["repeat"],
                window=record["window"], history_sha256=row.get("history_sha256"),
                history_count=row.get("history_count"), utc=record["utc"], observation_id=record["observation_id"],
                run_id=run_id, trace_id=row.get("trace_id") or run_id or record["observation_id"],
                expected=table[key]["expected"], state=row["state"], reason=row.get("reason") or None,
                cause=failure_kind(key, row, scores), logical=logical, attempts=attempts, retries=retries,
                requests=ex.get("requests", row.get("requests", 0)),
                http_reads=len(row.get("http", [])), facts_sha256=ex.get("facts_sha256"),
                ready_us=ex.get("report_ready_us") if live else None,
                duration_us=ex.get("duration_us") if live else None, tokens=usage,
                estimated_tokens=ex.get("estimated_tokens") if live else None, **scores)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def read_group(directory, group, table):
    data = directory / "raw"
    path = data / (group + ".jsonl.gz")
    meta = json.loads((data / (group + ".json")).read_bytes())
    if (meta["group"] != group or meta["inputs"] != PINNED or meta["upstream"] != BASE
            or meta["sha256"] != digest(path) or meta["code"]["grader"] != sources()["grader"]):
        raise ValueError("原始记录、协议或评分器发生变化 " + group)
    rows = []
    matrix = list(schedule(group, table))
    if meta["count"] != len(matrix):
        raise ValueError("清单试验数错误 " + group)
    with gzip.open(path, "rt", encoding="utf8") as stream:
        for number, (line, expected) in enumerate(zip(stream, matrix, strict=True), 1):
            record = json.loads(line)
            observed = tuple(record[name] for name in ("case", "variant", "repeat", "window"))
            if observed != expected:
                raise ValueError(f"缺失、乱序或重复的试验 {group}/{number}")
            rows.append(result(group, number, record, table))
    return meta, rows


def summarize(directory: Path):
    table, code = cases(), sources()
    runs, config = {}, {}
    for group in GROUPS:
        if any((directory / "raw").glob(group + ".*")):
            config[group], runs[group] = read_group(directory, group, table)
    if not runs:
        raise ValueError("没有采集记录")
    baseline = "retest" if "retest" in config else "replay" if "replay" in config else "initial"
    for name, meta in config.items():
        if name in {"live", "context"} and (baseline == "initial" or config[baseline]["code"] != meta["code"]):
            raise ValueError("真实模型对照必须先完成同一版离线回放")
        for field in ("runner", "fixture", "grader", "requirements"):
            if meta["code"][field] != code[field]:
                raise ValueError(f"{name} 使用了不同的 {field}")
    rows = [r for sub in runs.values() for r in sub]
    if len({r["observation_id"] for r in rows}) != len(rows):
        raise ValueError("试验记录 ID 重复")
    output = {g: groups(data) for g, data in runs.items()}
    splits = {g: {s: groups([r for r in data if r["split"] == s]) for s in ("dev", "holdout")}
              for g, data in runs.items() if g not in {"live", "context"}}
    metrics = dict(groups=output, splits=splits, routes=routes(runs["live"]) if "live" in runs else {},
                   context=context(runs["context"]) if "context" in runs else {})
    manifest = dict(version=PROTOCOL["version"], upstream=BASE, protocol=PROTOCOL, groups=config,
                    cases=len({row["case"] for row in rows}), trials=len(rows),
                    scoring=fingerprint_scoring(), baseline=baseline)
    return manifest, metrics, rows


def fingerprint_scoring():
    return fingerprint("contracts/s7/regrade.py", "contracts/s7/metrics.py", "contracts/s7/summary.py",
                       "contracts/s7/rubric.py", "contracts/s7/audit.py")
