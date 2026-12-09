"""Servidor MCP del proyecto. main.py lo monta en /mcp detrás del token."""

import os
from typing import Annotated

import pandas as pd
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from madrid_baseline import (
    HISTORICAL_MAE_EUR,
    INTERVAL_RADIUS_EUR,
    INTERVAL_TEST_COVERAGE_PERCENT,
    predict as predict_madrid_baseline,
)
from modelos import madrid_catalog, madrid_metadata, metricas, pipeline
from pistas import preparar


servidor_mcp = MCPServer(
    name="compras",
    description="Herramientas de búsqueda y predicción del proyecto de compras",
)


@servidor_mcp.tool(
    name="buscar_compras",
    description=(
        "Busca compras registradas en la tabla de compras de Supabase "
        "(solo lectura, respetando RLS). Todos los filtros son opcionales y "
        "admiten texto parcial sin distinguir mayúsculas. Devuelve hasta 50 "
        "filas; el importe está en la unidad de la columna Importe, cuya "
        "moneda no está confirmada."
    ),
)
def buscar_compras(
    proveedor: Annotated[
        str,
        Field(description="Parte del nombre del proveedor, p. ej. 'limpieza'. Vacío = sin filtro."),
    ] = "",
    categoria: Annotated[
        str,
        Field(description="Parte de la descripción de la categoría de compra. Vacío = sin filtro."),
    ] = "",
    tipo_pedido: Annotated[
        str,
        Field(description="Parte del tipo de pedido (columna Tipo_pedido). Vacío = sin filtro."),
    ] = "",
    importe_minimo: Annotated[
        float,
        Field(description="Importe mínimo de la compra, en la unidad de la columna Importe."),
    ] = 0,
    importe_maximo: Annotated[
        float,
        Field(description="Importe máximo de la compra; debe ser mayor o igual que el mínimo."),
    ] = 100000,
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
    if tipo_pedido:
        tipo_columna = os.getenv("SUPABASE_STATUS_COLUMN", "Tipo_pedido")
        parametros[tipo_columna] = f"ilike.*{tipo_pedido}*"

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
    description=(
        "Modelo de práctica: predice el importe en euros de una compra con un "
        "Ridge entrenado con solo 50 filas de datos sintéticos. Su error medio "
        "es mayor que el de predecir siempre la media, así que no sirve para "
        "decidir; para servicios reales usa predecir_coste_madrid."
    ),
)
def predecir_importe(
    cantidad: Annotated[
        int,
        Field(ge=1, le=100000, description="Número de unidades compradas (1 a 100.000)."),
    ],
    proveedor: Annotated[
        str,
        Field(description="Nombre del proveedor tal como aparece en los datos de entrenamiento."),
    ],
    categoria: Annotated[
        str,
        Field(description="Categoría de la compra tal como aparece en los datos de entrenamiento."),
    ],
    estado: Annotated[
        str,
        Field(description="Estado de la compra: Entregada, Pendiente, En curso o Cancelada."),
    ],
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
        "error_prediccion_ingenua_eur": metricas["error_ingenuo_mae_eur"],
        "advertencia": "Modelo de práctica con datos sintéticos; no mejora a la predicción ingenua.",
    }


@servidor_mcp.tool(
    name="predecir_coste_madrid",
    description=(
        "Estima orientativamente el coste en euros (IVA incluido) de un "
        "servicio mediante la mediana de hasta diez contratos menores "
        "comparables del Ayuntamiento de Madrid (2021-2024). Devuelve los "
        "contratos usados, el error histórico y una banda de incertidumbre; "
        "si hay menos de tres comparables no estima. No es apto para "
        "adjudicación automática."
    ),
)
def predecir_coste_madrid(
    descripcion_servicio: Annotated[
        str,
        Field(
            description=(
                "Descripción en español del servicio que se quiere contratar, "
                "mínimo 12 caracteres, p. ej. 'Servicio de limpieza de "
                "oficinas municipales'."
            ),
        ),
    ],
) -> dict:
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
