# Bombeo — Punto de Operacion (`core/hydraulics/`)

Modulo de hidraulica de sistemas de bombeo: interseccion entre la curva
de una bomba y la curva de un sistema de tuberias, con verificacion
NPSH, leyes de afinidad (VDF, recorte de rodete, bombas gemelas) y
potencia. Independiente del motor geometrico de codos (`core/geometry/`).

## Origen y motivacion

El punto de partida fue una app web de referencia, **PiezoCalc**
(pump.geo-alba.com), que resuelve el mismo problema (tramos en serie +
accesorios + curva de bomba -> caudal de equilibrio) con una interfaz
en vivo. Se analizo su base de calculo y se encontraron limitaciones
reales:

1. **Sin viscosidad como input** — solo pide densidad; el Reynolds (y
   por tanto la friccion) asume implicitamente agua a una temperatura
   fija, sin advertirlo.
2. **Curva de bomba por interpolacion lineal de 3 puntos** — cerca de
   los extremos (cierre, caudal de fuga) puede desviar la carga varios
   metros respecto a una curva real, tipicamente concava.
3. **Eficiencia de bomba constante en todos los escenarios VDF** — la
   eficiencia real cae fuera del punto de mejor eficiencia (BEP), que
   ademas se desplaza al escalar la velocidad.
4. **Coeficientes K sin dependencia del diametro** (heredado tambien
   de la fuente usada aqui, ver mas abajo).
5. **Sin verificacion NPSH** — ausencia total de calculo de cavitacion.
6. **Solo modela la linea de impulsion** — la succion no aparece.
7. La columna "Presion" de su tabla por tramo literalmente dice "no
   evaluado" — seleccionan una clase PN pero nunca comparan la presion
   de trabajo calculada contra ella.

Para portar una version mas rigurosa se uso como segunda fuente una
planilla de calculo en SMath Studio (`Bombas.sm`, autor: Bryam Perez,
compartida por el usuario junto con el pedido), que sí resuelve varios
de estos puntos correctamente:

- Factor de friccion por **Colebrook-White** (implicito, resuelto via
  Newton-Raphson), no Swamee-Jain.
- Curva de bomba y de sistema por **regresion de minimos cuadrados**
  (`polyfit`, grados constante/lineal/cuadratica/cubica), no
  interpolacion lineal.
- **NPSH disponible vs requerido**, con presion atmosferica corregida
  por altitud (formula barometrica ISA) y presion de vapor por
  temperatura, y un margen de seguridad de 1 m sobre el NPSH del
  fabricante.
- Leyes de afinidad completas: variador de frecuencia, recorte de
  rodete, bombas gemelas en paralelo y en serie.

Pero la planilla SMath tambien tiene un bug real, que se corrigio al
portar el codigo:

- **`potencia(Q, H, eta)` hardcodea 1000 kgf/m3** (agua) en vez de
  recibir la densidad como parametro. Si se reutiliza esa funcion con
  un fluido de otra densidad, el resultado queda mal sin ningun aviso.
  Aqui (`power.py`) la densidad es siempre un argumento explicito.

Y una discrepancia real entre ambas fuentes que se documenta en vez de
ocultar: la tabla de coeficientes K de PiezoCalc y la de la planilla
SMath difieren para "valvula de compuerta" (ver `minor_losses.py`,
`FITTING_K_DISCREPANCIES`) — ninguna de las dos cita una norma
especifica (tipo Crane TP-410) para su tabla, asi que ningun K de
`FITTING_K_TABLE` debe tomarse como definitivo sin contrastarlo contra
el catalogo real del accesorio.

## Estructura

