# -*- coding: utf-8 -*-
"""T20261130-011 route_preview 一致性测试（P0 修复验证）。
断言：任意 needs 下 t_route_preview().routed_to == _pick_agent(needs)[0]（同源）。
复用 T20261130-010 的 5 组实测场景 + 随机 needs 压力组。
"""
import io, os, sys, json

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus_mcp_server as m

AGENTS = json.load(io.open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents.json"), encoding="utf-8"))
AG_LIST = AGENTS.get("agents") if isinstance(AGENTS, dict) else AGENTS
if isinstance(AG_LIST, dict):
    AG_LIST = list(AG_LIST.values())
ALL_CAPS = sorted({c for ag in AG_LIST if ag.get("active", True) for c in (ag.get("capabilities") or [])})
FAKE = "不存在能力XYZ"

# 5 组固定场景（对齐 010 实测）+ 边界组
CASES = [
    ("空 needs", []),
    ("单一常见能力", [ALL_CAPS[0]] if ALL_CAPS else ["python"]),
    ("双能力交集", ALL_CAPS[:2] if len(ALL_CAPS) >= 2 else ["python"]),
    ("全能力", ALL_CAPS),
    ("含不存在能力", ["python", FAKE]),
    ("仅不存在能力", [FAKE]),
]

results, fails = [], 0
for name, needs in CASES:
    pv = m.t_route_preview({"needs": needs})
    hit, ordered = m._pick_agent(needs)
    ok = pv.get("routed_to") == hit
    results.append((name, needs, pv.get("routed_to"), hit, ordered, ok))
    if not ok:
        fails += 1

# 随机压力组：能力全集的 30 个随机子集（确定性种子）
import random
random.seed(20261130)
for i in range(30):
    k = random.randint(0, len(ALL_CAPS) if ALL_CAPS else 1)
    needs = random.sample(ALL_CAPS, k) if ALL_CAPS and k else []
    pv = m.t_route_preview({"needs": needs})
    hit, _ = m._pick_agent(needs)
    results.append(("随机组%d" % i, needs, pv.get("routed_to"), hit, [], pv.get("routed_to") == hit))
    if pv.get("routed_to") != hit:
        fails += 1

print("=" * 72)
print("route_preview 一致性测试（P0 修复验证）")
print("=" * 72)
for name, needs, pv, hit, ordered, ok in results[:6]:
    print("  [%s] %-14s needs=%s -> preview=%s assign=%s" % ("PASS" if ok else "FAIL", name, needs, pv, hit))
total = len(results)
print("  固定场景 6 组 + 随机压力 30 组 = %d 组" % total)
print("===== 自测结果: %d PASS / %d FAIL =====" % (total - fails, fails))
sys.exit(0 if fails == 0 else 1)
