"""测试基座：独立临时库 + 每个用例前重置为示例数据。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from contextlib import closing
from pathlib import Path

# 必须在导入 app 之前指定独立数据库，store 是导入时创建的单例。
_TMP_DIR = tempfile.mkdtemp(prefix="workbench-test-")
os.environ["WORKBENCH_DB"] = str(Path(_TMP_DIR) / "test.sqlite3")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import SEED_ROWS
from app.store import store


@pytest.fixture(autouse=True)
def reset_modules():
    """每个用例前把所有模块恢复成示例数据，用例之间互不影响。"""
    with closing(store.connect()) as db, db:
        for name, rows in SEED_ROWS.items():
            db.execute(
                "INSERT OR REPLACE INTO modules VALUES (?,?)",
                (name, json.dumps(rows, ensure_ascii=False)),
            )
    yield


@pytest.fixture
def client():
    return TestClient(app)
