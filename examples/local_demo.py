"""在本地裸仓库上跑一遍: 写三次, 再按历史读回 (README 终端卡的输出就来自它)"""

import json
import os
import tempfile

from hx_git_db import make_database

bare = tempfile.mkdtemp() + "/data.git"
os.system(f"git init -q --bare {bare}")
URL = "file://" + bare

for _ in range(3):
    with make_database(URL, "data") as db:
        with db.open("stats.json") as f:
            d = f.read_json() if f.read() else {}
            d["count"] = n = d.get("count", 0) + 1
            f.write_json(d)
        db.set_raw_commit_msg(f"[feat] count={n}")

with make_database(URL, "data", partial=True) as db:
    for e in db.log(n=3):
        print(e.sha[:7], e.subject, e.files)
    old = db.read_at("HEAD~2", "stats.json")
    print("HEAD~2:", json.loads(old))
