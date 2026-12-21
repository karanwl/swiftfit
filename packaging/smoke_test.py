"""Start a built desktop app and prove it works, before it is published.

    python packaging/smoke_test.py <path to the SwiftFit executable> <expected version>

Releases publish themselves once every platform passes this, so it is the
check a person would otherwise do by hand: the app starts on a fresh data
folder, runs its migrations, reports the tagged version, serves the UI, and
answers an API call. Exit status 0 means publishable.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - loopback only
        return response.status, response.read()


def main(executable: str, expected: str) -> int:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        env = {**os.environ, "SWIFTFIT_DATA_DIR": data, "SWIFTFIT_UPDATE_CHECK": "0"}
        log = open(os.path.join(data, "smoke.log"), "w+")
        process = subprocess.Popen(
            [executable, "--port", str(port), "--no-browser", "--no-tray"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            health = None
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    health = json.loads(get(f"{base}/_health", timeout=2)[1])
                    break
                except Exception:
                    time.sleep(1)
            if not health:
                raise AssertionError("the app never answered /_health")
            assert health.get("ok") is True, health
            assert health.get("version") == expected, f"version {health.get('version')!r}, expected {expected!r}"
            status, page = get(f"{base}/")
            assert status == 200 and b"<html" in page.lower(), "the UI did not load"
            status, body = get(f"{base}/api/settings/ai")
            assert status == 200 and "providers" in json.loads(body), "the API did not answer"
            status, body = get(f"{base}/api/v1/tools?format=openai")
            assert status == 200 and json.loads(body)["tools"], "the agent API listed no tools"
            try:
                call = urllib.request.Request(f"{base}/api/v1/tools/get_account", data=b"{}", method="POST",
                                              headers={"Content-Type": "application/json"})
                urllib.request.urlopen(call, timeout=5)  # noqa: S310 - loopback only
                raise AssertionError("the agent API ran a tool without a key")
            except urllib.error.HTTPError as exc:
                # Calling a tool needs a key: a 401 proves the agent API is guarded.
                assert exc.code == 401, f"the agent API returned {exc.code}"
            print(f"Smoke test passed: SwiftFit {expected} on {sys.platform}")
            return 0
        except Exception:
            log.seek(0)
            print(log.read()[-5000:], file=sys.stderr)
            raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            log.close()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2]))
