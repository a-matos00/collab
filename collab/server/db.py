import contextlib
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import sqlite
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

ID = sa.String(64)
TIME = sa.Float(53)

metadata = sa.MetaData()

users = sa.Table(
    "users", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("email_hash", sa.String(64)),
    sa.Column("created_at", TIME, nullable=False),
)

seen = sa.Table(
    "seen", metadata,
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("item", ID, primary_key=True),
)

devices = sa.Table(
    "devices", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("enc_pk", sa.Text, nullable=False),
    sa.Column("sign_pk", sa.Text, nullable=False, index=True),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("revoked_at", TIME),
)

tokens = sa.Table(
    "tokens", metadata,
    sa.Column("hash", sa.String(64), primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("device_id", ID, sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("expires_at", TIME, nullable=False, index=True),
)

teams = sa.Table(
    "teams", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("created_by", ID, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("key_version", sa.Integer, nullable=False),
    sa.Column("jira", sa.Text),
    sa.Column("rev", sa.BigInteger, nullable=False, server_default="0"),
)

team_members = sa.Table(
    "team_members", metadata,
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("member", sa.Boolean, nullable=False),
    sa.Column("admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("joined_at", TIME, nullable=False),
    sa.Column("profile", sa.Text),
    sa.Index("ix_team_members_user_id", "user_id"),
)

team_devices = sa.Table(
    "team_devices", metadata,
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("device_id", ID, sa.ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, nullable=False),
    sa.Column("enc_pk", sa.Text, nullable=False),
    sa.Column("sign_pk", sa.Text, nullable=False),
    sa.Column("stamp", sa.Text, nullable=False),
    sa.Column("stamp_version", sa.Integer, nullable=False),
    sa.Column("invite", sa.JSON),
    sa.Column("label", sa.Text),
    sa.Column("added_at", TIME, nullable=False),
    sa.Column("removed_at", TIME),
    sa.Column("recovery", sa.JSON),
    # each earlier time the device was in the team (it was removed or left, then joined again with a new invite):
    # [{stamp, stampVersion, invite, addedAt, removedAt}], kept so that laptops can check the team's whole history
    sa.Column("earlier", sa.JSON),
)

team_keys = sa.Table(
    "team_keys", metadata,
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("by", ID, nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("signature", sa.Text, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
)

invites = sa.Table(
    "invites", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("email_hash", sa.String(64)),
    sa.Column("email_seal", sa.Text, nullable=False),
    sa.Column("by", ID, nullable=False),
    sa.Column("locked", sa.Text, nullable=False),
    sa.Column("signature", sa.Text, nullable=False),
    sa.Column("key_version", sa.Integer, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("expires_at", TIME, nullable=False, index=True),
    sa.Column("fetched_by", ID),
)

sessions = sa.Table(
    "sessions", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("owner", ID, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("folder", sa.Text),
    sa.Column("shared", sa.Boolean, nullable=False),
    sa.Column("registered_at", TIME, nullable=False),
    sa.Column("revoked_at", TIME),
    sa.Column("context_generation", sa.Integer),
    sa.Column("context_format", sa.Integer),
    sa.Column("context_end", sa.BigInteger),
    sa.Column("context_chunks", sa.Integer),
    sa.Column("context_bytes", sa.BigInteger),
    sa.Column("context_code", sa.Text),
    sa.Column("context_updated_at", TIME),
)

context_chunks = sa.Table(
    "context_chunks", metadata,
    sa.Column("session_id", ID, sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("n", sa.Integer, primary_key=True),
    sa.Column("start", sa.BigInteger, nullable=False),
    sa.Column("end", sa.BigInteger, nullable=False),
    sa.Column("data", sa.Text, nullable=False),
)

tasks = sa.Table(
    "tasks", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("created_by", ID, nullable=False),
    sa.Column("details", sa.Text),
    sa.Column("jira", sa.Text),
    sa.Column("jira_updated", TIME, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("updated_at", TIME, nullable=False),
    sa.Column("archived_at", TIME),
    sa.Column("rev", sa.BigInteger, nullable=False, server_default="0"),
    sa.Index("ix_tasks_team_rev", "team_id", "rev"),
)

task_members = sa.Table(
    "task_members", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, primary_key=True),
    sa.Column("added_at", TIME, nullable=False),
)

task_agents = sa.Table(
    "task_agents", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("session_id", ID, primary_key=True),
    sa.Column("proof", sa.Text, nullable=False),
    sa.Column("added_at", TIME, nullable=False),
    sa.Index("ix_task_agents_session_id", "session_id"),
)

chat_entries = sa.Table(
    "chat_entries", metadata,
    sa.Column("seq", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
    sa.Column("id", ID, nullable=False),
    sa.Column("by", ID, nullable=False),
    sa.Column("ai", sa.Boolean, nullable=False),
    sa.Column("ask", sa.Boolean, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column("at", TIME, nullable=False),
    sa.Column("status", sa.String(16)),
    sa.Column("device_id", ID),
    sa.Column("error", sa.Text),
    sa.Column("answers", ID),
    sa.Column("rev", sa.BigInteger, nullable=False, server_default="0"),
    sa.UniqueConstraint("task_id", "id"),
    sa.Index("ix_chat_entries_task_rev", "task_id", "rev"),
)

task_docs = sa.Table(
    "task_docs", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("id", ID, primary_key=True),
    sa.Column("by", ID, nullable=False),
    sa.Column("meta", sa.Text, nullable=False),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("bytes", sa.Integer, nullable=False),
    sa.Column("added_at", TIME, nullable=False),
)

chat_reads = sa.Table(
    "chat_reads", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, primary_key=True),
    sa.Column("n", sa.Integer, nullable=False),
)

notifications = sa.Table(
    "notifications", metadata,
    sa.Column("seq", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
    sa.Column("id", ID, nullable=False, unique=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("user_id", ID, nullable=False),
    sa.Column("actor", sa.String(80), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("task_id", ID),
    sa.Column("count", sa.Integer, nullable=False),
    sa.Column("at", TIME, nullable=False),
    sa.Column("read", sa.Boolean, nullable=False),
    sa.Column("notice", sa.Text),
    sa.Column("rev", sa.BigInteger, nullable=False, server_default="0"),
    sa.Index("ix_notifications_user_team_rev", "user_id", "team_id", "rev"),
)


engine: AsyncEngine | None = None


def default_url(folder: Path) -> str:
    return f"sqlite+aiosqlite:///{folder / 'collab.db'}"


def connect(url: str) -> AsyncEngine:
    global engine
    if sa.engine.make_url(url).get_backend_name() != "sqlite":
        raise SystemExit("collab server: COLLAB_DATABASE_URL must be sqlite+aiosqlite:///FILE")
    engine = create_async_engine(url)

    @event.listens_for(engine.sync_engine, "connect")
    def on_connect(dbapi_connection, _record):
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def on_begin(connection):
        connection.exec_driver_sql("BEGIN" if connection.get_execution_options().get("read_only") else "BEGIN IMMEDIATE")
    return engine


@contextlib.asynccontextmanager
async def transaction():
    async with engine.begin() as conn:
        yield conn


@contextlib.asynccontextmanager
async def read():
    """A transaction that only reads: it sees one consistent snapshot without taking SQLite's write lock, so readers
    neither wait for writers nor for each other."""
    async with engine.connect() as conn:
        await conn.execution_options(read_only=True)
        async with conn.begin():
            yield conn


def describe() -> str:
    return engine.url.render_as_string(hide_password=True)


def insert_ignore(table: sa.Table, **values):
    return sqlite.insert(table).values(**values).on_conflict_do_nothing()


def alembic_config():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    return cfg


async def migrate() -> None:
    from alembic import command

    def upgrade(conn) -> None:
        cfg = alembic_config()
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")

    try:
        async with engine.begin() as conn:
            await conn.run_sync(upgrade)
    finally:
        await engine.dispose()


async def one(conn: AsyncConnection, query) -> dict | None:
    row = (await conn.execute(query)).mappings().first()
    return dict(row) if row else None


async def all_(conn: AsyncConnection, query) -> list[dict]:
    return [dict(r) for r in (await conn.execute(query)).mappings()]
