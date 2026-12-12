"""Monthly update: rounds, checked items, autosaved values and Undo."""
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import db
import app as flask_app

TODAY = date.today().isoformat()


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    db.init_db(test_db)
    flask_app.app.config["TESTING"] = True
    backups = []
    monkeypatch.setattr(flask_app, "_create_backup", lambda: backups.append(1))
    with flask_app.app.test_client() as c:
        c.backups = backups
        yield c


def _fund(name="Fund A", fund_type="pension", company="Cedar"):
    return next(f["id"] for f in db.add_fund(name, fund_type, company) if f["name"] == name)


def _stock(symbol="AAA", firm="Harbour"):
    return next(h["id"] for h in db.add_stock_holding(symbol, firm) if h["symbol"] == symbol)


def _account(name="Account A", number=""):
    return next(a["id"] for a in db.add_bank_account(name, account_number=number) if a["name"] == name)


def _balance_row(account_id, day, balance):
    db.insert_bank_transactions([{"date": day, "description": "Balance update", "amount": 0,
                                  "type": "income", "balance_after": balance}], account_id)


def _start(client):
    return client.post("/api/monthly-update").get_json()["round"]["id"]


def _item(client, item_type, item_id):
    items = client.get("/api/monthly-update").get_json()["items"]
    return next((i for i in items if i["type"] == item_type and i["id"] == item_id), None)


def _save(client, round_id, item_type, item_id, **body):
    return client.put(f"/api/monthly-update/{round_id}/items/{item_type}/{item_id}", json=body)


def _undo(client, round_id, item_type, item_id):
    return client.delete(f"/api/monthly-update/{round_id}/items/{item_type}/{item_id}")


def _balances(fund_id):
    return {b["date"]: b["balance"] for b in db.get_fund_balances(fund_id)}


# ── Which items are listed ───────────────────────────────────────────────────

def test_no_round_before_the_first_update(client):
    assert client.get("/api/monthly-update").get_json() == {"round": None, "items": []}


def test_houses_and_deleted_items_are_not_listed(client):
    house, gone, fund = _fund("House", "real_estate"), _fund("Gone"), _fund()
    db.delete_fund(gone)
    ids = [i["id"] for i in client.get("/api/monthly-update").get_json()["items"]]
    assert ids == [fund]
    assert house not in ids


def test_items_carry_the_institution_they_belong_to(client):
    fund, stock, account = _fund(company="Cedar"), _stock(firm="Harbour"), _account()
    assert _item(client, "bank", account)["group"] == ""
    client.patch(f"/api/bank-accounts/{account}", json={"bank_name": "  North Bank "})
    assert _item(client, "bank", account)["group"] == "North Bank"
    assert _item(client, "fund", fund)["group"] == "Cedar"
    assert _item(client, "stock", stock)["group"] == "Harbour"


def test_account_with_transactions_is_updated_by_file_and_others_by_hand(client):
    busy, holding, plain = _account("Busy"), _account("Holding"), _account("Plain")
    numbered = _account("New with number", "12-345")
    for a in (busy, holding):
        db.insert_bank_transactions([{"date": "2026-01-05", "description": "x", "amount": 10, "type": "income"}], a)
    db.update_bank_account(holding, {"excluded_from_cash_flow": 1})
    _balance_row(plain, "2026-01-05", 100)
    assert {n: _item(client, "bank", a)["kind"] for n, a in
            dict(busy=busy, holding=holding, plain=plain, numbered=numbered).items()} == {
        "busy": "file", "holding": "value", "plain": "value", "numbered": "file"}


def test_bank_name_migration_is_repeatable(tmp_path):
    path = tmp_path / "old.db"
    db.init_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE bank_accounts DROP COLUMN bank_name")
        conn.execute("INSERT INTO bank_accounts (name) VALUES ('Old')")
    db.init_db(path)
    db.init_db(path)
    assert db.get_bank_accounts(path)[0]["bank_name"] == ""


# ── Saving ───────────────────────────────────────────────────────────────────

def test_saving_a_fund_value_writes_a_normal_balance(client):
    fund = _fund()
    db.add_fund_balance(fund, "2026-01-31", 1000)
    r = _start(client)
    item = _save(client, r, "fund", fund, date="2026-02-28", value=1100).get_json()
    assert (item["status"], item["value"], item["date"]) == ("saved", 1100, "2026-02-28")
    # "Last value" stays what it was before this update
    assert (item["last_value"], item["last_date"]) == (1000, "2026-01-31")
    assert _balances(fund) == {"2026-01-31": 1000, "2026-02-28": 1100}


