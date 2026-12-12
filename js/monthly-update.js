// Monthly Update tab: one pass over everything that needs a new value, in one
// box per site the user logs in to. A typed value saves itself when the user
// leaves its box; the server remembers what was checked (/api/monthly-update).

// A bigger change than this since last time is held until the user confirms it.
// Bank balances move freely, so they have no limit.
const MU_JUMP_LIMIT = { fund: 0.15, stock: 0.25 };
const MU_FILES_GROUP = '#files';
const MU_CARDS_GROUP = '#cards';

let muRound = null;
let muItems = [];
let muOpenGroup = null;
let muView = 'list';            // 'list' | 'summary' | 'start'
let muAskFinish = false;
let muOldRoundAccepted = false; // the user chose to continue last month's update
let muQueue = Promise.resolve(); // saves run one at a time, in order
const muSaving = new Set();
const muErrors = {};
let muLeftovers = new Set();    // typed in an earlier visit and never saved

// Kept in this browser only: what was typed but not saved, and each box's date.
//   groups: group key → { choice: 'eom' | 'today' | 'date', date }
//   own:    item key  → a date chosen for that row only
//   drafts: item key  → { value, quantity } as typed
//   confirmed: item key → the typed text the user said is right
//   rates:  date      → a dollar rate typed by the user
let muLocal = { roundId: null, groups: {}, own: {}, drafts: {}, confirmed: {}, rates: {} };

const muLookups = {};              // answers from the online sources, by URL
const muAwaitingRate = new Set();  // typed values that only wait for a dollar rate

function muStore() {
    try { localStorage.setItem('monthlyUpdate', JSON.stringify(muLocal)); } catch (e) { /* convenience only */ }
}

function muRestore() {
    let stored = {};
    try { stored = JSON.parse(localStorage.getItem('monthlyUpdate')) || {}; } catch (e) { /* start empty */ }
    const sameRound = muRound && stored.roundId === muRound.id;
    const groups = stored.groups || {};
    if (!sameRound) {  // "End of last month" and "Today" are habits; a picked date is not
        Object.keys(groups).forEach(k => { if (groups[k].choice === 'date') delete groups[k]; });
    }
    muLocal = {
        roundId: muRound ? muRound.id : null, groups,
        own: (sameRound && stored.own) || {},
        drafts: (sameRound && stored.drafts) || {},
        confirmed: (sameRound && stored.confirmed) || {},
        rates: (sameRound && stored.rates) || {},
    };
}

// ── Dates ─────────────────────────────────────────────────────────────

const muIso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const muToday = () => muIso(new Date());
const muEndOfLastMonth = () => { const n = new Date(); return muIso(new Date(n.getFullYear(), n.getMonth(), 0)); };
function muDate(iso, options) {
    const [y, m, d] = iso.slice(0, 10).split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString('en-GB', options || { day: 'numeric', month: 'short', year: 'numeric' });
}
const muMonth = iso => muDate(iso, { month: 'long', year: 'numeric' });

// ── Items and groups ──────────────────────────────────────────────────

const muKey = i => `${i.type}-${i.id}`;
const muItem = key => muItems.find(i => muKey(i) === key);
const muTyped = i => i.kind === 'value' || i.kind === 'stock';

function muGroupKey(i) {
    if (i.kind === 'cards') return MU_CARDS_GROUP;
    if (i.kind === 'file') return MU_FILES_GROUP;
    return i.group.trim().toLowerCase();
}

function muGroups() {
    const groups = new Map();
    muItems.forEach(i => {
        const key = muGroupKey(i);
        if (!groups.has(key)) groups.set(key, { key, name: i.group.trim(), items: [] });
        groups.get(key).items.push(i);
    });
    const fixed = { [MU_CARDS_GROUP]: 'Credit cards', [MU_FILES_GROUP]: 'Bank files' };
    const rank = g => g.key === MU_CARDS_GROUP ? 0 : g.key === MU_FILES_GROUP ? 1 : g.key === '' ? 3 : 2;
    const list = [...groups.values()];
    list.forEach(g => {
        if (fixed[g.key]) g.name = fixed[g.key];
        else if (!g.name) g.name = g.items.every(i => i.type === 'bank') ? 'No bank chosen' : 'No company chosen';
        // Each person has their own login, so one owner's items stay together
        g.items.sort((a, b) => !a.owner - !b.owner || a.owner.localeCompare(b.owner) || a.name.localeCompare(b.name) || a.id - b.id);
    });
    return list.sort((a, b) => rank(a) - rank(b) || b.items.length - a.items.length || a.name.localeCompare(b.name));
}
const muGroupOf = i => muGroups().find(g => g.key === muGroupKey(i));

function muGroupChoice(g) {
    return muLocal.groups[g.key] || { choice: g.items.some(i => i.type === 'fund') ? 'eom' : 'today' };
}
function muGroupDate(g) {
    const c = muGroupChoice(g);
    return c.choice === 'eom' ? muEndOfLastMonth() : c.choice === 'today' ? muToday() : c.date;
}
function muDateOf(g, i) {
    return muLocal.own[muKey(i)] || (i.status === 'saved' && i.date) || muGroupDate(g);
}

// ── What was typed ────────────────────────────────────────────────────

const muNumber = v => v.toLocaleString('en-US', { maximumFractionDigits: 6 });
const muMoney = (v, currency) => (v < 0 ? '-' : '') + formatMoney(Math.round(Math.abs(v) * 100) / 100, currency);

function muParse(text) {
    const t = String(text).replace(/[₪$,\s]/g, '');
    if (t === '') return null;
    return /^-?(\d+\.?\d*|\.\d+)$/.test(t) ? Number(t) : NaN;
}

