"""Request bodies of the browser API, validated by pydantic (errors become HTTP 400 with the field name)."""
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

EMAIL = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$'
NODE_ID = r'^[A-Za-z0-9_.-]{1,16}$'


def text(max_length, min_length=0):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length)]


Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=EMAIL)]
Password = Annotated[str, StringConstraints(min_length=6, max_length=128)]
NodeId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=NODE_ID)]
Latitude = Annotated[float, Field(ge=-90, le=90)]
Longitude = Annotated[float, Field(ge=-180, le=180)]


class Body(BaseModel):
    model_config = ConfigDict(extra='ignore')


class Login(Body):
    email: Email
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    remember: bool = False


class Signup(Body):
    name: text(100, 2)
    email: Email
    password: Password


class Profile(Body):
    name: Optional[text(100, 2)] = None
    email: Optional[Email] = None


class PasswordChange(Body):
    current_password: str
    new_password: Password


class Theme(Body):
    theme: Literal['light', 'dark']


class SensorUpdate(Body):
    name: Optional[text(100, 1)] = None
    sensor_type: Optional[text(50, 1)] = None
    field_zone: Optional[text(100)] = None
    latitude: Optional[Latitude] = None
    longitude: Optional[Longitude] = None
    node_id: Optional[NodeId] = None


class SensorCreate(SensorUpdate):
    name: text(100, 1)
    sensor_type: text(50, 1)
    latitude: Latitude
    longitude: Longitude


class UAVUpdate(Body):
    name: Optional[text(100, 1)] = None
    model: Optional[text(100)] = None
    mavlink_sysid: Optional[Annotated[int, Field(ge=1, le=250)]] = None
    home_lat: Optional[Latitude] = None
    home_lon: Optional[Longitude] = None


class UAVCreate(UAVUpdate):
    name: text(100, 1)
    mavlink_sysid: Annotated[int, Field(ge=1, le=250)]


class MissionUpdate(Body):
    name: Optional[text(100, 1)] = None
    uav_id: Optional[int] = None
    altitude: Optional[int] = None
    priority: Optional[Literal['low', 'medium', 'high']] = None
    notes: Optional[text(1000)] = None
    target_sensor_ids: Optional[Annotated[list[int], Field(min_length=1)]] = None
    status: Optional[Literal['scheduled']] = None   # "fly again" after a finished mission


class MissionCreate(MissionUpdate):
    name: text(100, 1)
    target_sensor_ids: Annotated[list[int], Field(min_length=1)]


class AlertFeedback(Body):
    feedback: Literal['valid', 'false_alarm']


class AlertsFeedback(AlertFeedback):
    """Review many alerts: those with these ids, or (no ids) every alert of the query string's selection."""
    ids: Optional[Annotated[list[int], Field(max_length=10000)]] = None


class AlertsReopen(Body):
    """Undo reviews: the alerts with these ids, or (no ids) every reviewed alert of the selection."""
    ids: Optional[Annotated[list[int], Field(max_length=10000)]] = None


class Rating(Body):
    rating: Annotated[int, Field(ge=1, le=5)]
    page: text(40) = ''
    comment: text(500) = ''


class UAVCommand(Body):
    command: Literal['land', 'rtl']
