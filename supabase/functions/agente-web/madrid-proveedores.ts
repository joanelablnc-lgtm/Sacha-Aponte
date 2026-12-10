export interface Reference {
  registration_id: string;
  fecha_adjudicacion: string;
  descripcion: string;
  importe_adjudicado_eur_iva_incluido: number;
  similitud: number;
  fuente: string;
}

const resources = ["4", "2", "27", "26"].map((id) => {
  const file = `300253-${id}-contratos-actividad-menores-csv`;
  return `https://datos.madrid.es/dataset/300253-0-contratos-actividad-menores/resource/${file}/download/${file}.csv`;
});

function* csvRows(text: string): Generator<string[]> {
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (c === '"' && (quoted || !field)) {
      if (quoted && text[i + 1] === '"') {
        field += '"';
        i++;
      } else {
        quoted = !quoted;
      }
    } else if (!quoted && (c === ";" || c === "\n" || c === "\r")) {
      row.push(field.trim());
      field = "";
      if (c !== ";") {
        yield row;
        row = [];
        if (c === "\r" && text[i + 1] === "\n") i++;
      }
    } else {
      field += c;
    }
  }
  if (row.length || field) yield [...row, field.trim()];
}

function normalize(text: string): string {
  return text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/\s+/g, " ").trim();
}

function legalEntityNames(text: string, references: Reference[]): Map<string, string> {
  const wanted = new Map(references.map((r) => [r.registration_id, normalize(r.descripcion)]));
  const names = new Map<string, string>();
  let columns: number[] | undefined;
  for (const row of csvRows(text)) {
    if (!columns) {
      const positions = ["N. DE REGISTRO DE CONTRATO", "OBJETO DEL CONTRATO", "TIPO DE CONTRATO", "NIF ADJUDICATARIO", "RAZON SOCIAL ADJUDICATARIO"]
        .map((column) => row.indexOf(column));
      if (positions.every((index) => index >= 0)) columns = positions;
      continue;
    }
    const [id, object, type, taxId, company] = columns.map((index) => row[index] ?? "");
    if (wanted.get(id) !== normalize(object) || normalize(type) !== "servicios") continue;
    // El NIF sirve para excluir personas físicas y nunca sale de esta función.
    if (/^[A-HJNPQRSUVW][0-9]{7}[0-9A-J]$/i.test(taxId) && company) names.set(id, company);
    wanted.delete(id);
    if (!wanted.size) break;
  }
  return names;
}

export async function findSuppliers(references: Reference[]) {
  const sourceResults = await Promise.all(resources.map(async (url) => {
    const wanted = references.filter((r) => r.fuente === url);
    if (!wanted.length) return new Map<string, string>();
    try {
      const response = await fetch(url, { redirect: "error", signal: AbortSignal.timeout(8000) });
      if (!response.ok) return new Map<string, string>();
      const bytes = await response.arrayBuffer();
      if (bytes.byteLength > 12_000_000) return new Map<string, string>();
      let text: string;
      try {
        text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
      } catch {
        text = new TextDecoder("windows-1252").decode(bytes);
      }
      return legalEntityNames(text, wanted);
    } catch {
      return new Map<string, string>();
    }
  }));
  const names = new Map(sourceResults.flatMap((entries) => [...entries]));
  const unique = new Map<string, Reference & { razon_social: string }>();
  for (const reference of references) {
    const name = names.get(reference.registration_id);
    if (name && !unique.has(normalize(name))) unique.set(normalize(name), { ...reference, razon_social: name });
  }
  return [...unique.values()].slice(0, 3);
}
