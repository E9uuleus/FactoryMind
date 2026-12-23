"""用工作台公开协议核对报告里每条证据，可直接输出去除访客标识的 JSONL。"""

import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient


CASES = {
    "u1": "completed", "u2": "completed", "u3": "completed",
    "alarm-error": "partial", "alarm-timeout": "partial", "conflict": "failed",
}


def check(client, sample, expected):
    session = client.post("/api/v1/sessions", json={}).raise_for_status().json()["session"]
    body = {"session_id": session["id"], "client_request_id": "probe", "sample_id": sample}
    rid = client.post("/api/v1/runs", json=body).raise_for_status().json()["run_id"]
    with client.websocket_connect(f"/ws/v1/runs/{rid}") as socket:
        seq = 0
        while True:
            row = socket.receive_json()
            seq += 1
            assert row["run_id"] == rid and row["session_id"] == session["id"] and row["seq"] == seq
            if row["status"] not in {"queued", "running", "stopping"}:
                break
    assert row["status"] == expected
    prefix = f"/api/v1/runs/{rid}"
    response = client.get(prefix + "/report")
    if expected == "failed":
        assert not row["has_report"] and response.status_code == 404
        claims = []
    else:
        report = response.raise_for_status().json()
        assert row["has_report"] and report["run_id"] == rid and report["status"] == expected
        claims = report["claims"]
        assert claims and all(claim["evidence_ids"] for claim in claims)

    facts = {}
    for claim in claims:
        for eid in claim["evidence_ids"]:
            if eid not in facts:
                fact = client.get(f"{prefix}/evidence/{eid}").raise_for_status().json()
                assert fact["id"] == eid and fact["run_id"] == rid
                facts[eid] = fact
        inputs = [facts[eid]["value"] for eid in claim["evidence_ids"]]
        if claim["kind"] == "observed":
            assert inputs == [claim["value"]]
        if "values" in claim:
            assert inputs == claim["values"]
    return dict(scenario=sample, status=expected, report_http=response.status_code,
                claims=len(claims), references_checked=len(facts))


def main():
    with patch.dict(os.environ, FACTORYMIND_MODE="demo", FACTORYMIND_VARIANT="A",
                    FACTORYMIND_MODEL_MODE="replay", FACTORYMIND_DEMO_DB=":memory:"):
        from backend.app import create_app
        from backend.modules.manufacturing import workspace

        with patch.object(workspace, "REPLAY_STEP_SECONDS", 0.01), TestClient(create_app("demo")) as client:
            for sample, expected in CASES.items():
                print(json.dumps(check(client, sample, expected)))


if __name__ == "__main__":
    main()
