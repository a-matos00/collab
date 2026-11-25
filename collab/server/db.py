"""The server's database: its tables, the engine, transactions and schema migrations.

COLLAB_DATABASE_URL (or `collab server --database`) chooses the database: a SQLite file by default
(sqlite+aiosqlite:///…, for development and small servers), or PostgreSQL (postgresql+asyncpg://…, with the
`claude-collab[postgres]` extra) for production, where several server processes can share it.

Every request that changes data does it in one transaction (`transaction()`). Changes to a team's data first lock the
team's row (`auth.team_access(..., lock=True)`), so concurrent requests of the same team are applied one after the
other. SQLite takes its write lock at the start of each transaction (BEGIN IMMEDIATE) and is in WAL mode, so readers
are not blocked by a writer.

Each team counts its changes (teams.rev). Tasks, chat entries and notifications keep the count of their last change
(rev), so a gateway that has a team's state up to some count asks only for what changed after it.

Values marked enc are encrypted by the members' gateways ("e1.<base64>", see e2e.py); inside the encryption each is
signed by the writing device, so the readable author columns are checked by the readers' gateways. Times are Unix
seconds.
"""

import contextlib
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

ID = sa.String(64)
TIME = sa.Float(53)

metadata = sa.MetaData()

# People who signed in with Atlassian. Names and emails are not kept: each member's gateway uploads its own, encrypted,
# to each of its teams (team_members.profile). email_hash: keyed hash of the email, to match invites.
users = sa.Table(
    "users", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("email_hash", sa.String(64)),
    sa.Column("created_at", TIME, nullable=False),
)

# Tasks and teammates' shared conversations a user has looked at: no longer marked new.
seen = sa.Table(
    "seen", metadata,
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("item", ID, primary_key=True),
)

# One laptop's keys for one user.
devices = sa.Table(
    "devices", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("enc_pk", sa.Text, nullable=False),
    sa.Column("sign_pk", sa.Text, nullable=False, index=True),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("revoked_at", TIME),
)

