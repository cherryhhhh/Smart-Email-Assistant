"""本地邮件后端：SQLite 存储 + 工具函数。

每个函数包装一个邮件操作，返回紧凑 JSON 字符串，方便 aisuite 回灌给 LLM。
邮箱初始为空——不再预置任何演示邮件；
用真实邮箱请在 .env 配 IMAP（此时走 imap_tools.py），
或手动往 emails.db 插入数据。
"""

import json
import hashlib
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "emails.db")

# 不预置任何演示邮件，邮箱初始为空。
# 真实邮箱走 imap_tools.py（.env 配 IMAP_HOST / IMAP_USER / IMAP_PASSWORD）。


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """只建表，不填充任何演示数据。"""
    conn = _conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS emails (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender TEXT NOT NULL,
            recipient TEXT NOT NULL,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            read INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


def _rows_to_json(rows: List[sqlite3.Row]) -> str:
    data = []
    for r in rows:
        d = dict(r)
        d["read"] = bool(d["read"])
        data.append(d)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _one_to_json(row: Optional[sqlite3.Row], not_found: str = "Email not found") -> str:
    if row is None:
        return json.dumps({"error": not_found}, ensure_ascii=False)
    d = dict(row)
    d["read"] = bool(d["read"])
    return json.dumps(d, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 读操作
def list_all_emails():
    """List all emails, newest first."""
    init_db()
    conn = _conn()
    rows = conn.execute("SELECT * FROM emails ORDER BY timestamp DESC").fetchall()
    conn.close()
    return _rows_to_json(rows)


def list_unread_emails():
    """List only unread emails."""
    init_db()
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM emails WHERE read=0 ORDER BY timestamp DESC"
    ).fetchall()
    conn.close()
    return _rows_to_json(rows)


def search_emails(query: str):
    """Search emails by keyword in subject, body, or sender.

    Args:
        query: Keyword to search for.
    """
    init_db()
    conn = _conn()
    like = "%" + query + "%"
    rows = conn.execute(
        "SELECT * FROM emails WHERE subject LIKE ? OR body LIKE ? OR sender LIKE ? "
        "ORDER BY timestamp DESC",
        (like, like, like),
    ).fetchall()
    conn.close()
    return _rows_to_json(rows)


def filter_emails(recipient: str = "", start_date: str = "", end_date: str = ""):
    """Filter emails by recipient and/or date range.

    Args:
        recipient: Recipient email address to match exactly (empty means any).
        start_date: Earliest timestamp (ISO format, empty means no lower bound).
        end_date: Latest timestamp (ISO format, empty means no upper bound).
    """
    init_db()
    clauses, params = [], []
    if recipient:
        clauses.append("recipient = ?")
        params.append(recipient)
    if start_date:
        clauses.append("timestamp >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("timestamp <= ?")
        params.append(end_date)
    sql = "SELECT * FROM emails"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY timestamp DESC"
    conn = _conn()
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return _rows_to_json(rows)


def get_email(email_id: int):
    """Fetch a specific email by ID.

    Args:
        email_id: Numeric ID of the email.
    """
    init_db()
    conn = _conn()
    row = conn.execute("SELECT * FROM emails WHERE id=?", (email_id,)).fetchone()
    conn.close()
    return _one_to_json(row)


def search_unread_from_sender(sender: str):
    """Return unread emails from a given sender.

    Args:
        sender: Sender email address.
    """
    init_db()
    conn = _conn()
    rows = conn.execute(
        "SELECT * FROM emails WHERE sender=? AND read=0 ORDER BY timestamp DESC",
        (sender,),
    ).fetchall()
    conn.close()
    return _rows_to_json(rows)


# ---------------------------------------------------------------- 写操作
def _status_snapshot(row):
    if row is None:
        raise ValueError("目标邮件不存在。")
    data = dict(row)
    read = bool(data.pop("read"))
    identity = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {**data, "read": read, "identity": identity, "body": data["body"][:500]}


def preview_read_state(email_id: int):
    if type(email_id) is not int or email_id <= 0:
        raise ValueError("邮件编号必须是正整数。")
    init_db()
    conn = _conn()
    try:
        return _status_snapshot(conn.execute("SELECT * FROM emails WHERE id=?", (email_id,)).fetchone())
    finally:
        conn.close()


def apply_read_state(snapshot, read: bool):
    conn = _conn()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _status_snapshot(conn.execute(
                "SELECT * FROM emails WHERE id=?", (snapshot["id"],)
            ).fetchone())
            if (current["identity"], current["read"]) != (snapshot["identity"], snapshot["read"]):
                return {"status": "stale", "message": "邮件身份或状态已变化，请重新申请并确认。"}
            conn.execute("UPDATE emails SET read=? WHERE id=?", (int(read), snapshot["id"]))
        return {"status": "success", "message": "已标记为%s。" % ("已读" if read else "未读")}
    finally:
        conn.close()


def mark_email_as_read(email_id: int):
    """Mark an email as read.

    Args:
        email_id: Numeric ID of the email.
    """
    init_db()
    conn = _conn()
    cur = conn.execute("UPDATE emails SET read=1 WHERE id=?", (email_id,))
    conn.commit()
    conn.close()
    return json.dumps({"success": cur.rowcount > 0, "id": email_id, "read": True})


def mark_email_as_unread(email_id: int):
    """Mark an email as unread.

    Args:
        email_id: Numeric ID of the email.
    """
    init_db()
    conn = _conn()
    cur = conn.execute("UPDATE emails SET read=0 WHERE id=?", (email_id,))
    conn.commit()
    conn.close()
    return json.dumps({"success": cur.rowcount > 0, "id": email_id, "read": False})


def send_email(recipient: str, subject: str, body: str):
    """Send a new simulated email.

    Args:
        recipient: Recipient email address.
        subject: Subject line.
        body: Email body text.
    """
    init_db()
    conn = _conn()
    ts = datetime.now().isoformat(timespec="seconds")
    cur = conn.execute(
        "INSERT INTO emails (sender,recipient,subject,body,timestamp,read) "
        "VALUES (?,?,?,?,?,1)",
        ("you@email.com", recipient, subject, body, ts),
    )
    conn.commit()
    new_id = cur.lastrowid
    conn.close()
    return json.dumps({"id": new_id, "sender": "you@email.com",
                       "recipient": recipient, "subject": subject,
                       "status": "sent"}, ensure_ascii=False)


def delete_email(email_id: int):
    """Delete an email by ID.

    Args:
        email_id: Numeric ID of the email to delete.
    """
    init_db()
    conn = _conn()
    cur = conn.execute("DELETE FROM emails WHERE id=?", (email_id,))
    conn.commit()
    conn.close()
    return json.dumps({"success": cur.rowcount > 0, "deleted_id": email_id})


def reset_database():
    """清空本地邮件表（不填充任何演示数据）。"""
    conn = _conn()
    conn.execute("DROP TABLE IF EXISTS emails")
    conn.commit()
    conn.close()
    init_db()
    return json.dumps({"status": "reset", "count": 0})
