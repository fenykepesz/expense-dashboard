// Net Worth tab: combined monthly trend of fund balances + bank account balances
let netWorthChart;
let netWorthData = null;
let netWorthMode = 'total'; // 'total' | 'type' | 'item'

// Palette lives in shared.js (CHART_PALETTE) — alias kept for readability
const NET_WORTH_PALETTE = CHART_PALETTE;
const NET_WORTH_MIN_AXIS_SPAN = 0.10; // y-axis covers at least 10% of the peak value

// Order matters: colorIndex for the "By Type" chart view is derived from
// iteration order, so new types must be APPENDED, never inserted, to keep
// existing types' colors stable for anyone who already has this view open.
const NET_WORTH_TYPE_LABELS = {
    bank: 'Bank Accounts',
    pension: 'Pension',
    study_fund: 'Study Funds',
    investment: 'Investments',
    other: 'Other Funds',
    provident_fund: 'Provident Funds',
    money_market_fund: 'Money Market Funds',
    savings_policy: 'Savings Policies',
    investment_provident_fund: 'Investment Provident Funds',
    real_estate: 'Real Estate',
    stock: 'Stocks',
};

function netWorthGroupOf(s) {
    if (s.kind === 'bank') return 'bank';
    if (s.kind === 'stock') return 'stock';
    return s.fund_type;
}

function netWorthIcon(s) {
    if (s.kind === 'bank') return '🏦';
    if (s.kind === 'stock') return '📈';
    return '💰';
}

// Owner + (for stocks) Type — two different stock holdings can share the
// same Symbol (e.g. an RSU grant and a separate ESPP purchase of the same
// company), so the Type needs to show wherever items are identified by
// name alone, not just in the Manage Stock Holdings table.
function netWorthSubLine(s) {
    const parts = [];
    if (s.owner_name) parts.push(s.owner_name);
    if (s.kind === 'stock' && s.holding_type) {
        parts.push(STOCK_HOLDING_TYPE_LABELS[s.holding_type] || s.holding_type);
    }
    // Bank accounts only, for now — the date the user last imported/added
    // data for that account (not the date of its most recent transaction —
    // deliberately: "did I remember to update this" matters more here than
    // "what date does the balance reflect"), same value shown next to the
    // Bank Accounts tab's transaction list so the two can never disagree.
    if (s.kind === 'bank' && s.latest_date) {
        parts.push(`updated ${s.latest_date}`);
    }
    return parts.join(' · ');
}

// Fund number (funds share names — four "אלטשולר שחם השתלמות כללי" — so
// the number is what tells them apart) plus the item's latest value: its
// last non-null balance, i.e. the newest real figure or the one carried
// forward from it.
function netWorthValueLine(s) {
    const parts = [];
    if (s.kind === 'fund' && s.fund_number) parts.push(`#${s.fund_number}`);
    const latest = [...s.balances].reverse().find(v => v !== null);
    if (latest !== undefined) parts.push(formatCurrency(latest));
    return parts.join(' · ');
}

async function loadNetWorthPanel() {
    const resp = await fetch('/api/net-worth');
    netWorthData = await resp.json();
    renderNetWorthItemPicker();
    renderNetWorthOwnerPicker();
    renderNetWorth();
}

function setNetWorthMode(mode) {
    netWorthMode = mode;
    document.querySelectorAll('#netWorthModePicker .year-btn').forEach(b =>
        b.classList.toggle('active', b.dataset.mode === mode));
    renderNetWorth();
}

// Wires up the shared "All + toggleable pills" behavior used by both the
// item and owner pickers: clicking a pill toggles itself, then the overall
// All button and any per-category All buttons are reconciled to match.
function wirePickerToggle(container, allBtn, btn) {
    btn.addEventListener('click', () => {
        btn.classList.toggle('active');
        syncPickerAllButtons(container, allBtn);
        renderNetWorth();
    });
}

// Real pills only — excludes the overall All button and per-category All
// buttons, both of which are bulk-select controls, not selectable items.
function pickerItemButtons(container) {
    return [...container.querySelectorAll('.year-btn:not(.year-btn-all):not(.category-all-btn)')];
}

