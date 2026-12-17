# -*- coding: utf-8 -*-
"""离线验证「技能考核发布时同时推送钉钉群」（临时库 + 打桩网络调用，绝不碰生产库与真实钉钉）。

运行：python _verify_exam_group.py
覆盖：发布时向主群 + 启用群推送 考核时间文字 + 考核轮转表图 + 监考任务表图；
      停用群不推；未启用群时给出提示；群失败记录；监考任务表 PNG 生成。
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="teachqa_examgrp_")
_DB = os.path.join(_TMP, "verify.db")
os.environ["DATABASE_URL"] = "sqlite:///" + _DB.replace("\\", "/")
os.environ["TEACH_SECRET"] = "verify-only-secret-examgrp-0123456789"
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
        import db, models, exam, api
        from sqlmodel import Session

        r = c.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
        check("管理员登录", r.status_code == 200, str(r.status_code))
        H = {"Authorization": "Bearer " + r.json()["access_token"]}

        with Session(db.engine) as s:
            t1 = models.Teacher(emp_id="G01", name="监考甲", phone="13800000001", can_proctor=True)
            t2 = models.Teacher(emp_id="G02", name="监考乙", phone="13800000002", can_proctor=True)
            s1 = models.Student(stu_id="GS01", name="考生甲", grade="三年级", phone="13900000001")
            s2 = models.Student(stu_id="GS02", name="考生乙", grade="三年级", phone="13900000002")
            s.add(t1); s.add(t2); s.add(s1); s.add(s2); s.commit()
            s.refresh(t1); s.refresh(t2); s.refresh(s1); s.refresh(s2)

            p = models.ExamPlan(name="2026年12月出科考核", exam_date="2026-12-20",
                                start_time="12:30", tick_min=10, duty_min=0, status="draft")
            s.add(p); s.commit(); s.refresh(p)
            st = models.ExamStation(plan_id=p.id, seq=1, name="病史采集", rooms=2, teachers=1,
                                    location="示教室301")
            s.add(st)
            ca = models.ExamCandidate(plan_id=p.id, student_id=s1.id, name="考生甲",
                                      group_name="三年级", stations="1", sort=1, is_out=True)
            cb = models.ExamCandidate(plan_id=p.id, student_id=s2.id, name="考生乙",
                                      group_name="三年级", stations="1", sort=2, is_out=True)
            s.add(ca); s.add(cb); s.commit(); s.refresh(ca); s.refresh(cb)
            s.add(models.ExamSlot(plan_id=p.id, station_seq=1, room=0, start_min=0, end_min=10,
                                  candidate_id=ca.id))
            s.add(models.ExamSlot(plan_id=p.id, station_seq=1, room=1, start_min=10, end_min=20,
                                  candidate_id=cb.id))
            s.add(models.ExamDuty(plan_id=p.id, station_seq=1, room=0, start_min=0, end_min=20,
                                  teacher_id=t1.id, teacher_name="监考甲",
                                  teacher_ids=str(t1.id), teachers="监考甲"))
            # 钉钉配置：主群启用 + 其他群一个启用一个停用（复用种子里的 DingTalkConfig 行）
            cfg = s.exec(__import__("sqlmodel").select(models.DingTalkConfig)).first()
            if not cfg:
                cfg = models.DingTalkConfig()
            cfg.webhook_url = "https://oapi.dingtalk.com/robot/send?access_token=main"
            cfg.secret = ""
            cfg.keywords = "课程表"
            cfg.enabled = True
            cfg.app_key = "ak_test"
            cfg.app_secret = "as_test"
            s.add(cfg)
            for w in s.exec(__import__("sqlmodel").select(models.DingTalkWebhook)).all():
                s.delete(w)
            s.add(models.DingTalkWebhook(name="教研室群",
                                         webhook_url="https://oapi.dingtalk.com/robot/send?access_token=g1",
                                         keywords="课程表", enabled=True))
            s.add(models.DingTalkWebhook(name="停用群",
                                         webhook_url="https://oapi.dingtalk.com/robot/send?access_token=g2",
                                         keywords="课程表", enabled=False))
            s.commit()
            pid = p.id
            cfg_id = cfg.id

        # ---- 打桩钉钉网络调用 ----
        calls = {"robot": [], "dm": [], "img": [], "upload": []}
        api._dt_access_token = lambda cfg: "TOKEN-XYZ"
        api._dt_userid = lambda token, mobile: "uid-" + mobile
        api._dt_send_dm = lambda cfg, token, uid, text: calls["dm"].append((uid, text)) or "ok"
        api._dt_send_image = lambda cfg, token, uid, mid: calls["img"].append((uid, mid)) or "ok"

        def fake_upload(cfg, token, data, filename, ftype="image"):
            calls["upload"].append((filename, data))
            return "MID%d" % len(calls["upload"])

        api._dt_upload_media = fake_upload
        fail_groups = set()

        def fake_robot(obj, text, buttons=None):
            name = getattr(obj, "name", "") or "主群"
            calls["robot"].append((name, text))
            if name in fail_groups:
                return "钉钉推送失败: {\"errcode\":310000}"
            return "钉钉推送成功: {\"errcode\":0}"

        api._send_robot = fake_robot

        # ---- 单元：监考任务表 PNG / 群文字 ----
        print("\n== 1. 渲染与文字 ==")
        with Session(db.engine) as s:
            duties = s.exec(__import__("sqlmodel").select(models.ExamDuty).where(
                models.ExamDuty.plan_id == pid)).all()
            stations = {x.seq: x for x in s.exec(__import__("sqlmodel").select(models.ExamStation).where(
                models.ExamStation.plan_id == pid)).all()}
            plan = s.get(models.ExamPlan, pid)
            tmap = {t.id: t for t in s.exec(__import__("sqlmodel").select(models.Teacher)).all()}
        png = exam._render_duty_png(plan, duties, stations, tmap)
        check("监考任务表 PNG 可生成", bool(png) and png[:4] == b"\x89PNG",
              "bytes=%s" % (len(png) if png else 0))
        gmsg = exam._exam_group_msg(plan, [
            type("X", (), {"candidate_id": 1, "end_min": 20, "start_min": 0})(),
            type("X", (), {"candidate_id": 2, "end_min": 20, "start_min": 10})(),
        ], stations, 1)
        check("群文字含考核名称/时间/考站",
              "2026年12月出科考核" in gmsg and "2026-12-20" in gmsg and "（周日）" in gmsg
              and "12:30–12:50" in gmsg and "病史采集" in gmsg and "示教室301" in gmsg,
              gmsg.replace("\n", " | ")[:120])
        check("群文字含人数与两张图说明",
              "考生 **2** 人" in gmsg and "监考老师 **1** 人" in gmsg and "监考老师任务表" in gmsg)

        # ---- 发布：群推送 ----
        print("\n== 2. 发布时群推送 ==")
        r = c.post("/api/exam/plans/%d/publish" % pid, json={"notify": True}, headers=H)
        rep = r.json() if r.status_code == 200 else {}
        check("发布接口成功", r.status_code == 200, str(r.status_code) + " " + str(r.text[:120]))
        check("私聊仍照旧：1 老师 + 2 考生",
              len(calls["dm"]) == 3, "dm=%d" % len(calls["dm"]))
        g = rep.get("groups") or {}
        check("群推送成功记录：主群+教研室群，停用群不推",
              sorted(g.get("sent") or []) == sorted(["主群", "教研室群"])
              and not (g.get("failed") or []),
              str(g))
        robot_names = [n for n, _ in calls["robot"]]
        check("每个群 3 条消息（文字+2图）共 6 条；停用群无消息",
              len(calls["robot"]) == 6 and "停用群" not in robot_names
              and robot_names.count("主群") == 3 and robot_names.count("教研室群") == 3,
              str(robot_names))
        main_msgs = [t for n, t in calls["robot"] if n == "主群"]
        check("第一条为考核时间文字", "考核时间" in main_msgs[0] and "考站" in main_msgs[0])
        check("轮转表图消息：含轮转表标记与钉钉媒体链接",
              any("考核轮转表" in t and "media/downloadFile?access_token=TOKEN-XYZ&media_id=" in t
                  for t in main_msgs))
        check("监考任务表图消息：含任务表标记与钉钉媒体链接",
              any("监考老师任务表" in t and "media/downloadFile?access_token=TOKEN-XYZ&media_id=" in t
                  for t in main_msgs))
        check("上传了 3 张 PNG（私聊轮转表1 + 群图2）",
              len(calls["upload"]) == 3
              and all(d[:4] == b"\x89PNG" for _, d in calls["upload"]),
              str([(f, len(d)) for f, d in calls["upload"]]))
        check("发布报告 note 含群推送成功数", "群推送：成功 2 个" in (rep.get("note") or ""),
              rep.get("note", "")[-60:])

        # ---- 某群失败 ----
        print("\n== 3. 某群推送失败记录 ==")
        calls["robot"].clear()
        fail_groups.add("教研室群")
        r = c.post("/api/exam/plans/%d/publish" % pid, json={"notify": True}, headers=H)
        rep = r.json() if r.status_code == 200 else {}
        g = rep.get("groups") or {}
        check("失败群收入 failed，成功群仍记录",
              (g.get("sent") or []) == ["主群"]
              and len(g.get("failed") or []) == 1
              and g["failed"][0]["name"] == "教研室群", str(g))
        check("note 标明失败 1 个", "失败 1 个" in (rep.get("note") or ""))
        fail_groups.clear()

        # ---- 群全部停用 ----
        print("\n== 4. 未启用任何群 ==")
        with Session(db.engine) as s:
            cfg2 = s.get(models.DingTalkConfig, cfg_id)
            cfg2.enabled = False
            for w in s.exec(__import__("sqlmodel").select(models.DingTalkWebhook)).all():
                w.enabled = False
            s.add(cfg2); s.commit()
        calls["robot"].clear()
        r = c.post("/api/exam/plans/%d/publish" % pid, json={"notify": True}, headers=H)
        rep = r.json() if r.status_code == 200 else {}
        check("未启用群时不再推送群消息", r.status_code == 200 and len(calls["robot"]) == 0)
        check("note 提示未启用群推送", "未启用群推送" in (rep.get("note") or ""),
              rep.get("note", "")[-50:])

    print("\n结果：%d 通过，%d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：", FAIL)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
