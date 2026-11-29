from __future__ import annotations

import unittest

from backend.jumuiya.revelaai.engine import TEMPLATES, render_message


class RevelaAIAutomationEngineTests(unittest.TestCase):
    def test_school_fee_reminder_is_generated_without_prompt(self):
        result = render_message(
            "elimu",
            "fee.reminder_7d",
            {
                "parent_name": "Amina",
                "student_name": "Brian",
                "balance": "4500",
                "due_date": "2026-12-06",
                "school_name": "Namarambi School",
            },
        )
        self.assertEqual(result["event"], "elimu.fee.reminder_7d")
        self.assertIn("Brian", result["message"])
        self.assertIn("KES 4500", result["message"])
        self.assertIn("2026-12-06", result["message"])

    def test_missing_context_uses_safe_fallbacks(self):
        result = render_message("biashara", "stock.low", {})
        self.assertIn("your business", result["message"])
        self.assertIn("—", result["message"])

    def test_unsupported_module_event_pair_is_rejected(self):
        with self.assertRaises(ValueError):
            render_message("shamba", "fee.reminder_7d", {})

    def test_all_required_pillars_have_templates(self):
        modules = {item["module"] for item in TEMPLATES.values()}
        self.assertTrue({"elimu", "biashara", "shamba", "community", "faith"}.issubset(modules))
        self.assertGreaterEqual(len(TEMPLATES), 15)

    def test_template_context_is_bounded_and_control_characters_are_removed(self):
        result = render_message(
            "elimu",
            "student.absent",
            {"student_name": "Brian\n\x00Otieno", "school_name": "Namarambi"},
        )
        self.assertNotIn("\x00", result["message"])
        self.assertNotIn("\n", result["message"])


if __name__ == "__main__":
    unittest.main()
