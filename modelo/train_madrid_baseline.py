"""Build the versioned Madrid comparable-contract baseline from official CSVs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

import madrid_contracts as madrid
from madrid_baseline import build_catalog, predict_many, save_catalog


MODEL_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = Path(__import__("tempfile").gettempdir()) / (
    "procurement-intelligence-madrid"
)
DEFAULT_REFERENCE_REPORT = MODEL_DIR / "evaluacion_madrid_03-12-2026.json"
DEFAULT_OUTPUT = MODEL_DIR / "modelo_madrid_baseline_v1.joblib"
EXPECTED_METRIC_TOLERANCE = 0.01


def _is_valid_service(record: dict[str, Any]) -> bool:
    amount = record.get("award_amount_gross_eur")
    return bool(
        record.get("registration_id")
        and (record.get("contract_type") or "").casefold() == "servicios"
        and record.get("award_date")
        and amount is not None
        and amount > 0
        and record.get("object_description")
    )


def _load_records(data_dir: Path) -> tuple[list[dict[str, Any]], dict[int, Path]]:
    if not all(
        (data_dir / f"contratos_menores_{year}.csv").is_file()
        for year in madrid.RESOURCE_IDS
    ):
        source_files = madrid.download_distributions(data_dir)
    else:
        source_files = {
            year: data_dir / f"contratos_menores_{year}.csv"
            for year in madrid.RESOURCE_IDS
        }

    raw_records: list[dict[str, Any]] = []
    for year, path in source_files.items():
        parsed, _ = madrid.parse_csv(path.read_bytes(), year)
        resource_id = madrid.RESOURCE_IDS[year]
        source_url = (
            f"{madrid.CATALOG_URL}/resource/{resource_id}/download/"
            f"{resource_id}.csv"
        )
        source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        for record in parsed:
            record["source_url"] = source_url
            record["source_sha256"] = source_hash
        raw_records.extend(parsed)
    records, _ = madrid.deduplicate_records(raw_records)
    return records, source_files


def _evaluation_split(
    training: list[dict[str, Any]],
    test: list[dict[str, Any]],
    allow_global_fallback: bool,
) -> tuple[dict[str, float], dict[str, Any]]:
    catalog = build_catalog(training)
    results = predict_many(
        catalog,
        [record["description_normalised"] for record in test],
        allow_global_fallback=allow_global_fallback,
    )
    actual = np.asarray([
        float(record["award_amount_gross_eur"])
        for record in test
    ])
    predicted = np.asarray([
        float(result["importe_estimado_eur"])
        for result in results
    ])
    absolute_errors = np.abs(actual - predicted)
    metrics = {
        "mae_eur": round(float(np.mean(absolute_errors)), 2),
        "rmse_eur": round(float(np.sqrt(np.mean((actual - predicted) ** 2))), 2),
        "wape_percent": round(
            float(np.sum(absolute_errors) / np.sum(actual) * 100),
            2,
        ),
    }
    coverage = {
        "comparables_available": sum(
            result["numero_comparables"] >= catalog["min_neighbors"]
            for result in results
        ),
        "query_count": len(results),
        "global_median_fallback_count": sum(
            result["numero_comparables"] < catalog["min_neighbors"]
            for result in results
        ),
    }
    return metrics, coverage


def _assert_matches_reference(
    observed: dict[str, float],
    expected: dict[str, Any],
    split_name: str,
) -> None:
    for metric_name in ("mae_eur", "rmse_eur", "wape_percent"):
        expected_value = float(expected[metric_name])
        observed_value = float(observed[metric_name])
        if not math.isclose(
            observed_value,
            expected_value,
            abs_tol=EXPECTED_METRIC_TOLERANCE,
            rel_tol=0.0,
        ):
            raise RuntimeError(
                f"{split_name} {metric_name} no coincide con la evaluación: "
                f"{observed_value} frente a {expected_value}."
            )


def train(
    data_dir: Path = DEFAULT_DATA_DIR,
    reference_report_path: Path = DEFAULT_REFERENCE_REPORT,
    output_path: Path = DEFAULT_OUTPUT,
) -> dict[str, Any]:
    reference_report = json.loads(
        reference_report_path.read_text(encoding="utf-8")
    )
    expected_sources = reference_report["profile"]["official_source_files"]
    records, source_files = _load_records(data_dir)

    observed_sources: dict[str, dict[str, str]] = {}
    for year, path in source_files.items():
        expected_hash = expected_sources[str(year)]["sha256"]
        observed_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed_hash != expected_hash:
            raise RuntimeError(
                f"El CSV {year} no coincide con la extracción del diagnóstico; "
                "se cancela para no entrenar con otra versión de los datos."
            )
        observed_sources[str(year)] = {
            "resource_id": madrid.RESOURCE_IDS[year],
            "source_url": expected_sources[str(year)]["url"],
            "sha256": observed_hash,
        }

    valid_services = [
        record for record in records if _is_valid_service(record)
    ]
    train_selection = [
        record for record in valid_services
        if record["award_date"].year <= 2023
    ]
    validation = [
        record for record in valid_services
        if record["award_date"].year == 2024
    ]
    final_training = [
        record for record in valid_services
        if record["award_date"].year <= 2024
    ]
    independent_test = [
        record for record in valid_services
        if record["award_date"].year == 2026
    ]

    validation_metrics, validation_coverage = _evaluation_split(
        train_selection,
        validation,
        allow_global_fallback=True,
    )
    test_metrics, test_coverage = _evaluation_split(
        final_training,
        independent_test,
        allow_global_fallback=False,
    )
    expected_evaluation = reference_report["temporal_evaluation"]
    _assert_matches_reference(
        validation_metrics,
        expected_evaluation["validation_metrics"][
            "nearest_description_median"
        ],
        "validación 2024",
    )
    _assert_matches_reference(
        test_metrics,
        expected_evaluation["independent_test_metrics"][
            "nearest_description_median"
        ],
        "prueba independiente 2026",
    )

    catalog = build_catalog(final_training)
    catalog["metadata"] = {
        "model_version": catalog["version"],
        "model_method": (
            "Mediana de hasta 10 contratos históricos con similitud coseno "
            "TF-IDF >= 0.1; requiere al menos 3 comparables."
        ),
        "source_dataset": madrid.CATALOG_URL,
        "source_extracted_at_utc": reference_report["profile"][
            "extracted_at_utc"
        ],
        "source_file_years": [2023, 2024, 2025, 2026],
        "source_files": observed_sources,
        "target": "Importe de adjudicación IVA incluido, EUR",
        "training_award_years": "2021-2024",
        "training_records": len(final_training),
        "eligible_service_records": len(valid_services),
        "features": ["OBJETO DEL CONTRATO"],
        "feature_transform": {
            "normalization": "Unicode NFKD, casefold, eliminación de diacríticos",
            "vectorizer": "TF-IDF",
            "max_features": 10_000,
            "min_df": 2,
            "ngram_range": [1, 2],
            "strip_accents": "unicode",
            "distance": "cosine",
        },
        "max_neighbors": catalog["max_neighbors"],
        "minimum_neighbors": catalog["min_neighbors"],
        "minimum_similarity": catalog["min_similarity"],
        "validation": {
            "period": "2024",
            "training_period": "2021-2023",
            "metrics": validation_metrics,
            "coverage": validation_coverage,
        },
        "independent_test": {
            "period": "2026 partial through 2026-10-29",
            "training_period": "2021-2024",
            "metrics": test_metrics,
            "coverage": test_coverage,
        },
        "uncertainty": {
            "calibration_period": "2025",
            "nominal_coverage_percent": 90.0,
            "absolute_error_radius_eur": 10_453.50,
            "independent_test_empirical_coverage_percent": 90.55,
            "independent_test_mean_width_eur": 16_403.50,
            "limitation": (
                "Rango marginal; no es un intervalo individual condicionado "
                "al servicio."
            ),
        },
        "limitations": [
            "Solo se usan descripciones; el dataset no tiene volumen/horas/unidades.",
            "El importe publicado puede actualizarse durante la ejecución.",
            "La evaluación es de contratos menores del Ayuntamiento de Madrid.",
            "Estimación experimental; no apta para adjudicación automática.",
        ],
        "artifact_created_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    save_catalog(catalog, output_path)
    return catalog["metadata"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument(
        "--reference-report",
        type=Path,
        default=DEFAULT_REFERENCE_REPORT,
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    metadata = train(
        data_dir=args.data_dir,
        reference_report_path=args.reference_report,
        output_path=args.output,
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
