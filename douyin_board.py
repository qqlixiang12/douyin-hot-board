# -*- coding: utf-8 -*-
"""
抖音热点看板 · 本地实时数据服务
------------------------------------------------------------
作用：
  1. 每 60 秒拉取一次抖音网页版「热榜」公开接口（实时榜单）
  2. 在 http://127.0.0.1:8765 上托管看板页面 + 数据接口，浏览器不跨域
  3. 看板打开后自动轮询 /api/hot，实现实时自动刷新

运行：双击「启动看板.cmd」，或在本目录执行  python douyin_board.py
停止：Ctrl + C，或直接关掉窗口
"""

import json
import mimetypes
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_FILE = os.path.join(BASE_DIR, "抖音数据看板.html")

# ===== 账号配置 =====
ACCOUNT = {"douyin_id": "380094934"}
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")  # 登录态存放目录（只在本机）
DOUYIN_HOME = "https://www.douyin.com/"

# ===== 视频成果（数据存 SQLite，见 db.py；这两个路径只用于首次迁移）=====
VIDEOS_FILE = os.path.join(BASE_DIR, "videos.json")
QUEUE_FILE = os.path.join(BASE_DIR, "publish_queue.json")
MEDIA_DIR = os.path.join(BASE_DIR, "media")

# ===== 聚光灯短剧平台（出片）=====
PLATFORM_CFG_FILE = os.path.join(BASE_DIR, "platform.json")
SUBMISSIONS_FILE = os.path.join(BASE_DIR, "submissions.json")
PLATFORM_DEFAULT = {
    "home": "http://127.0.0.1:5175",
    "session_file": "",
    "style": "healing",
    "shots": 3,
    "seconds": 6,
}
STYLE_LABELS = {
    "ancient": "古风仙侠", "comedy": "沙雕搞笑", "family": "亲情温情", "healing": "治愈都市",
    "hot": "热血燃向", "scifi": "科幻未来", "suspense": "悬疑惊悚", "workplace": "职场爽剧",
}
STYLE_LOOKS = {
    "ancient": "水墨质感，雾气与月光，丝绸般的柔光",
    "comedy": "明亮扁平色块，夸张表情，广角",
    "family": "柔和夕照，暖光，浅景深",
    "healing": "电影感暖灯光，柔和虚化，胶片颗粒，轻微呼吸感",
    "hot": "动感机位，强轮廓光，高饱和橙红",
    "scifi": "冷色调未来感，金属与冷光",
    "suspense": "低调布光，深阴影，压迫感构图",
    "workplace": "冷白写字楼光，利落构图",
}

HOT_URL = "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/"
INTERVAL = 60  # 秒
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Referer": "https://www.douyin.com/",
    "Accept": "application/json, text/plain, */*",
}

STATE = {"words": [], "active_time": "", "fetched_at": 0, "error": ""}
LOCK = threading.Lock()


LOG_FILE = os.path.join(BASE_DIR, "logs", "board.log")


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    # 后台常驻（pythonw 无窗口）时靠这个文件看日志；超过 2MB 只留后半
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
            with open(LOG_FILE, "r", encoding="utf-8", errors="ignore") as f:
                tail = f.readlines()[-2000:]
            with open(LOG_FILE, "w", encoding="utf-8") as f:
                f.writelines(tail)
    except Exception:  # noqa: BLE001
        pass


def fetch_hot():
    """拉一次热榜，返回 (words, active_time)；失败抛异常。"""
    req = urllib.request.Request(HOT_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if data.get("status_code") not in (0, None):
        raise RuntimeError("接口返回 status_code=%s" % data.get("status_code"))
    words = []
    for i, w in enumerate(data.get("word_list") or []):
        words.append({
            "word": w.get("word", ""),
            "hot": w.get("hot_value", 0),
            "label": w.get("label", 0),
            "rank": i + 1,
        })
    if not words:
        raise RuntimeError("接口返回空榜单")
    return words, data.get("active_time", "")


def refresh_loop():
    while True:
        try:
            words, active = fetch_hot()
            with LOCK:
                STATE["words"] = words
                STATE["active_time"] = active
                STATE["fetched_at"] = time.time()
                STATE["error"] = ""
            log("已更新 %d 条 · 榜单时间 %s" % (len(words), active))
        except Exception as exc:  # noqa: BLE001
            with LOCK:
                STATE["error"] = str(exc)
            log("拉取失败：%s（%d 秒后重试）" % (exc, INTERVAL))
        time.sleep(INTERVAL)


BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Users\%s\AppData\Local\Google\Chrome\Application\chrome.exe" % os.environ.get("USERNAME", ""),
]


