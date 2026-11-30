#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-004 步骤1：QA gate 三路径测试（通过/失败/超时）。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_qa_gates.py

覆盖案例（直调 b.t_run_qa，cwd=卡 workspace）：
  A. 正常门：命令打印标记串 + expect_contains 匹配 → passed=True
  B. 失败门：exit 0 但 expect_contains 不匹配 → passed=False（且 all_pass=False）
  C. 超时门：命令 sleep 超过 timeout_sec → TimeoutExpired 判 fail，不挂死
  D. 全过卡：单门通过 → all_pass=True
清场：删除全部 TEST-QA 卡文件与回执。
"""
import os, sys, json, glob

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import bus_mcp_server as b

PY = sys.executable
BUS = b.BUS
RESULTS = []

def log(m):
    print(m)

def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    log(("  PASS  " if cond else "  FAIL  ") + name + (("  | " + str(detail)) if detail else ""))

def mkcard(cid, gates):
    card = {
        "card_id": cid, "title": "QA gate 测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": "trae", "needs": [],
        "claimed_by": "", "status": "pending", "heartbeat": b.now(),
        "started_at": "", "depends_on": [], "goal": "QA gate 测试",
        "workspace": BUS, "context_files": [], "constraints": [], "steps": [],
        "qa_gates": gates, "budget": {}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, "inbox")
    return card

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-QA-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-QA-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

cleanup()  # 起跑前清场

# ==================== 案例 A/B/C：一张卡三扇门，三路径齐全 ====================
log("== 案例 A/B/C：通过 / 失败 / 超时 三扇门 ==")
mkcard("TEST-QA-MIX", [
    {"name": "门1正常通过",
     "command": '%s -c "print(\'hello-qa-ok\')"' % PY,
     "expect_exit": 0, "expect_contains": "hello-qa-ok", "timeout_sec": 30},
    {"name": "门2故意失败",
     "command": '%s -c "print(\'hello-qa-ok\')"' % PY,
     "expect_exit": 0, "expect_contains": "NEVER_MATCH_XYZ", "timeout_sec": 30},
    {"name": "门3超时",
     "command": '%s -c "import time; time.sleep(8); print(\'late\')"' % PY,
     "expect_exit": 0, "timeout_sec": 2},
])
r = b.t_run_qa({"card_id": "TEST-QA-MIX"})
res = {x["name"]: x for x in r.get("results", [])}
check("M0 返回 ok 且 all_pass=False", r.get("ok") is True and r.get("all_pass") is False,
      {"ok": r.get("ok"), "all_pass": r.get("all_pass")})
check("M1 门1正常通过 passed=True", res.get("门1正常通过", {}).get("passed") is True,
      res.get("门1正常通过", {}).get("output_tail", "")[:120])
check("M2 门2失败 expect_contains 不匹配判 fail", res.get("门2故意失败", {}).get("passed") is False,
      res.get("门2故意失败", {}).get("output_tail", "")[:120])
check("M3 门3超时判 fail 且不挂死", res.get("门3超时", {}).get("passed") is False,
      res.get("门3超时", {}).get("output_tail", "")[:120])
check("M4 回执记录 qa-run failed",
      "qa-run" in [x.get("event") for x in b.t_read_receipts({"card_id": "TEST-QA-MIX"}).get("receipts", [])],
      "event list")

# ==================== 案例 D：全过卡 all_pass=True ====================
log("== 案例 D：全过卡 ==")
mkcard("TEST-QA-OK", [
    {"name": "唯一门通过",
     "command": '%s -c "print(\'ok-all-pass\')"' % PY,
     "expect_exit": 0, "expect_contains": "ok-all-pass", "timeout_sec": 30},
])
r2 = b.t_run_qa({"card_id": "TEST-QA-OK"})
check("D1 全过卡 all_pass=True", r2.get("all_pass") is True, r2.get("results"))

# ==================== 案例 E：无门的卡视为跳过通过（回归保护） ====================
log("== 案例 E：无 qa_gates 的卡 ==")
mkcard("TEST-QA-EMPTY", [])
r3 = b.t_run_qa({"card_id": "TEST-QA-EMPTY"})
check("E1 无门卡跳过视为通过", r3.get("ok") is True and r3.get("gates") == [], r3.get("msg", ""))

# ==================== 清场 + 汇总 ====================
log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-QA 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-QA-*.json")))
check("Z2 清场后无 TEST-QA 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-QA-*.jsonl")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
