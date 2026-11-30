#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-003 步骤2：依赖自动解锁端到端测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_release_dependents.py

覆盖案例：
  A. 单依赖：上游卡经 t_advance_card(done) 触发解锁 → blocked 下游自动回 inbox、
     block_reason 清空、回执链含 event=released
  B. 双依赖只满足一个 → 不解锁，卡留在原地
  C. 多张下游同时解锁（2 张 blocked + 1 张 inbox-only 回执）
  D. bus_release_dependents 手动补救路径（非 done 卡拒绝；done 卡可重放）
清场：删除全部 TEST 前缀卡文件与 receipts\\TEST-*.jsonl。
"""
import os, sys, json, glob, shutil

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

def mkcard(cid, status, deps, folder, block_reason=""):
    """手工构造测试卡（TEST 前缀），直接落盘到指定目录"""
    card = {
        "card_id": cid, "title": "测试卡 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": "trae", "needs": [],
        "claimed_by": "trae" if status in ("doing", "blocked") else "",
        "status": status, "heartbeat": b.now(),
        "started_at": b.now() if status in ("doing", "blocked") else "",
        "depends_on": deps, "goal": "依赖解锁测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {}, "progress": "测试", "acceptance": [],
        "block_reason": block_reason,
        "handback": {"artifacts": [], "report": ""}, "cost_note": "", "review": "",
    }
    b._save_card(card, folder)
    return card

def where(cid):
    folder, _, card = b._find_card(cid)
    return folder, card

def receipt_events(cid):
    try:
        r = b.t_read_receipts({"card_id": cid})
        return [x.get("event", "") for x in r.get("receipts", [])]
    except Exception:
        return []

def cleanup():
    """删除全部 TEST 前缀卡与回执，禁止留垃圾"""
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

# ==================== 案例 A：单依赖 done → blocked 下游解冻 ====================
log("== 案例 A：单依赖 done → blocked 下游自动回 inbox ==")
cleanup()  # 起跑前清场，防上轮残留
mkcard("TEST-DEP-A", "doing", [], "doing")                      # 上游卡在 doing
mkcard("TEST-DEP-B", "blocked", ["TEST-DEP-A"], "blocked",
       block_reason="依赖未 done：TEST-DEP-A")                   # 下游因依赖挂起
r = b.t_advance_card({"card_id": "TEST-DEP-A", "new_status": "done",
                      "progress": "测试完成"})
check("A1 上游卡进 done", where("TEST-DEP-A")[0] == "done", where("TEST-DEP-A")[0])
check("A2 advance 返回 released 含下游", "TEST-DEP-B" in (r.get("released_dependents") or []),
      r.get("released_dependents"))
fB, cB = where("TEST-DEP-B")
check("A3 下游卡回到 inbox", fB == "inbox", fB)
check("A4 下游 block_reason 已清空", (cB or {}).get("block_reason") == "",
      (cB or {}).get("block_reason"))
check("A5 下游回执含 released", "released" in receipt_events("TEST-DEP-B"),
      receipt_events("TEST-DEP-B"))
note = ""
try:
    rr = b.t_read_receipts({"card_id": "TEST-DEP-B"})
    note = json.dumps(rr.get("receipts", []), ensure_ascii=False)
except Exception as e:
    note = repr(e)
check("A6 released 回执 note 含依赖卡号", "TEST-DEP-A" in note, note[:200])

# ==================== 案例 B：双依赖只满足一个 → 不解锁 ====================
log("== 案例 B：双依赖卡只满足一个不解锁 ==")
mkcard("TEST-DEP-C", "blocked", ["TEST-DEP-A", "TEST-UNDONE-X"], "blocked",
       block_reason="依赖未 done：TEST-UNDONE-X")
r2 = b.t_release_dependents({"card_id": "TEST-DEP-A"})          # 重放 A 的解锁
fC, cC = where("TEST-DEP-C")
check("B1 C 仍留在 blocked", fC == "blocked", fC)
check("B2 C 未出现在 released", "TEST-DEP-C" not in (r2.get("released") or []),
      r2.get("released"))
check("B3 C 无 released 回执", "released" not in receipt_events("TEST-DEP-C"),
      receipt_events("TEST-DEP-C"))

# ==================== 案例 C：多张下游同时解锁 ====================
log("== 案例 C：多张下游同时解锁（2 blocked + 1 inbox 仅回执） ==")
mkcard("TEST-DEP-D1", "blocked", ["TEST-DEP-A"], "blocked", block_reason="等待 TEST-DEP-A")
mkcard("TEST-DEP-D2", "blocked", ["TEST-DEP-A"], "blocked", block_reason="等待 TEST-DEP-A")
mkcard("TEST-DEP-D3", "pending", ["TEST-DEP-A"], "inbox")       # 本就在 inbox 的卡
r3 = b.t_release_dependents({"card_id": "TEST-DEP-A"})
fD1, _ = where("TEST-DEP-D1")
fD2, _ = where("TEST-DEP-D2")
fD3, _ = where("TEST-DEP-D3")
check("C1 D1 解冻回 inbox", fD1 == "inbox", fD1)
check("C2 D2 解冻回 inbox", fD2 == "inbox", fD2)
check("C3 D3 留在 inbox 且拿到 released 回执", fD3 == "inbox" and
      "released" in receipt_events("TEST-DEP-D3"), (fD3, receipt_events("TEST-DEP-D3")))
check("C4 released 列表含全部 3 张", {"TEST-DEP-D1", "TEST-DEP-D2", "TEST-DEP-D3"}
      <= set(r3.get("released") or []), r3.get("released"))
# 注：重放时案例 A 已解冻、留在 inbox 的 TEST-DEP-B 会再次拿到 released 回执
# （append-only 幂等重放，from=inbox to=inbox），属预期行为，故此处用子集断言。

# ==================== 案例 D：手动补救路径的拒绝逻辑 ====================
log("== 案例 D：bus_release_dependents 手动补救 ==")
r4 = b.t_release_dependents({"card_id": "TEST-DEP-B"})          # B 不在 done
check("D1 非 done 卡拒绝解锁", r4.get("ok") is False, r4.get("msg", ""))
r5 = b.t_release_dependents({"card_id": "TEST-DEP-A"})          # A 在 done，重放幂等
check("D2 done 卡重放返回 ok", r5.get("ok") is True, r5.get("msg", ""))

# ==================== 清场 + 汇总 ====================
log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-*.json")))
check("Z2 清场后无 TEST 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-*.jsonl")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
