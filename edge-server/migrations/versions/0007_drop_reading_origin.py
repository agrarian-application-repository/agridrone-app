"""drop sensor_readings.origin: every stored reading is field data, wherever it came from

Revision ID: 0007_drop_reading_origin
Revises: 0006_drop_gender
"""
from alembic import op
import sqlalchemy as sa

revision = '0007_drop_reading_origin'
down_revision = '0006_drop_gender'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('sensor_readings') as batch_op:
        batch_op.drop_column('origin')


def downgrade():
    with op.batch_alter_table('sensor_readings') as batch_op:
        batch_op.add_column(sa.Column('origin', sa.String(length=10), nullable=True))
