"""统一记忆接口 MemoryManager：对话、事实、检索、摘要与工具审计。
"""

import hashlib
import math
import os
import re
import sqlite3
from typing import Any, Dict, List, Optional

from memory_core import RefRegistry, dumps, loads, new_id, now

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 沿用主程序现有数据库文件名，避免升级后看不到历史记忆。
DB_PATH = os.path.join(BASE_DIR, "agent_memory_v2.db")

__all__ = ["MemoryManager", "DB_PATH"]

class MemoryManager:
    def __init__(self, db_path: str = DB_PATH, recent_n: int = 6,
                 max_chars: int = 3500, vector_dim: int = 64):
        self.db_path = db_path
        self.recent_n = recent_n
        self.max_chars = max_chars
        self.vector_dim = vector_dim
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.refs = RefRegistry(self.conn)
        self._init_tables()

    def close(self) -> None:
        """显式释放数据库连接；重复调用安全。"""
        if self.conn is not None:
            self.conn.close()
            self.conn = None

    # ================================================================ 建表
    def _init_tables(self) -> None:
        c = self.conn
        c.executescript("""
        -- 1. 工作记忆：每个 session 一行 JSON（焦点/指代栈/未完成动作）
        CREATE TABLE IF NOT EXISTS working_memory (
            session TEXT PRIMARY KEY,
            focus TEXT,
            refs_stack TEXT,
            pending TEXT,
            updated TEXT
        );
        -- 2. 会话状态
        CREATE TABLE IF NOT EXISTS session_state (
            session TEXT PRIMARY KEY,
            thread_id TEXT,
            draft_id TEXT,
            task TEXT,
            extra TEXT,
            updated TEXT
        );
        -- 5a. 全文检索（FTS5）
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_docs USING fts5(
            doc_id UNINDEXED, session UNINDEXED, kind UNINDEXED,
            title, body, tokenize='unicode61'
        );
        -- 5b. 向量存储（轻量 hash 嵌入，存 JSON 数组）
        CREATE TABLE IF NOT EXISTS vectors (
            doc_id TEXT PRIMARY KEY,
            session TEXT,
            kind TEXT,
            vec TEXT
        );
        -- 6. 长期事实
        CREATE TABLE IF NOT EXISTS facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT, category TEXT, content TEXT,
            confidence REAL DEFAULT 1.0, ts TEXT
        );
        -- 7. 承诺 / 工作流状态
        CREATE TABLE IF NOT EXISTS commitments (
            id TEXT PRIMARY KEY,
            session TEXT, title TEXT, due TEXT,
            status TEXT, followups INTEGER DEFAULT 0,
            note TEXT, created TEXT, updated TEXT
        );
        -- 8. 摘要（保留锚点 ID 列表）
        CREATE TABLE IF NOT EXISTS summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT, content TEXT, anchors TEXT,
            cover_from INTEGER, cover_to INTEGER, ts TEXT
        );
        -- 9. 工具日志 + 幂等
        CREATE TABLE IF NOT EXISTS tool_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT, tool TEXT, args TEXT, result TEXT,
            status TEXT, ts TEXT
        );
        CREATE TABLE IF NOT EXISTS idempotency (
            session TEXT NOT NULL,
            key TEXT NOT NULL,
            result TEXT,
            ts TEXT,
            PRIMARY KEY(session,key)
        );
        -- 10. 权限安全上下文
        CREATE TABLE IF NOT EXISTS permissions (
            session TEXT PRIMARY KEY,
            mode TEXT, allowed TEXT, denied TEXT,
            masked_fields TEXT, ts TEXT
        );
        -- 对话原文（卸载用）
        CREATE TABLE IF NOT EXISTS conversational (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session TEXT, role TEXT, content TEXT,
            summarized INTEGER DEFAULT 0, ts TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_conv ON conversational(session,id);
        """)
        # 旧版表只缺少这些扩展字段；保留原记录与 ID，重复打开不会重复迁移。
        additions = {
            "facts": {"category": "TEXT DEFAULT '其他'", "confidence": "REAL DEFAULT 1.0"},
            "summaries": {"anchors": "TEXT DEFAULT '[]'"},
            "tool_log": {"status": "TEXT DEFAULT 'ok'"},
        }
        with c:
            for table, fields in additions.items():
                columns = {r["name"] for r in c.execute("PRAGMA table_info(%s)" % table)}
                for field, definition in fields.items():
                    if field not in columns:
                        c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, field, definition))
        # 兼容旧库：旧 idempotency 只有全局 key，会造成跨会话串结果。
        idem_columns = {r["name"] for r in c.execute("PRAGMA table_info(idempotency)")}
        if "session" not in idem_columns:
            c.executescript("""
                ALTER TABLE idempotency RENAME TO idempotency_legacy;
                CREATE TABLE idempotency (
                    session TEXT NOT NULL,
                    key TEXT NOT NULL,
                    result TEXT,
                    ts TEXT,
                    PRIMARY KEY(session,key)
                );
                INSERT INTO idempotency(session,key,result,ts)
                    SELECT 'legacy',key,result,ts FROM idempotency_legacy;
                DROP TABLE idempotency_legacy;
            """)
        c.commit()

    # ================================================================ 1. 工作记忆
    def _get_json(self, table: str, session: str, fields: list) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM %s WHERE session=?" % table, (session,)
        ).fetchone()
        json_fields = {"refs_stack", "pending"}  # 只有这些列存 JSON
        default = lambda f: [] if f in json_fields else ""
        if not row:
            return {f: default(f) for f in fields}
        out = {}
        for f in fields:
            raw = row[f]
            if f in json_fields:
                out[f] = loads(raw, [])
            else:
                out[f] = raw if raw is not None else default(f)
        return out

    def get_working(self, session: str) -> Dict[str, Any]:
        return self._get_json("working_memory", session,
                              ["focus", "refs_stack", "pending"])

    def set_working(self, session: str, focus: str = None,
                    refs_stack: list = None, pending: list = None) -> None:
        cur = self.get_working(session)
        if focus is not None:
            cur["focus"] = focus
        if refs_stack is not None:
            cur["refs_stack"] = refs_stack
        if pending is not None:
            cur["pending"] = pending
        self.conn.execute("""
            INSERT INTO working_memory (session,focus,refs_stack,pending,updated)
            VALUES (?,?,?,?,?)
            ON CONFLICT(session) DO UPDATE SET
                focus=excluded.focus, refs_stack=excluded.refs_stack,
                pending=excluded.pending, updated=excluded.updated
        """, (session, cur["focus"], dumps(cur["refs_stack"]),
              dumps(cur["pending"]), now()))
        self.conn.commit()

    def push_ref(self, session: str, oid: str) -> None:
        """指代栈：把一个对象 ID 压栈（"它"/"那封邮件"指向栈顶）。"""
        w = self.get_working(session)
        stack = w["refs_stack"]
        if oid not in stack:
            stack.append(oid)
        self.set_working(session, refs_stack=stack[-10:])

    def pop_ref(self, session: str) -> Optional[str]:
        w = self.get_working(session)
        stack = w["refs_stack"]
        oid = stack.pop() if stack else None
        self.set_working(session, refs_stack=stack)
        return oid

    def add_pending(self, session: str, action: str) -> None:
        w = self.get_working(session)
        pending = w["pending"]
        if action not in pending:
            pending.append(action)
        self.set_working(session, pending=pending)

    def done_pending(self, session: str, action: str) -> None:
        w = self.get_working(session)
        self.set_working(session,
                         pending=[p for p in w["pending"] if p != action])

    # ================================================================ 2. 会话状态
    def get_session(self, session: str) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM session_state WHERE session=?", (session,)
        ).fetchone()
        if not row:
            return {"thread_id": "", "draft_id": "", "task": "", "extra": {}}
        return {
            "thread_id": row["thread_id"], "draft_id": row["draft_id"],
            "task": row["task"], "extra": loads(row["extra"], {}),
        }

    def set_session(self, session: str, thread_id: str = None, draft_id: str = None,
                    task: str = None, **extra) -> None:
        cur = self.get_session(session)
        if thread_id is not None:
            cur["thread_id"] = thread_id
        if draft_id is not None:
            cur["draft_id"] = draft_id
        if task is not None:
            cur["task"] = task
        cur["extra"].update(extra)
        self.conn.execute("""
            INSERT INTO session_state (session,thread_id,draft_id,task,extra,updated)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(session) DO UPDATE SET
                thread_id=excluded.thread_id, draft_id=excluded.draft_id,
                task=excluded.task, extra=excluded.extra, updated=excluded.updated
        """, (session, cur["thread_id"], cur["draft_id"], cur["task"],
              dumps(cur["extra"]), now()))
        self.conn.commit()

    # ================================================================ 5. 检索层
    @staticmethod
    def _embed(text: str, dim: int) -> List[float]:
        """轻量 hash 嵌入（无外部模型）：把 token hash 到向量桶，L2 归一化。

        中文处理：`\\w+` 会把连续汉字当成一个长词，导致"预算"匹配不上
        "预算报告"。所以中文额外按单字 + 相邻二元组切分，保证子串可召回。
        生产环境可换成真正的 embedding 模型，接口不变。
        """
        def tokens(s: str):
            out = []
            for seg in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", s.lower()):
                if re.match(r"[a-z0-9]", seg[0]):
                    out.append(seg)
                else:
                    out.extend(seg)                       # 单字
                    out.extend(seg[i:i + 2] for i in range(len(seg) - 1))  # 二元组
            return out

        vec = [0.0] * dim
        for tok in tokens(text):
            h = int(hashlib.md5(tok.encode()).hexdigest()[:8], 16)
            vec[h % dim] += 1.0
            vec[(h >> 8) % dim] += 0.5   # 双哈希减少碰撞
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def index(self, session: str, kind: str, title: str, body: str,
              doc_id: str = None) -> str:
        """索引一个文档到全文 + 向量层。"""
        did = doc_id or new_id("doc")
        self.conn.execute(
            "DELETE FROM fts_docs WHERE doc_id=?", (did,)
        )
        self.conn.execute(
            "INSERT INTO fts_docs (doc_id,session,kind,title,body) VALUES (?,?,?,?,?)",
            (did, session, kind, title, body),
        )
        vec = self._embed(title + " " + body, self.vector_dim)
        self.conn.execute("""
            INSERT INTO vectors (doc_id,session,kind,vec) VALUES (?,?,?,?)
            ON CONFLICT(doc_id) DO UPDATE SET
                session=excluded.session, kind=excluded.kind, vec=excluded.vec
        """, (did, session, kind, dumps(vec)))
        self.conn.commit()
        return did

    @staticmethod
    def _cosine(a: List[float], b: List[float]) -> float:
        return sum(x * y for x, y in zip(a, b))

    def search(self, query: str, session: str = None, kind: str = None,
               mode: str = "hybrid", limit: int = 5) -> List[Dict[str, Any]]:
        """统一检索：full(全文) / vector(向量) / hybrid(混合) + 元数据过滤。"""
        # 全文候选：FTS5 对中文分词不友好，先用 FTS，没命中就用 LIKE 兜底
        full_ids = set()
        if mode in ("full", "hybrid"):
            try:
                sql = "SELECT doc_id FROM fts_docs WHERE fts_docs MATCH ?"
                args: List[Any] = [query]
                if session:
                    sql += " AND session=?"
                    args.append(session)
                if kind:
                    sql += " AND kind=?"
                    args.append(kind)
                rows = self.conn.execute(sql, args).fetchall()
                full_ids = {r["doc_id"] for r in rows}
            except sqlite3.OperationalError:
                pass
            # 中文兜底：LIKE 匹配标题/正文
            if not full_ids:
                sql = "SELECT doc_id FROM fts_docs WHERE (title LIKE ? OR body LIKE ?)"
                args = ["%" + query + "%", "%" + query + "%"]
                if session:
                    sql += " AND session=?"
                    args.append(session)
                if kind:
                    sql += " AND kind=?"
                    args.append(kind)
                full_ids = {r["doc_id"] for r in self.conn.execute(sql, args)}

        # 向量候选
        vec_scores = {}
        if mode in ("vector", "hybrid"):
            qvec = self._embed(query, self.vector_dim)
            sql = "SELECT doc_id,session,kind,vec FROM vectors"
            cond, args = [], []
            if session:
                cond.append("session=?")
                args.append(session)
            if kind:
                cond.append("kind=?")
                args.append(kind)
            if cond:
                sql += " WHERE " + " AND ".join(cond)
            for r in self.conn.execute(sql, args):
                score = self._cosine(qvec, loads(r["vec"], []))
                if score > 0:
                    vec_scores[r["doc_id"]] = score

        # 汇总
        candidates = set(vec_scores) | full_ids
        if mode == "full":
            order = sorted(candidates)
        else:
            order = sorted(candidates,
                           key=lambda d: (d in full_ids) * 1.0 + vec_scores.get(d, 0.0),
                           reverse=True)

        out = []
        for did in order[:limit]:
            row = self.conn.execute(
                "SELECT session,kind,title,body FROM fts_docs WHERE doc_id=?", (did,)
            ).fetchone()
            if row:
                out.append({
                    "id": did, "session": row["session"], "kind": row["kind"],
                    "title": row["title"], "body": row["body"][:300],
                    "score": round(vec_scores.get(did, 0.0), 3),
                    "full_hit": did in full_ids,
                })
        return out

    # ================================================================ 6. 长期事实
    def add_fact(self, session: str, category: str, content: str,
                 confidence: float = 1.0) -> None:
        self.conn.execute(
            "INSERT INTO facts (session,category,content,confidence,ts) VALUES (?,?,?,?,?)",
            (session, category, content, confidence, now()),
        )
        self.conn.commit()

    def facts(self, session: str, category: str = None, limit: int = 20) -> List[str]:
        sql = "SELECT content FROM facts WHERE session IN ('global',?)"
        args: List[Any] = [session]
        if category:
            sql += " AND category=?"
            args.append(category)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [r["content"] for r in self.conn.execute(sql, args)]

    # ================================================================ 7. 承诺工作流
    def add_commitment(self, session: str, title: str, due: str = "",
                       status: str = "open", note: str = "") -> str:
        cid = new_id("commit")
        self.conn.execute("""
            INSERT INTO commitments (id,session,title,due,status,followups,note,created,updated)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (cid, session, title, due, status, 0, note, now(), now()))
        self.conn.commit()
        return cid

    def update_commitment(self, cid: str, status: str = None,
                          followup: bool = False) -> None:
        row = self.conn.execute(
            "SELECT status,followups FROM commitments WHERE id=?", (cid,)
        ).fetchone()
        if not row:
            return
        self.conn.execute("""
            UPDATE commitments SET status=?, followups=?, updated=?
            WHERE id=?
        """, (status or row["status"], row["followups"] + (1 if followup else 0),
              now(), cid))
        self.conn.commit()

    def commitments(self, session: str, status: str = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM commitments WHERE session=?"
        args: List[Any] = [session]
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY due,updated DESC"
        return [dict(r) for r in self.conn.execute(sql, args)]

    # ================================================================ 8. 摘要（带锚点）
    def add_message(self, session: str, role: str, content: str) -> None:
        self.conn.execute(
            "INSERT INTO conversational (session,role,content,ts) VALUES (?,?,?,?)",
            (session, role, content, now()),
        )
        self.conn.commit()

    def recent_messages(self, session: str, n: int = None) -> List[Dict[str, str]]:
        n = n or self.recent_n
        rows = self.conn.execute("""
            SELECT role,content FROM conversational
            WHERE session=? AND summarized=0 ORDER BY id DESC LIMIT ?
        """, (session, n)).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def add_summary(self, session: str, content: str, anchors: List[str],
                    cover_from: int, cover_to: int) -> None:
        self.conn.execute("""
            INSERT INTO summaries (session,content,anchors,cover_from,cover_to,ts)
            VALUES (?,?,?,?,?,?)
        """, (session, content, dumps(anchors), cover_from, cover_to, now()))
        self.conn.commit()

    def summaries(self, session: str, limit: int = 5) -> List[Dict[str, Any]]:
        rows = self.conn.execute("""
            SELECT content,anchors FROM summaries
            WHERE session=? ORDER BY id DESC LIMIT ?
        """, (session, limit)).fetchall()
        return [{"text": r["content"], "anchors": loads(r["anchors"], [])} for r in rows]

    def offload_if_needed(self, session: str, sum_fn, anchor_fn=None) -> bool:
        """超限压缩：旧对话 → 摘要，保留锚点（对象 ID 列表），原文标记 summarized。"""
        rows = self.conn.execute("""
            SELECT id,role,content FROM conversational
            WHERE session=? AND summarized=0 ORDER BY id ASC
        """, (session,)).fetchall()
        old = rows[:-self.recent_n] if len(rows) > self.recent_n else []
        if not old:
            return False
        text = "\n".join("%s: %s" % (r["role"], r["content"]) for r in old)
        anchors = anchor_fn(text) if anchor_fn else []
        self.add_summary(session, sum_fn(text), anchors,
                         old[0]["id"], old[-1]["id"])
        self.conn.executemany(
            "UPDATE conversational SET summarized=1 WHERE id=?",
            [(r["id"],) for r in old],
        )
        self.conn.commit()
        return True

    # ================================================================ 9. 工具日志 + 幂等
    def log_tool(self, session: str, tool: str, args: Any, result: Any,
                 status: str = "ok", idem_key: str = None) -> str:
        """记一次调用；若有 idem_key，重复调用直接返回上次结果（防重复执行）。"""
        if idem_key:
            row = self.conn.execute(
                "SELECT result FROM idempotency WHERE session=? AND key=?",
                (session, idem_key),
            ).fetchone()
            if row:
                return loads(row["result"], "")
        res = str(result)[:2000]
        self.conn.execute("""
            INSERT INTO tool_log (session,tool,args,result,status,ts)
            VALUES (?,?,?,?,?,?)
        """, (session, tool, dumps(args)[:1000], res, status, now()))
        if idem_key:
            self.conn.execute(
                "INSERT INTO idempotency (session,key,result,ts) VALUES (?,?,?,?) "
                "ON CONFLICT(session,key) DO NOTHING",
                (session, idem_key, dumps(res), now()),
            )
        self.conn.commit()
        return res

    def is_done(self, session: str, idem_key: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM idempotency WHERE session=? AND key=?",
            (session, idem_key),
        ).fetchone() is not None

    def tool_logs(self, session: str, limit: int = 10) -> List[Dict[str, Any]]:
        rows = self.conn.execute("""
            SELECT tool,args,result,status,ts FROM tool_log
            WHERE session=? ORDER BY id DESC LIMIT ?
        """, (session, limit)).fetchall()
        return [dict(r) for r in rows]

    # ================================================================ 10. 权限上下文
    def set_permissions(self, session: str, mode: str = "readonly",
                        allowed: List[str] = None, denied: List[str] = None,
                        masked_fields: List[str] = None) -> None:
        self.conn.execute("""
            INSERT INTO permissions (session,mode,allowed,denied,masked_fields,ts)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(session) DO UPDATE SET
                mode=excluded.mode, allowed=excluded.allowed,
                denied=excluded.denied, masked_fields=excluded.masked_fields,
                ts=excluded.ts
        """, (session, mode, dumps(allowed or []), dumps(denied or []),
              dumps(masked_fields or []), now()))
        self.conn.commit()

    def permissions(self, session: str) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM permissions WHERE session=?", (session,)
        ).fetchone()
        if not row:
            return {"mode": "readonly", "allowed": [], "denied": [],
                    "masked_fields": []}
        return {
            "mode": row["mode"], "allowed": loads(row["allowed"], []),
            "denied": loads(row["denied"], []),
            "masked_fields": loads(row["masked_fields"], []),
        }

    def check_allowed(self, session: str, tool_name: str) -> bool:
        p = self.permissions(session)
        if tool_name in p["denied"]:
            return False
        if p["allowed"] and tool_name not in p["allowed"]:
            return False
        if p["mode"] == "readonly" and not tool_name.startswith((
            "list_", "search_", "get_", "filter_"
        )):
            return False
        return True

    # ================================================================ 上下文构建
    def build_context(self, session: str, query: str = "") -> str:
        """组装本轮 prompt 的结构化记忆片段（受 max_chars 约束）。"""
        parts = []
        w = self.get_working(session)
        if w["focus"]:
            parts.append("【当前焦点】%s" % w["focus"])
        if w["refs_stack"]:
            resolved = self.refs.resolve_many(w["refs_stack"][-3:], session=session)
            parts.append("【指代栈】" + " > ".join(
                "%s:%s" % (o["kind"], o["title"]) for o in resolved if o
            ) or "【指代栈】（空）")
        if w["pending"]:
            parts.append("【未完成动作】" + "；".join(w["pending"]))

        s = self.get_session(session)
        if s["thread_id"]:
            parts.append("【当前线程】%s" % s["thread_id"])
        if s["draft_id"]:
            parts.append("【当前草稿】%s" % s["draft_id"])
        if s["task"]:
            parts.append("【当前任务】%s" % s["task"])

        for cat in ("偏好", "称呼", "时区", "授权", "其他"):
            fs = self.facts(session, cat, limit=3)
            if fs:
                parts.append("【长期事实·%s】%s" % (cat, "；".join(fs)))

        commits = [c for c in self.commitments(session)
                   if c["status"] in ("open", "waiting")]
        if commits:
            lines = ["- %s [%s]（截止:%s，跟进%d次）" %
                     (c["title"], c["status"], c["due"] or "未定", c["followups"])
                     for c in commits[:5]]
            parts.append("【待跟进承诺】\n" + "\n".join(lines))

        for sm in self.summaries(session, limit=3):
            anchor_note = " [锚点:%s]" % ",".join(sm["anchors"][:5]) if sm["anchors"] else ""
            parts.append("【历史摘要】%s%s" % (sm["text"][:200], anchor_note))

        if query:
            hits = self.search(query, session=session, limit=3)
            if hits:
                lines = ["- [%s] %s" % (h["kind"], h["title"]) for h in hits]
                parts.append("【检索到的相关记忆】\n" + "\n".join(lines))

        recent = self.recent_messages(session)
        if recent:
            lines = ["%s: %s" % ("用户" if m["role"] == "user" else "助手",
                                 m["content"]) for m in recent]
            parts.append("【最近对话】\n" + "\n".join(lines))

        text = "\n\n".join(parts)
        if len(text) > self.max_chars:
            # 保头保尾，砍中段（摘要和事实在前，最近对话在后）
            text = text[:self.max_chars // 2] + "\n…（中间省略）…\n" + text[-self.max_chars // 2:]
        return text

    def stats(self, session: str = None) -> Dict[str, int]:
        def count(sql, args=()):
            return self.conn.execute(sql, args).fetchone()[0]
        if session:
            return {
                "objects": count("SELECT COUNT(*) FROM refs WHERE session=?", (session,)),
                "facts": count(
                    "SELECT COUNT(*) FROM facts WHERE session IN ('global',?)", (session,)
                ),
                "commitments": count(
                    "SELECT COUNT(*) FROM commitments WHERE session=?", (session,)
                ),
                "summaries": count(
                    "SELECT COUNT(*) FROM summaries WHERE session=?", (session,)
                ),
                "tool_log": count(
                    "SELECT COUNT(*) FROM tool_log WHERE session=?", (session,)
                ),
                "indexed_docs": count(
                    "SELECT COUNT(*) FROM fts_docs WHERE session=?", (session,)
                ),
                "conversational": count(
                    "SELECT COUNT(*) FROM conversational WHERE session=?", (session,)
                ),
            }
        out = {
            "objects": count("SELECT COUNT(*) FROM refs"),
            "facts": count("SELECT COUNT(*) FROM facts"),
            "commitments": count("SELECT COUNT(*) FROM commitments"),
            "summaries": count("SELECT COUNT(*) FROM summaries"),
            "tool_log": count("SELECT COUNT(*) FROM tool_log"),
            "indexed_docs": count("SELECT COUNT(*) FROM fts_docs"),
        }
        return out

    def clear_session(self, session: str) -> None:
        for table in ("conversational", "facts", "commitments", "summaries",
                      "tool_log", "working_memory", "session_state", "permissions",
                      "fts_docs", "vectors", "idempotency"):
            self.conn.execute("DELETE FROM %s WHERE session=?" % table, (session,))
        self.refs.clear_session(session)
        self.conn.commit()
