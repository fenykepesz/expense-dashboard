import io
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
import openpyxl
import pytest
import db
import app as flask_app
from bank_excel_to_json import parse_bank_export, verify_balance_chain


def make_export(rows, account_number="123-45678/90"):
    """Build a synthetic Bank Leumi account export (HTML-in-.xls).

    rows: list of 8-tuples (date, value_date, desc, ref, debit, credit, balance, note)
    """
    body = "".join(
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows
    )
    return f"""
    <HTML dir="RTL"><head><META http-equiv="Content-Type" content="text/html; charset=UTF-8"></head>
    <body>
    <table><tr><td>בנק לאומי |</td></tr>
    <tr><td>מס' חשבון: ‏{account_number}‎ תאריך</td></tr></table>
    <table class="xlTable">
    <tr><td>תנועות בחשבון</td></tr>
    <tr><td>תאריך</td><td>תאריך ערך</td><td>תיאור</td><td>אסמכתא</td><td>בחובה</td><td>בזכות</td><td>היתרה בש"ח</td><td>הערה</td></tr>
    {body}
    </table></body></HTML>
    """


STANDARD_ROWS = [
    # newest first, like the real file
    ("03/02/2026", "03/02/2026", "העברה עצמית", "555", "0.00", "5,000.00", "8,100.50", ""),
    ("15/01/2026", "15/01/2026", "שכר ינואר", "444", "0.00", "2,000.00", "3,100.50", "note!"),
    ("**\n  ", "10/01/2026", "הע. אינטרנט", "333", "1,234.56", "0.00", "1,100.50", ""),
]


@pytest.fixture
def export_file(tmp_path):
    path = tmp_path / "export.xls"
    path.write_text(make_export(STANDARD_ROWS), encoding="utf-8")
    return path


@pytest.fixture
def client(tmp_path, monkeypatch):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    db.init_db(test_db)
    flask_app.app.config["TESTING"] = True
    with flask_app.app.test_client() as c:
        yield c


def _make_account(client, name="Checking", number="45678"):
    resp = client.post("/api/bank-accounts", json={"name": name, "account_number": number})
    return resp.get_json()["accounts"][0]["id"]


def _preview(client, *files, assignments=None):
    """Preview files — bytes, or (bytes, filename) — and return the list."""
    files = [f if isinstance(f, tuple) else (f, "export.xls") for f in files]
    resp = client.post("/api/bank-import", content_type="multipart/form-data", data={
        "files": [(io.BytesIO(content), name) for content, name in files],
        "assignments": json.dumps(assignments or {}),
    })
    assert resp.status_code == 200
    return resp.get_json()["files"]


def _html(rows=None, **kw):
    return make_export(rows or STANDARD_ROWS, **kw).encode("utf-8")


def _upload(client, account_id):
    """Preview the standard export for an account chosen by hand."""
    return _preview(client, _html(), assignments={0: account_id})[0]


def _confirm(client, account_id, transactions, **extra):
    return client.post("/api/bank-import/confirm", json={
        "imports": [{"account_id": account_id, "transactions": transactions, **extra}]})


# ── Parser ───────────────────────────────────────────────────────────────────

def test_parse_returns_oldest_first_with_signed_amounts(export_file):
    txns, account_number, skipped = parse_bank_export(export_file)
    assert account_number == "123-45678/90"
    assert skipped == 0
    assert [t["date"] for t in txns] == ["2026-01-10", "2026-01-15", "2026-02-03"]
    assert txns[0]["amount"] == -1234.56 and txns[0]["type"] == "expense"
    assert txns[1]["amount"] == 2000.00 and txns[1]["type"] == "income"
    assert txns[2]["balance_after"] == 8100.50


def test_parse_footnote_date_falls_back_to_value_date(export_file):
    txns, _, _ = parse_bank_export(export_file)
    assert txns[0]["date"] == "2026-01-10"  # date cell was '**'


def test_parse_keeps_reference_and_note(export_file):
    txns, _, _ = parse_bank_export(export_file)
    assert txns[1]["reference"] == "444"
    assert txns[1]["notes"] == "note!"


