# -*- coding: utf-8 -*-
"""
抖音热点看板 · 本地数据库层（SQLite）

三张表：
  videos         视频成果（成片、状态、平台任务号、脚本、标签）
  submissions    提交到聚光灯平台的出片任务与进度
  publish_queue  发送抖音的入队记录

设计要点：
  - 只依赖标准库，单文件 database，第一次运行自动建表
  - 每次操作开短连接（WAL 模式），后台收片线程与 HTTP 线程并发安全
  - 读完的字段结构与前端、接口完全一致，页面不需要改
  - 旧的 videos.json / submissions.json 在首次启动时自动迁移进表
"""

import json
import os
import sqlite3
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DOUYIN_BOARD_DB") or os.path.join(BASE_DIR, "board.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
  id            TEXT PRIMARY KEY,
  title         TEXT DEFAULT '',
  track         TEXT DEFAULT '',
  status        TEXT DEFAULT '',
  file          TEXT DEFAULT '',
  duration      REAL DEFAULT 0,
  platform_job  TEXT DEFAULT '',
  publish       TEXT DEFAULT '',
  script        TEXT DEFAULT '',
  tags          TEXT DEFAULT '[]',
  error         TEXT DEFAULT '',
  attempts      INTEGER DEFAULT 0,
  created_at    INTEGER DEFAULT 0,
  updated_at    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_videos_updated ON videos(updated_at DESC);

