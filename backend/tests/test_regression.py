"""回归冒烟：store 多模块事务重构后，原有模块的查询/登记/动作/编辑不变。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient


def test_health_and_overview(client):
    health = client.get("/api/health").json()
    assert health["ok"] and health["modules"] == 21
    overview = client.get("/api/overview").json()
    names = {row["name"] for row in overview["modules"]}
    assert {"case", "prediction", "attribution", "model"} <= names


def test_existing_module_crud_and_actions(client):
    created = client.post(
        "/api/case",
        json={
            "values": {
                "案例描述": "冒烟案例",
                "收集渠道": "邮件",
                "收件日期": "2026-12-02",
                "登记编号": "CASE-8001",
            }
        },
    ).json()
    assert created["ok"], created
    case_id = created["entry"]["id"]
    assert created["entry"]["status"] == "草稿"

    acted = client.post(
        f"/api/case/{case_id}/actions", json={"action": "登记案例"}
    ).json()
    assert acted["ok"] and acted["entry"]["status"] == "已确认"

    updated = client.put(
        f"/api/case/{case_id}", json={"values": {"附注": "补充说明"}}
    ).json()
    assert updated["ok"] and updated["entry"]["附注"] == "补充说明"

    missing_required = client.put(
        f"/api/case/{case_id}", json={"values": {"案例描述": ""}}
    ).json()
    assert not missing_required["ok"]

    fetched = client.get(f"/api/case/{case_id}").json()
    assert fetched["案例描述"] == "冒烟案例"

    page = client.get("/api/case", params={"keyword": "冒烟"}).json()
    assert page["total"] == 1

    unknown_action = client.post(
        f"/api/case/{case_id}/actions", json={"action": "不存在的动作"}
    ).json()
    assert not unknown_action["ok"]


def test_unknown_attribution_action_rejected(client):
    created = client.post(
        "/api/attribution",
        json={"values": {"案例编号": "CASE-0001", "签收原文": "手工回执"}},
    ).json()
    assert created["ok"], created
    rejected = client.post(
        f"/api/attribution/{created['entry']['id']}/actions",
        json={"action": "确认预测"},
    ).json()
    assert not rejected["ok"]


def test_concurrent_case_requests_create_one_receipt(client):
    """并发提交同一案例的归因请求，只产生一份待推理回执。"""
    client.post(f"/api/model/3/actions", json={"action": "撤回记录"})

    def ask(_: int):
        return client.post("/api/case/2/actions", json={"action": "请求归因"}).json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(ask, range(4)))
    ids = {item["entry"]["id"] for item in results}
    assert len(ids) == 1, results
    page = client.get("/api/attribution", params={"size": 200}).json()
    assert page["total"] == 1
