# Expense Dashboard: project guide

Local-first household finance dashboard for one household. It covers credit cards, bank accounts, long-term funds, stocks and net worth.
User-facing features are described in `README.md`.

## First principle: no personal data

**No personal data goes in the source code or in any other document that will be copied.** This repository is public, and its history can't be taken back. The rule also applies to the private notes repository.

- This covers names, account, policy, fund and card numbers (including the last four digits), real balances and amounts, and shops, employers or payees.
- It applies to code, comments, tests, docs, screenshots and commit messages. Use made-up values, and describe a check on real data without its figures.
- Real data stays in `expenses.db`, `backups/` and the bank files, which are all git-ignored.
- Check every change for real values before committing.

## Ideas and notes

The roadmap, the reasoning behind past changes (`IDEAS.md`) and Claude's notes (`memory/`) are in the private `expense-dashboard-notes` repository, cloned next to this one at `../expense-dashboard-notes`. After changing Claude's memory, copy the files to its `memory/` folder, then commit and push there.

## Run and test

```bash
python app.py              # http://localhost:5000, opens a browser, debug + auto-reload
python -m pytest tests/    # full suite, about 50 seconds
```

`expenses.db` holds the user's real data and is git-ignored. For inspection, open it read-only (`sqlite3.connect('file:expenses.db?mode=ro', uri=True)`). Make a backup before any manual change to it.

## Stack

- **Backend:** Flask (`app.py`, JSON API under `/api/*`) and SQLite through `db.py`. There is no ORM.
- **Frontend:** vanilla JS and Chart.js 3.9.1, with no build step. `index.html` holds all the CSS and markup. The `js/` files are plain scripts that share globals, so their load order at the bottom of `index.html` matters.

## Where things are

| Area | Frontend | Backend |
|---|---|---|
| Bank Accounts tab (opens first) | `js/dashboard-bank.js` | `bank_accounts`, `bank_transactions`, `bank_category_rules` |
| Credit Cards tab | `js/dashboard-credit-card.js`, import in `js/import.js` | `transactions` |
| Long-Term Funds tab | `js/dashboard-funds.js` | `funds`, `fund_balances`, `fund_fees` |
| Stocks (inside the Funds tab) | `js/dashboard-stocks.js` | `stock_holdings`, `stock_values` |
| Net Worth tab | `js/dashboard-networth.js` | `db.get_net_worth_series()` |
| Look-Through tab | `js/dashboard-lookthrough.js` | `holdings_filings`, `fund_holdings` |
| Monthly Update tab (`data-tab="monthly"`) | `js/monthly-update.js` | `monthly_updates`, `monthly_update_checks` |
| Manage view (gear button, tab id `merchants`) | `js/merchants.js`, `js/household.js` | `categories`, `household_members` |
| Backup | `js/backup.js` | `_create_backup()` in `app.py` |
| Shared helpers and tab switching | `js/shared.js`, `js/tabs.js` | |

File parsers are in `tools/`: `excel_to_json.py` (card `.xls`), `pdf_to_json.py` (card PDF), `bank_excel_to_json.py` (bank `.xlsx` and `.xls`) and `holdings_filing_to_json.py` (Look-Through `.xlsx`). `convert_data.py`, `migrate_to_db.py` and `expense_data.json` are legacy.

## How data gets in

Every file import has two steps: a preview route that parses and writes nothing, then a `/confirm` route. The card and bank confirm routes make a backup and check for duplicates again on the server.

| Data | Route | Notes |
|---|---|---|
| Credit cards | `/api/import` | One file can cover all cards. Confirming also saves merchant category rules to `tools/category_rules.json` |
| Bank files | `/api/bank-import` | Several files at once. `db.match_bank_account()` finds the account from the number in the file, by whole number only; otherwise the user chooses. Confirm saves all files or none |
| Bank balance only | `POST /api/bank-accounts/<id>/transactions` with `new_balance` | Stored as a zero-amount row with `balance_after` |
| Fund balance | `POST /api/funds/<id>/balances` | Same fund and date overwrites the entry |
| Stock value | `POST /api/stock-holdings/<id>/values` | Quantity and unit price, plus `exchange_rate` for a dollar holding; same holding and date overwrites |
| Online suggestion | `GET /api/exchange-rate`, `GET /api/stock-price` | Looks up and returns; saves nothing |
| Monthly Update value | `PUT /api/monthly-update/<round>/items/<type>/<id>` | Autosaved. Writes an ordinary fund balance, stock value or bank balance row; saving again corrects it, `DELETE` undoes it |
| Look-Through filing | `/api/lookthrough/import` | Same institution and quarter replaces the old filing |

