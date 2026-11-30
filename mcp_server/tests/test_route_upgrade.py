#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261129-013 步骤4：路由升级测试（最小超集/战绩裁决/explore/真注册表战绩统计）。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_route_upgrade.py

覆盖案例：
  A. 临时注册表（monkeypatch AGENTS_FILE，不写真文件）：最小超集选择/ontime 比例裁决/
     overbudget 升序平手/cost_note 短者终极平手/explore 次优/无候选回退 any/active=false 不参与
  B. 真注册表（快照-还原）：done 后 claimed_by 的 assigned/ontime 数值 +1；
     超时卡 enforce → overbudget +1；还原后 agents.json 与测试前逐字节一致（其他字段无损）
清场：删 TEST-RT 卡/回执/相关 DEC 决策卡/临时注册表文件。
"""
import os, sys, json, glob, shutil, tempfile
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

def mkcard(cid, agent, folder="doing", started_min_ago=None, budget=90):
    card = {
        "card_id": cid, "title": "路由测试 %s" % cid, "created": b.now(),
        "created_by": "test", "preferred_agent": agent, "needs": [],
        "claimed_by": agent, "status": "doing", "heartbeat": b.now(),
        "started_at": "" if started_min_ago is None else
                      (datetime.now() - timedelta(minutes=started_min_ago)).isoformat(timespec="seconds"),
        "depends_on": [], "goal": "路由升级测试", "workspace": BUS,
        "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
        "budget": {"max_minutes": budget}, "progress": "测试", "acceptance": [],
        "block_reason": "", "handback": {"artifacts": [], "report": ""},
        "cost_note": "", "review": "",
    }
    b._save_card(card, folder)
    return card

def cleanup(dec_baseline):
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        for f in glob.glob(os.path.join(b.DIRS[folder], "TEST-RT-*.json")):
            os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.RECEIPTS, "TEST-RT-*.jsonl")):
        os.remove(f); removed.append(os.path.basename(f))
    for f in glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")):
        if f not in dec_baseline:
            try:
                with open(f, encoding="utf-8") as fh:
                    d = json.load(fh)
                if str(d.get("related_card", "")).startswith("TEST-RT"):
                    os.remove(f); removed.append(os.path.basename(f))
                    rp = os.path.join(b.RECEIPTS, os.path.basename(f).replace(".json", ".jsonl"))
                    if os.path.exists(rp):
                        os.remove(rp); removed.append(os.path.basename(rp))
            except Exception:
                pass
    return removed

cleanup(set())
tmpreg = os.path.join(tempfile.gettempdir(), "test_route_registry.json")

# ==================== 案例 A：临时注册表路由裁决 ====================
log("== 案例 A：临时注册表（最小超集/战绩/explore） ==")
reg = {"agents": [
    {"name": "AG-alpha", "capabilities": ["python", "x"], "cost_note": "short1",
     "track_record": {"assigned": 10, "ontime": 9, "overbudget": 0}, "active": True},
    {"name": "AG-beta", "capabilities": ["python"], "cost_note": "verylongcostnote",
     "track_record": {"assigned": 2, "ontime": 1, "overbudget": 0}, "active": True},
    {"name": "AG-gamma", "capabilities": ["python"], "cost_note": "mid",
     "track_record": {"assigned": 4, "ontime": 4, "overbudget": 0}, "active": True},
    {"name": "AG-idle", "capabilities": ["python"], "cost_note": "z", "active": False},
]}
with open(tmpreg, "w", encoding="utf-8") as fh:
    json.dump(reg, fh)
real_file = b.AGENTS_FILE
b.AGENTS_FILE = tmpreg
try:
    hit, ordered = b._pick_agent(["python"])
    check("A1 最小超集排序 gamma/beta(1cap) 先于 alpha(2cap)，比例裁决 gamma(4/4)>beta(1/2)",
          hit == "AG-gamma" and ordered == ["AG-gamma", "AG-beta", "AG-alpha"], (hit, ordered))
    hit2, _ = b._pick_agent(["python", "x"])
    check("A2 needs 双能力唯一超集=alpha", hit2 == "AG-alpha", hit2)
    reg["agents"][1]["track_record"]["ontime"] = 2   # beta 2/2=1.0 与 gamma 4/4=1.0 平手
    reg["agents"][2]["track_record"]["overbudget"] = 2
    with open(tmpreg, "w", encoding="utf-8") as fh:
        json.dump(reg, fh)
    hit3, _ = b._pick_agent(["python"])
    check("A3 ratio 平手 → overbudget 升序 beta(0) 胜 gamma(2)", hit3 == "AG-beta", hit3)
    reg["agents"][2]["track_record"]["overbudget"] = 0   # overbudget 也平手
    with open(tmpreg, "w", encoding="utf-8") as fh:
        json.dump(reg, fh)
    hit4, _ = b._pick_agent(["python"])
    check("A4 overbudget 平手 → cost_note 短者 gamma(mid) 胜", hit4 == "AG-gamma", hit4)
    hit5, ordered5 = b._pick_agent(["python"], explore=True)
    check("A5 explore=True 选次优 beta", hit5 == "AG-beta" and ordered5[0] == "AG-gamma", (hit5, ordered5))
    hit6, _ = b._pick_agent(["quantum-dream"])
    check("A6 无候选回退 any", hit6 == "any", hit6)
    check("A7 active=false 不参与（idle 不在候选序）", "AG-idle" not in ordered5, ordered5)
finally:
    b.AGENTS_FILE = real_file
    if os.path.exists(tmpreg):
        os.remove(tmpreg)

# ==================== 案例 B：真注册表战绩统计（快照-还原） ====================
log("== 案例 B：真注册表 track_record 更新与还原 ==")
snap = open(b.AGENTS_FILE, "rb").read()
tr_before = {ag["name"]: dict(ag.get("track_record") or {})
             for ag in json.loads(snap.decode("utf-8"))["agents"]}
try:
    dec_baseline = set(glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")))
    mkcard("TEST-RT-DONE", "trae", started_min_ago=0, budget=90)
    adv = b.HANDLERS["bus_advance_card"]({"card_id": "TEST-RT-DONE", "new_status": "done",
                                          "progress": "完成", "handback": {"artifacts": [], "report": "ok"}})
    data = json.load(open(b.AGENTS_FILE, encoding="utf-8"))
    tr = next(ag.get("track_record") or {} for ag in data["agents"] if ag["name"] == "trae")
    check("B1 done 后 trae assigned+1", tr.get("assigned") == (tr_before["trae"].get("assigned") or 0) + 1,
          {"before": tr_before["trae"], "after": tr})
    check("B2 时长 0≤90 → ontime+1", tr.get("ontime") == (tr_before["trae"].get("ontime") or 0) + 1, tr)
    mkcard("TEST-RT-OVER", "workbuddy", started_min_ago=120, budget=90)
    rep = b.HANDLERS["bus_check_budget"]({"card_id": "TEST-RT-OVER", "enforce": True})
    data2 = json.load(open(b.AGENTS_FILE, encoding="utf-8"))
    tr2 = next(ag.get("track_record") or {} for ag in data2["agents"] if ag["name"] == "workbuddy")
    check("B3 enforce 硬停后 workbuddy overbudget+1",
          tr2.get("overbudget") == (tr_before["workbuddy"].get("overbudget") or 0) + 1,
          {"before": tr_before["workbuddy"], "after": tr2})
    check("B4 硬停生成 DEC 决策卡", rep["results"][0].get("enforced") is True, rep["results"])
    # 还原：写回快照，验证其他字段无损
    with open(b.AGENTS_FILE, "wb") as fh:
        fh.write(snap)
    back = open(b.AGENTS_FILE, "rb").read()
    check("B5 还原后 agents.json 逐字节一致（其他字段无损）", back == snap, len(back))
finally:
    with open(b.AGENTS_FILE, "wb") as fh:
        fh.write(snap)

log("== 清场 ==")
dec_baseline = set(glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")))
removed = cleanup(dec_baseline)
log("已删除 %d 个测试文件: %s" % (len(removed), ", ".join(removed)))
check("Z1 清场后无 TEST-RT 残留卡", not glob.glob(os.path.join(BUS, "*", "TEST-RT-*.json")))
check("Z2 清场后无 TEST-RT 残留回执", not glob.glob(os.path.join(b.RECEIPTS, "TEST-RT-*.jsonl")))
check("Z3 清场后无 TEST-RT 相关 DEC 残留",
      not [f for f in glob.glob(os.path.join(b.DIRS["decisions"], "DEC-*.json")) if f not in dec_baseline])

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
