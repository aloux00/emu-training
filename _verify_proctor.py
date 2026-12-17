# -*- coding: utf-8 -*-
"""离线验证「可监考」字段（临时库，绝不碰生产 schedule.db）。

运行：python _verify_proctor.py
覆盖：v12 迁移 / 教师列表字段 / 考官名单过滤 / 派单池过滤 /
      批量切换 / Excel 模板与导入（含旧 10 列模板兼容）。
"""
import os
import sys
import tempfile
from io import BytesIO

_TMP = tempfile.mkdtemp(prefix="teachqa_proctor_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-proctor-0123456789"
os.environ.pop("ALLOWED_ORIGINS", None)
os.environ.pop("ALLOWED_ORIGIN_REGEX", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (("  -> " + detail) if detail else ""))


def main():
    from fastapi.testclient import TestClient
    import main as appmod

    with TestClient(appmod.app) as c:
        import db, models, exam
        from sqlmodel import Session

        print("\n== 1. 迁移与默认值 ==")
        import sqlite3
        conn = sqlite3.connect(_DB)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(teacher)")]
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        check("v12 迁移已执行", ver >= 12, "user_version=%d" % ver)
        check("teacher 表包含 can_proctor 列", "can_proctor" in cols)

        r = c.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
        check("管理员可登录（迁移后 schema 正常）", r.status_code == 200, str(r.status_code))
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        with Session(db.engine) as s:
            # 示例数据统一取消可监考，避免干扰名单断言
            for t in s.exec(__import__("sqlmodel").select(models.Teacher)).all():
                t.can_proctor = False
            s.add(models.Teacher(emp_id="P01", name="可监考老师", can_proctor=True))
            s.add(models.Teacher(emp_id="P02", name="不可监考老师", can_proctor=False))
            s.add(models.Teacher(emp_id="P03", name="停用老师", can_proctor=True, enabled=False))
            s.commit()

        r = c.get("/api/teachers", headers=H)
        ts = {t["emp_id"]: t for t in r.json()}
        check("教师列表返回 can_proctor 字段", all("can_proctor" in t for t in ts.values()))
        check("新字段默认值正确", ts["P01"]["can_proctor"] is True and ts["P02"]["can_proctor"] is False)

        print("\n== 2. 技能考核名单与派单池 ==")
        r = c.get("/api/exam/teacher-load?plan_id=0", headers=H)
        names = [t["name"] for t in r.json()["teachers"]]
        check("考官名单只含可监考且启用的老师", names == ["可监考老师"], str(names))

        with Session(db.engine) as s:
            pool = [t["name"] for t in exam._teacher_pool(s, None)]
        check("自动派单池同步过滤", pool == ["可监考老师"], str(pool))

        print("\n== 3. 批量切换 ==")
        ids = [ts["P02"]["id"]]
        r = c.post("/api/teachers/batch-proctor", json={"ids": ids, "can_proctor": True}, headers=H)
        check("批量设为可监考成功", r.status_code == 200 and r.json()["count"] == 1, str(r.json()))
        r = c.get("/api/exam/teacher-load?plan_id=0", headers=H)
        names = sorted(t["name"] for t in r.json()["teachers"])
        check("切换后考官名单立即生效", names == ["不可监考老师", "可监考老师"], str(names))
        r = c.post("/api/teachers/batch-proctor", json={"ids": [ts["P01"]["id"]], "can_proctor": False}, headers=H)
        check("批量取消可监考成功", r.status_code == 200, str(r.status_code))
        r = c.get("/api/exam/teacher-load?plan_id=0", headers=H)
        names = [t["name"] for t in r.json()["teachers"]]
        check("取消后该老师不再出现", names == ["不可监考老师"], str(names))
        r = c.post("/api/teachers/batch-proctor", json={"ids": [], "can_proctor": True}, headers=H)
        check("空选择被拒绝", r.status_code == 400, str(r.status_code))

        print("\n== 4. Excel 模板 / 导出 / 导入 ==")
        from openpyxl import Workbook, load_workbook
        r = c.get("/api/teachers/template", headers=H)
        wb = load_workbook(BytesIO(r.content))
        check("模板新增第 11 列「可监考」", wb.active.cell(row=1, column=11).value == "可监考",
              str(wb.active.cell(row=1, column=11).value))
        r = c.get("/api/teachers/export", headers=H)
        wb = load_workbook(BytesIO(r.content))
        vals = [wb.active.cell(row=2, column=c).value for c in range(1, 12)]
        check("导出带可监考列", vals[10] in ("是", "否"), str(vals))

        def upload(rows, cols):
            w = Workbook()
            ws = w.active
            for i, h in enumerate(cols, 1):
                ws.cell(row=1, column=i, value=h)
            for ri, row in enumerate(rows, 2):
                for ci, v in enumerate(row, 1):
                    ws.cell(row=ri, column=ci, value=v)
            bio = BytesIO()
            w.save(bio)
            return c.post("/api/teachers/import", headers=H,
                          files={"file": ("t.xlsx", bio.getvalue(),
                                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})

        cols11 = ["工号", "姓名", "别名", "可讲课", "可主阅", "可评审", "可指导", "请假日期", "手机号", "启用", "可监考"]
        r = upload([["P88", "新模板老师", "", "是", "是", "是", "是", "", "", "是", "否"]], cols11)
        check("新模板导入成功", r.status_code == 200 and r.json()["created"] == 1, str(r.json()))
        r = c.get("/api/teachers", headers=H)
        t88 = next(t for t in r.json() if t["emp_id"] == "P88")
        check("导入的第 11 列写入 can_proctor=False", t88["can_proctor"] is False)

        r = upload([["P87", "旧模板老师"]], cols11[:10])
        check("旧 10 列模板仍可导入", r.status_code == 200 and r.json()["created"] == 1, str(r.json()))
        r = c.get("/api/teachers", headers=H)
        t87 = next(t for t in r.json() if t["emp_id"] == "P87")
        check("旧模板新增老师默认可监考", t87["can_proctor"] is True)

        print("\n== 5. 结果 ==")
        print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
        if FAIL:
            print("失败项：" + "、".join(FAIL))
            sys.exit(1)


if __name__ == "__main__":
    main()
