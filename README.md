# 邮件智能助手

> 一个由 DeepSeek 驱动、具备长期记忆的邮件 Agent。查询默认只读，标记已读/未读需人工确认。

![Python](https://img.shields.io/badge/Python-3.11%2B-blue?logo=python)
![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-purple)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-red?logo=streamlit)

---

## 目录

- [特性](#特性)
- [快速开始](#快速开始)
- [界面导览](#界面导览)
- [架构](#架构)
- [记忆系统](#记忆系统)
- [配置](#配置)
- [当前功能边界](#当前功能边界)
- [测试](#测试)
- [项目结构](#项目结构)
- [上传与迁移](#上传与迁移)
- [安全设计](#安全设计)
- [路线图](#路线图)

---

## 特性

- **DeepSeek**：模型名固定为 `deepseek-chat`；默认使用官方地址，自定义兼容地址使用 aisuite 的 OpenAI provider
- **人工确认修改**：查看邮件不改变状态；标记已读或未读必须先预览、再确认。无法发送或删除邮件。
- **记忆存储**：对话、摘要、事实、承诺和工具日志存入 SQLite；领域对象和指代栈提供存储接口，当前 Agent 不会自动从每封邮件生成对象
- **上下文外置**：保留最近 6 条消息，更早消息生成本地截断摘要；上下文按字符预算裁剪
- **真实邮箱**：可在页面填写邮箱地址和授权码，自动识别 QQ / 163 / Gmail / Outlook / iCloud 等常见服务器；实际登录取决于提供商的认证策略，支持服务端搜索、UID 定位和 HTML 正文转文本
- **可视化界面**：Streamlit 聊天界面 + 侧边栏记忆面板 + 检索工具
- **可测试**：unittest + 离线自检，不连真实邮箱也能验证核心逻辑

## 快速开始

### 环境要求

- Python 3.11+（当前验证环境：Windows、Python 3.13.9）
- Python 自带的 SQLite 需支持 FTS5
- 一个 DeepSeek API Key

### 安装

在项目目录中运行（Windows PowerShell）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

`requirements.txt` 固定了当前验证过的 5 个直接依赖版本，并非完整的传递依赖锁文件。`openai` 用于 DeepSeek 的兼容客户端；不需要另填 OpenAI 密钥。`sqlite3`、`imaplib`、`email`、`unittest` 来自标准库，无须单独安装。`requests` 由 Streamlit 的依赖关系管理；Notebook 展示所用的 IPython 是可选组件，不影响主程序。

### 配置

首次使用时复制 `.env.example` 为 `.env`，保留已有配置：

```powershell
if (!(Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

填入自己的 DeepSeek 密钥：

```env
DEEPSEEK_API_KEY=sk-xxxxxxxx
BYPASS_PROXY=1
```

真实邮箱可直接在启动后的页面侧边栏连接，无需把授权码写入 `.env`。如需为单用户部署预设邮箱，也可追加：

```env
IMAP_HOST=imap.qq.com
IMAP_PORT=993
IMAP_USER=your@email.com
IMAP_PASSWORD=your_authorization_code
IMAP_MAILBOX=INBOX
```

> 授权码不是邮箱登录密码，需在邮箱设置里开启 IMAP 服务后生成。
> 页面中填写的授权码只保存在当前浏览器会话的服务端内存里，不写入 SQLite、工具日志或模型上下文；断开邮箱或服务重启后即失效。

修改 `.env` 后需重启应用。未配置 IMAP 时使用 `emails.db`，首次创建为空，已有本地邮件会保留。页面支持 SSL/TLS IMAP（通常为 993 端口）；未实现 STARTTLS 或 OAuth2 登录。自动识别服务器地址不等于该提供商一定允许密码登录，例如部分 Outlook/Microsoft 365 账户要求 OAuth2。

### 启动

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

浏览器打开 `http://localhost:8501`。

> **注意**：必须用 `streamlit run app.py`，不要用 `python app.py`（后者是 bare mode，不会启动 Web 服务）。

命令行备用（无浏览器环境）：

```powershell
.\.venv\Scripts\python.exe email_agent_memory.py
```

## 界面导览

| 区域 | 功能 |
|---|---|
| 连接自己的邮箱 | 填写邮箱地址、授权码，可自动识别常见 IMAP 服务器；企业邮箱可手动填写服务器地址 |
| 聊天区 | 自然语言提问，展示回答与工具调用轨迹（可展开） |
| 待确认卡片 | 核对邮箱、文件夹、邮件编号、发件人、主题、时间、正文预览和目标状态；确认后执行或取消 |
| 侧边栏 ①-⑧ | 工作记忆 / 会话状态 / 长期事实 / 承诺 / 引用注册表 / 摘要 / 工具日志 / 权限上下文 |
| 事实与承诺表单 | 直接在界面里添加长期事实和待跟进承诺 |
| 记忆检索 | 全文 + 向量 + 元数据过滤，切换 hybrid / full / vector 模式 |
| 会话管理 | 自动生成隔离的浏览器会话，可开始新会话或清空当前会话 |

网页会话 ID 随机生成；切换/断开邮箱会新建会话并清除旧确认。数据库中的旧记录仍保留，但当前页面没有登录、历史会话恢复或账户管理功能。命令行使用固定 `default` 会话。`.env` 中的邮箱会成为新会话默认邮箱，适用于单用户本机部署；浏览器会话隔离不等同于多用户身份认证。

### 标记已读 / 未读

例如输入“把这封未读邮件标记为已读”或“把编号 123 的邮件标记为未读”。助手先查询定位，再生成待确认卡片，不会直接修改邮箱。在卡片中点击“确认标记为已读/未读”才执行；点击“取消”则不修改。批量申请也需逐封确认，每批最多 20 封。

确认有效期为 10 分钟，仅针对当前会话、当前邮箱及指定邮件。切换或断开邮箱、清空会话、邮件身份或状态变化后，需要重新申请。聊天中发送“确认”不能代替页面按钮。命令行版本会展示预览并要求输入“确认”。

执行结果会记录在工具日志中。网络中断导致结果无法核实时，系统会提示重新查询，不会自动重试。IMAP 服务器需要允许修改状态；不支持写入的授权会返回失败提示。

## 架构

```
用户问题
   ↓
Streamlit (app.py)  ──→  Agent Core (agent_core.py)
                              ↓
                   构建上下文（读记忆 + 检索）
                              ↓
                   DeepSeek（工具调用决策）
                              ↓
                   6 个查询工具 / 2 个状态修改申请工具
                         ↓                  ↓
                   查询结果回灌        mail_actions.py 待确认队列
                         ↓                  ↓
                   写回记忆和回答      页面按钮 / 命令行人工确认
                                            ↓
                                    校验邮件身份和状态 → 修改 Seen → 审计日志
```

**核心设计**：UI 与逻辑分离。`app.py` 只负责渲染，`agent_core.py` 不依赖任何界面库，可在无浏览器环境下直接测试。

## 记忆系统

记忆模块统一使用 `memory_manager.MemoryManager`，主程序、测试和自检均使用这一接口。对话、事实、摘要和工具日志的写入以 `session` 为首个参数；承诺更新通过承诺 ID 定位。

```python
from memory_manager import MemoryManager

mem = MemoryManager()
try:
    mem.add_message("demo", "user", "查询未读邮件")
    mem.add_fact("demo", "偏好", "使用中文回答")
    mem.log_tool("demo", "search_emails", {"query": "预算"}, "1 result")
    print(mem.recent_messages("demo"))
    print(mem.summaries("demo"))  # [{"text": "摘要正文", "anchors": [...]}]
    print(mem.tool_logs("demo"))
finally:
    mem.close()
```

| 操作 | 统一调用方式 / 返回值 |
|---|---|
| 写入对话 | `add_message(session, role, content)` |
| 写入事实 | `add_fact(session, category, content, confidence=1.0)` |
| 写入摘要 | `add_summary(session, content, anchors, cover_from, cover_to)` |
| 写入工具日志 | `log_tool(session, tool, args, result, status="ok", idem_key=None)` |
| 读取摘要 | `summaries(session)` 返回包含 `text`、`anchors` 的字典列表 |
| 读取工具日志 | `tool_logs(session)` 返回日志字典列表 |
| 释放连接 | `close()`；结束使用后调用 |

默认继续使用现有主程序数据库 `agent_memory_v2.db`（文件名仅为历史兼容，不代表有第二套接口）。如需读取旧版 `agent_memory.db`，使用 `MemoryManager(db_path="agent_memory.db")`；初始化会补齐分类、置信度、摘要锚点和日志状态字段，保留已有记录。两个历史文件不会自动拼接，上传项目无需携带本地数据库，新环境会自动建库。`memory_core.py` 继续提供引用注册表，无新增依赖。

| # | 记忆类型 | 内容 |
|---|---|---|
| 1 | 工作记忆 | 当前焦点、指代栈、未完成动作 |
| 2 | 会话状态 | 当前线程、草稿、任务 |
| 3 | 领域对象 | 邮件 / 线程 / 联系人 / 日历 / 任务 / 草稿 |
| 4 | 引用注册表 | 所有对象的稳定 ID（`mail:xxx`），其他记忆只存 ID |
| 5 | 检索层 | 全文 FTS5（中文 LIKE 兜底）+ 向量 hash 嵌入 + 元数据过滤 |
| 6 | 长期事实 | 页面手工添加偏好 / 称呼 / 时区 / 授权；按会话保存，另支持 global 事实 |
| 7 | 承诺工作流 | 截止日期、等待状态、跟进次数 |
| 8 | 摘要 | 压缩旧对话，保留锚点 ID 可回溯 |
| 9 | 工具日志 + 幂等 | 普通查询记录日志；状态修改靠一次性确认令牌防止重复提交，日志缓存本身不阻止工具执行 |
| 10 | 权限上下文 | confirm_writes 模式、工具白/黑名单；masked_fields 仅保存字段名称，未实现通用自动脱敏 |

历史存于 SQLite（`agent_memory_v2.db`）。每轮 `build_context()` 组装「焦点 + 指代 + 事实 + 承诺 + 摘要 + 检索命中标题 + 最近 6 条消息」。`offload_if_needed()` 按消息条数压缩旧消息，不以 `CONTEXT_LIMIT` 作为触发条件；原文标记 `summarized` 后仍保留。摘要通过本地截断生成，向量是轻量 hash 特征，均不调用额外模型。字符预算限制记忆片段，不限制工具返回的邮件总量。

当前主流程自动维护对话、焦点、任务、摘要、工具日志及结果索引；事实和承诺由页面表单录入。引用注册表、指代栈和承诺状态更新等接口不代表已实现自动抽取或定时跟进。

## 配置

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 必填 | DeepSeek API 密钥 |
| `DEEPSEEK_BASE_URL` | 空，使用官方地址 | 非官方地址经兼容 provider 调用，仍使用 DEEPSEEK_API_KEY 和 deepseek-chat |
| `BYPASS_PROXY` | `1` | 1 不读取系统代理；0 使用默认客户端的代理行为 |
| `API_TIMEOUT` | `60` | 模型 HTTP 超时（秒）；当前仅在 BYPASS_PROXY=1 时传入 |
| `MAX_RETRIES` | `2` | 模型客户端重试次数，最小为 0；不控制邮件状态修改重试 |
| `CONTEXT_LIMIT` | `2500` | 记忆上下文字符预算，不是 token 或工具结果预算 |
| `MAX_TURNS` | `5` | 工具调用最大轮数 |
| `IMAP_HOST` | — | IMAP 服务器地址 |
| `IMAP_PORT` | `993` | IMAP 端口 |
| `IMAP_USER` | — | 邮箱地址 |
| `IMAP_PASSWORD` | — | 邮箱授权码（非登录密码） |
| `IMAP_MAILBOX` | `INBOX` | 邮箱文件夹 |
| `IMAP_MAX_EMAILS` | `50` | 单次最多返回的邮件数量 |
| `IMAP_TIMEOUT` | `20` | IMAP 连接超时秒数，最小 3 秒 |

`MAX_TURNS` 和 `CONTEXT_LIMIT` 应填正整数，`API_TIMEOUT` 应填正数，端口应为 1–65535。`IMAP_MAX_EMAILS` 最小为 1。确认有效期 600 秒与同时待确认上限 20 项固定在 `mail_actions.py`，不通过环境变量设置。代码未读取 `SESSION_ID`，因此不提供该配置项。

## 当前功能边界

- IMAP 列表只返回最近 `IMAP_MAX_EMAILS` 封；按收件人/日期筛选、按发件人筛选未读也在受限候选集合中执行，可能漏掉更早邮件。没有分页界面。
- 关键词查询先尝试服务器 TEXT 搜索，再筛选主题、正文和发件人；无服务器命中或不支持时回退到最近邮件。正文最多提取 2000 字符，确认预览最多 500 字符，不能保证全文召回。
- 每个浏览器会话绑定一套邮箱配置；本地 `emails.db` 是共享文件，不能作为多用户邮箱隔离方案。旧记忆结构中的无归属对象迁入 `legacy` 命名空间。
- 邮件内容、对话、工具结果可写入本地数据库，并随查询发给配置的模型服务；邮箱配置中的授权码不作为工具参数发给模型。`masked_fields` 不会自动清洗任意正文或用户输入。
- 应用入口不提供发送、删除或改正文的工具。本地 `email_tools.py` 留有旧版写入辅助函数，不对模型开放；人工确认约束由应用控制器执行。

## 测试

```powershell
# unittest 回归测试（不连真实邮箱）
.\.venv\Scripts\python.exe -m unittest discover -p "test_*.py" -v

# 记忆系统离线自检
.\.venv\Scripts\python.exe verify_memory.py

# 检查已安装依赖是否兼容
.\.venv\Scripts\python.exe -m pip check
```

`test_memory_manager.py` 验证旧数据库补齐字段后保留事实、摘要和工具日志，并检查重复打开、新记录写入及会话隔离。`verify_memory.py` 是唯一的记忆自检入口，覆盖十类记忆功能。

测试覆盖：工具轨迹、会话隔离、索引更新、配置错误、邮箱绑定、查询不改变状态，以及人工确认前不写入、双向修改、取消、过期、重复确认、邮件变化、UIDVALIDITY 变化、服务器拒绝写入、结果未知和页面交互。使用临时数据库或模拟 IMAP，不验证真实邮箱供应商连通性，也不调用模型 API。现有 `test_explicit_disconnect_ignores_environment_imap` 会初始化项目记忆库中的 `disconnected` 测试会话；如需完全隔离，应在项目副本中测试。

## 项目结构

```
邮件智能助手/
├── app.py                    # Streamlit 界面入口
├── agent_core.py             # Agent 核心逻辑（无 UI 依赖）
├── mail_actions.py           # 人工确认队列、有效期、一次性消费及审计
├── email_agent_memory.py     # 命令行备用入口
├── memory_manager.py         # 统一 MemoryManager 记忆接口
├── memory_core.py            # 稳定 ID + 引用注册表
├── imap_tools.py             # IMAP 查询、确认预览与 Seen 状态修改
├── email_tools.py            # 本地 SQLite 邮件后端
├── display_cn.py             # 中文工具调用链展示
├── utils.py                  # 辅助展示函数
├── test_agent_core.py        # Agent 回归测试
├── test_imap_tools.py        # IMAP 回归测试
├── test_mail_actions.py      # 人工确认、页面交互及 IMAP 写入测试
├── test_memory_manager.py    # 旧数据库升级与统一接口回归测试
├── verify_memory.py          # 统一记忆系统离线自检
├── requirements.txt          # 已验证的直接依赖版本
├── README.md                 # 安装、配置、接口和测试说明
├── .gitignore                # 排除凭证、本地数据库和运行产物
├── .env.example              # 配置模板，不包含实际凭证
└── .env                      # 配置（已 gitignore）
```

## 上传与迁移

上传源代码、测试、自检脚本、`README.md`、`requirements.txt`、`.env.example` 和 `.gitignore`。记忆功能需要同时包含 `memory_manager.py` 与提供引用注册表的 `memory_core.py`。

新环境按「快速开始」安装依赖、创建 `.env`，再启动应用。数据库会自动创建，不需要上传 `.env`、`.venv/`、`__pycache__/`、本地 `*.db` 或数据库的 `-wal`、`-shm`、`-journal` 文件。`.gitignore` 已配置这些排除项；手动压缩目录时也应排除。

保留历史记忆时，先停止应用并备份数据库，再进行迁移。当前 Agent 固定使用项目目录中的 `agent_memory_v2.db`；旧 `agent_memory.db` 的字段升级仅在显式打开该文件时执行，不会自动将记录导入当前 Agent 的数据库。数据库文件名保留历史命名，代码接口只有 `MemoryManager`。

## 安全设计

- **确认隔离**：模型仅获得查询工具与两种修改申请工具，实际写入函数不注册给模型；页面/命令行确认后才执行
- **查询不标已读**：查询和确认预览使用 `select(readonly=True)` + `BODY.PEEK[]`
- **有限写入**：确认后只增减 `\Seen` 标志；校验 UIDVALIDITY 和邮件身份，保留其他标志，不调用 EXPUNGE 或可写邮箱的 CLOSE
- **凭证隔离**：邮箱授权码绑定在会话工具对象内，未包含在模型工具 schema 中；masked_fields 目前仅是配置记录
- **密钥保护**：`.env` 已加入 `.gitignore`，不会提交到仓库
- **页面授权码保护**：只存在当前 Streamlit 会话内存，不进入记忆库、工具参数或模型上下文
- **一次性确认**：确认令牌消费后不可重用，失败或结果未知也不会自动重试；普通查询可以重复执行

## 路线图

- [ ] 把摘要生成从本地截断换成 LLM 总结
- [ ] 用真正的 embedding 模型替换 hash 嵌入
- [ ] 增加邮件分类打标签（需配人工确认）
- [ ] 支持在同一会话保存多个邮箱账户并快速切换

## 许可证

MIT
