"""Self-contained PDF calculation record, generated in memory (no shared files)."""
from io import BytesIO
from pathlib import Path
from functools import lru_cache
import base64
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from datetime import datetime, timezone
from xml.sax.saxutils import escape
import math
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle, PageBreak, KeepTogether
from reportlab.graphics.shapes import Drawing, Line, PolyLine, Circle, String
from core.hydraulics.system_curve import PipeSegment, evaluate_system
from core.hydraulics.curve_fit import fit_polynomial
from core.hydraulics.minor_losses import FITTING_K_TABLE


@lru_cache(maxsize=1)
def _register_fonts():
    root=Path(__file__).resolve().parents[2] / 'data_sources/report_fonts'
    for name in ('BESBReport','BESBReportBold'):
        pdfmetrics.registerFont(TTFont(name,BytesIO(base64.b64decode((root/(name+'.b64')).read_text()))))


def _axis_title(figure,axis,default):
    title=getattr(getattr(figure.layout,axis),'title',None)
    text=getattr(title,'text',None) if title is not None else None
    return str(text) if text else default


def _chart(figure):
    """Render the actual displayed curve samples as PDF vectors, without a browser."""
    width, height = 490, 315
    d = Drawing(width, height)
    traces = []
    for t in figure.data:
        if t.meta == 'hover_helper':  # filas auxiliares del cuadro de hover: no se dibujan en el PDF
            continue
        pts = [(float(x),float(y)) for x,y in zip(t.x,t.y) if math.isfinite(float(x)) and math.isfinite(float(y))]
        if pts:
            traces.append((t,pts))
    if not traces:
        return d
    xs=[x for _,pts in traces for x,_ in pts]; ys=[y for _,pts in traces for _,y in pts]
    xmin=min(0,min(xs)); xmax=max(max(xs),xmin+1)
    ymin=min(0,min(ys)); ymax=max(max(ys),ymin+1)
    ymax += (ymax-ymin)*0.05
    left,bottom,pw,ph=48,91,418,200
    sx=lambda x:left+(x-xmin)/(xmax-xmin)*pw
    sy=lambda y:bottom+(y-ymin)/(ymax-ymin)*ph
    for i in range(6):
        x=xmin+(xmax-xmin)*i/5; y=ymin+(ymax-ymin)*i/5
        d.add(Line(sx(x),bottom,sx(x),bottom+ph,strokeColor=colors.HexColor('#dddddd'),strokeWidth=.4))
        d.add(Line(left,sy(y),left+pw,sy(y),strokeColor=colors.HexColor('#dddddd'),strokeWidth=.4))
        d.add(String(sx(x),bottom-14,f'{x:.1f}',fontName='BESBReport',fontSize=9,textAnchor='middle'))
        d.add(String(left-6,sy(y)-3,f'{y:.1f}',fontName='BESBReport',fontSize=9,textAnchor='end'))
    d.add(Line(left,bottom,left+pw,bottom,strokeColor=colors.black))
    d.add(Line(left,bottom,left,bottom+ph,strokeColor=colors.black))
    # Los rotulos se leen de la figura para que coincidan con la unidad de los
    # datos que se dibujan (L/s o L/min) y con el texto que el usuario edito.
    x_label=_axis_title(figure,'xaxis','Caudal (L/s)')
    y_label=_axis_title(figure,'yaxis','Altura (m)')
    d.add(String(left+pw/2,bottom-30,x_label,fontName='BESBReport',fontSize=11,textAnchor='middle'))
    d.add(String(left,bottom+ph+12,y_label,fontName='BESBReport',fontSize=11))
    legend=0
    for t,pts in traces:
        is_marker=t.mode == 'markers'
        color=colors.toColor((t.marker.color if is_marker else t.line.color) or '#155A8A')
        if is_marker:
            for x,y in pts:d.add(Circle(sx(x),sy(y),3,fillColor=color,strokeColor=colors.white))
        else:
            d.add(PolyLine([v for x,y in pts for v in (sx(x),sy(y))],strokeColor=color,strokeWidth=1.4))
            lx=48+(legend%2)*215; ly=43-(legend//2)*13
            d.add(Line(lx,ly,lx+17,ly,strokeColor=color,strokeWidth=2))
            d.add(String(lx+22,ly-3,str(t.name)[:36],fontName='BESBReport',fontSize=9))
            legend+=1
    return d


_NAVY = '#1f3b57'
_ZEBRA = '#f3f6f9'
_GRID = '#d5dde5'
_OK = '#1b7a3a'
_BAD = '#b42318'
_WARN_BG = '#fdf1f0'
_NOTE_BG = '#eef3f8'
_CONTENT_WIDTH = 511  # A4 (595 pt) menos los dos margenes de 42 pt


def _fmt(value, decimals=2):
    """Numero con decimales fijos; '—' si no hay dato."""
    if value is None:
        return '—'
    try:
        x = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f'{x:.{decimals}f}' if math.isfinite(x) else '—'


def _thousands(value):
    """526051 -> '526 051' (separador de miles legible en Re)."""
    return f'{float(value):,.0f}'.replace(',', ' ')


def _pick(row, *keys):
    """Valor de la primera clave presente: las filas de resultados vienen con y sin tilde."""
    for k in keys:
        if row.get(k) is not None:
            return row[k]
    return None


def _status_label(row):
    text = str(row.get('Estado') or '')
    if 'INTERSEC' in text.upper():
        return 'Sin intersección'
    if text.lower().startswith('equilibrio'):
        return text.split(':')[0].capitalize()  # 'Equilibrio' o 'Equilibrio con advertencias'
    return text.split(':')[0].capitalize() if text else '—'


def _polynomial_text(coefficients_m3_s, degree):
    """H(Q) con Q en L/s (mas legible que m3/s), a partir de los coeficientes en m3/s."""
    terms = []
    for i, c in enumerate(coefficients_m3_s):
        power = degree - i
        coeff = c / (1000.0 ** power)
        mag = f'{abs(coeff):.6g}'
        if power == 0:
            body = mag
        elif power == 1:
            body = f'{mag}·Q'
        else:
            body = f'{mag}·Q{"²³"[power - 2] if power in (2, 3) else "^" + str(power)}'
        sign = '-' if coeff < 0 else '+'
        terms.append((sign, body))
    first_sign, first_body = terms[0]
    out = ('-' if first_sign == '-' else '') + first_body
    for sign, body in terms[1:]:
        out += f' {sign} {body}'
    return 'H(Q) = ' + out


def build_calculation_pdf(case, figure=None):
    _register_fonts()
    buffer = BytesIO()
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='BodySerif', fontName='BESBReport', fontSize=10, leading=13.5, spaceAfter=5))
    styles.add(ParagraphStyle(name='SmallSerif', fontName='BESBReport', fontSize=8.5, leading=11, textColor=colors.HexColor('#4a5a6a'), spaceAfter=4))
    styles.add(ParagraphStyle(name='HeadingSerif', fontName='BESBReportBold', fontSize=14, leading=17, spaceBefore=14, spaceAfter=7, textColor=colors.HexColor(_NAVY), keepWithNext=1))
    styles.add(ParagraphStyle(name='SubHeadingSerif', fontName='BESBReportBold', fontSize=11, leading=14, spaceBefore=9, spaceAfter=4, textColor=colors.HexColor('#2c5578'), keepWithNext=1))
    styles.add(ParagraphStyle(name='TitleSerif', fontName='BESBReportBold', fontSize=21, leading=25, alignment=TA_CENTER, spaceAfter=10, textColor=colors.HexColor(_NAVY)))
    styles.add(ParagraphStyle(name='LeadSerif', fontName='BESBReport', fontSize=8.5, leading=11, textColor=colors.HexColor('#4a5a6a'), spaceAfter=4, keepWithNext=1))
    styles.add(ParagraphStyle(name='BulletSerif', fontName='BESBReport', fontSize=9.5, leading=12.5, leftIndent=14, bulletIndent=2, spaceAfter=3))
    body = styles['BodySerif']
    align_map = {'L': TA_LEFT, 'C': TA_CENTER, 'R': TA_RIGHT}
    cell_styles = {a: ParagraphStyle(name='cell' + a, fontName='BESBReport', fontSize=9, leading=11.5, alignment=al) for a, al in align_map.items()}
    head_styles = {a: ParagraphStyle(name='head' + a, fontName='BESBReportBold', fontSize=9, leading=11.5, alignment=al, textColor=colors.white) for a, al in align_map.items()}
    story = []

    def para(value, style=None):
        return Paragraph(escape(str(value)), style or body)

    def text(value):
        story.append(para(value))

    def note(value):
        story.append(Paragraph(escape(str(value)), styles['SmallSerif']))

    def lead(value):
        """Linea introductoria que debe quedar en la misma pagina que la tabla que le sigue."""
        story.append(Paragraph(escape(str(value)), styles['LeadSerif']))

    def heading(value):
        story.append(Paragraph(escape(value), styles['HeadingSerif']))

    def subheading(value):
        story.append(Paragraph(escape(value), styles['SubHeadingSerif']))

    def bullet(value, markup=False):
        story.append(Paragraph(value if markup else escape(str(value)), styles['BulletSerif'], bulletText='•'))

    def table(headers, rows, widths, align=None, highlight=None, bold_first=False):
        """Tabla con encabezado azul, filas alternadas y celdas alineadas.
        align: 'L'/'C'/'R' por columna (por defecto: primera a la izquierda, resto centradas).
        highlight: {indice_de_fila: color} para resaltar filas (p. ej. escenarios sin solucion)."""
        n = len(headers)
        align = align or (['L'] + ['C'] * (n - 1))
        scale = _CONTENT_WIDTH / float(sum(widths))
        widths = [w * scale for w in widths]
        cells = [[Paragraph(escape(h), head_styles[align[i]]) for i, h in enumerate(headers)]]
        for r in rows:
            row_cells = []
            for i, v in enumerate(r):
                s = '—' if v is None else str(v)
                if bold_first and i == 0:
                    row_cells.append(Paragraph('<b>' + escape(s) + '</b>', cell_styles[align[i]]))
                else:
                    row_cells.append(Paragraph(escape(s), cell_styles[align[i]]))
            cells.append(row_cells)
        t = LongTable(cells, colWidths=widths, repeatRows=1, hAlign='LEFT')
        style = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(_NAVY)),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor(_ZEBRA)]),
            ('LINEBELOW', (0, 0), (-1, -1), 0.4, colors.HexColor(_GRID)),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#9fb0c0')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]
        for idx, color in (highlight or {}).items():
            style.append(('BACKGROUND', (0, idx + 1), (-1, idx + 1), colors.HexColor(color)))
        t.setStyle(TableStyle(style))
        story.extend([t, Spacer(1, 8)])

    def callout(markup, bg=_NOTE_BG):
        t = LongTable([[Paragraph(markup, ParagraphStyle(name='callout', fontName='BESBReport', fontSize=9, leading=12))]], colWidths=[_CONTENT_WIDTH], hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(bg)), ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#9fb0c0')),
                               ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                               ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
        story.extend([t, Spacer(1, 8)])

    def verdict(ok):
        return f'<font color="{_OK if ok else _BAD}"><b>{"Cumple" if ok else "NO cumple"}</b></font>'

    f = case['fluido']
    results = case['resultados_por_escenario']
    no_pump = bool(case.get('modo_sin_bomba'))
    nominal = next((r for r in results if r['Escenario'] == 'Nominal' and r.get('Q (L/s)') is not None), None)
    segments = [
        PipeSegment(
            label=r['label'], length_m=r['longitud_m'], inside_diameter_mm=r['diametro_interior_mm'], roughness_mm=r['rugosidad_mm'],
            fitting_counts=r['accesorios'],
            # El % de accesorios sobre la friccion tambien se aplica en el detalle: sin esto el PDF no cuadraria con la app.
            minor_loss_fraction=(r['perdidas_singulares_pct_friccion'] / 100.0) if r.get('perdidas_singulares_pct_friccion') is not None else None,
            equipment=tuple((e['nombre'], float(e['k'])) for e in r.get('equipos', [])),
        )
        for r in case['tramos']
    ]
    q_design = case.get('caudal_diseno_l_s')
    detail = None
    op_q_l_s = op_h_m = None
    if nominal:
        op_q_l_s, op_h_m = nominal['Q (L/s)'], nominal['H (m)']
    elif no_pump and q_design:
        op_q_l_s = q_design
    if op_q_l_s:
        detail = evaluate_system(segments, op_q_l_s / 1000.0, case['altura_estatica_m'], f['densidad_kg_m3'], f['viscosidad_pa_s'])
        if no_pump:
            op_h_m = detail.total_head_m
    eta_motor = case.get('eficiencia_motor_pct')
    pressure = case.get('presion_vs_pn')
    npsh = case.get('npsh')
    surge = case.get('golpe_de_ariete')
    failed = [r for r in results if r.get('Q (L/s)') is None]

    # ------------------------------------------------------------------ portada
    story.append(Paragraph('Memoria de cálculo de bombeo', styles['TitleSerif']))
    text(case.get('proyecto', 'Sistema de bombeo'))
    note('Emisión UTC: ' + datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M'))
    callout('<b>Estado:</b> modelo en desarrollo. Los valores iniciales de la aplicación son ejemplos; esta memoria registra los datos ingresados y <b>no certifica el diseño</b>.', _WARN_BG)

    # ------------------------------------------------------------------ 1. resumen
    heading('1. Resumen')
    if no_pump and op_q_l_s and detail is not None:
        p_h = f['densidad_kg_m3'] * 9.80665 * (op_q_l_s / 1000.0) * detail.total_head_m / 1000.0
        table(['Caudal de diseño', 'Altura adicional requerida', 'Potencia hidráulica'],
              [[f'{op_q_l_s:.2f} L/s  ({op_q_l_s * 3.6:.2f} m³/h)', f'{detail.total_head_m:.2f} m', f'{p_h:.2f} kW']], [180, 170, 161], align=['C', 'C', 'C'])
        note('Sin bomba seleccionada: la memoria registra la demanda del sistema, no un punto de equilibrio con una curva de fabricante.')
    elif nominal:
        table(['Caudal Q', 'Altura H', 'Eficiencia de la bomba', 'Potencia eléctrica'],
              [[f"{nominal['Q (L/s)']:.2f} L/s  ({nominal['Q (L/s)'] * 3.6:.1f} m³/h)", f"{nominal['H (m)']:.2f} m",
                f"{_fmt(_pick(nominal, 'eta bomba (%)'), 1)} %", f"{_fmt(_pick(nominal, 'P eléctrica (kW)', 'P electrica (kW)'))} kW"]],
              [150, 100, 130, 131], align=['C', 'C', 'C', 'C'])
        note('Punto de operación nominal: donde la curva de la bomba cruza la curva del sistema (ver sección 5).')
    else:
        callout('<b>No hay punto de equilibrio nominal.</b> Revisa la curva de la bomba y el desnivel del sistema (ver sección 2).', _WARN_BG)
    checks = []
    if pressure:
        all_ok = all(r['passed'] for r in pressure)
        checks.append(['Presión frente a la clase PN', 'Cumple en todos los tramos' if all_ok else 'Hay tramos que superan la referencia'])
    if npsh:
        checks.append(['NPSH (succión)', 'Cumple' if npsh['passed'] else 'NO cumple: riesgo de cavitación'])
    if surge:
        checks.append(['Golpe de ariete', f"Cierre {str(surge['regimen']).lower()}; sobrepresión {surge['sobrepresion_m']:.1f} m ({surge['sobrepresion_m'] / 10.197:.2f} bar)"])
    if failed:
        checks.append(['Escenarios sin solución', f"{len(failed)} de {len(results)} (ver sección 2)"])
    if checks:
        table(['Verificación', 'Resultado'], checks, [180, 331], align=['L', 'L'], bold_first=True)

    # ------------------------------------------------------------------ 2. resultados por escenario
    heading('2. Resultados por escenario')
    if no_pump:
        text('No aplica: sin bomba seleccionada no hay escenarios de operación. Ver la demanda del sistema en la sección 5.')
    else:
        rows = [[r['Escenario'], _fmt(r.get('Q (L/s)')), _fmt(r.get('H (m)')), _fmt(_pick(r, 'eta bomba (%)'), 1),
                 _fmt(_pick(r, 'P eléctrica (kW)', 'P electrica (kW)')), _status_label(r)] for r in results]
        bad_rows = {i: _WARN_BG for i, r in enumerate(results) if r.get('Q (L/s)') is None}
        table(['Escenario', 'Q (L/s)', 'H (m)', 'η bomba (%)', 'P eléctrica (kW)', 'Estado'], rows, [150, 62, 58, 72, 92, 77],
              align=['L', 'R', 'R', 'R', 'R', 'C'], highlight=bad_rows)
        for r in failed:
            motivo = r.get('Motivo') or 'La curva de la bomba y la del sistema no se cruzan en el rango evaluado.'
            bullet(f"<b>{escape(str(r['Escenario']))}</b>: sin intersección. {escape(motivo)}", markup=True)
        if failed:
            note('Un escenario sin intersección no es un error de cálculo: indica que esa bomba, a esa velocidad, no puede entregar caudal en este sistema.')
    if figure is not None:
        # Titulo y grafica juntos: si no caben en la pagina pasan los dos a la siguiente.
        story.append(KeepTogether([para(case['grafica']['titulo']), _chart(figure)]))

    # ------------------------------------------------------------------ 3. datos de entrada
    heading('3. Datos de entrada')
    subheading('3.1 Líquido y desnivel')
    dz_geo = case.get('desnivel_geometrico_m', case['altura_estatica_m'])
    p_orig = case.get('presion_disponible_origen_bar') or 0.0
    p_dest = case.get('presion_requerida_destino_bar') or 0.0
    rows = [
        ['Líquido', f['nombre'], ''], ['Temperatura', f"{f['temperatura_c']:g}", '°C'],
        ['Densidad ρ', f"{f['densidad_kg_m3']:.2f}", 'kg/m³'], ['Viscosidad dinámica μ', f"{f['viscosidad_pa_s']:.6g}", 'Pa·s'],
        ['Desnivel geométrico (destino - origen)', f'{dz_geo:.2f}', 'm'],
    ]
    if p_orig or p_dest:
        rows += [['Presión disponible en el origen', f'{p_orig:g}', 'bar'], ['Presión requerida en el destino', f'{p_dest:g}', 'bar']]
    rows.append(['Desnivel efectivo Δz usado en el cálculo' + (' (incluye presiones de borde)' if abs(case['altura_estatica_m'] - dz_geo) > 1e-9 else ''), f"{case['altura_estatica_m']:.2f}", 'm'])
    if eta_motor is not None and not no_pump:
        rows.append(['Eficiencia del motor', f'{eta_motor:g}', '%'])
    table(['Parámetro', 'Valor', 'Unidad'], rows, [300, 130, 81], align=['L', 'R', 'C'])
    note('Propiedades del líquido: ' + str(f['fuente']))

    subheading('3.2 Tuberías y accesorios')
    pipe_rows = []
    for r in case['tramos']:
        pct = r.get('perdidas_singulares_pct_friccion')
        if pct is not None:
            acc = f'{pct:g} % de la fricción'
        elif r['accesorios']:
            sigma_k = sum(FITTING_K_TABLE[n] * c for n, c in r['accesorios'].items())
            acc = f"ΣK = {sigma_k:.2f}"
        else:
            acc = 'Sin accesorios'
        if r.get('equipos'):
            acc += f" + equipos (K = {sum(e['k'] for e in r['equipos']):,.1f})"
        pipe_rows.append([r['label'], f"{r['longitud_m']:g}", f"{r['diametro_interior_mm']:g}", f"{r['rugosidad_mm']:g}", acc, r.get('clase_pn') or '—'])
    table(['Tramo', 'Longitud (m)', 'DI (mm)', 'Rugosidad (mm)', 'Accesorios', 'Clase PN'], pipe_rows, [70, 75, 65, 85, 120, 96], align=['L', 'R', 'R', 'R', 'C', 'C'])
    for r in case['tramos']:
        if r.get('perdidas_singulares_pct_friccion') is None and r['accesorios']:
            bullet(r['label'] + ': ' + ', '.join(f'{n}: {c} u. (K = {FITTING_K_TABLE[n]:g})' for n, c in r['accesorios'].items()))
        for e in r.get('equipos', []):
            bullet(f"{r['label']} · equipo «{e['nombre']}»: K = {e['k']:,.2f}, referido a la velocidad de este tramo; se suma a las pérdidas singulares.")
        cat = r.get('catalogo')
        if cat:
            prov = cat['provenance']
            note(f"{r['label']} · Fuente: {prov['document']}, página {prov['page']}. SDR {cat['sdr']}; DE {cat['outside_diameter_mm']} mm; espesor {cat['wall_thickness_mm']} mm. Transcripción pendiente de revisión.")
            note('Referencia de presión: ' + str(cat.get('pressure_source', 'No evaluada')))
            for issue in cat.get('issues', []):
                note(issue)

    subheading('3.3 Curva de la bomba')
    curve = case['curva_bomba']
    if no_pump:
        text('Sin bomba seleccionada todavía.')
    else:
        has_eta = any(p.get('eta_pct') for p in curve['puntos'])
        table(['Q (L/s)', 'H (m)', 'Eficiencia (%)'], [[_fmt(p['Q_L_s']), _fmt(p['H_m']), _fmt(p['eta_pct'], 1) if p.get('eta_pct') else '—'] for p in curve['puntos']],
              [170, 170, 171], align=['R', 'R', 'R'])
        if curve['puntos']:
            fit = fit_polynomial([p['Q_L_s'] / 1000 for p in curve['puntos']], [p['H_m'] for p in curve['puntos']], curve['grado_ajuste'])
            callout(f"<b>Ajuste por mínimos cuadrados (grado {curve['grado_ajuste']}):</b> {escape(_polynomial_text(fit.coefficients, curve['grado_ajuste']))}<br/>"
                    f"con Q en L/s y H en m. R² = {fit.r_squared:.6f}. El punto de operación se calcula sobre este polinomio, no sobre la interpolación entre puntos.")
        cat = case.get('bomba_catalogo')
        if cat:
            lo, hi = cat['rango_recomendado_l_s']
            maker = cat.get('fabricante', 'VOGT')
            shut = f" Altura de cierre del catálogo: {cat['altura_cierre_m']:g} m." if cat.get('altura_cierre_m') is not None else ''
            callout(f"<b>Origen de la curva:</b> catálogo {escape(str(maker))}, modelo {escape(str(cat['modelo']))}, {escape(str(cat.get('rodete_texto') or cat['rodete']))}, "
                    f"{cat['rpm']} rpm (página {cat['pagina']}). Datos <b>del catálogo del fabricante, pendientes de revisión humana</b>; "
                    f"no sustituyen la curva certificada. Rango de uso: {lo:.2f} a {hi:.2f} L/s.{shut}", _WARN_BG)
        note('La eficiencia de la bomba se toma de la curva por punto si se ingresó; si no, se usa un valor constante asumido (no medido).' if not has_eta
             else 'La eficiencia de cada punto de la curva se interpola al caudal de operación.')
        if results:
            table(['Escenario', 'η bomba (%)', 'P hidráulica (kW)', 'P al eje (kW)', 'P eléctrica (kW)'],
                  [[r['Escenario'], _fmt(_pick(r, 'eta bomba (%)'), 1), _fmt(_pick(r, 'P hidráulica (kW)', 'P hidraulica (kW)')),
                    _fmt(_pick(r, 'P eje (kW)')), _fmt(_pick(r, 'P eléctrica (kW)', 'P electrica (kW)'))] for r in results],
                  [150, 80, 95, 90, 96], align=['L', 'R', 'R', 'R', 'R'], highlight={i: _WARN_BG for i, r in enumerate(results) if r.get('Q (L/s)') is None})
        cfg = case.get('configuracion_escenarios', [])
        if cfg:
            table(['Escenario', 'N / N nominal', 'Bombas en paralelo', 'Bombas en serie'],
                  [[r['label'], f"{r['phi']:.4f}", r['parallel_n'], r['series_n']] for r in cfg], [190, 110, 106, 105], align=['L', 'R', 'C', 'C'])

    # ------------------------------------------------------------------ 4. comparacion de bombas
    comparison = case.get('comparacion_bombas') or []
    section = 4
    if comparison:
        heading(f'{section}. Comparación de bombas candidatas')
        qkey = next((k for k in comparison[0] if k.startswith('Q (')), 'Q (L/s)')
        table(['Bomba', 'Velocidad', qkey, 'H (m)', 'η (%)', 'P eléctrica (kW)', 'Estado'],
              [[r.get('Bomba'), r.get('Velocidad'), _fmt(r.get(qkey)), _fmt(r.get('H (m)')), _fmt(r.get('η bomba (%)'), 1), _fmt(r.get('P eléctrica (kW)')),
                ('(*) ' if r.get('★') else '') + _status_label(r)] for r in comparison],
              [85, 65, 60, 50, 45, 75, 131], align=['L', 'C', 'R', 'R', 'R', 'R', 'L'],
              highlight={i: _WARN_BG for i, r in enumerate(comparison) if r.get('Q (L/s)') is None and r.get('Q (L/min)') is None})
        obs = [(r.get('Bomba'), r.get('Velocidad'), r.get('Observaciones')) for r in comparison if r.get('Observaciones')]
        for b, v, o in obs:
            bullet(f'<b>{escape(str(b))} · {escape(str(v))}</b>: {escape(str(o))}', markup=True)
        note('(*) = menor potencia eléctrica entre las opciones que cumplen el caudal mínimo requerido y no están extrapoladas. Es un criterio energético, no una selección de equipo.')
        section += 1

    # ------------------------------------------------------------------ 5. formulas y detalle
    story.append(PageBreak())
    heading(f'{section}. Fórmulas y detalle hidráulico')
    text('Esta sección explica cómo se obtiene cada número de la memoria: primero las ecuaciones, luego los valores del caso y por último un ejemplo resuelto paso a paso.')
    subheading(f'{section}.1 Ecuaciones utilizadas')
    lead('Unidades: Q en m³/s, D, L y ε en m, ρ en kg/m³, μ en Pa·s, g = 9,80665 m/s². Para convertir, Q [m³/s] = Q [L/s] / 1000.')
    table(['Magnitud', 'Ecuación', 'Qué significa'], [
        ['Velocidad media', 'v = 4·Q / (π·D²)', 'Caudal dividido por el área interior de la tubería. D es el diámetro interior.'],
        ['Número de Reynolds', 'Re = ρ·v·D / μ', 'Compara fuerzas de inercia y viscosas. Re < 2300: laminar; 2300 a 4000: transicional (poco confiable); > 4000: turbulento.'],
        ['Factor de fricción, laminar', 'f = 64 / Re', 'Solución exacta para flujo laminar.'],
        ['Factor de fricción, turbulento (Colebrook-White)', '1/√f = -2·log10( ε/(3,7·D) + 2,51/(Re·√f) )', 'ε es la rugosidad absoluta. Se resuelve por iteración (Newton-Raphson).'],
        ['Pérdida por fricción (Darcy-Weisbach)', 'hf = f·(L/D)·v² / (2·g)', 'Energía que se pierde por rozamiento en un tramo de longitud L, expresada como altura de columna de líquido (m).'],
        ['Pérdida en accesorios y equipos', 'hs = ΣK·v² / (2·g)', 'K es el coeficiente de cada accesorio. Si se ingresó como porcentaje de la fricción: hs = % · hf. Los equipos (ablandador, filtro...) se suman con su K: hs = hs_accesorios + K_equipo·v²/(2·g).'],
        ['Altura del sistema', 'H_sistema(Q) = Δz + Σhf + Σhs', 'Δz es el desnivel efectivo; se suman las pérdidas de todos los tramos. Es la altura que la bomba debe entregar.'],
        ['Punto de operación', 'H_bomba(Q) = H_sistema(Q)', 'El caudal de trabajo es donde ambas curvas se cruzan; se busca por bisección.'],
        ['Potencias', 'P_h = ρ·g·Q·H;   P_eje = P_h / η_bomba;   P_el = P_eje / η_motor', 'Hidráulica, al eje y eléctrica. Las eficiencias van en fracción (0,75 = 75 %).'],
        ['Variador de velocidad (VDF)', 'Q2 = Q1·(N2/N1);   H2 = H1·(N2/N1)²', 'Leyes de afinidad: al cambiar las rpm la curva se desplaza. La eficiencia se traslada al punto homólogo (aproximación).'],
    ], [105, 175, 231], align=['L', 'L', 'L'], bold_first=True)

    if detail is not None:
        what = 'caudal de diseño' if no_pump else 'punto de operación nominal'
        subheading(f'{section}.2 Valores en el {what}')
        lead(f"Caudal: Q = {op_q_l_s:.2f} L/s = {op_q_l_s / 1000:.5f} m³/s.")
        seg_rows = []
        for e, s in zip(detail.segment_evaluations, segments):
            seg_rows.append([e.label, f'{s.inside_diameter_mm:g}', f'{s.area_m2:.5f}', f'{e.velocity_m_s:.3f}', _thousands(e.reynolds), e.regime.value.capitalize(),
                             f'{e.friction_factor:.5f}', f'{e.friction_head_loss_m:.3f}', f'{e.minor_head_loss_m:.3f}'])
        table(['Tramo', 'DI (mm)', 'Área (m²)', 'v (m/s)', 'Re', 'Régimen', 'f', 'hf (m)', 'hs (m)'], seg_rows, [50, 42, 55, 45, 55, 66, 55, 50, 50],
              align=['L', 'R', 'R', 'R', 'R', 'C', 'R', 'R', 'R'])
        for e in detail.segment_evaluations:
            if e.equipment_head_loss_m > 0:
                bullet(f'<b>{escape(e.label)}</b>: de la pérdida hs, {e.equipment_head_loss_m:.3f} m corresponden a equipos instalados (ablandador, filtro...).', markup=True)
        for e in detail.segment_evaluations:
            if e.regime.value == 'transicional' or not e.friction_converged:
                bullet(f'<b>{escape(e.label)}</b>: {escape(e.friction_note)}', markup=True)

        sum_hf = sum(e.friction_head_loss_m for e in detail.segment_evaluations)
        sum_hs = sum(e.minor_head_loss_m for e in detail.segment_evaluations)
        subheading(f'{section}.3 Balance de alturas')
        bal = [['Desnivel efectivo Δz', f"{case['altura_estatica_m']:.3f}", 'Dato de entrada (sección 3.1)'],
               ['Σ pérdidas por fricción (hf)', f'{sum_hf:.3f}', 'Suma de la tabla anterior'],
               ['Σ pérdidas en accesorios y equipos (hs)', f'{sum_hs:.3f}', 'Suma de la tabla anterior' + (f' (equipos: {sum(e.equipment_head_loss_m for e in detail.segment_evaluations):.3f} m)' if any(e.equipment_head_loss_m > 0 for e in detail.segment_evaluations) else '')],
               ['Altura requerida por el sistema', f'{detail.total_head_m:.3f}', 'Δz + Σhf + Σhs']]
        if not no_pump and nominal:
            bal += [['Altura entregada por la bomba', f'{nominal["H (m)"]:.3f}', 'Polinomio de la curva evaluado en Q'],
                    ['Diferencia', f'{nominal["H (m)"] - detail.total_head_m:+.3f}', 'Debe ser casi cero en el punto de equilibrio (tolerancia del solver y redondeo)']]
        table(['Concepto', 'Valor (m)', 'Cómo se obtiene'], bal, [190, 80, 241], align=['L', 'R', 'L'], bold_first=True)

        e0, s0 = detail.segment_evaluations[0], segments[0]
        rho, mu = f['densidad_kg_m3'], f['viscosidad_pa_s']
        q_m3 = op_q_l_s / 1000.0
        subheading(f'{section}.4 Ejemplo resuelto: {e0.label}')
        steps = [
            ['1. Área', f'A = π·D²/4 = π·({s0.inside_diameter_m:.4f})²/4', f'{s0.area_m2:.5f} m²'],
            ['2. Velocidad', f'v = Q/A = {q_m3:.5f} / {s0.area_m2:.5f}', f'{e0.velocity_m_s:.3f} m/s'],
            ['3. Reynolds', f'Re = ρ·v·D/μ = {rho:.1f}·{e0.velocity_m_s:.3f}·{s0.inside_diameter_m:.4f} / {mu:.6g}', _thousands(e0.reynolds)],
            ['4. Factor de fricción', 'Colebrook-White con ε = ' + f'{s0.roughness_mm:g} mm y Re' if e0.regime.value == 'turbulento' else 'Según el régimen (ver 5.1)', f'f = {e0.friction_factor:.5f}'],
            ['5. Fricción', f'hf = f·(L/D)·v²/(2g) = {e0.friction_factor:.5f}·({s0.length_m:g}/{s0.inside_diameter_m:.4f})·{e0.velocity_m_s:.3f}²/(2·9,80665)', f'{e0.friction_head_loss_m:.3f} m'],
            ['6. Accesorios' + (' y equipos' if s0.equipment else ''), ('hs = % · hf' if s0.minor_loss_fraction is not None else 'hs = ΣK·v²/(2g)')
             + (f" + K_equipos·v²/(2g) = {s0.equipment_k:,.1f}·{e0.velocity_m_s:.3f}²/(2·9,80665)" if s0.equipment else '') + " (valor del tramo)", f'{e0.minor_head_loss_m:.3f} m'],
        ]
        if not no_pump and nominal:
            eta_p = (_pick(nominal, 'eta bomba (%)') or 0) / 100.0
            eta_m = (eta_motor or 0) / 100.0
            p_h = rho * 9.80665 * q_m3 * nominal['H (m)'] / 1000.0
            steps += [
                ['7. Potencia hidráulica', f'P_h = ρ·g·Q·H = {rho:.1f}·9,80665·{q_m3:.5f}·{nominal["H (m)"]:.2f} / 1000', f'{p_h:.2f} kW'],
                ['8. Potencia al eje', f'P_eje = P_h / η_bomba = {p_h:.2f} / {eta_p:.3f}', f'{(p_h / eta_p) if eta_p else float("nan"):.2f} kW'],
                ['9. Potencia eléctrica', f'P_el = P_eje / η_motor = {(p_h / eta_p) if eta_p else float("nan"):.2f} / {eta_m:.3f}', f'{_fmt(_pick(nominal, "P eléctrica (kW)", "P electrica (kW)"))} kW'],
            ]
        table(['Paso', 'Expresión con los valores del caso', 'Resultado'], steps, [105, 306, 100], align=['L', 'L', 'R'], bold_first=True)
        note('Los resultados del ejemplo se muestran redondeados; los cálculos internos usan precisión completa, por lo que la última cifra puede diferir levemente.')
    else:
        text('No hay punto de operación nominal ni caudal de diseño: no se evalúan pérdidas por tramo.')

    # ------------------------------------------------------------------ 6. verificaciones
    heading(f'{section + 1}. Verificaciones y límites del modelo')
    subheading(f'{section + 1}.1 Presión frente a la clase de presión (PN)')
    if pressure:
        table(['Tramo', 'Presión estimada (bar)', 'Clase PN', 'Presión nominal (bar)', 'Resultado'],
              [[r['tramo'], f"{r['presion_diseno_bar']:.3f}", r.get('clase_pn') or '—', f"{r['pn_bar']:g}", 'Cumple' if r['passed'] else 'SUPERA'] for r in pressure],
              [90, 115, 90, 120, 96], align=['L', 'R', 'C', 'R', 'C'], highlight={i: _WARN_BG for i, r in enumerate(pressure) if not r['passed']})
        note('La presión estimada usa la condición de cierre de la bomba (presión máxima de impulsión) y las cotas ingresadas.')
    else:
        text('No evaluada para este caso.')
    subheading(f'{section + 1}.2 NPSH (succión)')
    if npsh:
        margin_real = npsh.get('margen_real_m', npsh['npsh_disponible_m'] - npsh['npsh_requerido_m'])
        table(['Parámetro', 'Valor (m)', 'Significado'], [
            ['NPSH disponible', f"{npsh['npsh_disponible_m']:.2f}", 'Carga de succión disponible sobre la presión de vapor del líquido'],
            ['NPSH requerido por la bomba', f"{npsh['npsh_requerido_m']:.2f}", 'Dato del fabricante'],
            ['Margen de seguridad exigido', f"{npsh['margen_seguridad_m']:.2f}", 'Criterio de diseño'],
            ['Margen real (disponible - requerido)', f'{margin_real:.2f}', 'Debe ser mayor o igual al margen exigido'],
        ], [190, 70, 251], align=['L', 'R', 'L'], bold_first=True)
        callout('<b>Resultado:</b> ' + verdict(npsh['passed']) + ('. No hay riesgo de cavitación con estos datos.' if npsh['passed'] else '. Existe riesgo de cavitación: revisa la succión o la bomba.'),
                '#eef7f0' if npsh['passed'] else _WARN_BG)
    else:
        text('No evaluado en este caso. Para incluirlo, ingresa los datos de succión y NPSH requerido en el paso 5 de la aplicación.')
    subheading(f'{section + 1}.3 Golpe de ariete (estimación simplificada)')
    if surge:
        table(['Parámetro', 'Valor', 'Significado'], [
            ['Celeridad de la onda a', f"{surge['celeridad_m_s']:.0f} m/s", 'Velocidad con que viaja la onda de presión por la tubería'],
            ['Tiempo crítico 2L/a', f"{surge['tiempo_critico_s']:.2f} s", 'Cierres más rápidos que esto son "rápidos"'],
            ['Tiempo de cierre de la válvula', _fmt(surge.get('tiempo_cierre_s')) + ' s' if surge.get('tiempo_cierre_s') is not None else '—', 'Dato ingresado'],
            ['Régimen de cierre', str(surge['regimen']).capitalize(), 'Rápido: sobrepresión máxima (Joukowsky)'],
            ['Sobrepresión ΔH', f"{surge['sobrepresion_m']:.1f} m  ({surge['sobrepresion_m'] / 10.197:.2f} bar)", 'Aumento por encima de la altura de operación'],
            ['Altura pico', f"{surge['presion_pico_m']:.1f} m  ({surge['presion_pico_m'] / 10.197:.2f} bar)", 'Altura previa + ΔH'],
        ], [150, 120, 241], align=['L', 'R', 'L'], bold_first=True)
        note('No es una simulación transitoria de toda la red.')
    else:
        text('No evaluado en este caso. Para incluirlo, ingresa los datos de cierre de válvula en el paso 5 de la aplicación.')

    subheading(f'{section + 1}.4 Límites del modelo')
    for item in [
        'Modelo de tramos en serie, sin ramificaciones. La curva del sistema se muestrea en 60 puntos y se interpola linealmente; fuera de su rango se mantiene el valor extremo. No extrapolar el resultado a otra configuración.',
        'Perfil de energía y presión: ilustrativo, con pendiente uniforme y pérdidas repartidas; no contiene topografía medida ni sustituye un estudio transiente.',
        'Los K de accesorios son genéricos. Las tablas de catálogo están pendientes de revisión; las dimensiones no certifican disponibilidad, compatibilidad química ni presión admisible a otras temperaturas. El diámetro HDPE se deriva del espesor mínimo y no incorpora tolerancias.',
        'Las propiedades ingresadas manualmente son responsabilidad de quien las ingresa. Fuentes del motor y supuestos: core/hydraulics y documentación HYDRAULICS_PUMP_OPERATING_POINT.',
        case['_aviso'],
    ]:
        bullet(item)

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont('BESBReport', 9)
        canvas.setFillColor(colors.HexColor('#4a5a6a'))
        canvas.drawString(42, 25, 'Memoria de cálculo | Modelo en desarrollo')
        canvas.drawRightString(A4[0] - 42, 25, f'Página {doc.page}')
        canvas.restoreState()

    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=42, leftMargin=42, topMargin=36, bottomMargin=42, title='Memoria de cálculo de bombeo', author='')
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