// Keeps the overall All button and every per-category All button in sync
// with the actual pill selection, after any individual/category toggle.
// "Active" on the All buttons is purely a derived reflection of "are all my
// pills currently selected" — not a bypass — so the picker always shows the
// real, editable selection state instead of hiding it behind an implicit
// "nothing individually marked means everything" trick.
function syncPickerAllButtons(container, allBtn) {
    const itemBtns = pickerItemButtons(container);
    const allSelected = itemBtns.length > 0 && itemBtns.every(b => b.classList.contains('active'));
    allBtn.classList.toggle('active', allSelected);

    container.querySelectorAll('.category-all-btn').forEach(catBtn => {
        const groupItems = itemBtns.filter(b => b.dataset.group === catBtn.dataset.group);
        const allActive = groupItems.length > 0 && groupItems.every(b => b.classList.contains('active'));
        catBtn.classList.toggle('active', allActive);
    });
}

// Clicking All selects every pill (so they're all visibly highlighted) when
// they aren't all already selected; clicking it again while everything is
// selected clears them all. Either way it leaves every pill's own state
// explicit, so the user can then click any individual pill off (or on) from
// a known starting point instead of guessing what an unmarked pill means.
function makeAllPickerButton(container) {
    const allBtn = document.createElement('button');
    allBtn.type = 'button';
    allBtn.className = 'year-btn year-btn-all active';
    allBtn.textContent = 'All';
    allBtn.addEventListener('click', () => {
        const itemBtns = pickerItemButtons(container);
        const allSelected = itemBtns.length > 0 && itemBtns.every(b => b.classList.contains('active'));
        itemBtns.forEach(b => b.classList.toggle('active', !allSelected));
        syncPickerAllButtons(container, allBtn);
        renderNetWorth();
    });
    return allBtn;
}

// Multi-select item picker, grouped by type/Bank Accounts so the list reads
// as categories instead of one flat wall of pills — same grouping + stable
// order as the "By Type" chart view (NET_WORTH_TYPE_LABELS).
function renderNetWorthItemPicker() {
    const container = document.getElementById('netWorthItemPicker');
    container.innerHTML = '';

    // "All" spans the full width as its own row — it toggles everything,
    // so it shouldn't share a grid cell with the category columns below it.
    const allBtn = makeAllPickerButton(container);
    allBtn.classList.add('picker-all-btn');
    container.appendChild(allBtn);

    const grid = document.createElement('div');
    grid.className = 'picker-groups';
    container.appendChild(grid);

    Object.keys(NET_WORTH_TYPE_LABELS).forEach(group => {
        const members = netWorthData.series.filter(s => netWorthGroupOf(s) === group);
        if (!members.length) return;

        const groupDiv = document.createElement('div');
        groupDiv.className = 'picker-group';
        const label = document.createElement('div');
        label.className = 'picker-group-label';
        label.textContent = NET_WORTH_TYPE_LABELS[group];
        groupDiv.appendChild(label);

        const row = document.createElement('div');
        row.className = 'year-picker';

        const categoryAllBtn = document.createElement('button');
        categoryAllBtn.type = 'button';
        categoryAllBtn.className = 'year-btn year-btn-all category-all-btn active';
        categoryAllBtn.textContent = 'All';
        categoryAllBtn.dataset.group = group;
        row.appendChild(categoryAllBtn);

        const itemBtns = [];
        members.forEach(s => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'year-btn active';
            btn.dataset.key = s.key;
            btn.dataset.group = group;
            const subLine = netWorthSubLine(s);
            const valueLine = netWorthValueLine(s);
            btn.innerHTML = `${netWorthIcon(s)} ${escapeHtml(s.name)}` +
                (subLine ? `<span class="picker-owner-sub">${escapeHtml(subLine)}</span>` : '') +
                (valueLine ? `<span class="picker-owner-sub">${escapeHtml(valueLine)}</span>` : '');
            btn.title = [subLine, valueLine].filter(Boolean).join('\n');
            wirePickerToggle(container, allBtn, btn);
            row.appendChild(btn);
            itemBtns.push(btn);
        });

        categoryAllBtn.addEventListener('click', () => {
            const allActive = itemBtns.every(b => b.classList.contains('active'));
            itemBtns.forEach(b => b.classList.toggle('active', !allActive));
            syncPickerAllButtons(container, allBtn);
            renderNetWorth();
        });

        groupDiv.appendChild(row);
        grid.appendChild(groupDiv);
    });
}

// Multi-select owner picker — ANDs with the item picker above, so picking
// an owner narrows the cards/chart/table to just that owner's net worth
// without having to hand-select every one of their funds/accounts.
function renderNetWorthOwnerPicker() {
    const container = document.getElementById('netWorthOwnerPicker');
    container.innerHTML = '';

    const allBtn = makeAllPickerButton(container);
    container.appendChild(allBtn);

    const owners = [...new Set(netWorthData.series.map(s => s.owner_name || 'No Owner'))]
        .sort((a, b) => a.localeCompare(b, 'he'));
    owners.forEach(owner => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'year-btn active';
        btn.dataset.owner = owner;
        btn.textContent = `👤 ${owner}`;
        wirePickerToggle(container, allBtn, btn);
        container.appendChild(btn);
    });
}

