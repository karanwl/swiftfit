"""Who the caller is. On a local install there is no sign-in: every request
without a token is the local account (see `app.auth.get_current_user`)."""

from fastapi import APIRouter, Depends

from app.auth import create_token, get_current_user, is_admin
from app.models.tables import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


def user_payload(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "email_verified": bool(user.email_verified),
        "is_admin": is_admin(user),
    }


@router.get("/me")
def me(user: User = Depends(get_current_user)) -> dict:
    return user_payload(user)


@router.post("/extension-token")
def extension_token(user: User = Depends(get_current_user)) -> dict:
    """A bearer token for the local account.

    The assistant connector's consent page uses it to approve a connection.
    Reaching this route already requires being on this machine and same-site
    (app/core/local_guard.py), which is the same bar as every other route.
    """

    return {"token": create_token(user), "user": user_payload(user)}