def test_parse_skips_summary_rows(tmp_path):
    rows = STANDARD_ROWS + [("", "", 'סה"כ', "", "1,234.56", "7,000.00", "", "")]
    path = tmp_path / "with_total.xls"
    path.write_text(make_export(rows), encoding="utf-8")
    txns, _, _ = parse_bank_export(path)
    assert len(txns) == 3


def test_balance_chain_consistent(export_file):
    txns, _, _ = parse_bank_export(export_file)
    assert verify_balance_chain(txns) == []


# ── Parser: .xlsx export (December 2026 onwards) ─────────────────────────────

XLSX_HEADER = ["תאריך", "תאריך ערך", "תיאור", "אסמכתה", "חובה", "זכות", 'יתרה בש"ח', "הערה", "מידע נוסף"]
XLSX_ROWS = [
    # newest first, like the real file
    [datetime(2026, 2, 3), datetime(2026, 2, 3), "העברה עצמית", "555", None, 5000, 8100.5, None, "העברה מאת: ישראל ישראלי"],
    [datetime(2026, 1, 15), datetime(2026, 1, 15), "שכר ינואר", "444", None, 2000, 3100.5, "note!", None],
    [datetime(2026, 1, 10), datetime(2026, 1, 10), "הע. אינטרנט", "333", 1234.56, None, 1100.5, None, None],
]


def make_xlsx_export(rows=XLSX_ROWS, header=XLSX_HEADER):
    """Synthetic .xlsx export as bytes: a few metadata rows, then the table."""
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in ([], ["בנק לאומי | תנועות בחשבון"],
              ["מס` חשבון: 123-330045/67890 | תאריך שמירה/הדפסה: 04/02/2026"],
              [], ["יתרה", "מסגרת האשראי"], ["\u200e₪ 8,100.50", "\u200e₪ 10,000.00"], [], header, *rows):
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_matches_the_html_export(tmp_path, export_file):
    """The same transactions must come out the same from either format, or
    overlapping exports would stop being recognised as duplicates."""
    path = tmp_path / "export.xlsx"
    path.write_bytes(make_xlsx_export())
    xlsx, account_number, skipped = parse_bank_export(path)
    html, html_account_number, _ = parse_bank_export(export_file)
    assert account_number == html_account_number == "123-45678/90"
    assert skipped == 0
    strip_notes = lambda txns: [{k: v for k, v in t.items() if k != "notes"} for t in txns]
    assert strip_notes(xlsx) == strip_notes(html)
    assert verify_balance_chain(xlsx) == []


def test_xlsx_notes_include_the_extra_info(tmp_path):
    path = tmp_path / "export.xlsx"
    path.write_bytes(make_xlsx_export())
    txns, _, _ = parse_bank_export(path)
    assert [t["notes"] for t in txns] == ["", "note!", "העברה מאת: ישראל ישראלי"]


def test_xlsx_columns_found_by_header_not_position(tmp_path):
    path = tmp_path / "export.xlsx"
    path.write_bytes(make_xlsx_export([r[::-1] for r in XLSX_ROWS], XLSX_HEADER[::-1]))
    txns, _, _ = parse_bank_export(path)
    assert [t["amount"] for t in txns] == [-1234.56, 2000.0, 5000.0]


def test_api_import_xlsx(client):
    account_id = _make_account(client, number="123-45678/90")
    preview = _preview(client, (make_xlsx_export(), "export.xlsx"))[0]
    assert preview["new_count"] == 3
    assert preview["file_account_number"] == "123-45678/90"
    assert preview["account_id"] == account_id


def test_api_import_unknown_layout_is_a_clear_error(client):
    _make_account(client)
    for content in (make_xlsx_export(header=["a", "b"]), b"\xff\xfe not an export"):
        preview = _preview(client, (content, "export.xlsx"))[0]
        assert "Could not read this file" in preview["error"]
        assert preview["account_id"] is None


# ── DB duplicate filter ──────────────────────────────────────────────────────

