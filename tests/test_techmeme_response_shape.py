import json
import subprocess
import unittest
from unittest.mock import patch

from lib import techmeme


class TechmemeResponseShapeTest(unittest.TestCase):
    def run_cli(self, stdout):
        result = subprocess.CompletedProcess(["techmeme"], 0, stdout, "")
        with (
            patch.object(techmeme, "_is_available", return_value=True),
            patch.object(techmeme.subproc, "run_with_timeout", return_value=result),
        ):
            return techmeme._run_cli(["techmeme"], timeout=1)

    def test_incompatible_json_is_a_provider_error(self):
        for payload in ({"error": "temporary failure"}, {"results": None}, None):
            with self.subTest(payload=payload):
                result = self.run_cli(json.dumps(payload))
                self.assertEqual([], result["results"])
                self.assertIn("response shape", result["error"])

    def test_true_empty_responses_are_accepted(self):
        for stdout in ("[]", '{"results":[]}', 'No results for "query"', ""):
            with self.subTest(stdout=stdout):
                self.assertEqual({"results": []}, self.run_cli(stdout))
