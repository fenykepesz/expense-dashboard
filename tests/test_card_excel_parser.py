import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
import pytest
import db
from excel_to_json import convert_excel_to_json, parse_installment

HEADER = ["מספר הכרטיס", "תאריך העסקה", "שם בית העסק", "סכום העסקה", "מטבע העסקה",
          "סכום החיוב", "מטבע חיוב העסקה", "סוג העסקה", "פרטים", "תאריך החיוב"]
INSTALLMENT_TYPE = "תשלומים על חשבון בית העסק"


def make_card_export(rows):
    """Build a synthetic Bank Leumi credit card export (HTML-in-.xls).

    rows: list of cell lists — 10 cells for the current format, 6 for the old one.
    """
    header = "".join(f"<td>{c}</td>" for c in HEADER[:len(rows[0])])
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"""
    <html><body>
    <table>
    <tr><td colspan="10"><b>עסקאות בש"ח במועד החיוב</b></td></tr>
    <tr bgcolor="#cccccc">{header}</tr>
    {body}
    </table></body></html>
    """


def row(date, merchant, amount, details="", billing="02/10/2026", card="1234"):
    kind = INSTALLMENT_TYPE if details else "רגילה"
    return [card, date, merchant, amount, "ILS", amount, "ILS", kind, details, billing]


def convert(tmp_path, rows):
    path = tmp_path / "cards.xls"
    path.write_text(make_card_export(rows), encoding="utf-8")
    expenses, _ = convert_excel_to_json(str(path), rules_path=tmp_path / "no-rules.json")
    return {e["merchant"]: e for e in expenses}


def test_parse_installment():
    assert parse_installment("עסקה בתשלומים תשלום - 4 מ - 4.") == "4/4"
    assert parse_installment("") == ""


def test_installment_row_dated_by_bill_with_purchase_date_kept(tmp_path):
    out = convert(tmp_path, [
        row("05/09/2026", "Shop A", "100"),
        row("12/09/2026", "Shop B", "50"),
        row("28/06/2026", "חנות לדוגמה", "1200", details="עסקה בתשלומים תשלום - 4 מ - 4."),
    ])
    installment = out["חנות לדוגמה"]
    assert installment["date"] == "2026-09-01"
    assert installment["month"] == "September"
    assert installment["transaction_date"] == "2026-06-28"
    assert installment["installment"] == "4/4"
    # Regular rows inside the bill's month keep their own day
    assert out["Shop A"]["date"] == "2026-09-05"
    assert out["Shop A"]["installment"] == ""


def test_boundary_row_moves_to_bill_month(tmp_path):
    out = convert(tmp_path, [
        row("31/07/2026", "WOLT", "120.50", billing="02/09/2026"),
        row("05/08/2026", "Shop A", "100", billing="02/09/2026"),
        row("20/08/2026", "Shop B", "50", billing="02/09/2026"),
    ])
    assert out["WOLT"]["date"] == "2026-08-01"
    assert out["WOLT"]["transaction_date"] == "2026-07-31"


def test_each_bill_dated_separately(tmp_path):
    # One file holding two bills: each bill's rows follow its own month
    out = convert(tmp_path, [
        row("10/08/2026", "Aug A", "10", billing="02/09/2026"),
        row("11/08/2026", "Aug B", "10", billing="02/09/2026"),
        row("10/09/2026", "Sep A", "10", billing="02/10/2026"),
        row("11/09/2026", "Sep B", "10", billing="02/10/2026"),
        row("28/06/2026", "Plan", "1200", details="תשלום - 3 מ - 4", billing="02/09/2026"),
    ])
    assert out["Plan"]["date"] == "2026-08-01"
    assert out["Sep A"]["date"] == "2026-09-10"


def test_old_six_column_export_still_parses(tmp_path):
    out = convert(tmp_path, [
        ["1234", "05/09/2026", "Shop A", "100", "ILS", "100"],
        ["1234", "06/09/2026", "Shop B", "50", "ILS", "50"],
    ])
    assert out["Shop A"]["date"] == "2026-09-05"
    assert out["Shop A"]["installment"] == ""


def test_next_installment_is_not_a_duplicate(tmp_path):
    test_db = tmp_path / "test.db"
    db.init_db(test_db)
    db.insert_transactions([
        {"date": f"2026-0{m}-01", "merchant": "חנות לדוגמה", "amount": 1200.0, "category": "Shopping",
         "month": "x", "year": 2026, "card": "1234", "installment": f"{n}/4", "transaction_date": "2026-06-28"}
        for n, m in ((1, 6), (2, 7), (3, 8))
    ], test_db)
    out = convert(tmp_path, [
        row("05/09/2026", "Shop A", "100"),
        row("28/06/2026", "חנות לדוגמה", "1200", details="עסקה בתשלומים תשלום - 4 מ - 4."),
    ])
    new, dups = db.filter_new_transactions(list(out.values()), test_db)
    assert {e["merchant"] for e in new} == {"Shop A", "חנות לדוגמה"}
    assert dups == []
