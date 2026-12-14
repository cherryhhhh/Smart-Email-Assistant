"""统一记忆接口离线自检：不调 API，覆盖 10 类记忆模块。"""

import os
import tempfile
from pathlib import Path

os.chdir(Path(__file__).resolve().parent)

import memory_manager as mm

fd, tmp = tempfile.mkstemp(suffix=".db")
os.close(fd)
m = mm.MemoryManager(db_path=tmp, recent_n=3, max_chars=500)
S = "test-session"

# 1. 工作记忆：焦点/指代栈/未完成动作
m.set_working(S, focus="查找未读邮件")
m.push_ref(S, "mail:m1")
m.push_ref(S, "mail:m2")
assert m.get_working(S)["focus"] == "查找未读邮件"
assert m.pop_ref(S) == "mail:m2"
m.add_pending(S, "回复老板")
assert "回复老板" in m.get_working(S)["pending"]
m.done_pending(S, "回复老板")
assert m.get_working(S)["pending"] == []
print("1 工作记忆 OK（焦点/指代栈/未完成动作）")

# 2. 会话状态
m.set_session(S, thread_id="thread:t1", draft_id="draft:d1", task="处理邮件")
s = m.get_session(S)
assert s["thread_id"] == "thread:t1" and s["task"] == "处理邮件"
print("2 会话状态 OK")

# 3+4. 领域对象 + 引用注册表（稳定 ID）
oid = m.refs.put("person", "张三", {"email": "zhang@example.com"}, session=S)
assert oid.startswith("person:")
assert m.refs.get(oid, session=S)["data"]["email"] == "zhang@example.com"
m.refs.put("mail", "周报", {"from": oid}, stable_id="mail:fixed001", session=S)
assert m.refs.get("mail:fixed001", session=S)["title"] == "周报"
for kind in ("mail", "thread", "person", "calendar", "task", "draft"):
    m.refs.put(kind, "测试" + kind, {}, session=S)
assert m.refs.stats(session=S)["person"] >= 2
print("3/4 领域对象 + 引用注册表 OK（稳定 ID）")

# 5. 检索层：全文 + 向量 + 元数据过滤
m.index(S, "mail", "预算报告", "第三季度预算需要审核", doc_id="doc:b1")
m.index(S, "mail", "午餐计划", "明天中午一起吃饭", doc_id="doc:l1")
m.index(S, "task", "预算任务", "完成预算审批", doc_id="doc:t1")
full = m.search("预算", mode="full", session=S)
assert any(h["id"] == "doc:b1" for h in full), full
vec = m.search("预算", mode="vector", session=S)
assert vec, vec
hybrid_kind = m.search("预算", mode="hybrid", session=S, kind="task")
assert all(h["kind"] == "task" for h in hybrid_kind)
print("5 检索层 OK（全文/向量/元数据过滤）")

# 6. 长期事实
for cat, val in [("偏好", "喜欢中文"), ("称呼", "叫我老板"),
                 ("时区", "Asia/Shanghai"), ("授权", "可读不可发")]:
    m.add_fact(S, cat, val)
assert "喜欢中文" in m.facts(S, "偏好")
print("6 长期事实 OK（偏好/称呼/时区/授权）")

# 7. 承诺工作流
cid = m.add_commitment(S, "跟进客户", due="2026-12-20")
m.update_commitment(cid, status="waiting", followup=True)
cs = m.commitments(S)
assert cs[0]["status"] == "waiting" and cs[0]["followups"] == 1
print("7 承诺工作流 OK（截止/状态/跟进次数）")

# 8. 摘要 + 锚点
for i in range(6):
    m.add_message(S, "user", "问题%d" % i)
    m.add_message(S, "assistant", "回答%d" % i)
did = m.offload_if_needed(S, lambda t: "摘要:" + t[:30],
                          lambda t: ["mail:m1"])
assert did
sums = m.summaries(S)
assert sums[0]["anchors"] == ["mail:m1"]
assert m.refs.get("mail:fixed001", session=S)["title"] == "周报"
print("8 摘要 + 锚点 OK")

# 9. 工具日志 + 幂等
m.log_tool(S, "search_emails", {"q": "x"}, "1 result")
res1 = m.log_tool(S, "send_email", {"to": "a"}, "SENT", idem_key="k1")
res2 = m.log_tool(S, "send_email", {"to": "a"}, "SHOULD NOT RUN", idem_key="k1")
assert res1 == res2 == "SENT", (res1, res2)
assert m.is_done(S, "k1")
assert len(m.tool_logs(S)) == 2, m.tool_logs(S)
print("9 工具日志 + 幂等 OK（防重复执行）")

# 10. 权限上下文
m.set_permissions(S, mode="readonly", denied=["delete_email"],
                  masked_fields=["phone"])
assert m.check_allowed(S, "list_all_emails") is True
assert m.check_allowed(S, "delete_email") is False
assert m.check_allowed(S, "send_email") is False  # readonly 模式
assert "phone" in m.permissions(S)["masked_fields"]
print("10 权限安全上下文 OK")

# 上下文构建 + 统计
ctx = m.build_context(S, "预算")
for key in ("当前焦点", "当前线程", "偏好", "待跟进承诺", "历史摘要", "最近对话"):
    assert key in ctx, key
print("上下文构建 OK（%d 字）" % len(ctx))
print("统计:", m.stats(S))

m.clear_session(S)
assert m.get_working(S)["focus"] == ""
print("清空会话 OK")

m.close()
os.remove(tmp)
print("OFFLINE VERIFY OK")
