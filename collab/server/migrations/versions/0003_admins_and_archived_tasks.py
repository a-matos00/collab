from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0003'
down_revision: str | Sequence[str] | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('archived_at', sa.Float(precision=53), nullable=True))

    with op.batch_alter_table('team_members', schema=None) as batch_op:
        batch_op.add_column(sa.Column('admin', sa.Boolean(), server_default=sa.false(), nullable=False))

    op.execute("UPDATE team_members SET admin = TRUE WHERE member AND user_id = "
               "(SELECT created_by FROM teams WHERE teams.id = team_members.team_id)")
    op.execute("UPDATE team_members SET admin = TRUE WHERE member "
               "AND NOT EXISTS (SELECT 1 FROM team_members a WHERE a.team_id = team_members.team_id AND a.admin) "
               "AND joined_at = (SELECT MIN(b.joined_at) FROM team_members b "
               "WHERE b.team_id = team_members.team_id AND b.member)")


def downgrade() -> None:
    with op.batch_alter_table('team_members', schema=None) as batch_op:
        batch_op.drop_column('admin')

    with op.batch_alter_table('tasks', schema=None) as batch_op:
        batch_op.drop_column('archived_at')