def test_correcting_a_saved_value_does_not_add_entries(client):
    fund, account = _fund(), _account()
    r = _start(client)
    for value in (500, 510):
        _save(client, r, "fund", fund, date="2026-02-28", value=value)
        _save(client, r, "bank", account, date="2026-02-28", value=value)
    assert _balances(fund) == {"2026-02-28": 510}
    rows = db.get_bank_transactions(account)
    assert [(t["amount"], t["balance_after"]) for t in rows] == [(0, 510)]
    assert db.get_bank_accounts()[0]["current_balance"] == 510


def test_changing_the_date_moves_the_saved_value(client):
    fund, stock, account = _fund(), _stock(), _account()
    r = _start(client)
    for day in (TODAY, "2026-02-28"):
        _save(client, r, "fund", fund, date=day, value=500)
        _save(client, r, "stock", stock, date=day, value=20, quantity=3)
        _save(client, r, "bank", account, date=day, value=700)
    assert _balances(fund) == {"2026-02-28": 500}
    assert [v["date"] for v in db.get_stock_values(stock)] == ["2026-02-28"]
    assert [t["date"] for t in db.get_bank_transactions(account)] == ["2026-02-28"]


def test_moving_a_value_off_a_replaced_date_restores_the_old_value(client):
    fund = _fund()
    db.add_fund_balance(fund, "2026-02-28", 900, contribution=50)
    r = _start(client)
    item = _save(client, r, "fund", fund, date="2026-02-28", value=950).get_json()
    assert (item["last_value"], item["last_date"]) == (900, "2026-02-28")
    _save(client, r, "fund", fund, date="2026-03-31", value=950)
    assert _balances(fund) == {"2026-02-28": 900, "2026-03-31": 950}


def test_replacing_a_balance_keeps_its_contribution(client):
    fund = _fund()
    db.add_fund_balance(fund, "2026-02-28", 900, contribution=50)
    _save(client, _start(client), "fund", fund, date="2026-02-28", value=950)
    assert [(b["balance"], b["contribution"]) for b in db.get_fund_balances(fund)] == [(950, 50)]


def test_a_real_transaction_on_the_same_day_is_never_overwritten(client):
    account = _account()
    db.insert_bank_transactions([{"date": "2026-02-28", "description": "Fee", "amount": -5, "type": "expense",
                                  "balance_after": 95}], account)
    db.update_bank_account(account, {"excluded_from_cash_flow": 1})
    r = _start(client)
    _save(client, r, "bank", account, date="2026-02-28", value=200)
    assert sorted((t["amount"], t["balance_after"]) for t in db.get_bank_transactions(account)) == [(-5, 95), (0, 200)]
    _undo(client, r, "bank", account)
    assert [(t["amount"], t["balance_after"]) for t in db.get_bank_transactions(account)] == [(-5, 95)]


def test_saved_value_shows_in_net_worth(client):
    fund = _fund()
    _save(client, _start(client), "fund", fund, date="2026-02-28", value=1234)
    assert "1234" in str(db.get_net_worth_series())


# ── Undo ─────────────────────────────────────────────────────────────────────

def test_undo_removes_a_new_entry_and_unchecks_the_item(client):
    fund, stock, account = _fund(), _stock(), _account()
    r = _start(client)
    _save(client, r, "fund", fund, date="2026-02-28", value=1)
    _save(client, r, "stock", stock, date="2026-02-28", value=2, quantity=3)
    _save(client, r, "bank", account, date="2026-02-28", value=4)
    for kind, item in (("fund", fund), ("stock", stock), ("bank", account)):
        assert _undo(client, r, kind, item).get_json()["status"] is None
    assert db.get_fund_balances(fund) == db.get_stock_values(stock) == db.get_bank_transactions(account) == []


def test_undo_restores_replaced_values_even_after_corrections(client):
    fund, stock, account = _fund(), _stock(), _account()
    db.add_fund_balance(fund, "2026-02-28", 100)
    db.add_stock_value(stock, "2026-02-28", 7, 30)
    _balance_row(account, "2026-02-28", 800)
    before = (db.get_fund_balances(fund), db.get_stock_values(stock), db.get_bank_transactions(account))
    r = _start(client)
    for value in (1, 2):
        _save(client, r, "fund", fund, date="2026-02-28", value=value)
        _save(client, r, "stock", stock, date="2026-02-28", value=value, quantity=9)
        _save(client, r, "bank", account, date="2026-02-28", value=value)
    for kind, item in (("fund", fund), ("stock", stock), ("bank", account)):
        _undo(client, r, kind, item)
    assert (db.get_fund_balances(fund), db.get_stock_values(stock), db.get_bank_transactions(account)) == before


def test_undo_leaves_a_value_changed_elsewhere(client):
    fund = _fund()
    r = _start(client)
    _save(client, r, "fund", fund, date="2026-02-28", value=100)
    db.add_fund_balance(fund, "2026-02-28", 777)  # edited on the Funds tab
    _undo(client, r, "fund", fund)
    assert _balances(fund) == {"2026-02-28": 777}


# ── "No newer value" ─────────────────────────────────────────────────────────

