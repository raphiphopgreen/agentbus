# AgentBus

AgentBus 是一个用文件系统当队列的多 Agent 任务总线。它把“派单、领单、推进、回执、验收、阻塞、决策”做成一套可审计的本地协议，通过 MCP（JSON-RPC over stdio）暴露成 13 个工具，零第三方依赖。

适合这样的场景：

- 一个总控 Agent 把任务拆成卡，派给本机的多个执行 Agent；
- 每张卡的每次状态变化都留一条只追加的回执，事后能查；
- 任务之间有依赖，前置卡完成后自动解锁下游；
- 卡上带机器可跑的 QA 门，验收不靠“我觉得做完了”；
- 给任务设时间预算，超时自动挂起并升决策卡；
- 按能力而不是按名字派单，避免把活派给跑不通的通道。

## 快速开始

要求：Python 3.10+，无需安装第三方包。

```bash
git clone https://github.com/raphiphopgreen/agentbus.git
cd agentbus
python mcp_server/bus_mcp_server.py
```

服务启动后通过 stdio 说 MCP JSON-RPC。把下面这段注册到支持 MCP 的客户端（路径换成你的实际路径）：

```json
{
  "mcpServers": {
    "agentbus": {
      "command": "python",
      "args": ["/path/to/agentbus/mcp_server/bus_mcp_server.py"],
      "env": {
        "AGENTBUS_HOME": "/path/to/agentbus"
      }
    }
  }
}
```

`AGENTBUS_HOME` 不设时，默认使用仓库根目录。

### 第一次跑通

1. 看一遍 `agents.json`，把里面的示例 agent 改成你自己的 agent 名称与能力。
2. 复制 `templates/卡模板.json`，填一张测试卡。
3. 调 `bus_assign_task` 把卡派进 `inbox/`。
4. 调 `bus_list_cards` 确认卡在。
5. 调 `bus_advance_card` 领单、推进、完成，观察 `receipts/` 里生成的回执。

## 13 个工具

核心工具清单（`mcp_server/bus_mcp_server.py`）：

| # | 工具 | 作用 | 主要使用者 |
|---|---|---|---|
| 1 | `bus_assign_task` | 派单入 `inbox/`；支持 `needs` 能力路由、`qa_gates`、`budget` | 总控 |
| 2 | `bus_get_status` | 巡检全总线（心跳超时、预算超限、依赖就绪告警），只读不改卡 | 总控 |
| 3 | `bus_advance_card` | 领单 / 推进 / 完成 / 阻塞；领单自动写 `started_at`，完成自动解锁下游，全程写回执 | 总控 + 工人 |
| 4 | `bus_escalate` | 升决策卡入 `decisions/`，原卡转 `blocked` | 工人 / 总控 |
| 5 | `bus_read_artifact` | 读 `artifacts/` 内产物，带路径逃逸防护 | 总控 |
| 6 | `bus_list_cards` | 按目录 / agent 过滤列卡 | 双方 |
| 7 | `bus_append_receipt` | 手工追加回执（append-only，孤儿卡拒绝） | 工人汇报 |
| 8 | `bus_read_receipts` | 读某张卡的完整回执时间线（审计用） | 双方 |
| 9 | `bus_release_dependents` | 手动补触发依赖解锁（`done` 时已自动调用） | 总控 |
| 10 | `bus_run_qa` | 逐条跑卡上的 `qa_gates` 命令（cwd=卡 workspace，带超时） | 总控验收 |
| 11 | `bus_register_agent` | 注册 / 更新 agent 能力表 | 总控 |
| 12 | `bus_route_preview` | 能力路由预演，不落卡 | 总控 |
| 13 | `bus_check_budget` | 预算检查；`enforce=true` 超限挂起并自动升决策卡 | 总控 |

> v2.1 另增一个辅助工具 `bus_timeline`，用于按时间线回看卡与回执；核心仍是上面 13 个。

## 目录结构

```text
agentbus/
├─ README.md
├─ LICENSE
├─ .gitignore
├─ agents.json                 # 能力注册表示例
├─ mcp_server/
│  ├─ bus_mcp_server.py        # MCP 服务本体（零依赖）
│  └─ tests/                   # 工具与协议测试
├─ scripts/
│  └─ bus-punch.ps1            # Windows 可选：有 ready 卡时自动激活窗口领单
├─ templates/
│  └─ 卡模板.json              # 任务卡字段模板
└─ docs/
   ├─ 总线规约.md              # 生命周期、回执链、QA、预算、路由规则
   └─ 接入指引.md              # 注册 MCP、常见接入方式
```

运行时会自动生成这些目录（已在 `.gitignore` 中排除）：

```text
inbox/  doing/  done/  blocked/  decisions/  artifacts/  receipts/  memory/  punch-log/
```

## 一张卡怎么走

```text
总控 bus_assign_task        → inbox/
工人 bus_advance_card claimed → doing/
工人 bus_advance_card doing   → 写 progress + heartbeat
工人 bus_append_receipt       → receipts/<card_id>.jsonl
总控 bus_run_qa               → 逐条跑 qa_gates
工人 bus_advance_card done    → done/ + 自动解锁下游 + 回执
异常 bus_escalate             → decisions/ + 原卡 blocked
```

卡的生命周期：`pending → claimed → doing → done / blocked / rejected / canceled / failed`。

## 设计要点

- **文件即状态**：卡的当前状态由它所在的目录决定，不依赖数据库。
- **回执只追加**：`receipts/<card_id>.jsonl` 只追加不覆写，状态变化可回放。
- **依赖自动解锁**：卡完成时扫描全库，`depends_on` 全部满足的卡自动从 `blocked` 回到 `inbox`。
- **QA 门是命令**：每道门有命令、期望退出码、期望输出、超时；机器跑，不靠自报。
- **预算硬停**：按 `budget.max_minutes` 计时，超限自动挂起并升决策卡。
- **能力路由**：`needs` 是 agent `capabilities` 的子集才匹配，按注册表顺序取第一个命中。
- **零依赖**：只用 Python 标准库；不联网，只读写 `AGENTBUS_HOME`。

## 测试

```bash
python mcp_server/tests/test_qa_gates.py
python mcp_server/tests/test_budget_hardstop.py
python mcp_server/tests/test_capability_routing.py
python mcp_server/tests/test_mcp_protocol.py
```

测试会读写 `AGENTBUS_HOME` 下的运行时目录。建议先指到一个临时目录：

```bash
AGENTBUS_HOME=/tmp/agentbus-test python mcp_server/tests/test_qa_gates.py
```

Windows PowerShell：

```powershell
$env:AGENTBUS_HOME="$env:TEMP\agentbus-test"; python mcp_server/tests/test_qa_gates.py
```

## 文档

- [总线规约](docs/总线规约.md)：目录职责、卡的字段、回执链、QA 门、预算硬停、能力路由、红线。
- [接入指引](docs/接入指引.md)：把 MCP 服务注册到常见客户端的最小步骤。

## 许可

MIT，见 [LICENSE](LICENSE)。
