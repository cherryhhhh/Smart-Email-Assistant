"""中文展示工具调用链（只读 agent 专用，不改原 lab 的 display_functions）。"""


def _summary(msg) -> str:
    """把一条消息压成中文一行。"""
    role = getattr(msg, "role", None)
    content = getattr(msg, "content", None)
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        parts = []
        for tc in tool_calls:
            func = getattr(tc, "function", None)
            name = getattr(func, "name", "?")
            args = getattr(func, "arguments", "{}")
            parts.append("%s(%s)" % (name, args))
        return "【模型请求调用工具】%s" % "; ".join(parts)
    if role == "tool":
        return "【工具返回结果】%s" % str(content)[:400]
    if content:
        return "【%s】%s" % (role, str(content)[:400])
    return "【%s】（无内容）" % role


def pretty_print(response) -> None:
    """打印中文工具调用链和最终回答。"""
    print("=" * 70)
    print("工具调用过程")
    print("=" * 70)

    choice = response.choices[0] if getattr(response, "choices", None) else None
    if choice is None:
        print("（空响应）")
        return

    intermediate = getattr(choice.message, "intermediate_messages", None) or []
    if intermediate:
        for i, msg in enumerate(intermediate, 1):
            print("%d. %s" % (i, _summary(msg)))
    else:
        print("（本次没有调用工具，模型直接回答）")

    print("-" * 70)
    print("最终回答：")
    print(choice.message.content)
    print("=" * 70)