| Modulo | Responsabilidad |
|---|---|
| `fluids.py` | Densidad/viscosidad del agua por tabla (Cengel & Cimbala) interpolada por temperatura, o fluido personalizado marcado explicitamente como no verificado. |
| `friction.py` | Reynolds, Colebrook-White (Newton-Raphson) con rama laminar exacta (`Re<2300`) y aviso explicito en zona transicional (`2300<=Re<=4000`), perdida Darcy-Weisbach. |
| `minor_losses.py` | Tabla de K por tipo de accesorio (fuente citada, discrepancias documentadas) y perdida singular. |
| `curve_fit.py` | Ajuste polinomico por minimos cuadrados con R^2 siempre reportado. |
| `system_curve.py` | Tramos de tuberia en serie, evaluacion punto a punto (velocidad, Re, f, hf, hs) y barrido de curva de sistema. |
| `operating_point.py` | Interseccion bomba/sistema por biseccion pura Python (sin scipy); devuelve `found=False` con razon explicita si no hay cambio de signo, en vez de inventar un caudal. |
| `affinity.py` | Leyes de afinidad Q∝phi, H∝phi^2, P∝phi^3; eficiencia trasladada por punto (no aplanada); bombas gemelas en paralelo/serie. |
| `npsh.py` | Presion atmosferica (ISA) y de vapor (Tetens) como columna de fluido, NPSH disponible, chequeo PASS/FAIL con margen de seguridad. |
| `power.py` | Potencia hidraulica/al eje/electrica con densidad real siempre explicita. |
| `pressure_rating.py` | Presion de diseno en condicion de shutoff (Q=0, sin friccion) por tramo vs su clase PN, PASS/FAIL. |
| `velocity_check.py` | Velocidad vs rango recomendado (guia de practica, no norma), PASS/BAJA/ALTA por tramo. |
| `surge.py` | Golpe de ariete: celeridad de onda (Korteweg), tiempo critico 2L/a, Joukowsky para cierre rapido y aproximacion lineal para cierre lento. |

## Ampliaciones agregadas tras el analisis inicial (segunda ronda)

Tras entregar la primera version, se le pidio a este modulo un analisis
de que mas se podia agregar "de manera ingenieril". Se identificaron 11
puntos, priorizados por costo/valor; el usuario eligio 4 para esta
ronda (los otros quedan en el backlog, ver seccion de limitaciones):

1. **Presion de diseno vs PN en condicion de shutoff** (`pressure_rating.py`)
   — cierra el hueco de PiezoCalc donde la columna "Presion" decia
   literalmente "no evaluado". Se evalua a Q=0 (sin friccion, toda la
   carga de la bomba aparece como presion estatica) por ser la
   condicion mas exigente en regimen permanente.
2. **Velocidad min/max** (`velocity_check.py`) — PASS/BAJA/ALTA contra
   un rango editable (0.6-3.0 m/s por defecto), declarado como guia de
   practica, no como limite normativo.
3. **Golpe de ariete** (`surge.py`) — el pendiente mas serio identificado
   en el analisis: un diseno que pasa el chequeo de presion en regimen
   permanente puede superar la clase PN varias veces durante un cierre
   de valvula. Modelo simplificado (celeridad de tuberia de pared
   delgada + Joukowsky/cierre lento), declarado como tal — no
   reemplaza un analisis transiente completo (metodo de las
   caracteristicas).
4. **Exportar caso a JSON** — mismo patron que `elbow_to_dict` del
   modulo de codos: inputs + resultados descargables, sin mecanismo de
   reimportacion (igual que el modulo de codos).

Sobre el fluido: se evaluo agregar reologia no-newtoniana (pulpas/lodos
mineros, dado el dominio `geo-alba.com`), pero el usuario indico que el
fluido de trabajo por defecto sigue siendo agua — la seccion de fluido
personalizado (`custom_fluid`) ya permite ingresar densidad/viscosidad
manualmente para una estimacion aproximada de una pulpa, pero eso trata
al fluido como newtoniano equivalente: es una aproximacion de primer
orden, no un modelo de reologia Bingham/power-law. Si el fluido de
trabajo real no es agua, ese aviso debe tomarse en serio antes de usar
los resultados para diseno.

## Limitaciones conocidas (no resueltas, declaradas)

- **K de accesorios sin dependencia del diametro** — en la practica
  (metodo Crane, `K = f_T * L/D`) K varia con el diametro nominal. Para
  un accesorio critico de una linea real, usar el K de catalogo
  especifico del fabricante, no esta tabla generica.
- **Viscosidad del agua fija por tabla, no corregida para otros
  fluidos** — para un fluido distinto del agua, el usuario debe
  ingresar densidad y viscosidad manualmente (`custom_fluid`); no se
  extrapola ninguna correlacion.
