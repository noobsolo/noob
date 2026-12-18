"""Collect API-equivalent token costs from local Antigravity conversations."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import sqlite3


GOOGLE_PRICING = "https://cloud.google.com/model-garden/pricing"
CLAUDE_PRICING = "https://cloud.google.com/model-garden/partner-models/pricing"
# Google Cloud global Standard USD per million tokens, read on 2026-12-18.
# Columns are uncached input, cache read, cache write, and output.
RATES = {
    "gemini-4-neon": (3, .15, 3.75, 15),
    "gemini-4-hydrogen": (1.5, .075, 1.875, 7.5),
    "gemini-4-carbon": (4, .20, None, 20),
    "gemini-4-argon": (4, .20, None, 20),
    "gemini-3.1-pro": (2, .20, None, 12),
    "gemini-3.8-flash": (1.5, .15, None, 7.5),
    "gemini-3.7-flash": (1.5, .15, None, 7.5),
    "gemini-3.6-flash": (1.5, .15, None, 7.5),
    "claude-opus-5.5": (4, .20, 5, 20),
    "claude-sonnet-5.5": (2, .10, 2.5, 10),
    "claude-opus-5": (5, .50, 6.25, 25),
    "claude-sonnet-5": (2, .10, 2.5, 10),
    "claude-opus-4.8": (5, .50, 6.25, 25),
    "claude-opus-4.7": (5, .50, 6.25, 25),
    "claude-opus-4.6": (5, .50, 6.25, 25),
    "claude-sonnet-4.6": (3, .30, 3.75, 15),
}
FIELDS = ("input", "cached", "write", "output")
MODEL_VARIANT = re.compile(r"[- ](?:low|medium|high|xhigh|extra|thinking|preview|n)$")
SOURCES = {"antigravity-cli": "antigravity-cli", "antigravity": "antigravity-desktop"}


def normalized_model(value):
    model = value.strip().lower().replace(" (", "-").replace(")", "").replace(" ", "-")
    model = MODEL_VARIANT.sub("", model)
    return re.sub(r"^((?:gemini|claude-(?:opus|sonnet))-\d+)-(\d+)(?=-|$)", r"\1.\2", model)


def rates_for(model, when, input_tokens):
    prices = RATES.get(model)
    if model in ("gemini-4-carbon", "gemini-4-argon") and when < "2026-12-01":
        return 2, .10, None, 10
    if model in ("gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash") and when < "2027-01-01":
        return .75, .075, None, 3.75
    if model == "gemini-3.1-pro" and input_tokens > 200_000:
        return 4, .40, None, 18
    if model in ("gemini-4-neon", "gemini-4-hydrogen") and when < "2027-01-12":
        return prices[0], prices[1], None, prices[3]
    return prices


def varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            break
        part = data[offset]
        offset += 1
        value |= (part & 127) << shift
        if part < 128:
            return value, offset
    raise ValueError("Invalid protobuf varint")


def fields(blob):
    """Decode protobuf wire fields without interpreting or copying prompt text."""
    data = memoryview(blob)
    offset = 0
    while offset < len(data):
        tag, offset = varint(data, offset)
        number, wire = divmod(tag, 8)
        if not number:
            raise ValueError("Invalid protobuf field number")
        if wire == 0:
            value, offset = varint(data, offset)
            yield number, value
            continue
        if wire == 2:
            size, offset = varint(data, offset)
            end = offset + size
        elif wire in (1, 5):
            end = offset + (8 if wire == 1 else 4)
        else:
            raise ValueError("Unsupported protobuf field type")
        if end > len(data):
            raise ValueError("Truncated protobuf field")
        if wire == 2:
            yield number, data[offset:end]
        offset = end


def generator_steps(blobs):
    models = {}
    for generation, blob in blobs:
        # GeneratorMetadata.chat_message and packed step_indices.
        model = ""
        indices = []
        for number, value in fields(blob):
            if number == 1 and isinstance(value, memoryview):
                chat = dict(fields(value))
                raw = next((chat[k] for k in (19, 21, 22) if isinstance(chat.get(k), memoryview)), None)
                if raw:
                    model = normalized_model(bytes(raw).decode("utf-8"))
            elif number == 2:
                if isinstance(value, int):
                    indices.append(value)
                else:
                    offset = 0
                    while offset < len(value):
                        index, offset = varint(value, offset)
                        indices.append(index)
        for index in indices:
            models[index] = (model, generation)
    return models


def usage_events(path, source, captured):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("BEGIN")
        models = generator_steps(db.execute("SELECT idx, data FROM gen_metadata ORDER BY idx"))
        calls = {}
        for index, blob in db.execute("SELECT idx, metadata FROM steps WHERE status = 3 AND metadata IS NOT NULL ORDER BY idx"):
            # StepMetadata holds the timestamp and the model call counters.
            meta = dict(fields(blob))
            if not isinstance(meta.get(9), memoryview) or not isinstance(meta.get(1), memoryview):
                continue
            usage = dict(fields(meta[9]))
            fresh, output, write, cached = (usage.get(number, 0) for number in (2, 3, 4, 5))
            if not all(type(n) is int and 0 <= n < 10**9 for n in (fresh, output, write, cached)):
                continue
            total = fresh + output + write + cached
            if not total:
                continue
            timestamp = dict(fields(meta[1])).get(1)
            if not isinstance(timestamp, int) or not 0 < timestamp < 2**40:
                continue
            occurred = datetime.fromtimestamp(timestamp, timezone.utc).astimezone()
            if occurred > captured:
                continue
            model, generation = models.get(index, ("", index))
            response = usage.get(11)
            identity = bytes(response) if isinstance(response, memoryview) and response else (
                f"{path.stem}:{generation}".encode())
            event_id = sha256(identity).hexdigest()
            counts = dict(zip(FIELDS, (fresh, cached, write, output)))
            prices = rates_for(model, occurred.astimezone(timezone.utc).date().isoformat(),
                              fresh + cached + write)
            rates = dict(zip(FIELDS, prices or (None,) * len(FIELDS)))
            cost = sum(counts[key] * rate for key, rate in rates.items() if rate is not None)
            unpriced = sum(counts[key] for key, rate in rates.items() if rate is None)
            calls[event_id] = {
                "id": event_id, "day": occurred.date().isoformat(), "at": captured.isoformat(),
                "occurred_at": occurred.isoformat(), "platform": "Antigravity",
                "source": source, "model": model or "Unknown model",
                "tokens": {**counts, "input": fresh + cached + write},
                "currency": "USD", "cost": cost / 1_000_000, "unpriced": unpriced,
                "calls": 1, "rates": {
                    **rates, "source": CLAUDE_PRICING if model.startswith("claude-") else GOOGLE_PRICING,
                    "kind": "global-standard",
                } if prices else None,
            }
        return calls


def capture_antigravity_usage(ledger, now=None, root=None):
    now = now or datetime.now().astimezone()
    root = root or Path.home() / ".gemini"
    calls = {}
    unreadable = 0
    for app, source in SOURCES.items():
        for path in sorted((root / app / "conversations").glob("*.db")):
            try:
                calls.update(usage_events(path, source, now))
            except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
                unreadable += 1
    return ledger.append_unique_events(calls.values()), unreadable
