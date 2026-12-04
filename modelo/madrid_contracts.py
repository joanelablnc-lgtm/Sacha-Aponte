"""Download and audit Madrid City Council minor-contract CSV distributions."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


CATALOG_URL = (
    "https://datos.madrid.es/dataset/300253-0-contratos-actividad-menores"
)
RESOURCE_IDS = {
    2023: "300253-4-contratos-actividad-menores-csv",
    2024: "300253-2-contratos-actividad-menores-csv",
    2025: "300253-27-contratos-actividad-menores-csv",
    2026: "300253-26-contratos-actividad-menores-csv",
}
REQUIRED_COLUMNS = {
    "N. DE REGISTRO DE CONTRATO",
    "N. DE EXPEDIENTE",
    "OBJETO DEL CONTRATO",
    "TIPO DE CONTRATO",
    "IMPORTE ADJUDICACION IVA INC.",
    "FECHA DE ADJUDICACION",
}
CATEGORY_PATTERNS = {
    "publicidad_comunicacion_campanas": (
        r"\b(?:publicidad|comunicacion|campana|marketing)\b"
    ),
    "cultural_artistico": (
        r"cultur|artist|teatr|espectac|musica|programacion"
    ),
    "mantenimiento": r"mantenimiento|reparacion|conservacion|instalacion",
}


def _decode_csv(content: bytes) -> tuple[str, str]:
    try:
        return content.decode("utf-8-sig"), "utf-8-sig"
    except UnicodeDecodeError:
        return content.decode("cp1252"), "cp1252"


def _normalise_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )


def parse_amount(value: str) -> Decimal | None:
    cleaned = (
        value.strip()
        .replace("\u00a0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
    )
    if not cleaned:
        return None
    cleaned = re.sub(r"[^0-9,.-]", "", cleaned)
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def parse_date(value: str) -> date | None:
    value = value.strip()
    for date_format in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            pass
    return None


def _parse_integer(value: str) -> int | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def parse_csv(content: bytes, source_year: int) -> tuple[list[dict[str, Any]], str]:
    decoded, encoding = _decode_csv(content)
    rows = list(csv.reader(io.StringIO(decoded, newline=""), delimiter=";"))
    header_index = next(
        (
            index
            for index, row in enumerate(rows[:20])
            if REQUIRED_COLUMNS.issubset({cell.strip() for cell in row})
        ),
        None,
    )
    if header_index is None:
        raise ValueError(
            f"No se encontró la cabecera esperada en la distribución {source_year}."
        )

    headers = [header.strip() for header in rows[header_index]]
    records: list[dict[str, Any]] = []
    for row_number, row in enumerate(rows[header_index + 1:], header_index + 2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != len(headers):
            raise ValueError(
                f"Fila CSV mal formada: año {source_year}, fila {row_number}, "
                f"{len(row)} campos frente a {len(headers)} cabeceras."
            )
        raw = {
            header: value.strip()
            for header, value in zip(headers, row)
            if header
        }
        records.append(normalise_record(raw, source_year))
    return records, encoding


def normalise_record(
    raw: dict[str, str],
    source_year: int,
) -> dict[str, Any]:
    award_amount_raw = raw.get("IMPORTE ADJUDICACION IVA INC.", "")
    tender_amount_raw = raw.get("IMPORTE LICITACION IVA INC.", "")
    supplier_name = raw.get("RAZON SOCIAL ADJUDICATARIO", "")
    supplier_tax_id = raw.get("NIF ADJUDICATARIO", "")
    pyme_value = raw.get("PYME", "").strip().casefold()
    return {
        "registration_id": raw.get("N. DE REGISTRO DE CONTRATO", "").strip() or None,
        "expediente_raw": raw.get("N. DE EXPEDIENTE", "").strip() or None,
        "source_year": source_year,
        "center_section": raw.get("CENTRO - SECCION", "").strip() or None,
        "contracting_body": raw.get("ORGANO DE CONTRATACION", "").strip() or None,
        "contracting_organization": (
            raw.get("ORGANISMO_CONTRATANTE", "").strip() or None
        ),
        "promoting_organization": (
            raw.get("ORGANISMO_PROMOTOR", "").strip() or None
        ),
        "object_description": raw.get("OBJETO DEL CONTRATO", "").strip() or None,
        "contract_type": raw.get("TIPO DE CONTRATO", "").strip() or None,
        "invitation_count": _parse_integer(
            raw.get("N. DE INVITACIONES CURSADAS", "")
        ),
        "invited_suppliers_raw": (
            raw.get("INVITADOS A PRESENTAR OFERTA", "").strip() or None
        ),
        "tender_amount_gross_eur": parse_amount(tender_amount_raw),
        "bidder_count": _parse_integer(
            raw.get("N. LICITADORES PARTICIPANTES", "")
        ),
        "supplier_name": supplier_name or None,
        "supplier_tax_id": supplier_tax_id or None,
        "is_sme": pyme_value or None,
        "award_amount_gross_eur": parse_amount(award_amount_raw),
        "award_currency": "EUR" if "€" in award_amount_raw else None,
        "award_date": parse_date(raw.get("FECHA DE ADJUDICACION", "")),
        "duration": raw.get("PLAZO", "").strip() or None,
        "registration_date": parse_date(
            raw.get("FECHA DE INSCRIPCION", "")
        ),
        "description_normalised": _normalise_text(
            raw.get("OBJETO DEL CONTRATO", "")
        ),
    }


def download_distributions(
    data_dir: Path | None = None,
    timeout: int = 60,
) -> dict[int, Path]:
    destination = data_dir or (
        Path(tempfile.gettempdir()) / "procurement-intelligence-madrid"
    )
    destination.mkdir(parents=True, exist_ok=True)
    downloaded: dict[int, Path] = {}
    for year, resource_id in RESOURCE_IDS.items():
        url = (
            f"{CATALOG_URL}/resource/{resource_id}/download/"
            f"{resource_id}.csv"
        )
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Procurement-Intelligence-AI/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final_url = response.geturl()
            final = urllib.parse.urlparse(final_url)
            if (
                response.status != 200
                or final.scheme != "https"
                or final.hostname != "datos.madrid.es"
            ):
                raise RuntimeError(
                    f"Descarga no autorizada para {year}: HTTP "
                    f"{response.status}, host {final.hostname!r}."
                )
            content = response.read()
        if not content:
            raise RuntimeError(f"La distribución {year} está vacía.")
        parse_csv(content, year)
        path = destination / f"contratos_menores_{year}.csv"
        temporary_path = path.with_suffix(".csv.part")
        temporary_path.write_bytes(content)
        temporary_path.replace(path)
        downloaded[year] = path
    return downloaded


def deduplicate_records(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    latest: dict[str, dict[str, Any]] = {}
    records_without_id: list[dict[str, Any]] = []
    duplicates = 0
    for record in records:
        registration_id = record.get("registration_id")
        if not registration_id:
            records_without_id.append(record)
            continue
        previous = latest.get(registration_id)
        if previous is None:
            latest[registration_id] = record
            continue
        duplicates += 1
        current_order = (
            record.get("registration_date") or date.min,
            record.get("source_year") or 0,
        )
        previous_order = (
            previous.get("registration_date") or date.min,
            previous.get("source_year") or 0,
        )
        if current_order > previous_order:
            latest[registration_id] = record
    return [*latest.values(), *records_without_id], duplicates


def _serialise(value: Any) -> Any:
    if isinstance(value, (date, Decimal)):
        return str(value)
    return value


def audit_records(
    raw_records: list[dict[str, Any]],
    unique_records: list[dict[str, Any]],
    duplicate_rows: int,
    encodings: dict[int, str],
) -> dict[str, Any]:
    valid_services = [
        record
        for record in unique_records
        if record.get("contract_type", "").casefold() == "servicios"
        and record.get("award_date")
        and record.get("award_amount_gross_eur") is not None
        and record["award_amount_gross_eur"] > 0
        and record.get("object_description")
    ]
    date_counts = Counter(
        record["award_date"].year
        for record in unique_records
        if record.get("award_date")
    )
    amounts = [
        record["award_amount_gross_eur"]
        for record in unique_records
        if record.get("award_amount_gross_eur") is not None
    ]
    type_counts = Counter(
        record.get("contract_type") or "(vacío)"
        for record in unique_records
    )
    source_counts = Counter(
        record.get("source_year")
        for record in unique_records
    )
    field_counts = {
        field: sum(
            record.get(field) is not None and record.get(field) != ""
            for record in unique_records
        )
        for field in (
            "registration_id",
            "expediente_raw",
            "center_section",
            "contracting_body",
            "object_description",
            "contract_type",
            "invitation_count",
            "tender_amount_gross_eur",
            "bidder_count",
            "supplier_name",
            "supplier_tax_id",
            "is_sme",
            "award_amount_gross_eur",
            "award_date",
            "duration",
            "registration_date",
            "contracting_organization",
            "promoting_organization",
        )
    }
    categories = {}
    for name, pattern in CATEGORY_PATTERNS.items():
        matched = [
            record
            for record in valid_services
            if re.search(pattern, record["description_normalised"])
        ]
        categories[name] = {
            "records": len(matched),
            "by_award_year": dict(sorted(Counter(
                record["award_date"].year for record in matched
            ).items())),
        }

    scientific_expedientes = [
        record["expediente_raw"]
        for record in unique_records
        if record.get("expediente_raw")
        and re.search(r"[Ee][+-]?\d", record["expediente_raw"])
    ]
    return {
        "source": CATALOG_URL,
        "downloaded_encodings": encodings,
        "raw_rows": len(raw_records),
        "unique_registration_rows": len(unique_records),
        "duplicate_registration_rows_removed": duplicate_rows,
        "records_without_registration_id": sum(
            not record.get("registration_id") for record in raw_records
        ),
        "by_source_year": dict(sorted(source_counts.items())),
        "award_date_years": dict(sorted(date_counts.items())),
        "contract_type_counts": dict(type_counts),
        "field_nonempty_counts": field_counts,
        "supplier_name_unique_count": len({
            record["supplier_name"]
            for record in unique_records
            if record.get("supplier_name")
        }),
        "supplier_tax_id_unique_count": len({
            record["supplier_tax_id"]
            for record in unique_records
            if record.get("supplier_tax_id")
        }),
        "expediente_scientific_notation_rows": len(scientific_expedientes),
        "expediente_scientific_notation_unique_strings": len(
            set(scientific_expedientes)
        ),
        "positive_award_amount_rows": sum(amount > 0 for amount in amounts),
        "award_amount_min": _serialise(min(amounts)) if amounts else None,
        "award_amount_max": _serialise(max(amounts)) if amounts else None,
        "valid_service_rows": len(valid_services),
        "valid_service_unique_registration_ids": len({
            record["registration_id"]
            for record in valid_services
            if record.get("registration_id")
        }),
        "service_category_candidates": categories,
    }


def run_audit(data_dir: Path | None = None) -> dict[str, Any]:
    paths = download_distributions(data_dir)
    records: list[dict[str, Any]] = []
    encodings: dict[int, str] = {}
    for year, path in paths.items():
        parsed, encoding = parse_csv(path.read_bytes(), year)
        records.extend(parsed)
        encodings[year] = encoding
    unique_records, duplicate_rows = deduplicate_records(records)
    return audit_records(records, unique_records, duplicate_rows, encodings)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Directorio de caché; por defecto se usa el temporal del sistema.",
    )
    args = parser.parse_args()
    print(json.dumps(
        run_audit(args.data_dir),
        ensure_ascii=False,
        indent=2,
        default=_serialise,
    ))


if __name__ == "__main__":
    main()
