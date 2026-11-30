#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-012 步骤5：共享记忆层测试（蒸馏/注入/bus_timeline）。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_memory_layer.py

覆盖案例（直调 HANDLERS，测试用虚构 agent "mem-test" 隔离真实并发组）：
  A. 蒸馏：done 且 handback.report 非空 → memory\\<cid>.md 生成（含卡号/agent/goal/report 前500字），
     回执含 distilled；report 为空则不生成
  B. 注入：claimed 返回 injected_context.shared（shared.md 内容前 2000 字）与
     injected_context.recent（同 claimed_by 最近 done 卡摘要，各前 300 字）
  C. bus_timeline：合并回执按 ts 排序（非降）；按卡过滤只含该卡；limit 截断
清场：删 TEST-MEM 卡/回执/memory\\TEST-MEM-*.md；shared.md 备份-恢复（不动 WorkBuddy 正式内容）。
"""
import os, sys, json, glob, shutil

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import bus_mcp_server as b

BUS = b.BUS
AGENT = "mem-test"
RESULTS = []

def log(m):
    print(m)

def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    log(("  PASS  " if cond else "  FAIL  ") + name + (("  | " + str(detail)) if detail else ""))

def mkcard(cid, agent=AGENT):
    card = {
        "card_id": cid, "title": "记忆层测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": agent, "needs": [],
        "claimed_by": "", "status": "pending", "heartbeat": b.now(), "started_at": "",
        "depends_on": [], "goal": "共享记忆层测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {"max_minutes": 90}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, "inbox")
    return card

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-MEM-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-MEM-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.MEMORY_DIR, "TEST-MEM-*.md")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

def mempath(cid):
    return os.path.join(b.MEMORY_DIR, cid + ".md")

cleanup()
shared_p = os.path.join(b.MEMORY_DIR, "shared.md")
shared_bak = None
if os.path.exists(shared_p):
    shared_bak = open(shared_p, encoding="utf-8", errors="replace").read()

log("== 案例 A：done 蒸馏 ==")
mkcard("TEST-MEM-A1")
r1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-A1", "new_status": "claimed", "claimed_by": AGENT})
check("A0 领单成功（虚构组无冲突）", r1.get("ok") is True, r1.get("msg"))
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-A1", "new_status": "done",
                                "handback": {"artifacts": [], "report": "MEM_REPORT_" + "x" * 520},
                                "progress": "完成"})
mp = mempath("TEST-MEM-A1")
check("A1 done 生成 memory 文件", os.path.exists(mp), mp)
if os.path.exists(mp):
    txt = open(mp, encoding="utf-8").read()
    check("A2 内容含卡号/agent/goal", "TEST-MEM-A1" in txt and AGENT in txt and "共享记忆层测试" in txt,
          txt[:120])
    check("A3 report 截断至前 500 字", "MEM_REPORT_" + "x" * 489 in txt and
          "MEM_REPORT_" + "x" * 490 not in txt, len(txt))
ev = [x.get("event") for x in b.HANDLERS["bus_read_receipts"]({"card_id": "TEST-MEM-A1"}).get("receipts", [])]
check("A4 回执含 distilled", "distilled" in ev, ev)

mkcard("TEST-MEM-A2")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-A2", "new_status": "claimed", "claimed_by": AGENT})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-A2", "new_status": "done", "progress": "无 handback"})
check("A5 report 为空不生成 memory 文件", not os.path.exists(mempath("TEST-MEM-A2")), mempath("TEST-MEM-A2"))

log("== 案例 B：claimed 注入 ==")
with open(shared_p, "w", encoding="utf-8") as fh:
    fh.write("SHARED_BLOCK_MARKER_" + "y" * 2200)
mkcard("TEST-MEM-B")
r2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-B", "new_status": "claimed", "claimed_by": AGENT})
ic = r2.get("injected_context") or {}
check("B1 返回值含 injected_context", isinstance(ic, dict) and "shared" in ic and "recent" in ic, sorted(ic.keys()))
check("B2 shared 为 shared.md 前 2000 字（被截断）", ic.get("shared", "").startswith("SHARED_BLOCK_MARKER_")
      and len(ic.get("shared", "")) == 2000, len(ic.get("shared", "")))
recent_ids = [x.get("card_id") for x in ic.get("recent", [])]
check("B3 recent 含同 agent done 卡", "TEST-MEM-A2" in recent_ids and "TEST-MEM-A1" in recent_ids, recent_ids)
a1 = next((x for x in ic.get("recent", []) if x.get("card_id") == "TEST-MEM-A1"), {})
check("B4 摘要截断至前 300 字", len(a1.get("summary", "")) <= 300 and "TEST-MEM-A1" in a1.get("summary", ""),
      len(a1.get("summary", "")))
# 收口 B 卡（占 mem-test 组），否则 B2 领单被并发互斥拒；B 卡 handback 为空不蒸馏
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-B", "new_status": "done", "progress": "收口"})
# 清掉 shared 临时内容再验证"不存在视为空"分支
os.remove(shared_p)
mkcard("TEST-MEM-B2")
r3 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-B2", "new_status": "claimed", "claimed_by": AGENT})
ic3 = r3.get("injected_context") or {}
check("B5 shared.md 不存在时 shared 为空串", ic3.get("shared") in ("", None), ic3.get("shared", ""))

log("== 案例 C：bus_timeline ==")
allr = b.HANDLERS["bus_timeline"]({})
ts_list = [x.get("ts", "") for x in allr.get("events", [])]
check("C1 全流回放按 ts 非降排序", ts_list == sorted(ts_list) and len(ts_list) > 0, len(ts_list))
one = b.HANDLERS["bus_timeline"]({"card_id": "TEST-MEM-A1"})
check("C2 按卡过滤只含该卡", one.get("count", 0) > 0 and
      all(x.get("card_id") == "TEST-MEM-A1" for x in one.get("events", [])), one.get("count"))
lim = b.HANDLERS["bus_timeline"]({"limit": 3})
check("C3 limit=3 截断且取最新", lim.get("count") == 3, lim.get("count"))
check("C4 返回 ok=True", allr.get("ok") is True and one.get("ok") is True and lim.get("ok") is True, "")

log("== 清场 ==")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-B", "new_status": "done", "progress": "收口"})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-MEM-B2", "new_status": "done", "progress": "收口"})
removed = cleanup()
if shared_bak is not None:
    with open(shared_p, "w", encoding="utf-8") as fh:
        fh.write(shared_bak)
    removed.append("shared.md(恢复原内容)")
else:
    if os.path.exists(shared_p):
        os.remove(shared_p); removed.append("shared.md(测试临时)")
log("已处理 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-MEM 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-MEM-*.json")))
check("Z2 清场后无 TEST-MEM 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-MEM-*.jsonl")))
check("Z3 清场后无 TEST-MEM 残留记忆", not glob.glob(os.path.join(b.MEMORY_DIR, "TEST-MEM-*.md")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
