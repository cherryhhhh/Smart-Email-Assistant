"""Agent 工具轨迹与记忆写入的离线回归测试。"""

import os
import inspect
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import agent_core
from memory_manager_v2 import MemorySystem


class AgentTraceTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.agent = agent_core.Agent.__new__(agent_core.Agent)
        self.agent.session = "session-a"
        self.agent.mem = MemorySystem(self.path)

    def tearDown(self):
        self.agent.mem.close()
        os.unlink(self.path)

    def test_real_tool_result_is_logged_and_indexed(self):
        call = SimpleNamespace(
            id="call-1",
            function=SimpleNamespace(name="search_emails", arguments='{"query":"预算"}'),
        )
        messages = [
            SimpleNamespace(role="assistant", tool_calls=[call]),
            {
                "role": "tool",
                "name": "search_emails",
                "tool_call_id": "call-1",
                "content": '"[{\\"subject\\": \\"预算报告\\"}]"',
            },
        ]
        choice = SimpleNamespace(intermediate_messages=messages)
        response = SimpleNamespace(choices=[choice])

        trace = self.agent._record_tool_trace(response)
        logs = self.agent.mem.tool_logs("session-a")
        hits = self.agent.mem.search("预算报告", session="session-a", mode="full")

        self.assertEqual([step["kind"] for step in trace], ["tool_call", "tool_result"])
        self.assertIn("预算报告", logs[0]["result"])
        self.assertTrue(hits)

    def test_reference_objects_are_session_isolated_and_cleared(self):
        self.agent.mem.refs.put(
            "mail", "A 的邮件", {}, stable_id="mail:1", session="session-a"
        )
        self.agent.mem.refs.put(
            "mail", "B 的邮件", {}, stable_id="mail:1", session="session-b"
        )
        self.assertEqual(
            self.agent.mem.refs.get("mail:1", session="session-a")["title"],
            "A 的邮件",
        )
        self.assertEqual(
            self.agent.mem.refs.get("mail:1", session="session-b")["title"],
            "B 的邮件",
        )
        self.agent.mem.clear_session("session-a")
        self.assertIsNone(self.agent.mem.refs.get("mail:1", session="session-a"))
        self.assertIsNotNone(self.agent.mem.refs.get("mail:1", session="session-b"))

    def test_idempotency_is_session_scoped(self):
        first = self.agent.mem.log_tool(
            "session-a", "send_email", "{}", "result-a", idem_key="same"
        )
        second = self.agent.mem.log_tool(
            "session-b", "send_email", "{}", "result-b", idem_key="same"
        )
        self.assertEqual(first, "result-a")
        self.assertEqual(second, "result-b")

    def test_reindex_updates_vector_session_and_kind(self):
        self.agent.mem.index("session-a", "mail", "A", "正文", doc_id="doc:1")
        self.agent.mem.index("session-b", "task", "B", "正文", doc_id="doc:1")
        row = self.agent.mem.conn.execute(
            "SELECT session,kind FROM vectors WHERE doc_id='doc:1'"
        ).fetchone()
        self.assertEqual((row["session"], row["kind"]), ("session-b", "task"))

    def test_stats_do_not_include_other_sessions(self):
        self.agent.mem.add_fact("session-a", "偏好", "A")
        self.agent.mem.add_fact("session-b", "偏好", "B")
        self.agent.mem.add_message("session-a", "user", "only A")
        stats = self.agent.mem.stats("session-a")
        self.assertEqual(stats["facts"], 1)
        self.assertEqual(stats["conversational"], 1)


class ClientConfigurationTests(unittest.TestCase):
    def setUp(self):
        agent_core._client = None
        agent_core._client_provider = None

    def tearDown(self):
        agent_core._client = None
        agent_core._client_provider = None

    def test_missing_key_has_clear_error(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            with self.assertRaisesRegex(agent_core.AgentConfigurationError, "DEEPSEEK_API_KEY"):
                agent_core.get_client()

    def test_custom_base_url_uses_compatible_provider(self):
        with patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "test-key",
            "DEEPSEEK_BASE_URL": "https://gateway.example/v1",
        }):
            with patch.object(agent_core.ai, "Client") as client_cls:
                _, provider = agent_core.get_client()
        self.assertEqual(provider, "openai")
        config = client_cls.call_args.args[0]["openai"]
        self.assertEqual(config["base_url"], "https://gateway.example/v1")


class MailBindingTests(unittest.TestCase):
    def test_bound_mail_tools_hide_credentials_from_model_schema(self):
        agent = agent_core.Agent.__new__(agent_core.Agent)
        tool_set = agent_core.imap_tools.ReadonlyIMAPTools({
            "host": "imap.example.com",
            "port": 993,
            "user": "user@example.com",
            "password": "secret-value",
            "mailbox": "INBOX",
        })
        tools = agent_core._tool_list(tool_set)
        for tool in tools:
            parameters = inspect.signature(tool).parameters
            self.assertNotIn("config", parameters)
            self.assertNotIn("password", parameters)

    def test_explicit_disconnect_ignores_environment_imap(self):
        with patch.object(agent_core, "REAL_MODE", True):
            agent = agent_core.Agent("disconnected", mail_config=False)
        try:
            self.assertEqual(agent.mail_mode, "local")
            self.assertIsNone(agent.mail_config)
        finally:
            agent.mem.close()


if __name__ == "__main__":
    unittest.main()