- **Presion de vapor (Tetens) valida solo para agua entre 0-100 C** —
  no se aplica a otros fluidos.
- **Interseccion via biseccion asume una unica raiz en el rango** — si
  la curva de sistema no es monotona (topologia mas compleja que
  tramos en serie con un solo punto de union) puede no encontrar todas
  las intersecciones. Suficiente para el modelo de tramos en serie que
  implementa `system_curve.py`, no para redes ramificadas.
- **La UI (`ui/pump_operating_view.py`) soporta N tramos en serie**
  (sin limite artificial) — pero sigue siendo un modelo de tramos EN
  SERIE, no modela redes con derivaciones (tees que reparten caudal).
- **El perfil de elevacion para el chequeo de presion se reparte
  proporcional a la longitud acumulada**, no a cotas de terreno reales
  — mismo supuesto que declara PiezoCalc ("perfil ilustrativo").
- **El golpe de ariete usa un modulo elastico de tuberia generico por
  material** (no de catalogo especifico del fabricante) y asume el
  modulo de compresibilidad del agua para el fluido — si el fluido real
  no es agua, ese valor no aplica y el resultado de sobrepresion queda
  mal sin que la UI lo bloquee (solo lo advierte).
- **No implementado (backlog, ver seccion de ampliaciones):** redes
  ramificadas, diametro economico, reologia no-newtoniana/transporte de
  solidos, bombas no identicas en paralelo, derateo de presion HDPE por
  temperatura, fuerzas de empuje en codos bajo presion, catalogo de
  materiales de fabricante (PEXGOL/HDPE/PVC/acero/hierro fundido) — este
  ultimo con diseno propuesto pendiente de que el usuario aporte los
  PDF de catalogo.

## Validacion cruzada realizada

Con los mismos inputs del caso de ejemplo de PiezoCalc (tramo de 1250 m,
DI=250 mm HDPE, rugosidad 0.007 mm, altura estatica 18.5 m, curva de
bomba (0,38)/(100,34)/(220,24) L/s-m, eta bomba 75%, eta motor 92%),
este modulo entrega Q=103.63 L/s / H=33.78 m (PiezoCalc: Q=103.50 L/s /
H=33.71 m) — la diferencia de ~0.1-0.2% es la esperada entre
Colebrook-White (aqui) y Swamee-Jain (PiezoCalc), y confirma que la
implementacion es consistente con la referencia en el rango donde
ambas correlaciones deberian coincidir.


## Catalogo PEXGOL (borrador 2023)

Selector por clase y referencia, presion admisible por temperatura para agua,
espesor para golpe de ariete y procedencia exportada. Ver
[PEXGOL_CATALOG.md](PEXGOL_CATALOG.md) para alcance y 26 discrepancias.
Datos pendientes de revision humana; resultados preliminares.

## Presion de borde (tie-in / destino presurizado)

Limitacion real reportada por el usuario: el "Desnivel entre destino y
origen" solo captura la diferencia de cota, no una diferencia de presion
de borde cuando el sistema conecta a una red existente con presion
conocida (tie-in) y debe entregar a una presion minima en el destino
(ej. una sala de proceso). Antes, la unica forma de modelar eso era
mezclarlo a mano dentro del campo de desnivel, sin dejar rastro de que
parte era geometria y que parte era presion.

`core/hydraulics/system_curve.pressure_boundary_head_m(available_bar,
required_bar, density_kg_m3)` convierte `(presion_requerida -
presion_disponible)` a una carga equivalente en metros (ecuacion de
energia entre el origen y el destino: positivo exige mas carga a la
bomba, negativo indica que la presion ya disponible en el origen cubre
parte o toda la presion requerida en el destino). La UI lo suma al
desnivel geometrico para obtener el "desnivel efectivo" que alimenta la
curva de sistema — ambos valores (geometrico y el ajuste) quedan
visibles por separado en pantalla y en el JSON exportado
(`desnivel_geometrico_m`, `presion_disponible_origen_bar`,
`presion_requerida_destino_bar`, `altura_estatica_m`). Por defecto ambas
presiones son 0 bar (ambos extremos abiertos a la atmosfera), que es un
no-op: no cambia el comportamiento de un caso que no las usa.

