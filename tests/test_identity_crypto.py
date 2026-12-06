import base64
import hashlib
import hmac
import json
import unittest
from pathlib import Path

from nacl import bindings as sodium

import identity_crypto as ic

VECTORS = json.loads((Path(__file__).parent / "data" / "identity_vectors.json").read_text(encoding="utf-8"))


def server_key(label: str) -> bytes:
    """What the server derives from its master key; the test vectors' master key is public."""
    return hmac.new(base64.b64decode(VECTORS["master_key"]), label.encode(), hashlib.sha256).digest()


class IdentityCryptoTests(unittest.TestCase):
    """The same values as the REDCap module (tests/data/identity_vectors.json comes from it)."""

    @classmethod
    def setUpClass(cls):
        cls.profile = ic.HashProfile.from_payload(VECTORS["hash_profile"])
        cls.device_key = base64.b64decode(VECTORS["device"]["device_key"])

    def test_identity_key_matches_the_module(self):
        for case in VECTORS["cases"]:
            self.assertEqual(case["x"], ic.identity_key(case["tc"], self.profile).hex())

    def test_formatting_is_ignored(self):
        self.assertEqual(VECTORS["formatted_tc"]["x"], ic.identity_key(VECTORS["formatted_tc"]["input"], self.profile).hex())

    def test_device_index_matches_the_module(self):
        for case in VECTORS["cases"]:
            self.assertEqual(case["device_v"], ic.device_index_value(self.device_key, bytes.fromhex(case["x"])))

    def test_device_key_and_lookup_are_what_the_server_derives(self):
        device_root = server_key("tcig/v1/device")
        device_id = VECTORS["device"]["device_id"].encode()
        self.assertEqual(self.device_key, hmac.new(device_root, device_id, hashlib.sha256).digest())
        lookup_key = server_key("tcig/v1/lookup")
        for case in VECTORS["cases"]:
            self.assertEqual(case["lookup"], hmac.new(lookup_key, bytes.fromhex(case["x"]), hashlib.sha256).hexdigest())

    def test_sealed_identity_opens_on_the_server(self):
        public, secret = sodium.crypto_box_seed_keypair(server_key("tcig/v1/box"))
        self.assertEqual(VECTORS["box_public_key"], base64.b64encode(public).decode())
        x = bytes.fromhex(VECTORS["cases"][0]["x"])
        sealed = ic.seal(x, public)
        self.assertEqual(x, sodium.crypto_box_seal_open(base64.b64decode(sealed), public, secret))
        self.assertNotEqual(sealed, ic.seal(x, public))
        self.assertEqual(x, sodium.crypto_box_seal_open(base64.b64decode(VECTORS["sealed_first_case"]), public, secret))

    def test_invalid_numbers_are_refused(self):
        for bad in VECTORS["invalid_tc"]:
            self.assertFalse(ic.is_valid_tc(bad), bad)
            with self.assertRaises(ic.InvalidIdentityError):
                ic.identity_key(bad, self.profile)
        for case in VECTORS["cases"]:
            self.assertTrue(ic.is_valid_tc(case["tc"]))

    def test_profile_round_trip_and_validation(self):
        self.assertEqual(self.profile, ic.HashProfile.from_payload(self.profile.to_payload()))
        with self.assertRaises(ValueError):
            ic.HashProfile.from_payload({**VECTORS["hash_profile"], "alg": "sha256"})
        with self.assertRaises(ValueError):
            ic.HashProfile.from_payload({**VECTORS["hash_profile"], "memlimit": 1024})


if __name__ == "__main__":
    unittest.main()
