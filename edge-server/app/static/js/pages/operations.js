// Operations page: live map, fleet panel, sensors / missions / drones tabs and their dialogs.
import Alpine from '/static/vendor/alpine/alpine-csp.esm.min.js';
import { api, every } from '../core/api.js';
import { format } from '../core/format.js';
import { confirmAction, notifyResult, toast } from '../core/stores.js';
import { OpsMap } from '../components/map.js';

const refresh = () => window.dispatchEvent(new CustomEvent('agd-refresh'));
// Each dialog component declares `dlg: null`: Alpine stores a field a nested component did not declare on the
// enclosing page component, where the dialogs would overwrite each other's handle.
const dialog = (el) => ({ open: () => el.showModal(), close: () => el.close() });

export function registerOperations() {
    Alpine.data('operations', () => {
      let map = null;   // Leaflet objects must stay outside Alpine's reactive proxies
      return {
        ...format,
        tab: 'sensors',
        overview: null,
        sensors: [],
        uavs: [],
        missions: [],
        selectedId: null,
        now: Date.now(),   // ticks every second: sensor state durations
        expanded: false,

        init() {
            map = new OpsMap(this.$refs.map, { onSelectUav: (id) => this.select(id) });
            // leaving the browser's full screen (Esc, back gesture) or pressing Esc in the overlay
            document.addEventListener('fullscreenchange', () => { if (!document.fullscreenElement && this.expanded) this.setExpanded(false); });
            document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && this.expanded) this.fullscreen(); });
            every(1000, () => this.loadUavs());
            every(3000, () => this.loadField());   // sensor states change when a drone starts or ends a collection
            setInterval(() => { this.now = Date.now(); }, 1000);
            window.addEventListener('agd-refresh', () => { this.loadField(); this.loadUavs(); });
        },

        async loadUavs() {
            const res = await api.get('/api/uav/');
            if (!res.success) return;
            this.uavs = res.uavs;
            map.setDrones(res.uavs);
        },
        async loadField() {
            const [overview, sensors, missions] = await Promise.all([
                api.get('/api/overview'), api.get('/api/sensors/'), api.get('/api/missions/')]);
            if (overview.success) this.overview = overview;
            if (sensors.success) { this.sensors = sensors.sensors; map.setSensors(sensors.sensors); }
            if (missions.success) { this.missions = missions.missions; map.setRoutes(missions.missions); }
        },

        // -- header stats --
        stat(path) {
            const [a, b] = path.split('.');
            return this.overview?.[a]?.[b] ?? '—';
        },

        // -- fleet panel --
        get selected() { return this.uavs.find((u) => u.id === this.selectedId) ?? this.uavs.find((u) => u.is_connected) ?? this.uavs[0] ?? null; },
        isSelected(u) { return this.selected?.id === u.id; },
        select(id) {
            this.selectedId = id;
            const u = this.uavs.find((x) => x.id === id);
            if (u) map.focus(u.latitude, u.longitude, 19);   // drones on the launch pad stand ~10 m apart
        },
        uavMission(u) { return this.missions.find((m) => m.uav_id === u.id && m.status === 'in_progress') ?? null; },
        linkText(u) {
            if (u.link === 'disconnected') return 'disconnected by the operator';
            if (!u.is_connected) return u.last_seen_at ? `offline · seen ${this.ago(u.last_seen_at)}` : 'waiting for MAVLink';
            return `link ${this.num(u.live?.heartbeat_age_s, 1, ' s')}`;
        },
        async command(u, cmd) {
            const label = cmd === 'rtl' ? 'Return to launch' : 'Land';
            if (!await confirmAction(`${label}: ${u.name}?`, cmd === 'rtl'
                ? 'The drone flies back to its launch point and lands. A mission in flight is ended.'
                : 'The drone lands where it is now. A mission in flight is ended.', label, true)) return;
            notifyResult(await api.post(`/api/uav/${u.id}/command`, { command: cmd }), `${label} sent`);
            refresh();
        },
        fit() { map.fit(); },
        // Full screen: the browser's full-screen mode where it exists for page elements (not on iPhones), and in every
        // case the card covers the viewport with the map filling everything below its header.
        fullscreen() {
            if (this.expanded) {
                if (document.fullscreenElement) document.exitFullscreen();
                this.setExpanded(false);
                return;
            }
            this.setExpanded(true);
            this.$refs.mapCard.requestFullscreen?.().catch(() => {});
        },
        setExpanded(on) {
            this.expanded = on;
            document.body.classList.toggle('overflow-hidden', on);
            this.$nextTick(() => map.map.invalidateSize());
        },

        // -- sensors --
        newSensor() { window.dispatchEvent(new CustomEvent('sensor-form', { detail: { center: map.map.getCenter() } })); },
        editSensor(s) { window.dispatchEvent(new CustomEvent('sensor-form', { detail: { sensor: s, center: map.map.getCenter() } })); },
        readings(s) { window.dispatchEvent(new CustomEvent('sensor-readings', { detail: s })); },
        locate(s) { map.focus(s.latitude, s.longitude); },
        async deleteSensor(s) {
            if (!await confirmAction(`Delete ${s.name}?`, 'Its readings and alerts are deleted too. This cannot be undone.', 'Delete', true)) return;
            notifyResult(await api.del(`/api/sensors/${s.id}`), 'Sensor deleted');
            refresh();
        },

        // -- missions --
        newMission() { window.dispatchEvent(new CustomEvent('mission-form', { detail: null })); },
        details(m) { window.dispatchEvent(new CustomEvent('mission-detail', { detail: m.id })); },
        uavName(id) { return this.uavs.find((u) => u.id === id)?.name ?? '—'; },
        isFinished(m) { return ['completed', 'failed', 'aborted'].includes(m.status); },
        async start(m) {
            if (!await confirmAction(`Start ${m.name}?`, `${this.uavName(m.uav_id)} runs its pre-flight checks, takes off and visits ${this.plural(m.sensors_targeted || this.targets(m), 'sensor')}.`, 'Start mission')) return;
            notifyResult(await api.post(`/api/missions/${m.id}/start`), 'Mission started');
            refresh();
        },
        async abort(m) {
            if (!await confirmAction(`Abort ${m.name}?`, 'The drone is switched to RTL and returns to its launch point.', 'Abort', true)) return;
            notifyResult(await api.post(`/api/missions/${m.id}/abort`), 'Mission aborted', 'The drone is returning to launch');
            refresh();
        },
        async again(m) {
            notifyResult(await api.put(`/api/missions/${m.id}`, { status: 'scheduled' }), 'Scheduled again', 'Press Start to fly it');
            refresh();
        },
        async deleteMission(m) {
            if (!await confirmAction(`Delete ${m.name}?`, 'The flight logs and collected data are kept.', 'Delete', true)) return;
            notifyResult(await api.del(`/api/missions/${m.id}`), 'Mission deleted');
            refresh();
        },
        targets(m) { return (m.target_sensor_ids ?? '').split(',').filter(Boolean).length; },

        // -- drones --
        newUav() { window.dispatchEvent(new CustomEvent('uav-form', { detail: null })); },
        editUav(u) { window.dispatchEvent(new CustomEvent('uav-form', { detail: u })); },
        linkBadge(u) { return { connected: 'badge-success', disconnected: 'badge-error' }[u.link] ?? 'badge-ghost'; },
        canDisconnect(u) { return !u.mission_active && !u.live?.armed; },
        disconnectTitle(u) { return this.canDisconnect(u) ? 'Close the MAVLink link to this drone' : 'Not while it is armed or flying a mission'; },
        async connectUav(u) {
            notifyResult(await api.post(`/api/uav/${u.id}/connect`), 'Connecting', `${u.name}: link opened, waiting for its MAVLink`);
            refresh();
        },
        async disconnectUav(u) {
            if (!await confirmAction(`Disconnect ${u.name}?`, 'The web app closes its MAVLink link: no telemetry, commands or missions until you connect it again (a restart of the web app connects it too).', 'Disconnect', true)) return;
            notifyResult(await api.post(`/api/uav/${u.id}/disconnect`), 'Drone disconnected');
            refresh();
        },
        async deleteUav(u) {
            if (!await confirmAction(`Delete ${u.name}?`, 'Its telemetry and flight logs are deleted too.', 'Delete', true)) return;
            notifyResult(await api.del(`/api/uav/${u.id}`), 'Drone deleted');
            refresh();
        },
      };
    });

    // Add / edit a ground sensor node.
    Alpine.data('sensorForm', () => ({
        id: null, center: null, saving: false, error: '', dlg: null,
        form: { name: '', node_id: '', sensor_type: 'bme280', latitude: null, longitude: null, field_zone: '' },
        types: [['bme280', 'BME280 (temperature, humidity, pressure)'], ['soil_moisture', 'Soil moisture'], ['other', 'Other']],
        init() {
            window.addEventListener('sensor-form', (e) => this.open(e.detail));
            this.dlg = dialog(this.$el);
        },
        get title() { return this.id ? 'Edit sensor' : 'Add sensor'; },
        open({ sensor, center }) {
            this.center = center;
            this.id = sensor?.id ?? null;
            this.form = {
                name: sensor?.name ?? '', node_id: sensor?.node_id ?? '', sensor_type: sensor?.sensor_type ?? 'bme280',
                latitude: sensor?.latitude ?? null, longitude: sensor?.longitude ?? null, field_zone: sensor?.field_zone ?? '',
            };
            this.error = '';
            this.dlg.open();
        },
        close() { this.dlg.close(); },
        useMapCenter() {
            this.form.latitude = Number(this.center.lat.toFixed(6));
            this.form.longitude = Number(this.center.lng.toFixed(6));
        },
        async save() {
            this.saving = true;
            const body = { ...this.form, node_id: this.form.node_id || null };
            const res = this.id ? await api.put(`/api/sensors/${this.id}`, body) : await api.post('/api/sensors/', body);
            this.saving = false;
            this.error = res.success ? '' : res.error;
            if (res.success) {
                this.dlg.close();
                toast('success', this.id ? 'Sensor updated' : 'Sensor added', this.form.name);
                refresh();
            }
        },
    }));

    // Register / edit a drone. Its MAVLink connection follows the port convention unless given.
    Alpine.data('uavForm', () => ({
        id: null, saving: false, error: '', dlg: null, form: { name: '', mavlink_sysid: null, model: '' },
        init() {
            window.addEventListener('uav-form', (e) => this.open(e.detail));
            this.dlg = dialog(this.$el);
        },
        get title() { return this.id ? 'Edit drone' : 'Register drone'; },
        open(u) {
            this.id = u?.id ?? null;
            this.form = { name: u?.name ?? '', mavlink_sysid: u?.mavlink_sysid ?? null, model: u?.model ?? '' };
            this.error = '';
            this.dlg.open();
        },
        close() { this.dlg.close(); },
        async save() {
            this.saving = true;
            const res = this.id ? await api.put(`/api/uav/${this.id}`, this.form) : await api.post('/api/uav/', this.form);
            this.saving = false;
            this.error = res.success ? '' : res.error;
            if (res.success) {
                this.dlg.close();
                toast('success', this.id ? 'Drone updated' : 'Drone registered', this.id ? '' : 'Its link opens as soon as its MAVLink arrives');
                refresh();
            }
        },
    }));

    // Mission wizard: details -> drone -> sensors -> review; also edits a scheduled mission.
    Alpine.data('missionForm', () => ({
        ...format,
        step: 1, steps: ['Details', 'Drone', 'Sensors', 'Review'],
        id: null, saving: false, error: '', dlg: null, uavs: [], sensors: [], alt: {},
        form: { name: '', altitude: 0, priority: 'medium', notes: '', uav_id: null, target_sensor_ids: [] },
        init() {
            const d = this.$el.dataset;   // altitude default and limits from .env
            this.alt = { value: Number(d.altitude), min: Number(d.min), max: Number(d.max) };
            window.addEventListener('mission-form', (e) => this.open(e.detail));
            this.dlg = dialog(this.$el);
        },
        async open(mission) {
            const [u, s] = await Promise.all([api.get('/api/uav/'), api.get('/api/sensors/')]);
            this.uavs = u.uavs ?? [];
            this.sensors = s.sensors ?? [];
            this.id = mission?.id ?? null;
            this.form = {
                name: mission?.name ?? '', altitude: mission?.altitude ?? this.alt.value,
                priority: mission?.priority ?? 'medium', notes: mission?.notes ?? '',
                uav_id: mission?.uav_id ?? this.uavs.find((x) => x.is_connected)?.id ?? null,
                target_sensor_ids: (mission?.target_sensor_ids ?? '').split(',').filter(Boolean).map(Number),
            };
            this.step = 1;
            this.error = '';
            this.dlg.open();
        },
        get title() { return this.id ? 'Edit mission' : 'New mission'; },
        get last() { return this.step === this.steps.length; },
        stepClass(i) { return i + 1 <= this.step ? 'step-primary' : ''; },
        get uavName() { return this.uavs.find((u) => u.id === this.form.uav_id)?.name ?? 'none'; },
        get allSelected() { return this.sensors.length > 0 && this.form.target_sensor_ids.length === this.sensors.length; },
        toggleAll() { this.form.target_sensor_ids = this.allSelected ? [] : this.sensors.filter((s) => s.node_id).map((s) => s.id); },
        problem() {
            if (this.step === 1 && !this.form.name.trim()) return 'Give the mission a name';
            if (this.step === 1 && !(this.form.altitude >= this.alt.min && this.form.altitude <= this.alt.max)) {
                return `Altitude must be ${this.alt.min}-${this.alt.max} m`;
            }
            if (this.step === 2 && !this.form.uav_id) return 'Choose the drone that flies it';
            if (this.step === 3 && !this.form.target_sensor_ids.length) return 'Select at least one sensor';
            return null;
        },
        back() { this.error = ''; if (this.step > 1) this.step -= 1; },
        async next() {
            this.error = this.problem() ?? '';
            if (this.error) return;
            if (!this.last) { this.step += 1; return; }
            this.saving = true;
            const res = this.id ? await api.put(`/api/missions/${this.id}`, this.form) : await api.post('/api/missions/', this.form);
            this.saving = false;
            if (!res.success) { this.error = res.error; return; }
            const est = res.estimate;
            toast('success', this.id ? 'Mission updated' : 'Mission created', est?.minutes
                ? `${res.mission.total_distance_km} km route, ~${est.minutes} min, needs ~${est.battery_needed_pct}% battery`
                : `${res.mission.total_distance_km} km route`);
            this.dlg.close();
            refresh();
        },
    }));

    // Mission details: outcome, one wake session per sensor visit, the planned route.
    Alpine.data('missionDetail', () => ({
        ...format,
        mission: null, sessions: [], route: [], dlg: null,
        init() {
            window.addEventListener('mission-detail', (e) => this.open(e.detail));
            this.dlg = dialog(this.$el);
        },
        async open(id) {
            const res = await api.get(`/api/missions/${id}`);
            if (!res.success) { toast('error', 'Failed', res.error); return; }
            Object.assign(this, { mission: res.mission, sessions: res.sessions, route: res.route });
            this.dlg.open();
        },
        get editable() { return this.mission && this.mission.status !== 'in_progress'; },
        edit() {
            this.dlg.close();
            window.dispatchEvent(new CustomEvent('mission-form', { detail: this.mission }));
        },
    }));

    // Last readings of one sensor.
    Alpine.data('sensorReadings', () => ({
        ...format,
        sensor: null, rows: [], dlg: null,
        init() {
            window.addEventListener('sensor-readings', (e) => this.open(e.detail));
            this.dlg = dialog(this.$el);
        },
        async open(sensor) {
            this.sensor = sensor;
            const res = await api.get(`/api/sensors/${sensor.id}/readings?limit=25`);
            this.rows = res.readings ?? [];
            this.dlg.open();
        },
    }));
}
