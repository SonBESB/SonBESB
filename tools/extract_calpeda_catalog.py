"""Extrae el catalogo Calpeda NM / NMS / NM4 / NMS4 (PDF "NM_ES", ed. 09/2026) a JSON.

Fuente 1 (esta herramienta, exacta): las TABLAS "Prestaciones" (paginas 5-6, 8-10, 13-14, 16-18). Dan, por modelo y
rodete, la altura total H [m] a una lista de caudales, INCLUIDA la altura de cierre (Q = 0), y el motor (P2, kW).
Son numeros impresos por el fabricante: no se digitaliza ningun dibujo.

Fuente 2 (curvas, ver --curves): potencia, eficiencia y NPSH por rodete salen del trazo vectorial de las paginas 20-35.

Uso (herramienta de desarrollo; NO corre en la aplicacion desplegada):

    python tools/extract_calpeda_catalog.py CATALOGO.pdf --out data_sources/pump_catalog/calpeda_nm_nms.json
"""

from __future__ import annotations

import argparse
import json
import re

import pdfplumber

TABLE_PAGES = {
    5: ("NM", 2900), 6: ("NM", 2900),
    8: ("NMS", 2900), 9: ("NMS", 2900), 10: ("NMS", 2900),
    13: ("NM4", 1450), 14: ("NM4", 1450),
    16: ("NMS4", 1450), 17: ("NMS4", 1450), 18: ("NMS4", 1450),
}
NAME_RE = re.compile(r"^(NMS4|NM4|NMS|NM)\s+(\d+)\s*/\s*(\d+)\s*([A-Z]+)(?:\s*/\s*([A-Z]))?$")

SOURCE = {
    "fabricante": "Calpeda",
    "documento": "Calpeda - Electrobombas centrifugas monobloc NM, NMS, NM4, NMS4 (BNM: version en bronce). ed. 09/2026",
    "paginas_tablas": "5-6, 8-10, 13-14, 16-18 (tablas Prestaciones); curvas en 20-35",
    "normas": "EN 733 (dimensiones), UNI EN ISO 9906:2012 (tolerancias)",
    "condiciones_de_curva": "Agua limpia; 50 Hz (2900 y 1450 rpm). Tolerancias segun UNI EN ISO 9906:2012.",
    "metodo": (
        "Alturas H(Q) leidas de las TABLAS impresas del fabricante (valores exactos, no digitalizados), incluida la altura "
        "de cierre a Q = 0. Control: la fila en l/min de cada tabla debe coincidir con la de m3/h, y cada curva debe tener "
        "una forma fisica coherente."
    ),
    "rango_recomendado": (
        "Cada rodete solo tiene altura tabulada en parte de los caudales (un guion indica que no se especifica). Los puntos "
        "tabulados con Q > 0 son el rango de uso del fabricante; el valor a Q = 0 es la altura de cierre."
    ),
    "advertencia": (
        "Datos transcritos del catalogo del fabricante, pendientes de revision humana. No sustituyen la curva certificada ni "
        "la confirmacion de Calpeda para una compra."
    ),
}


def _num(text):
    if text is None:
        return None
    t = str(text).strip().replace("\n", "").replace(" ", "")
    if t in ("", "-", "–"):
        return None
    try:
        return float(t.replace(",", "."))
    except ValueError:
        return None


def lq_cell(row, c):
    return row[c] if c < len(row) and row[c] is not None else ""


def _lmin_consistent(q_m3_h: float, lmin_text: str) -> bool:
    """l/min = m3/h * 1000 / 60. El catalogo imprime algunas celdas tan apretadas que el texto se desborda
    (p. ej. 10000 sale como "1000" y 11000 como "011000"): se acepta ese artefacto (cero final perdido o cero
    inicial sobrante), pero NO un valor distinto."""
    expected = q_m3_h * 1000.0 / 60.0
    digits = re.sub(r"\D", "", lmin_text)
    if not digits:
        return True
    candidates = {float(digits), float(digits.lstrip("0") or 0), float(digits.lstrip("0") + "0") if digits.lstrip("0") else 0.0}
    return any(abs(v - expected) <= max(6.0, 0.012 * expected) for v in candidates)


