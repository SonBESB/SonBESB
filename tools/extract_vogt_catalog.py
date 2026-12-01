"""Extrae las curvas de bombas del catalogo VOGT "Serie Normalizada N / NM" (PDF vectorial).

Uso (herramienta de desarrollo; NO se ejecuta en la aplicacion desplegada):

    python tools/extract_vogt_catalog.py CATALOGO.pdf --pages 39-40 --out /tmp/prueba.json

Como funciona: las paginas de curvas (39 a 125) no son imagenes sino dibujo vectorial. Cada curva
viene troceada en tramos pequenos de trazo grueso. Aqui se (1) calibran los ejes contra las lineas
de la rejilla alineadas con los numeros impresos en los ejes, (2) se reconstruye cada curva uniendo
tramos cercanos y (3) se convierten las coordenadas de pagina a unidades fisicas. No se estima nada
"a ojo": las coordenadas son las del trazo, con el error de calibracion informado por pagina.

La eficiencia NO se lee de las curvas punteadas; se deriva como eta = rho*g*Q*H / P2 con la H y la
P2 extraidas, y se contrasta (control independiente) con los porcentajes impresos en el dibujo.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass, field

import pdfplumber

G = 9.80665
RHO_WATER = 1000.0  # el catalogo (p. 34) refiere las curvas a agua a 20 C, 1 cSt y 1000 kg/m3
THICK = 1.4  # ancho de trazo (pt) de las curvas principales; la rejilla y las isoeficiencias son mas finas
JOIN_GAP_PT = 4.5  # separacion maxima (en x) entre tramos consecutivos de una misma curva
JOIN_DY_PT = 1.6  # desviacion maxima de altura respecto de la prediccion por pendiente local


@dataclass
class Axis:
    """Calibracion lineal valor = a * coordenada + b."""
    a: float
    b: float
    max_residual_pt: float
    n_labels: int

    def value(self, coord: float) -> float:
        return self.a * coord + self.b


def _fit_axis(coords: list[float], values: list[float]) -> Axis:
    """Ajuste lineal con descarte de etiquetas atipicas (p. ej. un numero ajeno al eje)."""
    pairs = list(zip(coords, values))
    for _ in range(3):
        n = len(pairs)
        if n < 2:
            break
        mx = sum(c for c, _ in pairs) / n
        mv = sum(v for _, v in pairs) / n
        sxx = sum((c - mx) ** 2 for c, _ in pairs)
        if sxx == 0:
            return Axis(float("nan"), float("nan"), float("inf"), n)
        a = sum((c - mx) * (v - mv) for c, v in pairs) / sxx
        b = mv - a * mx
        resid = [abs((v - b) / a - c) if a else float("inf") for c, v in pairs]
        worst = max(range(n), key=lambda i: resid[i])
        if resid[worst] <= 1.2 or n <= 3:
            return Axis(a, b, resid[worst], n)
        pairs.pop(worst)
    return Axis(float("nan"), float("nan"), float("inf"), len(pairs))


def _snap(coord: float, grid: list[float], tol: float = 1.2) -> float:
    near = min(grid, key=lambda g: abs(g - coord)) if grid else coord
    return near if abs(near - coord) <= tol else coord


def _numeric_words(words, pred):
    out = []
    for w in words:
        if re.fullmatch(r"\d+([.,]\d+)?", w["text"]) and pred(w):
            out.append(w)
    return out


def _value(text: str) -> float:
    return float(text.replace(",", "."))


def _despike(points: list[tuple[float, float]], window: int = 9, rel: float = 0.02, floor: float = 0.25) -> list[tuple[float, float]]:
    """Elimina puntos aislados (un trazo ajeno colado en la cadena) con una mediana movil.

    En una curva monotona la mediana de la ventana es el propio punto central, asi que pendientes
    pronunciadas y colas empinadas se conservan; solo se descartan valores que se apartan de la
    mediana de sus vecinos mas que `rel` del recorrido de la curva (o `floor`).
    """
    pts = sorted(points)
    if len(pts) < window:
        return pts
    ys = [y for _, y in pts]
    tol = max(floor, rel * (max(ys) - min(ys)))
    half = window // 2
    keep = []
    for i, (x, y) in enumerate(pts):
        win = sorted(ys[max(0, i - half): i + half + 1])
        if abs(y - win[len(win) // 2]) <= tol:
            keep.append((x, y))
    return keep


def _chain(segments: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Une tramos consecutivos de una misma curva.

    Dos tramos se unen solo si el segundo empieza a la derecha del final del primero (hueco corto en x)
    y casi a la misma altura: asi dos curvas paralelas cercanas no se funden en una.
    """
    n = len(segments)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    ordered = [sorted(s) for s in segments]
    for i in range(n):
        end = ordered[i][-1]
        # pendiente local para predecir la altura del siguiente tramo
        prev = ordered[i][-2] if len(ordered[i]) > 1 else end
        slope = (end[1] - prev[1]) / (end[0] - prev[0]) if end[0] != prev[0] else 0.0
        for j in range(n):
            if i == j:
                continue
            start = ordered[j][0]
            dx = start[0] - end[0]
            if -0.6 <= dx <= JOIN_GAP_PT and abs(start[1] - (end[1] + slope * dx)) <= JOIN_DY_PT:
                parent[find(i)] = find(j)
    groups: dict[int, list] = {}
    for i, seg in enumerate(ordered):
        groups.setdefault(find(i), []).extend(seg)
    return [sorted(set(pts)) for pts in groups.values()]


