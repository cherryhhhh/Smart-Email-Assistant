"""离线自检：不调 API，验证 Memory Manager 的读写、上下文、卸载。"""

import os
import tempfile
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)

import memory_manager

# 用临时库测，不污染真实记忆
tmp = tempfile.mktemp(suffix=".db")
mem = memory_manager.MemoryManager(db_path=tmp, recent_n=3, max_chars=500)
S = "test-session"

# 1. 对话写入与读取
for i in range(6):
    mem.add_message("user", "问题%d" % i, S)
    mem.add_message("assistant", "回答%d" % i, S)
recent = mem.recent_messages(S)
assert len(recent) == 3 and recent[-1]["content"] == "回答5", recent
print("对话读写 OK：最近 %d 条" % len(recent))

# 2. 长期事实
mem.add_fact("用户偏好中文", "global")
mem.add_fact("用户邮箱是 test@example.com", S)
facts = mem.facts(S)
assert "用户偏好中文" in facts
print("长期事实 OK:", facts)

# 3. 上下文构建
ctx = mem.build_context(S)
assert "用户偏好中文" in ctx and "问题5" in ctx
print("上下文构建 OK：%d 字" % len(ctx))

# 4. 工具日志
mem.log_tool("search_emails", {"query": "lunch"}, "1 result", S)
logs = mem.unsent_tool_logs(S)
assert logs[0]["tool"] == "search_emails"
print("工具日志 OK")

# 5. 卸载摘要：8 条对话保留 3 条，其余压缩
mem2 = memory_manager.MemoryManager(db_path=tmp, recent_n=3, max_chars=500)
did = mem2.offload_if_needed(S, lambda t: "摘要:" + t[:50])
assert did is True
assert len(mem2.recent_messages(S)) == 3
sums = mem2.summaries(S)
assert len(sums) == 1 and sums[0].startswith("摘要:")
print("上下文卸载 OK：%d 条摘要" % len(sums))

# 6. 会话隔离
mem2.add_fact("另一个会话的事实", "other")
assert "另一个会话的事实" not in mem2.facts(S)
print("会话隔离 OK")

# 7. 清空
mem2.clear_session(S)
assert mem2.stats(S) == {"conversational": 0, "facts": 0, "summaries": 0, "tool_log": 0}
print("清空会话 OK")

os.remove(tmp)
print("OFFLINE VERIFY OK")