const muDraft = i => muLocal.drafts[muKey(i)];
function muValueText(i) {
    const d = muDraft(i);
    return d ? d.value : i.status === 'saved' && muTyped(i) ? muNumber(i.value) : '';
}
function muQuantityText(i) {
    const d = muDraft(i);
    if (d && d.quantity !== undefined) return d.quantity;
    const q = i.status === 'saved' ? i.quantity : i.last_quantity;
    return q == null ? '' : muNumber(q);
}
const muHasDraft = i => !!muDraft(i) && (muDraft(i).value.trim() !== '' || i.status === 'saved');
const muWorth = (i, value, quantity) => i.kind === 'stock' ? value * (quantity || 0) : value;
const muLastWorth = i => i.last_value == null ? null : muWorth(i, i.last_value, i.last_quantity);
const muDone = i => !!i.status && !(i.status === 'saved' && muHasDraft(i));

// ── Dollar rates and online prices ────────────────────────────────────

const muUsd = i => i.currency === 'USD';

// The answer to a lookup, started on first use: { loading } at first, then
// { rate | price, date } or { error }. Only suggestions; nothing is saved.
function muLookup(path) {
    if (!muLookups[path]) {
        const answer = muLookups[path] = { loading: true };
        fetch(path)
            .then(async resp => Object.assign(answer, await resp.json()))
            .catch(() => { answer.error = 'Could not look it up.'; })
            .then(() => {
                answer.loading = false;
                muPaintOpenGroup();
                muSaveAwaiting();
            }).catch(console.error);
    }
    return muLookups[path];
}
const muOnlineRate = date => muLookup(`/api/exchange-rate?date=${date}`);
const muOnlinePrice = (i, date) => muLookup(`/api/stock-price?symbol=${encodeURIComponent(i.name)}&date=${date}`);

function muPaintOpenGroup() {
    const g = muGroups().find(x => x.key === muOpenGroup);
    if (g) g.items.forEach(muPaint);
}

// One rate per date: typed, else already saved in this update, else online.
function muRateAt(date) {
    if (muLocal.rates[date] !== undefined) return muParse(muLocal.rates[date]);
    const saved = muItems.find(i => muUsd(i) && i.status === 'saved' && i.date === date && i.exchange_rate);
    return saved ? saved.exchange_rate : muOnlineRate(date).rate || null;
}

function muRateProblem(date) {
    const rate = muRateAt(date);
    const online = muOnlineRate(date);
    if (rate === null) return online.loading ? 'Looking up the dollar rate…' : 'Enter the dollar rate above.';
    if (!(rate > 0)) return 'The dollar rate above is not a number.';
    if (online.rate && Math.abs(rate / online.rate - 1) > 0.1) return `The Bank of Israel rate was ${online.rate}. Check the dollar rate above.`;
    return '';
}

const muBody = (i, date, value, quantity) => ({
    date, value,
    quantity: i.kind === 'stock' ? quantity : undefined,
    exchange_rate: muUsd(i) ? muRateAt(date) : undefined,
});

const muBoxKey = el => el && el.dataset && (el.dataset.muValue || el.dataset.muQuantity);

// A row being typed in waits until the user leaves its box.
function muSaveAwaiting() {
    [...muAwaitingRate].filter(key => key !== muBoxKey(document.activeElement)).forEach(key => {
        muAwaitingRate.delete(key);
        if (muItem(key)) muCommit(muItem(key));
    });
}

// Values already saved under this date take the new rate.
function muSetRate(date, text) {
    const online = muOnlineRate(date).rate;
    if (text.trim()) muLocal.rates[date] = text.trim();
    else if (online) muLocal.rates[date] = String(online);  // emptied: back to the online rate
    else delete muLocal.rates[date];
    muStore();
    document.getElementById('muRates').muHtml = null;  // the box no longer shows what was drawn
    if (!muRateProblem(date)) {
        muItems.filter(i => muUsd(i) && i.status === 'saved' && i.date === date && !muHasDraft(i) && i.exchange_rate !== muRateAt(date))
            .forEach(i => muSend(i, 'PUT', muBody(i, date, i.value, i.quantity)));
    }
    muSaveAwaiting();
    muPaintOpenGroup();
}

// Give a saved value another date. A dollar value needs that date's rate, so
// it is handled like one that was just typed.
function muMove(i, date) {
    i.date = date;
    if (!muUsd(i)) return void muSend(i, 'PUT', muBody(i, date, i.value, i.quantity));
    const key = muKey(i);
    muLocal.drafts[key] = { value: muNumber(i.value), quantity: muNumber(i.quantity) };
    muLocal.confirmed[key] = muNumber(i.value);
    i.exchange_rate = null;
    muStore();
    muCommit(i);
}

// What to tell the user about one row. hold = not saved until it is sorted out.
function muCheck(g, i) {
    const value = muParse(muValueText(i));
    if (value === null) return {};
    const quantity = i.kind === 'stock' ? muParse(muQuantityText(i)) : null;
    const date = muDateOf(g, i);
    const stillSaved = i.status === 'saved' && muHasDraft(i) ? ` ${muMoney(i.value, i.currency)} is still saved.` : '';
    if (Number.isNaN(value)) return { hold: true, text: 'This is not a number.' + stillSaved };
    if (i.kind === 'stock' && !(quantity > 0)) return { hold: true, text: 'Enter how many shares you have.' };
    if (date > muToday()) return { hold: true, text: 'The value date is in the future.' };
    const ok = { value, quantity, date, rate: muUsd(i) ? muRateAt(date) : null };

    const limit = MU_JUMP_LIMIT[i.type];
    if (limit && i.last_value && muHasDraft(i) && muLocal.confirmed[muKey(i)] !== muValueText(i)) {
        const change = (value - i.last_value) / Math.abs(i.last_value);
        if (Math.abs(change) > limit) {
            const twin = g.items.find(o => o !== i && o.type === i.type && o.last_value && o.last_value !== i.last_value
                && Math.abs(value - o.last_value) / Math.abs(o.last_value) < 0.03);
            return {
                ...ok, hold: true, jump: true,
                text: `${change > 0 ? 'Up' : 'Down'} ${Math.abs(change * 100).toFixed(0)}% since last time.`
                    + (twin ? ` It is close to the last value of "${twin.name}"${twin.owner ? ` (${twin.owner})` : ''}. Is it in the right row?` : ' Is the number right?')
                    + stillSaved,
            };
        }
    }
    const rateProblem = muUsd(i) && muHasDraft(i) ? muRateProblem(date) : '';
    if (rateProblem) return { ...ok, hold: true, rateProblem: true, text: rateProblem + stillSaved };
    if (muUsd(i) && i.status === 'saved' && !muHasDraft(i) && !i.exchange_rate) {
        return { ...ok, noRate: true, text: 'This was saved without a dollar rate, so Net Worth does not count it.' };
    }
    if (i.last_date && date < i.last_date) {
        return { ...ok, text: `There is already a newer value, from ${muDate(i.last_date)}. This one only goes into the history.` };
    }
    if (date === i.last_date) {
        return { ...ok, text: i.status === 'saved' && !muHasDraft(i)
            ? `Replaced the value you had for ${muDate(date)}, ${muMoney(i.last_value, i.currency)}. Undo brings it back.`
            : `Replaces the value you already have for ${muDate(date)}, ${muMoney(i.last_value, i.currency)}.` };
    }
    return ok;
}

