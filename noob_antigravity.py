"""Read the signed-in Antigravity CLI's quota and credit counters."""

from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess


def command_data(executable, args, name):
    try:
        result = subprocess.run(
            [executable, *args], stdin=subprocess.DEVNULL, capture_output=True,
            timeout=20, check=True,
        )
        payload = json.loads(result.stdout)
        if payload["status"] == "SUCCESS" and payload["command"]["name"] == name:
            data = payload["command"]["data"]
            return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    return {}


def quota_reset(value):
    if isinstance(value, str):
        try:
            reset = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if reset.tzinfo is not None:
                return reset.isoformat()
        except ValueError:
            pass
    return None


def quota_groups(data):
    groups = []
    for group in data.get("groups") or []:
        buckets = []
        for bucket in group.get("buckets") or []:
            fraction = bucket.get("remaining_fraction")
            if type(fraction) in (int, float) and 0 <= fraction <= 1:
                buckets.append({
                    "window": bucket["window"],
                    "name": bucket["name"],
                    "remaining": fraction * 100,
                    "reset_at": quota_reset(bucket.get("reset_time")),
                })
        if buckets:
            groups.append({"name": group["name"], "buckets": buckets})
    return groups


def antigravity_snapshot():
    executable = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
    usage = command_data(executable, ["usage", "--json"], "usage")
    try:
        groups = quota_groups(usage)
    except (AttributeError, KeyError, TypeError):
        groups = []
    credits = command_data(executable, ["-p", "/credits", "--output-format", "json"], "credits")
    remaining = credits.get("remaining_credits")
    return {
        "groups": groups,
        "credits": remaining if type(remaining) is int and remaining >= 0 else None,
    }
