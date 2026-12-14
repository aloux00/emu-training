# -*- coding: utf-8 -*-
"""离线验证历史课表只读锁（临时库，绝不碰生产 schedule.db）。

运行：python _verify_history_lock.py
覆盖：基准月(EDITABLE_FROM) / 历史月各写接口拒绝 / 当前未来月可写 /
      ALLOW_HISTORY_EDIT 解锁 / 按 sid 接口按课程年月判断 / 教师填报历史跳过。
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachhist_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-0123456789abcdef"
os.environ["EDITABLE_FROM"] = "2026-12"      # 基准月：早于 2026-12 即历史
os.environ.pop("ALLOW_HISTORY_EDIT", None)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (("  -> " + detail) if detail else ""))


def main():
    from fastapi.testclient import TestClient
    import main as appmod
    import db
    import models as M
    from sqlmodel import Session, select

    with TestClient(appmod.app) as c:
        r = c.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        with Session(db.engine) as s:
            t = M.Teacher(emp_id="TH1", name="历史老师")
            s.add(t); s.commit(); s.refresh(t)
            tid = t.id
            ct = s.exec(select(M.ClassType)).first()
            ct_id = ct.id if ct else 1

        def mksession(y, m, d, slot, tid_=0):
            with Session(db.engine) as s:
                x = M.ClassSession(year=y, month=m, date=d, slot=slot, class_type_id=ct_id,
                                   class_type_name="小讲课", teacher_id=tid_, status="draft")
                s.add(x); s.commit(); s.refresh(x); return x.id

        print("\n== 1. 基准月配置 ==")
        from api import is_history_month
        check("2026-11 判为历史", is_history_month(2026, 11) is True)
        check("2026-12 判为可编辑", is_history_month(2026, 12) is False)
        check("2027-01 判为可编辑(未来)", is_history_month(2027, 1) is False)
        check("2026-10 判为历史", is_history_month(2026, 10) is True)

        print("\n== 2. 按年月接口：历史月写操作被拒 ==")
        hist = mksession(2026, 11, "2026-11-03", 1, tid)   # 历史课
        check("生成历史月被拒(403)", c.post("/api/schedule/generate", json={"year":2026,"month":11}, headers=H).status_code == 403)
        check("发布历史月被拒(403)", c.post("/api/schedule/publish", json={"year":2026,"month":11}, headers=H).status_code == 403)
        check("删除历史整月被拒(403)", c.delete("/api/schedule?year=2026&month=11", headers=H).status_code == 403)
        check("反馈写历史月被拒(403)", c.put("/api/feedback", json={"year":2026,"month":11,"items":[]}, headers=H).status_code == 403)

        print("\n== 3. 按 sid 接口：按课程年月判断 ==")
        # 注意：generate 会删旧行重建，所以当前/未来月的课要在 generate 之后再新建
        cur = mksession(2026, 12, "2026-12-01", 1, tid)    # 当前月课
        fut = mksession(2027, 1, "2027-01-05", 1, tid)     # 未来月课
        check("改历史课被拒(403)", c.put(f"/api/schedule/{hist}", json={"teacher_id":tid}, headers=H).status_code == 403)
        check("删历史课被拒(403)", c.delete(f"/api/schedule/{hist}", headers=H).status_code == 403)
        check("改当前月课成功(200)", c.put(f"/api/schedule/{cur}", json={"teacher_id":tid}, headers=H).status_code == 200)
        check("改未来月课成功(200)", c.put(f"/api/schedule/{fut}", json={"topic":"未来课题目"}, headers=H).status_code == 200)
        # swap：两节历史课
        hist2 = mksession(2026, 11, "2026-11-10", 2, tid)
        check("历史课拖动交换被拒(403)", c.post("/api/schedule/swap", json={"a":hist,"b":hist2}, headers=H).status_code == 403)
        cur2 = mksession(2026, 12, "2026-12-08", 2, tid)
        check("当前月课拖动交换成功(200)", c.post("/api/schedule/swap", json={"a":cur,"b":cur2}, headers=H).status_code == 200)

        # 单独验证：当前月/未来月的 generate/publish 不被历史锁拦（放最后，避免副作用破坏上面的 sid）
        check("生成当前月未被历史锁拦(非403)",
              c.post("/api/schedule/generate", json={"year":2026,"month":12}, headers=H).status_code != 403)
        check("发布未来月未被历史锁拦(非403)",
              c.post("/api/schedule/publish", json={"year":2027,"month":1}, headers=H).status_code != 403)

        print("\n== 4. 保存/刷新快照接口（修复坏快照，历史月也允许）==")
        # 人为制造一条坏快照：把小讲课主阅快照写成错误名字
        with Session(db.engine) as s:
            x = s.get(M.ClassSession, hist)
            x.main_reader_name = "错误名字"
            s.add(x); s.commit()
        r = c.post("/api/schedule/refresh-snapshots", json={"year":2026,"month":11}, headers=H)
        check("历史月刷新快照成功(200)", r.status_code == 200, str(r.status_code))
        check("刷新快照修正了坏快照(fixed>=1)", (r.json().get("fixed") or 0) >= 1, str(r.json()))
        with Session(db.engine) as s:
            check("坏快照已被修正", s.get(M.ClassSession, hist).main_reader_name != "错误名字")

        print("\n== 5. 教师填报历史课题目被跳过 ==")
        with Session(db.engine) as s:
            t = s.get(M.Teacher, tid)
            t.invite_token = "hist_token"; t.invite_token_at = 0
            s.add(t); s.commit()
        # 用历史课 + 另一节历史课（避免刚被 generate 删的当前月 id）
        cur_for_fill = mksession(2026, 12, "2026-12-15", 1, tid)
        r = c.post("/api/my-course", json={"token":"hist_token","items":[{"id":hist,"topic":"偷偷改历史"},{"id":cur_for_fill,"topic":"当前题目"}]})
        d = r.json()
        check("填报接口返回成功", r.status_code == 200, str(r.status_code))
        check("历史课题目被跳过(saved不含)", d.get("saved") == 1 and d.get("skipped_history") == 1, str(d))
        with Session(db.engine) as s:
            check("历史课题目未被写入", s.get(M.ClassSession, hist).topic != "偷偷改历史")

        print("\n== 6. ALLOW_HISTORY_EDIT=1 解锁 ==")
        os.environ["ALLOW_HISTORY_EDIT"] = "1"
        check("解锁后历史月判为可编辑", is_history_month(2026, 11) is False)
        check("解锁后改历史课成功(200)", c.put(f"/api/schedule/{hist}", json={"teacher_id":tid}, headers=H).status_code == 200)
        os.environ.pop("ALLOW_HISTORY_EDIT")

        print("\n== 7. 无 EDITABLE_FROM 时用系统当前月 ==")
        os.environ.pop("EDITABLE_FROM")
        import importlib
        import api as api_mod
        importlib.reload(api_mod)
        from datetime import datetime
        now = datetime.now()
        check("无配置时当前月可编辑", api_mod.is_history_month(now.year, now.month) is False)
        check("无配置时上个月为历史", api_mod.is_history_month(now.year, now.month-1 if now.month>1 else 12) is True)

        print("\n== 汇总 ==")
        print(f"PASS={len(PASS)}  FAIL={len(FAIL)}")
        if FAIL:
            print("失败项：", "、".join(FAIL)); sys.exit(1)


if __name__ == "__main__":
    main()
