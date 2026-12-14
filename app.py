"""Streamlit 可视化界面 —— 邮件智能助手。

"""

import uuid

import streamlit as st

import agent_core
import imap_tools

st.set_page_config(page_title="邮件智能助手", page_icon="📧", layout="wide")

# ---------------------------------------------------------------- 会话状态
if "session" not in st.session_state:
    st.session_state.session = "web-" + uuid.uuid4().hex
if "messages" not in st.session_state:
    st.session_state.messages = []
if "mail_config" not in st.session_state:
    st.session_state.mail_config = None
if "agent" not in st.session_state:
    st.session_state.agent = agent_core.Agent(
        st.session_state.session, st.session_state.mail_config
    )

agent = st.session_state.agent

# ---------------------------------------------------------------- 侧边栏
with st.sidebar:
    st.title("📧 邮件智能助手")
    st.caption("DeepSeek · 查询邮件 · 人工确认后修改状态")

    mode = ("真实邮箱：%s" % agent.mail_config["user"]
            if agent.mail_mode == "imap" else "本地空邮箱")
    st.info("邮箱模式：**%s**" % mode)

    with st.expander("连接自己的邮箱", expanded=agent.mail_mode != "imap"):
        st.caption("查看邮件不改变状态；标记已读或未读需逐次确认。授权码仅保存在会话内存中。")
        with st.form("imap_login", clear_on_submit=False):
            email_address = st.text_input(
                "邮箱地址", placeholder="name@example.com", key="imap_email_input"
            )
            imap_host = st.text_input(
                "IMAP 服务器（常见邮箱可留空自动识别）",
                placeholder="例如 imap.qq.com",
                key="imap_host_input",
            )
            imap_port = st.number_input(
                "端口", min_value=1, max_value=65535, value=993, step=1
            )
            imap_password = st.text_input(
                "授权码 / 应用专用密码", type="password", key="imap_password_input"
            )
            imap_mailbox = st.text_input("邮箱文件夹", value="INBOX")
            connect = st.form_submit_button("测试并连接", use_container_width=True)

        if connect:
            resolved_host = imap_host.strip() or imap_tools.guess_imap_host(email_address)
            config = {
                "host": resolved_host,
                "port": int(imap_port),
                "user": email_address,
                "password": imap_password,
                "mailbox": imap_mailbox,
            }
            if not email_address.strip() or not imap_password:
                st.error("请填写邮箱地址和授权码。")
            elif not resolved_host:
                st.error("无法自动识别该邮箱，请填写 IMAP 服务器地址。")
            else:
                try:
                    info = imap_tools.test_connection(config)
                except Exception as exc:
                    st.error("连接失败：%s。请检查 IMAP 地址、端口和授权码。" % type(exc).__name__)
                else:
                    st.session_state.mail_config = config
                    agent.close()
                    st.session_state.session = "web-" + uuid.uuid4().hex
                    st.session_state.messages = []
                    st.session_state.agent = agent_core.Agent(
                        st.session_state.session, config
                    )
                    st.session_state.pop("imap_password_input", None)
                    st.success("已以只读方式连接 %s" % info["user"])
                    st.rerun()

        if agent.mail_mode == "imap" and st.button(
            "断开当前邮箱", use_container_width=True
        ):
            st.session_state.mail_config = False
            agent.close()
            st.session_state.session = "web-" + uuid.uuid4().hex
            st.session_state.agent = agent_core.Agent(
                st.session_state.session, mail_config=False
            )
            st.session_state.pop("imap_password_input", None)
            st.session_state.messages = []
            st.rerun()

    st.subheader("会话")
    st.caption("当前会话：%s" % st.session_state.session[-8:])
    if st.button("开始新会话", use_container_width=True):
        agent.close()
        st.session_state.session = "web-" + uuid.uuid4().hex
        st.session_state.agent = agent_core.Agent(
            st.session_state.session, st.session_state.mail_config
        )
        st.session_state.messages = []
        st.rerun()

    if st.button("清空当前会话记忆", use_container_width=True):
        agent.clear()
        st.session_state.messages = []
        st.success("已清空")

    st.divider()
    st.subheader("记忆面板")

    # 工作记忆
    with st.expander("① 工作记忆", expanded=True):
        w = agent.working()
        st.write("**当前焦点**：", w.get("focus") or "—")
        st.write("**指代栈**：", " > ".join(w.get("refs_stack") or []) or "—")
        st.write("**未完成动作**：", "；".join(w.get("pending") or []) or "—")

    # 会话状态
    with st.expander("② 会话状态"):
        s = agent.session_state()
        st.write("**线程**：", s.get("thread_id") or "—")
        st.write("**草稿**：", s.get("draft_id") or "—")
        st.write("**任务**：", s.get("task") or "—")

    # 长期事实
    with st.expander("③ 长期事实"):
        facts = agent.facts()
        if any(facts.values()):
            for cat, vals in facts.items():
                if vals:
                    st.write("**%s**：%s" % (cat, "；".join(vals)))
        else:
            st.caption("暂无（可用下方按钮添加）")
        with st.form("add_fact"):
            cat = st.selectbox("类别", ["偏好", "称呼", "时区", "授权"])
            text = st.text_input("内容")
            if st.form_submit_button("添加") and text:
                agent.mem.add_fact(agent.session, cat, text)
                st.success("已记录")
                st.rerun()

    # 承诺
    with st.expander("④ 承诺 / 工作流"):
        commits = agent.commitments()
        if commits:
            for c in commits:
                st.write("- **%s** [%s] 截止:%s 跟进:%d次" %
                         (c["title"], c["status"], c["due"] or "未定", c["followups"]))
        else:
            st.caption("暂无")
        with st.form("add_commit"):
            title = st.text_input("承诺内容")
            due = st.text_input("截止日期")
            if st.form_submit_button("添加") and title:
                agent.mem.add_commitment(agent.session, title, due=due)
                st.success("已记录")
                st.rerun()

    # 引用注册表
    with st.expander("⑤ 领域对象 / 引用注册表"):
        st.write("对象统计：", agent.objects() or "空")
        for kind in ("mail", "thread", "person", "calendar", "task", "draft"):
            items = agent.object_list(kind, limit=5)
            if items:
                st.write("**%s**：" % kind, ", ".join(
                    "%s=%s" % (i["id"], i["title"]) for i in items))

    # 摘要
    with st.expander("⑥ 摘要（带锚点）"):
        sums = agent.summaries()
        if sums:
            for sm in sums:
                st.write("- %s" % sm["text"][:150])
                if sm["anchors"]:
                    st.caption("锚点: " + ", ".join(sm["anchors"][:5]))
        else:
            st.caption("暂无（上下文超限时自动生成）")

    # 工具日志
    with st.expander("⑦ 工具日志 + 幂等"):
        logs = agent.tool_logs()
        if logs:
            for l in logs[:8]:
                st.write("- `%s` %s [%s]" % (l["tool"], l["args"][:60], l["ts"]))
        else:
            st.caption("暂无")

    # 权限
    with st.expander("⑧ 权限安全上下文"):
        p = agent.permissions()
        st.write("**模式**：", p["mode"])
        st.write("**允许**：", ", ".join(p["allowed"]) or "—")
        st.write("**禁止**：", ", ".join(p["denied"]) or "—")
        st.write("**屏蔽字段**：", ", ".join(p["masked_fields"]) or "—")

