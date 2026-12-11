"""命令行备用入口（交互已迁移到 Streamlit 界面）。

可视化界面请用：streamlit run app.py

本文件保留一个最小命令行对话（无数字演示），供无浏览器环境调试用。
核心逻辑在 agent_core.py，两者共用同一套记忆。
"""

import agent_core


def main() -> None:
    agent = agent_core.Agent()
    print("=" * 60)
    print("邮件智能助手（命令行备用 / 推荐用 streamlit run app.py）")
    print("模型: DeepSeek | 会话: default | 邮箱:",
          "真实(IMAP)" if agent_core.REAL_MODE else "空邮箱")
    print("输入问题回车，q 退出")
    print("=" * 60)

    while True:
        try:
            q = input("\n你: ").strip()
        except EOFError:
            break
        if q.lower() in ("q", "quit", "exit", "退出"):
            print("已退出，记忆已保存。")
            break
        if not q:
            continue
        try:
            result = agent.ask(q)
        except agent_core.AgentConfigurationError as exc:
            print("\n配置错误:", exc)
            continue
        except Exception as exc:
            print("\n查询失败: %s。请检查模型服务或邮箱连接后重试。" % type(exc).__name__)
            continue
        print("\n助手:", result["answer"])
        for step in result["trace"]:
            if step["kind"] == "tool_call":
                print("  🔧 %s(%s)" % (step["name"], step["args"]))
        print("[统计]", result["stats"])


if __name__ == "__main__":
    main()
