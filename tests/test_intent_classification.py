import asyncio
import json
import unittest
from unittest.mock import patch

from AI.intent import classify_fallback, classify_intent


class IntentClassificationTests(unittest.TestCase):
    def test_fallback_emergency_classifies_as_medical(self):
        result = classify_fallback("I have chest pain")

        self.assertTrue(result.is_medical)
        self.assertTrue(result.is_emergency)
        self.assertEqual(result.category, "medical")
        self.assertEqual(result.urgency, "emergency")

    def test_fallback_recognizes_misspelled_fever_as_medical(self):
        result = classify_fallback(
            "i have feaver since last 3 days and itws happening after 6 pm"
        )

        self.assertEqual(result.category, "medical")
        self.assertTrue(result.is_medical)

    def test_medical_symptom_overrides_nonmedical_ai_classification(self):
        response = json.dumps({
            "category": "non_medical",
            "is_medical": False,
            "is_emergency": False,
            "specialty": "General Medicine",
            "urgency": "routine",
            "understood_concern": "Unrelated concern",
            "missing_information": [],
        })
        with patch("AI.intent.generate_response", return_value=response):
            result = asyncio.run(classify_intent(
                "i have feaver since last 3 days and itws happening after 6 pm",
                "3",
            ))

        self.assertEqual(result.category, "medical")
        self.assertTrue(result.is_medical)


if __name__ == "__main__":
    unittest.main()
