#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentBus MCP 协议层验证（卡 T20261129-007 产出）

被测对象：mcp_server/bus_mcp_server.py 的 stdio JSON-RPC 实现
验证方式：subprocess 真启动 server，按行喂 JSON-RPC，逐条断言协议行为（不是直调 handler）

断言清单：
  P1  initialize  —— serverInfo.version == 2.0.0，protocolVersion 回显，capabilities.tools 存在
  P2  tools/list  —— 13 个工具名齐全且与 HANDLERS 一一对齐（无孤儿工具/无漏注册）
  P3  tools/call  —— 抽查 7 个工具真实可用：get_status / list_cards / route_preview /
                     check_budget / append_receipt / read_receipts / advance_card(TEST 卡)
  P4  未知工具    —— isError=true 且报错文案含工具名（不能静默成功）
  P5  JSON-RPC 框架——每行响应都合法 JSON、jsonrpc=2.0、id 与请求一一对应、stdout 无杂音
  P6  TEST 卡清场 —— read_receipts 能读到刚写的 1 行回执，脚本退出前删卡+删 jsonl

用法：python test_mcp_protocol.py [--keep]
退出码：0 = 全 PASS
"""
import sys
import os
import json
import time
import queue
import shutil
import threading
import subprocess
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BUS = os.environ.get("AGENTBUS_HOME") or os.path.dirname(HERE)
SERVER = os.path.join(HERE, "bus_mcp_server.py")
PY = sys.executable
RECEIPTS = os.path.join(BUS, "receipts")
os.makedirs(os.path.join(BUS, "inbox"), exist_ok=True)
os.makedirs(RECEIPTS, exist_ok=True)
KEEP = "--keep" in sys.argv
CID = "TEST-MCP-" + datetime.now().strftime("%H%M%S")

EXPECT_TOOLS = {
    "bus_assign_task", "bus_get_status", "bus_advance_card", "bus_escalate",
    "bus_read_artifact", "bus_list_cards", "bus_append_receipt", "bus_read_receipts",
    "bus_release_dependents", "bus_run_qa", "bus_register_agent", "bus_route_preview",
    "bus_check_budget", "bus_timeline",
}

LOG = []


def chk(name, ok, detail=""):
    LOG.append((name, bool(ok), str(detail)))
    print("  [%s] %-40s %s" % ("PASS" if ok else "FAIL", name, detail))
    return bool(ok)


class Client:
    """极简 MCP stdio 客户端：一行一请求，一行一响应"""

    def __init__(self):
        self.p = subprocess.Popen(
            [PY, SERVER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
        )
        self.q = queue.Queue()
        self.raw_lines = []
        threading.Thread(target=self._reader, daemon=True).start()
        self.n = 0

    def _reader(self):
        for line in self.p.stdout:
            self.q.put(line)

    def rpc(self, method, params=None, id_=None, timeout=15):
        self.n += 1
        rid = id_ if id_ is not None else self.n
        req = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            req["params"] = params
        self.p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        line = self.q.get(timeout=timeout)
        self.raw_lines.append(line)
        return rid, json.loads(line)

    def call(self, tool, args=None):
        rid, resp = self.rpc("tools/call", {"name": tool, "arguments": args or {}})
        txt = (resp.get("result", {}).get("content") or [{}])[0].get("text", "")
        is_err = resp.get("result", {}).get("isError", None)
        try:
            payload = json.loads(txt)
        except Exception:
            payload = {"_raw": txt}
        return rid, resp, payload, is_err

    def close(self):
        try:
            self.p.stdin.close()
        except Exception:
            pass
        try:
            self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def make_test_card():
    ts = datetime.now().isoformat(timespec="seconds")
    card = {"card_id": CID, "title": "TEST MCP 协议验证卡", "created": ts,
            "created_by": "workbuddy", "preferred_agent": "workbuddy", "needs": [],
            "claimed_by": "", "status": "pending", "heartbeat": ts, "started_at": "",
            "depends_on": [], "goal": "协议层验证用", "workspace": BUS,
            "context_files": [], "constraints": [], "steps": [], "qa_gates": [],
            "budget": {"max_minutes": 5}, "progress": "测试卡已建", "acceptance": [],
            "block_reason": "", "handback": {"artifacts": [], "report": ""},
            "cost_note": "", "review": ""}
    p = os.path.join(BUS, "inbox", CID + ".json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(card, fh, ensure_ascii=False, indent=2)
    return p


def cleanup():
    removed = []
    for folder in ("inbox", "doing", "blocked", "done"):
        p = os.path.join(BUS, folder, CID + ".json")
        if os.path.exists(p):
            os.remove(p)
            removed.append(p)
    p = os.path.join(RECEIPTS, CID + ".jsonl")
    if os.path.exists(p):
        os.remove(p)
        removed.append(p)
    return removed


def main():
    print("=" * 78)
    print("AgentBus MCP 协议层验证  card=%s" % CID)
    print("server = %s" % SERVER)
    print("=" * 78)
    cli = None
    try:
        make_test_card()
        cli = Client()

        # ---------- P1 initialize ----------
        rid, r = cli.rpc("initialize", {"protocolVersion": "2024-11-05"})
        info = r.get("result", {}).get("serverInfo", {})
        caps = r.get("result", {}).get("capabilities", {})
        chk("P1 initialize / serverInfo.version=2.0.0",
            info.get("version") == "2.0.0" and info.get("name") == "agentbus-orchestrator"
            and "tools" in caps and r.get("result", {}).get("protocolVersion") == "2024-11-05",
            "name=%s version=%s caps=%s" % (info.get("name"), info.get("version"), list(caps)))

        # ---------- P2 tools/list ----------
        rid, r = cli.rpc("tools/list")
        tools = [t["name"] for t in r.get("result", {}).get("tools", [])]
        sys.path.insert(0, HERE)
        import bus_mcp_server as b
        chk("P2 tools/list 核心 13 + bus_timeline 齐全且与 HANDLERS 对齐",
            len(tools) == 14 and set(tools) == EXPECT_TOOLS and set(tools) == set(b.HANDLERS.keys()),
            "%d 个 / 缺=%s 多=%s" % (len(tools),
                                     sorted(EXPECT_TOOLS - set(tools)) or "无",
                                     sorted(set(tools) - EXPECT_TOOLS) or "无"))
        # 每个工具都要有 inputSchema 与 description（MCP 客户端才能正确生成调用）
        no_schema = [t["name"] for t in r.get("result", {}).get("tools", [])
                     if not t.get("inputSchema") or not t.get("description")]
        chk("P2b 每个工具都有 inputSchema+description", not no_schema, no_schema or "全齐")

        # ---------- P3 tools/call 抽查 ----------
        _, _, p, e = cli.call("bus_get_status")
        ok_status = (e is False and p.get("summary", "").startswith("inbox="))
        chk("P3.1 bus_get_status 可用", ok_status, p.get("summary"))

        _, _, p, e = cli.call("bus_list_cards", {"folder": "inbox"})
        chk("P3.2 bus_list_cards 可用", e is False and isinstance(p.get("cards"), list),
            "count=%s 含测试卡=%s" % (p.get("count"),
                                      any(c.get("id") == CID for c in p.get("cards", []))))

        _, _, p, e = cli.call("bus_route_preview", {"needs": ["python", "文档写作"]})
        chk("P3.3 bus_route_preview 可用", e is False and p.get("routed_to") in
            ("workbuddy", "trae", "doubao", "harness", "any"),
            "needs=%s -> %s" % (p.get("needs"), p.get("routed_to")))

        _, _, p, e = cli.call("bus_check_budget", {})
        chk("P3.4 bus_check_budget 可用", e is False and "checked" in p,
            "checked=%s msg=%s" % (p.get("checked"), (p.get("msg") or "")[:40]))

        _, _, p, e = cli.call("bus_append_receipt",
                              {"card_id": CID, "actor": "workbuddy",
                               "event": "note", "note": "MCP 协议层验证写入"})
        chk("P3.5 bus_append_receipt 可用", e is False and p.get("ok") is True, p.get("msg"))

        _, _, p, e = cli.call("bus_read_receipts", {"card_id": CID})
        rows = p.get("receipts", [])
        chk("P3.6 bus_read_receipts 读回刚写的 1 行进 P6",
            e is False and p.get("count") == 1 and rows and rows[0]["card_id"] == CID
            and rows[0]["note"] == "MCP 协议层验证写入",
            "count=%s actor=%s" % (p.get("count"), rows[0]["actor"] if rows else "-"))

        _, _, p, e = cli.call("bus_advance_card",
                              {"card_id": CID, "new_status": "claimed",
                               "claimed_by": "workbuddy", "progress": "MCP 协议验证：领单"})
        _, _, p2, e2 = cli.call("bus_read_receipts", {"card_id": CID})
        chk("P3.7 bus_advance_card 走协议层也能推进+留痕",
            e is False and p.get("status") == "claimed" and p.get("folder") == "doing"
            and p2.get("count") == 2,
            "status=%s folder=%s receipts=%s" % (p.get("status"), p.get("folder"), p2.get("count")))

        # ---------- P4 未知工具 ----------
        _, _, p, e = cli.call("bus_does_not_exist", {})
        chk("P4 未知工具返回 isError=true",
            e is True and "bus_does_not_exist" in json.dumps(p, ensure_ascii=False),
            "isError=%s" % e)

        # ---------- P5 JSON-RPC 框架 ----------
        # 手工发一条 id 不同的请求，验证 id 回显；并检查所有历史响应行都是合法 JSON
        rid, r = cli.rpc("tools/list", id_=999)
        id_echo = (r.get("id") == 999)
        bad = []
        for ln in cli.raw_lines:
            try:
                o = json.loads(ln)
                if o.get("jsonrpc") != "2.0" or "id" not in o:
                    bad.append(ln[:60])
            except Exception:
                bad.append(ln[:60])
        chk("P5 JSON-RPC 框架（合法 JSON/2.0/id 回显/无杂音）",
            id_echo and not bad,
            "id_echo=%s 脏行=%d 响应行=%d" % (id_echo, len(bad), len(cli.raw_lines)))

        # ---------- P7 未知方法 / 坏行必须有 error 响应（不能静默吞掉） ----------
        rid, r = cli.rpc("resources/list", id_=1001)
        chk("P7a 未知方法返回 -32601 error",
            (r.get("error") or {}).get("code") == -32601 and r.get("id") == 1001,
            "error=%s" % (r.get("error") or {}).get("code"))
        cli.p.stdin.write("{ this is not json }\n")
        cli.p.stdin.flush()
        bad_resp = json.loads(cli.q.get(timeout=10))
        chk("P7b 坏 JSON 行返回 -32700 parse error 且 id=null",
            (bad_resp.get("error") or {}).get("code") == -32700 and bad_resp.get("id") is None,
            "error=%s id=%r" % ((bad_resp.get("error") or {}).get("code"), bad_resp.get("id")))

        # ---------- P6 清场 ----------
        cli.close()
        removed = cleanup()
        left = [q for q in (os.path.join(RECEIPTS, CID + ".jsonl"),
                            os.path.join(BUS, "inbox", CID + ".json"),
                            os.path.join(BUS, "doing", CID + ".json"))
                if os.path.exists(q)]
        chk("P6 TEST 卡与回执已清场", not left, "删除 %d 个文件，残留 %s" % (len(removed), left or "无"))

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
        if cli and cli.p.poll() is None:
            cli.close()
        if not KEEP:
            cleanup()


if __name__ == "__main__":
    sys.exit(main())
