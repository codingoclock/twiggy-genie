"""Import every model so Base.metadata knows all tables (Alembic autogenerate needs this)."""

from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.catalog import Dish, Restaurant, RestaurantHours, RestaurantHoursOverride
from app.models.commerce import Cart, CartItem, Order, OrderPreview
from app.models.users import ApiToken, City, User

__all__ = [
    "ApiToken",
    "AuditEvent",
    "Base",
    "Cart",
    "CartItem",
    "City",
    "Dish",
    "Order",
    "OrderPreview",
    "Restaurant",
    "RestaurantHours",
    "RestaurantHoursOverride",
    "User",
]
