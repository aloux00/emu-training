# -*- coding: utf-8 -*-
"""离线验证课表编辑增强：改课型 / 改节次日期 / 拖动交换接口（临时库，绝不碰生产 schedule.db）。

运行：python _verify_edit_drag.py
覆盖：
  - PUT /schedule/{id} 接受 class_type_name/class_type_id/slot/week_index
  - 改小讲课老师联动主阅（模拟前端提交 main_reader_id）后快照刷新
  - POST /schedule/swap 两节对调（日期/节次/周次整体互换）
  - swap 拒绝跨月、拒绝同一节、拒绝不存在
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachdrag_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-0123456789abcdef"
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
        import db, models
        from sqlmodel import Session, select

        r = c.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        # 造基础数据：课型、老师、学生
        with Session(db.engine) as s:
            for name in ("小讲课", "病例讨论", "教学阅片", "研究生汇报"):
                if not s.exec(select(models.ClassType).where(models.ClassType.name == name)).first():
                    s.add(models.ClassType(name=name))
            t1 = models.Teacher(emp_id="TD1", name="甲老师")
            t2 = models.Teacher(emp_id="TD2", name="乙老师")
            s.add(t1); s.add(t2)
            st = models.Student(stu_id="SD1", name="学生甲")
            s.add(st)
            s.commit()
            tids = [x.id for x in s.exec(select(models.Teacher).where(models.Teacher.emp_id.in_(["TD1","TD2"]))).all()]
            stid = s.exec(select(models.Student).where(models.Student.stu_id == "SD1")).first().id
            ctmap = {x.name: x.id for x in s.exec(select(models.ClassType)).all()}

        def mksession(date, slot, ctype, tid, mid, wk=1, month=1):
            with Session(db.engine) as s:
                x = models.ClassSession(year=2027, month=month, date=date, slot=slot,
                                        week_index=wk, class_type_id=ctmap[ctype], class_type_name=ctype,
                                        teacher_id=tid, main_reader_id=mid, status="draft")
                s.add(x); s.commit(); s.refresh(x); return x.id

        print("\n== 1. PUT 改课型/节次/周次 ==")
        sid = mksession("2027-01-05", 1, "小讲课", tids[0], tids[0], wk=1)
        r = c.put(f"/api/schedule/{sid}", json={
            "class_type_name": "病例讨论", "class_type_id": ctmap["病例讨论"],
            "main_reader_id": stid, "slot": 2, "week_index": 3,
            "teacher_id": tids[1], "reviewer_id": tids[0]
        }, headers=H)
        check("改课型/节次/周次返回200", r.status_code == 200, str(r.status_code))
        d = r.json()
        check("课型已改病例讨论", d.get("class_type_name") == "病例讨论")
        check("节次已改2", d.get("slot") == 2)
        check("周次已改3", d.get("week_index") == 3)
        check("主阅已改学生id", d.get("main_reader_id") == stid)
        check("主阅快照刷新为学生名", d.get("main_reader_name") == "学生甲", str(d.get("main_reader_name")))
        check("评审快照刷新为老师名", d.get("reviewer_name") == "甲老师", str(d.get("reviewer_name")))

        print("\n== 2. 小讲课改老师联动主阅（前端提交 main_reader_id）==")
        sid2 = mksession("2027-01-06", 1, "小讲课", tids[0], tids[0], wk=1)
        # 模拟前端 setTeacherId：改老师为 tids[1]，同时把 main_reader_id 设为新老师
        r = c.put(f"/api/schedule/{sid2}", json={
            "teacher_id": tids[1], "main_reader_id": tids[1]
        }, headers=H)
        d = r.json()
        check("联动后主阅=新老师id", d.get("main_reader_id") == tids[1])
        check("联动后主阅快照=新老师名", d.get("main_reader_name") == "乙老师", str(d.get("main_reader_name")))

        print("\n== 3. POST swap 两节对调 ==")
        a = mksession("2027-01-10", 1, "小讲课", tids[0], tids[0], wk=2)
        b = mksession("2027-02-15", 2, "教学阅片", tids[1], stid, wk=5, month=2)
        r = c.post("/api/schedule/swap", json={"a": a, "b": b}, headers=H)
        check("跨月交换被拒绝(400)", r.status_code == 400, str(r.status_code))

        b2 = mksession("2027-01-20", 2, "教学阅片", tids[1], stid, wk=4)
        with Session(db.engine) as s:
            a_before = s.get(models.ClassSession, a)
            b_before = s.get(models.ClassSession, b2)
            a_pos = (a_before.date, a_before.slot, a_before.week_index)
            b_pos = (b_before.date, b_before.slot, b_before.week_index)
        r = c.post("/api/schedule/swap", json={"a": a, "b": b2}, headers=H)
        check("同月两节交换返回200", r.status_code == 200, str(r.status_code))
        with Session(db.engine) as s:
            a_after = s.get(models.ClassSession, a)
            b_after = s.get(models.ClassSession, b2)
            a_new = (a_after.date, a_after.slot, a_after.week_index)
            b_new = (b_after.date, b_after.slot, b_after.week_index)
        check("A节位置变为原B节", a_new == b_pos, f"{a_new} vs {b_pos}")
        check("B节位置变为原A节", b_new == a_pos, f"{b_new} vs {a_pos}")

        print("\n== 4. swap 边界校验 ==")
        check("同一节交换被拒(400)", c.post("/api/schedule/swap", json={"a": a, "b": a}, headers=H).status_code == 400)
        check("不存在课次交换被拒(404)", c.post("/api/schedule/swap", json={"a": 999999, "b": b2}, headers=H).status_code == 404)
        check("未登录改课型被拒(401)", c.put(f"/api/schedule/{sid}", json={"class_type_name":"小讲课"}).status_code == 401)

        print("\n== 汇总 ==")
        print(f"PASS={len(PASS)}  FAIL={len(FAIL)}")
        if FAIL:
            print("失败项：", "、".join(FAIL))
            sys.exit(1)


if __name__ == "__main__":
    main()
