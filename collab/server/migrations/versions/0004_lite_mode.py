"""lite mode: tasks made in the UI, invites without an email

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-30 12:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: str | Sequence[str] | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('details', sa.Text(), nullable=True))

    with op.batch_alter_table('invites', schema=None) as batch_op:
        batch_op.alter_column('email_hash', existing_type=sa.String(length=64), nullable=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM invites WHERE email_hash IS NULL")
    with op.batch_alter_table('invites', schema=None) as batch_op:
        batch_op.alter_column('email_hash', existing_type=sa.String(length=64), nullable=False)

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_column('details')
