#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-005 步骤1：预算硬停三路径测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_budget_hardstop.py

覆盖案例（直调 b.t_check_budget）：
  A. 正常卡（预算内）enforce=true 不误伤：不挂起、不升决策卡
  B. 超时卡 enforce=false：只报告 exceeded，卡留在 doing、无决策卡
  C. 超时卡 enforce=true：自动生成 DEC 决策卡（选项 A/B/C）+ 卡转 blocked
  D. 无 started_at 的卡：不参与预算检查（不误伤）
清场：删除全部 TEST-BUD 卡、回执与本轮生成的 DEC 测试决策卡。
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

def mkcard(cid, started_min_ago=None):
    card = {
        "card_id": cid, "title": "预算测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": "trae", "needs": [],
        "claimed_by": "trae", "status": "doing", "heartbeat": b.now(),
        "started_at": "" if started_min_ago is None else
                      (datetime.now() - timedelta(minutes=started_min_ago)).isoformat(timespec="seconds"),
        "depends_on": [], "goal": "预算硬停测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {"max_minutes": 90}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, "doing")
    return card

def where(cid):
    folder, _, card = b._find_card(cid)
    return folder, card

def dec_new_after(baseline, related):
    out = []
    for f in glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")):
        if f in baseline:
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                d = json.load(fh)
            if d.get("related_card") in related:
                out.append(f)
        except Exception:
            pass
    return out

def cleanup(baseline_dec, dec_to_remove):
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-BUD-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-BUD-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    for f in dec_to_remove:
        if os.path.exists(f):
            os.remove(f); removed.append(os.path.basename(f))
            rp = os.path.join(b.RECEIPTS, os.path.basename(f).replace(".json", ".jsonl"))
            if os.path.exists(rp):
                os.remove(rp); removed.append(os.path.basename(rp))
    return removed

cleanup([], [])  # 起跑前清场，防上轮残留
baseline_dec = set(glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")))

# ==================== 案例 A：正常卡 enforce=true 不误伤 ====================
log("== 案例 A：正常卡 enforce=true ==")
mkcard("TEST-BUD-OK", started_min_ago=0)  # started_at=现在，90 分钟预算内的正常卡
rA = b.t_check_budget({"card_id": "TEST-BUD-OK", "enforce": True})
rowA = next((x for x in rA["results"] if x["id"] == "TEST-BUD-OK"), {})
check("A1 exceeded=False", rowA.get("exceeded") is False, rA)
check("A2 enforced=False 不误伤", rowA.get("enforced") is False, rowA)
check("A3 卡仍留在 doing", where("TEST-BUD-OK")[0] == "doing", where("TEST-BUD-OK")[0])
check("A4 未生成决策卡", dec_new_after(baseline_dec, {"TEST-BUD-OK"}) == [], "no new DEC expected")

# ==================== 案例 B：超时卡 enforce=false 只报告 ====================
log("== 案例 B：超时卡 enforce=false ==")
mkcard("TEST-BUD-OVER", started_min_ago=120)  # 拨到 120 分钟前，超 90 预算
rB = b.t_check_budget({"card_id": "TEST-BUD-OVER", "enforce": False})
rowB = next((x for x in rB["results"] if x["id"] == "TEST-BUD-OVER"), {})
check("B1 超限检出 exceeded=True", rowB.get("exceeded") is True, rowB)
check("B2 只报告不动卡 enforced=False", rowB.get("enforced") is False, rowB)
check("B3 卡仍留在 doing", where("TEST-BUD-OVER")[0] == "doing", where("TEST-BUD-OVER")[0])
check("B4 未生成决策卡", dec_new_after(baseline_dec, {"TEST-BUD-OVER"}) == [], "no new DEC expected")
used = rowB.get("used_min")
check("B5 used_min 约 120（区间 110~130）", isinstance(used, int) and 110 <= used <= 130, used)

# ==================== 案例 C：超时卡 enforce=true 硬停 ====================
log("== 案例 C：超时卡 enforce=true ==")
mkcard("TEST-BUD-HARD", started_min_ago=120)
rC = b.t_check_budget({"card_id": "TEST-BUD-HARD", "enforce": True})
rowC = next((x for x in rC["results"] if x["id"] == "TEST-BUD-HARD"), {})
check("C1 exceeded=True", rowC.get("exceeded") is True, rowC)
check("C2 enforced=True", rowC.get("enforced") is True, rowC)
check("C3 返回 decision_id", bool(rowC.get("decision_id")), rowC.get("decision_id"))
check("C4 卡已转 blocked", where("TEST-BUD-HARD")[0] == "blocked", where("TEST-BUD-HARD")[0])
_, cH = where("TEST-BUD-HARD")
check("C5 block_reason 指向决策卡", "等待决策" in (cH or {}).get("block_reason", ""),
      (cH or {}).get("block_reason", ""))
dec = dec_new_after(baseline_dec, {"TEST-BUD-HARD"})
check("C6 自动生成 1 张 DEC 决策卡", len(dec) == 1, dec)
if dec:
    with open(dec[0], encoding="utf-8") as fh:
        d = json.load(fh)
    check("C7 DEC 含现象/原因/三选项", bool(d.get("phenomenon")) and bool(d.get("cause"))
          and len(d.get("options") or []) == 3 and d.get("decision") == "",
          {"options": [o.get("label") for o in d.get("options", [])]})
    check("C8 DEC related_card 正确", d.get("related_card") == "TEST-BUD-HARD", d.get("related_card"))
    check("C9 DEC 回执在案",
          os.path.exists(os.path.join(b.RECEIPTS, os.path.basename(dec[0]).replace(".json", ".jsonl"))),
          "decision-created receipt")

# ==================== 案例 D：无 started_at 卡不参与检查 ====================
log("== 案例 D：无 started_at 卡 ==")
mkcard("TEST-BUD-NOSTART")  # started_at 留空
card = b._find_card("TEST-BUD-NOSTART")[2]
card["started_at"] = ""
b._save_card(card, "doing")
rD = b.t_check_budget({"card_id": "TEST-BUD-NOSTART"})
check("D1 无 started_at 不进检查结果", all(x["id"] != "TEST-BUD-NOSTART" for x in rD["results"]),
      rD["results"])

# ==================== 清场 + 汇总 ====================
log("== 清场 ==")
dec_all = dec_new_after(baseline_dec, {"TEST-BUD-OK", "TEST-BUD-OVER", "TEST-BUD-HARD", "TEST-BUD-NOSTART"})
removed = cleanup(baseline_dec, dec_all)
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-BUD 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-BUD-*.json")))
check("Z2 清场后无 TEST-BUD 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-BUD-*.jsonl")))
check("Z3 清场后无本轮 DEC 残留", dec_new_after(baseline_dec,
      {"TEST-BUD-OK", "TEST-BUD-OVER", "TEST-BUD-HARD", "TEST-BUD-NOSTART"}) == [])

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
