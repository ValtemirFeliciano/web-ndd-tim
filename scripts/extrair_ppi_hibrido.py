#!/usr/bin/env python3
"""
Extrator híbrido (DWG -> DXF via ODA/ezdxf, ou PDF vetorial via PyMuPDF)
para gerar o JSON DadosPPI consumido pelo NDD Forge CLI.

Saída em stdout: UMA linha JSON:
  {"ok": true, "modo": "dwg_direto", "completo": true, "dados": {...}}
  {"ok": true, "modo": "dwg_texto" | "pdf_vetorial_texto", "completo": false, "texto_limpo": "..."}
  {"ok": false, "modo": "pdf_shx_ou_escaneado" | "erro", "motivo": "..."}
"""

import argparse
import glob
import json
import os
import re
import sys
import tempfile


def find_oda_converter(explicit_path: str | None = None) -> str | None:
    if explicit_path and os.path.isfile(explicit_path):
        return explicit_path
    env_path = os.environ.get("ODA_FILE_CONVERTER", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\ODAFileConverter\ODAFileConverter.exe"),
        r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
    ]
    candidates.extend(glob.glob(r"C:\Program Files\ODA\*\ODAFileConverter.exe"))
    candidates.extend(glob.glob(r"C:\Program Files (x86)\ODA\*\ODAFileConverter.exe"))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    return None


def parse_acad_table_by_columns(tbl, y_tol: float = 0.15) -> list[dict]:
    """Extrai linhas de uma ACAD_TABLE alinhando células pela coordenada X do cabeçalho."""
    cells = []
    for ve in tbl.virtual_entities():
        if ve.dxftype() in ("TEXT", "MTEXT"):
            t = (ve.plain_text() if ve.dxftype() == "MTEXT" else ve.dxf.text).strip()
            t = re.sub(r"\s+", " ", t)
            if t:
                pos = ve.dxf.insert
                cells.append((pos.y, pos.x, t))
    if not cells:
        return []

    cells.sort(key=lambda c: (-c[0], c[1]))
    rows: list[list[tuple[float, float, str]]] = []
    for y, x, t in cells:
        if rows and abs(rows[-1][0][0] - y) <= y_tol:
            rows[-1].append((y, x, t))
        else:
            rows.append([(y, x, t)])
    for r in rows:
        r.sort(key=lambda c: c[1])

    # Localiza linha de cabeçalho
    header_idx = None
    for i, r in enumerate(rows):
        joined = " ".join(c[2] for c in r).upper()
        if "MODELO" in joined and ("AZIMUTE" in joined or "QUANT" in joined or "ALTURA" in joined):
            header_idx = i
            break
    if header_idx is None:
        return []

    header_cells = rows[header_idx]
    # Mapeia cada cabeçalho para sua coordenada X central
    col_defs: list[tuple[float, str]] = []
    for _, x, label in header_cells:
        up = label.upper()
        if "ALTURA" in up or "COTA" in up:
            col_defs.append((x, "rad_center"))
        elif "TIPO" in up:
            col_defs.append((x, "tipo_equipamento"))
        elif "MODELO" in up or "MODEL" in up:
            col_defs.append((x, "modelo"))
        elif "DIMENS" in up:
            col_defs.append((x, "dimensoes"))
        elif "AZIMUTE" in up:
            col_defs.append((x, "azimute"))
        elif "QUANT" in up or "QTD" in up:
            col_defs.append((x, "qtde"))
        elif "ARRASTO" in up and "ÁREA" not in up and "AREA" not in up:
            col_defs.append((x, "ca"))
        elif "EXPOSI" in up or "ÁREA" in up or "AREA" in up:
            # 1ª ocorrência de Área de Exposição = sem arrasto; 2ª = com arrasto
            has_sem = any(name == "aev_sem_ca" for _, name in col_defs)
            col_defs.append((x, "aev_com_ca" if has_sem else "aev_sem_ca"))
        elif "SETOR" in up:
            col_defs.append((x, "setor"))

    if not col_defs:
        return []

    equips = []
    for r in rows[header_idx + 1 :]:
        raw_texts = [c[2] for c in r]
        joined = " ".join(raw_texts).upper()
        if "TOTAL" in joined or "CARREGAMENTO" in joined:
            continue

        row_map: dict[str, list[str]] = {}
        az_x = next((cx for cx, cn in col_defs if cn == "azimute"), None)
        mod_x = next((cx for cx, cn in col_defs if cn == "modelo"), None)
        for _, x, txt in r:
            # Ignora separadores isolados 'x' de dimensões
            if txt.lower() == "x":
                continue
            # Dimensões ocupam subcolunas largas (L x W x D) entre MODELO e AZIMUTE
            if mod_x is not None and az_x is not None and (mod_x + 1.2) < x < (az_x - 0.8):
                col_name = "dimensoes"
            else:
                # Coluna mais próxima em X
                _, col_name = min(col_defs, key=lambda cd: abs(cd[0] - x))
            row_map.setdefault(col_name, []).append(txt)

        modelo = " ".join(row_map.get("modelo", [])).strip()
        tipo_eq = " ".join(row_map.get("tipo_equipamento", [])).strip()
        if not tipo_eq and not modelo:
            continue

        dims = row_map.get("dimensoes", [])
        # Se vierem 3 números -> L, W, D; se vier 1 número (diâmetro MW) -> L="-", W="-", D=dims[0]
        if len(dims) >= 3:
            comp, larg, prof = dims[0], dims[1], dims[2]
        elif len(dims) == 1:
            comp, larg, prof = "-", "-", dims[0]
        else:
            comp, larg, prof = "-", "-", "-"

        equips.append({
            "tipo_equipamento": tipo_eq,
            "modelo": "" if modelo == "-" else modelo,
            "qtde": " ".join(row_map.get("qtde", [])).strip() or "1",
            "azimute": " ".join(row_map.get("azimute", [])).strip() or "-",
            "comprimento": comp,
            "largura": larg,
            "profundidade": prof,
            "rad_center": " ".join(row_map.get("rad_center", [])).strip(),
            "aev_sem_ca": " ".join(row_map.get("aev_sem_ca", [])).strip(),
            "ca": " ".join(row_map.get("ca", [])).strip(),
            "aev_com_ca": " ".join(row_map.get("aev_com_ca", [])).strip(),
            "trecho_citado_do_pdf": " | ".join(raw_texts),
            "pagina": "DWG:Model:ACAD_TABLE",
        })
    return equips


