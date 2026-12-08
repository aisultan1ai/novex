from __future__ import annotations

from datetime import datetime
from enum import Enum, StrEnum

from sqlalchemy import Boolean, DateTime, ForeignKey, String
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, TimestampMixin


def enum_values(enum_cls: type[Enum]) -> list[str]:
    return [item.value for item in enum_cls]


class RoleCode(StrEnum):
    CUSTOMER = "customer"
    ADMIN = "admin"
    OPERATOR = "operator"
    CARRIER = "carrier"


class CustomerType(StrEnum):
    INDIVIDUAL = "individual"
    COMPANY = "company"


class BillingMode(StrEnum):
    PREPAID = "prepaid"
    POSTPAID = "postpaid"


class Role(Base, TimestampMixin):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    code: Mapped[RoleCode] = mapped_column(
        SqlEnum(
            RoleCode,
            name="role_code_enum",
            values_callable=enum_values,
        ),
        unique=True,
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    users: Mapped[list[User]] = relationship(back_populates="role")


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(50), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # NULL until the user clicks the verification link sent to their inbox.
    # Grandfathered accounts (created before the feature shipped) are backfilled
    # with NOW() in migration 036 so they don't lose access.
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Timestamp of the last verification email — used to rate-limit resend.
    email_verify_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When the user accepted the personal-data processing consent at sign-up
    # (KZ «О персональных данных и их защите»). NULL for accounts created
    # before the consent checkbox existed.
    pd_consent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Язык интерфейса пользователя ("ru" | "kk"). Обновляется автоматически по
    # заголовку X-Locale (см. core.dependencies.get_current_user) и используется
    # для писем и уведомлений, которые отправляются вне HTTP-запроса.
    locale: Mapped[str] = mapped_column(
        String(2), nullable=False, default="ru", server_default="ru"
    )

    # Аккаунт удалён клиентом (DELETE /profile): личные данные обезличены,
    # вход закрыт. Заказы остаются — их требует бухгалтерия и закон.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False)

    role: Mapped[Role] = relationship(back_populates="users")
    customer_profile: Mapped[CustomerProfile | None] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )
    carrier_profile: Mapped[CarrierProfile | None] = relationship(
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )


class CustomerProfile(Base, TimestampMixin):
    __tablename__ = "customer_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
        index=True,
    )
    customer_type: Mapped[CustomerType] = mapped_column(
        SqlEnum(
            CustomerType,
            name="customer_type_enum",
            values_callable=enum_values,
        ),
        nullable=False,
        default=CustomerType.INDIVIDUAL,
    )
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # ИИН (physical) / БИН (company) — Kazakhstan tax id, 12 digits. Nullable
    # in DB so legacy rows survive; API enforces required on new records.
    tax_id: Mapped[str | None] = mapped_column(String(12), nullable=True)
    billing_mode: Mapped[BillingMode] = mapped_column(
        SqlEnum(
            BillingMode,
            name="billing_mode_enum",
            values_callable=enum_values,
        ),
        nullable=False,
        default=BillingMode.PREPAID,
    )

    user: Mapped[User] = relationship(back_populates="customer_profile")


class CarrierProfile(Base, TimestampMixin):
    __tablename__ = "carrier_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        unique=True,
        nullable=False,
        index=True,
    )
    carrier_id: Mapped[int] = mapped_column(
        ForeignKey("carriers.id"),
        nullable=False,
        index=True,
    )

    user: Mapped[User] = relationship(back_populates="carrier_profile")
