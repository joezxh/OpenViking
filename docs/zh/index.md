---
layout: home
markdownStyles: false
title: 开发者文档
description: 从安装和 Agent 集成开始，探索 OpenViking 的上下文文件系统、记忆、检索与 API。
---

<DocsHome />

## 文档索引

### 快速开始

- [功能概览](./getting-started/01-introduction.md)
- [快速开始](./getting-started/02-quickstart.md)
- [快速开始已合并](./getting-started/03-quickstart-server.md)
- [供 Agent 执行的服务端安装说明](./getting-started/04-setup-for-agent.md)
- [CLI 入门](./getting-started/05-cli-setup.md)
- [效果评估](./getting-started/06-evaluate.md)
- [一键接入](./getting-started/07-agent-onboarding.md)
- [部署模式](./getting-started/07-options.md)
- [资料检索](./getting-started/08-resources.md)
- [记忆使用](./getting-started/09-memory.md)
- [技能使用](./getting-started/10-skills.md)
- [VikingBot](./getting-started/11-vikingbot.md)
- [网关接入](./getting-started/12-gateway.md)
- [上下文编译](./getting-started/13-compile.md)
- [版本管理](./getting-started/14-versions.md)
- [导入导出](./getting-started/15-transfer.md)
- [规则（Beta）](./getting-started/16-rules.md)
- [认证](./getting-started/17-authentication.md)
- [Account](./getting-started/18-accounts.md)
- [User](./getting-started/19-users.md)
- [Peer](./getting-started/20-peers.md)
- [访问控制](./getting-started/21-access-control.md)
- [知识共享](./getting-started/22-sharing.md)
- [Studio 入门](./getting-started/23-studio.md)
- [实时上下文](./getting-started/24-live-context.md)

### 指南

- [选择部署路径](./guides/00-overview.md)
- [配置模型与服务](./guides/01-configuration.md)
- [火山引擎模型购买指南](./guides/02-volcengine-purchase-guide.md)
- [服务端部署](./guides/03-deployment.md)
- [认证](./guides/04-authentication.md)
- [可观测性与排障](./guides/05-observability.md)
- [MCP 工具与协议](./guides/06-mcp-integration.md)
- [操作级 Telemetry 参考](./guides/07-operation-telemetry.md)
- [加密指南](./guides/08-encryption.md)
- [OVPack 导入导出](./guides/09-ovpack.md)
- [自定义处理 Prompt](./guides/10-prompt-guide.md)
- [使用 Prometheus 和 Grafana 查看 OpenViking 指标](./guides/11-grafana-prometheus.md)
- [OAuth 2.1 接入指南](./guides/11-oauth.md)
- [公网访问与反向代理](./guides/12-public-access.md)
- [使用真实问答验证 Vikingbot 指标](./guides/12-vikingbot-metrics-validation.md)
- [多写存储指南](./guides/13-multi-write-storage.md)
- [RAGFS 缓存](./guides/14-ragfs-cache.md)
- [OpenViking 网关](./guides/15-gateway.md)
- [PostgreSQL QueueFS](./guides/15-postgres-queuefs.md)
- [版本管理指南](./guides/15-snapshot.md)
- [使用 NVIDIA cuVS 进行本地向量检索](./guides/16-cuvs.md)
- [VikingBot 安装与配置](./guides/17-vikingbot.md)
- [OpenViking Assets](./guides/18-openviking-assets.md)
- [部署前检查](./guides/19-deployment-checklist.md)
- [企业私有化部署](./guides/20-private-deployment.md)
- [企业私有化部署：升级与排障](./guides/21-private-operations.md)
- [OpenViking 网关部署与运维](./guides/22-gateway-operations.md)
- [数据组织指引](./guides/23-data-organize.md)
- [实时上下文接入与编排](./guides/24-live-context-arrangement.md)
- [PostgreSQL + pgvector](./guides/25-pgvector.md)
- [pgvector 目录过滤索引优化](./guides/26-pgvector-directory-filtering.md)
- [连接 BytePlus OpenViking](./guides/27-byteplus-setup.md)
- [自部署 OpenViking 连接 BytePlus VikingDB](./guides/28-byteplus-vikingdb.md)
- [OVPack 备份与恢复运维手册](./guides/ovpack-backup-runbook.md)
- [Working Memory 默认关闭](./guides/working-memory-default-off.md)

### Agent 集成

- [选择 Agent 接入方式](./agent-integrations/01-overview.md)
- [Claude Code](./agent-integrations/02-claude-code.md)
- [OpenClaw](./agent-integrations/03-openclaw.md)
- [Codex](./agent-integrations/04-codex.md)
- [Hermes](./agent-integrations/05-hermes.md)
- [MCP 客户端](./agent-integrations/06-mcp-clients.md)
- [LangChain / LangGraph](./agent-integrations/07-langchain-langgraph.md)
- [社区插件](./agent-integrations/08-community-plugins.md)
- [导入本地 Agent 日志（openviking-server ingest）](./agent-integrations/09-log-ingestion.md)
- [OpenCode](./agent-integrations/10-opencode.md)
- [pi](./agent-integrations/11-pi.md)
- [Cursor](./agent-integrations/12-cursor.md)
- [TRAE](./agent-integrations/13-trae.md)
- [OpenViking Helper](./agent-integrations/14-openviking-helper.md)
- [Agent Plugins 1.0 插件包](./agent-integrations/15-agent-plugins.md)
- [Agent 集成能力](./agent-integrations/16-capability-reference.md)
- [DeepSeek Harness](./agent-integrations/17-dsh.md)
- [开发与维护 Agent 插件](./agent-integrations/18-plugin-development.md)
- [调整召回延迟](./agent-integrations/19-recall-tuning.md)
- [CodeBuddy Code](./agent-integrations/20-codebuddy.md)
- [Qoder CLI](./agent-integrations/21-qoder.md)
- [GitHub Copilot](./agent-integrations/22-copilot.md)
- [ZCode](./agent-integrations/23-zcode.md)
- [Kimi Code](./agent-integrations/24-kimicode.md)
- [Antigravity](./agent-integrations/25-antigravity.md)

