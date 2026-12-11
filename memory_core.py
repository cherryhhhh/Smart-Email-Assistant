"""记忆系统核心：稳定 ID、引用注册表、对象模型。

所有领域对象都有稳定 ID（形如 mail:xxx / person:xxx），
统一登记到引用注册表，其他记忆只存 ID 不存冗余文本。
"""

import json
import uuid
from datetime import datetime
from typing import Any, Dict, Optional


def new_id(kind: str) -> str:
    """生成稳定、全局唯一的对象 ID。"""
    return "%s:%s" % (kind, uuid.uuid4().hex[:12])


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def loads(text: str, default: Any = None) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return default


# 对象类型 → 前缀
KINDS = {
    "mail": "邮件",
    "thread": "线程",
    "person": "联系人",
    "calendar": "日历事件",
    "task": "任务",
    "draft": "草稿",
}


class RefRegistry:
    """引用注册表：所有对象的稳定 ID → 类型 + 摘要 + 原始数据。

    其他记忆模块只存 ID，通过这里解析到完整对象，
    避免同一份数据在多处冗余、改一处不同步。
    """

    def __init__(self, conn):
        self.conn = conn
        self._init()

    def _init(self) -> None:
        existing = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='refs'"
        ).fetchone()
        if existing:
            columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(refs)")}
            if "session" not in columns:
                # 旧版本对象没有会话归属。迁移到 legacy 命名空间，避免自动暴露给
                # 任意新会话，同时保留原数据以便显式查看或迁移。
                self.conn.executescript("""
                    ALTER TABLE refs RENAME TO refs_legacy;
                    CREATE TABLE refs (
                        session TEXT NOT NULL,
                        id TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL,
                        data TEXT NOT NULL,
                        created TEXT NOT NULL,
                        updated TEXT NOT NULL,
                        PRIMARY KEY(session,id)
                    );
                    INSERT INTO refs(session,id,kind,title,data,created,updated)
                        SELECT 'legacy',id,kind,title,data,created,updated FROM refs_legacy;
                    DROP TABLE refs_legacy;
                """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS refs (
                session TEXT NOT NULL,
                id TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                data TEXT NOT NULL,
                created TEXT NOT NULL,
                updated TEXT NOT NULL,
                PRIMARY KEY(session,id)
            )
        """)
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_refs_session_kind ON refs(session,kind)"
        )
        self.conn.commit()

    def put(self, kind: str, title: str, data: Dict[str, Any],
            stable_id: Optional[str] = None, session: str = "global") -> str:
        """登记一个对象。stable_id 可外部指定（如 IMAP UID），否则自动生成。"""
        oid = stable_id or new_id(kind)
        ts = now()
        self.conn.execute("""
            INSERT INTO refs (session,id,kind,title,data,created,updated)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(session,id) DO UPDATE SET
                kind=excluded.kind, title=excluded.title,
                data=excluded.data, updated=excluded.updated
        """, (session, oid, kind, title, dumps(data), ts, ts))
        self.conn.commit()
        return oid

    def get(self, oid: str, session: str = "global") -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT id,kind,title,data,created,updated FROM refs "
            "WHERE session=? AND id=?", (session, oid)
        ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"], "kind": row["kind"], "title": row["title"],
            "data": loads(row["data"], {}),
            "created": row["created"], "updated": row["updated"],
        }

    def resolve_many(self, ids: list, session: str = "global") -> list:
        """批量解析 ID → 对象（按传入顺序）。"""
        objects = [self.get(i, session=session) for i in ids]
        return [obj for obj in objects if obj]

    def by_kind(self, kind: str, limit: int = 50, session: str = "global") -> list:
        rows = self.conn.execute(
            "SELECT id,title FROM refs WHERE session=? AND kind=? "
            "ORDER BY updated DESC LIMIT ?",
            (session, kind, limit),
        ).fetchall()
        return [{"id": r["id"], "title": r["title"]} for r in rows]

    def remove(self, oid: str, session: str = "global") -> None:
        self.conn.execute("DELETE FROM refs WHERE session=? AND id=?", (session, oid))
        self.conn.commit()

    def clear_session(self, session: str) -> None:
        self.conn.execute("DELETE FROM refs WHERE session=?", (session,))
        self.conn.commit()

    def stats(self, session: str = "global") -> Dict[str, int]:
        rows = self.conn.execute(
            "SELECT kind,COUNT(*) c FROM refs WHERE session=? GROUP BY kind",
            (session,),
        ).fetchall()
        return {r["kind"]: r["c"] for r in rows}
