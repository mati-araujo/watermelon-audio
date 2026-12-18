# CI local-first — análisis y restricciones de diseño

**Fecha:** 2026-07-29 · **`master`** = `374ea14` · **Estado:** análisis cerrado, diseño **sin
empezar**.

Este documento existe para que la sesión que implemente el esquema local-first arranque con
números medidos en vez de intuiciones. **Todo lo que dice está medido en este repo, en este
mes**; donde hay estimación, lo dice.

---

## 1. El costo actual, medido

Distribución de duración por job, sobre **las últimas 18 corridas** de `ci.yml` (n por job
entre 6 y 16, sólo jobs en verde):

| job | runner | n | mín | **mediana** | máx |
|---|---|---:|---:|---:|---:|
| `ios` | macOS | 14 | 735 s | **1048 s** | 1315 s |
| `build` | ubuntu | 14 | 276 s | **368 s** | 395 s |
| `cpp-tests-tsan` | ubuntu | 13 | 259 s | **295 s** | 315 s |
| `cpp-tests-asan` | ubuntu | 14 | 170 s | **238 s** | 254 s |
| `cpp-tests-macos` | macOS | 6 | 137 s | **165 s** | 194 s |
| `cpp-tests` | ubuntu | 14 | 113 s | **162 s** | 172 s |
| `changes` | ubuntu | 16 | 3 s | **6 s** | 7 s |

- **Camino crítico por PR ≈ el job `ios` ≈ 17,5 min** (mediana), con un rango de casi 10
  minutos entre la mejor y la peor corrida.
- **Minutos-runner por PR ≈ 38 min**, de los cuales **~20 min son de macOS**.

> [!CAUTION]
> **El rango del job `ios` (735–1315 s) es el dato más importante de esta tabla, y no es
> ruido de medición: es ruido real.** El mismo workflow, sobre el mismo commit, midió 759 s y
> 1143 s. Cualquier optimización que prometa menos de ~400 s de mejora **no se puede
> distinguir de cero con una sola corrida**. Ver §5.

## 2. Qué es reproducible localmente y qué no

El hardware local es un **Apple M2 Pro, 10 núcleos (6P + 4E), 16 GB**, con Xcode 26.6 y
simulador. El runner de macOS de GitHub tiene **3 núcleos**.

| job | ¿local? | por qué |
|---|---|---|
| `ios` | **Sí, entero** | todos sus pasos son Xcode + Gradle + simulador, que la máquina tiene |
| `cpp-tests-macos` | **Sí** | mismo Apple clang, misma libc++ |
| `build` | **Sí** | mismo SDK/NDK de Android, mismas 4 ABIs |
| `cpp-tests` | **No** | usa **g++/libstdc++**; local es Apple clang. Distintos diagnósticos |
| `cpp-tests-asan` | **No fielmente** | `detect_leaks=1` **no existe en macOS** y rompe el discovery de gtest (ya documentado en `CLAUDE.md`) |
| `cpp-tests-tsan` | **NO, y está probado** | ver el recuadro |

> [!CAUTION]
> **El TSan local es demostrablemente más débil que el del CI, y hay dos mediciones
> independientes.**
>
> 1. Sesión del 2026-07-28: una carrera real sobrevivió **15 corridas locales** y fue roja a
>    la primera en el CI.
> 2. Sesión del 2026-07-29: la carrera de `RoundTripMeasurer::poll()` —que el TSan del CI
>    encontró— dio **0 detecciones en 60 corridas locales** del test que la dispara.
>
> **El TSan de Linux/libstdc++ es la única autoridad para carreras.** Ninguna atestación
> local puede sustituirlo, y esto no es una cuestión de configuración: es el sanitizer.

**El reparto que sale de ahí, y es el que ordena todo el diseño:**

```
locally reproducible:   ios (1048s) + cpp-tests-macos (165s) + build (368s)  =  1581s   (69%)
Linux-only:             cpp-tests (162s) + asan (238s) + tsan (295s)         =   695s   (30%)
```

> **Lo caro es lo que la máquina local hace mejor. Lo irreemplazable es barato y corre en
> paralelo.** Los tres jobs de ubuntu suman 695 s de minutos-runner y corren en paralelo entre
> sí (máx. 295 s de reloj).

> 🔴 **CORRECCIÓN, 2026-08-18 — la mitad de este argumento caducó, y hay que leerlo sabiendo
> cuál.** Este párrafo decía además que los tres de ubuntu *"nunca están en el camino
> crítico"*. Eso era cierto **mientras `ios` costaba 1048 s**. Con `ios` atestándose en 9 s,
> los tres de ubuntu **SON** el camino crítico entero de un PR atestado — medido el 18/08:
> `cpp-tests-tsan` **634 s**, `cpp-tests-asan` 370 s, `cpp-tests` 227 s. O sea que el propio
> éxito del camino rápido invirtió esta premisa. Es el mismo patrón que el `concurrency` de
> §7.12: al vaciar una capa, hay que re-auditar con el criterio nuevo lo que quedó
> sosteniendo la garantía.
>
> **La conclusión de §7.1 —los tres de ubuntu no se atestan— NO cambia, pero ahora se apoya
> en una sola pata: la de arriba.** El TSan de Linux/libstdc++ es irreemplazable *porque es
> otro sanitizer*, no porque sea barato. Atestarlos sería cambiar un chequeo fuerte por uno
> más débil y registrarlo como prueba. La única forma en que tendría sentido es que la corrida local fuera la
> **misma toolchain** (los sanitizers en un contenedor con la imagen del CI), no los mismos
> tests — y en un Mac ARM eso obliga a emular x86 o a cambiar de arquitectura respecto del
> runner, con lo que la equivalencia se rompe de nuevo.
>
> **La palanca correcta era abaratar el chequeo, no saltearlo:** ver §7.13.

## 3. Dónde estuvieron los defectos que el CI encontró

Esto es lo que hay que preservar, y conviene mirarlo antes de mover nada:

