// Bank Accounts tab: account management, import, manual entry, and the
// cash-flow dashboard (all accounts, credit-card-dashboard style)
let currentBankAccounts = [];
let selectedBankAccountId = null;
let editingAccountRiskId = null;
let bankAllTransactions = [];
let bankDisplayTx = [];   // after filters (incl. excluded when status allows)
let bankFilteredTx = [];  // bankDisplayTx minus excluded — feeds charts/cards
let bankMonthlyChart, bankNetChart, bankCategoryChart, bankDescChart, bankAccountChart;
let bankFiltersInitialized = false;
let bankMembers = [];

// Accounts marked "holding only" (excluded_from_cash_flow) are still full
// bank_accounts for Net Worth purposes and remain fully manageable in the
// Manage Bank Accounts pill list (balance-update modal included) — they're
// just left out of THIS tab's cash-flow machinery (cards, charts, the
// transaction table, and the account filter pills), since an account with
// no real transaction activity only adds noise there, never signal.
function cashFlowTransactions(all) {
    const excludedIds = new Set(currentBankAccounts.filter(a => a.excluded_from_cash_flow).map(a => a.id));
    return all.filter(t => !excludedIds.has(t.account_id));
}

async function loadBankAccountsPanel() {
    const [accountsResp, membersResp, txResp] = await Promise.all([
        fetch('/api/bank-accounts'),
        fetch('/api/household-members'),
        fetch('/api/bank-transactions'),
    ]);
    currentBankAccounts = await accountsResp.json();
    bankMembers = await membersResp.json();
    bankAllTransactions = cashFlowTransactions(await txResp.json());

    const ownerOpts = '<option value="">No owner</option>' +
        bankMembers.map(m => `<option value="${m.id}">${escapeHtml(m.name)}</option>`).join('');
    document.getElementById('newBankAccountOwnerInput').innerHTML = ownerOpts;
    document.getElementById('bankRiskTooltip').title = RISK_LEVEL_TOOLTIP;
    cancelBankAccountRiskEdit();

    const catOpts = (availableCategories.length ? availableCategories : ['Uncategorized'])
        .map(c => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join('');
    document.getElementById('newBankTxCategory').innerHTML = catOpts;

    renderBankAccountsList();
    renderBankAccountSelect();
    populateBankFilters();
    applyBankFilters();
}

async function reloadBankTransactions() {
    const [txResp, accountsResp] = await Promise.all([
        fetch('/api/bank-transactions'),
        fetch('/api/bank-accounts'),
    ]);
    const rawTransactions = await txResp.json();
    // Adding/deleting a transaction can change which one is "latest" for its
    // account (and its current_balance), so the accounts list needs
    // refreshing too, not just the transaction list itself. Accounts first,
    // since the cash-flow filter below needs to know which are excluded.
    currentBankAccounts = await accountsResp.json();
    bankAllTransactions = cashFlowTransactions(rawTransactions);
    renderBankAccountsList();
    populateBankFilters();
    applyBankFilters();
}

// ── Account management ────────────────────────────────────────────────

function bankOwnerOptions(selectedId) {
    return '<option value="">No owner</option>' + bankMembers.map(m =>
        `<option value="${m.id}"${String(selectedId) === String(m.id) ? ' selected' : ''}>${escapeHtml(m.name)}</option>`
    ).join('');
}

async function updateBankAccountOwner(id, ownerId) {
    const resp = await fetch(`/api/bank-accounts/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ owner_id: ownerId }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update owner'); return; }
    reloadBankTransactions();
}

async function updateBankAccountBank(id, bankName) {
    const resp = await fetch(`/api/bank-accounts/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bank_name: bankName }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update bank'); return; }
    currentBankAccounts = result.accounts;
    renderBankAccountsList();
}

function renderBankAccountsList() {
    document.getElementById('bankNameOptions').innerHTML =
        [...new Set(currentBankAccounts.map(a => a.bank_name).filter(Boolean))].sort()
            .map(b => `<option value="${escapeHtml(b)}"></option>`).join('');
    const list = document.getElementById('bankAccountsList');
    if (!currentBankAccounts.length) {
        list.innerHTML = '<span style="color:var(--text-secondary);font-size:0.9em;">No bank accounts yet — add one above.</span>';
        return;
    }
    list.innerHTML = currentBankAccounts.map(a => `
        <span class="cat-pill"${a.excluded_from_net_worth ? ' style="opacity:0.55;"' : ''}>
            ${escapeHtml(a.name)}
            <span class="cat-pill-count">${a.account_number ? '*' + escapeHtml(a.account_number) + ' · ' : ''}Risk: ${escapeHtml(RISK_LEVEL_LABELS[a.risk_level])}${a.current_balance != null ? ` · ${formatCurrency(a.current_balance)}` : ''}${a.excluded_from_net_worth ? ' · ⊘ excluded from Net Worth' : ''}${a.excluded_from_cash_flow ? ' · 🙈 holding only' : ''}</span>
            <select class="tx-cat-select" title="Owner" onchange="updateBankAccountOwner(${a.id}, this.value || null)">${bankOwnerOptions(a.owner_id)}</select>
            <input class="tx-cat-select" style="width:110px;" list="bankNameOptions" title="Bank — groups this account in the Monthly Update" placeholder="Bank…" value="${escapeHtml(a.bank_name)}" onchange="updateBankAccountBank(${a.id}, this.value)">
            <button class="cat-pill-del" title="Update balance" onclick="openBankBalanceModal(${a.id})" style="color:var(--text-secondary);">📈</button>
            <button class="cat-pill-del" title="${a.excluded_from_cash_flow ? 'Show in Bank Accounts cash-flow view' : 'Hide from Bank Accounts cash-flow view — for a holding-only account with no real transaction activity'}" onclick="toggleBankAccountCashFlowExclude(${a.id})" style="color:var(--text-secondary);">${a.excluded_from_cash_flow ? '👁' : '🙈'}</button>
            <button class="cat-pill-del" title="Edit risk" onclick="startEditBankAccountRisk(${a.id})" style="color:var(--text-secondary);">✎</button>
            <button class="cat-pill-del" title="${a.excluded_from_net_worth ? 'Include in Net Worth' : 'Exclude from Net Worth'}" onclick="toggleBankAccountNetWorthExclude(${a.id})" style="color:var(--text-secondary);">${a.excluded_from_net_worth ? '↺' : '⊘'}</button>
            <button class="cat-pill-del" title="Delete account" onclick="deleteBankAccount(${a.id}, '${escapeHtml(a.name).replace(/'/g, "\\'")}')">✕</button>
        </span>
    `).join('');
}

// ── Risk edit (shared panel below the pill list — pills have no row to
// expand into, unlike the funds table) ─────────────────────────────────

function startEditBankAccountRisk(id) {
    const account = currentBankAccounts.find(a => a.id === id);
    if (!account) return;
    editingAccountRiskId = id;
    document.getElementById('bankAccountRiskEditName').textContent = account.name;
    document.getElementById('editAccountRisk').innerHTML = riskLevelOptions(account.risk_level);
    document.getElementById('editAccountRiskNote').value = account.risk_note || '';
    document.getElementById('bankAccountRiskEditPanel').classList.remove('hidden');
}

function cancelBankAccountRiskEdit() {
    editingAccountRiskId = null;
    document.getElementById('bankAccountRiskEditPanel').classList.add('hidden');
}

async function saveBankAccountRisk() {
    if (!editingAccountRiskId) return;
    const riskLevel = parseInt(document.getElementById('editAccountRisk').value, 10);
    const riskNote = document.getElementById('editAccountRiskNote').value.trim();
    const resp = await fetch(`/api/bank-accounts/${editingAccountRiskId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ risk_level: riskLevel, risk_note: riskNote }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update account'); return; }
    currentBankAccounts = result.accounts;
    cancelBankAccountRiskEdit();
    renderBankAccountsList();
}

function renderBankAccountSelect() {
    const select = document.getElementById('bankAccountSelect');
    const current = select.value;
    select.innerHTML = '<option value="">Select an account…</option>' +
        currentBankAccounts.map(a => `<option value="${a.id}">${escapeHtml(a.name)}</option>`).join('');
    if (current && currentBankAccounts.some(a => String(a.id) === current)) {
        select.value = current;
    } else {
        selectedBankAccountId = null;
    }
}

async function addNewBankAccount() {
    const name = document.getElementById('newBankAccountNameInput').value.trim();
    const accountNumber = document.getElementById('newBankAccountNumberInput').value.trim();
    const ownerId = document.getElementById('newBankAccountOwnerInput').value || null;
    if (!name) return;
    const resp = await fetch('/api/bank-accounts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, account_number: accountNumber, owner_id: ownerId }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to add bank account'); return; }
    document.getElementById('newBankAccountNameInput').value = '';
    document.getElementById('newBankAccountNumberInput').value = '';
    currentBankAccounts = result.accounts;
    renderBankAccountsList();
    renderBankAccountSelect();
    populateBankFilters();
    if (bankImportFiles.length) previewBankImport();  // may match a waiting file now
}

async function deleteBankAccount(id, name) {
    if (!confirm(`Delete bank account "${name}"? Its transaction history will no longer be shown.`)) return;
    const resp = await fetch(`/api/bank-accounts/${id}`, { method: 'DELETE' });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to delete bank account'); return; }
    currentBankAccounts = result.accounts;
    renderBankAccountsList();
    renderBankAccountSelect();
    reloadBankTransactions();
    if (bankImportFiles.length) previewBankImport();
}

async function toggleBankAccountNetWorthExclude(id) {
    const account = currentBankAccounts.find(a => a.id === id);
    if (!account) return;
    const resp = await fetch(`/api/bank-accounts/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ excluded_from_net_worth: !account.excluded_from_net_worth }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update account'); return; }
    currentBankAccounts = result.accounts;
    renderBankAccountsList();
}

// "Holding only" — for an account with close to no real transaction
// activity (e.g. a rarely-touched foreign-currency account), hides it from
// THIS tab's cash-flow machinery (cards, charts, the transaction table, the
// account filter pills) — it stays a completely normal bank_account for
// Net Worth, and stays fully manageable in this same pill list (balance
// modal included). Re-fetches everything since the flag changes which
// transactions cashFlowTransactions() keeps.
async function toggleBankAccountCashFlowExclude(id) {
    const account = currentBankAccounts.find(a => a.id === id);
    if (!account) return;
    const resp = await fetch(`/api/bank-accounts/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ excluded_from_cash_flow: !account.excluded_from_cash_flow }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update account'); return; }
    reloadBankTransactions();
}

function onBankAccountChange() {
    selectedBankAccountId = document.getElementById('bankAccountSelect').value || null;
}

// ── Manual entry ──────────────────────────────────────────────────────

// "Amount changed" (default) records a normal signed transaction, same as
// always. "New balance" is for accounts with close to no real activity
// (e.g. a rarely-touched foreign-currency account) — instead of computing
// a delta, just type today's actual balance; the row is stored anchored by
// balance_after (the same field an imported statement's own running
// balance uses), so the account's balance snaps directly to that number.
function onBankTxModeChange() {
    const mode = document.getElementById('newBankTxMode').value;
    const typeSelect = document.getElementById('newBankTxType');
    const amountInput = document.getElementById('newBankTxAmount');
    if (mode === 'balance') {
        typeSelect.style.display = 'none';
        amountInput.placeholder = 'New balance';
    } else {
        typeSelect.style.display = '';
        amountInput.placeholder = 'Amount';
    }
}

async function addBankTransaction() {
    if (!selectedBankAccountId) { alert('Select an account first'); return; }
    const date = document.getElementById('newBankTxDate').value;
    const description = document.getElementById('newBankTxDescription').value.trim();
    const mode = document.getElementById('newBankTxMode').value;
    const amount = document.getElementById('newBankTxAmount').value;
    const category = document.getElementById('newBankTxCategory').value;
    if (!date || !description || amount === '') { alert('Date, description, and amount are required'); return; }

    const body = mode === 'balance'
        ? { date, description, new_balance: parseFloat(amount), category }
        : { date, description, type: document.getElementById('newBankTxType').value, amount: parseFloat(amount), category };

    const resp = await fetch(`/api/bank-accounts/${selectedBankAccountId}/transactions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to add transaction'); return; }
    document.getElementById('newBankTxDate').value = '';
    document.getElementById('newBankTxDescription').value = '';
    document.getElementById('newBankTxAmount').value = '';
    reloadBankTransactions();
}

// ── Quick balance-update modal (pill "📈" button) ────────────────────────
// Same idea as the Manage Funds one (#fundBalanceModal): for an account you
// can already see, skip re-selecting it in the inline form below and typing
// a description just to record today's balance — open a modal pre-filled
// with its identity, type the number, done. Reuses the exact same
// "new balance" mode the inline form already sends (POST .../transactions
// with new_balance), just auto-supplies the description so it's never
// required from the user for this specific flow.

let bankBalanceModalAccountId = null;

function openBankBalanceModal(accountId) {
    const account = currentBankAccounts.find(a => a.id === accountId);
    if (!account) return;
    bankBalanceModalAccountId = accountId;
    document.getElementById('bankBalanceModalTitle').textContent = account.name;
    document.getElementById('bankBalanceModalSubtitle').textContent =
        account.owner_name || 'No owner';

    const details = [
        ['Account #', account.account_number || '—'],
        ['Owner', account.owner_name || '—'],
        ['Risk', RISK_LEVEL_LABELS[account.risk_level]],
        ['Current balance', account.current_balance != null
            ? `${formatCurrency(account.current_balance)} (as of ${account.last_imported_date})`
            : 'No entries yet'],
    ];
    document.getElementById('bankBalanceModalDetails').innerHTML = details
        .map(([label, value]) => `<dt>${escapeHtml(label)}</dt><dd>${escapeHtml(String(value))}</dd>`).join('');

    document.getElementById('bankBalanceModalDate').value = new Date().toISOString().slice(0, 10);
    document.getElementById('bankBalanceModalAmount').value = '';
    document.getElementById('bankBalanceModal').classList.remove('hidden');
    document.getElementById('bankBalanceModalAmount').focus();
}

function closeBankBalanceModal() {
    bankBalanceModalAccountId = null;
    document.getElementById('bankBalanceModal').classList.add('hidden');
}

async function saveBankBalanceModal() {
    if (!bankBalanceModalAccountId) return;
    const date = document.getElementById('bankBalanceModalDate').value;
    const balance = document.getElementById('bankBalanceModalAmount').value;
    if (!date || balance === '') { alert('Date and balance are required'); return; }

    const resp = await fetch(`/api/bank-accounts/${bankBalanceModalAccountId}/transactions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date, description: 'Balance update', new_balance: parseFloat(balance) }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to update balance'); return; }
    closeBankBalanceModal();
    reloadBankTransactions();
}

// ── File import ───────────────────────────────────────────────────────

// One entry per file in the open preview:
//   id, file        – kept so the batch can be previewed again when it changes
//   chosenAccountId – picked by the user, only for a file no account matches
//   saveNumber      – remember the file's number on the chosen account
//   categories      – row index → category the user changed
//   preview         – the server's answer for this file
let bankImportFiles = [];
let bankImportNextId = 1;
let bankImportRequest = 0;  // only the newest preview request may draw
let bankImportBusy = false;

const bankImportDropzone = document.getElementById('bankImportDropzone');
bankImportDropzone.addEventListener('dragover', e => { e.preventDefault(); bankImportDropzone.classList.add('drag-over'); });
bankImportDropzone.addEventListener('dragleave', () => bankImportDropzone.classList.remove('drag-over'));
bankImportDropzone.addEventListener('drop', e => {
    e.preventDefault();
    bankImportDropzone.classList.remove('drag-over');
    addBankImportFiles(e.dataTransfer.files);
});

function onBankImportFilesChosen(input) {
    const files = [...input.files];
    input.value = '';  // so the same file can be chosen again
    addBankImportFiles(files);
}

function addBankImportFiles(files) {
    if (!files.length) return;
    for (const file of files) {
        bankImportFiles.push({ id: bankImportNextId++, file, chosenAccountId: null, saveNumber: false, categories: {}, preview: null });
    }
    previewBankImport();
}

function setBankImportStatus(text) {
    document.getElementById('bankImportStatus').textContent = text;
}

// Previews the whole batch, every time it changes: duplicates depend on the
// other files as well as on the account.
async function previewBankImport() {
    if (!bankImportFiles.length) { resetBankImport(); return; }
    const request = ++bankImportRequest;
    const batch = bankImportFiles;
    bankImportBusy = true;
    setBankImportStatus(`Reading ${batch.length} file${batch.length === 1 ? '' : 's'}…`);
    updateBankImportConfirm();

    const form = new FormData();
    const assignments = {};
    batch.forEach((f, i) => {
        form.append('files', f.file);
        if (f.chosenAccountId) assignments[i] = f.chosenAccountId;
    });
    form.append('assignments', JSON.stringify(assignments));

    let result, error;
    try {
        const resp = await fetch('/api/bank-import', { method: 'POST', body: form });
        result = await resp.json();
        if (!resp.ok) error = result.error || 'the server reported a problem';
    } catch (err) {
        error = err.message;
    }
    if (request !== bankImportRequest) return;  // the batch changed or was cancelled meanwhile
    if (error) {
        resetBankImport();
        setBankImportStatus(`Could not read the files (${error}). Nothing was saved.`);
        return;
    }

    batch.forEach((f, i) => {
        f.preview = result.files[i];
        for (const [row, category] of Object.entries(f.categories)) f.preview.transactions[row].category = category;
    });
    bankImportBusy = false;
    setBankImportStatus('');
    renderBankImport();
}

function bankImportFile(id) { return bankImportFiles.find(f => f.id === id); }

function removeBankImportFile(id) {
    bankImportFiles = bankImportFiles.filter(f => f.id !== id);
    previewBankImport();
}

function chooseBankImportAccount(id, accountId) {
    const f = bankImportFile(id);
    f.chosenAccountId = accountId ? Number(accountId) : null;
    f.saveNumber = false;
    previewBankImport();
}

function setBankImportCategory(id, row, category) {
    const f = bankImportFile(id);
    f.categories[row] = category;
    f.preview.transactions[row].category = category;
}

function renderBankImport() {
    document.getElementById('bankImportFiles').innerHTML = bankImportFiles.map(renderBankImportFile).join('');
    document.getElementById('bankImportPreview').classList.remove('hidden');
    updateBankImportConfirm();
}

function renderBankImportFile(f) {
    const p = f.preview;
    const header = (icon, title, detail) => `
        <div class="bank-import-header">
            <span>${icon} <strong>${title}</strong> ${detail}</span>
            <span class="bank-import-filename" dir="auto">${escapeHtml(f.file.name)}</span>
            <button type="button" class="btn-excl" title="Remove this file" onclick="removeBankImportFile(${f.id})">✕</button>
        </div>`;

    if (p.error) {
        return `<div class="bank-import-file bank-import-problem">
            ${header('⛔', 'Can\'t be imported', '')}
            <p>${escapeHtml(p.error)} This file will be left out.</p>
        </div>`;
    }

    const counts = `· ${p.new_count} new · ${p.duplicate_count} duplicate${p.duplicate_count === 1 ? '' : 's'}`
        + (p.skipped ? ` · ⚠ ${p.skipped} row${p.skipped === 1 ? '' : 's'} couldn't be read` : '');
    const number = escapeHtml(p.file_account_number || 'none found');

    let chooser = '';
    if (!p.recognised) {
        const options = currentBankAccounts.map(a =>
            `<option value="${a.id}"${a.id === p.account_id ? ' selected' : ''}>${escapeHtml(a.name)}</option>`).join('');
        chooser = `
            <div class="bank-import-chooser">
                <span>No single account matches this file's number (${number}). Import into:</span>
                <select class="tx-cat-select" onchange="chooseBankImportAccount(${f.id}, this.value)">
                    <option value="">Choose an account…</option>${options}
                </select>
                ${p.account_id && p.file_account_number && !p.saved_account_number ? `
                    <label><input type="checkbox"${f.saveNumber ? ' checked' : ''} onchange="bankImportFile(${f.id}).saveNumber = this.checked">
                        Remember this number for ${escapeHtml(p.account_name)}</label>` : ''}
            </div>
            ${p.account_id && p.file_account_number && p.saved_account_number ? `
                <p class="bank-import-mismatch">⚠ ${escapeHtml(p.account_name)} has a different number saved (${escapeHtml(p.saved_account_number)}). Double-check before confirming.</p>` : ''}`;
    }

    const rows = p.transactions.map((t, i) => `
        <tr class="${t.duplicate ? 'tx-excluded' : ''}">
            <td>${escapeHtml(t.date)}</td>
            <td>${escapeHtml(t.description)}</td>
            <td>${escapeHtml(t.reference || '')}</td>
            <td dir="auto" style="font-size:0.85em;max-width:280px;white-space:normal;">${escapeHtml(t.notes || '')}</td>
            <td class="amount-cell" style="color:${t.amount >= 0 ? 'var(--success-color)' : 'inherit'};">${formatCurrency(t.amount)}</td>
            <td class="amount-cell">${t.balance_after === null ? '—' : formatCurrency(t.balance_after)}</td>
            <td>${t.duplicate ? '—' : `<select class="tx-cat-select" onchange="setBankImportCategory(${f.id}, ${i}, this.value)">${importCategoryOpts(t.category)}</select>`}</td>
            <td>${t.duplicate ? '<span style="color:var(--text-secondary);">duplicate</span>' : '<strong style="color:var(--success-color);">new</strong>'}</td>
        </tr>`).join('');

    return `<div class="bank-import-file${p.account_id ? '' : ' bank-import-problem'}">
        ${p.account_id ? header('✓', escapeHtml(p.account_name), counts) : header('⚠', 'Account not recognised', `· ${p.transactions.length} transactions`)}
        ${chooser}
        <details${f.open ? ' open' : ''} ontoggle="bankImportFile(${f.id}).open = this.open">
            <summary>View transactions</summary>
            <div class="bank-import-rows">
                <table class="transactions-table">
                    <thead><tr><th>Date</th><th>Description</th><th>Reference</th><th>Notes</th><th>Amount</th><th>Balance</th><th>Category</th><th>Status</th></tr></thead>
                    <tbody>${rows}</tbody>
                </table>
            </div>
        </details>
    </div>`;
}

// Confirm stays off until every readable file has an account, so a file is
// never left out without the user removing it.
function updateBankImportConfirm() {
    const button = document.getElementById('bankImportConfirmBtn');
    const hint = document.getElementById('bankImportHint');
    const readable = bankImportFiles.filter(f => f.preview && !f.preview.error);
    const unassigned = readable.filter(f => !f.preview.account_id).length;
    const newCount = readable.reduce((sum, f) => sum + f.preview.new_count, 0);
    button.disabled = bankImportBusy || unassigned > 0 || newCount === 0;
    button.textContent = `✅ Confirm ${readable.length > 1 ? 'all' : 'import'} (${newCount} new)`;
    hint.textContent = bankImportBusy ? ''
        : unassigned ? 'Choose an account for every file, or remove it with ✕.'
        : newCount === 0 ? 'Nothing new to import.' : '';
}

async function confirmBankImport() {
    const ready = bankImportFiles.filter(f => !f.preview.error);
    bankImportBusy = true;
    updateBankImportConfirm();
    let result, error;
    try {
        const resp = await fetch('/api/bank-import/confirm', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ imports: ready.map(f => ({
                account_id: f.preview.account_id,
                transactions: f.preview.transactions,
                save_account_number: f.saveNumber ? f.preview.file_account_number : '',
            })) }),
        });
        result = await resp.json();
        if (!resp.ok) error = result.error || 'the server reported a problem';
    } catch (err) {
        error = err.message;
    }
    if (error) {
        bankImportBusy = false;
        updateBankImportConfirm();
        alert(`Import failed: ${error}`);
        return;
    }
    resetBankImport();
    const byAccount = {};  // two files can belong to one account
    result.results.forEach(r => { byAccount[r.account_name] = (byAccount[r.account_name] || 0) + r.inserted; });
    setBankImportStatus(`✅ Imported ${result.inserted} transaction${result.inserted === 1 ? '' : 's'} · `
        + Object.entries(byAccount).map(([name, n]) => `${name}: ${n}`).join(' · ')
        + (result.skipped_duplicates ? ` · ${result.skipped_duplicates} duplicate${result.skipped_duplicates === 1 ? '' : 's'} skipped` : ''));
    reloadBankTransactions();
    if (!document.getElementById('tab-monthly').classList.contains('hidden')) loadMonthlyUpdate();
}

