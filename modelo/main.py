import hmac
import os
from contextlib import asynccontextmanager

import pandas as pd
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from madrid_baseline import (
    HISTORICAL_MAE_EUR,
    HISTORICAL_RMSE_EUR,
    HISTORICAL_WAPE_PERCENT,
    INTERVAL_COVERAGE_PERCENT,
    INTERVAL_RADIUS_EUR,
    INTERVAL_TEST_COVERAGE_PERCENT,
    INTERVAL_TEST_MEAN_WIDTH_EUR,
    predict as predict_madrid_baseline,
)
from modelos import madrid_catalog, madrid_metadata, metricas, pipeline
from pistas import preparar
from servidor_mcp import app_mcp


class PrediccionInput(BaseModel):
    cantidad: int = Field(ge=1, le=100000, description="Número de unidades compradas")
    proveedor: str = Field(min_length=1, max_length=100, description="Nombre del proveedor")
    categoria: str = Field(min_length=1, max_length=100, description="Categoría de la compra")
    estado: str = Field(min_length=1, max_length=100, description="Estado de la compra")


class PrediccionMadridInput(BaseModel):
    descripcion_servicio: str = Field(
        min_length=12,
        max_length=2000,
        description="Descripción del servicio que se quiere comparar",
    )
    oferta_eur: float | None = Field(
        default=None,
        ge=0,
        le=100_000_000,
        description="Oferta opcional; solo se compara con la estimación",
    )

    @field_validator("descripcion_servicio")
    @classmethod
    def validar_descripcion_no_vacia(cls, value: str) -> str:
        if len(value.strip()) < 12:
            raise ValueError(
                "La descripción debe contener al menos 12 caracteres "
                "significativos."
            )
        return value


@asynccontextmanager
async def lifespan(app):
    async with app_mcp.router.lifespan_context(app_mcp):
        yield


app = FastAPI(
    title="API de Procurement Intelligence AI",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://web-omega-six-v7c2vgocas.vercel.app",
        "https://procurement-intelligence-ai.vercel.app",
    ],
    allow_origin_regex=r"https?://(?:localhost|127\.0\.0\.1)(?::[0-9]+)?",
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "Last-Event-ID",
        "MCP-Protocol-Version",
        "MCP-Session-Id",
    ],
    expose_headers=["MCP-Session-Id"],
)


@app.get("/health")
def health():
    return {
        "ok": True,
        "modelos_disponibles": [
            "modelo.joblib",
            madrid_metadata["model_version"],
        ],
    }


@app.get("/info")
def info():
    return {
        **metricas,
        "modelo_experimental_madrid": madrid_metadata,
    }


@app.post("/predict")
def predict(datos: PrediccionInput | PrediccionMadridInput):
    if isinstance(datos, PrediccionMadridInput):
        resultado = predict_madrid_baseline(
            madrid_catalog,
            datos.descripcion_servicio,
        )
        base = {
            "version_modelo": madrid_metadata["model_version"],
            "metodologia": madrid_metadata["model_method"],
            "fuente_datos": madrid_metadata["source_dataset"],
            "periodo_entrenamiento": madrid_metadata["training_award_years"],
            "metricas_historicas": {
                "mae_eur": HISTORICAL_MAE_EUR,
                "rmse_eur": HISTORICAL_RMSE_EUR,
                "wape_percent": HISTORICAL_WAPE_PERCENT,
                "periodo_test": "2026 parcial",
            },
            "incertidumbre": {
                "intervalo_marginal_nominal_percent": (
                    INTERVAL_COVERAGE_PERCENT
                ),
                "radio_calibrado_eur": INTERVAL_RADIUS_EUR,
                "cobertura_test_empirica_percent": (
                    INTERVAL_TEST_COVERAGE_PERCENT
                ),
                "anchura_media_test_eur": INTERVAL_TEST_MEAN_WIDTH_EUR,
                "limitacion": (
                    "Rango marginal; no es un intervalo individual "
                    "condicionado al servicio."
                ),
            },
            "advertencias": madrid_metadata["limitations"],
        }
        if not resultado["estimacion_disponible"]:
            return {
                **base,
                **resultado,
                "oferta_eur": datos.oferta_eur,
            }
        estimate = resultado["importe_estimado_eur"]
        uncertainty_radius = INTERVAL_RADIUS_EUR
        response = {
            **base,
            **resultado,
            "prediccion_eur": estimate,
            "importe_estimado_eur_iva_incluido": estimate,
            "banda_marginal_eur": {
                "inferior": round(max(0.0, estimate - uncertainty_radius), 2),
                "superior": round(estimate + uncertainty_radius, 2),
            },
        }
        if datos.oferta_eur is not None:
            deviation = datos.oferta_eur - estimate
            response["comparacion_oferta"] = {
                "oferta_eur": round(datos.oferta_eur, 2),
                "desviacion_eur": round(deviation, 2),
                "desviacion_percent": round(
                    deviation / estimate * 100,
                    2,
                ),
            }
        return response

    tabla = pd.DataFrame([datos.model_dump()])
    importe = float(pipeline.predict(preparar(tabla))[0])
    return {
        "prediccion_eur": round(importe, 2),
        "error_medio_eur": metricas["error_modelo_mae_eur"],
    }


@app.post("/predict/madrid")
def predict_madrid(datos: PrediccionMadridInput):
    return predict(datos)


class PideToken(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith("/mcp"):
            token = os.getenv("MCP_TOKEN")
            autorizacion = request.headers.get("authorization", "")
            if not autorizacion.startswith("Bearer ") or not autorizacion[7:]:
                return JSONResponse(
                    {"error": "Falta el token"},
                    status_code=401,
                )
            if not token or not hmac.compare_digest(autorizacion[7:], token):
                return JSONResponse(
                    {"error": "Token incorrecto"},
                    status_code=401,
                )
        return await call_next(request)


app.add_middleware(PideToken)
app.mount("/mcp", app_mcp)