### 概念与原理

- [概念与原理](./concepts/00-overview.md)
- [架构概述](./concepts/01-architecture.md)
- [上下文类型](./concepts/02-context-types.md)
- [上下文层级（L0/L1/L2）](./concepts/03-context-layers.md)
- [Viking URI](./concepts/04-viking-uri.md)
- [存储架构](./concepts/05-storage.md)
- [上下文提取](./concepts/06-extraction.md)
- [检索机制](./concepts/07-retrieval.md)
- [会话管理](./concepts/08-session.md)
- [路径锁与崩溃恢复](./concepts/09-transaction.md)
- [数据加密](./concepts/10-encryption.md)
- [多租户](./concepts/11-multi-tenant.md)
- [指标与 Metrics](./concepts/12-metrics.md)
- [隐私配置与自动管理](./concepts/13-privacy.md)
- [主备存储](./concepts/14-multi-write-storage.md)
- [资源访问控制（ACL）](./concepts/15-acl.md)
- [VikingBot：OpenViking 原生 Agent](./concepts/15-vikingbot.md)
- [任务状态](./concepts/16-queue-lifecycle.md)
- [规则（Beta）](./concepts/17-rule-scenarios.md)

### 上下文编译

- [上下文编译概览](./context-compilation/01-overview.md)
- [示例：LLM Wiki](./context-compilation/02-llm-wiki.md)
- [示例：Knowledge Graph](./context-compilation/03-knowledge-graph.md)
- [示例：日报](./context-compilation/04-daily-report.md)
- [示例：知识蒸馏](./context-compilation/05-knowledge-distillation.md)
- [记忆整理（Memory Consolidation）](./context-compilation/06-memory-consolidation.md)

### Gateway

- [OpenViking 网关的工作原理](./gateway/01-how-it-works.md)
- [OpenViking 网关快速上手](./gateway/02-quickstart.md)
- [把客户端接入 OpenViking 网关](./gateway/03-connect-clients.md)
- [网关中的 OpenViking 工具](./gateway/04-openviking-tools.md)
- [网关中的长对话](./gateway/05-long-conversations.md)
- [在 Studio 中管理 OpenViking 网关](./gateway/06-manage-in-studio.md)
- [管理网关上游](./gateway/07-upstreams.md)
- [管理网关上下文配置](./gateway/08-context-profiles.md)
- [管理网关密钥](./gateway/09-gateway-keys.md)
- [网关概览与请求日志](./gateway/10-overview-and-requests.md)
- [OpenViking 网关安全与数据](./gateway/11-security-and-data.md)
- [OpenViking 网关排障](./gateway/12-troubleshooting.md)
- [OpenViking 网关配置参考](./gateway/13-configuration.md)
- [网关中的密钥封存](./gateway/14-seal-secrets.md)

### 配置

- [服务端配置字段](./configuration/01-server.md)
- [客户端配置字段](./configuration/02-client.md)
- [服务角色与启停](./configuration/03-server-roles.md)

### API 参考

- [SDK、HTTP 与 CLI 约定](./api/01-overview.md)
- [资源管理](./api/02-resources.md)
- [文件系统](./api/03-filesystem.md)
- [技能](./api/04-skills.md)
- [会话](./api/05-sessions.md)
- [检索](./api/06-retrieval.md)
- [系统状态](./api/07-system.md)
- [多租户](./api/08-admin.md)
- [指标与 Metrics](./api/09-metrics.md)
- [隐私配置](./api/10-privacy.md)
- [版本管理](./api/11-snapshot.md)
- [ACL API](./api/12-acl.md)
- [内容](./api/12-content.md)
- [OVPack](./api/14-ovpack.md)
- [资源 Watch](./api/15-watches.md)
- [记忆](./api/16-memory.md)
- [后台任务](./api/17-tasks.md)
- [运行观测](./api/18-observer.md)
- [Agent 进化](./api/19-agent-evolution.md)
- [WebDAV](./api/20-webdav.md)
- [Assets](./api/22-openviking-assets.md)
- [Agent Runtime API](./api/23-agent-runtime.md)
- [VikingBot API](./api/24-vikingbot.md)
- [OpenViking 网关管理 API](./api/25-gateway.md)
- [MCP 与实时上下文 API](./api/26-mcp-live-context.md)
- [规则（Beta）](./api/26-rules.md)
- [API 文档编写规范](./api/99-api-doc-writing-guide.md)

### 工作流

- [应用开发路径](./workflows/01-overview.md)
- [规则校验（Beta）](./workflows/02-rule-validation.md)

### 参考

- [选择参考文档](./reference/01-overview.md)

### FAQ

- [常见问题](./faq/faq.md)

### 关于

- [团队与组织](./about/01-about-us.md)
- [更新日志](./about/02-changelog.md)
- [路线图](./about/03-roadmap.md)