function resetBankImport() {
    bankImportFiles = [];
    bankImportRequest++;  // drop any answer still on its way
    bankImportBusy = false;
    setBankImportStatus('');
    document.getElementById('bankImportPreview').classList.add('hidden');
    document.getElementById('bankImportFiles').innerHTML = '';
}

// ── Filters ───────────────────────────────────────────────────────────

function populateBankFilters() {
    const years = [...new Set(bankAllTransactions.map(t => t.year))].sort((a, b) => a - b);
    populateBankYearPicker(years);

    const months = sortMonthsChronologically([...new Set(bankAllTransactions.map(t => t.month))]);
    const categories = [...new Set(bankAllTransactions.map(t => t.category))].sort();
    fillBankSelect('bankMonthFilter', months);
    fillBankSelect('bankCategoryFilter', categories);
    populateBankAccountPicker(currentBankAccounts.filter(a => !a.excluded_from_cash_flow).map(a => a.name));

    if (!bankFiltersInitialized) {
        document.getElementById('bankSearchDesc').addEventListener('input', debounce(applyBankFilters, 200));
        // The collapsed net chart renders on first expand (a closed <details> has no canvas size)
        document.getElementById('bankNetDetails').addEventListener('toggle', e => {
            if (e.target.open) updateBankNetChart();
        });
        bankFiltersInitialized = true;
    }
}