def extract_carimbo_from_doc(doc) -> dict:
    """Busca metadados de carimbo em blocos conhecidos (FOLHA_A3, etc.) ou layouts."""
    texts: list[str] = []
    for bname in ("FOLHA_A3", "GDFGDFH5.G5"):
        blk = doc.blocks.get(bname)
        if blk:
            for e in blk:
                if e.dxftype() in ("TEXT", "MTEXT"):
                    t = (e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text).strip()
                    if t:
                        texts.append(t)
    # Complementa com textos de carimbo em qualquer bloco usado com 'FOLHA' ou 'SELO' no nome
    if not texts:
        used = {e.dxf.name for l in doc.layouts for e in l if e.dxftype() == "INSERT"}
        for bname in used:
            if any(k in bname.upper() for k in ("FOLHA", "SELO", "CARIMBO", "PRANCHA")):
                blk = doc.blocks.get(bname)
                if blk:
                    for e in blk:
                        if e.dxftype() in ("TEXT", "MTEXT"):
                            t = (e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text).strip()
                            if t:
                                texts.append(t)

    info: dict[str, str] = {}
    for t in texts:
        m_lat = re.search(r"LAT\.?:\s*([-−]?\d+[,\.]\d+|[^;\n]+?[NS])", t, re.I)
        m_lon = re.search(r"LON[G]?\.?:\s*([-−]?\d+[,\.]\d+|[^;\n]+?[WOE])", t, re.I)
        if m_lat and "latitude" not in info:
            info["latitude"] = m_lat.group(1).replace(",", ".").replace("−", "-").strip()
        if m_lon and "longitude" not in info:
            info["longitude"] = m_lon.group(1).replace(",", ".").replace("−", "-").strip()
        if "LAT" in t.upper() and "LONG" in t.upper():
            info["trecho_coord"] = t.replace("\n", " ")

        if re.search(r"[A-Z]{4,5}\d{3}", t) and ("\n" in t or "_" in t) and "site_id_detentor" not in info:
            lines = [ln.strip().rstrip("_") for ln in t.splitlines() if ln.strip()]
            if len(lines) >= 2:
                info["site_id_detentor"] = lines[0]
                info["site_id_cliente"] = lines[1]
            elif len(lines) == 1:
                info["site_id_detentor"] = lines[0]

        m_cep = re.search(r"CEP[:\s]*(\d{2}\.?\d{3}-?\d{3})", t, re.I)
        if m_cep and "cep" not in info:
            info["cep"] = m_cep.group(1).replace(".", "")

        looks_like_addr = bool(
            re.search(
                r"(RUA|AV\.?|AVENIDA|RODOVIA|ROD\.?|ESTRADA|EST\.?|TRAVESSA|ALAMEDA|FAZENDA|S[IÍ]TIO|CH[ÁA]CARA|GLEBA|LOTE|ZONA\s+RURAL|KM\s*\d|\b(?:BR|SP|MG|MS|PR|SC|RS|RJ|BA|GO|MT|PA|AC)-\d{2,3}\b)",
                t,
                re.I,
            )
            or re.search(r"[-/]\s*[A-Z]{2}\b", t)
        )
        # Evita pegar nota de rodapé de direitos autorais
        is_boilerplate = bool(re.search(r"(entrega\s+a\s+terceiros|proibidos|patentes|FORMATO\s+A3)", t, re.I))
        if looks_like_addr and not is_boilerplate and "endereco" not in info:
            addr = re.sub(r"\s+", " ", t.replace("\n", " "))
            info["endereco_raw"] = addr
            addr_clean = re.sub(r"[-,\s]*CEP[:\s]*\d{2}\.?\d{3}-?\d{3}", "", addr, flags=re.I).strip(" -")
            parts = [p.strip() for p in addr_clean.split(" - ") if p.strip()]
            # Trata "... - CIDADE/UF" transformando o último elemento em ["CIDADE", "UF"]
            if parts and re.search(r"/\s*[A-Z]{2}\s*$", parts[-1]):
                m_cuf = re.match(r"^(.*?)\s*/\s*([A-Z]{2})\s*$", parts[-1])
                if m_cuf and m_cuf.group(1).strip():
                    parts = parts[:-1] + [m_cuf.group(1).strip(), m_cuf.group(2)]
            if len(parts) >= 4 and re.fullmatch(r"[A-Z]{2}", parts[-1]):
                info["uf"] = parts[-1]
                info["cidade"] = parts[-2]
                info["bairro"] = parts[-3]
                info["endereco"] = " - ".join(parts[:-3])
            elif len(parts) == 3 and re.fullmatch(r"[A-Z]{2}", parts[-1]):
                info["uf"] = parts[-1]
                info["cidade"] = parts[-2]
                info["endereco"] = parts[0]
            else:
                m_uf = re.search(r"[-/,\s]+([A-Z]{2})\s*$", addr_clean)
                if m_uf:
                    info["uf"] = m_uf.group(1)
                info["endereco"] = addr_clean
    return info


