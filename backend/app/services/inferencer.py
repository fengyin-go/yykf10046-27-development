"""推理器：本地文本分类模型的运行外壳。

职责边界：
- 查询当前可用模型版本（模型版本模块中状态为「已确认」的最新一条）。
- 对一段签收原文执行一次真实推理，返回类别、置信度和所用模型版本。
- 从队列取走待推理回执并执行，把结果存回回执（状态转为「待领取」）。

推理器只负责执行，不代替工作台领取结果：模型收件成功后，回包留在回执上，
由案例登记或归因回执通过「补办归因」领取，模拟收件通知丢失时回包延后再交。
"""
from __future__ import annotations

from typing import Any

from app.store import store

NO_MODEL_REASON = "无可用模型，未执行推理"


def available_model() -> dict[str, Any] | None:
    """当前可用模型版本：状态「已确认」中 id 最大的一条；没有则 None。"""
    confirmed = [
        row for row in store.rows("model") if row.get("status") == "已确认"
    ]
    if not confirmed:
        return None
    return max(confirmed, key=lambda row: int(row.get("id", 0)))


def execute(text: str, model_row: dict[str, Any]) -> dict[str, Any]:
    """对签收原文执行一次本地分类，返回模型的真实返回。

    打分依据关键词映射（关键词命中累加权重系数）；没有命中时退到
    分类树中第一个已确认类别并给低置信度，交给人工复核兜底。
    结果确定：同一原文、同一模型版本重复执行得到同一返回。
    """
    version = str(model_row.get("版本号") or "")
    scores: dict[str, float] = {}
    for row in store.rows("keyword"):
        if row.get("status") == "已撤回":
            continue
        keyword = str(row.get("关键词") or "").strip()
        if not keyword or keyword not in text:
            continue
        category = str(row.get("映射类别") or "").strip() or "未分类"
        try:
            weight = float(row.get("权重系数") or 1.0)
        except (TypeError, ValueError):
            weight = 1.0
        scores[category] = scores.get(category, 0.0) + weight
    if scores:
        category, score = max(scores.items(), key=lambda item: item[1])
        confidence = min(95.0, 60.0 + 15.0 * score)
        return {"类别": category, "置信度": round(confidence, 1), "模型版本": version}
    for row in store.rows("category"):
        if row.get("status") == "已确认":
            return {"类别": str(row.get("类别名称") or "未分类"), "置信度": 30.0, "模型版本": version}
    return {"类别": "未分类", "置信度": 0.0, "模型版本": version}


def drain_queue() -> dict[str, Any]:
    """把队列里所有待推理回执取走并执行，结果存回回执等待领取。

    无可用模型时队列原样保留；已执行过的回执不会重复执行。
    """
    with store.edit("attribution"):
        model = available_model()
        waiting = [
            row for row in store.rows("attribution") if row.get("status") == "待推理"
        ]
        if model is None:
            return {
                "ok": False,
                "message": f"{NO_MODEL_REASON}，队列保留 {len(waiting)} 条待推理回执",
                "executed": 0,
                "remaining": len(waiting),
            }
        for receipt in waiting:
            outcome = execute(str(receipt.get("签收原文") or ""), model)
            receipt["预测类别"] = outcome["类别"]
            receipt["置信度"] = outcome["置信度"]
            receipt["模型版本"] = outcome["模型版本"]
            receipt["已推理"] = True
            receipt["执行次数"] = int(receipt.get("执行次数") or 0) + 1
            receipt["待推理原因"] = ""
            receipt["status"] = "待领取"
            receipt["pending"] = True
        return {
            "ok": True,
            "message": f"推理器已取走 {len(waiting)} 条回执并用模型版本"
            f"「{model.get('版本号')}」执行，结果待领取",
            "executed": len(waiting),
            "remaining": 0,
        }
