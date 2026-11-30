"""live fleet: UAV last_seen_at; drop columns nothing writes

Revision ID: 0004_live_fleet
Revises: 0003_drop_unused
"""
from alembic import op
import sqlalchemy as sa

revision = '0004_live_fleet'
down_revision = '0003_drop_unused'
branch_labels = None
depends_on = None

DROPPED = {'users': [('role', sa.String(20))], 'uavs': [('last_maintenance', sa.DateTime())],
           'flight_logs': [('message_sent', sa.String(255))], 'missions': [('scheduled_time', sa.DateTime())],
           'sensors': [('installed_at', sa.DateTime())],
           'telemetry_records': [(c, sa.Float()) for c in ('climb_rate', 'pitch', 'roll', 'yaw')]}


def upgrade():
    with op.batch_alter_table('uavs') as batch_op:
        batch_op.add_column(sa.Column('last_seen_at', sa.DateTime(), nullable=True))
    for table, cols in DROPPED.items():
        with op.batch_alter_table(table) as batch_op:
            for name, _ in cols:
                batch_op.drop_column(name)


def downgrade():
    for table, cols in DROPPED.items():
        with op.batch_alter_table(table) as batch_op:
            for name, kind in cols:
                batch_op.add_column(sa.Column(name, kind, nullable=True))
    with op.batch_alter_table('uavs') as batch_op:
        batch_op.drop_column('last_seen_at')