def collect_clean_dxf_text(doc, max_chars: int = 45000) -> str:
    """Coleta textos limpos de carimbo, layouts e Modelspace para estruturacao via IA."""
    chunks: list[str] = []
    seen = set()

    def add(src: str, txt: str):
        clean = re.sub(r"\s+", " ", txt).strip()
        if not clean or clean in seen:
            return
        seen.add(clean)
        chunks.append(f"[{src}] {clean}")

    # 1. Blocos de carimbo/texto
    for bname in ("FOLHA_A3", "GDFGDFH5.G5"):
        blk = doc.blocks.get(bname)
        if blk:
            for e in blk:
                if e.dxftype() in ("TEXT", "MTEXT"):
                    add(f"CARIMBO:{bname}", e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text)

    # 2. Paperspace layouts (AT, CIVIL, etc.)
    for layout in doc.layouts:
        if layout.name == "Model":
            continue
        for e in layout:
            if e.dxftype() == "TEXT":
                add(layout.name, e.dxf.text)
            elif e.dxftype() == "MTEXT":
                add(layout.name, e.plain_text())
            elif e.dxftype() == "INSERT":
                for a in e.attribs:
                    add(f"{layout.name}:{e.dxf.name}:{a.dxf.tag}", a.dxf.text)

    # 3. Modelspace TEXT / MTEXT / ACAD_TABLE / ATTRIB
    msp = doc.modelspace()
    for e in msp:
        t = e.dxftype()
        if t == "TEXT":
            add("Model", e.dxf.text)
        elif t == "MTEXT":
            add("Model", e.plain_text())
        elif t == "INSERT":
            for a in e.attribs:
                add(f"Model:{e.dxf.name}:{a.dxf.tag}", a.dxf.text)
        elif t == "ACAD_TABLE":
            for ve in e.virtual_entities():
                if ve.dxftype() in ("TEXT", "MTEXT"):
                    add("Model:ACAD_TABLE", ve.plain_text() if ve.dxftype() == "MTEXT" else ve.dxf.text)

    text = "\n".join(chunks)
    return text[:max_chars]