def find_browser():
    for p in BROWSER_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def profile_ready():
    """独立的浏览器配置目录里是否已经存在登录态（首次扫码后即存在）。"""
    return os.path.isdir(os.path.join(PROFILE_DIR, "Default"))


def open_douyin():
    """用独立配置目录打开抖音：首次扫码，之后复用同一份登录态。"""
    os.makedirs(PROFILE_DIR, exist_ok=True)
    exe = find_browser()
    if exe:
        subprocess.Popen([exe, "--user-data-dir=" + PROFILE_DIR, "--new-window", DOUYIN_HOME])
        return True
    webbrowser.open(DOUYIN_HOME)
    return False


# ============ 聚光灯短剧平台：登录态 / 提交 / 删除 ============
def read_json(path, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:  # noqa: BLE001
        pass
    return default


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def platform_cfg():
    cfg = dict(PLATFORM_DEFAULT)
    cfg.update(read_json(PLATFORM_CFG_FILE, {}) or {})
    cfg["home"] = (cfg.get("home") or PLATFORM_DEFAULT["home"]).rstrip("/")
    return cfg


def platform_cookie():
    """从技能目录的会话文件里取 cookie；口令不落盘，也不存在看板里。"""
    p = platform_cfg().get("session_file") or ""
    if not p or not os.path.exists(p):
        return ""
    return (read_json(p, {}) or {}).get("cookie") or ""


def platform_req(path, method="GET", body=None, timeout=60):
    cfg = platform_cfg()
    headers = {"User-Agent": HEADERS["User-Agent"], "Accept": "application/json"}
    ck = platform_cookie()
    if ck:
        headers["Cookie"] = ck
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(cfg["home"] + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": "平台接口 HTTP %s" % exc.code}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "连不上平台（%s）：%s" % (cfg["home"], exc)}
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "平台返回的不是 JSON，多半是登录态过期"}


def build_platform_prompt(title, script_text, style, brief=""):
    """和技能里同一套模板：一镜一句、锁人锁场景、只留两层文字、不念数字。"""
    look = STYLE_LOOKS.get(style, STYLE_LOOKS["healing"])
    if (brief or "").strip():
        core = ("剧本需求（导演简报，只用它的情绪线与画面感）：%s\n"
                "分镜规则：按上面的情绪推进拆镜，一镜一句短口播，不补充解释，不念数字、英文、价格、转化率。\n"
                % (brief.strip()[:1500]))
    else:
        raw = (script_text or "").replace("；", "\n").replace("。", "。\n")
        lines = [x.strip() for x in raw.split("\n") if x.strip()][:6] or ["（空脚本）"]
        core = ("故事线（共 %d 镜，一镜一句，不要加旁白）：%s。\n"
                "口播硬约束：每镜只念本镜那一句，不补充解释，不念数字、英文、价格、转化率之类的数据。\n"
                % (len(lines), "；".join(lines)))
    return (
        "主题：%s。\n%s"
        "人物与场景锁定（以本段为准，覆盖简报里对该人物的任何其他描述）：同一位 28 岁中国女性，黑色长直发，"
        "米色长款大衣、白色高领内搭；同一条城市老街、同一个雪夜、同一盏暖色路灯；各镜服装、发型、光线必须一致，"
        "不能换人、换场景、换天气；不要出现人物姓名、品牌 logo、真实姓名。\n"
        "文字规则（硬性）：视频画面里不要出现任何文字——不要字幕、不要标题、不要字卡、不要水印、不要 logo、"
        "不要数字，也不要模仿字幕条的黑色描边字；所有字幕由后期统一添加。画面必须干净，只有人和场景。\n"
        "Negative prompt: no text, no letters, no Chinese characters, no subtitles, no captions, no title card, "
        "no watermark, no logo, no UI overlay.\n"
        "画面风格：%s（只影响色调与镜头质感），竖屏 9:16。"
    ) % (title, core, look)


def find_final_video(job_dir, final):
    v = (final or {}).get("video") or ""
    if v and os.path.isfile(v):
        return v
    if v and job_dir and v.startswith("/media/"):
        parts = [p for p in v.split("/") if p]
        if len(parts) > 3:
            cand = os.path.join(job_dir, *parts[3:])
            if os.path.isfile(cand):
                return cand
    if not job_dir or not os.path.isdir(job_dir):
        return ""
    hits = []
    for root, _dirs, names in os.walk(job_dir):
        for n in names:
            if n.lower().endswith(".mp4"):
                hits.append(os.path.join(root, n))
    if not hits:
        return ""
    keyed = [p for p in hits if any(k in os.path.basename(p).lower() for k in ("成片", "final", "output"))]
    pool = keyed or [p for p in hits if "shot" not in os.path.basename(p).lower()] or hits
    return max(pool, key=os.path.getsize)


def add_video_record(rec):
    """写一条视频成果（按 id 覆盖）。"""
    return db.upsert_video(rec)


def poll_submissions():
    """后台把已提交的平台任务收回来：出片就落盘并在看板显示，失败就标红。"""
    while True:
        try:
            subs = db.list_submissions()
            for s in subs:
                if s.get("status") in ("done", "failed", "deleted"):
                    continue
                pid = s.get("platform_job")
                if not pid:
                    continue
                d = platform_req("/api/jobs/" + pid, timeout=25)
                if "status" not in d:
                    continue
                st = d.get("status")
                if st == "done":
                    p = platform_req("/api/jobs/%s/path" % pid, timeout=20)
                    src = find_final_video(p.get("path") or "", d.get("final"))
                    if not src:
                        s["status"] = "failed"
                        s["error"] = "平台显示完成但没找到成片文件"
                        db.update_submission(s["id"], status="failed", error=s["error"])
                        continue
                    os.makedirs(MEDIA_DIR, exist_ok=True)
                    name = s["id"] + ".mp4"
                    shutil.copy2(src, os.path.join(MEDIA_DIR, name))
                    db.update_submission(s["id"], status="done", file=name,
                                         finished_at=int(time.time()))
                    add_video_record({
                        "id": s["id"], "title": s.get("title", ""), "track": s.get("track", ""),
                        "status": "generated", "file": name,
                        "duration": round(float((d.get("final") or {}).get("duration")
                                                 or int(s.get("seconds", 6)) * int(s.get("shots", 3))), 1),
                        "platform_job": pid, "publish": "", "script": s.get("script", ""),
                        "tags": s.get("tags", []), "created_at": s.get("created_at") or int(time.time()),
                        "updated_at": int(time.time()),
                    })
                    log("收片完成 %s -> %s" % (pid, name))
                elif st in ("failed", "cancelled"):
                    err = d.get("error") or "平台返回失败"
                    db.update_submission(s["id"], status="failed", error=err)
                    add_video_record({
                        "id": s["id"], "title": s.get("title", ""), "track": s.get("track", ""),
                        "status": "failed", "file": "", "platform_job": pid,
                        "error": err, "script": s.get("script", ""),
                        "tags": s.get("tags", []), "created_at": s.get("created_at") or int(time.time()),
                        "updated_at": int(time.time()),
                    })
                    log("出片失败 %s：%s" % (pid, err))
                else:
                    stage = d.get("stage", "")
                    if s.get("stage") != stage:
                        db.update_submission(s["id"], stage=stage)
        except Exception as exc:  # noqa: BLE001
            log("收片轮询异常：%s" % exc)
        time.sleep(15)


class Handler(BaseHTTPRequestHandler):
    server_version = "DouyinBoard/1.0"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = self.path.split("?")[0]

        if path in ("/", "/index.html", "/board"):
            if not os.path.exists(HTML_FILE):
                return self._send(500, "找不到 抖音数据看板.html，请把本脚本和网页放在同一目录",
                                  "text/plain; charset=utf-8")
            with open(HTML_FILE, "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")

        if path == "/api/hot":
            with LOCK:
                payload = {
                    "ok": bool(STATE["words"]),
                    "active_time": STATE["active_time"],
                    "fetched_at": STATE["fetched_at"],
                    "interval": INTERVAL,
                    "error": STATE["error"],
                    "words": STATE["words"],
                }
            return self._send(200, json.dumps(payload, ensure_ascii=False))

        if path == "/api/health":
            with LOCK:
                return self._send(200, json.dumps({"ok": bool(STATE["words"]),
                                                   "fetched_at": STATE["fetched_at"]},
                                                  ensure_ascii=False))

        if path == "/api/account":
            return self._send(200, json.dumps({
                "ok": True,
                "douyin_id": ACCOUNT["douyin_id"],
                "logged_in": profile_ready(),
                "browser": os.path.basename(find_browser() or ""),
            }, ensure_ascii=False))

        if path == "/api/open-douyin":
            try:
                used_profile = open_douyin()
                return self._send(200, json.dumps({
                    "ok": True,
                    "reused_profile": used_profile,
                    "first_time": not profile_ready(),
                }, ensure_ascii=False))
            except Exception as exc:  # noqa: BLE001
                return self._send(200, json.dumps({"ok": False, "error": str(exc)},
                                                  ensure_ascii=False))

        if path == "/api/videos":
            return self._send(200, json.dumps(self._videos(), ensure_ascii=False))

        if path == "/api/platform/status":
            cfg = platform_cfg()
            ck = platform_cookie()
            out = {"ok": True, "home": cfg["home"], "logged_in": bool(ck),
                   "style": cfg.get("style"), "style_label": STYLE_LABELS.get(cfg.get("style"), ""),
                   "shots": cfg.get("shots"), "seconds": cfg.get("seconds"), "running": 0}
            if ck:
                h = platform_req("/api/health", timeout=12)
                out["models"] = {"text": h.get("text_model"), "image": h.get("img_model"),
                                 "video": h.get("agnes_model"), "ffmpeg": bool(h.get("ffmpeg_ok"))}
                lst = platform_req("/api/jobs", timeout=12)
                if isinstance(lst, list):
                    out["running"] = len([x for x in lst if x.get("status") == "running"])
                elif isinstance(lst, dict) and isinstance(lst.get("jobs"), list):
                    out["running"] = len([x for x in lst["jobs"] if x.get("status") == "running"])
            return self._send(200, json.dumps(out, ensure_ascii=False))

        if path == "/api/submissions":
            return self._send(200, json.dumps(db.list_submissions(), ensure_ascii=False))

        if path.startswith("/media/"):
            name = urllib.parse.unquote(path[len("/media/"):])
            target = os.path.abspath(os.path.join(MEDIA_DIR, name))
            if not target.startswith(os.path.abspath(MEDIA_DIR)) or not os.path.isfile(target):
                return self._send(404, "media not found", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
            with open(target, "rb") as f:
                data = f.read()
            return self._send(200, data, ctype)

        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")

        return self._send(404, json.dumps({"ok": False, "error": "not found"}, ensure_ascii=False))

    def _videos(self):
        items = db.list_videos()
        for it in items:
            name = it.get("file") or ""
            it["exists"] = bool(name) and os.path.isfile(os.path.join(MEDIA_DIR, name))
            it["url"] = ("/media/" + urllib.parse.quote(name)) if it["exists"] else ""
        return {"ok": True, "videos": items, "count": len(items)}

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            payload = {}

        if path == "/api/publish":
            ids = payload.get("ids") or []
            if not ids:
                return self._send(200, json.dumps({"ok": False, "error": "没有选择视频"}, ensure_ascii=False))
            db.enqueue_publish(ids)
            q = db.queue_stats()
            return self._send(200, json.dumps({"ok": True, "queued": len(ids), "total": q["total"]},
                                              ensure_ascii=False))

        # ---- 提示词优化（借平台的大模型改脚本）----
        if path == "/api/optimize":
            text = (payload.get("text") or "").strip()
            if not text:
                return self._send(200, json.dumps({"ok": False, "error": "没有可优化的文本"}, ensure_ascii=False))
            if not platform_cookie():
                return self._send(200, json.dumps(
                    {"ok": False, "error": "平台未登录：先跑一次 pipeline.py login"}, ensure_ascii=False))
            cfg = platform_cfg()
            OPT_LOCK = ("\n（改写时不要更换人物与场景：同一位 28 岁中国女性，黑色长直发，米色长款大衣；"
                        "同一条城市雪夜老街、同一盏暖色路灯；不要新增人物姓名、品牌与数据。）")
            r = platform_req("/api/optimize", "POST",
                             {"text": text + OPT_LOCK, "style": payload.get("style") or cfg.get("style") or "healing"},
                             timeout=120)
            if r.get("ok") and r.get("text"):
                return self._send(200, json.dumps({"ok": True, "text": r["text"]}, ensure_ascii=False))
            return self._send(200, json.dumps({"ok": False, "error": r.get("error") or r.get("msg") or "优化失败"},
                                              ensure_ascii=False))

        # ---- 脚本提交到聚光灯出片 ----
        if path == "/api/platform/submit":
            title = (payload.get("title") or "").strip()
            script = (payload.get("script") or "").strip()
            if not title or not script:
                return self._send(200, json.dumps({"ok": False, "error": "标题和脚本都要有"}, ensure_ascii=False))
            if not platform_cookie():
                return self._send(200, json.dumps(
                    {"ok": False, "error": "平台未登录：先跑一次 pipeline.py login"}, ensure_ascii=False))
            cfg = platform_cfg()
            style = payload.get("style") or cfg.get("style") or "healing"
            shots = int(payload.get("shots") or cfg.get("shots") or 3)
            seconds = int(payload.get("seconds") or cfg.get("seconds") or 6)
            shots = max(1, min(6, shots))
            seconds = max(4, min(12, seconds))
            body = {
                "prompt": build_platform_prompt(title, script, style, payload.get("brief") or ""),
                "shots": shots, "seconds": seconds, "ratio": "9:16", "size": "720P",
                "style": style, "reuse_video": False,
            }
            r = platform_req("/api/jobs", "POST", body, timeout=60)
            pid = r.get("id")
            if not pid:
                return self._send(200, json.dumps(
                    {"ok": False, "error": r.get("error") or "平台没返回任务号"}, ensure_ascii=False))
            sid = "s" + time.strftime("%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
            db.add_submission({
                "id": sid, "platform_job": pid, "title": title, "track": payload.get("track", ""),
                "script": script, "brief": payload.get("brief") or "", "tags": payload.get("tags") or [], "style": style,
                "shots": shots, "seconds": seconds, "status": "generating",
                "created_at": int(time.time()),
            })
            return self._send(200, json.dumps({"ok": True, "platform_job": pid, "id": sid,
                                               "url": "%s/?job=%s" % (cfg["home"], pid)}, ensure_ascii=False))

        # ---- 删除视频（同时删平台任务）----
        if path == "/api/videos/delete":
            items = db.list_videos()
            subs = db.list_submissions()
            sub_map = {s.get("id"): s for s in subs}
            if payload.get("all"):
                targets = list(items)
            else:
                ids = set(payload.get("ids") or [])
                targets = [x for x in items if x.get("id") in ids]
                # 还在出片的提交：没有视频记录，只删平台任务
                seen = {x.get("id") for x in targets}
                for s in subs:
                    if s.get("id") in ids and s.get("id") not in seen and s.get("platform_job"):
                        targets.append({"id": s["id"], "platform_job": s["platform_job"], "file": ""})
                        seen.add(s["id"])
            if not targets:
                return self._send(200, json.dumps({"ok": False, "error": "没有选中要删除的视频"}, ensure_ascii=False))
            done_ids, results = set(), []
            for it in targets:
                vid = it.get("id")
                pid = it.get("platform_job") or (sub_map.get(vid) or {}).get("platform_job") or ""
                plat, note = "skipped", ""
                if pid:
                    r = platform_req("/api/jobs/" + pid, "DELETE", timeout=30)
                    plat = "failed" if isinstance(r, dict) and r.get("error") else "deleted"
                    note = (r.get("error") or "") if plat == "failed" else ""
                f = it.get("file") or ""
                if f:
                    fp = os.path.abspath(os.path.join(MEDIA_DIR, f))
                    if fp.startswith(os.path.abspath(MEDIA_DIR)) and os.path.isfile(fp):
                        try:
                            os.remove(fp)
                        except Exception:  # noqa: BLE001
                            pass
                done_ids.add(vid)
                results.append({"id": vid, "platform": plat, "platform_job": pid, "note": note})
                if vid in sub_map:
                    db.update_submission(vid, status="deleted")
            db.delete_videos(list(done_ids))
            return self._send(200, json.dumps({"ok": True, "deleted": len(done_ids), "results": results},
                                              ensure_ascii=False))

        return self._send(404, json.dumps({"ok": False, "error": "not found"}, ensure_ascii=False))

    def log_message(self, fmt, *args):
        pass  # 静音默认访问日志


def backup_loop():
    """每小时检查一次，每天留一份数据库备份（保留最近 14 天）。"""
    while True:
        try:
            name = db.backup()
            if name:
                log("数据库已备份：backups/%s" % name)
        except Exception as exc:  # noqa: BLE001
            log("数据库备份失败：%s" % exc)
        time.sleep(3600)


def running_port():
    """已有实例在跑时返回它的端口，避免重复起进程（开机自启 + 手动双击会撞车）。"""
    for p in range(8765, 8776):
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % p, timeout=0.8) as r:
                if b"fetched_at" in r.read(300):
                    return p
        except Exception:  # noqa: BLE001
            continue
    return 0


def main():
    p0 = running_port()
    if p0:
        url0 = "http://127.0.0.1:%d/" % p0
        log("看板已在运行：%s（不再重复启动）" % url0)
        webbrowser.open(url0)
        return
    os.makedirs(MEDIA_DIR, exist_ok=True)
    db.init_db()
    moved = db.migrate_from_json()
    print("=" * 56)
    print(" 抖音热点看板 · 实时数据服务")
    print(" 数据源：抖音网页版热榜公开接口（每 %d 秒刷新）" % INTERVAL)
    print(" 数据库：%s（SQLite）" % db.DB_PATH)
    print("=" * 56)
    if moved["videos"] or moved["submissions"]:
        log("已从旧 JSON 迁移：视频 %d 条、提交 %d 条" % (moved["videos"], moved["submissions"]))
    log("现有 视频 %d 条 / 提交 %d 条" % (db.count_videos(), len(db.list_submissions())))
    try:
        name = db.backup()
        if name:
            log("数据库已备份：backups/%s" % name)
    except Exception as exc:  # noqa: BLE001
        log("数据库备份失败：%s" % exc)

    log("首次拉取榜单…")
    try:
        words, active = fetch_hot()
        with LOCK:
            STATE["words"] = words
            STATE["active_time"] = active
            STATE["fetched_at"] = time.time()
        log("成功 %d 条 · 榜单时间 %s" % (len(words), active))
    except Exception as exc:  # noqa: BLE001
        log("首次拉取失败：%s（服务照常启动，后台自动重试）" % exc)

    threading.Thread(target=refresh_loop, daemon=True).start()
    threading.Thread(target=poll_submissions, daemon=True).start()
    threading.Thread(target=backup_loop, daemon=True).start()

    port = 8765
    httpd = None
    for p in range(8765, 8776):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        log("8765-8775 端口都被占用，请关闭占用程序后重试")
        input("按回车退出…")
        return

    url = "http://127.0.0.1:%d/" % port
    log("服务已启动：%s" % url)
    log("保持本窗口打开，关闭窗口即停止刷新。按 Ctrl+C 退出。")

    threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("已停止")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()