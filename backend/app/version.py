"""The SwiftFit version: the one place it is written.

Release builds overwrite this from the git tag (packaging/stamp_version.py),
so tagging v1.2.3 is the whole release step. pyproject.toml, the API, /_health,
the macOS bundle and the update check all read it from here.
"""

__version__ = "1.1.1"
