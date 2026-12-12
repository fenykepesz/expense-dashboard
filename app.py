import json
import math
import os
import sys
import tempfile
import threading
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, send_file, send_from_directory, request

sys.path.insert(0, str(Path(__file__).parent / "tools"))
from utils import load_category_rules, save_category_rules

import db
import market_data

app = Flask(__name__, static_folder='.', static_url_path='')

CONFIG_PATH = Path(__file__).parent / "config.json"
DEFAULT_BACKUP_PATH = Path(__file__).parent / "backups"
AUTO_BACKUP_DAYS = 30


# ── Config helpers ────────────────────────────────────────────────────────────

def _load_config():
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"backup_path": str(DEFAULT_BACKUP_PATH)}


def _save_config(config):
    CONFIG_PATH.write_text(json.dumps(config, indent=4), encoding="utf-8")


def _backup_dir():
    # Route ALL backup writes away from the real folder under TESTING —
    # import-confirm and manual download also create backups, not just the
    # periodic auto-backup
    if app.config.get('TESTING'):
        return Path(tempfile.gettempdir()) / "expense-dashboard-test-backups"
    return Path(_load_config().get("backup_path", str(DEFAULT_BACKUP_PATH)))


# ── Backup helpers ────────────────────────────────────────────────────────────

def _create_backup():
    """Create a timestamped zip of the DB. Returns the zip path."""
    backup_dir = _backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
    zip_path = backup_dir / f"backup_{timestamp}.zip"

    # Use SQLite backup API for a consistent snapshot
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        import sqlite3
        src = sqlite3.connect(str(db.DB_PATH))
        dst = sqlite3.connect(tmp_path)
        src.backup(dst)
        dst.close()
        src.close()
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(tmp_path, "expenses.db")
    finally:
        os.unlink(tmp_path)

    db.set_setting("last_backup_at", datetime.now().isoformat(timespec="seconds"))

    # Keep only the 10 most recent backups
    backups = sorted(backup_dir.glob("backup_*.zip"))
    for old in backups[:-10]:
        old.unlink()

    return zip_path


def _maybe_auto_backup():
    """Auto-backup if last backup is older than AUTO_BACKUP_DAYS days (or never)."""
    # Test clients run against throwaway DBs — backing those up would write
    # junk zips into the real backup folder and prune out genuine backups
    if app.config.get('TESTING'):
        return
    last = db.get_setting("last_backup_at")
    if last:
        try:
            if (datetime.now() - datetime.fromisoformat(last)).days < AUTO_BACKUP_DAYS:
                return
        except ValueError:
            pass
    try:
        _create_backup()
    except Exception:
        pass  # Never fail a request due to backup error


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return send_from_directory('.', 'index.html')


# --- Transactions ---

@app.route('/api/transactions')
def get_transactions():
    _maybe_auto_backup()
    return jsonify(db.get_all_transactions())


@app.route('/api/transactions/<int:transaction_id>', methods=['DELETE'])
def delete_transaction(transaction_id):
    db.delete_transaction(transaction_id)
    return jsonify({'deleted': transaction_id})


@app.route('/api/transactions/<int:transaction_id>', methods=['PATCH'])
def patch_transaction(transaction_id):
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'request body required'}), 400
    if 'excluded' in data:
        db.set_transaction_excluded(transaction_id, data['excluded'])
    if 'notes' in data:
        db.set_transaction_note(transaction_id, data['notes'])
    return jsonify({'id': transaction_id, **{k: data[k] for k in ('excluded', 'notes') if k in data}})


# --- Import ---

