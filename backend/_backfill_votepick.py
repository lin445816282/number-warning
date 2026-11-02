# -*- coding: utf-8 -*-
"""回填「投票选号」抽取数据 → real_order（order_type='votepick'）。

口径：8 店 bottom24（threshold=24）投票，取 ≥6票 号码，每号 5 元、47 倍。
数据源：funds-v2 order_numbers（8店 × threshold=24）+ draw_records（开奖号）。
"""
import os, sys, json, sqlite3

BACKEND = '/home/xiaolin/projects/number-warning/backend'
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

FUNDS_DB = '/home/xiaolin/projects/funds-v2/backend/funds-v2.db'
STORE_IDS = [-23, -24, -25, -26, -28, -29, 14, 16]  # 8 店

fd = sqlite3.connect(FUNDS_DB)
fd.row_factory = sqlite3.Row

# 8店 bottom24 逐期投票
by_date = {}
for r in fd.execute("SELECT date, collection_id, numbers_json FROM order_numbers WHERE threshold=24 ORDER BY date"):
    if r["collection_id"] not in STORE_IDS:
        continue
    by_date.setdefault(r["date"], {})
    try:
        by_date[r["date"]][r["collection_id"]] = set(json.loads(r["numbers_json"] or "[]"))
    except Exception:
        by_date[r["date"]][r["collection_id"]] = set()

# 开奖号
draws = {}
for r in fd.execute("SELECT date, draw_number FROM draw_records WHERE draw_number > 0"):
    draws[r["date"]] = int(r["draw_number"])
fd.close()

# period 映射（number-warning multi_group_summary）
import main
db = main.get_db()
main._ensure_real_order_table(db)
period_map = {r["draw_date"]: r["period"] for r in db.execute("SELECT draw_date, period FROM multi_group_summary").fetchall()}

PER = 5.0
ODDS = 47
inserted = 0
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
    open_num = draws.get(d)
    if open_num is None:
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
    period = period_map.get(d, '')
    db.execute("""INSERT OR REPLACE INTO real_order
        (bet_date, period, order_type, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit, create_time)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))""",
        (d, period, 'votepick', nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit))
    inserted += 1

db.commit()
r = db.execute("SELECT COUNT(*) c, SUM(CASE WHEN hit=1 THEN 1 ELSE 0 END) h FROM real_order WHERE order_type='votepick'").fetchone()
print(f"votepick 回填：{inserted} 期，命中 {r['h']}/{r['c']} ({round(r['h']/r['c']*100,1) if r['c'] else 0}%)")
db.close()
print("DONE")
