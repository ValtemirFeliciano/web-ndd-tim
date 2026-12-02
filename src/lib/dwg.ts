import { extrairDoPdf, normalizarDados, type Logger, type OpcoesFallbackIA, type ResultadoGemini } from "./gemini";
import type { AliasColuna, ArquivoInfo, TipoProjeto } from "../types";

export function ehArquivoDwg(arquivo: Pick<ArquivoInfo, "nome" | "mime">): boolean {
  return arquivo.mime === "application/acad" || /\.dwg$/i.test(arquivo.nome);
}

function textoParaBase64(texto: string): string {
  const bytes = new TextEncoder().encode(texto);
  let bin = "";
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin);
}

interface RespostaDwgApi {
  ok: boolean;
  modo?: string;
  completo?: boolean;
  dados?: any;
  texto_limpo?: string;
  motivo?: string;
}

/**
 * Extrai dados de um PPI em .dwg (via /api/extrair-dwg local) ou .pdf/imagem (via IA).
 * Quando o DWG é estruturado (ACAD_TABLE + carimbo), resolve localmente sem gastar API.
 */
export async function extrairArquivoPpiHibrido(
  apiKey: string,
  modelo: string,
  arquivo: ArquivoInfo,
  tipoProjeto: TipoProjeto,
  prompt: string,
  aliases: AliasColuna[],
  log: Logger,
  opcoesFallback?: OpcoesFallbackIA
): Promise<ResultadoGemini> {
  if (!ehArquivoDwg(arquivo)) {
    return extrairDoPdf(apiKey, modelo, arquivo, prompt, aliases, log, opcoesFallback);
  }

  const inicio = performance.now();
  log("info", `[DWG] Enviando "${arquivo.nome}" para o conversor local (ODA + ezdxf)…`);

  let resp: Response;
  try {
    resp = await fetch("/api/extrair-dwg", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ nome: arquivo.nome, tipo: tipoProjeto, base64: arquivo.base64 }),
    });
  } catch (e: any) {
    throw new Error(
      `Não foi possível acessar /api/extrair-dwg (${e?.message ?? e}). Para arquivos .dwg, rode o NDD Forge via servidor local (npm run dev).`
    );
  }

  let body: RespostaDwgApi;
  try {
    body = await resp.json();
  } catch {
    throw new Error(
      `Endpoint /api/extrair-dwg indisponível (HTTP ${resp.status}). Para arquivos .dwg, rode o NDD Forge via servidor local (npm run dev).`
    );
  }

  if (!resp.ok || !body.ok) {
    throw new Error(body.motivo || `Falha ao converter o DWG (HTTP ${resp.status}).`);
  }

  if (body.completo && body.dados) {
    log("ok", `[DWG] Extração determinística concluída (${body.modo}) — sem necessidade de IA.`);
    const dados = normalizarDados(body.dados, log, aliases);
    const jsonBruto = JSON.stringify(body.dados, null, 2);
    return {
      dados,
      rawRequest: `POST /api/extrair-dwg (${arquivo.nome}, tipo=${tipoProjeto})`,
      rawResponse: jsonBruto,
      modeloUsado: body.modo ?? "dwg_direto",
      tentativas: 1,
      duracaoMs: Math.round(performance.now() - inicio),
    };
  }

  if (body.texto_limpo) {
    const temChave = Boolean(apiKey.trim() || opcoesFallback?.qwenApiKey?.trim());
    if (!temChave) {
      throw new Error(
        "Este DWG tem tabela explodida (sem ACAD_TABLE) e precisa da chave da API (Gemini ou Qwen) para estruturar o texto extraído."
      );
    }
    log("info", `[DWG] Tabela explodida (${body.modo}) — enviando texto limpo do CAD (${body.texto_limpo.length} chars) para a IA estruturar…`);
    const textoBase64 = textoParaBase64(body.texto_limpo);
    const resIA = await extrairDoPdf(
      apiKey,
      modelo,
      { nome: arquivo.nome, tamanho: body.texto_limpo.length, mime: "text/plain", base64: textoBase64 },
      prompt,
      aliases,
      log,
      opcoesFallback
    );
    return {
      ...resIA,
      modeloUsado: `${body.modo}+${resIA.modeloUsado ?? modelo}`,
    };
  }

  throw new Error("O extrator DWG não retornou dados nem texto limpo.");
}
