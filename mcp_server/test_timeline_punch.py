#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T20261130-005 步骤3：bus_timeline 接入 punch-log 统一审计视图 测试。

跑法：
  C:\\Users\\Apple\\AppData\\Local\\Programs\\Python\\Python312\\python.exe test_timeline_punch.py

四组断言（直调 HANDLERS，临时 receipts/punch-log 目录 monkeypatch，测完清场零残留）：
  A. 缺省兼容：不传 include_punch → 只回 receipts，全部条目 source=receipts
  B. 合并排序：include_punch=true → punch 行并入，全时间线 ts 非降
  C. 来源标记：punch 行 source=punch/actor=punch/event=punch-log/note=日志原文；
     receipts 行 source=receipts；ts 日期取自文件名拼接正确
  D. fail-soft：损坏行跳过不炸、空行跳过、无日期文件名跳过、card_id 过滤时 punch 行不出现
"""
import os, sys, json, glob, shutil, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import bus_mcp_server as b

RESULTS = []

def log(m):
    print(m)

def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    log(("  PASS  " if cond else "  FAIL  ") + name + (("  | " + str(detail)) if detail else ""))

tmp = tempfile.mkdtemp(prefix="test_tl_punch_")
rec_dir = os.path.join(tmp, "receipts")
punch_dir = os.path.join(tmp, "punch-log")
os.makedirs(rec_dir)
os.makedirs(punch_dir)

def row(cid, ts, event):
    return {"ts": ts, "card_id": cid, "actor": "trae", "event": event,
            "from": "", "to": "", "note": "n", "source": ""}

with open(os.path.join(rec_dir, "TEST-TL-A.jsonl"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps(row("TEST-TL-A", "2026-11-30T00:05:00", "claimed"), ensure_ascii=False) + "\n")
with open(os.path.join(rec_dir, "TEST-TL-B.jsonl"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps(row("TEST-TL-B", "2026-11-30T00:10:00", "done"), ensure_ascii=False) + "\n")

with open(os.path.join(punch_dir, "punch-20261130-004907.log"), "w", encoding="utf-8") as fh:
    fh.write("[00:49:07] 实测开始：WorkBuddy PID=13500\n")
    fh.write("\n")                                # 空行跳过
    fh.write("garbage line without timestamp\n")  # 损坏行跳过
    fh.write("[00:49:08] 窗口已激活\n")
with open(os.path.join(punch_dir, "punch-badname.log"), "w", encoding="utf-8") as fh:
    fh.write("[00:49:09] 文件名无日期戳，应整文件跳过\n")

real_receipts, real_bus = b.RECEIPTS, b.BUS
b.RECEIPTS, b.BUS = rec_dir, tmp
try:
    log("== A. 缺省兼容 ==")
    r1 = b.HANDLERS["bus_timeline"]({})
    ev1 = r1.get("events", [])
    check("A1 不传 include_punch 只回 receipts 行（无 punch 行）",
          r1.get("ok") is True and len(ev1) == 2 and all(x.get("source") == "receipts" for x in ev1),
          [x.get("source") for x in ev1])
    check("A2 既有行为不变（跨文件 ts 排序）",
          [x["ts"] for x in ev1] == ["2026-11-30T00:05:00", "2026-11-30T00:10:00"], [x["ts"] for x in ev1])

    log("== B. 合并排序 ==")
    r2 = b.HANDLERS["bus_timeline"]({"include_punch": True})
    ev2 = r2.get("events", [])
    ts2 = [x.get("ts", "") for x in ev2]
    check("B1 receipts+punch 合并（2+2 行）", len(ev2) == 4, len(ev2))
    check("B2 全时间线 ts 非降", ts2 == sorted(ts2), ts2)
    check("B3 punch 行排在 receipts 之后（按 ts）",
          ts2 == ["2026-11-30T00:05:00", "2026-11-30T00:10:00",
                  "2026-11-30T00:49:07", "2026-11-30T00:49:08"], ts2)

    log("== C. 来源标记 ==")
    p_rows = [x for x in ev2 if x.get("source") == "punch"]
    r_rows = [x for x in ev2 if x.get("source") == "receipts"]
    check("C1 source=receipts|punch 双向标记", len(p_rows) == 2 and len(r_rows) == 2,
          {"punch": len(p_rows), "receipts": len(r_rows)})
    check("C2 punch 行 actor/event/note 正确",
          all(x.get("actor") == "punch" and x.get("event") == "punch-log" and x.get("note")
              for x in p_rows), [x.get("note") for x in p_rows])
    check("C3 损坏行与空行未混入、无日期文件被跳过",
          all("garbage" not in (x.get("note") or "") for x in p_rows) and
          all("文件名无日期戳" not in (x.get("note") or "") for x in p_rows), len(p_rows))

    log("== D. fail-soft 与过滤 ==")
    r3 = b.HANDLERS["bus_timeline"]({"include_punch": True, "card_id": "TEST-TL-A"})
    check("D1 card_id 过滤只回该卡 receipts 行（punch 行 card_id 为空不混入）",
          len(r3.get("events", [])) == 1 and r3["events"][0]["card_id"] == "TEST-TL-A",
          r3.get("count"))
    # punch-log 目录缺失也不炸
    b.BUS = os.path.join(tmp, "no-such-dir")
    r4 = b.HANDLERS["bus_timeline"]({"include_punch": True})
    check("D2 punch-log 目录缺失 fail-soft 只回 receipts",
          r4.get("ok") is True and all(x.get("source") == "receipts" for x in r4.get("events", [])),
          r4.get("count"))
finally:
    b.RECEIPTS, b.BUS = real_receipts, real_bus
    shutil.rmtree(tmp, ignore_errors=True)

log("== 清场 ==")
check("Z1 临时目录已删", not os.path.exists(tmp), tmp)
check("Z2 真 receipts/punch-log 未被测试改动",
      len(glob.glob(os.path.join(b.RECEIPTS, "TEST-TL-*.jsonl"))) == 0)

fails = [n for n, ok, _ in RESULTS if not ok]
log("")
log("汇总: %d/%d PASS" % (len(RESULTS) - len(fails), len(RESULTS)))
if fails:
    log("失败项: %s" % ", ".join(fails))
    sys.exit(1)
log("ALL PASS")
