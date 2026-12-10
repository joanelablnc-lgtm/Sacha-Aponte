// Plantilla del agente con tu MCP (sesión 6). En Supabase, la función se llama agente-mcp.
//
// El mismo aviso por Telegram de la sesión 5 (leer, preguntar a tu modelo, decidir, redactar y
// avisar), pero los datos y las predicciones se piden a TU servidor MCP de la sesión 4: las
// mismas herramientas que usa tu asistente de código. Dos modos:
//   "fijo":   el código llama a dos herramientas de tu MCP en un orden fijo: la de buscar, una
//             vez; la de predecir, una vez por fila. La regla la aplica el código y Gemini solo
//             escribe la entrada. Es el hito mínimo.
//   "agente": Gemini decide qué herramienta pide, en un bucle con límite de vueltas, y escribe
//             el aviso entero. Es el hito completo.
//
// Lo que cambias está arriba, en los seis bloques "CAMBIA AQUÍ": sobre todo, los nombres de tus
// herramientas. Viene rellena con Pisos Madrid, el proyecto del docente, y funciona tal cual
// contra su MCP. Lo de debajo de "NO HACE FALTA TOCAR NADA" es igual para todos; ahí está el
// cliente MCP de unas 40 líneas (léelo: es todo lo que hace falta para hablar con un MCP).
//
// Secretos (panel de Supabase, Edge Functions, Secrets). Ninguna clave va en este archivo.
//   Obligatorios: AGENTE_TOKEN, TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID (los de la sesión 5),
//                 MCP_URL (la de tu MCP, acabada en /mcp) y MCP_TOKEN (el MCP_TOKEN de tu Render).
//   Opcionales:   GEMINI_API_KEY (sin ella, el modo fijo sale con una plantilla y el agente no
//                 funciona) y GEMINI_MODEL (por defecto gemini-3.5-flash-lite). Cambiar el
//                 secreto GEMINI_MODEL es cambiar de modelo: no hace falta volver a desplegar.
// Se despliega SIN verificación de JWT: la puerta es AGENTE_TOKEN.
//
// Cómo se llama: POST con la cabecera "Authorization: Bearer <AGENTE_TOKEN>" y un cuerpo opcional:
//   - {"modo": "agente"} o {"modo": "fijo"}: el modo de esta llamada (sin él, el de MODO);
//   - {"sin_enviar": true}: no manda nada a Telegram y devuelve el texto;
//   - {"segundo_plano": true}: contesta 202 al momento y trabaja después (así lo llama el cron).
//   Se combinan: {"modo": "agente", "sin_enviar": true}
// Cada ejecución deja en Logs una línea {"modo", "modelo", "herramientas", "segundos", ...}; en
// modo agente, además, una línea por vuelta con lo que pide Gemini.

type Fila = Record<string, any>;
type Modo = "fijo" | "agente";

// =====================================================================================
// CAMBIA AQUÍ (1 de 6): el modo por defecto. "fijo" es el hito mínimo; "agente", el completo.
// Para probar el otro sin desplegar de nuevo, llama con {"modo": "agente"} en el cuerpo.
// =====================================================================================
const MODO = "agente" as Modo;

// CAMBIA AQUÍ (2 de 6)
const HERRAMIENTA_BUSCAR = "buscar_compras";
const ARGUMENTOS_BUSCAR = {};
const QUE_SE_MIRA = "hasta 50 compras con los filtros por defecto del MCP";

function leerFilas(resultado: any): Fila[] {
  if (resultado.error) throw new Error(resultado.error);
  return resultado.filas ?? [];
}

// CAMBIA AQUÍ (3 de 6)
const HERRAMIENTA_PREDECIR = "predecir_coste_madrid";

function aArgumentos(fila: Fila): Fila {
  const categoría = String(fila.Descripcion_categoria ?? "").trim();
  if (categoría.length < 12) throw new Error("La categoría no describe suficientemente el servicio");
  return { descripcion_servicio: categoría };
}

function leerPrediccion(resultado: any): number {
  return resultado.estimacion_disponible === true && typeof resultado.importe_estimado_eur === "number"
    ? resultado.importe_estimado_eur
    : Number.NaN;
}

// CAMBIA AQUÍ (4 de 6)
const REGLA = "el campo Importe de la compra contiene un número mayor que 0";

function esAviso(fila: Fila, _prediccion: number): boolean {
  const importe = Number(fila.Importe);
  return Number.isFinite(importe) && importe > 0;
}