Bank Leumi `.xls` exports are really HTML files. Since December 2026 the bank account export is a real `.xlsx` instead; `bank_excel_to_json.py` reads both and tells them apart by content. The card export is still HTML.

## Rules that are easy to break

- **Duplicates, cards:** same card, amount and merchant, with a matching billing or purchase date. Matching is one-to-one, so two genuine identical charges both survive. Both card parsers must date the same charge the same way.
- **Duplicates, bank:** same account, date, reference and amount.
- **Card dates:** `date` is aligned to the billing month. `transaction_date` is the real purchase date.
- **Bank amounts:** income is positive and expenses are negative. The server sets the sign for manual entries.
- **Bank balance:** `balance_after` is the bank's real balance and overrides the running sum, even on excluded rows. Excluded rows without it are skipped. The rule is in `_next_bank_balance()`, shared by `get_bank_accounts()` and `get_net_worth_series()`.
- **Monthly Update:** a check stores the row it wrote (`entry_id`) and what that row held before (`replaced`), so Undo can restore it. A value changed elsewhere since is left alone. It never overwrites a real bank transaction. Items are grouped by `company_name`, `brokerage_firm` and `bank_name`; real estate is left out.
- **Bank import panel:** `#bankImportPanel` exists once and is moved between the Bank Accounts and Monthly Update tabs by `placeBankImportPanel()`.
- **Net worth:** uses the last entry in each month and carries it forward. `data_months` lists the months with a real entry.
- **Three separate exclude flags:** `excluded` (one transaction), `excluded_from_net_worth` (a whole item) and `excluded_from_cash_flow` (a bank account hidden from cash-flow views but still in net worth).
- **Stock tax:** calculated only in `db._compute_stock_value()`. An empty cost basis means unknown, not zero, and the UI shows a warning instead of a guess.
- **Currency:** all stored amounts are shekels, except `price_per_unit` and `cost_basis` of a stock holding whose `currency` is `USD`. Each of its `stock_values` rows keeps its own `exchange_rate`. Without one the value is `None` and left out, with a warning (`latest_needs_rate`, `missing_rate_dates`, `direct_needs_rate`); never fill it in unasked.
- **Online lookups:** only `tools/market_data.py` uses the internet (Bank of Israel rate, Yahoo price). It sends a date and a symbol, nothing else, and only suggests values. Tests replace `market_data._get`.
- **Adding an editable bank account field:** update both `BANK_ACCOUNT_EDITABLE_FIELDS` in `db.py` and `patch_bank_account` in `app.py`, and add a test.

## Conventions

- Schema changes go in `SCHEMA` and in the migration steps in `init_db()`, which must be safe to run repeatedly.
- `db.py` functions take an optional `db_path`. Tests use a `tmp_db` fixture for `db.py` and a `client` fixture for routes, so they never touch the real database.
- Accounts, funds, stock holdings and members are soft-deleted (`is_deleted`). Transactions are deleted for real.
- Required fields are checked in `app.py`; allowed values are checked in `db.py`.
- Tables are edited directly in the cell. Small focused updates use the `.modal-overlay` pattern.
- Escape all rendered data with `escapeHtml()`. Hebrew text is common.
- Keep charts to `CHART_PALETTE` in `js/shared.js`, and check both light and dark themes.
- For a release, update the version in `tools/utils.py` and the badge in `index.html`, and add an entry to `IDEAS.md` in the notes repository. Commit style: `feat: summary (v1.39.0)`.

## Product preferences

- Never change, hide or exclude data automatically. Suggest it and let the user confirm.
- Show a warning rather than a guessed number.
- Don't add fields that nothing uses yet.
- Discuss UI changes before building them.

## Known issues

- Bank import: `verify_balance_chain()` runs only in the command-line tool, not in the browser import.

Keep this file short and current: update it in the same commit when a change makes something here wrong.