@app.route('/api/import', methods=['POST'])
def import_file():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400

    f = request.files['file']
    filename = (f.filename or '').lower()

    exchange_rates = {}
    for key in ('usd_rate', 'eur_rate', 'gbp_rate'):
        val = request.form.get(key)
        if val:
            currency = key.split('_')[0].upper()
            try:
                exchange_rates[currency] = float(val)
            except ValueError:
                pass

    suffix = '.pdf' if filename.endswith('.pdf') else '.xls'
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        f.save(tmp.name)
        tmp_path = tmp.name

    skipped = []
    reconciliation = None
    try:
        if filename.endswith('.pdf'):
            from pdf_to_json import convert_pdf_to_json
            expenses, reconciliation = convert_pdf_to_json(tmp_path)
        elif filename.endswith('.xls') or filename.endswith('.xlsx'):
            from excel_to_json import convert_excel_to_json
            expenses, skipped = convert_excel_to_json(tmp_path, exchange_rates=exchange_rates)
        else:
            return jsonify({'error': 'Unsupported file type. Use .xls or .pdf'}), 400
    finally:
        os.unlink(tmp_path)

    _, duplicates = db.filter_new_transactions(expenses)
    duplicate_ids = {id(d) for d in duplicates}
    for e in expenses:
        e['duplicate'] = id(e) in duplicate_ids
    return jsonify({
        'transactions': expenses, 'duplicate_count': len(duplicates),
        'skipped': skipped, 'reconciliation': reconciliation,
    })


@app.route('/api/import/confirm', methods=['POST'])
def import_confirm():
    data = request.get_json()
    if not data or 'transactions' not in data:
        return jsonify({'error': 'No transactions provided'}), 400

    # Auto-backup before inserting new data
    try:
        _create_backup()
    except Exception:
        pass

    transactions = data['transactions']
    # Re-filter server-side so a stale preview can never double-insert —
    # same as the bank import. Duplicates are skipped, not added.
    new, duplicates = db.filter_new_transactions(transactions)
    count = db.insert_transactions(new) if new else 0

    # Apply each merchant's category to all existing transactions and save as rule
    merchant_categories = {}
    for t in transactions:
        merchant_categories[t['merchant']] = t['category']

    rules = load_category_rules()
    for merchant, category in merchant_categories.items():
        db.update_merchant_category(merchant, category)
        rules[merchant] = category
    save_category_rules(rules)

    return jsonify({'inserted': count, 'skipped_duplicates': len(duplicates)}), 201


# --- Merchants ---

@app.route('/api/merchants')
def get_merchants():
    return jsonify(db.get_merchants())


@app.route('/api/merchants', methods=['PUT'])
def update_merchant():
    data = request.get_json()
    merchant = data.get('merchant')
    new_category = data.get('new_category')
    save_rule = data.get('save_rule', False)

    if not merchant or not new_category:
        return jsonify({'error': 'merchant and new_category are required'}), 400

    db.update_merchant_category(merchant, new_category)

    if save_rule:
        rules = load_category_rules()
        rules[merchant] = new_category
        save_category_rules(rules)

    return jsonify({'updated': merchant, 'category': new_category, 'rule_saved': save_rule})


# --- Categories ---

@app.route('/api/categories')
def get_categories():
    return jsonify([c['name'] for c in db.get_categories()])


@app.route('/api/categories/details')
def get_categories_details():
    return jsonify(db.get_category_details())


@app.route('/api/categories', methods=['POST'])
def create_category():
    data = request.get_json()
    name = (data or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'name is required'}), 400
    updated = db.add_category(name)
    return jsonify({'categories': updated}), 201


@app.route('/api/categories/<path:name>', methods=['DELETE'])
def remove_category(name):
    try:
        updated = db.delete_category(name)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    db.update_merchant_category_by_category(name, 'Uncategorized')
    db.delete_bank_category_rules_for_category(name)
    return jsonify({'categories': updated})


# --- Household Members ---

@app.route('/api/household-members')
def get_household_members():
    return jsonify(db.get_household_members())


@app.route('/api/household-members', methods=['POST'])
def create_household_member():
    data = request.get_json()
    name = (data or {}).get('name', '').strip()
    if not name:
        return jsonify({'error': 'name is required'}), 400
    updated = db.add_household_member(name)
    return jsonify({'members': updated}), 201


