"""drop users.gender: the testbed stores no personal attributes beyond an account's name and e-mail (GDPR)

Revision ID: 0006_drop_gender
Revises: 0005_reading_origin
"""
from alembic import op
import sqlalchemy as sa

revision = '0006_drop_gender'
down_revision = '0005_reading_origin'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users') as batch_op:
        batch_op.drop_column('gender')


def downgrade():
    with op.batch_alter_table('users') as batch_op:
        batch_op.add_column(sa.Column('gender', sa.String(length=20), nullable=True))
