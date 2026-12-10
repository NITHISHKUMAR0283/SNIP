from sqlalchemy import String, ForeignKey, Integer, Boolean, DateTime, Text, UniqueConstraint , create_engine
from sqlalchemy.orm import Mapped, mapped_column, DeclarativeBase, relationship , sessionmaker
from sqlalchemy.sql import func
from datetime import datetime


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

    tenant = relationship("Tenant",back_populates="users")
    role = relationship("Role",back_populates="users")
    authentication = relationship("Authentication",back_populates="user",uselist=False)
    mfa = relationship("UserMFA",back_populates="user",uselist=False)
    refresh_tokens = relationship("RefreshToken",back_populates="user")


class Tenant(Base):
    __tablename__ = "tenants"

    tenant_id:Mapped[int] = mapped_column(Integer,primary_key=True,index=True)
    tenant_name:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)
    email_domain:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)
    is_active:Mapped[bool] = mapped_column(Boolean,default=True)
    created_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())

    users = relationship("User",back_populates="tenant")
    password_policy = relationship("PasswordPolicy",back_populates="tenant",uselist=False)


class Authentication(Base):
    __tablename__ = "authentication"

    auth_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    user_id:Mapped[int] = mapped_column(ForeignKey("users.user_id"),unique=True,nullable=False)
    username:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)
    hashed_pass:Mapped[str] = mapped_column(String(255),nullable=False)
    is_temporary_password:Mapped[bool] = mapped_column(Boolean,default=False)
    must_change_password:Mapped[bool] = mapped_column(Boolean,default=False)
    password_expires_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=True)
    password_changed_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=True)

    user = relationship("User",back_populates="authentication")


class Role(Base):
    __tablename__ = "roles"

    role_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    tenant_id:Mapped[int] = mapped_column(ForeignKey("tenants.tenant_id"),nullable=False)
    role_name:Mapped[str] = mapped_column(String(50),nullable=False)

    __table_args__ = ( UniqueConstraint("tenant_id","role_name"), )

    users = relationship("User",back_populates="role")
    role_permissions = relationship("RolePermission",back_populates="role")


class Permission(Base):
    __tablename__ = "permissions"

    permission_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    permission_name:Mapped[str] = mapped_column(String(100),unique=True,nullable=False)

    role_permissions = relationship("RolePermission",back_populates="permission")


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role_id:Mapped[int] = mapped_column(ForeignKey("roles.role_id"),primary_key=True)
    permission_id:Mapped[int] = mapped_column(ForeignKey("permissions.permission_id"),primary_key=True)

    role = relationship("Role",back_populates="role_permissions")
    permission = relationship("Permission",back_populates="role_permissions")


class UserMFA(Base):
    __tablename__ = "user_mfa"

    mfa_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    user_id:Mapped[int] = mapped_column(ForeignKey("users.user_id"),unique=True,nullable=False)
    mfa_type:Mapped[str] = mapped_column(String(50),nullable=False)
    secret_encrypted:Mapped[str] = mapped_column(String(255),nullable=False)
    is_enabled:Mapped[bool] = mapped_column(Boolean,default=False)
    verified_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=True)

    user = relationship("User",back_populates="mfa")


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    token_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    user_id:Mapped[int] = mapped_column(ForeignKey("users.user_id"),nullable=False)
    token_hash:Mapped[str] = mapped_column(String(255),nullable=False)
    created_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())
    expires_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False)
    revoked_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=True)

    user = relationship("User",back_populates="refresh_tokens")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    audit_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    tenant_id:Mapped[int] = mapped_column(ForeignKey("tenants.tenant_id"),nullable=False)
    actor_user_id:Mapped[int] = mapped_column(ForeignKey("users.user_id"),nullable=False)
    action:Mapped[str] = mapped_column(String(100),nullable=False)
    target_user_id:Mapped[int] = mapped_column(ForeignKey("users.user_id"),nullable=True)
    reason:Mapped[str] = mapped_column(Text,nullable=True)
    ip_address:Mapped[str] = mapped_column(String(50),nullable=True)
    created_at:Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now())

class PasswordPolicy(Base):
    __tablename__ = "password_policies"

    policy_id:Mapped[int] = mapped_column(Integer,primary_key=True)
    tenant_id:Mapped[int] = mapped_column(ForeignKey("tenants.tenant_id"),unique=True,nullable=False)
    temporary_password_expiry_hours:Mapped[int] = mapped_column(Integer,default=48)
    force_password_change:Mapped[bool] = mapped_column(Boolean,default=True)

    tenant = relationship("Tenant",back_populates="password_policy")