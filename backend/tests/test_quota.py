"""额度存量整理、补录与签名请求核销的回归测试。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import quota
from app.services.quota import disposition_of, parse_quota, record_backfill


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_DB", str(tmp_path / "workbench.sqlite3"))
    # store 在导入时已构造；测试里换成同一个路径的实例，保证每个用例都是初始库。
    from app import store as store_module

    store_module.store.__init__()
    return TestClient(app, raise_server_exceptions=False)


def _post(client, path, body):
    response = client.post(path, json=body)
    return response.status_code, response.json()


def _limit(client, entry_id=1):
    return client.get(f"/api/limit/{entry_id}").json()


def _request_row(client, number):
    items = client.get("/api/request").json()["items"]
    return next(row for row in items if row.get("请求编号") == number)


def _register(client, number, digest, **extra):
    values = {"请求编号": number, "请求摘要": digest, "请求时间": "2026-12-06", **extra}
    _, body = _post(client, "/api/request", {"values": values})
    return body


def _backfill(client, entry_id, action, amount, basis, operator):
    _, body = _post(
        client, f"/api/limit/{entry_id}/actions",
        {"action": action, "amount": amount, "basis": basis, "operator": operator},
    )
    return body


def test_seed_legacy_text_is_not_a_number():
    row = {k: v for k, v in __import__("app.seed", fromlist=["SEED_ROWS"]).SEED_ROWS["limit"][0].items()}
    quota.ensure_disposition(row)
    assert parse_quota(row["日剩余量"]) is None
    assert row["可扣余额"] is None
    assert row["处置标识"].startswith("DISP-")


def test_parse_quota_rejects_unrecognized_text():
    for value in ("额度管理样例1", "abc", "", None, -1, 3.5, True):
        assert parse_quota(value) is None
    assert parse_quota("12") == 12
    assert parse_quota("1,024") == 1024


def test_compliant_registration_has_reason_and_disposition(client):
    status, body = _post(client, "/api/request", {
        "values": {"请求编号": "R-1", "请求摘要": "摘要", "请求时间": "2026-12-06",
                   "处置标识": "DISP-LIMI-0001"},
    })
    assert status == 200
    entry = body["entry"]
    assert entry["待办"] is True
    assert entry["业务原因"] == "日剩余量无法识别，需管理员补录后办理"
    assert entry["处置标识"] == "DISP-LIMI-0001"
    assert entry["扣减量"] == 0
    assert _limit(client)["日剩余量"] == "额度管理样例1"


def test_missing_digest_takes_no_quota(client):
    _, body = _post(client, "/api/request", {
        "values": {"请求编号": "R-2", "请求时间": "2026-12-06", "处置标识": "DISP-LIMI-0001"},
    })
    assert body["ok"] is False
    assert body["entry"] is None
    assert _limit(client)["日剩余量"] == "额度管理样例1"


def test_backfill_is_receipt_only_until_honoured(client):
    _post(client, "/api/request", {"values": {
        "请求编号": "R-3", "请求摘要": "摘要", "请求时间": "2026-12-06",
        "处置标识": "DISP-LIMI-0001"}})
    _backfill(client, 1, "补录", 4, "甲的依据", "甲")
    row = _limit(client)
    assert row["补录记录"][0]["值"] == 4
    assert row["日剩余量"] == "4"  # 便于核对，但尚未核销
    assert row["核销次数"] if "核销次数" in row else 0 == 0

    status, body = _post(client, "/api/request/4/actions", {"action": "核验额度异常处置单"})
    assert status == 200
    entry = body["entry"]
    assert entry["采用补录值"] == 4
    assert entry["扣后余额"] == 3
    assert _limit(client)["日剩余量"] == "3"
    assert _limit(client)["核销次数"] == 1


def test_competing_corrections_keep_both_bases(client):
    _post(client, "/api/limit/1/actions", {"action": "补录", "amount": 4, "basis": "甲的补录", "operator": "甲"})
    _post(client, "/api/limit/1/actions", {"action": "补录", "amount": 6, "basis": "乙的更正", "operator": "乙"})
    _, body = _post(client, "/api/request", {"values": {
        "请求编号": "R-4", "请求摘要": "摘要", "请求时间": "2026-12-06",
        "处置标识": "DISP-LIMI-0001"}})
    entry = body["entry"]
    assert entry["采用补录值"] == 4
    assert entry["扣后余额"] == 3
    assert entry["另一笔去向"][0]["值"] == 6
    assert entry["另一笔去向"][0]["状态"] == quota.CORRECTION_SKIPPED
    ledger = _limit(client)["日结台账"]
    assert ledger[0]["采用补录值"] == 4
    assert ledger[0]["扣后余额"] == 3
    assert ledger[0]["扣减量"] == 1
    assert ledger[0]["另一笔去向"][0]["值"] == 6
    assert ledger[0]["待办口径"] == {"采用补录值": 4, "扣减量": 1, "扣后余额": 3}


def test_alternate_order_uses_six_then_five(client):
    _post(client, "/api/limit/2/actions", {"action": "补录", "amount": 6, "basis": "乙的更正", "operator": "乙"})
    _post(client, "/api/limit/2/actions", {"action": "补录", "amount": 4, "basis": "甲的补录", "operator": "甲"})
    _, body = _post(client, "/api/request", {"values": {
        "请求编号": "R-5", "请求摘要": "摘要", "请求时间": "2026-12-06",
        "处置标识": "DISP-LIMI-0002"}})
    assert body["entry"]["扣后余额"] == 5
    assert body["entry"]["另一笔去向"][0]["值"] == 4
    ledger = _limit(client, 2)["日结台账"]
    assert (ledger[0]["采用补录值"], ledger[0]["扣后余额"]) == (6, 5)


def test_repeat_submission_deducts_once(client):
    _post(client, "/api/limit/3/actions", {"action": "补录", "amount": 8, "basis": "依据", "operator": "管理员"})
    values = {"请求编号": "R-6", "请求摘要": "摘要", "请求时间": "2026-12-06",
              "处置标识": "DISP-LIMI-0003"}
    _post(client, "/api/request", {"values": values})
    _, body = _post(client, "/api/request", {"values": values})
    assert body["entry"]["扣减量"] == 0
    assert _limit(client, 3)["日剩余量"] == "7"
    assert len(_limit(client, 3)["日结台账"]) == 1


def test_late_receipt_replay_after_interruption(client):
    _post(client, "/api/request", {"values": {
        "请求编号": "R-7", "请求摘要": "摘要", "请求时间": "2026-12-06",
        "处置标识": "DISP-LIMI-0001"}})
    _post(client, "/api/limit/1/actions", {"action": "补录", "amount": 4, "basis": "甲回包迟到", "operator": "甲"})
    # 回包中断：甲这笔尚未生效，乙的更正 6 也到达，双方都有受理依据。
    _post(client, "/api/limit/1/actions", {"action": "补录", "amount": 6, "basis": "乙的更正", "operator": "乙"})
    _, body = _post(client, "/api/request/4/actions", {"action": "核验额度异常处置单"})
    entry = body["entry"]
    assert entry["核销生效"] is True
    assert (entry["采用补录值"], entry["扣后余额"]) == (4, 3)
    assert entry["另一笔去向"][0]["值"] == 6
    assert entry["另一笔去向"][0]["状态"] == quota.CORRECTION_SKIPPED


def test_disposition_survives_restart(client):
    _post(client, "/api/limit/1/actions", {"action": "补录", "amount": 4, "basis": "依据", "operator": "甲"})
    _post(client, "/api/request", {"values": {
        "请求编号": "R-8", "请求摘要": "摘要", "请求时间": "2026-12-06",
        "处置标识": "DISP-LIMI-0001"}})
    detail = client.get("/api/limit/disposition/DISP-LIMI-0001").json()
    assert detail["原始日剩余量"] == "额度管理样例1"
    assert (detail["日剩余量"], detail["可扣余额"]) == ("3", 3)

    # 模拟重启：用同一个数据库路径重新构造 store，再按原处置编号回查。
    from app import store as store_module

    store_module.store.__init__()
    detail = client.get("/api/limit/disposition/DISP-LIMI-0001").json()
    assert detail["处置标识"] == "DISP-LIMI-0001"
    assert detail["原始日剩余量"] == "额度管理样例1"
    assert detail["采用补录值"] == 4
    assert detail["扣额口径"]["扣减量"] == 1
    assert len(detail["日结台账"]) == 1
    assert client.get("/api/request").json()["items"][-1]["请求编号"] == "R-8"
