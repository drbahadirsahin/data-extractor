import io
import json
import unittest
from unittest.mock import patch
from urllib import error

from identity_registry_client import (
    IdentityRegistryClient,
    IdentityRegistryConfig,
    IdentityRegistryError,
    load_identity_registry_config,
)


def http_error(status: int, body: str) -> error.HTTPError:
    return error.HTTPError("https://redcap.example/api/", status, "error", {}, io.BytesIO(body.encode("utf-8")))


class IdentityRegistryClientTests(unittest.TestCase):
    def client(self) -> IdentityRegistryClient:
        return IdentityRegistryClient(IdentityRegistryConfig(api_url="https://redcap.example/api/"), "secret")

    def test_load_config_uses_the_module_prefix_and_the_project_url(self) -> None:
        config = load_identity_registry_config({}, api_url="https://redcap.example/api/")
        self.assertEqual(config.api_url, "https://redcap.example/api/")
        self.assertEqual(config.prefix, "tc_hash")
        self.assertTrue(config.enabled)

        configured = load_identity_registry_config(
            {"identity_registry": {"api_url": "https://other.example/api/", "prefix": "guard"}},
            api_url="https://redcap.example/api/",
        )
        self.assertEqual(configured.api_url, "https://other.example/api/")
        self.assertEqual(configured.prefix, "guard")

    def test_resolve_sends_sealed_items_and_returns_results(self) -> None:
        client = self.client()
        answer = {"results": [{"ref": "1", "outcome": "accessible", "record": "7"}]}
        with patch.object(client, "_post_form_once", return_value=answer) as post:
            results = client.resolve("ab" * 16, [{"ref": "1", "sealed": "c2VhbGVk"}], create=True)

        payload = post.call_args.args[1]
        self.assertEqual(payload["action"], "resolve-identity")
        self.assertEqual(payload["content"], "externalModule")
        self.assertEqual(payload["prefix"], "tc_hash")
        self.assertEqual(payload["create"], "1")
        self.assertEqual(json.loads(payload["items"]), [{"ref": "1", "sealed": "c2VhbGVk"}])
        self.assertEqual(results, answer["results"])

    def test_refusal_carries_the_module_code(self) -> None:
        client = self.client()
        body = json.dumps({"ok": False, "error": "revoked", "code": "device_revoked"})
        with patch.object(client, "_post_form_once", side_effect=http_error(403, body)):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.identity_index("ab" * 16)

        self.assertEqual(caught.exception.code, "device_revoked")
        self.assertEqual(caught.exception.status, 403)
        self.assertFalse(caught.exception.offline)

    def test_duplicate_identity_keeps_the_other_record(self) -> None:
        client = self.client()
        body = json.dumps({"ok": False, "error": "dup", "code": "duplicate_identity", "record": "12", "accessible": False})
        with patch.object(client, "_post_form_once", side_effect=http_error(409, body)):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.link("ab" * 16, "5", "c2VhbGVk")

        self.assertEqual(caught.exception.code, "duplicate_identity")
        self.assertEqual(caught.exception.extra["record"], "12")

    def test_refusal_wrapped_by_redcap_keeps_its_code_and_record(self) -> None:
        # What REDCap 17 sends for a module answer with status 409, as seen on the test server.
        inner = {"ok": False, "error": "This person already has record 12.", "code": "duplicate_identity", "record": "12"}
        body = json.dumps({"error": json.dumps(inner)})
        client = self.client()
        with patch.object(client, "_post_form_once", side_effect=http_error(409, body)):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.link("ab" * 16, "5", "c2VhbGVk")

        self.assertEqual((caught.exception.code, caught.exception.extra["record"]), ("duplicate_identity", "12"))
        self.assertEqual(str(caught.exception), "This person already has record 12.")

        plain = json.dumps({"error": "The requested action is not specified in the 'api-actions' array in 'config.json'!"})
        with patch.object(client, "_post_form_once", side_effect=http_error(400, plain)):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.register_device(None, "laptop")
        self.assertIn("api-actions", str(caught.exception))

    def test_unreachable_server_is_offline(self) -> None:
        client = self.client()
        with patch.object(client, "_post_form_once", side_effect=error.URLError("no route")):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.register_device(None, "laptop")

        self.assertTrue(caught.exception.offline)
        self.assertEqual(caught.exception.code, "offline")

    def test_missing_module_tries_each_url_then_says_so(self) -> None:
        client = self.client()
        calls: list[str] = []

        def not_found(api_url: str, payload: dict) -> dict:
            calls.append(api_url)
            raise http_error(404, "<html>Not Found</html>")

        with patch.object(client, "_post_form_once", side_effect=not_found):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.identity_index("ab" * 16)

        self.assertEqual(caught.exception.code, "module_missing")
        self.assertEqual(len(calls), len(client.api_urls))

    def test_ok_false_in_a_200_answer_is_a_refusal(self) -> None:
        client = self.client()
        with patch.object(client, "_post_form_once", return_value={"ok": False, "error": "slow down", "code": "rate_limited"}):
            with self.assertRaises(IdentityRegistryError) as caught:
                client.resolve("ab" * 16, [], create=False)

        self.assertEqual(caught.exception.code, "rate_limited")


if __name__ == "__main__":
    unittest.main()
