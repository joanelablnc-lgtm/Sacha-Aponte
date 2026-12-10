declare const EdgeRuntime: { waitUntil(task: Promise<unknown>): void };

const webOrigin = "https://procurement-intelligence-ai.vercel.app";
const money = new Intl.NumberFormat("es-ES", { style: "currency", currency: "EUR" });
const alternativesTitle = "Opciones y contratos de menor importe";
const suppliersTitle = "Proveedores con contratos similares";
const productionTitle = "Coste interno de fotografía con IA";

interface UpdateMessage {
  message_id: number;
  date: number;
  text?: string;
  chat: { id: number; type: string };
  from?: { id: number; is_bot: boolean };
  reply_to_message?: UpdateMessage;
}

interface Contract {
  descripcion: string;
  importe_adjudicado_eur_iva_incluido: number;
  registration_id: string;
  fuente: string;
}

interface Alternative {
  description: string;
  importe_estimado_eur: number;
  scope: string;
}

function verifiedReply(message: UpdateMessage, botToken: string): string {
  const previous = message.reply_to_message;
  return previous?.from?.is_bot && String(previous.from.id) === botToken.split(":")[0]
    ? previous.text ?? ""
    : "";
}

async function replyText(question: string, previous: string): Promise<string> {
  const base = Deno.env.get("SUPABASE_URL");
  if (!base) throw new Error("Falta la URL del agente");
  const response = await fetch(new URL("/functions/v1/agente-web", base), {
    method: "POST",
    headers: { Origin: webOrigin, "Content-Type": "application/json" },
    body: JSON.stringify({ descripcion_servicio: question,
      contexto: previous.startsWith(productionTitle) ? "coste_produccion_fotografia_ia" : undefined }),
    signal: AbortSignal.timeout(125_000),
  });
  if (!response.ok) throw new Error("El agente no pudo completar la consulta");
  const result = await response.json();
  switch (result.tipo) {
    case "estimacion": {
      const estimate = result.estimacion_disponible
        ? `Estimación orientativa: ${money.format(result.importe_estimado_eur)} con IVA, con ${result.numero_comparables} contratos comparables.`
        : "No hay suficientes contratos comparables para estimar el coste.";
      const cheaper = (result.referencias_menor_importe ?? []).map((r: Contract) =>
        `• ${r.descripcion} · ${money.format(r.importe_adjudicado_eur_iva_incluido)} con IVA · registro ${r.registration_id} · ${r.fuente}`);
      const alternatives = (result.alternativas ?? []).map((r: Alternative) =>
        `• ${r.description}: ${money.format(r.importe_estimado_eur)} con IVA. Alcance distinto. ${r.scope}`);
      const suppliers = (result.proveedores ?? []).map((r: Contract & { razon_social: string }) =>
        `• ${r.razon_social} · registro ${r.registration_id} · ${r.fuente}`);
      return [estimate, `Herramienta MCP: ${result.herramienta}`,
        `${alternativesTitle}\n${[...cheaper, ...alternatives].join("\n") || "Sin opciones más económicas verificadas."}`,
        `${suppliersTitle}\n${suppliers.join("\n") || "Sin adjudicatarios verificados."}`,
        "Los importes son históricos y orientativos. Puedes responder a este mensaje para preguntar por las alternativas o los proveedores."].join("\n\n");
    }
    case "alternativas":
    case "proveedores": {
      const title = result.tipo === "alternativas" ? alternativesTitle : suppliersTitle;
      return previous.split("\n\n").find((section) => section.startsWith(`${title}\n`))
        ?? "Responde directamente al mensaje que contiene la última estimación o indica el servicio en tu pregunta.";
    }
    case "fuente":
      return "Las estimaciones usan la mediana de contratos menores comparables publicados por el Ayuntamiento de Madrid.";
    case "coste_produccion_fotografia_ia":
      return `${productionTitle}\nResponde a este mensaje con el número de fotos, las horas, la tarifa por hora y los gastos directos. Por ejemplo: 10 fotos, 2 horas a 35 euros por hora y 8 euros en créditos.`;
    case "calculo_produccion_fotografia_ia":
      return `Con tus datos, el coste directo es ${money.format(result.total_eur)} en total y ${money.format(result.unidad_eur)} por imagen final.`;
    case "aclarar_fotografia_ia":
      return "¿Quieres calcular cuánto le cuesta a tu estudio producir las fotos con IA o cuánto cuesta contratar a un proveedor?";
    case "fotografia_ia_sin_comparables":
      return "Los contratos encontrados no son suficientemente comparables para estimar el precio de contratar fotografía con IA.";
    case "coste_produccion":
      return "Para calcular el coste interno, indica qué quieres producir, las horas de trabajo, la tarifa y los gastos directos.";
    default:
      return "Describe el servicio que quieres estimar. Por ejemplo: ¿Cuánto cuesta el mantenimiento de climatización de una oficina?";
  }
}

async function answer(message: UpdateMessage, token: string, question: string) {
  let text: string;
  try {
    text = await replyText(question, verifiedReply(message, token));
  } catch {
    text = "No he podido completar la consulta. Inténtalo de nuevo en unos segundos.";
  }

  try {
    const response = await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: message.chat.id, text: text.slice(0, 4000),
        reply_parameters: { message_id: message.message_id }, link_preview_options: { is_disabled: true } }),
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) console.error("Telegram rechazó la respuesta", response.status);
  } catch {
    console.error("No se pudo enviar la respuesta a Telegram");
  }
}

Deno.serve(async (request) => {
  if (request.method !== "POST") return new Response(null, { status: 405 });
  const secret = Deno.env.get("TELEGRAM_WEBHOOK_SECRET");
  const token = Deno.env.get("TELEGRAM_BOT_TOKEN");
  if (!secret || request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== secret) {
    return new Response(null, { status: 401 });
  }
  if (!token) return new Response(null, { status: 503 });
  const body = await request.json().catch(() => null);
  const message: UpdateMessage | undefined = body?.message;
  const question = typeof message?.text === "string" ? message.text.trim() : "";
  const activeSince = Number(Deno.env.get("TELEGRAM_ACTIVATED_AT") ?? 0);
  if (message?.chat?.type === "private" && !message.from?.is_bot &&
      message.date >= activeSince && question.length > 0 && question.length <= 500) {
    EdgeRuntime.waitUntil(answer(message, token, question));
  }
  return new Response(null, { status: 200 });
});