# ---------------------------------------------------------------- 主区
st.title("邮件智能助手")
st.caption("用自然语言查邮件 · 标记已读/未读前请先确认")

# 检索工具
with st.expander("🔍 记忆检索（全文 + 向量 + 过滤）"):
    q = st.text_input("检索关键词")
    mode = st.radio("模式", ["hybrid", "full", "vector"], horizontal=True)
    if st.button("检索") and q:
        hits = agent.search(q, mode)
        if hits:
            for h in hits:
                with st.container():
                    st.write("**[%s]** %s · score %.2f" %
                             (h["kind"], h["title"], h["score"]))
                    st.caption(h["body"][:150])
        else:
            st.info("没有命中")

# 聊天历史
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.write(msg["content"])

# 输入
pending_actions = agent.actions.pending()
if pending_actions:
    st.subheader("待确认的邮件状态修改")
    st.caption("以下操作尚未执行。请核对邮箱、邮件和目标状态；确认在 10 分钟后失效。")
for action in pending_actions:
    with st.container(border=True):
        mail = action["email"]
        target = "已读" if action["read"] else "未读"
        st.write("目标状态：" + target)
        st.write("邮箱：" + (agent.mail_config["user"] if agent.mail_config else "本地邮箱"))
        st.write("文件夹：" + (agent.mail_config["mailbox"] if agent.mail_config else "本地邮件"))
        st.write("编号：%s · 当前状态：%s" % (mail["id"], "已读" if mail["read"] else "未读"))
        st.text("发件人：%s\n主题：%s\n时间：%s" % (mail["sender"], mail["subject"], mail["timestamp"]))
        st.text("正文预览：" + mail.get("body", ""))
        yes, no = st.columns(2)
        if yes.button("确认标记为" + target, key="confirm_" + action["token"]):
            with st.spinner("正在核对并修改邮件状态…"):
                outcome = agent.actions.confirm(action["token"])
            st.session_state.messages.append({
                "role": "assistant", "content": "邮件 %s：%s" % (mail["id"], outcome["message"])
            })
            st.rerun()
        if no.button("取消", key="cancel_" + action["token"]):
            agent.actions.cancel(action["token"])
            st.session_state.messages.append({"role": "assistant", "content": "已取消，邮件状态未修改。"})
            st.rerun()

if prompt := st.chat_input("输入你的问题，例如：列出所有未读邮件"):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.write(prompt)

    with st.chat_message("assistant"):
        try:
            with st.spinner("正在查询邮件和记忆..."):
                result = agent.ask(prompt)
        except agent_core.AgentConfigurationError as exc:
            st.error(str(exc))
            st.session_state.messages.append({"role": "assistant", "content": str(exc)})
            st.stop()
        except Exception as exc:
            # 不把密钥、完整网络响应或堆栈直接暴露在界面中。
            error_text = "查询失败：%s。请检查模型服务或邮箱连接后重试。" % type(exc).__name__
            st.error(error_text)
            st.session_state.messages.append({"role": "assistant", "content": error_text})
            st.stop()

        st.write(result["answer"])

        # 工具调用轨迹
        if result["trace"]:
            with st.expander("工具调用轨迹（%d 步）" % len(result["trace"])):
                for i, step in enumerate(result["trace"], 1):
                    if step["kind"] == "tool_call":
                        st.write("%d. 🔧 `%s(%s)`" % (i, step["name"], step["args"]))
                    else:
                        st.write("%d. 📄 %s" % (i, step["content"][:300]))

        # 状态提示
        if result["offloaded"]:
            st.caption("🧾 上下文超限，较早对话已压缩为摘要（锚点保留）")

    st.session_state.messages.append({"role": "assistant", "content": result["answer"]})
    st.rerun()
