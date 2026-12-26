from contextlib import contextmanager
from sqlalchemy import (
    String,
    ForeignKey,
    Integer,
    Boolean,
    DateTime,
    Text,
    CheckConstraint,
    UniqueConstraint,
    Index,
    create_engine,
    text,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    DeclarativeBase,
    relationship,
    Session,
    sessionmaker,
)
from sqlalchemy.engine import make_url
from collections.abc import Generator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.sql import func
from datetime import datetime
from enum import Enum
import os

SQLALCHEMY_DATABASE_URL = os.environ.get("DATABASE_URL")
if not SQLALCHEMY_DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL must be configured in backend/.env or the environment"
    )

DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "10"))
DB_POOL_TIMEOUT_SECONDS = int(os.getenv("DB_POOL_TIMEOUT_SECONDS", "30"))
if DB_POOL_SIZE < 1 or DB_MAX_OVERFLOW < 0 or DB_POOL_TIMEOUT_SECONDS < 1:
    raise RuntimeError(
        "DB_POOL_SIZE and DB_POOL_TIMEOUT_SECONDS must be positive; "
        "DB_MAX_OVERFLOW cannot be negative"
    )

engine_options: dict[str, object] = {}
if make_url(SQLALCHEMY_DATABASE_URL).get_backend_name() == "postgresql":
    engine_options.update(
        {
            "connect_args": {
                "connect_timeout": 5,
                "application_name": "snip-backend",
            },
            "pool_size": DB_POOL_SIZE,
            "max_overflow": DB_MAX_OVERFLOW,
            "pool_timeout": DB_POOL_TIMEOUT_SECONDS,
        }
    )

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True,
    **engine_options,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    postgres = db.get_bind().dialect.name == "postgresql"
    role_set = False
    try:
        if postgres:
            db.execute(text("SET ROLE snip_app"))
            db.commit()
            role_set = True
        yield db
    finally:
        try:
            if postgres:
                db.rollback()
                if role_set:
                    db.execute(
                        text(
                            "SELECT set_config('snip.user_id', '', false), "
                            "set_config('snip.allow_public_link_lookup', '', false), "
                            "set_config('snip.allow_deleted_link_lookup', '', false)"
                        )
                    )
                    db.execute(text("RESET ROLE"))
                    db.commit()
        finally:
            db.close()


def get_redirect_db() -> Generator[Session | None, None, None]:
    db = SessionLocal()
    try:
        try:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET LOCAL ROLE snip_app"))
        except SQLAlchemyError:
            db.invalidate()
            yield None
            return
        yield db
    finally:
        db.close()


@contextmanager
def worker_session(
    actor_user_id: int | None = None,
) -> Generator[Session, None, None]:
    db = SessionLocal()
    postgres = db.get_bind().dialect.name == "postgresql"
    role_set = False
    try:
        if postgres:
            db.execute(text("SET ROLE snip_app"))
            db.commit()
            role_set = True
            if actor_user_id is not None:
                db.execute(
                    text("SELECT set_config('snip.user_id', :user_id, false)"),
                    {"user_id": str(actor_user_id)},
                )
                db.commit()
        yield db
    finally:
        try:
            if postgres:
                db.rollback()
                if role_set:
                    db.execute(
                        text(
                            "SELECT set_config('snip.user_id', '', false), "
                            "set_config('snip.allow_public_link_lookup', '', false), "
                            "set_config('snip.allow_deleted_link_lookup', '', false)"
                        )
                    )
                    db.execute(text("RESET ROLE"))
                    db.commit()
        finally:
            db.close()


class Base(DeclarativeBase):
    pass


class UserStatus(str, Enum):
    INVITED = "INVITED"
    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"
    REVOKED = "REVOKED"


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_name: Mapped[str] = mapped_column(String(50), nullable=False)
    email: Mapped[str] = mapped_column(String(150), nullable=False)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False, index=True
    )
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.role_id"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    disabled_reason: Mapped[str] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    hashed_pass: Mapped[str] = mapped_column(String(255), nullable=False)
    must_change_password: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    link_share_email_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=UserStatus.INVITED.value,
    )

    tenant = relationship("Tenant", back_populates="users")
    role = relationship("Role", back_populates="users")


class PasswordResetChallenge(Base):
    __tablename__ = "password_reset_challenges"

    challenge_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )


class PasswordResetLink(Base):
    __tablename__ = "password_reset_links"

    reset_link_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordSetupLink(Base):
    __tablename__ = "password_setup_links"

    setup_link_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    email_domain: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    users = relationship("User", back_populates="tenant")


class Role(Base):
    __tablename__ = "roles"

    role_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False
    )
    role_name: Mapped[str] = mapped_column(String(50), nullable=False)

    __table_args__ = (UniqueConstraint("tenant_id", "role_name"),)

    users = relationship("User", back_populates="role")


