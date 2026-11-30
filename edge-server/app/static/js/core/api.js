// JSON API client for the pages. Every call resolves to the server's JSON body ({success, ...}); network
// failures and non-JSON error pages resolve to {success: false, error} instead of throwing.
const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content ?? '';

async function request(method, url, body) {
    const headers = { 'X-CSRFToken': csrf() };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let res;
    try {
        res = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
    } catch (e) {
        return { success: false, error: `Network error: ${e.message}` };
    }
    const data = await res.json().catch(() => null);
    if (res.status === 401 && (!data || data.error === 'Authentication required')) {
        window.location.href = '/login';   // session expired
    }
    return data ?? { success: false, error: `Server returned HTTP ${res.status}` };
}

export const api = {
    get: (url) => request('GET', url),
    post: (url, body = {}) => request('POST', url, body),
    put: (url, body = {}) => request('PUT', url, body),
    del: (url) => request('DELETE', url),
};

// Run fn now and every `ms` while the tab is visible; returns a stop function.
export function every(ms, fn) {
    fn();
    const id = setInterval(() => { if (document.visibilityState === 'visible') fn(); }, ms);
    return () => clearInterval(id);
}