def test_filter_new_bank_transactions(tmp_path):
    test_db = tmp_path / "test.db"
    db.init_db(test_db)
    accounts = db.add_bank_account("Checking", db_path=test_db)
    account_id = accounts[0]["id"]
    rows = [
        {"date": "2026-01-10", "description": "a", "reference": "1", "amount": -10.0, "type": "expense"},
        {"date": "2026-01-11", "description": "b", "reference": "2", "amount": 20.0, "type": "income"},
    ]
    db.insert_bank_transactions(rows[:1], account_id, test_db)
    new, dupes = db.filter_new_bank_transactions(rows, account_id, test_db)
    assert [r["reference"] for r in new] == ["2"]
    assert [r["reference"] for r in dupes] == ["1"]


def test_insert_preserves_notes(tmp_path):
    test_db = tmp_path / "test.db"
    db.init_db(test_db)
    accounts = db.add_bank_account("Checking", db_path=test_db)
    account_id = accounts[0]["id"]
    db.insert_bank_transactions(
        [{"date": "2026-01-10", "description": "a", "amount": -10.0,
          "type": "expense", "notes": "hello"}],
        account_id, test_db,
    )
    assert db.get_bank_transactions(account_id, test_db)[0]["notes"] == "hello"


# ── API ──────────────────────────────────────────────────────────────────────

def test_import_preview(client):
    account_id = _make_account(client)
    data = _upload(client, account_id)
    assert data["new_count"] == 3
    assert data["duplicate_count"] == 0
    assert data["file_account_number"] == "123-45678/90"
    assert all(t["duplicate"] is False for t in data["transactions"])


def test_import_confirm_and_reimport_skips_duplicates(client):
    account_id = _make_account(client)
    preview = _upload(client, account_id)
    confirm = _confirm(client, account_id, preview["transactions"])
    assert confirm.status_code == 201
    assert confirm.get_json()["inserted"] == 3

    # Same file again: everything is a duplicate, nothing gets inserted
    preview2 = _upload(client, account_id)
    assert preview2["new_count"] == 0
    assert preview2["duplicate_count"] == 3
    confirm2 = _confirm(client, account_id, preview2["transactions"])
    assert confirm2.get_json()["inserted"] == 0
    assert confirm2.get_json()["skipped_duplicates"] == 3
    assert len(client.get(f"/api/bank-accounts/{account_id}/transactions").get_json()) == 3


def test_all_transactions_listing_includes_account_name(client):
    account_id = _make_account(client, name="Main")
    preview = _upload(client, account_id)
    _confirm(client, account_id, preview["transactions"])
    rows = client.get("/api/bank-transactions").get_json()
    assert len(rows) == 3
    assert all(r["account_name"] == "Main" for r in rows)


def test_all_transactions_listing_omits_deleted_accounts(client):
    account_id = _make_account(client, name="Doomed")
    preview = _upload(client, account_id)
    _confirm(client, account_id, preview["transactions"])
    client.delete(f"/api/bank-accounts/{account_id}")
    assert client.get("/api/bank-transactions").get_json() == []


def test_patch_bank_transaction_category(client):
    account_id = _make_account(client)
    preview = _upload(client, account_id)
    _confirm(client, account_id, preview["transactions"])
    txn = client.get("/api/bank-transactions").get_json()[0]
    resp = client.patch(f"/api/bank-transactions/{txn['id']}", json={"category": "Groceries"})
    assert resp.status_code == 200
    updated = client.get("/api/bank-transactions").get_json()
    assert next(t for t in updated if t["id"] == txn["id"])["category"] == "Groceries"


def test_import_rejects_non_excel(client):
    assert "Unsupported file type" in _preview(client, (b"%PDF", "statement.pdf"))[0]["error"]


def test_import_rejects_file_without_transactions(client):
    preview = _preview(client, b"<html><body>nothing here</body></html>")[0]
    assert "No transactions found" in preview["error"]


# ── Account recognition and several files at once ────────────────────────────

def _accounts(client):
    return {a["name"]: a for a in client.get("/api/bank-accounts").get_json()}


def _rows_of(client, account_id):
    return client.get(f"/api/bank-accounts/{account_id}/transactions").get_json()


