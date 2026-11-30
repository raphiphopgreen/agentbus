#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261130-007 步骤3：memory 注入 run_id 关联（换人不断档）测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_memory_runid.py

四组断言（直调 HANDLERS，TEST-RID 隔离前缀，虚构工人 w1/w2/w3，测完清场）：
  A. run_id 生成与回写：claimed 返回 8 位 hex run_id 且写卡；rejected 重领 run_id 不变
  B. 链式匹配（换人不断档核心）：B 卡 reference_task_ids=[A]，B 由 w2 领（w2 无任何历史）
     → recent 链内拿到 A 的记忆（via=reference）
  C. agent_id 兜底：C 卡由 w1 领（w1 有 done 卡 A）→ recent 兜底含 A（via=agent_id）
  D. 旧卡无 run_id 不炸：手工 done 卡无 run_id 字段 + 混合场景注入正常返回
"""
import os, sys, json, glob, re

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

def mkcard(cid, agent, refs=None, extra=None):
    card = {
        "card_id": cid, "title": "run_id 测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": agent, "needs": [],
        "claimed_by": "", "status": "pending", "heartbeat": b.now(),
        "started_at": "", "depends_on": [], "goal": "run_id 链测试",
        "workspace": BUS, "context_files": [], "constraints": [], "steps": [],
        "qa_gates": [], "budget": {"max_minutes": 90}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    if refs:
        card["reference_task_ids"] = refs
    if extra:
        card.update(extra)
    b._save_card(card, "inbox")
    return card

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-RID-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-RID-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.MEMORY_DIR, "TEST-RID-*.md")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

cleanup()

log("== A. run_id 生成与回写（含重领不变） ==")
mkcard("TEST-RID-A", "w1")
r1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-A", "new_status": "claimed", "claimed_by": "w1"})
ridA = r1.get("run_id") or ""
check("A1 claimed 返回 run_id（8 位 hex）", bool(re.fullmatch(r"[0-9a-f]{8}", ridA)), ridA)
cardA = b._find_card("TEST-RID-A")[2]
check("A2 run_id 已写卡且与返回一致", cardA.get("run_id") == ridA, cardA.get("run_id"))
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-A", "new_status": "done",
                                "handback": {"artifacts": [], "report": "RID_A_DONE_记忆内容样例"},
                                "progress": "完成"})
mpA = os.path.join(b.MEMORY_DIR, "TEST-RID-A.md")
check("A3 done 蒸馏生成 memory 且含 run_id 行",
      os.path.exists(mpA) and ("- run_id：%s" % ridA) in open(mpA, encoding="utf-8").read(),
      os.path.exists(mpA))

mkcard("TEST-RID-D", "w1")
rd1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-D", "new_status": "claimed", "claimed_by": "w1"}).get("run_id")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-D", "new_status": "rejected",
                                "reject_reason": "测试重领"})
rd2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-D", "new_status": "claimed", "claimed_by": "w2"}).get("run_id")
check("A4 rejected 重领后 run_id 不变（记忆链延续）", rd1 and rd1 == rd2, (rd1, rd2))
# 收口 D 卡（占 w2 组），否则 B 组用 w2 领单会被 011 并发互斥拒（同 011 卡教训：案例间必须收口）
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-D", "new_status": "done", "progress": "收口"})

log("== B. 链式匹配（换人不断档核心：w2 零历史靠 reference 链拿到 w1 的记忆） ==")
mkcard("TEST-RID-B", "w2", refs=["TEST-RID-A"])
r2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-B", "new_status": "claimed", "claimed_by": "w2"})
icB = r2.get("injected_context") or {}
recB = icB.get("recent", [])
viaRef = next((x for x in recB if x.get("card_id") == "TEST-RID-A"), {})
check("B1 w2（零历史）的 recent 链内含 A 卡记忆", bool(viaRef), recB)
check("B2 匹配来源标记 via=reference", viaRef.get("via") == "reference", viaRef)
check("B3 摘要含 A 卡蒸馏内容", "RID_A_DONE" in (viaRef.get("summary") or ""), viaRef.get("summary"))

log("== C. agent_id 兜底 ==")
mkcard("TEST-RID-C", "w1")
r3 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-C", "new_status": "claimed", "claimed_by": "w1"})
icC = r3.get("injected_context") or {}
recC = icC.get("recent", [])
viaAgent = next((x for x in recC if x.get("card_id") == "TEST-RID-A"), {})
check("C1 w1 的 recent 兜底含自己 done 的 A 卡", bool(viaAgent), recC)
check("C2 兜底来源标记 via=agent_id（不同 run_id 也能按人兜底）", viaAgent.get("via") == "agent_id", viaAgent)

log("== D. 旧卡无 run_id 不炸 ==")
old = {
    "card_id": "TEST-RID-OLD", "title": "旧卡无 run_id", "created": b.now(),
    "created_by": "test", "preferred_agent": "w1", "needs": [],
    "claimed_by": "w1", "status": "done", "heartbeat": b.now(),
    "started_at": "", "depends_on": [], "goal": "旧格式卡", "workspace": BUS,
    "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
    "budget": {"max_minutes": 90}, "progress": "", "acceptance": [],
    "block_reason": "", "handback": {"artifacts": [], "report": "OLD_旧卡记忆"},
    "cost_note": "", "review": "",
}  # 刻意不带 run_id / reference_task_ids 字段（旧格式）
b._save_card(old, "done")
r4 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RID-C", "new_status": "claimed", "claimed_by": "w1"})
icD = r4.get("injected_context") or {}
recD = icD.get("recent", [])
check("D1 旧格式 done 卡混入后注入不炸且正常返回", r4.get("ok") is True and isinstance(recD, list), len(recD))
check("D2 旧卡按 agent 兜底进入 recent（via=agent_id）",
      any(x.get("card_id") == "TEST-RID-OLD" and x.get("via") == "agent_id" for x in recD), recD)
check("D3 recent 不超过 3 条（链内优先+兜底补足合计上限）", len(recD) <= 3, len(recD))

log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-RID 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-RID-*.json")))
check("Z2 清场后无 TEST-RID 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-RID-*.jsonl")))
check("Z3 清场后无 TEST-RID 残留记忆", not glob.glob(os.path.join(b.MEMORY_DIR, "TEST-RID-*.md")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