function importancia(fila: Fila, _prediccion: number): number {
  return Number(fila.Importe);
}

// CAMBIA AQUÍ (5 de 6)
const NOMBRE = "Procurement Intelligence";
const QUE_SE_LEE = "compras";
const APP = "https://web-omega-six-v7c2vgocas.vercel.app";
const PIE = "Moneda del importe registrado sin confirmar. Referencia de Madrid orientativa.";
const MAX_EN_LISTA = 5;
const formatoNumero = new Intl.NumberFormat("es-ES");
const euros = new Intl.NumberFormat("es-ES", { style: "currency", currency: "EUR" });

function lineaDe(fila: Fila, prediccion: number): string {
  return String(fila.Descripcion_categoria) + ": importe registrado " + formatoNumero.format(Number(fila.Importe)) +
    ". Referencia de Madrid: " + euros.format(prediccion) + " (IVA incluido).";
}

// CAMBIA AQUÍ (6 de 6)
const CONTEXTO = "Eres el agente de Procurement Intelligence. Las compras registradas y los contratos menores " +
  "del Ayuntamiento de Madrid tienen origen distinto. La moneda de Importe está sin confirmar.";

const TAREA = "Usa buscar_compras y selecciona hasta cinco compras con Importe numérico mayor que 0, de mayor a menor, " +
  "cuya categoría describa un servicio. Usa predecir_coste_madrid con Descripcion_categoria cuando sea descriptiva. " +
  "Muestra el importe registrado y la referencia orientativa en euros con IVA por separado. Evita calcular diferencias " +
  "o porcentajes entre ambos. Si faltan datos o comparables, indícalo. Usa solo esas dos herramientas.";

const MAX_VUELTAS = 8;
const MAX_LLAMADAS = 30;
// =====================================================================================
// NO HACE FALTA TOCAR NADA DE AQUÍ PARA ABAJO
// =====================================================================================

declare const EdgeRuntime: { waitUntil(promesa: Promise<unknown>): void };
type Caso = { fila: Fila; prediccion?: number; error?: string };

const MAX_SEGUNDOS = 110; // el agente para antes de los 150 segundos que da Supabase a una función
const MODELO_POR_DEFECTO = "gemini-3.5-flash-lite";
const MODELOS_DE_RESERVA = ["gemini-2.5-flash", "gemini-flash-lite-latest"]; // si el tuyo da 503 o 429

const env = (nombre: string) => Deno.env.get(nombre) ?? "";

// Un error, en una línea y sin ningún secreto dentro (algunos errores de red llevan la URL).
function limpio(e: unknown): string {
  let texto = String(e).replace(/^Error: /, "");
  for (const secreto of [env("TELEGRAM_BOT_TOKEN"), env("MCP_TOKEN"), env("GEMINI_API_KEY"), env("AGENTE_TOKEN")]) {
    if (secreto) texto = texto.replaceAll(secreto, "***");
  }
  return texto.slice(0, 300);
}

