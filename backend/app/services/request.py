"""签名请求领域服务：登记即核验额度处置单，待办与日结台账共用一份扣额口径。"""
from __future__ import annotations

import hashlib
from typing import Any

from app.services import quota
from app.services.base import BaseModuleService
from app.store import store


class RequestService(BaseModuleService):
    MODULE = "request"
    ENTITY = "签名请求"
    OPERATION_TERM = "请求确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["请求编号", "请求摘要", "请求时间", "签名类型", "负责人", "附注"]
    REQUIRED_FIELDS = ["请求编号", "请求摘要", "请求时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"请求确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        with store.edit_modules("request", "limit", "revoke"):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = self._missing_fields(values)
        if missing:
            # 缺必填摘要的请求不落库、不占用任何额度。
            return None, missing

        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        self._accept(entry, values)
        return entry, []

    def _accept(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        """核验额度异常处置单：写入明确的受理结果，真实核销只发生一次。"""
        digest = str(entry.get("请求摘要") or "").strip()
        dedupe = digest or values.get("请求摘要")
        entry["请求指纹"] = hashlib.sha256(
            f"{entry.get('请求编号')}|{dedupe}".encode("utf-8")
        ).hexdigest()

        for row in store.rows("revoke"):
            if str(row.get("证书编号")) == str(entry.get("签名类型") or ""):
                entry["受理结果"] = "签名请求已受理，但证书已吊销，未扣减额度"
                entry["业务原因"] = "证书已吊销"
                entry["待办"] = True
                entry["扣减量"] = 0
                entry["abnormal"] = True
                entry["附注"] = "证书已吊销"
                return

        row = quota.find_quota(values)
        if row is None:
            entry["受理结果"] = "签名请求已受理，未关联额度，未扣减额度"
            entry["业务原因"] = "未关联额度"
            entry["待办"] = True
            entry["扣减量"] = 0
            return
        # 登记时就把处置单（业务原因 + 处置标识）挂到请求上，待办才有可核对的依据。
        entry["处置标识"] = quota.disposition_of(row)
        entry["额度编号"] = row.get("额度编号")
        entry["旧额度文本"] = row.get("原始日剩余量")
        entry["处置单"] = dict(row.get("处置单") or {})
        if str(entry["旧额度文本"] or "").strip() and quota.parse_quota(entry["旧额度文本"]) is None:
            entry["存量额度"] = True

        # 同一签名请求重复提交：只有前次已经真正核销时才跳过一次扣减；
        # 前次停在待办（例如旧额度文本待补录）时，补录后按同一申请再办仍只扣一次。
        prior = None
        for previous in store.rows(self.MODULE):
            if not previous.get("核销生效"):
                continue
            if previous.get("请求指纹") == entry["请求指纹"] or (
                previous.get("请求编号") == entry.get("请求编号")
                and previous.get("请求摘要") == entry.get("请求摘要")
            ):
                prior = previous
                break
        if prior is not None:
            entry["重复提交"] = True
            entry["受理结果"] = "同一签名请求已受理，本次未重复扣减"
            entry["业务原因"] = "重复提交"
            entry["待办"] = False
            entry["扣减量"] = 0
            entry["扣后余额"] = quota.parse_quota(row.get("日剩余量"))
            entry["处置标识"] = quota.disposition_of(row)
            entry["额度编号"] = row.get("额度编号")
            entry["核销生效"] = True
            return

        result = quota.process_request(entry, row)
        entry["受理结果"] = result
        entry["采用补录值"] = row.get("采用补录值")
        entry["采用补录标识"] = row.get("采用补录标识")
        entry["另一笔补录"] = [
            quota.public_correction(item)
            for item in row.get("补录记录", [])
            if item.get("状态") != quota.CORRECTION_USED
        ]
        entry["处置标识"] = quota.disposition_of(row)
        entry["额度编号"] = row.get("额度编号")
        entry["业务原因"] = entry.get("业务原因") or "额度已核销"
        entry["签名请求编号"] = entry.get("请求编号")
        entry["abnormal"] = bool(entry.get("待办"))

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_modules("request", "limit"):
            return self._run_action(entry_id, action, values or {}, remark)

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if quota.is_verify_action(action):
            # 核验处置单 = 按原签名申请再办，采用确定余额并核销一次。
            quota_ref = {key: entry.get(key) for key in quota.QUOTA_REF_KEYS if entry.get(key)}
            if entry.get("额度编号"):
                quota_ref["额度编号"] = entry["额度编号"]
            row = quota.find_quota(quota_ref)
            if row is None:
                return None, "无法定位额度处置单"
            result = quota.process_request(entry, row)
            entry["受理结果"] = result
            entry["采用补录值"] = row.get("采用补录值")
            entry["采用补录标识"] = row.get("采用补录标识")
            entry["业务原因"] = entry.get("业务原因") or "额度已核销"
            entry["处置标识"] = quota.disposition_of(row)
            entry["核准"] = True
            entry["pending"] = bool(entry.get("待办"))
            entry["abnormal"] = bool(entry.get("待办"))
            return entry, result
        return super()._run_action(entry_id, action, values, remark)
