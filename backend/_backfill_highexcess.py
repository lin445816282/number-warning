# -*- coding: utf-8 -*-
"""回填「高超额」抽取数据 → real_order（order_type='highexcess'）。

口径同 number-counter「抽取高超额」（/front/highExcessChip）：
全量回测筛「高超额字段」（total>100 且 超额>3%）→ 每期这些字段预测号码投票 → 取 4票/3票号码。
每号 5 元、47 倍，命中=开奖号在号码里。
"""
import os, sys, json

BACKEND = '/home/xiaolin/projects/number-warning/backend'
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)
import main

db = main.get_db()
main._ensure_real_order_table(db)

cycle_maps = main._load_cycle_maps(db)
open_map = {}
for r in db.execute("SELECT record_date, source_number, cycle_id FROM number_knowledge_record WHERE status=1").fetchall():
    try:
        open_map[r["record_date"]] = (int(r["source_number"]), r["cycle_id"])
    except Exception:
        pass

field_meta = {}
for f, cname, fam, ctype, expect in main.MULTI_GROUP_COLS:
    field_meta[f] = {"table": "multi_group_summary", "type": ctype}
for f, cname, fam, ctype, expect in main.MULTI_GROUP2_COLS:
    field_meta[f] = {"table": "multi_group_summary2", "type": ctype}

by_date = {}
for r in db.execute("SELECT * FROM multi_group_summary ORDER BY draw_date").fetchall():
    by_date.setdefault(r["draw_date"], {})["t1"] = r
for r in db.execute("SELECT * FROM multi_group_summary2 ORDER BY draw_date").fetchall():
    by_date.setdefault(r["draw_date"], {})["t2"] = r

# 全量回测筛高超额字段（同 highExcessChip）
agg = {f: {"hit": 0, "total": 0, "rand": 0.0} for f in field_meta}
for d in sorted(by_date.keys()):
    if d not in open_map:
        continue
    open_num, cycle_id = open_map[d]
    zm = cycle_maps.get(cycle_id, main.DEFAULT_ZODIAC)
    open_labels = main.match_labels(open_num, zm)
    t1 = by_date[d].get("t1")
    t2 = by_date[d].get("t2")
    for f, meta in field_meta.items():
        row = t1 if meta["table"] == "multi_group_summary" else t2
        if row is None:
            continue
        raw = row[f]
        if raw is None or str(raw).strip() == "":
            continue
        hit, rr = main._he_field_judge(raw, meta["type"], open_num, open_labels)
        agg[f]["total"] += 1
        agg[f]["rand"] += rr
        if hit:
            agg[f]["hit"] += 1

qualified = []
for f, meta in field_meta.items():
    a = agg[f]
    t = a["total"]
    rate = a["hit"] / t if t else 0.0
    rr = a["rand"] / t if t else 0.0
    if t > 100 and (rate - rr) > 0.03:
        qualified.append(f)

# 逐期投票：每期用 qualified 字段预测号码投票，取 4票/3票
PER = 5.0
ODDS = 47
inserted = 0
for d in sorted(by_date.keys()):
    if d not in open_map:
        continue
    open_num, _ = open_map[d]
    t1 = by_date[d].get("t1")
    t2 = by_date[d].get("t2")
    votes = {}
    for f in qualified:
        meta = field_meta[f]
        row = t1 if meta["table"] == "multi_group_summary" else t2
        if row is None:
            continue
        raw = row[f]
        if raw is None or str(raw).strip() == "":
            continue
        for n in main._he_field_to_nums(raw, meta["type"]):
            votes[n] = votes.get(n, 0) + 1
    eq4 = sorted(n for n, v in votes.items() if v == 4)
    eq3 = sorted(n for n, v in votes.items() if v == 3)
    picked = eq4 + eq3
    if not picked:
        continue
    nums_json = json.dumps([{"num": n, "chip": float(PER)} for n in picked], ensure_ascii=False)
    invest = round(PER * len(picked), 2)
    hit = 1 if open_num in picked else 0
    if hit:
        hit_nums = f"{open_num:02d}"
        miss_nums = '.'.join(f"{n:02d}" for n in sorted(set(picked) - {open_num}))
        win = round(ODDS * PER, 2)
    else:
        hit_nums = ''
        miss_nums = '.'.join(f"{n:02d}" for n in sorted(picked))
        win = 0.0
    profit = round(win - invest, 2)
    period = ""
    if t1 and t1["period"]:
        period = t1["period"]
    elif t2 and t2["period"]:
        period = t2["period"]
    db.execute("""INSERT OR REPLACE INTO real_order
        (bet_date, period, order_type, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit, create_time)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (d, period, 'highexcess', nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit))
    inserted += 1

db.commit()
r = db.execute("SELECT COUNT(*) c, SUM(CASE WHEN hit=1 THEN 1 ELSE 0 END) h FROM real_order WHERE order_type='highexcess'").fetchone()
print(f"highexcess 回填：{inserted} 期，命中 {r['h']}/{r['c']} ({round(r['h']/r['c']*100,1) if r['c'] else 0}%)，qualified字段 {len(qualified)} 个")
db.close()
print("DONE")
