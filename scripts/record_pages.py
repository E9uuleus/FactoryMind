"""录制真实的 FM-001 运行快照供静态工作台回放。原始访客、会话和运行标识不写入站点。"""

import json
import os
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from contracts.s6.verify import CASES


ROOT = Path(__file__).resolve().parents[1]
FOLLOW = "与前一个工作日比，哪台减产最多？能确定是报警导致的吗？"
TRACE = "查 2026-06-02 DM-02 产品编号 DEMO-P07 的工序和检测结果"
ACTIVE = {"queued", "running", "stopping"}


def capture(client, sid, name, status, question=None):
    body = dict(session_id=sid, client_request_id=name)
    if question:
        body["question"] = question
    else:
        body["sample_id"] = name
    rid = client.post("/api/v1/runs", json=body).raise_for_status().json()["run_id"]
    frames = []
    with client.websocket_connect(f"/ws/v1/runs/{rid}") as socket:
        while True:
            row = socket.receive_json()
            assert row["mode"] == "replay" and row["seq"] == len(frames) + 1
            assert row.pop("session_id") == sid and row.pop("run_id") == rid
            assert not row.get("reference") and not row.get("retry_of")
            row.pop("type")
            row.pop("created_at")
            frames.append(row)
            if row["status"] not in ACTIVE:
                break
    assert row["status"] == status, (name, row)
    entry = dict(frames=frames)
    prefix = f"/api/v1/runs/{rid}"
    if status == "failed":
        assert not row["has_report"] and client.get(prefix + "/report").status_code == 404
        return entry
    report = client.get(prefix + "/report").raise_for_status().json()
    assert report.pop("run_id") == rid and report["status"] == status and report["claims"]
    facts = {}
    for claim in report["claims"]:
        assert claim["evidence_ids"]
        for eid in claim["evidence_ids"]:
            if eid in facts:
                continue
            fact = client.get(f"{prefix}/evidence/{eid}").raise_for_status().json()
            assert fact.pop("run_id") == rid and fact["id"] == eid
            assert fact["source"].startswith("fixture:FM-001@")
            facts[eid] = fact
        values = [facts[key]["value"] for key in claim["evidence_ids"]]
        if claim["kind"] == "observed":
            assert values == [claim["value"]]
        if "values" in claim:
            assert values == claim["values"]
    if status == "partial":
        assert all(c["section"] != "alarms" for c in report["claims"])
        assert any(c["metric"] == "part_delta" and c["value"] == -100 for c in report["claims"])
    return dict(**entry, report=report, facts=facts)


def main():
    with patch.dict(os.environ, FACTORYMIND_MODE="demo", FACTORYMIND_VARIANT="auto",
                    FACTORYMIND_DEMO_DB=":memory:", FACTORYMIND_MODEL_MODE="replay"):
        from backend.app import create_app

        with TestClient(create_app("demo")) as client:
            info = client.get("/api/v1/sessions").raise_for_status().json()
            assert info.pop("sessions") == [] and info["mode"] == "replay" and info["variant"] == "auto"
            recordings = {}
            for sample, status in CASES.items():
                sid = client.post("/api/v1/sessions", json={}).raise_for_status().json()["session"]["id"]
                recordings[sample] = capture(client, sid, sample, status)
                if sample == "u1":
                    recordings["follow"] = capture(client, sid, "follow", "completed", FOLLOW)
                if sample == "u3":
                    recordings["trace"] = capture(client, sid, "trace", "completed", TRACE)
    data = json.dumps(dict(info=info, recordings=recordings), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    for field in ('"session_id":', '"run_id":', '"trace_id":', '://', 'Bearer ', 'cookie'):
        if field in data:
            raise ValueError("回放出现非公开字段 " + field)
    target = ROOT / "frontend/public-replay.json"
    target.write_text(data, encoding="utf-8")
    for name, entry in recordings.items():
        print(name, entry["frames"][-1]["status"], len(entry["frames"]), "frames", len(entry.get("facts", {})), "facts")


if __name__ == "__main__":
    main()
