#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentBus 回执链 append-only 审计（卡 T20261129-006 产出）

被测对象：mcp_server/bus_mcp_server.py 的 _receipt() / t_append_receipt() /
          t_advance_card() / t_escalate() / t_read_receipts()

审计口径（六条硬断言）：
  A1 行数对账    —— 回执行数 == 驱动侧对这一张卡的「变更类调用」次数（不多记不漏记）
  A2 时间单调    —— ts 单调不减（同秒并发允许相等）
  A3 状态链完整  —— advanced 事件按序拼起来必须是无断裂、无跳号的 pending→claimed→doing→blocked→done
  A4 升级留痕    —— escalated 事件在案，且指向真实决策卡号
  A5 物理 append —— 每次写入后历史行逐字不变、行数严格递增（append-only 的实证，不是看代码猜）
  A6 孤儿拒绝    —— 对不存在的卡追加回执必须被拒，且不得凭空生成 .jsonl

清场：卡文件（inbox/doing/blocked/done 四处）+ receipts/<card>.jsonl + 决策卡及其回执，
      默认全删；加 --keep 保留现场供人工查看。

用法：
    python test_receipts_audit.py [--keep]
退出码：0 = 全 PASS，1 = 有 FAIL
"""
import sys
import os
import json
import shutil
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bus_mcp_server as b  # noqa: E402

KEEP = "--keep" in sys.argv
CID = "TEST-AUDIT-" + datetime.now().strftime("%H%M%S")
LOG = []          # [(name, ok, detail)]
CALLS = []        # 驱动侧变更类调用台账（用于 A1 对账）


def chk(name, ok, detail=""):
    LOG.append((name, bool(ok), str(detail)))
    print("  [%s] %-46s %s" % ("PASS" if ok else "FAIL", name, detail))
    return bool(ok)


def call(tool, args, mutating=True):
    """直调 handler；mutating=True 记入调用台账"""
    res = b.HANDLERS[tool](args)
    if mutating:
        CALLS.append((tool, args.get("card_id", "")))
    return res


def snap():
    """读回执文件的原始行（去尾部换行），用于前缀比对"""
    p = os.path.join(b.RECEIPTS, CID + ".jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as fh:
        return [ln.rstrip("\n") for ln in fh if ln.strip()]


def make_test_card():
    """按 v2 卡字段手搓一张 TEST 卡（不用 bus_assign_task：它只生成 T 前缀卡号，不符合
    『测试卡一律 TEST 前缀』约束，此点已写入 handback 报告）"""
    ts = datetime.now().isoformat(timespec="seconds")
    card = {
        "card_id": CID,
        "title": "TEST 回执链审计卡（自动生成，测完即删）",
        "created": ts,
        "created_by": "workbuddy",
        "preferred_agent": "workbuddy",
        "needs": [],
        "claimed_by": "",
        "status": "pending",
        "heartbeat": ts,
        "started_at": "",
        "depends_on": [],
        "goal": "回执链 append-only 审计用，不产生业务产物",
        "workspace": b.BUS,
        "context_files": [],
        "constraints": [],
        "steps": [],
        "qa_gates": [],
        "budget": {"max_minutes": 5},
        "progress": "测试卡已建",
        "acceptance": [],
        "block_reason": "",
        "handback": {"artifacts": [], "report": ""},
        "cost_note": "",
        "review": "",
    }
    p = os.path.join(b.DIRS["inbox"], CID + ".json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(card, fh, ensure_ascii=False, indent=2)
    return p


def cleanup(dec_id=""):
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        p = os.path.join(b.DIRS[folder], CID + ".json")
        if os.path.exists(p):
            os.remove(p)
            removed.append(p)
    for cid in [CID] + ([dec_id] if dec_id else []):
        p = os.path.join(b.RECEIPTS, cid + ".jsonl")
        if os.path.exists(p):
            os.remove(p)
            removed.append(p)
        p = os.path.join(b.DIRS["decisions"], cid + ".json")
        if os.path.exists(p):
            os.remove(p)
            removed.append(p)
    return removed


def main():
    print("=" * 78)
    print("AgentBus 回执链审计  card=%s  bus=%s" % (CID, b.BUS))
    print("=" * 78)

    dec_id = ""
    try:
        # ---------- 0. 建卡 + 开场快照 ----------
        make_test_card()
        s0 = snap()
        call("bus_append_receipt", {"card_id": CID, "actor": "doubao-main",
                                   "event": "assigned", "to_status": "inbox",
                                   "note": "审计测试卡建立"})
        s1 = snap()
        print("\n步骤 1/6  assigned     行数 %d -> %d" % (len(s0), len(s1)))

        # ---------- 1-3. 状态推进 ----------
        call("bus_advance_card", {"card_id": CID, "new_status": "claimed",
                                  "claimed_by": "workbuddy", "progress": "审计：领单"})
        s2 = snap()
        print("步骤 2/6  claimed      行数 %d -> %d" % (len(s1), len(s2)))

        call("bus_advance_card", {"card_id": CID, "new_status": "doing",
                                  "progress": "审计：执行中"})
        s3 = snap()
        print("步骤 3/6  doing        行数 %d -> %d" % (len(s2), len(s3)))

        call("bus_advance_card", {"card_id": CID, "new_status": "blocked",
                                  "block_reason": "审计：人为制造 blocked 态",
                                  "progress": "审计：阻塞"})
        s4 = snap()
        print("步骤 4/6  blocked      行数 %d -> %d" % (len(s3), len(s4)))

        # ---------- 4. 升级决策卡（关键：卡此刻在 blocked，回执必须照样留痕） ----------
        esc = call("bus_escalate", {
            "card_id": CID,
            "title": "TEST 审计用决策卡",
            "phenomenon": "回执链审计需要 escalated 事件",
            "cause": "测试驱动",
            "options": [{"label": "A", "cost": "0", "consequence": "无"},
                        {"label": "B", "cost": "0", "consequence": "无"}],
            "my_suggestion": "A",
        })
        dec_id = esc.get("decision_id", "")
        s5 = snap()
        print("步骤 5/6  escalate     行数 %d -> %d  decision=%s" % (len(s4), len(s5), dec_id))

        # ---------- 5. 收口 done ----------
        call("bus_advance_card", {"card_id": CID, "new_status": "done",
                                  "progress": "审计：收口",
                                  "handback": {"artifacts": [], "report": "测试卡，无产物"}})
        s6 = snap()
        print("步骤 6/6  done         行数 %d -> %d" % (len(s5), len(s6)))

        # ---------- A6. 孤儿回执必须被拒（放在读链前，确保不污染本卡） ----------
        print("\n附加：孤儿回执拒绝")
        orphan = "TEST-ORPHAN-NOT-EXIST"
        r = call("bus_append_receipt", {"card_id": orphan, "event": "note"},
                 mutating=False)
        orphan_file = os.path.join(b.RECEIPTS, orphan + ".jsonl")
        chk("A6 孤儿追加被拒", (r.get("ok") is False) and (not os.path.exists(orphan_file)),
            "ok=%s file_exists=%s" % (r.get("ok"), os.path.exists(orphan_file)))

        # ---------- 读链 ----------
        rr = call("bus_read_receipts", {"card_id": CID}, mutating=False)
        rows = rr.get("receipts", [])
        print("\n回执链全文（%d 行）：" % len(rows))
        for i, row in enumerate(rows, 1):
            print("  %d. %s %-10s %-10s %s->%s  %s" % (
                i, row["ts"], row["actor"], row["event"],
                row["from"] or "-", row["to"] or "-", (row["note"] or "")[:52]))

        print("\n断言：")
        # ---------- A1 行数对账 ----------
        n_calls = len(CALLS)
        chk("A1 行数==变更类调用次数", len(rows) == n_calls,
            "receipts=%d calls=%d %s" % (len(rows), n_calls, [c[0] for c in CALLS]))

        # ---------- A2 ts 单调不减 ----------
        ts = [datetime.fromisoformat(r["ts"]) for r in rows]
        mono = all(ts[i] <= ts[i + 1] for i in range(len(ts) - 1))
        chk("A2 时间戳单调不减", mono,
            "%s .. %s" % (rows[0]["ts"], rows[-1]["ts"]) if rows else "无行")

        # ---------- A3 advanced 状态链无断裂 ----------
        adv = [r for r in rows if r["event"] == "advanced"]
        want = ["pending", "claimed", "doing", "blocked", "done"]
        got_link = []
        broken = []
        for i, r in enumerate(adv):
            got_link.append(r["from"])
            if i > 0 and adv[i - 1]["to"] != r["from"]:
                broken.append("第%d条 from=%s 但上一条 to=%s" % (i + 1, r["from"], adv[i - 1]["to"]))
        got_link.append(adv[-1]["to"] if adv else "")
        chain_ok = (not broken) and (got_link == want)
        chk("A3 状态链 pending→…→done 无断裂", chain_ok,
            "链=%s broken=%s" % ("→".join(got_link), broken or "none"))

        # ---------- A4 escalated 在案 ----------
        esc_rows = [r for r in rows if r["event"] == "escalated"]
        dec_file = os.path.join(b.DIRS["decisions"], dec_id + ".json") if dec_id else ""
        dec_ok = bool(dec_id) and os.path.exists(dec_file)
        dec_card = {}
        if dec_ok:
            with open(dec_file, encoding="utf-8") as fh:
                dec_card = json.load(fh)
        chk("A4 escalated 事件在案且指向真决策卡",
            len(esc_rows) == 1 and dec_ok and dec_card.get("related_card") == CID
            and dec_id in (esc_rows[0]["note"] if esc_rows else ""),
            "escalated=%d dec=%s related=%s" % (len(esc_rows), dec_id,
                                                dec_card.get("related_card")))

        # ---------- A5 物理 append-only ----------
        snaps = [s0, s1, s2, s3, s4, s5, s6]
        prefix_ok, grow_ok, detail = True, True, []
        for i in range(1, len(snaps)):
            prev, cur = snaps[i - 1], snaps[i]
            if cur[:len(prev)] != prev:
                prefix_ok = False
                detail.append("第%d次写入改写了历史行" % i)
            if len(cur) <= len(prev):
                grow_ok = False
                detail.append("第%d次写入未增长(%d->%d)" % (i, len(prev), len(cur)))
        chk("A5 append-only（历史行逐字不变+行数递增）", prefix_ok and grow_ok,
            "snap=%s %s" % ([len(s) for s in snaps], detail or "全部前缀一致"))

        # ---------- 收尾统计 ----------
        npass = sum(1 for _, ok, _ in LOG if ok)
        print("\n" + "-" * 78)
        print("结果：%d/%d PASS%s" % (npass, len(LOG), "" if npass == len(LOG) else "  ← 有失败项"))
        print("-" * 78)
        return 0 if npass == len(LOG) else 1

    except Exception as e:
        import traceback
        traceback.print_exc()
        chk("未捕获异常", False, repr(e))
        return 1
    finally:
        if KEEP:
            print("\n--keep 指定：保留现场 %s（receipts/%s.jsonl 未删）" % (CID, CID))
        else:
            removed = cleanup(dec_id)
            print("\n清场：删除 %d 个文件" % len(removed))
            for p in removed:
                print("  - " + p)


if __name__ == "__main__":
    sys.exit(main())