function respuesta(datos: unknown, estado = 200) {
  return new Response(JSON.stringify(datos, null, 2) + "\n", {
    status: estado,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

const hoy = () =>
  new Intl.DateTimeFormat("es-ES", { timeZone: "Europe/Madrid", weekday: "long", day: "numeric", month: "numeric" })
    .format(new Date());

// ---------- El cliente MCP: unas 40 líneas, sin librerías ----------
// Render asigna una sesión durante initialize. Cada ejecución conserva su propia sesión.
const PISTAS: Record<number, string> = {
  401: "MCP_TOKEN no es el token de tu servidor",
  404: "¿MCP_URL acaba en /mcp?",
  421: "el servidor no acepta este nombre: revisa allowed_hosts",
};

type ClienteMcp = (metodo: string, params?: Fila) => Promise<Fila>;

async function abrirMcp(): Promise<ClienteMcp> {
  let idMcp = 0;
  let sesion: string | null = null;
  let version = "2025-03-26";

  async function mcp(metodo: string, params: Fila = {}): Promise<Fila> {
    const notificacion = metodo === "notifications/initialized";
    const id = notificacion ? undefined : ++idMcp;
    const headers = new Headers({
      "Content-Type": "application/json",
      Accept: "application/json, text/event-stream",
      Authorization: `Bearer ${env("MCP_TOKEN")}`,
    });
    if (sesion) headers.set("Mcp-Session-Id", sesion);
    if (metodo !== "initialize") headers.set("MCP-Protocol-Version", version);
    let r: Response;
    try {
      r = await fetch(env("MCP_URL"), {
        method: "POST",
        headers,
        body: JSON.stringify({ jsonrpc: "2.0", id, method: metodo, params }),
        signal: AbortSignal.timeout(90_000), // Render gratis tarda casi un minuto en despertar
      });
    } catch (e) {
      throw new Error(`Tu MCP no responde (${e instanceof Error ? e.name : "error de conexión"})`);
    }
    if (notificacion && r.ok) return {};
    const texto = await r.text();
    if (!r.ok) throw new Error(`Tu MCP respondió ${r.status} (${PISTAS[r.status] ?? texto.slice(0, 150)})`);
    let mensajes: Fila[];
    try {
      mensajes = (r.headers.get("content-type") ?? "").includes("text/event-stream")
        ? texto.split(/\r?\n/).filter((l) => l.startsWith("data:")).map((l) => JSON.parse(l.slice(5)))
        : [JSON.parse(texto)];
    } catch {
      throw new Error(`Tu MCP no ha contestado en JSON: ${texto.slice(0, 120)}`);
    }
    const m = mensajes.find((x) => x.id === id);
    if (!m) throw new Error(`Tu MCP no ha contestado a ${metodo}`);
    if (m.error) throw new Error(`Tu MCP dice: ${m.error.message}`);
    if (metodo === "initialize") sesion = r.headers.get("Mcp-Session-Id");
    return m.result;
  }

  const inicial = await mcp("initialize", {
    protocolVersion: version,
    capabilities: {},
    clientInfo: { name: "procurement-intelligence", version: "1.0.0" },
  });
  if (typeof inicial.protocolVersion !== "string") throw new Error("El MCP omitió la versión del protocolo");
  version = inicial.protocolVersion;
  await mcp("notifications/initialized");
  return mcp;
}

// Llama a una herramienta y devuelve su respuesta ya leída: JSON si lo es; si no, el texto.
// Apunta su nombre en "usadas": de ahí sale la línea de Logs.
async function llamarHerramienta(mcp: ClienteMcp, nombre: string, argumentos: Fila, usadas: string[]): Promise<any> {
  usadas.push(nombre);
  const r = await mcp("tools/call", { name: nombre, arguments: argumentos });
  const texto = (r.content ?? []).map((c: Fila) => c.text ?? "").join("");
  if (r.isError) throw new Error(`${nombre} dio error: ${texto.slice(0, 300)}`);
  try {
    return JSON.parse(texto);
  } catch {
    return r.structuredContent ?? texto;
  }
}

// ---------- Gemini, con modelos de reserva ----------
// Si el modelo pedido da 503 (saturado), 429 (cuota) o 404 (no existe), prueba el siguiente.
// Devuelve también qué modelo ha contestado: es el que sale en Logs.
async function gemini(cuerpo: Fila, preferido = ""): Promise<Fila> {
  if (!env("GEMINI_API_KEY")) throw new Error("falta el secreto GEMINI_API_KEY");
  const modelos = [...new Set([preferido || env("GEMINI_MODEL") || MODELO_POR_DEFECTO, ...MODELOS_DE_RESERVA])];
  const fallos: string[] = [];
  for (const modelo of modelos) {
    let r: Response;
    try {
      r = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${modelo}:generateContent`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "x-goog-api-key": env("GEMINI_API_KEY") },
        body: JSON.stringify(cuerpo),
        signal: AbortSignal.timeout(40_000),
      });
    } catch {
      fallos.push(`${modelo}: sin respuesta`);
      continue;
    }
    if (r.ok) return { ...(await r.json()), modelo };
    const motivo = (await r.json().catch(() => ({})))?.error?.message ?? ""; // "API key not valid", por ejemplo
    fallos.push(`${modelo}: ${r.status} ${String(motivo).slice(0, 100)}`.trim());
    if (![404, 429, 500, 503].includes(r.status)) break; // otro error no se arregla cambiando de modelo
  }
  throw new Error(`Gemini no responde (${fallos.join(", ")})`);
}

const textoDe = (contenido: Fila) =>
  (contenido?.parts ?? []).map((p: Fila) => p.text ?? "").join("").trim()
    .replace(/\*\*/g, "").replace(/^#+\s*/gm, ""); // por si se le escapa algo de Markdown

// ---------- Modo fijo: el código elige el orden ----------
async function predecir(mcp: ClienteMcp, fila: Fila, usadas: string[]): Promise<Caso> {
  try {
    const prediccion = leerPrediccion(await llamarHerramienta(mcp, HERRAMIENTA_PREDECIR, aArgumentos(fila), usadas));
    if (typeof prediccion !== "number" || !Number.isFinite(prediccion)) {
      return { fila, error: `la respuesta de ${HERRAMIENTA_PREDECIR} no trae el número que espera leerPrediccion` };
    }
    return { fila, prediccion };
  } catch (e) {
    const pista = e instanceof TypeError ? " (revisa aArgumentos y leerPrediccion, bloque 3)" : "";
    return { fila, error: limpio(e) + pista };
  }
}

async function flujoFijo(mcp: ClienteMcp, usadas: string[], nombres: string[]) {
  const falta = [HERRAMIENTA_BUSCAR, HERRAMIENTA_PREDECIR].find((n) => !nombres.includes(n));
  if (falta) throw new Error(`Tu MCP no tiene la herramienta ${falta}; tiene: ${nombres.join(", ")} (bloques 2 y 3)`);

  // Paso 1: la herramienta de buscar, una vez.
  const filas = leerFilas(await llamarHerramienta(mcp, HERRAMIENTA_BUSCAR, ARGUMENTOS_BUSCAR, usadas));

  // Paso 2: la de predecir, una vez por fila, de cinco en cinco (sin ahogar al Render gratis).
  const casos: Caso[] = [];
  for (let i = 0; i < filas.length; i += 5) {
    casos.push(...await Promise.all(filas.slice(i, i + 5).map((f) => predecir(mcp, f, usadas))));
  }
  const fallidos = casos.filter((c) => c.error);
  if (filas.length && fallidos.length === filas.length) {
    throw new Error(`${HERRAMIENTA_PREDECIR} no ha predicho ninguna fila (${fallidos[0].error})`);
  }

  // Paso 3: decidir. La regla la aplica el código, nunca el LLM.
  const avisos = casos
    .filter((c) => c.prediccion !== undefined && esAviso(c.fila, c.prediccion))
    .sort((a, b) => importancia(b.fila, b.prediccion!) - importancia(a.fila, a.prediccion!));
  const cuentas = { filas: filas.length, avisos: avisos.length, sin_prediccion: fallidos.length };

  // Paso 4: redactar. Gemini escribe la entrada; la lista, el código.
  const nota = fallidos.length ? `Ojo: ${fallidos.length} de ${filas.length} sin predicción (${fallidos[0].error}).` : "";
  const juntar = (...partes: string[]) => partes.filter(Boolean).join("\n\n");
  if (filas.length === 0) {
    return { texto: `Hoy no hay nada que mirar: ${HERRAMIENTA_BUSCAR} no ha devuelto filas (${QUE_SE_MIRA}).`, modelo: "plantilla", ...cuentas };
  }
  if (avisos.length === 0) {
    const texto = `Hoy no hay avisos: he mirado ${QUE_SE_MIRA} y ningún caso cumple la regla (${REGLA}).`;
    return { texto: juntar(texto, nota), modelo: "plantilla", ...cuentas };
  }
  const lista = avisos.slice(0, MAX_EN_LISTA).map((c, i) => `${i + 1}. ${lineaDe(c.fila, c.prediccion!)}`);
  if (avisos.length > MAX_EN_LISTA) lista.push(`Y ${avisos.length - MAX_EN_LISTA} más.`);
  const datos = `Mirados: ${QUE_SE_MIRA} (${filas.length} ${QUE_SE_LEE}). Cumplen la regla (${REGLA}): ` +
    `${avisos.length}. El primero: ${lineaDe(avisos[0].fila, avisos[0].prediccion!)}`;

  let entrada: string;
  let modelo: string;
  let sin_gemini: string | undefined;
  try {
    const d = await gemini({
      contents: [{
        role: "user",
        parts: [{
          text: `${CONTEXTO} Escribe una o dos frases, en español de España, para abrir el aviso de hoy. ` +
            "Tono cercano y concreto. Usa solo estos datos, no inventes cifras, no repitas la lista, " +
            "sin emojis ni formato:\n" + datos,
        }],
      }],
    });
    entrada = textoDe(d.candidates?.[0]?.content).slice(0, 400);
    if (!entrada) throw new Error("Gemini no devolvió texto");
    modelo = d.modelo;
  } catch (e) {
    // Si Gemini falla, el aviso sale igual: con una plantilla. El motivo va a Logs.
    entrada = `Hoy he mirado ${QUE_SE_MIRA} y ${avisos.length} ${avisos.length === 1 ? "cumple" : "cumplen"} ` +
      `la regla: ${REGLA}.`;
    modelo = "plantilla";
    sin_gemini = limpio(e);
  }
  return { texto: juntar(entrada, lista.join("\n"), nota), modelo, sin_gemini, ...cuentas };
}

// ---------- Modo agente: Gemini elige el orden ----------
// Gemini quiere las herramientas en su formato: se traducen las de tu MCP (lo que da
// tools/list), quedándose con lo que Gemini entiende seguro ("texto o null" pasa a "texto").
function paraGemini(esquema: Fila = {}): Fila {
  const base = esquema.anyOf?.find((x: Fila) => x.type !== "null") ?? esquema;
  const s: Fila = {};
  for (const k of ["type", "description", "enum", "required"]) if (base[k] ?? esquema[k]) s[k] = base[k] ?? esquema[k];
  if (base.items) s.items = paraGemini(base.items);
  if (base.properties) {
    s.properties = Object.fromEntries(Object.entries(base.properties).map(([k, v]) => [k, paraGemini(v as Fila)]));
  }
  return s;
}

const SISTEMA = () =>
  `${CONTEXTO}\nTrabajas solo: lo que escribas al final se manda tal cual por Telegram.\n` +
  "Tus herramientas son las de un servidor MCP: úsalas para todo. Toda cifra sale de una herramienta; " +
  "nunca inventes ni redondees a ojo.\n" +
  "Escribe en español de España, en texto plano (sin Markdown, sin asteriscos, sin almohadillas), " +
  "12 líneas como mucho.\n" +
  `Hoy es ${hoy()}.`;

async function agente(mcp: ClienteMcp, herramientas: Fila[], usadas: string[], hasta: number) {
  const funciones = herramientas.map((h) => ({
    name: h.name,
    description: String(h.description ?? "").slice(0, 1000),
    parameters: paraGemini(h.inputSchema ?? { type: "object", properties: {} }),
  }));
  const contents: Fila[] = [{ role: "user", parts: [{ text: TAREA }] }];
  let modelo = "";
  for (let vuelta = 1; vuelta <= MAX_VUELTAS; vuelta++) {
    if (Date.now() > hasta) {
      return { texto: `Me he quedado sin tiempo (${MAX_SEGUNDOS} s) antes de terminar.`, vueltas: vuelta - 1, modelo, termino: false };
    }
    const d = await gemini({
      systemInstruction: { parts: [{ text: SISTEMA() }] },
      contents,
      tools: [{ functionDeclarations: funciones }],
      generationConfig: { temperature: 0.2 },
    }, modelo);
    modelo = d.modelo;
    const contenido = d.candidates?.[0]?.content;
    if (!contenido?.parts?.length) throw new Error(`Gemini no ha contestado nada en la vuelta ${vuelta}`);
    contents.push(contenido); // tal cual: Gemini 3 necesita sus firmas de vuelta

    const pedidas = contenido.parts.filter((p: Fila) => p.functionCall);
    if (!pedidas.length) return { texto: textoDe(contenido).slice(0, 3000), vueltas: vuelta, modelo, termino: true };

    console.log(JSON.stringify({ vuelta, pide: enOrden(pedidas.map((p: Fila) => p.functionCall.name)) }));
    const respuestas = await Promise.all(pedidas.map(async (p: Fila) => {
      const { name, args, id } = p.functionCall;
      let resultado: any;
      if (usadas.length >= MAX_LLAMADAS) {
        resultado = { error: `Límite de ${MAX_LLAMADAS} llamadas alcanzado: escribe ya el aviso con lo que tienes.` };
      } else {
        try {
          resultado = await llamarHerramienta(mcp, name, args ?? {}, usadas);
        } catch (e) {
          resultado = { error: limpio(e) }; // el error vuelve a Gemini: puede corregirse
        }
      }
      return { functionResponse: { name, ...(id ? { id } : {}), response: { resultado } } };
    }));
    contents.push({ role: "user", parts: respuestas });
  }
  return { texto: `Me he quedado sin vueltas (${MAX_VUELTAS}) antes de terminar.`, vueltas: MAX_VUELTAS, modelo, termino: false };
}

// ---------- Avisar ----------
async function enviarTelegram(texto: string) {
  let r: Response;
  try {
    r = await fetch(`https://api.telegram.org/bot${env("TELEGRAM_BOT_TOKEN")}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: env("TELEGRAM_CHAT_ID"),
        text: texto.slice(0, 4000), // Telegram corta en 4096 caracteres
        link_preview_options: { is_disabled: true },
      }), // texto plano: sin parse_mode, un asterisco no rompe nada
      signal: AbortSignal.timeout(20_000),
    });
  } catch (e) {
    throw new Error(`Telegram no responde (${limpio(e)})`);
  }
  const d = await r.json().catch(() => ({}));
  if (!r.ok || !d.ok) throw new Error(`Telegram respondió ${r.status}: ${d.description ?? "sin detalle"}`);
}