@app.route('/api/household-members/<int:member_id>', methods=['DELETE'])
def remove_household_member(member_id):
    try:
        updated = db.delete_household_member(member_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'members': updated})


# --- Long-Term Funds ---

@app.route('/api/funds')
def get_funds():
    return jsonify(db.get_funds())


@app.route('/api/funds', methods=['POST'])
def create_fund():
    data = request.get_json() or {}
    name = (data.get('name') or '').strip()
    company_name = (data.get('company_name') or '').strip()
    fund_type = data.get('fund_type')
    fund_number = (data.get('fund_number') or '').strip()
    track_number = (data.get('track_number') or '').strip()
    institution_reg_number = (data.get('institution_reg_number') or '').strip()
    owner_id = data.get('owner_id')
    is_liquid = bool(data.get('is_liquid'))
    risk_level = data.get('risk_level', 0) or 0
    risk_note = (data.get('risk_note') or '').strip()
    if not name or not fund_type or not company_name:
        return jsonify({'error': 'name, company_name, and fund_type are required'}), 400
    try:
        updated = db.add_fund(name, fund_type, company_name, owner_id, fund_number,
                               is_liquid, risk_level, risk_note,
                               track_number, institution_reg_number)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'funds': updated}), 201


@app.route('/api/funds/<int:fund_id>', methods=['PATCH'])
def patch_fund(fund_id):
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'request body required'}), 400
    fields = {}
    if 'name' in data:
        name = (data.get('name') or '').strip()
        if not name:
            return jsonify({'error': 'name cannot be empty'}), 400
        fields['name'] = name
    if 'company_name' in data:
        company_name = (data.get('company_name') or '').strip()
        if not company_name:
            return jsonify({'error': 'company_name cannot be empty'}), 400
        fields['company_name'] = company_name
    if 'fund_number' in data:
        fields['fund_number'] = (data.get('fund_number') or '').strip()
    if 'track_number' in data:
        fields['track_number'] = (data.get('track_number') or '').strip()
    if 'institution_reg_number' in data:
        fields['institution_reg_number'] = (data.get('institution_reg_number') or '').strip()
    if 'fund_type' in data:
        fields['fund_type'] = data['fund_type']
    if 'owner_id' in data:
        fields['owner_id'] = data['owner_id']
    if 'excluded_from_net_worth' in data:
        fields['excluded_from_net_worth'] = 1 if data['excluded_from_net_worth'] else 0
    if 'is_liquid' in data:
        fields['is_liquid'] = 1 if data['is_liquid'] else 0
    if 'risk_level' in data:
        fields['risk_level'] = data['risk_level'] or 0
    if 'risk_note' in data:
        fields['risk_note'] = (data.get('risk_note') or '').strip()
    try:
        updated = db.update_fund(fund_id, fields)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'funds': updated})


@app.route('/api/funds/<int:fund_id>', methods=['DELETE'])
def remove_fund(fund_id):
    try:
        updated = db.delete_fund(fund_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'funds': updated})


@app.route('/api/funds/<int:fund_id>/balances')
def get_fund_balances(fund_id):
    return jsonify(db.get_fund_balances(fund_id))


@app.route('/api/funds/<int:fund_id>/balances', methods=['POST'])
def create_fund_balance(fund_id):
    data = request.get_json() or {}
    date = data.get('date')
    balance = data.get('balance')
    contribution = data.get('contribution', 0)
    if not date or balance is None:
        return jsonify({'error': 'date and balance are required'}), 400
    try:
        updated = db.add_fund_balance(fund_id, date, balance, contribution)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'balances': updated}), 201


@app.route('/api/fund-balances/<int:balance_id>', methods=['DELETE'])
def remove_fund_balance(balance_id):
    try:
        updated = db.delete_fund_balance(balance_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'balances': updated})


@app.route('/api/funds/<int:fund_id>/fees', methods=['POST'])
def create_fund_fee(fund_id):
    data = request.get_json() or {}
    fee_basis = data.get('fee_basis')
    fee_percent = data.get('fee_percent')
    if not fee_basis or fee_percent is None:
        return jsonify({'error': 'fee_basis and fee_percent are required'}), 400
    try:
        updated = db.add_fund_fee(fund_id, fee_basis, fee_percent)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'funds': updated}), 201


