"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import inferencer, resource

# 推理器是固定路径，必须排在资源路由的 /api/{module} 之前。
ROUTERS = [inferencer, resource]
