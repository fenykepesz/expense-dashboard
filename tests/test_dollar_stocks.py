"""Stocks priced in dollars: conversion, missing rates and the online lookups."""
import json
import sqlite3
import sys
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import db
import app as flask_app
import market_data

TODAY = date.today().isoformat()


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    db.init_db(test_db)
    flask_app.app.config["TESTING"] = True
    monkeypatch.setattr(flask_app, "_create_backup", lambda: None)

    def no_internet(*_):
        raise AssertionError("a test tried to use the internet")
    monkeypatch.setattr(market_data, "_get", no_internet)
    with flask_app.app.test_client() as c:
        yield c


def _dollar_stock(symbol="AAA", cost_basis=10, **fields):
    holdings = db.add_stock_holding(symbol, "Harbour", cost_basis=cost_basis, currency="USD", **fields)
    return max(h["id"] for h in holdings)


def _holding(holding_id):
    return next(h for h in db.get_stock_holdings() if h["id"] == holding_id)


def _without_rate(holding_id, day, quantity, price):
    """An entry saved before the holding was marked as dollars."""
    db.update_stock_holding(holding_id, {"currency": "ILS"})
    db.add_stock_value(holding_id, day, quantity, price)
    db.update_stock_holding(holding_id, {"currency": "USD"})


# ── Value in shekels ─────────────────────────────────────────────────────────

def test_dollar_holding_is_valued_in_shekels(client):
    stock = _dollar_stock(cost_basis=10)
    db.add_stock_value(stock, "2026-01-31", 100, 30, exchange_rate=4)
    h = _holding(stock)
    assert h["latest_total_value"] == 12000        # 100 x $30 x 4
    assert h["latest_net_value"] == 12000 - 2000   # 25% of a $2,000 gain, x 4
    assert h["latest_price"] == 30
    assert h["latest_needs_rate"] is False


def test_shekel_holding_is_unchanged_and_keeps_no_rate(client):
    stock = db.add_stock_holding("AAA", cost_basis=10)[0]["id"]
    db.add_stock_value(stock, "2026-01-31", 100, 30, exchange_rate=4)
    assert _holding(stock)["latest_total_value"] == 3000
    assert db.get_stock_values(stock)[0]["exchange_rate"] is None


def test_missing_rate_is_a_warning_not_a_guess(client):
    stock = _dollar_stock()
    _without_rate(stock, "2026-01-31", 100, 30)
    h = _holding(stock)
    assert (h["latest_total_value"], h["latest_net_value"], h["latest_needs_rate"]) == (None, None, True)


def test_dollar_value_needs_a_rate(client):
    stock = _dollar_stock()
    body = {"date": "2026-01-31", "quantity": 1, "price_per_unit": 30}
    resp = client.post(f"/api/stock-holdings/{stock}/values", json=body)
    assert resp.status_code == 400 and "dollar rate" in resp.get_json()["error"]
    for bad in (0, -3, "4", True):
        assert client.post(f"/api/stock-holdings/{stock}/values", json={**body, "exchange_rate": bad}).status_code == 400
    resp = client.post(f"/api/stock-holdings/{stock}/values", json={**body, "exchange_rate": 4})
    assert resp.get_json()["values"][0]["exchange_rate"] == 4


def test_rate_can_be_added_to_an_old_entry(client):
    stock = _dollar_stock()
    _without_rate(stock, "2026-01-31", 100, 30)
    value_id = db.get_stock_values(stock)[0]["id"]
    assert client.patch(f"/api/stock-values/{value_id}", json={"exchange_rate": 0}).status_code == 400
    assert client.patch("/api/stock-values/999", json={"exchange_rate": 4}).status_code == 400
    assert client.patch(f"/api/stock-values/{value_id}", json={"exchange_rate": 4}).status_code == 200
    assert _holding(stock)["latest_total_value"] == 12000


def test_currency_is_validated(client):
    assert client.post("/api/stock-holdings", json={"symbol": "AAA", "currency": "XXX"}).status_code == 400
    created = client.post("/api/stock-holdings", json={"symbol": "AAA", "currency": "USD"}).get_json()["holdings"][0]
    assert created["currency"] == "USD"
    assert client.patch(f"/api/stock-holdings/{created['id']}", json={"currency": "XXX"}).status_code == 400
    changed = client.patch(f"/api/stock-holdings/{created['id']}", json={"currency": "ILS"}).get_json()["holdings"][0]
    assert changed["currency"] == "ILS"


