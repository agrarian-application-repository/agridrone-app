// Operations map (Leaflet): sensor nodes, live drones with heading and flight trail, mission routes, launch points.
import { esc, format } from '../core/format.js';

const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const TRAIL_POINTS = 600;   // per drone, ~10 min at 1 Hz
const DRONE_TONES = {   // marker ring, arrow
    flying: ['ring-accent', 'text-accent'],
    live: ['ring-primary', 'text-primary'],
    offline: ['ring-base-300', 'text-base-content/40'],
};
const ROUTE_STYLE = {   // planned routes dashed, flying routes solid
    in_progress: { dashArray: null, weight: 3 },
    scheduled: { dashArray: '6 8', weight: 2 },
};
const ROUTE_TONES = [   // one colour per drone: [line colour, waypoint marker classes]
    ['--color-accent', 'bg-accent text-accent-content'],
    ['--color-secondary', 'bg-secondary text-secondary-content'],
    ['--color-info', 'bg-info text-info-content'],
    ['--color-primary', 'bg-primary text-primary-content'],
    ['--color-error', 'bg-error text-error-content'],
];

function droneIcon() {
    return L.divIcon({
        className: '',
        iconSize: [34, 34],
        iconAnchor: [17, 17],
        html: `<div class="relative grid place-items-center size-[34px] rounded-full bg-base-100 shadow-lg ring-2" data-ring>
                 <i class="fa-solid fa-location-arrow text-[15px] transition-transform" data-arrow></i>
                 <span class="badge badge-xs badge-neutral absolute -top-2 -right-2 font-mono" data-label></span>
               </div>`,
    });
}

function waypointIcon(i, tone) {
    return L.divIcon({
        className: '',
        iconSize: [22, 22],
        iconAnchor: [11, 11],
        html: i === 0
            ? '<div class="grid place-items-center size-[22px] rounded-md bg-base-100 shadow ring-2 ring-accent text-accent text-[10px]"><i class="fa-solid fa-house"></i></div>'
            : `<div class="grid place-items-center size-[22px] rounded-full ${tone} text-[10px] font-bold shadow ring-2 ring-base-100">${i}</div>`,
    });
}

