# -*- coding: utf-8 -*-
"""把本机实时热榜写进页面的兜底快照，并同步 index.html 与 dist/index.html。

用法：先启动 douyin_board.py，然后 python refresh_snapshot.py
"""
import json
import os
import re
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(BASE, "抖音数据看板.html")
COPIES = [os.path.join(BASE, "index.html"), os.path.join(BASE, "dist", "index.html")]
API = "http://127.0.0.1:8765/api/hot"


def fetch_hot():
    with urllib.request.urlopen(API, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def build_snapshot(hot):
    words = hot.get("words") or []
    pairs = []
    for w in words:
        word = w[0] if isinstance(w, (list, tuple)) else w.get("word")
        hv = w[1] if isinstance(w, (list, tuple)) else w.get("hot")
        if word:
            pairs.append('["%s",%d]' % (str(word).replace('"', '\\"'), int(hv or 0)))
    lines = []
    for i in range(0, len(pairs), 3):
        lines.append("    " + ",".join(pairs[i:i + 3]))
    body = ",\n".join(lines)
    return (
        "const SNAPSHOT = {\n"
        '  active_time: "%s",\n'
        "  words: [\n%s\n  ]\n};" % (hot.get("active_time") or "", body)
    )


def main():
    hot = fetch_hot()
    if not hot.get("words"):
        raise SystemExit("没取到热榜，先确认本地服务在跑")
    block = build_snapshot(hot)
    with open(PAGE, "r", encoding="utf-8") as f:
        html = f.read()
    new, n = re.subn(r"const SNAPSHOT = \{.*?\n\};", block, html, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("SNAPSHOT 段没找到，页面结构可能变了")
    new = new.replace("快照模式 · 本地服务未启动", "静态演示 · 未连本机服务")
    new = new.replace("顶部若是「快照模式」，说明本地服务没启动",
                      "顶部若是「静态演示」，说明本地服务没启动")
    with open(PAGE, "w", encoding="utf-8") as f:
        f.write(new)
    for p in COPIES:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(new)
    print("快照已刷新：%s 条，榜单时间 %s" % (len(hot["words"]), hot.get("active_time")))
    print("已同步：", ", ".join(os.path.relpath(p, BASE) for p in [PAGE] + COPIES))


if __name__ == "__main__":
    main()