No se mezcla con la fricción ni con el modo "% de la fricción" para
accesorios (ver seccion anterior): son tres ajustes de carga
independientes y con una fuente fisica distinta cada uno (perdida por
friccion, perdida/estimacion por accesorios, diferencia de presion de
borde).

**Bug encontrado y corregido tras revision externa (OT-120):** el "desnivel
efectivo" de arriba es valido SOLO para resolver el punto de equilibrio
bomba-sistema — nunca debe reutilizarse como si fuera la elevacion real en
un calculo que dibuja un perfil de presion fisico. Las primeras versiones
de `illustrative_profile` (perfil de energia) y `build_shutoff_pressure_profile`
(presion vs PN en shutoff) recibian ese valor ya mezclado con la presion de
borde en el parametro pensado para la elevacion geometrica, lo que producia
una cota ficticia y, en el perfil ilustrativo, presiones negativas espurias
que no reflejaban la instalacion real. Corregido: ambas funciones ahora
reciben la elevacion geometrica real por separado y un nuevo parametro
`inlet_pressure_head_m` con la carga de la presion real ya disponible en la
succion (0.0 por defecto, sin cambio de comportamiento cuando no se usa
presion de borde). Ver `pressure_to_head_m` en `system_curve.py` para la
conversion bar -> m reutilizada en ambos lugares.

Este mismo mecanismo (`inlet_pressure_head_m=0`, sin bomba) es el que
calcula la "presion residual estimada en el destino" que se muestra en el
modo sin bomba: toma la presion real de entrada, resta las perdidas y la
elevacion real, y entrega la presion que efectivamente llegaria al destino
sin ningun aporte de bomba — independiente de cualquier presion "requerida"
que se haya ingresado como supuesto de diseño.

## Importar una tabla de requisitos (CSV)

Modulo `core/hydraulics/requirements_import.py`, expuesto en la UI como
"📥 Importar tabla de requisitos (CSV)" al inicio de la calculadora. Pensado
para el flujo de trabajo real: el usuario ya trae una tabla de requisitos de
ingenieria (como la de OT-120 — parametro/valor) y quiere que la calculadora
arranque con esos datos en vez de reescribirlos campo por campo.

Formato esperado: CSV de dos columnas, `parametro,valor`. Tolera acentos,
mayusculas, unidades inline ("12,50 m", "2,5 bar", "82 L/min = 1,3667 L/s")
y separador decimal "," o ".". La lista completa de nombres de parametro
reconocidos esta en `_KEY_ALIASES` del modulo.

**Mismo limite deliberado que la libreria de casos guardados, y por la misma
razon** (ver seccion de arriba): solo se rellenan campos INDEPENDIENTES —
fluido, temperatura, desnivel geometrico, presiones de borde, un tramo con
geometria MANUAL (longitud, diametro interior, rugosidad, clase PN, % de
accesorios) y el caudal de diseno (que activa el modo sin bomba). Nunca se
rellenan: accesorios detallados por pieza, selecciones de catalogo
HDPE/PEXGOL, la curva Q-H de la bomba, ni escenarios VDF — esas claves de
estado son interdependientes entre si y reconstruirlas mal desde un CSV
generico es peor que dejarlas en blanco. Mas de un tramo tampoco se soporta
todavia (solo Tramo 1); con varios tramos reales, se completan a mano los
siguientes.

Cada parametro no reconocido o fuera de este alcance se lista explicitamente
en la UI ("N parametro(s) no importado(s)") en vez de fallar en silencio. Un
archivo ya aplicado no se vuelve a aplicar solo en cada rerun (se guarda su
hash en `session_state`): el usuario puede editar los campos despues de
importar sin que la importacion los pise de vuelta.

## Comparacion de bombas candidatas

Paso 3 ("Comparar con otras bombas candidatas") y paso 4 ("Comparacion de bombas candidatas").
Modulo: `core/hydraulics/pump_comparison.py` (sin formulas nuevas: orquesta `fit_polynomial`,
`scale_by_affinity`, `twin_parallel/series`, `solve_operating_point` y `compute_power`).

