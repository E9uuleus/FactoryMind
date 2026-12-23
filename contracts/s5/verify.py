"""用同一份合成数据对照 A/B/C。--live 只使用显式配置的本机模型。"""

import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

from backend.modules.manufacturing.chat import _analyst
from backend.modules.manufacturing.single_agent import VERSION as A_VERSION
from backend.modules.manufacturing.templates import VERSION as BC_VERSION
from contracts.s5.scenarios import CASES, exercise


def facts(report):
    """按结论及来源定位比对，不以异步返回时分配的 ev 编号或时间戳判等。"""
    index = {item.id: item for item in report.evidence}
    normalized = []
    for claim in report.claims:
        record = claim.model_dump(exclude={"evidence_ids"})
        record["inputs"] = [index[ref].model_dump(exclude={"id", "run_id", "fetched_at"})
                            for ref in claim.evidence_ids]
        normalized.append(record)
    encoded = json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def record(run, case, variant, other):
    events = run.events
    starts, windows, calls, models, states = {}, [], [], [], {}
    pending, model_starts = {}, {}
    peak = 0
    for event in events:
        node, kind = event.get("node_id"), event["kind"]
        point = (event["seq"], event["elapsed_ns"] // 1000)
        if kind == "node_started" or (kind == "node_dispatch" and node == "locate"):
            starts[node] = point
            peak = max(peak, len(starts))
        if kind in {"node_completed", "node_failed"}:
            windows.append([node, *starts.pop(node), *point, kind])
        if kind == "node_state":
            states[node] = "blocked" if event["blocked"] else event["state"]
        if kind == "model_dispatch":
            model_starts[node] = point
        if kind == "model_request":
            models.append([node, *model_starts.pop(node), *point, event["tokens"]])
        if kind == "tool_dispatch":
            pending[event["operation_id"], event["ordinal"]] = point
        if kind == "tool_attempt":
            item = event["attempt"]
            start = pending.pop((item["operation_id"], item["attempt_ordinal"]))
            calls.append([node, item["tool_name"], item["attempt_ordinal"], *start, *point,
                          item["state"], item["error_category"]])
    for key, start in starts.items():
        windows.append([key, *start, None, None, "interrupted"])
    assert not pending and len(calls) == run.tool_attempts
    assert not model_starts and len(models) == run.model_requests
    report = run.turn.report
    return {
        "utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "case": case,
        "variant": variant, "prompt": A_VERSION if variant == "A" else BC_VERSION,
        "mode": run.turn.mode, "model": run.spec.model, "state": run.state, "reason": run.reason,
        "other_session": other.state if other else None, "duration_us": events[-1]["elapsed_ns"] // 1000,
        "report_ready_us": next((e["elapsed_ns"] // 1000 for e in events if e["kind"] == "report_ready"), None),
        "requests": run.model_requests, "logical": run.logical_calls, "attempts": run.tool_attempts,
        "charged_tokens": run.tokens_charged, "estimated_tokens": run.tokens_estimated,
        "missing": getattr(run.turn, "missing", {}),
        "peak": peak, "nodes": states, "windows": sorted(windows, key=lambda v: v[1]),
        "model_calls": sorted(models, key=lambda v: v[1]), "calls": sorted(calls, key=lambda v: v[3]),
        "claims": len(report.claims) if report else 0,
        "facts_sha256": facts(report) if report and report.claims else None,
    }


def check(row, run):
    case = row["case"]
    assert row["state"] == CASES[case]
    answer = run.outputs.get("main", "")
    if row["state"] in {"completed", "partial"}:
        assert "引用索引" in answer and row["claims"] and row["report_ready_us"] is not None
    else:
        assert not answer and not row["claims"] and row["report_ready_us"] is None
    if case in {"U2", "alarm-error", "alarm-timeout"}:
        assert all(s in answer for s in ("DM-02 减产最多，减少 100 件", "下降 18 个百分点", "无法证明"))
        assert "班次对账 · 2026-06-02" in answer
        if case == "U2":
            assert "告警百分比相对最长项" in answer and "## 告警排行" in answer
            assert row["attempts"] == 5
        else:
            assert "不能判断有无告警" in answer and "没有匹配的告警" not in answer
            assert row["attempts"] == (6 if case == "alarm-timeout" else 5)
            if case == "alarm-error":
                assert "code=500" in answer
    if case in {"U1", "previous-error"}:
        assert "1500" in answer and "减产最多" not in answer
    if case in {"U3", "deny-details"}:
        assert "2 条过站记录，涉及 1 件产品" in answer and "DEMO-P07" not in answer
        assert ("参数 A" in answer) == (case == "U3")
        assert row["attempts"] == (2 if case == "U3" else 1)
    if case == "retry-budget":
        assert row["attempts"] == 5 and row["reason"] == "tool_attempts"
    if case == "cancel-retry":
        assert row["other_session"] == "completed" and row["attempts"] == 6
    if row["variant"] != "C":
        assert row["peak"] == 1
    elif case == "U2":
        windows = {item[0]: item for item in row["windows"]}
        for group in [("current", "previous"), ("summary", "trend", "alarm")]:
            assert max(windows[k][1] for k in group) < min(windows[k][3] for k in group)
        assert windows["locate"][3] < windows["alarm"][1]


async def verify(live=False, output=None):
    rows, failed, references = [], [], {}
    jobs = [(case, "ABC") for case in CASES]
    if live:
        jobs = [("U1", "ABC"), ("U2", "ABC"), ("U2", "BCA"), ("U2", "CAB"), ("U3", "ABC")]
    config = {"FACTORYMIND_MODEL_MODE": "live" if live else "replay", "FACTORYMIND_VARIANT": "A"}
    async with AsyncExitStack() as stack:
        with patch.dict(os.environ, config):
            analyst = await _analyst(stack)
        for index, (case, order) in enumerate(jobs, 1):
            for variant in order:
                run, _, other = await exercise(replace(analyst, variant=variant), case)
                row = record(run, case, variant, other)
                row.update(trace=f"{analyst.mode}-{index:02d}-{variant}", group=index, order=order, passed=True)
                try:
                    check(row, run)
                    assert references.setdefault(case, row["facts_sha256"]) == row["facts_sha256"]
                except AssertionError:
                    row["passed"] = False
                    failed.append((index, variant, case))
                print(index, variant, case, run.state, "requests", row["requests"], "attempts", row["attempts"],
                      "peak", row["peak"], "ms", row["duration_us"] / 1000, "ok" if row["passed"] else "FAIL",
                      flush=True)
                rows.append(row)
    if output:
        with Path(output).open("x", encoding="utf-8") as out:
            for row in rows:
                print(json.dumps(row, separators=(",", ":"), ensure_ascii=False), file=out)
    if failed:
        raise AssertionError(f"未通过 {failed}")
    return rows


if __name__ == "__main__":
    from loguru import logger

    logger.disable("backend")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="使用已配置的本机模型，正常路径共 59 次模型请求")
    parser.add_argument("--output", type=Path, help="仅新建，记录脱敏结果和调用顺序")
    args = parser.parse_args()
    asyncio.run(verify(args.live, args.output))
