"""本地 Memory Manager —— 用 SQLite 落地，不依赖任何外部服务。

四类记忆（存在 agent_memory.db）：
  1. 对话记忆 conversational  —— 每轮问答原文，按 session 分组；
  2. 长期事实 facts          —— 用户偏好、稳定信息（跨会话保留）；
  3. 摘要记忆 summaries      —— 旧对话压缩后的摘要（卸载上下文用）；
  4. 工具日志 tool_log       —— 工具调用的输入/输出审计。

上下文策略（"外体循环，减少占用上下文空间"）：
  - 历史全存外部 SQLite，不塞在进程里；
  - 每轮只把"最近 N 条对话 + 相关事实 + 相关摘要"拼进 prompt；
  - 超过阈值时把更早的对话压缩成一条摘要，原文标记 summarized，
    之后只带摘要不带原文 —— 这就是上下文卸载。
"""

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_memory.db")


class MemoryManager:
    def __init__(self, db_path: str = DB_PATH, recent_n: int = 6, max_chars: int = 4000):
        self.db_path = db_path
        self.recent_n = recent_n      # 最近几轮对话进上下文
        self.max_chars = max_chars    # 上下文字符预算（≈token 控制）
        self._init_tables()

    # ---------------------------------------------------------------- 建表
    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_tables(self) -> None:
        conn = self._conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS conversational (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                summarized INTEGER NOT NULL DEFAULT 0,
                ts TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session TEXT NOT NULL,
                content TEXT NOT NULL,
                ts TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session TEXT NOT NULL,
                content TEXT NOT NULL,
                cover_from INTEGER NOT NULL,
                cover_to INTEGER NOT NULL,
                ts TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tool_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session TEXT NOT NULL,
                tool TEXT NOT NULL,
                args TEXT NOT NULL,
                result TEXT NOT NULL,
                ts TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_conv_session ON conversational(session, id);
            CREATE INDEX IF NOT EXISTS idx_fact_session ON facts(session);
            CREATE INDEX IF NOT EXISTS idx_sum_session ON summaries(session);
        """)
        conn.commit()
        conn.close()

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ---------------------------------------------------------------- 写入
    def add_message(self, role: str, content: str, session: str) -> None:
        """记一轮对话（role: user / assistant）。"""
        conn = self._conn()
        conn.execute(
            "INSERT INTO conversational (session,role,content,ts) VALUES (?,?,?,?)",
            (session, role, content, self._now()),
        )
        conn.commit()
        conn.close()

    def add_fact(self, content: str, session: str = "global") -> None:
        """记一条长期事实（跨会话）。"""
        conn = self._conn()
        conn.execute(
            "INSERT INTO facts (session,content,ts) VALUES (?,?,?)",
            (session, content, self._now()),
        )
        conn.commit()
        conn.close()

    def log_tool(self, tool: str, args: Any, result: Any, session: str) -> None:
        """记一次工具调用（审计 / 按需检索）。"""
        conn = self._conn()
        conn.execute(
            "INSERT INTO tool_log (session,tool,args,result,ts) VALUES (?,?,?,?,?)",
            (session, tool, json.dumps(args, ensure_ascii=False)[:800],
             str(result)[:1500], self._now()),
        )
        conn.commit()
        conn.close()

    def add_summary(self, content: str, cover_from: int, cover_to: int, session: str) -> None:
        """记一条压缩摘要，标明它覆盖了哪些对话 id。"""
        conn = self._conn()
        conn.execute(
            "INSERT INTO summaries (session,content,cover_from,cover_to,ts) VALUES (?,?,?,?,?)",
            (session, content, cover_from, cover_to, self._now()),
        )
        conn.commit()
        conn.close()

    # ---------------------------------------------------------------- 读取
    def recent_messages(self, session: str, n: Optional[int] = None) -> List[Dict[str, str]]:
        """取最近的未摘要对话（默认 recent_n 条）。"""
        n = n or self.recent_n
        conn = self._conn()
        rows = conn.execute(
            "SELECT role,content FROM conversational "
            "WHERE session=? AND summarized=0 ORDER BY id DESC LIMIT ?",
            (session, n),
        ).fetchall()
        conn.close()
        return [dict(r) for r in reversed(rows)]

    def facts(self, session: str = "global", limit: int = 20) -> List[str]:
        """取长期事实（全局 + 本会话）。"""
        conn = self._conn()
        rows = conn.execute(
            "SELECT content FROM facts WHERE session IN ('global',?) "
            "ORDER BY id DESC LIMIT ?",
            (session, limit),
        ).fetchall()
        conn.close()
        return [r["content"] for r in rows]

    def summaries(self, session: str, limit: int = 5) -> List[str]:
        conn = self._conn()
        rows = conn.execute(
            "SELECT content FROM summaries WHERE session=? ORDER BY id DESC LIMIT ?",
            (session, limit),
        ).fetchall()
        conn.close()
        return [r["content"] for r in rows]

    def unsent_tool_logs(self, session: str, limit: int = 10) -> List[Dict[str, Any]]:
        conn = self._conn()
        rows = conn.execute(
            "SELECT tool,args,result FROM tool_log WHERE session=? ORDER BY id DESC LIMIT ?",
            (session, limit),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- 上下文构建与卸载
    def build_context(self, session: str) -> str:
        """拼出本轮要注入 prompt 的记忆文本（受 max_chars 预算约束）。"""
        parts: List[str] = []

        summary_list = self.summaries(session)
        if summary_list:
            parts.append("【历史摘要】\n" + "\n".join("- " + s for s in summary_list))

        fact_list = self.facts(session)
        if fact_list:
            parts.append("【已知信息】\n" + "\n".join("- " + f for f in fact_list))

        recent = self.recent_messages(session)
        if recent:
            lines = ["%s: %s" % ("用户" if m["role"] == "user" else "助手", m["content"])
                     for m in recent]
            parts.append("【最近对话】\n" + "\n".join(lines))

        text = "\n\n".join(parts)
        if len(text) > self.max_chars:
            # 超预算：裁掉最近对话里最早的部分，保住摘要和事实
            text = text[-self.max_chars:]
        return text

    def offload_if_needed(self, session: str, sum_fn) -> bool:
        """上下文超阈值时，把较早的对话压缩成摘要并标记原文。

        sum_fn: 接收对话文本、返回摘要文本的函数（由外部注入，可用 LLM 或简单截断）。
        返回是否发生了卸载。
        """
        conn = self._conn()
        rows = conn.execute(
            "SELECT id,role,content FROM conversational "
            "WHERE session=? AND summarized=0 ORDER BY id ASC",
            (session,),
        ).fetchall()

        # 保留最近 recent_n 条不摘要，其余打包
        keep = self.recent_n
        old = rows[:-keep] if len(rows) > keep else []
        conn.close()
        if not old:
            return False

        text = "\n".join("%s: %s" % (r["role"], r["content"]) for r in old)
        summary = sum_fn(text)
        self.add_summary(summary, old[0]["id"], old[-1]["id"], session)

        conn = self._conn()
        conn.executemany(
            "UPDATE conversational SET summarized=1 WHERE id=?",
            [(r["id"],) for r in old],
        )
        conn.commit()
        conn.close()
        return True

    # ---------------------------------------------------------------- 管理
    def clear_session(self, session: str) -> None:
        """清空某个会话的全部记忆。"""
        conn = self._conn()
        for table in ("conversational", "facts", "summaries", "tool_log"):
            conn.execute("DELETE FROM %s WHERE session=?" % table, (session,))
        conn.commit()
        conn.close()

    def stats(self, session: str) -> Dict[str, int]:
        conn = self._conn()
        out = {}
        for table in ("conversational", "facts", "summaries", "tool_log"):
            out[table] = conn.execute(
                "SELECT COUNT(*) FROM %s WHERE session=?" % table, (session,)
            ).fetchone()[0]
        conn.close()
        return out
