import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from data_entry_store import DataEntryStore
from identity_registry_client import IdentityRegistryError
from services.identity import PatientIdentity, SubmissionIdentity
from submission_service import normalize_tc_identity_no
from tests.identity_fakes import FakeIdentityServer, valid_tc

TC_NEW = valid_tc("123456789")
TC_KNOWN = valid_tc("234567891")
TC_HIDDEN = valid_tc("345678912")


class FakeSecrets:
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


class SubmissionIdentityTests(unittest.TestCase):
    """Document imports find or open patients' records through the identity server."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.store = DataEntryStore(Path(self.temp.name) / "data_entry.sqlite3")
        self.store.initialize()
        self.server = FakeIdentityServer(allowed_groups={None})
        runtime = SimpleNamespace(secrets_store=FakeSecrets(), app_config={})
        project = SimpleNamespace(api_url="https://redcap.example/api/", project_id="17", username="dr.test")
        self.identity = PatientIdentity(runtime, self.store, lambda _project: "secret", client_factory=self.server.factory)
        self.resolver = SubmissionIdentity(self.identity, project)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_lookup_and_create(self) -> None:
        self.server.add_patient("7", TC_KNOWN)
        self.assertEqual(self.resolver.lookup_record_id(TC_KNOWN), "7")
        self.assertIsNone(self.resolver.lookup_record_id(TC_NEW))

        created = self.resolver.create_record_by_tc(TC_NEW)
        self.assertTrue(created.created)
        self.assertEqual(self.server.record_of(TC_NEW), created.record_id)
        again = self.resolver.create_record_by_tc(TC_NEW)
        self.assertEqual((again.record_id, again.created), (created.record_id, False))
        self.assertEqual(self.store.records_with_identity("17"), {"7", created.record_id})

    def test_patient_in_a_hidden_group_stops_the_import(self) -> None:
        self.server.add_patient("55", TC_HIDDEN, group="9")
        with self.assertRaises(IdentityRegistryError) as caught:
            self.resolver.create_record_by_tc(TC_HIDDEN)
        self.assertEqual(caught.exception.code, "inaccessible")
        self.assertIn("55", str(caught.exception))
        self.assertEqual(len(self.server.links), 1)

    def test_offline_and_bad_numbers_give_plain_messages(self) -> None:
        self.server.offline = True
        with self.assertRaises(IdentityRegistryError) as caught:
            self.resolver.lookup_record_id(TC_NEW)
        self.assertIn("sunucu", str(caught.exception).lower())
        with self.assertRaises(IdentityRegistryError) as caught:
            self.resolver.lookup_record_id("12345678901")
        self.assertEqual(caught.exception.code, "bad_tc")

    def test_numbers_need_valid_check_digits(self) -> None:
        self.assertEqual(normalize_tc_identity_no(f" {TC_NEW[:3]} {TC_NEW[3:]} "), TC_NEW)
        self.assertIsNone(normalize_tc_identity_no("12345678901"))
        self.assertIsNone(normalize_tc_identity_no(""))


if __name__ == "__main__":
    unittest.main()
