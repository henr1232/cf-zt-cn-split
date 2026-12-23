import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "cf-zt-cn-split.py"
SPEC = importlib.util.spec_from_file_location("cf_zt_cn_split", SCRIPT_PATH)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)


class FakeResponse:
    def __init__(self, body=None, text="", status_code=200):
        self._body = body or {}
        self.text = text
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._body


class SyncTests(unittest.TestCase):
    def setUp(self):
        sync.MODE = "exclude"
        sync.MAX_RULES = 4000
        sync.TARGET_DOMAIN_N = 0
        sync.ACCOUNT_ID = "test-account"
        sync.CF_API_TOKEN = "test-token"
        sync.PROFILE_ID = ""

    def test_replaces_managed_routes_and_preserves_default_and_user_routes(self):
        defaults = [entry.copy() for entry in sync.DEFAULT_EXCLUDE_ENTRIES]
        user_rule = {"address": "198.51.100.0/24", "description": "user-owned"}
        old_rule = {"address": "203.0.113.0/24", "description": "CN IP"}

        routes, removed, retained, defaults_added, added = sync.prepare_routes(
            defaults + [user_rule, old_rule], ["192.0.2.0/24"], []
        )

        self.assertEqual(removed, 1)
        self.assertEqual(retained, 17)
        self.assertEqual(defaults_added, 0)
        self.assertEqual(added, 1)
        self.assertEqual(len(routes), 18)
        self.assertIn(user_rule, routes)
        self.assertTrue(all(entry in routes for entry in defaults))
        self.assertNotIn(old_rule, routes)
        self.assertIn(
            {"address": "192.0.2.0/24", "description": "cf-zt-cn-split: CN IP"},
            routes,
        )

    def test_does_not_duplicate_a_cidr_already_owned_by_user(self):
        manual = {"address": "192.0.2.0/24", "description": "manual exception"}
        routes, _, _, defaults_added, added = sync.prepare_routes(
            [manual], ["192.0.2.0/24"], []
        )

        matching = [entry for entry in routes if entry.get("address") == "192.0.2.0/24"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["description"], "manual exception")
        self.assertEqual(defaults_added, 16)
        self.assertEqual(len(routes), 17)
        for default in sync.DEFAULT_EXCLUDE_ENTRIES:
            self.assertIn(default, routes)
        self.assertEqual(added, 0)

    def test_canonicalizes_and_deduplicates_source_cidrs(self):
        response = FakeResponse(text="192.0.2.0/24\n192.0.2.7/24\n2001:db8::/32\n")
        with patch.object(sync.requests, "get", return_value=response):
            cidrs = sync.get_cn_cidrs()
        self.assertEqual(cidrs, ["192.0.2.0/24", "2001:db8::/32"])

    def test_over_limit_fails_before_any_patch(self):
        sync.MAX_RULES = len(sync.DEFAULT_EXCLUDE_ENTRIES) + 1
        current = [entry.copy() for entry in sync.DEFAULT_EXCLUDE_ENTRIES]
        get_response = FakeResponse(
            body={"success": True, "result": {"exclude": current}}
        )
        with patch.object(sync.requests, "get", return_value=get_response), patch.object(
            sync.requests, "patch"
        ) as patch_request:
            with self.assertRaisesRegex(RuntimeError, "超过 Cloudflare"):
                sync.update_split_tunnels(
                    ["192.0.2.0/24", "198.51.100.0/24"], []
                )
        patch_request.assert_not_called()

    def test_successful_update_uses_patch_and_only_changes_exclude(self):
        state = [entry.copy() for entry in sync.DEFAULT_EXCLUDE_ENTRIES]
        state.append({"address": "203.0.113.0/24", "description": "CN IP"})

        def fake_get(*args, **kwargs):
            return FakeResponse(body={"success": True, "result": {"exclude": state.copy()}})

        def fake_patch(url, json, **kwargs):
            state[:] = json["exclude"]
            return FakeResponse(body={"success": True})

        with patch.object(sync.requests, "get", side_effect=fake_get), patch.object(
            sync.requests, "patch", side_effect=fake_patch
        ) as patch_request:
            sync.update_split_tunnels(["192.0.2.0/24"], [])

        patch_request.assert_called_once()
        self.assertEqual(patch_request.call_args.kwargs["json"].keys(), {"exclude"})
        self.assertEqual(len(state), 17)
        self.assertIn(
            {"address": "192.0.2.0/24", "description": "cf-zt-cn-split: CN IP"},
            state,
        )


if __name__ == "__main__":
    unittest.main()
