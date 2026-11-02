# -*- coding: utf-8 -*-
"""回填方案A 历史下单数据 → number-warning real_order 表（按期数抽取存储）。

数据源：funds-v2 ladder_scheme_a_daily（逐日盈亏）+ ladder_scheme_a_detail（56组号码+筹码）
口径：号码聚合 chip（每号 = Σ包含该号的组的 chip），命中=开奖号在号码并集里，
     赢=47×开奖号聚合chip，盈亏=方案A daily.profit（= 命中47×chip − 下单额）。
"""
import sqlite3, json
from collections import defaultdict

FD = '/home/xiaolin/projects/funds-v2/backend/funds-v2.db'
NW = '/home/xiaolin/projects/number-warning/backend/data/number_warning.db'

fd = sqlite3.connect(FD); fd.row_factory = sqlite3.Row
nw = sqlite3.connect(NW); nw.row_factory = sqlite3.Row

# 1. 确保 real_order 表存在
nw.execute("""CREATE TABLE IF NOT EXISTS real_order (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bet_date TEXT UNIQUE, period TEXT,
  nums_json TEXT, invest REAL,
  open_num INTEGER, hit INTEGER,
  hit_nums TEXT, miss_nums TEXT,
  win REAL, profit REAL,
  create_time TEXT
)""")

# 2. 开奖号映射（number_knowledge_record status=1）
open_map = {}
for r in nw.execute("SELECT record_date, source_number FROM number_knowledge_record WHERE status=1"):
    try:
        open_map[r['record_date']] = int(r['source_number'])
    except (ValueError, TypeError):
        pass

# 3. period 映射（multi_group_summary）
period_map = {r['draw_date']: r['period'] for r in nw.execute("SELECT draw_date, period FROM multi_group_summary")}

# 4. 方案A daily
daily = {r['date']: r for r in fd.execute("SELECT * FROM ladder_scheme_a_daily ORDER BY date")}

# 5. 方案A detail 按日期分组（56组/天）
detail_by_date = defaultdict(list)
for r in fd.execute("SELECT date, trio, chip, nums_json FROM ladder_scheme_a_detail"):
    detail_by_date[r['date']].append(r)

# 6. 对每天聚合号码、算命中、存表
inserted = 0
for date, d in sorted(daily.items()):
    groups = detail_by_date.get(date, [])
    # 聚合号码 chip：每号 = Σ(包含该号的组的 chip)
    num_chip = defaultdict(float)
    for g in groups:
        chip = g['chip'] or 0
        try:
            nums = json.loads(g['nums_json'] or '[]')
        except Exception:
            nums = []
        for n in nums:
            num_chip[int(n)] += chip
    nums_json = json.dumps([{"num": n, "chip": round(c, 2)} for n, c in sorted(num_chip.items())], ensure_ascii=False)

    invest = d['order_amount'] or 0
    period = period_map.get(date, '')
    open_num = open_map.get(date)
    hit = hit_nums = miss_nums = win = profit = None
    if open_num is not None:
        hit = 1 if open_num in num_chip else 0
        if hit:
            hit_nums = f"{open_num:02d}"
            miss_nums = '.'.join(f"{n:02d}" for n in sorted(set(num_chip) - {open_num}))
            win = round(47 * num_chip[open_num], 2)
        else:
            hit_nums = ''
            miss_nums = '.'.join(f"{n:02d}" for n in sorted(num_chip))
            win = 0.0
        profit = round(win - invest, 2)

    nw.execute("""INSERT OR REPLACE INTO real_order
        (bet_date, period, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit, create_time)
        VALUES (?,?,?,?,?,?,?,?,?,?,COALESCE((SELECT create_time FROM real_order WHERE bet_date=?), datetime('now','localtime')))""",
        (date, period, nums_json, invest, open_num, hit, hit_nums, miss_nums, win, profit, date))
    inserted += 1

nw.commit()
total = nw.execute("SELECT COUNT(*) FROM real_order").fetchone()[0]
settled = nw.execute("SELECT COUNT(*) FROM real_order WHERE hit IS NOT NULL").fetchone()[0]
hits = nw.execute("SELECT COUNT(*) FROM real_order WHERE hit=1").fetchone()[0]
print(f"回填完成：共 {inserted} 期，表中 {total} 条，已结算 {settled} 条，命中 {hits} 期")
fd.close(); nw.close()
