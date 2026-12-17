from sqlmodel import SQLModel, create_engine, Session, select
from sqlalchemy import event
import models
import auth
import os
import uuid

# 数据库位置：默认当前目录 schedule.db，可用环境变量 DATABASE_URL 指定（如 sqlite:///D:/data/schedule.db）
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip() or "sqlite:///./schedule.db"
_is_sqlite = DATABASE_URL.startswith("sqlite")
# check_same_thread=False：钉钉机器人是独立线程，会与 HTTP 请求线程同时写库
engine = create_engine(DATABASE_URL, echo=False,
                       connect_args={"check_same_thread": False} if _is_sqlite else {})


if _is_sqlite:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _rec):
        """WAL + busy_timeout：机器人线程与网页请求并发写库时不至于立刻 database is locked。"""
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA synchronous=NORMAL")
        finally:
            cur.close()


def _db_file_path():
    """从 DATABASE_URL 解析出本地 sqlite 文件路径（迁移/备份必须与引擎用同一个库）。"""
    if not _is_sqlite:
        return None
    p = DATABASE_URL.split("sqlite:///", 1)[-1]
    if p.startswith("/") and len(p) > 2 and p[2] == ":":   # sqlite:///C:/... 形式
        p = p[1:]
    return p


def _backup_before_migrate(target_ver: int):
    """迁移前把当前库整份备份（含破坏性语句的历史迁移不能裸跑）。"""
    path = _db_file_path()
    if not path or not os.path.exists(path):
        return
    import sqlite3, shutil, datetime as _dt
    try:
        with sqlite3.connect(path) as c:
            ver = c.execute("PRAGMA user_version").fetchone()[0] or 0
            if ver >= target_ver:
                return  # 无需迁移，不产生备份文件
            # 全新安装（刚 create_all 出来的空库）不值得备份；已有数据的旧库才备份
            rows = 0
            for tbl in ("classsession", "teacher", "user", "student"):
                try:
                    rows += c.execute("SELECT COUNT(*) FROM %s" % tbl).fetchone()[0]
                except Exception:
                    pass
            if rows == 0:
                return
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = "%s.bak-migrate-%s" % (path, stamp)
        shutil.copy2(path, dst)
        print("[db] 迁移前已备份数据库 → %s" % os.path.basename(dst), flush=True)
    except Exception as e:
        print("[db] 迁移前备份失败（继续尝试迁移）：%s" % e, flush=True)


def init_db():
    SQLModel.metadata.create_all(engine)
    _migrate()
    # 迁移中若有表被重建(如 rotationstate 结构变更)，这里补建缺失的表
    SQLModel.metadata.create_all(engine)
    seed_if_empty()


