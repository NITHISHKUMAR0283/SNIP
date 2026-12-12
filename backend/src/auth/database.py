from sqlalchemy import String, ForeignKey, Integer, Boolean, DateTime, Text, UniqueConstraint, create_engine
from sqlalchemy.orm import Mapped, mapped_column, DeclarativeBase, relationship, sessionmaker
from sqlalchemy.sql import func
from datetime import datetime
from enum import Enum


SQLALCHEMY_DATABASE_URL = "postgresql://postgres:ASNRangusumathi%402006@localhost:5432/snip"

engine = create_engine(SQLALCHEMY_DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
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

    user_id:Mapped[int] = mapped_column(Integer,primary_key=True,index=True)
    user_name:Mapped[str] = mapped_column(String(50),nullable=False)
    email:Mapped[str] = mapped_column(String(150),nullable=False)
    tenant_id:Mapped[int] = mapped_column(ForeignKey("tenants.tenant_id"),nullable=False,index=True)
    role_id:Mapped[int] = mapped_column(ForeignKey("roles.role_id"),nullable=False)
    is_active:Mapped[bool] = mapped_column(Boolean,default=True)
    disabled_reason:Mapped[str] = mapped_column(Text,nullable=True)
    created_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    hashed_pass:Mapped[str] = mapped_column(String(255),nullable=False)
    must_change_password:Mapped[bool] = mapped_column(Boolean,nullable=False,default=False,server_default="false",)
    status:Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=UserStatus.INVITED.value,
    )

    tenant = relationship("Tenant",back_populates="users")
    role = relationship("Role",back_populates="users")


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
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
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
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordSetupLink(Base):
    __tablename__ = "password_setup_links"

    setup_link_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id:Mapped[int] = mapped_column(Integer,primary_key=True,index=True)
    tenant_name:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)
    email_domain:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)
    is_active:Mapped[bool] = mapped_column(Boolean,default=True)
    created_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())

    users = relationship("User",back_populates="tenant")


class Role(Base):
    __tablename__ = "roles"

    role_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    tenant_id:Mapped[int] = mapped_column(ForeignKey("tenants.tenant_id"),nullable=False)
    role_name:Mapped[str] = mapped_column(String(50),nullable=False)

    __table_args__ = ( UniqueConstraint("tenant_id","role_name"), )

    users = relationship("User",back_populates="role")
