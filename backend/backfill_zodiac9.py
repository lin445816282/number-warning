# -*- coding: utf-8 -*-
"""多组汇总3 九肖历史回填：从各站页面文本解析历史九肖数据，按 draw_date 入库。
数据源：/mnt/c/Temp/probe_<key>.txt（Windows Node CDP 采集的页面 innerText）。
"""
import re, sqlite3, os
from datetime import date, timedelta

BASE = "/home/xiaolin/projects/number-warning/backend"
DB = os.path.join(BASE, "data", "number_warning.db")
TXT_DIR = "/mnt/c/Temp"

Z = "鼠牛虎兔龙蛇马羊猴鸡狗猪"

# 各站九肖栏目关键词 + 字段名 + 历史区段截取长度
SITES = {
    "aoliu":   {"kw": "经典⒐肖王", "field": "aoliu_zodiac9",   "seg": 3000},
    "jinduo":  {"kw": "无错九肖",   "field": "jinduo_zodiac9",  "seg": 1500},
    "jihua":   {"kw": "九肖特王",   "field": "jihua_zodiac9",   "seg": 3000},
    "aoliu6":  {"kw": "精准九肖",   "field": "aoliu6_zodiac9",  "seg": 6000},
    "lianmeng":{"kw": "无错九肖",   "field": "lianmeng_zodiac9","seg": 1000},
    "dasan":   {"kw": "无敌九肖",   "field": "dasan_zodiac9",   "seg": 3000},
    "sijiu49": {"kw": "⑨肖",       "field": "sijiu49_zodiac9", "seg": 4000,
                "pat": re.compile(r'(\d{3})期⑨肖[^' + Z + r']*([' + Z + r']{9})')},
}

# 通用正则：X期 后跟 9 个生肖（可带【】或直接），占位（更新/内幕/？）自然不匹配
PAT = re.compile(r'(\d{3})期[;:：]\s*(?:⑨|九)?肖?\s*[【\[（(]?([' + Z + r']{9})[】\]）)]?')


def period_to_date(period):
    return (date(2026, 5, 4) + timedelta(days=period - 124)).strftime("%Y-%m-%d")


def extract_jiuxiao(key):
    """从页面文本提取 (period, zodiac9) 列表，倒序去重。"""
    cfg = SITES[key]
    path = os.path.join(TXT_DIR, f"probe_{key}.txt")
    if not os.path.exists(path):
        return [], f"文件不存在 {path}"
    text = open(path, encoding="utf-8").read()
    if len(text) < 100:
        return [], f"文本过短({len(text)}字)，疑似验证码页"
    idx = text.find(cfg["kw"])
    if idx == -1:
        return [], f"未找到栏目「{cfg['kw']}」"
    seg = text[idx:idx + cfg["seg"]]
    pat = cfg.get("pat", PAT)
    results = []
    seen = set()
    for m in pat.finditer(seg):
        p = int(m.group(1))
        zs = m.group(2)
        # 过滤占位（9生肖里有重复或含非生肖说明数据异常，但9生肖本来就可能重复？不会，生肖唯一）
        if p in seen:
            continue
        if set(zs) <= set(Z) and len(zs) == 9:
            seen.add(p)
            results.append((p, zs))
    results.sort(key=lambda x: -x[0])
    return results, None


def main(dry_run=True):
    db = sqlite3.connect(DB)
    total = 0
    for key in SITES:
        cfg = SITES[key]
        results, err = extract_jiuxiao(key)
        if err:
            print(f"[{key}] {err}")
            continue
        print(f"[{key}] {cfg['field']} 提取 {len(results)} 期")
        if dry_run:
            for p, zs in results:
                print(f"    {p}期 -> {period_to_date(p)}  {zs}")
            continue
        n = 0
        for p, zs in results:
            dd = period_to_date(p)
            db.execute(
                f"INSERT INTO multi_group_summary3 (draw_date, period, {cfg['field']}) "
                f"VALUES (?, ?, ?) "
                f"ON CONFLICT(draw_date) DO UPDATE SET {cfg['field']}=excluded.{cfg['field']}, period=excluded.period",
                (dd, f"{p}期", zs),
            )
            n += 1
        db.commit()
        total += n
        print(f"    入库 {n} 期")
    if not dry_run:
        db.commit()
        print(f"\n总入库 {total} 期")
    db.close()


if __name__ == "__main__":
    import sys
    dry = "--write" not in sys.argv
    main(dry_run=dry)
