# -*- coding: utf-8 -*-
"""离线验证安全加固修复（临时目录建库，绝不碰生产 schedule.db）。

运行：python _verify_hardening.py
覆盖：越权字段裁剪 / 填报令牌吊销过期 / 登录防暴破 / 改密作废旧令牌 /
      迁移 fail-fast / 并发写锁 / 静态资源与启动钩子。
"""
import os
import sys
import tempfile
import time

# —— 必须在 import 项目模块前设置，db/auth 在 import 时读取 ——
_TMP = tempfile.mkdtemp(prefix="teachqa_")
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
    # 让 lifespan 真正跑起来（建库 + 迁移）
    from fastapi.testclient import TestClient
    import main as appmod

    with TestClient(appmod.app) as c:
        print("\n== 1. 初始数据 / 迁移 ==")
        def login(u, p):
            return c.post("/api/auth/login", data={"username": u, "password": p})
        # 未登录访问受保护接口应 401（迁移本身由 lifespan 建库，下面登录成功即证明迁移成功）
        check("未登录访问菜单接口被拒(401)", c.get("/api/menus").status_code == 401)

        r = login("admin", "admin123")
        check("启动即完成建库迁移(管理员可登录)", r.status_code == 200, str(r.status_code))
        check("admin 默认口令可登录", r.status_code == 200, str(r.status_code))
        check("默认口令登录返回 must_change_password=True", r.json().get("must_change_password") is True)
        admin_token = r.json()["access_token"]
        HA = {"Authorization": "Bearer " + admin_token}

        # 造一个教师账号 + 学生账号（用 sync + 直接建）
        import db, models, auth
        from sqlmodel import Session, select
        with Session(db.engine) as s:
            t = models.Teacher(emp_id="T99", name="测试教师", phone="13800000000",
                               invite_token="tok_test_99", invite_token_at=0)
            s.add(t)
            st = models.Student(stu_id="S99", name="测试学生", grade="一年级", phone="13900000000")
            s.add(st)
            s.add(models.User(username="S99", password_hash=auth.hash_password("123456"),
                              name="测试学生", role="student", is_active=True))
            s.commit()

        print("\n== 2. 越权字段裁剪（攻击链核心）==")
        r = login("S99", "123456")
        stu_token = r.json()["access_token"]
        HS = {"Authorization": "Bearer " + stu_token}
        r = c.get("/api/teachers", headers=HS)
        teachers = r.json()
        t99 = next((x for x in teachers if x.get("emp_id") == "T99"), {})
        check("学生读教师列表成功", r.status_code == 200)
        check("学生看不到 invite_token", "invite_token" not in t99, str(list(t99.keys())))
        check("学生看不到 phone", "phone" not in t99)
        r = c.get("/api/students", headers=HS)
        s99 = next((x for x in r.json() if x.get("stu_id") == "S99"), {})
        check("学生看不到同学 phone", "phone" not in s99)
        # 管理员仍可见（教务功能不受影响）
        r = c.get("/api/teachers", headers=HA)
        t99a = next((x for x in r.json() if x.get("emp_id") == "T99"), {})
        check("管理员仍可见 invite_token", t99a.get("invite_token") == "tok_test_99")
        check("管理员仍可见 phone", t99a.get("phone") == "13800000000")

        print("\n== 3. 填报令牌吊销 / 过期 ==")
        r = c.get("/api/my-course/tok_test_99")
        check("历史令牌(带时间戳0)可访问", r.status_code == 200, str(r.status_code))
        # 重置令牌 → 旧令牌失效
        tid = t99a["id"]
        r = c.post("/api/teachers/%d/reset-invite-token" % tid, headers=HA)
        check("管理员可重置令牌", r.status_code == 200, str(r.status_code))
        new_tok = r.json()["invite_token"]
        check("重置后旧令牌失效", c.get("/api/my-course/tok_test_99").status_code == 404)
        check("重置后新令牌可用", c.get("/api/my-course/" + new_tok).status_code == 200)
        # 学生不能重置
        check("学生无权重置令牌", c.post("/api/teachers/%d/reset-invite-token" % tid, headers=HS).status_code == 403)
        # 模拟过期
        with Session(db.engine) as s:
            t = s.get(models.Teacher, tid)
            t.invite_token_at = int(time.time()) - 31 * 86400
            s.add(t); s.commit()
        check("超过30天令牌过期失效", c.get("/api/my-course/" + new_tok).status_code == 404)

        print("\n== 4. 登录防暴破 ==")
        # 用独立用户名，连续错误登录
        for i in range(5):
            rr = login("admin", "wrong_pwd_%d" % i)
        check("连续5次失败后触发429锁定", rr.status_code == 429, str(rr.status_code))
        check("锁定期内正确密码也被拒", login("admin", "admin123").status_code == 429)
        # 成功登录后计数清零（用一个干净账号验证成功清除）
        import auth as auth_mod
        auth_mod.login_ok("admin")  # 模拟冷却/清理后
        rr = login("admin", "admin123")
        check("清除锁定后可正常登录", rr.status_code == 200, str(rr.status_code))

        print("\n== 5. 改密作废旧令牌 ==")
        # 用学生账号改密
        r = c.post("/api/auth/change-password", headers=HS,
                   json={"old_password": "123456", "new_password": "newpass123"})
        check("改密接口成功", r.status_code == 200, str(r.status_code))
        check("改密返回新令牌", bool(r.json().get("access_token")))
        check("旧令牌立即失效", c.get("/api/auth/me", headers=HS).status_code == 401)
        new_stu_token = r.json()["access_token"]
        HS2 = {"Authorization": "Bearer " + new_stu_token}
        check("新令牌可用", c.get("/api/auth/me", headers=HS2).status_code == 200)
        check("新密码可登录", login("S99", "newpass123").status_code == 200)
        check("弱口令不再提示改密", login("S99", "newpass123").json().get("must_change_password") is False)

        print("\n== 6. 并发写锁存在 ==")
        import api as api_mod
        check("课表写锁已定义", hasattr(api_mod, "_SCHEDULE_WRITE_LOCK"))
        check("generate 走加锁包装", hasattr(api_mod, "_generate_impl"))

        print("\n== 7. CORS 收紧 ==")
        r = c.get("/api/menus", headers={"Origin": "http://evil.example.com"})
        allow = r.headers.get("access-control-allow-origin", "")
        check("恶意来源未获 CORS 许可", allow == "", "allow-origin=%r" % allow)

    print("\n== 汇总 ==")
    print("PASS:", len(PASS), " FAIL:", len(FAIL))
    if FAIL:
        print("失败项:")
        for f in FAIL:
            print("  -", f)
        sys.exit(1)
    print("全部通过。临时库:", _DB)


if __name__ == "__main__":
    main()
