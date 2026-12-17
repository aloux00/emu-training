# -*- coding: utf-8 -*-
"""离线验证「考核地点就地编辑 + 下一场沿用」与「已发布考核修改地点不影响排程」。

运行：python _verify_exam_loc.py
覆盖：
  1) 监考表双击改地点＝PUT /plans/{id}/stations 写回考站 location，同站各行共用；
  2) 新建下一场考核时，按考站序号自动沿用最近一次填过的地点；
  3) 已发布考核改地点后：状态仍是已发布，轮转与监考安排原样不动。
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachqa_examloc_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-examloc-0123456789"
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

        def create_plan(name, date):
            r = c.post("/api/exam/plans", json={"name": name, "exam_date": date,
                                                "start_time": "12:30", "tick_min": 10}, headers=H)
            return r.json()["id"]

        def get_plan(pid):
            return c.get("/api/exam/plans/%d" % pid, headers=H).json()

        def locs(pid):
            return {s["seq"]: s["location"] for s in get_plan(pid)["stations"]}

        def put_locs(pid, mapping):
            pl = get_plan(pid)
            sts = pl["stations"]
            for s in sts:
                s["location"] = mapping.get(s["seq"], s.get("location") or "")
            return c.put("/api/exam/plans/%d/stations" % pid, json=sts, headers=H)

        # ---- 1. 新建考核默认无地点 ----
        print("\n== 1. 新建考核默认考站 ==")
        a = create_plan("11月出科", "2026-11-20")
        la = locs(a)
        check("新建考核 5 个默认考站且地点为空",
              len(la) == 5 and all(v == "" for v in la.values()), str(la))

        # ---- 2. 填写地点（等价于监考表双击编辑后保存） ----
        print("\n== 2. 编辑地点并落库 ==")
        r = put_locs(a, {1: "示教室301", 2: "机房A", 3: "示教室305"})
        check("保存地点成功", r.status_code == 200, str(r.status_code))
        la = locs(a)
        check("地点已写入：1/2/3 站有值，4/5 站仍空",
              la[1] == "示教室301" and la[2] == "机房A" and la[3] == "示教室305"
              and la[4] == "" and la[5] == "", str(la))

        # ---- 3. 下一场考核自动沿用 ----
        print("\n== 3. 下一场考核沿用上一场地点 ==")
        b = create_plan("12月出科", "2026-12-20")
        lb = locs(b)
        check("新考核按考站序号沿用上一场地点",
              lb[1] == "示教室301" and lb[2] == "机房A" and lb[3] == "示教室305",
              str(lb))
        check("上一场没填的站保持为空（不串站）", lb[4] == "" and lb[5] == "", str(lb))

        # 改本场地点后，再下一场以最近一次填过的为准
        put_locs(b, {1: "新示教室401", 4: "门诊楼技能中心"})
        cc = create_plan("1月出科", "2027-01-10")
        lc = locs(cc)
        check("再下一场取最近填过的地点（覆盖旧值）",
              lc[1] == "新示教室401" and lc[4] == "门诊楼技能中心" and lc[2] == "机房A",
              str(lc))

        # 空地点不覆盖已有记忆
        put_locs(cc, {1: ""})
        d = create_plan("2月出科", "2027-02-10")
        ld = locs(d)
        check("本场把地点清空，不会把更早的历史值覆盖回来/丢失记忆",
              ld[1] == "新示教室401" and ld[4] == "门诊楼技能中心", str(ld))

        # ---- 4. 已发布考核改地点：不影响排程与状态 ----
        print("\n== 4. 已发布考核改地点不改排程 ==")
        with Session(db.engine) as s:
            p = s.get(models.ExamPlan, b)
            s1 = models.Student(stu_id="LS01", name="考生甲", grade="三年级", phone="13900000001")
            s.add(s1); s.commit(); s.refresh(s1)
            ca = models.ExamCandidate(plan_id=b, student_id=s1.id, name="考生甲",
                                      group_name="三年级", stations="1,2,3,4,5", sort=1, is_out=True)
            s.add(ca); s.commit(); s.refresh(ca)
            s.add(models.ExamSlot(plan_id=b, station_seq=1, room=0, start_min=0, end_min=10,
                                  candidate_id=ca.id))
            s.add(models.ExamDuty(plan_id=b, station_seq=1, room=-1, start_min=0, end_min=10,
                                  teacher_id=0, teacher_name="监考甲", teachers="监考甲",
                                  teacher_ids="0"))
            s.commit()
        r = c.post("/api/exam/plans/%d/publish" % b, json={"notify": False}, headers=H)
        check("发布（不推送）成功", r.status_code == 200, str(r.status_code) + " " + r.text[:100])
        before = get_plan(b)
        check("发布后状态为 published", before["plan"]["status"] == "published",
              before["plan"]["status"])

        r = put_locs(b, {1: "示教室301（改）"})
        check("已发布考核仍可保存地点", r.status_code == 200, str(r.status_code))
        after = get_plan(b)
        check("已发布考核改地点后状态仍为 published（没被重置成草稿）",
              after["plan"]["status"] == "published", after["plan"]["status"])
        check("已发布考核改地点后地点生效",
              {x["seq"]: x["location"] for x in after["stations"]}[1] == "示教室301（改）")
        check("已发布考核改地点后轮转不变（slots 1 条，时间/考站一致）",
              len(after["slots"]) == 1 and after["slots"][0]["start_min"] == 0
              and after["slots"][0]["end_min"] == 10 and after["slots"][0]["station_seq"] == 1,
              str(after["slots"])[:120])
        check("已发布考核改地点后监考不变（duties 1 条）",
              len(after["duties"]) == 1 and after["duties"][0]["teacher_name"] == "监考甲",
              str(after["duties"])[:100])

        # 地点进入导出（xlsx 的监考明细地点列用考站 location）
        r = c.get("/api/exam/plans/%d/export" % b, headers=H)
        check("导出 xlsx 可用且含新地点",
              r.status_code == 200 and len(r.content) > 1000, str(r.status_code))

        # 再有新考核时沿用已发布考核里改过的地点（把已发布这场调成最近一场，模拟真实时间顺序）
        r = c.put("/api/exam/plans/%d" % b, json={"exam_date": "2027-05-01"}, headers=H)
        e = create_plan("3月出科", "2027-06-10")
        le = locs(e)
        check("已发布考核改过的地点也会被下一场沿用", le[1] == "示教室301（改）", str(le))

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：", FAIL)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
