# AI 编码客户端 × OpenViking 团队协作最佳实践方案

> **适用场景**：团队已在本地通过 Docker 私有化部署 OpenViking 服务，现需在团队的 AI 编码客户端（Trae / Trae CN / Cursor / Qoder / CodeBuddy / Codex / Claude Code，均为 OpenViking 共享记忆流宿主）中集成 OpenViking，实现团队级记忆共享与权限隔离。
>
> **团队画像**：20 名成员，涵盖研发（Dev）、工程（Eng，即 FDE 前置部署工程师——将研发做好的软件产品在具体客户现场实施部署）、产品（PM）、销售（Sales）4 类角色；同时并行 5 个项目：miniworkbuddy、speech-to-speech、QuantDinger、ai-dev-sop、robot-logistics（文中以 P1–P5 简称，对照表见 2.5）；存在人员跨项目兼任。
>
> **文档目标**：提供可直接落地的组织权限配置、记忆同步机制、分角色使用规范与验收标准。所有命令与配置键均对应 OpenViking 官方文档（见附录 D 索引）。
>
> **客户端约定**：文中操作步骤以 **Trae 为默认示例**；使用其他客户端的成员流程完全相同，仅安装方式与捕获事件有差异（见 1.1 客户端差异表）。

---

## 目录

