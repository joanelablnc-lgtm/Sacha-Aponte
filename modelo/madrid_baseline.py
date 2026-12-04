"""Inference for the versioned Madrid comparable-contract baseline."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.neighbors import NearestNeighbors

from madrid_contracts import _normalise_text


MODEL_VERSION = "madrid-comparable-median-v1"
MAX_NEIGHBORS = 10
MIN_NEIGHBORS = 3
MIN_SIMILARITY = 0.1
HISTORICAL_MAE_EUR = 4_130.55
HISTORICAL_RMSE_EUR = 7_522.54
HISTORICAL_WAPE_PERCENT = 54.38
INTERVAL_COVERAGE_PERCENT = 90.0
INTERVAL_RADIUS_EUR = 10_453.50
INTERVAL_TEST_COVERAGE_PERCENT = 90.55
INTERVAL_TEST_MEAN_WIDTH_EUR = 16_403.50
PUBLISHED_RECORD_FIELDS = (
    "description_normalised",
    "award_amount_gross_eur",
    "award_date",
    "registration_id",
    "object_description",
    "source_url",
)


def _publication_record(record: dict[str, Any]) -> dict[str, Any]:
    return {
        field: record[field]
        for field in PUBLISHED_RECORD_FIELDS
    }


def build_catalog(records: list[dict[str, Any]]) -> dict[str, Any]:
    if not records:
        raise ValueError("El baseline necesita al menos un contrato de entrenamiento.")

    published_records = [
        _publication_record(record)
        for record in records
    ]
    descriptions = [
        str(record["description_normalised"])
        for record in published_records
    ]
    vectorizer = TfidfVectorizer(
        max_features=10_000,
        min_df=2,
        ngram_range=(1, 2),
        strip_accents="unicode",
    )
    matrix = vectorizer.fit_transform(descriptions)
    neighbors = NearestNeighbors(
        n_neighbors=min(MAX_NEIGHBORS, len(published_records)),
        metric="cosine",
        algorithm="brute",
        n_jobs=-1,
    )
    neighbors.fit(matrix)
    return {
        "version": MODEL_VERSION,
        "vectorizer": vectorizer,
        "matrix": matrix,
        "neighbors": neighbors,
        "records": published_records,
        "median_eur": float(np.median([
            float(record["award_amount_gross_eur"])
            for record in published_records
        ])),
        "max_neighbors": min(MAX_NEIGHBORS, len(published_records)),
        "min_neighbors": MIN_NEIGHBORS,
        "min_similarity": MIN_SIMILARITY,
    }


def save_catalog(catalog: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(catalog, path, compress=3)


def load_catalog(path: Path) -> dict[str, Any]:
    catalog = joblib.load(path)
    if catalog.get("version") != MODEL_VERSION:
        raise ValueError("La versión del artefacto Madrid no está soportada.")
    if not catalog.get("records") or catalog.get("matrix") is None:
        raise ValueError("El artefacto Madrid está incompleto.")
    return catalog


def _reference(record: dict[str, Any], similarity: float) -> dict[str, Any]:
    award_date = record.get("award_date")
    if isinstance(award_date, date):
        award_date = award_date.isoformat()
    amount = record["award_amount_gross_eur"]
    return {
        "registration_id": record["registration_id"],
        "fecha_adjudicacion": str(award_date),
        "descripcion": record["object_description"],
        "importe_adjudicado_eur_iva_incluido": round(float(amount), 2),
        "similitud": round(similarity, 4),
        "fuente": record["source_url"],
    }


def predict_many(
    catalog: dict[str, Any],
    descriptions: list[str],
    *,
    allow_global_fallback: bool = False,
) -> list[dict[str, Any]]:
    vectorized = catalog["vectorizer"].transform([
        _normalise_text(description) for description in descriptions
    ])
    distances, indices = catalog["neighbors"].kneighbors(vectorized)
    results: list[dict[str, Any]] = []
    records = catalog["records"]
    for row_distances, row_indices in zip(distances, indices):
        matching = [
            (int(index), 1.0 - float(distance))
            for distance, index in zip(row_distances, row_indices)
            if 1.0 - float(distance) >= MIN_SIMILARITY
        ]
        references = [
            _reference(records[index], similarity)
            for index, similarity in matching
        ]
        if len(matching) < MIN_NEIGHBORS:
            results.append({
                "estimacion_disponible": bool(allow_global_fallback),
                "importe_estimado_eur": (
                    round(float(catalog["median_eur"]), 2)
                    if allow_global_fallback
                    else None
                ),
                "numero_comparables": len(matching),
                "referencias": references,
                "similitud_maxima": round(
                    max((similarity for _, similarity in matching), default=0.0),
                    4,
                ),
                "motivo": (
                    "Se usa la mediana global histórica por compatibilidad "
                    "con la evaluación."
                    if allow_global_fallback
                    else (
                        f"Solo hay {len(matching)} contratos con similitud "
                        f"mínima {MIN_SIMILARITY}; se requieren al menos "
                        f"{MIN_NEIGHBORS}. No se emite una estimación."
                    )
                ),
            })
            continue

        amounts = [
            float(records[index]["award_amount_gross_eur"])
            for index, _ in matching
        ]
        results.append({
            "estimacion_disponible": True,
            "importe_estimado_eur": round(float(np.median(amounts)), 2),
            "numero_comparables": len(matching),
            "referencias": references,
            "similitud_maxima": round(
                max(similarity for _, similarity in matching),
                4,
            ),
            "motivo": None,
        })
    return results


def predict(catalog: dict[str, Any], description: str) -> dict[str, Any]:
    if not description.strip():
        raise ValueError("La descripción del servicio no puede estar vacía.")
    return predict_many(catalog, [description])[0]
