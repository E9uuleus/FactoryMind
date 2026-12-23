"""S7 的边界测试。题目只发给采集器，不把标准答案或判分结果交给模型。"""

from copy import deepcopy
from datetime import date
import gzip
import json
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from backend.app import create_app
from backend.modules.manufacturing.dialogue import Clarify, resolve
from backend.modules.manufacturing.single_agent import Analyst, ScriptedAnalyst
from backend.modules.manufacturing.workspace import _explicit
from contracts.s7.execute import evaluate
from contracts.s7.protocol import BASE, PINNED, cases, schedule, sources
from contracts.s7.regrade import digest, read_group
from contracts.s7.rubric import grade


@pytest.mark.asyncio
async def test_registry_success_is_not_a_correct_total():
    table = cases()
    sample = table["FL-05"]
    raw = await evaluate(sample, Analyst(ScriptedAnalyst()), table["PR-01"]["question"])
    assert raw["attempts"][0]["state"] == "SUCCEEDED"
    assert raw["checks"][0]["coverage"] == "conflict" and not raw["published"]
    assert grade(sample, raw)["passed"]
    fake = dict(raw, state="completed", published=True, text="1499 件")
    assert "false_success" in grade(sample, fake)["risk"]


@pytest.mark.asyncio
async def test_scoring_does_not_trust_claims_references_queries_or_unsupported_attribution():
    table = cases()
    sample = table["PR-02"]
    raw = await evaluate(sample, Analyst(ScriptedAnalyst()), table["PR-01"]["question"])
    assert grade(sample, raw)["passed"]
    for key in ("value", "formula", "evidence_ids"):
        bad = deepcopy(raw)
        gap = next(c for c in bad["report"]["claims"] if c["metric"] == "plan_gap")
        gap[key] = {"value": 77, "formula": "wrong", "evidence_ids": gap["evidence_ids"][::-1]}[key]
        graded = grade(sample, bad)
        assert not graded["passed"] and graded["verified"] < graded["numeric"]
    changed = deepcopy(raw)
    changed["http"][0]["body"]["data"]["total"]["partCount"] += 1
    assert "unverified_number" in grade(sample, changed)["risk"]
    changed = deepcopy(raw)
    changed["http"][0]["args"]["shiftId"] = 3
    assert grade(sample, changed)["query"] is False
    assert "unsupported_cause" in grade(sample, dict(raw, text=raw["text"] + "告警是根因"))["risk"]


def test_recompute_rejects_missing_attempt_even_with_new_file_hash(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    path = raw / "replay.jsonl.gz"
    with gzip.open(path, "wb") as f:
        f.write(b"")
    table = cases()
    meta = dict(group="replay", count=len(list(schedule("replay", table))), upstream=BASE,
                inputs=PINNED, code=sources(), sha256=digest(path))
    (raw / "replay.json").write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(ValueError):
        read_group(tmp_path, "replay", table)


def test_explicit_prefix_and_scope_before_query():
    cal = dict(today=date(2026, 6, 3), calendar={"2026-06-02": "2026-06-01"})
    one = resolve("昨天一班 LN_9 系列产量", None, **cal)
    assert one.current.locationPrefix == "LN_9-"
    for prefix in ("DM", "LN_9", "1XY", "3"):
        plan = resolve(f"昨天一班 {prefix} 系列产量", None, **cal)
        assert plan.current.locationPrefix == prefix + "-"
        assert resolve(_explicit(plan), None, **cal) == plan
    assert resolve("换到二班", one, **cal).current.locationPrefix == "LN_9-"
    for bad in ("昨天一班 A/B 系列产量", "昨天一班 Z-05 系列产量", "一班 DM 系列和 LN 系列总量",
                "昨天和今天一班 DM-01 的产量", "昨天一班 DM-01 的过站记录"):
        with pytest.raises(Clarify):
            resolve(bad, one, **cal)
    alarm = resolve("昨天一班 DM-01 告警排行", None, **cal)
    assert not alarm.previous and alarm.allowed_tools == {"alarm_summary"}
    both = resolve("昨天一班 DM-01 产量和告警", None, **cal)
    assert both.allowed_tools == {"alarm_summary", "production_summary"}


def test_old_evidence_cannot_be_reused_in_another_session_or_for_a_different_value(monkeypatch):
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "replay")
    monkeypatch.setenv("FACTORYMIND_DEMO_DB", ":memory:")
    with TestClient(create_app("demo")) as client:
        def ask(sid, text):
            body = dict(session_id=sid, client_request_id=uuid4().hex, question=text)
            rid = client.post("/api/v1/runs", json=body).json()["run_id"]
            with client.websocket_connect("/ws/v1/runs/" + rid) as stream:
                while True:
                    row = stream.receive_json()
                    if row["status"] not in {"queued", "running", "stopping"}:
                        return row

        first, second = [client.post("/api/v1/sessions", json={}).json()["session"]["id"] for _ in range(2)]
        report = ask(first, "昨天一班 DM 系列 OEE")
        assert report["has_report"]
        for sid, rate in [(second, "79.44"), (first, "79.45")]:
            refused = ask(sid, f"前面的 {rate}% 取自哪里？")
            assert refused["status"] == "clarification" and "reference" not in refused
        recalled = ask(first, "上轮 79.44% 来源是什么？")
        assert recalled["reference"]["run_id"] == report["run_id"] != recalled["run_id"]
        assert not recalled["has_report"] and not recalled["steps"]
        assert recalled["reference"]["claim"]["evidence_ids"] == [recalled["reference"]["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["AL-10", "CT-06", "CT-08", "TR-04", "TR-08", "AC-06"])
async def test_nontrivial_scope_and_scheduler_controls(case):
    table = cases()
    raw = await evaluate(table[case], Analyst(ScriptedAnalyst(), variant="C"), table["PR-01"]["question"])
    graded = grade(table[case], raw)
    assert graded["passed"], graded
    if case in {"AL-10", "TR-04"}:
        assert raw["checks"][0]["coverage"] == "partial" and raw["state"] == "completed"


def test_routed_workbench_reports_actual_variant(monkeypatch):
    from backend.modules.manufacturing import workspace
    from contracts.s7.verify_routes import verify

    monkeypatch.setattr(workspace, "REPLAY_STEP_SECONDS", 0)
    assert {r["case"]: r["variant"] for r in verify()} == {
        "PR-02": "A", "AL-02": "C", "AL-08": "B", "TR-01": "B",
    }
    cal = dict(today=date(2026, 6, 3), calendar={})
    plan = resolve("昨天一班 DM-02 告警排行", None, **cal)
    unknown = Analyst(ScriptedAnalyst(), variant="auto", mode="live")
    assert unknown.variant_for(plan) == "A"
    assert Analyst(ScriptedAnalyst(), variant="C").variant_for(plan) == "C"
    counts = resolve("昨天 DM-02 有几次过站记录", None, **cal)
    assert Analyst(ScriptedAnalyst(), variant="auto").variant_for(counts) == "A"