// ── Talking to the server ─────────────────────────────────────────────

async function muRequest(method, path, body) {
    const resp = await fetch('/api/monthly-update' + path, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
    });
    const result = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(result.error || 'the server reported a problem');
    return result;
}

async function loadMonthlyUpdate() {
    let data;
    Object.keys(muLookups).forEach(path => { if (muLookups[path].error) delete muLookups[path]; });  // try those again
    try {
        await muQueue;
        data = await muRequest('GET', '');
    } catch (err) {
        document.getElementById('muView').innerHTML = `<p class="no-data">Could not load the monthly update (${escapeHtml(err.message)}).</p>`;
        return;
    }
    const firstLoad = !muRound || !data.round || muRound.id !== data.round.id;
    muRound = data.round;
    muItems = data.items;
    if (firstLoad) {
        muRestore();
        muLeftovers = new Set(Object.keys(muLocal.drafts));
        muOpenGroup = (muGroups().find(g => !g.items.every(muDone)) || {}).key;
        muAskFinish = false;
        muOldRoundAccepted = false;
        const complete = muItems.length > 0 && muItems.every(muDone);
        const thisMonth = muRound && muRound.started_at.slice(0, 7) === muToday().slice(0, 7);
        muView = !muRound || ((muRound.finished_at || complete) && !thisMonth) ? 'start'
            : muRound.finished_at ? 'summary' : 'list';
    }
    renderMonthlyUpdate();
}

// Change one item on the server. `path` is relative to the item.
function muSend(i, method, body, after) {
    const key = muKey(i);
    const typed = JSON.stringify(muDraft(i));
    muSaving.add(key);
    delete muErrors[key];
    muQueue = muQueue.then(async () => {
        try {
            const fresh = await muRequest(method, `/${muRound.id}/items/${i.type}/${i.id}`, body);
            Object.assign(i, fresh);
            if (JSON.stringify(muDraft(i)) === typed) {  // nothing newer was typed meanwhile
                delete muLocal.drafts[key];
                delete muLocal.confirmed[key];
            }
        } catch (err) {
            muErrors[key] = err.message;
        }
        muSaving.delete(key);
        muStore();
        if (after) after();
        muPaint(i);
    }).catch(console.error);  // a drawing error must never block the next save
    muPaint(i);
    return muQueue;
}

// Save a row if what was typed is complete and nothing needs the user first.
function muCommit(i) {
    const key = muKey(i);
    if (!muDraft(i)) return;
    muLeftovers.delete(key);
    muAwaitingRate.delete(key);
    if (muDraft(i).value.trim() === '') {
        if (i.status === 'saved') return void muUndo(i);  // emptying the box takes the value back
        return void muPaint(i);                           // a quantity alone is kept as typed
    }
    const g = muGroupOf(i);
    const c = muCheck(g, i);
    if (c.rateProblem) muAwaitingRate.add(key);
    if (c.hold || c.value == null) return void muPaint(i);
    if (i.status === 'saved' && c.value === i.value && c.date === i.date
        && (i.kind !== 'stock' || (c.quantity === i.quantity && c.rate === i.exchange_rate))) {
        delete muLocal.drafts[key];
        muStore();
        return void muPaint(i);
    }
    muSend(i, 'PUT', muBody(i, c.date, c.value, c.quantity));
}

function muUndo(i) {
    const key = muKey(i);
    delete muLocal.drafts[key];
    delete muLocal.confirmed[key];
    delete muLocal.own[key];
    muStore();
    return muSend(i, 'DELETE', undefined, () => muRedrawRow(i));
}

// Values already saved under the box's date follow it when it changes.
function muSetGroupDate(g, choice, date) {
    const before = muGroupDate(g);
    const moving = g.items.filter(i => muTyped(i) && i.status === 'saved' && !muLocal.own[muKey(i)] && i.date === before);
    muLocal.groups[g.key] = { choice, date };
    muStore();
    const after = muGroupDate(g);
    if (after !== before) {
        moving.forEach(i => muMove(i, after));
        if (moving.length) muToast(`${moving.length} saved value${moving.length === 1 ? '' : 's'} moved to ${muDate(after)}.`);
    }
    muPaintDate(g);
}

function muSetRowDate(i, date) {
    const g = muGroupOf(i);
    const key = muKey(i);
    if (date === muGroupDate(g)) delete muLocal.own[key];
    else muLocal.own[key] = date;
    muStore();
    if (i.status === 'saved' && i.date !== date && !muHasDraft(i)) {
        muMove(i, date);
    } else {
        muCommit(i);
        muPaint(i);
    }
}

// ── Drawing ───────────────────────────────────────────────────────────

const muId = i => `mu-${muKey(i)}`;

const muOwners = g => [...new Set(g.items.map(i => i.owner))];

function muDetail(i, withOwner = true) {
    const type = i.type === 'fund' ? FUND_TYPE_LABELS[i.subtype] || i.subtype
        : i.type === 'stock' ? STOCK_HOLDING_TYPE_LABELS[i.subtype] || i.subtype : '';
    return [withOwner && i.owner, type, i.detail].filter(Boolean).join(' · ');
}