def test_no_newer_value_checks_the_item_without_saving(client):
    fund = _fund()
    db.add_fund_balance(fund, "2026-01-31", 100)
    r = _start(client)
    assert _save(client, r, "fund", fund, no_newer_value=True).get_json()["status"] == "none"
    assert _balances(fund) == {"2026-01-31": 100}
    _save(client, r, "fund", fund, date="2026-02-28", value=120)
    assert _save(client, r, "fund", fund, no_newer_value=True).get_json()["status"] == "none"
    assert _balances(fund) == {"2026-01-31": 100}


# ── Files ────────────────────────────────────────────────────────────────────

def test_bank_file_ticks_itself_off_when_imported_in_this_round(client):
    account = _account()
    old = (datetime.now() - timedelta(days=20)).isoformat(timespec="seconds")
    row = {"date": "2026-01-05", "description": "x", "amount": 10, "type": "income"}
    db.insert_bank_transactions([row], account, imported_at=old)
    r = _start(client)
    assert _item(client, "bank", account)["status"] is None
    assert _save(client, r, "bank", account, date=TODAY, value=5).status_code == 400
    assert _save(client, r, "bank", account, no_newer_value=True).get_json()["status"] == "none"
    db.insert_bank_transactions([{**row, "date": "2026-02-05"}], account)
    assert _item(client, "bank", account)["status"] == "saved"


def test_card_statement_ticks_itself_off_and_last_rounds_import_does_not_count(client):
    tx = {"date": "2026-01-05", "merchant": "Shop", "amount": 10, "category": "Other",
          "month": "January", "year": 2026, "card": "0000"}
    db.insert_transactions([tx])
    first = _start(client)
    assert _item(client, "cards", 0)["status"] == "saved"  # imported today, just before starting
    client.patch(f"/api/monthly-update/{first}", json={"finished": True})
    with sqlite3.connect(db.DB_PATH) as conn:  # the import happened before the first round finished
        conn.execute("UPDATE transactions SET imported_at = ?",
                     ((datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds"),))
    _start(client)
    assert _item(client, "cards", 0)["status"] is None


# ── Rounds ───────────────────────────────────────────────────────────────────

def test_progress_is_kept_until_a_new_round_starts(client):
    fund = _fund()
    r = _start(client)
    _save(client, r, "fund", fund, date="2026-02-28", value=10)
    assert _item(client, "fund", fund)["status"] == "saved"
    r2 = _start(client)
    item = _item(client, "fund", fund)
    assert r2 != r and item["status"] is None and item["last_value"] == 10
    assert _save(client, r, "fund", fund, date="2026-02-28", value=11).status_code == 400
    assert _undo(client, r, "fund", fund).status_code == 400
    assert _balances(fund) == {"2026-02-28": 10}


def test_finish_and_reopen(client):
    fund = _fund()
    r = _start(client)
    done = client.patch(f"/api/monthly-update/{r}", json={"finished": True}).get_json()
    assert done["round"]["finished_at"]
    assert _save(client, r, "fund", fund, date="2026-02-28", value=1).status_code == 400
    client.patch(f"/api/monthly-update/{r}", json={"finished": False})
    assert _save(client, r, "fund", fund, date="2026-02-28", value=1).status_code == 200
    _start(client)
    assert client.patch(f"/api/monthly-update/{r}", json={"finished": False}).status_code == 400


def test_one_backup_before_the_first_value(client):
    a, b = _fund("A"), _fund("B")
    r = _start(client)
    _save(client, r, "fund", a, no_newer_value=True)
    assert len(client.backups) == 0
    _save(client, r, "fund", a, date="2026-02-28", value=1)
    _save(client, r, "fund", b, date="2026-02-28", value=2)
    assert len(client.backups) == 1


@pytest.mark.parametrize("body", [
    {}, {"date": TODAY}, {"date": TODAY, "value": "12"}, {"date": TODAY, "value": True},
    {"date": "2026-02-30", "value": 1}, {"value": 1}, {"date": 5, "value": 1},
    {"date": (date.today() + timedelta(days=1)).isoformat(), "value": 1},
])
def test_bad_values_are_refused(client, body):
    fund = _fund()
    assert _save(client, _start(client), "fund", fund, **body).status_code == 400
    assert _balances(fund) == {}


def test_stock_needs_a_quantity_and_unknown_items_are_refused(client):
    stock = _stock()
    r = _start(client)
    assert _save(client, r, "stock", stock, date=TODAY, value=5).status_code == 400
    assert _save(client, r, "stock", stock, date=TODAY, value=5, quantity=0).status_code == 400
    assert _save(client, r, "fund", 999, date=TODAY, value=5).status_code == 400
    assert _save(client, r, "house", 1, date=TODAY, value=5).status_code == 400
    assert _undo(client, r, "fund", 999).status_code == 400