export class OpsMap {
    constructor(el, { onSelectUav }) {
        this.el = el;
        this.onSelectUav = onSelectUav;
        // colours follow the theme: redraw sensors and routes at the next poll
        window.addEventListener('theme-changed', () => { this.sensorsKey = null; this.routesKey = null; });
        this.map = L.map(el, { worldCopyJump: true }).setView([20, 0], 2);
        L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
            maxZoom: 19,
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
        }).addTo(this.map);
        this.sensorLayer = L.layerGroup().addTo(this.map);
        this.routeLayer = L.layerGroup().addTo(this.map);
        this.homeLayer = L.layerGroup().addTo(this.map);
        this.drones = new Map();   // uav id -> { marker, trail, points, armed }
        this.points = { sensors: [], drones: [] };
        this.fitted = false;
        new ResizeObserver(() => this.map.invalidateSize()).observe(el);
    }

    // -- sensors --------------------------------------------------------------
    setSensors(sensors) {
        const key = JSON.stringify(sensors);   // redraw only on a change (an open popup stays open between polls)
        if (key === this.sensorsKey) return;
        this.sensorsKey = key;
        this.sensorLayer.clearLayers();
        const online = color('--color-success');
        const offline = color('--color-base-content');
        this.points.sensors = [];
        for (const s of sensors) {
            if (!format.isSet(s.latitude) || !format.isSet(s.longitude)) continue;
            const ll = [s.latitude, s.longitude];
            this.points.sensors.push(ll);
            L.circleMarker(ll, {
                radius: 8, weight: 2, color: s.is_online ? online : offline,
                fillColor: s.is_online ? online : offline, fillOpacity: s.is_online ? 0.35 : 0.12, opacity: s.is_online ? 1 : 0.45,
            }).bindTooltip(esc(s.name), { direction: 'top', offset: [0, -8] })
              .bindPopup(`<div class="space-y-0.5 text-xs">
                    <div class="font-semibold text-sm">${esc(s.name)}</div>
                    <div class="font-mono opacity-70">${esc(s.node_id ?? 'no node ID')}</div>
                    <div>Battery: ${esc(format.isSet(s.battery_level) ? `${s.battery_level}%` : '—')}${s.battery_mv ? ` (${esc(s.battery_mv)} mV)` : ''}</div>
                    <div>RSSI: ${esc(format.num(s.last_rssi, 0, ' dBm'))}</div>
                    <div>Status: ${esc(format.sensorState(s))}</div>
                    <div>Last collected: ${esc(format.ago(s.last_seen_at))}</div></div>`)
              .addTo(this.sensorLayer);
        }
        this.autoFit();
    }

    // -- drones -----------------------------------------------------------------
    setDrones(uavs) {
        this.points.drones = [];
        this.homeLayer.clearLayers();
        const seen = new Set();
        for (const u of uavs) {
            if (format.isSet(u.home_lat) && format.isSet(u.home_lon)) {
                L.marker([u.home_lat, u.home_lon], { icon: waypointIcon(0), interactive: false, keyboard: false })
                    .addTo(this.homeLayer);
            }
            if (!format.isSet(u.latitude) || !format.isSet(u.longitude)) continue;
            seen.add(u.id);
            const ll = [u.latitude, u.longitude];
            this.points.drones.push(ll);
            let d = this.drones.get(u.id);
            if (!d) {
                const marker = L.marker(ll, { icon: droneIcon(), zIndexOffset: 1000 }).addTo(this.map)
                    .bindTooltip('', { direction: 'right', offset: [18, 0] });
                marker.on('click', () => this.onSelectUav?.(u.id));
                d = { marker, points: [], armed: false, trail: L.polyline([], { weight: 3, opacity: 0.85 }).addTo(this.map) };
                this.drones.set(u.id, d);
            }
            d.marker.setLatLng(ll);
            this.style(d, u);
            this.track(d, u, ll);
        }
        for (const [id, d] of this.drones) {
            if (!seen.has(id)) {
                d.marker.remove();
                d.trail.remove();
                this.drones.delete(id);
            }
        }
        this.autoFit();
    }

    style(d, u) {
        const el = d.marker.getElement();
        if (!el) return;
        const state = !u.is_connected ? 'offline' : u.live?.armed ? 'flying' : 'live';
        const ring = el.querySelector('[data-ring]');
        const arrow = el.querySelector('[data-arrow]');
        for (const [name, [ringCls, arrowCls]] of Object.entries(DRONE_TONES)) {
            ring.classList.toggle(ringCls, name === state);
            arrow.classList.toggle(arrowCls, name === state);
        }
        ring.classList.toggle('opacity-60', state === 'offline');
        arrow.style.transform = `rotate(${(Number(u.heading) || 0) - 45}deg)`;   // the glyph points north-east
        el.querySelector('[data-label]').textContent = u.mavlink_sysid ?? '?';
        d.marker.setTooltipContent(esc(u.name));
    }

    track(d, u, ll) {
        const armed = !!(u.is_connected && u.live?.armed);
        if (armed && !d.armed) d.points = [];   // a new flight starts a new trail
        d.armed = armed;
        if (armed) {
            const last = d.points[d.points.length - 1];
            if (!last || last[0] !== ll[0] || last[1] !== ll[1]) d.points.push(ll);
            if (d.points.length > TRAIL_POINTS) d.points.shift();
        }
        d.trail.setLatLngs(d.points);
        d.trail.setStyle({ color: color(armed ? '--color-accent' : '--color-base-content'), opacity: armed ? 0.85 : 0.35 });
    }

    // -- mission routes ------------------------------------------------------------
    setRoutes(missions) {
        const key = JSON.stringify(missions);
        if (key === this.routesKey) return;
        this.routesKey = key;
        this.routeLayer.clearLayers();
        for (const m of missions) {
            const style = ROUTE_STYLE[m.status];
            const route = (m.route ?? []).filter((p) => format.isSet(p.latitude) && format.isSet(p.longitude));
            if (!style || route.length < 2) continue;
            const pts = route.map((p) => [p.latitude, p.longitude]);
            const [line, tone] = ROUTE_TONES[(m.uav_id ?? 0) % ROUTE_TONES.length];
            L.polyline([...pts, pts[0]], { color: color(line), weight: style.weight, dashArray: style.dashArray, opacity: 0.9 })
                .bindTooltip(esc(m.name), { sticky: true }).addTo(this.routeLayer);
            route.forEach((p, i) => {
                if (i === 0) return;
                L.marker([p.latitude, p.longitude], { icon: waypointIcon(i, tone), keyboard: false })
                    .bindTooltip(`${esc(p.name)}${p.node_id ? ` · <span class="font-mono">${esc(p.node_id)}</span>` : ''}`, { direction: 'top', offset: [0, -10] })
                    .addTo(this.routeLayer);
            });
        }
    }

    // -- view ------------------------------------------------------------------------
    bounds() {
        const pts = [...this.points.sensors, ...this.points.drones];
        return pts.length ? L.latLngBounds(pts) : null;
    }

    autoFit() {
        if (!this.fitted && this.bounds()) {
            this.fit();
            this.fitted = true;
        }
    }

    fit() {
        const b = this.bounds();
        if (b) this.map.fitBounds(b, { padding: [48, 48], maxZoom: 17 });
    }

    focus(lat, lon, zoom = 17) {
        if (format.isSet(lat) && format.isSet(lon)) this.map.flyTo([lat, lon], Math.max(this.map.getZoom(), zoom));
    }
}
