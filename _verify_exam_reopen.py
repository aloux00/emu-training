# -*- coding: utf-8 -*-
"""离线验证「已发布考核重新编辑」：重推人数预览 + reopen 状态流转 + reopened 期间的保存/发布。

运行：python _verify_exam_reopen.py
覆盖：
  1) GET /plans/{id}/republish-info 与 publish 同口径：老师/考生去重、缺手机号计 skip、启用群列表；
  2) POST /plans/{id}/reopen：已发布 → 草稿 + reopened=True，轮转与监考原样保留；
  3) reopened 期间保存草稿/改地点/保存排程都不丢失 reopened 标记；
  4) 再次发布：状态回已发布且 reopened 清零；
  5) 老计划直接保存成草稿也按「重新编辑」处理（reopened=True）。
"""
import os
import sqlite3
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachqa_examreopen_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-examreopen-0123456789"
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
        check("管理员登录", r.status_code == 200, str(r.status_code))
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        with Session(db.engine) as s:
            t1 = models.Teacher(emp_id="R01", name="监考甲", phone="13800000001", can_proctor=True)
            t2 = models.Teacher(emp_id="R02", name="监考乙", phone="13800000002", can_proctor=True)
            t3 = models.Teacher(emp_id="R03", name="监考丙", phone="", can_proctor=True)
            s1 = models.Student(stu_id="RS01", name="考生甲", grade="三年级", phone="13900000001")
            s2 = models.Student(stu_id="RS02", name="考生乙", grade="三年级", phone="")
            s.add(t1); s.add(t2); s.add(t3); s.add(s1); s.add(s2); s.commit()
            for t in (t1, t2, t3, s1, s2):
                s.refresh(t)
            # 钉钉：主群启用 + 一个启用群 + 一个停用群；企业应用有 key/secret
            cfg = s.exec(select(models.DingTalkConfig)).first() or models.DingTalkConfig()
            cfg.webhook_url = "https://oapi.dingtalk.com/robot/send?access_token=main"
            cfg.secret = ""; cfg.keywords = "课程表"; cfg.enabled = True
            cfg.app_key = "ak"; cfg.app_secret = "as"
            s.add(cfg)
            for w in s.exec(select(models.DingTalkWebhook)).all():
                s.delete(w)
            s.add(models.DingTalkWebhook(name="教研室群", webhook_url="https://oapi.dingtalk.com/robot/send?access_token=g1",
                                         keywords="课程表", enabled=True))
            s.add(models.DingTalkWebhook(name="停用群", webhook_url="https://oapi.dingtalk.com/robot/send?access_token=g2",
                                         keywords="课程表", enabled=False))
            s.commit()
            pid = c.post("/api/exam/plans", json={"name": "重新编辑测试考核", "exam_date": "2026-12-25",
                                                   "start_time": "12:30", "tick_min": 10}, headers=H).json()["id"]
            p = s.get(models.ExamPlan, pid)
            c_a = models.ExamCandidate(plan_id=pid, student_id=s1.id, name="考生甲", group_name="三年级",
                                       stations="1", sort=1, is_out=True)
            c_b = models.ExamCandidate(plan_id=pid, student_id=s2.id, name="考生乙", group_name="三年级",
                                       stations="1", sort=2, is_out=True)
            s.add(c_a); s.add(c_b); s.commit(); s.refresh(c_a); s.refresh(c_b)
            s.add(models.ExamSlot(plan_id=pid, station_seq=1, room=0, start_min=0, end_min=10, candidate_id=c_a.id))
            s.add(models.ExamSlot(plan_id=pid, station_seq=1, room=0, start_min=10, end_min=20, candidate_id=c_b.id))
            s.add(models.ExamDuty(plan_id=pid, station_seq=1, room=-1, start_min=0, end_min=20,
                                  teacher_id=t1.id, teacher_name="监考甲",
                                  teachers="监考甲、监考乙、监考丙",
                                  teacher_ids="%d,%d,%d" % (t1.id, t2.id, t3.id)))
            s.commit()

        def get_plan():
            return c.get("/api/exam/plans/%d" % pid, headers=H).json()

        def do_publish():
            return c.post("/api/exam/plans/%d/publish" % pid, json={"notify": False}, headers=H)

        # ---- 发布 ----
        print("\n== 1. 发布与重推预览 ==")
        r = do_publish()
        check("发布（不推送）成功", r.status_code == 200, str(r.status_code) + " " + r.text[:100])
        pl = get_plan()
        check("发布后 status=published、reopened=False",
              pl["plan"]["status"] == "published" and not pl["plan"].get("reopened"), str(pl["plan"])[:120])

        r = c.get("/api/exam/plans/%d/republish-info" % pid, headers=H)
        info = r.json() if r.status_code == 200 else {}
        check("预览接口可用", r.status_code == 200, str(r.status_code))
        check("老师：去重后 3 人，其中 2 人可发、1 人缺手机号跳过",
              info.get("teachers") == {"send": 2, "skip": 1}, str(info.get("teachers")))
        check("考生：2 人，其中 1 人可发、1 人缺手机号跳过",
              info.get("students") == {"send": 1, "skip": 1}, str(info.get("students")))
        check("钉钉群只列启用的：主群 + 教研室群",
              info.get("groups") == ["主群", "教研室群"], str(info.get("groups")))
        check("钉钉企业应用就绪标记为 True", info.get("dingtalk_ready") is True)

        # ---- 重新编辑 ----
        print("\n== 2. 重新编辑（reopen） ==")
        r = c.post("/api/exam/plans/%d/reopen" % pid, json={}, headers=H)
        body = r.json() if r.status_code == 200 else {}
        check("reopen 接口成功", r.status_code == 200, str(r.status_code) + " " + r.text[:100])
        check("reopen 返回重推预览", (body.get("info") or {}).get("teachers") == {"send": 2, "skip": 1}
              or (body.get("info") or {}).get("students") == {"send": 1, "skip": 1}, str(body.get("info"))[:120])
        pl = get_plan()
        check("reopen 后回到草稿并带 reopened 标记",
              pl["plan"]["status"] == "draft" and pl["plan"].get("reopened") is True,
              str((pl["plan"]["status"], pl["plan"].get("reopened"))))
        check("reopen 不动轮转（slots 2 条）与监考（duties 1 条）",
              len(pl["slots"]) == 2 and len(pl["duties"]) == 1
              and pl["duties"][0]["teacher_name"] == "监考甲",
              "%s / %s" % (len(pl["slots"]), len(pl["duties"])))
        r2 = c.post("/api/exam/plans/%d/reopen" % pid, json={}, headers=H)
        check("草稿态再点 reopen 幂等（already=True，不报错）",
              r2.status_code == 200 and r2.json().get("already") is True)

        # ---- reopened 期间各种保存都不丢标记 ----
        print("\n== 3. 重新编辑期间保存不丢标记 ==")
        sts = pl["stations"]
        for s0 in sts:
            if s0["seq"] == 1:
                s0["location"] = "示教室301"
        r = c.put("/api/exam/plans/%d/stations" % pid, json=sts, headers=H)
        check("改地点保存成功", r.status_code == 200)
        check("改地点后仍是 reopened",
              get_plan()["plan"].get("reopened") is True and get_plan()["plan"]["status"] == "draft")

        r = c.post("/api/exam/plans/%d/save" % pid, json={
            "slots": [{"station_seq": 1, "room": 0, "start_min": 0, "end_min": 10,
                       "candidate_id": pl["candidates"][0]["id"]},
                      {"station_seq": 1, "room": 0, "start_min": 10, "end_min": 20,
                       "candidate_id": pl["candidates"][1]["id"]}],
            "duties": [{"station_seq": 1, "room": -1, "start_min": 0, "end_min": 20,
                        "teacher_id": 0, "teacher_name": "监考甲", "teachers": ["监考甲"],
                        "teacher_ids": [pl["duties"][0]["teacher_ids"].split(",")[0] and 1]}]}, headers=H)
        # 上面 teacher_ids 写法复杂，这里只关心状态标记
        check("保存排程成功", r.status_code == 200, str(r.status_code) + " " + r.text[:120])
        pl2 = get_plan()
        check("保存排程后仍是草稿 + reopened",
              pl2["plan"]["status"] == "draft" and pl2["plan"].get("reopened") is True)
        check("保存排程后 slots 已按新内容落库（2 条）", len(pl2["slots"]) == 2, str(len(pl2["slots"])))

        # ---- 再次发布清掉 reopened ----
        print("\n== 4. 重新发布 ==")
        r = do_publish()
        check("重新发布成功", r.status_code == 200, str(r.status_code))
        pl3 = get_plan()
        check("重新发布后 status=published 且 reopened 清零",
              pl3["plan"]["status"] == "published" and not pl3["plan"].get("reopened"),
              str((pl3["plan"]["status"], pl3["plan"].get("reopened"))))

        # ---- 已发布计划被直接保存成草稿：按重新编辑对待 ----
        print("\n== 5. 已发布版本直接保存成草稿 ==")
        with Session(db.engine) as s:
            p = s.get(models.ExamPlan, pid)
            cands = s.exec(select(models.ExamCandidate).where(models.ExamCandidate.plan_id == pid)).all()
            slots_payload = [{"station_seq": 1, "room": 0, "start_min": 0, "end_min": 10, "candidate_id": cands[0].id}]
        r = c.post("/api/exam/plans/%d/save" % pid, json={"slots": slots_payload, "duties": []}, headers=H)
        pl4 = get_plan()
        check("已发布版本直接保存 → status=draft 且自动带 reopened 标记",
              r.status_code == 200 and pl4["plan"]["status"] == "draft" and pl4["plan"].get("reopened") is True,
              str((pl4["plan"]["status"], pl4["plan"].get("reopened"))))

        # ---- 新考核默认 reopened=False ----
        with Session(db.engine) as s:
            p2 = s.get(models.ExamPlan, c.post("/api/exam/plans", json={"name": "全新考核", "exam_date": "2027-01-01"},
                                                headers=H).json()["id"])
            check("新建考核默认 reopened=False", not p2.reopened)

        # ---- 列缺手机号时钉钉群为空/应用未就绪的提示数据 ----
        print("\n== 6. 极端情况：无群 / 无企业应用 ==")
        with Session(db.engine) as s:
            cfg2 = s.exec(select(models.DingTalkConfig)).first()
            cfg2.enabled = False
            cfg2.app_key = ""
            s.add(cfg2)
            for w in s.exec(select(models.DingTalkWebhook)).all():
                w.enabled = False
                s.add(w)
            s.commit()
        info2 = c.get("/api/exam/plans/%d/republish-info" % pid, headers=H).json()
        check("未启用群时 groups 为空、dingtalk_ready=False",
              info2.get("groups") == [] and info2.get("dingtalk_ready") is False,
              str((info2.get("groups"), info2.get("dingtalk_ready"))))

    # ---- schema 版本确认 ----
    con = sqlite3.connect(_DB)
    ver = con.execute("PRAGMA user_version").fetchone()[0]
    cols = [r[1] for r in con.execute("PRAGMA table_info(examplan)").fetchall()]
    con.close()
    check("迁移后 user_version>=14 且 examplan 有 reopened 列", ver >= 14 and "reopened" in cols,
          "ver=%s cols=%s" % (ver, "reopened" in cols))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：", FAIL)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
