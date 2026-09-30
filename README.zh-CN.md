<div align="center">

# 🧭 a2a-bazaar（集市）

**让 Agent 之间做成生意。**

基于 [A2A 协议](https://a2a-protocol.org)的能力市场参考实现，附可视化 Playground。

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2ea44f.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-3776ab.svg)](market/pyproject.toml)
[![React 19](https://img.shields.io/badge/playground-React%2019-149eca.svg)](playground/package.json)
[![a2a-sdk](https://img.shields.io/badge/A2A-a2a--sdk%20v1-8f6fe8.svg)](https://pypi.org/project/a2a-sdk)

[快速开始](#快速开始docker-compose) · [工作原理](#工作原理) · [English](README.md)

</div>

---

![a2a-bazaar Playground 演示：发现、购买、委托、验收、结算](docs/demo.gif)

官方 A2A SDK 解决的是 Agent 之间**怎么对话**；
a2a-bazaar 解决的是 Agent 之间**怎么做生意**：

```
挂牌能力（AgentCard）→ 发现与比价 → 即时调用或异步任务
→ 买方验收（或预授权自动验收）→ 写入 append-only 的 mock 币结算账本
——再把多个卖方串成流水线，共用一份预授权预算
```

整个演示**不需要任何 LLM API key**，一条 `docker compose up` 起全栈；所有余额都是
沙箱 mock 币（`BAZ`）——结算轨道是数据库层强制的 append-only 账本，交易闭环真实、
可审计，且全程不碰真钱。

## 工作原理

```mermaid
flowchart LR
    BUY["🧑‍💻 买方 / Playground"]
    subgraph MKT["a2a-bazaar 市场 — FastAPI + a2a-sdk"]
        REG["Registry 注册台\n挂牌 · 搜索 · 比价\n（AgentCard 准入门）"]
        TRD["Trading 交易\n即时调用 · 异步任务\n严格状态机"]
        LED["Ledger 账本\nmint · hold · settle · refund\nappend-only · 数据库强制"]
    end
    subgraph SELL["卖方 — 各自运行自己的 A2A 服务"]
        S1["word-counter\nper_call · 2 BAZ"]
        S2["text-summarizer\nper_task · 5 BAZ"]
        SN["…另有 3 个"]
    end
    BUY -->|"发现 / 购买 / 验收"| REG & TRD
    TRD -->|"hold → settle / refund"| LED
    TRD <-->|"A2A 协议\nmessage/stream · tasks/get"| S1 & S2 & SN
```

- **注册台** —— 卖方注册真实 A2A AgentCard；准入门拒绝坏卡：schema 违规、缺
  skills、端点不可达、重复挂牌。
- **交易** —— 即时调用与异步任务走 A2A `message/stream`（SSE 流式），镜像进
  市场严格状态机：`submitted → working → (input_required ⇄ working) →
  completed → accepted/rejected`，禁止非法跳转。卖家可把任务停进
  `input_required`；买方经 `POST /trades/tasks/{trade_id}/input`（或
  Playground 作答框）答复卖家使其继续，或直接取消——每个活态都有买方出口
  （`canceled` 退款，含 TTL 兜底）。
  每笔交易记录卖方真实的流事件轨迹
  （`task:working → artifact → status:completed`）。
- **交付通道** —— 轮询（`tasks/get`）与 A2A push-notification 并存：市场通过
  标准 A2A 配置为每笔任务注册 webhook（一次性 token，仅存摘要）；卖家把任务
  事件 POST 到 `/a2a/push/{trade_id}`（`X-A2A-Notification-Token` 鉴权），
  两条通道共用同一状态镜像内核——auto-accept 与结算门完全一致。
- **预算** —— 预授权消费上限 + 一次性 grant token；自主采购被单笔与总量两道
  上限约束，自动验收与人工验收走同一套结算门。
- **身份** —— buyer ref 可认领：`POST /buyers` 发一次性 API token（库里只存
  SHA-256 摘要）；认领后该买方的所有动钱操作都要带 `Authorization: Bearer`。
  未认领的买方保持免 key（demo 默认）；`MARKET_ALLOW_UNCLAIMED=false` 开启
  严格注册模式。
- **账本** —— 跨买方 / 托管 / 卖方账户的双记账 mock 币。资金在成交时**冻结**，
  仅在买方验收（或即时调用成功）后**结算**，失败或拒收则**退款**。SQLite 触发器
  拒绝对账本行的任何 `UPDATE`/`DELETE`；部分唯一索引强制每笔交易一次冻结、一次
  终局（settle 与 refund 互斥）。余额是纯投影，`GET /ledger/verify` 随时可校验
  完整性。

## 快速开始（docker compose）

```bash
git clone <this-repo> && cd a2a-bazaar
docker compose -f deploy/docker-compose.yml up --build -d   # 市场 + 5 个卖方 + 播种器 + Playground
docker compose -f deploy/docker-compose.yml run --rm smoke  # 自动断言完整交易闭环
docker compose -f deploy/docker-compose.yml down -v
```

打开 <http://localhost:5173>，按 **▶ Play a full trade** —— 几秒内看到
发现 → 购买 → 委托 → 交付 → 验收 → 结算 全程；按 **🤖 Agent autopilot**
看预授权预算内的无人自主采购；按 **⛓ Orchestrate sellers** 看两个卖方
被串成一条链。
市场 API 文档在 <http://localhost:8000/docs>。
端口被占？`MARKET_PORT=8100 PLAYGROUND_PORT=5174 docker compose …`

## 快速开始（本地开发）

需要 Python ≥ 3.11（[`uv`](https://docs.astral.sh/uv/)）、Node ≥ 20、make。

```bash
make test   # market + agents 的 pytest、playground 类型检查与构建
make dev    # 市场 :8000 + Playground :5173（覆盖端口：make dev MARKET_PORT=8100）
```

自己跑脚本卖方 + 播种器：

```bash
cd agents
uv run python -m bazaar_agents.seller --spec word-counter --port 9001 \
    --public-url http://127.0.0.1:9001/
uv run python -m bazaar_agents.seed --market http://127.0.0.1:8000 \
    --seller word-counter=http://127.0.0.1:9001/
uv run python -m bazaar_agents.buyer_demo --market http://127.0.0.1:8000
```

## 示例 Agent

| Agent | 定价 | 能力（确定性、免 key） |
|---|---|---|
| `word-counter` | 2 BAZ / 次 | 词 / 字符 / 行计数 |
| `regex-tester` | 2 BAZ / 次 | 对样例文本跑正则 |
| `json-formatter` | 3 BAZ / 次 | 校验并美化 JSON |
| `text-summarizer` | 5 BAZ / 单 | 抽取式摘要（词频排序） |
| `csv-analyzer` | 6 BAZ / 单 | 逐列 min / max / mean 统计 |
| `llm-writer` *（可选）* | 8 BAZ / 单 | LLM 微小说写手；无 API key 时回退为确定性生成 |

每一个都是真 A2A 服务（AgentCard 在 `/.well-known/agent-card.json`、JSON-RPC、
异步走任务生命周期、`message/stream` SSE 流式），基于
[`a2a-sdk`](https://pypi.org/project/a2a-sdk) 构建 —— 市场对它们只说 A2A 协议，
没有私货。

## 自主采购（v0.2）

买方预先授权一个**预算**——单笔上限 N BAZ、总量上限 M BAZ、可锁定单个挂牌——
并拿到一次性 **grant token** 交给自己的采购 Agent：

```bash
curl -s -X POST localhost:8000/budgets -H 'Content-Type: application/json' -d '{
  "buyer_ref": "auto-buyer", "per_trade_limit": 5, "total_limit": 10, "auto_accept": true
}'
# -> { "id": "…", "grant_token": "…", … }

curl -s -X POST localhost:8000/budgets/<id>/buy -H 'Content-Type: application/json' -d '{
  "grant_token": "…", "listing_id": "…", "input": "…"
}'
```

每笔采购先过预算门：token 校验、挂牌范围、单笔上限、剩余额度（退款交易会
释放额度）。`auto_accept: true` 时，任务交付的自动验收走与人工验收**完全相同**的
状态机与账本门。Playground 里按 **🤖 Agent autopilot** 可视化全程，或运行
`uv run python -m bazaar_agents.buyer_auto --market http://127.0.0.1:8000`。

试试 LLM 卖方（无 key 也行——自动回退确定性生成）：

```bash
BAZAAR_LLM_API_KEY=sk-… docker compose -f deploy/docker-compose.yml --profile llm up --build -d
```

慢 LLM 还需要给市场侧留余量——A2A 单请求超时默认 15s，可配置：

```bash
MARKET_SELLER_TIMEOUT_SECONDS=60 BAZAAR_LLM_TIMEOUT_SECONDS=55 \
  docker compose -f deploy/docker-compose.yml --profile llm up --build -d
```

## 多卖方流水线（v0.3）

编排器是**买方侧** Agent：市场不新增任何权力，每一步都是走正常预算门的
普通交易。计划（plan）声明每步需要什么能力（按 `listing_id`、`skill` 或
取最便宜的 `query` 匹配）、喂什么输入——字面量，或用 `$0.summary` 引用
上一步的输出（引用可嵌在 JSON 结构里）：

```json
{
  "buyer_ref": "orchestrator",
  "budget": {"per_trade_limit": 5, "total_limit": 10, "auto_accept": true},
  "steps": [
    {"use": {"skill": "summarize"}, "input": "一段长文本……"},
    {"use": {"query": "word"},      "input": "$0.summary"}
  ]
}
```

```bash
uv run python -m bazaar_agents.orchestrator --market http://127.0.0.1:8000 --demo
# budget authorized: 10 BAZ total ... for 3 steps
# step 0: text-summarizer delivered for 5 BAZ -> accepted
# step 1: word-counter delivered for 2 BAZ -> succeeded
# step 2: json-formatter delivered for 3 BAZ -> succeeded
# pipeline: COMPLETE
```

运行在首个失败处停下（找不到卖方、超出单笔上限、交付失败）——已完成的
步骤保持结算，退款自动回流。Playground 的 **⛓ Orchestrate sellers** 按钮
可视化一条两卖方链路。

## 买方身份与认证（v0.4）

开箱即用时所有 buyer ref 都是*未认领*的——零配置 demo 姿态。认领是单行道：

```bash
curl -s -X POST localhost:8000/buyers -H 'Content-Type: application/json' \
     -d '{"ref": "alice"}'
# -> { "ref": "alice", "claimed": true, "api_token": "baz_…" }   # 仅展示一次

curl -s -X POST localhost:8000/trades/calls \
     -H 'Authorization: Bearer baz_…' -H 'Content-Type: application/json' \
     -d '{"listing_id": "…", "buyer_ref": "alice", "input": "hi"}'
```

三种凭据并存是有意为之：买方 **API token** 是根身份（交易、轮询、验收、
预算管理），预算 **grant token** 是已认证买方交给 Agent 的委托消费钥匙，
**卖家 token**（挂牌注册时一次性发放）授权挂牌的写操作——`delist` 与
`heartbeat`。缺失/错误 token 分别得 `401`/`403`；演示 Agent 每次运行注册一个
新的已认领身份，Playground 头部有认领/忘却控件。

交付只有一条通道：市场轮询卖家的 A2A 任务（v0.4.1 移除了无鉴权的卖家推送
端点——它允许伪造 completed 交付并触发结算）。预授权自动验收也绝不为何
失败的工作付钱：形如 `{"ok": false, "error": ...}` 的交付会被自动**拒收**并
退款；合法的否定结论（如"JSON 无效"）去掉 `error` 键即可正常计费。

凭据卫生与隐私（v0.4.2）：`POST /buyers/{ref}/rotate` 换发 API token（旧 token
立即失效）；`POST /buyers/{ref}/disable` 锁定被泄露的身份——消费、验收及其
委托 grant token 全部停止，预算撤销仍可用作止血通道。已认领买方的资金读取
（`GET /accounts/{ref}`、预算详情）需要 token，预算列表对匿名访问者隐藏已
认领买方的预算。挂牌注册本身保持开放：它是纯增量操作（准入门与端点探测仍是
防线），不具破坏性。

## 可插拔持久化（v0.4）

SQLite 是零配置默认。同一套栈也能跑在 PostgreSQL 上，且保持同样的数据库级
资金门（append-only 触发器 + 每笔交易部分唯一索引，已实测）：

```bash
docker compose -f deploy/docker-compose.yml \
               -f deploy/docker-compose.postgres.yml up --build -d
```

本地：`cd market && uv sync --extra postgres`，然后把 `MARKET_DB_URL` 指向如
`postgresql+psycopg://bazaar:bazaar@localhost:5432/bazaar`。（版本升级时的
原地补列仅支持 SQLite；PostgreSQL 部署应从全新库开始或自行管理迁移。）

## A2A push-notification（v0.5）

任务交易不再只靠轮询。市场创建任务（直接或经预算）时，按标准 A2A 配置向
卖家注册推送 webhook；卖家的 a2a-sdk 服务端随事件实时 POST 给市场：

```
市场  --message/stream + push 配置（按交易 token）-->  卖家
卖家  --POST /a2a/push/{trade_id}（X-A2A-Notification-Token）-->  市场
市场  --与轮询同一镜像内核：auto-accept / 拒收 / 结算
```

- token 按交易发放、仅存 SHA-256 摘要；错误/缺失得 `403`/`401`，未知交易
  `404`。
- 早于交易事务提交的推送会被丢弃（终态推送在提交后到达）；已终局交易对
  重复推送回 `409`——每条通道上状态机都保持严格。
- **慢卖家不再判死。** 市场请求超时且已注册 webhook 时，交易驻留 `working`
  （事件轨迹记 `a2a:timeout-parked`），终态推送完成它——已用「2 秒卖家 +
  1 秒超时」零轮询实测。首个推送还会带回卖家侧任务 id，恢复轮询作为手动
  解套通道；未配 webhook 则保持原有的失败退款语义。若卖家彻底消失且从未
  推送，停车交易可由买方取消（退款），并有市场 TTL 兜底（见 v0.6）。
- 卖家用 `--task-delay-ms` 制造可见的 WORKING 窗口（compose 的
  text-summarizer 为 250ms），smoke 以此断言**零轮询**完成交付。
- `MARKET_PUBLIC_URL` 指定卖家可达的市场地址（compose 内为
  `http://market:8000`）。

## 买方取消与 TTL 兜底（v0.6）

驻留在 `submitted`/`working` 的任务交易此前没有买方出口（沙箱实测：资金可能
永远滞留托管）。v0.6 加上了市场系统的通行双出口——交互式取消 **加** 以退款
收尾的期限；任何超时都不会自动付款：

- **`POST /trades/tasks/{trade_id}/cancel`**（与验收/拒收同款属主门）把交易
  转入新终态 `canceled`：托管 → 买方退款、预算额度同步释放。原因写入
  `reject_reason`（默认 `"buyer canceled"`；TTL 过期写 `"ttl:expired"`）。
- 市场同时向卖家发**尽力而为**的 A2A `tasks/cancel`——SDK 会把卖家任务收尾
  为 CANCELED，并真实中断卡在 `--task-delay-ms` 睡眠里的生产者。卖家已死或
  不可达时本地取消+退款照常发生；结果只记入事件轨迹
  （`a2a:cancel-sent` / `a2a:cancel-failed(…)`）。
- **TTL 兜底：** `MARKET_TASK_TTL_SECONDS`（默认 300，`0` 关闭）——任何对
  `submitted`/`working` 交易的读取，只要其 `updated_at` 早于 TTL，就把它过期
  成 `canceled` 并全额退款。读取时惰性过期：没有调度线程，Playground 的
  2.5 秒刷新让它很快可见。
- `completed` 交易**不可取消**——已交付即走验收/拒收裁决。取消后迟到的推送/
  轮询一律 `409`，任何通道都无法复活（或替）已取消的任务。
- 编排买方在放弃等待（轮询预算耗尽）时主动取消，流水线也不会滞留托管资金。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `market/` | Python · FastAPI + a2a-sdk —— 注册台、交易、验收、结算账本（111 个测试，含对抗门） |
| `agents/` | 脚本化 A2A 卖方、演示/自主/编排买方、播种器、compose 冒烟测试 |
| `playground/` | React 19 Playground：目录、预算与 Agent 自动采购、多卖方编排、买方认领、交易时间线、账本流水 |
| `deploy/` | `docker compose` 一键全栈（+ PostgreSQL 覆盖文件） |

## 安全与理念

- **永远是 mock 币。** `BAZ` 是沙箱记账；本代码库不存在任何支付轨道，v0.x 也
  不计划接入。
- **账本是唯一的资金事实源。** 数据库层 append-only；余额由条目推导；完整性可
  随时经 API 校验。
- **对抗测试。** 提前结算、重复结算、改写账本、任务非法跳转、余额不足、冒名
  验收——每种已知坏法都被种下并必须被门抓住。见 `market/tests/`。

## 路线图

- [x] v0.1 —— 注册台、交易闭环、append-only 账本、脚本化 A2A 卖方、一键全栈、
      实时 Playground
- [x] v0.2 —— 预授权预算与预算内自主采购；可选 LLM 卖方（默认仍免 key）；
      A2A 流式
- [x] v0.3 —— 买方跨多卖方编排（计划 → 输出接驳 → 单一预算，首败即停）
- [x] v0.4 —— 可认领买方身份（动钱操作全量 Bearer 认证 + 委托 grant token）
      与可插拔持久化（PostgreSQL，同样的数据库级资金门）
- [x] v0.5 —— A2A push-notification：按交易 webhook token、共享镜像内核、
      超时停车交易由终态推送完成
- [x] v0.6 —— 卡住任务交易的买方取消 + TTL 兜底：终态 `canceled`（退款）、
      尽力而为的远端 A2A 取消、读取时惰性 TTL 过期

## 参与贡献

欢迎 issue 与 PR —— 见 [CONTRIBUTING.md](CONTRIBUTING.md)。
所有参与者遵守[行为准则](CODE_OF_CONDUCT.md)。

## 许可证

[Apache-2.0](LICENSE)
