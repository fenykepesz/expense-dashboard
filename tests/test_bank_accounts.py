import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import db
import app as flask_app


@pytest.fixture
def tmp_db(tmp_path):
    path = tmp_path / "test.db"
    db.init_db(path)
    return path


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    db.init_db(test_db)
    flask_app.app.config["TESTING"] = True
    with flask_app.app.test_client() as c:
        yield c


# ── DB-level: bank accounts ──────────────────────────────────────────────────

def test_get_bank_accounts_empty_by_default(tmp_db):
    assert db.get_bank_accounts(tmp_db) == []


def test_add_bank_account(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    names = [a["name"] for a in accounts]
    assert "Checking" in names


def test_add_bank_account_with_owner_and_number(tmp_db):
    members = db.add_household_member("Dad", tmp_db)
    owner_id = members[0]["id"]
    accounts = db.add_bank_account("Checking", owner_id=owner_id, account_number="123-45678/90", db_path=tmp_db)
    assert accounts[0]["owner_id"] == owner_id
    assert accounts[0]["owner_name"] == "Dad"
    assert accounts[0]["account_number"] == "123-45678/90"


def test_delete_bank_account_soft_deletes(tmp_db):
    accounts = db.add_bank_account("Temp Account", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.delete_bank_account(account_id, tmp_db)
    names = [a["name"] for a in db.get_bank_accounts(tmp_db)]
    assert "Temp Account" not in names


def test_get_bank_accounts_current_balance_is_none_without_transactions(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    assert accounts[0]["current_balance"] is None


def test_get_bank_accounts_current_balance_matches_new_balance_entry(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-08-08", "description": "Balance check", "amount": 0,
          "type": "income", "balance_after": 12345.67}],
        account_id, db_path=tmp_db,
    )
    accounts = db.get_bank_accounts(tmp_db)
    assert accounts[0]["current_balance"] == 12345.67


@pytest.mark.parametrize("last_row, expected", [
    ({"amount": -40000, "balance_after": 10000.0}, 10000.0),  # imported: the bank's balance counts
    ({"amount": -40000}, 50000.0),                            # manual: excluded means ignored
])
def test_excluded_latest_row_gives_same_balance_everywhere(tmp_db, last_row, expected):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions([
        {"date": "2026-09-01", "description": "Opening", "amount": 50000, "type": "income", "balance_after": 50000.0},
        {"date": "2026-09-02", "description": "Buy fund", "type": "expense", **last_row},
    ], account_id, db_path=tmp_db)
    buy_id = next(t["id"] for t in db.get_bank_transactions(account_id, tmp_db) if t["description"] == "Buy fund")
    db.set_bank_transaction_excluded(buy_id, True, tmp_db)
    assert db.get_bank_accounts(tmp_db)[0]["current_balance"] == expected
    assert db.get_net_worth_series(tmp_db)["series"][0]["balances"][-1] == expected


def test_get_bank_accounts_current_balance_matches_net_worth_series(tmp_db):
    """These must never disagree — both are computed with the same walk."""
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-08-01", "description": "Deposit", "amount": 500, "type": "income"},
         {"date": "2026-08-15", "description": "Groceries", "amount": -50, "type": "expense"}],
        account_id, db_path=tmp_db,
    )
    current = db.get_bank_accounts(tmp_db)[0]["current_balance"]
    series = db.get_net_worth_series(tmp_db)
    bank_item = next(s for s in series["series"] if s["kind"] == "bank")
    assert current == bank_item["balances"][-1] == 450.0


def test_get_bank_accounts_current_balance_ignores_excluded_transactions(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-08-01", "description": "Deposit", "amount": 500, "type": "income"}],
        account_id, db_path=tmp_db,
    )
    tx_id = db.get_bank_transactions(account_id, tmp_db)[0]["id"]
    db.set_bank_transaction_excluded(tx_id, True, tmp_db)
    accounts = db.get_bank_accounts(tmp_db)
    assert accounts[0]["current_balance"] is None


def test_get_bank_accounts_last_imported_date_is_none_without_transactions(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    assert accounts[0]["last_imported_date"] is None


def test_get_bank_accounts_last_imported_date_uses_imported_at_not_transaction_date(tmp_db):
    """Deliberately NOT the transaction's own date — the user wants "when did
    I last add data for this account" (a routine/freshness question), not
    "what date does the balance reflect." A transaction dated far in the
    past, imported today, should show today's date, not its own old date."""
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-01-15", "description": "Old transaction, imported later", "amount": 100, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-08-30T10:00:00",
    )
    accounts = db.get_bank_accounts(tmp_db)
    assert accounts[0]["last_imported_date"] == "2026-08-30"


