# -*- coding: utf-8 -*-
"""回填 number-counter「抽取数据」→ real_order 表，5 种类型各自按期记录命中/未命中。

类型口径（每号 5 元、47 倍、命中=开奖号在号码里）：
  zodiac    肖汇      top1/2/3 生肖号码
  jiuxiao   九肖投票  top1/2/3 生肖号码（10 来源）
  sizu      四组汇    ≥3票 号码（4 好运字段投票）
  （highexcess 高超额 / votepick 投票选号 单独脚本，因需逐期投票/跨库）
"""
import os, sys, json

BACKEND = '/home/xiaolin/projects/number-warning/backend'
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)
import main

db = main.get_db()
db.execute("DROP TABLE IF EXISTS real_order")
main._ensure_real_order_table(db)
db.commit()

PER = 5.0
ODDS = 47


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


def open_map(db):
    m = {}
    for r in db.execute("SELECT record_date, source_number FROM number_knowledge_record WHERE status=1 AND source_number IS NOT NULL AND source_number != ''"):
        try:
            m[r["record_date"]] = int(r["source_number"])
        except (TypeError, ValueError):
            pass
    return m


opens = open_map(db)

# 1) 肖汇 zodiac
data = main._compute_zodiac_source_vote()
for r in data['records']:
    if r.get('pending') or r['open_num'] is None:
        continue
    picks = [r['top1'], r['top2'], r['top3']]
    nums = sorted({n for z in picks for n in main.DEFAULT_ZODIAC.get(z, [])})
    insert(r['date'], r['period'] or '', 'zodiac', nums, r['open_num'])

# 2) 九肖 jiuxiao
data2 = main._compute_jiuxiao_vote()
for r in data2['records']:
    if r.get('pending') or r['open_num'] is None:
        continue
    picks = [r['top1'], r['top2'], r['top3']]
    nums = sorted({n for z in picks for n in main.DEFAULT_ZODIAC.get(z, [])})
    insert(r['date'], r['period'] or '', 'jiuxiao', nums, r['open_num'])

# 3) 四组 sizu（≥3票）
for d, period in db.execute("SELECT draw_date, period FROM multi_group_summary ORDER BY draw_date").fetchall():
    if d not in opens:
        continue
    votes = main._sizu_votes_at_db(db, d)
    if votes is None:
        continue
    nums = sorted(n for n in range(1, 50) if votes[n] >= 3)
    if not nums:
        continue
    insert(d, period or '', 'sizu', nums, opens[d])

db.commit()
for r in db.execute("SELECT order_type, COUNT(*) c, SUM(CASE WHEN hit=1 THEN 1 ELSE 0 END) h FROM real_order GROUP BY order_type"):
    n, h = r['c'], r['h']
    print(f"{r['order_type']:10s}: {n}期, 命中{h} ({round(h/n*100,1) if n else 0}%)")
db.close()
print("DONE")
