# -*- coding: utf-8 -*-
"""新增「大小单双」顶层菜单（/sizedanshuang），插在多组汇总3(sort=18)之后、九肖之前。"""
import sqlite3

db = sqlite3.connect('data/number_warning.db')
db.row_factory = sqlite3.Row

# 1. 腾位：九肖 19->20，命中走势 20->21，下单 21->22（从大到小改，避免 sort 冲突）
db.execute("UPDATE sys_menu SET sort=22 WHERE path='/realorder'")
db.execute("UPDATE sys_menu SET sort=21 WHERE path='/hittrend'")
db.execute("UPDATE sys_menu SET sort=20 WHERE path='/jiuxiao'")

# 2. 插入大小单双菜单 sort=19
cur = db.execute("SELECT id FROM sys_menu WHERE path='/sizedanshuang'").fetchone()
if cur:
    menu_id = cur['id']
    print(f"菜单已存在 id={menu_id}")
else:
    cur = db.execute(
        "INSERT INTO sys_menu (parent_id, menu_name, menu_type, path, perms, sort) VALUES (0, '大小单双', 1, '/sizedanshuang', '', 19)"
    )
    menu_id = cur.lastrowid
    print(f"新增菜单 id={menu_id}")

# 3. 授权给超管 role_id=1
db.execute("INSERT OR IGNORE INTO sys_role_menu (role_id, menu_id) VALUES (1, ?)", (menu_id,))

db.commit()

# 验证
print("\n=== 调整后顶层菜单 ===\n")
for m in db.execute("SELECT id, menu_name, path, sort FROM sys_menu WHERE parent_id=0 ORDER BY sort"):
    print(f"id={m['id']:3d} sort={m['sort']:3d} path={m['path']:20s} {m['menu_name']}")
db.close()
