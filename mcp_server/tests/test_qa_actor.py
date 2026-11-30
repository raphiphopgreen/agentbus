#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261130-001 步骤3：bus_run_qa actor 署名 + docstring 转义清零 测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_qa_actor.py

三组断言（直调 HANDLERS，测试卡 TEST-QA-ACTOR-*，测完清场）：
  A. 工人名自跑：bus_run_qa(actor="trae-test") → qa-run 回执 actor=trae-test（消灭冒名）
  B. 缺省兼容：bus_run_qa 不传 actor → 回执 actor=doubao-main（总控验收路径不变）
  C. 转义零警告：python -W error::SyntaxWarning -c "import bus_mcp_server" 退出码 0 且无输出
"""
import os, sys, glob, subprocess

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

def mkcard(cid, gates):
    card = {
        "card_id": cid, "title": "QA actor 测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": "trae", "needs": [],
        "claimed_by": "", "status": "pending", "heartbeat": b.now(),
        "started_at": "", "depends_on": [], "goal": "actor 署名测试",
        "workspace": BUS, "context_files": [], "constraints": [], "steps": [],
        "qa_gates": gates, "budget": {}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, "inbox")
    return card

def qa_run_actor(cid):
    """读该卡 qa-run 回执的 actor 列表"""
    rows = b.HANDLERS["bus_read_receipts"]({"card_id": cid}).get("receipts", [])
    return [x.get("actor") for x in rows if x.get("event") == "qa-run"]

def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-QA-ACTOR-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-QA-ACTOR-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    return removed

cleanup()
gate = [{"name": "冒烟门", "command": "echo QA_ACTOR_OK", "expect_exit": 0,
         "expect_contains": "QA_ACTOR_OK", "timeout_sec": 30}]

log("== A. 工人名自跑（署自己的名） ==")
mkcard("TEST-QA-ACTOR-W", gate)
r1 = b.HANDLERS["bus_run_qa"]({"card_id": "TEST-QA-ACTOR-W", "actor": "trae-test"})
acts1 = qa_run_actor("TEST-QA-ACTOR-W")
check("A1 门通过", r1.get("ok") is True and r1.get("all_pass") is True, r1.get("results"))
check("A2 qa-run 回执 actor=trae-test（非 doubao-main 冒名）", acts1 == ["trae-test"], acts1)

log("== B. 缺省兼容（总控验收路径不变） ==")
mkcard("TEST-QA-ACTOR-D", gate)
r2 = b.HANDLERS["bus_run_qa"]({"card_id": "TEST-QA-ACTOR-D"})
acts2 = qa_run_actor("TEST-QA-ACTOR-D")
check("B1 不传 actor 门通过", r2.get("ok") is True and r2.get("all_pass") is True, r2.get("results"))
check("B2 缺省回执 actor=doubao-main", acts2 == ["doubao-main"], acts2)

log("== C. docstring 转义零警告 ==")
p = subprocess.run([sys.executable, "-W", "error::SyntaxWarning", "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import bus_mcp_server",
                    os.path.dirname(os.path.abspath(__file__))],
                   capture_output=True, text=True, timeout=60)
out = (p.stdout or "") + (p.stderr or "")
check("C1 -W error::SyntaxWarning 下 import 退出码 0", p.returncode == 0, (p.returncode, out[:200]))
check("C2 无任何 SyntaxWarning 输出", "SyntaxWarning" not in out and out.strip() == "", out[:200])

log("== 清场 ==")
removed = cleanup()
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-QA-ACTOR 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-QA-ACTOR-*.json")))
check("Z2 清场后无 TEST-QA-ACTOR 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-QA-ACTOR-*.jsonl")))

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