function fillBankSelect(elementId, options) {
    const select = document.getElementById(elementId);
    const existing = Array.from(select.options).slice(1).map(o => o.value);
    options.forEach(option => {
        if (!existing.includes(option)) {
            const el = document.createElement('option');
            el.value = option;
            el.textContent = option;
            select.appendChild(el);
        }
    });
}

function populateBankYearPicker(years) {
    const container = document.getElementById('bankYearFilter');
    const previouslyActive = new Set(
        [...container.querySelectorAll('.year-btn:not(.year-btn-all).active')].map(b => b.dataset.year)
    );
    container.innerHTML = '';

    const allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = 'year-btn year-btn-all';
    allBtn.textContent = 'All';
    allBtn.addEventListener('click', () => {
        container.querySelectorAll('.year-btn').forEach(b => b.classList.remove('active'));
        allBtn.classList.add('active');
        applyBankFilters();
    });
    container.appendChild(allBtn);

    let anyActive = false;
    years.forEach(year => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'year-btn';
        btn.textContent = year;
        btn.dataset.year = String(year);
        if (previouslyActive.has(String(year))) { btn.classList.add('active'); anyActive = true; }
        btn.addEventListener('click', () => {
            allBtn.classList.remove('active');
            btn.classList.toggle('active');
            const selected = container.querySelectorAll('.year-btn:not(.year-btn-all).active').length > 0;
            if (!selected) allBtn.classList.add('active');
            applyBankFilters();
        });
        container.appendChild(btn);
    });
    if (!anyActive) allBtn.classList.add('active');
}

