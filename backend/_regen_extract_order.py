# -*- coding: utf-8 -*-
"""一键重建 number-counter「抽取数据」→ real_order 表，5 种类型各自按期记录命中/未命中。

类型口径（每号 5 元、47 倍、命中=开奖号在号码里）：
  zodiac    肖汇      top1/2/3 生肖号码（4 来源投票）
  jiuxiao   九肖投票  top1/2/3 生肖号码（10 来源投票）
  sizu      四组汇    ≥3票 号码（4 好运字段投票）
  highexcess 高超额   4票/3票 号码（高超额字段组投票，全量回测筛字段）
  votepick  投票选号  ≥6票 号码（funds-v2 8店 bottom24 投票）

可重跑（先 DROP 重建）。开奖数据更新后直接重跑即可。
"""
import os, sys, json, sqlite3

BACKEND = '/home/xiaolin/projects/number-warning/backend'
FUNDS_DB = '/home/xiaolin/projects/funds-v2/backend/funds-v2.db'
STORE_IDS = [-23, -24, -25, -26, -28, -29, 14, 16]  # 8 店（投票选号用）

sys.path.insert(0, BACKEND)
os.chdir(BACKEND)
import main

PER = 5.0
ODDS = 47

db = main.get_db()
db.execute("DROP TABLE IF EXISTS real_order")
main._ensure_real_order_table(db)
db.commit()


