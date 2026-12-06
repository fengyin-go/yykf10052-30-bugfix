"""额度核销领域规则：旧额度文本、补录、待办与日结台账共用同一份口径。

存量额度里可能有无法识别的文本（例如示例数据「额度管理样例1」）。这类值
只能被当作「待补录」，绝不能兜底成 0 或其他可扣减的数字。管理员补录后，
补录记录先处于「待生效」；只有签名请求真正办理（核销生效）时，才从选定的
补录值里扣减一次，并把同一组数字写给待办和日结台账。
"""
from __future__ import annotations

import re
from typing import Any

from app.store import store

LEGACY_REASON = "日剩余量无法识别，需管理员补录后办理"
CORRECTION_PENDING = "待生效"
CORRECTION_USED = "已采用"
CORRECTION_SKIPPED = "未采用（保留原依据）"
CORRECTION_LATER = "后续更正（保留原依据）"

BACKFILL_ACTIONS = {
    "补录",
    "额度补录",
    "余额补录",
    "补录余额",
    "补录确认",
    "更正",
    "更正确认",
    "确认余额",
    "整理旧额度",
    "整理额度",
    "额度整理",
}

VERIFY_ACTIONS = {
    "请求确认",
    "核验处置单",
    "核验额度处置单",
    "核验额度异常处置单",
    "办理",
    "复核",
    "重试核销",
    "额度核验",
}

VALUE_KEYS = ("补录值", "余额", "日剩余量", "更正余额", "确认余额", "额度值", "value", "amount", "balance")
BASIS_KEYS = ("依据", "补录依据", "更正依据", "业务依据", "basis", "reason")
OPERATOR_KEYS = ("提交人", "操作人", "经办人", "operator")
QUOTA_REF_KEYS = ("额度编号", "额度行", "额度标识", "处置标识", "quota_id", "limit_id", "签名类型")


def is_backfill_action(action: str) -> bool:
    text = (action or "").strip()
    if text in BACKFILL_ACTIONS:
        return True
    return any(term in text for term in ("补录", "更正", "整理", "录入"))


def is_verify_action(action: str) -> bool:
    return (action or "").strip() in VERIFY_ACTIONS


