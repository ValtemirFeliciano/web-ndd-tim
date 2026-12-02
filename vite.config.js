import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, join, resolve } from "node:path";

/** Middleware local para converter/extrair arquivos .dwg via Python (ODA + ezdxf). */
function dwgExtractorMiddleware(req, res, next) {
  if (req.url !== "/api/extrair-dwg" || req.method !== "POST") return next();

  const chunks = [];
  req.on("data", (chunk) => chunks.push(chunk));
  req.on("end", () => {
    let tmpDir = "";
    try {
      const body = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
      const nome = basename(String(body?.nome || "arquivo.dwg")).replace(/[^\w.\- ]+/g, "_");
      const tipo = body?.tipo === "collo" ? "collo" : "bts";
      const base64 = String(body?.base64 || "");
      if (!base64) {
        res.statusCode = 400;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify({ ok: false, motivo: "Arquivo DWG vazio." }));
        return;
      }

      tmpDir = mkdtempSync(join(tmpdir(), "ndd-dwg-"));
      const dwgPath = join(tmpDir, nome.toLowerCase().endsWith(".dwg") ? nome : `${nome}.dwg`);
      writeFileSync(dwgPath, Buffer.from(base64, "base64"));

      const scriptPath = resolve("scripts/extrair_ppi_hibrido.py");
      const proc = spawnSync("python", [scriptPath, "--dwg", dwgPath, "--tipo", tipo], {
        encoding: "utf-8",
        maxBuffer: 20 * 1024 * 1024,
        env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" },
      });

      const lastLine = (proc.stdout || "").trim().split(/\r?\n/).pop() || "";
      if (proc.status === 0 && lastLine.startsWith("{")) {
        res.statusCode = 200;
        res.setHeader("Content-Type", "application/json");
        res.end(lastLine);
        return;
      }

      res.statusCode = 500;
      res.setHeader("Content-Type", "application/json");
      res.end(
        JSON.stringify({
          ok: false,
          motivo: proc.stderr?.trim() || proc.error?.message || "Falha ao executar extrair_ppi_hibrido.py",
        })
      );
    } catch (err) {
      res.statusCode = 500;
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ ok: false, motivo: String(err?.message ?? err) }));
    } finally {
      if (tmpDir) {
        try {
          rmSync(tmpDir, { recursive: true, force: true });
        } catch {
          // ignora erro de limpeza temporária
        }
      }
    }
  });
}

function dwgPlugin() {
  return {
    name: "ndd-forge-dwg-extractor",
    configureServer(server) {
      server.middlewares.use(dwgExtractorMiddleware);
    },
    configurePreviewServer(server) {
      server.middlewares.use(dwgExtractorMiddleware);
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), dwgPlugin()],
  server: {
    host: "0.0.0.0",
    port: 3000,
    strictPort: true,
    hmr: {
      port: 3000,
    },
    proxy: {
      "/api/qwen": {
        target: "https://maas.qwencloudapi.com/compatible-mode/v1",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api\/qwen/, ""),
      },
    },
  },
});
