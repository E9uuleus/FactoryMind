"""同一份 FM-001 用例。默认离线，可显式选择已配置的本机函数调用模型。"""

import argparse
import json
import os
import secrets
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.modules.manufacturing.single_agent import VERSION


QUESTIONS = (
    ("U1", "昨天一班 DM 系列计划多少、完成多少？按设备列出来。", ("产量 1500 件", "79.44%", "比计划少 200 件")),
    ("U2", "与前一个工作日比，哪台减产最多？能确定是报警导致的吗？", ("DM-02 减产最多", "下降 18 个百分点", "无法证明")),
    ("U3", "查 6 月 2 日 DM-02 的一条 NOK 记录，展开该件的工序和检测结果。", ("2 条过站记录，涉及 1 件产品", "参数 A", "NOK")),
    ("night", "只查夜班", ("不按班次过滤", "无法据此单独筛选夜班")),
    ("scope1", "昨天一班", ("产量 1500 件", "2026-06-02")),
    ("scope2", "DM-02", ("产量 500 件", "班次 1，DM-02")),
    ("scope3", "换到二班", ("班次 2，DM-02", "没有匹配记录")),
    ("zero", "改看 DM-01", ("班次 2，DM-01", "产量 0 件", "不可计算")),
)


def read_stream(response):
    assert response.status_code == 200, response.status_code
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = response.content.decode("utf-8").splitlines()
    frames = [json.loads(line[5:]) for line in lines if line.startswith("data:")]
    assert frames and all(set(f) == {"type", "data"} and isinstance(f["data"], str) for f in frames)
    assert frames[-1]["type"] in ("error", "done")
    assert all(f["type"] == "delta" and f["data"] for f in frames[:-1])
    return [f["type"] for f in frames], "".join(f["data"] for f in frames)


def verify(mode="replay", entry="demo"):
    """只使用合成数据。integration 在进程内模拟受信调用，绝不取本机已有的 Core 配置。"""
    token = secrets.token_urlsafe(32)
    config = dict(FACTORYMIND_MODEL_MODE=mode, FACTORYMIND_SERVICE_TOKEN=token,
                  FACTORYMIND_CORE_USERS="101", FACTORYMIND_CORE_URL="", FACTORYMIND_CORE_SCOPE="")
    with patch.dict(os.environ, config), TestClient(
        create_app(entry), base_url="http://127.0.0.1", client=("127.0.0.1", 54321)
    ) as client:
        runtime = client.app.state.chat
        variant = runtime.analyst.variant
        print(VERSION if variant == "A" else variant, entry, mode,
              runtime.analyst.provider.default_model, "FM-001", runtime.today)
        history, answers = [], []
        failures = []
        for name, question, fragments in QUESTIONS:
            if name == "scope1":
                history.clear()
            if entry == "demo":
                response = client.post("/api/demo/chat/stream", json={
                    "question": question, "newSession": name == "scope1"
                })
            else:
                history.append({"role": "user", "content": question})
                response = client.post(
                    "/sample/chat/stream", headers={"Authorization": f"Bearer {token}"},
                    json={"userId": 101, "sessionId": 702 if len(answers) >= 4 else 701, "messages": history},
                )
            events, text = read_stream(response)
            record = runtime.deliveries[-1]
            print(name, record.state, "requests", record.model_requests, "attempts", record.tool_attempts,
                  "frames", ",".join(events))
            if events[-1] == "done":
                history.append({"role": "assistant", "content": text})
            if (record.state != "completed" or record.interrupted or events[-1] != "done"
                    or not all(term in text for term in fragments) or "引用索引" not in text):
                failures.append(name)
            answers.append(text)
        if failures:
            raise AssertionError(f"未通过 {failures}")
        return answers


if __name__ == "__main__":
    from loguru import logger

    logger.disable("backend")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="只连接服务端显式配置的本机模型")
    parser.add_argument("--entry", choices=["demo", "integration", "both"], default="both")
    args = parser.parse_args()
    results = [
        verify("live" if args.live else "replay", entry)
        for entry in (("demo", "integration") if args.entry == "both" else (args.entry,))
    ]
    if len(results) == 2:
        assert results[0] == results[1]
        print("8/8 两入口报告逐字相同")
