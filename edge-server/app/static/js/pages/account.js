// Login, sign-up and settings forms.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';
import { api } from '../core/api.js';
import { notifyResult, toast } from '../core/stores.js';
import { THEMES } from '../components/layout.js';

export function registerAccount() {
    // Login and sign-up: JSON POST to the page's own URL, then follow the redirect it returns.
    Alpine.data('authForm', () => ({
        form: { name: '', email: '', password: '', remember: false },
        busy: false, error: '',
        async submit() {
            this.busy = true;
            this.error = '';
            const res = await api.post(window.location.pathname, this.form);
            this.busy = false;
            if (res.success) window.location.href = res.redirect;
            else this.error = res.error;
        },
    }));

    Alpine.data('settingsPage', () => ({
        profile: { name: '', email: '' },
        password: { current_password: '', new_password: '' },
        theme: document.documentElement.dataset.theme === THEMES.dark ? 'dark' : 'light',
        async init() {
            const res = await api.get('/api/settings/profile');
            if (res.success) this.profile = { name: res.profile.name, email: res.profile.email };
        },
        async saveProfile() { notifyResult(await api.put('/api/settings/profile', this.profile), 'Saved', 'Profile updated'); },
        async savePassword() {
            if (notifyResult(await api.post('/api/settings/password', this.password), 'Saved', 'Password changed')) {
                this.password = { current_password: '', new_password: '' };
            }
        },
        async setTheme(theme) {
            this.theme = theme;
            document.documentElement.dataset.theme = THEMES[theme];
            window.dispatchEvent(new CustomEvent('theme-changed'));
            const res = await api.post('/api/settings/theme', { theme });
            if (!res.success) toast('error', 'Failed', res.error);
        },
    }));
}
