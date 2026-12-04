import hashlib
import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import joblib
import pandas as pd
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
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
    load_catalog,
    predict as predict_madrid_baseline,
)
from pistas import preparar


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
            token_presentado = (
                autorizacion[7:]
                if autorizacion.startswith("Bearer ")
                else ""
            )
            if (
                not token
                or not token_presentado
                or not hmac.compare_digest(token_presentado, token)
            ):
                return JSONResponse(
                    {"error": "No autorizado"},
                    status_code=401,
                )
        return await call_next(request)


app.add_middleware(PideToken)

servidor_mcp = MCPServer(
    name="compras",
    description="Herramientas de búsqueda y predicción del proyecto de compras",
)


@servidor_mcp.tool(
    name="buscar_compras",
    description="Busca compras por proveedor, categoría o estado. Devuelve hasta 50 coincidencias.",
)
def buscar_compras(
    proveedor: str = "",
    categoria: str = "",
    estado: str = "",
    importe_minimo: float = 0,
    importe_maximo: float = 100000,
) -> dict:
    url = os.getenv("SUPABASE_URL")
    key = os.getenv("SUPABASE_KEY")
    tabla = os.getenv("SUPABASE_TABLE", "compras")
    if not url or not key:
        return {
            "error": "Faltan SUPABASE_URL y SUPABASE_KEY",
            "filas": [],
        }
    if key.startswith("sb_secret_") or "service_role" in key:
        return {
            "error": "SUPABASE_KEY debe ser publicable; no se admite una clave secreta",
            "filas": [],
        }
    if importe_maximo < importe_minimo:
        return {
            "error": "importe_maximo debe ser mayor o igual que importe_minimo",
            "filas": [],
        }

    import httpx

    cabeceras = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
    }
    parametros = {"select": "*", "limit": "50"}
    if proveedor:
        proveedor_columna = os.getenv("SUPABASE_PROVIDER_COLUMN", "Proveedor")
        parametros[proveedor_columna] = f"ilike.*{proveedor}*"
    if categoria:
        categoria_columna = os.getenv(
            "SUPABASE_CATEGORY_COLUMN",
            "Descripcion_categoria",
        )
        parametros[categoria_columna] = f"ilike.*{categoria}*"
    if estado:
        estado_columna = os.getenv("SUPABASE_STATUS_COLUMN", "Tipo_pedido")
        parametros[estado_columna] = f"ilike.*{estado}*"

    try:
        with httpx.Client(timeout=30) as cliente:
            consulta = [(clave, valor) for clave, valor in parametros.items()]
            importe_columna = os.getenv("SUPABASE_AMOUNT_COLUMN", "Importe")
            consulta.append((importe_columna, f"gte.{importe_minimo}"))
            consulta.append((importe_columna, f"lte.{importe_maximo}"))
            respuesta = cliente.get(
                f"{url.rstrip('/')}/rest/v1/{tabla}",
                headers=cabeceras,
                params=consulta,
            )
            respuesta.raise_for_status()
            filas = respuesta.json()
    except httpx.HTTPStatusError as exc:
        return {
            "error": f"Supabase rechazó la consulta: HTTP {exc.response.status_code}",
            "filas": [],
        }
    except httpx.RequestError as exc:
        return {
            "error": f"No se pudo consultar Supabase: {type(exc).__name__}",
            "filas": [],
        }
    return {"filas": filas[:50]}


@servidor_mcp.tool(
    name="predecir_importe",
    description="Predice el importe esperado de una compra con el modelo entrenado.",
)
def predecir_importe(
    cantidad: int,
    proveedor: str,
    categoria: str,
    estado: str,
) -> dict:
    tabla = pd.DataFrame([{
        "cantidad": cantidad,
        "proveedor": proveedor,
        "categoria": categoria,
        "estado": estado,
    }])
    importe = float(pipeline.predict(preparar(tabla))[0])
    return {
        "prediccion_eur": round(importe, 2),
        "error_medio_eur": metricas["error_modelo_mae_eur"],
    }


@servidor_mcp.tool(
    name="predecir_coste_madrid",
    description=(
        "Estima orientativamente el coste de un servicio mediante la mediana "
        "de hasta diez contratos públicos comparables del Ayuntamiento de "
        "Madrid. Devuelve error e incertidumbre; no es apto para adjudicación "
        "automática."
    ),
)
def predecir_coste_madrid(descripcion_servicio: str) -> dict:
    if len(descripcion_servicio.strip()) < 12:
        return {
            "error": (
                "La descripción debe contener al menos 12 caracteres "
                "significativos."
            ),
            "estimacion_disponible": False,
        }
    resultado = predict_madrid_baseline(
        madrid_catalog,
        descripcion_servicio,
    )
    if not resultado["estimacion_disponible"]:
        return {
            "version_modelo": madrid_metadata["model_version"],
            **resultado,
            "advertencias": madrid_metadata["limitations"],
        }
    estimate = resultado["importe_estimado_eur"]
    return {
        "version_modelo": madrid_metadata["model_version"],
        "metodologia": madrid_metadata["model_method"],
        "fuente_datos": madrid_metadata["source_dataset"],
        **resultado,
        "error_historico_mae_eur": HISTORICAL_MAE_EUR,
        "incertidumbre_marginal": {
            "radio_eur": INTERVAL_RADIUS_EUR,
            "cobertura_test_empirica_percent": (
                INTERVAL_TEST_COVERAGE_PERCENT
            ),
            "limitacion": (
                "No es un intervalo individual condicionado al servicio."
            ),
        },
        "banda_marginal_eur": {
            "inferior": round(max(0.0, estimate - INTERVAL_RADIUS_EUR), 2),
            "superior": round(estimate + INTERVAL_RADIUS_EUR, 2),
        },
        "advertencias": madrid_metadata["limitations"],
    }


app_mcp = servidor_mcp.streamable_http_app(
    streamable_http_path="/",
    host="0.0.0.0",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "sacha-aponte-modelo.onrender.com",
            "sacha-aponte-modelo.onrender.com:*",
            "127.0.0.1:*",
            "localhost:*",
        ],
        allowed_origins=[
            "https://web-omega-six-v7c2vgocas.vercel.app",
            "http://127.0.0.1:*",
            "http://localhost:*",
        ],
    ),
)
app.mount("/mcp", app_mcp)
