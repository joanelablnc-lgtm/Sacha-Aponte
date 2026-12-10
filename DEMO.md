# Demo de Procurement Intelligence

[Ver la demostración en Loom](https://www.loom.com/share/212db585d40e4469a06a95378e4b2d7e)

## Cómo probarlo

1. Abre [Pregunta al agente en la web](https://procurement-intelligence-ai.vercel.app/#agente) o el [bot de Telegram](https://t.me/sachAgentecomprasbot).
2. En Telegram, pulsa **Iniciar** y escribe en el chat privado. El bot admite cualquier cuenta de Telegram en chat privado.
3. Pregunta «¿Cuánto cuesta el mantenimiento de climatización?». La respuesta incluye el precio estimado con IVA, el número de contratos comparables y la herramienta MCP utilizada. Si Render está en reposo, la primera consulta puede tardar alrededor de un minuto.
4. En la web, puedes preguntar después «¿Qué proveedores?». En Telegram, responde directamente al mensaje que contiene la estimación para retomar esa consulta.

## Qué hace el modelo

El agente pasa la descripción a `predecir_coste_madrid`, una herramienta MCP alojada en Render. El modelo compara el texto mediante TF-IDF y calcula la mediana de hasta diez contratos de servicios similares. Requiere al menos tres comparables. Los importes históricos proceden de los [contratos menores del Ayuntamiento de Madrid](https://datos.madrid.es/dataset/300253-0-contratos-actividad-menores).

La prueba temporal de 2026 dio un error absoluto medio de 4.130,55 €. La cifra orienta un presupuesto. Las opciones de menor importe pueden tener un alcance distinto y los proveedores se muestran a partir de adjudicaciones históricas verificadas.

## Dónde está el código

- [Web](web/index.html)
- [Agente web](supabase/functions/agente-web/index.ts)
- [Agente con herramientas MCP](supabase/functions/agente-mcp/index.ts)
- [Webhook de Telegram](supabase/functions/agente-telegram/index.ts)
- [Herramientas MCP en Render](modelo/servidor_mcp.py)
