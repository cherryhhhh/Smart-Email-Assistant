"""IMAP 只读工具的离线回归测试，不连接真实邮箱。"""

import json
import unittest
from email.message import EmailMessage
from unittest.mock import patch

import imap_tools


def _raw_message() -> bytes:
    msg = EmailMessage()
    msg["From"] = "sender@example.com"
    msg["To"] = "user@example.com"
    msg["Subject"] = "回归测试"
    msg["Date"] = "Thu, 11 Dec 2026 10:00:00 +0800"
    msg.set_content("正文")
    return msg.as_bytes()


class FakeIMAP:
    def __init__(self):
        self.calls = []

    def uid(self, command, *args):
        self.calls.append((command, args))
        if command == "search":
            criterion = args[-1]
            if isinstance(criterion, bytes) and criterion.startswith(b"TEXT"):
                return "OK", [b"303"]
            return "OK", [b"101" if criterion == "UNSEEN" else b"101 202"]
        uid = str(args[0])
        seen = b"\\Seen" if uid == "202" else b""
        raw = _raw_message()
        meta = b"1 (UID " + uid.encode() + b" FLAGS (" + seen + b") BODY[] {" + str(len(raw)).encode() + b"}"
        return "OK", [(meta, raw), b")"]


class ImapToolsTests(unittest.TestCase):
    def test_common_email_host_is_inferred(self):
        self.assertEqual(imap_tools.guess_imap_host("user@qq.com"), "imap.qq.com")
        self.assertEqual(
            imap_tools.guess_imap_host("user@outlook.com"),
            "outlook.office365.com",
        )
        self.assertEqual(imap_tools.guess_imap_host("user@company.test"), "")

    def test_connection_only_logs_in_and_selects_readonly(self):
        events = []

        class FakeSSL:
            def __init__(self, host, port, timeout):
                events.append(("connect", host, port, timeout))

            def login(self, user, password):
                events.append(("login", user, password))
                return "OK", []

            def select(self, mailbox, readonly=False):
                events.append(("select", mailbox, readonly))
                return "OK", [b"0"]

            def close(self):
                events.append(("close",))

            def logout(self):
                events.append(("logout",))

        config = {
            "host": "imap.example.com", "port": 993,
            "user": "u@example.com", "password": "secret", "mailbox": "INBOX",
        }
        with patch.object(imap_tools.imaplib, "IMAP4_SSL", FakeSSL):
            info = imap_tools.test_connection(config)

        self.assertEqual(info["user"], "u@example.com")
        self.assertIn(("select", "INBOX", True), events)
        self.assertFalse(any(event[0] in ("fetch", "search") for event in events))

    def test_fetch_parses_message_and_seen_flag(self):
        mail = FakeIMAP()
        item = imap_tools._fetch(mail, "202")
        self.assertEqual(item["id"], 202)
        self.assertEqual(item["subject"], "回归测试")
        self.assertTrue(item["read"])
        self.assertEqual(mail.calls[0][0], "fetch")

    def test_unread_uses_server_side_unseen_and_uid(self):
        mail = FakeIMAP()
        original = imap_tools._Conn

        class FakeConn:
            def __init__(self, config=None):
                self.config = config

            def __enter__(self):
                return mail

            def __exit__(self, *_):
                return None

        try:
            imap_tools._Conn = FakeConn
            items = json.loads(imap_tools.list_unread_emails())
        finally:
            imap_tools._Conn = original

        self.assertEqual([item["id"] for item in items], [101])
        self.assertIn(("search", (None, "UNSEEN")), mail.calls)

    def test_uid_results_are_limited(self):
        mail = FakeIMAP()
        self.assertEqual(imap_tools._uids(mail, limit=1), ["202"])

    def test_html_only_body_becomes_text(self):
        msg = EmailMessage()
        msg.set_content("<p>你好<br>世界 &amp; 邮件</p>", subtype="html")
        body = imap_tools._body(msg)
        self.assertIn("你好", body)
        self.assertIn("世界 & 邮件", body)
        self.assertNotIn("<p>", body)

    def test_keyword_search_uses_server_side_full_mailbox_search(self):
        mail = FakeIMAP()
        uids = imap_tools._search_uids(mail, "预算")
        self.assertEqual(uids, ["303"])
        command, args = mail.calls[0]
        self.assertEqual(command, "search")
        self.assertEqual(args[0], "UTF-8")
        self.assertIn("预算".encode("utf-8"), args[1])


if __name__ == "__main__":
    unittest.main()
