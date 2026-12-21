from importlib.metadata import PackageNotFoundError, version

from fastapi import APIRouter

router = APIRouter(tags=["health"])


def app_version() -> str:
    try:
        return version("swiftfit")
    except PackageNotFoundError:
        return "dev"


@router.get("/_health")
def health() -> dict:
    return {"ok": True, "service": "swiftfit", "version": app_version()}
