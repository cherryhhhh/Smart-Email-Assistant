"""真实邮箱查询与人工确认后的状态修改（IMAP）。

设计原则：
  1. 查询使用 readonly=True + BODY.PEEK[]；仅人工确认后修改 Seen 标志。
  2. 接口与 email_tools.py 一致（返回 JSON 字符串），agent 代码可无缝切换。
  3. 兼容 Python 3.9（用 typing 模块，不用 X | None / dict[...]）。

配置：在 .env 里填以下四项启用真实邮箱（QQ/163/Gmail 需在邮箱设置里开 IMAP 并拿授权码）：
  IMAP_HOST=imap.qq.com
  IMAP_PORT=993
  IMAP_USER=你的邮箱地址
  IMAP_PASSWORD=授权码（不是登录密码）
  IMAP_MAILBOX=INBOX
"""

import email
import hashlib
import html
import imaplib
import json
import os
import re
from email.header import decode_header, make_header
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

load_dotenv()

MAX_EMAILS = max(1, int(os.getenv("IMAP_MAX_EMAILS", "50")))
IMAP_TIMEOUT = max(3.0, float(os.getenv("IMAP_TIMEOUT", "20")))

COMMON_IMAP_HOSTS = {
    "qq.com": "imap.qq.com",
    "foxmail.com": "imap.qq.com",
    "163.com": "imap.163.com",
    "126.com": "imap.126.com",
    "yeah.net": "imap.yeah.net",
    "gmail.com": "imap.gmail.com",
    "outlook.com": "outlook.office365.com",
    "hotmail.com": "outlook.office365.com",
    "live.com": "outlook.office365.com",
    "icloud.com": "imap.mail.me.com",
    "me.com": "imap.mail.me.com",
    "sina.com": "imap.sina.com",
}


def guess_imap_host(address: str) -> str:
    """根据常见邮箱域名推断服务器，未知企业邮箱返回空字符串。"""
    domain = address.rsplit("@", 1)[-1].lower().strip() if "@" in address else ""
    return COMMON_IMAP_HOSTS.get(domain, "")


def _config(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = {
        "host": os.getenv("IMAP_HOST", ""),
        "port": int(os.getenv("IMAP_PORT", "993")),
        "user": os.getenv("IMAP_USER", ""),
        "password": os.getenv("IMAP_PASSWORD", ""),
        "mailbox": os.getenv("IMAP_MAILBOX", "INBOX"),
    }
    if overrides:
        cfg.update({k: v for k, v in overrides.items() if k in cfg})
    cfg["host"] = str(cfg["host"]).strip()
    cfg["user"] = str(cfg["user"]).strip()
    cfg["password"] = str(cfg["password"])
    cfg["mailbox"] = str(cfg["mailbox"] or "INBOX").strip()
    try:
        cfg["port"] = int(cfg["port"])
    except (TypeError, ValueError):
        raise ValueError("IMAP 端口必须是数字。")
    return cfg


def is_configured(config: Optional[Dict[str, Any]] = None) -> bool:
    """是否配置了真实邮箱（四项齐全才算）。"""
    cfg = _config(config)
    return bool(cfg["host"] and cfg["user"] and cfg["password"])


class _Conn:
    """上下文管理器：连接 → 只读选中邮箱 → 用完关闭。"""

    def __init__(self, config: Optional[Dict[str, Any]] = None, readonly: bool = True):
        self.mail: Optional[imaplib.IMAP4_SSL] = None
        self.config = config
        self.readonly = readonly

    def __enter__(self) -> imaplib.IMAP4_SSL:
        cfg = _config(self.config)
        if not is_configured(cfg):
            raise RuntimeError(
                "未配置真实邮箱。请在 .env 填 IMAP_HOST / IMAP_USER / IMAP_PASSWORD。"
            )
        self.mail = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=IMAP_TIMEOUT)
        try:
            typ, _ = self.mail.login(cfg["user"], cfg["password"])
            if typ != "OK":
                raise RuntimeError("IMAP 登录失败，请检查邮箱账号和授权码。")
            # readonly=True 是只读的第一道保险
            typ, _ = self.mail.select(cfg["mailbox"], readonly=self.readonly)
            if typ != "OK":
                raise RuntimeError("无法以请求的权限打开邮箱文件夹。")
            return self.mail
        except Exception:
            try:
                self.mail.logout()
            except Exception:
                pass
            raise

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.mail:
            # 可写邮箱不能使用 CLOSE：它会永久清除其他客户端标记 Deleted 的邮件。
            if self.readonly:
                try:
                    self.mail.close()
                except Exception:
                    pass
            try:
                self.mail.logout()
            except Exception:
                pass


