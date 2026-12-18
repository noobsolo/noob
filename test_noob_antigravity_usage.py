from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from noob_antigravity_usage import capture_antigravity_usage
from noob_usage import UsageLedger


def varint(value):
    output = bytearray()
    while value >= 128:
        output.append((value & 127) | 128)
        value >>= 7
    output.append(value)
    return bytes(output)


def field(number, value):
    if isinstance(value, int):
        return varint(8 * number) + varint(value)
    return varint(8 * number + 2) + varint(len(value)) + value


def sample_db(path, model, response, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE gen_metadata (idx INTEGER, data BLOB);
            CREATE TABLE steps (idx INTEGER, status INTEGER, metadata BLOB);
        """)
        for index in (1, 2, 3):
            generation = field(1, field(19, model.encode())) + field(2, varint(index))
            db.execute("INSERT INTO gen_metadata VALUES (?, ?)", (index, generation))
            usage = b"".join(field(k, v) for k, v in (
                (2, 100 - 10 * index), (3, 20), (4, 5), (5, 10), (11, response),
            ))
            metadata = field(1, field(1, int(when.timestamp()))) + field(9, usage)
            db.execute("INSERT INTO steps VALUES (?, ?, ?)", (index, 3 if index < 3 else 1, metadata))


class AntigravityUsageTest(unittest.TestCase):
    def test_both_sources_model_prices_and_repeated_captures(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = UsageLedger(root / "ledger")
            when = datetime(2026, 12, 18, 20, tzinfo=timezone.utc)
            sample_db(root / "antigravity-cli/conversations/one.db", "gemini-4-neon-low", b"neon", when)
            sample_db(root / "antigravity/conversations/two.db", "Claude Opus 5.5 (Low)", b"opus", when)
            sample_db(root / "antigravity-cli/conversations/three.db", "gemini-4-neon", b"neon", when)
            self.assertEqual(capture_antigravity_usage(ledger, when, root), (2, 0))
            self.assertEqual(capture_antigravity_usage(ledger, when, root), (0, 0))
            rows = {row["model"]: row for row in ledger.read_events()}
            neon = rows["gemini-4-neon"]
            self.assertEqual(neon["source"], "antigravity-cli")
            self.assertEqual(neon["tokens"], {"input": 95, "cached": 10, "write": 5, "output": 20})
            self.assertEqual(neon["unpriced"], 5)
            self.assertAlmostEqual(neon["cost"], (80 * 3 + 10 * .15 + 20 * 15) / 1e6)
            opus = rows["claude-opus-5.5"]
            self.assertEqual(opus["source"], "antigravity-desktop")
            self.assertEqual(opus["unpriced"], 0)
            self.assertAlmostEqual(opus["cost"], (80 * 4 + 10 * .20 + 5 * 5 + 20 * 20) / 1e6)

    def test_unknown_model_keeps_usage_unpriced(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = UsageLedger(root / "ledger")
            when = datetime(2026, 12, 18, 20, tzinfo=timezone.utc)
            sample_db(root / "antigravity-cli/conversations/one.db", "unknown-model", b"new", when)
            self.assertEqual(capture_antigravity_usage(ledger, when, root), (1, 0))
            row, = ledger.read_events()
            self.assertEqual(row["source"], "antigravity-cli")
            self.assertEqual(row["unpriced"], 115)
            self.assertEqual(row["cost"], 0)
            self.assertIsNone(row["rates"])
