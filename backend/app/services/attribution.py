"""归因回执领域服务：无可用模型时签发待推理原因回执，模型恢复后补办归因。

业务约定：
- 请求归因时快照案例文本为「签收原文」，之后的推理只认这份原文，
  案例再编辑也不影响已签发的回执。
- 无可用模型期间回执不生成类别，待推理原因明确写出未推理。
- 同一待推理请求只执行一次模型、只产生一份有效预测结果；
  并发补办在事务内串行，后到者领取既有结果。
"""
from __future__ import annotations

from typing import Any

from app.services import inferencer
from app.services.base import BaseModuleService
from app.store import store

OPEN_STATUSES = ("待推理", "待领取")
EDITABLE_FIELDS = {"负责人", "附注"}


class AttributionService(BaseModuleService):
    MODULE = "attribution"
    ENTITY = "归因回执"
    OPERATION_TERM = "补办归因"
    LIST_FIELDS = [
        "案例编号", "签收原文", "待推理原因", "预测类别", "置信度",
        "模型版本", "登记编号", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["案例编号", "签收原文"]
    STATUS_ORDER = ["待推理", "待领取", "已归因", "已作废"]
    ACTION_RULES = {"作废回执": "已作废"}
    NEGATIVE_ACTIONS = ["作废回执"]

    # ---- 查询 ----

    def queue_entries(self) -> list[dict[str, Any]]:
        """推理器队列：仍在等待执行的待推理回执。"""
        return [
            row for row in store.rows(self.MODULE) if row.get("status") == "待推理"
        ]

    # ---- 请求归因（案例登记受理） ----

    def request_for_case(self, case_id: int) -> tuple[dict[str, Any] | None, str]:
        """受理案例的归因请求：有未了回执则保留原请求，否则签发新回执。

        签发后立即尝试补办：有可用模型则同事务执行并领取，
        没有则回执保持待推理并写明原因。
        """
        with store.edit([self.MODULE, "prediction"]):
            case = store.find("case", case_id)
            if case is None:
                return None, f"案例 {case_id} 不存在或已归档"
            open_receipt = self._open_receipt_for(case_id)
            if open_receipt is not None:
                return open_receipt, (
                    f"案例已有{open_receipt['status']}回执{open_receipt.get('登记编号')}，"
                    "办件人保留原请求"
                )
            rows = store.rows(self.MODULE)
            new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            receipt = {
                "id": new_id,
                "案例id": case_id,
                "案例编号": case.get("登记编号"),
                "签收原文": str(case.get("案例描述") or ""),
                "待推理原因": "等待推理器受理",
                "预测类别": "",
                "置信度": "",
                "模型版本": "",
                "执行次数": 0,
                "已推理": False,
                "预测编号": None,
                "登记编号": f"ATTR-{new_id:04d}",
                "负责人": case.get("负责人") or "",
                "附注": "",
                "status": "待推理",
                "pending": True,
                "abnormal": False,
            }
            rows.append(receipt)
            receipt, _, claimed = self._claim_in_transaction(receipt)
            if claimed:
                return receipt, (
                    f"回执{receipt['登记编号']}已归因，"
                    f"预测结果{receipt['预测编号']}待确认"
                )
            return receipt, (
                f"{inferencer.NO_MODEL_REASON}，已签发待推理回执"
                f"{receipt['登记编号']}，未生成类别"
            )

    # ---- 补办归因（案例登记 / 归因回执两个来源） ----

    def reissue_for_case(self, case_id: int) -> tuple[dict[str, Any] | None, str]:
        """案例登记侧补办：消费该案例的未了回执，领取真实归因。"""
        with store.edit([self.MODULE, "prediction"]):
            case = store.find("case", case_id)
            if case is None:
                return None, f"案例 {case_id} 不存在或已归档"
            open_receipt = self._open_receipt_for(case_id)
            if open_receipt is None:
                done = [
                    row for row in store.rows(self.MODULE)
                    if row.get("案例id") == case_id and row.get("status") == "已归因"
                ]
                if done:
                    receipt = done[-1]
                    return receipt, (
                        f"案例最近回执{receipt.get('登记编号')}已归因，"
                        "同一请求只产生一份有效结果"
                    )
                return None, "案例没有待推理回执，请先请求归因"
            return self._consume(open_receipt)

    def claim(self, receipt_id: int) -> tuple[dict[str, Any] | None, str]:
        """归因回执侧补办：消费指定回执，领取真实归因。"""
        with store.edit([self.MODULE, "prediction"]):
            receipt = store.find(self.MODULE, receipt_id)
            if receipt is None:
                return None, f"{self.ENTITY} {receipt_id} 不存在或已归档"
            return self._consume(receipt)

    # ---- 动作与编辑 ----

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "补办归因":
            return self.claim(entry_id)
        return super().run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is not None and action == "作废回执" and entry.get("status") == "已归因":
            return None, f"回执{entry.get('登记编号')}已归因，不能作废"
        return super()._run_action(entry_id, action)

    def update_entry(
        self, entry_id: int, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """回执只允许改负责人、附注；签收原文与推理结果落库后不可改。"""
        trimmed = {key: value for key, value in values.items() if key in EDITABLE_FIELDS}
        if not trimmed:
            return None, ["回执仅允许更新负责人、附注，签收原文与推理结果不可改"]
        return super().update_entry(entry_id, trimmed)

    # ---- 内部 ----

    def _open_receipt_for(self, case_id: int) -> dict[str, Any] | None:
        return next(
            (
                row for row in store.rows(self.MODULE)
                if row.get("案例id") == case_id and row.get("status") in OPEN_STATUSES
            ),
            None,
        )

    def _consume(self, receipt: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """消费一张回执；调用方必须已持有 attribution+prediction 事务。"""
        status = receipt.get("status")
        if status == "已作废":
            return None, f"回执{receipt.get('登记编号')}已作废，不能补办"
        if status == "已归因":
            return receipt, (
                f"回执{receipt.get('登记编号')}已归因，同一请求只产生一份有效结果"
            )
        receipt, _, claimed = self._claim_in_transaction(receipt)
        if not claimed:
            return receipt, (
                f"{inferencer.NO_MODEL_REASON}，回执{receipt['登记编号']}"
                "保持待推理，未生成类别"
            )
        return receipt, (
            f"回执{receipt['登记编号']}已归因，预测结果{receipt['预测编号']}待确认"
        )

    def _claim_in_transaction(
        self, receipt: dict[str, Any]
    ) -> tuple[dict[str, Any], str, bool]:
        """必要时执行一次模型，再领取唯一结果；返回 (回执, 说明, 是否已领取)。

        执行与领取都在 attribution+prediction 写事务内完成：并发补办串行，
        后到者看到「已推理/已归因」直接领取既有结果，模型不会重复执行。
        """
        if not receipt.get("已推理"):
            model = inferencer.available_model()
            if model is None:
                receipt["待推理原因"] = inferencer.NO_MODEL_REASON
                receipt["预测类别"] = ""
                receipt["置信度"] = ""
                receipt["模型版本"] = ""
                return receipt, inferencer.NO_MODEL_REASON, False
            outcome = inferencer.execute(str(receipt.get("签收原文") or ""), model)
            receipt["预测类别"] = outcome["类别"]
            receipt["置信度"] = outcome["置信度"]
            receipt["模型版本"] = outcome["模型版本"]
            receipt["已推理"] = True
            receipt["执行次数"] = int(receipt.get("执行次数") or 0) + 1
        if not receipt.get("预测编号"):
            receipt["预测编号"] = self._create_prediction(receipt)
        receipt["待推理原因"] = ""
        receipt["status"] = "已归因"
        receipt["pending"] = False
        return receipt, "已领取", True

    def _create_prediction(self, receipt: dict[str, Any]) -> int:
        """把模型的真实返回与模型版本登记进预测结果模块。"""
        rows = store.rows("prediction")
        new_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        rows.append({
            "id": new_id,
            "案例编号": receipt.get("案例编号"),
            "预测类别": receipt.get("预测类别"),
            "置信度": receipt.get("置信度"),
            "模型版本": receipt.get("模型版本"),
            "登记编号": f"PRED-{new_id:04d}",
            "负责人": receipt.get("负责人") or "",
            "附注": f"回执{receipt.get('登记编号')}补办领取",
            "回执编号": receipt.get("登记编号"),
            "status": "待确认",
            "pending": True,
            "abnormal": False,
        })
        return new_id
