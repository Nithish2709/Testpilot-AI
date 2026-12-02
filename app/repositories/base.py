"""Shared pagination, filtering, and whitelisted sorting utilities for repositories."""

import math
from typing import Any, Dict, List, Tuple, Type
from sqlalchemy import asc, desc, func, select
from sqlalchemy.orm import Session


def paginate_query(
    db: Session,
    model: Type[Any],
    stmt,
    sort_fields: Dict[str, Any],
    default_sort: str,
    page: int = 1,
    page_size: int = 20,
    sort_by: str | None = None,
    sort_order: str = "desc",
) -> Tuple[List[Any], Dict[str, int]]:
    """Execute a paginated and safely sorted SQLAlchemy query."""
    page = max(1, page)
    page_size = max(1, min(100, page_size))

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total_items = int(db.execute(count_stmt).scalar_one() or 0)
    total_pages = max(1, math.ceil(total_items / page_size)) if total_items > 0 else 1

    sort_col = sort_fields.get(sort_by or default_sort) or sort_fields[default_sort]
    order_fn = asc if sort_order.lower() == "asc" else desc

    ordered = stmt.order_by(order_fn(sort_col)).offset((page - 1) * page_size).limit(page_size)
    items = list(db.execute(ordered).scalars().all())

    meta = {
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
    }
    return items, meta