// Multi-select account pills — combine any subset of accounts
function populateBankAccountPicker(names) {
    const container = document.getElementById('bankAccountFilter');
    const previouslyActive = new Set(
        [...container.querySelectorAll('.year-btn:not(.year-btn-all).active')].map(b => b.dataset.account)
    );
    container.innerHTML = '';

    const allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = 'year-btn year-btn-all';
    allBtn.textContent = 'All';
    allBtn.addEventListener('click', () => {
        container.querySelectorAll('.year-btn').forEach(b => b.classList.remove('active'));
        allBtn.classList.add('active');
        applyBankFilters();
    });
    container.appendChild(allBtn);

    let anyActive = false;
    names.forEach(name => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'year-btn';
        btn.textContent = name;
        btn.dataset.account = name;
        if (previouslyActive.has(name)) { btn.classList.add('active'); anyActive = true; }
        btn.addEventListener('click', () => {
            allBtn.classList.remove('active');
            btn.classList.toggle('active');
            const selected = container.querySelectorAll('.year-btn:not(.year-btn-all).active').length > 0;
            if (!selected) allBtn.classList.add('active');
            applyBankFilters();
        });
        container.appendChild(btn);
    });
    if (!anyActive) allBtn.classList.add('active');
}

function getSelectedBankAccounts() {
    const container = document.getElementById('bankAccountFilter');
    const allBtn = container.querySelector('.year-btn-all');
    if (!allBtn || allBtn.classList.contains('active')) return 'all';
    return [...container.querySelectorAll('.year-btn:not(.year-btn-all).active')]
        .map(b => b.dataset.account);
}

