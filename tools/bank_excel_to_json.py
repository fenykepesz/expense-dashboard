"""
Excel to JSON Converter for Bank Leumi checking-account exports.

Two formats are supported, told apart by the file's content, not its name:

1. Since December 2026: a real .xlsx workbook (see _read_xlsx_rows).
2. Before that: an ".xls" that, like the credit card export, is actually an
   HTML document. The transactions live in a <table class="xlTable">:

    row 1:  title 'תנועות בחשבון'
    row 2:  headers: תאריך | תאריך ערך | תיאור | אסמכתא | בחובה | בזכות | היתרה בש"ח | הערה
    row 3+: data rows, newest first, dates DD/MM/YYYY, amounts like "1,234.56"

Debit (בחובה) and credit (בזכות) are separate columns — exactly one is
non-zero per row. Output amounts are signed: credit → positive income,
debit → negative expense. The running balance column becomes
balance_after. The account number (e.g. 123-45678/90) appears in the
metadata header and is returned so the UI can cross-check the target
account.

Usage:
    python bank_excel_to_json.py export.xls -o transactions.json
"""

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from utils import __version__

# Column order in the transactions table
COL_DATE, COL_VALUE_DATE, COL_DESC, COL_REF, COL_DEBIT, COL_CREDIT, COL_BALANCE, COL_NOTE = range(8)

HEADER_FIRST_CELL = 'תאריך'
SUMMARY_KEYWORDS = ["סה\"כ", "סה״כ", "סך הכל", "total"]

ACCOUNT_NUMBER_RE = re.compile(r'(\d{2,4}-\d{4,6}/\d{2})')
# The .xlsx export prints the same account with a 3-digit prefix, a
# zero-padded number and the slash elsewhere: 123-45678/90 → 123-330045/67890
XLSX_ACCOUNT_NUMBER_RE = re.compile(r'(\d{2,4})-\d{3}(\d{3})/(\d{3})(\d{2})(?!\d)')

# .xlsx header text → column, including the older spellings
XLSX_HEADERS = {
    'תאריך': COL_DATE,
    'תאריך ערך': COL_VALUE_DATE,
    'תיאור': COL_DESC,
    'אסמכתה': COL_REF, 'אסמכתא': COL_REF,
    'חובה': COL_DEBIT, 'בחובה': COL_DEBIT,
    'זכות': COL_CREDIT, 'בזכות': COL_CREDIT,
    'יתרה בש"ח': COL_BALANCE, 'היתרה בש"ח': COL_BALANCE,
    'הערה': COL_NOTE,
}
XLSX_EXTRA_INFO_HEADER = 'מידע נוסף'
XLSX_REQUIRED_COLUMNS = {COL_DATE, COL_DESC, COL_DEBIT, COL_CREDIT, COL_BALANCE}


class BankLeumiAccountParser(HTMLParser):
    """Extract raw transaction rows from the xlTable of an account export."""

    def __init__(self):
        super().__init__()
        self.rows = []
        self.in_xl_table = False
        self.table_depth_in_xl = 0
        self.in_td = False
        self.current_row = []
        self.cell_text = ""
        self.full_text = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == 'table':
            if self.in_xl_table:
                self.table_depth_in_xl += 1
            elif 'xlTable' in (attrs_dict.get('class') or ''):
                self.in_xl_table = True
                self.table_depth_in_xl = 0
        elif tag == 'tr':
            self.current_row = []
        elif tag in ('td', 'th'):
            self.in_td = True
            self.cell_text = ""

    def handle_endtag(self, tag):
        if tag == 'table' and self.in_xl_table:
            if self.table_depth_in_xl > 0:
                self.table_depth_in_xl -= 1
            else:
                self.in_xl_table = False
        elif tag in ('td', 'th'):
            self.in_td = False
            self.current_row.append(self.cell_text.strip())
        elif tag == 'tr' and self.in_xl_table and self.current_row:
            self.rows.append(self.current_row)

    def handle_data(self, data):
        self.full_text.append(data)
        if self.in_td:
            self.cell_text += data


def parse_amount(raw):
    """'1,234.56' → 1234.56; returns None if unparseable."""
    cleaned = raw.replace(",", "").replace("₪", "").strip()
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_bank_date(raw):
    """DD/MM/YYYY → YYYY-MM-DD; returns None if unparseable."""
    try:
        return datetime.strptime(raw.strip(), "%d/%m/%Y").strftime("%Y-%m-%d")
    except ValueError:
        return None


def _cell_text(value):
    """An .xlsx cell as the text the HTML export would have shown."""
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r'[\u200e\u200f]', '', str(value)).strip()


def _read_html_rows(file_path):
    """(rows, account_number) from the older HTML-in-.xls export."""
    with open(file_path, 'r', encoding='utf-8') as f:
        content = f.read()
    parser = BankLeumiAccountParser()
    parser.feed(content)
    match = ACCOUNT_NUMBER_RE.search(" ".join(parser.full_text))
    return parser.rows, match.group(1) if match else ""


