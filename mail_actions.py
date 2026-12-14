"""人工确认队列：模型只能申请，UI/CLI 的明确确认才执行。凭证不持久化。"""

import copy
import json
import threading
import time
import uuid


class MailActions:
    def __init__(self, binding, preview, apply, audit, ttl=600):
        self.binding = binding
        self.preview = preview
        self.apply = apply
        self.audit = audit
        self.ttl = ttl
        self._pending = {}
        self._lock = threading.RLock()

    def request(self, email_id, read):
        if type(email_id) is not int or email_id <= 0:
            return json.dumps({"error": "邮件编号必须是正整数。"}, ensure_ascii=False)
        with self._lock:
            self._expire()
            if len(self._pending) >= 20:
                return json.dumps({"error": "请先处理待确认操作，每批最多 20 封。"}, ensure_ascii=False)
            snapshot = self.preview(email_id)
            if snapshot["read"] == read:
                return json.dumps({"status": "unchanged", "message": "该邮件已经是目标状态。"}, ensure_ascii=False)
            # 同一封邮件的新申请替代旧申请，不能把旧确认套到新目标上。
            for key, item in list(self._pending.items()):
                if item["email"]["id"] == email_id:
                    del self._pending[key]
            action = {"token": uuid.uuid4().hex, "binding": self.binding(),
                      "email": snapshot, "read": read, "expires": time.monotonic() + self.ttl}
            self._pending[action["token"]] = action
            return json.dumps({"status": "pending_confirmation", "id": email_id,
                               "target": "已读" if read else "未读",
                               "message": "尚未修改。请用户核对确认卡片并点击确认执行（命令行输入确认）。"}, ensure_ascii=False)

    def _expire(self):
        for key, item in list(self._pending.items()):
            if item["expires"] <= time.monotonic() or item["binding"] != self.binding():
                del self._pending[key]

    def pending(self):
        with self._lock:
            self._expire()
            return copy.deepcopy(list(self._pending.values()))

    def cancel(self, token):
        with self._lock:
            return self._pending.pop(token, None) is not None

    def clear(self):
        with self._lock:
            self._pending.clear()

    def confirm(self, token):
        with self._lock:
            self._expire()
            action = self._pending.pop(token, None)
            if action is None:
                return {"status": "invalid", "message": "确认已失效、已取消或已处理，请重新申请。"}
            # 一次性消费，即使网络异常也不复用同一确认。
            name = "mark_email_as_read" if action["read"] else "mark_email_as_unread"
            args = {"id": action["email"]["id"], "confirmation": token}
            try:
                self.audit(name, args, "用户已明确确认", "approved")
            except Exception:
                return {"status": "failed", "message": "无法记录确认，未执行修改。"}
            try:
                result = self.apply(action["email"], action["read"])
            except Exception:
                result = {"status": "failed", "message": "无法完成修改，请检查邮箱连接或邮件是否存在，重新查询后再申请。"}
            result = {**result, "id": action["email"]["id"], "read": action["read"]}
            try:
                self.audit(name, args, json.dumps(result, ensure_ascii=False), result["status"])
            except Exception:
                result["message"] += "（操作结果日志未能保存。）"
            return result
