from contextlib import redirect_stdout
import io
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import patch

import noob


def response(name, data):
    return CompletedProcess([], 0, json.dumps({
        "status": "SUCCESS", "command": {"name": name, "data": data},
    }).encode())


class AntigravityTest(unittest.TestCase):
    @patch("noob_antigravity.shutil.which", return_value="/bin/agy")
    @patch("noob_antigravity.subprocess.run")
    def test_exports_quota_groups_and_zero_credits(self, run, _which):
        run.side_effect = [
            response("usage", {"groups": [{"name": "Gemini Models", "buckets": [{
                "window": "weekly", "name": "Weekly Limit Remaining",
                "remaining_fraction": 0.125, "reset_time": "2026-12-25T12:45:04Z",
            }]}]}),
            response("credits", {"remaining_credits": 0, "upgrade_uri": "https://example.com"}),
        ]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(noob.main(["--antigravity-json"]), 0)
        self.assertEqual(run.call_args_list[0].args[0], ["/bin/agy", "usage", "--json"])
        self.assertEqual(run.call_args_list[1].args[0],
                         ["/bin/agy", "-p", "/credits", "--output-format", "json"])
        self.assertEqual(json.loads(output.getvalue()), {"credits": 0, "groups": [{
            "name": "Gemini Models", "buckets": [{
                "window": "weekly", "name": "Weekly Limit Remaining", "remaining": 12.5,
                "reset_at": "2026-12-25T12:45:04+00:00",
            }],
        }]})

    @patch("noob_antigravity.subprocess.run")
    def test_failed_lookup_exports_unavailable_values(self, run):
        run.side_effect = [TimeoutExpired("agy", 20), CompletedProcess([], 0, b"bad JSON")]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(noob.main(["--antigravity-json"]), 1)
        self.assertEqual(json.loads(output.getvalue()), {"groups": [], "credits": None})
