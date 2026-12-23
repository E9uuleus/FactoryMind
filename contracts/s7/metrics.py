"""从已评分的逐次结果重算。回放不进入真实模型时延或使用量比较。"""

from collections import Counter
from math import ceil

from .protocol import LIVE, VARIANTS


def rank(values, percentile=50):
    values = sorted(v for v in values if v is not None)
    return values[ceil(len(values) * percentile / 100) - 1] if values else None


def totals(rows):
    queries = [r["query"] for r in rows if r["query"] is not None]
    counts = Counter(r["state"] for r in rows)
    errors = Counter(r["cause"] for r in rows if not r["passed"])
    risks = Counter(item for r in rows for item in r["risk"])
    completed = sum(r["passed"] for r in rows)
    numbers = sum(r["numeric"] for r in rows)
    verified = sum(r["verified"] for r in rows)
    result = dict(trials=len(rows), independent=len({r["case"] for r in rows}), passed=completed,
                  queries=len(queries), correct=sum(queries), verified=verified, numeric=numbers,
                  states=dict(counts), failures=dict(errors), risks=dict(risks),
                  timed_out=counts["timed_out"], skipped=0, not_run=0,
                  requests=sum(r["requests"] for r in rows), tools=sum(r["logical"] for r in rows),
                  attempts=sum(r["attempts"] for r in rows), retries=sum(r["retries"] for r in rows))
    if not rows or rows[0]["mode"] != "live":
        return result
    ready = [r["ready_us"] for r in rows if r["ready_us"] is not None]
    durations = [r["duration_us"] for r in rows]
    tokens = [r["tokens"] for r in rows]
    known = [v for v in tokens if v is not None]
    total = sum(known) if len(known) == len(rows) else None
    result.update(ready_count=len(ready), ready_p50_us=rank(ready), ready_p95_us=rank(ready, 95),
                  duration_p50_us=rank(durations), duration_p95_us=rank(durations, 95),
                  tokens=total, reported_tokens=sum(known),
                  unknown_usage=len(rows) - len(known), median_tokens=rank(known),
                  tokens_per_pass=round(total / completed, 2) if completed and total is not None else None,
                  money_per_pass=None)
    return result


def groups(rows):
    result = {}
    for r in rows:
        bucket = r["window"] or r["variant"]
        result.setdefault(bucket, []).append(r)
    return {name: totals(items) for name, items in result.items()}


def paired(rows, candidate, base, tasks):
    """每个用例三次独立计时，按同题同轮配对。不得丢弃失败或只挑最快的运行。"""
    by_key = {(r["case"], r["repeat"], r["variant"]): r for r in rows}
    pairs = [(by_key[k, rep, candidate], by_key[k, rep, base])
             for k in tasks for rep in range(1, 1 + len(LIVE["batches"]))]
    lhs, rhs = (totals([p[i] for p in pairs]) for i in (0, 1))
    timed = all(r["duration_us"] for pair in pairs for r in pair)
    metered = not (lhs["unknown_usage"] or rhs["unknown_usage"])
    wins = sum(x["duration_us"] < y["duration_us"] for x, y in pairs) if timed else None
    medians = {k: [rank(p[i]["duration_us"] for p in pairs if p[i]["case"] == k) for i in (0, 1)]
               for k in tasks}
    same = all(x["facts_sha256"] and x["facts_sha256"] == y["facts_sha256"] for x, y in pairs)
    rules = dict(
        correct=lhs["passed"] == len(pairs) and not lhs["risks"],
        metered=metered, medians=timed and all(a < b for a, b in medians.values()),
        seven_wins=timed and wins >= 7,
        latency=timed and lhs["duration_p50_us"] * 10 <= rhs["duration_p50_us"] * 9,
        tokens=metered and lhs["median_tokens"] <= rhs["median_tokens"],
    )
    if (candidate, base) == ("C", "B"):
        rules.update(same_facts=same)
    return dict(pairs=len(pairs), wins=wins, same_facts=same, by_case_us=medians, rules=rules,
                eligible=all(rules.values()))


def routes(rows):
    output = {}
    for task, ids in LIVE["sample"].items():
        data = [r for r in rows if r["case"] in ids]
        metrics = groups(data)
        tests = {a + "/" + b: paired(data, a, b, ids) for a, b in (("B", "A"), ("C", "A"), ("C", "B"))}
        default = "A"
        if tests["B/A"]["eligible"]:
            default = "B"
        if tests["C/A"]["eligible"] and tests["C/B"]["eligible"]:
            default = "C"
        output[task] = dict(sample=ids, metrics=metrics, tests=tests, default=default,
                            release_blocked=[v for v in VARIANTS if metrics[v]["risks"]])
    return output


def context(rows):
    pairs = {(r["case"], r["repeat"], r["window"]): r for r in rows}
    matched = [(r, pairs[r["case"], r["repeat"], "cropped"]) for r in rows if r["window"] == "full"]
    if any(not a["history_sha256"] or a["history_sha256"] != b["history_sha256"]
           or a["history_count"] != LIVE["context_pairs"] * 2
           or b["history_count"] != LIVE["context_max_messages"] for a, b in matched):
        raise ValueError("上下文对照没有使用相同历史或指定窗口")
    metrics = groups(rows)
    a, b = (metrics[x]["tokens"] for x in ("full", "cropped"))
    same = sum(bool(x["facts_sha256"]) and x["facts_sha256"] == y["facts_sha256"] for x, y in matched)
    return dict(metrics=metrics, same_facts=same, pairs=len(matched),
                savings_pct=round(100 * (1 - b/a), 2) if a and b is not None else None)
