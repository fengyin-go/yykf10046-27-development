"""案例登记领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

额外承接两个归因动作：「请求归因」签发待推理回执，「补办归因」消费回执
领取真实归因；两者都不改变案例自身状态，直接转交归因回执服务处理。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class CaseService(BaseModuleService):
    MODULE = "case"
    ENTITY = "案例"
    OPERATION_TERM = "登记案例"
    ACTION_HOLD = None
    LIST_FIELDS = ["案例描述", "收集渠道", "收件日期", "紧急程度", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["案例描述", "收集渠道", "收件日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记案例": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 归因动作由归因回执服务在它自己的事务里处理，这里不能先开案例写事务。
        if action in ("请求归因", "补办归因"):
            from app.services.attribution import AttributionService

            service = AttributionService()
            if action == "请求归因":
                return service.request_for_case(entry_id)
            return service.reissue_for_case(entry_id)
        return super().run_action(entry_id, action)
