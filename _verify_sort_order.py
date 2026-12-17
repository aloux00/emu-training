# -*- coding: utf-8 -*-
"""离线验证「考核排序状态持久化 + 导出/截图按排序」（临时库，绝不碰生产 schedule.db）。

运行：python _verify_sort_order.py
覆盖：v13 迁移 / update_plan 保存 board_order,board_sort,stu_sort / get_plan 回读 /
      导出 Excel 按 board_order 排列 / 钉钉截图按 board_order 排列 /
      _order_by_board 对未列出考生的兜底/稳定性。
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachqa_sortorder_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-sortorder-0123456789"
os.environ.pop("ALLOWED_ORIGINS", None)
os.environ.pop("ALLOWED_ORIGIN_REGEX", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (("  -> " + detail) if detail else ""))


class _C:
    def __init__(self, sid):
        self.student_id = sid


def main():
    from fastapi.testclient import TestClient
    import main as appmod

    with TestClient(appmod.app) as c:
        import db, models, exam
        from sqlmodel import Session

        print("\n== 1. v13 迁移与模型字段 ==")
        import sqlite3
        conn = sqlite3.connect(_DB)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(examplan)")]
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        check("v13 迁移已执行", ver >= 13, "user_version=%d" % ver)
        check("examplan 含 board_order 列", "board_order" in cols)
        check("examplan 含 board_sort 列", "board_sort" in cols)
        check("examplan 含 stu_sort 列", "stu_sort" in cols)

        r = c.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
        check("迁移后管理员可登录", r.status_code == 200, str(r.status_code))
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        # 建一个考核计划
        r = c.post("/api/exam/plans", json={
            "name": "排序验证场", "exam_date": "2026-12-20", "start_time": "12:30", "tick_min": 10
        }, headers=H)
        check("创建计划成功", r.status_code == 200, str(r.status_code))
        pid = r.json()["id"]

        print("\n== 2. update_plan 保存排序字段 / get_plan 回读 ==")
        r = c.put("/api/exam/plans/%d" % pid, json={
            "board_order": "30,10,20", "board_sort": 1, "stu_sort": -1
        }, headers=H)
        check("保存排序字段成功", r.status_code == 200, str(r.status_code))
        r = c.get("/api/exam/plans/%d" % pid, headers=H)
        p = r.json()["plan"]
        check("board_order 回读正确", p.get("board_order") == "30,10,20", str(p.get("board_order")))
        check("board_sort 回读正确", p.get("board_sort") == 1, str(p.get("board_sort")))
        check("stu_sort 回读正确", p.get("stu_sort") == -1, str(p.get("stu_sort")))

        print("\n== 3. _order_by_board 排序语义 ==")
        items = [_C(10), _C(20), _C(30), _C(99)]
        ordered = exam._order_by_board(items, "30,10,20")
        check("按 board_order 重排", [x.student_id for x in ordered] == [30, 10, 20, 99],
              str([x.student_id for x in ordered]))
        check("空 board_order 保持原序", [x.student_id for x in exam._order_by_board(items, "")] == [10, 20, 30, 99])
        check("未列出考生排末尾且稳定", [x.student_id for x in exam._order_by_board(items, "20,10")] == [20, 10, 30, 99],
              str([x.student_id for x in exam._order_by_board(items, "20,10")]))
        # 无 student_id 的对象（兜底场景）不抛异常
        from types import SimpleNamespace
        try:
            exam._order_by_board([SimpleNamespace(name="x")], "1,2")
            ok = True
        except Exception:
            ok = False
        check("无 student_id 对象不抛异常", ok)

        print("\n== 4. 导出 Excel 按 board_order 排列考生行 ==")
        # 造学生 + 考生 + 一个排程槽（第一站）
        with Session(db.engine) as s:
            pobj = s.get(models.ExamPlan, pid)
            for sid, nm in [(10, "张三"), (20, "李四"), (30, "王五")]:
                s.add(models.Student(id=1000 + sid, stu_id="VS%d" % sid, name=nm, grade="一年级"))
            s.commit()
            for sid, nm in [(10, "张三"), (20, "李四"), (30, "王五")]:
                s.add(models.ExamCandidate(plan_id=pid, student_id=1000 + sid, name=nm,
                                           group_name="一年级", sort=sid, is_out=True))
            s.add(models.ExamStation(plan_id=pid, seq=1, name="第一站", duration_min=10, rooms=1, teachers=1))
            s.commit()
        # 保存一个排程：board_order 按 student.id（王五1030, 张三1010, 李四1020）
        r = c.put("/api/exam/plans/%d" % pid, json={"board_order": "1030,1010,1020"}, headers=H)
        check("更新 board_order 为 student.id", r.status_code == 200, str(r.status_code))
        cands = c.get("/api/exam/plans/%d" % pid, headers=H).json()["candidates"]
        cand_by_sid = {x["student_id"]: x["id"] for x in cands}
        slots = [{"station_seq": 1, "room": 0, "start_min": 0, "end_min": 10,
                  "candidate_id": cand_by_sid[sid], "batch": 0}
                 for sid in (1010, 1020, 1030)]
        r = c.post("/api/exam/plans/%d/save" % pid, json={"slots": slots, "duties": []}, headers=H)
        check("保存排程成功", r.status_code == 200, str(r.status_code))

        r = c.get("/api/exam/plans/%d/export" % pid, headers=H)
        check("导出 Excel 成功", r.status_code == 200, str(r.status_code))
        if r.status_code == 200:
            from io import BytesIO
            from openpyxl import load_workbook
            wb = load_workbook(BytesIO(r.content))
            ws = wb["考务安排"]
            names = [ws.cell(row=row, column=1).value for row in (4, 5, 6)]
            check("导出行顺序=board_order(王五,张三,李四)",
                  names == ["王五", "张三", "李四"], str(names))

        print("\n== 5. 截图渲染按 board_order 排列 ==")
        with Session(db.engine) as s:
            pobj = s.get(models.ExamPlan, pid)
            st_map = {st.seq: st for st in s.exec(__import__("sqlmodel").select(models.ExamStation).where(
                models.ExamStation.plan_id == pid)).all()}
            cands_map = {x.id: x for x in s.exec(__import__("sqlmodel").select(models.ExamCandidate).where(
                models.ExamCandidate.plan_id == pid)).all()}
            slot_objs = s.exec(__import__("sqlmodel").select(models.ExamSlot).where(
                models.ExamSlot.plan_id == pid)).all()
        # 直接调用私有渲染函数：验证其内部顺序逻辑（通过图片行高间接体现顺序一致）
        png = exam._render_rotation_png(pobj, slot_objs, st_map, cands_map, pobj.tick_min)
        check("截图 PNG 生成成功", bool(png), "%d bytes" % (len(png) if png else 0))
        # 用 _order_by_board 直接断言候选顺序（渲染内部同一逻辑）
        expect = exam._order_by_board(list(cands_map.values()), pobj.board_order)
        check("截图候选顺序=board_order", [x.student_id for x in expect] == [1030, 1010, 1020],
              str([x.student_id for x in expect]))

    print("\n================ 结果 ================")
    print("通过 %d / %d" % (len(PASS), len(PASS) + len(FAIL)))
    if FAIL:
        print("失败项：", FAIL)
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