def parse_quota(value: Any) -> int | None:
    """严格解析额度文本；无法识别时返回 None，绝不做默认值兜底。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    # 只接受纯十进制非负整数（允许千分位逗号），示例文本一律视为无法识别。
    compact = text.replace(",", "")
    if not compact.isdigit():
        return None
    return int(compact)


def _quota_code(row: dict[str, Any]) -> str:
    return str(row.get("额度编号") or f"LIMI-{row.get('id')}")


def disposition_of(row: dict[str, Any]) -> str:
    return str(row.get("处置标识") or f"DISP-{_quota_code(row)}")


def ensure_disposition(row: dict[str, Any]) -> dict[str, Any]:
    """给额度行挂上稳定的处置标识与处置单，供签名请求待办引用。

    旧额度文本原样保留在「原始日剩余量」里，方便重启后复验；日剩余量本身
    只有在管理员补录后才会被改成可识别数字。
    """
    disp = disposition_of(row)
    row["处置标识"] = disp
    row.setdefault("原始日剩余量", row.get("日剩余量"))
    row.setdefault("补录记录", [])
    row.setdefault("日结台账", [])
    row["台账"] = row["日结台账"]
    parsed = parse_quota(row.get("日剩余量"))
    if parsed is None:
        row["可扣余额"] = None
        row.setdefault("业务原因", LEGACY_REASON)
        row.setdefault("额度状态", "待整理")
    else:
        row["可扣余额"] = parsed
        if row.get("额度状态") in (None, "待整理"):
            row["额度状态"] = "可用" if parsed > 0 else "已用完"
    if not row.get("处置单"):
        row["处置单"] = {
            "处置标识": disp,
            "业务原因": row.get("业务原因") or LEGACY_REASON,
            "状态": "待补录" if parsed is None else "无需处置",
        }
    return row


def normalize_limit_row(row: dict[str, Any]) -> None:
    """给单条额度补齐处置字段；幂等，可在读路径上调用。"""
    ensure_disposition(row)


def disposition_index() -> dict[str, dict[str, Any]]:
    """给每个额度行补齐处置标识；调用方负责在写事务里落库。"""
    index: dict[str, dict[str, Any]] = {}
    for row in store.rows("limit"):
        normalize_limit_row(row)
        index.setdefault(disposition_of(row), row)
        if row.get("额度编号"):
            index.setdefault(str(row["额度编号"]), row)
        index.setdefault(str(row.get("id")), row)
    return index



def find_quota(values: dict[str, Any]) -> dict[str, Any] | None:
    """按额度编号 / 行 id / 处置标识定位额度行，兼容旧请求里放的额度引用。"""
    rows = store.rows("limit")
    for row in rows:
        ensure_disposition(row)

    tokens = [
        str(values[key]).strip()
        for key in QUOTA_REF_KEYS
        if values.get(key) is not None and str(values.get(key)).strip()
    ]
    # 先精确匹配，避免「LIMI-0001」误吞到其他行。
    for text in tokens:
        for row in rows:
            candidates = {str(row.get("额度编号")), str(row.get("id")), disposition_of(row)}
            if text in candidates:
                return ensure_disposition(row)
    for text in tokens:
        for row in rows:
            code = str(row.get("额度编号") or "")
            if code and code in text:
                return ensure_disposition(row)
            if text == f"额度管理样例{row.get('id')}":
                return ensure_disposition(row)
    if rows:
        # 兼容存量调用：请求没带额度引用时沿用原来的「按首条额度核销」口径。
        return ensure_disposition(rows[0])
    return None


def _extract_number(text: str) -> int | None:
    match = re.search(r"(?<!\d)(\d+)(?!\d)", text)
    if not match:
        return None
    return parse_quota(match.group(1))


def extract_backfill(value_values: dict[str, Any], amount: Any = None, remark: str | None = None,
                     action: str = "") -> tuple[int | None, str, str]:
    """从动作载荷里取补录值、依据和提交人；兼容 values / amount / remark / 动作后缀。"""
    raw = None
    for key in VALUE_KEYS:
        if key in value_values and value_values.get(key) not in (None, ""):
            raw = value_values[key]
            break
    if raw is None and amount not in (None, ""):
        raw = amount
    if raw is None and remark:
        stripped = str(remark).strip()
        if parse_quota(stripped) is not None:
            raw = stripped
        elif any(term in stripped for term in ("补录", "余额", "为", "更正")):
            raw = _extract_number(stripped)
    if raw is None and action:
        suffix = re.search(r"(\d+)\s*$", action)
        if suffix:
            raw = suffix.group(1)

    basis = ""
    for key in BASIS_KEYS:
        if key in value_values and str(value_values.get(key) or "").strip():
            basis = str(value_values[key]).strip()
            break
    if not basis and remark and parse_quota(str(remark).strip()) is None:
        basis = str(remark).strip()
    operator = ""
    for key in OPERATOR_KEYS:
        if key in value_values and str(value_values.get(key) or "").strip():
            operator = str(value_values[key]).strip()
            break
    return parse_quota(raw), basis, operator


def public_correction(record: dict[str, Any], status: str | None = None) -> dict[str, Any]:
    result = {
        "补录标识": record.get("补录标识"),
        "值": record.get("值"),
        "补录值": record.get("值"),
        "依据": record.get("依据"),
        "提交人": record.get("提交人"),
        "状态": status or record.get("状态"),
    }
    if record.get("去向"):
        result["去向"] = record["去向"]
    return result


def record_backfill(row: dict[str, Any], value: int, basis: str, operator: str) -> tuple[dict[str, Any], bool]:
    """登记一笔补录/更正。补录本身不扣账，同一笔重复提交不重复记录。"""
    ensure_disposition(row)
    records: list[dict[str, Any]] = row["补录记录"]
    basis = basis or "管理员补录"
    operator = operator or "管理员"
    # 回包迟到或重复提交时，按「值 + 依据 + 提交人」去重，避免同一笔更正被记两次。
    for record in records:
        if (record.get("值") == value and record.get("依据") == basis
                and record.get("提交人") == operator):
            return record, False

    effective = bool(row.get("核销生效"))
    record = {
        "补录标识": f"补录-{len(records) + 1}",
        "值": value,
        "依据": basis,
        "提交人": operator,
        "状态": CORRECTION_LATER if effective else CORRECTION_PENDING,
        "核销生效": False,
    }
    records.append(record)
    row["最近补录值"] = value
    row["最近补录标识"] = record["补录标识"]
    row["原始日剩余量"] = row.get("原始日剩余量", row.get("日剩余量"))

    if not effective:
        pending = [item for item in records if item.get("状态") == CORRECTION_PENDING]
        if pending:
            # 第一笔被受理的补录先成为当前可核对余额；后续更正保留为并列依据。
            first = pending[0]
            row["日剩余量"] = str(first["值"])
            row["补录值"] = first["值"]
            row["补录依据"] = first["依据"]
        row["可扣余额"] = parse_quota(row.get("日剩余量"))
        row["额度状态"] = "待核销"
        row.setdefault("处置单", {})["状态"] = "待核销"
        row["业务原因"] = "补录已受理，待签名请求办理时核销生效"
    return record, True


def _mark_corrections(row: dict[str, Any], chosen: dict[str, Any] | None,
                      others: list[dict[str, Any]]) -> None:
    if chosen is not None:
        chosen["状态"] = CORRECTION_USED
        chosen["核销生效"] = True
        row["采用补录值"] = chosen.get("值")
        row["采用补录标识"] = chosen.get("补录标识")
        row["补录依据"] = chosen.get("依据")
    for record in others:
        if record.get("状态") == CORRECTION_PENDING:
            record["状态"] = CORRECTION_SKIPPED
            record["去向"] = "保留原依据，未采用，供核对"


def _ledger_entry(request_row: dict[str, Any], row: dict[str, Any], base_value: int | None,
                  basis: str | None, others: list[dict[str, Any]]) -> dict[str, Any]:
    entry = {
        "日期": request_row.get("请求时间") or "",
        "请求编号": request_row.get("请求编号") or f"REQU-{request_row.get('id')}",
        "处置标识": disposition_of(row),
        "旧额度文本": row.get("原始日剩余量"),
        "扣减量": 1 if base_value is not None else 0,
        "采用补录值": base_value,
        "扣后余额": parse_quota(row.get("日剩余量")),
        "补录依据": basis,
        "另一笔补录": [public_correction(item) for item in others],
        "另一笔去向": [public_correction(item) for item in others],
        "额度编号": _quota_code(row),
    }
    # 待办与日结台账使用同一份扣额口径：两边读同一组字段，不各自计算。
    entry["待办口径"] = {
        "采用补录值": base_value,
        "扣减量": entry["扣减量"],
        "扣后余额": entry["扣后余额"],
    }
    return entry


def ledger_for(row: dict[str, Any]) -> dict[str, Any]:
    ensure_disposition(row)
    return {
        "额度编号": _quota_code(row),
        "处置标识": disposition_of(row),
        "原始日剩余量": row.get("原始日剩余量"),
        "日剩余量": row.get("日剩余量"),
        "可扣余额": parse_quota(row.get("日剩余量")),
        "补录记录": [dict(item) for item in row.get("补录记录", [])],
        "补录值": row.get("补录值"),
        "最近补录值": row.get("最近补录值"),
        "采用补录值": row.get("采用补录值"),
        "日结台账": [dict(item) for item in row.get("日结台账", [])],
        "台账": [dict(item) for item in row.get("日结台账", [])],
        "扣额口径": {
            "采用补录值": row.get("采用补录值"),
            "采用补录标识": row.get("采用补录标识"),
            "扣减量": (row.get("日结台账") or [{}])[-1].get("扣减量", 0) if row.get("日结台账") else 0,
            "扣后余额": parse_quota(row.get("日剩余量")),
        },
    }


def process_request(request_row: dict[str, Any], row: dict[str, Any]) -> str:
    """核验额度异常处置单并核销一次；结果同时写待办和日结台账。"""
    ensure_disposition(row)
    number = str(request_row.get("请求编号") or f"REQU-{request_row.get('id')}")
    if request_row.get("核销生效"):
        return request_row.get("受理结果") or "签名请求已受理，额度已核销"

    # 同一签名请求只在日结台账里留一条扣减；已核销的请求重放不再扣。
    for item in row.get("日结台账", []):
        if item.get("请求编号") == number:
            request_row.setdefault("受理结果", "同一签名请求已受理，本次未重复扣减")
            request_row.setdefault("扣减量", 0)
            request_row["核销生效"] = True
            return request_row["受理结果"]

    pending = [item for item in row.get("补录记录", []) if item.get("状态") == CORRECTION_PENDING]
    chosen = pending[0] if pending else None
    others = pending[1:]
    if chosen is not None:
        base_value = chosen.get("值")
        basis = chosen.get("依据")
    else:
        base_value = parse_quota(row.get("日剩余量"))
        basis = "日剩余量"

    receipt = {
        "请求编号": number,
        "处置标识": disposition_of(row),
        "旧额度文本": row.get("原始日剩余量"),
        "补录值": row.get("补录值"),
        "最近补录值": row.get("最近补录值"),
        "采用补录标识": chosen.get("补录标识") if chosen else None,
        "补录依据": basis,
        "另一笔补录": [public_correction(item) for item in others],
        "另一笔去向": [public_correction(item) for item in others],
    }

    if base_value is None:
        # 存量文本无法识别：明确受理并转待办，绝不默认扣减。
        receipt.update({
            "受理结果": f"签名请求已受理，{LEGACY_REASON}，处置标识 {disposition_of(row)}",
            "业务原因": LEGACY_REASON,
            "扣减量": 0,
            "扣后余额": None,
            "核销生效": False,
            "待办": True,
        })
        request_row.update(receipt)
        return receipt["受理结果"]

    if base_value <= 0:
        reason = "日配额用完"
        receipt.update({
            "受理结果": f"签名请求已受理，{reason}，未扣减额度",
            "业务原因": reason,
            "扣减量": 0,
            "扣后余额": base_value,
            "核销生效": False,
            "待办": True,
        })
        request_row.update(receipt)
        return receipt["受理结果"]

    new_balance = base_value - 1
    row["日剩余量"] = str(new_balance)
    row["可扣余额"] = new_balance
    row["额度状态"] = "已核销" if new_balance == 0 else "可用"
    row["核销生效"] = True
    row["核销次数"] = int(row.get("核销次数") or 0) + 1
    row["最近核销请求"] = number
    if row.get("处置单"):
        row["处置单"]["状态"] = "已核销"
    _mark_corrections(row, chosen, others)
    receipt["另一笔补录"] = [public_correction(item) for item in others]
    receipt["另一笔去向"] = [public_correction(item) for item in others]

    ledger_entry = _ledger_entry(request_row, row, base_value, basis, others)
    if not any(item.get("请求编号") == number for item in row["日结台账"]):
        row["日结台账"].append(ledger_entry)
    row["台账"] = row["日结台账"]
    receipt.update({
        "受理结果": (
            f"签名请求已受理，按补录值 {base_value} 扣减 1，扣后余额 {new_balance}"
            if chosen is not None
            else f"签名请求已受理，按日剩余量 {base_value} 扣减 1，扣后余额 {new_balance}"
        ),
        "业务原因": "额度已核销",
        "扣减量": 1,
        "扣后余额": new_balance,
        "核销生效": True,
        "待办": False,
        "核销次数": row["核销次数"],
        "日结台账": ledger_entry,
        "台账": ledger_entry,
    })
    request_row.update(receipt)
    return receipt["受理结果"]
