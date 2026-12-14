"""使用临时数据库/模拟 IMAP 验证人工确认，绝不连接真实邮箱。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import agent_core
import email_tools
import imap_tools
from mail_actions import MailActions
from memory_manager import MemoryManager
from test_imap_tools import _raw_message


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path_patch = patch.object(email_tools, "DB_PATH", str(Path(self.tmp.name) / "emails.db"))
        self.path_patch.start()
        email_tools.init_db()
        conn = email_tools._conn()
        conn.execute("INSERT INTO emails VALUES (1,'boss@example.com','me@example.com','周报','请查收','2026-12-13',0)")
        conn.commit()
        conn.close()
        with patch.object(agent_core.memory_manager, "MemoryManager", lambda **kw: MemoryManager(":memory:")):
            self.agent = agent_core.Agent("test-confirm", mail_config=False)

    def tearDown(self):
        self.agent.close()
        self.path_patch.stop()
        self.tmp.cleanup()

    def read(self):
        return json.loads(email_tools.get_email(1))["read"]

    def request(self, read=True):
        fn = self.agent.request_mark_as_read if read else self.agent.request_mark_as_unread
        self.assertEqual(json.loads(fn(1))["status"], "pending_confirmation")
        return self.agent.actions.pending()[0]["token"]

    def test_both_directions_require_one_time_confirmation(self):
        token = self.request()
        self.assertFalse(self.read())
        self.assertEqual(self.agent.actions.confirm(token)["status"], "success")
        self.assertTrue(self.read())
        self.assertEqual(self.agent.actions.confirm(token)["status"], "invalid")
        token = self.request(False)
        self.assertTrue(self.read())
        self.agent.actions.confirm(token)
        self.assertFalse(self.read())
        self.assertEqual(len([x for x in self.agent.tool_logs() if x["status"] == "success"]), 2)

    def test_cancel_expiry_switch_and_clear_do_not_write(self):
        token = self.request()
        self.agent.actions.cancel(token)
        self.assertEqual(self.agent.actions.confirm(token)["status"], "invalid")
        token = self.request()
        with patch("mail_actions.time.monotonic", return_value=float("inf")):
            self.assertEqual(self.agent.actions.confirm(token)["status"], "invalid")
        token = self.request()
        self.agent.session = "another-session"
        self.assertEqual(self.agent.actions.confirm(token)["status"], "invalid")
        token = self.request()
        self.agent.clear()
        self.assertEqual(self.agent.actions.confirm(token)["status"], "invalid")
        self.assertFalse(self.read())

    def test_changed_email_and_missing_email_block_writes(self):
        token = self.request()
        conn = email_tools._conn()
        conn.execute("UPDATE emails SET subject='another email' WHERE id=1")
        conn.commit()
        conn.close()
        self.assertEqual(self.agent.actions.confirm(token)["status"], "stale")
        self.assertFalse(self.read())
        with self.assertRaises(ValueError):
            self.agent.request_mark_as_read(999)
        self.assertFalse(self.agent.actions.pending())

    def test_model_schema_only_exposes_proposals(self):
        from aisuite.utils.tools import Tools
        names = [x["function"]["name"] for x in Tools(self.agent.tools).tools()]
        self.assertIn("request_mark_as_read", names)
        self.assertIn("request_mark_as_unread", names)
        self.assertNotIn("confirm", names)
        self.assertNotIn("mark_email_as_read", names)
        self.assertNotIn("apply_read_state", names)
        self.assertTrue(self.agent.mem.check_allowed(self.agent.session, "request_mark_as_read"))

    def test_model_loop_proposes_without_executing(self):
        from types import SimpleNamespace as NS
        def completion(**kw):
            proposal = next(f for f in kw["tools"] if f.__name__ == "request_mark_as_read")
            proposal(1)
            return NS(choices=[NS(message=NS(content="等待人工确认"), intermediate_messages=[])])
        client = Mock()
        client.chat.completions.create.side_effect = completion
        with patch.object(agent_core, "get_client", return_value=(client, "deepseek")):
            self.agent.ask("把周报标记为已读")
        self.assertFalse(self.read())
        self.assertEqual(len(self.agent.actions.pending()), 1)

    def test_page_confirm_cancel_and_rerun(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file("app.py")
        at.session_state["agent"] = self.agent
        at.session_state["session"] = self.agent.session
        at.session_state["mail_config"] = False
        token = self.request()
        at.run()
        self.assertEqual(len(at.exception), 0)
        self.assertFalse(self.read())
        at.button(key="cancel_" + token).click().run()
        self.assertFalse(self.read())
        token = self.request()
        at.run()
        at.button(key="confirm_" + token).click().run()
        self.assertEqual(len(at.exception), 0)
        self.assertTrue(self.read())
        at.run()
        self.assertFalse(self.agent.actions.pending())


class FakeServer:
    def __init__(self, reject=False, vanished=False, validity=b"123", lost=False):
        self.read = False
        self.reject, self.vanished, self.lost = reject, vanished, lost
        self.validity = validity
        self.events = []
        self.validity_sent = False

    def login(self, *args):
        return "OK", []

    def select(self, mailbox, readonly=True):
        self.events.append(("select", readonly))
        return "OK", [b"1"]

    def response(self, name):
        if self.validity_sent:
            return name, [None]
        self.validity_sent = True
        return name, [self.validity]

    def uid(self, command, *args):
        self.events.append((command, *args))
        if command == "store":
            if self.reject:
                return "NO", []
            self.read = args[1].startswith("+")
            if self.lost:
                raise OSError("connection lost after STORE")
            return "OK", []
        if self.vanished:
            return "OK", [None]
        flags = b"\\Flagged \\Answered" + (b" \\Seen" if self.read else b"")
        return "OK", [(b"1 (UID 7 FLAGS (" + flags + b") BODY[] {100}", _raw_message()), b")"]

    def close(self):
        self.events.append(("CLOSE",))

    def logout(self):
        self.events.append(("LOGOUT",))


class IMAPWriteTests(unittest.TestCase):
    cfg = {"host": "imap.example.com", "port": 993, "user": "test@example.com",
           "password": "fake-secret", "mailbox": "INBOX"}

    def snapshot(self):
        return imap_tools._status_snapshot(FakeServer(), 7)

    def test_seen_only_and_no_expunge_on_write_connection(self):
        for read in (True, False):
            server = FakeServer()
            server.read = not read
            snapshot_server = FakeServer()
            snapshot_server.read = not read
            snapshot = imap_tools._status_snapshot(snapshot_server, 7)
            with patch.object(imap_tools.imaplib, "IMAP4_SSL", return_value=server):
                result = imap_tools.apply_read_state(snapshot, read, self.cfg)
            self.assertEqual(result["status"], "success")
            self.assertIn(("select", False), server.events)
            self.assertIn(("store", "7", "+FLAGS.SILENT" if read else "-FLAGS.SILENT", "(\\Seen)"), server.events)
            self.assertNotIn(("CLOSE",), server.events)
            self.assertIn(("LOGOUT",), server.events)

    def test_rejected_unknown_deleted_and_uidvalidity_change(self):
        for server, expected in [(FakeServer(reject=True), "failed"),
                                 (FakeServer(lost=True), "unknown"),
                                 (FakeServer(validity=b"456"), "stale")]:
            with patch.object(imap_tools.imaplib, "IMAP4_SSL", return_value=server):
                result = imap_tools.apply_read_state(self.snapshot(), True, self.cfg)
            self.assertEqual(result["status"], expected)
            self.assertLessEqual(sum(e[0] == "store" for e in server.events), 1)
            if expected == "stale":
                self.assertFalse(any(e[0] == "store" for e in server.events))
        server = FakeServer(vanished=True)
        with patch.object(imap_tools.imaplib, "IMAP4_SSL", return_value=server):
            with self.assertRaises(RuntimeError):
                imap_tools.apply_read_state(self.snapshot(), True, self.cfg)
        self.assertFalse(any(e[0] == "store" for e in server.events))


if __name__ == "__main__":
    unittest.main()