| defecto | lo encontró | ¿lo habría visto un gate local? |
|---|---|---|
| UAF en el retiro de SoundFonts (07-28) | **TSan del CI** | **No** — ASan local no ve carreras, TSan local tampoco lo vio |
| Carrera en `RoundTripMeasurer::poll()` (07-29) | **TSan del CI** | **No** — 0/60 local |
| Carrera del condvar en el fake (07-27) | **TSan del CI** | **No** |
| Overflow con signo en `LooperExporter` (07-27) | **UBSan del CI** | Probablemente sí (UBSan sí corre en macOS) |
| `run-cpp-tests.sh` roto en bash 3.2 (WA-0.3, primera corrida) | job de macOS | **Sí** — es un bug *de macOS*, la máquina local es macOS |

**Tres de las cinco capturas registradas vienen del TSan de Linux.** Ese job no se toca.

## 4. La forma del esquema, y su propiedad no negociable

La idea es: correr el gate localmente sobre el árbol final, dejar una **prueba verificable**
de qué se corrió sobre qué contenido, y que el CI **verifique la prueba** en vez de repetir el
trabajo.

**La propiedad que hace que esto sea seguro y no un bypass:**

> La atestación es un **camino rápido, no una excepción**. Si el digest no coincide, si falta,
> si las versiones de herramientas no matchean, o ante cualquier duda → **el gate corre
> igual**. Nunca se saltea por ambigüedad.