CREATE TABLE IF NOT EXISTS submissions (
  id            TEXT PRIMARY KEY,
  platform_job  TEXT DEFAULT '',
  title         TEXT DEFAULT '',
  track         TEXT DEFAULT '',
  script        TEXT DEFAULT '',
  brief         TEXT DEFAULT '',
  tags          TEXT DEFAULT '[]',
  style         TEXT DEFAULT '',
  shots         INTEGER DEFAULT 3,
  seconds       INTEGER DEFAULT 6,
  status        TEXT DEFAULT '',
  stage         TEXT DEFAULT '',
  file          TEXT DEFAULT '',
  error         TEXT DEFAULT '',
  created_at    INTEGER DEFAULT 0,
  finished_at   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_subs_status ON submissions(status);

CREATE TABLE IF NOT EXISTS publish_queue (
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id   TEXT NOT NULL,
  status     TEXT DEFAULT 'queued',
  queued_at  INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_queue_status ON publish_queue(status);
"""

VIDEO_FIELDS = ["id", "title", "track", "status", "file", "duration", "platform_job",
                "publish", "script", "tags", "error", "attempts", "created_at", "updated_at"]
SUB_FIELDS = ["id", "platform_job", "title", "track", "script", "brief", "tags", "style",
              "shots", "seconds", "status", "stage", "file", "error", "created_at", "finished_at"]

NUM_FIELDS = {"duration", "attempts", "created_at", "updated_at", "shots", "seconds", "finished_at"}


def _clean(rec, fields):
    """把缺省值补齐：数值给 0，tags 给合法 JSON，其余给空串，避免表里出现 NULL。"""
    for k in fields:
        v = rec.get(k)
        if v is None:
            rec[k] = "[]" if k == "tags" else (0 if k in NUM_FIELDS else "")
    return rec


def normalize_nulls():
    """把历史数据里的 NULL 归成默认值（幂等）。"""
    con = connect()
    try:
        for table, fields in (("videos", VIDEO_FIELDS), ("submissions", SUB_FIELDS)):
            for k in fields:
                if k == "id":
                    continue
                if k == "tags":
                    con.execute("UPDATE %s SET tags='[]' WHERE tags IS NULL OR tags=''" % table)
                elif k in NUM_FIELDS:
                    con.execute("UPDATE %s SET %s=0 WHERE %s IS NULL" % (table, k, k))
                else:
                    con.execute("UPDATE %s SET %s='' WHERE %s IS NULL" % (table, k, k))
        con.commit()
    finally:
        con.close()


def connect():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init_db():
    con = connect()
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()
    normalize_nulls()


def _loads(raw, default):
    if isinstance(raw, (list, dict)):
        return raw
    try:
        v = json.loads(raw or "null")
        return default if v is None else v
    except Exception:  # noqa: BLE001
        return default


def _video_row(row):
    d = dict(row)
    d["tags"] = _loads(d.get("tags"), [])
    d["duration"] = d.get("duration") or 0
    return d


def _sub_row(row):
    d = dict(row)
    d["tags"] = _loads(d.get("tags"), [])
    return d


# ---------------- videos ----------------
def list_videos():
    con = connect()
    try:
        rows = con.execute("SELECT * FROM videos ORDER BY updated_at DESC, id DESC").fetchall()
        return [_video_row(r) for r in rows]
    finally:
        con.close()


def count_videos():
    con = connect()
    try:
        return con.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    finally:
        con.close()


def upsert_video(rec):
    """按 id 覆盖写入（存在则更新，不存在则插入）。"""
    now = int(time.time())
    rec = dict(rec or {})
    rec.setdefault("id", "")
    if not rec["id"]:
        raise ValueError("video.id 不能为空")
    rec.setdefault("created_at", now)
    rec["updated_at"] = int(rec.get("updated_at") or now)
    if isinstance(rec.get("tags"), (list, dict)):
        rec["tags"] = json.dumps(rec["tags"], ensure_ascii=False)
    _clean(rec, [k for k in VIDEO_FIELDS if k != "id"])
    values = [rec.get(k) for k in VIDEO_FIELDS]
    updates = ", ".join("%s=excluded.%s" % (k, k) for k in VIDEO_FIELDS if k not in ("id", "created_at"))
    con = connect()
    try:
        con.execute(
            "INSERT INTO videos (%s) VALUES (%s) ON CONFLICT(id) DO UPDATE SET %s"
            % (", ".join(VIDEO_FIELDS), ", ".join("?" * len(VIDEO_FIELDS)), updates),
            values,
        )
        con.commit()
    finally:
        con.close()
    return rec["id"]


def delete_videos(ids):
    ids = [i for i in (ids or []) if i]
    if not ids:
        return 0
    con = connect()
    try:
        cur = con.executemany("DELETE FROM videos WHERE id=?", [(i,) for i in ids])
        con.commit()
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(ids)
    finally:
        con.close()


def mark_published(ids, status="published"):
    ids = [i for i in (ids or []) if i]
    if not ids:
        return 0
    con = connect()
    try:
        con.executemany("UPDATE videos SET publish=?, updated_at=? WHERE id=?",
                        [(status, int(time.time()), i) for i in ids])
        con.commit()
        return len(ids)
    finally:
        con.close()


# ---------------- submissions ----------------
def list_submissions(status=None):
    con = connect()
    try:
        if status:
            rows = con.execute("SELECT * FROM submissions WHERE status=? ORDER BY created_at DESC",
                               (status,)).fetchall()
        else:
            rows = con.execute("SELECT * FROM submissions ORDER BY created_at DESC").fetchall()
        return [_sub_row(r) for r in rows]
    finally:
        con.close()


def get_submission(sid):
    con = connect()
    try:
        row = con.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        return _sub_row(row) if row else None
    finally:
        con.close()


def add_submission(rec):
    rec = dict(rec or {})
    if not rec.get("id"):
        raise ValueError("submission.id 不能为空")
    rec.setdefault("created_at", int(time.time()))
    if isinstance(rec.get("tags"), (list, dict)):
        rec["tags"] = json.dumps(rec["tags"], ensure_ascii=False)
    _clean(rec, [k for k in SUB_FIELDS if k != "id"])
    values = [rec.get(k) for k in SUB_FIELDS]
    con = connect()
    try:
        con.execute("INSERT OR REPLACE INTO submissions (%s) VALUES (%s)"
                    % (", ".join(SUB_FIELDS), ", ".join("?" * len(SUB_FIELDS))), values)
        con.commit()
    finally:
        con.close()
    return rec["id"]


def update_submission(sid, **fields):
    if not fields:
        return 0
    if isinstance(fields.get("tags"), (list, dict)):
        fields["tags"] = json.dumps(fields["tags"], ensure_ascii=False)
    keys = [k for k in fields if k in SUB_FIELDS]
    if not keys:
        return 0
    con = connect()
    try:
        cur = con.execute("UPDATE submissions SET %s WHERE id=?"
                          % ", ".join("%s=?" % k for k in keys),
                          [fields[k] for k in keys] + [sid])
        con.commit()
        return cur.rowcount
    finally:
        con.close()


# ---------------- publish_queue ----------------
def enqueue_publish(ids):
    ids = [i for i in (ids or []) if i]
    if not ids:
        return 0
    now = int(time.time())
    con = connect()
    try:
        con.executemany("INSERT INTO publish_queue (video_id, status, queued_at) VALUES (?, 'queued', ?)",
                        [(i, now) for i in ids])
        con.commit()
        return len(ids)
    finally:
        con.close()


def queue_stats():
    con = connect()
    try:
        total = con.execute("SELECT COUNT(*) FROM publish_queue").fetchone()[0]
        waiting = con.execute("SELECT COUNT(*) FROM publish_queue WHERE status='queued'").fetchone()[0]
        return {"total": total, "queued": waiting}
    finally:
        con.close()


# ---------------- 迁移旧 JSON ----------------
def migrate_from_json(json_files=None):
    """把旧的 videos.json / submissions.json 导入表；只在表为空时执行，可重复调用。"""
    base = BASE_DIR
    json_files = json_files or {
        "videos": os.path.join(base, "videos.json"),
        "submissions": os.path.join(base, "submissions.json"),
    }
    moved = {"videos": 0, "submissions": 0, "skipped": []}

    if count_videos() == 0:
        data = _read_json_list(json_files.get("videos"))
        for rec in data:
            if not rec.get("id"):
                continue
            rec.setdefault("created_at", int(rec.get("updated_at") or time.time()))
            upsert_video(rec)
            moved["videos"] += 1
    elif json_files.get("videos") and os.path.exists(json_files["videos"]):
        moved["skipped"].append("videos")

    con = connect()
    try:
        has_subs = con.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
    finally:
        con.close()
    if has_subs == 0:
        for rec in _read_json_list(json_files.get("submissions")):
            if not rec.get("id"):
                continue
            add_submission(rec)
            moved["submissions"] += 1
    elif json_files.get("submissions") and os.path.exists(json_files["submissions"]):
        moved["skipped"].append("submissions")

    return moved


# ---------------- 自动备份 ----------------
BACKUP_DIR = os.path.join(os.path.dirname(DB_PATH), "backups")


def backup(keep=14, force=False):
    """每天备份一次数据库到 backups/，只保留最近 keep 份。返回本次生成的文件名或空串。"""
    if not os.path.exists(DB_PATH):
        return ""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = time.strftime("%Y%m%d", time.localtime())
    existing = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith("board_") and f.endswith(".db"))
    if not force and any(today in f for f in existing):
        return ""
    name = "board_%s.db" % time.strftime("%Y%m%d_%H%M%S", time.localtime())
    dst_path = os.path.join(BACKUP_DIR, name)
    src = sqlite3.connect(DB_PATH, timeout=15)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)          # 官方在线备份：含 WAL 中未落盘的数据，且不锁读
        dst.commit()
    finally:
        dst.close()
        src.close()
    for old in existing[:max(0, len(existing) + 1 - keep)]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old))
        except OSError:
            pass
    return name


def _read_json_list(path):
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:  # noqa: BLE001
        return []
    if isinstance(data, dict):
        data = data.get("videos") or data.get("submissions") or []
    return data if isinstance(data, list) else []


if __name__ == "__main__":
    init_db()
    print("db:", DB_PATH)
    print("migrate:", migrate_from_json())
    print("videos:", count_videos(), "submissions:", len(list_submissions()), "queue:", queue_stats())
