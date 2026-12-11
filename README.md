# 邮件智能助手

> 一个由 DeepSeek 驱动、具备完整长期记忆、只读安全的邮件 Agent。用自然语言查邮件，历史外置存储，上下文不随对话轮数膨胀。

![Python](https://img.shields.io/badge/Python-3.9%2B-blue?logo=python)
![DeepSeek](https://img.shields.io/badge/LLM-DeepSeek-purple)
![Streamlit](https://img.shields.io/badge/UI-Streamlit-red?logo=streamlit)
![License](https://img.shields.io/badge/License-MIT-green)

---

## 目录

- [特性](#特性)
- [快速开始](#快速开始)
- [界面导览](#界面导览)
- [架构](#架构)
- [记忆系统](#记忆系统)
- [配置](#配置)
- [测试](#测试)
- [项目结构](#项目结构)
- [安全设计](#安全设计)
- [路线图](#路线图)

---

## 特性

- **纯 DeepSeek**：固定 `deepseek:deepseek-chat`
- **只读安全**：仅提供查询类工具，看邮件不会标记已读，无法发送或删除
- **完整记忆**：工作记忆、会话状态、领域对象、引用注册表、三层检索、长期事实、承诺工作流、带锚点摘要、工具日志幂等、权限上下文——10 类记忆全部落地
- **上下文外置**：历史存 SQLite，每轮只注入结构化片段，超限时自动压缩为摘要
- **真实邮箱**：可在页面填写邮箱地址和授权码，只读接入 QQ / 163 / Gmail / Outlook / iCloud 等邮箱；支持服务端搜索、UID 定位和 HTML 正文转文本
- **可视化界面**：Streamlit 聊天界面 + 侧边栏记忆面板 + 检索工具
- **可测试**：unittest + 离线自检，不连真实邮箱也能验证核心逻辑

## 快速开始

### 环境要求

- Python 3.9+
- 一个 DeepSeek API Key

### 安装

```bash
git clone <your-repo-url>
cd 邮件智能助手

python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt    # Windows
# source .venv/bin/activate && pip install -r requirements.txt   # macOS / Linux
```

### 配置

在项目根目录创建 `.env`（可参考已有模板）：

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

### 启动

```bash
.venv\Scripts\streamlit run app.py
```

浏览器打开 `http://localhost:8501`。

> **注意**：必须用 `streamlit run app.py`，不要用 `python app.py`（后者是 bare mode，不会启动 Web 服务）。

命令行备用（无浏览器环境）：

```bash
.venv\Scripts\python email_agent_memory.py
```

## 界面导览

| 区域 | 功能 |
|---|---|
| 连接自己的邮箱 | 填写邮箱地址、授权码，可自动识别常见 IMAP 服务器；企业邮箱可手动填写服务器地址 |
| 聊天区 | 自然语言提问，展示回答与工具调用轨迹（可展开） |
| 侧边栏 ①-⑧ | 工作记忆 / 会话状态 / 长期事实 / 承诺 / 引用注册表 / 摘要 / 工具日志 / 权限上下文 |
| 事实与承诺表单 | 直接在界面里添加长期事实和待跟进承诺 |
| 记忆检索 | 全文 + 向量 + 元数据过滤，切换 hybrid / full / vector 模式 |
| 会话管理 | 自动生成隔离的浏览器会话，可开始新会话或清空当前会话 |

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
                   执行只读工具（IMAP / SQLite）
                              ↓
                   结果回灌 → 写回记忆 → 返回答案
```

**核心设计**：UI 与逻辑分离。`app.py` 只负责渲染，`agent_core.py` 不依赖任何界面库，可在无浏览器环境下直接测试。

## 记忆系统

| # | 记忆类型 | 内容 |
|---|---|---|
| 1 | 工作记忆 | 当前焦点、指代栈、未完成动作 |
| 2 | 会话状态 | 当前线程、草稿、任务 |
| 3 | 领域对象 | 邮件 / 线程 / 联系人 / 日历 / 任务 / 草稿 |
| 4 | 引用注册表 | 所有对象的稳定 ID（`mail:xxx`），其他记忆只存 ID |
| 5 | 检索层 | 全文 FTS5（中文 LIKE 兜底）+ 向量 hash 嵌入 + 元数据过滤 |
| 6 | 长期事实 | 偏好 / 称呼 / 时区 / 授权，跨会话保留 |
| 7 | 承诺工作流 | 截止日期、等待状态、跟进次数 |
| 8 | 摘要 | 压缩旧对话，保留锚点 ID 可回溯 |
| 9 | 工具日志 + 幂等 | 审计记录，md5(工具名+参数) 防重复执行 |
| 10 | 权限上下文 | 只读模式、工具白/黑名单、敏感字段屏蔽 |

历史全部存于 SQLite（`agent_memory_v2.db`）。每轮 `build_context()` 只拼装「焦点 + 指代 + 事实 + 承诺 + 摘要 + 检索命中 + 最近 6 轮对话」；超过 `CONTEXT_LIMIT` 时，较早对话压缩为带锚点的摘要，原文标记已读不再进 prompt。

## 配置

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 必填 | DeepSeek API 密钥 |
| `BYPASS_PROXY` | `1` | 绕过系统代理，解决 SSL 握手超时 |
| `SESSION_ID` | `default` | 命令行默认会话 ID |
| `CONTEXT_LIMIT` | `2500` | 上下文字符预算 |
| `MAX_TURNS` | `5` | 工具调用最大轮数 |
| `IMAP_HOST` | — | IMAP 服务器地址 |
| `IMAP_PORT` | `993` | IMAP 端口 |
| `IMAP_USER` | — | 邮箱地址 |
| `IMAP_PASSWORD` | — | 邮箱授权码（非登录密码） |
| `IMAP_MAILBOX` | `INBOX` | 邮箱文件夹 |
| `IMAP_MAX_EMAILS` | `50` | 单次最多返回的邮件数量 |
| `IMAP_TIMEOUT` | `20` | IMAP 连接超时秒数 |

## 测试

```bash
# unittest 回归测试（不连真实邮箱）
.venv\Scripts\python -m unittest test_agent_core.py test_imap_tools.py -v

# 记忆系统离线自检
.venv\Scripts\python verify_memory_v2.py
```

测试覆盖：工具轨迹与记忆写入、引用对象会话隔离、幂等键作用域、检索索引更新、统计隔离、API Key 缺失报错、自定义 Base URL、页面邮箱绑定、授权码参数隔离、IMAP 解析与只读搜索。

## 项目结构

```
邮件智能助手/
├── app.py                    # Streamlit 界面入口
├── agent_core.py             # Agent 核心逻辑（无 UI 依赖）
├── email_agent_memory.py     # 命令行备用入口
├── memory_manager_v2.py      # 全记忆系统（10 类）
├── memory_core.py            # 稳定 ID + 引用注册表
├── imap_tools.py             # 真实邮箱 IMAP 只读工具
├── email_tools.py            # 空邮箱工具（未配 IMAP 时）
├── display_cn.py             # 中文工具调用链展示
├── utils.py                  # 辅助展示函数
├── test_agent_core.py        # Agent 回归测试
├── test_imap_tools.py        # IMAP 回归测试
├── verify_memory_v2.py       # 记忆系统自检
├── verify_memory.py          # 旧版记忆自检（V1，参考）
├── requirements.txt          # 依赖
└── .env                      # 配置（已 gitignore）
```

## 安全设计

- **只读保证**：工具集全是查询类函数，权限层默认 `readonly`，写操作在白名单之外
- **不标已读**：IMAP 使用 `select(readonly=True)` + `BODY.PEEK[]`
- **敏感屏蔽**：权限上下文配置 `masked_fields`（password / authorization）
- **密钥保护**：`.env` 已加入 `.gitignore`，不会提交到仓库
- **页面授权码保护**：只存在当前 Streamlit 会话内存，不进入记忆库、工具参数或模型上下文
- **幂等防护**：相同工具调用不会重复执行

## 路线图

- [ ] 把摘要生成从本地截断换成 LLM 总结
- [ ] 用真正的 embedding 模型替换 hash 嵌入
- [ ] 增加邮件分类打标签（需配人工确认）
- [ ] 支持在同一会话保存多个邮箱账户并快速切换

## License

MIT
