#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentBus 能力路由矩阵测试（卡 T20261129-008 产出）

被测对象：agents.json 能力表 + t_route_preview / t_assign_task 的路由实现
测试方式：直调 HANDLERS（不落业务卡），TEST 前缀卡与临时 agent 登记测完即清

断言清单：
  C1  能力表体检  —— 4 个 agent 的 name 未变（只准改能力，不准改名）
  C2  无重复声明  —— 同一能力不得由多方声明；『飞书写入』只归 trae（唯一有实现+凭证+成功痕迹者）
  C3  可追溯      —— 每个 agent 必有非空 evidence（声明必须写清核实依据或待核原因）
  C4  路由矩阵    —— ≥8 组 needs 命中预期 agent（含组合能力、生僻能力、停用 agent 独有能力）
  C5  预演=实派   —— route_preview 与 assign_task 实卡路由必须同结果（含空 needs 边界）
  C6  清场        —— 临时 agent 登记回滚、TEST 卡与回执删除，总线不留垃圾

用法：python test_capability_routing.py [--keep]
退出码：0 = 全 PASS
"""
import sys
import os
import io
import json
import glob
import shutil
import tempfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BUS = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import bus_mcp_server as b  # noqa: E402

KEEP = "--keep" in sys.argv
AGENTS = os.path.join(BUS, "agents.json")
RECEIPTS = os.path.join(BUS, "receipts")
LOG = []
STAMP = datetime.now().strftime("%H%M%S")
OFF_AGENT = "TEST-AGENT-OFF-" + STAMP

# 路由矩阵：needs -> 期望落在谁头上（None = any，即没有 agent 能完全满足）
MATRIX = [
    ("G1 单一专有能力",      ["tdx数据"],                 "trae"),
    ("G2 文档类",            ["文档写作"],                "workbuddy"),
    ("G3 全自动通道",        ["全自动CLI"],               "harness"),
    ("G4 组合能力 子集匹配", ["tdx数据", "python"],       "trae"),
    ("G5 生僻能力 无人接",   ["量子退火调参"],            "any"),
    ("G6 停用 agent 独有",   ["停用独有能力zzz"],         "any"),
    ("G7 连接器能力",        ["腾讯文档"],                "workbuddy"),
    ("G8 通用能力 顺序优先", ["python"],                  "trae"),
    ("G9 飞书改走 trae",     ["飞书写入"],                "trae"),
]


def chk(name, ok, detail=""):
    LOG.append((name, bool(ok), str(detail)))
    print("  [%s] %-34s %s" % ("PASS" if ok else "FAIL", name, detail))
    return bool(ok)


def route(needs):
    return b.HANDLERS["bus_route_preview"]({"needs": needs}).get("routed_to")


def main():
    print("=" * 78)
    print("AgentBus 能力路由矩阵测试")
    print("=" * 78)

    # agents.json 原始快照（C6 回滚用）
    snap = os.path.join(tempfile.gettempdir(), "agents.snapshot.%s.json" % STAMP)
    shutil.copy2(AGENTS, snap)
    made_cards = []

    try:
        with io.open(AGENTS, encoding="utf-8") as fh:
            cfg = json.load(fh)
        agents = cfg["agents"]
        by_name = {a["name"]: a for a in agents}

        # ---------- C1 name 未变 ----------
        want_names = {"trae", "workbuddy", "doubao", "harness"}
        chk("C1 agent name 未变（只准改能力）", set(by_name) == want_names,
            "实际=%s" % sorted(by_name))

        # ---------- C2 专有能力不得重复声明 ----------
        # 通用底座能力（python/本地文件域/文档写作/联网检索）多方共持是正常的，
        # 判重复只对「专有能力」有意义：飞书写入、tdx数据、全自动CLI 这类不可替代通道。
        SHARED_BASE = {"python", "本地文件域", "文档写作", "联网检索"}
        owners = {}
        for a in agents:
            for c in a.get("capabilities", []):
                owners.setdefault(c, []).append(a["name"])
        dup_special = {k: v for k, v in owners.items()
                       if len(v) > 1 and k not in SHARED_BASE}
        chk("C2 专有能力无多方重复声明", not dup_special,
            dup_special or "无重复（共享底座：%s）" % sorted(SHARED_BASE & set(owners)))
        feishu_caps = [c for c in owners if "飞书" in c]
        chk("C2b 飞书类能力只归 trae（唯一核实通道）",
            feishu_caps == ["飞书写入"] and owners.get("飞书写入") == ["trae"],
            "飞书类能力=%s 归属=%s" % (feishu_caps, owners.get("飞书写入")))
        unver = {a["name"]: a.get("capabilities_unverified", []) for a in agents}
        chk("C2c 被移出的声明有落档（capabilities_unverified）",
            "飞书写入" in unver.get("workbuddy", []) and "飞书全家桶" in unver.get("doubao", []),
            "workbuddy=%s doubao=%s" % (unver.get("workbuddy"), unver.get("doubao")))

        # ---------- C3 可追溯 ----------
        no_ev = [a["name"] for a in agents if not (a.get("evidence") or "").strip()]
        chk("C3 每个 agent 都有核实依据 evidence", not no_ev, no_ev or "全有")

        # ---------- C4 路由矩阵 ----------
        print("\n路由矩阵：")
        bad = []
        for label, needs, want in MATRIX:
            got = route(needs)
            if got != want:
                bad.append("%s needs=%s 期望%s 实际%s" % (label, needs, want, got))
            chk(label, got == want, "needs=%s -> %s" % (needs, got))

        # 停用 agent 专项：登记一个 active=false 且独占某项能力的 agent，看是否被绕开
        b.HANDLERS["bus_register_agent"]({
            "name": OFF_AGENT, "capabilities": ["停用独有能力zzz"],
            "cost_note": "TEST 用停用 agent", "active": False,
        })
        got_off = route(["停用独有能力zzz"])
        chk("G6b 停用 agent 被绕开（active=false 不参与派单）",
            got_off != OFF_AGENT, "独占能力 needs=[].. -> %s" % got_off)

        # 再把同一个 agent 打开，确认它能被命中（证明上面是 active 在起作用，不是能力没登记）
        b.HANDLERS["bus_register_agent"]({
            "name": OFF_AGENT, "capabilities": ["停用独有能力zzz"], "active": True,
        })
        got_on = route(["停用独有能力zzz"])
        chk("G6c 同一 agent 打开后即被命中（证伪『没登记』而非『被停用』）",
            got_on == OFF_AGENT, "-> %s" % got_on)

        # ---------- C5 预演 = 实派 ----------
        print("\n预演/实派一致性：")
        need = ["文档写作"]
        prev = route(need)
        r = b.HANDLERS["bus_assign_task"]({
            "title": "TEST 路由一致性抽查（自动删除）", "goal": "验证 assign_task 与 route_preview 同结果",
            "needs": need,
        })
        cid = r.get("card_id", "")
        if cid:
            made_cards.append(cid)
        chk("C5a 非空 needs：实派 == 预演",
            r.get("preferred_agent") == prev == "workbuddy",
            "preview=%s assign=%s routed_by=%s" % (prev, r.get("preferred_agent"), r.get("routed_by")))

        # 空 needs 边界：assign_task 走 `if not pref and needs` → 空列表为假 → any
        r2 = b.HANDLERS["bus_assign_task"]({
            "title": "TEST 空 needs 边界（自动删除）", "goal": "验证空 needs 路由一致",
            "needs": [],
        })
        if r2.get("card_id"):
            made_cards.append(r2["card_id"])
        prev_empty = route([])
        chk("C5b 空 needs：实派 == 预演（边界）",
            prev_empty == r2.get("preferred_agent"),
            "preview([])=%s assign(needs=[])=%s" % (prev_empty, r2.get("preferred_agent")))

        npass = sum(1 for _, ok, _ in LOG if ok)
        print("\n" + "-" * 78)
        print("结果：%d/%d PASS%s" % (npass, len(LOG), "" if npass == len(LOG) else "  ← 有失败项"))
        if bad:
            print("失败明细：")
            for x in bad:
                print("  - " + x)
        print("-" * 78)
        return 0 if npass == len(LOG) else 1

    except Exception as e:
        import traceback
        traceback.print_exc()
        chk("未捕获异常", False, repr(e))
        return 1
    finally:
        # ---------- C6 清场 ----------
        if KEEP:
            print("\n--keep：保留现场（agents 快照 %s，测试卡 %s）" % (snap, made_cards))
        else:
            shutil.copy2(snap, AGENTS)          # 回滚 agents.json（撤掉 TEST agent）
            os.remove(snap)
            removed = []
            for cid in made_cards:
                for folder in ("inbox", "doing", "blocked", "done"):
                    p = os.path.join(BUS, folder, cid + ".json")
                    if os.path.exists(p):
                        os.remove(p)
                        removed.append(p)
                p = os.path.join(RECEIPTS, cid + ".jsonl")
                if os.path.exists(p):
                    os.remove(p)
                    removed.append(p)
            left = [p for p in glob.glob(os.path.join(BUS, "*", OFF_AGENT + "*"))]
            with io.open(AGENTS, encoding="utf-8") as fh:
                names = [a["name"] for a in json.load(fh)["agents"]]
            chk("C6 清场（agents 已回滚 + TEST 卡已删）",
                OFF_AGENT not in names and not left,
                "删除 %d 个文件，agents=%s" % (len(removed), names))
            print("清场：删除 %d 个文件；TEST 卡 %s" % (len(removed), made_cards or "无"))


if __name__ == "__main__":
    sys.exit(main())