@app.route('/api/fund-fees/<int:fee_id>', methods=['DELETE'])
def remove_fund_fee(fee_id):
    try:
        updated = db.delete_fund_fee(fee_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'funds': updated})


# --- Stock Holdings ---

@app.route('/api/stock-holdings')
def get_stock_holdings():
    return jsonify(db.get_stock_holdings())


@app.route('/api/stock-holdings', methods=['POST'])
def create_stock_holding():
    data = request.get_json() or {}
    symbol = (data.get('symbol') or '').strip().upper()
    brokerage_firm = (data.get('brokerage_firm') or '').strip()
    holding_type = data.get('holding_type', 'stock')
    owner_id = data.get('owner_id')
    cost_basis = data.get('cost_basis')
    isin = (data.get('isin') or '').strip().upper()
    currency = data.get('currency', 'ILS')
    if not symbol:
        return jsonify({'error': 'symbol is required'}), 400
    try:
        updated = db.add_stock_holding(symbol, brokerage_firm, holding_type, owner_id, cost_basis, isin, currency)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'holdings': updated}), 201


@app.route('/api/stock-holdings/<int:holding_id>', methods=['PATCH'])
def patch_stock_holding(holding_id):
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'request body required'}), 400
    fields = {}
    if 'symbol' in data:
        symbol = (data.get('symbol') or '').strip().upper()
        if not symbol:
            return jsonify({'error': 'symbol cannot be empty'}), 400
        fields['symbol'] = symbol
    if 'brokerage_firm' in data:
        fields['brokerage_firm'] = (data.get('brokerage_firm') or '').strip()
    if 'holding_type' in data:
        fields['holding_type'] = data['holding_type']
    if 'owner_id' in data:
        fields['owner_id'] = data['owner_id']
    if 'cost_basis' in data:
        fields['cost_basis'] = data['cost_basis']
    if 'isin' in data:
        fields['isin'] = (data.get('isin') or '').strip().upper()
    if 'currency' in data:
        fields['currency'] = data['currency']
    if 'excluded_from_net_worth' in data:
        fields['excluded_from_net_worth'] = 1 if data['excluded_from_net_worth'] else 0
    try:
        updated = db.update_stock_holding(holding_id, fields)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'holdings': updated})


@app.route('/api/stock-holdings/<int:holding_id>', methods=['DELETE'])
def remove_stock_holding(holding_id):
    try:
        updated = db.delete_stock_holding(holding_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'holdings': updated})


@app.route('/api/stock-holdings/<int:holding_id>/values')
def get_stock_values(holding_id):
    return jsonify(db.get_stock_values(holding_id))


@app.route('/api/stock-holdings/<int:holding_id>/values', methods=['POST'])
def create_stock_value(holding_id):
    data = request.get_json() or {}
    date = data.get('date')
    quantity = data.get('quantity')
    price_per_unit = data.get('price_per_unit')
    if not date or quantity is None or price_per_unit is None:
        return jsonify({'error': 'date, quantity, and price_per_unit are required'}), 400
    rate = data.get('exchange_rate')
    if rate is not None and not _is_rate(rate):
        return jsonify({'error': 'exchange_rate must be a number above zero'}), 400
    try:
        updated = db.add_stock_value(holding_id, date, quantity, price_per_unit, exchange_rate=rate)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'values': updated}), 201


@app.route('/api/stock-values/<int:value_id>', methods=['PATCH'])
def patch_stock_value(value_id):
    rate = (request.get_json() or {}).get('exchange_rate')
    if not _is_rate(rate):
        return jsonify({'error': 'exchange_rate must be a number above zero'}), 400
    try:
        return jsonify({'values': db.set_stock_value_rate(value_id, rate)})
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/stock-values/<int:value_id>', methods=['DELETE'])
def remove_stock_value(value_id):
    try:
        updated = db.delete_stock_value(value_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'values': updated})


