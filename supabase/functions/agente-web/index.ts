import { findSuppliers, type Reference } from "./madrid-proveedores.ts";

const webOrigin = "https://procurement-intelligence-ai.vercel.app";
const costQuestion = /^(?:(?:hola|buenas)[,!\s]+)?(?:(?:me puedes decir|puedes decirme)\s+)?(?:cu[aá]nto\s+(?:(?:podr[ií]a|puede)\s+costar|cuesta|costar[ií]a|vale)|(?:cu[aá]l\s+(?:es|ser[ií]a)\s+)?el\s+(?:coste|costo|precio)\s+de|estima\s+(?:el\s+)?(?:coste|costo|precio)\s+de)(?:\s+|$)/i;
const sourceQuestion = /^(?:de\s+d[oó]nde\s+(?:sale|sali[oó]|viene)|c[oó]mo\s+(?:se\s+calcul[oó]|se\s+calcula|calculaste)|qu[eé]\s+(?:fuentes|contratos|comparables)|fuente(?:s)?(?:\s|$)|comparables(?:\s|$))/i;
const helpQuestion = /^(?:hola|buenas|gracias|ayuda|c[oó]mo\s+funciona|qu[eé]\s+puedes\s+hacer|para\s+qu[eé]\s+sirve)(?:\s|[,.!¡]|$)/i;
const incompleteSubject = /^(?:(?:el|la|los|las|un|una)\s+)?(?:(?:eso|esto|aquello|lo mismo|lo anterior|ese servicio|esa cifra|esa estimaci[oó]n)(?:\s|$)|servicios?$|mantenimiento$|ese$|esa$)/i;
const alternativesQuestion = /^(?:(?:qu[eé]|cu[aá]les son las|hay|dime)\s+)?(?:otras\s+opciones|alternativas|sustitutos)(?:\s+(?:para|a|del?)\s+)?/i;
const suppliersQuestion = /^(?:(?:qu[eé]|cu[aá]les son los|hay|dime|busca)\s+)?(?:proveedores|empresas)(?:\s+(?:para|de)\s+)?/i;
const photography = /\b(?:fotos?|fotograf[ií]as?|fotogr[aá]fic[oa]s?|im[aá]genes|imagen)\b/i;
const artificialIntelligence = /\b(?:i\.?a\.?|inteligencia artificial)\b/i;
const internalCost = /^(?:(?:hola|buenas)[,!\s]+)?cu[aá]nto\s+(?:(?:le|les|me|nos)\s+(?:cuesta|costar[ií]a|podr[ií]a\s+costar)|(?:cuesta|costar[ií]a)\s+(?:a\s+(?:un|una|el|la|mi|nuestro|nuestra)\b|(?:hacer|generar|producir|realizar|crear|retocar)\b))/i;
const purchase = /\b(?:contratar|externalizar|tercerizar|encargar|subcontratar|presupuesto de un proveedor|precio de mercado)\b/i;
const tool = "predecir_coste_madrid";

const commonWords = new Set("servicio servicios trabajos trabajo contrato contratacion mantenimiento servicio suministro ayuntamiento madrid instalaciones edificio edificios incluye para este esta sobre".split(" "));
const canonicalTerms: Record<string, string> = {
  termicas: "climatizacion", termica: "climatizacion", hvac: "climatizacion",
  jardines: "jardin", jardineria: "jardin", oficinas: "oficina",
  periodico: "periodica", preventivos: "preventivo", preventiva: "preventivo",
};

function serviceTerms(value: string): Set<string> {
  const normal = value.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
  const terms = normal.replace(/\baire acondicionado\b/g, "climatizacion").match(/[a-z]{4,}|\d+/g) ?? [];
  return new Set(terms.map((term) => canonicalTerms[term] ?? term).filter((term) => !commonWords.has(term)));
}

function rankReferences(description: string, references: Reference[]) {
  const wanted = [...serviceTerms(description)];
  if (!wanted.length) return [];
  const scopeTerms = /^(?:preventivo|correctiv[oa]|limpieza|poda|desbroce|revision|semanal|mensual|anual|diari[oa]|periodica|\d+)$/;
  const subject = wanted.filter((term) => !scopeTerms.test(term));
  const scope = wanted.filter((term) => scopeTerms.test(term));
  const maintenance = /\bmantenimiento\b/i.test(description);
  if (!subject.length) return [];
  return references.flatMap((reference) => {
    if (maintenance && !/\bmantenimiento\b/i.test(reference.descripcion)) return [];
    const terms = serviceTerms(reference.descripcion);
    const coverage = subject.filter((term) => terms.has(term)).length / subject.length;
    if (coverage < 0.5) return [];
    return [{ reference, coverage, scopeMatched: coverage === 1 && scope.every((term) => terms.has(term)) }];
  }).sort((a, b) => Number(b.scopeMatched) - Number(a.scopeMatched)
    || b.coverage - a.coverage || b.reference.similitud - a.reference.similitud);
}

