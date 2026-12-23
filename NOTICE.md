# 来源与许可

FactoryMind 基于 [CountBot](https://github.com/countbot-ai/countbot/tree/ccdeb13cdce6be2252a364e899d5969f42633cb4) 的 MIT 许可源码增量开发。原始版权声明与许可全文见 [LICENSE](LICENSE)。

保留了上游的异步工具执行和重试机制、会话归属检查、工作流实现与回归测试。FactoryMind 新增生产数据只读端口、指标核算、证据核验、任务控制、角色调度、工业工作台和可重复评测。演示应用不挂载上游通用聊天、任意命令、桌面安装及外部消息渠道。

演示使用自行构造的 FM-001 数据。示例设备、产品、工序、告警与测量值均为虚构。仓库不分发生产系统源码、客户记录、工厂凭据、模型权重或推理服务。页面图标来自 [Lucide](https://lucide.dev/license)，前端依赖的版本见 [package-lock.json](frontend/package-lock.json)，许可证见 [第三方声明](frontend/THIRD_PARTY_NOTICES.md)。