# --- Online prices and rates ---
# These only look up and suggest. Saving goes through the routes above.

def _lookup(find):
    try:
        date = datetime.strptime(request.args.get('date', ''), '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return jsonify({'error': 'date must be a valid date'}), 400
    try:
        return jsonify(find(date))
    except market_data.LookupFailed as e:
        return jsonify({'error': str(e)}), 502


@app.route('/api/exchange-rate')
def lookup_exchange_rate():
    return _lookup(market_data.usd_rate)


@app.route('/api/stock-price')
def lookup_stock_price():
    symbol = request.args.get('symbol', '').strip().upper()
    return _lookup(lambda date: market_data.usd_stock_price(symbol, date))


# --- Look-Through Holdings ---

@app.route('/api/lookthrough/import', methods=['POST'])
def lookthrough_import_preview():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400

    f = request.files['file']
    filename = f.filename or ''
    with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp:
        f.save(tmp.name)
        tmp_path = tmp.name

    try:
        from holdings_filing_to_json import parse_holdings_filing
        result = parse_holdings_filing(tmp_path, db.get_funds())
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    finally:
        os.unlink(tmp_path)

    result['source_filename'] = filename
    matched_fund_ids = sorted({r['fund_id'] for r in result['rows']})
    result['matched_fund_ids'] = matched_fund_ids
    return jsonify(result)


@app.route('/api/lookthrough/import/confirm', methods=['POST'])
def lookthrough_import_confirm():
    data = request.get_json()
    if not data or 'rows' not in data:
        return jsonify({'error': 'No parsed filing data provided'}), 400

    try:
        _create_backup()
    except Exception:
        pass

    result = db.replace_fund_holdings_filing(
        data.get('institution_reg_number', ''),
        data.get('institution_name', ''),
        data.get('period_year'),
        data.get('period_quarter'),
        data['rows'],
        data.get('source_filename', ''),
    )
    return jsonify(result), 201


@app.route('/api/lookthrough/filings')
def get_holdings_filings():
    return jsonify(db.get_holdings_filings())


@app.route('/api/lookthrough/filings/<int:filing_id>', methods=['DELETE'])
def remove_holdings_filing(filing_id):
    try:
        updated = db.delete_holdings_filing(filing_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify(updated)


@app.route('/api/lookthrough/securities')
def get_all_securities():
    return jsonify(db.get_all_securities())


@app.route('/api/lookthrough/overlap')
def get_overlap_holdings():
    return jsonify(db.get_overlap_holdings())


@app.route('/api/lookthrough/concentration')
def get_concentration_rollups():
    return jsonify(db.get_concentration_rollups())


@app.route('/api/lookthrough/merged')
def get_direct_fund_overlap():
    return jsonify(db.get_direct_fund_overlap())


# --- Bank Accounts ---

@app.route('/api/bank-accounts')
def get_bank_accounts():
    return jsonify(db.get_bank_accounts())


@app.route('/api/bank-accounts', methods=['POST'])
def create_bank_account():
    data = request.get_json() or {}
    name = (data.get('name') or '').strip()
    owner_id = data.get('owner_id')
    account_number = (data.get('account_number') or '').strip()
    if not name:
        return jsonify({'error': 'name is required'}), 400
    updated = db.add_bank_account(name, owner_id, account_number)
    return jsonify({'accounts': updated}), 201


@app.route('/api/bank-accounts/<int:account_id>', methods=['PATCH'])
def patch_bank_account(account_id):
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'request body required'}), 400
    fields = {}
    if 'excluded_from_net_worth' in data:
        fields['excluded_from_net_worth'] = 1 if data['excluded_from_net_worth'] else 0
    if 'excluded_from_cash_flow' in data:
        fields['excluded_from_cash_flow'] = 1 if data['excluded_from_cash_flow'] else 0
    if 'risk_level' in data:
        fields['risk_level'] = data['risk_level'] or 0
    if 'risk_note' in data:
        fields['risk_note'] = (data.get('risk_note') or '').strip()
    if 'owner_id' in data:
        fields['owner_id'] = data['owner_id']
    if 'bank_name' in data:
        fields['bank_name'] = (data.get('bank_name') or '').strip()
    if not fields:
        return jsonify({'error': 'no editable fields provided'}), 400
    try:
        updated = db.update_bank_account(account_id, fields)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'accounts': updated})