def test_files_go_to_the_accounts_they_name(client):
    _make_account(client, "First", "111-22222/33")
    _make_account(client, "Second", "123-45678/90")
    ids = {name: a["id"] for name, a in _accounts(client).items()}
    previews = _preview(client, _html(), _html(account_number="111-22222/33"))
    assert [p["account_id"] for p in previews] == [ids["Second"], ids["First"]]
    assert all(p["recognised"] for p in previews)

    resp = client.post("/api/bank-import/confirm", json={"imports": [
        {"account_id": p["account_id"], "transactions": p["transactions"]} for p in previews]})
    assert resp.status_code == 201
    assert resp.get_json()["inserted"] == 6
    assert [len(_rows_of(client, i)) for i in ids.values()] == [3, 3]


def test_account_number_matching_ignores_formatting_only(client):
    account_id = _make_account(client, number=" 123 045678/90 ")
    assert _preview(client, _html())[0]["account_id"] == account_id


@pytest.mark.parametrize("numbers", [
    [""],                                # nothing saved
    ["45678"],                           # only part of the number
    ["123-45678/90", "123-45678/90"],    # two accounts share it
])
def test_account_is_never_guessed(client, numbers):
    for n in numbers:
        _make_account(client, number=n)
    preview = _preview(client, _html())[0]
    assert preview["account_id"] is None
    assert preview["recognised"] is False
    assert preview["new_count"] == 3


def test_deleted_account_is_not_recognised(client):
    account_id = _make_account(client, number="123-45678/90")
    client.delete(f"/api/bank-accounts/{account_id}")
    assert _preview(client, _html())[0]["account_id"] is None


def test_recognised_account_wins_over_an_assignment(client):
    right = _make_account(client, "Right", "123-45678/90")
    _make_account(client, "Other", "")
    other = _accounts(client)["Other"]["id"]
    assert _preview(client, _html(), assignments={0: other})[0]["account_id"] == right


def test_one_bad_file_does_not_stop_the_others(client):
    _make_account(client, number="123-45678/90")
    bad, good = _preview(client, (b"%PDF", "statement.pdf"), _html())
    assert "error" in bad
    assert good["new_count"] == 3


def test_overlapping_files_for_one_account_save_shared_rows_once(client):
    account_id = _make_account(client, number="123-45678/90")
    older, newer = _preview(client, _html(STANDARD_ROWS[1:]), _html())
    assert (older["new_count"], older["duplicate_count"]) == (2, 0)
    assert (newer["new_count"], newer["duplicate_count"]) == (1, 2)
    resp = client.post("/api/bank-import/confirm", json={"imports": [
        {"account_id": account_id, "transactions": p["transactions"]} for p in (older, newer)]})
    assert [r["inserted"] for r in resp.get_json()["results"]] == [2, 1]
    assert len(_rows_of(client, account_id)) == 3


def test_confirm_saves_all_files_or_none(client):
    account_id = _make_account(client, number="123-45678/90")
    rows = _preview(client, _html())[0]["transactions"]
    resp = client.post("/api/bank-import/confirm", json={"imports": [
        {"account_id": account_id, "transactions": rows},
        {"account_id": 9999, "transactions": rows}]})
    assert resp.status_code == 400
    assert _rows_of(client, account_id) == []


def test_confirm_requires_an_account_for_every_file(client):
    rows = _preview(client, _html())[0]["transactions"]
    assert _confirm(client, None, rows).status_code == 400
    assert client.post("/api/bank-import/confirm", json={}).status_code == 400


def test_saving_the_account_number_makes_it_recognised_next_time(client):
    account_id = _make_account(client, number="")
    preview = _upload(client, account_id)
    _confirm(client, account_id, preview["transactions"], save_account_number=preview["file_account_number"])
    assert _preview(client, _html())[0]["recognised"] is True


def test_saving_the_account_number_never_replaces_one(client):
    account_id = _make_account(client, number="111-22222/33")
    rows = _upload(client, account_id)["transactions"]
    _confirm(client, account_id, rows, save_account_number="123-45678/90")
    assert _accounts(client)["Checking"]["account_number"] == "111-22222/33"


# ── Bank category rules ──────────────────────────────────────────────────────