* La bomba de la curva principal participa con sus mismos datos y escenarios (rpm, paralelo, serie);
  se pueden agregar hasta 4 bombas mas, cada una con su curva Q-H, eficiencia (por punto o constante),
  eficiencia de motor, velocidad nominal, hasta 3 velocidades alternativas y N en paralelo/serie.
* Todas se evaluan contra la MISMA curva del sistema; la tabla y el grafico se actualizan con el
  selector L/s <-> L/min. Se puede descargar la tabla en CSV y va dentro del JSON del caso
  (`comparacion_bombas`).
* Banderas de advertencia (no son decoracion, evitan decisiones malas):
  * **Extrapolacion**: si el punto de operacion cae fuera del rango Q de los datos ingresados (ya con
    la velocidad escalada) se marca y se excluye de la marca de "menor potencia". El ajuste polinomial
    no es una medicion fuera de ese rango.
  * **Eficiencia relativa**: si la curva trae eta por punto se informa eta/eta_max; bajo 75 % se avisa
    que opera lejos de su mejor punto.
  * **Sin interseccion / sin eficiencia / curva invalida / eficiencia <= 0**: se informa el motivo; nunca
    se inventa un caudal.
* La marca ★ (menor potencia electrica) solo aparece si el usuario indica un caudal minimo requerido,
  y solo compite lo que lo entrega y no esta extrapolado. Sin ese dato la bomba que entrega menos
  caudal siempre ganaria, que no es una comparacion justa. Es un criterio energetico, no una
  seleccion de equipo: no considera NPSH, costo, rango de operacion recomendado ni disponibilidad.
* Limitaciones: las leyes de afinidad trasladan la eficiencia sin recalcularla (aproximacion; la curva
  del fabricante a esa rpm es mejor); N bombas en paralelo/serie se suponen identicas; el PDF de la
  memoria todavia no incluye esta comparacion.

Validacion: `tests/test_pump_comparison.py` contrasta contra solucion cerrada (bomba H = a - bQ^2,
sistema H = Hs + kQ^2, con afinidad y N en paralelo/serie) y verifica que el nominal de una candidata
coincide con la ruta de calculo principal.

## Catalogo de bombas normalizadas VOGT (serie N / NM) y selector

Fuente: catalogo del fabricante "VOGT - Serie Normalizada: Catalogo de Seleccion" (130 paginas, 50 Hz; curvas en las paginas
39 a 125, indice en la 38). Archivo de datos: `data_sources/pump_catalog/vogt_serie_n_nm.json`. Modulos:
`core/hydraulics/pump_catalog.py` (datos y selector), `ui/pump_catalog_view.py` (interfaz),
`tools/extract_vogt_catalog.py` (extraccion; herramienta de desarrollo, no corre en la app).

**Como se obtuvieron los datos.** Las paginas de curvas son dibujo vectorial, no imagenes. Se leyo el trazo exacto de cada
curva, se calibraron los ejes contra la rejilla y se convirtio a unidades fisicas (no se estimo "a ojo"). Cada curva trae
el tramo grueso, que el propio catalogo define como **rango de funcionamiento recomendado** (pagina 34); no incluye el caudal
a cero. La eficiencia no se lee: se DERIVA como eta = rho g Q H / P2 con rho = 1000 kg/m3 (condicion del catalogo: agua
a 20 C, 1 cSt).

**Control de calidad.**
* Calibracion de ejes: residuo maximo por pagina <= 1,5 pt (< ~0,2 m / ~0,1 m3/h); si no se cumple, la pagina se rechaza.
* Control independiente de eficiencia: la eficiencia maxima derivada de las curvas H y P2 se compara con la mayor impresa en
  las isolineas del catalogo. En las paginas completas la diferencia media fue ~0,9 puntos porcentuales (max ~2,7). Si
  supera 3 puntos, el modelo pierde potencia y eficiencia.
* Coherencia fisica de las 300+ curvas: altura decreciente hacia el final, eficiencias entre ~11 % y ~87 %, sin picos
  aislados (se descubrio y corrigio un pico espurio de un solo punto).
* Cobertura: 76 de 87 paginas (60 con altura, potencia y eficiencia; 16 solo con curva de altura). **Pendientes** (curvas casi
  superpuestas o etiquetas atipicas que no se pueden separar de forma fiable): paginas 56, 61, 67, 71, 72, 95, 105, 109,
  110, 118, 123. Se listan en el propio JSON y en la aplicacion.