const serviceOptions = [
  {
    matches: /\b(?:climatizaci[oó]n|aire acondicionado|hvac)\b/i,
    options: [
      { description: "Servicio de revisión y puesta a punto de instalaciones de climatización",
        scope: "Una revisión puntual si solo necesitas comprobar el estado o preparar la temporada. Excluye el seguimiento periódico." },
      { description: "Servicio integral de mantenimiento preventivo y correctivo de instalaciones de climatización",
        scope: "Incluye atención de averías además de las revisiones programadas. Comprueba qué reparaciones, materiales y tiempos de respuesta cubre." },
    ],
  },
  {
    matches: /\blimpieza\b.*\b(?:oficinas?|edificios?|instalaciones|local(?:es)?)\b/i,
    options: [
      { description: "Servicio puntual de limpieza general de oficinas",
        scope: "Una intervención para una necesidad puntual. Excluye el mantenimiento diario de las instalaciones." },
      { description: "Servicio periódico de limpieza de oficinas y zonas comunes",
        scope: "Una opción para necesidades recurrentes. Compara frecuencia, superficie y zonas incluidas." },
    ],
  },
  {
    matches: /\b(?:jardiner[ií]a|zonas verdes|jardines?)\b/i,
    options: [
      { description: "Servicio puntual de poda y desbroce de zonas verdes",
        scope: "Una intervención acotada si el objetivo es controlar vegetación. Excluye el riego y la conservación regular." },
      { description: "Servicio periódico de conservación y mantenimiento de zonas verdes",
        scope: "Una opción de continuidad. Comprueba si incluye riego, reposición de plantas y retirada de restos." },
    ],
  },
];

async function estimate(description: string, token: string, url: URL, signal: AbortSignal) {
  const response = await fetch(url, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ descripcion_servicio: description, sin_enviar: true }),
    signal,
  });
  const body = await response.json();
  const result = body?.resultado;
  if (!response.ok || body?.ok !== true || !Array.isArray(body.herramientas) ||
      !body.herramientas.includes(tool) || typeof result?.estimacion_disponible !== "boolean" ||
      (result.estimacion_disponible && (!Number.isFinite(result.importe_estimado_eur) ||
        !Number.isInteger(result.numero_comparables) || result.numero_comparables < 1))) {
    throw new Error("Respuesta de estimación inválida");
  }
  return {
    estimacion_disponible: result.estimacion_disponible,
    importe_estimado_eur: result.estimacion_disponible ? result.importe_estimado_eur : null,
    numero_comparables: result.estimacion_disponible ? result.numero_comparables : null,
    referencias: (Array.isArray(result.referencias) ? result.referencias : []) as Reference[],
  };
}

