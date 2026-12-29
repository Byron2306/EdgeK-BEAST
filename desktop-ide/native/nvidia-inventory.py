"""GET the workstation NVIDIA account's model IDs without sharing its credential."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class SameEndpoint(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def collect():
    url = "https://integrate.api.nvidia.com/v1/models"
    try:
        token = (Path.home() / ".config/beast/keys/nvidia_nim").read_text().strip()
        if not token or any(c.isspace() for c in token):
            return {"status":"credential unavailable"}
        request = Request(url, headers={"Authorization":"Bearer " + token})
        with build_opener(ProxyHandler({}), SameEndpoint()).open(request, timeout=6) as response:
            listing = json.loads(response.read(2_000_001))
        ids = sorted({row["id"] for row in listing["data"] if re.fullmatch(r"[\w./:-]{1,220}", row["id"])})
        return {"status":"listed", "ids":ids, "source":url, "observed_at":datetime.now(timezone.utc).isoformat()}
    except HTTPError as exc:
        return {"status":f"provider HTTP {exc.code}"}
    except (OSError, URLError, ValueError, KeyError, TypeError):
        return {"status":"account listing unavailable"}


print(json.dumps(collect()))