def parse_table(table, page: int, family: str, rpm: int):
    """Devuelve (modelos, problemas) de una tabla de pdfplumber.

    La disposicion de columnas cambia entre tablas (segun haya columnas de tension), asi que la columna de
    "m3/h", las de kW/HP y la del nombre del modelo se ubican por su CONTENIDO, no por posicion fija.
    """
    header_idx = next((i for i, r in enumerate(table) if any(str(c).strip() == "m³/h" for c in r)), None)
    if header_idx is None:
        return [], []  # no es una tabla de prestaciones (p. ej. el grafico de "campo de aplicaciones")
    problems = []
    q_row = table[header_idx]
    label_col = next(i for i, c in enumerate(q_row) if str(c).strip() == "m³/h")
    lmin_row = table[header_idx + 1] if header_idx + 1 < len(table) else []
    q_values: dict[int, float] = {}
    for c in range(label_col + 1, len(q_row)):
        txt = str(q_row[c]).strip() if q_row[c] is not None else ""
        if txt == "0":
            q_values[c] = 0.0
        elif _num(txt) is not None:
            q_values[c] = _num(txt)
    if 0.0 not in q_values.values():
        problems.append(f"p{page}: la tabla no tiene columna Q = 0")
    # QC: l/min = m3/h * 1000 / 60 (con el redondeo del catalogo)
    for c, q in q_values.items():
        lmin = _num(lmin_row[c]) if c < len(lmin_row) else None
        if q > 0 and lmin is not None and not _lmin_consistent(q, str(lq_cell(lmin_row, c))):
            problems.append(f"p{page}: columna Q={q} m3/h no coincide con {lmin} l/min")
    kw_col = hp_col = None
    for r in table[header_idx: header_idx + 4]:
        for i, c in enumerate(r):
            if str(c).strip() == "kW":
                kw_col = i
            elif str(c).strip() == "HP":
                hp_col = i
    out = []
    for row in table[header_idx + 1:]:
        name_col = next((i for i in range(min(3, len(row))) if NAME_RE.match(str(row[i] or "").strip())), None)
        if name_col is None:
            continue
        fam, dn, size, code, rev = NAME_RE.match(str(row[name_col]).strip()).groups()
        h_by_q = {}
        for c, q in q_values.items():
            h = _num(row[c]) if c < len(row) else None
            if h is not None:
                h_by_q[q] = h
        out.append({
            "familia": fam, "dn": int(dn), "tamano": int(size), "rodete": code, "revision": rev,
            "bronce": name_col > 0 and str(row[0] or "").strip().startswith("B"),
            "motor_kw": _num(row[kw_col]) if kw_col is not None else None, "motor_hp": _num(row[hp_col]) if hp_col is not None else None,
            "pagina": page, "rpm": rpm, "h_por_q": h_by_q,
        })
    return out, problems


def check_curve(h_by_q: dict[float, float]) -> list[str]:
    """Coherencia fisica de una curva tabulada. Las alturas se imprimen redondeadas (0,1 m o menos), asi que
    se tolera ese ruido de redondeo en curvas planas."""
    pts = sorted((q, h) for q, h in h_by_q.items() if q > 0)
    issues = []
    if len(pts) < 3:
        issues.append("menos de 3 puntos con Q > 0")
        return issues
    hs = [h for _, h in pts]
    imax = hs.index(max(hs))
    tail = hs[imax:]
    noise = max(0.15, 0.003 * max(hs))
    if any(b > a + noise for a, b in zip(tail, tail[1:])):
        issues.append("la altura vuelve a subir despues de su maximo")
    if imax > len(hs) // 2:
        issues.append("el maximo de altura esta en la mitad final de la curva")
    shutoff = h_by_q.get(0.0)
    if shutoff is not None and not (0.85 * hs[0] <= shutoff <= 1.35 * max(hs)):
        issues.append("la altura de cierre es incoherente con el primer tramo tabulado")
    return issues


def extract_tables(pdf_path: str):
    rows, problems = [], []
    with pdfplumber.open(pdf_path) as pdf:
        for page, (family, rpm) in TABLE_PAGES.items():
            for table in pdf.pages[page - 1].extract_tables():
                r, p = parse_table(table, page, family, rpm)
                rows.extend(r)
                problems.extend(p)
    return rows, problems


