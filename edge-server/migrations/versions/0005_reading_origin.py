"""add sensor_readings.origin (dropped again by 0007_drop_reading_origin)

Revision ID: 0005_reading_origin
Revises: 0004_live_fleet
"""
from alembic import op
import sqlalchemy as sa

revision = '0005_reading_origin'
down_revision = '0004_live_fleet'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('sensor_readings') as batch_op:
        batch_op.add_column(sa.Column('origin', sa.String(length=10), nullable=True))


def downgrade():
    with op.batch_alter_table('sensor_readings') as batch_op:
        batch_op.drop_column('origin')
