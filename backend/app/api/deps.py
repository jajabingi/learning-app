import uuid
from typing import Annotated, TypeVar

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import get_current_user
from app.models.user import User
from app.services.ai.provider import AIError

DB = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
M = TypeVar("M")


def owned(db: Session, model: type[M], obj_id: uuid.UUID, user: User) -> M:
    """Fetch a row only if it belongs to `user`. Returns 404 (not 403) so ids can't be probed."""
    obj = db.scalar(select(model).where(model.id == obj_id, model.user_id == user.id))
    if obj is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{model.__name__} not found")
    return obj


def owned_many(db: Session, model: type[M], ids: list[uuid.UUID], user: User) -> list[M]:
    ids = list(dict.fromkeys(ids))
    if not ids:
        return []
    rows = list(db.scalars(select(model).where(model.id.in_(ids), model.user_id == user.id)))
    if len(rows) != len(ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{model.__name__} not found")
    return rows


def check_owned_optional(db: Session, model, obj_id: uuid.UUID | None, user: User) -> None:
    if obj_id is not None:
        owned(db, model, obj_id, user)


def run_ai(db: Session, fn, *args, **kwargs):
    """Call an AI service function from a route.

    Ends the request's DB transaction first, so no pooled connection (or Postgres snapshot) is held for the seconds
    to minutes the model takes. Whatever the request did so far is committed; the session opens a new transaction if
    the route uses it again afterwards (loaded objects stay usable: expire_on_commit is off). AIError becomes an HTTP
    error with the service's user-facing message."""
    db.commit()
    try:
        return fn(*args, **kwargs)
    except AIError as e:
        raise HTTPException(e.status_code, e.message)
