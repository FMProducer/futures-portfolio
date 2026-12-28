/** History page JS */
document.addEventListener('DOMContentLoaded', loadHistory);

async function loadHistory() {
    try {
        const resp = await fetch('/api/history');
        if (!resp.ok) throw new Error('History unavailable');
        const data = await resp.json();
        const tbody = document.querySelector('#history-table tbody');
        const status = document.getElementById('history-source-status');
        if (!tbody) return;
        if (status) status.textContent = data.history_source_status === 'available' ? '' :
            'UNKNOWN — история подтверждена не полностью. ' + (data.history_source_errors || []).join('; ');
        if (!data.history || data.history.length === 0) {
            tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-muted)">${data.history_source_status === 'available' ? 'Нет данных' : 'UNKNOWN'}</td></tr>`;
            return;
        }
        tbody.innerHTML = data.history.map(row => {
            const statusText = row.classification === 'closed' && row.reconciliation_verified === true ?
                'CLOSED · VERIFIED' : row.classification === 'active' ? 'ACTIVE' : 'UNKNOWN';
            const known = row.classification === 'active' || statusText === 'CLOSED · VERIFIED';
            const pnlClass = known && Number.isFinite(row.pnl) ? (row.pnl >= 0 ? 'pnl-positive' : 'pnl-negative') : '';
            const net = statusText === 'CLOSED · VERIFIED' && typeof row.net_exact === 'string' ?
                '$' + escapeHistory(row.net_exact) : moneyHistory(known ? row.pnl : null);
            return `<tr>
                <td><strong>${escapeHistory(row.ticker ?? '—')}</strong></td>
                <td>${escapeHistory(row.owner_id ?? '—')}</td>
                <td>${escapeHistory(row.date ?? '—')}</td>
                <td title="${escapeHistory(row.classification_reason ?? '')}">${statusText}<br>${escapeHistory(row.source_status ?? 'unknown')}</td>
                <td>${moneyHistory(known ? row.tpv : null)}</td>
                <td>${moneyHistory(known ? row.initial : null)}</td>
                <td class="${pnlClass}">${net}</td>
                <td class="${pnlClass}">${known && Number.isFinite(row.pnl_pct) ? escapeHistory((row.pnl_pct > 0 ? '+' : '') + row.pnl_pct + '%') : '—'}</td>
            </tr>`;
        }).join('');
    } catch (e) {
        const status = document.getElementById('history-source-status');
        if (status) status.textContent = 'UNKNOWN — история недоступна';
        console.error('History load error:', e);
    }
}

function moneyHistory(value) {
    return Number.isFinite(value) ? '$' + value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—';
}

function escapeHistory(value) {
    return String(value).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
}
