"""Every route this machine can perform is converted for real and the output verified.

A route that fails here is not 'supported'. Routes whose engine is missing are skipped, with the reason.
"""
import unittest

from switchyard.selftest import run_selftest
from .helpers import service


class EveryRouteTests(unittest.TestCase):
    def test_all_available_routes_convert_and_verify(self):
        svc = service()
        results = run_selftest(svc)
        failed = {k: v["error"] for k, v in results.items() if v["ok"] is False}
        untested = [k for k, v in results.items() if v["ok"] is None]
        print(f"\n  routes: {len(results)} total, {sum(1 for v in results.values() if v['ok'])} passed, "
              f"{len(failed)} failed, {len(untested)} without fixture")
        self.assertEqual(failed, {}, "routes that cannot convert must not be offered")
        self.assertGreater(len(results), 100)
        self.assertTrue(svc.verified.current)


if __name__ == "__main__":
    unittest.main()