function getSelectedBankYears() {
    const container = document.getElementById('bankYearFilter');
    const allBtn = container.querySelector('.year-btn-all');
    if (!allBtn || allBtn.classList.contains('active')) return 'all';
    return [...container.querySelectorAll('.year-btn:not(.year-btn-all).active')]
        .map(b => parseInt(b.dataset.year));
}

function clearBankDateRange() {
    document.getElementById('bankDateFromFilter').value = '';
    document.getElementById('bankDateToFilter').value = '';
    applyBankFilters();
}

function applyBankFilters() {
    const years = getSelectedBankYears();
    const month = document.getElementById('bankMonthFilter').value;
    const type = document.getElementById('bankTypeFilter').value;
    const category = document.getElementById('bankCategoryFilter').value;
    const accounts = getSelectedBankAccounts();
    const status = document.getElementById('bankStatusFilter').value;
    const dateFrom = document.getElementById('bankDateFromFilter').value;
    const dateTo = document.getElementById('bankDateToFilter').value;
    const search = document.getElementById('bankSearchDesc').value.toLowerCase();

    bankDisplayTx = bankAllTransactions.filter(t => {
        const yearMatch = years === 'all' || years.includes(t.year);
        const monthMatch = month === 'all' || t.month === month;
        const typeMatch = type === 'all' || t.type === type;
        const categoryMatch = category === 'all' || t.category === category;
        const accountMatch = accounts === 'all' || accounts.includes(t.account_name);
        const statusMatch = status === 'all'
            || (status === 'active' && !t.excluded)
            || (status === 'excluded' && t.excluded);
        const dateMatch = (!dateFrom || t.date >= dateFrom) && (!dateTo || t.date <= dateTo);
        const searchMatch = t.description.toLowerCase().includes(search);
        return yearMatch && monthMatch && typeMatch && categoryMatch && accountMatch && statusMatch && dateMatch && searchMatch;
    });
    bankFilteredTx = bankDisplayTx.filter(t => !t.excluded);

    renderBankDashboard();
}

// ── Dashboard ─────────────────────────────────────────────────────────

