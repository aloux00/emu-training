# -*- coding: utf-8 -*-
"""给缺少第3节的月份补「研究生汇报」课次（只增不改，保留已手工调整的1/2节）。

用法：
    python fix_add_grad_sessions.py                 # dry-run：只预览将要补什么，不写库
    python fix_add_grad_sessions.py --apply         # 真正写入（写前自动备份 schedule.db）
    python fix_add_grad_sessions.py --apply --months 2027-01 2026-09   # 指定月份

规则：
  - 对每个讲课日（该月已有课表的日期），若该日没有「研究生汇报」，补一节。
  - 节次 slot = 该月最大节次 + 1（通常第3节）；week_index 沿用该日现有课次。
  - 汇报人按研究生名册轮转，跳过请假；名册为空则 presenter_id=0（待手工填）。
  - 只 INSERT 新行，绝不修改/删除现有课次。
"""
import os
import sys
import shutil
import datetime
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.pop("DATABASE_URL", None)   # 强制用生产库

import db
import models as M
from sqlmodel import Session, select

DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule.db")


def parse_leave(s):
    out = set()
    for x in (s or "").replace("，", ",").split(","):
        x = x.strip()
        if x:
            out.add(x)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入；不加则只预览")
    ap.add_argument("--months", nargs="*", default=None, help="指定月份 YYYY-MM；不填则自动找出所有缺第3节的月份")
    args = ap.parse_args()

    with Session(db.engine) as s:
        grads = s.exec(select(M.Graduate).order_by(M.Graduate.id)).all()
        grad_ids = [g.id for g in grads]
        leave = {g.id: parse_leave(g.leave_dates) for g in grads}
        ct = s.exec(select(M.ClassType).where(M.ClassType.name == "研究生汇报")).first()
        ct_id = ct.id if ct else 4
        # 轮转起点：现有研究生汇报里最大 presenter_id 对应的下一位
        existing = s.exec(select(M.ClassSession)
                          .where(M.ClassSession.class_type_name == "研究生汇报")).all()
        used = [x.presenter_id for x in existing if x.presenter_id]
        ptr = (grad_ids.index(max(used)) + 1) if (used and max(used) in grad_ids) else 0

        # 找出各月讲课日与是否已有研究生汇报
        from collections import defaultdict
        months = defaultdict(lambda: defaultdict(list))   # (y,m) -> date -> [sessions]
        for x in s.exec(select(M.ClassSession)).all():
            months[(x.year, x.month)][x.date].append(x)

        targets = []
        for (y, m), bydate in months.items():
            key = f"{y:04d}-{m:02d}"
            if args.months and key not in args.months:
                continue
            max_slot = max((sx.slot for arr in bydate.values() for sx in arr), default=0)
            for d in sorted(bydate):
                arr = bydate[d]
                if any(sx.class_type_name == "研究生汇报" for sx in arr):
                    continue
                new_slot = max_slot + 1
                targets.append((y, m, d, new_slot, arr[0].week_index, key))

        targets.sort(key=lambda t: (t[0], t[1], t[3]))

    print(f"研究生名册: {len(grad_ids)} 人  已有研究生汇报: {len(existing)} 节")
    print(f"轮转起点 index={ptr}（下一位汇报人 id={grad_ids[ptr % len(grad_ids)] if grad_ids else '-'}）")
    print(f"将补研究生汇报 {len(targets)} 节：")
    plan = []
    local_ptr = ptr
    for (y, m, d, slot, wk, key) in targets:
        presenter = 0
        if grad_ids:
            for _ in range(len(grad_ids)):
                cand = grad_ids[local_ptr % len(grad_ids)]
                local_ptr += 1
                if d in leave.get(cand, set()):
                    continue
                presenter = cand
                break
        plan.append((y, m, d, slot, wk, presenter))
        print(f"  {key} {d} 第{slot}节 周次{wk} 汇报人id={presenter}")

    if not args.apply:
        print("\n[DRY-RUN] 未写入。确认无误后加 --apply 执行。")
        return

    # 备份
    bak = DB_FILE + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(DB_FILE, bak)
    print(f"\n已备份数据库 -> {bak}")

    with Session(db.engine) as s:
        for (y, m, d, slot, wk, presenter) in plan:
            x = M.ClassSession(
                year=y, month=m, date=d, slot=slot, week_index=wk,
                class_type_id=ct_id, class_type_name="研究生汇报",
                teacher_id=0, main_reader_id=0, reviewer_id=0, mentor_id=0,
                presenter_id=presenter, status="draft")
            s.add(x)
        s.commit()
    print(f"\n[APPLY] 已补 {len(plan)} 节研究生汇报。原课次未改动。")


if __name__ == "__main__":
    main()
