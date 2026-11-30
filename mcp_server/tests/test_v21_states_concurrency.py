#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-011 步骤4：v2.1 并发组互斥 + 两态扩展（rejected/canceled/block_kind）测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_v21_states_concurrency.py

覆盖案例（直调 HANDLERS，agents.json 未含 concurrency_group 字段 → 全部缺省=agent 名）：
  A. 并发互斥：同组（同名 agent）第二张卡领单被拒、卡保持 inbox 原状；第一张 done 后放行
  B. rejected：缺 reject_reason 被拒（卡原状）；带 reason 拒单 → 卡回 inbox、claimed_by 清空、
     status=rejected；可被重新领（claimed 覆盖）
  C. canceled：工人（actor 非 doubao-main 且卡被持）撤单被拒；总控可撤 → 卡进 done 归档
     status=canceled；未领卡（claimed_by 空）显式传 actor 也可撤
  D. block_kind：blocked 缺省 waiting_input；非法值回退 waiting_input；合法值入库；
     bus_get_status 的 blocked 行含 block_kind 且 blocked_by_kind 统计正确
清场：删除全部 TEST-V21 卡、回执。
"""
import os, sys, json, glob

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

def mkcard(cid, agent="trae", folder="inbox", status="pending"):
    card = {
        "card_id": cid, "title": "v21测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": agent, "needs": [],
        "claimed_by": "", "status": status, "heartbeat": b.now(), "started_at": "",
        "depends_on": [], "goal": "v2.1 两态测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {"max_minutes": 90}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, folder)
    return card

def where(cid):
    return b._find_card(cid)[0]

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-V21-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-V21-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

cleanup()
log("== 案例 A：并发组互斥（同 agent 缺省同组） ==")
mkcard("TEST-V21-A1")
mkcard("TEST-V21-A2")
r1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-A1", "new_status": "claimed", "claimed_by": "trae-test"})
check("A1 第一张领单成功", r1.get("ok") is True and where("TEST-V21-A1") == "doing", r1)
r2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-A2", "new_status": "claimed", "claimed_by": "trae-test"})
check("A2 同组第二张被拒 ok=False", r2.get("ok") is False and r2.get("concurrency_conflict") is True, r2)
check("A3 被拒卡保持 inbox 原状", where("TEST-V21-A2") == "inbox" and
      b._find_card("TEST-V21-A2")[2]["status"] == "pending", (where("TEST-V21-A2"),))
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-A1", "new_status": "done", "progress": "完成"})
r3 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-A2", "new_status": "claimed", "claimed_by": "trae-test"})
check("A4 第一张 done 后放行", r3.get("ok") is True and where("TEST-V21-A2") == "doing", r3)
# 收口 A 案例的 doing 卡，避免占住 trae-test 组影响后续案例
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-A2", "new_status": "done", "progress": "收口"})

log("== 案例 B：rejected 拒单 ==")
mkcard("TEST-V21-B")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-B", "new_status": "claimed", "claimed_by": "trae-test"})
rb0 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-B", "new_status": "rejected"})
check("B1 缺 reject_reason 被拒", rb0.get("ok") is False, rb0)
check("B2 缺 reason 卡保持 doing 原状", where("TEST-V21-B") == "doing" and
      b._find_card("TEST-V21-B")[2]["status"] == "claimed", (where("TEST-V21-B"),))
rb1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-B", "new_status": "rejected",
                                      "reject_reason": "与并行卡冲突，让 workbuddy 领"})
cB = b._find_card("TEST-V21-B")[2]
check("B3 带 reason 拒单成功卡回 inbox", rb1.get("ok") is True and where("TEST-V21-B") == "inbox", (rb1, where("TEST-V21-B")))
check("B4 status=rejected 且 claimed_by 清空", cB["status"] == "rejected" and cB["claimed_by"] == "",
      {"status": cB["status"], "claimed_by": cB["claimed_by"]})
check("B5 reject_reason 已入库", cB.get("reject_reason") == "与并行卡冲突，让 workbuddy 领", cB.get("reject_reason"))
rb2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-B", "new_status": "claimed", "claimed_by": "wb-test"})
check("B6 rejected 卡可被重新领", rb2.get("ok") is True and where("TEST-V21-B") == "doing", rb2)

# 收口 B 案例的 doing 卡，避免占住 wb-test 组影响后续案例
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-B", "new_status": "done", "progress": "收口"})

log("== 案例 C：canceled 撤单 ==")
mkcard("TEST-V21-C1")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-C1", "new_status": "claimed", "claimed_by": "trae-test"})
rc1 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-C1", "new_status": "canceled", "actor": "trae-test"})
check("C1 工人撤单被拒", rc1.get("ok") is False, rc1)
check("C2 卡保持 doing 原状", where("TEST-V21-C1") == "doing", where("TEST-V21-C1"))
rc2 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-C1", "new_status": "canceled", "actor": "doubao-main"})
cC1 = b._find_card("TEST-V21-C1")[2]
check("C3 总控撤单成功归档 done", rc2.get("ok") is True and where("TEST-V21-C1") == "done", (rc2, where("TEST-V21-C1")))
check("C4 status=canceled 且 canceled_by 记录", cC1["status"] == "canceled" and cC1.get("canceled_by") == "doubao-main",
      {"status": cC1["status"], "by": cC1.get("canceled_by")})
mkcard("TEST-V21-C2")  # 未领卡
rc3 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-C2", "new_status": "canceled", "actor": "anyone-else"})
check("C5 未领卡显式传 actor 也可撤", rc3.get("ok") is True and where("TEST-V21-C2") == "done", rc3)
rc4 = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-C2", "new_status": "canceled"})  # 无 actor
check("C6 无 actor 无 claimed_by 的撤单被拒", rc4.get("ok") is False, rc4)

log("== 案例 D：block_kind 校验与统计 ==")
mkcard("TEST-V21-D1")
mkcard("TEST-V21-D2")
mkcard("TEST-V21-D3")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D1", "new_status": "claimed", "claimed_by": "trae-test"})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D1", "new_status": "blocked", "block_reason": "等用户拍板"})
check("D1 缺省 block_kind=waiting_input", b._find_card("TEST-V21-D1")[2].get("block_kind") == "waiting_input",
      b._find_card("TEST-V21-D1")[2].get("block_kind"))
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D1", "new_status": "blocked",
                                "block_kind": "not_a_kind", "block_reason": "非法值"})
check("D2 非法 block_kind 回退 waiting_input", b._find_card("TEST-V21-D1")[2].get("block_kind") == "waiting_input",
      b._find_card("TEST-V21-D1")[2].get("block_kind"))
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D1", "new_status": "blocked",
                                "block_kind": "waiting_auth", "block_reason": "等授权"})
mkcard("TEST-V21-D2", agent="workbuddy")
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D2", "new_status": "claimed", "claimed_by": "wb-test"})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D2", "new_status": "blocked",
                                "block_kind": "waiting_dependency", "block_reason": "等上游"})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D3", "new_status": "claimed", "claimed_by": "wb-test"})
b.HANDLERS["bus_advance_card"]({"card_id": "TEST-V21-D3", "new_status": "blocked", "block_reason": "等输入"})
st = b.HANDLERS["bus_get_status"]({})
blk = {x["id"]: x.get("block_kind") for x in st["blocked"]}
check("D3 get_status blocked 行含 block_kind", blk.get("TEST-V21-D1") == "waiting_auth" and
      blk.get("TEST-V21-D2") == "waiting_dependency" and blk.get("TEST-V21-D3") == "waiting_input", blk)
kinds = st.get("blocked_by_kind", {})
check("D4 blocked_by_kind 按类统计", kinds.get("waiting_auth") == 1 and kinds.get("waiting_dependency") == 1
      and kinds.get("waiting_input") >= 1, kinds)

log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-V21 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-V21-*.json")))
check("Z2 清场后无 TEST-V21 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-V21-*.jsonl")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
