// Entry module of every page: registers the Alpine.js components (CSP build: no inline code) and starts Alpine.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';
import { registerStores } from './core/stores.js';
import { registerLayout } from './components/layout.js';
import { registerAccount } from './pages/account.js';
import { registerAnalytics } from './pages/analytics.js';
import { registerOperations } from './pages/operations.js';

registerStores();
registerLayout();
registerAccount();
registerOperations();
registerAnalytics();
window.Alpine = Alpine;
Alpine.start();
