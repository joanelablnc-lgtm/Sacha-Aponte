import hashlib
import json
import os
import secrets
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main


class TestMadridApi(unittest.TestCase):
    VERCEL_ORIGIN = "https://procurement-intelligence-ai.vercel.app"

    @classmethod
    def setUpClass(cls):
        cls.token = secrets.token_urlsafe(32)
        cls.token_patch = patch.dict(os.environ, {"MCP_TOKEN": cls.token})
        cls.token_patch.start()
        cls.client_context = TestClient(
            main.app,
            base_url="http://localhost:8000",
        )
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.token_patch.stop()

    def test_health_and_info_keep_legacy_model_available(self):
        health = self.client.get("/health")
        info = self.client.get("/info")

        self.assertEqual(health.status_code, 200)
        self.assertTrue(health.json()["ok"])
        self.assertEqual(
            health.json()["modelos_disponibles"],
            ["modelo.joblib", "madrid-comparable-median-v1"],
        )
        self.assertEqual(info.status_code, 200)
        self.assertIn("error_modelo_mae_eur", info.json())
        self.assertEqual(
            info.json()["modelo_experimental_madrid"]["model_version"],
            "madrid-comparable-median-v1",
        )
        artifact = Path(main.__file__).resolve().parent / (
            "modelo_madrid_baseline_v1.joblib"
        )
        self.assertEqual(
            info.json()["modelo_experimental_madrid"]["artifact_sha256"],
            hashlib.sha256(artifact.read_bytes()).hexdigest(),
        )

    def test_vercel_origin_can_read_health_info_and_predict(self):
        headers = {"Origin": self.VERCEL_ORIGIN}
        health = self.client.get("/health", headers=headers)
        info = self.client.get("/info", headers=headers)
        record = main.madrid_catalog["records"][100]
        prediction = self.client.post(
            "/predict/madrid",
            headers=headers,
            json={"descripcion_servicio": record["object_description"]},
        )

        for response in (health, info, prediction):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.headers.get("access-control-allow-origin"),
                self.VERCEL_ORIGIN,
            )
        self.assertTrue(prediction.json()["estimacion_disponible"])
        self.assertTrue(prediction.json()["referencias"])

    def test_vercel_preflight_allows_prediction_request_headers(self):
        response = self.client.options(
            "/predict/madrid",
            headers={
                "Origin": self.VERCEL_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("access-control-allow-origin"),
            self.VERCEL_ORIGIN,
        )
        self.assertIn("POST", response.headers["access-control-allow-methods"])
        self.assertIn(
            "content-type",
            response.headers["access-control-allow-headers"].casefold(),
        )

    def test_unlisted_origin_is_not_authorized(self):
        origin = "https://unautorizado.invalid"
        response = self.client.get("/info", headers={"Origin": origin})
        preflight = self.client.options(
            "/predict/madrid",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assertEqual(preflight.status_code, 400)
        self.assertNotIn(
            "access-control-allow-origin",
            preflight.headers,
        )

    def test_madrid_prediction_returns_real_comparables_and_offer_delta(self):
        real_record = main.madrid_catalog["records"][100]
        response = self.client.post("/predict/madrid", json={
            "descripcion_servicio": real_record["object_description"],
            "oferta_eur": 10000,
        })

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertTrue(result["estimacion_disponible"])
        self.assertEqual(result["numero_comparables"], 10)
        self.assertEqual(
            result["importe_estimado_eur"],
            result["importe_estimado_eur_iva_incluido"],
        )
        self.assertTrue(result["referencias"])
        self.assertEqual(
            result["comparacion_oferta"]["oferta_eur"],
            10000,
        )
        self.assertEqual(
            result["comparacion_oferta"]["desviacion_eur"],
            round(10000 - result["importe_estimado_eur"], 2),
        )
        self.assertIn("no apta", " ".join(result["advertencias"]).casefold())
        self.assertIn(
            "equivalencia técnica",
            " ".join(result["advertencias"]).casefold(),
        )

    def test_no_estimate_is_returned_without_three_similar_records(self):
        response = self.client.post("/predict", json={
            "descripcion_servicio": (
                "qzxvbnm plmoknijbuhvygctfxrdzeswa unicornio"
            ),
        })

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertFalse(result["estimacion_disponible"])
        self.assertIsNone(result["importe_estimado_eur"])
        self.assertLess(result["numero_comparables"], 3)

    def test_legacy_predict_request_and_response_are_unchanged(self):
        response = self.client.post("/predict", json={
            "cantidad": 14,
            "proveedor": "Proveedor Este",
            "categoria": "Servicios",
            "estado": "Pendiente",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.json()),
            {"prediccion_eur", "error_medio_eur"},
        )

    def test_unauthenticated_mcp_request_is_rejected(self):
        response = self.client.get("/mcp")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "Falta el token"})

    def test_wrong_mcp_token_is_rejected(self):
        response = self.client.get(
            "/mcp",
            headers={"Authorization": "Bearer token-que-no-es"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "Token incorrecto"})

    def test_authenticated_mcp_tools_call_returns_a_real_estimate(self):
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
        }
        initialize = self.client.post(
            "/mcp/",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {
                        "name": "local-integration-test",
                        "version": "1.0",
                    },
                },
            },
        )
        self.assertEqual(initialize.status_code, 200, initialize.text)
        session_id = initialize.headers.get("mcp-session-id")
        self.assertTrue(session_id)
        session_headers = {
            **headers,
            "MCP-Session-Id": session_id,
            "MCP-Protocol-Version": "2025-03-26",
        }
        listed = self.client.post(
            "/mcp/",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
            },
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        tools_result = self._rpc_response(listed)["result"]["tools"]
        self.assertIn(
            "predecir_coste_madrid",
            {tool["name"] for tool in tools_result},
        )

        real_record = main.madrid_catalog["records"][100]
        called = self.client.post(
            "/mcp/",
            headers=session_headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "predecir_coste_madrid",
                    "arguments": {
                        "descripcion_servicio": (
                            real_record["object_description"]
                        ),
                    },
                },
            },
        )
        self.assertEqual(called.status_code, 200, called.text)
        content = self._rpc_response(called)["result"]["content"]
        self.assertIn("estimacion_disponible", content[0]["text"])

    @staticmethod
    def _rpc_response(response):
        if response.headers.get("content-type", "").startswith(
            "application/json"
        ):
            return response.json()
        for line in response.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line.removeprefix("data:").strip())
        raise AssertionError(
            "La respuesta MCP no contiene un mensaje JSON: "
            + response.text
        )


if __name__ == "__main__":
    unittest.main()
