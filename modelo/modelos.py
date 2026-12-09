"""Carga única de los modelos y sus métricas, compartida por la API y el MCP."""

import hashlib
import json
from pathlib import Path

import joblib

from madrid_baseline import load_catalog


MODELO_DIR = Path(__file__).resolve().parent
pipeline = joblib.load(MODELO_DIR / "modelo.joblib")
metricas = json.loads((MODELO_DIR / "metricas.json").read_text(encoding="utf-8"))
madrid_artifact_path = MODELO_DIR / "modelo_madrid_baseline_v1.joblib"
madrid_catalog = load_catalog(madrid_artifact_path)
madrid_metadata = {
    **madrid_catalog["metadata"],
    "artifact_sha256": hashlib.sha256(
        madrid_artifact_path.read_bytes()
    ).hexdigest(),
    "limitations": [
        *madrid_catalog["metadata"]["limitations"],
        "La similitud textual no demuestra equivalencia técnica o económica.",
    ],
}
