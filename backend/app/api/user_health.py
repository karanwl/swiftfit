from fastapi import APIRouter

from app.version import __version__

router = APIRouter(tags=["health"])


def app_version() -> str:
    """The running version. Read from app/version.py, not package metadata:
    a frozen desktop build does not reliably carry the latter."""
    return __version__


@router.get("/_health")
def health() -> dict:
    return {"ok": True, "service": "swiftfit", "version": app_version()}