function renderBankDashboard() {
    updateBankSummaryCards();
    updateBankMonthlyChart();
    updateBankNetChart();
    updateBankCategoryChart();
    updateBankDescChart();
    updateBankAccountChart();
    updateBankTransactionsList();
}

function updateBankSummaryCards() {
    const income = bankFilteredTx.filter(t => t.amount > 0).reduce((s, t) => s + t.amount, 0);
    const expenses = -bankFilteredTx.filter(t => t.amount < 0).reduce((s, t) => s + t.amount, 0);
    const net = income - expenses;

    const monthKeys = new Set(bankFilteredTx.map(t => t.date.slice(0, 7)));
    const activeMonths = monthKeys.size;
    const avgMonthlyNet = activeMonths ? net / activeMonths : 0;

    document.getElementById('bankCards').innerHTML = `
        <div class="card">
            <h3>Total Income</h3>
            <div class="amount">${formatCurrency(income)}</div>
        </div>
        <div class="card">
            <h3>Total Expenses</h3>
            <div class="amount">${formatCurrency(expenses)}</div>
        </div>
        <div class="card">
            <h3>Net Cash Flow</h3>
            <div class="amount">${net >= 0 ? '▲' : '▼'} ${formatCurrency(Math.abs(net))}</div>
        </div>
        <div class="card">
            <h3>Active Months</h3>
            <div class="amount">${activeMonths}</div>
        </div>
        <div class="card">
            <h3>Avg Monthly Net</h3>
            <div class="amount">${formatCurrency(avgMonthlyNet)}</div>
        </div>
    `;
}

function bankAxisOptions() {
    return {
        x: {
            ticks: { color: getThemeColors().textColor },
            grid: { color: getThemeColors().gridColor }
        },
        y: {
            beginAtZero: true,
            ticks: { color: getThemeColors().textColor, callback: v => formatCurrency(v) },
            grid: { color: getThemeColors().gridColor }
        }
    };
}

function updateBankMonthlyChart() {
    const byMonth = {};
    bankFilteredTx.forEach(t => {
        const key = t.date.slice(0, 7);
        byMonth[key] = byMonth[key] || { income: 0, expense: 0 };
        if (t.amount >= 0) byMonth[key].income += t.amount;
        else byMonth[key].expense += -t.amount;
    });
    const months = Object.keys(byMonth).sort();

    const ctx = document.getElementById('bankMonthlyChart');
    if (bankMonthlyChart) bankMonthlyChart.destroy();
    bankMonthlyChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: months,
            datasets: [
                {
                    label: 'Income',
                    data: months.map(m => byMonth[m].income),
                    borderColor: INCOME_COLOR,
                    backgroundColor: INCOME_COLOR + '20',
                    borderWidth: 3, fill: false, tension: 0.3,
                },
                {
                    label: 'Expenses',
                    data: months.map(m => byMonth[m].expense),
                    borderColor: EXPENSE_COLOR,
                    backgroundColor: EXPENSE_COLOR + '20',
                    borderWidth: 3, fill: false, tension: 0.3,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: { display: true, position: 'top', labels: { color: getThemeColors().textColor } },
                tooltip: { callbacks: { label: ctx => `${ctx.dataset.label}: ${formatCurrency(ctx.raw)}` } },
            },
            scales: bankAxisOptions(),
        },
    });
}

// Diverging bars around zero — collapsed by default, rendered on expand
function updateBankNetChart() {
    const details = document.getElementById('bankNetDetails');
    if (!details || !details.open) return;

    const byMonth = {};
    bankFilteredTx.forEach(t => {
        const key = t.date.slice(0, 7);
        byMonth[key] = (byMonth[key] || 0) + t.amount;
    });
    const months = Object.keys(byMonth).sort();
    const values = months.map(m => byMonth[m]);
    // Symmetric scale so zero sits in the vertical middle, rounded to a clean step
    const rawPeak = Math.max(...values.map(Math.abs), 1) * 1.1;
    const step = Math.pow(10, Math.floor(Math.log10(rawPeak)));
    const peak = Math.ceil(rawPeak / step) * step;

    const ctx = document.getElementById('bankNetChart');
    if (bankNetChart) bankNetChart.destroy();
    bankNetChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: months,
            datasets: [{
                data: values,
                backgroundColor: values.map(v => v >= 0 ? INCOME_COLOR : EXPENSE_COLOR),
                borderRadius: 4,
            }],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false },
                tooltip: {
                    callbacks: {
                        label: ctx => `${ctx.raw >= 0 ? 'Surplus' : 'Deficit'}: ${formatCurrency(ctx.raw)}`,
                    },
                },
            },
            scales: {
                x: {
                    ticks: { color: getThemeColors().textColor },
                    grid: { display: false },
                },
                y: {
                    min: -peak,
                    max: peak,
                    ticks: { color: getThemeColors().textColor, callback: v => formatCurrency(v) },
                    grid: {
                        // Emphasize the zero baseline
                        color: c => c.tick.value === 0 ? getThemeColors().textColor : getThemeColors().gridColor,
                        lineWidth: c => c.tick.value === 0 ? 2 : 1,
                    },
                },
            },
        },
    });
}

function updateBankCategoryChart() {
    const byCategory = {};
    bankFilteredTx.forEach(t => {
        if (t.amount < 0) byCategory[t.category] = (byCategory[t.category] || 0) - t.amount;
    });
    const sorted = Object.entries(byCategory).sort(([, a], [, b]) => b - a);

    const ctx = document.getElementById('bankCategoryChart');
    if (bankCategoryChart) bankCategoryChart.destroy();
    bankCategoryChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: sorted.map(([c]) => c),
            datasets: [{
                data: sorted.map(([, v]) => v),
                backgroundColor: sorted.map((_, i) => CHART_PALETTE[i % CHART_PALETTE.length]),
                borderRadius: 4,
            }],
        },
        options: {
            indexAxis: 'y',
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false },
                tooltip: { callbacks: { label: ctx => formatCurrency(ctx.raw) } },
            },
            scales: {
                x: {
                    ticks: { color: getThemeColors().textColor, callback: v => formatCurrency(v) },
                    grid: { color: getThemeColors().gridColor }
                },
                y: { ticks: { color: getThemeColors().textColor }, grid: { display: false } }
            },
        },
    });
}