@app.route('/api/bank-accounts/<int:account_id>', methods=['DELETE'])
def remove_bank_account(account_id):
    try:
        updated = db.delete_bank_account(account_id)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'accounts': updated})


@app.route('/api/bank-accounts/<int:account_id>/transactions')
def get_bank_account_transactions(account_id):
    return jsonify(db.get_bank_transactions(account_id))


@app.route('/api/bank-accounts/<int:account_id>/transactions', methods=['POST'])
def create_bank_transaction(account_id):
    data = request.get_json() or {}
    date = data.get('date')
    description = (data.get('description') or '').strip()
    if not date or not description:
        return jsonify({'error': 'date and description are required'}), 400

    if data.get('new_balance') is not None:
        # "New balance" mode: for accounts with close to no real activity —
        # anchor the running balance directly to the entered number via
        # balance_after (same field an imported statement's own running
        # balance uses), instead of asking the user to compute a delta.
        # amount stays 0 so this never inflates the income/expense cards.
        try:
            new_balance = float(data['new_balance'])
        except (TypeError, ValueError):
            return jsonify({'error': 'new_balance must be a number'}), 400
        row = {
            'date': date, 'description': description, 'amount': 0, 'type': 'income',
            'balance_after': new_balance, 'category': data.get('category', 'Uncategorized'),
        }
    else:
        amount = data.get('amount')
        txn_type = data.get('type')
        if amount is None or txn_type not in ('income', 'expense'):
            return jsonify({'error': 'amount and a valid type are required'}), 400
        signed_amount = abs(float(amount)) if txn_type == 'income' else -abs(float(amount))
        row = {
            'date': date, 'description': description, 'amount': signed_amount, 'type': txn_type,
            'category': data.get('category', 'Uncategorized'),
        }

    db.insert_bank_transactions([row], account_id)
    return jsonify({'transactions': db.get_bank_transactions(account_id)}), 201


@app.route('/api/bank-transactions')
def get_all_bank_transactions():
    return jsonify(db.get_bank_transactions())


@app.route('/api/bank-transactions/<int:transaction_id>', methods=['PATCH'])
def patch_bank_transaction(transaction_id):
    data = request.get_json()
    if data is None:
        return jsonify({'error': 'request body required'}), 400
    if 'excluded' in data:
        db.set_bank_transaction_excluded(transaction_id, data['excluded'])
    if 'notes' in data:
        db.set_bank_transaction_note(transaction_id, data['notes'])
    if 'category' in data:
        db.set_bank_transaction_category(transaction_id, data['category'])
    return jsonify({'id': transaction_id, **{k: data[k] for k in ('excluded', 'notes', 'category') if k in data}})


@app.route('/api/bank-transactions/<int:transaction_id>', methods=['DELETE'])
def remove_bank_transaction(transaction_id):
    db.delete_bank_transaction(transaction_id)
    return jsonify({'deleted': transaction_id})


# --- Bank Import ---

def _parse_bank_upload(f):
    """(transactions, account_number, skipped) for an uploaded bank file.
    Raises ValueError with a message for the user."""
    if not (f.filename or '').lower().endswith(('.xls', '.xlsx')):
        raise ValueError('Unsupported file type. Use the bank\'s .xlsx or .xls export.')
    with tempfile.NamedTemporaryFile(delete=False, suffix='.xls') as tmp:
        f.save(tmp.name)
        tmp_path = tmp.name
    try:
        from bank_excel_to_json import parse_bank_export
        parsed = parse_bank_export(tmp_path)
    except Exception:
        app.logger.exception('Bank export could not be parsed')
        raise ValueError('Could not read this file. The bank may have changed its export format.')
    finally:
        os.unlink(tmp_path)
    if not parsed[0]:
        raise ValueError('No transactions found. Is this a Bank Leumi account export?')
    return parsed