def _migrate():
    """为已存在的库平滑迁移：增字段 / 重建已变更结构的表，避免删库。"""
    import sqlite3
    db_path = _db_file_path()
    if not db_path:            # 非 sqlite（如以后换 Postgres）不做这些 sqlite 专用迁移
        return
    _backup_before_migrate(9)  # 目标版本 9：低于此版本才备份
    try:
        with sqlite3.connect(db_path) as conn:
            cur = conn.cursor()
            # ClassSession：补 mentor_id / week_index
            cur.execute("PRAGMA table_info(classsession)")
            cols = [r[1] for r in cur.fetchall()]
            if "mentor_id" not in cols:
                cur.execute("ALTER TABLE classsession ADD COLUMN mentor_id INTEGER NOT NULL DEFAULT 0")
            if "week_index" not in cols:
                cur.execute("ALTER TABLE classsession ADD COLUMN week_index INTEGER NOT NULL DEFAULT 0")
            if "topic_by" not in cols:
                cur.execute("ALTER TABLE classsession ADD COLUMN topic_by INTEGER NOT NULL DEFAULT 0")
            if "topic_at" not in cols:
                cur.execute("ALTER TABLE classsession ADD COLUMN topic_at VARCHAR NOT NULL DEFAULT ''")
            if "presenter_id" not in cols:
                cur.execute("ALTER TABLE classsession ADD COLUMN presenter_id INTEGER NOT NULL DEFAULT 0")
            # Teacher：补「可指导」标记与「别名」
            cur.execute("PRAGMA table_info(teacher)")
            tcols = [r[1] for r in cur.fetchall()]
            if "can_mentor" not in tcols:
                cur.execute("ALTER TABLE teacher ADD COLUMN can_mentor BOOLEAN NOT NULL DEFAULT 1")
            if "aliases" not in tcols:
                cur.execute("ALTER TABLE teacher ADD COLUMN aliases VARCHAR NOT NULL DEFAULT ''")
            # RotationState：旧结构(role,class_type_name,last_id) 与新结构(role,ptr,covered_json)不兼容 → 重建
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='rotationstate'")
            if cur.fetchone():
                cur.execute("PRAGMA table_info(rotationstate)")
                rcols = [r[1] for r in cur.fetchall()]
                if "class_type_name" in rcols:
                    cur.execute("DROP TABLE rotationstate")
            # 老库移除已并入「生成课表」页的独立「月度反馈」菜单
            cur.execute("DELETE FROM menu WHERE path='#/feedback'")
            # DingTalkConfig：补 keywords 字段（机器人安全设置的关键词）
            cur.execute("PRAGMA table_info(dingtalkconfig)")
            dcols = [r[1] for r in cur.fetchall()]
            if "keywords" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN keywords VARCHAR NOT NULL DEFAULT '课程表'")
            for col, default in (("app_key", "''"), ("app_secret", "''")):
                if col not in dcols:
                    cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN %s VARCHAR NOT NULL DEFAULT %s" % (col, default))
            if "todo_enabled" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN todo_enabled INTEGER NOT NULL DEFAULT 0")
            if "todo_lead_days" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN todo_lead_days INTEGER NOT NULL DEFAULT 1")
            if "reminder_days" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN reminder_days VARCHAR NOT NULL DEFAULT '10,7,3'")
            if "bot_enabled" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN bot_enabled INTEGER NOT NULL DEFAULT 0")
            if "todo_base_url" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN todo_base_url VARCHAR NOT NULL DEFAULT ''")
            if "calendar_enabled" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN calendar_enabled INTEGER NOT NULL DEFAULT 0")
            if "event_duration" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN event_duration INTEGER NOT NULL DEFAULT 60")
            if "event_reminder_min" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN event_reminder_min INTEGER NOT NULL DEFAULT 15")
            if "card_enabled" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN card_enabled INTEGER NOT NULL DEFAULT 0")
            if "card_template_id" not in dcols:
                cur.execute("ALTER TABLE dingtalkconfig ADD COLUMN card_template_id VARCHAR NOT NULL DEFAULT ''")
            # Teacher：补 phone / invite_token（钉钉待办提醒与课程内容填报链接）
            cur.execute("PRAGMA table_info(teacher)")
            tcols = [r[1] for r in cur.fetchall()]
            if "phone" not in tcols:
                cur.execute("ALTER TABLE teacher ADD COLUMN phone VARCHAR NOT NULL DEFAULT ''")
            if "invite_token" not in tcols:
                cur.execute("ALTER TABLE teacher ADD COLUMN invite_token VARCHAR NOT NULL DEFAULT ''")
            # Student：补 phone（技能考核发布时给考生推钉钉单聊）
            cur.execute("PRAGMA table_info(student)")
            scols = [r[1] for r in cur.fetchall()]
            # ExamDuty：补 多监考姓名/ID（一站多人时保存完整名单）
            cur.execute("PRAGMA table_info(examduty)")
            dcols = [r[1] for r in cur.fetchall()]
            if dcols and "teachers" not in dcols:
                cur.execute("ALTER TABLE examduty ADD COLUMN teachers VARCHAR NOT NULL DEFAULT ''")
            if dcols and "teacher_ids" not in dcols:
                cur.execute("ALTER TABLE examduty ADD COLUMN teacher_ids VARCHAR NOT NULL DEFAULT ''")
            if scols and "phone" not in scols:
                cur.execute("ALTER TABLE student ADD COLUMN phone VARCHAR NOT NULL DEFAULT ''")
            cur.execute("SELECT id FROM teacher WHERE invite_token='' OR invite_token IS NULL")
            for row in cur.fetchall():
                cur.execute("UPDATE teacher SET invite_token=? WHERE id=?",
                            (uuid.uuid4().hex, row[0]))
            # ClassSession：补 topic（讲课内容/题目）
            cur.execute("PRAGMA table_info(classsession)")
            ccols = [r[1] for r in cur.fetchall()]
            if "topic" not in ccols:
                cur.execute("ALTER TABLE classsession ADD COLUMN topic VARCHAR NOT NULL DEFAULT ''")
            # ClassSession：补名字文本快照（删除名单人员后历史课表仍显示名字）
            for col in ("teacher_name", "main_reader_name", "reviewer_name",
                        "mentor_name", "presenter_name"):
                if col not in ccols:
                    cur.execute("ALTER TABLE classsession ADD COLUMN %s VARCHAR NOT NULL DEFAULT ''" % col)
            # 老库补种「节假日管理」菜单（建库早于该功能，之前遗漏）
            cur.execute("SELECT id FROM menu WHERE path='#/holidays' LIMIT 1")
            if not cur.fetchone():
                cur.execute("SELECT id FROM menu WHERE name='基础数据' AND path='' LIMIT 1")
                row = cur.fetchone()
                if row:
                    cur.execute(
                        "INSERT INTO menu (parent_id, name, path, icon, sort, permission, visible) "
                        "VALUES (?, '节假日管理', '#/holidays', 'calendar-off', 4, '', 1)", (row[0],))
            # 老库补种「排课规则」菜单
            cur.execute("SELECT id FROM menu WHERE path='#/rules' LIMIT 1")
            if not cur.fetchone():
                cur.execute("SELECT id FROM menu WHERE name='系统设置' AND path='' LIMIT 1")
                row = cur.fetchone()
                if row:
                    cur.execute(
                        "INSERT INTO menu (parent_id, name, path, icon, sort, permission, visible) "
                        "VALUES (?, '排课规则', '#/rules', 'sliders', 0, '', 1)", (row[0],))
            # 老库补种「技能考核」菜单（月末多站考核考务）
            cur.execute("SELECT id FROM menu WHERE path='#/exam' LIMIT 1")
            if not cur.fetchone():
                cur.execute("SELECT id FROM menu WHERE name='排课管理' AND path='' LIMIT 1")
                row = cur.fetchone()
                if row:
                    cur.execute(
                        "INSERT INTO menu (parent_id, name, path, icon, sort, permission, visible) "
                        "VALUES (?, '技能考核', '#/exam', 'clipboard', 3, '', 1)", (row[0],))
            # ExamStation：补 弹性考站 / 自动扩容 标记
            cur.execute("PRAGMA table_info(examstation)")
            ecols = [r[1] for r in cur.fetchall()]
            cur.execute("PRAGMA table_info(examplan)")
            pcols = [r[1] for r in cur.fetchall()]
            if pcols and "auto_scale" not in pcols:
                cur.execute("ALTER TABLE examplan ADD COLUMN auto_scale INTEGER NOT NULL DEFAULT 1")
            if pcols and "expand_penalty" not in pcols:
                # 扩容取舍：每多派 1 名监考折算的分钟数，默认 30（倾向老师最少）
                cur.execute("ALTER TABLE examplan ADD COLUMN expand_penalty INTEGER NOT NULL DEFAULT 20")
            if ecols:
                if "elastic" not in ecols:
                    cur.execute("ALTER TABLE examstation ADD COLUMN elastic INTEGER NOT NULL DEFAULT 0")
                if "auto_rooms" not in ecols:
                    cur.execute("ALTER TABLE examstation ADD COLUMN auto_rooms INTEGER NOT NULL DEFAULT 0")
                if "teacher_ids" not in ecols:
                    # 人工指定的本站考官（逗号分隔 id），留空由系统按历史权重派
                    cur.execute("ALTER TABLE examstation ADD COLUMN teacher_ids VARCHAR NOT NULL DEFAULT ''")
                if "align" not in ecols:
                    # 时间对齐：同站考生尽量排在同一时间块，表格更整齐（默认给第二站开启）
                    cur.execute("ALTER TABLE examstation ADD COLUMN align INTEGER NOT NULL DEFAULT 0")
                # 一次性迁移：第一/二站为电脑考试（机位不限、1 名老师可盯多名考生）。
                # 用 user_version 打版本号，避免每次启动覆盖用户手工取消的勾选。
                cur.execute("PRAGMA user_version")
                ver = (cur.fetchone() or [0])[0] or 0
                if ver < 2:
                    cur.execute("UPDATE examstation SET elastic=1 WHERE seq IN (1, 2)")
                    cur.execute("PRAGMA user_version=2")
                # 一次性迁移 v3：第二站（集体考核站）默认要求时间对齐
                cur.execute("PRAGMA user_version")
                ver = (cur.fetchone() or [0])[0] or 0
                if ver < 3:
                    cur.execute("UPDATE examstation SET align=1 WHERE seq=2")
                    cur.execute("PRAGMA user_version=3")
                # 一次性迁移 v4：课程类型/节假日归入「系统设置」（管理员页面），
                # 高权限操作集中管理，非管理员登录时该组整体隐藏
                cur.execute("PRAGMA user_version")
                ver = (cur.fetchone() or [0])[0] or 0
                if ver < 4:
                    cur.execute("SELECT id FROM menu WHERE name='系统设置' AND path='' LIMIT 1")
                    row = cur.fetchone()
                    if row:
                        gid = row[0]
                        cur.execute("UPDATE menu SET parent_id=?, sort=1 WHERE path='#/classtypes'", (gid,))
                        cur.execute("UPDATE menu SET parent_id=?, sort=2 WHERE path='#/holidays'", (gid,))
                        cur.execute("UPDATE menu SET sort=3 WHERE path='#/rules'")
                        cur.execute("UPDATE menu SET sort=4 WHERE path='#/dingtalk'")
                        cur.execute("UPDATE menu SET sort=5 WHERE path='#/menus'")
                    cur.execute("PRAGMA user_version=4")
                # 一次性迁移 v5：系统设置组新增「账号管理」（管理员页面）
                cur.execute("PRAGMA user_version")
                ver = (cur.fetchone() or [0])[0] or 0
                if ver < 5:
                    cur.execute("SELECT id FROM menu WHERE name='系统设置' AND path='' LIMIT 1")
                    row = cur.fetchone()
                    if row and not cur.execute(
                            "SELECT 1 FROM menu WHERE path='#/users'").fetchone():
                        cur.execute(
                            "INSERT INTO menu (parent_id, name, path, icon, sort, permission, visible)"
                            " VALUES (?,?,?,?,6,'',1)",
                            (row[0], "账号管理", "#/users", "key"))
                    cur.execute("PRAGMA user_version=5")
                # 一次性迁移 v6：研究生名册（第三节「研究生汇报」）
                cur.execute("PRAGMA user_version")
                ver = (cur.fetchone() or [0])[0] or 0
                if ver < 6:
                    cur.execute("SELECT id FROM menu WHERE name='基础数据' AND path='' LIMIT 1")
                    row = cur.fetchone()
                    if row and not cur.execute(
                            "SELECT 1 FROM menu WHERE path='#/graduates'").fetchone():
                        cur.execute(
                            "INSERT INTO menu (parent_id, name, path, icon, sort, permission, visible)"
                            " VALUES (?,?,?,?,3,'',1)",
                            (row[0], "研究生管理", "#/graduates", "graduation"))
                    if not cur.execute(
                            "SELECT 1 FROM classtype WHERE name='研究生汇报'").fetchone():
                        cur.execute(
                            "INSERT INTO classtype (name, color, freq_desc) VALUES (?,?,?)",
                            ("研究生汇报", "#6941C6", "每周1次"))
                    cur.execute("PRAGMA user_version=6")
            # 一次性迁移 v8：回填课时名字快照（删人后历史课表仍显示名字）
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 8:
                # COALESCE 兜底：历史行可能引用已删除的教师/学生（子查询返回 NULL 会违反 NOT NULL）
                cur.execute(
                    "UPDATE classsession SET teacher_name=COALESCE("
                    "(SELECT name FROM teacher WHERE teacher.id=classsession.teacher_id),'') "
                    "WHERE teacher_id>0 AND teacher_name=''")
                cur.execute(
                    "UPDATE classsession SET main_reader_name=COALESCE("
                    "(SELECT name FROM student WHERE student.id=classsession.main_reader_id),"
                    "(SELECT name FROM teacher WHERE teacher.id=classsession.main_reader_id),'') "
                    "WHERE main_reader_id>0 AND main_reader_name=''")
                cur.execute(
                    "UPDATE classsession SET reviewer_name=COALESCE("
                    "(SELECT name FROM teacher WHERE teacher.id=classsession.reviewer_id),'') "
                    "WHERE reviewer_id>0 AND reviewer_name=''")
                cur.execute(
                    "UPDATE classsession SET mentor_name=COALESCE("
                    "(SELECT name FROM teacher WHERE teacher.id=classsession.mentor_id),'') "
                    "WHERE mentor_id>0 AND mentor_name=''")
                cur.execute(
                    "UPDATE classsession SET presenter_name=COALESCE("
                    "(SELECT name FROM graduate WHERE graduate.id=classsession.presenter_id),'') "
                    "WHERE presenter_id>0 AND presenter_name=''")
                cur.execute("PRAGMA user_version=8")
            # 一次性迁移 v9：教师启用/停用字段
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 9:
                cur.execute("PRAGMA table_info(teacher)")
                tcols = [r[1] for r in cur.fetchall()]
                if "enabled" not in tcols:
                    cur.execute("ALTER TABLE teacher ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
                cur.execute("PRAGMA user_version=9")
            # 一次性迁移 v10：填报令牌签发时间（0=历史令牌不过期，保持兼容）
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 10:
                cur.execute("PRAGMA table_info(teacher)")
                tcols = [r[1] for r in cur.fetchall()]
                if "invite_token_at" not in tcols:
                    cur.execute("ALTER TABLE teacher ADD COLUMN invite_token_at INTEGER NOT NULL DEFAULT 0")
                cur.execute("PRAGMA user_version=10")
            # 一次性迁移 v11：清理 remindersent 的废弃列 todo_base_url
            # （旧模型曾把该列建在提醒记录表上且 NOT NULL 无默认值，现模型已移除，
            #  但残留列会让每次 INSERT 报 NOT NULL constraint failed → 待办创建整体失败）
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 11:
                cur.execute("PRAGMA table_info(remindersent)")
                rcols = [r[1] for r in cur.fetchall()]
                if "todo_base_url" in rcols:
                    cur.execute("ALTER TABLE remindersent DROP COLUMN todo_base_url")
                cur.execute("PRAGMA user_version=11")
            # 一次性迁移 v12：教师「可监考」标记（技能考核考官名单只显示这部分老师）
            # 默认 1 保持既有行为不变，由管理员逐个或批量取消；取消不影响历史考核的监考记录。
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 12:
                cur.execute("PRAGMA table_info(teacher)")
                tcols = [r[1] for r in cur.fetchall()]
                if "can_proctor" not in tcols:
                    cur.execute("ALTER TABLE teacher ADD COLUMN can_proctor INTEGER NOT NULL DEFAULT 1")
                cur.execute("PRAGMA user_version=12")
            # 一次性迁移 v13：技能考核草稿/导出/截图的考生排序状态
            # board_order=按当前显示顺序保存的 student_id 串（导出与钉钉截图据此排列，做到所见即所得）
            # board_sort / stu_sort=草稿表与选考生列表的年级排序模式，重开计划时还原，避免每次重排
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 13:
                cur.execute("PRAGMA table_info(examplan)")
                ecols = [r[1] for r in cur.fetchall()]
                if "board_order" not in ecols:
                    cur.execute("ALTER TABLE examplan ADD COLUMN board_order TEXT NOT NULL DEFAULT ''")
                if "board_sort" not in ecols:
                    cur.execute("ALTER TABLE examplan ADD COLUMN board_sort INTEGER NOT NULL DEFAULT 0")
                if "stu_sort" not in ecols:
                    cur.execute("ALTER TABLE examplan ADD COLUMN stu_sort INTEGER NOT NULL DEFAULT 0")
                cur.execute("PRAGMA user_version=13")
            # 一次性迁移 v14：已发布考核「重新编辑」标记（改回草稿后，进出各步不自动重排，重新发布时清掉）
            cur.execute("PRAGMA user_version")
            ver = (cur.fetchone() or [0])[0] or 0
            if ver < 14:
                cur.execute("PRAGMA table_info(examplan)")
                ecols = [r[1] for r in cur.fetchall()]
                if "reopened" not in ecols:
                    cur.execute("ALTER TABLE examplan ADD COLUMN reopened INTEGER NOT NULL DEFAULT 0")
                cur.execute("PRAGMA user_version=14")
            conn.commit()
    except Exception as e:
        # fail-fast：迁移失败绝不能带病启动——残缺 schema 会让后续请求随机 500，
        # 且此时用户以为系统正常。宁可启动失败并明确报错，也不静默吞掉。
        import traceback
        print("[db] 数据库迁移失败，已阻止启动（避免带残缺结构运行）：", flush=True)
        traceback.print_exc()
        raise RuntimeError("数据库迁移失败，服务拒绝启动：%s" % e) from e


def seed_if_empty():
    with Session(engine) as s:
        if s.exec(select(models.User)).first():
            return
        s.add(models.User(username="admin", password_hash=auth.hash_password("admin123"),
                          name="管理员", role="admin"))
        for i in range(1, 19):
            s.add(models.Teacher(emp_id=f"T{i:02d}", name=f"教师{i:02d}"))
        grades = ["一年级", "二年级", "三年级"]
        for i in range(1, 19):
            s.add(models.Student(stu_id=f"S{i:02d}", name=f"学生{i:02d}",
                                 grade=grades[(i - 1) // 6]))
        s.add(models.ClassType(name="小讲课", color="#185FA5", freq_desc="每月4次"))
        s.add(models.ClassType(name="病例讨论", color="#BA7517", freq_desc="每2周1次"))
        s.add(models.ClassType(name="教学阅片", color="#0F6E56", freq_desc="每2周1次"))
        s.add(models.ClassType(name="研究生汇报", color="#6941C6", freq_desc="每周1次"))

        base =             models.Menu(name="基础数据", path="", icon="data", sort=2)
        s.add(base); s.flush()
        paike = models.Menu(name="排课管理", path="", icon="calendar", sort=3)
        s.add(paike); s.flush()
        sys_ = models.Menu(name="系统设置", path="", icon="setting", sort=4)
        s.add(sys_); s.flush()
        items = [
            models.Menu(name="首页", path="#/dashboard", icon="home", sort=1),
            models.Menu(name="教师管理", path="#/teachers", parent_id=base.id, icon="user", sort=1),
            models.Menu(name="学生管理", path="#/students", parent_id=base.id, icon="users", sort=2),
            models.Menu(name="研究生管理", path="#/graduates", parent_id=base.id, icon="graduation", sort=3),
            models.Menu(name="生成课表", path="#/schedule-generate", parent_id=paike.id, icon="edit", sort=1),
            models.Menu(name="查看课表", path="#/schedule-view", parent_id=paike.id, icon="view", sort=2),
            models.Menu(name="技能考核", path="#/exam", parent_id=paike.id, icon="clipboard", sort=3),
            # 系统设置 = 管理员页面（仅 admin 角色可见，由 /menus 接口按角色过滤）
            models.Menu(name="课程类型", path="#/classtypes", parent_id=sys_.id, icon="book", sort=1),
            models.Menu(name="节假日管理", path="#/holidays", parent_id=sys_.id, icon="calendar-off", sort=2),
            models.Menu(name="排课规则", path="#/rules", parent_id=sys_.id, icon="sliders", sort=3),
            models.Menu(name="钉钉配置", path="#/dingtalk", parent_id=sys_.id, icon="robot", sort=4),
            models.Menu(name="账号管理", path="#/users", parent_id=sys_.id, icon="key", sort=5),
            models.Menu(name="菜单管理", path="#/menus", parent_id=sys_.id, icon="menu", sort=6),
        ]
        for m in items:
            s.add(m)
        s.add(models.DingTalkConfig())
        s.commit()
