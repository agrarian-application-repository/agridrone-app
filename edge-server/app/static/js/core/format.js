// Display helpers, mixed into the Alpine components (templates cannot reach globals in the CSP build).
const isSet = (v) => v !== null && v !== undefined && v !== '' && !Number.isNaN(v);
const dt = (iso) => (iso ? new Date(iso) : null);

export const format = {
    isSet,
    num(v, digits = 1, unit = '') { return isSet(v) ? `${Number(v).toFixed(digits)}${unit}` : '—'; },
    time(iso) { return iso ? dt(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'; },
    dateTime(iso) { return iso ? dt(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '—'; },
    ago(iso) {
        if (!iso) return 'never';
        const s = Math.round((Date.now() - dt(iso)) / 1000);
        if (s < 60) return `${Math.max(s, 0)} s ago`;
        if (s < 3600) return `${Math.round(s / 60)} min ago`;
        if (s < 86400) return `${Math.round(s / 3600)} h ago`;
        return `${Math.round(s / 86400)} d ago`;
    },
    // time from `iso` until `now` (ms), e.g. "12 s", "5 min", "3 h 20 min", "31 d 4 h"
    duration(iso, now = Date.now()) {
        if (!iso) return '—';
        const s = Math.max(0, Math.round((now - dt(iso)) / 1000));
        if (s < 60) return `${s} s`;
        if (s < 3600) return `${Math.floor(s / 60)} min`;
        if (s < 86400) return `${Math.floor(s / 3600)} h${s % 3600 >= 60 ? ` ${Math.floor((s % 3600) / 60)} min` : ''}`;
        return `${Math.floor(s / 86400)} d${s % 86400 >= 3600 ? ` ${Math.floor((s % 86400) / 3600)} h` : ''}`;
    },
    // a ground node's state: online while a drone collects from it, offline since a drone last left it
    sensorState(s, now = Date.now()) {
        if (!s.state_since) return 'never contacted';
        return `${s.is_online ? 'online' : 'offline'} for ${format.duration(s.state_since, now)}`;
    },
    coords(lat, lon) { return isSet(lat) && isSet(lon) ? `${Number(lat).toFixed(5)}, ${Number(lon).toFixed(5)}` : '—'; },
    label(s) { return String(s ?? '').replace(/_/g, ' '); },
    plural(n, word) { return `${n} ${word}${n === 1 ? '' : 's'}`; },
    missionBadge(status) {
        return { completed: 'badge-success', in_progress: 'badge-info', failed: 'badge-error', aborted: 'badge-warning' }[status] ?? 'badge-ghost';
    },
    sessionBadge(status) { return { ok: 'badge-success', partial: 'badge-warning' }[status] ?? 'badge-error'; },
    qualityBadge(q) { return { good: 'badge-success', suspect: 'badge-warning', invalid: 'badge-error' }[q] ?? 'badge-ghost'; },
    severityBadge(s) { return { critical: 'badge-error', warning: 'badge-warning', info: 'badge-info' }[s] ?? 'badge-ghost'; },
    levelIcon(level) {
        return { success: 'fa-circle-check text-success', warning: 'fa-triangle-exclamation text-warning', error: 'fa-circle-xmark text-error' }[level] ?? 'fa-circle-info text-info';
    },
    batteryClass(level) {
        if (!isSet(level)) return 'text-base-content/40';
        return level >= 50 ? 'text-success' : level >= 25 ? 'text-warning' : 'text-error';
    },
    batteryIcon(level) {
        if (!isSet(level)) return 'fa-battery-empty';
        return ['fa-battery-empty', 'fa-battery-quarter', 'fa-battery-half', 'fa-battery-three-quarters', 'fa-battery-full'][Math.min(4, Math.floor(level / 20))];
    },
};

export const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
