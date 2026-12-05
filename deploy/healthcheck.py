import os
import sys
import time
from http.client import HTTPConnection
from pathlib import Path


def web():
    connection = HTTPConnection("127.0.0.1", 8000, timeout=4)
    try:
        connection.request("GET", "/healthz/", headers={
            "Host": os.environ["FLEET_ALLOWED_HOSTS"].split(",")[0],
            "X-Forwarded-Proto": "https",
        })
        return connection.getresponse().status == 200
    finally:
        connection.close()


def retention(path):
    return time.time() - Path(path).stat().st_mtime < 300


if __name__ == "__main__":
    try:
        healthy = web() if sys.argv[1] == "web" else retention(sys.argv[2])
    except OSError:
        healthy = False
    raise SystemExit(0 if healthy else 1)
