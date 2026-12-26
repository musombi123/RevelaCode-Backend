from __future__ import annotations

import unittest
from unittest.mock import patch

from backend.jumuiya.core.offline_sync import _apply_event
from backend.jumuiya.shamba import operations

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

    def test_shamba_plot_create_dispatches_to_farm_scoped_plot_service(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="plot",
            operation="create",
            record={"farm_id": "farm-01", "name": "North field", "area": 2.5, "area_unit": "acres"},
            business_id="",
        ), "device-01")
        with patch.object(operations, "create_plot_record", return_value={"id": "plot-01"}) as create_plot:
            result = _apply_event("owner-01", event)
        self.assertEqual(result, {"id": "plot-01"})
        create_plot.assert_called_once_with(
            "owner-01", "farm-01",
            {"name": "North field", "area": 2.5, "area_unit": "acres"},
        )

    def test_shamba_crop_lifecycle_requires_crop_reference(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="crop_lifecycle",
            operation="append",
            record={"farm_id": "farm-01", "stage": "planting"},
            business_id="",
        ), "device-01")
        with self.assertRaisesRegex(OfflineSyncValidationError, "crop_id is required"):
            _apply_event("owner-01", event)

    def test_shamba_crop_lifecycle_append_uses_shared_farm_scoped_service(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="crop_lifecycle",
            operation="append",
            record={"farm_id": "farm-01", "crop_id": "crop-01", "stage": "planting", "notes": "North plot"},
            business_id="",
        ), "device-01")
        with patch.object(operations, "record_crop_lifecycle", return_value={"id": "journey-01"}) as record_stage:
            result = _apply_event("owner-01", event)
        self.assertEqual(result, {"id": "journey-01"})
        record_stage.assert_called_once_with(
            "owner-01", "farm-01", "crop-01",
            {"crop_id": "crop-01", "stage": "planting", "notes": "North plot"},
        )

    def test_shamba_farm_ledger_append_uses_shared_farm_scoped_service(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="farm_ledger",
            operation="append",
            record={"farm_id": "farm-01", "entry_type": "expense", "amount": 250, "category": "feed"},
            business_id="",
        ), "device-01")
        with patch.object(operations, "create_farm_ledger_record", return_value={"id": "ledger-01"}) as create_entry:
            result = _apply_event("owner-01", event)
        self.assertEqual(result, {"id": "ledger-01"})
        create_entry.assert_called_once_with(
            "owner-01", "farm-01",
            {"entry_type": "expense", "amount": 250, "category": "feed"},
        )

    def test_shamba_individual_animal_append_uses_group_scoped_service(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="livestock_animal",
            operation="append",
            record={"farm_id": "farm-01", "group_id": "group-01", "animal_tag": "cow-001"},
            business_id="",
        ), "device-01")
        with patch.object(operations, "create_livestock_animal_record", return_value={"id": "animal-01"}) as create_animal:
            result = _apply_event("owner-01", event)
        self.assertEqual(result, {"id": "animal-01"})
        create_animal.assert_called_once_with(
            "owner-01", "farm-01", "group-01", {"farm_id": "farm-01", "group_id": "group-01", "animal_tag": "cow-001"},
        )

    def test_shamba_individual_animal_requires_group_reference(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="livestock_animal",
            operation="append",
            record={"farm_id": "farm-01", "animal_tag": "cow-001"},
            business_id="",
        ), "device-01")
        with self.assertRaisesRegex(OfflineSyncValidationError, "group_id is required"):
            _apply_event("owner-01", event)

    def test_shamba_livestock_production_requires_group_reference(self):
        event = _normalise_item(self.event(
            module="shamba",
            entity="livestock_production",
            operation="append",
            record={"farm_id": "farm-01", "record_type": "milk", "quantity": 12, "recorded_at": "2026-12-26T08:00:00Z"},
            business_id="",
        ), "device-01")
        with self.assertRaisesRegex(OfflineSyncValidationError, "group_id is required"):
            _apply_event("owner-01", event)


if __name__ == "__main__":
    unittest.main()