def test_get_bank_accounts_last_imported_date_is_the_most_recent_import(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-07-01", "description": "First import", "amount": 100, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-08-07T14:06:32",
    )
    db.insert_bank_transactions(
        [{"date": "2026-08-01", "description": "Second import", "amount": 50, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-09-04T15:00:00",
    )
    accounts = db.get_bank_accounts(tmp_db)
    assert accounts[0]["last_imported_date"] == "2026-09-04"


def test_get_bank_accounts_last_imported_date_includes_excluded_rows(tmp_db):
    """An excluded transaction was still real data added on a real date —
    exclusion is a cash-flow-reporting choice, not a statement about
    whether the account's data itself is stale."""
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-08-10", "description": "Old", "amount": 100, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-08-10T09:00:00",
    )
    db.insert_bank_transactions(
        [{"date": "2026-08-30", "description": "Self-transfer", "amount": 500, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-08-30T09:00:00",
    )
    tx_id = db.get_bank_transactions(account_id, tmp_db)[0]["id"]
    db.set_bank_transaction_excluded(tx_id, True, tmp_db)
    accounts = db.get_bank_accounts(tmp_db)
    assert accounts[0]["last_imported_date"] == "2026-08-30"


def test_get_bank_accounts_last_imported_date_is_per_account(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    accounts = db.add_bank_account("Savings", db_path=tmp_db)
    checking_id = next(a["id"] for a in accounts if a["name"] == "Checking")
    savings_id = next(a["id"] for a in accounts if a["name"] == "Savings")
    db.insert_bank_transactions(
        [{"date": "2026-08-01", "description": "A", "amount": 10, "type": "income"}],
        checking_id, db_path=tmp_db, imported_at="2026-08-05T09:00:00",
    )
    db.insert_bank_transactions(
        [{"date": "2026-08-01", "description": "B", "amount": 20, "type": "income"}],
        savings_id, db_path=tmp_db, imported_at="2026-08-25T09:00:00",
    )
    accounts = {a["name"]: a for a in db.get_bank_accounts(tmp_db)}
    assert accounts["Checking"]["last_imported_date"] == "2026-08-05"
    assert accounts["Savings"]["last_imported_date"] == "2026-08-25"


def test_net_worth_series_bank_latest_date_matches_get_bank_accounts(tmp_db):
    """The Net Worth item pills and the Bank Accounts tab must never show
    two different dates for the same account — both are computed from the
    same underlying value."""
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-08-30", "description": "Latest", "amount": 100, "type": "income"}],
        account_id, db_path=tmp_db, imported_at="2026-08-30T09:00:00",
    )
    expected = db.get_bank_accounts(tmp_db)[0]["last_imported_date"]
    series = db.get_net_worth_series(tmp_db)
    bank_item = next(s for s in series["series"] if s["kind"] == "bank")
    assert bank_item["latest_date"] == expected == "2026-08-30"


def test_delete_nonexistent_bank_account_raises(tmp_db):
    with pytest.raises(ValueError):
        db.delete_bank_account(9999, tmp_db)


def test_add_bank_account_excluded_from_net_worth_defaults_false(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    assert accounts[0]["excluded_from_net_worth"] == 0


def test_toggle_bank_account_excluded_from_net_worth(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    updated = db.update_bank_account(account_id, {"excluded_from_net_worth": 1}, tmp_db)
    assert updated[0]["excluded_from_net_worth"] == 1
    # Still appears in get_bank_accounts — exclusion only affects net worth
    restored = db.update_bank_account(account_id, {"excluded_from_net_worth": 0}, tmp_db)
    assert restored[0]["excluded_from_net_worth"] == 0


def test_add_bank_account_excluded_from_cash_flow_defaults_false(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    assert accounts[0]["excluded_from_cash_flow"] == 0


def test_toggle_bank_account_excluded_from_cash_flow(tmp_db):
    """A 'holding only' account — still a completely normal bank_account
    (net worth, get_bank_accounts) — the flag only tells the frontend to
    leave it out of the cash-flow tab's transaction-level views."""
    accounts = db.add_bank_account("USD Account", db_path=tmp_db)
    account_id = accounts[0]["id"]
    updated = db.update_bank_account(account_id, {"excluded_from_cash_flow": 1}, tmp_db)
    assert updated[0]["excluded_from_cash_flow"] == 1
    # Still a real bank account otherwise — get_bank_accounts still lists it
    still_listed = [a["name"] for a in db.get_bank_accounts(tmp_db)]
    assert "USD Account" in still_listed
    restored = db.update_bank_account(account_id, {"excluded_from_cash_flow": 0}, tmp_db)
    assert restored[0]["excluded_from_cash_flow"] == 0


def test_bank_account_excluded_from_cash_flow_still_counts_in_net_worth(tmp_db):
    account_id = db.add_bank_account("USD Account", db_path=tmp_db)[0]["id"]
    db.update_bank_account(account_id, {"excluded_from_cash_flow": 1}, tmp_db)
    db.insert_bank_transactions(
        [{"date": "2026-08-08", "description": "Balance check", "amount": 0,
          "type": "income", "balance_after": 5000.0}],
        account_id, db_path=tmp_db,
    )
    series = db.get_net_worth_series(tmp_db)
    bank_item = next(s for s in series["series"] if s["kind"] == "bank")
    assert bank_item["balances"][-1] == 5000.0


def test_update_bank_account_owner(tmp_db):
    """Owner is only ever set at creation time otherwise — this is the only
    way to reassign it afterward, so it must go through update_bank_account
    like every other editable field."""
    members = db.add_household_member("Dad", tmp_db)
    owner_id = members[0]["id"]
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    updated = db.update_bank_account(account_id, {"owner_id": owner_id}, tmp_db)
    assert updated[0]["owner_id"] == owner_id
    assert updated[0]["owner_name"] == "Dad"
    cleared = db.update_bank_account(account_id, {"owner_id": None}, tmp_db)
    assert cleared[0]["owner_id"] is None
    assert cleared[0]["owner_name"] is None


def test_update_nonexistent_bank_account_raises(tmp_db):
    with pytest.raises(ValueError):
        db.update_bank_account(9999, {"excluded_from_net_worth": 1}, tmp_db)


def test_update_bank_account_empty_fields_is_noop(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    updated = db.update_bank_account(accounts[0]["id"], {}, tmp_db)
    assert updated[0]["name"] == "Checking"


def test_bank_account_risk_level_defaults_unrated(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    assert accounts[0]["risk_level"] == 0
    assert accounts[0]["risk_note"] == ""


def test_update_bank_account_risk_level(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    account_id = accounts[0]["id"]
    updated = db.update_bank_account(account_id, {"risk_level": 1, "risk_note": "cash"}, tmp_db)
    assert updated[0]["risk_level"] == 1
    assert updated[0]["risk_note"] == "cash"


def test_update_bank_account_invalid_risk_level_raises(tmp_db):
    accounts = db.add_bank_account("Checking", db_path=tmp_db)
    with pytest.raises(ValueError):
        db.update_bank_account(accounts[0]["id"], {"risk_level": 42}, tmp_db)


def test_household_member_delete_blocked_when_owns_bank_account(tmp_db):
    members = db.add_household_member("Mom", tmp_db)
    owner_id = members[0]["id"]
    db.add_bank_account("Mom's Checking", owner_id=owner_id, db_path=tmp_db)
    with pytest.raises(ValueError):
        db.delete_household_member(owner_id, tmp_db)


# ── DB-level: bank transactions ──────────────────────────────────────────────

def test_insert_bank_transaction_expense(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    count = db.insert_bank_transactions(
        [{"date": "2026-01-15", "description": "Groceries", "amount": -150.0, "type": "expense"}],
        account_id, tmp_db,
    )
    assert count == 1
    rows = db.get_bank_transactions(account_id, tmp_db)
    assert rows[0]["amount"] == -150.0
    assert rows[0]["type"] == "expense"
    assert rows[0]["month"] == "January"
    assert rows[0]["year"] == 2026


def test_insert_bank_transaction_income(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-01-01", "description": "Salary", "amount": 15000.0, "type": "income"}],
        account_id, tmp_db,
    )
    rows = db.get_bank_transactions(account_id, tmp_db)
    assert rows[0]["amount"] == 15000.0
    assert rows[0]["type"] == "income"


def test_insert_bank_transaction_optional_fields_default(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-01-01", "description": "Misc", "amount": -10.0, "type": "expense"}],
        account_id, tmp_db,
    )
    rows = db.get_bank_transactions(account_id, tmp_db)
    assert rows[0]["category"] == "Uncategorized"
    assert rows[0]["reference"] == ""
    assert rows[0]["balance_after"] is None
    assert rows[0]["excluded"] == 0
    assert rows[0]["notes"] == ""


def test_get_bank_transactions_filtered_by_account(tmp_db):
    db.add_bank_account("Checking", db_path=tmp_db)
    accounts = db.add_bank_account("Savings", db_path=tmp_db)
    a1 = next(a["id"] for a in accounts if a["name"] == "Checking")
    a2 = next(a["id"] for a in accounts if a["name"] == "Savings")
    db.insert_bank_transactions([{"date": "2026-01-01", "description": "X", "amount": -1, "type": "expense"}], a1, tmp_db)
    db.insert_bank_transactions([{"date": "2026-01-01", "description": "Y", "amount": -2, "type": "expense"}], a2, tmp_db)
    assert len(db.get_bank_transactions(a1, tmp_db)) == 1
    assert len(db.get_bank_transactions(a2, tmp_db)) == 1
    assert len(db.get_bank_transactions(db_path=tmp_db)) == 2


def test_set_bank_transaction_excluded(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions([{"date": "2026-01-01", "description": "X", "amount": -1, "type": "expense"}], account_id, tmp_db)
    txn_id = db.get_bank_transactions(account_id, tmp_db)[0]["id"]
    db.set_bank_transaction_excluded(txn_id, True, tmp_db)
    assert db.get_bank_transactions(account_id, tmp_db)[0]["excluded"] == 1


def test_set_bank_transaction_note(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions([{"date": "2026-01-01", "description": "X", "amount": -1, "type": "expense"}], account_id, tmp_db)
    txn_id = db.get_bank_transactions(account_id, tmp_db)[0]["id"]
    db.set_bank_transaction_note(txn_id, "  some note  ", tmp_db)
    assert db.get_bank_transactions(account_id, tmp_db)[0]["notes"] == "some note"


def test_delete_bank_transaction(tmp_db):
    account_id = db.add_bank_account("Checking", db_path=tmp_db)[0]["id"]
    db.insert_bank_transactions([{"date": "2026-01-01", "description": "X", "amount": -1, "type": "expense"}], account_id, tmp_db)
    txn_id = db.get_bank_transactions(account_id, tmp_db)[0]["id"]
    db.delete_bank_transaction(txn_id, tmp_db)
    assert db.get_bank_transactions(account_id, tmp_db) == []


# ── Route-level ──────────────────────────────────────────────────────────────

def test_get_bank_accounts_route_empty(client):
    resp = client.get("/api/bank-accounts")
    assert resp.status_code == 200
    assert resp.get_json() == []


def test_create_bank_account_route(client):
    resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    assert resp.status_code == 201
    names = [a["name"] for a in resp.get_json()["accounts"]]
    assert "Checking" in names


def test_create_bank_account_missing_name_returns_400(client):
    resp = client.post("/api/bank-accounts", json={})
    assert resp.status_code == 400


def test_delete_bank_account_route(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.delete(f"/api/bank-accounts/{account_id}")
    assert resp.status_code == 200
    assert resp.get_json()["accounts"] == []


def test_patch_bank_account_route_toggles_net_worth_exclude(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={"excluded_from_net_worth": True})
    assert resp.status_code == 200
    account = next(a for a in resp.get_json()["accounts"] if a["id"] == account_id)
    assert account["excluded_from_net_worth"] == 1


def test_patch_bank_account_route_updates_owner(client):
    member_resp = client.post("/api/household-members", json={"name": "Dad"})
    owner_id = member_resp.get_json()["members"][0]["id"]
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={"owner_id": owner_id})
    assert resp.status_code == 200
    account = next(a for a in resp.get_json()["accounts"] if a["id"] == account_id)
    assert account["owner_id"] == owner_id
    assert account["owner_name"] == "Dad"


def test_patch_bank_account_route_toggles_cash_flow_exclude(client):
    """Regression test: app.py's PATCH route has its own manual field
    allowlist, separate from db.py's BANK_ACCOUNT_EDITABLE_FIELDS — adding a
    field to one without the other silently makes the route reject it with
    "no editable fields provided" even though the field is otherwise fully
    wired up. Caught exactly this way once already for excluded_from_cash_flow."""
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={"excluded_from_cash_flow": True})
    assert resp.status_code == 200
    account = next(a for a in resp.get_json()["accounts"] if a["id"] == account_id)
    assert account["excluded_from_cash_flow"] == 1


def test_patch_bank_account_route_missing_field_returns_400(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={})
    assert resp.status_code == 400


def test_patch_nonexistent_bank_account_route_returns_400(client):
    resp = client.patch("/api/bank-accounts/9999", json={"excluded_from_net_worth": True})
    assert resp.status_code == 400


def test_patch_bank_account_route_updates_risk_level(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={"risk_level": 1, "risk_note": "cash"})
    assert resp.status_code == 200
    account = next(a for a in resp.get_json()["accounts"] if a["id"] == account_id)
    assert account["risk_level"] == 1
    assert account["risk_note"] == "cash"


def test_patch_bank_account_route_invalid_risk_level_returns_400(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.patch(f"/api/bank-accounts/{account_id}", json={"risk_level": 100})
    assert resp.status_code == 400


def test_create_bank_transaction_route_expense_sign(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "Groceries", "type": "expense", "amount": 150,
    })
    assert resp.status_code == 201
    txns = resp.get_json()["transactions"]
    assert txns[0]["amount"] == -150.0


def test_create_bank_transaction_route_income_sign(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "Salary", "type": "income", "amount": 15000,
    })
    assert resp.status_code == 201
    txns = resp.get_json()["transactions"]
    assert txns[0]["amount"] == 15000.0


def test_create_bank_transaction_missing_fields_returns_400(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={"date": "2026-01-01"})
    assert resp.status_code == 400


def test_create_bank_transaction_invalid_type_returns_400(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "X", "type": "bogus", "amount": 1,
    })
    assert resp.status_code == 400


def test_create_bank_transaction_new_balance_mode_sets_balance_after(client):
    """For accounts with close to no real activity — record today's actual
    balance directly rather than computing a delta transaction."""
    create_resp = client.post("/api/bank-accounts", json={"name": "USD Account"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-08-01", "description": "Balance check", "new_balance": 5000.0,
    })
    assert resp.status_code == 201
    txns = resp.get_json()["transactions"]
    assert txns[0]["balance_after"] == 5000.0
    assert txns[0]["amount"] == 0


def test_create_bank_transaction_new_balance_mode_anchors_running_balance(client):
    """Two balance-mode entries in a row should each independently snap the
    running balance to whatever was typed, regardless of the prior value —
    no delta math, unlike normal amount-based transactions."""
    create_resp = client.post("/api/bank-accounts", json={"name": "USD Account"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-08-01", "description": "First check", "new_balance": 5000.0,
    })
    client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-09-01", "description": "Second check", "new_balance": 5200.0,
    })
    series = db.get_net_worth_series()
    bank_item = next(s for s in series["series"] if s["kind"] == "bank")
    assert bank_item["balances"][-1] == 5200.0


def test_create_bank_transaction_new_balance_missing_description_returns_400(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "new_balance": 100,
    })
    assert resp.status_code == 400


def test_get_bank_account_transactions_route(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "X", "type": "expense", "amount": 1,
    })
    resp = client.get(f"/api/bank-accounts/{account_id}/transactions")
    assert resp.status_code == 200
    assert len(resp.get_json()) == 1


def test_patch_bank_transaction_excluded_route(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    txn_resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "X", "type": "expense", "amount": 1,
    })
    txn_id = txn_resp.get_json()["transactions"][0]["id"]
    resp = client.patch(f"/api/bank-transactions/{txn_id}", json={"excluded": True})
    assert resp.status_code == 200
    rows = client.get(f"/api/bank-accounts/{account_id}/transactions").get_json()
    assert rows[0]["excluded"] == 1


def test_delete_bank_transaction_route(client):
    create_resp = client.post("/api/bank-accounts", json={"name": "Checking"})
    account_id = create_resp.get_json()["accounts"][0]["id"]
    txn_resp = client.post(f"/api/bank-accounts/{account_id}/transactions", json={
        "date": "2026-01-01", "description": "X", "type": "expense", "amount": 1,
    })
    txn_id = txn_resp.get_json()["transactions"][0]["id"]
    resp = client.delete(f"/api/bank-transactions/{txn_id}")
    assert resp.status_code == 200
    rows = client.get(f"/api/bank-accounts/{account_id}/transactions").get_json()
    assert rows == []
