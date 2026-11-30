// Analytics page: the sensor-data explorer (period / sensor / quality filters over every reading in the data storage:
// charts with one line per sensor, a summary per sensor, a paged readings table, alerts, CSV), the irrigation advisory,
// and flight telemetry for the connected drone or a recorded flight.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';
import { api } from '../core/api.js';
import { format } from '../core/format.js';
import { confirmAction, notifyResult, toast } from '../core/stores.js';

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const SENSOR_COLORS = ['#15803d', '#2563eb', '#d97706', '#7c3aed', '#0891b2', '#be185d', '#4d7c0f', '#64748b'];
const SENSOR_CHARTS = [
    { key: 'temp', field: 'temperature', unit: '°C', y: {} },
    { key: 'hum', field: 'humidity', unit: '%', y: { min: 0, max: 100 } },
    { key: 'pres', field: 'pressure', unit: 'hPa', y: {} },
];
const PERIOD_HOURS = { '24h': 24, '7d': 24 * 7, '30d': 24 * 30 };
const BUCKET_NAMES = { 1800: '30 min', 3600: 'hour', 10800: '3 hours', 21600: '6 hours', 43200: '12 hours', 86400: 'day' };

// calendar days in the browser's time zone ("YYYY-MM-DD", as <input type="date"> uses)
const pad = (n) => String(n).padStart(2, '0');
const dayString = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const dayStart = (s) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
const addDays = (s, n) => { const d = dayStart(s); return dayString(new Date(d.getFullYear(), d.getMonth(), d.getDate() + n)); };

function telemetryChart(canvas, colorVar, unit, y) {
    const c = css(colorVar);
    return new Chart(canvas, {
        type: 'line',
        data: { datasets: [{ data: [], borderColor: c, backgroundColor: c, borderWidth: 2, tension: 0.3, pointRadius: 0, pointHoverRadius: 5 }] },
        options: {
            responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'nearest', intersect: false },
            plugins: { legend: { display: false }, tooltip: { callbacks: { label: (ctx) => `${ctx.parsed.y} ${unit}` } } },
            scales: { x: { type: 'time', time: { tooltipFormat: 'PPpp' }, ticks: { maxTicksLimit: 6 } }, y },
        },
    });
}

function plotTelemetry(chart, points) {
    const ds = chart.data.datasets[0];
    ds.data = points;
    ds.pointRadius = points.length > 60 ? 0 : 2;
    chart.update();
}

