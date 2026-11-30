"""Start-up provisioning: the first account, the UAV fleet and the field's sensors, all from .env.

Runs on every start (`flask --app run.py provision`, called by the container entrypoint) and is idempotent,
so a fresh database (for example the testbed data storage) is ready without any manual step.
"""
import json
import logging
from pathlib import Path

from werkzeug.security import generate_password_hash

from app import db
from app.models import UAV, Mission, Sensor, User, utcnow
from app.settings import ROOT

log = logging.getLogger('provision')


def uav_connection(cfg, sysid):
    """Drone N's MAVLink arrives from the middleware's MAVProxy on UDP MAVLINK_BASE_PORT+N."""
    return 'udpin:0.0.0.0:%d' % (cfg['MAVLINK_BASE_PORT'] + sysid)


def admin(cfg):
    user = User.query.filter_by(email=cfg['ADMIN_EMAIL']).first()
    if user is None:
        user = User(name=cfg['ADMIN_NAME'], email=cfg['ADMIN_EMAIL'],
                    password_hash=generate_password_hash(cfg['ADMIN_PASSWORD']))
        db.session.add(user)
        db.session.flush()
        log.info('created account %s', user.email)
    return user


def fleet(cfg, owner):
    for sysid in cfg['UAV_SYSIDS']:
        conn = uav_connection(cfg, sysid)
        uav = UAV.query.filter_by(mavlink_sysid=sysid).first()
        if uav is None:
            db.session.add(UAV(name='UAV %d' % sysid, model=cfg['UAV_MODEL'], mavlink_sysid=sysid,
                               connection_string=conn, user_id=owner.id))
            log.info('registered UAV %d on %s', sysid, conn)
        elif uav.connection_string != conn and uav.connection_string.startswith('udpin:'):
            uav.connection_string = conn   # follow the port convention when MAVLINK_BASE_PORT changes


def field(cfg, owner):
    """Sensors listed in FIELD_FILE (JSON {"nodes": [{"node_id", "lat", "lon", "name"?}]}), relative to edge-server/."""
    if not cfg['FIELD_FILE']:
        return
    nodes = json.loads((ROOT / Path(cfg['FIELD_FILE'])).read_text())['nodes']
    for i, node in enumerate(nodes, 1):
        if not Sensor.query.filter_by(user_id=owner.id, node_id=node['node_id']).first():
            db.session.add(Sensor(name=node.get('name') or 'Node %02d' % i, node_id=node['node_id'],
                                  sensor_type='bme280', latitude=node['lat'], longitude=node['lon'],
                                  field_zone=cfg['FIELD_ZONE'], user_id=owner.id))
            log.info('registered sensor %s', node['node_id'])


def interrupted_missions():
    """Missions still 'in_progress' were cut off by a restart; the fleet returns such drones to launch."""
    n = Mission.query.filter_by(status='in_progress').update(
        {'status': 'failed', 'end_time': utcnow(), 'failure_reason': 'web app restarted during the flight'})
    if n:
        log.warning('%d mission(s) were in flight during a restart: marked failed', n)


def run(cfg):
    interrupted_missions()
    owner = admin(cfg)
    fleet(cfg, owner)
    field(cfg, owner)
    db.session.commit()
