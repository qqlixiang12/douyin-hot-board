# -*- coding: utf-8 -*-
"""数据库层自检：临时库跑全流程，真实库只读校验。"""
import os
import sys
import tempfile
import time

tmp = os.path.join(tempfile.gettempdir(), "board_test_%d.db" % int(time.time()))
os.environ["DOUYIN_BOARD_DB"] = tmp
sys.path.insert(0, r"C:\Users\huangHao\Doubao\chats\2026-12-07\new-chat")
import db  # noqa: E402

ok = 0


def check(name, cond, extra=""):
    global ok
    print(("PASS  " if cond else "FAIL  ") + name + (("  <- " + str(extra)) if not cond and extra else ""))
    if cond:
        ok += 1
    else:
        raise SystemExit("自检失败：" + name)


db.init_db()
check("建库文件", os.path.exists(tmp), tmp)

import sqlite3  # noqa: E402
con = sqlite3.connect(tmp)
tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
con.close()
check("三张表齐全", {"videos", "submissions", "publish_queue"} <= tables, tables)

# videos 插入 + 更新 + 列表
db.upsert_video({"id": "v1", "title": "标题A", "track": "美食", "status": "generated",
                 "file": "v1.mp4", "duration": 12.3, "platform_job": "job-1",
                 "tags": ["#a", "#b"], "script": "一句；两句"})
db.upsert_video({"id": "v2", "title": "标题B", "status": "failed", "error": "队列满", "tags": []})
vids = db.list_videos()
check("插入两条", len(vids) == 2, len(vids))
check("tags 往返为列表", vids[-1]["tags"] == ["#a", "#b"] or vids[0]["tags"] == ["#a", "#b"], vids)
check("中文不乱码", any(v["title"] == "标题A" for v in vids))

db.upsert_video({"id": "v1", "title": "标题A改", "track": "美食", "status": "generated",
                 "file": "v1.mp4", "duration": 12.3, "platform_job": "job-1", "tags": ["#a"]})
vids = db.list_videos()
check("按 id 覆盖不新增", len(vids) == 2, len(vids))
check("更新生效", [v for v in vids if v["id"] == "v1"][0]["title"] == "标题A改")

db.mark_published(["v1"])
check("标记已发布", db.list_videos()[0]["publish"] == "published" or
      [v for v in db.list_videos() if v["id"] == "v1"][0]["publish"] == "published")

# submissions
db.add_submission({"id": "s1", "platform_job": "job-1", "title": "标题A", "track": "美食",
                   "script": "脚本", "tags": ["#a"], "style": "healing", "shots": 4,
                   "seconds": 5, "status": "generating"})
check("提交写入", db.get_submission("s1")["status"] == "generating")
db.update_submission("s1", status="done", file="s1.mp4", finished_at=int(time.time()))
sub = db.get_submission("s1")
check("提交更新", sub["status"] == "done" and sub["file"] == "s1.mp4")
check("按状态过滤", len(db.list_submissions("done")) == 1 and len(db.list_submissions("deleted")) == 0)

# publish_queue
db.enqueue_publish(["v1", "v2"])
q = db.queue_stats()
check("入队计数", q["total"] == 2 and q["queued"] == 2, q)

# 删除
db.delete_videos(["v1"])
check("删除视频", len(db.list_videos()) == 1)
db.delete_videos([])
check("空删除不报错", len(db.list_videos()) == 1)

# 迁移幂等：临时库已有数据，不应重复导入
db.migrate_from_json({"videos": r"C:\Users\huangHao\Doubao\chats\2026-12-07\new-chat\videos.json",
                      "submissions": r"C:\Users\huangHao\Doubao\chats\2026-12-07\new-chat\submissions.json"})
check("非空库不重复迁移", len(db.list_videos()) == 1, len(db.list_videos()))

# 并发写：20 线程同时写，不应报错或丢数据
import threading  # noqa: E402
errs = []


def writer(i):
    try:
        db.upsert_video({"id": "c%d" % i, "title": "并发%d" % i})
    except Exception as e:  # noqa: BLE001
        errs.append(e)


ts = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
[t.start() for t in ts]
[t.join() for t in ts]
check("20 线程并发写无异常", not errs, errs[:2])
check("并发写 20 条都在", len([v for v in db.list_videos() if v["id"].startswith("c")]) == 20)

print("\n临时库自检通过 %d 项" % ok)

# 真实库只读校验
os.environ["DOUYIN_BOARD_DB"] = r"C:\Users\huangHao\Doubao\chats\2026-12-07\new-chat\board.db"
import importlib  # noqa: E402
importlib.reload(db)
real = db.list_videos()
subs = db.list_submissions()
print("真实库：视频 %d 条 / 提交 %d 条" % (len(real), len(subs)))
assert real and all(v["id"] for v in real), "真实库视频缺 id"
assert all(isinstance(v["tags"], list) for v in real), "tags 不是列表"
assert all(v["status"] for v in real), "存在空状态"
assert subs and all(s["platform_job"] for s in subs), "提交缺平台任务号"
print("真实库字段校验通过")
print("首条：", {k: real[0][k] for k in ("id", "title", "status", "platform_job", "duration")})

os.remove(tmp)
for ext in ("-wal", "-shm"):
    p = tmp + ext
    if os.path.exists(p):
        os.remove(p)
print("临时库已清理")