// Render gratis se duerme: antes de nada, se despierta el servicio de tu MCP (su /health).
async function despertarMcp(): Promise<number> {
  const inicio = Date.now();
  try {
    const r = await fetch(new URL("/health", env("MCP_URL")), { signal: AbortSignal.timeout(90_000) });
    await r.body?.cancel();
  } catch { /* si no hay /health, ya lo dirá la primera llamada al MCP */ }
  return Math.round((Date.now() - inicio) / 1000);
}

// ["buscar_X", "predecir_Y", "predecir_Y"] se escribe ["buscar_X", "predecir_Y x2"].
function enOrden(usadas: string[]): string[] {
  const salida: string[] = [];
  for (const n of usadas) {
    const ultima = salida.at(-1) ?? "";
    if (ultima === n || ultima.startsWith(`${n} x`)) {
      const veces = ultima === n ? 1 : Number(ultima.split(" x")[1]);
      salida[salida.length - 1] = `${n} x${veces + 1}`;
    } else salida.push(n);
  }
  return salida;
}

// ---------- El trabajo entero ----------
async function trabajo(modoPedido: Modo, sinEnviar: boolean) {
  const inicio = Date.now();
  const usadas: string[] = [];
  let paso = "despertar tu MCP";
  let modo: string = modoPedido;
  try {
    const despertar_s = await despertarMcp();
    paso = "inicializar la sesión de tu MCP";
    const mcp = await abrirMcp();
    paso = "leer las herramientas de tu MCP (tools/list)";
    const herramientas: Fila[] = (await mcp("tools/list")).tools ?? [];
    const nombres = herramientas.map((h) => h.name);
    if (!nombres.length) throw new Error("Tu MCP no tiene ninguna herramienta");

    let cuerpo: string;
    let modelo: string;
    let extra: Fila;
    if (modoPedido === "agente") {
      paso = "el agente";
      try {
        const a = await agente(mcp, herramientas, usadas, inicio + MAX_SEGUNDOS * 1000);
        cuerpo = a.texto;
        modelo = a.modelo;
        extra = { vueltas: a.vueltas, termino: a.termino };
      } catch (e) {
        // Si el agente no puede (Gemini caído, por ejemplo), el aviso sale en modo fijo y lo dice.
        paso = "el flujo fijo (el agente falló)";
        // Si el flujo fijo tampoco puede, se dicen los dos motivos (si no, el del agente se perdería).
        const fijo = await flujoFijo(mcp, usadas, nombres).catch((e2) => {
          throw new Error(`el agente falló (${limpio(e).slice(0, 160)}) y el flujo fijo tampoco pudo (${limpio(e2).slice(0, 160)})`);
        });
        const { texto, modelo: m, ...cuentas } = fijo;
        cuerpo = `${texto}\n\n(El agente no ha podido: ${limpio(e).slice(0, 120)}. Este aviso es el del flujo fijo.)`;
        modelo = m;
        modo = "fijo, porque el agente falló";
        extra = { ...cuentas, error_del_agente: limpio(e) };
      }
    } else {
      paso = "el flujo fijo";
      const { texto, modelo: m, ...cuentas } = await flujoFijo(mcp, usadas, nombres);
      cuerpo = texto;
      modelo = m;
      extra = cuentas;
    }

    const segundos = Math.round((Date.now() - inicio) / 1000);
    const texto = `${NOMBRE}, ${hoy()}\n\n${cuerpo}\n\n` +
      `Modo ${modo}, con ${modelo || "ningún modelo"}: ${usadas.length} llamadas a tu MCP ` +
      `(${enOrden(usadas).join(", ")}), ${segundos} s.\n${PIE} Más en ${APP}`;
    if (!sinEnviar) {
      paso = "enviar";
      await enviarTelegram(texto);
    }
    const resultado = {
      ok: true,
      modo,
      modelo,
      modelo_pedido: env("GEMINI_MODEL") || MODELO_POR_DEFECTO,
      herramientas: enOrden(usadas),
      llamadas_mcp: usadas.length,
      ...extra,
      enviado: !sinEnviar,
      despertar_mcp_s: despertar_s,
      segundos: Math.round((Date.now() - inicio) / 1000),
      texto: sinEnviar ? texto : undefined,
    };
    console.log(JSON.stringify({ ...resultado, texto: undefined }));
    return resultado;
  } catch (e) {
    const resultado: Fila = {
      ok: false, modo, paso, error: limpio(e), herramientas: enOrden(usadas),
      segundos: Math.round((Date.now() - inicio) / 1000),
    };
    // Siempre manda algo: un agente callado no se distingue de uno roto.
    if (!sinEnviar) {
      await enviarTelegram(`${NOMBRE}, ${hoy()}\n\nHoy no ha salido el aviso: ha fallado "${paso}" (${resultado.error}).`)
        .then(() => (resultado.aviso_del_fallo = "enviado"))
        .catch((t) => (resultado.aviso_del_fallo = `no enviado: ${limpio(t)}`));
    }
    console.error(JSON.stringify(resultado));
    return resultado;
  }
}