def process_dwg(dwg_path: str, tipo: str, oda_path: str | None) -> dict:
    import ezdxf
    from ezdxf.addons import odafc

    oda_exe = find_oda_converter(oda_path)
    if not oda_exe:
        return {"ok": False, "modo": "erro", "motivo": "ODAFileConverter.exe nao encontrado."}
    ezdxf.options.set("odafc-addon", "win_exec_path", oda_exe)

    with tempfile.TemporaryDirectory() as tmpdir:
        dxf_path = os.path.join(tmpdir, "converted.dxf")
        odafc.convert(dwg_path, dxf_path, version="R2018", audit=True)
        doc = ezdxf.readfile(dxf_path)

    carimbo = extract_carimbo_from_doc(doc)
    msp = doc.modelspace()

    altura_ev = ""
    trecho_alt = ""
    nx_base = ""
    di_base = ""
    trecho_base = ""
    for e in msp:
        if e.dxftype() in ("TEXT", "MTEXT"):
            t = re.sub(r"\s+", " ", (e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text)).strip()
            if not altura_ev:
                m_h = re.search(r"(?:POSTE\s+MET[ÁA]LICO|TORRE\s+MET[ÁA]LICA)[^=\d]*(?:=|H=)?\s*(\d+[,\.]\d+)\s*m", t, re.I)
                if m_h:
                    altura_ev = m_h.group(1)
                    trecho_alt = t
            if not di_base:
                m_b = re.search(r"BASE\s+DE\s+(?:EQUIPAMENTOS|CONCRETO)[^\d]*(\d+[,\.]\d+\s*[xX]\s*\d+[,\.]\d+)", t, re.I)
                if m_b:
                    nx_base = "1"
                    di_base = m_b.group(1).replace(" ", "")
                    trecho_base = t

    equipamentos: list[dict] = []
    for tbl in (e for e in msp if e.dxftype() == "ACAD_TABLE"):
        rows_raw = []
        for ve in tbl.virtual_entities():
            if ve.dxftype() in ("TEXT", "MTEXT"):
                rows_raw.append((ve.dxf.insert.y, (ve.plain_text() if ve.dxftype() == "MTEXT" else ve.dxf.text).strip()))
        rows_raw.sort(key=lambda r: -r[0])
        title = rows_raw[0][1].upper() if rows_raw else ""
        if tipo == "collo" and "EXISTENTE" in title and "INSTALAR" not in title:
            continue
        equipamentos.extend(parse_acad_table_by_columns(tbl))

    has_site = bool(carimbo.get("site_id_detentor") or carimbo.get("site_id_cliente"))
    has_coords = bool(carimbo.get("latitude") and carimbo.get("longitude"))
    if equipamentos and has_site and has_coords:
        dados = {
            "site_id_cliente": carimbo.get("site_id_cliente", ""),
            "site_id_detentor": carimbo.get("site_id_detentor", ""),
            "endereco": carimbo.get("endereco", ""),
            "bairro": carimbo.get("bairro", ""),
            "cidade": carimbo.get("cidade", ""),
            "cep": carimbo.get("cep", ""),
            "uf": carimbo.get("uf", ""),
            "latitude": carimbo.get("latitude", ""),
            "longitude": carimbo.get("longitude", ""),
            "altura_ev": altura_ev,
            "nx_base": nx_base,
            "di_base": di_base,
            "trecho_citado_localizacao": f"{carimbo.get('trecho_coord', '')} | {carimbo.get('endereco_raw', '')}".strip(" |"),
            "pagina_localizacao": "DWG:CARIMBO",
            "trecho_citado_base": trecho_base,
            "pagina_base": "DWG:Model" if trecho_base else "",
            "rastreabilidade": {
                "origem_site_id": "DWG:CARIMBO",
                "origem_altura_torre": trecho_alt or "DWG:Model",
                "origem_equipamentos": "DWG:Model:ACAD_TABLE",
            },
            "equipamentos": equipamentos,
        }
        return {"ok": True, "modo": "dwg_direto", "completo": True, "dados": dados}

    texto_limpo = collect_clean_dxf_text(doc)
    return {"ok": True, "modo": "dwg_texto", "completo": False, "texto_limpo": texto_limpo}