def test_old_database_gets_the_new_columns_and_stays_in_shekels(tmp_path):
    path = tmp_path / "old.db"
    db.init_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE stock_holdings DROP COLUMN currency")
        conn.execute("ALTER TABLE stock_values DROP COLUMN exchange_rate")
        conn.execute("ALTER TABLE monthly_update_checks DROP COLUMN exchange_rate")
        conn.execute("INSERT INTO stock_holdings (symbol, cost_basis) VALUES ('AAA', 10)")
        conn.execute("INSERT INTO stock_values (holding_id, date, quantity, price_per_unit) VALUES (1, '2026-01-31', 100, 30)")
    db.init_db(path)
    db.init_db(path)
    h = db.get_stock_holdings(path)[0]
    assert (h["currency"], h["latest_total_value"]) == ("ILS", 3000)


# ── Net Worth and Look-Through ───────────────────────────────────────────────

def test_net_worth_uses_each_months_own_rate(client):
    stock = _dollar_stock(cost_basis=30)  # no gain, so no tax
    db.add_stock_value(stock, "2026-01-31", 100, 30, exchange_rate=4)
    db.add_stock_value(stock, "2026-03-31", 100, 30, exchange_rate=3)
    series = db.get_net_worth_series()["series"][0]
    assert series["balances"] == [12000, 12000, 9000]
    assert series["missing_rate_dates"] == []


def test_net_worth_skips_and_reports_a_value_without_a_rate(client):
    stock = _dollar_stock(cost_basis=30)
    _without_rate(stock, "2026-02-28", 100, 30)
    db.add_stock_value(stock, "2026-01-31", 100, 30, exchange_rate=4)
    series = db.get_net_worth_series()["series"][0]
    assert series["balances"] == [12000, 12000]
    assert series["data_months"] == ["2026-01"]
    assert series["missing_rate_dates"] == ["2026-02-28"]


def test_look_through_is_in_shekels_and_names_holdings_without_a_rate(client):
    good = _dollar_stock("AAA", cost_basis=30, isin="US0000000001")
    db.add_stock_value(good, "2026-01-31", 100, 30, exchange_rate=4)
    _without_rate(_dollar_stock("BBB", isin="US0000000002"), "2026-01-31", 1, 1)
    securities = client.get("/api/lookthrough/securities").get_json()
    assert securities["total_value"] == 12000
    for view in ("securities", "concentration", "merged"):
        assert client.get(f"/api/lookthrough/{view}").get_json()["direct_needs_rate"] == ["BBB"]


# ── Monthly Update ───────────────────────────────────────────────────────────

def _put(client, round_id, stock, **body):
    return client.put(f"/api/monthly-update/{round_id}/items/stock/{stock}", json=body)


def _start(client):
    return client.post("/api/monthly-update").get_json()["round"]["id"]


def test_monthly_update_saves_the_rate_with_the_value(client):
    stock = _dollar_stock()
    db.add_stock_value(stock, "2026-01-31", 100, 30, exchange_rate=4)
    r = _start(client)
    assert _put(client, r, stock, date=TODAY, value=31, quantity=100).status_code == 400
    assert _put(client, r, stock, date=TODAY, value=31, quantity=100, exchange_rate=0).status_code == 400
    item = _put(client, r, stock, date=TODAY, value=31, quantity=100, exchange_rate=3.5).get_json()
    assert (item["currency"], item["exchange_rate"], item["last_rate"]) == ("USD", 3.5, 4)
    assert db.get_stock_values(stock)[0]["exchange_rate"] == 3.5


def test_monthly_undo_restores_the_replaced_rate(client):
    stock = _dollar_stock()
    db.add_stock_value(stock, TODAY, 100, 30, exchange_rate=4)
    before = db.get_stock_values(stock)
    r = _start(client)
    _put(client, r, stock, date=TODAY, value=31, quantity=90, exchange_rate=3.5)
    _put(client, r, stock, date=TODAY, value=32, quantity=90, exchange_rate=3.6)
    client.delete(f"/api/monthly-update/{r}/items/stock/{stock}")
    assert db.get_stock_values(stock) == before


def test_monthly_undo_leaves_a_rate_changed_elsewhere(client):
    stock = _dollar_stock()
    r = _start(client)
    _put(client, r, stock, date=TODAY, value=31, quantity=100, exchange_rate=3.5)
    db.set_stock_value_rate(db.get_stock_values(stock)[0]["id"], 3.7)
    client.delete(f"/api/monthly-update/{r}/items/stock/{stock}")
    assert db.get_stock_values(stock)[0]["exchange_rate"] == 3.7


