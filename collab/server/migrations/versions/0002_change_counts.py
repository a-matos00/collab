"""change counts

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-25 14:43:14.128153

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: str | Sequence[str] | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('chat_entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('rev', sa.BigInteger(), server_default='0', nullable=False))
        batch_op.create_index('ix_chat_entries_task_rev', ['task_id', 'rev'], unique=False)

    with op.batch_alter_table('notifications', schema=None) as batch_op:
        batch_op.add_column(sa.Column('rev', sa.BigInteger(), server_default='0', nullable=False))
        batch_op.drop_index(batch_op.f('ix_notifications_user_team'))
        batch_op.create_index('ix_notifications_user_team_rev', ['user_id', 'team_id', 'rev'], unique=False)

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('rev', sa.BigInteger(), server_default='0', nullable=False))
        batch_op.drop_index(batch_op.f('ix_tasks_team_id'))
        batch_op.create_index('ix_tasks_team_rev', ['team_id', 'rev'], unique=False)

    with op.batch_alter_table('teams', schema=None) as batch_op:
        batch_op.add_column(sa.Column('rev', sa.BigInteger(), server_default='0', nullable=False))



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('teams', schema=None) as batch_op:
        batch_op.drop_column('rev')

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_index('ix_tasks_team_rev')
        batch_op.create_index(batch_op.f('ix_tasks_team_id'), ['team_id'], unique=False)
        batch_op.drop_column('rev')

    with op.batch_alter_table('notifications', schema=None) as batch_op:
        batch_op.drop_index('ix_notifications_user_team_rev')
        batch_op.create_index(batch_op.f('ix_notifications_user_team'), ['user_id', 'team_id'], unique=False)
        batch_op.drop_column('rev')

    with op.batch_alter_table('chat_entries', schema=None) as batch_op:
        batch_op.drop_index('ix_chat_entries_task_rev')
        batch_op.drop_column('rev')