function muChangeHtml(g, i) {
    if (i.status === 'none') return '';
    const value = muParse(muValueText(i));
    if (value == null || Number.isNaN(value)) return '';
    const worth = muWorth(i, value, i.kind === 'stock' ? muParse(muQuantityText(i)) : null);
    const last = muLastWorth(i);
    const pct = last ? (worth - last) / Math.abs(last) * 100 : null;
    return (pct == null || !Number.isFinite(pct) ? '' : `${pct > 0 ? '+' : ''}${pct.toFixed(1)}%`)
        + (i.kind === 'stock' && Number.isFinite(worth) ? `<small>${muMoney(worth, i.currency)}</small>` : '');
}

function muStatusHtml(g, i) {
    const name = escapeHtml(`${i.name}, ${muDetail(i)}`);
    const key = muKey(i);
    const undo = label => `<span class="mu-status ${i.status === 'none' ? '' : 'mu-ok'}">${label}</span>
        <button type="button" class="mu-link" data-mu="undo" data-item="${key}" aria-label="Undo ${name}">Undo</button>`;
    if (muSaving.has(key)) return '<span class="mu-status">Saving…</span>';
    if (i.status === 'none') return undo('No newer value');
    if (muErrors[key]) return '<span class="mu-status mu-warn">Not saved</span>';
    if (muHasDraft(i)) {
        const waiting = muCheck(g, i).hold || muLeftovers.has(key);
        return `<span class="mu-status ${waiting ? 'mu-warn' : ''}">${waiting ? 'Not saved' : 'Not saved yet'}</span>`;
    }
    if (i.status === 'saved') return muTyped(i) ? undo('Saved') : '<span class="mu-status mu-ok">Imported</span>';
    return `<button type="button" class="btn btn-ghost mu-small" data-mu="none" data-item="${key}" aria-label="No newer value, ${name}">No newer value</button>`;
}

// The online price, offered until it (or something close to it) is in the box.
function muPriceOfferHtml(g, i) {
    if (!muUsd(i) || i.status === 'none') return '';
    const value = muParse(muValueText(i));
    const empty = value === null;
    if (!empty && muHasDraft(i)) return '';
    const answer = muOnlinePrice(i, muDateOf(g, i));
    if (answer.loading) return empty ? '<span>Looking up the price…</span>' : '';
    if (answer.error) return empty ? `<span>${escapeHtml(answer.error)} You can type it.</span>` : '';
    if (!empty && Math.abs(value / answer.price - 1) <= 0.02) return '';
    return `<span>Price on ${muDate(answer.date)}: ${muMoney(answer.price, 'USD')} (Yahoo Finance)</span>
        <button type="button" class="btn btn-ghost mu-small" data-mu="use-price" data-item="${muKey(i)}">Use ${muMoney(answer.price, 'USD')}</button>`;
}

function muMessageHtml(g, i) {
    if (i.status === 'none' || !muTyped(i)) return '';
    const key = muKey(i);
    const button = (action, label) => `<button type="button" class="btn btn-ghost mu-small" data-mu="${action}" data-item="${key}">${label}</button>`;
    if (muErrors[key]) return `<span>Could not save: ${escapeHtml(muErrors[key])}</span>${button('retry', 'Try again')}`;
    const c = muCheck(g, i);
    if (c.jump) return `<span dir="auto">${escapeHtml(c.text)}</span>${button('confirm', 'The number is right')}`;
    if (!c.hold && muLeftovers.has(key) && muHasDraft(i)) return `<span>You typed this earlier, but it was not saved.</span>${button('retry', 'Save it')}`;
    if (c.noRate) return `<span>${escapeHtml(c.text)}</span>${muRateProblem(c.date) ? '' : button('add-rate', `Add ${muRateAt(c.date)}`)}`;
    return (c.text ? `<span>${escapeHtml(c.text)}</span>` : '') + (c.hold ? '' : muPriceOfferHtml(g, i));
}

function muMessageClass(g, i) {
    const c = muCheck(g, i);
    const warn = muErrors[muKey(i)] || c.hold || c.noRate || (muLeftovers.has(muKey(i)) && muHasDraft(i));
    return `mu-message${warn ? ' mu-message-warn' : ''}`;
}

function muDateHtml(g, i, editing) {
    if (i.status === 'none') return '';
    const date = muDateOf(g, i);
    const name = escapeHtml(`${i.name}, ${muDetail(i)}`);
    return editing
        ? `<input type="date" data-mu-date="${muKey(i)}" max="${muToday()}" value="${date}" aria-label="Value date, ${name}">`
        : `<button type="button" class="mu-date-btn${date === muGroupDate(g) ? '' : ' mu-own-date'}" data-mu="edit-date" data-item="${muKey(i)}" title="Change the date for this row only">${muDate(date)}</button>`;
}

function muRowHtml(g, i) {
    const id = muId(i);
    const key = muKey(i);
    const name = escapeHtml(`${i.name}, ${muDetail(i)}`);
    const price = i.kind === 'stock';
    const box = i.status === 'none' ? '' : `
        ${price ? `<input type="text" inputmode="decimal" autocomplete="off" class="mu-quantity" data-mu-quantity="${key}" id="${id}-quantity" aria-label="Quantity, ${name}" value="${escapeHtml(muQuantityText(i))}"><span>×</span>` : ''}
        <input type="text" inputmode="decimal" autocomplete="off" data-mu-value="${key}" id="${id}-value" aria-label="New ${price ? 'price' : 'value'}, ${name}" placeholder="${price ? 'price' : 'new value'}" value="${escapeHtml(muValueText(i))}">`;
    const bank = i.type === 'bank' && !i.group ? `
        <input type="text" class="mu-bank" list="muBankNames" data-mu-bank="${i.id}" placeholder="Choose a bank…" aria-label="Bank, ${name}">` : '';
    return `<div class="mu-row" id="${id}">
        <div class="mu-name"><strong dir="auto">${escapeHtml(i.name)}</strong><small>${escapeHtml(muDetail(i, muOwners(g).length < 2))}</small>${bank}</div>
        <div class="mu-last">${i.last_value == null ? '<small>No value yet</small>' : `${muMoney(i.last_value, i.currency)}<small>${price ? 'a share, ' : ''}${muDate(i.last_date)}</small>`}</div>
        <div class="mu-box">${box}</div>
        <div class="mu-date" id="${id}-date">${muDateHtml(g, i)}</div>
        <div class="mu-change" id="${id}-change">${muChangeHtml(g, i)}</div>
        <div class="mu-end" id="${id}-status">${muStatusHtml(g, i)}</div>
        <div class="${muMessageClass(g, i)}" id="${id}-message">${muMessageHtml(g, i)}</div>
    </div>`;
}