**Que hace la aplicacion.**
* Paso 3, "Cargar una bomba del catalogo": vuelca la curva del rodete elegido en la tabla de la bomba (editable), con la
  velocidad nominal y el ajuste cubico. Si el punto de operacion resultante cae fuera del rango recomendado, avisa que es
  extrapolacion y que no sirve para seleccionar.
* Paso 4, "Selector de bombas VOGT": evalua cada rodete contra la curva del SISTEMA (tambien sin bomba elegida). El punto de
  operacion se busca solo dentro del rango recomendado, interpolando linealmente los puntos reales (sin polinomio); si no
  hay cruce ahi se descarta y se cuenta el motivo (sobrada / corta). Muestra Q, H, eficiencia, potencia electrica, motor
  ISO 5199 sugerido (tabla de la pagina 19), NPSHr (curva unica del modelo; el catalogo pide >= 0,5 m de margen) y exceso de
  caudal. Con otra densidad, la potencia se recalcula con rho real (la eficiencia es propiedad de la bomba).

**Limitaciones declaradas.** Datos digitalizados, pendientes de revision humana: no sustituyen la curva certificada ni la
confirmacion del fabricante. Curvas de agua limpia: para liquidos viscosos hay que corregir H, Q y eta (no se hace). Solo
velocidades nominales (2900, 1450, 900 rpm) y rodetes discretos del catalogo. La seleccion es un criterio tecnico
preliminar: no considera costo, disponibilidad ni curva de sistema variable.

### Segundo catalogo: Calpeda NM / NMS / NM4 / NMS4

Fuente: "Calpeda - Electrobombas centrifugas monobloc NM, NMS, NM4, NMS4", ed. 09/2026 (64 paginas). Archivo:
`data_sources/pump_catalog/calpeda_nm_nms.json`, generado con `tools/extract_calpeda_catalog.py`.

A diferencia del catalogo VOGT, este trae **tablas numericas** ("Prestaciones", paginas 5-6, 8-10, 13-14, 16-18): la altura
H a cada caudal para cada modelo y rodete, **incluida la altura de cierre (Q = 0)**, y el motor (kW). Son numeros impresos
por el fabricante, no una digitalizacion de dibujos (excepto la potencia y la eficiencia de la segunda etapa). Quedan: 81 modelos y 250 rodetes (NM 16, NMS 22, NM4 16, NMS4 27).

* Un guion en la tabla significa "no especificado": la curva de cada rodete empieza en el primer caudal con valor; el valor a
  Q = 0 es la altura de cierre. Al cargar la bomba en el paso 3 se antepone ese punto (dato del fabricante, no
  extrapolacion), de modo que la comprobacion de presion de cierre usa el dato real.
* **Control de calidad:** la fila en l/min de cada tabla debe coincidir con la de m3/h (se tolera el desborde de texto que el
  PDF imprime en dos celdas de la pagina 18); cada curva debe ser fisicamente coherente (maximo en la primera mitad,
  decreciente despues, tolerando el redondeo de 0,1 m; altura de cierre compatible con el primer tramo); y se eliminan las
  filas duplicadas que `pdfplumber` devuelve para 4 paginas (se detecto porque el selector mostraba cada rodete repetido).
  Verificado a mano contra la fila impresa NM 40/20A (cierre 57,5 m y 11 puntos) y contra el grafico de la pagina 22.
* **Segunda etapa: potencia y eficiencia desde los graficos (paginas 20-35).** Cada modelo tiene 4 graficos apilados (altura,
  potencia, eficiencia, NPSH). Se calibran los ejes contra la rejilla y se siguen las curvas de potencia y de eficiencia. La
  validacion es fisica: se prueban todas las parejas (curva de potencia, curva de eficiencia) del bloque y solo se acepta la que
  cumple eta_dibujada = rho g Q H / P usando la altura EXACTA de la tabla (diferencia media <= 3 puntos porcentuales).
  Resultado honesto: **19 de 250 rodetes (8 %) en 9 modelos** pasaron (diferencia media 1,2 pp; maxima 2,7 pp); 22 fueron
  rechazados por la validacion y 47 no tenian curvas separables. Se leyeron 33 bloques de ~55: la geometria de los graficos
  varia mucho entre paginas y en varios casos las curvas estan demasiado juntas para separarlas. Los rodetes sin validacion
  conservan solo su altura (exacta) y su motor; el selector no les calcula potencia ni eficiencia.