@dataclass
class PageResult:
    page: int
    model: str | None = None
    rpm: float | None = None
    h_curves: dict[str, list[tuple[float, float]]] = field(default_factory=dict)  # etiqueta -> [(Q m3/h, H m)]
    p2_curves: dict[str, list[tuple[float, float]]] = field(default_factory=dict)  # etiqueta -> [(Q m3/h, P2 kW)]
    npsh: list[tuple[float, float]] = field(default_factory=list)  # [(Q m3/h, NPSH m)]
    printed_efficiencies: list[float] = field(default_factory=list)  # % impresos en las isolineas
    qc: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # impiden usar la pagina
    warnings: list[str] = field(default_factory=list)  # la pagina sirve, pero sin potencia/eficiencia validada


def extract_page(pdf_page, page_no: int) -> PageResult:
    res = PageResult(page=page_no)
    words = pdf_page.extract_words()
    text = pdf_page.extract_text() or ""
    m = re.search(r"\b(\d{2,3}-\d{3}(?:\.1)?)\b\s*\n?.*?(\d{3,4})\s*(?:1/min|rpm)", text, re.S)
    if m:
        res.model, res.rpm = m.group(1), float(m.group(2))

    # --- rejilla: lineas horizontales y verticales largas -------------------------------------
    hlines = [l for l in pdf_page.lines if abs(l["top"] - l["bottom"]) < 0.3 and (l["x1"] - l["x0"]) > 150]
    h_grid = sorted({round(l["top"], 2) for l in hlines})
    v_grid = sorted({round(l["x0"], 2) for l in pdf_page.lines if abs(l["x0"] - l["x1"]) < 0.3 and (l["bottom"] - l["top"]) > 80})
    if not hlines or not v_grid:
        res.problems.append("sin rejilla detectable")
        return res
    # extension de la rejilla = (x0, x1) mas frecuente entre las lineas largas (ignora reglas de encabezado)
    extent = max({(round(l["x0"]), round(l["x1"])) for l in hlines}, key=lambda e: sum(1 for l in hlines if (round(l["x0"]), round(l["x1"])) == e))
    grid_h = sorted({round(l["top"], 2) for l in hlines if abs(round(l["x0"]) - extent[0]) <= 2 and abs(round(l["x1"]) - extent[1]) <= 2})
    plot_left = min(l["x0"] for l in hlines if abs(round(l["x0"]) - extent[0]) <= 2)
    plot_right = max(l["x1"] for l in hlines if abs(round(l["x1"]) - extent[1]) <= 2)

    # --- eje Q (m3/h): fila de numeros bajo cada grafico ---------------------------------------
    def row_labels(y_lo, y_hi):
        return _numeric_words(words, lambda w: y_lo <= w["top"] <= y_hi and plot_left - 20 <= w["x0"] <= plot_right + 5)

    q_label_words = [w for w in words if re.fullmatch(r"\d+", w["text"]) and w["x0"] > plot_left - 20 and w["x1"] < plot_right + 8]

    # --- ejes verticales por la izquierda: separar H (arriba) y P2 (abajo) por monotonia ---------
    left = sorted(
        _numeric_words(words, lambda w: w["x1"] < plot_left - 1 and w["x0"] > plot_left - 60),
        key=lambda w: (w["top"] + w["bottom"]) / 2,
    )
    centers = [(w["top"] + w["bottom"]) / 2 for w in left]
    gaps = sorted(b - a for a, b in zip(centers, centers[1:]))
    typical_gap = gaps[len(gaps) // 2] if gaps else 0.0
    groups: list[list] = []
    for i, w in enumerate(left):
        v = _value(w["text"])
        new_axis = not groups
        if groups:
            prev_v = _value(groups[-1][-1]["text"])
            big_gap = typical_gap > 0 and centers[i] - centers[i - 1] > 1.8 * typical_gap
            new_axis = v >= prev_v or big_gap  # valor que deja de decrecer, o salto de espaciado entre dos graficos
        if new_axis:
            groups.append([w])
        else:
            groups[-1].append(w)
    # un eje vertical = secuencia de valores decrecientes de arriba hacia abajo (min. 3 etiquetas)
    groups = [g for g in groups if len(g) >= 3]
    if len(groups) < 2:
        res.problems.append(f"no se separaron los ejes H y P2 ({len(groups)} grupos)")
        return res
    axes_v = []
    for g in groups[:2]:
        coords = [_snap((w["top"] + w["bottom"]) / 2 - 0.55, h_grid) for w in g]
        axes_v.append(_fit_axis(coords, [_value(w["text"]) for w in g]))
    ax_h, ax_p2 = axes_v
    # Borde inferior real de cada grafico = coordenada de su etiqueta mas baja. El eje de altura NO siempre
    # empieza en 0 (en varias paginas parte de 10 o 20), asi que no se puede usar el valor cero como referencia.
    h_zero_y = max((w["top"] + w["bottom"]) / 2 - 0.55 for w in groups[0])
    p_zero_y = max((w["top"] + w["bottom"]) / 2 - 0.55 for w in groups[1])
    # tope de cada grafico = linea de rejilla mas alta de su zona (no la etiqueta mas alta: el grafico puede
    # extenderse por encima de su ultima etiqueta)
    h_top_y = min(grid_h)
    p_top_y = min((y for y in grid_h if y > h_zero_y + 8), default=min(w["top"] for w in groups[1]))

    # --- eje Q: etiquetas numericas en la fila inmediatamente bajo el cero de cada grafico -------
    def q_axis_for(y_zero):
        row = [w for w in q_label_words if y_zero + 1 <= w["top"] <= y_zero + 28]
        ys = sorted({round(w["top"]) for w in row})
        if not ys:
            return None
        y_row = ys[0]
        row = [w for w in row if abs(round(w["top"]) - y_row) <= 1]
        row.sort(key=lambda w: w["x0"])
        coords = [_snap((w["x0"] + w["x1"]) / 2, v_grid, tol=1.8) for w in row]
        return _fit_axis(coords, [float(w["text"]) for w in row])

    ax_q_h = q_axis_for(h_zero_y)
    ax_q_p = q_axis_for(p_zero_y)
    if ax_q_h is None or ax_q_p is None:
        res.problems.append("sin eje Q")
        return res

    # --- eje NPSH (derecha del grafico superior) --------------------------------------------------
    right = sorted(
        _numeric_words(words, lambda w: w["x0"] > plot_right + 1 and h_top_y - 5 <= w["top"] <= h_zero_y + 5 and w["x0"] < plot_right + 70),
        key=lambda w: (w["top"] + w["bottom"]) / 2,
    )
    ax_npsh = None
    if len(right) >= 3:
        ax_npsh = _fit_axis([_snap((w["top"] + w["bottom"]) / 2 - 0.55, h_grid) for w in right], [_value(w["text"]) for w in right])

    for name, ax in (("H", ax_h), ("P2", ax_p2), ("Q(H)", ax_q_h), ("Q(P2)", ax_q_p)):
        if not (math.isfinite(ax.a) and ax.a != 0) or ax.max_residual_pt > 1.5 or ax.n_labels < 3:
            res.problems.append(f"calibracion del eje {name} no confiable (residuo {ax.max_residual_pt:.1f} pt, {ax.n_labels} etiquetas)")
    if res.problems:
        return res
    res.qc = {
        "residual_H_pt": round(ax_h.max_residual_pt, 2), "residual_P2_pt": round(ax_p2.max_residual_pt, 2),
        "residual_Q_pt": round(max(ax_q_h.max_residual_pt, ax_q_p.max_residual_pt), 2),
        "H_scale_m_per_pt": round(abs(ax_h.a), 4), "Q_scale_m3h_per_pt": round(ax_q_h.a, 4),
    }

    # --- curvas gruesas ------------------------------------------------------------------------
    segs = []
    for o in list(pdf_page.curves) + list(pdf_page.lines):
        if o.get("linewidth", 0) >= THICK and len(o.get("pts", [])) >= 2:
            pts = [(float(x), float(y)) for x, y in o["pts"]]
            segs.append(pts)
    upper = [s for s in segs if all(h_top_y - 8 <= y <= h_zero_y + 3 and plot_left - 3 <= x <= plot_right + 3 for x, y in s)]
    lower = [s for s in segs if all(p_top_y - 8 <= y <= p_zero_y + 3 and plot_left - 3 <= x <= plot_right + 3 for x, y in s)]
    upper_curves = [_despike(c) for c in _chain(upper) if len(c) >= 6]
    lower_curves = [_despike(c) for c in _chain(lower) if len(c) >= 6]

    # NPSH = la curva del grafico superior mas cercana a la palabra 'NPSH' dentro de la zona de curvas
    npsh_word = next((w for w in words if w["text"] == "NPSH" and plot_left < w["x0"] < plot_right and h_top_y < w["top"] < h_zero_y), None)
    npsh_curve = None
    if npsh_word and upper_curves:
        cx, cy = (npsh_word["x0"] + npsh_word["x1"]) / 2, npsh_word["top"]
        npsh_curve = min(upper_curves, key=lambda c: min(math.hypot(x - cx, y - cy) for x, y in c))
        upper_curves = [c for c in upper_curves if c is not npsh_curve]

    # etiquetas de rodete (/140 ...): izquierda del grafico H, derecha del grafico P2
    imp_left = sorted([w for w in words if re.fullmatch(r"/\d+", w["text"]) and w["x1"] < plot_left + 40 and h_top_y - 10 < w["top"] < h_zero_y], key=lambda w: w["top"])
    imp_right = sorted([w for w in words if re.fullmatch(r"/\d+", w["text"]) and w["x0"] > plot_left + 100 and p_top_y - 10 < w["top"] < p_zero_y], key=lambda w: w["top"])
    # cada curva H se ordena por la altura de su extremo izquierdo; las P2 por la de su extremo derecho
    upper_curves.sort(key=lambda c: c[0][1])
    lower_curves.sort(key=lambda c: c[-1][1])
    if len(upper_curves) != len(imp_left):
        res.problems.append(f"curvas H ({len(upper_curves)}) != etiquetas de rodete ({len(imp_left)})")
    p2_ok = len(lower_curves) == len(imp_right)
    if not p2_ok:
        res.warnings.append(f"curvas P2 ({len(lower_curves)}) != etiquetas de rodete ({len(imp_right)}): sin potencia ni eficiencia")

    for lab, c in zip(imp_left, upper_curves):
        res.h_curves[lab["text"]] = [(ax_q_h.value(x), ax_h.value(y)) for x, y in c]
    if p2_ok:
        for lab, c in zip(imp_right, lower_curves):
            res.p2_curves[lab["text"]] = [(ax_q_p.value(x), ax_p2.value(y)) for x, y in c]
    if npsh_curve and ax_npsh:
        res.npsh = [(ax_q_h.value(x), ax_npsh.value(y)) for x, y in npsh_curve]

    for w in words:
        mm = re.fullmatch(r"(\d{2}(?:[.,]\d)?)", w["text"])
        if mm:
            # los porcentajes impresos vienen como "68.9" + "%" en palabras separadas
            nxt = [x for x in words if abs(x["top"] - w["top"]) < 2 and 0 < x["x0"] - w["x1"] < 6 and x["text"] == "%"]
            if nxt:
                res.printed_efficiencies.append(_value(mm.group(1)))
    # Control independiente: la eficiencia maxima DERIVADA (rho g Q H / P2) debe coincidir con la mayor
    # eficiencia IMPRESA en las isolineas de la pagina. Si no concuerda, la potencia no se considera validada.
    if res.p2_curves and res.printed_efficiencies:
        peaks = [derived_efficiency_peak(res.h_curves[k], res.p2_curves[k]) for k in res.p2_curves if k in res.h_curves]
        peaks = [p for p in peaks if p is not None]
        if peaks:
            derived = 100.0 * max(peaks)
            printed = max(res.printed_efficiencies)
            res.qc["eta_max_derivada_pct"] = round(derived, 1)
            res.qc["eta_max_impresa_pct"] = round(printed, 1)
            if abs(derived - printed) > 3.0:
                res.warnings.append(f"control de eficiencia no concuerda (derivada {derived:.1f} % vs impresa {printed:.1f} %): sin potencia ni eficiencia")
                res.p2_curves = {}
    return res


def interp(points: list[tuple[float, float]], q: float) -> float | None:
    if not points or q < points[0][0] or q > points[-1][0]:
        return None
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= q <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (q - x0) / (x1 - x0)
    return None


def derived_efficiency_peak(h_pts, p2_pts, rho=RHO_WATER) -> float | None:
    """Maximo de eta = rho g Q H / P2 sobre el rango comun de las dos curvas (control independiente)."""
    best = None
    for q, _ in h_pts:
        h = interp(h_pts, q)
        p = interp(p2_pts, q)
        if h is None or p is None or p <= 0:
            continue
        eta = rho * G * (q / 3600.0) * h / (p * 1000.0)
        best = eta if best is None else max(best, eta)
    return best


SOURCE = {
    "fabricante": "VOGT",
    "documento": "VOGT - Serie Normalizada: Catalogo de Seleccion. Bombas Monoblock Serie NM y Cuerpo Rodamiento Serie N 50 Hz",
    "editor": "VOGT S.A.",
    "paginas_curvas": "39-125 (indice de curvas por modelo: pagina 38)",
    "normas": "EN 733 (dimensiones), ISO 9906 Anexo A (tolerancias de las curvas)",
    "condiciones_de_curva": "Agua a 20 C, viscosidad cinematica 1 cSt, densidad 1000 kg/m3 (catalogo, pagina 34).",
    "metodo": (
        "Datos leidos del trazo vectorial de las curvas del PDF (no estimados a ojo) y convertidos con los ejes "
        "calibrados contra la rejilla. La eficiencia se DERIVA como eta = rho*g*Q*H/P2 (rho = 1000 kg/m3) y se "
        "contrasta por pagina con las eficiencias impresas en las isolineas del catalogo."
    ),
    "rango_recomendado": (
        "El catalogo indica que la parte gruesa de cada curva es el rango de funcionamiento recomendado y que las "
        "partes delgadas no son recomendables (pagina 34). Los puntos de este archivo cubren SOLO la parte gruesa; "
        "el caudal a cero (cierre) no esta incluido."
    ),
    "advertencia": (
        "Datos digitalizados del catalogo del fabricante, pendientes de revision humana. No sustituyen la curva "
        "certificada ni la confirmacion de VOGT para una compra. Margen de NPSH recomendado por el catalogo: al "
        "menos 0,5 m. No usar caudales minimos inferiores a 0,1 x Qmax."
    ),
}


def _resample(points, n=14):
    """n puntos uniformes en Q dentro del rango cubierto por la curva (tramo grueso = recomendado)."""
    q0, q1 = points[0][0], points[-1][0]
    return [q0 + (q1 - q0) * i / (n - 1) for i in range(n - 1)] + [q1]  # extremo exacto, sin error de redondeo


def build_catalog(pdf_path: str, first: int = 39, last: int = 125) -> dict:
    models, pending = [], []
    with pdfplumber.open(pdf_path) as pdf:
        for n in range(first, last + 1):
            page = pdf.pages[n - 1]
            r = extract_page(page, n)
            if r.problems or not r.h_curves or r.model is None or r.rpm is None:
                pending.append({"pagina": n, "modelo": r.model, "rpm": r.rpm, "motivo": "; ".join(r.problems) or "sin curvas"})
                continue
            header = (page.extract_text() or "")[:200]
            series = "N" if re.search(r"\bN\s*\d{2,3}-\d{3}", header) and "NM," not in header else "N/NM"
            impellers = []
            for label, h_pts in r.h_curves.items():
                p2_pts = r.p2_curves.get(label)
                grid = _resample(h_pts)
                points = []
                for q in grid:
                    h = interp(h_pts, q)
                    row = {"q_m3_h": round(q, 3), "h_m": round(h, 3)}
                    if p2_pts:
                        # la curva de potencia puede terminar una fraccion antes que la de altura: se tolera un 2 % del rango
                        tol = 0.02 * (h_pts[-1][0] - h_pts[0][0])
                        p2 = interp(p2_pts, min(max(q, p2_pts[0][0]), p2_pts[-1][0]) if (p2_pts[0][0] - tol <= q <= p2_pts[-1][0] + tol) else q)
                        if p2 is not None and p2 > 0:
                            row["p2_kw"] = round(p2, 4)
                            row["eta_pct"] = round(100.0 * RHO_WATER * G * (q / 3600.0) * h / (p2 * 1000.0), 1)
                    points.append(row)
                impellers.append({
                    "etiqueta": label, "diametro_mm": int(label[1:]),
                    "rango_recomendado_m3_h": [round(h_pts[0][0], 3), round(h_pts[-1][0], 3)],
                    "puntos": points,
                })
            npsh = [{"q_m3_h": round(q, 3), "npsh_m": round(interp(r.npsh, q), 3)} for q in _resample(r.npsh)] if r.npsh else []
            models.append({
                "modelo": r.model, "serie": series, "rpm": int(r.rpm), "polos": {2900: 2, 1450: 4, 900: 6}.get(int(r.rpm)),
                "pagina": n, "estado": "completo" if not r.warnings else "solo_curva_H",
                "avisos": r.warnings, "control_de_calidad": r.qc, "rodetes": impellers, "npsh": npsh,
            })
    return {"fuente": SOURCE, "modelos": models, "paginas_pendientes": pending}


def _parse_pages(spec: str) -> list[int]:
    out: list[int] = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", default="39")
    ap.add_argument("--out", default=None)
    ap.add_argument("--catalog", default=None, help="genera el catalogo JSON completo (paginas 39-125)")
    args = ap.parse_args()
    if args.catalog:
        cat = build_catalog(args.pdf)
        with open(args.catalog, "w", encoding="utf-8") as f:
            json.dump(cat, f, ensure_ascii=False, indent=1)
        print(f"{len(cat['modelos'])} modelos, {len(cat['paginas_pendientes'])} paginas pendientes -> {args.catalog}")
        return
    results = []
    with pdfplumber.open(args.pdf) as pdf:
        for n in _parse_pages(args.pages):
            r = extract_page(pdf.pages[n - 1], n)
            results.append(r)
            print(f"p{n} modelo={r.model} rpm={r.rpm} rodetes={list(r.h_curves)} qc={r.qc} problemas={r.problems}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump([r.__dict__ for r in results], f, ensure_ascii=False)


if __name__ == "__main__":
    main()
