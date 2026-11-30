#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261130-006 步骤3：bus_get_status alerts 四类主动告警测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_alerts.py

四类告警各 1 正例 1 反例 + 既有返回键零变化 + 清场（TEST-AL 卡/DEC 测试卡/回执零残留）：
  ① blocked停滞（heartbeat 超 15 分钟）
  ② 决策待拍板（DEC 卡 decision 为空）
  ③ inbox滞留（created 超 30 分钟无人领）
  ④ 并发互斥（同组已有 doing 卡，pending 卡领单必被拒）
"""
import os, sys, json, glob
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import bus_mcp_server as b

BUS = b.BUS
RESULTS = []

def log(m):
    print(m)

def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    log(("  PASS  " if cond else "  FAIL  ") + name + (("  | " + str(detail)) if detail else ""))

def mkcard(cid, folder, status, agent="trae", claimed="",
           minutes_ago_created=None, minutes_ago_hb=None):
    card = {
        "card_id": cid, "title": "告警测试 %s" % cid, "created":
            (datetime.now() - timedelta(minutes=minutes_ago_created)).isoformat(timespec="seconds")
            if minutes_ago_created is not None else b.now(),
        "created_by": "test", "preferred_agent": agent, "needs": [],
        "claimed_by": claimed, "status": status, "heartbeat":
            (datetime.now() - timedelta(minutes=minutes_ago_hb)).isoformat(timespec="seconds")
            if minutes_ago_hb is not None else b.now(),
        "started_at": b.now() if status in ("doing", "blocked") else "",
        "depends_on": [], "goal": "告警测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {"max_minutes": 90}, "progress": "测试", "acceptance": [],
        "block_reason": "测试" if status == "blocked" else "",
        "block_kind": "waiting_input" if status == "blocked" else "",
        "handback": {"artifacts": [], "report": ""}, "cost_note": "", "review": "",
    }
    b._save_card(card, folder)
    return card

def mkdec(cid, decision=""):
    dec = {"card_id": cid, "created": b.now(), "related_card": "TEST-AL-REF",
           "title": "告警测试决策 %s" % cid, "phenomenon": "p", "cause": "c",
           "options": [{"label": "A"}, {"label": "B"}, {"label": "C"}],
           "my_suggestion": "A", "decision": decision}
    b._save_card(dec, "decisions")
    return dec

def alerts():
    return b.HANDLERS["bus_get_status"]({}).get("alerts", [])

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-AL-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.DIRS["decisions"], "DEC-20261130-9*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            if str(d.get("title", "")).startswith("告警测试"):
                os.remove(f); removed.append(os.path.basename(f))
        except Exception:
            pass
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-AL-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

cleanup()

log("== ① blocked停滞（15 分钟阈值） ==")
mkcard("TEST-AL-B1", "blocked", "blocked", claimed="trae", minutes_ago_hb=20)
mkcard("TEST-AL-B2", "blocked", "blocked", claimed="trae", minutes_ago_hb=0)
al = alerts()
b1 = next((x for x in al if "TEST-AL-B1" in x), "")
b2 = next((x for x in al if "TEST-AL-B2" in x), "")
check("① 正例：心跳 20 分钟的 blocked 卡触发告警", "[blocked停滞]" in b1, b1)
check("① 反例：心跳新鲜的 blocked 卡不触发", b2 == "", b2)

log("== ② 决策待拍板 ==")
mkdec("DEC-20261130-901", decision="")
mkdec("DEC-20261130-902", decision="A 延期续跑")
al = alerts()
d1 = next((x for x in al if "DEC-20261130-901" in x), "")
d2 = next((x for x in al if "DEC-20261130-902" in x), "")
check("② 正例：decision 为空触发告警", "[决策待拍板]" in d1, d1)
check("② 反例：已拍板卡不触发", d2 == "", d2)

log("== ③ inbox滞留（30 分钟阈值） ==")
mkcard("TEST-AL-I1", "inbox", "pending", minutes_ago_created=40)
mkcard("TEST-AL-I2", "inbox", "pending", agent="ag-free", minutes_ago_created=0)
al = alerts()
i1 = next((x for x in al if "TEST-AL-I1" in x), "")
i2 = next((x for x in al if "TEST-AL-I2" in x), "")
check("③ 正例：停留 40 分钟触发告警", "[inbox滞留]" in i1, i1)
check("③ 反例：新鲜卡不触发滞留告警（ag-free 无 doing 占位，也不会撞互斥）",
      i2 == "", i2)

log("== ④ 并发互斥预警 ==")
mkcard("TEST-AL-D1", "doing", "doing", agent="ag-mut", claimed="ag-mut")
mkcard("TEST-AL-M1", "inbox", "pending", agent="ag-mut")
mkcard("TEST-AL-M2", "inbox", "pending", agent="ag-other")
al = alerts()
m1 = next((x for x in al if "TEST-AL-M1" in x), "")
m2 = next((x for x in al if "TEST-AL-M2" in x), "")
check("④ 正例：同组 doing 占位触发互斥告警", "[并发互斥]" in m1 and "ag-mut" in m1, m1)
check("④ 反例：无 doing 占位的组不触发", m2 == "", m2)

log("== 既有返回键零变化 ==")
out = b.HANDLERS["bus_get_status"]({})
check("键集合与 v2.1 完全一致（只加过 blocked_by_kind，无删除无改名）",
      sorted(out.keys()) == ["alerts", "blocked", "blocked_by_kind", "decisions",
                             "doing", "done", "inbox", "summary"], sorted(out.keys()))
check("summary 计数键保留", "alerts=" in out.get("summary", ""), out.get("summary"))

log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-AL 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-AL-*.json")))
check("Z2 清场后无告警测试 DEC 残留",
      not [f for f in glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json"))
           if "告警测试" in open(f, encoding="utf-8").read()])
check("Z3 清场后无 TEST-AL 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-AL-*.jsonl")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