@app.route('/api/bank-import', methods=['POST'])
def bank_import_preview():
    """Preview one or more bank files. Writes nothing.

    Each file goes to the account whose number it carries. `assignments` (a
    JSON object, file index → account id) holds the user's choice for files
    that match no account.
    """
    files = request.files.getlist('files')
    if not files:
        return jsonify({'error': 'No file provided'}), 400
    try:
        assignments = dict(json.loads(request.form.get('assignments') or '{}'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid assignments'}), 400

    accounts = {a['id']: a for a in db.get_bank_accounts()}
    key = lambda t: (t['date'], t.get('reference', ''), t['amount'])
    seen = {}  # account id → keys in earlier files of this batch
    previews = []
    for i, f in enumerate(files):
        preview = {'filename': f.filename, 'account_id': None}
        previews.append(preview)
        try:
            transactions, number, skipped = _parse_bank_upload(f)
        except ValueError as e:
            preview['error'] = str(e)
            continue

        matched = db.match_bank_account(number)
        account = matched or accounts.get(assignments.get(str(i)))
        # Suggestions only — the user sees and can change each one in the
        # preview before anything is written
        db.suggest_bank_categories(transactions)
        duplicate_keys = set()
        if account:
            _, duplicates = db.filter_new_bank_transactions(transactions, account['id'])
            earlier = seen.setdefault(account['id'], set())
            duplicate_keys = {key(t) for t in duplicates} | earlier
        for t in transactions:
            t['duplicate'] = key(t) in duplicate_keys
        if account:
            earlier.update(key(t) for t in transactions)
        duplicate_count = sum(t['duplicate'] for t in transactions)
        preview.update({
            'transactions': transactions,
            'new_count': len(transactions) - duplicate_count,
            'duplicate_count': duplicate_count,
            'skipped': skipped,
            'file_account_number': number,
            'account_id': account['id'] if account else None,
            'account_name': account['name'] if account else None,
            'recognised': matched is not None,
            'saved_account_number': account['account_number'] if account else '',
        })
    return jsonify({'files': previews})


@app.route('/api/bank-import/confirm', methods=['POST'])
def bank_import_confirm():
    imports = (request.get_json(silent=True) or {}).get('imports')
    if not imports or not all(i.get('account_id') and i.get('transactions') for i in imports):
        return jsonify({'error': 'Every file needs an account and transactions'}), 400

    # Auto-backup before inserting, same as the credit card import
    try:
        _create_backup()
    except Exception:
        pass

    try:
        results = db.import_bank_files(imports)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({
        'results': results,
        'inserted': sum(r['inserted'] for r in results),
        'skipped_duplicates': sum(r['skipped_duplicates'] for r in results),
    }), 201


# --- Bank Category Rules ---

@app.route('/api/bank-category-rules')
def get_bank_category_rules():
    return jsonify(db.get_bank_category_rules())


@app.route('/api/bank-category-rules', methods=['PUT'])
def put_bank_category_rule():
    data = request.get_json() or {}
    description = (data.get('description') or '').strip()
    category = data.get('category')
    if not description or not category:
        return jsonify({'error': 'description and category are required'}), 400
    db.set_bank_category_rule(description, category)
    filled = db.fill_uncategorized_bank_transactions(description, category) if data.get('fill_existing') else 0
    return jsonify({'rules': db.get_bank_category_rules(), 'filled': filled})


@app.route('/api/bank-category-rules', methods=['DELETE'])
def delete_bank_category_rule():
    # Description goes in the body, not the path — they're Hebrew with
    # quotes and slashes (e.g. משיכת מט"ח)
    description = ((request.get_json() or {}).get('description') or '').strip()
    if not description:
        return jsonify({'error': 'description is required'}), 400
    db.delete_bank_category_rule(description)
    return jsonify({'rules': db.get_bank_category_rules()})


# --- Net Worth ---

@app.route('/api/net-worth')
def get_net_worth():
    return jsonify(db.get_net_worth_series())


# --- Backup ---

@app.route('/api/backup')
def download_backup():
    try:
        zip_path = _create_backup()
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return send_file(str(zip_path), as_attachment=True, download_name=zip_path.name)


@app.route('/api/backup/info')
def backup_info():
    last = db.get_setting("last_backup_at")
    config = _load_config()
    return jsonify({
        "last_backup_at": last,
        "backup_path": config.get("backup_path", str(DEFAULT_BACKUP_PATH)),
    })


# --- Monthly Update ---

@app.route('/api/monthly-update')
def get_monthly_update():
    return jsonify(db.get_monthly_update())


@app.route('/api/monthly-update', methods=['POST'])
def start_monthly_update():
    return jsonify(db.start_monthly_update()), 201


@app.route('/api/monthly-update/<int:round_id>', methods=['PATCH'])
def patch_monthly_update(round_id):
    data = request.get_json() or {}
    if not isinstance(data.get('finished'), bool):
        return jsonify({'error': 'finished must be true or false'}), 400
    try:
        return jsonify(db.set_monthly_update_finished(round_id, data['finished']))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


def _is_amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_rate(value):
    return _is_amount(value) and value > 0


@app.route('/api/monthly-update/<int:round_id>/items/<item_type>/<int:item_id>', methods=['PUT'])
def check_monthly_item(round_id, item_type, item_id):
    """Save a typed value, or {"no_newer_value": true} to check without one."""
    data = request.get_json() or {}
    try:
        if data.get('no_newer_value'):
            return jsonify(db.mark_monthly_no_newer(round_id, item_type, item_id))

        date, value, quantity = data.get('date'), data.get('value'), data.get('quantity')
        if not _is_amount(value):
            return jsonify({'error': 'value must be a number'}), 400
        if quantity is not None and (not _is_amount(quantity) or quantity <= 0):
            return jsonify({'error': 'quantity must be a number above zero'}), 400
        rate = data.get('exchange_rate')
        if rate is not None and not _is_rate(rate):
            return jsonify({'error': 'exchange_rate must be a number above zero'}), 400
        try:
            date = datetime.strptime(date or '', '%Y-%m-%d').strftime('%Y-%m-%d')
        except (TypeError, ValueError):
            return jsonify({'error': 'date must be a valid date'}), 400
        if date > datetime.now().strftime('%Y-%m-%d'):
            return jsonify({'error': 'The value date is in the future.'}), 400

        # Back up once per update, before its first value is saved
        if not any(i['status'] == 'saved' and i['kind'] in ('value', 'stock')
                   for i in db.get_monthly_update()['items']):
            try:
                _create_backup()
            except Exception:
                pass
        return jsonify(db.save_monthly_value(round_id, item_type, item_id, date, value, quantity, exchange_rate=rate))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/monthly-update/<int:round_id>/items/<item_type>/<int:item_id>', methods=['DELETE'])
def undo_monthly_item(round_id, item_type, item_id):
    try:
        return jsonify(db.undo_monthly_check(round_id, item_type, item_id))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400


# --- Config ---

@app.route('/api/config')
def get_config():
    return jsonify(_load_config())


@app.route('/api/config', methods=['PUT'])
def update_config():
    data = request.get_json()
    config = _load_config()
    if 'backup_path' in data:
        config['backup_path'] = data['backup_path']
    _save_config(config)
    return jsonify(config)


if __name__ == '__main__':
    db.init_db()
    print("Expense Dashboard running at http://localhost:5000")
    # Only open browser on the main process, not the reloader child
    if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        threading.Timer(1.0, lambda: webbrowser.open("http://localhost:5000")).start()
    app.run(debug=True, reloader_type='stat')
