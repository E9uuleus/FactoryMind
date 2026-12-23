"""验证工作台真实默认入口。只检查路由和报告交付，结果与强制 A/B/C 计时分开。"""

import argparse
import json
import os
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.modules.manufacturing.single_agent import BENCHMARK_MODEL
from .protocol import cases


def verify(live=False):
    if live and os.environ.get("FACTORYMIND_MODEL_NAME") != BENCHMARK_MODEL:
        raise ValueError("仅在协议指定的本机模型别名上验证自动路由")
    table = cases()
    config = dict(FACTORYMIND_DEMO_DB=":memory:", FACTORYMIND_MODEL_MODE="live" if live else "replay",
                  FACTORYMIND_VARIANT="" if live else "auto")
    with patch.dict(os.environ, **config), TestClient(create_app("demo")) as client:
        app = client.app.state.workspace
        assert app.info()["variant"] == "auto"
        for key in ("PR-02", "AL-02", "AL-08", "TR-01"):
            sid = client.post("/api/v1/sessions", json={}).raise_for_status().json()["session"]["id"]
            body = dict(session_id=sid, client_request_id="route", question=table[key]["question"])
            rid = client.post("/api/v1/runs", json=body).raise_for_status().json()["run_id"]
            with client.websocket_connect("/ws/v1/runs/" + rid) as socket:
                while True:
                    row = socket.receive_json()
                    if row["status"] not in {"queued", "running", "stopping"}:
                        break
            result = client.get("/api/v1/runs/" + rid + "/report").raise_for_status().json()
            assert result["run_id"] == rid and row["status"] == result["status"] == "completed"
            yield dict(case=key, mode=row["mode"], variant=row["variant"], run_id=rid,
                       state=row["status"], claims=len(result["claims"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    for record in verify(parser.parse_args().live):
        print(json.dumps(record, sort_keys=True), flush=True)
