"""JSON API used by the pages (/api/...); every route needs a logged-in user. The field API is in edge.py."""
from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from app.models import Mission

bp = Blueprint('api', __name__)


@bp.before_request
@login_required
def require_login():
    """Every browser API call needs a session (401 JSON otherwise, see the app factory)."""


def ok(code=200, **data):
    return jsonify(success=True, **data), code


def fail(error, code=400):
    return jsonify(success=False, error=error), code


def body(schema):
    """The JSON body validated against a pydantic model (ValidationError -> 400)."""
    return schema.model_validate(request.get_json(silent=True) or {})


def owned(model, item_id):
    return model.query.filter_by(id=item_id, user_id=current_user.id).first_or_404()


def cfg():
    return current_app.config


def flight_active():
    """M5 mutation lock: no edits to sensors, UAVs or missions while a mission is flying."""
    return Mission.query.filter_by(user_id=current_user.id, status='in_progress').first() is not None


def locked():
    return fail('Locked: a mission is in flight. Wait for it to finish or abort it first.', 409)


def limit(default, maximum):
    return max(1, min(request.args.get('limit', default, type=int), maximum))


from app.api import account, analytics, missions, sensors, system, uavs  # noqa: E402,F401  (registers the routes)