CURVE_PAGES = range(20, 36)
ETA_TOLERANCE_PP = 3.0  # diferencia media admitida entre eta dibujada y eta derivada (puntos porcentuales)
MIN_VALIDATION_POINTS = 4


def _interp(pts, q):
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= q <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (q - x0) / (x1 - x0)
    return None


def _validate_impeller(h_points, p_curve, eta_curve, rho=1000.0, g=9.80665):
    """eta dibujada (%) vs rho*g*Q*H_tabla/P. Devuelve (diferencia media pp, n puntos, puntos aceptados)."""
    accepted, diffs = [], []
    for q, h in h_points:
        p = _interp(p_curve, q)
        e = _interp(eta_curve, q)
        if p is None or e is None or p <= 0:
            continue
        derived = 100.0 * rho * g * (q / 3600.0) * h / (p * 1000.0)
        diffs.append(abs(derived - e))
        accepted.append((q, p, e))
    if not diffs:
        return None, 0, []
    return sum(diffs) / len(diffs), len(diffs), accepted


def enrich_with_curves(pdf, groups: dict) -> dict:
    """Agrega potencia, eficiencia, NPSH y diametros desde los graficos. Devuelve estadisticas de la validacion."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import extract_calpeda_curves as C

    stats = {"bloques": 0, "rodetes_validados": 0, "rodetes_rechazados": 0, "rodetes_sin_curvas": 0, "diferencias_pp": [], "rechazos": []}
    for page_no in CURVE_PAGES:
        page = pdf.pages[page_no - 1]
        text = page.extract_text() or ""
        rpm = 2900 if "2900" in text else 1450 if "1450" in text else None
        if rpm is None:
            continue
        words = C.merge_digit_words(page.extract_words())
        for block in C.organize_blocks(C.find_charts(page)):
            title = C.block_title(words, block)
            res, problems = C.extract_block_curves(page, words, block)
            if title is None or res is None or problems:
                continue
            stats["bloques"] += 1
            dn, size = title
            if not dn.isdigit():
                continue
            fams = ("NM", "NMS") if rpm == 2900 else ("NM4", "NMS4")
            targets = [g for k, g in groups.items() if k[0] in fams and k[1] == int(dn) and k[2] == size and k[3] == rpm]
            # NPSH: NO se incorpora. Se lee del grafico, pero no tiene un control cruzado independiente (a diferencia de eta,
            # que se valida contra rho*g*Q*H/P), y subestimar el NPSH requerido llevaria a un riesgo de cavitacion.
            for g in targets:
                for imp in g["rodetes"]:
                    letter = imp["etiqueta"]
                    if res["diam"].get(letter):
                        imp["diametro_mm"] = res["diam"][letter]
                    h_pts = [(pt["q_m3_h"], pt["h_m"]) for pt in imp["puntos"]]
                    # Se prueban TODAS las parejas (curva de potencia, curva de eficiencia) del bloque y se acepta la que
                    # cumple la fisica con la altura EXACTA de la tabla: eta_dibujada = rho g Q H / P.
                    tr = res.get("_tracks", {})
                    best = None
                    for p_c in tr.get("P", []):
                        for e_c in tr.get("ETA", []):
                            diff, n, accepted = _validate_impeller(h_pts, p_c, e_c)
                            if diff is not None and n >= MIN_VALIDATION_POINTS and (best is None or diff < best[0]):
                                best = (diff, n, accepted)
                    if best is None:
                        stats["rodetes_sin_curvas"] += 1
                        continue
                    diff, n, accepted = best
                    if diff > ETA_TOLERANCE_PP:
                        stats["rodetes_rechazados"] += 1
                        stats["rechazos"].append((g["modelo"], letter, round(diff, 1), n))
                        continue
                    by_q = {q: (p, e) for q, p, e in accepted}
                    for pt in imp["puntos"]:
                        if pt["q_m3_h"] in by_q:
                            pt["p2_kw"] = round(by_q[pt["q_m3_h"]][0], 3)
                            pt["eta_pct"] = round(by_q[pt["q_m3_h"]][1], 1)
                    imp["control_eficiencia_pp"] = round(diff, 2)
                    stats["rodetes_validados"] += 1
                    stats["diferencias_pp"].append(diff)
    return stats


def build_catalog(pdf_path: str, with_curves: bool = True) -> dict:
    rows, problems = extract_tables(pdf_path)
    # pdfplumber devuelve algunas tablas (paginas 9, 10, 17, 18) dos veces: se eliminan los duplicados EXACTOS;
    # dos filas con la misma clave pero datos distintos serian un error real y se reportan.
    unique: dict[tuple, dict] = {}
    for r in rows:
        key = (r["familia"], r["dn"], r["tamano"], r["rpm"], r["rodete"], r["revision"], r["bronce"])
        if key in unique:
            if unique[key]["h_por_q"] != r["h_por_q"] or unique[key]["motor_kw"] != r["motor_kw"]:
                problems.append(f"p{r['pagina']}: fila repetida con datos DISTINTOS: {key}")
            continue
        unique[key] = r
    rows = list(unique.values())
    groups: dict[tuple, dict] = {}
    for r in rows:
        key = (r["familia"], r["dn"], r["tamano"], r["rpm"])
        g = groups.setdefault(key, {
            "modelo": f"{r['familia']} {r['dn']}/{r['tamano']}", "serie": r["familia"], "rpm": r["rpm"], "polos": 2 if r["rpm"] == 2900 else 4,
            "pagina": r["pagina"], "estado": "solo_curva_H", "avisos": [
                "Curva de altura exacta del catalogo; sin curva de potencia/eficiencia validada (se informa el motor del fabricante)."],
            "control_de_calidad": {}, "rodetes": [], "npsh": [],
        })
        issues = check_curve(r["h_por_q"])
        if issues:
            problems.append(f"p{r['pagina']} {r['familia']} {r['dn']}/{r['tamano']}{r['rodete']}: " + "; ".join(issues))
            continue
        pts = sorted((q, h) for q, h in r["h_por_q"].items() if q > 0)
        g["rodetes"].append({
            "etiqueta": r["rodete"], "revision": r["revision"], "bronce": r["bronce"], "diametro_mm": None,
            "motor_kw": r["motor_kw"], "motor_hp": r["motor_hp"],
            "cierre_h_m": r["h_por_q"].get(0.0),
            "rango_recomendado_m3_h": [pts[0][0], pts[-1][0]],
            "puntos": [{"q_m3_h": q, "h_m": h} for q, h in pts],
        })
    stats = None
    if with_curves:
        with pdfplumber.open(pdf_path) as pdf:
            stats = enrich_with_curves(pdf, groups)
    for g in groups.values():
        n_eta = sum(1 for r in g["rodetes"] if sum(1 for p in r["puntos"] if "eta_pct" in p) >= 3)
        if n_eta == len(g["rodetes"]):
            g["estado"], g["avisos"] = "completo", []
        elif n_eta:
            g["estado"] = "parcial"
            g["avisos"] = [f"Potencia y eficiencia validadas solo para {n_eta} de {len(g['rodetes'])} rodetes."]
        g["control_de_calidad"] = {"rodetes_con_eficiencia": n_eta, "rodetes": len(g["rodetes"])}
    models = [g for g in groups.values() if g["rodetes"]]
    cat = {"fuente": SOURCE, "modelos": models, "paginas_pendientes": [], "problemas_de_extraccion": problems}
    if stats:
        d = stats["diferencias_pp"]
        cat["control_de_curvas"] = {
            "bloques_leidos": stats["bloques"], "rodetes_validados": stats["rodetes_validados"],
            "rodetes_rechazados": stats["rodetes_rechazados"], "rodetes_sin_curvas": stats["rodetes_sin_curvas"],
            "diferencia_media_eta_pp": round(sum(d) / len(d), 2) if d else None, "diferencia_max_eta_pp": round(max(d), 2) if d else None,
            "tolerancia_pp": ETA_TOLERANCE_PP, "rechazados": stats["rechazos"][:60],
        }
    return cat


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    cat = build_catalog(args.pdf)
    n_imp = sum(len(m["rodetes"]) for m in cat["modelos"])
    print(f"{len(cat['modelos'])} modelos, {n_imp} rodetes, {len(cat['problemas_de_extraccion'])} problemas")
    if cat.get("control_de_curvas"):
        print("curvas:", {k: v for k, v in cat["control_de_curvas"].items() if k != "rechazados"})
    for p in cat["problemas_de_extraccion"]:
        print("  -", p)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(cat, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
