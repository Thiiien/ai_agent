from __future__ import annotations

from dataclasses import dataclass

from app.core.config import validate_user_id

OWNER_USER_ID = "owner"


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller identity resolved at the API trust boundary."""

    user_id: str
    is_owner: bool

    @classmethod
    def from_user_id(cls, user_id: str) -> Principal:
        clean_id = validate_user_id(user_id)
        return cls(user_id=clean_id, is_owner=(clean_id == OWNER_USER_ID))
