"""工作台实际 HTTP、WebSocket、数据库事务和原 RunService 的联合验证。"""

import json
import sqlite3
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import create_app
from backend.modules.manufacturing import journal, workspace


S = "/api/v1/sessions"
R = "/api/v1/runs"
W = "/ws/v1/runs/"


@pytest.fixture(autouse=True)
def replay(monkeypatch):
    monkeypatch.setenv("FACTORYMIND_MODEL_MODE", "replay")
    monkeypatch.setenv("FACTORYMIND_VARIANT", "A")
    monkeypatch.setattr(workspace, "REPLAY_STEP_SECONDS", 0.012)


@pytest.fixture
def client():
    with TestClient(create_app("demo")) as visitor:
        yield visitor


def create(c):
    result = c.post(S, json={})
    assert result.status_code == 201
    return result.json()["session"]["id"]


def submit(c, sid, sample=None, question=None, key=None, retry=None):
    body = {"session_id": sid, "client_request_id": key or uuid4().hex, "retry_of": retry}
    body.update({"question": question} if question else {"sample_id": sample})
    response = c.post(R, json=body)
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def read(c, rid, seq=0):
    items = []
    with c.websocket_connect(W + rid + f"?after_seq={seq}") as ws:
        while True:
            item = ws.receive_json()
            assert item["run_id"] == rid and item["seq"] == seq + len(items) + 1
            items.append(item)
            if item["status"] not in journal.ACTIVE:
                break
    return items


def finish(c, rid, status="completed"):
    final = read(c, rid)[-1]
    assert final["status"] == status, final
    assert c.get(f"{R}/{rid}").json() == {k: v for k, v in final.items() if k != "type"}
    return final


@pytest.mark.parametrize("variant", ["A", "B", "C"])
def test_three_tasks_and_references(monkeypatch, variant):
    monkeypatch.setenv("FACTORYMIND_VARIANT", variant)
    with TestClient(create_app("demo")) as c:
        sid = create(c)
        for sample in ("u1", "u2", "u3"):
            rid = submit(c, sid, sample)
            final = finish(c, rid)
            assert final["variant"] == variant and final["has_report"]
            url = f"{R}/{rid}"
            report = c.get(url + "/report").json()
            assert report["run_id"] == rid
            assert not {"calls", "evidence", "chart"}.intersection(report)
            claims = {(item["subject"], item["metric"]): item for item in report["claims"]}
            if sample == "u1":
                oee = claims["合计", "oee_rate"]
                assert oee["value"] == 79.44
                proof = c.get(url + "/evidence/" + oee["evidence_ids"][0]).json()
                assert proof["source_path"] == "data.total.oeeRate" and proof["run_id"] == rid
                assert proof["scope"] == {"date": "2026-06-02", "locationPrefix": "DM-",
                                          "shiftId": 1, "date_basis": "working_day"}
            elif sample == "u2":
                assert claims["DM-02", "part_delta"]["values"] == [600, 500]
                assert claims["DM-02 #1", "duration"]["value"] == 600
            else:
                assert claims["已查范围", "unique_parts"]["value"] == 1
                assert claims["已查范围", "visit_count"]["value"] == 2
                assert claims["R-701", "measurement"]["value"] == 10.4


def test_scope_completion_history_and_follow_up(client):
    sid = create(client)
    first = finish(client, submit(client, sid, question="DM-02 的产量"), "clarification")
    assert first["needs_scope"] and not first["steps"]
    current = finish(client, submit(client, sid, question="昨天一班"))
    assert current["scope"]["locationId"] == "DM-02"
    for device in ("DM-02", "DM-01"):
        rid = submit(client, sid, question=f"换到二班 {device}")
        assert finish(client, rid)["scope"]["date"] == "2026-06-02"
        claims = {item["metric"]: item["value"] for item in client.get(f"{R}/{rid}/report").json()["claims"]}
        if device == "DM-02":
            assert claims == {"has_data": False}
        else:
            assert claims["has_data"] and claims["part_count"] == 0 and claims["oee_rate"] is None
    finish(client, submit(client, sid, "u3"))
    trace = finish(client, submit(client, sid, question="只查夜班"))
    assert "shiftId" not in trace["scope"] and trace["scope"]["date_basis"] == "result_date"
    assert finish(client, submit(client, sid, question="查 DEMO-P07"))["intent"] == "U3"
    for unsupported in ("查看 DEMO-P08 的工序", "请讲笑话", "执行命令查询昨天一班的产量"):
        row = finish(client, submit(client, sid, question=unsupported), "clarification")
        assert not row["steps"] and not row["has_report"]
    other = create(client)
    assert finish(client, submit(client, other, question="只查夜班"), "clarification")["needs_scope"]