Deno.serve(async (request) => {
  if (request.headers.get("origin") !== webOrigin) {
    return new Response(null, { status: 403 });
  }

  const headers = {
    "Access-Control-Allow-Origin": webOrigin,
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Cache-Control": "no-store",
    Vary: "Origin",
  };
  const json = (body: object, status = 200) => Response.json(body, { status, headers });
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers });
  if (request.method !== "POST") return json({ error: "Usa POST." }, 405);

  // Solo las consultas con una descripción concreta llegan al MCP.
  const raw = await request.text();
  if (raw.length > 4096) return json({ error: "La solicitud es demasiado grande." }, 413);
  let description = "";
  let productionContext = false;
  try {
    const body = JSON.parse(raw);
    if (typeof body?.descripcion_servicio === "string") description = body.descripcion_servicio.trim();
    productionContext = body?.contexto === "coste_produccion_fotografia_ia";
  } catch {
    return json({ error: "La solicitud debe ser JSON válido." }, 400);
  }
  if (!description || description.length > 500) {
    return json({ error: "Escribe una consulta de hasta 500 caracteres." }, 400);
  }

  const prompt = description.normalize("NFC").replace(/\s+/g, " ")
    .replace(/[¿?]/g, " ").trim().replace(/\s+/g, " ").replace(/[.!]+$/, "");
  const isAiPhotography = photography.test(prompt) && artificialIntelligence.test(prompt);
  if (productionContext) {
    const images = prompt.match(/(?<![-\d.,])(\d{1,5})\s*(?:fotos?|im[aá]genes)\b/i);
    const labor = prompt.match(/(?<![-\d.,])(\d{1,5}(?:[.,]\d{1,2})?)\s+horas?\s+a\s+(\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|euros)(?:\s*\/\s*hora|\s+por\s+hora)?/i);
    const extras = prompt.match(/(?<![-\d.,])(\d{1,5}(?:[.,]\d{1,2})?)\s*(?:€|euros)\s+(?:en|de)\s+(?:cr[eé]ditos|herramientas|licencia|gastos|costes directos)\b/i);
    if (images && Number(images[1]) > 0 && labor && extras) {
      const amount = (value: string) => Number(value.replace(",", "."));
      const total = amount(labor[1]) * amount(labor[2]) + amount(extras[1]);
      return json({ tipo: "calculo_produccion_fotografia_ia", total_eur: total, unidad_eur: total / Number(images[1]) });
    }
    if (/^\d/.test(prompt) && /\b(?:horas?|fotos?|im[aá]genes|euros|gastos)\b/i.test(prompt)) {
      return json({ tipo: "coste_produccion_fotografia_ia" });
    }
  }
  if (isAiPhotography && !purchase.test(prompt) && internalCost.test(prompt)) {
    return json({ tipo: "coste_produccion_fotografia_ia" });
  }
  if (!purchase.test(prompt) && internalCost.test(prompt)) {
    return json({ tipo: "coste_produccion" });
  }
  const alternativeRequest = prompt.match(alternativesQuestion);
  const supplierRequest = prompt.match(suppliersQuestion);
  const match = prompt.match(costQuestion) ?? alternativeRequest ?? supplierRequest;
  if (isAiPhotography && !match && !purchase.test(prompt) &&
      !sourceQuestion.test(prompt) && !helpQuestion.test(prompt)) {
    return json({ tipo: "aclarar_fotografia_ia" });
  }
  if (match) {
    description = prompt.slice(match[0].length).replace(/^(?:el|la|los|las|un|una)\s+/i, "");
    if (alternativeRequest && (!description || incompleteSubject.test(description))) {
      return json({ tipo: "alternativas" });
    }
    if (supplierRequest && (!description || incompleteSubject.test(description))) {
      return json({ tipo: "proveedores" });
    }
  } else if (sourceQuestion.test(prompt)) {
    return json({ tipo: "fuente" });
  } else if (helpQuestion.test(prompt)) {
    return json({ tipo: "ayuda" });
  } else if (isAiPhotography && purchase.test(prompt)) {
    description = prompt;
  } else if (/[¿?]/.test(description) || /^(?:y\s|cu[aá]nto\s|qu[eé]\s|c[oó]mo\s|cu[aá]l\s|(?:repite|dime|explica|compara)(?:\s|$))/i.test(prompt)) {
    return json({ tipo: "aclaracion" });
  } else {
    description = prompt;
  }
  if (description.length < 12 || incompleteSubject.test(description)) {
    return json({ tipo: "aclaracion" });
  }
  if (match && !/^servicios?\s/i.test(description)) {
    description = `Servicio de ${description}`;
  }

  const token = Deno.env.get("AGENTE_TOKEN");
  const supabaseUrl = Deno.env.get("SUPABASE_URL");
  if (!token || !supabaseUrl) return json({ error: "El agente no está disponible." }, 503);

  try {
    const url = new URL("/functions/v1/agente-mcp", supabaseUrl);
    const options = serviceOptions.find(({ matches }) => matches.test(description))?.options ?? [];
    const [result, alternatives] = await Promise.all([
      estimate(description, token, url, AbortSignal.timeout(110_000)),
      Promise.all(options.filter((option) => option.description.toLowerCase() !== description.toLowerCase())
        .map(async (option) => {
          try {
            const { referencias: _references, ...price } = await estimate(option.description, token, url, AbortSignal.timeout(110_000));
            return { ...option, estado: price.estimacion_disponible ? "estimado" : "sin_comparables", ...price };
          } catch {
            return { ...option, estado: "no_disponible" };
          }
        })),
    ]);
    const { referencias, ...price } = result;
    if (isAiPhotography && (referencias.length < 3 || referencias.some(({ descripcion }) =>
      !photography.test(descripcion) || !artificialIntelligence.test(descripcion)
    ))) {
      return json({ tipo: "fotografia_ia_sin_comparables" });
    }
    const ranked = rankReferences(description, referencias);
    const market = price.importe_estimado_eur;
    const cheaperReferences = ranked.filter(({ reference, scopeMatched }) =>
      scopeMatched && market !== null && reference.importe_adjudicado_eur_iva_incluido < market
    ).map(({ reference }) => reference)
      .sort((a, b) => a.importe_adjudicado_eur_iva_incluido - b.importe_adjudicado_eur_iva_incluido).slice(0, 3);
    const suppliers = await findSuppliers(ranked.map(({ reference }) => reference));
    console.log(JSON.stringify({ herramienta: tool, estimacion_disponible: result.estimacion_disponible }));
    return json({
      tipo: "estimacion",
      herramienta: tool,
      ...price,
      referencias_menor_importe: cheaperReferences,
      proveedores: suppliers,
      alternativas: alternatives.filter((option) => option.estado === "estimado" &&
        market !== null && "importe_estimado_eur" in option &&
        typeof option.importe_estimado_eur === "number" && option.importe_estimado_eur < market),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "TimeoutError") {
      return json({ error: "El agente tardó demasiado en responder. Vuelve a intentarlo." }, 504);
    }
    return json({ error: "No se pudo consultar al agente." }, 502);
  }
});
