from uuid import UUID

from fastapi import HTTPException


def require_uuid(value: str, field_name: str = "id") -> str:
    """Validate UUID path parameters before they reach a database driver."""
    try:
        return str(UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid {field_name}: expected a UUID. Remove any extra quotes or characters.",
        ) from exc