function getSelectedNetWorthOwners() {
    const container = document.getElementById('netWorthOwnerPicker');
    return new Set(
        [...container.querySelectorAll('.year-btn:not(.year-btn-all).active')].map(b => b.dataset.owner)
    );
}

function getSelectedNetWorthSeries() {
    const container = document.getElementById('netWorthItemPicker');
    const keys = new Set(pickerItemButtons(container).filter(b => b.classList.contains('active')).map(b => b.dataset.key));
    let selected = netWorthData.series.filter(s => keys.has(s.key));

    const owners = getSelectedNetWorthOwners();
    selected = selected.filter(s => owners.has(s.owner_name || 'No Owner'));
    return selected;
}

// Sum series values per month; a month is null only while ALL inputs are null
function sumSeries(seriesList, monthCount) {
    return Array.from({ length: monthCount }, (_, i) => {
        let sum = 0, any = false;
        seriesList.forEach(s => {
            if (s.balances[i] !== null) { sum += s.balances[i]; any = true; }
        });
        return any ? sum : null;
    });
}

function renderNetWorth() {
    if (!netWorthData) return;
    const selected = getSelectedNetWorthSeries();
    // End at the newest month the SELECTED items have real data for, not
    // the full series' right edge — that's set by whichever item (selected
    // or not) has the newest data, and past it every selected balance would
    // only be carried forward: a flat tail on the chart and a "1-month
    // change" of 0. Series arrays stay full length; everything below reads
    // them only up to months.length.
    const newestDataMonth = selected.map(s => s.last_data_month).filter(Boolean).sort().pop();
    const endIdx = netWorthData.months.indexOf(newestDataMonth);
    const months = endIdx === -1 ? netWorthData.months : netWorthData.months.slice(0, endIdx + 1);

    const noRate = selected.filter(s => (s.missing_rate_dates || []).length);
    const warning = document.getElementById('netWorthRateWarning');
    warning.classList.toggle('hidden', !noRate.length);
    warning.textContent = noRate.length ? `⚠ Not counted, because the dollar rate is missing: ${
        noRate.map(s => `${s.name} (${s.missing_rate_dates.join(', ')})`).join('; ')
    }. Add the rate under Long-Term Funds, in Record a Stock Value.` : '';

    renderNetWorthCards(selected, months);
    renderNetWorthChart(selected, months);
    renderNetWorthTable(selected, months);
}

// Refills a Compare select for the current month range (newest first),
// keeping the user's choice while it's still in range. "" is the default
// option — "latest" for To, "the month before" for From — so the cards
// follow new data automatically until a month is picked explicitly.
function syncCompareSelect(id, months, defaultLabel) {
    const select = document.getElementById(id);
    const current = select.value;
    select.innerHTML = `<option value="">${escapeHtml(defaultLabel)}</option>` +
        [...months].reverse().map(m => `<option value="${m}">${m}</option>`).join('');
    select.value = months.includes(current) ? current : '';
    return select.value;
}

