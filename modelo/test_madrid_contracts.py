import unittest
from decimal import Decimal

from madrid_contracts import (
    deduplicate_records,
    normalise_record,
    parse_amount,
    parse_date,
    parse_csv,
)


class TestMadridContracts(unittest.TestCase):
    def test_parses_euro_amount_and_two_digit_year(self):
        self.assertEqual(parse_amount("1.234,56 €"), Decimal("1234.56"))
        self.assertEqual(parse_amount("62,40€"), Decimal("62.40"))
        self.assertEqual(parse_date("09/12/24").isoformat(), "2024-12-09")

    def test_finds_header_after_2023_preamble_and_preserves_ids_as_text(self):
        csv_content = (
            "CONTRATOS MENORES A 31 DE DICIEMBRE DE 2023;;;;;;;;;;;;;;;;\n"
            ";;;;;;;;;;;;;;;;\n"
            ";;;;;;;;;;;;;;;;\n"
            "N. DE REGISTRO DE CONTRATO;N. DE EXPEDIENTE;CENTRO - SECCION;"
            "ORGANO DE CONTRATACION;OBJETO DEL CONTRATO;TIPO DE CONTRATO;"
            "N. DE INVITACIONES CURSADAS;INVITADOS A PRESENTAR OFERTA;"
            "IMPORTE LICITACION IVA INC.;N. LICITADORES PARTICIPANTES;"
            "NIF ADJUDICATARIO;RAZON SOCIAL ADJUDICATARIO;PYME;"
            "IMPORTE ADJUDICACION IVA INC.;FECHA DE ADJUDICACION;PLAZO;"
            "FECHA DE INSCRIPCION\n"
            "00001234;1,91E+11;Centro;Órgano;Servicio cultural;Servicios;"
            "1;Invitado;1.500,00 €;1;X123;Proveedor;SI;1.234,56 €;"
            "09/12/2023;30 días;10/12/2023\n"
        ).encode("cp1252")

        records, encoding = parse_csv(csv_content, 2023)

        self.assertEqual(encoding, "cp1252")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["registration_id"], "00001234")
        self.assertEqual(records[0]["expediente_raw"], "1,91E+11")
        self.assertEqual(records[0]["invited_suppliers_raw"], "Invitado")
        self.assertEqual(
            records[0]["award_amount_gross_eur"],
            Decimal("1234.56"),
        )
        self.assertEqual(records[0]["award_currency"], "EUR")
        self.assertEqual(records[0]["award_date"].isoformat(), "2023-12-09")

    def test_deduplicates_by_registration_not_expediente(self):
        first = normalise_record({
            "N. DE REGISTRO DE CONTRATO": "A-1",
            "N. DE EXPEDIENTE": "1,91E+11",
            "FECHA DE INSCRIPCION": "01/01/2024",
        }, 2023)
        second = normalise_record({
            "N. DE REGISTRO DE CONTRATO": "A-2",
            "N. DE EXPEDIENTE": "1,91E+11",
            "FECHA DE INSCRIPCION": "02/01/2024",
        }, 2024)

        unique, removed = deduplicate_records([first, second])

        self.assertEqual(len(unique), 2)
        self.assertEqual(removed, 0)

    def test_duplicate_registration_keeps_latest_registered_snapshot(self):
        old = normalise_record({
            "N. DE REGISTRO DE CONTRATO": "A-1",
            "FECHA DE INSCRIPCION": "01/01/2024",
        }, 2023)
        new = normalise_record({
            "N. DE REGISTRO DE CONTRATO": "A-1",
            "FECHA DE INSCRIPCION": "01/01/2025",
        }, 2024)

        unique, removed = deduplicate_records([old, new])

        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["source_year"], 2024)
        self.assertEqual(removed, 1)


if __name__ == "__main__":
    unittest.main()