function muImportRowHtml(g, i) {
    const id = muId(i);
    return `<div class="mu-row mu-import-row" id="${id}">
        <div class="mu-name"><strong dir="auto">${escapeHtml(i.name)}</strong><small>${escapeHtml(muDetail(i))}</small></div>
        <div class="mu-last"><small>${i.last_imported ? `Last import ${muDate(i.last_imported)}` : 'Nothing imported yet'}</small></div>
        <div class="mu-end" id="${id}-status">${muStatusHtml(g, i)}</div>
    </div>`;
}

// The total to compare with the site. Last values stand in where nothing new
// was typed. Only dollars gives dollars; a mix is converted to shekels.
function muTotalHtml(g, items) {
    let shekels = 0, dollars = 0, missing = false, noRate = false;
    items.forEach(i => {
        const value = i.status === 'none' ? null : muParse(muValueText(i));
        const typed = value != null && !Number.isNaN(value);
        if (!typed && !i.status) missing = true;
        const worth = (typed ? muWorth(i, value, i.kind === 'stock' ? muParse(muQuantityText(i)) : null) : muLastWorth(i)) || 0;
        if (!muUsd(i)) { shekels += worth; return; }
        const rate = muRateAt(muDateOf(g, i)) || i.last_rate;
        dollars += worth;
        if (rate > 0) shekels += worth * rate; else noRate = true;
    });
    const inDollars = items.every(muUsd);
    const mixed = !inDollars && items.some(muUsd);
    const total = inDollars ? muMoney(dollars, 'USD') + (noRate ? '' : ` (${muMoney(shekels)})`)
        : noRate ? 'needs the dollar rate' : muMoney(shekels);
    return `<strong>Total ${total}</strong> <small>${missing ? 'Includes last values where nothing new was typed.'
        : `Compare it with the total on their site.${mixed ? ' It can differ a little if the site uses another dollar rate.' : ''}`}</small>`;
}

// Each person has their own login, so each gets their own total.
const muOwnerTotalHtml = (g, owner) => muTotalHtml(g, g.items.filter(i => i.owner === owner));

// Rows under a heading per owner, when the box has more than one.
function muRowsHtml(g) {
    const owners = muOwners(g);
    if (owners.length < 2) return g.items.map(i => muRowHtml(g, i)).join('');
    return owners.map((owner, n) => `
        <div class="mu-owner"><strong dir="auto">${escapeHtml(owner || 'No owner')}</strong><span id="muOwnerTotal${n}">${muOwnerTotalHtml(g, owner)}</span></div>
        ${g.items.filter(i => i.owner === owner).map(i => muRowHtml(g, i)).join('')}`).join('');
}

function muFootHtml(g) {
    const waiting = g.items.filter(i => muHasDraft(i)).length;
    return `${muOwners(g).length < 2 ? muTotalHtml(g, g.items) + '<br>' : ''}
        <small>${waiting ? `${waiting} typed value${waiting === 1 ? ' is' : 's are'} not saved.` : 'Values save by themselves when you leave the box.'}</small>`;
}

// One dollar rate per value date in the box; normally that is just one.
function muRatesHtml(g) {
    const dates = [...new Set(g.items.filter(i => muUsd(i) && i.status !== 'none').map(i => muDateOf(g, i)))].sort();
    return dates.map(date => {
        const online = muOnlineRate(date);
        const rate = muRateAt(date);
        const source = online.loading ? 'Looking it up…'
            : online.error ? `${escapeHtml(online.error)} You can type it.`
            : rate === online.rate ? `Bank of Israel, ${muDate(online.date)}`
            : `You typed this. Bank of Israel: ${online.rate}`;
        const text = muLocal.rates[date] !== undefined ? muLocal.rates[date] : rate || '';
        return `<label class="mu-rate"><strong>Dollar rate${dates.length > 1 ? ` on ${muDate(date)}` : ''}</strong>
            <input type="text" inputmode="decimal" autocomplete="off" data-mu-rate="${date}" value="${escapeHtml(String(text))}">
            <small>${source}</small></label>`;
    }).join('');
}

const muWhenHtml = g => `${muDate(muGroupDate(g))}, so they count for <strong>${muMonth(muGroupDate(g))}</strong> in Net Worth. Click a date in a row to change only that row.`;

function muGroupBodyHtml(g) {
    if (g.key === MU_CARDS_GROUP) {
        return g.items.map(i => muImportRowHtml(g, i)).join('')
            + `<div class="mu-foot"><small>Ticks itself off when you import a statement.</small>
               <button type="button" class="btn btn-primary" data-mu="open-cards">Open the card import</button></div>`;
    }
    if (g.key === MU_FILES_GROUP) {
        return g.items.map(i => muImportRowHtml(g, i)).join('')
            + `<div id="muImportSlot"></div>
               <div class="mu-foot"><small>Each account ticks itself off when its file is imported.</small>
               <button type="button" class="btn btn-ghost" data-mu="next" data-group="${escapeHtml(g.key)}">Next</button></div>`;
    }
    const choice = muGroupChoice(g).choice;
    const quick = (value, label) => `<button type="button" class="year-btn${choice === value ? ' active' : ''}" data-mu="group-date" data-choice="${value}" data-group="${escapeHtml(g.key)}" aria-pressed="${choice === value}">${label}</button>`;
    return `<div class="mu-when">
            <strong>Values are from</strong>${quick('eom', 'End of last month')}${quick('today', 'Today')}
            <input type="date" data-mu-group-date="${escapeHtml(g.key)}" max="${muToday()}" value="${muGroupDate(g)}" aria-label="Value date for ${escapeHtml(g.name)}">
            <span id="muWhen">${muWhenHtml(g)}</span>
            <div id="muRates">${muRatesHtml(g)}</div>
        </div>
        <div class="mu-row mu-head"><span>Item</span><span>Last value</span><span>New value</span><span>Value date</span><span>Change</span><span></span></div>
        ${muRowsHtml(g)}
        <div class="mu-foot"><div id="muFoot">${muFootHtml(g)}</div>
            <button type="button" class="btn btn-ghost" data-mu="next" data-group="${escapeHtml(g.key)}">Next</button></div>`;
}

