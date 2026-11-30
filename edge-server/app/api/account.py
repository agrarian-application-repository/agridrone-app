"""Profile, password, theme and notifications of the logged-in user."""
from flask import request
from flask_login import current_user
from werkzeug.security import check_password_hash, generate_password_hash

from app import db
from app.api import body, bp, fail, limit, ok
from app.models import Notification, User
from app.schemas import PasswordChange, Profile, Theme


@bp.get('/settings/profile')
def get_profile():
    return ok(profile={'name': current_user.name, 'email': current_user.email, 'theme': current_user.theme})


@bp.put('/settings/profile')
def update_profile():
    data = body(Profile)
    if data.email and User.query.filter(User.email == data.email, User.id != current_user.id).first():
        return fail('Email already registered')
    if data.name:
        current_user.name = data.name
    if data.email:
        current_user.email = data.email
    db.session.commit()
    return ok(message='Profile updated')


@bp.post('/settings/password')
def change_password():
    data = body(PasswordChange)
    if not check_password_hash(current_user.password_hash, data.current_password):
        return fail('Current password incorrect')
    current_user.password_hash = generate_password_hash(data.new_password)
    db.session.commit()
    return ok(message='Password changed')


@bp.post('/settings/theme')
def update_theme():
    current_user.theme = body(Theme).theme
    db.session.commit()
    return ok(theme=current_user.theme)


def unread():
    return Notification.query.filter_by(user_id=current_user.id, is_read=False).count()


@bp.get('/notifications/')
def list_notifications():
    q = Notification.query.filter_by(user_id=current_user.id)
    if request.args.get('unread_only') in ('1', 'true'):
        q = q.filter_by(is_read=False)
    items = q.order_by(Notification.created_at.desc()).limit(limit(30, 100)).all()
    return ok(notifications=[n.to_dict() for n in items], unread_count=unread())


@bp.post('/notifications/<int:notification_id>/read')
def mark_read(notification_id):
    n = Notification.query.filter_by(id=notification_id, user_id=current_user.id).first_or_404()
    n.is_read = True
    db.session.commit()
    return ok(unread_count=unread())


@bp.post('/notifications/read-all')
def mark_all_read():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({'is_read': True})
    db.session.commit()
    return ok(unread_count=0)
