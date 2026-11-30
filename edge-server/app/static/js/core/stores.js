// Shared UI state: toasts and the confirmation dialog.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';

export function registerStores() {
    Alpine.store('toasts', {
        items: [],
        seq: 0,
        push(kind, title, message) {
            const id = ++this.seq;
            this.items.push({ id, title, message, cls: { success: 'alert-success', error: 'alert-error', warning: 'alert-warning' }[kind] ?? 'alert-info' });
            setTimeout(() => this.dismiss(id), 5000);
        },
        dismiss(id) { this.items = this.items.filter((t) => t.id !== id); },
    });

    Alpine.store('confirm', {
        title: '', message: '', label: 'Confirm', danger: false, resolve: null,
        ask(title, message, label = 'Confirm', danger = false) {
            Object.assign(this, { title, message, label, danger });
            document.getElementById('confirm-dialog').showModal();
            return new Promise((resolve) => { this.resolve = resolve; });
        },
        answer(value) {
            document.getElementById('confirm-dialog').close();
            this.resolve?.(value);
            this.resolve = null;
        },
    });
}

export const toast = (kind, title, message) => Alpine.store('toasts').push(kind, title, message);
export const confirmAction = (...args) => Alpine.store('confirm').ask(...args);

// Toast for an API result: success message or the server's error text (e.g. the 409 mission lock).
export function notifyResult(res, okTitle, okMessage) {
    if (res?.success) toast('success', okTitle, okMessage ?? res.message ?? '');
    else toast('error', 'Failed', res?.error ?? 'Request failed');
    return !!res?.success;
}