def test_connection(config: Dict[str, Any]) -> Dict[str, str]:
    """验证只读 IMAP 登录，不读取邮件正文。"""
    cfg = _config(config)
    with _Conn(cfg):
        pass
    return {"user": cfg["user"], "host": cfg["host"], "mailbox": cfg["mailbox"]}


def _decode(raw: Optional[str]) -> str:
    """解码邮件头（中文主题/发件人常见编码）。"""
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw)))
    except Exception:
        return raw


def _decode_part(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        return payload.decode("utf-8", errors="replace")


def _html_to_text(value: str) -> str:
    value = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value)
    value = re.sub(r"(?i)<br\s*/?>|</p\s*>", "\n", value)
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    return re.sub(r"[ \t]+", " ", html.unescape(value)).strip()


def _body(msg: email.message.Message) -> str:
    """优先提取纯文本正文；仅有 HTML 时转成可读文本，并忽略附件。"""
    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            if part.get_content_type() == "text/plain":
                text = _decode_part(part).strip()
                if text:
                    return text[:2000]
            if part.get_content_type() == "text/html" and not html_fallback:
                html_fallback = _html_to_text(_decode_part(part))
        return html_fallback[:2000]
    text = _decode_part(msg)
    if msg.get_content_type() == "text/html":
        text = _html_to_text(text)
    return text[:2000]


def _fetch(mail: imaplib.IMAP4_SSL, uid: str) -> Dict[str, Any]:
    """按稳定 UID 抓一封邮件。BODY.PEEK[] 保证读取后仍保持未读状态。"""
    typ, data = mail.uid("fetch", str(uid), "(BODY.PEEK[] FLAGS)")
    if typ != "OK" or not data or not isinstance(data[0], tuple):
        return {"id": uid, "error": "fetch failed"}

    raw = data[0][1]
    # FLAGS 位于 fetch 元数据（tuple 的第 1 项）中，不在 data[1] 的结束括号里。
    meta = data[0][0].decode(errors="replace")

    msg = BytesParser().parsebytes(raw)
    date_str = msg.get("Date", "")
    try:
        dt = parsedate_to_datetime(date_str)
        ts = dt.isoformat(timespec="seconds")
    except Exception:
        ts = date_str

    return {
        "id": int(uid) if str(uid).isdigit() else uid,
        "sender": _decode(msg.get("From", "")),
        "recipient": _decode(msg.get("To", "")),
        "subject": _decode(msg.get("Subject", "")),
        "body": _body(msg),
        "timestamp": ts,
        "read": "\\Seen" in meta,
    }


def _uids(mail: imaplib.IMAP4_SSL, criterion: str = "ALL",
          limit: int = MAX_EMAILS) -> List[str]:
    """按最新优先返回稳定 UID。"""
    typ, data = mail.uid("search", None, criterion)
    if typ != "OK" or not data or not data[0]:
        return []
    return [value.decode() for value in data[0].split()[::-1][:limit]]