* **NPSH de Calpeda: NO incluido.** Se puede leer del grafico, pero no tiene un control cruzado independiente (la eficiencia si
  lo tiene) y subestimar el NPSH requerido llevaria a un riesgo de cavitacion.
* Diametros de rodete (Ø): solo los 11 que el catalogo imprime como texto junto a la letra del rodete en el grafico de altura.
* Los rodetes se identifican por letra (A, B, C, D, S, AR...), tal como en las tablas.

### Perdidas singulares: ingresar metros y convertir a %

En el modo "estimar como % de la friccion" se puede elegir "Tengo la perdida en metros -> convertir a %": se ingresa la perdida
singular conocida (m.c.a., bar o kPa) y el caudal al que se conoce (L/min, L/s o m3/h), y la app calcula

    fraccion = perdida / hf(Q_ref),   hf = friccion del tramo (Darcy-Weisbach/Colebrook-White) a ese caudal.

* El caudal es indispensable: la friccion del tramo depende del caudal, asi que un numero en metros solo equivale a un % a
  UN caudal. Verificado con el caso OT-120: 0,00580 m de accesorios sobre hf = 0,05805 m (82 L/min) = 9,99 % (el 10 % original).
* El % queda fijo en otros caudales. Es una buena aproximacion en regimen turbulento (accesorios y friccion crecen ~Q^2; frente
  a un accesorio real de K constante la diferencia fue < 12 % en el rango probado) y peor en regimen laminar o de transicion.
* El boton "Usar este % como valor fijo" copia el % calculado al campo de porcentaje. La perdida inicial es 0: no se asume nada.

## Equipos instalados (ablandador, filtro, medidor): factor K

Cada tramo admite hasta 4 equipos con perdida propia (paso 2, "Equipos instalados en este tramo"). Su perdida se SUMA a las
singulares del tramo, tanto en modo "detallar accesorios" como en modo "% de la friccion":

    h_equipo = K * v^2 / (2 g),   v = Q / A   (con el diametro interior de ESE tramo)

* **Dos formas de ingresarlo.** (1) El factor K directamente. (2) La perdida de carga que da la ficha del fabricante a un
  caudal de referencia (m.c.a., bar o kPa; L/min, L/s o m3/h): la app calcula K = 2 g dH A^2 / Q_ref^2. Es la forma habitual,
  porque un equipo casi nunca trae un K publicado.
* **Por que el K sale tan grande.** Un ablandador de 2 m a 82 L/min en una tuberia de 96,8 mm da K = 1137, porque la
  velocidad en la tuberia es solo 0,18 m/s. No es un error: el K de un equipo no es comparable con el de un codo (K ~ 0,3 a 1).