function updateBankDescChart() {
    const byDesc = {};
    bankFilteredTx.forEach(t => {
        if (t.amount < 0) byDesc[t.description] = (byDesc[t.description] || 0) - t.amount;
    });
    const top = Object.entries(byDesc).sort(([, a], [, b]) => b - a).slice(0, 10);

    const ctx = document.getElementById('bankDescChart');
    if (bankDescChart) bankDescChart.destroy();
    bankDescChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: top.map(([d]) => d),
            datasets: [{
                label: 'Total',
                data: top.map(([, v]) => v),
                backgroundColor: 'rgba(102, 126, 234, 0.8)',
                borderColor: '#667eea',
                borderWidth: 1,
            }],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { display: false },
                tooltip: { callbacks: { label: ctx => formatCurrency(ctx.raw) } },
            },
            scales: {
                x: {
                    ticks: { color: getThemeColors().textColor, maxRotation: 45, minRotation: 45 },
                    grid: { color: getThemeColors().gridColor }
                },
                y: {
                    beginAtZero: true,
                    ticks: { color: getThemeColors().textColor, callback: v => formatCurrency(v) },
                    grid: { color: getThemeColors().gridColor }
                }
            },
        },
    });
}

function updateBankAccountChart() {
    const byAccount = {};
    bankFilteredTx.forEach(t => {
        if (t.amount < 0) byAccount[t.account_name] = (byAccount[t.account_name] || 0) - t.amount;
    });
    const names = Object.keys(byAccount);

    const ctx = document.getElementById('bankAccountChart');
    if (bankAccountChart) bankAccountChart.destroy();
    bankAccountChart = new Chart(ctx, {
        type: 'pie',
        data: {
            labels: names,
            datasets: [{
                data: names.map(n => byAccount[n]),
                backgroundColor: names.map((_, i) => CHART_PALETTE[i % CHART_PALETTE.length]),
            }],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { position: 'bottom', labels: { color: getThemeColors().textColor } },
                tooltip: { callbacks: { label: ctx => `${ctx.label}: ${formatCurrency(ctx.raw)}` } },
            },
        },
    });
}

// ── Transactions table ────────────────────────────────────────────────

let bankSortCol = 'date', bankSortDir = -1;

function sortBankColumn(col) {
    bankSortDir = (bankSortCol === col) ? -bankSortDir : (col === 'amount' ? -1 : 1);
    bankSortCol = col;
    updateBankTransactionsList();
}

// One small "updated DD/MM/YYYY" pill per account — always reflects every
// active account, independent of whatever the account filter currently
// shows in the table below, so it's a quick-glance summary rather than a
// filtered view. This is the date the user last IMPORTED/added data for
// that account (imported_at), not the date of its most recent transaction
// — a deliberate choice: the user wants "did I remember to update this,"
// not "what date does the balance reflect." Same last_imported_date value
// db.py computes for the Net Worth item pills (netWorthSubLine), so the
// two can never disagree.
function renderBankUpdatedPills() {
    const container = document.getElementById('bankUpdatedPills');
    if (!container) return;
    container.innerHTML = currentBankAccounts.map(a => `
        <span class="excluded-pill" style="background:var(--table-header-bg);color:var(--text-secondary);border-color:var(--border-color);">
            ${escapeHtml(a.name)}: ${a.last_imported_date ? escapeHtml(a.last_imported_date) : 'no data yet'}
        </span>
    `).join('');
}

function updateBankTransactionsList() {
    renderBankUpdatedPills();
    const listEl = document.getElementById('bankTransactionsList');

    if (bankDisplayTx.length === 0) {
        listEl.innerHTML = `
            <div class="empty-state">
                <h3>No transactions found</h3>
                <p>Try adjusting your filters, or import a bank file below</p>
            </div>
        `;
        const pill = document.getElementById('bankExcludedPill');
        if (pill) pill.style.display = 'none';
        return;
    }

    const pageSizeEl = document.getElementById('bankTxPageSize');
    const pageSize = pageSizeEl ? parseInt(pageSizeEl.value) : 50;

    const sorted = [...bankDisplayTx].sort((a, b) => {
        let va, vb;
        if (bankSortCol === 'amount')        { va = a.amount;       vb = b.amount; }
        else if (bankSortCol === 'description') { va = a.description; vb = b.description; }
        else if (bankSortCol === 'type')     { va = a.type;         vb = b.type; }
        else if (bankSortCol === 'category') { va = a.category;     vb = b.category; }
        else if (bankSortCol === 'account')  { va = a.account_name; vb = b.account_name; }
        else                                 { va = a.date;         vb = b.date; }
        if (typeof va === 'number') return bankSortDir * (va - vb);
        return bankSortDir * String(va).localeCompare(String(vb), 'he');
    });
    const rows = pageSize === 0 ? sorted : sorted.slice(0, pageSize);

    const totalCountEl = document.getElementById('bankTxTotalCount');
    if (totalCountEl) totalCountEl.textContent = bankFilteredTx.length;

    const excludedInView = bankDisplayTx.filter(t => t.excluded);
    const pill = document.getElementById('bankExcludedPill');
    if (pill) {
        if (excludedInView.length > 0) {
            const excTotal = excludedInView.reduce((s, t) => s + t.amount, 0);
            pill.textContent = `⊘ ${excludedInView.length} excluded · ${formatCurrency(excTotal)}`;
            pill.style.display = 'inline-flex';
        } else {
            pill.style.display = 'none';
        }
    }

    const si = col => col === bankSortCol ? (bankSortDir === -1 ? ' ▼' : ' ▲') : ' ↕';
    const th = (col, label) =>
        `<th onclick="sortBankColumn('${col}')" style="cursor:pointer;white-space:nowrap;">${label}<span style="opacity:${col === bankSortCol ? 1 : 0.35};font-size:0.75em;">${si(col)}</span></th>`;

    listEl.innerHTML = `
        <table class="transactions-table">
            <thead>
                <tr>
                    ${th('date', 'Date')}
                    ${th('description', 'Description')}
                    ${th('type', 'Type')}
                    <th>Notes</th>
                    ${th('category', 'Category')}
                    ${th('account', 'Account')}
                    ${th('amount', 'Amount')}
                    <th title="The bank's own running balance right after this transaction — only set on imported rows and manual balance updates, blank for a normal manual entry">Balance</th>
                    <th></th>
                </tr>
            </thead>
            <tbody>
                ${rows.map(t => `
                    <tr class="${t.excluded ? 'tx-excluded' : ''}">
                        <td>${escapeHtml(t.date)}</td>
                        <td>${escapeHtml(t.description)}</td>
                        <td><span class="category-cell" style="background-color:${t.type === 'income' ? INCOME_COLOR : EXPENSE_COLOR};">${t.type === 'income' ? 'Income' : 'Expense'}</span></td>
                        <td class="note-col"><input type="text" class="tx-note-input" dir="auto" value="${escapeHtml(t.notes || '')}"
                            title="${escapeHtml(t.notes || '')}" placeholder="Add note…"
                            onblur="this.title = this.value; saveBankTxNote(${t.id}, this.value)"
                            onkeydown="if(event.key==='Enter')this.blur()"></td>
                        <td><span class="tx-cat-text" onclick="startEditBankCategory(this, ${t.id})">${escapeHtml(t.category)}</span></td>
                        <td>${escapeHtml(t.account_name || '')}</td>
                        <td class="amount-cell" style="color:${t.amount >= 0 ? 'var(--success-color)' : 'inherit'};">${formatCurrency(t.amount)}</td>
                        <td class="amount-cell">${t.balance_after == null ? '—' : formatCurrency(t.balance_after)}</td>
                        <td>
                            <div class="tx-actions">
                                <button class="btn-excl" onclick="toggleBankExclude(${t.id})" title="${t.excluded ? 'Restore' : 'Exclude'}">${t.excluded ? '↺' : '⊘'}</button>
                                <button class="btn-excl btn-delete" onclick="deleteBankTransaction(${t.id})" title="Delete permanently">🗑</button>
                            </div>
                        </td>
                    </tr>
                `).join('')}
            </tbody>
        </table>
    `;
}

