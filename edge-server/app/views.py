"""Pages and the login/sign-up/logout endpoints."""
from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from app import db, login_manager
from app.models import User
from app.schemas import Login, Signup

bp = Blueprint('views', __name__)
login_manager.login_view = 'views.login'


def to_login():
    return redirect(url_for('views.login'))


def fail(error, code=400):
    return jsonify(success=False, error=error), code


@bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('views.operations'))
    if request.method == 'GET':
        return render_template('auth/login.html')
    data = Login.model_validate(request.get_json(silent=True) or {})
    user = User.query.filter_by(email=data.email).first()
    if not user or not check_password_hash(user.password_hash, data.password):
        return fail('Invalid email or password', 401)
    login_user(user, remember=data.remember)
    return jsonify(success=True, redirect=url_for('views.operations'))


@bp.route('/signup', methods=['GET', 'POST'])
def signup():
    if not current_app.config['SIGNUP_ENABLED']:
        abort(404)
    if current_user.is_authenticated:
        return redirect(url_for('views.operations'))
    if request.method == 'GET':
        return render_template('auth/signup.html')
    data = Signup.model_validate(request.get_json(silent=True) or {})
    if User.query.filter_by(email=data.email).first():
        return fail('Email already registered')
    user = User(name=data.name, email=data.email, password_hash=generate_password_hash(data.password))
    db.session.add(user)
    db.session.commit()
    login_user(user)
    return jsonify(success=True, redirect=url_for('views.operations')), 201


@bp.get('/logout')
def logout():
    logout_user()
    return to_login()


@bp.get('/')
def index():
    return redirect(url_for('views.operations' if current_user.is_authenticated else 'views.login'))


@bp.get('/health')
def health():
    return jsonify(status='ok')


@bp.get('/operations')
@login_required
def operations():
    return render_template('pages/operations.html')


@bp.get('/analytics')
@login_required
def analytics():
    return render_template('pages/analytics.html')


@bp.get('/settings')
@login_required
def settings():
    return render_template('pages/settings.html')