Deno.serve(async (req) => {
  // La puerta: sin el token, nadie dispara el agente (tampoco desde el navegador).
  if (!env("AGENTE_TOKEN")) return respuesta({ error: "Falta el secreto AGENTE_TOKEN en la función" }, 500);
  if (req.headers.get("authorization") !== `Bearer ${env("AGENTE_TOKEN")}`) {
    return respuesta({ error: "Falta el token o no es el bueno" }, 401);
  }
  if (req.method !== "POST") return respuesta({ error: "Usa POST" }, 405);

  const cuerpo = (await req.json().catch(() => null)) ?? {};
  if (Object.hasOwn(cuerpo, "descripcion_servicio")) {
    const descripcion = typeof cuerpo.descripcion_servicio === "string" ? cuerpo.descripcion_servicio.trim() : "";
    if (cuerpo.sin_enviar !== true || descripcion.length < 12) {
      return respuesta({ error: "Indica una descripción de al menos 12 caracteres y sin_enviar: true" }, 400);
    }
    if (!env("MCP_URL") || !env("MCP_TOKEN")) {
      return respuesta({ error: "Falta configurar la conexión con el MCP" }, 500);
    }
    const herramientas: string[] = [];
    try {
      await despertarMcp();
      const mcp = await abrirMcp();
      const resultado = await llamarHerramienta(mcp, HERRAMIENTA_PREDECIR, { descripcion_servicio: descripcion }, herramientas);
      if (typeof resultado?.estimacion_disponible !== "boolean") {
        return respuesta({ ok: false, error: "Respuesta de estimación inválida", herramientas, enviado: false }, 502);
      }
      return respuesta({ ok: true, resultado, herramientas, enviado: false });
    } catch {
      return respuesta({ ok: false, error: "Falló la consulta al MCP", herramientas, enviado: false }, 502);
    }
  }
  const modo = cuerpo.modo ?? MODO;
  if (modo !== "fijo" && modo !== "agente") return respuesta({ error: 'El modo es "fijo" o "agente"' }, 400);
  const sinEnviar = Boolean(cuerpo.sin_enviar);

  const necesarios = ["MCP_URL", "MCP_TOKEN", ...(sinEnviar ? [] : ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"])];
  const faltan = necesarios.filter((n) => !env(n));
  if (faltan.length) return respuesta({ error: `Faltan estos secretos: ${faltan.join(", ")}` }, 500);

  if (cuerpo.segundo_plano) {
    EdgeRuntime.waitUntil(trabajo(modo, false));
    return respuesta({ ok: true, en_marcha: true, modo }, 202);
  }
  const resultado = await trabajo(modo, sinEnviar);
  return respuesta(resultado, resultado.ok ? 200 : 502);
});
