"""Potencia, eficiencia y NPSH por rodete del catalogo Calpeda NM/NMS (graficos vectoriales, paginas 20-35).

Cada pagina tiene hasta 4 modelos; cada modelo, 4 graficos apilados que comparten la escala de caudal:
altura H, potencia P (kW), eficiencia eta (%) y NPSH (m). Las curvas estan etiquetadas con la letra del rodete
(A, B, C, D, AR, S...) en su extremo derecho. La altura de cada rodete ya se conoce EXACTA por las tablas
(tools/extract_calpeda_catalog.py), asi que aqui solo se leen P, eta y NPSH, y se validan cruzando fisica:

    eta_derivada(Q) = rho * g * Q * H_tabla(Q) / P(Q)   debe coincidir con la curva de eficiencia dibujada.

Si no coincide (o falta una curva), ese rodete conserva solo su altura: no se inventa ningun dato.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

RHO = 1000.0
G = 9.80665
LETTER_RE = re.compile(r"^(AR|BR|CR|DR|[A-Z])$")
CURVE_LW = 0.9  # las curvas son mas gruesas que la rejilla punteada
TRACK_DX = 18.0  # ventana (pt) hacia la izquierda al seguir una curva
TRACK_TOL = 4.5  # desviacion maxima (pt) respecto de la prediccion por pendiente


def _fit(coords, values):
    """Ajuste lineal valor = a*coord + b con descarte de etiquetas atipicas. Devuelve (a, b, residuo_pt, n)."""
    pairs = list(zip(coords, values))
    for _ in range(3):
        n = len(pairs)
        if n < 3:
            return None
        mx = sum(c for c, _ in pairs) / n
        mv = sum(v for _, v in pairs) / n
        sxx = sum((c - mx) ** 2 for c, _ in pairs)
        if sxx == 0:
            return None
        a = sum((c - mx) * (v - mv) for c, v in pairs) / sxx
        b = mv - a * mx
        res = [abs((v - b) / a - c) for c, v in pairs]
        worst = max(range(n), key=lambda i: res[i])
        if res[worst] <= 1.3 or n <= 3:
            return a, b, res[worst], n
        pairs.pop(worst)
    return None


def _snap(coord, grid, tol=1.6):
    if not grid:
        return coord
    g = min(grid, key=lambda v: abs(v - coord))
    return g if abs(g - coord) <= tol else coord


def find_charts(page):
    """Marcos de graficos a partir de las lineas verticales largas de la rejilla: [{x0,x1,top,bottom}].

    Las lineas se agrupan por extremos verticales (con tolerancia de 5 pt, porque el bloque derecho puede estar
    desplazado 1-3 pt del izquierdo) y cada grupo se parte donde hay un hueco horizontal grande, para no fundir
    el bloque izquierdo con el derecho.
    """
    vl = sorted(
        (l for l in page.lines if abs(l["x0"] - l["x1"]) < 0.3 and l["bottom"] - l["top"] > 30),
        key=lambda l: (l["top"], l["bottom"]),
    )
    groups: list[list] = []
    for l in vl:
        for g in groups:
            if abs(g[0]["top"] - l["top"]) <= 5 and abs(g[0]["bottom"] - l["bottom"]) <= 5:
                g.append(l)
                break
        else:
            groups.append([l])
    charts = []
    for g in groups:
        xs = sorted(l["x0"] for l in g)
        cluster = [xs[0]]
        parts = []
        for x in xs[1:]:
            if x - cluster[-1] > 30:
                parts.append(cluster)
                cluster = []
            cluster.append(x)
        parts.append(cluster)
        for part in parts:
            if len(part) >= 5:
                members = [l for l in g if part[0] - 0.01 <= l["x0"] <= part[-1] + 0.01]
                charts.append({
                    "x0": part[0], "x1": part[-1],
                    "top": min(l["top"] for l in members), "bottom": max(l["bottom"] for l in members),
                })
    return charts


def organize_blocks(charts):
    """Agrupa los graficos en bloques (modelo): por columna (x0 con tolerancia) y orden vertical.

    Un grafico de altura es el mas alto de su bloque y lo abre; un bloque valido tiene exactamente 4 graficos
    [H, P, eta, NPSH]. Los bloques incompletos (un marco no detectado) se descartan: no se adivina.
    """
    charts = sorted(charts, key=lambda c: c["x0"])
    cols: list[list] = []
    for c in charts:
        for col in cols:
            if abs(col[0]["x0"] - c["x0"]) <= 60 or abs(col[-1]["x0"] - c["x0"]) <= 60:
                col.append(c)
                break
        else:
            cols.append([c])
    blocks = []
    for col in cols:
        col.sort(key=lambda c: c["top"])
        cur = []
        for c in col:
            if cur and (c["bottom"] - c["top"]) > 1.5 * min(x["bottom"] - x["top"] for x in cur):
                blocks.append(cur)
                cur = []
            cur.append(c)
        blocks.append(cur)
    return [b for b in blocks if len(b) == 4]


def merge_digit_words(words, max_gap=3.6):
    """Une digitos contiguos que pdfplumber entrega como palabras separadas ('1' + '6' -> '16')."""
    ws = sorted(words, key=lambda w: (round(w["top"]), w["x0"]))
    out = []
    for w in ws:
        prev = out[-1] if out else None
        if (prev and re.fullmatch(r"\d+", prev["text"]) and re.fullmatch(r"\d+", w["text"])
                and abs(prev["top"] - w["top"]) < 1.5 and 0 <= w["x0"] - prev["x1"] <= max_gap):
            out[-1] = dict(prev, text=prev["text"] + w["text"], x1=w["x1"], bottom=max(prev["bottom"], w["bottom"]))
        else:
            out.append(dict(w))
    return out


def _numeric_words(words, pred):
    return [w for w in words if re.fullmatch(r"\d+([.,]\d+)?", w["text"]) and pred(w)]


def calibrate_block(page, words, block):
    """Calibra X (comun al bloque) y el eje Y de cada grafico. Devuelve dict o None."""
    h_chart, p_chart, e_chart, n_chart = block
    v_grid = sorted({round(l["x0"], 1) for l in page.lines if abs(l["x0"] - l["x1"]) < 0.3 and l["bottom"] - l["top"] > 40
                     and h_chart["x0"] - 1 <= l["x0"] <= h_chart["x1"] + 1})
    h_grid = sorted({round(l["top"], 1) for l in page.lines if abs(l["top"] - l["bottom"]) < 0.3 and l["x1"] - l["x0"] > 100
                     and h_chart["x0"] - 5 <= l["x0"] <= h_chart["x1"] + 5})
    # eje X (m3/h): fila de numeros bajo el grafico de NPSH (y tambien bajo el de altura); se usa la de mejor ajuste
    x_fit = None
    for chart in (n_chart, h_chart):
        row = _numeric_words(words, lambda w, c=chart: c["bottom"] + 1 <= w["top"] <= c["bottom"] + 16 and c["x0"] - 14 <= w["x0"] <= c["x1"] + 14)
        ys = sorted({round(w["top"]) for w in row})
        if not ys:
            continue
        row = [w for w in row if abs(round(w["top"]) - ys[0]) <= 1]
        coords = [_snap((w["x0"] + w["x1"]) / 2, v_grid, 2.2) for w in row]
        fit = _fit(coords, [float(w["text"].replace(",", ".")) for w in row])
        if fit and (x_fit is None or fit[2] < x_fit[2]):
            x_fit = fit
    out = {"x": x_fit, "y": {}}
    for name, chart in zip(("H", "P", "ETA", "NPSH"), block):
        lab = sorted(_numeric_words(words, lambda w, c=chart: w["x1"] <= c["x0"] + 1 and w["x0"] >= c["x0"] - 28 and c["top"] - 5 <= (w["top"] + w["bottom"]) / 2 <= c["bottom"] + 5),
                     key=lambda w: (w["top"] + w["bottom"]) / 2)
        coords = [_snap((w["top"] + w["bottom"]) / 2 - 0.4, h_grid, 1.6) for w in lab]
        out["y"][name] = _fit(coords, [float(w["text"].replace(",", ".")) for w in lab]) if len(lab) >= 3 else None
    return out


def chart_points(page, chart):
    """Puntos (x, y) de las curvas del grafico (trazo grueso)."""
    pts = []
    for c in page.curves:
        if c.get("linewidth", 0) >= CURVE_LW and len(c.get("pts", [])) >= 2:
            xs = [p[0] for p in c["pts"]]
            ys = [p[1] for p in c["pts"]]
            if chart["x0"] - 4 <= min(xs) and max(xs) <= chart["x1"] + 4 and chart["top"] - 4 <= min(ys) and max(ys) <= chart["bottom"] + 4:
                pts.extend((float(x), float(y)) for x, y in c["pts"])
    return sorted(set(pts))


def letters_in(words, chart):
    """Letras de curva dentro (o pegadas a la derecha) del grafico, con su posicion."""
    out = []
    for w in words:
        if LETTER_RE.match(w["text"]) and chart["x0"] - 2 <= w["x0"] <= chart["x1"] + 14 and chart["top"] - 6 <= w["top"] <= chart["bottom"] + 4 and w["x1"] - w["x0"] < 16:
            out.append(w)
    return out


def curve_ends(points):
    """Extremos derechos de las curvas: puntos sin continuacion hacia la derecha.

    Dos curvas que coinciden hasta el final comparten extremo (y entonces comparten datos, correctamente)."""
    ends = []
    for x, y in points:
        if not any(x + 0.25 < x2 <= x + TRACK_DX and abs(y2 - y) <= 7.0 for x2, y2 in points):
            ends.append((x, y))
    return ends


def track_left(points, start):
    """Sigue una curva desde su extremo derecho hacia la izquierda por continuidad de pendiente."""
    track = [start]
    slope = 0.0
    while True:
        x0, y0 = track[-1]
        cands = [(x, y) for x, y in points if x0 - TRACK_DX <= x < x0 - 0.25]
        if not cands:
            break
        pred = lambda x: y0 + slope * (x - x0)
        best = min(cands, key=lambda p: abs(p[1] - pred(p[0])) + 0.15 * (x0 - p[0]))
        if abs(best[1] - pred(best[0])) > TRACK_TOL:
            break
        nx, ny = best
        if len(track) >= 2:
            span = x0 - nx
            slope = 0.6 * slope + 0.4 * ((ny - y0) / (nx - x0)) if span > 0 else slope
        else:
            slope = (ny - y0) / (nx - x0) if nx != x0 else 0.0
        track.append(best)
    return track


def unlabeled_tracks(points, ax, bx, ay, by, min_points=6):
    """Todas las curvas del grafico, sin necesitar sus letras: se sigue cada extremo derecho hacia la izquierda.
    Devuelve listas [(Q, valor)] ya en unidades fisicas, sin duplicados."""
    out, seen = [], set()
    for end in curve_ends(points):
        track = track_left(points, end)
        if len(track) < min_points:
            continue
        key = (round(track[0][0]), round(track[0][1]), round(track[-1][0]), round(track[-1][1]))
        if key in seen:
            continue
        seen.add(key)
        out.append(sorted((ax * x + bx, ay * y + by) for x, y in track))
    return out


def extract_block_curves(page, words, block):
    """{'P': {letra: [(Q, kW)]}, 'ETA': {...}, 'NPSH': {...}, 'diam': {letra: mm}, 'qc': {...}} o None si no calibra."""
    cal = calibrate_block(page, words, block)
    problems = []
    if cal["x"] is None:
        return None, ["eje Q no calibrado"]
    ax, bx, rx, nx = cal["x"]
    qc = {"residual_Q_pt": round(rx, 2)}
    res = {}
    for name, chart in zip(("P", "ETA", "NPSH"), block[1:]):
        fit = cal["y"][name]
        if fit is None:
            problems.append(f"eje {name} no calibrado")
            continue
        ay, by, ry, ny = fit
        qc[f"residual_{name}_pt"] = round(ry, 2)
        pts = chart_points(page, chart)
        ends = curve_ends(pts)
        curves = {}
        for lw in letters_in(words, chart):
            lx, ly = (lw["x0"] + lw["x1"]) / 2, (lw["top"] + lw["bottom"]) / 2
            # el extremo mas cercano a la letra (la letra se imprime pegada al final de su curva)
            cand = [e for e in ends if math.hypot(e[0] - lx, e[1] - ly) <= 26]
            if not cand:
                continue
            start = min(cand, key=lambda e: math.hypot(e[0] - lx, e[1] - ly))
            track = track_left(pts, start)
            if len(track) >= 5:
                curves.setdefault(lw["text"], sorted((ax * x + bx, ay * y + by) for x, y in track))
        res[name] = curves
        res.setdefault("_tracks", {})[name] = unlabeled_tracks(pts, ax, bx, ay, by)
    # diametros "A Ø 204" en el grafico de altura
    diam = {}
    h = block[0]
    ws = [w for w in words if h["x0"] - 4 <= w["x0"] <= h["x1"] and h["top"] - 4 <= w["top"] <= h["bottom"]]
    for w in ws:
        if w["text"] == "Ø" or w["text"].startswith("Ø"):
            num = re.sub(r"\D", "", w["text"]) or next((x["text"] for x in ws if abs(x["top"] - w["top"]) < 3 and 0 < x["x0"] - w["x1"] < 8 and re.fullmatch(r"\d{3}", x["text"])), None)
            let = next((x["text"] for x in ws if LETTER_RE.match(x["text"]) and abs(x["top"] - w["top"]) < 3 and 0 < w["x0"] - x["x1"] < 10), None)
            if num and let:
                diam[let] = int(num)
    res["diam"] = diam
    res["qc"] = qc
    return res, problems


def block_title(words, block):
    """(dn, tamano) del titulo 'NM(S) 40/20', 'NM(S)4 65/16' o 'NMS4 150-315' del bloque."""
    h = block[0]
    cands = [w for w in words if re.fullmatch(r"NMS?\(?S?\)?4?", w["text"]) and h["x0"] - 130 <= w["x0"] <= h["x1"] + 10
             and h["top"] - 30 <= w["top"] <= h["bottom"] + 4]
    cands = sorted(cands, key=lambda w: abs(w["top"] - (h["top"] + 10)))
    for w in cands:
        for x in (x for x in words if abs(x["top"] - w["top"]) < 2 and 0 < x["x0"] - w["x1"] < 10):
            m = re.fullmatch(r"(\d+L?)[/-](\d+)", x["text"])
            if m:
                return m.group(1), int(m.group(2))
    return None