function startEditBankCategory(span, id) {
    const current = span.textContent;
    const cats = availableCategories.length ? availableCategories : [current];
    const list = cats.includes(current) ? cats : [current, ...cats];
    const opts = list.map(c => `<option value="${escapeHtml(c)}"${c === current ? ' selected' : ''}>${escapeHtml(c)}</option>`).join('');
    const td = span.parentElement;
    td.innerHTML = `<select class="tx-cat-select" onchange="changeBankTxCategory(this, ${id})">${opts}</select>`;
    const select = td.querySelector('select');
    select.focus();
    select.addEventListener('blur', () => {
        if (document.body.contains(select)) updateBankTransactionsList();
    });
}

async function changeBankTxCategory(select, id) {
    const newCategory = select.value;
    const resp = await fetch(`/api/bank-transactions/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category: newCategory }),
    });
    if (!resp.ok) { alert('Failed to update category'); return; }
    const txn = bankAllTransactions.find(t => t.id === id);
    if (txn) txn.category = newCategory;
    applyBankFilters();
    if (txn) offerBankCategoryRule(txn.description, newCategory);
}

// ── Bank category rules ───────────────────────────────────────────────
// Exact description → category. Only ever applied as a suggestion in the
// import preview (where it can be changed before confirming) or, when the
// user says so here, to still-Uncategorized rows with the same description.

async function offerBankCategoryRule(description, category) {
    if (category === 'Uncategorized') return;
    const rules = await fetch('/api/bank-category-rules').then(r => r.json());
    const existing = rules.find(r => r.description === description);
    if (existing && existing.category === category) return;

    const others = bankAllTransactions.filter(t => t.description === description && t.category === 'Uncategorized').length;
    const msg = (existing
        ? `"${description}" is currently remembered as ${existing.category}. Change the rule to ${category}?`
        : `Remember "${description}" → ${category} for future imports?`)
        + (others ? `\n\nThis will also set the ${others} other Uncategorized "${description}" transaction(s) to ${category}.` : '');
    if (!confirm(msg)) return;

    const resp = await fetch('/api/bank-category-rules', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description, category, fill_existing: true }),
    });
    if (!resp.ok) { alert('Failed to save rule'); return; }
    reloadBankTransactions();
}

let bankRules = [];

async function loadBankRulesPanel() {
    renderBankRulesList(await fetch('/api/bank-category-rules').then(r => r.json()));
}

function renderBankRulesList(rules) {
    bankRules = rules;
    const list = document.getElementById('bankRulesList');
    if (!rules.length) {
        list.innerHTML = '<span style="color:var(--text-secondary);font-size:0.9em;">No bank rules yet.</span>';
        return;
    }
    list.innerHTML = rules.map((r, i) => `
        <span class="cat-pill">
            <span dir="auto">${escapeHtml(r.description)}</span> → ${escapeHtml(r.category)}
            <span class="cat-pill-count">${r.match_count} txn</span>
            <button class="cat-pill-del" title="Delete rule (existing transactions keep their category)" onclick="deleteBankCategoryRule(${i})">✕</button>
        </span>
    `).join('');
}

async function deleteBankCategoryRule(index) {
    const description = bankRules[index].description;
    const resp = await fetch('/api/bank-category-rules', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ description }),
    });
    const result = await resp.json();
    if (!resp.ok) { alert(result.error || 'Failed to delete rule'); return; }
    renderBankRulesList(result.rules);
}

async function toggleBankExclude(id) {
    const txn = bankAllTransactions.find(t => t.id === id);
    if (!txn) return;
    const resp = await fetch(`/api/bank-transactions/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ excluded: !txn.excluded }),
    });
    if (!resp.ok) { alert('Failed to update transaction'); return; }
    txn.excluded = !txn.excluded ? 1 : 0;
    applyBankFilters();
}

async function saveBankTxNote(id, note) {
    const txn = bankAllTransactions.find(t => t.id === id);
    if (!txn || txn.notes === note) return;
    const resp = await fetch(`/api/bank-transactions/${id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ notes: note }),
    });
    if (resp.ok) txn.notes = note;
}

async function deleteBankTransaction(id) {
    const txn = bankAllTransactions.find(t => t.id === id);
    if (!txn) return;
    if (!confirm(`Permanently delete this transaction?\n\n${txn.description} — ${formatCurrency(txn.amount)} on ${txn.date}\n\nThis cannot be undone.`)) return;
    const resp = await fetch(`/api/bank-transactions/${id}`, { method: 'DELETE' });
    if (!resp.ok) { alert('Failed to delete transaction'); return; }
    bankAllTransactions = bankAllTransactions.filter(t => t.id !== id);
    applyBankFilters();
}
