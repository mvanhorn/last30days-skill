"""Regression: the person-run profile read must honor SCRAPECREATORS_BASE_URL."""

import unittest
from unittest import mock

from lib import linkedin


class TestReadProfileBaseUrl(unittest.TestCase):
    def test_read_profile_uses_the_configured_base_url(self):
        with mock.patch.dict("os.environ", {"SCRAPECREATORS_BASE_URL": "https://sc-proxy.corp.example"}), \
                mock.patch.object(
                    linkedin.http, "get",
                    return_value={"success": True, "data": {}},
                ) as get:
            result = linkedin.read_profile(
                "https://www.linkedin.com/in/dana-okafor", "fake-token",
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            get.call_args.args[0],
            "https://sc-proxy.corp.example/v1/linkedin/profile",
        )

    def test_read_profile_keeps_the_default_host_without_an_override(self):
        with mock.patch.dict("os.environ", {}, clear=False), \
                mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(
                    linkedin.http, "get",
                    return_value={"success": True, "data": {}},
                ) as get:
            linkedin.read_profile(
                "https://www.linkedin.com/in/dana-okafor", "fake-token",
            )

        self.assertEqual(
            get.call_args.args[0],
            "https://api.scrapecreators.com/v1/linkedin/profile",
        )


if __name__ == "__main__":
    unittest.main()
