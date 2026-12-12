// =====================================================================
// Tab Navigation
// =====================================================================
const TAB_IDS = { dashboard: 'dashboardContent', merchants: 'tab-merchants', funds: 'tab-funds', bank: 'tab-bank', networth: 'tab-networth', lookthrough: 'tab-lookthrough', monthly: 'tab-monthly' };

document.querySelectorAll('.tab-btn').forEach(btn => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
});

function switchTab(name) {
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
    const manageBtn = document.getElementById('manageBtn');
    if (manageBtn) manageBtn.classList.toggle('manage-active', name === 'merchants');
    Object.entries(TAB_IDS).forEach(([key, id]) => {
        document.getElementById(id).classList.toggle('hidden', key !== name);
    });
    if (name !== 'monthly') placeBankImportPanel(false);
    if (name === 'merchants') { if (!merchantsLoaded) loadMerchants(); loadCategoriesPanel(); loadHouseholdMembersPanel(); loadBankRulesPanel(); }
    if (name === 'dashboard') { loadBackupInfo(); return loadExpenseData(); }  // callers can wait for it
    if (name === 'funds') { loadFundsPanel(); loadStocksPanel(); }
    if (name === 'bank') { loadBankAccountsPanel(); }
    if (name === 'networth') { loadNetWorthPanel(); }
    if (name === 'lookthrough') { loadLookThroughPanel(); }
    if (name === 'monthly') { loadMonthlyUpdate(); }
}

// On load: land on the Bank Accounts tab. Categories are awaited first
// because the bank panels build their dropdowns from them.
document.addEventListener('DOMContentLoaded', async () => {
    loadBackupInfo();
    try {
        availableCategories = await fetch('/api/categories').then(r => r.json());
    } catch (e) { /* dropdowns fall back to Uncategorized */ }
    switchTab('bank');
});