function muCounts() {
    const count = test => muItems.filter(test).length;
    return {
        all: muItems.length, saved: count(i => i.status === 'saved' && muDone(i)),
        none: count(i => i.status === 'none'), waiting: count(muHasDraft), left: count(i => !muDone(i)),
    };
}

function muProgressHtml() {
    const c = muCounts();
    const done = c.all - c.left;
    return `<div class="mu-bar" role="img" aria-label="${done} of ${c.all} checked">
            <i class="mu-bar-saved" style="width:${c.saved / c.all * 100}%"></i><i class="mu-bar-none" style="width:${c.none / c.all * 100}%"></i></div>
        <strong>${c.left ? `${done} of ${c.all} checked` : 'Everything is checked'}</strong>
        <small>${c.saved} updated, ${c.none} with no newer value${c.waiting ? `, ${c.waiting} typed but not saved` : ''}.
        ${c.left ? 'You can leave at any time and continue later.' : 'This update is finished.'}</small>`;
}
const muFinishLabel = () => muCounts().left ? 'Finish with items left' : 'See summary';

function muPillHtml(g) {
    const done = g.items.filter(muDone).length;
    return done === g.items.length ? '<span class="mu-pill mu-pill-done">Done</span>' : `<span class="mu-pill">${done} of ${g.items.length}</span>`;
}

function muLeftHtml() {
    return '<ul>' + muGroups().map(g => [g, g.items.filter(i => !muDone(i))]).filter(([, left]) => left.length)
        .map(([g, left]) => `<li>${escapeHtml(g.name)}: ${left.map(i => `<span dir="auto">${escapeHtml(i.name)}</span>${i.owner ? ` (${escapeHtml(i.owner)})` : ''}`).join(', ')}</li>`).join('') + '</ul>';
}

function muListHtml() {
    const c = muCounts();
    const oldRound = !muOldRoundAccepted && c.left && muRound.started_at.slice(0, 7) !== muToday().slice(0, 7);
    return (oldRound ? `<div class="mu-panel mu-ask"><h4>This update was started on ${muDate(muRound.started_at)}</h4>
            <p>${c.left} item${c.left === 1 ? ' is' : 's are'} still not checked. Values you saved stay either way.</p>
            <button type="button" class="btn btn-primary" data-mu="continue-old">Continue it</button>
            <button type="button" class="btn btn-ghost" data-mu="start">Start a new update</button></div>` : '')
        + (muAskFinish ? `<div class="mu-panel mu-ask"><h4>${c.left} item${c.left === 1 ? ' is' : 's are'} not checked yet</h4>
            <p>They keep their last value and date. Nothing is filled in for you.${c.waiting ? ` ${c.waiting} typed value${c.waiting === 1 ? '' : 's'} will not be saved.` : ''}</p>
            <button type="button" class="btn btn-primary" data-mu="cancel-finish">Go back</button>
            <button type="button" class="btn btn-ghost" data-mu="finish-anyway">Finish anyway</button></div>` : '')
        + muGroups().map(g => {
            const open = g.key === muOpenGroup;
            return `<div class="mu-group${open ? ' mu-open' : ''}" data-mu-group="${escapeHtml(g.key)}">
                <button type="button" class="mu-group-head" data-mu="toggle" data-group="${escapeHtml(g.key)}" aria-expanded="${open}">
                    <strong dir="auto">${escapeHtml(g.name)}</strong><span class="mu-pill-slot">${muPillHtml(g)}</span><span aria-hidden="true">${open ? '▴' : '▾'}</span></button>
                ${open ? `<div class="mu-group-body">${muGroupBodyHtml(g)}</div>` : ''}</div>`;
        }).join('');
}

function muSummaryHtml() {
    const c = muCounts();
    const compared = muItems.filter(i => muTyped(i) && i.status === 'saved' && i.last_value != null);
    const noRate = compared.filter(i => muUsd(i) && !(i.exchange_rate && i.last_rate));
    const change = compared.filter(i => !noRate.includes(i)).reduce((sum, i) => sum
        + muWorth(i, i.value, i.quantity) * (muUsd(i) ? i.exchange_rate : 1) - muLastWorth(i) * (muUsd(i) ? i.last_rate : 1), 0);
    return `<div class="mu-panel"><h4>Update finished</h4>
        <div class="mu-figures"><div><strong>${c.saved}</strong>updated</div><div><strong>${c.none}</strong>no newer value</div><div><strong>${c.left}</strong>not checked</div></div>
        <p>The values you typed changed by <strong dir="ltr">${change > 0 ? '+' : ''}${muMoney(change)}</strong> in total since last time.${noRate.length
            ? ` Left out, because a dollar rate is missing: ${noRate.map(i => escapeHtml(i.name)).join(', ')}.` : ''}</p>
        ${c.left ? `<p>Not checked, so they keep their last value and date:</p>${muLeftHtml()}` : ''}
        <button type="button" class="btn btn-ghost" data-mu="reopen">Go back to the list</button>
        <button type="button" class="btn btn-ghost" data-mu="start">Start a new update</button></div>`;
}

