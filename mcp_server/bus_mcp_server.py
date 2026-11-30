#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentBus orchestrator MCP server v2.0 (stdio, zero-dependency).

v2 新增（2026-11-29，借鉴 Claude Code Agent Teams / Retinue / lindy-orchestrator / agent-bus / Paperclip）：
  - 回执链（append-only，抄 Retinue）：每卡一份 receipts/<card_id>.jsonl，状态变更只追加不覆写
  - 依赖自动解锁（抄 Claude Code Agent Teams）：卡 done 时自动扫全库解冻依赖满足的卡
  - QA gate（抄 lindy-orchestrator）：卡上 qa_gates 命令数组，机器跑门
  - 能力路由（抄 agent-bus）：needs 匹配 agents.json 注册能力自动派单
  - 预算硬停（抄 Paperclip）：budget.max_minutes 超时挂起升决策卡
原 v1 五工具行为向后兼容。

协议：MCP JSON-RPC over stdio。豆包工作以本地 MCP server 方式注册本文件即可。
"""
import sys, json, os, glob, shutil, subprocess, re
from datetime import datetime

BUS = os.environ.get("AGENTBUS_HOME") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIRS = {
    "inbox":    os.path.join(BUS, "inbox"),
    "doing":    os.path.join(BUS, "doing"),
    "done":     os.path.join(BUS, "done"),
    "blocked":  os.path.join(BUS, "blocked"),
    "decisions": os.path.join(BUS, "decisions"),
    "artifacts": os.path.join(BUS, "artifacts"),
}
RECEIPTS = os.path.join(BUS, "receipts")
MEMORY_DIR = os.path.join(BUS, "memory")
for _d in DIRS.values():
    os.makedirs(_d, exist_ok=True)
os.makedirs(RECEIPTS, exist_ok=True)
os.makedirs(MEMORY_DIR, exist_ok=True)   # v2.1 共享记忆层：目录由代码确保存在
AGENTS_FILE = os.path.join(BUS, "agents.json")
STALE_MINUTES = 20          # 心跳超时（疑似卡住）
DEFAULT_BUDGET_MIN = 90     # 卡未写 budget 时的兜底执行上限
# v2.3（T20261130-006）主动告警阈值：『等待必须被喊出来』从纪律升级为机制
BLOCK_STALE_MIN = 15        # ① blocked 卡心跳超此分钟数 → blocked停滞告警
INBOX_IDLE_MIN = 30         # ③ inbox 卡停留超此分钟数无人领 → inbox滞留告警

def now():
    return datetime.now().isoformat(timespec="seconds")

# ---------------- 基础设施 ----------------

def _next_card_id(prefix="T"):
    day = datetime.now().strftime("%Y%m%d")
    n = 1
    for d in list(DIRS.values()) + [DIRS["decisions"]]:
        for f in glob.glob(os.path.join(d, prefix + day + "-*") + ".json"):
            try:
                num = int(os.path.basename(f).rsplit("-", 1)[1].split(".")[0])
                if num >= n: n = num + 1
            except Exception:
                pass
    return "%s%s-%03d" % (prefix, day, n)

def _find_card(cid):
    """返回 (folder, path, card) 或 (None, None, None)"""
    for folder in ("inbox", "doing", "blocked", "done"):
        p = os.path.join(DIRS[folder], cid + ".json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as fh:
                return folder, p, json.load(fh)
    return None, None, None

def _save_card(card, folder):
    path = os.path.join(DIRS[folder], card["card_id"] + ".json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(card, fh, ensure_ascii=False, indent=2)
    return path

def _move(src_folder, card_id, dst_folder):
    src = os.path.join(DIRS[src_folder], card_id + ".json")
    if os.path.exists(src):
        shutil.move(src, os.path.join(DIRS[dst_folder], card_id + ".json"))
        return True
    return False

def _minutes_since(ts):
    try:
        delta = datetime.now() - datetime.fromisoformat(ts)
        return int(delta.total_seconds() // 60)
    except Exception:
        return 99999

def _receipt(cid, actor, event, frm="", to="", note=""):
    """append-only 回执链（抄 Retinue）：一次一行 JSON，永不覆写历史"""
    os.makedirs(RECEIPTS, exist_ok=True)
    row = {"ts": now(), "card_id": cid, "actor": actor, "event": event,
           "from": frm, "to": to, "note": note}
    with open(os.path.join(RECEIPTS, cid + ".jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")

def _load_agents():
    try:
        with open(AGENTS_FILE, encoding="utf-8") as fh:
            return json.load(fh).get("agents", [])
    except Exception:
        return []

BLOCK_KINDS = ("waiting_input", "waiting_dependency", "waiting_budget", "waiting_auth")

def _agent_group(name):
    """v2.1 并发组（容错读 agents.json，字段缺失缺省=agent 自身 name）"""
    if not name:
        return ""
    for ag in _load_agents():
        if ag.get("name") == name:
            return ag.get("concurrency_group") or name
    return name  # 未注册 agent 缺省为自己的名字（同名仍互斥）

def _bump_track(agent, field):
    """v2.1 战绩统计：读-改-写最小窗口更新 agents.json 里该 agent 的 track_record 数值。
    只动 track_record 数字，其他字段原样保留；agent 未注册则不新增条目"""
    if not agent or field not in ("assigned", "ontime", "overbudget"):
        return False
    try:
        with open(AGENTS_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        for ag in data.get("agents", []):
            if ag.get("name") == agent:
                tr = ag.setdefault("track_record", {})
                tr[field] = (tr.get(field) or 0) + 1
                with open(AGENTS_FILE, "w", encoding="utf-8") as fh2:
                    json.dump(data, fh2, ensure_ascii=False, indent=1)
                return True
    except Exception:
        pass
    return False

def _pick_agent(needs, explore=False):
    """v2.1 路由升级：候选=active 且 needs⊆capabilities。
    排序=capabilities 数最少（最小超集防大而全霸单）→ track_record（ontime/assigned 降序、
    overbudget 升序，无战绩垫底）→ cost_note 短者。explore=True 选次优候选（无则仍选最优）。
    返回 (name, ordered_names)"""
    candidates = [ag for ag in _load_agents()
                  if ag.get("active", True) and set(needs or []) <= set(ag.get("capabilities", []))]
    if not candidates:
        return "any", []
    def sort_key(ag):
        tr = ag.get("track_record") or {}
        assigned = tr.get("assigned") or 0
        ontime = tr.get("ontime") or 0
        over = tr.get("overbudget") or 0
        ratio = (ontime / assigned) if assigned else -1.0  # 无战绩垫底
        return (len(ag.get("capabilities") or []), -ratio, over,
                len(ag.get("cost_note") or ""))
    ordered = [ag.get("name") for ag in sorted(candidates, key=sort_key)]
    idx = 1 if (explore and len(ordered) >= 2) else 0
    return ordered[idx], ordered

def _distill_memory(card, actor):
    """v2.1 蒸馏：done 且 handback.report 非空 → memory/<cid>.md（卡号/完成时间/执行agent/goal/report前500字）"""
    report = ((card.get("handback") or {}).get("report") or "").strip()
    if not report:
        return None
    cid = card.get("card_id", "")
    if not cid:
        return None
    ts = now()
    agent = card.get("claimed_by") or actor or "unknown"
    content = ("# 记忆蒸馏：%s\n\n- 卡号：%s\n- 完成时间：%s\n- 执行 agent：%s\n- run_id：%s\n- goal：%s\n\n"
               "## handback.report（前 500 字）\n\n%s\n") % (cid, cid, ts, agent,
                                                            card.get("run_id") or "（无，旧卡）",
                                                            card.get("goal", ""), report[:500])
    p = os.path.join(MEMORY_DIR, cid + ".md")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(content)
    _receipt(cid, actor or "bus", "distilled", "", "memory",
             "handback 已蒸馏至 memory/%s.md" % cid)
    return p

def _injected_context(card):
    """v2.1 领单注入：shared 共享块前 2000 字 + recent 最近 done 卡记忆摘要。
    v2.3（T20261130-007）recent 匹配升级——换人不断档：
      1. 优先链内：同 run_id 的 done 卡，及 reference_task_ids/context_id 串起的卡（不看执行人）；
      2. agent_id 兜底：链内不足 3 条时按 claimed_by 补齐（无 run_id 的旧卡照常兜底）。
    只进返回值，不写卡文件。shared.md 只读（WorkBuddy 卡维护，不存在视为空）"""
    claimer = card.get("claimed_by") or ""
    run_id = card.get("run_id") or ""
    refs = set(card.get("reference_task_ids") or [])
    ctx_id = card.get("context_id")
    if ctx_id:
        refs.add(ctx_id)
    shared_p = os.path.join(MEMORY_DIR, "shared.md")
    shared = ""
    if os.path.exists(shared_p):
        try:
            with open(shared_p, encoding="utf-8", errors="replace") as fh:
                shared = fh.read(2000)
        except Exception:
            shared = ""

    def _mem_row(c):
        cid = c["card_id"]
        mp = os.path.join(MEMORY_DIR, cid + ".md")
        summary = ""
        if os.path.exists(mp):
            try:
                with open(mp, encoding="utf-8", errors="replace") as fh:
                    summary = fh.read(300)
            except Exception:
                summary = ""
        return {"card_id": cid, "title": c.get("title", ""), "summary": summary,
                "via": "run_id" if (run_id and c.get("run_id") == run_id)
                       else ("reference" if cid in refs else "agent_id")}

    done_cards = [c for c in _load_cards("done") if c.get("card_id")]
    done_cards.sort(key=lambda c: c.get("heartbeat") or "", reverse=True)
    recent = []
    seen = set()
    # 1) 链内优先：同 run_id 或 reference/context 串起的 done 卡（不看执行人——换人不断档）
    if run_id or refs:
        for c in done_cards:
            if len(recent) >= 3:
                break
            cid = c["card_id"]
            if cid in seen:
                continue
            if (run_id and c.get("run_id") == run_id) or cid in refs:
                recent.append(_mem_row(c)); seen.add(cid)
    # 2) agent_id 兜底补足到 3 条（无 run_id 的历史卡照常兜底）
    for c in done_cards:
        if len(recent) >= 3:
            break
        cid = c["card_id"]
        if cid in seen:
            continue
        if (c.get("claimed_by") or "") == claimer:
            recent.append(_mem_row(c)); seen.add(cid)
    return {"shared": shared, "recent": recent}

def _done_ids():
    return {c.get("card_id") for c in _load_cards("done")}

def _load_cards(folder):
    cards = []
    for f in sorted(glob.glob(os.path.join(DIRS[folder], "*.json"))):
        try:
            with open(f, encoding="utf-8") as fh:
                cards.append(json.load(fh))
        except Exception as e:
            cards.append({"card_id": os.path.basename(f), "error": "unreadable: %s" % e})
    return cards

def _release_dependents(done_cid):
    """依赖自动解锁（抄 Claude Code Agent Teams）：
    扫 blocked/ 与 inbox/ 中 depends_on 含 done_cid 的卡；依赖全部满足则解冻。
    blocked 且因等待依赖而挂起的卡 → 移回 inbox；inbox 卡仅刷新 ready 状态。
    返回解冻的卡号列表。"""
    released = []
    done_set = _done_ids()
    processed = set()
    for folder in ("blocked", "inbox"):
        for card in _load_cards(folder):
            deps = card.get("depends_on") or []
            cid = card.get("card_id", "")
            if done_cid not in deps or cid in processed or not cid:
                continue
            missing = [d for d in deps if d not in done_set]
            if missing:
                continue
            processed.add(cid)
            cid = card.get("card_id", "")
            if folder == "blocked":
                card["block_reason"] = ""
                card["heartbeat"] = now()
                _move(folder, cid, "inbox")
                _save_card(card, "inbox")
            _receipt(cid, "bus", "released", folder, "inbox",
                     "依赖 %s 已 done，依赖全部满足自动解锁" % done_cid)
            released.append(cid)
    return released

# ---------------- v1 工具（行为兼容，接入回执链与 v2 字段） ----------------

def t_assign_task(a):
    """派单：生成任务卡写入 inbox。支持 needs 能力路由（preferred_agent 显式指定优先）"""
    cid = _next_card_id()
    pref = a.get("preferred_agent", "")
    needs = a.get("needs", [])
    explore = bool(a.get("explore"))
    routed_by = "explicit"
    if not pref and needs:
        hit, ordered = _pick_agent(needs, explore)
        pref = hit
        routed_by = "needs-routing:%s%s" % (needs, ":explore" if explore else "")
        if ordered:
            routed_by += " 候选序=%s" % "->".join(ordered)
    card = {
        "card_id": cid,
        "title": a.get("title", ""),
        "created": now(),
        "created_by": "doubao-main",
        "preferred_agent": pref or "any",
        "needs": needs,
        "claimed_by": "",
        "status": "pending",
        "heartbeat": now(),
        "started_at": "",
        "depends_on": a.get("depends_on", []),
        "goal": a.get("goal", ""),
        "workspace": a.get("workspace", ""),
        "context_files": a.get("context_files", []),
        "constraints": a.get("constraints", []),
        "steps": a.get("steps", []),
        "qa_gates": a.get("qa_gates", []),
        "budget": a.get("budget", {"max_minutes": DEFAULT_BUDGET_MIN}),
        "progress": "未开工",
        "acceptance": a.get("acceptance", []),
        "block_reason": "",
        "handback": {"artifacts": [], "report": ""},
        "cost_note": a.get("cost_note", ""),
        "review": ""
    }
    path = _save_card(card, "inbox")
    _receipt(cid, "doubao-main", "assigned", "", "inbox",
             "派单 agent=%s 路由方式=%s" % (card["preferred_agent"], routed_by))
    return {"ok": True, "card_id": cid, "path": path,
            "preferred_agent": card["preferred_agent"], "routed_by": routed_by,
            "msg": "任务卡已入 inbox，等待领单"}

def _budget_state(card, folder):
    """返回 (exceeded_min, limit_min, exceeded_bool)。只在 doing/blocked 有 started_at 时有效"""
    if folder not in ("doing", "blocked"):
        return None
    started = card.get("started_at") or ""
    if not started:
        return None
    limit = ((card.get("budget") or {}).get("max_minutes")) or DEFAULT_BUDGET_MIN
    used = _minutes_since(started)
    return used, limit, used > limit

def t_get_status(a):
    """巡检：全总线状态 + 心跳超时 + 预算超限告警 + 依赖就绪检查（只读，不自动改卡）"""
    out = {"inbox": [], "doing": [], "blocked": [], "done": [], "decisions": [], "alerts": []}
    done_ids = _done_ids()
    for c in _load_cards("inbox"):
        missing = [d for d in c.get("depends_on", []) if d not in done_ids]
        out["inbox"].append({"id": c.get("card_id"), "title": c.get("title"),
                             "agent": c.get("preferred_agent"),
                             "ready": "yes" if not missing else "blocked_by:%s" % ",".join(missing)})
    for c in _load_cards("doing"):
        mins = _minutes_since(c.get("heartbeat", ""))
        stale = mins > STALE_MINUTES
        row = {"id": c.get("card_id"), "title": c.get("title"),
               "agent": c.get("claimed_by") or c.get("preferred_agent"),
               "progress": c.get("progress", ""), "heartbeat_age_min": mins, "stale": stale}
        bs = _budget_state(c, "doing")
        if bs:
            used, limit, exceeded = bs
            row["budget_used_min"] = used
            row["budget_limit_min"] = limit
            row["budget_exceeded"] = exceeded
            if exceeded:
                out["alerts"].append("预算超限: %s 已执行 %d/%d 分钟 —— 可调 bus_check_budget(enforce=true) 挂起升决策卡"
                                     % (c.get("card_id"), used, limit))
        if stale:
            out["alerts"].append("疑似卡住: %s（%s）心跳已 %d 分钟未更新 —— 建议读卡后决定自愈或 escalate"
                                 % (c.get("card_id"), c.get("title"), mins))
        out["doing"].append(row)
    for c in _load_cards("blocked"):
        out["blocked"].append({"id": c.get("card_id"), "title": c.get("title"),
                               "agent": c.get("claimed_by"), "reason": c.get("block_reason", ""),
                               "block_kind": c.get("block_kind", "waiting_input"),
                               "progress": c.get("progress", "")})
    blocked_by_kind = {}
    for row in out["blocked"]:
        k = row.get("block_kind", "waiting_input")
        blocked_by_kind[k] = blocked_by_kind.get(k, 0) + 1
    out["blocked_by_kind"] = blocked_by_kind
    for c in _load_cards("done"):
        hb = c.get("handback") or {}
        out["done"].append({"id": c.get("card_id"), "title": c.get("title"),
                            "review": c.get("review", ""),
                            "report": (hb.get("report") or "")[:200]})
    for c in _load_cards("decisions"):
        out["decisions"].append({"id": c.get("card_id"), "title": c.get("title"),
                                 "decision": c.get("decision", "")})
    # ---- v2.3 四类主动告警（T20261130-006）：总控巡检只需读 alerts 即可 ----
    # ① blocked 卡心跳超 BLOCK_STALE_MIN —— 卡挂在 blocked 无人管
    for c in _load_cards("blocked"):
        mins = _minutes_since(c.get("heartbeat", ""))
        if mins > BLOCK_STALE_MIN:
            out["alerts"].append("[blocked停滞] %s（%s）blocked 已 %d 分钟无心跳（阈值 %d）—— 该催责任人或转决策"
                                 % (c.get("card_id"), c.get("title"), mins, BLOCK_STALE_MIN))
    # ② decisions 有 decision 为空的未决卡 —— 老板还没拍板
    for c in _load_cards("decisions"):
        if not (c.get("decision") or "").strip():
            out["alerts"].append("[决策待拍板] %s（%s）related=%s 选项已备好但 decision 为空 —— 等老板选 A/B/C"
                                 % (c.get("card_id"), c.get("title"), c.get("related_card", "")))
    # ③ inbox 卡停留超 INBOX_IDLE_MIN 无人领 —— 派错通道或打卡器未触达
    for c in _load_cards("inbox"):
        mins = _minutes_since(c.get("created") or c.get("heartbeat") or "")
        if mins > INBOX_IDLE_MIN:
            out["alerts"].append("[inbox滞留] %s（%s）派给 %s 已停留 %d 分钟无人领（阈值 %d）—— 查通道/打卡器/依赖"
                                 % (c.get("card_id"), c.get("title"), c.get("preferred_agent", ""),
                                    mins, INBOX_IDLE_MIN))
    # ④ 并发组互斥预警 —— 同组已有 doing 卡，pending 卡现在领单必被拒
    doing_groups = set()
    for c in _load_cards("doing"):
        g = _agent_group(c.get("claimed_by") or "")
        if g:
            doing_groups.add(g)
    for c in _load_cards("inbox"):
        g = _agent_group(c.get("preferred_agent") or "")
        if g and g in doing_groups:
            out["alerts"].append("[并发互斥] %s 目标组 %s 已有 doing 卡，现在领单会被拒 —— 等该组收口或改派其他通道"
                                 % (c.get("card_id"), g))
    out["summary"] = "inbox=%d doing=%d blocked=%d done=%d decisions=%d alerts=%d" % (
        len(out["inbox"]), len(out["doing"]), len(out["blocked"]),
        len(out["done"]), len(out["decisions"]), len(out["alerts"]))
    return out

def t_advance_card(a):
    """推进卡：领单(claimed→写started_at，并发组互斥)/推进(doing)/完成(done→自动解锁依赖)/阻塞/
    拒单(rejected→回inbox可重领)/撤单(canceled→done归档，仅总控)。全程写回执链"""
    cid = a.get("card_id", "")
    folder, path, card = _find_card(cid)
    if folder is None:
        return {"ok": False, "msg": "未找到卡 %s" % cid}
    old_status = card.get("status", "")
    new_status = a.get("new_status")
    # ---- v2.1 并发组互斥：claimed 时同组已有 doing 卡则拒绝，卡保持原状 ----
    if new_status == "claimed":
        claimer = a.get("claimed_by") or card.get("preferred_agent") or ""
        grp = _agent_group(claimer)
        if grp:
            for other in _load_cards("doing"):
                ocid = other.get("card_id", "")
                if not ocid or ocid == cid:
                    continue
                o_claimer = other.get("claimed_by") or ""
                if o_claimer and _agent_group(o_claimer) == grp:
                    return {"ok": False, "concurrency_conflict": True,
                            "msg": "并发组冲突：组 %s 已有 doing 卡 %s（持有人 %s），卡 %s 保持原状未领"
                                   % (grp, ocid, o_claimer, cid)}
    target = {"claimed": "doing", "doing": "doing", "blocked": "blocked",
              "done": "done", "rejected": "inbox", "canceled": "done"}.get(new_status, folder)
    if new_status:
        card["status"] = new_status
    if a.get("claimed_by") and not card.get("claimed_by"):
        card["claimed_by"] = a["claimed_by"]
    if new_status in ("claimed",) and not card.get("started_at"):
        card["started_at"] = now()
    # v2.3（T20261130-007）：run_id 链标识——首次领单生成 8 位短码写卡；重领保留原值（记忆链延续）
    if new_status == "claimed" and not card.get("run_id"):
        card["run_id"] = os.urandom(4).hex()
    if a.get("progress") is not None:
        card["progress"] = a["progress"]
    if a.get("handback"):
        card["handback"] = a["handback"]
    if a.get("block_reason") is not None:
        card["block_reason"] = a["block_reason"]
    if new_status == "blocked":
        bk = a.get("block_kind")
        card["block_kind"] = bk if bk in BLOCK_KINDS else "waiting_input"
    if new_status == "rejected":
        reason = (a.get("reject_reason") or "").strip()
        if not reason:
            card["status"] = old_status  # 回滚，拒绝操作
            return {"ok": False, "msg": "拒单被拒绝：reject_reason 必填（卡 %s 保持原状 %s）" % (cid, old_status)}
        card["reject_reason"] = reason
        card["claimed_by"] = ""
    if new_status == "canceled":
        actor = a.get("actor") or ""
        if actor != "doubao-main" and (card.get("claimed_by") or not actor):
            card["status"] = old_status  # 回滚，拒绝操作
            return {"ok": False, "msg": "撤单被拒绝：canceled 仅总控 actor=doubao-main 可执行（工人 %s 撤卡 %s 被拒，卡保持原状）"
                    % (actor or card.get("claimed_by") or "?", cid)}
        card["canceled_by"] = actor or "doubao-main"
    card["heartbeat"] = now()
    if folder != target:
        _move(folder, cid, target)
    _save_card(card, target)
    actor = card.get("claimed_by") or a.get("claimed_by") or "doubao-main"
    _receipt(cid, a.get("actor") or actor, "advanced", old_status, card["status"],
             (a.get("progress") or a.get("reject_reason") or a.get("block_reason") or "")[:120])
    released = []
    injected = None
    if card["status"] == "done":
        released = _release_dependents(cid)
        _distill_memory(card, a.get("actor") or card.get("claimed_by") or "doubao-main")
        # v2.1 战绩统计：done 且有 claimed_by → assigned+1；执行时长 ≤ budget 上限 → ontime+1
        worker = card.get("claimed_by") or ""
        if worker:
            if _bump_track(worker, "assigned"):
                limit = ((card.get("budget") or {}).get("max_minutes")) or DEFAULT_BUDGET_MIN
                if _minutes_since(card.get("started_at") or "") <= limit:
                    _bump_track(worker, "ontime")
    if card["status"] == "claimed" and target == "doing":
        injected = _injected_context(card)
    out = {"ok": True, "card_id": cid, "status": card["status"],
           "folder": target, "released_dependents": released, "msg": "卡已更新"}
    if injected is not None:
        out["injected_context"] = injected
    if card["status"] == "claimed" and card.get("run_id"):
        out["run_id"] = card["run_id"]
    return out

def t_escalate(a):
    """升级决策卡：现象/原因/选项，写入 decisions 并把原卡转 blocked，全程回执"""
    cid = _next_card_id("DEC-")
    dec = {
        "card_id": cid,
        "created": now(),
        "related_card": a.get("card_id", ""),
        "title": a.get("title", "决策请求"),
        "phenomenon": a.get("phenomenon", ""),
        "cause": a.get("cause", ""),
        "options": a.get("options", []),
        "my_suggestion": a.get("my_suggestion", ""),
        "decision": ""
    }
    _save_card(dec, "decisions")
    rid = a.get("card_id", "")
    if rid:
        folder, path, card = _find_card(rid)
        if folder is None:
            # 卡文件已不在（例如被人工删档）：仍留痕，避免"升级了但查无此事"
            _receipt(rid, "doubao-main", "escalated", "", "",
                     "升级决策卡 %s：%s（警告：卡文件不存在）" % (cid, dec["title"]))
        else:
            old_status = card.get("status", "") or folder
            if folder in ("doing", "inbox"):
                card["status"] = "blocked"
                card["block_reason"] = "等待决策 %s：%s" % (cid, dec["title"])
                card["block_kind"] = "waiting_budget" if "预算硬停" in dec["title"] else "waiting_input"
                card["heartbeat"] = now()
                _move(folder, rid, "blocked")
                _save_card(card, "blocked")
            # v2.0 修正（T20261129-006 审计发现）：原实现只在卡处于 doing/inbox 时写
            # escalated 回执，卡已在 blocked/done 时升级会漏记 —— 回执链的目的是"任何一次
            # 升级都可审计"，与卡当时在哪个目录无关，故改为无条件留痕。
            _receipt(rid, "doubao-main", "escalated", old_status,
                     card.get("status", "") or old_status,
                     "升级决策卡 %s：%s" % (cid, dec["title"]))
    _receipt(cid, "doubao-main", "decision-created", "", "decisions", dec["title"])
    return {"ok": True, "decision_id": cid,
            "msg": "决策卡已入 decisions，原卡转 blocked。请老板拍板后回填 decision 字段"}

def t_read_artifact(a):
    """读产物（限定 artifacts 目录内，防路径逃逸）"""
    rel = (a.get("path") or "").replace("/", "\\")
    full = os.path.normpath(os.path.join(DIRS["artifacts"], rel))
    if not full.startswith(os.path.normpath(DIRS["artifacts"])):
        return {"ok": False, "msg": "越界路径被拒绝"}
    if not os.path.exists(full):
        return {"ok": False, "msg": "文件不存在: %s" % rel}
    size = os.path.getsize(full)
    with open(full, encoding="utf-8", errors="replace") as fh:
        if size > 200000:
            return {"ok": True, "path": rel, "size": size, "head": fh.read(4000),
                    "msg": "文件过大，仅返回前4K"}
        return {"ok": True, "path": rel, "size": size, "content": fh.read()}

# ---------------- v2 新工具 ----------------

def t_list_cards(a):
    """列卡：按目录/状态/agent 过滤，速览全总线"""
    folder = a.get("folder", "")
    agent = a.get("agent", "")
    out = []
    folders = [folder] if folder in DIRS else ["inbox", "doing", "blocked", "done", "decisions"]
    done_ids = _done_ids()
    for f in folders:
        for c in _load_cards(f):
            if agent and c.get("preferred_agent") != agent and c.get("claimed_by") != agent:
                continue
            row = {"id": c.get("card_id"), "folder": f, "title": c.get("title", ""),
                   "status": c.get("status", ""), "agent": c.get("preferred_agent", ""),
                   "claimed_by": c.get("claimed_by", ""), "heartbeat": c.get("heartbeat", "")}
            if f == "inbox":
                missing = [d for d in c.get("depends_on", []) if d not in done_ids]
                row["ready"] = not missing
            out.append(row)
    return {"ok": True, "count": len(out), "cards": out}

def t_append_receipt(a):
    """手动追加回执（工人用）：event 建议取 claimed/progress/done/blocked/handoff"""
    cid = a.get("card_id", "")
    folder, _, card = _find_card(cid)
    if folder is None and not os.path.exists(os.path.join(RECEIPTS, cid + ".jsonl")):
        return {"ok": False, "msg": "未找到卡 %s，回执拒绝孤儿追加" % cid}
    _receipt(cid, a.get("actor", "unknown"), a.get("event", "note"),
             a.get("from_status", ""), a.get("to_status", ""), a.get("note", ""))
    return {"ok": True, "msg": "回执已追加"}

def t_read_receipts(a):
    """读回执链：整条时间线，审计用"""
    cid = a.get("card_id", "")
    p = os.path.join(RECEIPTS, cid + ".jsonl")
    if not os.path.exists(p):
        return {"ok": False, "msg": "卡 %s 无回执记录" % cid}
    rows = []
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return {"ok": True, "card_id": cid, "count": len(rows), "receipts": rows}

def t_release_dependents(a):
    """手动触发依赖解锁（advance 到 done 时已自动调用，此工具供手工补救）"""
    cid = a.get("card_id", "")
    folder, _, card = _find_card(cid)
    if folder != "done":
        return {"ok": False, "msg": "卡 %s 不在 done，拒绝解锁下游" % cid}
    released = _release_dependents(cid)
    return {"ok": True, "released": released, "msg": "解锁 %d 张下游卡" % len(released)}

def t_run_qa(a):
    """跑 QA gate（抄 lindy）：逐条执行卡的 qa_gates 命令，cwd=卡 workspace。
    仅总控在验收时调用；工人 handback 前按 README 指引自跑同款命令。
    v2.2（T20261130-001）：新增 actor 参数（缺省 'doubao-main' 保持兼容）——
    工人自跑时署自己的名，消灭 qa-run 回执冒名（014 卡报备的坑）。"""
    cid = a.get("card_id", "")
    folder, _, card = _find_card(cid)
    if folder is None:
        return {"ok": False, "msg": "未找到卡 %s" % cid}
    gates = card.get("qa_gates") or []
    if not gates:
        return {"ok": True, "card_id": cid, "gates": [], "msg": "本卡未定义 QA gate，跳过（视为通过）"}
    cwd = card.get("workspace") or BUS
    results, all_pass = [], True
    for g in gates:
        name, cmd = g.get("name", "unnamed"), g.get("command", "")
        try:
            r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True,
                               text=True, timeout=int(g.get("timeout_sec", 120)))
            out_tail = ((r.stdout or "") + (r.stderr or ""))[-500:]
            ok_exit = (r.returncode == int(g.get("expect_exit", 0)))
            ok_contains = (not g.get("expect_contains")) or (g.get("expect_contains") in (r.stdout or ""))
            passed = ok_exit and ok_contains
        except subprocess.TimeoutExpired:
            out_tail, passed = "QA 命令超时被杀", False
        except Exception as e:
            out_tail, passed = "QA 执行异常: %r" % e, False
        if not passed:
            all_pass = False
        results.append({"name": name, "command": cmd, "passed": passed, "output_tail": out_tail})
    _receipt(cid, a.get("actor") or "doubao-main", "qa-run", "", "passed" if all_pass else "failed",
             "%d/%d 门通过" % (sum(1 for r in results if r["passed"]), len(results)))
    return {"ok": True, "card_id": cid, "all_pass": all_pass, "results": results}

def t_register_agent(a):
    """注册/更新 agent 能力（能力路由依据）"""
    name = a.get("name", "")
    if not name:
        return {"ok": False, "msg": "name 必填"}
    agents = _load_agents()
    entry = None
    for ag in agents:
        if ag.get("name") == name:
            entry = ag
            break
    if entry is None:
        entry = {"name": name, "capabilities": [], "cost_note": "", "active": True}
        agents.append(entry)
    if a.get("capabilities") is not None:
        entry["capabilities"] = a["capabilities"]
    if a.get("cost_note") is not None:
        entry["cost_note"] = a["cost_note"]
    if a.get("active") is not None:
        entry["active"] = a["active"]
    with open(AGENTS_FILE, "w", encoding="utf-8") as fh:
        json.dump({"agents": agents}, fh, ensure_ascii=False, indent=2)
    return {"ok": True, "agents": agents}

def t_route_preview(a):
    """能力路由预演：给定 needs，看会派给谁（不落卡）

    v2.4 P0 修复（T20261130-010 实测 4/5 组不一致）：旧实现按 agents.json 文件序取首个命中，
    与 t_assign_task 的 _pick_agent（最小超集→track_record→cost 排序）结论打架——
    预演说 A、实派去 B 等于骗人。改为直接调 _pick_agent 同源对齐（T20261130-011，总控经用户授权直修）。
    空 needs → any（_pick_agent 无候选回退 any，语义一致）。"""
    needs = a.get("needs", [])
    hit, _ordered = _pick_agent(needs)
    return {"ok": True, "needs": needs, "routed_to": hit}

def t_timeline(a):
    """v2.1 事件流回放：合并全部 receipts\\*.jsonl 按 ts 排序（append-only 审计线），
    支持按卡过滤与 limit 截断（缺省 50，返回末尾最新的事件）。
    v2.3（T20261130-005）：新增 include_punch bool 参数（缺省 False 兼容）——True 时把
    punch-log\\punch-*.log 打卡器日志（[HH:mm:ss] msg 格式，日期取文件名）并入同一时间线，
    条目带 source=receipts|punch 区分来源；punch 日志缺失/损坏行跳过不炸（fail-soft）"""
    cid = a.get("card_id", "")
    try:
        limit = int(a.get("limit", 50))
    except Exception:
        limit = 50
    include_punch = bool(a.get("include_punch"))
    rows = []
    for f in glob.glob(os.path.join(RECEIPTS, "*.jsonl")):
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                        row["source"] = "receipts"
                        rows.append(row)
                    except Exception:
                        pass
        except Exception:
            pass
    if include_punch:
        # 打卡器日志并入统一审计视图（fail-soft：目录缺失/文件损坏/行格式坏 全部跳过）
        for f in glob.glob(os.path.join(BUS, "punch-log", "punch-*.log")):
            m = re.search(r"(\d{8})-(\d{6})", os.path.basename(f))
            if not m:
                continue  # 文件名无日期戳，无法定位时间线，跳过
            day = "%s-%s-%s" % (m.group(1)[:4], m.group(1)[4:6], m.group(1)[6:8])
            tms = "%s:%s:%s" % (m.group(2)[:2], m.group(2)[2:4], m.group(2)[4:6])
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.rstrip("\r\n")
                        if not line.strip():
                            continue
                        lm = re.match(r"\[(\d{2}:\d{2}:\d{2})\]\s*(.*)$", line)
                        if not lm:
                            continue  # 损坏行跳过不炸
                        rows.append({"ts": "%sT%s" % (day, lm.group(1)),
                                     "card_id": "", "actor": "punch", "event": "punch-log",
                                     "from": "", "to": "", "note": lm.group(2),
                                     "source": "punch"})
            except Exception:
                continue
    if cid:
        rows = [r for r in rows if r.get("card_id") == cid]
    rows.sort(key=lambda r: r.get("ts", "") or "")
    if limit > 0:
        rows = rows[-limit:]
    return {"ok": True, "count": len(rows), "events": rows}

def t_check_budget(a):
    """预算硬停（抄 Paperclip）：默认只报告；enforce=true 时超限卡挂起并自动升决策卡"""
    cid = a.get("card_id", "")
    enforce = bool(a.get("enforce"))
    results = []
    cards = [(f, c) for f in ("doing", "blocked") for c in _load_cards(f)
             if (not cid or c.get("card_id") == cid)]
    for folder, card in cards:
        bs = _budget_state(card, folder)
        if not bs:
            continue
        used, limit, exceeded = bs
        row = {"id": card.get("card_id"), "used_min": used, "limit_min": limit,
               "exceeded": exceeded, "enforced": False}
        if exceeded and enforce:
            r = t_escalate({
                "card_id": card.get("card_id"),
                "title": "预算硬停：%s 执行 %d 分钟超上限 %d" % (card.get("card_id"), used, limit),
                "phenomenon": "卡 %s 自 %s 领单起已执行 %d 分钟，超过 budget.max_minutes=%d，心跳最后更新于 %s"
                              % (card.get("card_id"), card.get("started_at"), used, limit, card.get("heartbeat")),
                "cause": "执行超时（预算耗尽）。原因待查：任务过重/工人卡住/预算定得过紧",
                "options": [
                    {"label": "A 延期续跑", "cost": "再给一档时间", "consequence": "提高 budget.max_minutes 后卡移回 doing"},
                    {"label": "B 拆卡减负", "cost": "总控重拆", "consequence": "把剩余步骤拆成新卡，本卡按已完成部分收口"},
                    {"label": "C 弃单回收", "cost": "损失已投入", "consequence": "卡转 done(abort)，产物留 artifacts 待人检"},
                ],
                "my_suggestion": "默认 A：若 progress 有近期推进（心跳新鲜）说明没死，给一档时间；心跳也超时才选 C"
            })
            # v2.1 战绩统计：硬停挂钩时对应 agent overbudget+1
            _bump_track(card.get("claimed_by") or "", "overbudget")
            row["enforced"] = True
            row["decision_id"] = r.get("decision_id")
        results.append(row)
    return {"ok": True, "checked": len(results), "results": results,
            "msg": "超限 %d 张%s" % (sum(1 for r in results if r["exceeded"]),
                                    "，已强制挂起 %d 张" % sum(1 for r in results if r["enforced"]) if enforce else "（未强制，如需挂起传 enforce=true）")}

# ---------------- 工具清单 ----------------

TOOLS = [
    {"name": "bus_assign_task", "description": "派单：生成任务卡写入 inbox。v2 支持 needs 能力路由（preferred_agent 缺省时按 agents.json 自动选）与 qa_gates/budget 字段",
     "inputSchema": {"type": "object", "properties": {
         "title": {"type": "string"}, "goal": {"type": "string"},
         "preferred_agent": {"type": "string"}, "needs": {"type": "array", "items": {"type": "string"}},
         "workspace": {"type": "string"}, "context_files": {"type": "array", "items": {"type": "string"}},
         "constraints": {"type": "array", "items": {"type": "string"}},
         "steps": {"type": "array", "items": {"type": "string"}},
         "acceptance": {"type": "array", "items": {"type": "string"}},
         "depends_on": {"type": "array", "items": {"type": "string"}},
         "qa_gates": {"type": "array", "items": {"type": "object"}},
         "budget": {"type": "object"}, "cost_note": {"type": "string"},
         "explore": {"type": "boolean"}},
         "required": ["title", "goal"]}},
    {"name": "bus_get_status", "description": "巡检：全总线状态（inbox/doing/blocked/done/decisions）+ 心跳超时 + 预算超限告警 + 依赖就绪检查。只读不改卡",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "bus_advance_card", "description": "推进卡：领单(claimed，自动写started_at)/进度(doing)/完成(done，自动解锁依赖它的下游卡)/阻塞。全程自动追加回执链",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "new_status": {"type": "string"},
         "claimed_by": {"type": "string"}, "progress": {"type": "string"},
         "handback": {"type": "object"}, "block_reason": {"type": "string"}},
         "required": ["card_id", "new_status"]}},
    {"name": "bus_escalate", "description": "升级：生成决策卡（现象/原因/选项/总控倾向）入 decisions，原卡自动转 blocked",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "title": {"type": "string"},
         "phenomenon": {"type": "string"}, "cause": {"type": "string"},
         "options": {"type": "array", "items": {"type": "object"}},
         "my_suggestion": {"type": "string"}},
         "required": ["title", "phenomenon", "cause", "options"]}},
    {"name": "bus_read_artifact", "description": "读产物文件（限 artifacts 目录内防路径逃逸）",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "bus_list_cards", "description": "列卡：按 folder(inbox/doing/blocked/done/decisions)/agent 过滤速览",
     "inputSchema": {"type": "object", "properties": {
         "folder": {"type": "string"}, "agent": {"type": "string"}}}},
    {"name": "bus_append_receipt", "description": "手动追加回执（工人汇报进度用，append-only 不可改）",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "actor": {"type": "string"}, "event": {"type": "string"},
         "from_status": {"type": "string"}, "to_status": {"type": "string"}, "note": {"type": "string"}},
         "required": ["card_id", "event"]}},
    {"name": "bus_read_receipts", "description": "读某卡完整回执链（审计时间线）",
     "inputSchema": {"type": "object", "properties": {"card_id": {"type": "string"}}, "required": ["card_id"]}},
    {"name": "bus_release_dependents", "description": "手动触发依赖解锁（done 时已自动调用，供补救）",
     "inputSchema": {"type": "object", "properties": {"card_id": {"type": "string"}}, "required": ["card_id"]}},
    {"name": "bus_run_qa", "description": "跑 QA gate：逐条执行卡上 qa_gates 命令（cwd=卡 workspace，带超时保护），返回逐门结果；v2.2 支持 actor 署名（工人自跑传自己的名，缺省 doubao-main）",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "actor": {"type": "string"}}, "required": ["card_id"]}},
    {"name": "bus_register_agent", "description": "注册/更新 agent 能力表（capabilities/cost_note/active）",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "capabilities": {"type": "array", "items": {"type": "string"}},
         "cost_note": {"type": "string"}, "active": {"type": "boolean"}},
         "required": ["name"]}},
    {"name": "bus_route_preview", "description": "能力路由预演：给定 needs 看会派给谁（不落卡）",
     "inputSchema": {"type": "object", "properties": {"needs": {"type": "array", "items": {"type": "string"}}},
                     "required": ["needs"]}},
    {"name": "bus_check_budget", "description": "预算硬停：检查 doing/blocked 卡执行时长 vs budget.max_minutes；enforce=true 时超限卡自动挂起并生成决策卡（选项A延期/B拆卡/C弃单）",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "enforce": {"type": "boolean"}}}},
    {"name": "bus_timeline", "description": "v2.1 事件流回放：合并全部回执按时间排序（append-only 审计线），支持按卡过滤与 limit 截断（返回最新 limit 条）；v2.3 支持 include_punch=true 并入打卡器日志统一审计视图（source=receipts|punch 区分）",
     "inputSchema": {"type": "object", "properties": {
         "card_id": {"type": "string"}, "limit": {"type": "integer"},
         "include_punch": {"type": "boolean"}}}},
]

HANDLERS = {"bus_assign_task": t_assign_task, "bus_get_status": t_get_status,
            "bus_advance_card": t_advance_card, "bus_escalate": t_escalate,
            "bus_read_artifact": t_read_artifact, "bus_list_cards": t_list_cards,
            "bus_append_receipt": t_append_receipt, "bus_read_receipts": t_read_receipts,
            "bus_release_dependents": t_release_dependents, "bus_run_qa": t_run_qa,
            "bus_register_agent": t_register_agent, "bus_route_preview": t_route_preview,
            "bus_check_budget": t_check_budget, "bus_timeline": t_timeline}

def handle(req):
    """返回「result 体」；协议层包装（result / error）由 _wrap() 统一负责。"""
    method = req.get("method", "")
    if method == "initialize":
        return {"protocolVersion": req.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agentbus-orchestrator", "version": "2.0.0"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = req.get("params", {}).get("name", "")
        args = req.get("params", {}).get("arguments", {}) or {}
        fn = HANDLERS.get(name)
        if fn is None:
            return {"content": [{"type": "text", "text": "未知工具: %s" % name}], "isError": True}
        try:
            result = fn(args)
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)}],
                    "isError": False}
        except Exception as e:
            return {"content": [{"type": "text", "text": "TOOL_ERROR: %r" % e}], "isError": True}
    return {"__method_not_found__": method}


def _wrap(req, resp):
    """JSON-RPC 2.0 信封（T20261129-007 修正）：
    原实现把 handler 返回值平铺进顶层（initialize 的 serverInfo / tools 的 tools 数组 /
    tools/call 的 content 都直接在响应根上），缺 "result" 字段 —— 标准 MCP 客户端按规范读
    result.* 会全部拿到 null，等于协议层不可用。此处统一包一层。
    未知方法 / 无法解析的请求按 JSON-RPC 2.0 返回 error 对象，不再静默吞掉（原来直接 continue，
    客户端会一直等不到响应）。"""
    rid = req.get("id") if isinstance(req, dict) else None
    if "__method_not_found__" in resp:
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": "Method not found: %s" % resp["__method_not_found__"]}}
    return {"jsonrpc": "2.0", "id": rid, "result": resp}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as e:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32700, "message": "Parse error: %r" % e}},
                                        ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = handle(req)
        if resp is None:
            continue
        out = _wrap(req, resp)
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()

if __name__ == "__main__":
    main()