class Workspace(Base):
    __tablename__ = "workspaces"

    workspace_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.tenant_id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (UniqueConstraint("tenant_id", "name"),)


class WorkspaceMembership(Base):
    __tablename__ = "workspace_memberships"

    membership_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.workspace_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    added_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id"),
        CheckConstraint(
            "role IN ('coordinator', 'member', 'viewer')",
            name="ck_workspace_memberships_role",
        ),
    )


class Link(Base):
    __tablename__ = "links"
    __table_args__ = (
        UniqueConstraint(
            "created_by_user_id",
            "idempotency_key",
            name="uq_links_created_by_idempotency_key",
        ),
        CheckConstraint(
            "rate_limit_requests BETWEEN 1 AND 1000000",
            name="ck_links_rate_limit_requests",
        ),
        CheckConstraint(
            "rate_limit_window_seconds BETWEEN 1 AND 86400",
            name="ck_links_rate_limit_window_seconds",
        ),
        Index("ix_links_workspace_created", "workspace_id", "created_at"),
        Index(
            "ix_links_active_workspace_created",
            "workspace_id",
            "created_at",
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    link_id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.workspace_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    destination_url: Mapped[str] = mapped_column(Text, nullable=False)
    alias: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    rate_limit_requests: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300, server_default="300"
    )
    rate_limit_window_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default="60"
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    idempotency_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LinkExpirySchedule(Base):
    __tablename__ = "link_expiry_schedules"
    __table_args__ = (Index("ix_link_expiry_schedules_due", "scheduled_for"),)

    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.link_id", ondelete="CASCADE"), primary_key=True
    )
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LinkShare(Base):
    __tablename__ = "link_shares"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_link_shares_event_id"),
        UniqueConstraint("link_id", "viewer_user_id"),
    )

    share_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str | None] = mapped_column(String(36))
    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.link_id", ondelete="CASCADE"), nullable=False, index=True
    )
    viewer_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    shared_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

class LinkActivity(Base):
    __tablename__ = "link_activity"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_link_activity_event_id"),
    )

    activity_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.link_id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    event_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Click(Base):
    __tablename__ = "clicks"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_clicks_event_id"),
        Index("ix_clicks_link_clicked_at", "link_id", "clicked_at"),
        Index("ix_clicks_clicked_at_brin", "clicked_at", postgresql_using="brin"),
    )

    click_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.link_id", ondelete="CASCADE"), nullable=False, index=True
    )
    ip_address: Mapped[str] = mapped_column(String(45), nullable=False)
    user_agent: Mapped[str | None] = mapped_column(Text)
    clicked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'failed')",
            name="ck_reports_status",
        ),
        CheckConstraint("days IN (7, 30, 90)", name="ck_reports_days"),
        CheckConstraint("expiry_seconds > 0", name="ck_reports_expiry_positive"),
        Index("ix_reports_workspace_created", "workspace_id", "created_at"),
        Index(
            "ix_reports_expiring",
            "expires_at",
            postgresql_where=text("status = 'ready'"),
        ),
    )

    report_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.workspace_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    requested_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False, index=True
    )
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    expiry_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=604800)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="queued", server_default="queued"
    )
    content: Mapped[str | None] = mapped_column(Text)
    storage_object_name: Mapped[str | None] = mapped_column(String(512))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_notifications_event_id"),
        Index(
            "ix_notifications_unread_user_created",
            "user_id",
            "created_at",
            postgresql_where=text("read_at IS NULL"),
        ),
    )

    notification_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36), nullable=False)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    link_id: Mapped[int] = mapped_column(
        ForeignKey("links.link_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    message: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailJob(Base):
    __tablename__ = "email_jobs"
    __table_args__ = (
        UniqueConstraint("dedupe_key", name="uq_email_jobs_dedupe_key"),
        CheckConstraint(
            "status IN ('queued', 'sending', 'retrying', 'failed', 'sent')",
            name="ck_email_jobs_status",
        ),
        CheckConstraint("priority BETWEEN 0 AND 10", name="ck_email_jobs_priority"),
        CheckConstraint("attempt_count >= 0", name="ck_email_jobs_attempts_nonnegative"),
        CheckConstraint("retry_count >= 0", name="ck_email_jobs_retries_nonnegative"),
        Index(
            "ix_email_jobs_ready_queue",
            "priority",
            "created_at",
            postgresql_where=text("status IN ('queued', 'retrying')"),
        ),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(255))
    recipient: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="queued", server_default="queued"
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailLog(Base):
    __tablename__ = "email_log"
    __table_args__ = (
        UniqueConstraint(
            "job_id",
            "attempt_number",
            name="uq_email_log_job_attempt",
        ),
        CheckConstraint("attempt_number > 0", name="ck_email_log_attempt_positive"),
    )

    log_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[str] = mapped_column(
        ForeignKey("email_jobs.job_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    succeeded: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)

