from __future__ import annotations

import unittest

from backend.jumuiya.core.offline_sync import (
    OfflineSyncValidationError,
    _fingerprint,
    _normalise_item,
)


class OfflineSyncContractTests(unittest.TestCase):
    def event(self, **overrides):
        value = {
            "event_id": "device-01:record-0001",
            "module": "elimu",
            "entity": "student",
            "operation": "create",
            "record": {"admission_number": "NMS-001", "full_name": "Brian Otieno"},
            "version": 1,
            "updated_at": "2026-11-29T10:00:00Z",
            "business_id": "business-01",
        }
        value.update(overrides)
        return value

    def test_valid_event_is_normalised_with_device_identity(self):
        value = _normalise_item(self.event(), "device-01")
        self.assertEqual(value["device_id"], "device-01")
        self.assertEqual(value["entity"], "student")

    def test_invalid_event_id_is_rejected(self):
        with self.assertRaises(OfflineSyncValidationError):
            _normalise_item(self.event(event_id=""), "device-01")

    def test_offline_sync_rejects_unbounded_version(self):
        with self.assertRaises(OfflineSyncValidationError):
            _normalise_item(self.event(version=True), "device-01")

    def test_payload_fingerprint_is_stable(self):
        item = _normalise_item(self.event(), "device-01")
        self.assertEqual(_fingerprint(item), _fingerprint(item))

    def test_business_tenant_is_preserved_for_server_reauthorization(self):
        item = _normalise_item(self.event(), "device-01")
        self.assertEqual(item["business_id"], "business-01")
        changed = self.event()
        changed["business_id"] = "business-02"
        self.assertNotEqual(_fingerprint(item), _fingerprint(_normalise_item(changed, "device-01")))

    def test_unsupported_module_is_rejected(self):
        with self.assertRaises(OfflineSyncValidationError):
            _normalise_item(self.event(module="faith"), "device-01")


if __name__ == "__main__":
    unittest.main()