function renderNetWorthCards(selected, months) {
    const cards = document.getElementById('netWorthCards');
    const staleDetails = document.getElementById('netWorthStaleDetails');
    if (!months.length || !selected.length) {
        cards.innerHTML = '';
        staleDetails.classList.add('hidden');
        return;
    }

    const toChoice = syncCompareSelect('netWorthCompareTo', months, `Latest (${months[months.length - 1]})`);
    const toIdx = toChoice ? months.indexOf(toChoice) : months.length - 1;
    const fromChoice = syncCompareSelect('netWorthCompareFrom', months,
        toIdx > 0 ? `Month before (${months[toIdx - 1]})` : 'Month before');
    const fromIdx = fromChoice ? months.indexOf(fromChoice) : toIdx - 1;
    const toMonth = months[toIdx];

    const total = sumSeries(selected, months.length);
    const fundsTotal = sumSeries(selected.filter(s => s.kind === 'fund' || s.kind === 'stock'), months.length)[toIdx];
    const bankTotal = sumSeries(selected.filter(s => s.kind === 'bank'), months.length)[toIdx];

    // Like-for-like change: only items that already existed at From AND
    // have a real entry in the To month. A new item's first balance isn't
    // growth, and a carried-forward balance isn't a measured change — both
    // used to masquerade as one. The coverage line says how complete it is.
    let changeHtml;
    if (fromIdx < 0 || fromIdx >= toIdx) {
        changeHtml = `<div class="amount">—</div><div class="card-note">Pick a From month before ${escapeHtml(toMonth)}</div>`;
    } else {
        const existing = selected.filter(s => s.balances[fromIdx] !== null);
        const counted = existing.filter(s => s.data_months.includes(toMonth));
        const change = counted.reduce((sum, s) => sum + s.balances[toIdx] - s.balances[fromIdx], 0);
        const newCount = selected.filter(s => s.balances[fromIdx] === null && s.balances[toIdx] !== null).length;
        changeHtml = `
            <div class="amount">${counted.length ? (change >= 0 ? '▲ ' : '▼ ') + formatCurrency(Math.abs(change)) : '—'}</div>
            <div class="card-note">based on ${counted.length} of ${existing.length} items updated for ${escapeHtml(toMonth)}${newCount ? ` · ${newCount} new not counted` : ''}</div>`;
    }

    // Update tracker: which items have a real entry for the To month
    const withValue = selected.filter(s => s.balances[toIdx] !== null);
    const stale = withValue.filter(s => !s.data_months.includes(toMonth));

    cards.innerHTML = `
        <div class="card">
            <h3>Net Worth (${escapeHtml(toMonth)})</h3>
            <div class="amount">${formatCurrency(total[toIdx] || 0)}</div>
        </div>
        <div class="card">
            <h3>Long-Term Funds</h3>
            <div class="amount">${formatCurrency(fundsTotal || 0)}</div>
        </div>
        <div class="card">
            <h3>Bank Accounts</h3>
            <div class="amount">${formatCurrency(bankTotal || 0)}</div>
        </div>
        <div class="card">
            <h3>Change${fromIdx >= 0 && fromIdx < toIdx ? ` (${escapeHtml(months[fromIdx])} → ${escapeHtml(toMonth)})` : ''}</h3>
            ${changeHtml}
        </div>
        <div class="card">
            <h3>Updated for ${escapeHtml(toMonth)}</h3>
            <div class="amount">${withValue.length - stale.length} / ${withValue.length}</div>
            <div class="card-note">${stale.length ? `${stale.length} still on an older balance — listed below` : 'everything is up to date'}</div>
        </div>
    `;

    staleDetails.classList.toggle('hidden', !stale.length);
    document.getElementById('netWorthStaleSummary').textContent =
        `${stale.length} item${stale.length === 1 ? '' : 's'} not yet updated for ${toMonth}`;
    document.getElementById('netWorthStaleList').innerHTML = stale.map(s => `
        <span class="excluded-pill" style="background:var(--table-header-bg);color:var(--text-primary);border-color:var(--border-color);">
            ${netWorthIcon(s)} ${escapeHtml(s.name)}${s.kind === 'fund' && s.fund_number ? ` #${escapeHtml(s.fund_number)}` : ''}
            <span style="color:var(--text-secondary);">· last entry ${escapeHtml(s.last_data_month || '—')}</span>
        </span>
    `).join('');
}

function renderNetWorthChart(selected, months) {
    const ctx = document.getElementById('netWorthChart');
    if (netWorthChart) netWorthChart.destroy();

    let datasets = [];
    if (netWorthMode === 'total') {
        datasets = [{ label: 'Net Worth', data: sumSeries(selected, months.length), colorIndex: 0 }];
    } else if (netWorthMode === 'type') {
        // Fixed group order keeps each group's color stable across filters
        Object.keys(NET_WORTH_TYPE_LABELS).forEach((group, i) => {
            const members = selected.filter(s => netWorthGroupOf(s) === group);
            if (members.length) {
                datasets.push({
                    label: NET_WORTH_TYPE_LABELS[group],
                    data: sumSeries(members, months.length),
                    colorIndex: i,
                });
            }
        });
    } else {
        // Color index follows the item's position in the FULL list, so
        // filtering never repaints the survivors
        netWorthData.series.forEach((s, i) => {
            if (selected.includes(s)) {
                datasets.push({ label: s.name, data: s.balances.slice(0, months.length), colorIndex: i });
            }
        });
    }

    const chartDatasets = datasets.map(d => {
        const color = NET_WORTH_PALETTE[d.colorIndex % NET_WORTH_PALETTE.length];
        return {
            label: d.label,
            data: d.data,
            borderColor: color,
            backgroundColor: color + '26',
            borderWidth: 2,
            // Second trip through the palette gets a dash as secondary encoding
            borderDash: d.colorIndex >= NET_WORTH_PALETTE.length ? [6, 4] : [],
            pointRadius: months.length > 24 ? 0 : 3,
            fill: netWorthMode === 'total',
            spanGaps: false,
            tension: 0.3,
            // Never curves past the real points — a plain cubic sagged
            // below two equal carried-forward months, inventing a dip
            cubicInterpolationMode: 'monotone',
        };
    });

    // Y-axis range: a middle ground between auto-fitting (a 0.5% dip in one
    // fund filled the chart and looked like a crash) and a zero baseline
    // (a 1.5% rise became an invisible flat line). The axis spans at least
    // NET_WORTH_MIN_AXIS_SPAN of the peak value, data centred, so direction
    // shows without exaggeration; a series whose own swings are bigger than
    // that simply fits to them. Suggested bounds only — Chart.js still
    // rounds them out to clean tick values.
    const values = chartDatasets.flatMap(d => d.data).filter(v => v !== null);
    const lo = Math.min(...values), hi = Math.max(...values);
    const pad = Math.max(0, Math.max(Math.abs(lo), Math.abs(hi)) * NET_WORTH_MIN_AXIS_SPAN - (hi - lo)) / 2;
    const yRange = values.length ? {
        suggestedMin: lo >= 0 ? Math.max(0, lo - pad) : lo - pad,
        suggestedMax: hi + pad,
    } : {};

    netWorthChart = new Chart(ctx, {
        type: 'line',
        data: { labels: months, datasets: chartDatasets },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: 'index', intersect: false },
            plugins: {
                legend: {
                    display: chartDatasets.length > 1,
                    position: 'top',
                    labels: { color: getThemeColors().textColor },
                },
                tooltip: {
                    callbacks: {
                        label: ctx => `${ctx.dataset.label}: ${formatCurrency(ctx.raw)}`,
                    },
                },
            },
            scales: {
                x: {
                    ticks: { color: getThemeColors().textColor },
                    grid: { color: getThemeColors().gridColor },
                },
                y: {
                    ...yRange,
                    ticks: {
                        color: getThemeColors().textColor,
                        callback: v => formatCurrency(v),
                    },
                    grid: { color: getThemeColors().gridColor },
                },
            },
        },
    });
}

function renderNetWorthTable(selected, months) {
    const body = document.getElementById('netWorthTableBody');
    if (!months.length || !selected.length) {
        body.innerHTML = '<tr><td colspan="6" class="no-data">No balance data yet — add fund balances or bank transactions first.</td></tr>';
        return;
    }
    body.innerHTML = selected.map(s => {
        let latestIdx = -1;
        for (let i = months.length - 1; i >= 0; i--) {
            if (s.balances[i] !== null) { latestIdx = i; break; }
        }
        const group = NET_WORTH_TYPE_LABELS[netWorthGroupOf(s)] || '';
        const typeSuffix = (s.kind === 'stock' && s.holding_type)
            ? ` <span style="color:var(--text-secondary);font-size:0.85em;">(${escapeHtml(STOCK_HOLDING_TYPE_LABELS[s.holding_type] || s.holding_type)})</span>`
            : '';
        // "As of" is the month this row's Balance is being shown for — the
        // same shared month for every item once carried forward. Last
        // Updated is the real date THIS item's own number was last
        // confirmed — flagged stale only when it's BEHIND "As of" (the
        // Balance shown is carried forward, not a fresh entry). Last
        // Updated being AHEAD of "As of" is normal for bank accounts (whose
        // last_updated is the import date, which can post-date the
        // transactions it actually contains) and isn't a warning at all.
        const asOfMonth = latestIdx === -1 ? null : months[latestIdx];
        const updatedMonth = s.last_updated ? s.last_updated.slice(0, 7) : null;
        const isStale = asOfMonth && updatedMonth && updatedMonth < asOfMonth;
        const updatedCell = !s.last_updated ? '—' : isStale
            ? `<span style="color:#c2410c;" title="Balance shown is carried forward from this date, not confirmed for ${escapeHtml(asOfMonth)}">⚠ ${escapeHtml(s.last_updated)}</span>`
            : escapeHtml(s.last_updated);
        return `
            <tr>
                <td>${netWorthIcon(s)} ${escapeHtml(s.name)}${typeSuffix}</td>
                <td>${escapeHtml(group)}</td>
                <td>${escapeHtml(s.owner_name || '—')}</td>
                <td>${asOfMonth === null ? '—' : escapeHtml(asOfMonth)}</td>
                <td>${updatedCell}</td>
                <td class="amount-cell">${latestIdx === -1 ? '—' : formatCurrency(s.balances[latestIdx])}</td>
            </tr>
        `;
    }).join('');
}