- [1. 方案总览](#1-方案总览)
- [2. 组织与权限体系配置](#2-组织与权限体系配置)
- [3. 记忆同步机制配置](#3-记忆同步机制配置)
- [4. 落地使用流程规范](#4-落地使用流程规范)
- [5. 验收与验证标准](#5-验收与验证标准)
- [6. 附录](#6-附录)
- [7. 项目管理控制面（`project_management`）](#7-项目管理控制面project_management)

---

## 1. 方案总览

### 1.1 总体架构

```text
┌──────────────────────────────  成员本机（20 台）  ──────────────────────────────┐
│  AI 编码客户端（Trae / Trae CN / Cursor / Qoder / CodeBuddy / Codex / ClaudeCode）│
│   ├─ OpenViking 记忆插件（共享记忆流）—— 自动召回 + 自动捕获                    │
│   │   （捕获事件随客户端能力，如 Trae 为 Stop 事件；见下方客户端差异表）         │
│   ├─ MCP Server（openviking）—— Agent 主动 search / read / remember 等         │
│   ├─ ov CLI（~/.openviking/ovcli.conf，持有本人 User Key）                     │
│   └─ 项目仓库 .openviking/config.json —— 项目工作区映射（peer）                │
└───────────────────────────────────────┬────────────────────────────────────────┘
                                        │ HTTP（内网；如需跨网段建议 TLS 反代）
                                        ▼
┌──────────────────────────────  Docker 私有化服务端  ───────────────────────────┐
│  OpenViking Server（:1933）                                                    │
│   ├─ 认证：api_key 模式（Root / Admin / User 三级角色）                        │
│   ├─ ACL：账号级启用，仅作用于 viking://resources/...                          │
│   ├─ 会话与提交：session → commit → 异步记忆抽取                               │
│   │   （memory.session_auto_commit.enabled = true，服务端空闲兜底提交）         │
│   └─ 存储：账号级信封加密（AES-256-GCM，每账号独立密钥）                       │
└────────────────────────────────────────────────────────────────────────────────┘
```

与上图等价的 Mermaid 版本（用于支持 Mermaid 渲染的查看器）：

```mermaid
flowchart TB
    subgraph CLIENT["成员本机（20 台）"]
        direction TB
        TRAE["AI 编码客户端<br/>Trae / Trae CN / Cursor / Qoder / CodeBuddy / Codex / Claude Code"]
        TRAE --> HOOKS["OpenViking 记忆插件（共享记忆流）<br/>自动召回 + 自动捕获<br/>（捕获事件随客户端能力，如 Trae 为 Stop 事件）"]
        TRAE --> MCP["MCP Server（openviking）<br/>Agent 主动 search / read / remember 等"]
        TRAE --> CLI["ov CLI<br/>~/.openviking/ovcli.conf，持有本人 User Key"]
        TRAE --> REPO["项目仓库 .openviking/config.json<br/>项目工作区映射（peer）"]
    end

    CLIENT -->|"HTTP（内网；如需跨网段建议 TLS 反代）"| SERVER

    subgraph SERVER["Docker 私有化服务端"]
        direction TB
        OV["OpenViking Server（:1933）"]
        OV --> AUTH["认证：api_key 模式<br/>Root / Admin / User 三级角色"]
        OV --> ACL["ACL：账号级启用<br/>仅作用于 viking://resources/..."]
        OV --> COMMIT["会话与提交：session → commit → 异步记忆抽取<br/>memory.session_auto_commit.enabled = true<br/>（客户端缺少可用 SessionEnd 时的服务端空闲兜底）"]
        OV --> ENC["存储：账号级信封加密<br/>AES-256-GCM，每账号独立密钥"]
    end
```

**客户端差异表**（六类客户端均为 OpenViking 共享记忆流宿主：自动召回、捕获、commit、离线补投链路一致；差异仅在会话结束提交行为）：

| 客户端 | 会话结束提交行为 | 说明（含国内版 CLI 别名） | 官方集成文档 |
|---|---|---|---|
| Trae / Trae CN | 无 SessionEnd 事件，由服务端空闲提交兜底 | 插件在 Stop 事件捕获；会话前缀 `tr-` / `trcn-` | `agent-integrations/13-trae.md` |
| Cursor | sessionEnd 不在 hooks 中触发，服务端兜底 | 窗口关闭时 Cursor 不再运行 hooks | `agent-integrations/12-cursor.md` |
| Qoder / Qoder CN | 基线行为（会话结束即提交） | 国际版 CLI `qodercli`；国内版原生名为 `qoderclicn`，**Windows 安装器自动创建 `qodercli.cmd` 别名并注入 PATH** | `agent-integrations/21-qoder.md` |
| CodeBuddy / CodeBuddy CN | headless（`-p`）模式不触发 SessionEnd，服务端兜底 | 交互模式按基线行为；国际版 CLI `codebuddy`；国内版原生名为 `buddycn`，**Windows 安装器自动修复其 `buddycn.cmd` 的路径引号问题并创建 `codebuddy.cmd` 别名** | `agent-integrations/20-codebuddy.md` |
| Codex | SessionEnd 需 Codex 0.145+ | 低版本由服务端兜底 | `agent-integrations/04-codex.md` |
| Claude Code | 基线行为（会话结束即提交） | 与共享基线一致 | `agent-integrations/02-claude-code.md` |

> 结论：无论成员使用哪类客户端，服务端 `memory.session_auto_commit.enabled=true`（见 3.1）都必须开启，作为统一兜底；ACL 与权限体系（§2）、标签规范（§4.3）、验收标准（§5）对六类客户端完全通用。

### 1.2 需求概念 → OpenViking 机制映射

本方案的所有设计都建立在 OpenViking 的真实身份模型之上。先对齐概念，再看配置：

| 团队需求概念 | OpenViking 落地机制 | 说明 |
|---|---|---|
| 团队（一个租户） | **Account**（示例：`team`） | 账号内成员与资源互通；账号之间完全隔离 |
| 项目空间（5 个） | `viking://resources/projects/p1` … `p5` 下的 **restricted 目录**（P1–P5 项目名对照见 2.5 项目花名册） | ACL 只作用于 `viking://resources/...`；`restricted` 模式下未授权主体完全不可见 |
| 角色模板（每项目 4 类） | **账号本地 Group**：`p1-dev`、`p1-pm`、`p1-eng`、`p1-sales` 等 20 个组 | ACL 可对 `group:{id}` 授权；成员变动下一次请求即生效，无需重写资源 ACL |
| 差异化记忆权限 | **ACL 级别** `read` / `write` / `manage` × 目录粒度 | 每个项目空间内按 `team/`、`tech/`、`public/` 三类子目录分别授权 |
| 成员账号（20 人） | **User**（Admin API 注册，一人一个 User Key） | 记忆按 `user_id` 强隔离，个人记忆互不可见 |
| 跨项目兼任 | 同一 User 加入多个项目的多个组 | 如 `zhangsan` ∈ `p1-dev` + `p2-eng` |
| 任务完成后同步 | 客户端对话结束事件捕获（Trae 为 Stop 事件）→ 服务端 session → commit 异步抽取 → 个人记忆；项目共享记忆经**发布**进入项目空间 | 见 [3.4](#34-推送任务完成后的自动同步) |
| 打开项目自动拉取 | SessionStart / UserPromptSubmit 自动召回 + **ACL 检索过滤** | 无权限项目记忆在列表与检索结果中完全不出现 |
| 加密同步 | 服务端**静态加密**（账号级信封加密，AES-256-GCM） | 见 [2.2](#22-启用-ACL-与静态加密)；传输层加密需另行配置 |
| 记忆分类与标签 | 目录分类 + **检索标签**（`k=v`，AND 过滤）+ 会话事件标签 | 见 [4.3](#43-记忆分类与标签规范) |

### 1.3 能力边界（必读）

以下边界来自 OpenViking 官方文档，方案设计与验收标准均以此为限，**不做超出产品能力的承诺**：

1. **记忆按用户隔离**：`viking://user/{id}/memories` 是个人空间，其他成员（含管理员业务身份）不可读。团队成员间共享记忆的唯一途径是**发布到 `viking://resources/...` 共享空间并配置 ACL**。不存在"自动把 A 的记忆合并给 B"的机制。
2. **ACL 只作用于资源空间**：`viking://resources/...` 之外的路径（个人记忆、个人资源）不受 ACL 影响，靠用户边界保护。
3. **多类客户端缺少可用的 SessionEnd**（Trae 无 SessionEnd；Cursor 的 sessionEnd 不在 hooks 中触发；CodeBuddy headless 模式不触发；Codex 需 0.145+，详见 1.1 客户端差异表）：以 Trae 为例，插件在 Stop 事件捕获"用户提示词 + 最后一条助手消息"。因此**必须在服务端开启 `memory.session_auto_commit.enabled`**，由空闲调度器兜底提交会话，否则长期记忆抽取不会发生。
4. **代码文件不会自动上传**：自动同步的是会话中的工作记忆与任务产出记忆（对话产物）；代码上下文以"仓库 → peer 工作区映射"的方式参与记忆归属，源码本身不入库。需要共享的产出文件（方案、纪要、文档）走显式发布流程（可半自动，见 3.4）。
5. **权限变更有索引延迟**：ACL 授权/回收需等待权限索引更新（官方建议按最长 30 秒、每 2 秒轮询确认），验收脚本须包含等待逻辑。组成员增删对"下一次请求"生效，但受同一索引机制影响。
6. **静态加密不覆盖一切**：账号级信封加密保护对象/文件存储中的数据；**向量数据库、日志、导出文件不自动加密**。跨网段传输的加密（TLS）与备份密钥管理需单独规划（见 2.2 注意事项）。
7. **`ov` CLI 不读取仓库级 `.openviking/config.json`**：该配置只被各客户端的记忆插件（hooks/MCP，共享配置加载器）读取。用 CLI 手动操作时不会自动应用项目工作区上下文。
8. **ADMIN 角色对账号内全部资源隐含 `manage` 权限**：管理员账号应最小化设置，日常治理用独立 ADMIN 账号而非 ROOT。
9. **工作记忆（working memory）默认关闭**：会话提交默认只抽取长期记忆（preferences / entities / events 等类别）；如需提交后保留近期工作上下文，需按会话设置 `keep_recent_count` 等策略。
10. **国内版 IDE CLI 名称不匹配由三层防御架构兜底**：CodeBuddy 国内版 CLI 为 `buddycn`、Qoder 国内版 CLI 为 `qoderclicn`，与国际版硬编码 `codebuddy` / `qodercli` 不匹配。OpenViking 通过三层防御确保插件在两类发行版上均可工作：
    - **安装层（`install.ps1`）**：自动扫描注册表定位 CodeBuddy CN 安装路径，修复其 `buddycn.cmd` 的 `%~dp0..` 路径引号问题，创建 `codebuddy.cmd` → `buddycn.cmd` 别名并注入用户 PATH；同时扫描 `~/.qoder-cn/bin/qoderclicn`，创建 `qodercli.cmd` 别名；
    - **CLI 启动层（`cli-launch.mjs` → `resolveCliLaunch()`）**：新增 `aliases` 参数，查找顺序为 `name → aliases[0] → aliases[1] → …`，主名找不到时自动轮询备选名（如 `codebuddy` → `buddycn`）；
    - **诊断层（`doctor-core.mjs` → `runCommand()`）**：透传 `aliases` 配置，doctor 脚本使用与插件运行时一致的查找逻辑定位 CLI；
    这三层均已通过单元测试（`cli-launch.test.mjs`、`doctor-core.test.mjs`）覆盖，团队成员无需手动配置别名。

### 1.4 实施路线概览

| 阶段 | 内容 | 负责角色 | 对应章节 |
|---|---|---|---|
| ① 服务端加固 | 启用 ACL、静态加密、自动提交 | 平台管理员 | 2.1–2.2、3.1 |
| ② 身份体系 | 团队账号、1 名 ADMIN、20 名成员账号与密钥 | 平台管理员 | 2.3–2.4 |
| ③ 空间与授权 | 5 个项目空间、20 个角色组、ACL 授权、兼任绑定 | 平台管理员 | 2.5–2.7 |
| ④ 客户端接入 | 20 台成员机按各自客户端安装插件、配置个人连接、仓库工作区配置 | 全员 | 3.2–3.3 |
| ⑤ 规范落地 | 分角色操作指引、标签规范、发布 SOP | 全员 + 管理员 | 4 |
| ⑥ 验收 | 权限矩阵测试、同步验证、切换验证 | 平台管理员 + 试点成员 | 5 |

---

## 2. 组织与权限体系配置

> 本章所有管理员命令在**服务端宿主机**（或装有 `ov` CLI 且 `~/.openviking/ovcli.conf` 中配置了 `root_api_key` 的运维机）上执行。约定：
>
> ```bash
> export OV_URL="http://127.0.0.1:1933"        # 或 http://<服务器内网IP>:1933
> export ACCOUNT="team"                         # 团队账号 ID
> ```
>
> 涉及 ROOT 权限的命令使用 `ov --sudo`，要求 `ovcli.conf` 中配置了 `root_api_key`（见 `docs/en/api/08-admin.md`）。

### 2.1 前置检查

部署 Docker 服务时确认以下各项（详见仓库根目录 `docker-compose.yml` 与 `docs/en/guides/03-deployment.md`）：

| 检查项 | 方法 | 期望 |
|---|---|---|
| 服务可达 | `curl -sS http://127.0.0.1:1933/health` 或 `ov health` | 正常响应 |
| 认证模式 | 服务端 `~/.openviking/ov.conf` 中 `services.auth_mode` | `api_key`（开源单机部署默认） |
| Root Key | 服务端 `ov.conf` 中 `root_api_key` | **已设置且非空**（服务绑定 `0.0.0.0` 时未设置会被拒绝） |
| 运维机 CLI | 运维机执行 `ov --sudo admin list-accounts`（需先把运维机 `ovcli.conf` 指向服务端并配置 `root_api_key`） | 能列出账号 |
| 时区/时钟 | 服务端时间准确 | 影响记忆时间衰减与审计排查 |

管理员运维机 `~/.openviking/ovcli.conf` 示例（`root_api_key` 仅管理员持有，严禁分发）：

```json
{
  "url": "http://127.0.0.1:1933",
  "api_key": "<ADMIN 的 User Key，2.3 创建>",
  "root_api_key": "<服务端 ov.conf 中的 root_api_key>"
}
```

### 2.2 启用 ACL 与静态加密

ACL 是"无权限项目记忆完全不可见"的**唯一服务端强制机制**，必须最先启用。

**第 1 步：启用账号级 ACL**

```bash
curl -sS -X PATCH "$OV_URL/api/v1/admin/accounts/$ACCOUNT/configuration" \
  -H "X-API-Key: <ADMIN Key>" \
  -H "Content-Type: application/json" \
  -d '{"settings":{"acl":{"enabled":true}}}'
```

> 注意：启用前已发布的资源默认 `acl_mode=inherit` 且无 ACL 条目；本方案所有项目空间将在 2.5 以 `restricted` 模式新建，不受存量影响。若团队此前已有其他共享资源，启用后需逐一补授权（`ov acl set <uri> --acl-mode restricted` + `ov acl grant ...`），否则对普通用户不可见。

**第 2 步：启用账号级静态加密（"加密同步"的落地点）**

OpenViking 使用信封加密保护对象/文件存储中的数据，**每个账号使用独立密钥**（AES-256-GCM）。在服务端 `ov.conf` 增加：

```json
{
  "encryption": {
    "enabled": true,
    "provider": "local",
    "local": { "key_file": "/绝对路径/openviking-account-keys/team.key" }
  }
}
```

- `provider` 可选 `local` / `vault` / `volcengine_kms`；单机 Docker 部署用 `local` 即可。
- 密钥文件权限建议 `600`，且**不要**提交到代码仓库；生产环境建议接入 Vault/KMS 并制定密钥备份与轮换流程。
- 修改后重启服务生效；新写入数据即被加密。

**边界声明（必须向团队说明）**：

- 静态加密覆盖文件/对象存储中的数据；**向量数据库、日志、导出文件不自动加密**。
- 客户端到服务端为 HTTP 时，链路加密不在 OpenViking 范围内；跨网段访问请自行叠加 TLS 反向代理（如 Nginx）或内网专线/VPN。
- 密钥丢失 = 数据不可恢复，务必备份 `team.key`（或 KMS 托管策略）。

### 2.3 创建团队账号与管理员

若 `team` 账号尚不存在（用 ROOT Key 执行；`--sudo` 使用 `ovcli.conf` 中的 `root_api_key`）：

```bash
# 创建账号并指定首位管理员（会返回该管理员的 User Key，妥善分发）
ov --sudo admin create-account team --admin admin-zh

# 为后续治理再建 1 名日常管理员（可选，ROOT 执行）
ov admin register-user team admin-ops --role admin
```

也可用 HTTP（`$ROOT_KEY` 为服务端 `root_api_key`）：

```bash
curl -sS -X POST "$OV_URL/api/v1/admin/accounts" \
  -H "X-API-Key: $ROOT_KEY" -H "Content-Type: application/json" \
  -d '{"account_id":"team","admin_user_id":"admin-zh"}'
# 响应 result.user_key 即管理员密钥（仅本次返回，遗失需走密钥重置流程）
```

**管理员最小化原则**：ADMIN 对账号内全部资源隐含 `manage` 权限，且可查看成员列表（不含他人密钥）。建议：

- ROOT Key：仅保存在服务端 `ov.conf` 与运维机，不进入任何成员环境；
- ADMIN：1–2 名平台负责人各持一个 ADMIN 账号；
- 普通成员一律 `role=user`。

### 2.4 批量创建 20 名成员账号

**命名规范**：`user_id` 用拼音全小写（如 `zhangsan`、`lisi`），重名加后缀（`zhangsan2`）。`user_id` 是记忆命名空间的稳定标识，**创建后不可改名**（改名等于换人，历史记忆不可迁移合并）。

**示例花名册**（落地时替换为真实名单；"兼"表示跨项目兼任）：

| user_id | 姓名 | P1 | P2 | P3 | P4 | P5 |
|---|---|---|---|---|---|---|
| `admin-zh` | 管理员 | — | — | — | — | — |
| `zhangsan` | 张三 | dev | — | — | — | dev（兼） |
| `lisi` | 李四 | pm | dev（兼） | — | — | — |
| `wangwu` | 王五 | dev | eng（兼） | — | — | — |
| `zhaoliu` | 赵六 | eng | — | dev（兼） | — | — |
| `qianqi` | 钱七 | sales | — | sales（兼） | — | — |
| `sunqi` | 孙七 | — | pm | — | dev（兼） | — |
| `zhouba` | 周八 | — | eng | — | pm（兼） | — |
| … | … | 按实际团队补齐至 20 人，确保每个项目的 dev/pm/eng/sales 四组都有成员 | | | | |

**逐个注册**（ADMIN 或 ROOT 执行；响应中的 `user_key` 即成员个人密钥）：

```bash
ov admin register-user team zhangsan --role user
ov admin register-user team lisi     --role user
# …
```

**批量脚本**（在运维机执行；密钥输出到受控文件后安全分发）：

```bash
#!/usr/bin/env bash
set -euo pipefail
ACCOUNT="team"
USERS=(zhangsan lisi wangwu zhaoliu qianqi sunqi zhouba)   # 替换为 20 人名单
mkdir -p ./team-keys && chmod 700 ./team-keys
for u in "${USERS[@]}"; do
  ov admin register-user "$ACCOUNT" "$u" --role user \
    | tee "./team-keys/${u}.json" >/dev/null
  echo "registered: $u"
done
chmod 600 ./team-keys/*
```

**密钥分发安全规范**：

1. `user_key` 只在注册响应中出现一次，通过公司安全渠道（密码管理器/加密 IM）一对一发给本人；
2. 严禁共用密钥、严禁把他人密钥写入脚本或仓库；
3. 密钥遗失/泄露：由 ADMIN 通过 Admin API 重置（见 `docs/en/api/08-admin.md`），旧钥匙作废；
4. 成员离职：删除/停用账号会同时移除其全部组关系（见 4.4）。

### 2.5 创建 5 个项目空间（restricted 目录）

**项目花名册**（p1–p5 为全文统一的稳定短 ID，用于目录、角色组与标签）：

| 项目 ID | 项目名 | 项目空间目录 |
|---|---|---|
| p1 / P1 | miniworkbuddy | `viking://resources/projects/p1` |
| p2 / P2 | speech-to-speech | `viking://resources/projects/p2` |
| p3 / P3 | QuantDinger | `viking://resources/projects/p3` |
| p4 / P4 | ai-dev-sop | `viking://resources/projects/p4` |
| p5 / P5 | robot-logistics | `viking://resources/projects/p5` |

> ID 约定：标签要求全小写 `k=v`（4.3），故统一使用小写 `p1`–`p5` 而非项目原名（如 QuantDinger 含大写）；项目改名或替换时仅需更新本对照表与团队宣贯，资源路径、角色组和历史标签均不需变更。

每个项目空间采用统一的三类子目录结构，与角色权限一一对应：

```text
viking://resources/projects/p1/          # 项目空间根（restricted）
├── team/        # 项目团队记忆：任务产出、决策记录、会议纪要、进度
├── tech/        # 核心技术记忆：架构设计、核心模块决策、实施部署方案、技术风险台账
└── public/      # 项目公开文档：对外材料、产品说明、交付文档
```

**创建命令**（ADMIN 执行；根目录 `restricted` 且初始无条目 → 任何普通成员不可见，随后按角色授权）：

```bash
for p in p1 p2 p3 p4 p5; do
  base="viking://resources/projects/$p"
  ov mkdir "$base"        --acl '{"acl_mode":"restricted","entries":[]}'
  ov mkdir "$base/team"
  ov mkdir "$base/tech"
  ov mkdir "$base/public"
done
```

> 说明：子目录默认继承父目录 ACL 模式（`acl_mode=inherit`）。本方案对三个子目录**显式授权**（2.6），继承语义仅用于让未单独授权的子路径跟随父目录，避免歧义。
### 2.6 创建 20 个角色组并按矩阵授权

**第 1 步：创建角色组**（命名 `{项目}-{角色}`，共 5×4=20 个）：

```bash
for p in p1 p2 p3 p4 p5; do
  for r in dev pm eng sales; do
    ov --sudo admin create-group team "${p}-${r}"
  done
done
```

**第 2 步：按权限矩阵授权**。矩阵定义（详见 2.8 总表）：

| 项目空间子目录 | 内容 | dev（研发） | pm（产品） | eng（工程/FDE） | sales（销售） |
|---|---|---|---|---|---|
| `team/` | 团队记忆：任务产出、决策、纪要 | **write**（读写+同步） | **write**（读写） | — | — |
| `tech/` | 核心技术记忆（含实施部署方案） | **write** | **read** | **write**（核心读写） | — |
| `public/` | 公开文档 | read | **write** | — | **read**（只读） |
| 项目根 | 目录浏览 | read | read | read | read |

> 设计说明：
> - 研发"读写与同步"= 对 `team/`、`tech/` 的 `write`（可发布/更新任务产出），`public/` 只读；
> - 产品"项目记忆读写"= `team/`+`public/` 可写，`tech/` 可读；
> - 工程（Eng，FDE 前置部署工程师：在客户现场实施部署研发产品）严格按需求只授予 `tech/` 读写，实施方案、部署配置、现场踩坑均沉淀于此；如需其查阅团队纪要，另行追加 `team read`（命令见下），**默认不开**；
> - 销售仅 `public/` 只读，其余目录完全不可见；
> - 根目录给四类组 `read` 仅用于浏览目录结构，内容可见性由子目录 ACL 决定。

```bash
for p in p1 p2 p3 p4 p5; do
  base="viking://resources/projects/$p"
  # 根目录：四类角色可浏览
  for r in dev pm eng sales; do
    ov acl grant "$base" --principal "group:${p}-${r}" --level read
  done
  # team/：研发、产品可读写
  ov acl grant "$base/team" --principal "group:${p}-dev" --level write
  ov acl grant "$base/team" --principal "group:${p}-pm"  --level write
  # tech/：研发可读写、产品只读、工程可读写（核心）
  ov acl grant "$base/tech" --principal "group:${p}-dev" --level write
  ov acl grant "$base/tech" --principal "group:${p}-pm"  --level read
  ov acl grant "$base/tech" --principal "group:${p}-eng" --level write
  # public/：产品可写，研发、销售只读
  ov acl grant "$base/public" --principal "group:${p}-pm"    --level write
  ov acl grant "$base/public" --principal "group:${p}-dev"   --level read
  ov acl grant "$base/public" --principal "group:${p}-sales" --level read
done
```

可选扩展（默认不执行，按需逐条授予）：

```bash
# 例：允许工程查阅 P1 团队纪要
ov acl grant viking://resources/projects/p1/team --principal group:p1-eng --level read
# 例：允许销售只读 P2 的 tech/（一般不建议）
ov acl grant viking://resources/projects/p2/tech --principal group:p2-sales --level read
```

**授权结果核对**：

```bash
ov acl get viking://resources/projects/p1/team     # 应列出 group:p1-dev=write, group:p1-pm=write
ov acl get viking://resources/projects/p1/tech     # 应列出 dev=write, pm=read, eng=write
ov acl get viking://resources/projects/p1/public   # 应列出 pm=write, dev=read, sales=read
```

### 2.7 跨项目兼任绑定（一人多组）

组成员关系通过 Admin API 维护；**同一用户可加入任意多个组**，天然支持跨项目兼任。按 2.4 花名册执行（示例）：

```bash
# 张三：P1 研发 + P5 研发
ov --sudo admin add-group-member team p1-dev zhangsan
ov --sudo admin add-group-member team p5-dev zhangsan

# 李四：P1 产品 + P2 研发
ov --sudo admin add-group-member team p1-pm  lisi
ov --sudo admin add-group-member team p2-dev lisi

# 王五：P1 研发 + P2 工程
ov --sudo admin add-group-member team p1-dev wangwu
ov --sudo admin add-group-member team p2-eng wangwu

# 钱七：P1 销售 + P3 销售
ov --sudo admin add-group-member team p1-sales   qianqi
ov --sudo admin add-group-member team p3-sales   qianqi
# …按花名册补齐
```

核对成员关系：

```bash
ov --sudo admin list-group-members team p1-dev
# 或 HTTP：GET /api/v1/admin/accounts/team/groups/p1-dev/members
```

> 生效时机：成员增删在**下一次请求**即生效（无需重写资源 ACL），但受权限索引更新延迟影响（最长约 30 秒，见 1.3 第 7 条）。调整权限后请通知当事人等待半分钟再验证。

### 2.8 权限矩阵总表

**账号与角色**：

| 身份 | 数量 | 凭证 | 权限范围 |
|---|---|---|---|
| ROOT | 1（机制） | 服务端 `root_api_key` | 全部署管理；仅运维机持有 |
| ADMIN | 1–2 | 个人 User Key | 账号内用户/组管理；对账号内资源隐含 manage |
| USER（成员） | 20 | 个人 User Key | 个人记忆空间全权限 + 所加入项目组的 ACL 授权 |

**项目空间 ACL 矩阵**（对 P1–P5 每个项目一致）：

| 主体（组） | 项目根 | team/ | tech/ | public/ | 个人记忆 |
|---|---|---|---|---|---|
| `pX-dev` 研发 | read | **write** | **write** | read | 本人读写 |
| `pX-pm` 产品 | read | **write** | read | **write** | 本人读写 |
| `pX-eng` 工程（FDE） | read | — | **write** | — | 本人读写 |
| `pX-sales` 销售 | read | — | — | **read** | 本人读写 |
| 未加入任何组的用户 | 不可见 | 不可见 | 不可见 | 不可见 | 本人读写 |
| ADMIN / ROOT | manage（隐含） | manage | manage | manage | 他人记忆不可读 |

**个人记忆空间**（`viking://user/{本人}/memories`）：任何成员不可读他人；共享必须走"发布到项目空间"流程（3.4）。

### 2.9 权限验证（配置完成即测）

用两个测试账号做正反向验证（示例：`zhangsan`=p1-dev+p5-dev，`qianqi`=p1-sales+p3-sales）：

```bash
# —— 用 zhangsan 的 User Key ——
ov health -o json    # 确认 account=team, user=zhangsan

# ✅ 正向：P1 是本人有权限项目
ov ls viking://resources/projects/p1/team            # 可列出
ov acl get viking://resources/projects/p1/team       # 可管理性检查通过

# ✅ 正向：P5（兼任项目）同样可见
ov ls viking://resources/projects/p5/team

# ❌ 反向：P2 未授权，应报 NOT_FOUND / PERMISSION_DENIED（不可见即"不存在"）
ov ls viking://resources/projects/p2/team

# ❌ 反向：读取他人个人记忆应被拒绝
ov ls "viking://user/lisi/memories"

# —— 用 qianqi 的 User Key ——
ov ls viking://resources/projects/p1/public          # ✅ 可列出（销售只读公开文档）
ov write viking://resources/projects/p1/public/x.md --content "t"   # ❌ 应被拒绝（只读）
ov ls viking://resources/projects/p1/team            # ❌ 应不可见
ov ls viking://resources/projects/p3/tech            # ❌ 应不可见
```

> 预期行为说明：`restricted` 模式下，未授权主体对目录的访问返回"不可见/不存在"类错误而非"权限不足"，这是刻意的防探测设计。测试脚本断言"非 200 且不含内容"即可。

### 2.10 权限日常运维

| 场景 | 操作 | 命令/接口 |
|---|---|---|
| 新成员入职 | 注册账号 → 加入对应项目组 → 分发密钥 → 按所用客户端安装 OpenViking 插件 | `register-user` + `add-group-member` |
| 转岗/退出某项目 | 从对应组移除（保留其他项目关系） | `ov --sudo admin remove-group-member team p1-dev zhangsan` |
| 离职 | 移除全部组关系并停用账号（数据保留策略按公司规定） | `remove-group-member`（逐个组）+ Admin API 账号处置 |
| 密钥泄露 | 立即重置该用户密钥，旧钥匙作废 | Admin API 密钥重置（`docs/en/api/08-admin.md`） |
| 项目结项 | 归档或收紧项目空间 ACL（如仅保留 ADMIN manage） | `ov acl set <uri> --acl-mode restricted` + 回收条目 |
| 季度审计 | 核对组成员与花名册一致性；抽查 ACL 与矩阵一致 | `list-group-members` + `ov acl get` |
---

## 3. 记忆同步机制配置

同步链路总览：

```text
【推送 Push】客户端对话 ──对话结束事件捕获（Trae=Stop）──▶ 服务端 session（个人命名空间）
              ──commit（阈值/空闲/手动）──▶ 异步抽取 ──▶ 个人长期记忆（静态加密落盘）
   任务产出/共享文档 ──显式发布（SOP，3.4.3）──▶ viking://resources/projects/pX/...（按 ACL 共享）

【拉取 Pull】打开项目仓库 ──SessionStart──▶ 自动召回（个人记忆 + ACL 可见的共享记忆）
             每次提问 ──UserPromptSubmit──▶ 增量召回，结果经 ACL 检索过滤
```

### 3.1 服务端同步参数（管理员，一次性）

编辑服务端 `~/.openviking/ov.conf`，开启会话自动提交与记忆抽取，修改后重启服务：

```json
{
  "memory": {
    "extraction_enabled": true,
    "session_auto_commit": {
      "enabled": true,
      "idle_backend": "local",
      "check_interval_seconds": 600,
      "scan_rate_limit_files_per_second": 2.0
    }
  }
}
```

| 键 | 默认 | 本方案取值 | 说明 |
|---|---|---|---|
| `memory.extraction_enabled` | `true` | `true` | 提交时执行长期记忆抽取（preferences / entities / events 等类别） |
| `memory.session_auto_commit.enabled` | **`false`** | **`true`（关键）** | Trae/Cursor 等多类客户端缺少可用 SessionEnd（见 1.1）；开启后服务端空闲调度器兜底提交会话，否则对话只进 session 不产生记忆 |
| `idle_backend` | `local` | `local` | 单机 Docker 用本地扫描；多实例部署改 `redis` 并配置过期策略 |
| `check_interval_seconds` | `600` | `600` | 空闲扫描最小间隔 |

**会话级提交策略**（自动提交策略字段，可按会话覆盖）：

| 字段 | 默认 | 说明 |
|---|---|---|
| `pending_token_threshold` | `150000` | 会话累积待提交 token 达阈值即提交 |
| `message_count_threshold` | `100` | 消息数达阈值即提交 |
| `idle_timeout_seconds` | `86400` | 空闲超时提交（需服务端 `session_auto_commit.enabled=true`；范围 300–604800，`0` 关闭） |
| `keep_recent_count` | `0` | 提交后保留为上下文的近期消息数 |
| `min_commit_interval_seconds` | `0` | 两次提交最小间隔 |

**客户端提交参数**（可选调优，经环境变量设置于成员本机，见 `docs/en/configuration/02-client.md`）：

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `OPENVIKING_COMMIT_TOKEN_THRESHOLD` | `100000` | 达到该待提交量即触发服务端提交 |
| `OPENVIKING_COMMIT_IDLE_SECONDS` | `1800` | 空闲该秒数后提交（`0` 关闭；最小按 300 计；依赖服务端开关） |
| `OPENVIKING_AUTO_COMMIT_ON_COMPACT` | `true` | 宿主上下文压缩前提交（注意：Trae 无压缩前提交事件，仅压缩后事件） |

> 团队建议：保持默认即可。若希望"下班前记忆必然落库"，把 `OPENVIKING_COMMIT_IDLE_SECONDS` 设为 `1800`（默认）并通过组策略下发。

### 3.2 客户端安装与连接（每位成员，一次性；以 Trae 为例）

> 本节以 Trae 为例。使用 Cursor / Qoder / CodeBuddy / Codex / Claude Code 的成员：安装方式按 1.1 客户端差异表对应的官方文档执行；连接配置（`~/.openviking/ovcli.conf`）、仓库工作区配置（3.3）与全部服务端行为对六类客户端完全通用。

**前置条件**：官方安装器支持 macOS、Linux 和 Windows（原生 PowerShell），要求 Node 22+。Windows 安装器（`install.ps1`）内置了 **国内版 IDE CLI 别名自动处理**：安装时会扫描注册表定位 CodeBuddy CN 安装路径，修复其 `buddycn.cmd` 脚本的路径引号问题并创建 `codebuddy.cmd` 别名注入 PATH；同时为 Qoder CN 的 `qoderclicn.exe` 创建 `qodercli.cmd` 别名。这一过程无需成员手动干预（详见 1.3 第 10 条三层防御架构说明）。若成员机器上检测不到 Node 22+，安装器会自动下载并安装私有 Node 到 `%LOCALAPPDATA%\OpenViking\node` 并加入 PATH。

**第 1 步：安装 OpenViking for Trae**

macOS / Linux：
```bash
curl -fsSL https://openviking.ai/install | bash
```

Windows（PowerShell，直接执行即可，`install.ps1` 会自动处理国内版 IDE CLI 别名与 PATH 注入）：
```powershell
irm https://openviking.ai/install.ps1 | iex
```

交互中选择：

1. Harness：**TRAE**（国内版选 **TRAE CN**，会话前缀分别为 `tr-` / `trcn-`）；
2. 服务类型：选择 **Self-hosted / local**（服务端与本机同机，默认 `http://127.0.0.1:1933`）或 **Custom URL**（服务端在局域网其他主机，填 `http://<服务器内网IP>:1933`）；
3. API Key：粘贴**本人的 User Key**（2.4 分发，切勿使用他人或管理员密钥）。

安装完成后**重启 Trae**。插件会写入：

- `~/.openviking/ovcli.conf` —— 服务地址与个人密钥（连接配置）；
- `~/.trae/skills/` —— OpenViking 技能；
- 日志：`~/.openviking/logs/trae-hooks.log`（排查用，调试可设 `OPENVIKING_DEBUG=1`）。

**第 2 步：验证连接**

```bash
ov health -o json     # 期望：account=team，user=本人 ID
ov ls "viking://user/$USER/memories" 2>/dev/null || ov ls viking://~/memories
```

在 Trae 对话中提问一个只有服务端记忆才能回答的问题（管理员预置一条测试记忆后），确认自动召回生效。

**第 3 步（管理员）：统一分发连接模板**。内网服务器地址固定时，可把如下 `ovcli.conf` 模板与 User Key 分发流程写入入职 SOP：

```json
{
  "url": "http://192.168.1.100:1933",
  "api_key": "<本人 User Key>",
  "timeout": 60
}
```

> 注意：`ovcli.conf` 属个人凭证文件，禁止入库、禁止共享盘存放。多环境（如测试服）用 `ov config switch <name>` 切换已保存连接。

### 3.3 项目工作区映射（每个项目仓库，一次性）

让"打开哪个仓库 = 使用哪个项目上下文"随代码走，而不是依赖个人配置。在每个项目仓库根目录提交：

```json
// <repo-root>/.openviking/config.json（提交入库，团队共享）
{
  "version": 1,
  "peer": { "id": "project-p1" }
}
```

- `peer.id` 显式固定工作区身份（推荐）：记忆写入 `viking://user/<本人>/peers/project-p1/memories`，同一项目多个仓库/目录可指向同一 peer，实现**有意的记忆合并**；
- 也可用 `"peer": { "source": "git" }` 按 `origin` 地址自动派生（fork/迁移会变身份，跨仓库聚合需 `peer.id` 固定，故本方案统一用显式 `id`）；
- 个人私有覆盖写 `.openviking/config.local.json`（不提交）；
- 配置层级优先级：环境变量 > 本机 registry > `config.local.json` > `config.json` > `ovcli.conf plugin.*` > 默认值；
- **该配置只对各客户端的记忆插件（共享流）生效，`ov` CLI 不读取**（1.3 第 7 条）。CLI 手动操作时请显式带 `--uri` 限定项目范围。

每个项目的 `peer.id` 对照表（建议写入各项目 README）：

| 项目 | 仓库 | peer.id | 项目空间 |
|---|---|---|---|
| P1 | repo-p1 | `project-p1` | `viking://resources/projects/p1` |
| P2 | repo-p2 | `project-p2` | `viking://resources/projects/p2` |
| P3 | repo-p3 | `project-p3` | `viking://resources/projects/p3` |
| P4 | repo-p4 | `project-p4` | `viking://resources/projects/p4` |
| P5 | repo-p5 | `project-p5` | `viking://resources/projects/p5` |
### 3.4 推送：任务完成后的自动同步

#### 3.4.1 自动部分（无需人工）

记忆插件在每轮对话结束自动捕获**用户提问与助手最终回复**，写入服务端本人会话（Trae 为 Stop 事件、会话前缀 `tr-`/`trcn-`；其他客户端按各自捕获事件与会话前缀，见 1.1 客户端差异表）；达到提交条件（token 阈值 / 空闲超时 / 上下文压缩）后自动 commit，异步抽取为本人长期记忆（preferences / entities / events 等类别），并以账号密钥加密落库。工作上下文按仓库归入本人 peer 空间（3.3），实现"代码上下文记忆随项目归属"。

> 边界重申：自动同步的是**会话记忆**，不是源码文件（1.3 第 4 条）。

#### 3.4.2 同步状态自查（成员）

```bash
ov session list                      # 找到当前会话（tr-…）
ov session get <session_id>          # 查看提交状态与抽取结果摘要
ov task status <task_id>             # commit 为异步任务，可跟踪抽取进度
```

抽取完成后，会话归档目录中生成 `memory_diff.json`，可用 `ov read "<archive_uri>/memory_diff.json"` 核对本轮新增了哪些记忆。

#### 3.4.3 共享部分：任务产出发布到项目空间（SOP）

"把任务产出同步至项目私有存储节点"= 将值得团队共享的产物**发布**到项目空间对应子目录并打标签。发布是写操作，权限由 2.6 的 ACL 保证（研发/产品可写 `team/`，产品可写 `public/`，工程可写 `tech/`）。

**标准发布流程**（任务收尾时执行，可由 Agent 按仓库 AGENTS.md 指令半自动完成）：

```bash
# 1. 写入/上传产物（--wait 等待处理完成）
ov add-resource ./docs/release-note-p1.md \
   --to viking://resources/projects/p1/public/release-note-p1.md --wait

# 或发布纯文本记忆（如一条技术决策）
ov write "viking://resources/projects/p1/tech/decision-cache-layer.md" \
   --content "决策：缓存层采用 Redis Cluster，原因…" --tags "project=p1,type=decision,role=dev"

# 2. 补打/修正检索标签（对已存在内容）
ov attrs set-tags "viking://resources/projects/p1/public/release-note-p1.md" \
   --tags "project=p1,type=release,role=dev"

# 3. 更新已有共享文档：服务端复制覆盖（副本不会自动跟随源文件）
ov cp ./docs/release-note-p1.md \
   viking://resources/projects/p1/public/release-note-p1.md --wait
```

**仓库级自动化建议**：在每个项目仓库的 `AGENTS.md`（或 Trae 规则）中加入如下指令，让 Agent 在任务收尾时主动提示/执行发布：

```markdown
## OpenViking 记忆规范
- 任务产出中值得团队复用的结论（决策、方案、踩坑、发布说明），在任务收尾时
  发布到 viking://resources/projects/<本项目>/ 下对应子目录：
  团队纪要→team/，核心技术决策→tech/，对外文档→public/。
- 发布必须携带标签：project=<pX>、type=<decision|release|minutes|doc|lesson>、role=<本人角色>。
- 发布前自查：不含密钥/客户隐私/未公开财务数据；敏感内容只保留在个人记忆。
- 检索本项目记忆时限定范围：ov ls viking://resources/projects/<pX> --tags "project=<pX>"。
```

#### 3.4.4 加密说明

- 上述所有写入（会话记忆、抽取结果、发布的共享记忆）在服务端均以**账号级信封加密**存储（2.2）；
- 客户端到服务端建议限定内网访问；跨网段场景叠加 TLS 反代；
- 备份：定期备份数据目录 + 加密密钥文件（分处两地保存），密钥恢复演练纳入季度审计。

### 3.5 拉取：打开项目时的自动获取

**自动召回时机**（记忆插件共享流，无需配置）：

| 事件 | 行为 |
|---|---|
| SessionStart | 会话启动时召回与当前工作区相关的记忆 |
| UserPromptSubmit | 每次提问前按问题语义召回，注入上下文 |
| PostCompact | 上下文压缩后恢复关键记忆 |

**召回范围与可见性**：

1. 本人个人记忆（`viking://user/<本人>/memories` 及当前仓库 peer 空间）——始终可见；
2. 账号共享资源（`viking://resources/...`）——**经 ACL 检索过滤**：只返回本人所属组有权限的目录内容；未授权项目（如 P2 对非成员）在列表、`find`、`search` 结果中**完全不出现**；
3. 他人个人记忆——任何情况下不可见（用户边界）。

**项目内精准检索约定**（写进仓库 AGENTS.md，Agent 与成员共同遵守）：

```bash
# 按项目 + 类型过滤（标签为 AND 语义）
ov ls viking://resources/projects/p1 --tags "project=p1"
ov ls viking://resources/projects/p1/tech --tags "type=decision"

# 语义检索限定项目空间
ov find "缓存层为什么选 Redis Cluster" --uri "viking://resources/projects/p1"

# 全文检索
ov grep "灰度发布" --uri "viking://resources/projects/p1"
```

> 会话事件标签：如需让自动抽取的"事件记忆"自带项目归属，可在会话上设置
> `ov session config set <session_id> --event-tags project=p1,role=dev`（或由仓库 AGENTS.md 指示 Agent 设置）。

### 3.6 一致性与冲突处理规范

| 问题 | 机制/规范 |
|---|---|
| 会不会漏同步 | 会话提交是异步任务；用 `ov session get` / `ov task status` 核对 `memories_extracted`。Stop 捕获仅含"提问+最终回复"，中间过程不入记忆——重要结论必须显式发布（3.4.3） |
| 会不会冲突 | 共享空间按 URI 覆盖写（`ov cp` / `ov write`），后写覆盖前写；**副本不自动同步**，源文件更新后必须重新发布。规范：共享文档单一作者负责制，他人修改先协商 |
| 重复内容 | 抽取按记忆库去重合并；发布前用 `ov find --uri <项目空间>` 查重，优先更新既有文档而非新建 |
| 权限变更生效延迟 | ACL/组成员变更最长约 30 秒完成索引；变更后立即访问可能仍按旧权限，属预期行为 |
| 误发布敏感内容 | 发布 SOP 自查项（3.4.3）+ 管理员定期抽查；发现后立即 `ov rm` 删除并轮换其中包含的凭证 |
---

## 4. 落地使用流程规范

### 4.1 分角色操作指引

#### 研发（Dev）——项目记忆的主力生产者

| 阶段 | 标准动作 |
|---|---|
| 每日开工 | 在 Trae 打开本项目仓库 → 等待自动召回注入项目记忆；需要更多上下文时：`ov find "<问题>" --uri viking://resources/projects/p1` |
| 开发中 | 让 Agent 遵循仓库 AGENTS.md 的记忆规范；查团队决策：`ov ls viking://resources/projects/p1/team --tags "project=p1"` |
| 任务收尾 | ① 确认会话已提交（`ov session list` 状态正常）；② 将值得共享的产出发布到 `team/` 或 `tech/`（3.4.3 命令），带标签 `project=p1,type=…,role=dev` |
| 每周 | 清理个人空间中已过期的临时记忆；检查自己发布文档是否需要更新 |

**禁止**：把密钥/客户数据写入共享空间；向无 write 权限的目录发布（会被 ACL 拒绝，属预期）。

#### 工程（Eng，FDE 前置部署工程师）——实施落地者、核心技术记忆的守门人

> 工程角色（FDE）负责将研发做好的软件产品在**具体客户现场实施部署**，`tech/` 是该角色的主记忆空间：实施方案、部署配置、客户现场环境差异与踩坑经验均沉淀于此，供跨项目复用到下一个客户实施。

| 阶段 | 标准动作 |
|---|---|
| 日常 | 打开项目仓库自动召回；实施/部署上下文检索：`ov find "<部署问题>" --uri viking://resources/projects/p1/tech` |
| 客户实施 | 实施方案与部署配置沉淀到 `tech/`：`ov write "viking://resources/projects/p1/tech/deploy-<客户>-<主题>.md" --content "…" --tags "project=p1,type=deploy,role=eng,topic=<客户>"` |
| 变更架构/核心模块 | 必须沉淀决策记录到 `tech/`：`ov write "viking://resources/projects/p1/tech/decision-<主题>.md" --content "…" --tags "project=p1,type=decision,role=eng"` |
| 故障处理 | 踩坑与根因写入 `tech/`（`type=lesson`），供研发与实施成员检索 |
| 发布前 | 核对 `tech/` 中风险台账与部署清单类文档是否需更新 |

**注意**：工程角色默认对 `team/`、`public/` 无权限（2.6 基线）；如需查阅团队纪要，向管理员申请 `team read` 扩展授权，勿自行绕过。

#### 产品（PM）——需求与公开文档的写作者

| 阶段 | 标准动作 |
|---|---|
| 需求阶段 | 检索项目记忆了解历史决策：`ov find "<需求相关>" --uri viking://resources/projects/p1`（可读 `tech/`  abstract 级信息） |
| 评审后 | 将评审结论、需求变更记录写入 `team/`（`type=minutes`） |
| 对外材料 | 产品文档/交付说明发布到 `public/`（`type=doc`），发布前完成敏感信息自查 |
| 销售支持 | 告知销售可用范围：仅 `public/`；不要向销售转发 `team/`、`tech/` 内容（其无权限，转发即泄露） |

#### 销售（Sales）——公开文档的只读消费者

| 阶段 | 标准动作 |
|---|---|
| 查资料 | 只读检索公开文档：`ov ls viking://resources/projects/p1/public --tags "project=p1"`；`ov read "viking://resources/projects/p1/public/<file>.md"`；或在 Trae 中通过 MCP `search`（结果天然只含其有权限内容） |
| 客户沟通 | 引用 `public/` 内容；**不承诺**提供 `team/`、`tech/` 信息 |
| 反馈 | 对公开文档的修改诉求反馈给对应产品负责人，由 PM 更新（销售无写权限，属预期设计） |
| 个人笔记 | 客户沟通心得记入**个人记忆**（Trae 自动捕获），不进入共享空间 |

### 4.2 跨项目兼任规范

#### 权限校验逻辑（两层防线）

```text
第 1 层（服务端硬边界，OpenViking 强制）
  每次请求携带本人 User Key → 服务端解析其所属组（group_ids）
  → 对 viking://resources/... 的每次访问/检索结果做 ACL 过滤
  → 非授权项目：目录不可见、内容不返回、写入被拒绝（PERMISSION_DENIED / NOT_FOUND）
  ⇒ 无论当事人主观上"想访问哪个项目"，越权访问在协议层不可能

第 2 层（客户端软边界，防"串味"与误写）
  打开哪个仓库 → 仓库 .openviking/config.json 决定当前工作区/peer
  → 自动召回、事件标签、发布指令均围绕当前项目
  ⇒ 防止把 P2 的上下文混入 P1 的会话记忆、防止误发布到错误项目空间
```

> 诚实说明：单一 User Key 意味着"有权限的项目都可访问"（这是兼任的设计目的）。"仅当前激活项目"由第 2 层规范保障；若某成员需要**服务端强制**的项目级隔离（例如外包人员），为其按项目拆分子身份（`zhangsan-p1`、`zhangsan-p2` 各一组密钥），代价是记忆按身份分裂、需人工归并——默认不采用。

#### 项目切换标准动作

1. 在 Trae 中打开目标项目仓库（新工作区）；
2. SessionStart 自动召回即切换到该项目上下文（当前项目记忆 + 本人跨项目通用记忆）；
3. 切换后首轮对话如召回不明显，显式限定：`ov find "<主题>" --uri viking://resources/projects/pX`；
4. **收尾自查**：确认刚才会话的产出/发布都落在 `pX` 命名空间（标签 `project=pX`）。

> 时延预期：召回在每次提问时实时发生（内网通常亚秒级）；"无延迟切换"指打开仓库后首个提问即获得新项目上下文，不存在需要手动同步的缓存。权限**变更**（入组/退组）则有最长约 30 秒的索引延迟（1.3 第 5 条）。

#### 兼任成员红线

- 同一会话不混用两个项目的资料（先关 A 项目会话，再开 B 项目仓库）；
- 发布必带 `project=` 标签，且与当前仓库项目一致；
- 利用兼任身份做跨项目信息搬运时，先确认目标项目对自己有相应 ACL 权限。

### 4.3 记忆分类与标签规范

#### 目录分类（共享空间，强制）

| 路径 | 放什么 | 不放什么 |
|---|---|---|
| `projects/pX/team/` | 任务产出、会议纪要、需求变更、项目决策、进度结论 | 密钥、客户隐私、未公开财务 |
| `projects/pX/tech/` | 架构设计、核心模块技术决策、技术风险台账、踩坑根因 | 业务话术、商务条款 |
| `projects/pX/public/` | 产品文档、接口文档（可对外）、交付材料、发布说明 | 内部未公开决策、内部链接/截图 |
| `user/<本人>/memories`（个人） | 个人工作记忆、草稿、待办公文、跨项目通用偏好 | ——（个人空间自担合规责任） |

命名规范：文件用小写连字符，`<类型>-<主题>[-<日期>].md`，如 `decision-cache-layer.md`、`deploy-acme-network.md`、`minutes-20261211-review.md`。

#### 标签词表（`k=v`，全小写）

| 键 | 取值 | 说明 |
|---|---|---|
| `project` | `p1`…`p5`（对应 miniworkbuddy / speech-to-speech / QuantDinger / ai-dev-sop / robot-logistics，见 2.5） | **必打**；检索过滤与归属核对的第一标签 |
| `type` | `decision` / `minutes` / `release` / `doc` / `lesson` / `api` / `deploy` | 内容类型（`deploy` 为实施/部署文档，工程 FDE 主用） |
| `role` | `dev` / `eng` / `pm` / `sales` | 作者角色（发布时打） |
| `topic` | 自选小写词，如 `cache`、`auth`、`pricing` | 主题检索（可选） |
| `memory_type` | 系统自动 | 抽取记忆自动携带（`preferences`/`entities`/`events` 等），勿手动设置 |

#### 打标与检索操作

```bash
# 写入时打标
ov write "<uri>" --content "…" --tags "project=p1,type=decision,role=eng"
# 追加/替换标签（tag-mode: replace | append | clear）
ov attrs set-tags "<uri>" --tags "topic=cache" 
# 批量打标
ov attrs batch-set-tags '[{"uri":"…","tags":["project=p1","type=doc"]}]'
# 读取标签核对
ov attrs get "<uri>"
# 按标签过滤检索（AND 语义：全部命中才返回）
ov ls viking://resources/projects/p1 --tags "project=p1,type=decision"
```

> 标签是检索过滤与排序加分项：打了规范标签的记忆更容易被同项目成员"精准检索"，这是本规范的核心收益。

### 4.4 管理员日常操作手册

| 周期 | 操作 | 命令/依据 |
|---|---|---|
| 每周 | 抽查新发布内容的标签合规率（`project=` 缺失率） | `ov ls <项目空间> --tags "project=pX"` 对比全量 |
| 每月 | 组成员与花名册一致性核对；离职/转岗人员权限闭环 | `ov --sudo admin list-group-members team <group>` |
| 每月 | 服务端健康与备份核验（数据目录 + 加密密钥异地备份） | `ov health -o json`；备份记录 |
| 每季度 | ACL 审计：`ov acl get` 抽核矩阵一致性；密钥轮换（离职高发期必做） | 2.8 矩阵；Admin API |
| 每季度 | 加密密钥恢复演练 | 2.2 |
| 按需 | 新项目立项：重复 2.5–2.7 流程（空间、组、授权、成员、仓库 config.json） | 本章 |
## 5. 验收与验证标准

> 验收在试点项目（建议 P1）全量执行，通过后推广至 P2–P5。所有用例需留存输出截图/日志作为验收证据。

### 5.1 权限隔离验收（无越权访问）

测试账号约定：`zhangsan`（P1-dev + P5-dev）、`qianqi`（P1-sales + P3-sales）、`lisi`（P1-pm + P2-dev）、`wangwu`（P1-dev + P2-eng）。

| # | 用例 | 操作（以对应成员身份） | 预期结果 |
|---|---|---|---|
| A1 | 授权项目可读可写 | zhangsan：`ov write viking://resources/projects/p1/team/t.md --content "t"` | 成功 |
| A2 | 授权项目目录可见 | qianqi：`ov ls viking://resources/projects/p1/public` | 列出内容 |
| A3 | 销售只读拦截 | qianqi：对 `public/` 执行 `ov write` | `PERMISSION_DENIED` |
| A4 | 未授权项目不可见 | zhangsan：`ov ls viking://resources/projects/p2`（P2 非其项目） | 不可见/拒绝，且不泄露目录存在性 |
| A5 | 销售不可见内部记忆 | qianqi：`ov ls viking://resources/projects/p1/team`、`.../tech` | 均不可见 |
| A6 | 工程默认只见 tech | wangwu：`.../tech` 可写；`.../team`、`.../public` | tech 成功；其余不可见 |
| A7 | 产品权限 | lisi：`p1/team` 可写、`p1/tech` 只读、`p1/public` 可写、`p2/dev` 相关组权限按绑定生效 | 与 2.8 矩阵一致 |
| A8 | 个人记忆隔离 | zhangsan：`ov ls viking://user/lisi/memories` | 拒绝 |
| A9 | 检索层过滤 | zhangsan 在 Trae 中询问 P2 专属内容（其无 P2 权限） | 召回结果不含 P2 共享记忆 |
| A10 | 兼任切换有效 | zhangsan：对 `p5/team` 写入 | 成功（多组绑定生效） |
| A11 | 退组即时收权 | 将 zhangsan 移出 `p5-dev`，等待索引（≤30s）后重试 A10 对 p5 的写入 | 拒绝 |
| A12 | 非成员完全不可见 | 新测试账号（不入任何组）访问任一项目空间 | 全部不可见 |

### 5.2 同步完整性验收（无遗漏、无冲突）

| # | 用例 | 操作 | 预期结果 |
|---|---|---|---|
| B1 | 会话自动捕获 | 成员在 Trae 完成一轮含结论的对话，等待 Stop 后 `ov session list` | 出现 `tr-`/`trcn-` 会话且含本轮消息 |
| B2 | 自动提交生效 | 保持会话空闲超过 `commitIdleSeconds`（或达到 token 阈值） | 会话状态变为已提交；`ov session get` 显示抽取结果 |
| B3 | 记忆可召回 | 新会话中提问上一轮结论 | 自动召回命中，或 `ov find` 可查到 |
| B4 | 空闲兜底提交 | 服务端 `memory.session_auto_commit` 开启后，长期挂起会话 | 被空闲调度器提交（Trae 无 SessionEnd 场景的关键用例） |
| B5 | 发布落地 | 按 3.4.3 发布一份文档到 `p1/public/` | `ov ls --tags "project=p1"` 可见；内容可 `ov read` |
| B6 | 发布无遗漏 | 收尾 SOP 执行后核对：任务产出中"值得共享"项均已发布或明确标记为个人内容 | 抽查 3 个任务，共享项发布率 100% |
| B7 | 更新不漂移 | 修改源文件后重新 `ov cp` 发布 | 共享空间内容与源一致；未重新发布时保持旧版（副本不自动同步，属预期，SOP 已覆盖） |
| B8 | 加密落盘 | 在服务端存储目录直接查看对象文件 | 为密文（信封加密生效）；`ov read` 正常解密 |
| B9 | 抽取任务可追踪 | commit 后记录 `task_id`，`ov task status` 查询 | 任务完成，`memories_extracted` 各类别计数合理 |

### 5.3 项目切换验收（上下文自动切换）

| # | 用例 | 操作 | 预期结果 |
|---|---|---|---|
| C1 | 打开即召回 | zhangsan 先后打开 P1、P5 仓库，各自新会话提问项目专属问题 | 分别召回对应项目记忆，无串项目 |
| C2 | 捕获归属正确 | 在 P5 仓库对话后检查会话/记忆 | 记忆归于 `peers/project-p5` 或带 `project=p5` 标签，不落入 P1 |
| C3 | 切换时延 | 记录"打开仓库→首个提问获得正确上下文"耗时 | 内网环境亚秒级感知（无需手动同步步骤） |
| C4 | 兼任红线可执行 | 按 4.2 红线流程跨项目切换 | 无跨项目内容混入共享空间（抽查标签） |

### 5.4 总验收清单

- [ ] 2.1–2.10 配置全部完成，ACL 与加密已启用并验证
- [ ] 20 名成员账号、密钥分发、OpenViking 插件安装率 100%（按各自客户端）
- [ ] Windows 成员安装器（`install.ps1`）自动别名处理验证通过：CodeBuddy CN → `codebuddy.cmd` 可在 PATH 中找到；Qoder CN → `qodercli.cmd` 可在 PATH 中找到（详见 1.3 第 10 条三层防御）
- [ ] 5 个项目空间、20 个角色组、ACL 矩阵与 2.8 完全一致
- [ ] 5.1 权限用例 12/12 通过（含退组收权、检索过滤）
- [ ] 5.2 同步用例 9/9 通过（含空闲兜底提交、加密落盘）
- [ ] 5.3 切换用例 4/4 通过
- [ ] 各项目仓库已提交 `.openviking/config.json` 与 AGENTS.md 记忆规范
- [ ] 分角色操作指引已培训签收；发布 SOP 已纳入任务收尾流程
- [ ] 4.4 管理员运维手册已移交，首次季度审计排期完成

---

## 6. 附录

### 附录 A：命令速查表

| 场景 | 命令 |
|---|---|
| 服务健康 | `ov health -o json` |
| 创建账号/用户/组 | `ov --sudo admin create-account team --admin X` / `ov admin register-user team U --role user` / `ov --sudo admin create-group team G` |
| 组成员 | `ov --sudo admin add-group-member team G U` / `remove-group-member` / `list-group-members` |
| 建目录 | `ov mkdir <uri> [--acl '{"acl_mode":"restricted","entries":[…]}']` |
| 授权 | `ov acl grant <uri> --principal group:G --level read\|write\|manage` |
| 收权/查看/改模式 | `ov acl revoke <uri> --principal group:G` / `ov acl get <uri>` / `ov acl set <uri> --acl-mode restricted` |
| 加密初始化 | `ov system crypto init-key --output-file <key-file>` |
| 浏览/读取 | `ov ls <uri> [--tags "k=v"]` / `ov read <uri>` / `ov tree <uri>` |
| 检索 | `ov find "<q>" --uri <scope>` / `ov grep "<s>" --uri <scope>` |
| 写入/上传 | `ov write <uri> --content "…" --tags "…" [--tag-mode replace]` / `ov add-resource <file> --to <uri> --wait` / `ov cp <src> <dst-uri> --wait` |
| 标签 | `ov attrs set-tags <uri> --tags "k=v"` / `ov attrs batch-set-tags '[…]'` / `ov attrs get <uri>` |
| 会话 | `ov session list` / `ov session new` / `ov session commit <id>` / `ov session get <id>` / `ov session config set <id> --event-tags "k=v"` |
| 任务 | `ov task status <task_id>` |
| 连接管理 | `ov config` / `ov config list` / `ov config switch <name>` |

### 附录 B：配置文件示例汇总

**B1 服务端 `ov.conf`（关键片段）**

```json
{
  "root_api_key": "<强随机值，仅服务端与运维机持有>",
  "encryption": {
    "enabled": true,
    "provider": "local",
    "local": { "key_file": "/绝对路径/openviking-account-keys/team.key" }
  },
  "memory": {
    "session_auto_commit": {
      "enabled": true,
      "idle_backend": "local",
      "check_interval_seconds": 600,
      "scan_rate_limit_files_per_second": 2.0
    }
  }
}
```

**B2 成员机 `~/.openviking/ovcli.conf`**

```json
{ "url": "http://192.168.1.100:1933", "api_key": "<本人 User Key>", "timeout": 60 }
```

**B3 项目仓库 `.openviking/config.json`（提交入库）**

```json
{ "version": 1, "peer": { "id": "project-p1" } }
```

**B4 项目空间 ACL 一次性初始化脚本（以 P1 为例，P2–P5 同理）**

```bash
p=p1; base="viking://resources/projects/$p"
ov mkdir "$base"      --acl '{"acl_mode":"restricted","entries":[]}'
ov mkdir "$base/team"; ov mkdir "$base/tech"; ov mkdir "$base/public"
for r in dev pm eng sales; do ov acl grant "$base" --principal "group:${p}-${r}" --level read; done
ov acl grant "$base/team"   --principal "group:${p}-dev" --level write
ov acl grant "$base/team"   --principal "group:${p}-pm"  --level write
ov acl grant "$base/tech"   --principal "group:${p}-dev" --level write
ov acl grant "$base/tech"   --principal "group:${p}-pm"  --level read
ov acl grant "$base/tech"   --principal "group:${p}-eng" --level write
ov acl grant "$base/public" --principal "group:${p}-pm"    --level write
ov acl grant "$base/public" --principal "group:${p}-dev"   --level read
ov acl grant "$base/public" --principal "group:${p}-sales" --level read
```

### 附录 C：FAQ / 故障排查

| 现象 | 排查方向 |
|---|---|
| Trae 无自动召回/捕获 | 看 `~/.openviking/logs/trae-hooks.log`；`OPENVIKING_DEBUG=1` 复现；确认安装时选了正确 harness（TRAE / TRAE CN）且重启过 Trae |
| MCP 连接失败 | 检查 `~/.openviking/ovcli.conf` 的 url/api_key；`ov health` 验证服务端；重启 Trae |
| 对话后查不到记忆 | 会话未提交：`ov session list` 看状态；确认服务端 `session_auto_commit.enabled=true` 或等待 token/空闲阈值触发 |
| 成员看不到项目目录 | 依次核对：是否入组（`list-group-members`）→ 组 ACL（`ov acl get`）→ 是否刚变更（≤30s 索引延迟）→ 客户端密钥是否本人 |
| 写入被拒 `PERMISSION_DENIED` | 角色无对应级别权限（如销售写 `public/`）；属预期，走授权流程而非绕过 |
| 召回串项目 | 检查仓库 `.openviking/config.json` 的 `peer.id` 是否正确；遵守 4.2 红线（一会话一项目） |
| 加密报错/数据无法读取 | 确认密钥文件存在且未轮换丢失；密钥备份恢复流程（2.2） |
| Windows 成员安装或插件不生效 | 用 PowerShell 执行 `irm https://openviking.ai/install.ps1 \| iex`（不要用旧的 `curl \| bash`）；安装器会自动安装 Node 22+ 到 `%LOCALAPPDATA%\OpenViking\node` 并加入 PATH；安装完成后重启客户端 |
| CodeBuddy CN 插件找不到 CLI 命令 | 安装器应已在 CodeBuddy CN 的安装目录 `bin\` 下创建 `buddycn.cmd`（已修复路径引号）和 `codebuddy.cmd` 别名，并注入用户 PATH。手动验证：检查注册表 `HKLM/HKCU\Software\...Uninstall` 中 CodeBuddy 的 `InstallLocation\bin\buddycn.cmd` 是否存在且能直接运行；若缺失，可手动创建别名 `@echo off` + `call buddycn.cmd %*` 保存为 `codebuddy.cmd` 放在同一目录 |
| Qoder CN 插件找不到 CLI 命令 | 安装器应已在 `~/.qoder-cn/bin/qodercli.cmd` 创建别名指向 `qoderclicn.exe`，并把该目录加入用户 PATH。手动验证：确认 `qoderclicn.exe` 存在于 `~/.qoder-cn/bin/`；若别名缺失，手动创建 `@echo off` + `call qoderclicn.exe %*` 保存为 `qodercli.cmd` |
| 国内版 IDE doctor 报告 CLI not found | doctor 脚本已支持 aliases 轮询（`cli-launch.mjs` 第 209–216 行）。若仍报 not found，用 `where codebuddy` / `where qodercli` 确认别名路径是否已进 PATH；Windows 安装器的 PATH 更新需要重开终端窗口生效 |

### 附录 D：参考文档索引（本仓库 `docs/en/`）

| 主题 | 文档 |
|---|---|
| 客户端接入 | `agent-integrations/13-trae.md`、`12-cursor.md`、`21-qoder.md`、`20-codebuddy.md`、`04-codex.md`、`02-claude-code.md`、`16-capability-reference.md` |
| 国内版 IDE CLI 别名（三层防御实现） | `examples/memory-plugin-shared/install.ps1`（安装层别名创建与脚本修复）、`examples/agent-hook-plugin/lib/cli-launch.mjs`（`resolveCliLaunch()` aliases 轮询）、`examples/agent-hook-plugin/lib/doctor-core.mjs`（`runCommand()` aliases 透传）、`examples/agent-hook-plugin/lib/cli-launch.test.mjs`、`examples/memory-plugin-shared/doctor-core.test.mjs` |
| 多租户与身份模型 | `concepts/01-account-model.md`、`getting-started/18-accounts.md`、`getting-started/19-users.md` |
| ACL 与权限 | `concepts/15-acl.md`、`api/04-acl.md`、`getting-started/22-sharing.md` |
| 加密 | `concepts/10-encryption.md` |
| 会话与记忆 | `api/05-sessions.md`、`api/16-memory.md`、`getting-started/14-memory.md` |
| 检索与标签 | `api/06-retrieval.md`、`api/03-filesystem.md`、`api/12-content.md` |
| 客户端与工作区配置 | `configuration/02-client.md` |
| 管理 API | `api/08-admin.md` |
| 部署与运维 | `docker-compose.yml`（仓库根）、`guides/03-deployment.md`、`guides/21-private-operations.md` |

---

## 7. 项目管理控制面（`project_management`）

> 本章对应 `feat/project-management` 分支交付的项目控制面能力。服务端默认关闭：需在配置中显式设置 `project_management.enabled = true` 后，以下 API、Web 页面与客户端项目能力才会生效。关闭时所有 `/api/v1/projects/*` 路由返回功能不可用，个人记忆与原有召回链路完全不受影响。
>
> **注意配置位置**：`project_management` 必须写在 ov.conf 的 **`server` 节内部**（服务端仅从 `server` 节构建 `ServerConfig`，写在顶层会被静默忽略），且该开关是启动期配置，修改后需重启服务：
>
> ```json
> {
>   "server": {
>     "host": "0.0.0.0",
>     "port": 1933,
>     "project_management": { "enabled": true }
>   }
> }
> ```
>
> 启用后可通过 `GET /api/v1/projects/capabilities` 确认（`enabled: true` 时 Web Studio 管理侧导航才会出现"项目管理"入口）。

### 7.1 项目、角色与默认权限矩阵

- 项目 ID 形如 `p1`、`p2-sales`（小写字母数字加 `-`/`_`，最长 64 字符）；每个项目自动创建 4 个角色组：`{project_id}-dev`、`{project_id}-pm`、`{project_id}-eng`、`{project_id}-sales`，角色归属完全复用 AccountStore Group，不新增成员模型。
- 默认权限矩阵共 12 条授权（root 对根路径 read；`team/`：dev 写、pm 写；`tech/`：dev 写、pm 读、eng 写；`public/`：dev 读、pm 写、sales 读），与第 2 章 ACL 配置一致。
- 非成员访问项目返回"不存在"语义（`NOT_FOUND`），不泄露项目存在性；ADMIN/ROOT 可见全部项目。

### 7.2 模块树与技术目录

- 每个项目支持多层技术模块树（`GET/POST /projects/{id}/modules`、`PATCH .../move`），模块路径映射到 `viking://resources/projects/{project_id}/tech/` 下的子树。
- 保护规则：含直接内容（项目知识、共享知识、会话投影、未终态蒸馏任务）的节点不可被移入为"有直接内容的父节点"（`TARGET_PARENT_HAS_DIRECT_CONTENT`）；移动成环被拒绝（`MODULE_TREE_CYCLE`）；叶子状态随内容自动维护。删除前需通过 `has_module_content` 检查。
- 模块变更需要项目 revision CAS（乐观锁），并发修改返回 `409` 冲突。

### 7.3 会话绑定与项目会话视图

- 会话首次携带 `project_id`/`module_id` 发消息时服务端原子绑定（写入 `SessionMeta`，锁内 compare-and-set）；绑定后不可改绑到其他项目，跨项目再绑定返回 `409 SESSION_BATCH_BINDING_CONFLICT`。
- 批量消息写入前整批预检：一批消息至多允许一个一致的绑定对。
- `GET /projects/{id}/sessions`：ADMIN 可见项目全部会话归属，但只有会话所有者本人可读消息内容（他人会话 `can_read_messages=false`）；普通成员仅见自己的绑定会话。销售角色请求技术模块会话返回 404。
- 客户端（hooks 插件）每条消息重复携带当前项目/模块绑定；未选择项目时不携带字段，保留服务端权威绑定。

### 7.4 项目知识与共享知识

- 项目知识三级目录：`viking://resources/projects/{project_id}/team|tech|public`，读写权限按 7.1 矩阵执行。
- 共享知识条目必须携带 `owner_project_id` + `owner_module_id`；owner 不会因拥有该条目自动获得其他项目的读取权，跨项目可见性只由 ACL grant 决定。
- 蒸馏来源会话必须属于目标项目+模块，否则拒绝（来源一致性校验）。

### 7.5 蒸馏（distill）流水线

- 会话→知识的蒸馏任务持久化存储（FileStore/SQLStore 双实现），任务错误只保留稳定错误码（如 `DISTILL_PUBLISH_FAILED`），详细堆栈仅写服务端日志。
- 版本语义不变：服务侧 `task.version += 1`，存储层仅接受下一版本。
- 已知限制：蒸馏进程重启后不会自动恢复执行中的任务（需人工重触发）；`purge` 的 `delete_knowledge=True` 路径未启用。

### 7.6 工作区清单与 Git 同步

- 客户端清单（manifest）只上传元数据（路径、大小、SHA-256、语言、状态），文件内容永不上传；忽略清单内置排除密钥/凭据类文件（`.env*`、`*.pem`、`id_rsa` 等）。
- 清单 canonical hash 客户端与服务端算法一致（排序 JSON + SHA-256）。
- Git 凭据（token）服务端加密存储（base64 密文），API 响应只回显 `credential_configured`/`credential_ref`，永不回显明文；轮换时先分配新 ref、项目 CAS 成功后再写密文并清理旧密文。
- 已知限制：真实 HTTPS Git 远端拉取与 VikingFS 集成未在测试环境验证；Windows 下 FileStore 为进程内锁，多进程部署需使用 SQL Store。

### 7.7 客户端与 Web Studio

- 客户端项目上下文缓存：键为 server/account/user/project 的 SHA-256，ETag/304 增量刷新；仅在 timeout/network/unavailable/rate_limited 时允许使用过期缓存降级。
- 项目知识自动召回使用独立 token 预算（默认 max_tokens=1200），与个人记忆召回互不挤占；可在 `.openviking/config.json` 的 `project.knowledge` 节调整。
- Web Studio 新增"项目"页面（列表/详情/模块/会话/知识/蒸馏/仓库），入口在文件系统页头部；功能开关探测失败时入口自动隐藏，不影响其他页面。

---

*本方案基于 OpenViking 当前产品能力编写；涉及版本差异处（如自动提交策略字段）以部署版本官方文档为准。落地前建议在试点项目完整跑通第 5 章验收用例。*