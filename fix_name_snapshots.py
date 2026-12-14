# -*- coding: utf-8 -*-
"""重算课次的名字快照，修复老师/学生 id 冲突导致的「钉钉推送与课表界面对不上」。

背景：老师表与学生表 id 各自独立且会冲突（teacher#22=陈体、student#22=文璐）。
旧版 _snap_names 生成「小讲课主阅」快照时学生表优先，把 id 写成文璐；
而课表界面按课型查老师表显示陈体 → 钉钉显示文璐、系统显示陈体，对不上。

用法：
    python fix_name_snapshots.py                 # dry-run：列出将要改的快照
    python fix_name_snapshots.py --apply         # 真正写入（写前自动备份 schedule.db）
    python fix_name_snapshots.py --apply --months 2027-01

只改 5 个 *_name 快照字段，不动任何 id/课型/日期。
"""
import os
import sys
import shutil
import datetime
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.pop("DATABASE_URL", None)

import db
import models as M
from sqlmodel import Session, select

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule.db")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--months", nargs="*", default=None, help="限定月份 YYYY-MM；不填=全库")
    args = ap.parse_args()

    with Session(db.engine) as s:
        teachers = {t.id: t.name for t in s.exec(select(M.Teacher)).all()}
        students = {t.id: t.name for t in s.exec(select(M.Student)).all()}
        grads = {g.id: g.name for g in s.exec(select(M.Graduate)).all()}
        rows = s.exec(select(M.ClassSession).order_by(M.ClassSession.year, M.ClassSession.month,
                                                       M.ClassSession.date, M.ClassSession.slot)).all()
        changes = []
        for x in rows:
            key = f"{x.year:04d}-{x.month:02d}"
            if args.months and key not in args.months:
                continue
            exp = {}
            exp["teacher_name"] = teachers.get(x.teacher_id, "") if x.teacher_id else ""
            mid = x.main_reader_id
            if mid:
                # 与修好的 _snap_names 一致：小讲课主阅=老师优先，其余=学生优先
                exp["main_reader_name"] = ((teachers.get(mid) or students.get(mid) or "")
                                           if x.class_type_name == "小讲课"
                                           else (students.get(mid) or teachers.get(mid) or ""))
            else:
                exp["main_reader_name"] = ""
            exp["reviewer_name"] = teachers.get(x.reviewer_id, "") if x.reviewer_id else ""
            exp["mentor_name"] = teachers.get(x.mentor_id, "") if x.mentor_id else ""
            exp["presenter_name"] = grads.get(x.presenter_id, "") if x.presenter_id else ""
            for fld, want in exp.items():
                old = getattr(x, fld) or ""
                if old != want:
                    changes.append((x.id, key, x.date, x.slot, x.class_type_name, fld, old, want))

    print(f"共检查课次（{len(rows)}），发现快照字段不一致 {len(changes)} 处：")
    for (sid, key, date, slot, ct, fld, old, want) in changes[:80]:
        print(f"  {key} {date} 第{slot}节 [{ct}] {fld}: [{old}] -> [{want}]")
    if len(changes) > 80:
        print(f"  ... 另有 {len(changes)-80} 处省略")

    if not args.apply:
        print("\n[DRY-RUN] 未写入。确认后加 --apply 执行。")
        return

    bak = DB_FILE + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(DB_FILE, bak)
    print(f"\n已备份 -> {bak}")

    with Session(db.engine) as s:
        for (sid, key, date, slot, ct, fld, old, want) in changes:
            x = s.get(M.ClassSession, sid)
            if x:
                setattr(x, fld, want)
        s.commit()
    print(f"[APPLY] 已修正 {len(changes)} 处快照。未改任何 id/课型/日期。")


if __name__ == "__main__":
    main()