def insert(date, period, order_type, nums, open_num):
    nums_json = json.dumps([{"num": n, "chip": float(PER)} for n in nums], ensure_ascii=False)
    invest = round(PER * len(nums), 2)
    hit = 1 if open_num in nums else 0
    if hit:
        hit_nums = f"{open_num:02d}"
        miss_nums = '.'.join(f"{n:02d}" for n in sorted(set(nums) - {open_num}))
        win = round(ODDS * PER, 2)
    else:
        hit_nums = ''
        miss_nums = '.'.join(f"{n:02d}" for n in sorted(nums))
        win = 0.0
    profit = round(win - invest, 2)
    db.execute("""INSERT OR REPLACE INTO real_order
        (bet_date, period, order_type, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit, create_time)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (date, period, order_type, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit))


def nw_open_map():
    m = {}
    for r in db.execute("SELECT record_date, source_number FROM number_knowledge_record WHERE status=1 AND source_number IS NOT NULL AND source_number != ''"):
        try:
            m[r["record_date"]] = int(r["source_number"])
        except (TypeError, ValueError):
            pass
    return m


opens = nw_open_map()

# ===== 1) 肖汇 zodiac =====
for r in main._compute_zodiac_source_vote()['records']:
    if r.get('pending') or r['open_num'] is None:
        continue
    picks = [r['top1'], r['top2'], r['top3']]
    nums = sorted({n for z in picks for n in main.DEFAULT_ZODIAC.get(z, [])})
    insert(r['date'], r['period'] or '', 'zodiac', nums, r['open_num'])

# ===== 2) 九肖 jiuxiao =====
for r in main._compute_jiuxiao_vote()['records']:
    if r.get('pending') or r['open_num'] is None:
        continue
    picks = [r['top1'], r['top2'], r['top3']]
    nums = sorted({n for z in picks for n in main.DEFAULT_ZODIAC.get(z, [])})
    insert(r['date'], r['period'] or '', 'jiuxiao', nums, r['open_num'])

# ===== 3) 四组 sizu（≥3票）=====
for d, period in db.execute("SELECT draw_date, period FROM multi_group_summary ORDER BY draw_date").fetchall():
    if d not in opens:
        continue
    votes = main._sizu_votes_at_db(db, d)
    if votes is None:
        continue
    nums = sorted(n for n in range(1, 50) if votes[n] >= 3)
    if nums:
        insert(d, period or '', 'sizu', nums, opens[d])

# ===== 4) 投票选号 votepick（跨库 funds-v2）=====
fd = sqlite3.connect(FUNDS_DB)
fd.row_factory = sqlite3.Row
by_date = {}
for r in fd.execute("SELECT date, collection_id, numbers_json FROM order_numbers WHERE threshold=24 ORDER BY date"):
    if r["collection_id"] not in STORE_IDS:
        continue
    by_date.setdefault(r["date"], {})
    try:
        by_date[r["date"]][r["collection_id"]] = set(json.loads(r["numbers_json"] or "[]"))
    except Exception:
        by_date[r["date"]][r["collection_id"]] = set()
fdraws = {r["date"]: int(r["draw_number"]) for r in fd.execute("SELECT date, draw_number FROM draw_records WHERE draw_number > 0")}
fd.close()
period_map = {r["draw_date"]: r["period"] for r in db.execute("SELECT draw_date, period FROM multi_group_summary").fetchall()}
for d in sorted(by_date.keys()):
    stores = by_date[d]
    if len(stores) < 6:
        continue
    vote = {}
    for sid, nums in stores.items():
        for n in nums:
            vote[n] = vote.get(n, 0) + 1
    picked = sorted(n for n, v in vote.items() if v >= 6)
    if not picked:
        continue
    open_num = fdraws.get(d)
    if open_num is None:
        continue
    insert(d, period_map.get(d, ''), 'votepick', picked, open_num)

# ===== 5) 高超额 highexcess（4票/3票）=====
cycle_maps = main._load_cycle_maps(db)
open_full = {}
for r in db.execute("SELECT record_date, source_number, cycle_id FROM number_knowledge_record WHERE status=1").fetchall():
    try:
        open_full[r["record_date"]] = (int(r["source_number"]), r["cycle_id"])
    except Exception:
        pass
field_meta = {}
for f, cname, fam, ctype, expect in main.MULTI_GROUP_COLS:
    field_meta[f] = {"table": "multi_group_summary", "type": ctype}
for f, cname, fam, ctype, expect in main.MULTI_GROUP2_COLS:
    field_meta[f] = {"table": "multi_group_summary2", "type": ctype}
he_by_date = {}
for r in db.execute("SELECT * FROM multi_group_summary ORDER BY draw_date").fetchall():
    he_by_date.setdefault(r["draw_date"], {})["t1"] = r
for r in db.execute("SELECT * FROM multi_group_summary2 ORDER BY draw_date").fetchall():
    he_by_date.setdefault(r["draw_date"], {})["t2"] = r
agg = {f: {"hit": 0, "total": 0, "rand": 0.0} for f in field_meta}
for d in sorted(he_by_date.keys()):
    if d not in open_full:
        continue
    open_num, cycle_id = open_full[d]
    zm = cycle_maps.get(cycle_id, main.DEFAULT_ZODIAC)
    open_labels = main.match_labels(open_num, zm)
    t1 = he_by_date[d].get("t1")
    t2 = he_by_date[d].get("t2")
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
for d in sorted(he_by_date.keys()):
    if d not in open_full:
        continue
    open_num, _ = open_full[d]
    t1 = he_by_date[d].get("t1")
    t2 = he_by_date[d].get("t2")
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
    picked = sorted(n for n, v in votes.items() if v == 4) + sorted(n for n, v in votes.items() if v == 3)
    if not picked:
        continue
    period = ""
    if t1 and t1["period"]:
        period = t1["period"]
    elif t2 and t2["period"]:
        period = t2["period"]
    insert(d, period, 'highexcess', picked, open_num)

db.commit()

# ===== 汇总 =====
print("=== real_order 各类型汇总 ===")
for r in db.execute("SELECT order_type, COUNT(*) c, SUM(CASE WHEN hit=1 THEN 1 ELSE 0 END) h, ROUND(SUM(profit),0) p FROM real_order GROUP BY order_type ORDER BY order_type"):
    print(f"  {r['order_type']:12s}: {r['c']:3d}期, 命中{r['h']:3d} ({round(r['h']/r['c']*100,1) if r['c'] else 0:5.1f}%), 盈亏{r['p']}")
print("总计:", db.execute("SELECT COUNT(*) FROM real_order").fetchone()[0])
print("高超额 qualified 字段:", len(qualified), "个")
db.close()
print("DONE")
