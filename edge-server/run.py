"""WSGI entry point (gunicorn run:app) and maintenance commands (flask --app run.py <command>)."""
import json

import click

from app import create_app, db

app = create_app()
BASELINE = '0001_baseline'


@app.cli.command('migrate-db')
def migrate_db():
    """Bring the schema up to date (Alembic); databases made by the old create_all() are adopted."""
    from flask_migrate import stamp, upgrade
    tables = db.inspect(db.engine).get_table_names()
    if 'users' in tables and 'alembic_version' not in tables:
        stamp(revision=BASELINE)
    upgrade()
    click.echo('Database schema is up to date (%s on %s).' % (db.engine.url.database, db.engine.url.host))


@app.cli.command('provision')
def provision():
    """Create the first account, the UAV fleet and the field's sensors from .env (idempotent)."""
    from app import provision as p
    p.run(app.config)
    click.echo('Provisioned %s, UAVs %s, field %s.' % (app.config['ADMIN_EMAIL'], app.config['UAV_SYSIDS'],
                                                       app.config['FIELD_FILE'] or '-'))


@app.cli.command('kpi')
@click.option('--days', default=30, show_default=True)
def kpi_report(days):
    """Print the operational KPIs as JSON (the evaluation report)."""
    from app import kpi
    click.echo(json.dumps(kpi.compute(app.config, None, days), indent=2, default=str))


@app.cli.command('reset-password')
@click.argument('email')
@click.password_option()
def reset_password(email, password):
    """Set a new password for an account (asked twice, never shown)."""
    from werkzeug.security import generate_password_hash
    from app.models import User
    from app.schemas import Password
    from pydantic import TypeAdapter, ValidationError
    try:
        TypeAdapter(Password).validate_python(password)
    except ValidationError as e:
        raise click.ClickException(e.errors()[0]['msg'])
    user = User.query.filter_by(email=email).first()
    if user is None:
        raise click.ClickException('no account with the email %s' % email)
    user.password_hash = generate_password_hash(password)
    db.session.commit()
    click.echo('Password changed for %s.' % email)
