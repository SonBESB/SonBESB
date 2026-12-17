# Soporte pedestal de cañería — modelo genérico (CadQuery), V0.1

**Estado: no forma parte del flujo CustomScript de AutoCAD Plant 3D 2025
(ver `docs/PLANT3D_CUSTOMSCRIPT.md`). Este es el camino "modelo genérico
paramétrico" acordado explícitamente con el usuario: produce STEP/STL y
una tabla de fabricación en PDF, sin tocar Plant 3D ni su rama de
validación en hardware real.**

## Fuente

Plano real de fabricación, suministrado por el usuario:

> AMEC International (Chile) S.A. — "Proyecto Hipógeno", Compañía Minera
> Carmen de Andacollo — "ESTANDAR DE SOPORTES - TIPO PEDESTAL P/CAÑERIA
> HORIZONTAL, HASTA 24"" — Plano STD No. 86, Hoja 1/1, Rev. 1.

Todo valor numérico en `core/models/pipe_support.py` es una transcripción
verbatim de ese plano — ningún número fue inventado.

## Qué existe hoy

- `core/models/pipe_support.py` — tabla paramétrica real (4 filas, por
  rango de diámetro de cañería: 3″@4″, 6″@10″, 12″@16″, 18″@24″) +
  dimensiones fijas (ancho máx. de cuna 1500mm, altura máx. de columna
  4500mm, mortero de nivelación 25mm, placa de tapa PL.6, placa base
  PL.10mm, material ASTM A36).
- `core/geometry/pipe_support_geometry.py` — geometría pura (sin
  cadquery) que arma el layout esquemático: placa base, columna, placa
  de tapa, silleta/cuna semicircular para la cañería.
- `cad/backends/pipe_support_cadquery_backend.py` — backend CadQuery
  (mismo patrón de import "guardado" que `cad/backends/cadquery_backend.py`)
  que construye el sólido y exporta STEP/STL.
- `core/geometry/pipe_support_fabrication_report.py` — genera un PDF con
  la tabla paramétrica real + el detalle de patrón de pernos (Sección A)
  + dimensiones fijas, para el diámetro de cañería elegido.

## Qué NO está resuelto todavía (deliberadamente, no por descuido)

El plano da los **códigos de catálogo** de los perfiles de acero (p. ej.
`C12.5x8.19`, `IC20x40.7`, `L8x5.96`) pero no la sección completa (ancho
de ala, espesor de alma/ala, radios de acuerdo). Dos huecos quedan
explícitamente señalados en `PipeSupportGeometry.warnings` y en el
docstring de `pipe_support_geometry.py`:

1. **Perfil de columna/placa base**: se usa SOLO el número nominal del
   código (asumido en centímetros, convención habitual de catálogos
   sudamericanos de "canal U"/ICHA), renderizado como un bloque cuadrado
   placeholder — NO es la sección real.
2. **Diámetro exterior de cañería**: aproximado como diámetro nominal
   (NPS) × 25.4mm — NO es el OD real de ninguna norma de schedule.
3. **Huella de la placa base**: el plano no da un ancho propio para la
   placa base, así que se usa el mismo ancho que la placa de tapa (C).

Estos tres supuestos están para ser **reemplazados**, no para quedarse:
hace falta (a) una tabla real de perfiles de acero (ICHA/AISC) y (b) una
tabla real de diámetro exterior/schedule de cañería, igual que el codo
necesitó `data/repository.py` (Excel real) antes de poder generar
geometría confiable.

## Qué SÍ es 100% confiable hoy

- La tabla paramétrica completa (perfiles por código, anchos C, diámetros
  de perforación, diámetro de perno) — transcripción directa del plano.
- El PDF de fabricación (`pipe_support_fabrication_report.py`) — no
  inventa ninguna dimensión, solo reproduce lo que el plano ya dice.

## Próximos pasos posibles

- Conseguir una tabla real de perfiles de acero para reemplazar el bloque
  placeholder por la sección real (canal U / ángulo / perfil I).
- Conseguir una tabla real de diámetro exterior/schedule de cañería.
- Si en algún momento se requiere que este soporte viva en el Spec nativo
  de Plant 3D (no es el plan actual), habría que reiniciar desde cero el
  mismo protocolo de investigación + fixture mínimo + validación en
  hardware real usado para el codo (ver `docs/PLANT3D_CUSTOMSCRIPT.md`) —
  la API de Plant3D para componentes "Support"/"Structure" no ha sido
  investigada todavía.
