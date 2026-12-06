"""额度管理领域服务：旧额度整理、补录登记与处置单查询。"""
from __future__ import annotations

from typing import Any

from app.services import quota
from app.services.base import BaseModuleService
from app.store import store


class LimitService(BaseModuleService):
    MODULE = "limit"
    ENTITY = "额度"
    OPERATION_TERM = "额度确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["额度编号", "日剩余量", "月剩余量", "预警比例", "负责人", "附注"]
    REQUIRED_FIELDS = ["额度编号", "日剩余量", "月剩余量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"额度确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _normalize_entry(self, entry: dict[str, Any] | None) -> dict[str, Any] | None:
        if entry is not None:
            quota.ensure_disposition(entry)
        return entry

    def list_entries(self, **kwargs):
        rows, total = super().list_entries(**kwargs)
        for row in rows:
            quota.ensure_disposition(row)
        return rows, total

    def get_entry(self, entry_id: int):
        return self._normalize_entry(super().get_entry(entry_id))

    def get_disposition(self, reference: str) -> dict[str, Any] | None:
        """按处置标识 / 额度编号回查额度处置单与台账（重启后同样可用）。"""
        text = str(reference).strip()
        if not text:
            return None
        for row in store.rows(self.MODULE):
            quota.ensure_disposition(row)
            code = str(row.get("额度编号") or "")
            if (
                text == quota.disposition_of(row)
                or text == code
                or text == str(row.get("id"))
                or (code and code in text)
                or (text.lower().startswith("disp") and text.upper().endswith(str(row.get("id"))))
            ):
                detail = quota.ledger_for(row)
                detail["处置单"] = dict(row.get("处置单") or {})
                detail["业务原因"] = row.get("业务原因")
                detail["补录值"] = row.get("补录值")
                detail["最近补录值"] = row.get("最近补录值")
                detail["采用补录值"] = row.get("采用补录值")
                detail["核销次数"] = int(row.get("核销次数") or 0)
                return detail
        return None

    def _missing_fields(self, values: dict[str, Any]) -> list[str]:
        missing = super()._missing_fields(values)
        # 新登记的额度必须是可识别数字，避免把示例文本继续写进存量。
        for field in ("日剩余量", "月剩余量"):
            if field in self.REQUIRED_FIELDS and field not in missing:
                if quota.parse_quota(values.get(field)) is None:
                    missing.append(field)
        return missing

    def after_create(self, entry, values=None):
        quota.ensure_disposition(entry)

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        quota.ensure_disposition(entry)
        if quota.is_backfill_action(action):
            value, basis, operator = quota.extract_backfill(values or {}, remark=remark, action=action)
            if value is None:
                return None, "补录值无法识别，请填写非负整数后再提交"
            record, created = quota.record_backfill(entry, value, basis, operator)
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = False
            message = (
                f"额度补录已受理，补录值 {value}，待签名请求办理时核销生效"
                if created
                else f"同一补录已受理，未重复登记（补录值 {value}）"
            )
            return entry, message
        return super()._run_action(entry_id, action, values, remark)
