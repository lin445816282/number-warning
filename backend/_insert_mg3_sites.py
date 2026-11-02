# -*- coding: utf-8 -*-
"""插入多组汇总3 的 5 个无验证码站到 predict_site_config。"""
import sqlite3
import datetime

now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
sites = [
    ('aoliu', '澳刘', '澳刘', 'https://y8d2-k7p6n4.a3p7m2h8t.dev:2028/#49300qx'),
    ('jinduo', '金多', '金多', 'https://jfhmkugg8d.jdhsdghdg.dev:2028/#49233qx'),
    ('jihua', '计划', '计划', 'https://j6t0-b5y8m2.t2x7f1c9d.dev:2028/#49529pc'),
    ('aoliu6', '澳六', '澳六', 'https://k8f1-j4c6y9.b5c0t3y7d.dev:2028/#24849qx'),
    ('lianmeng', '联盟', '联盟', 'https://01492233dha1009.01491122a.app:2026/01491122.app#dibu18'),
]

db = sqlite3.connect('data/number_warning.db')
for sk, sn, fam, url in sites:
    db.execute(
        'INSERT OR REPLACE INTO predict_site_config '
        '(site_key, site_name, family, url, parser_type, enabled, fetch_time, create_time, update_time) '
        'VALUES (?,?,?,?,?,?,?,?,?)',
        (sk, sn, fam, url, 'auto', 1, '16:00', now, now),
    )
db.commit()
cur = db.execute(
    "SELECT site_key, site_name, url FROM predict_site_config "
    "WHERE site_key IN ('aoliu','jinduo','jihua','aoliu6','lianmeng')"
).fetchall()
for r in cur:
    print(r)
print('插入', len(cur), '条')
db.close()