def _read_xlsx_rows(file_path):
    """(rows, account_number) from the .xlsx export, with each row in the
    same column order as the HTML one.

    Columns are found by header text, not position. The extra-info column
    (transfer counterparty and purpose) goes into the note.
    """
    import openpyxl

    # Opened as a stream: openpyxl rejects a path ending in .xls, which is
    # what the app's temp file is called
    with open(file_path, 'rb') as f:
        sheet = openpyxl.load_workbook(f, data_only=True).worksheets[0]
        raw_rows = [[_cell_text(v) for v in r] for r in sheet.iter_rows(values_only=True)]

    header_idx = next((i for i, r in enumerate(raw_rows)
                       if XLSX_REQUIRED_COLUMNS <= {XLSX_HEADERS.get(c) for c in r}), None)
    if header_idx is None:
        raise ValueError("Couldn't find the transactions table in this file")
    header = raw_rows[header_idx]
    position = {XLSX_HEADERS[c]: i for i, c in enumerate(header) if c in XLSX_HEADERS}
    extra_idx = header.index(XLSX_EXTRA_INFO_HEADER) if XLSX_EXTRA_INFO_HEADER in header else None

    account_number = ""
    match = XLSX_ACCOUNT_NUMBER_RE.search(" ".join(c for r in raw_rows[:header_idx] for c in r))
    if match:
        branch, start, end, suffix = match.groups()
        account_number = f"{branch}-{(start + end).lstrip('0')}/{suffix}"

    rows = []
    for raw in raw_rows[header_idx + 1:]:
        if not any(raw):
            continue
        row = [raw[position[col]] if col in position else "" for col in range(8)]
        extra = raw[extra_idx] if extra_idx is not None else ""
        row[COL_NOTE] = " | ".join(p for p in (row[COL_NOTE], extra) if p)
        rows.append(row)
    return rows, account_number


def parse_bank_export(file_path):
    """Parse a Bank Leumi account export, .xlsx or the older HTML .xls.

    Returns (transactions, account_number, skipped_count).
    Each transaction: date (ISO), description, reference, amount (signed),
    balance_after, type ('income'|'expense'), notes.
    Rows are returned oldest-first, ready for insertion.
    """
    with open(file_path, 'rb') as f:
        is_xlsx = f.read(4) == b'PK\x03\x04'
    rows, account_number = (_read_xlsx_rows if is_xlsx else _read_html_rows)(file_path)

    transactions = []
    skipped = 0
    for row in rows:
        if len(row) < 7:
            continue  # title row / malformed
        if row[COL_DATE] == HEADER_FIRST_CELL:
            continue  # header row
        if any(k in row[COL_DESC] for k in SUMMARY_KEYWORDS):
            continue

        # Older rows carry a '**' footnote marker instead of a booking date
        # ("transactions performed in accounts..."); their value date is real
        iso_date = parse_bank_date(row[COL_DATE]) or parse_bank_date(row[COL_VALUE_DATE])
        debit = parse_amount(row[COL_DEBIT])
        credit = parse_amount(row[COL_CREDIT])
        if iso_date is None or (debit is None and credit is None):
            skipped += 1
            continue

        debit = debit or 0.0
        credit = credit or 0.0
        amount = round(credit - debit, 2)
        balance = parse_amount(row[COL_BALANCE])
        note = row[COL_NOTE].strip() if len(row) > COL_NOTE else ""

        transactions.append({
            "date": iso_date,
            "description": row[COL_DESC].strip(),
            "reference": row[COL_REF].strip(),
            "amount": amount,
            "balance_after": balance,
            "type": "income" if amount >= 0 else "expense",
            "notes": note,
        })

    transactions.reverse()  # file is newest-first; return oldest-first
    return transactions, account_number, skipped


def verify_balance_chain(transactions):
    """Check that each running balance equals the previous one plus the
    transaction amount. Returns a list of mismatch descriptions.

    Same-day rows can be ordered arbitrarily by the bank, so mismatches
    are only reported when the chain breaks across the whole file, not
    within a same-date group.
    """
    mismatches = []
    prev_balance = None
    prev_date = None
    for t in transactions:
        if t["balance_after"] is None:
            continue
        if prev_balance is not None:
            expected = round(prev_balance + t["amount"], 2)
            if abs(expected - t["balance_after"]) > 0.01 and t["date"] != prev_date:
                mismatches.append(
                    f'{t["date"]} {t["description"]}: expected {expected}, got {t["balance_after"]}'
                )
        prev_balance = t["balance_after"]
        prev_date = t["date"]
    return mismatches


def main():
    parser = argparse.ArgumentParser(
        description="Convert a Bank Leumi account export to JSON."
    )
    parser.add_argument("excel", help="Path to the account export (.xlsx or .xls) file")
    parser.add_argument("-o", "--output", default=None, help="Output JSON file path")
    parser.add_argument("--version", action="version", version=f"bank_excel_to_json {__version__}")
    args = parser.parse_args()

    if not os.path.exists(args.excel):
        print(f"Error: File not found: {args.excel}")
        return

    transactions, account_number, skipped = parse_bank_export(args.excel)

    income = sum(t["amount"] for t in transactions if t["amount"] > 0)
    expense = sum(t["amount"] for t in transactions if t["amount"] < 0)
    print(f"[OK] Account {account_number or '?'}: {len(transactions)} transactions "
          f"({transactions[0]['date']} → {transactions[-1]['date']})" if transactions
          else "[!] No transactions found")
    print(f"     income: {income:,.2f}  expenses: {expense:,.2f}")
    if skipped:
        print(f"     skipped {skipped} unparseable row(s)")

    mismatches = verify_balance_chain(transactions)
    if mismatches:
        print(f"[!] {len(mismatches)} balance-chain mismatch(es):")
        for m in mismatches[:5]:
            print(f"    {m}")
    else:
        print("     balance chain: consistent")

    if args.output:
        with open(args.output, 'w', encoding='utf-8') as f:
            json.dump(transactions, f, ensure_ascii=False, indent=2)
        print(f"[OK] Wrote {args.output}")


if __name__ == "__main__":
    main()