def _search_uids(mail: imaplib.IMAP4_SSL, query: str,
                 limit: int = MAX_EMAILS) -> List[str]:
    """让服务器搜索整个邮箱；不支持 UTF-8 搜索时返回空列表供调用方回退。"""
    escaped = query.replace("\\", "\\\\").replace('"', '\\"')
    criterion = ('TEXT "%s"' % escaped).encode("utf-8")
    try:
        typ, data = mail.uid("search", "UTF-8", criterion)
    except (imaplib.IMAP4.error, UnicodeError):
        return []
    if typ != "OK" or not data or not data[0]:
        return []
    return [value.decode() for value in data[0].split()[::-1][:limit]]


def _all(mail: imaplib.IMAP4_SSL) -> List[Dict[str, Any]]:
    """取所有邮件的 dict 列表（最新在前，ID 使用稳定 UID）。"""
    return [_fetch(mail, uid) for uid in _uids(mail)]


def _json(items: List[Dict[str, Any]]) -> str:
    return json.dumps(items, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 只读工具（与 email_tools 同名同参）
def list_all_emails(config: Optional[Dict[str, Any]] = None):
    """列出最近的邮件，最新的排在前面（默认最多 50 封）。"""
    with _Conn(config) as mail:
        return _json(_all(mail))


def list_unread_emails(config: Optional[Dict[str, Any]] = None):
    """列出最近的未读邮件（默认最多 50 封）。"""
    with _Conn(config) as mail:
        return _json([_fetch(mail, uid) for uid in _uids(mail, "UNSEEN")])


def search_emails(query: str, config: Optional[Dict[str, Any]] = None):
    """按关键词搜索邮件，匹配主题、正文或发件人。

    Args:
        query: 要搜索的关键词。
    """
    q = query.lower()
    with _Conn(config) as mail:
        server_uids = _search_uids(mail, query)
        candidates = ([_fetch(mail, uid) for uid in server_uids]
                      if server_uids else _all(mail))
        hits = [
            m for m in candidates
            if q in m.get("subject", "").lower()
            or q in m.get("body", "").lower()
            or q in m.get("sender", "").lower()
        ]
        return _json(hits)


def filter_emails(recipient: str = "", start_date: str = "", end_date: str = "",
                  config: Optional[Dict[str, Any]] = None):
    """按收件人和日期范围筛选邮件。

    Args:
        recipient: 收件人邮箱地址，留空表示不限。
        start_date: 最早日期（YYYY-MM-DD），留空表示不限。
        end_date: 最晚日期（YYYY-MM-DD），留空表示不限。
    """
    with _Conn(config) as mail:
        items = _all(mail)
    if recipient:
        items = [m for m in items if recipient.lower() in m.get("recipient", "").lower()]
    if start_date:
        items = [m for m in items if m.get("timestamp", "") >= start_date]
    if end_date:
        items = [m for m in items if m.get("timestamp", "") <= end_date + "z"]
    return _json(items)


def get_email(email_id: int, config: Optional[Dict[str, Any]] = None):
    """按稳定 UID 读取一封邮件的完整内容。

    Args:
        email_id: 邮件的数字 UID。
    """
    with _Conn(config) as mail:
        return json.dumps(_fetch(mail, str(email_id)), ensure_ascii=False, indent=2)


def _status_snapshot(mail, email_id: int, validity=None) -> Dict[str, Any]:
    """在同一连接读取身份与状态，用于确认前预览及确认后校验。"""
    if type(email_id) is not int or email_id <= 0:
        raise ValueError("邮件编号必须是正整数。")
    if validity is None:
        _, validity = mail.response("UIDVALIDITY")
    if not validity or not validity[0]:
        raise RuntimeError("邮箱未提供 UIDVALIDITY，无法安全修改状态。")
    typ, data = mail.uid("fetch", str(email_id), "(UID FLAGS BODY.PEEK[])")
    if typ != "OK" or not data:
        raise RuntimeError("无法读取目标邮件。")
    payload = next((item for item in data if isinstance(item, tuple)), None)
    if payload is None:
        raise RuntimeError("目标邮件已不存在。")
    raw = payload[1]
    metadata = b" ".join(item[0] if isinstance(item, tuple) else item
                         for item in data if isinstance(item, (tuple, bytes)))
    flags = imaplib.ParseFlags(metadata)
    msg = BytesParser().parsebytes(raw)
    return {
        "id": email_id, "sender": _decode(msg.get("From", "")),
        "subject": _decode(msg.get("Subject", "")), "timestamp": msg.get("Date", ""),
        "body": _body(msg)[:500], "read": b"\\Seen" in flags,
        "uidvalidity": validity,
        "identity": str(validity[0]) + ":" + hashlib.sha256(raw).hexdigest(),
    }


def preview_read_state(email_id: int, config: Dict[str, Any]) -> Dict[str, Any]:
    with _Conn(config) as mail:
        return _status_snapshot(mail, email_id)


def apply_read_state(snapshot: Dict[str, Any], read: bool,
                     config: Dict[str, Any]) -> Dict[str, Any]:
    """只供确认控制器调用，绝不注册为模型工具。只增减 Seen，不替换其他标志。"""
    with _Conn(config, readonly=False) as mail:
        current = _status_snapshot(mail, snapshot["id"])
        if (current["identity"], current["read"]) != (snapshot["identity"], snapshot["read"]):
            return {"status": "stale", "message": "邮件身份或状态已变化，请重新申请并确认。"}
        try:
            typ, _ = mail.uid("store", str(snapshot["id"]),
                              "+FLAGS.SILENT" if read else "-FLAGS.SILENT", "(\\Seen)")
            if typ != "OK":
                return {"status": "failed", "message": "服务器拒绝修改，可能没有写入权限。"}
            after = _status_snapshot(mail, snapshot["id"], current["uidvalidity"])
            if after["identity"] != snapshot["identity"] or after["read"] != read:
                raise RuntimeError("状态回读不一致")
        except Exception:
            # STORE 发出后断线不能推断失败，也不能自动重试。
            return {"status": "unknown", "message": "修改结果暂无法核实，请重新查询邮件状态；未自动重试。"}
        return {"status": "success", "message": "已标记为%s。" % ("已读" if read else "未读")}


def search_unread_from_sender(sender: str, config: Optional[Dict[str, Any]] = None):
    """查找某个发件人发来的未读邮件。

    Args:
        sender: 发件人邮箱地址，例如 boss@example.com。
    """
    s = sender.lower()
    with _Conn(config) as mail:
        hits = [
            _fetch(mail, uid) for uid in _uids(mail, "UNSEEN")
        ]
        return _json([m for m in hits if s in m.get("sender", "").lower()])


class ReadonlyIMAPTools:
    """绑定单个用户配置的只读工具集；密码不会成为模型工具参数。"""

    def __init__(self, config: Dict[str, Any]):
        self.config = _config(config)

    def list_all_emails(self):
        """列出最近的邮件，最新优先。"""
        return list_all_emails(self.config)

    def list_unread_emails(self):
        """列出最近的未读邮件。"""
        return list_unread_emails(self.config)

    def search_emails(self, query: str):
        """按关键词搜索邮件主题、正文或发件人。

        Args:
            query: 要搜索的关键词。
        """
        return search_emails(query, self.config)

    def filter_emails(self, recipient: str = "", start_date: str = "",
                      end_date: str = ""):
        """按收件人和日期范围筛选邮件。

        Args:
            recipient: 收件人，留空表示不限。
            start_date: 最早日期 YYYY-MM-DD，留空表示不限。
            end_date: 最晚日期 YYYY-MM-DD，留空表示不限。
        """
        return filter_emails(recipient, start_date, end_date, self.config)

    def get_email(self, email_id: int):
        """按稳定 UID 读取一封邮件。

        Args:
            email_id: 邮件数字 UID。
        """
        return get_email(email_id, self.config)

    def search_unread_from_sender(self, sender: str):
        """查找指定发件人的未读邮件。

        Args:
            sender: 发件人邮箱地址。
        """
        return search_unread_from_sender(sender, self.config)
