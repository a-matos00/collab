from collections.abc import Sequence

from alembic import op

revision: str = '0007'
down_revision: str | Sequence[str] | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # a member's teams are looked up by user (team list, presence, live updates) and a conversation's tasks by
    # session (sync status, unsharing): without these, each lookup reads the whole table
    with op.batch_alter_table('team_members', schema=None) as batch_op:
        batch_op.create_index('ix_team_members_user_id', ['user_id'], unique=False)

    with op.batch_alter_table('task_agents', schema=None) as batch_op:
        batch_op.create_index('ix_task_agents_session_id', ['session_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('task_agents', schema=None) as batch_op:
        batch_op.drop_index('ix_task_agents_session_id')

    with op.batch_alter_table('team_members', schema=None) as batch_op:
        batch_op.drop_index('ix_team_members_user_id')
