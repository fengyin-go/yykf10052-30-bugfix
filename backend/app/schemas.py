"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 补录/更正动作把补录值、依据和提交人放在这里；也兼容顶层 amount/basis/operator。
    values: dict[str, Any] = Field(default_factory=dict)
    amount: int | str | float | None = None
    basis: str | None = None
    operator: str | None = None

    def action_values(self) -> dict[str, Any]:
        merged = dict(self.values)
        if self.amount is not None:
            merged.setdefault("补录值", self.amount)
        if self.basis is not None:
            merged.setdefault("依据", self.basis)
        if self.operator is not None:
            merged.setdefault("提交人", self.operator)
        return merged
