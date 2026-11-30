"""AgriDrone ground station (edge server): Flask app factory."""
import logging

from flask import Flask, jsonify, render_template, request
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFError, CSRFProtect
from pydantic import ValidationError
from sqlalchemy import MetaData
from werkzeug.exceptions import HTTPException

# named constraints keep Alembic migrations portable (SQLite batch mode, PostgreSQL)
db = SQLAlchemy(metadata=MetaData(naming_convention={
    'ix': 'ix_%(column_0_label)s', 'uq': 'uq_%(table_name)s_%(column_0_name)s',
    'ck': 'ck_%(table_name)s_%(constraint_name)s', 'fk': 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s',
    'pk': 'pk_%(table_name)s'}))
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()

# Everything the pages load comes from this server (the edge may have no internet); only map tiles are external.
# No inline scripts: page logic is in static ES modules and Alpine.js runs as its CSP build.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https://*.tile.openstreetmap.org; "
       "font-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; "
       "form-action 'self'; manifest-src 'self'")


def create_app(settings=None, overrides=None):
    from app.settings import Settings
    settings = settings or Settings()
    logging.basicConfig(level=settings.log_level, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    app = Flask(__name__)
    app.config.from_mapping(settings.flask_config())
    app.config.update(overrides or {})

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True)
    login_manager.init_app(app)
    csrf.init_app(app)

    from app import api, views
    from app.api.edge import edge_bp
    app.register_blueprint(views.bp)
    app.register_blueprint(api.bp, url_prefix='/api')
    app.register_blueprint(edge_bp, url_prefix='/api/v1/edge')

    @app.context_processor
    def page_context():
        return {'profile': settings.agd_profile}

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.path.startswith('/api/'):
            return jsonify(success=False, error='Authentication required'), 401
        return views.to_login()

    @app.after_request
    def security_headers(response):
        response.headers.update({
            'X-Frame-Options': 'SAMEORIGIN', 'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'strict-origin-when-cross-origin',
            'Permissions-Policy': 'camera=(), microphone=(), geolocation=(self), payment=()',
            'Content-Security-Policy': CSP})
        if settings.cookie_secure:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    @app.errorhandler(ValidationError)
    def invalid_body(e):
        err = e.errors()[0]
        field = '.'.join(str(x) for x in err['loc'])
        return jsonify(success=False, error='%s: %s' % (field, err['msg']) if field else err['msg']), 400

    @app.errorhandler(CSRFError)
    def csrf_error(e):
        return jsonify(success=False, error='Session expired: reload the page.'), 400

    @app.errorhandler(HTTPException)
    def http_error(e):
        if request.path.startswith('/api/') or request.is_json:
            return jsonify(success=False, error='Not found' if e.code == 404 else e.description), e.code
        return render_template('error.html', code=e.code, title=e.name), e.code

    @app.errorhandler(Exception)
    def server_error(e):
        app.logger.exception('unhandled error on %s', request.path)
        db.session.rollback()
        if request.path.startswith('/api/'):
            return jsonify(success=False, error='Internal server error'), 500
        return render_template('error.html', code=500, title='Something went wrong'), 500

    return app

