"""Operations overview (dashboard header) and the health of the whole chain (the header's status chips)."""
from datetime import timedelta

from flask_login import current_user

from app.api import bp, ok
from app.api.edge import system_status
from app.api.sensors import sensor_states
from app.fleet import fleet
from app.models import UAV, Alert, FlightLog, Mission, Notification, Sensor, utcnow


@bp.get('/overview')
def overview():
    uid = current_user.id
    sensors = Sensor.query.filter_by(user_id=uid).all()
    uavs = UAV.query.filter_by(user_id=uid).all()
    missions = Mission.query.filter_by(user_id=uid).all()
    flights = FlightLog.query.join(UAV).filter(UAV.user_id == uid).all()

    def count(status):
        return sum(m.status == status for m in missions)

    day_ago = utcnow() - timedelta(days=1)
    return ok(sensors={'total': len(sensors), 'online': sum(v['is_online'] for v in sensor_states(sensors).values()),
                       'collected_24h': sum(bool(s.last_seen_at and s.last_seen_at >= day_ago) for s in sensors)},
              uavs={'total': len(uavs), 'connected': sum(fleet.is_connected(u.id) for u in uavs)},
              missions={'active': count('in_progress'), 'scheduled': count('scheduled'), 'completed': count('completed'),
                        'failed': count('failed') + count('aborted'), 'total': len(missions)},
              flights={'count': len(flights), 'distance_km': round(sum(f.distance_km or 0 for f in flights), 2),
                       'hours': round(sum(f.duration_minutes or 0 for f in flights) / 60, 2)},
              alerts={'open': Alert.query.filter_by(user_id=uid, feedback=None).count()},
              notifications={'unread': Notification.query.filter_by(user_id=uid, is_read=False).count()})


@bp.get('/system')
def system():
    return ok(**system_status())
