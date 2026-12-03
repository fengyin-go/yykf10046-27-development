"""待推理回执与补办归因的验收场景。

覆盖需求描述的五个场景：
1. 停唯一模型后请求归因，回执没有类别且说明未推理。
2. 恢复 v6 后在两处同时触发重试，可领取的结果唯一。
3. 编辑案例后打开原回执，还能查当初的原文，且补办基于原文。
4. 故意丢失模型收件通知，模型回包延到恢复后再交。
5. 两处重试读不到对方时，模型不被同一原申请重复实际执行。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

ONLY_SEED_MODEL_ID = 3  # 示例数据里唯一「已确认」的模型版本


def stop_only_model(client: TestClient) -> None:
    """停掉唯一可用模型：撤回唯一已确认的模型版本。"""
    result = client.post(
        f"/api/model/{ONLY_SEED_MODEL_ID}/actions", json={"action": "撤回记录"}
    ).json()
    assert result["ok"], result


def recover_model(client: TestClient, version: str = "v6") -> int:
    """恢复模型：登记并确认一个新的模型版本，返回其 id。"""
    created = client.post(
        "/api/model",
        json={"values": {"版本号": version, "训练日期": "2026-12-03", "训练样本数": "800"}},
    ).json()
    assert created["ok"], created
    model_id = created["entry"]["id"]
    confirmed = client.post(
        f"/api/model/{model_id}/actions", json={"action": "确认模型"}
    ).json()
    assert confirmed["ok"], confirmed
    return model_id


def request_attribution(client: TestClient, case_id: int) -> dict:
    result = client.post(
        f"/api/case/{case_id}/actions", json={"action": "请求归因"}
    ).json()
    assert result["ok"], result
    return result["entry"]


def predictions_for(client: TestClient, receipt_no: str) -> list[dict]:
    page = client.get("/api/prediction", params={"size": 200}).json()
    return [row for row in page["items"] if row.get("回执编号") == receipt_no]


def test_no_model_receipt_has_no_category_and_states_not_inferred(client):
    """场景1：停唯一模型后请求归因，回执没有类别且说明未推理。"""
    stop_only_model(client)

    receipt = request_attribution(client, case_id=1)

    assert receipt["status"] == "待推理"
    assert not receipt["预测类别"], "无可用模型期间回执不应生成类别"
    assert not receipt["置信度"]
    assert not receipt["模型版本"]
    assert "无可用模型" in receipt["待推理原因"]
    assert "未" in receipt["待推理原因"] and "推理" in receipt["待推理原因"]
    assert receipt["执行次数"] == 0
    assert predictions_for(client, receipt["登记编号"]) == []

    # 无模型期间补办也不会生成类别，回执保持待推理。
    retried = client.post(
        f"/api/attribution/{receipt['id']}/actions", json={"action": "补办归因"}
    ).json()
    assert retried["ok"]
    assert retried["entry"]["status"] == "待推理"
    assert not retried["entry"]["预测类别"]
    assert predictions_for(client, receipt["登记编号"]) == []


def test_duplicate_request_keeps_single_pending_receipt(client):
    """办件人保留请求：同一案例重复请求归因只留一张未了回执。"""
    stop_only_model(client)
    first = request_attribution(client, case_id=1)
    second = request_attribution(client, case_id=1)
    assert second["id"] == first["id"]
    page = client.get("/api/attribution", params={"size": 200}).json()
    assert page["total"] == 1


def test_concurrent_retries_from_two_sources_yield_one_result(client):
    """场景2+5：恢复 v6 后两处同时重试，结果唯一且模型只执行一次。"""
    stop_only_model(client)
    receipt = request_attribution(client, case_id=1)
    recover_model(client, "v6")

    def retry_from_case():
        return client.post(
            "/api/case/1/actions", json={"action": "补办归因"}
        ).json()

    def retry_from_receipt():
        return client.post(
            f"/api/attribution/{receipt['id']}/actions", json={"action": "补办归因"}
        ).json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda fn: fn(), [retry_from_case, retry_from_receipt]))

    assert all(item["ok"] for item in results), results
    assert {item["entry"]["id"] for item in results} == {receipt["id"]}
    assert {item["entry"]["预测编号"] for item in results} != {None}

    final = client.get(f"/api/attribution/{receipt['id']}").json()
    assert final["status"] == "已归因"
    assert final["执行次数"] == 1, "同一原申请不应被重复实际执行"
    assert final["模型版本"] == "v6"

    predictions = predictions_for(client, final["登记编号"])
    assert len(predictions) == 1, "同一待推理请求只产生一份有效归因结果"
    assert predictions[0]["id"] == final["预测编号"]
    assert predictions[0]["模型版本"] == "v6"
    assert predictions[0]["预测类别"] == final["预测类别"]

    # 已归因后再补办是幂等的，不会产生第二份预测。
    again = client.post(
        f"/api/attribution/{receipt['id']}/actions", json={"action": "补办归因"}
    ).json()
    assert again["ok"] and again["entry"]["预测编号"] == final["预测编号"]
    assert len(predictions_for(client, final["登记编号"])) == 1


def test_receipt_keeps_original_text_after_case_edit(client):
    """场景3：编辑案例后打开原回执，还能查当初的原文，补办也基于原文。"""
    client.post(
        "/api/keyword",
        json={"values": {"关键词": "账单", "映射类别": "费用类", "权重系数": "2"}},
    )
    created = client.post(
        "/api/case",
        json={
            "values": {
                "案例描述": "客户咨询账单扣费问题",
                "收集渠道": "热线",
                "收件日期": "2026-12-01",
                "登记编号": "CASE-9001",
            }
        },
    ).json()
    case_id = created["entry"]["id"]

    stop_only_model(client)
    receipt = request_attribution(client, case_id)
    assert receipt["签收原文"] == "客户咨询账单扣费问题"

    edited = client.put(
        f"/api/case/{case_id}", json={"values": {"案例描述": "客户咨询登录问题"}}
    ).json()
    assert edited["ok"], edited

    opened = client.get(f"/api/attribution/{receipt['id']}").json()
    assert opened["签收原文"] == "客户咨询账单扣费问题", "回执必须保留当初的原文"

    recover_model(client, "v6")
    done = client.post(
        f"/api/attribution/{receipt['id']}/actions", json={"action": "补办归因"}
    ).json()
    assert done["ok"]
    assert done["entry"]["预测类别"] == "费用类", "恢复后的结果须基于当初签收的案例文本"
    prediction = client.get(f"/api/prediction/{done['entry']['预测编号']}").json()
    assert prediction["预测类别"] == "费用类"
    assert prediction["模型版本"] == "v6"


def test_delayed_model_response_delivered_after_recovery(client):
    """场景4：收件通知丢失，模型回包延到恢复后再交，仍只执行一次。"""
    stop_only_model(client)
    receipt = request_attribution(client, case_id=1)
    recover_model(client, "v6")

    # 推理器从队列取走原文并执行，但工作台没收到确认（不代为领取）。
    queue = client.get("/api/inferencer/queue").json()
    assert [item["id"] for item in queue["items"]] == [receipt["id"]]
    assert queue["items"][0]["签收原文"] == receipt["签收原文"]

    drained = client.post("/api/inferencer/run").json()
    assert drained["executed"] == 1, drained

    waiting = client.get(f"/api/attribution/{receipt['id']}").json()
    assert waiting["status"] == "待领取", "模型已收件但工作台尚未确认"
    assert waiting["执行次数"] == 1
    assert waiting["预测类别"], "模型回包已存在回执上"
    assert not waiting["预测编号"]
    assert predictions_for(client, waiting["登记编号"]) == []

    # 恢复后回包再交：补办领取既有结果，不重新执行模型。
    claimed = client.post(
        f"/api/attribution/{receipt['id']}/actions", json={"action": "补办归因"}
    ).json()
    assert claimed["ok"]
    assert claimed["entry"]["status"] == "已归因"
    assert claimed["entry"]["执行次数"] == 1, "领取延后的回包不应重复执行模型"
    assert claimed["entry"]["模型版本"] == "v6"
    predictions = predictions_for(client, waiting["登记编号"])
    assert len(predictions) == 1
    assert predictions[0]["预测类别"] == waiting["预测类别"]


def test_immediate_attribution_when_model_available(client):
    """模型可用时请求归因直接领取真实返回与模型版本。"""
    receipt = request_attribution(client, case_id=1)
    assert receipt["status"] == "已归因"
    assert receipt["执行次数"] == 1
    assert receipt["模型版本"], "预测结果须领取模型版本"
    predictions = predictions_for(client, receipt["登记编号"])
    assert len(predictions) == 1
    assert predictions[0]["模型版本"] == receipt["模型版本"]
    assert predictions[0]["案例编号"] == receipt["案例编号"]


def test_receipt_text_is_immutable(client):
    """签收原文落库后不可改，保证恢复后的结果基于当初原文。"""
    stop_only_model(client)
    receipt = request_attribution(client, case_id=1)
    denied = client.put(
        f"/api/attribution/{receipt['id']}",
        json={"values": {"签收原文": "篡改后的文本"}},
    ).json()
    assert not denied["ok"]
    opened = client.get(f"/api/attribution/{receipt['id']}").json()
    assert opened["签收原文"] == receipt["签收原文"]

    allowed = client.put(
        f"/api/attribution/{receipt['id']}", json={"values": {"负责人": "分析员甲"}}
    ).json()
    assert allowed["ok"]
    assert allowed["entry"]["负责人"] == "分析员甲"