def process_pdf_vetorial(pdf_path: str) -> dict:
    import pymupdf

    doc = pymupdf.open(pdf_path)
    pages_txt = []
    total_chars = 0
    for i, pg in enumerate(doc):
        t = (pg.get_text("text") or "").strip()
        total_chars += len(t)
        if t:
            pages_txt.append(f"=== PAGINA {i + 1} ===\n{t}")

    joined = "\n\n".join(pages_txt)
    has_lat = bool(re.search(r"LAT|°\d{2}'", joined, re.I))
    has_carr = bool(re.search(r"CARREGAMENTO|AZIMUTE|MODELO", joined, re.I))
    if total_chars >= 15000 and has_lat and has_carr:
        return {"ok": True, "modo": "pdf_vetorial_texto", "completo": False, "texto_limpo": joined[:55000]}
    return {"ok": False, "modo": "pdf_shx_ou_escaneado", "motivo": f"chars={total_chars}, lat={has_lat}, carr={has_carr}"}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--dwg", help="Caminho do arquivo .dwg")
    parser.add_argument("--pdf", help="Caminho do arquivo .pdf")
    parser.add_argument("--tipo", default="bts", choices=["bts", "collo"])
    parser.add_argument("--oda", help="Caminho opcional do ODAFileConverter.exe")
    args = parser.parse_args()

    try:
        if args.dwg and os.path.isfile(args.dwg):
            res = process_dwg(args.dwg, args.tipo, args.oda)
            print(json.dumps(res, ensure_ascii=False))
            return
        if args.pdf and os.path.isfile(args.pdf):
            res = process_pdf_vetorial(args.pdf)
            print(json.dumps(res, ensure_ascii=False))
            return
        print(json.dumps({"ok": False, "modo": "erro", "motivo": "Informe --dwg ou --pdf valido."}))
    except Exception as ex:
        print(json.dumps({"ok": False, "modo": "erro", "motivo": str(ex)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
