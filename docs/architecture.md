# 一条生产问题怎样成为可核验的报告

[项目首页](../README.md) · [运行](../README_ZH.md) · [指标口径](data.md) · [实验](results.md)

以「昨天一班 DM 系列比前一个工作日少做多少，和告警有关吗」为例。查询范围决定可用工具和证据，报告中的数值可追到来源和计算式。

```mermaid
flowchart TB
  Browser["Vue 3 · 会话、任务卡、证据抽屉"] -->|同源请求| API["FastAPI · 访客归属、请求键、取消"]
  API --> Journal[("SQLite · 运行快照、事件序号、报告")]
  Journal -->|游标恢复| Browser
  API --> Scope["日期、班次、范围与授权"]
  Scope --> Choice{"按任务选路"}
  Choice -->|A| One["单 Agent"]
  Choice -->|B 或 C| Workflow["角色计划与依赖"]
  One --> Loop["CountBot 执行循环与预算"]
  Workflow --> Loop
  Loop --> Read["受限工具注册表 · 六个只读操作"]
  Read --> Fixture[("FM-001 合成样例")]
  Fixture --> Facts["返回范围、覆盖、单位及合计校验"]
  Facts --> Verify{"核对主证据和衍生公式"}
  Verify -->|完整| Good["完整报告"]
  Verify -->|可选证据缺失| Partial["保留已验证结论，列出缺口"]
  Verify -->|主查询冲突| Block["阻断报告"]
  Good --> Journal
  Partial --> Journal
  Block --> Journal
```

## 一次跨工作日追问

1. [工作台接口](../backend/api/workbench.py) 检查访客与会话归属。[Workspace.start](../backend/modules/manufacturing/workspace.py) 在事务里按请求键判重。重复提交不会重复执行，手动重试会产生关联原任务的新编号。
2. [对话解析](../backend/modules/manufacturing/dialogue.py) 把「昨天」固定到演示工作日 6 月 2 日。前期由工作日历选择 6 月 1 日，两次查询保持一班和 DM 系列。计划差与跨日差分别算。
3. [route](../backend/modules/manufacturing/single_agent.py) 为这类系列比较选 C。[WorkflowTurn](../backend/modules/manufacturing/collaboration.py) 在当前值和前期值齐备后定位减产设备，再读取独立的单机、趋势和告警证据。B 用相同角色串行运行，便于做配对对照。
4. [工具注册](../backend/modules/tools/setup.py) 按访问范围装配查询。[RunService](../backend/modules/manufacturing/service.py) 管理任务、重试和取消，使用上游 [AgentLoop](../backend/modules/agent/loop.py) 和 [工作流](../backend/modules/agent/workflow.py)。数据读取先验证范围，再验证响应是否匹配。工具返回成功后仍要核对主证据。
5. [ReportBuilder](../backend/modules/manufacturing/report.py) 和 [Claim、Report](../backend/modules/manufacturing/claims.py) 分开处理来源值与计算值。对 DM-02，`500 − 600 = −100`，两条读数都要进入证据抽屉。超时不允许推断「没有报警」，也不能用时长给出确定的根因。
6. [事件序号与快照](../backend/modules/manufacturing/journal.py) 随状态一起提交。[前端合并器](../frontend/src/modules/chat/runtime/chatStreamReducer.ts) 只接受当前会话、当前运行的较新事件。断开订阅不等于停止任务。主动停止后不会追加一个迟到的成功报告。

## 交付边界

| 环境 | 实际发生的事 | 不包含的能力 |
| --- | --- | --- |
| Docker 工作台 | 真实运行 Python 授权、工具读取、调度、核算、SQLite、HTTP 与 WebSocket。模型决策由脚本回放 | 无工厂连接、无推理费用、无写入生产系统的工具 |
| 静态交互回放 | [录制器](../scripts/record_pages.py) 从一次性访客取得步骤和证据，[播放端](../frontend/src/api/replay.ts) 在标签页内按序显示，支持停止、切换、重试、刷新 | 不运行 Python、不向服务器发送问题、不展示实时性能 |
| 历史对照 | 本机 CPU 模型在固定合成题库上实测，保留逐题记录和失败样本 | 不代表真实工厂上线或其他硬件下的收益 |

## 与 CountBot 的分工

| 复用点 | FactoryMind 的改动 |
| --- | --- |
| [工具执行与安全重试](https://github.com/countbot-ai/countbot/blob/ccdeb13cdce6be2252a364e899d5969f42633cb4/backend/modules/agent/loop.py) | 将六个受控读操作接入循环，区分调用成功、业务错误和证据冲突 |
| [工作流实现](https://github.com/countbot-ai/countbot/blob/ccdeb13cdce6be2252a364e899d5969f42633cb4/backend/modules/agent/workflow.py) | 按制造任务构造依赖，显式区分必需与可选节点，用同题实验选 A、B 或 C |
| [上游 CI](https://github.com/countbot-ai/countbot/blob/ccdeb13cdce6be2252a364e899d5969f42633cb4/.github/workflows/tests.yml#L49) | 保留跨平台 pytest，补充隔离构建、评分、真实浏览器验收及[静态站点发布](../.github/workflows/tests.yml) |