* **Referencia del K.** Debe estar referido a la velocidad del tramo donde se instala. Si el fabricante lo refirio a otro
  diametro D', se convierte K = K' (D/D')^4.
* **Limite.** Se supone perdida proporcional a Q^2. Es una aproximacion valida cerca del caudal de la ficha; un lecho de
  resina no es puramente cuadratico, asi que lejos de ese caudal la perdida real difiere. La perdida inicial es 0: no se asume
  ninguna hasta que el usuario la ingresa.
* `minor_head_loss_m` incluye los equipos (los balances y totales existentes siguen siendo correctos); `equipment_head_loss_m`
  informa la parte que corresponde a los equipos. El PDF lista cada equipo con su K y desglosa esa parte.
* Verificacion: el caso OT-120 con ablandador de 2 m + otras perdidas de 2 m reproduce exactamente los 31,887 m documentados
  (`tests/test_equipment_loss.py`).

## Bomba requerida (modo "Calcular sin bomba")

Cuando esta activo "Calcular sin bomba", el paso 4 muestra ademas la especificacion que debe cumplir cualquier bomba candidata:
curva del sistema, punto de diseno, partida y corte del presostato, altura maxima a caudal cero, limite de velocidad y una
curva de bomba REFERENCIAL, mas una tabla de requisitos. Modulos: `core/hydraulics/required_pump.py` (calculo, probado con un
oraculo hecho a mano) y `ui/bomba_requerida.py` (vista). Basado en el modulo `bomba_requerida.py` del usuario (metodo de su Rev. 0).

Calculo (Q en L/s, H en m): partida = H_sistema(Q_diseno); corte Hb = partida + diferencial; cierre minimo = Hb + 2 m;
curva referencial H = H0 - k Q^2 con H0 = min(Hb + 6 m, maximo admisible) y k = (H0 - Hd) / Qd^2; caudal en el corte
Qb = sqrt((H0 - Hb) / k); caudal maximo por velocidad = v_max * A(DI con incrustacion); potencia al eje = rho g Q H / eta.
Sin presostato (diferencial 0 = variador): H0 = 1,3 Hd y no hay corte.

* **Los numeros 2 m, 6 m y 1,3 son supuestos del metodo del usuario** (constantes `CUT_MARGIN_M`, `REF_CLOSURE_EXTRA_M`, `VSD_REF_FACTOR`),
  no leyes fisicas, y no fueron validados aqui. La curva azul NO es un modelo comercial.
* Cambios al integrar el modulo original: (1) el sistema se evalua exacto, no con la funcion interpolada de la app, que repite
  el ultimo valor fuera de su rango muestreado (2,1 x Q de diseno) y dejaba el grafico plano; (2) el caudal sale del paso 3 en vez de
  pedirse dos veces; (3) se usa la densidad del fluido (el original fijaba 1000 kg/m3 y g = 9,81); (4) si la altura maxima a caudal
  cero no supera la de diseno se informa, en vez de calcular una curva con k <= 0; (5) estilo y modo oscuro como el resto de la app.
* Limite: cubre partida y corte, pero no el volumen del estanque hidroneumatico ni las partidas por hora.

## Libreria de calculos guardados (Supabase)

Modulo `core/hydraulics/pumping_library.py`. Persiste casos (el mismo
JSON que ya genera "Descargar caso") en una tabla `pumping_cases` de un
proyecto Supabase dedicado a BESB Piping — separado del proyecto
Supabase de otra app del mismo usuario (finanzas personales), que ya
tenia su propio esquema con autenticacion real.

**Decision de diseno explicita (no es una limitacion encontrada despues,
se eligio asi con el usuario):** la app no tiene login. La "privacidad"
de la libreria es por posesion de un link (`?owner=<uuid>` en la URL),
igual que compartir un documento "cualquiera con el enlace" — no es una
cuenta protegida. Row Level Security esta activo en la tabla, pero su
politica permite cualquier operacion a la key anonima (`using (true)`,
`with check (true)`): RLS no puede verificar de quien es un owner_key
sin autenticacion real, asi que no hay una regla de base de datos que
impida a alguien con la key anonima leer todos los casos si conociera
o adivinara un owner_key ajeno. La proteccion real es que el UUID es
impredecible (122 bits de entropia), no una regla de acceso. Esto se
declara en la UI, no se presenta como seguridad real.

**Limitacion deliberada:** la libreria guarda y permite volver a
descargar el JSON de un caso, pero NO reconstruye automaticamente los
widgets del formulario (tramos, catalogo/SDR por tramo, accesorios,
escenarios VDF, golpe de ariete por material) a partir de un caso
guardado. El formulario tiene demasiadas claves de estado dependientes
entre si (ej. `pump_hdpe_de_{tramo}_{sdr}`, `pump_fit_{tramo}_{pieza}`)
para reconstruirlas con seguridad sin arriesgar una restauracion
silenciosamente incorrecta — mejor no reconstruir el formulario que
reconstruirlo mal. Retomar un caso antiguo significa descargar su JSON
y volver a ingresar esos valores a mano.

**Configuracion:** `SUPABASE_URL` / `SUPABASE_ANON_KEY` en
`st.secrets` (ver README). Sin esas credenciales, la seccion de
libreria se deshabilita con un aviso — el resto de la calculadora
sigue funcionando igual.