function muStartHtml() {
    if (!muItems.length) return '<p class="no-data">Add a fund, a stock or a bank account first. It will then appear here.</p>';
    return `<div class="mu-panel"><h4>${muRound ? `Your last update was ${muRound.finished_at ? `finished on ${muDate(muRound.finished_at)}` : `started on ${muDate(muRound.started_at)}`}` : 'Go through everything once a month'}</h4>
        <p>You get one box per site you log in to. Type what you see there, and each value saves by itself.</p>
        <button type="button" class="btn btn-primary" data-mu="start">Start the ${muMonth(muToday()).split(' ')[0]} update</button>
        ${muRound ? '<button type="button" class="btn btn-ghost" data-mu="reopen">Go back to the last one</button>' : ''}</div>`;
}

function renderMonthlyUpdate() {
    placeBankImportPanel(false);  // keep it out of the HTML that is about to be replaced
    const list = muView === 'list';
    document.getElementById('muActions').innerHTML = list
        ? `<button type="button" class="btn btn-ghost" data-mu="finish" id="muFinish">${muFinishLabel()}</button>` : '';
    document.getElementById('muProgress').innerHTML = muRound && muItems.length && muView !== 'start' ? muProgressHtml() : '';
    document.getElementById('muView').innerHTML = list ? muListHtml() : muView === 'summary' ? muSummaryHtml() : muStartHtml();
    const banks = new Set(muItems.filter(i => i.type !== 'cards').map(i => i.group.trim()).filter(Boolean));
    document.getElementById('muBankNames').innerHTML = [...banks].sort().map(b => `<option value="${escapeHtml(b)}"></option>`).join('');
    if (list) placeBankImportPanel(true);
}

// The bank import panel exists once and moves between the Bank Accounts tab
// and the "Bank files" box, so both show the same import in progress.
function placeBankImportPanel(here) {
    const slot = here && document.getElementById('muImportSlot');
    const target = slot || document.getElementById('bankImportHome');
    const panel = document.getElementById('bankImportPanel');
    if (panel.parentNode !== target) target.append(panel);
}

// Partial redraws. They never touch the box being typed in, and leave
// unchanged HTML alone so a click on a button next to it is not lost.
function muPut(id, html) {
    const el = document.getElementById(id);
    if (el && el.muHtml !== html) { el.muHtml = html; el.innerHTML = html; }
    return el;
}

function muPaint(i) {
    const g = muGroupOf(i);
    const id = muId(i);
    muPut(`${id}-status`, muStatusHtml(g, i));
    muPut(`${id}-change`, muChangeHtml(g, i));
    const message = muPut(`${id}-message`, muMessageHtml(g, i));
    if (message) message.className = muMessageClass(g, i);
    if (!document.querySelector(`#${id}-date input`)) muPut(`${id}-date`, muDateHtml(g, i));
    for (const [box, text] of [['value', muValueText(i)], ['quantity', muQuantityText(i)]]) {
        const input = document.getElementById(`${id}-${box}`);
        if (input && input !== document.activeElement && input.value !== text) input.value = text;
    }
    if (g.key === muOpenGroup && muTyped(i)) {
        muPut('muFoot', muFootHtml(g));
        if (!document.querySelector('#muRates input:focus')) muPut('muRates', muRatesHtml(g));
        muOwners(g).forEach((owner, n) => muPut(`muOwnerTotal${n}`, muOwnerTotalHtml(g, owner)));
    }
    const pill = [...document.querySelectorAll('.mu-group')].find(el => el.dataset.muGroup === g.key);
    if (pill) pill.querySelector('.mu-pill-slot').innerHTML = muPillHtml(g);
    if (muRound) muPut('muProgress', muProgressHtml());
    const finish = document.getElementById('muFinish');
    if (finish) finish.textContent = muFinishLabel();
}

function muPaintDate(g) {
    document.querySelectorAll('.mu-when .year-btn').forEach(b => {
        const on = b.dataset.choice === muGroupChoice(g).choice;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', on);
    });
    const input = document.querySelector('[data-mu-group-date]');
    if (input && input.value !== muGroupDate(g)) input.value = muGroupDate(g);
    muPut('muWhen', muWhenHtml(g));
    g.items.forEach(muPaint);
}

// A row that gains or loses its box is drawn again as a whole.
function muRedrawRow(i) {
    const el = document.getElementById(muId(i));
    if (el && muTyped(i)) el.outerHTML = muRowHtml(muGroupOf(i), i);
}

let muToastTimer;
function muToast(text) {
    const el = document.getElementById('muToast');
    el.textContent = text;
    clearTimeout(muToastTimer);
    muToastTimer = setTimeout(() => { el.textContent = ''; }, 4500);
}

// ── Moving around ─────────────────────────────────────────────────────

const muBoxes = () => [...document.querySelectorAll('#muView [data-mu-value]')];

function muFocusAfter(key) {
    const boxes = muBoxes();
    const order = muGroups().find(g => g.key === muOpenGroup).items.map(muKey);
    const next = boxes.find(b => order.indexOf(b.dataset.muValue) > order.indexOf(key)) || document.querySelector('#muView [data-mu="next"]');
    if (next) { next.focus(); if (next.select) next.select(); }
}

function muOpen(key) {
    muOpenGroup = key;
    renderMonthlyUpdate();
    const el = [...document.querySelectorAll('.mu-group')].find(e => e.dataset.muGroup === key);
    if (!el) return;
    el.scrollIntoView({ block: 'start' });
    (muBoxes().find(b => !b.value) || el.querySelector('.mu-group-head')).focus({ preventScroll: true });
}

async function muNextGroup(key) {
    await muQueue;
    const groups = muGroups();
    const at = groups.findIndex(g => g.key === key);
    const next = [...groups.slice(at + 1), ...groups.slice(0, at)].find(g => !g.items.every(muDone));
    if (next) return muOpen(next.key);
    if (groups[at].items.every(muDone)) { muOpenGroup = null; renderMonthlyUpdate(); window.scrollTo(0, 0); }
    else muToast('This is the last box with items left.');
}