# ── Online lookups ───────────────────────────────────────────────────────────

RATES = """SERIES_CODE,FREQ,TIME_PERIOD,OBS_VALUE,RELEASE_STATUS
X,D,2026-01-28,3.5,YP
X,D,2026-01-30,3.6,YP
X,D,2026-01-29,3.7,YP
"""


def _chart(days, currency="USD", splits=()):
    at = lambda day: int(datetime.fromisoformat(day + "T14:30:00").replace(tzinfo=timezone.utc).timestamp())
    result = {
        "meta": {"currency": currency, "gmtoffset": -18000},
        "timestamp": [at(d) for d, _ in days],
        "indicators": {"quote": [{"close": [c for _, c in days]}]},
    }
    if splits:
        result["events"] = {"splits": {str(at(d)): {"date": at(d)} for d in splits}}
    return json.dumps({"chart": {"result": [result]}})


DAYS = [("2026-01-29", 20.00001), ("2026-01-30", 21.5), ("2026-02-02", 99)]


def test_rate_is_the_last_one_on_or_before_the_date(monkeypatch):
    asked = {}
    monkeypatch.setattr(market_data, "_get", lambda url, params: asked.update(params) or RATES)
    assert market_data.usd_rate("2026-01-31") == {"rate": 3.6, "date": "2026-01-30"}
    assert asked["endperiod"] == "2026-01-31"


@pytest.mark.parametrize("answer", ["", "<html>busy</html>", "TIME_PERIOD,OBS_VALUE\n", "TIME_PERIOD,OBS_VALUE\n2026-01-30,x"])
def test_unusable_rate_answer_is_reported(monkeypatch, answer):
    monkeypatch.setattr(market_data, "_get", lambda *_: answer)
    with pytest.raises(market_data.LookupFailed):
        market_data.usd_rate("2026-01-31")


def test_price_is_the_last_close_on_or_before_the_date(monkeypatch):
    monkeypatch.setattr(market_data, "_get", lambda *_: _chart(DAYS))
    assert market_data.usd_stock_price("AAA", "2026-02-01") == {"price": 21.5, "date": "2026-01-30"}
    assert market_data.usd_stock_price("AAA", "2026-01-29") == {"price": 20, "date": "2026-01-29"}


def test_price_skips_a_day_without_a_close(monkeypatch):
    monkeypatch.setattr(market_data, "_get", lambda *_: _chart([DAYS[0], ("2026-01-30", None)]))
    assert market_data.usd_stock_price("AAA", "2026-02-01")["date"] == "2026-01-29"


@pytest.mark.parametrize("answer, words", [
    (_chart(DAYS, currency="ILA"), "in dollars"),
    (_chart(DAYS, splits=["2026-02-02"]), "split"),
    (_chart([("2026-02-02", 99)]), "Could not"),
    ('{"chart": {"result": null}}', "Could not"),
    ("busy", "Could not"),
])
def test_price_that_cannot_be_used_is_not_suggested(monkeypatch, answer, words):
    monkeypatch.setattr(market_data, "_get", lambda *_: answer)
    with pytest.raises(market_data.LookupFailed, match=words):
        market_data.usd_stock_price("AAA", "2026-02-01")


def test_split_before_the_date_is_fine(monkeypatch):
    monkeypatch.setattr(market_data, "_get", lambda *_: _chart(DAYS, splits=["2026-01-29"]))
    assert market_data.usd_stock_price("AAA", "2026-02-01")["price"] == 21.5


def test_lookup_routes(client, monkeypatch):
    monkeypatch.setattr(market_data, "_get", lambda url, _: RATES if "boi" in url else _chart(DAYS))
    assert client.get("/api/exchange-rate?date=2026-01-31").get_json()["rate"] == 3.6
    assert client.get("/api/stock-price?symbol=aaa&date=2026-02-01").get_json()["price"] == 21.5
    assert client.get("/api/exchange-rate?date=nope").status_code == 400
    assert client.get("/api/stock-price?symbol=../x&date=2026-02-01").status_code == 502

    def offline(*_):
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(market_data, "_get", offline)
    resp = client.get("/api/exchange-rate?date=2026-01-31")
    assert resp.status_code == 502 and "Bank of Israel" in resp.get_json()["error"]
    assert client.get("/api/stock-price?symbol=AAA&date=2026-02-01").status_code == 502
