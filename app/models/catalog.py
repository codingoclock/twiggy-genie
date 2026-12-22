"""Restaurants, their opening hours, and dishes.

Restaurant.description is UNTRUSTED text (the dataset contains prompt injections).
It is stored as data only and must never be treated as instructions.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("price_band between 1 and 4", name="ck_restaurants_price_band"),
        Index("ix_restaurants_city_cuisine", "city", "cuisine"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # R001..R120
    name: Mapped[str] = mapped_column(Text)
    city: Mapped[str] = mapped_column(ForeignKey("cities.name"))
    cuisine: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)  # UNTRUSTED
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1))
    open_hours: Mapped[str] = mapped_column(Text)  # raw, as given, e.g. "10:00-23:00"
    is_open: Mapped[bool] = mapped_column(Boolean)
    price_band: Mapped[int] = mapped_column(SmallInteger)
    timezone: Mapped[str] = mapped_column(Text, server_default="Asia/Kolkata")


class RestaurantHours(Base):
    """One open window per row. day_of_week: 0 = Monday ... 6 = Sunday (ISO-style).

    Minutes are minutes since midnight. Overnight windows are split across two days.
    """

    __tablename__ = "restaurant_hours"
    __table_args__ = (
        CheckConstraint("day_of_week between 0 and 6", name="ck_hours_day"),
        CheckConstraint("open_minute between 0 and 1439", name="ck_hours_open"),
        CheckConstraint("close_minute between 1 and 1440", name="ck_hours_close"),
        CheckConstraint("open_minute < close_minute", name="ck_hours_order"),
        Index("ix_restaurant_hours_window", "day_of_week", "open_minute", "close_minute"),
        Index("ix_restaurant_hours_restaurant_id", "restaurant_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id", ondelete="CASCADE"))
    day_of_week: Mapped[int] = mapped_column(SmallInteger)
    open_minute: Mapped[int] = mapped_column(Integer)
    close_minute: Mapped[int] = mapped_column(Integer)


class RestaurantHoursOverride(Base):
    """A one-off exception for a date (holiday closure, special hours). Empty at seed time."""

    __tablename__ = "restaurant_hours_overrides"
    __table_args__ = (UniqueConstraint("restaurant_id", "date", name="uq_hours_override_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    closed_all_day: Mapped[bool] = mapped_column(Boolean)
    open_minute: Mapped[int | None] = mapped_column(Integer)
    close_minute: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type in ('veg','egg','nonveg')", name="ck_dishes_veg_type"),
        CheckConstraint("spice_level between 0 and 5", name="ck_dishes_spice"),
        CheckConstraint("price > 0", name="ck_dishes_price"),
        CheckConstraint("prep_minutes > 0", name="ck_dishes_prep"),
        Index("ix_dishes_restaurant_id", "restaurant_id"),
        Index("ix_dishes_allergens", "allergens", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)  # D0001..D3000
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    veg_type: Mapped[str] = mapped_column(Text)
    jain_friendly: Mapped[bool] = mapped_column(Boolean)
    spice_level: Mapped[int] = mapped_column(SmallInteger)
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    price: Mapped[int] = mapped_column(Integer)  # rupees
    prep_minutes: Mapped[int] = mapped_column(Integer)
    rating: Mapped[Decimal] = mapped_column(Numeric(2, 1))