// One dataset per sensor; a click on the chart opens the clicked day (onPick receives the time in ms).
function sensorChart(canvas, unit, y, onPick) {
    return new Chart(canvas, {
        type: 'line',
        data: { datasets: [] },
        options: {
            responsive: true, maintainAspectRatio: false, animation: false, normalized: true, spanGaps: false,
            interaction: { mode: 'nearest', axis: 'x', intersect: false },
            onClick: (event, elements, chart) => {   // inside the plot area only (the legend toggles sensors)
                const a = chart.chartArea;
                if (event.x < a.left || event.x > a.right || event.y < a.top || event.y > a.bottom) return;
                const x = chart.scales.x.getValueForPixel(event.x);
                if (Number.isFinite(x)) onPick(x);
            },
            plugins: {
                legend: { position: 'bottom', labels: { boxWidth: 10, boxHeight: 10 } },
                tooltip: {
                    callbacks: {
                        label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y} ${unit}${ctx.raw.n > 1 ? ` (mean of ${ctx.raw.n})` : ''}${ctx.raw.flagged ? ' · flagged by edge analytics' : ''}`,
                    },
                },
            },
            scales: { x: { type: 'time', time: { tooltipFormat: 'PPpp' }, ticks: { maxTicksLimit: 8 } }, y },
        },
    });
}

// Chart points of one field; a gap longer than two buckets (or 45 min of 15-min samples) breaks the line.
function sensorDatasets(series, field, bucket, colorOf) {
    const flag = css('--color-error');
    const gap = Math.max(2 * bucket, 2700) * 1000;
    return series.map((s) => {
        const color = colorOf(s.sensor_id);
        const data = [];
        let prev = null;
        for (const p of s.points) {
            const x = Date.parse(p.ts);
            if (prev !== null && x - prev > gap) data.push({ x: prev + 1, y: null });
            prev = x;
            if (p[field] !== null && p[field] !== undefined) data.push({ x, y: p[field], n: p.n, flagged: p.flagged.includes(field) });
        }
        const sparse = data.length <= 120;
        return {
            label: s.sensor, data, borderColor: color, backgroundColor: color, borderWidth: 1.5, tension: 0.2, pointHoverRadius: 4,
            pointRadius: data.map((d) => (d.flagged ? 3.5 : sparse ? 2 : 0)),
            pointBackgroundColor: data.map((d) => (d.flagged ? flag : color)),
            pointBorderColor: data.map((d) => (d.flagged ? flag : color)),
        };
    });
}

export function registerAnalytics() {
    Alpine.data('analytics', () => {
        const charts = {};   // Chart.js objects stay outside Alpine's reactive proxies
        let poll = null;
        let seq = 0;         // drops answers to an older selection that arrive after a newer one
        return {
            ...format,
            // sensor-data selection
            period: 'all', day: '', rangeFrom: '', rangeTo: '', flightId: '', sensorId: '', quality: 'valid',
            sensors: [], dataFirst: null, dataLast: null, dataTotal: 0, loading: false,
            info: { total: 0, bucket: 0, first: null, last: null }, summary: [], empty: {},
            rows: [], rowsTotal: 0, page: 1, pages: 1, perPage: 50, order: 'desc', flaggedOnly: false,
            alerts: [], alertsTotal: 0, alertsOpen: 0, reviewing: false, alertKind: '', alertKinds: [], openGroups: {}, latest: [], advisory: null, advisoryLoaded: false,
            // flight telemetry
            target: 'live', flights: [], liveUav: null, hasTelemetry: false,
            stats: { label: 'Active UAV', value: '—', distance: '—', time: '—' },

            async init() {
                Chart.defaults.font.family = 'Inter, ui-sans-serif, system-ui, sans-serif';
                this.themeCharts();
                charts.alt = telemetryChart(this.$refs.alt, '--color-primary', 'm', { beginAtZero: true, suggestedMax: 10 });
                charts.batt = telemetryChart(this.$refs.batt, '--color-secondary', '%', { min: 0, max: 100 });
                for (const c of SENSOR_CHARTS) charts[c.key] = sensorChart(this.$refs[c.key], c.unit, c.y, (ms) => this.openDay(ms));
                window.addEventListener('theme-changed', () => this.themeCharts(true));
                this.loadAdvisory();
                this.loadLatest();
                const [range, s, f, u] = await Promise.all([api.get('/api/analytics/data-range'), api.get('/api/sensors/'),
                    api.get('/api/analytics/flights?limit=200'), api.get('/api/uav/')]);
                this.dataFirst = range.first ?? null;
                this.dataLast = range.last ?? null;
                this.dataTotal = range.total ?? 0;
                this.sensors = (s.sensors ?? []).slice().sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
                this.flights = f.flights ?? [];
                this.flightId = this.flights.length ? String(this.flights[0].id) : '';
                const today = dayString(new Date());   // the date pickers start at today, whenever the page is opened
                this.day = today;
                this.rangeFrom = today;
                this.rangeTo = today;
                this.liveUav = (u.uavs ?? []).find((x) => x.is_connected) ?? null;
                this.target = this.liveUav || !this.flights.length ? 'live' : String(this.flights[0].id);
                await Promise.all([this.loadData(), this.loadTarget()]);
            },
            themeCharts(redraw) {
                Chart.defaults.color = css('--color-base-content');
                Chart.defaults.borderColor = css('--color-base-300');
                if (redraw) Object.values(charts).forEach((c) => c.update());
            },

            // ── selection ───────────────────────────────────────────────────────
            get minDate() { return this.dataFirst ? dayString(new Date(this.dataFirst)) : ''; },
            get maxDate() { return dayString(new Date(Math.max(Date.now(), this.dataLast ? Date.parse(this.dataLast) : 0))); },
            get canPrevDay() { return !this.minDate || this.day > this.minDate; },
            get canNextDay() { return this.day < this.maxDate; },
            // the selection as query parameters (times in UTC; day boundaries are the browser's local midnights)
            selection() {
                const p = new URLSearchParams();
                if (this.period === 'day' && this.day) {
                    p.set('from', dayStart(this.day).toISOString());
                    p.set('to', dayStart(addDays(this.day, 1)).toISOString());
                } else if (this.period === 'range' && this.rangeFrom && this.rangeTo) {
                    const [a, b] = this.rangeFrom <= this.rangeTo ? [this.rangeFrom, this.rangeTo] : [this.rangeTo, this.rangeFrom];
                    p.set('from', dayStart(a).toISOString());
                    p.set('to', dayStart(addDays(b, 1)).toISOString());
                } else if (PERIOD_HOURS[this.period]) {
                    p.set('from', new Date(Date.now() - PERIOD_HOURS[this.period] * 3600e3).toISOString());
                } else if (this.period === 'flight' && this.flightId) {
                    p.set('flight_log_id', this.flightId);
                }
                if (this.sensorId) p.set('sensor_id', this.sensorId);
                p.set('quality', this.quality);
                return p;
            },
            get exportUrl() { return `/api/analytics/export.csv?${this.selection()}`; },
            sensorKey(s) { return String(s.id); },
            flightKey(f) { return String(f.id); },
            flightLabel(f) { return `Flight #${f.id} · ${f.mission_name} (${this.dateTime(f.start_time)})`; },
            colorOf(sensorId) {
                const i = this.sensors.findIndex((s) => s.id === sensorId);
                return SENSOR_COLORS[(i < 0 ? sensorId : i) % SENSOR_COLORS.length];
            },
            swatch(sensorId) { return { backgroundColor: this.colorOf(sensorId) }; },

            periodChanged() {
                if (this.period === 'flight' && !this.flightId && this.flights.length) this.flightId = String(this.flights[0].id);
                this.loadData();
            },
            prevDay() { if (this.canPrevDay) { this.day = addDays(this.day, -1); this.loadData(); } },
            nextDay() { if (this.canNextDay) { this.day = addDays(this.day, 1); this.loadData(); } },
            openDay(ms) {   // a click on a sensor chart: show that whole day
                const day = dayString(new Date(ms));
                if (this.period === 'day' && this.day === day) return;
                this.period = 'day';
                this.day = day;
                this.loadData();
            },

            // ── loading ─────────────────────────────────────────────────────────
            async loadData() {
                const mine = ++seq;
                this.page = 1;
                if (this.period === 'flight' && !this.flightId) { this.clearData(); return; }   // no flight to show
                this.loading = true;
                try {
                    await Promise.all([this.loadSeries(mine), this.loadRows(mine), this.loadAlerts(mine)]);
                } finally {
                    if (mine === seq) this.loading = false;
                }
            },
            clearData() {
                this.info = { total: 0, bucket: 0, first: null, last: null };
                this.summary = [];
                this.rows = []; this.rowsTotal = 0; this.pages = 1;
                this.alerts = []; this.alertsTotal = 0; this.alertsOpen = 0; this.alertKinds = []; this.openGroups = {};
                for (const c of SENSOR_CHARTS) { charts[c.key].data.datasets = []; charts[c.key].update(); }
                this.empty = { temp: true, hum: true, pres: true };
                this.loading = false;
            },
            async loadSeries(mine) {
                const res = await api.get(`/api/analytics/sensor-data?${this.selection()}`);
                if (mine !== seq) return;
                const series = res.series ?? [];
                this.info = { total: res.total_readings ?? 0, bucket: res.bucket_s ?? 0, first: res.first ?? null, last: res.last ?? null };
                this.summary = res.summary ?? [];
                const empty = {};
                for (const c of SENSOR_CHARTS) {
                    const datasets = sensorDatasets(series, c.field, this.info.bucket, (id) => this.colorOf(id));
                    empty[c.key] = datasets.every((d) => d.data.every((p) => p.y === null));
                    charts[c.key].data.datasets = datasets;
                    charts[c.key].update();
                }
                this.empty = empty;
            },
            async loadRows(mine = seq) {
                const p = this.selection();
                p.set('page', this.page);
                p.set('per_page', this.perPage);
                p.set('order', this.order);
                if (this.flaggedOnly) p.set('flagged', '1');
                const res = await api.get(`/api/analytics/readings?${p}`);
                if (mine !== seq) return;
                this.rows = res.readings ?? [];
                this.rowsTotal = res.total ?? 0;
                this.pages = res.pages ?? 1;
                this.page = res.page ?? 1;
            },
            alertSelection() {   // the readings selection, for alerts (quality does not apply to them), and the condition
                const p = this.selection();
                p.delete('quality');
                if (this.alertKind) p.set('kind', this.alertKind);
                return p;
            },
            async loadAlerts(mine = seq) {
                const p = this.alertSelection();
                p.set('limit', 2000);
                const res = await api.get(`/api/alerts?${p}`);
                if (mine !== seq) return;
                this.alerts = res.alerts ?? [];
                this.alertsTotal = res.total ?? this.alerts.length;
                this.alertsOpen = res.open ?? this.alerts.filter((a) => !a.feedback).length;
                this.alertKinds = res.kinds ?? [];
                if (this.alertKind && !this.alertKinds.some((k) => k.kind === this.alertKind)) this.alertKind = '';
                this.openGroups = {};
            },
            setAlertKind(kind) { this.alertKind = kind; this.loadAlerts(); },

            // alerts grouped by (local) day and condition, newest first; a group opens to show its alerts
            get alertGroups() {
                const groups = new Map();
                const rank = { info: 0, warning: 1, critical: 2 };
                for (const a of this.alerts) {
                    const day = dayString(new Date(a.created_at));
                    const key = `${day}|${a.kind}`;
                    if (!groups.has(key)) groups.set(key, { key, kind: a.kind, title: a.title ?? a.kind, severity: a.severity,
                        dayLabel: this.date(a.created_at), alerts: [] });
                    const g = groups.get(key);
                    g.alerts.push(a);
                    if ((rank[a.severity] ?? 0) > (rank[g.severity] ?? 0)) g.severity = a.severity;
                }
                return [...groups.values()];
            },
            isOpenGroup(g) { return this.openGroups[g.key] ?? this.alerts.length <= 5; },
            toggleGroup(g) { this.openGroups = { ...this.openGroups, [g.key]: !this.isOpenGroup(g) }; },
            groupOpen(g) { return g.alerts.filter((a) => !a.feedback).length; },
            groupReviewed(g) { return g.alerts.length - this.groupOpen(g); },
            groupSummary(g) {
                const names = [...new Set(g.alerts.map((a) => a.sensor_name || 'Field'))];
                const open = this.groupOpen(g);
                return `${this.plural(g.alerts.length, 'alert')} · ${names.join(', ')}${open ? ` · ${open} awaiting review` : ' · reviewed'}`;
            },
            get kindsTotal() { return this.alertKinds.reduce((n, k) => n + k.count, 0); },
            get reviewedAlerts() { return this.alertsTotal - this.alertsOpen; },
            async loadLatest() {
                const res = await api.get('/api/analytics/latest');
                this.latest = res.latest_readings ?? [];
            },
            async loadAdvisory() {
                const res = await api.get('/api/analytics/advisory');
                this.advisory = res.irrigation ?? null;
                this.advisoryLoaded = true;
            },
            reloadRows() { this.page = 1; this.loadRows(); },
            firstPage() { this.page = 1; this.loadRows(); },
            prevPage() { if (this.page > 1) { this.page -= 1; this.loadRows(); } },
            nextPage() { if (this.page < this.pages) { this.page += 1; this.loadRows(); } },
            lastPage() { this.page = this.pages; this.loadRows(); },

            // ── labels ──────────────────────────────────────────────────────────
            count(n) { return Number(n ?? 0).toLocaleString(); },
            date(iso) { return iso ? new Date(iso).toLocaleDateString([], { dateStyle: 'medium' }) : '—'; },
            triple(s, digits, unit) { return s ? `${this.num(s.min, digits)} / ${this.num(s.avg, digits)} / ${this.num(s.max, digits, unit)}` : '—'; },
            get storageLabel() {
                if (!this.dataTotal) return 'No readings in the data storage yet';
                return `${this.count(this.dataTotal)} readings in the data storage, ${this.date(this.dataFirst)} – ${this.date(this.dataLast)}`;
            },
            get periodLabel() {
                if (!this.info.first) return '—';
                const a = this.date(this.info.first);
                const b = this.date(this.info.last);
                return a === b ? a : `${a} – ${b}`;
            },
            get bucketLabel() {
                if (!this.info.total) return 'nothing in this selection';
                return this.info.bucket ? `charts show the mean per ${BUCKET_NAMES[this.info.bucket] ?? `${this.info.bucket} s`}` : 'charts show every reading';
            },
            get flaggedLabel() {
                const n = this.summary.reduce((sum, s) => sum + s.flagged, 0);
                return `${this.count(n)} flagged readings`;
            },
            get rowsLabel() {
                if (!this.rowsTotal) return 'No readings';
                const first = (this.page - 1) * this.perPage + 1;
                return `${this.count(first)}–${this.count(Math.min(this.page * this.perPage, this.rowsTotal))} of ${this.count(this.rowsTotal)} readings`;
            },
            get openAlerts() { return this.alertsOpen; },
            get alertsLabel() {
                const shown = this.alerts.length < this.alertsTotal ? `newest ${this.alerts.length} of ` : '';
                return `${shown}${this.alertsTotal} alerts · ${this.openAlerts} awaiting review`;
            },
            get selectionLabel() {
                const sensor = this.sensors.find((s) => String(s.id) === this.sensorId);
                const kind = this.alertKinds.find((k) => k.kind === this.alertKind);
                return `${this.periodLabel === '—' ? 'this period' : this.periodLabel}, ${sensor ? sensor.name : 'all sensors'}, ${kind ? kind.title : 'all conditions'}`;
            },
            // review or un-review a set of alerts by id; `alerts` are updated in place
            async reviewIds(alerts, verdict) {
                const ids = alerts.map((a) => a.id);
                if (!ids.length) return;
                this.reviewing = true;
                try {
                    const res = verdict ? await api.post('/api/alerts/feedback', { feedback: verdict, ids })
                        : await api.post('/api/alerts/reopen', { ids });
                    if (!res.success) { notifyResult(res); return; }
                    for (const a of alerts) a.feedback = verdict;
                    this.alertsOpen += verdict ? -res.updated : res.updated;
                    toast('success', verdict ? 'Thank you' : 'Undone', this.reviewedText(res.updated, verdict));
                } finally {
                    this.reviewing = false;
                }
            },
            reviewedText(n, verdict) {   // "3 alerts confirmed", "1 alert marked as a false alarm", "1 alert awaits review again"
                const one = n === 1;
                const what = verdict === 'valid' ? 'confirmed' : verdict ? (one ? 'marked as a false alarm' : 'marked as false alarms')
                    : (one ? 'awaits review again' : 'await review again');
                return `${this.plural(n, 'alert')} ${what}`;
            },
            reviewGroup(g, verdict) { return this.reviewIds(g.alerts.filter((a) => !a.feedback), verdict); },
            reopenGroup(g) { return this.reviewIds(g.alerts.filter((a) => a.feedback), null); },
            reopen(a) { return this.reviewIds([a], null); },
            async reopenAll() {
                const n = this.reviewedAlerts;
                if (!await confirmAction(`Undo the review of ${this.plural(n, 'alert')}?`,
                    `Every reviewed alert of the selection (${this.selectionLabel}) awaits review again.`, 'Undo reviews', true)) return;
                this.reviewing = true;
                try {
                    const res = await api.post(`/api/alerts/reopen?${this.alertSelection()}`, {});
                    if (res.success) toast('success', 'Undone', this.reviewedText(res.updated, null));
                    else notifyResult(res);
                    await this.loadAlerts();
                } finally {
                    this.reviewing = false;
                }
            },
            async reviewAll(verdict) {
                const n = this.alertsOpen;
                const what = verdict === 'valid' ? 'Confirm' : 'Mark as false alarms';
                if (!await confirmAction(`${what}: ${this.count(n)} alert${n === 1 ? '' : 's'}?`,
                    `Every alert awaiting review in the selection (${this.selectionLabel}) is ${verdict === 'valid' ? 'confirmed' : 'marked as a false alarm'}. Alerts already reviewed keep their answer.`,
                    verdict === 'valid' ? 'Confirm all' : 'False alarm all', verdict !== 'valid')) return;
                this.reviewing = true;
                try {
                    const res = await api.post(`/api/alerts/feedback?${this.alertSelection()}`, { feedback: verdict });
                    if (res.success) toast('success', 'Thank you', this.reviewedText(res.updated, verdict));
                    else notifyResult(res);
                    await this.loadAlerts();
                } finally {
                    this.reviewing = false;
                }
            },
            flagList(r) { return String(r.flags ?? '').split(',').filter(Boolean); },
            async review(a, verdict) {
                const res = await api.post(`/api/alerts/${a.id}/feedback`, { feedback: verdict });
                if (notifyResult(res, 'Thank you', verdict === 'valid' ? 'Alert confirmed' : 'Marked as a false alarm')) {
                    if (!a.feedback) this.alertsOpen = Math.max(0, this.alertsOpen - 1);
                    a.feedback = verdict;
                }
            },

            // ── flight telemetry ────────────────────────────────────────────────
            async loadTarget() {
                clearInterval(poll);
                if (this.target === 'live') {
                    await this.loadLive();
                    if (this.liveUav) poll = setInterval(() => this.loadLive(), 3000);
                    return;
                }
                const fl = this.flights.find((f) => String(f.id) === this.target);
                if (!fl) return;
                Object.assign(this.stats, { label: 'Selected mission', value: fl.mission_name, distance: `${fl.distance_km ?? 0} km`,
                    time: `${this.num(fl.duration_minutes, 1)} min` });
                await this.loadTelemetry(`flight_log_id=${fl.id}`);
            },
            async loadLive() {
                if (this.liveUav) {
                    const u = await api.get(`/api/uav/${this.liveUav.id}`);
                    if (!u.success || !u.uav.is_connected) { this.liveUav = null; clearInterval(poll); }
                }
                Object.assign(this.stats, { label: 'Active UAV', value: this.liveUav?.name ?? 'None connected', distance: '—',
                    time: this.liveUav ? 'Live' : '—' });
                if (this.liveUav) await this.loadTelemetry(`uav_id=${this.liveUav.id}`);
                else this.clearTelemetry();
            },
            async loadTelemetry(query) {
                const res = await api.get(`/api/analytics/telemetry-series?${query}`);
                const series = res.series ?? [];
                this.hasTelemetry = series.length > 0;
                plotTelemetry(charts.alt, series.map((s) => ({ x: Date.parse(s.ts), y: s.altitude ?? 0 })));
                plotTelemetry(charts.batt, series.map((s) => ({ x: Date.parse(s.ts), y: s.battery_level ?? 0 })));
            },
            clearTelemetry() {
                this.hasTelemetry = false;
                plotTelemetry(charts.alt, []);
                plotTelemetry(charts.batt, []);
            },
        };
    });
}
