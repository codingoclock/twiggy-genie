"""Carts, order previews (the confirmation step) and orders. Money is integer rupees."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Cart(Base):
    """One active cart per user (UNIQUE user_id)."""

    __tablename__ = "carts"
    __table_args__ = (CheckConstraint("max_total > 0", name="ck_carts_max_total"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey("restaurants.id"))
    # Budget the user asked for on THIS cart. A HARD limit: total (incl. fee) may never exceed it.
    max_total: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("qty between 1 and 20", name="ck_cart_items_qty"),)

    cart_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), primary_key=True
    )
    dish_id: Mapped[str] = mapped_column(ForeignKey("dishes.id"), primary_key=True)
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[int] = mapped_column(Integer)  # snapshot at add time


class OrderPreview(Base):
    """A priced, validated cart frozen under a confirmation id. place_order needs this id."""

    __tablename__ = "order_previews"
    __table_args__ = (Index("ix_order_previews_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # cnf_<token>
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    cart_hash: Mapped[str] = mapped_column(Text)
    items_snapshot: Mapped[Any] = mapped_column(JSONB)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer)
    total: Mapped[int] = mapped_column(Integer)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    high_value: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (Index("ix_orders_user_placed", "user_id", text("placed_at DESC")),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # ord_<token>
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"))
    preview_id: Mapped[str] = mapped_column(ForeignKey("order_previews.id"), unique=True)
    items: Mapped[Any] = mapped_column(JSONB)
    subtotal: Mapped[int] = mapped_column(Integer, server_default="0")
    delivery_fee: Mapped[int] = mapped_column(Integer, server_default="0")
    total: Mapped[int] = mapped_column(Integer)
    warnings: Mapped[Any] = mapped_column(JSONB, server_default="[]", default=list)
    address_snapshot: Mapped[Any] = mapped_column(JSONB)
    eta_minutes: Mapped[int] = mapped_column(Integer)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_override: Mapped[str | None] = mapped_column(Text)
