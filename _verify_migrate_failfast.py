# -*- coding: utf-8 -*-
"""验证迁移失败时 fail-fast（拒绝启动），而非静默带病运行。"""
import os, sys, tempfile
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="teachmig_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "m.db").replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-0123456789abcdef"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db

# 让 _migrate 内部的 sqlite3.connect 在获取游标时抛错，模拟迁移失败
with mock.patch("sqlite3.connect", side_effect=RuntimeError("模拟迁移故障")):
    try:
        db.init_db()
        print("  [FAIL] 迁移失败却未阻止启动")
        sys.exit(1)
    except RuntimeError as e:
        ok = "数据库迁移失败" in str(e) and "拒绝启动" in str(e)
        print(("  [PASS] " if ok else "  [FAIL] ") + "迁移失败阻止启动: " + str(e))
        sys.exit(0 if ok else 1)
