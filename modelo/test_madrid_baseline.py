import unittest
from datetime import date

from madrid_baseline import PUBLISHED_RECORD_FIELDS, _publication_record


class TestMadridBaselinePublication(unittest.TestCase):
    def test_publication_record_keeps_only_inference_and_reference_fields(self):
        source = {
            "description_normalised": "mantenimiento de edificios",
            "award_amount_gross_eur": 1200.0,
            "award_date": date(2024, 6, 1),
            "registration_id": "REG-1",
            "object_description": "Mantenimiento de edificios",
            "source_url": "https://datos.madrid.es/contrato/REG-1",
            "supplier_name": "Proveedor privado",
            "supplier_tax_id": "IDENTIFICADOR",
            "invited_suppliers_raw": "Proveedor invitado",
            "bidder_count": 2,
        }

        published = _publication_record(source)

        self.assertEqual(set(published), set(PUBLISHED_RECORD_FIELDS))
        self.assertEqual(published["registration_id"], "REG-1")
        self.assertEqual(published["award_amount_gross_eur"], 1200.0)
        self.assertNotIn("supplier_name", published)
        self.assertNotIn("supplier_tax_id", published)
        self.assertNotIn("invited_suppliers_raw", published)
        self.assertNotIn("bidder_count", published)


if __name__ == "__main__":
    unittest.main()