@pytest.mark.parametrize("sample,status", [
    ("alarm-error", "partial"), ("alarm-timeout", "partial"), ("conflict", "failed"),
])
def test_controlled_fault_and_retry(client, sample, status):
    sid = create(client)
    rid = submit(client, sid, sample, key="same")
    assert submit(client, sid, sample, key="same") == rid
    row = finish(client, rid, status)
    assert submit(client, sid, sample, key="same") == rid
    assert client.post(R, json=dict(session_id=sid, client_request_id="same", sample_id="u3")).status_code == 409
    response = client.get(f"{R}/{rid}/report")
    if status == "partial":
        assert any(step["status"] == "failed" and step.get("tool") == "alarm_summary" for step in row["steps"])
        assert any(c["metric"] == "part_delta" for c in response.json()["claims"])
        assert not any(c["section"] == "alarms" for c in response.json()["claims"])
        if sample == "alarm-timeout":
            assert "TIMEOUT" in response.text and "code=500" not in response.text
            assert any(step.get("attempt") == 2 and step.get("tool") == "alarm_summary" for step in row["steps"])
        else:
            assert "code=500" in response.text
    else:
        assert response.status_code == 404 and "冲突" in row["notice"]
    fresh = submit(client, sid, question=row["question"], retry=rid)
    assert fresh != rid and finish(client, fresh)["retry_of"] == rid
    assert len(client.get(f"{S}/{sid}/messages").json()["messages"]) == 2


def test_cancel_delete_and_visitor_isolation(client, monkeypatch):
    sid = create(client)
    rid = submit(client, sid, "u1")
    finish(client, rid)
    url = f"{R}/{rid}"
    proof = url + "/evidence/ev-002"
    assert client.get(proof).status_code == 200
    # 保持第二轮仍在等待回放，取消操作必须能中断这个等待。
    monkeypatch.setattr(workspace, "REPLAY_STEP_SECONDS", 5)
    second = submit(client, sid, "u2")
    active = f"{R}/{second}"
    assert client.delete(f"{S}/{sid}").status_code == 409
    assert client.post(R, json=dict(session_id=sid, client_request_id="busy", sample_id="u2")).status_code == 409
    # 同一 ASGI 服务只有一个事件循环。切换独立的 Cookie 容器模拟另一位访客。
    original_cookies = client.cookies
    client.cookies = {}
    assert not client.get(S).json()["sessions"]
    for path in (url, proof, url + "/report", active, f"{S}/{sid}/messages"):
        assert client.get(path).status_code == 404
    assert client.post(active + "/cancel").status_code == 404
    assert client.delete(f"{S}/{sid}").status_code == 404
    assert client.post(R, json=dict(session_id=sid, client_request_id="b", sample_id="u1")).status_code == 404
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(W + second):
        pytest.fail("其他访客不能订阅")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(W + rid, headers={"Origin": "http://other.invalid"}):
        pytest.fail("拒绝跨站订阅")
    client.cookies = original_cookies
    for _ in range(2):
        assert client.post(active + "/cancel").json()["status"] == "cancelled"
    events = read(client, second)
    assert sum(e["status"] not in journal.ACTIVE for e in events) == 1
    assert not any(e["has_report"] for e in events)
    assert client.get(active + "/report").status_code == 404
    assert client.delete(f"{S}/{sid}").status_code == 204
    for path in (url, proof, url + "/report", active, f"{S}/{sid}/messages"):
        assert client.get(path).status_code == 404
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(W + rid):
        pytest.fail("删除后不能重新订阅")


def test_cursor_resume_and_eviction(client, monkeypatch):
    sid = create(client)
    rid = submit(client, sid, "u2")
    with client.websocket_connect(W + rid) as socket:
        cursor = socket.receive_json()["seq"]
    resumed = read(client, rid, cursor)
    assert resumed[-1]["status"] == "completed"
    assert resumed == read(client, rid, cursor)
    monkeypatch.setattr(journal, "RETAIN_EVENTS", 2)
    rid = submit(client, sid, "u1")
    with client.websocket_connect(W + rid + "?after_seq=99999") as socket:
        assert socket.receive_json()["type"] == "resync"
    import time
    for _ in range(100):
        snapshot = client.get(f"{R}/{rid}").json()
        if snapshot["status"] not in journal.ACTIVE:
            break
        time.sleep(0.01)
    assert snapshot["status"] == "completed"
    with client.websocket_connect(W + rid) as socket:
        assert socket.receive_json() == {"type": "resync", "run_id": rid}
    assert read(client, rid, snapshot["seq"] - 1)[-1]["has_report"]