# Session tokens, by their SHA-256.
tokens = sa.Table(
    "tokens", metadata,
    sa.Column("hash", sa.String(64), primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("device_id", ID, sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("expires_at", TIME, nullable=False, index=True),
)

# name (enc); jira: enc {site, jql}, the team's Jira site and the tickets that become tasks (polled by the gateways);
# rev: the count of changes to the team's tasks, chat entries and notifications.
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

# Everyone who was ever a member (kept so members can check the team's history); member: whether they are one now
# (a member who left or deleted their account keeps their devices in the team until a teammate's gateway makes the
# new team key without them); admin: may delete the team, remove members and devices, and grant or revoke admin.
# profile: enc {name, email}, uploaded by the member's own gateway.
team_members = sa.Table(
    "team_members", metadata,
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("member", sa.Boolean, nullable=False),
    sa.Column("admin", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("joined_at", TIME, nullable=False),
    sa.Column("profile", sa.Text),
)

# The team's devices, kept after removal so members can check the team's history. stamp: keyed BLAKE2b with the team
# key of stamp_version; invite: {id, by, emailSeal, keyVersion, signature} the invite it joined with (None for the
# creator's device), signed by the inviting device; label (enc): the device's name; recovery: {version, box,
# signature} the device's own copy of the current key, sealed to itself and signed by itself.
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
)

# For key versions after 1: the signed package of the device that made the version (new roster, the key sealed to
# each device, the previous key locked with the new one).
team_keys = sa.Table(
    "team_keys", metadata,
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("by", ID, nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("signature", sa.Text, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
)

# Open invites. locked: the team key locked with the invite's secret, which only the inviter and the invitee know.
invites = sa.Table(
    "invites", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("email_hash", sa.String(64), nullable=False),
    sa.Column("email_seal", sa.Text, nullable=False),
    sa.Column("by", ID, nullable=False),
    sa.Column("locked", sa.Text, nullable=False),
    sa.Column("signature", sa.Text, nullable=False),
    sa.Column("key_version", sa.Integer, nullable=False),
    sa.Column("created_at", TIME, nullable=False),
    sa.Column("expires_at", TIME, nullable=False, index=True),
    sa.Column("fetched_by", ID),
)

# Claude Code conversations shared now or before; id is the Claude Code session id. name, folder: enc.
# context_*: the conversation's encrypted context (context_chunks) is at generation context_generation (NULL: none),
# up to transcript offset context_end; context_bytes: plaintext size; context_code: enc {commit, ref, remote}, the
# code snapshot pushed to the project's own git remote (never to this server).
sessions = sa.Table(
    "sessions", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False, index=True),
    sa.Column("owner", ID, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("folder", sa.Text),
    sa.Column("shared", sa.Boolean, nullable=False),
    sa.Column("paused", sa.Boolean, nullable=False),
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

# One chunk of a conversation's context: transcript offsets and the encrypted condensed records (enc).
context_chunks = sa.Table(
    "context_chunks", metadata,
    sa.Column("session_id", ID, sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("generation", sa.Integer, primary_key=True),
    sa.Column("n", sa.Integer, primary_key=True),
    sa.Column("start", sa.BigInteger, nullable=False),
    sa.Column("end", sa.BigInteger, nullable=False),
    sa.Column("data", sa.Text, nullable=False),
)

# One task per Jira ticket; the task id is made by the gateways from the ticket. jira: enc {key, url, summary,
# description, status, done, assignee, creator, files, comments, linked, updated}, uploaded by a member's gateway;
# jira_updated: the ticket's last update time in Jira (readable, so the newest of the gateways' uploads wins);
# archived_at: when the ticket was deleted in Jira or stopped matching the team's query (NULL: it matches).
tasks = sa.Table(
    "tasks", metadata,
    sa.Column("id", ID, primary_key=True),
    sa.Column("team_id", ID, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("created_by", ID, nullable=False),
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

# Agents (shared conversations) working on a task. proof: enc, signed by the owner's device: it was assigned to it.
task_agents = sa.Table(
    "task_agents", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("session_id", ID, primary_key=True),
    sa.Column("proof", sa.Text, nullable=False),
    sa.Column("added_at", TIME, nullable=False),
)

# A task's chat, in the order written (seq). ai: written by the user's agent or AI; ask: a question for the asker's own
# AI, answered by the asker's device (device), with status requested, done or failed; answers: the question an AI
# answer replies to. text, error: enc.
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

# How many of a task's chat entries each member has read.
chat_reads = sa.Table(
    "chat_reads", metadata,
    sa.Column("task_id", ID, sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    sa.Column("user_id", ID, primary_key=True),
    sa.Column("n", sa.Integer, nullable=False),
)

# Activity per user. actor: an account id, "ai:<account id>" or "jira"; notice: written and signed by the actor's
# gateway (enc {text, many}). Repeated activity merges into the latest unread one, counted.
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


engine: AsyncEngine | None = None  # set by connect()


def default_url(folder: Path) -> str:
    return f"sqlite+aiosqlite:///{folder / 'collab.db'}"


def connect(url: str) -> AsyncEngine:
    """Create the engine for url (SQLite or PostgreSQL) and make it the server's."""
    global engine
    backend = sa.engine.make_url(url).get_backend_name()
    if backend not in ("sqlite", "postgresql"):
        raise SystemExit("collab server: COLLAB_DATABASE_URL must be sqlite+aiosqlite:///FILE or "
                         "postgresql+asyncpg://USER:PASSWORD@HOST/DATABASE")
    if backend == "postgresql":
        try:
            import asyncpg  # noqa: F401
        except ImportError:
            raise SystemExit("collab server: PostgreSQL needs the postgres extra: "
                             "uv tool install 'claude-collab[postgres]'")
    engine = create_async_engine(url, pool_pre_ping=backend == "postgresql")
    if backend == "sqlite":
        @event.listens_for(engine.sync_engine, "connect")
        def on_connect(dbapi_connection, _record):
            dbapi_connection.isolation_level = None  # transactions are begun below, not by the driver
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        @event.listens_for(engine.sync_engine, "begin")
        def on_begin(connection):
            connection.exec_driver_sql("BEGIN IMMEDIATE")
    return engine


@contextlib.asynccontextmanager
async def transaction():
    """One transaction: committed when the block ends, rolled back when it raises."""
    async with engine.begin() as conn:
        yield conn


def describe() -> str:
    return engine.url.render_as_string(hide_password=True)


def insert_ignore(table: sa.Table, **values):
    """INSERT that does nothing when the row's primary key or a unique key exists."""
    dialect = postgresql if engine.dialect.name == "postgresql" else sqlite
    return dialect.insert(table).values(**values).on_conflict_do_nothing()


# ---------- migrations ----------


def alembic_config():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    return cfg


async def migrate() -> None:
    """Bring the database's schema to the newest version, then close the connections: the server opens its own in the
    loop it runs in."""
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