Es el mismo criterio que ya tiene el job `changes` (*"ante cualquier duda sobre el rango se
corre TODO; el default seguro es gastar de más, nunca saltear un gate"*), y por la misma razón.

**Restricciones que ya sabemos, y que costaron caro aprender:**

1. **El job que verifica tiene que REPORTAR siempre.** La protección de rama tiene 7 checks
   requeridos. Un job que no reporta deja el check `pending` para siempre y **bloquea el merge
   sin remedio** — es exactamente lo que pasó con `paths-ignore` y por lo que existe el job
   `changes`. El verificador debe ser el check requerido, y terminar en verde tanto si validó
   la atestación como si corrió el gate entero.
2. **Agregar un check requerido para un job que `master` todavía no tiene bloquea a todos los
   PRs abiertos, y el rebase NO lo destraba.** Medido el 2026-07-29. Primero mergear el PR que
   agrega el job, después tocar la protección.
3. **El digest tiene que cubrir las versiones de herramientas, no sólo los archivos.** Un
   verde con Xcode 26.6 no dice nada sobre Xcode 27. Mínimo a fijar: Xcode/clang, NDK, CMake,
   Kotlin/AGP, y la runtime del simulador.
4. **La atestación tiene que excluirse de su propio digest.**
5. **`UP-TO-DATE` deja de ser una trampa y pasa a ser el mecanismo.** Hoy la advertencia es
   *"las tasks de Gradle dan verde UP-TO-DATE sin correr nada"*. Con un digest de contenido eso
   se invierte: si los inputs no cambiaron, el resultado anterior **es** válido. Lo que hay que
   garantizar es que el digest cubra de verdad todo lo que puede cambiar el resultado.

**Lo que se está cambiando, dicho sin maquillaje:** para la superficie macOS/Android, el CI
deja de ser una verificación independiente y pasa a ser un **registrador de la verificación
local**. El modelo de confianza es "confío en mi máquina". Para un repo de un solo
desarrollador es razonable, pero hay que escribirlo, no dejarlo implícito. Los tres jobs de
Linux siguen siendo independientes de verdad.

## 5. El método, que es la mitad del trabajo

> [!CAUTION]
> **En la sesión del 2026-07-29 fallé tres predicciones seguidas de mejora del CI**, todas
> apoyadas en una medición por paso que era correcta (11 corridas, dos series que no se
> solapan). El efecto por paso era real y **no predecía nada del total**, por dos razones que
> no había verificado: el costo se mudaba al paso siguiente en vez de desaparecer, y el piso
> de ruido del job era gigante.
>
> **Antes de prometer cualquier mejora de un total agregado: medir cuánto varía ese total sin
> tocar nada.** Dos o tres corridas del mismo commit. Si la mejora esperada no supera el rango
> observado, no es una mejora: es una hipótesis.

Corolario que sí funcionó: el único cambio de CI que sobrevivió esa sesión (`cpp-tests-macos`)
se justificó por **latencia de feedback** —un número que se mide solo, 137–194 s contra
328–371 s— y no por camino crítico.

## 6. Lo que el simulador cuesta, porque condiciona el gate local

Tener un simulador de iOS **vivo** en un runner de 3 núcleos le cuesta ~200 s al resto del
job. **No es el arranque: es tenerlo corriendo.** Sus daemons siguen comiendo CPU varios
minutos después de que `simctl bootstatus` ya devolvió.

Se probaron cuatro ubicaciones del boot y las cuatro pagaron el peaje; sólo cambiaba qué paso
lo pagaba:

| vecino del boot | ese paso | job `ios` |
|---|---|---|
| suite C++ | 112 → 328 s | 759 s |
| XCFramework | 105 → 359 s | 750 s |
| en serie al final | harness 127 → 325 s | 1030 s |
| `build-ios.sh` | 36 → 274 s | 735 s / 1087 s |

La medición que rompe la teoría del "arranque": `build-ios.sh` costó 274 s **con el boot ya
terminado y esperado antes de arrancar**.

**Por qué importa para local-first:** en la máquina local hay 10 núcleos en vez de 3, así que
el mismo simulador cuesta proporcionalmente mucho menos. Es una de las razones por las que el
gate local es más rápido que el job que reemplaza, y no sólo por el hardware bruto.

## 7. El diseño, y por qué cada pieza es así

Las seis preguntas abiertas de la sesión de análisis se cerraron el 2026-07-29. Esto es el
resultado, con lo que se descartó y por qué — que es la parte que no se puede reconstruir
leyendo el código.

### 7.1 El reparto: qué se atesta y qué no

`build`, `ios`, `cpp-tests-macos` y `windows-cross` se atestan (`CELDAS_LOCALES`, `gate-attestation.py:31`). Los tres de ubuntu **nunca**, por §2 y §3.

Y la atestación vale **sólo en `pull_request`**. En `push: master` la atestación no cuenta y el CI corre
lo afectado, cada celda contra su base (§7.5). Eso resuelve de un plumazo la pregunta 5 —el disparador del camino "release"— porque
todo commit tageable **es** un commit de master, así que ya está verificado de forma
independiente y con el mismo toolchain que después construye el artefacto.

> **Lo que se descartó:** anclar la corrida completa al PR de release-please
> (`head_ref == 'release-please--branches--master'`). Ahorraba más —~68 de 76 minutos-runner
> por PR en vez de ~38— pero apoyaba la única corrida completa del ciclo en el eslabón más
> débil que tiene el repo: **2 de las últimas 5 corridas de esa rama terminaron en
> `action_required`**, esperando una aprobación manual que nadie dio, y el 2026-07-29 el PR
> #92 llegó a tener cero checks reportados sobre su head. Un release gateado por un workflow
> que no reporta el 40% de las veces no es un gate.

> **Hallazgo colateral, CERRADO el 2026-07-29 (PR posterior a #94).** Hasta ahí el publish
> **no esperaba al CI**: `release-please.yml` y `ci.yml` corrían sobre el mismo push en
> paralelo, y un CI rojo —o un flake de red— no impedía publicar. Ahora el job `publish`
> tiene como primer paso `scripts/wait-for-ci.sh "${{ github.sha }}"`, que bloquea hasta que
> la corrida `push` de CI para ese commit termine en `success` y es **fail-closed**: si no
> cierra verde a tiempo (o falla, o se cancela, o no aparece), el paso falla y el artefacto
> no se publica. Eso convierte "el CI paga su costo entero antes de un release" de
> coincidencia temporal en garantía. Requirió `actions: read` en los permisos del workflow
> (un bloque `permissions:` explícito pone en `none` todo scope no listado). El camino manual
> `publish.yml` NO espera a propósito: es el override humano de emergencia.

### 7.2 Dónde vive la prueba: `.github/local-gate.json`, commiteado

Un archivo en el árbol, dentro del push. **Lo que decide la pregunta 2 no es el squash-merge**
—que deja de importar apenas master no honra atestaciones— sino esto:

> Toda prueba que viva **fuera del contenido pusheado** corre carrera con su propio CI. Un
> comentario de PR, un commit status o un check-run se postean sobre un SHA que ya tiene que
> existir en el remoto: o sea *después* del push, cuando la corrida de CI ya arrancó. El
> verificador tendría que esperar a que aparezca algo que quizás no aparece, que es
> exactamente el modo de falla de §4.1.

Contra un trailer de commit: transportar versiones de toolchain más resultado por gate lo
vuelve ilegible, y un rebase distraído lo pierde (fail-closed, pero silencioso).

El archivo se **excluye de su propio digest** (§4.4). `gate.sh` lo escribe y hace
`git commit --amend`: el amend agrega sólo el archivo excluido, así que el digest recién
calculado sigue siendo correcto.

### 7.3 El conjunto de inputs: no se enumera

La pregunta 3 decía "hay que enumerarlo, no aproximarlo". **Se resolvió no necesitando la
enumeración.** Un digest sha256 **por celda local** (`build`, `ios`, `cpp-tests-macos`, `windows-cross`) sobre los
archivos trackeados que el filtro `scripts/affected-gates.py` asigna a esa celda, más las rutas `SIEMPRE`
(`affected-gates.py` y `gate-attestation.py`), que entran en las cuatro (`gate-attestation.py:40,215`). La prosa no
mueve ninguno. Antes de REQ-074 era un solo digest sobre los 685 archivos no-prosa.

El replanteo que lo habilita: **el digest no es una clave de caché, es una prueba de
frescura.** No sirve para reusar resultados entre árboles distintos; sirve para probar "esto
que corrí es exactamente lo que estás por compilar vos". Con eso, sub-cubrir —el único error
que produce falso verde— se vuelve imposible por construcción: no hay lista que mantener ni
archivo que olvidar. Sobre-cubrir cuesta re-correr un gate que ibas a correr igual.

Los hashes salen del **índice de git** (`git ls-files -s`), no de leer el disco: es exactamente
el contenido que el CI va a checkoutear, y no depende de que el runner tenga `sha256sum` o
`shasum`. Implementación única en `scripts/gate-attestation.py` (el digest por celda es de REQ-074 S2, commit `1afbca29`; S5,
`6d74700f`, sacó el global y `gate-digest.py`), usada por el emisor y por el
verificador — si hubiera dos, el día que diverjan el CI acepta una atestación que no
corresponde y nadie se entera.

**Propiedad que sale gratis:** como `gate-attestation.py` y `affected-gates.py` están en `SIEMPRE`, tocar
cualquiera de los dos —el algoritmo del digest o el reparto de archivos por celda— cambia las cuatro huellas e
invalida toda atestación vieja. La cabecera `wma-gate-digest 2` y el `schema` del JSON versionan el formato.

### 7.4 Los pins de toolchain

`.github/toolchain-pins.json`, match exacto. Sólo cubre **lo que aporta la máquina**: Xcode,
clang, SDK de iOS, runtime del simulador, cmake, ninja y la JVM lanzadora. Kotlin, AGP, Gradle,
la JVM del daemon y el NDK ya viajan en el árbol, así que **ya los cubre el digest**.

Los pins **nunca restringen al CI**: sin atestación válida, el CI corre con el toolchain que
tenga, como siempre. Bumpear el archivo cambia el digest y fuerza una corrida completa, que es
el comportamiento correcto ante un cambio de toolchain.

### 7.5 El verificador vive en `changes`

Hasta REQ-074 S5 el verificador (`verify-attestation.sh`) era un paso adentro de `ios`, `build` y `cpp-tests-macos`: el
job tomaba su runner (en macOS, hasta 10 min de espera, o cancelado por GitHub) sólo para saltear sus pasos. Hoy lo corre
el job `changes`, de ubuntu: el paso `atestadas` (`ci.yml`, id `atestadas`) llama a
`python3 -I scripts/gate-attestation.py verificar <celda>` para `build`, `cpp-tests-macos` e `ios`, y publica
`atestada-<celda>` en `true` sólo si ese comando salió 0. Decide por el rc: sin trap de EXIT y sin `valid=true`. Sólo
consulta en un `pull_request` de este repo (el id de la cabeza igual al del repo) con el filtro `decidido`; si no, las tres
son `false`. El `if:` de `build` y de `cpp-tests-macos` lee el suyo y, si es `true`, el job queda **`skipped`** sin pedir
runner; `ios` no corre en el runner de un PR con el filtro decidido (`ios-en-runner`). `skipped` lo acepta la protección de rama, así que la trampa de §4.2 no aplica.

> **Por qué es seguro:** el paso lleva `continue-on-error` y un techo de 1 min, así que no puede poner rojo a `changes`, y
> un output ausente (paso caído, vencido o que no llegó) es «el job corre». Lo que `verificar` imprime es del PR: va a un
> archivo y al log sólo llega saneado. Cualquier cosa inesperada hace que el gate CORRA, y si el código está mal el gate lo
> pone rojo. Si falla el JOB `changes` (no el paso), sus salidas quedan vacías y los jobs CORREN: cada `if:` sólo saltea con un
> `false` explícito (`ci.yml:89-90`, `:133-134`). `gate-final` además bloquea un `changes` que no terminó en `success`
> (`gate-final.py:393-394`). Que el job ya atestado figure
> `skipped` y no `success` lo explica `gate-final` (`atestada-<celda>` más la atestación por celda vigente): un `success`
> siempre corrió de verdad.

**`gate-final` decide y bloquea** (`gate-final.py`, `resumen`: «Este veredicto bloquea»; rc 1 si alguna celda exigible falta o
falló). Los checks de un PR son `lints`, `windows-cross` y `gate-final` (esa lista es de la protección de rama, un ajuste del
repo que el árbol no muestra). En un push la atestación no cuenta (`_nota_atestacion`): `success` significa que corrió, y
la celda no afectada se mide contra su propia base, el último ancestro first-parent cuyo run `push` la tiene en `success`
(`gate-final.py salidas-push`). Una celda sin base se marca afectada y corre, y con la API ilegible corren las ocho
(`combinar_push`, `calcular_push`). Una celda en `cancelled` bloquea (`cancelada`, esté afectada o no); un resultado que
`gate-final` no reconoce, como `abandoned`, cae en la última rama de la cadena de `elif` de `evaluar` («no se sabe») y
también bloquea (`CONOCIDOS` no se lee en ningún lado).

### Riesgos conocidos del flujo de release

- **I9: un PR de release entra sin haber corrido sobre la punta real.** Sin `strict: true` (§7.6), si master avanzó después
  de que el PR de release corrió su CI, el merge commit contiene código que ese run no vio. Lo acota el run `push` sobre ese
  commit: `wait-for-ci.sh` espera sus jobs y `probada` exige las ocho celdas sobre S antes de tagear. No hay un check de PR
  que lo impida.
- **M3: release-please reescribe su rama.** Si se vuelve a disparar y la rama del PR se rehace (force-push), se lleva el
  commit de la atestación. Procedimiento: repetir el paso 3 de `docs/release.md` (re-atestar la rama nueva con `gate.sh`). Mergear sin
  re-atestar no sirve con `gate-final` requerido: el PR de release tiene `release=true`, no admite pendientes, e `ios`
  no corre en el runner de un PR, así que queda «falta» y bloquea.

### 7.6 `strict: true` se apagó

Con un digest de contenido, cada movimiento de master mataba la atestación: el "Update branch"
cambia el árbol. Mirando el ritmo real de merges de este repo —varios PRs por hora— el camino
rápido habría servido sólo cuando master está quieto.

Lo que `strict` protegía —el conflicto semántico entre dos PRs— lo caza igual el `push: master`,
que corre lo afectado contra la base de cada celda (§7.5). Queda un reparto limpio: **PR = rápido con prueba
local, master = verificación independiente de lo que cambió**.

### 7.7 El modelo de confianza, sin maquillaje

Sin criptografía. La amenaza real no es un atacante: es que el archivo lo escriba algo que no
corrió el gate —vos apurado, o una sesión de agente "resolviendo" un CI rojo regenerando el
JSON—. **Contra eso un HMAC no sirve**: `gate.sh` necesita la clave en el entorno para firmar,
así que cualquier cosa que pueda correr `gate.sh` puede firmar sin correrlo.

Lo que sí hace el trabajo: (1) el digest caza el accidente, que es el 99% de los casos reales;
(2) la regla escrita en `CLAUDE.md` —el archivo lo escribe sólo `gate.sh`, a mano es fraude—
que es lo que leen los agentes; (3) `push: master` lo destapa un merge después.

### 7.13 `ctest -j`: abaratar el chequeo en vez de saltearlo (18/08)

Cuando el camino rápido dejó a los tres jobs de ubuntu como camino crítico entero (ver la
corrección de §2), la pregunta obvia fue atestarlos. La respuesta es no —§2 explica por
qué— y la salida fue atacar el costo: **`ctest` corría en serie en todos lados**, y bajo
TSan eso era el 85 % del job (539 s de ctest contra 95 s de build).

Medido en esta máquina (10 núcleos), los 883 tests, con `--timeout 180`:

| corrida | serie | `-j` | factor |
|---|---|---|---|
| suite normal | 149,7 s | **20,4 s** | 7,4× |
| ASan + UBSan | 599,0 s | **55,0 s** | 10,9× |
| TSan | 1344,4 s | **191,8 s** | 7,0× |

`user` time casi idéntico entre las dos (107,5 s contra 116,0 s): paralelismo, no caché.
883/883 en las tres, y cuatro corridas seguidas de la suite normal sin un solo flake.

**Los tests son aislables por construcción**, y eso se auditó antes de tocar nada: cada test
que escribe usa un nombre de archivo propio. Los dos nombres que se repiten
(`/tmp/nope.wav` ×5, `x.wav` ×2) están en aserciones de camino negativo que nunca escriben.

#### Lo que el cambio destapó, y que ahora es el techo

**Un solo test es el 86 % del tiempo paralelo de TSan.**
`NyquistLimits.NoNewDivergenceAppearsBelowFortyKilohertz`:

| | tiempo | % del techo local de 180 s |
|---|---|---|
| CI, en serie | 57,7 s | 32 % |
| local, solo | 104,9 s | 58 % |
| local, con `-j8` | **164,7 s** | **92 %** |

Dos consecuencias que conviene tener escritas:

1. **El paralelismo ya no es la palanca de TSan: ese test lo es.** Por Amdahl, ningún `-j`
   puede bajar el total por debajo de él. Lo que sigue es abaratar el barrido — y si la
   propiedad es monótona en sus ejes, los vértices acotan y el barrido uniforme es relleno.
2. **El riesgo del techo es LOCAL, no del CI.** El CI **no pasa `--timeout`** (default de
   ctest: 1500 s); los 180 s son una convención de `CLAUDE.md` para la corrida local. Con
   `-j8` ese test queda al 92 % de ese número, así que si aparece un timeout local la salida
   es **bajar `CTEST_JOBS`**, nunca subir el techo: el presupuesto que importa es el de los
   sanitizers.

> Los tiempos de §7.13 son de la suite de 883 tests a `-O0`. Hoy todo compila a `-O1`
> salvo TSan (D6), Windows (D29) y macOS (D23) (§7.14); no los uses como presupuesto.

### 7.14 Suite a -O1 y detector por traza (MINI-057)

Con los tres jobs de ubuntu como camino crítico entero (§2), el más lento —`cpp-tests`— llegó a
1621 s contra un `timeout-minutes: 30`. Dos costos daban cuenta de la mayor parte y ninguno
protegía nada:

1. `check-time-dependence.sh` re-corría todas las pruebas **en serie** (≈ 1000 s), aunque sólo las
   que llaman a `wma_test::sleepFixed` pueden cambiar de veredicto.
2. La suite de host compilaba a **`-O0`**, y los tests que miden DSP pagan entre 4 y 12 veces lo
   que cuestan optimizados.

Qué cambió: el detector lee una **traza** que deja `sleepFixed` y re-corre en paralelo sólo esos
tests (en `push: master` corre la suite entera, y también sin traza válida); la suite compila a
`-O1 -g` con asserts vivos. Mismos tests, mismos sanitizers, mismo detector; no se sacó un chequeo.
Cómo funciona: `docs/dev/lints.md`; su invariante, también en `scripts/CLAUDE.md`. Las excepciones al `-O1` (TSan, D6; Windows, D29, y macOS, D23, quedan a `-O0`, idénticos a master: Windows porque su suite no se puede verificar desde la PC de desarrollo, macOS por `SongMix`) y por
qué: `docs/dev/motor-cpp.md`.

**Medición base** (run 42848245291, PR `stage/REQ-055.3-espiga-mac`, a `-O0`):

| job | total | build | ctest | otro |
|---|---|---|---|---|
| `cpp-tests` | 1621 s | 220 s | 379 s | detector ≈ **1000 s** |
| `cpp-tests-tsan` | 1368 s | 200 s | 1151 s | |
| `cpp-tests-asan` | 1159 s | 315 s | 826 s | |

**Primera medición a `-O1`** (run 42928259678, rama descartable, `-Wno-error` sólo ahí, detector
todavía en serie, TSan todavía a `-O1`):

| job | total | build | ctest | detector (serie) | ctest |
|---|---|---|---|---|---|
| `cpp-tests` | 738 s | ≈226 s | 129 s | 357 s | verde |
| `cpp-tests-asan` | 769 s | ≈458 s | 303 s | — | verde |
| `cpp-tests-tsan` | 692 s | ≈237 s | 447 s | — | verde |
| `cpp-tests-macos` | 402 s | ≈214 s | 167 s | — | 1 rojo |

El rojo de macOS (costo pareado de la compuerta, 3,45x contra techo 1,5x) no cedió dejando esa TU
a `-O0` (la compuerta pasó, pero falló el otro techo: unidades ~5,1x contra 3,0, run 42950016735, macOS; el test necesita un nivel uniforme en todo el grafo): la suite de macOS (Apple clang) quedó a `-O0` (D15; aislar el test en `core_cost_tests`, D20, sacó ese motivo, pero macOS sigue a `-O0` por otro, D23: ver la tabla final). La fila de TSan ya no describe el estado final: TSan quedó a `-O0` (D6), así que su
tiempo vuelve a subir. Tampoco alcanzó en ubuntu: con GCC 15.2 a `-O1` la compuerta dio 3,66x contra 1,5x en un intento (run 42971401043), así que el test pasó a su propio ejecutable, `core_cost_tests`, todo a `-O0` en todas las plataformas, y `core_tests` sigue a `-O1` (D20). Un `-O0` por archivo dentro de `core_tests` (D17) no alcanzó: reverb y chorus son `inline`, otras TUs a `-O1` emiten su copia COMDAT y el link se queda con la primera (unidades/tsf 0,32x–0,39x contra ~1,08x en master). El build sale unas 2,7 veces más caro (38 s → 103 s en `analysis_tests` +
`effects_tests`, 12 núcleos) y el ctest baja a la mitad o menos; los timeouts no se tocaron.

**Medición final, emparejada** (D31: 5 pares lanzados a la vez; MINI = run 43206186559 sobre
926af5a, base = run 43023912835 sobre d581137; segundos, MINI/base por par). Un job «sube» si el
MINI tarda más en ≥ 4 de 5 pares: ninguno sube.
<!-- MINI-057: 5 pares emparejados, D31 -->
| job | pares MINI/base (s) | MINI > base | mediana MINI / base |
|---|---|---|---|
| `cpp-tests` | 327/1618, 459/1007, 313/1331, 434/1643, 482/1353 | 0/5 | 434 / 1353 |
| `cpp-tests-asan` | 679/644, 929/1114, 620/663, 988/1244, 940/1148 | 1/5 | 929 / 1114 |
| `cpp-tests-tsan` | 1474/1738, 1568/1200, 1569/1274, 1564/1576, 1593/1578 | 3/5 | 1568 / 1576 |
| `cpp-tests-macos` (medido a `-O1`, antes de volver a `-O0` por D23) | 403/554, 333/494, 405/560, 415/503, 462/581 | 0/5 | 405 / 554 |

En macOS la base del par 2 salió roja (`SongApi.AC_055_13`, previo) y el MINI del par 5 también:
`SongMix.ABurstOfMixSettersAgainstTheCallbackAllocatesNothingAndStaysInsideThePeriod` dio 10 902 875 ns contra
un periodo de 5 333 333 ns a `-O1`. Por eso macOS vuelve a `-O0` (D23) y esa fila es de `-O1`, no del estado final.
El detector de reloj en `cpp-tests` pasó de 628–996 s a 2 s.

> Lo que NO se mueve: `OfflineAnalysis.*` y `SignOutsideRange.*` (~30 s) avanzan en lock-step
> contra el `AnalysisThread` real y están atados al reloj, no a la CPU; `-O1` no los toca.

### 7.8 El gate local: qué corre y qué no

`gate.sh` corre exactamente lo que el CI va a saltear, más los dos guardrails que cuestan
segundos, en orden fail-fast. Los sanitizers quedan **opt-in** (`--with-sanitizers`): el TSan
local es **más débil** que el del CI, que es la razón que manda.

> ⚠️ **Los otros dos motivos de esta línea envejecieron (18/08).** "Nunca están en el camino
> crítico" ya no es cierto — ver la corrección de §2. Y "865 s contra 295 s" quedó viejo por
> los dos lados: con `ctest -j` (§7.13) el TSan local mide **191,8 s** y el del CI 634 s
> antes del cambio. Lo que no cambió, y es lo único que sostiene el opt-in, es que un
> sanitizer de libc++ no sustituye a uno de libstdc++.

Dos requisitos duros, los dos aprendidos midiendo:

1. **`bash scripts/build-ios.sh` va suelto y ANTES de cualquier task de Gradle.** Parece
   redundante y no lo es: los inputs declarados de `buildIosNativeLib` eran sólo el árbol de
   C++, así que un cambio en `build-ios.sh` sin cambios en C++ dejaba la task `UP-TO-DATE` con
   el `.a` viejo. Se agregó el script a los inputs declarados para que la garantía no dependa
   del orden de pasos de nadie.
2. **Higiene de simulador y timeouts sobre `simctl`.** El 2026-07-29, en esta máquina, tres
   operaciones de `simctl` se colgaron seguidas sobre un simulador ya booteado: `bootstatus`
   8 min, `terminate` 37 min, `install` 46 min. **Un runner del CI nunca lo sufre porque
   arranca limpio siempre; una máquina de desarrollo acumula estado entre sesiones.** Tras
   `simctl shutdown all` + matar el `CoreSimulatorService`, el boot entero tarda **15,8 s** —
   contra los ~3m30s del runner.

Los timeouts **no** se calibraron con medianas por paso, a propósito: un timeout es un detector
de cuelgues, no un presupuesto de performance, y calibrarlo sobre una sola medición invita
falsos rojos (§5). El riesgo está concentrado en `simctl` —ninja, gradle, xcodebuild y clang
terminan o fallan—, así que van 90 s ahí, un techo global de 45 min, y un **heartbeat cada
30 s**: lo que dolió no fue la duración, fue el silencio.

> **Y hay un timeout POR PASO además del de `simctl`, que no es redundante.** La primera
> corrida de `gate.sh` se colgó **29 minutos en `simctl launch`, con el timeout de 90 s puesto
> y sin ningún efecto**: el wrapper sólo alcanza las llamadas que hace `gate.sh`, y
> `build-harness.sh` hace sus propios `terminate`/`install`/`launch` por dentro. Envolver el
> *paso* entero es lo único que cubre un `simctl` metido en otro script. El paso que se pasa
> del techo dispara un reset de CoreSimulator y **un** reintento; si vuelve a colgarse, el gate
> es rojo y el CI corre entero.
>
> La lección general: **una guardia que no se probó contra el modo de falla real cubre lo que
> el autor imaginó, no lo que pasa.** El diseño decía "timeouts sobre simctl" y era correcto;
> la implementación cubría la mitad, y la mitad que faltaba era exactamente donde ya había
> fallado el día anterior.

### 7.9 Cómo se probó que no miente

**El experimento manual**, sobre el propio PR (los PRs del mismo repo corren `ci.yml` en la
versión de su rama, así que no hay problema de bootstrap): un positivo y cuatro negativos
—byte mutado, atestación borrada, digest corrompido, pin bumpeado—, y los cuatro tienen que
terminar con los tres jobs corriendo el gate entero.

**Y `scripts/test-attestation.sh`**, que es lo que sigue vivo después: arma 11 árboles mutados
en un clon descartable y afirma que el verificador los rechaza. Vive en el job `cpp-tests` de
ubuntu —el único que nunca se atesta— porque si viviera en un job atestable se saltearía justo
cuando el camino rápido está activo.

> **El test afirma el MOTIVO del rechazo, no sólo el rechazo**, y no es paranoia: la primera
> versión tenía tres casos que pasaban **por el motivo equivocado** —rechazaban por digest en
> vez de por la rama que querían probar— porque el propio harness dejaba archivos dentro del
> árbol verificado. Un test que verifica un fail-closed puede pasar por accidente con una
> facilidad incómoda.

### 7.10 Qué NO cambió, y una predicción que salió mal

Se midió si el gate local podía dar verde apoyado en trabajo viejo de Gradle (§4.5). **No hay
hueco.** Con un mutante que cambia el binario —un símbolo exportado nuevo— el `.a` cambia de
hash y la cascada se dispara entera: 7 de 12 tasks re-ejecutadas, `iosSimulatorArm64Test` pasa
de 2,4 s (`UP-TO-DATE`) a **58,6 s**, y el XCFramework se reconstruye trayendo el símbolo.

La predicción que salió mal fue mía: supuse que el peligro era que `scripts/build-ios.sh` no
estuviera entre los inputs declarados. **El mecanismo que da la garantía es otro** — que el
`.a` es determinista (`libtool -D`) y que `cinterop` declara su **contenido** como input
(`KmpNativeConventionPlugin.kt`, el fix que ya se había hecho una vez). Dos mutantes que no
alteran el código generado —un comentario, un `-D` sin usar— dejaron el `.a` byte a byte
idéntico y correctamente no invalidaron nada.

**Un comentario no es un mutante.** Si el mutante no cambia el binario, el experimento no
prueba nada sobre staleness: prueba que el pipeline es correcto respecto del contenido, que es
otra cosa.

### 7.11 Lo que encontró el soak: master sí se podía cancelar

El esquema aterrizó sin rodaje, así que se auditaron los PRs que corrieron con él ya en
`master`. **El camino rápido no falló:** los dos PRs que lo usaron (#96, #97) fueron legítimos
—digest recomputado de forma independiente, con `git ls-tree` en vez de `git ls-files`, sobre
los cuatro árboles: match exacto, 691 archivos—. El único delta entre el commit donde se creó
la atestación y el head pusheado fue `.github/local-gate.json`, que el digest excluye por
diseño. Y el candado del publish funcionó: `wait-for-ci.sh` esperó **18m24s** sobre `9763bda6`
antes de dejar publicar 1.14.0.

**Lo que falló fue la segunda línea.** El bloque `concurrency:` agrupaba por
`github.ref`, así que todos los commits de `master` compartían grupo y **cada merge cancelaba
el CI del merge anterior**. Medido sobre las 19 corridas `push: master` del régimen de PRs:
**4 canceladas (21%)**, y el job `ios` fue la víctima en **4 de 4**, por ser el más largo. En
`637eb4ed` murió en el paso 17 de 17 (`Build the UI harness, iOS half`), 34 s después de que
entrara el push de `80abfa06`.

**La config era vieja e inofensiva; local-first la volvió load-bearing.** Antes, la corrida del
PR ya había ejecutado `ios`/`build`/`cpp-tests-macos` de verdad y perder la de master costaba
sólo verificar el squash. Desde el camino rápido, el push a master es el **único** lugar del CI
donde esos tres se ejecutan.

> **No fue un falso verde**: la corrida figura `cancelled`, no `success`, y `wait-for-ci.sh` la
> habría rechazado. Lo que era falso es la **invariante escrita** —"en `push: master` el CI paga
> su costo entero siempre, sin excepción"— que aparece en `CLAUDE.md` y en el encabezado de
> `verify-attestation.sh` (que salió en REQ-074 S5). Era falsa el 21% de las veces y nada avisaba.

El arreglo es un grupo por SHA en `push` (ver el comentario del bloque en `ci.yml`).
`cancel-in-progress: false` **no** alcanzaba: deja sobrevivir al run en curso, pero GitHub
cancela el run *pending* cuando llega uno nuevo del mismo grupo — o sea que un commit
intermedio puede no correr nunca y el del release puede morir esperando.

**La verificación es de dos fases, y la primera tiene una trampa.** El chequeo obvio —dos
pushes rápidos al PR, ver que el primero se cancela— **no discrimina**: pasa igual si la
expresión colapsara a la constante `ci-`. El discriminador es al revés, dos runs que **no** se
tienen que cancelar: un `pull_request` y un `workflow_dispatch` sobre la misma rama, que bajo
la expresión correcta caen en grupos distintos y sobreviven los dos. La rama de `push` de la
expresión **no es alcanzable pre-merge** (`ci.yml` sólo dispara en `push` sobre `master`), así
que esa mitad se confirma recién con el primer par de merges solapados; su modo de falla es
que el arreglo sea inocuo, no que empeore nada.

**El guardián** vive en `scripts/test-attestation.sh` y cubre **deriva, no corrección
semántica**: detecta que alguien le saque el SHA al grupo, y nada más. Está escrito al lado del
assert para que un verde ahí no se lea como más de lo que es.

### 7.12 Lo que encontró el segundo soak: la precondición valía para un instante

Segunda auditoría, ventana `405474c..702dac1` — **12 PRs y dos releases**, el régimen entero
funcionando. **El camino rápido volvió a no fallar.** Los 7 PRs que lo usaron (#104, #106,
#108, #109, #111, #112, #113) fueron legítimos, verificados recomputando el digest con una
implementación distinta (`git ls-tree -r` sobre el commit de merge que el log dice que se
chequeó, contra el `git ls-files -s` del script): match con el digest que imprimió el CI **y**
con el atestado. Y la cadena cierra hasta `master`: la base del CI == el padre del squash en
los 7, y el digest del árbol mergeado == el del commit que quedó. **Lo verificado es lo que
aterrizó.** Los dos releases esperaron CI verde (833 s y 859 s) y ninguna corrida de `master`
se canceló — el arreglo de §7.11 aguantó las 15.

**El agujero estaba en el lado que el verificador no puede ver: el emisor.**

`gate.sh` chequeaba el árbol limpio **antes** de correr los gates y computaba el digest
**después**, sin nada en el medio. Entre las dos cosas hay entre 2 y 25 minutos. Cualquier cosa
que entrara al índice en esa ventana —vos que seguís trabajando, otra terminal, un agente
aplicando un fix— quedaba **atestada sin que ningún gate la hubiera visto**.

> **Y el CI la honra**, que es lo que lo hace peligroso: recomputa el digest sobre el árbol
> pusheado y **coincide**, porque el digest atestado y el real son los dos el contenido nuevo.
> El verificador no está roto; es estructuralmente incapaz de ver este modo de falla. Compara
> la prueba contra el árbol, y lo que no coincide es la prueba contra **lo que se ejecutó**.

Reproducido en tres comandos sobre un clon: precondición limpia → digest `8108d7b5…` (el real
de #113) → `git add` de un cambio en `AudioEngine.cpp` → digest `28090fb0…`. Se atesta el
segundo.

**No se disparó en esta ventana.** Los 7 fast-path cierran contra el árbol pusheado, así que no
hubo nada que revertir: era un agujero **latente**, y la distinción importa para no inventar una
regresión que no existió.

**El arreglo** re-chequea, justo antes de emitir la atestación, las dos cosas que la
precondición garantizaba: el digest (que es lo que el CI compara) y el árbol limpio (que es lo
que hace que los gates hayan corrido sobre el índice). Falla cualquiera → **gate verde, sin
atestación**, la misma forma que ya tenían los pins. Fail-closed sobre la prueba, nunca sobre el
gate.

Dos cosas que el arreglo tuvo que medir antes de existir, y no suponer:

1. **Ningún gate ensucia un archivo trackeado.** Una corrida completa deja el árbol con
   exactamente un archivo modificado, `.github/local-gate.json`, y lo escribe el propio
   `gate.sh` unas líneas después. Por eso el re-chequeo va **antes** de esa escritura. Si esto
   no se hubiera medido, el chequeo estricto habría fallado en todas las corridas y el arreglo
   habría sido inservible.
2. **Un cambio de prosa mueve el árbol y no el digest, y se rechaza igual.** Enumerar qué prosa
   puede o no influir en un gate es probar una ausencia; sale más caro que la corrida de CI que
   cuesta equivocarse.

> **La regla transferible, y es la misma que ya había mordido con `concurrency:`: una
> precondición al inicio no cubre una ventana de minutos.** La prueba y lo probado tienen que
> muestrearse en el mismo instante, o probás una cosa y firmás otra.

**El guardián**, otra vez en `scripts/test-attestation.sh` y con el mismo alcance literal:
detecta que alguien **borre** el re-chequeo, y nada más. Que la ventana esté cerrada sólo se ve
corriendo el gate con una mutación en el medio, que es como se verificó a mano.

---

## Apéndice — el gate local, cronometrado

Medido el 2026-07-29 en el M2 Pro, **pasada incremental** (árbol ya construido, que es el caso
real al preparar un PR). Los dos runs de sanitizer reconstruían desde cero porque
`run-cpp-tests.sh` hacía `rm -rf` de `build-san`; desde MINI-056 cada configuración tiene su
`build-san/<config>` y es incremental (ver la nota al pie).

| comando | local | job de CI equivalente | CI (mediana) |
|---|---:|---|---:|
| `check-cpp-portability.sh` | 2 s | (paso de `cpp-tests`) | — |
| `c-api-gap.py` | 0 s | — (no está en CI) | — |
| `check-no-ui-in-library.sh` | 7 s | (paso de `build`) | — |
| `run-cpp-tests.sh` (779) | **81 s** | `cpp-tests-macos` | 165 s |
| `build-ios.sh` (2 slices) | **8 s** | (paso de `ios`) | 274–343 s |
| `gradle testDebugUnitTest` | 3 s | (paso de `build`) | — |
| `gradle assembleDebug` | **13 s** | (paso de `build`) | ~132 s |
| `gradle assembleRelease` | **16 s** | (paso de `build`) | ~145 s |
| `gradle compileIosMainKotlinMetadata` | 14 s | (paso de `ios`, desde REQ-074 AC-074.12; antes no estaba en CI) | — |
| `gradle iosSimulatorArm64Test` | 62 s | (paso de `ios`) | 13–69 s |
| `gradle assembleWatermelonReleaseXCFramework` | 117 s | (paso de `ios`) | 126–359 s |
| `build-harness.sh` (Android + iOS + arranque) | **56 s** | (partido entre `ios` y `build`) | 90–325 s |
| `run-cpp-tests.sh` **ASan+UBSan** | 288 s | `cpp-tests-asan` | 238 s |
| `run-cpp-tests.sh` **TSan** | **865 s** | `cpp-tests-tsan` | **295 s** |
| **total serial** | **1532 s (25,5 min)** | | |

**Los dos números que hay que sacar de esta tabla:**

1. **El set atestable local —todo menos los tres gates de Linux— corre en 379 s (6,3 min)**, y
   reemplaza los **1048 s de camino crítico** del job `ios` más los 368 s de `build`. El caso
   extremo es `build-ios.sh`: **8 s en local contra 274–343 s en el job `ios`**, y no es sólo
   hardware — es el simulador vivo de §6.

2. **El TSan local tarda 865 s: casi 3× lo que tarda en el CI (295 s), y encima es más débil.**
   Eso cierra la discusión de mover sanitizers a local por partida doble. Y explica algo del
   gate actual: **los dos runs de sanitizer son 1153 s de los 1532 s (75 %)**. O sea que el
   gate local, al delegar los sanitizers al CI —donde son más rápidos y más fuertes—, **pasa de
   25,5 min a 6,3 min**. El gate local se acelera moviendo trabajo *hacia* el CI, no al revés.

**El esquema que sale de los números, para dimensionar:**

```
hoy:     camino crítico = job `ios` ≈ 1048 s  (17,5 min de espera después de pushear)
después: local 379 s (6,3 min, antes de pushear)  +  CI = los 3 de ubuntu en paralelo ≈ 295 s
```

> [!WARNING]
> **Una imprecisión de esta misma medición, que es justo el problema que hay que resolver
> bien.** El detector de "esto dio `UP-TO-DATE` sin correr nada" que usé mira la salida de
> ninja y marcó `compileIosMainKotlinMetadata` como *sin trabajo* cuando Gradle sí trabajó
> 14 s. **La atestación depende exactamente de esa distinción**: si el mecanismo no puede
> decir con certeza si un gate corrió de verdad sobre el contenido actual, la prueba no vale.
> Un digest de contenido resuelve esto mejor que cualquier heurística sobre logs — pero hay
> que enumerar los inputs, no adivinarlos (pregunta abierta 3 de §7).

**Condiciones de la medición:** Apple M2 Pro (10 núcleos: 6P + 4E), 16 GB, Xcode 26.6,
simulador iPhone 17 / iOS 26.4 ya booteado, árbol ya construido (pasada incremental, que es el
caso real al preparar un PR). Los dos runs de sanitizer eran la excepción: `run-cpp-tests.sh`
hacía `rm -rf` de `build-san`, así que reconstruían desde cero. **Desde MINI-056 ya no**:
`build-san/address-undefined` y `build-san/thread` se reusan y CMake recompila sólo lo cambiado
(`CLEAN=1` fuerza el desde-cero). Que el build reusado siga instrumentado y detectando lo prueba
`scripts/test-sanitizer-builds.sh` (pesado, a mano) con un canario que siembra una carrera y un
desborde de heap. Los tiempos por paso de cada gate quedan en `$GATE_TIMINGS_FILE` si se la define
(cabecera de `gate.sh`).

> Las filas de ASan+UBSan y TSan son anteriores a MINI-057: se midieron a `-O0`. ASan+UBSan va a
> `-O1` en Linux (GCC); en macOS toda la suite, sanitizers incluidos, va a `-O0` (D23), así que las corridas locales de macOS de esta tabla son `-O0`. TSan sigue a `-O0` (D6), y Windows (D29) también (§7.14).
