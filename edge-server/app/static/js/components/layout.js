// Components of the page frame: notifications, theme switch, link status chips, the rating widget.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';
import { api, every } from '../core/api.js';
import { format } from '../core/format.js';
import { notifyResult, toast } from '../core/stores.js';

export const THEMES = { light: 'agd', dark: 'agd-dark' };

export function registerLayout() {
    Alpine.data('notifications', () => ({
        ...format,
        items: [],
        unread: 0,
        init() { every(30000, () => this.load()); },
        async load() {
            const res = await api.get('/api/notifications/?limit=12');
            if (res.success) Object.assign(this, { items: res.notifications, unread: res.unread_count });
        },
        get badge() { return this.unread > 99 ? '99+' : String(this.unread); },
        async read(n) {
            if (n.is_read) return;
            const res = await api.post(`/api/notifications/${n.id}/read`);
            if (res.success) { n.is_read = true; this.unread = res.unread_count; }
        },
        async readAll() {
            const res = await api.post('/api/notifications/read-all');
            if (res.success) { this.items.forEach((n) => { n.is_read = true; }); this.unread = 0; }
        },
    }));

    Alpine.data('themeSwitch', () => ({
        dark: document.documentElement.dataset.theme === THEMES.dark,
        async toggle() {
            this.dark = !this.dark;
            const theme = this.dark ? 'dark' : 'light';
            document.documentElement.dataset.theme = THEMES[theme];
            window.dispatchEvent(new CustomEvent('theme-changed'));
            await api.post('/api/settings/theme', { theme });
        },
    }));

    // Chips in the top bar: deployment profile and whether the middleware and the database are reachable.
    Alpine.data('linkStatus', () => ({
        profile: document.documentElement.dataset.profile,
        middleware: null, database: null,
        init() { every(15000, () => this.load()); },
        async load() {
            const res = await api.get('/api/system');
            if (!res.success) return;
            this.database = res.database.ok;
            const mw = res.components.filter((c) => c.component.startsWith('middleware:'));
            this.middleware = mw.some((c) => Date.now() - new Date(c.updated_at) < 60000);
        },
        get middlewareClass() { return this.middleware ? 'status-success' : this.middleware === false ? 'status-error' : 'status-neutral'; },
        get databaseClass() { return this.database ? 'status-success' : this.database === false ? 'status-error' : 'status-neutral'; },
        get isTestbed() { return this.profile === 'testbed'; },
    }));

    // "How clear is this data visualisation?" (visualisation-clarity KPI)
    Alpine.data('rating', () => ({
        page: '', value: 0, hover: 0, comment: '', sending: false,
        stars: [1, 2, 3, 4, 5],
        init() { this.page = this.$el.dataset.page; },
        starClass(i) { return i <= (this.hover || this.value) ? 'text-warning' : 'text-base-content/25'; },
        pick(i) { this.value = i; },
        over(i) { this.hover = i; },
        out() { this.hover = 0; },
        async send() {
            if (!this.value) { toast('warning', 'Rating', 'Pick 1 to 5 stars first'); return; }
            this.sending = true;
            const res = await api.post('/api/feedback', { rating: this.value, page: this.page, comment: this.comment });
            this.sending = false;
            if (notifyResult(res, 'Thank you', 'Your rating was recorded')) { this.value = 0; this.comment = ''; }
        },
    }));
}
