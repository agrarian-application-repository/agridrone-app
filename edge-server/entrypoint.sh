#!/bin/sh
# Container start: schema migration, provisioning (account, UAVs, sensors from .env), then the web server.
set -e
export FLASK_SKIP_DOTENV=1   # app/settings.py reads .env and secrets.env itself
flask --app run.py migrate-db
flask --app run.py provision
exec gunicorn -c gunicorn.conf.py run:app