const MU_ACTIONS = {
    async start() {
        try {
            const data = await muRequest('POST', '');
            muRound = null;  // load it as a new one
            await loadMonthlyUpdate(data);
            window.scrollTo(0, 0);
        } catch (err) { muToast(`Could not start: ${err.message}`); }
    },
    async reopen() {
        try {
            if (muRound.finished_at) muRound = (await muRequest('PATCH', `/${muRound.id}`, { finished: false })).round;
            muView = 'list';
            renderMonthlyUpdate();
        } catch (err) { muToast(`Could not reopen: ${err.message}`); }
    },
    async finish() {
        await muQueue;
        if (muCounts().left) { muAskFinish = true; renderMonthlyUpdate(); window.scrollTo(0, 0); } else MU_ACTIONS['finish-anyway']();
    },
    async 'finish-anyway'() {
        try {
            muRound = (await muRequest('PATCH', `/${muRound.id}`, { finished: true })).round;
            muLocal.drafts = {};
            muLocal.confirmed = {};
            muStore();
            muAskFinish = false;
            muView = 'summary';
            renderMonthlyUpdate();
        } catch (err) { muToast(`Could not finish: ${err.message}`); }
    },
    'cancel-finish'() { muAskFinish = false; renderMonthlyUpdate(); },
    'continue-old'() { muOldRoundAccepted = true; renderMonthlyUpdate(); },
    toggle(b) { muOpenGroup = muOpenGroup === b.dataset.group ? null : b.dataset.group; renderMonthlyUpdate(); },
    next(b) { muNextGroup(b.dataset.group); },
    async 'open-cards'() {
        await switchTab('dashboard');
        document.getElementById('tab-import').scrollIntoView({ block: 'start' });
    },
    'group-date'(b) { muSetGroupDate(muGroups().find(g => g.key === b.dataset.group), b.dataset.choice); },
    'edit-date'(b) {
        const i = muItem(b.dataset.item);
        const cell = document.getElementById(`${muId(i)}-date`);
        cell.muHtml = null;
        cell.innerHTML = muDateHtml(muGroupOf(i), i, true);
        cell.firstElementChild.focus();
    },
    confirm(b) {
        const i = muItem(b.dataset.item);
        muLocal.confirmed[muKey(i)] = muValueText(i);
        muCommit(i);
        muFocusAfter(muKey(i));
    },
    retry(b) { muCommit(muItem(b.dataset.item)); },
    'use-price'(b) {
        const i = muItem(b.dataset.item);
        const { price } = muOnlinePrice(i, muDateOf(muGroupOf(i), i));
        muLocal.drafts[muKey(i)] = { value: muNumber(price), quantity: muQuantityText(i) };
        muStore();
        muCommit(i);
        muFocusAfter(muKey(i));
    },
    'add-rate'(b) {
        const i = muItem(b.dataset.item);
        muSend(i, 'PUT', muBody(i, i.date, i.value, i.quantity));
    },
    undo(b) {
        const i = muItem(b.dataset.item);
        muUndo(i).then(() => { const box = document.getElementById(`${muId(i)}-value`); if (box) box.focus(); });
    },
    none(b) {
        const i = muItem(b.dataset.item);
        delete muLocal.drafts[muKey(i)];
        muStore();
        muSend(i, 'PUT', { no_newer_value: true }, () => muRedrawRow(i));
        if (muTyped(i)) muFocusAfter(muKey(i));
    },
};

const muTab = document.getElementById('tab-monthly');

muTab.addEventListener('click', e => {
    const b = e.target.closest('[data-mu]');
    if (b) MU_ACTIONS[b.dataset.mu](b);
});

muTab.addEventListener('input', e => {
    const key = muBoxKey(e.target);
    if (!key) return;
    const i = muItem(key);
    const draft = muLocal.drafts[key] || (muLocal.drafts[key] = { value: muValueText(i) });
    if (e.target.dataset.muValue) draft.value = e.target.value;
    else draft.quantity = e.target.value;
    muLeftovers.delete(key);
    delete muErrors[key];
    muStore();
    muPaint(i);
});

muTab.addEventListener('change', async e => {
    const t = e.target;
    const key = muBoxKey(t);
    if (key) {
        const i = muItem(key);
        const number = muParse(t.value);
        if (t.dataset.muValue && muDraft(i) && number != null && !Number.isNaN(number)) {
            muDraft(i).value = t.value = muNumber(number);
            muStore();
        }
        muCommit(i);
    } else if (t.dataset.muRate) {
        muSetRate(t.dataset.muRate, t.value);
    } else if (t.dataset.muGroupDate !== undefined) {
        // A year being typed passes through dates like 0002-11-30
        if (t.value > '2000') muSetGroupDate(muGroups().find(g => g.key === t.dataset.muGroupDate), 'date', t.value);
    } else if (t.dataset.muDate) {
        if (t.value > '2000') muSetRowDate(muItem(t.dataset.muDate), t.value);
    } else if (t.dataset.muBank && t.value.trim()) {
        const resp = await fetch(`/api/bank-accounts/${t.dataset.muBank}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ bank_name: t.value }),
        });
        if (!resp.ok) { muToast('Could not save the bank name.'); return; }
        muToast(`Moved to ${t.value.trim()}.`);
        loadMonthlyUpdate();
    }
});

muTab.addEventListener('focusout', e => {
    if (e.target.dataset && e.target.dataset.muRate) return void setTimeout(muPaintOpenGroup, 0);
    if (muAwaitingRate.has(muBoxKey(e.target))) setTimeout(muSaveAwaiting, 0);
    const key = e.target.dataset && e.target.dataset.muDate;
    if (!key) return;
    setTimeout(() => {
        const i = muItem(key);
        const cell = document.getElementById(`${muId(i)}-date`);
        if (cell && !cell.contains(document.activeElement)) muPut(cell.id, muDateHtml(muGroupOf(i), i));
    }, 0);
});

muTab.addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    const d = e.target.dataset;
    if (d.muQuantity) {
        e.preventDefault();
        document.getElementById(`mu-${d.muQuantity}-value`).focus();
    } else if (d.muValue) {
        e.preventDefault();
        muFocusAfter(d.muValue);  // leaving the box saves it
    } else if (d.muRate) {
        e.preventDefault();
        e.target.blur();
    } else if (d.muDate) {
        e.preventDefault();
        document.getElementById(`mu-${d.muDate}-value`).focus();
    }
});