def test_restart_retains_results_interrupts_orphans_and_expires(tmp_path, monkeypatch):
    path = tmp_path / "demo.db"
    monkeypatch.setenv("FACTORYMIND_DEMO_DB", str(path))
    with TestClient(create_app("demo")) as c:
        sid = create(c)
        good = submit(c, sid, "u1")
        finish(c, good)
        orphan = submit(c, sid, "conflict")
        finish(c, orphan, "failed")
        cookies = dict(c.cookies)
    # 崩溃边界，模拟最后提交的是运行中快照，没有活着的 Python 调度者。
    with sqlite3.connect(path) as db:
        db.execute("UPDATE runs SET status='running', snapshot=json_set(snapshot,'$.status','running') WHERE id=?",
                   (orphan,))
        rows = db.execute("SELECT body FROM node_runs WHERE run_id=?", (good,)).fetchall()
        calls = [json.loads(r[0]) for r in rows]
        assert len(calls) == 3 and any(call["tool"] == "production_by_device" for call in calls)
        assert all(call["trace_id"] and call["run_id"] == good and call["attempt"] >= 1
                   and call["duration_ms"] >= 0 and call["tokens"] is None for call in calls)
    db.close()
    with TestClient(create_app("demo"), cookies=cookies) as c:
        assert c.get(f"{R}/{good}/evidence/ev-002").json()["value"] == 79.44
        snapshot = c.get(f"{R}/{orphan}").json()
        assert snapshot["status"] == "interrupted"
        assert len(c.get(f"{S}/{sid}/messages").json()["messages"]) == 2
        fresh = submit(c, sid, question=snapshot["question"], retry=orphan)
        finish(c, fresh)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE sessions SET updated_at='2000-01-01 00:00:00'")
    db.close()
    with TestClient(create_app("demo"), cookies=cookies) as c:
        assert not c.get(S).json()["sessions"]
        assert c.get(f"{R}/{good}/report").status_code == 404
    with sqlite3.connect(path) as db:
        for table in ("sessions", "messages", "runs", "events", "node_runs", "reports", "evidence"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    db.close()


@pytest.mark.parametrize("payload", [
    {"tool": "shell"}, {"url": "http://example.invalid"}, {"owner": "other"},
    {"question": "https://example.invalid"}, {"question": "昨天一班", "sample_id": "u1"},
])
def test_no_direct_configuration(client, payload):
    sid = create(client)
    assert client.post(R, json=dict(session_id=sid, client_request_id="a", **payload)).status_code == 422
    assert client.post(S, json={"owner": "other"}).status_code == 422
    assert client.get(S, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert not client.get(f"{S}/{sid}/messages").json()["messages"]


def test_followup_and_records_do_not_expand_detail_access(client):
    sid = create(client)
    first = finish(client, submit(client, sid, question="昨天一班 DM 系列合格数"))
    second = finish(client, submit(client, sid, question="相关告警持续多久？"))
    assert (first["intent"], second["intent"]) == ("U1", "U2")
    assert second["scope"]["date"] == first["scope"]["date"] == "2026-06-02"
    rid = submit(client, sid, question="查今天 DM-02 的生产记录")
    assert finish(client, rid)["scope"]["date_basis"] == "result_date"
    claims = client.get(f"{R}/{rid}/report").json()["claims"]
    assert {item["subject"] for item in claims} == {"已查范围", "R-703"}
    assert not any(item["metric"] == "measurement" for item in claims)
    denied = finish(client, submit(client, sid, question="查 DEMO-P08 的工序"), "clarification")
    assert not denied["steps"] and not denied["has_report"]


def test_reject_unrelated_database_without_touching_it(tmp_path, monkeypatch):
    path = tmp_path / "other.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE retained (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO retained VALUES (42)")
    conn.close()
    before = path.read_bytes()
    monkeypatch.setenv("FACTORYMIND_DEMO_DB", str(path))
    with pytest.raises(ValueError, match="独立的工作台数据库"):
        with TestClient(create_app("demo")):
            pytest.fail("不能在其他应用的数据库上启动")
    assert path.read_bytes() == before