def _import(client, account_id):
    preview = _upload(client, account_id)
    _confirm(client, account_id, preview["transactions"])


def test_preview_is_uncategorized_without_rules(client):
    account_id = _make_account(client)
    data = _upload(client, account_id)
    assert all(t["category"] == "Uncategorized" for t in data["transactions"])


def test_preview_suggests_category_from_rule(client):
    client.put("/api/bank-category-rules", json={"description": "שכר ינואר", "category": "Salary"})
    account_id = _make_account(client)
    data = _upload(client, account_id)
    by_desc = {t["description"]: t["category"] for t in data["transactions"]}
    assert by_desc["שכר ינואר"] == "Salary"
    assert by_desc["העברה עצמית"] == "Uncategorized"


def test_rule_match_is_exact_not_substring(client):
    client.put("/api/bank-category-rules", json={"description": "העברה", "category": "Transfers"})
    account_id = _make_account(client)
    data = _upload(client, account_id)
    assert all(t["category"] == "Uncategorized" for t in data["transactions"])


def test_confirm_stores_category_chosen_in_preview(client):
    account_id = _make_account(client)
    preview = _upload(client, account_id)
    for t in preview["transactions"]:
        t["category"] = "Groceries"
    _confirm(client, account_id, preview["transactions"])
    rows = client.get("/api/bank-transactions").get_json()
    assert all(r["category"] == "Groceries" for r in rows)


def test_save_rule_without_fill_leaves_existing_rows(client):
    account_id = _make_account(client)
    _import(client, account_id)
    resp = client.put("/api/bank-category-rules", json={"description": "שכר ינואר", "category": "Salary"})
    assert resp.get_json()["filled"] == 0
    assert all(r["category"] == "Uncategorized" for r in client.get("/api/bank-transactions").get_json())


def test_save_rule_with_fill_only_touches_uncategorized(client):
    account_id = _make_account(client)
    _import(client, account_id)
    _make_account(client, name="Second", number="999")
    second_id = next(a["id"] for a in client.get("/api/bank-accounts").get_json() if a["name"] == "Second")
    _import(client, second_id)
    rows = [r for r in client.get("/api/bank-transactions").get_json() if r["description"] == "שכר ינואר"]
    assert len(rows) == 2
    client.patch(f"/api/bank-transactions/{rows[0]['id']}", json={"category": "Gifts"})

    resp = client.put("/api/bank-category-rules",
                      json={"description": "שכר ינואר", "category": "Salary", "fill_existing": True})
    assert resp.get_json()["filled"] == 1
    cats = {r["id"]: r["category"] for r in client.get("/api/bank-transactions").get_json()}
    assert cats[rows[0]["id"]] == "Gifts"   # user's own choice is kept
    assert cats[rows[1]["id"]] == "Salary"


def test_rule_upsert_and_listing_counts(client):
    account_id = _make_account(client)
    _import(client, account_id)
    client.put("/api/bank-category-rules", json={"description": "שכר ינואר", "category": "Salary"})
    rules = client.put("/api/bank-category-rules",
                       json={"description": "שכר ינואר", "category": "Income"}).get_json()["rules"]
    assert rules == [{"description": "שכר ינואר", "category": "Income", "match_count": 1}]


def test_delete_rule(client):
    client.put("/api/bank-category-rules", json={"description": 'משיכת מט"ח', "category": "Travel"})
    resp = client.delete("/api/bank-category-rules", json={"description": 'משיכת מט"ח'})
    assert resp.status_code == 200
    assert resp.get_json()["rules"] == []


def test_rule_requires_description_and_category(client):
    assert client.put("/api/bank-category-rules", json={"description": "x"}).status_code == 400
    assert client.put("/api/bank-category-rules", json={"category": "x"}).status_code == 400
    assert client.delete("/api/bank-category-rules", json={}).status_code == 400


def test_deleting_category_removes_its_bank_rules(client):
    client.post("/api/categories", json={"name": "Temp Cat"})
    client.put("/api/bank-category-rules", json={"description": "שכר ינואר", "category": "Temp Cat"})
    client.delete("/api/categories/Temp Cat")
    assert client.get("/api/bank-category-rules").get_json() == []
