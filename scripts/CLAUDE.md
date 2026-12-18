# Scripts y lints del gate

El porqué y la historia de cada lint: [docs/dev/lints.md](../docs/dev/lints.md).

## Reglas comunes

- Un lint con `--self-test` lo corre ANTES (`gate.sh` y CI): un parser roto deja el lint verde para siempre.
- Todo baseline es un TRINQUETE en las dos direcciones (deuda nueva o entrada que ya no se reproduce = rojo).
  Se redeclara con su comando y **su diff es la revisión**. Nunca agregues una entrada para acallar un rojo.
- `.github/local-gate.json` lo escribe `gate.sh` y nadie más. Verificador: `bash scripts/test-attestation.sh`.
  Cómo se atesta por celda: «La atestación por celda» más abajo.

## El CI por celda (REQ-074)

- `ci.yml` decide qué corre y qué exige por celda: el paso `celdas` de `changes` publica las 8 celdas, `filtro`, `release`,
  `ios-en-runner` y `toca-atestacion`, y el `if:` de cada job requerido es `!cancelled() && needs.changes.outputs.<celda>
  != 'false'` (D95): el valor vacío de una salida (un `changes` caído) hace CORRER el job, sólo un `false` explícito lo
  saltea, y un job no necesario queda `skipped`, nunca ausente. `build` y `cpp-tests-macos` suman `atestada-<celda> !=
  'true'`; `ios` suma `ios-en-runner != 'false'` (`changes` lo pone en `false` sólo en un `pull_request` con el filtro
  `decidido`: ahí `ios` no corre en el runner y queda pendiente, D10, salvo en un PR de release: ahí falta y bloquea). `lints` corre siempre y `gate-final` bloquea.
- El paso `celdas` NO lleva `continue-on-error` (D96): si no decide, `changes` falla, todo corre y `gate-final` queda rojo.
  Que el filtro no pueda decidir (base inalcanzable, salida inválida) no es un paso fallido: da las 8 en `true` (`todas`).
- Un push a master mide cada celda contra SU base, no contra `event.before` (AC-074.9, D97): `gate-final.py salidas-push` toma los
  ancestros first-parent de `HEAD^` (tope 30) y le pide a `gate-attestation.py bases-verdes` el primero con ese job en `success`
  (último intento, `filter=latest`; ni `skipped`, ni `steps`, ni la conclusión del run). Por base distinta, guarda y filtro sobre
  `base..HEAD`; `release` es el OR. Primero la guarda sobre `HEAD^..HEAD`: si el push toca un script de la guarda, las 8 sin leer
  la API. API ilegible o cualquier error: las 8 y `filtro=indeterminado`; una celda sin base en el tope corre. Publica además
  `base-<celda>=` (sha o vacío) y `changes` pide `actions: read` (y `contents: read`), nada más; el token va sólo en un push.
  `gate-final` usa esas bases para decir «corrida en <sha>» de una no afectada y, en un push, nombra cada celda no probada.
- `gate-final.py veredicto` sale 1 si el veredicto bloquea (D99): una celda exigible que falta, cualquier celda que corrió y
  terminó en `failure` o `cancelled` (también `ios`, `cpp-tests-macos` y `windows-cross`; sólo las dos primeras son
  pendibles y en un release ninguna), `changes` distinto de `success`, o una cabeza de otro repo cuyo diff toca
  `.github/local-gate.json` (`toca-atestacion` distinto de `false`, vacío incluido: D82). Recibe `REPO_ID` y `HEAD_REPO_ID`
  por `env:` y consulta la atestación sólo si son dos ids numéricos iguales (nulo o vacío es ajena).
- `atestadas` corre `python3 -I scripts/gate-attestation.py verificar <celda>` por `build`, `cpp-tests-macos` e `ios` y
  publica `atestada-<celda>`: `true` sólo si salió 0 (y nada más de lo que imprime cuenta). Sólo consulta si el evento es
  `pull_request`, la cabeza del PR es de este repo (`github.event.pull_request.head.repo.id` contra `github.repository_id`,
  ambos por `env:`; nulo, vacío o no numérico es ajena) y la salida `filtro` de `celdas` es `decidido` (con `guarda` no);
  si no, las tres son `false` y el script ni corre. El `if:` de `build` y `cpp-tests-macos` lo lee: atestado = `skipped`,
  sin runner. Con `continue-on-error` y techo de 1 min; un output ausente es «el job corre». `gate-final` lo lee para
  explicar el `skipped`; un `success` siempre corrió de verdad. Se prueba corriendo SU `run:` (`TestCiAtestadas`).
  `verificar` imprime datos del PR (el `local-gate.json`, los pins): el runner lee `::` al inicio de línea y `##[` en
  cualquier parte como comandos, así que va a un archivo y al log sólo pasa por una lista blanca con prefijo `> `.
- La guarda de `celdas` vive **en el YAML**, no en Python: base o cabeza que no son sha, sin merge-base, o un diff
  (merge-base contra HEAD, `--no-renames -z`) que toca `affected-gates.py`, `gate-final.py` o `gate-attestation.py` → las
  8 celdas en `true`, `filtro=guarda`, `ios-en-runner=true`, sin ejecutar ninguno y sin consultar la atestación (un PR de
  un fork que toca la guarda es mergeable). Todo lo demás pasa por un archivo temporal y se valida entero (las 10 líneas,
  en orden) antes de tocar `$GITHUB_OUTPUT`, donde se agregan junto a `ios-en-runner` y `toca-atestacion`; cualquier duda
  es `filtro=invalido`. `toca-atestacion` es `true` si el diff toca `.github/local-gate.json` o no se pudo leer.
- `lints` corre siempre (sin `needs`, `if` ni `continue-on-error`): lo de `gate_guardrails`, los lints y tests de scripts
  y los tests y mutantes de los scripts del gate. `cpp-tests` ya no los copia (D102): le quedan la suite, el bloque de 32
  bits, `check-time-dependence.sh` (necesita la suite compilada) y el self-test del diff del artefacto. La excepción de
  `gate_guardrails` es `check-no-ui-in-library.sh` (Gradle, JDK, SDK y NDK: vive en `build`). Lo exige `test-gate-final.py`
  (AC-074.14).
- Lo que decide o informa (`affected-gates.py`, `gate-final.py`, `gate-attestation.py verificar`) corre con `python3 -I`:
  un `glob.py` o `json.py` agregado en scripts/ por el PR tapa la stdlib y la guarda no lo ve. `gate-final.py` también
  lanza el verificador con `-I`. El sha de `actions/checkout` vive sólo en `ci.yml`; tests y mutantes lo leen de ahí.
- `windows-cross` pasa el script por stdin (`bash -s`): `gate.sh` va con `< /dev/null` y, sin la línea final
  `WMA_RC=n` en el log, el paso es rojo aunque docker salga 0.
- El paso `celdas` se prueba corriendo SU `run:` (extraído del YAML) en repos git descartables:
  `python3 scripts/test-gate-final.py`, y `python3 scripts/mutate-gate-final.py` muta el propio `ci.yml`.
- `check-dep-pins.py` vigila **todos** los workflows (`.github/workflows/*.yml` y `*.yaml`; cero workflows es
  rojo), no sólo `ci.yml`: todo checkout con `persist-credentials: false`, ningún `pull_request_target`, y todo
  `${{` en una clave segura (`env:`, `with:`, `outputs:`, `concurrency:` como padre; `if:`, `group:`, `runs-on:`
  como clave propia). `with:` no vale para `script`, `args`, `entrypoint`, `command`, `cmd`, `run` ni `shell`;
  ninguna expresión en `shell:` ni en `BASH_ENV`/`ENV` y afines, ni bajo `env:`. Lo que cae dentro de un escalar
  (`run: |`, continuaciones, comentarios incluidos) es texto del `run:` y sólo admite `github.event_name` y
  `github.sha`. Sin excepciones (la del paso `filter` de `changes` salió: el paso ya no existe). Es un recorrido por indentación con una
  pila de claves, no un parser de YAML, y lo que no entiende es rojo: anclas, alias, `<<:`, claves entre comillas,
  un `$`/`{` armado por escape o continuación de línea, y U+2028, U+2029 y U+0085. Las anclas y alias dan `ci-inyeccion`
  sólo si el valor de una línea *empieza* con `&` o `*` (o un mapa o lista de flujo los lleva), en cualquier workflow y
  fuera de un escalar de bloque (`unsupported_form`, `check-dep-pins.py`).

## El release (REQ-074 S4)

- `gate-attestation.py probada --sha S --jobs ARCHIVO [--tag T] [--resumen F]`: «probada para un release» sobre
  un checkout de S (HEAD tiene que ser S). stdout: una fila TSV por celda, `celda<TAB>ok|no<TAB>clase<TAB>fuente<TAB>motivo`;
  stderr: la negativa con los comandos de salida. rc 0 sólo si las ocho están probadas, 1 si no, 2 uso, 3 error interno.
  Una fuente ilegible nunca prueba, pero si es el `local-gate.json` del árbol de S la clase es `atestar+ilegible+arbol-roto`
  (S es inmutable) y los comandos lo sacan con `git rm` + commit antes del gate (`registrar` se niega a leer uno roto).
  El rerun de lo fallido (`--failed`) se propone sólo si el run tiene algún job en `failure`/`cancelled`/`timed_out`
  (`CONCL_RELANZABLES`): para un job de Linux `skipped` o ausente sin ninguno, ese commit no corrió la celda y la salida es
  otra versión. Con el run en curso, esperar o cancelarlo y relanzar lo fallido (GitHub rechaza el rerun de un run activo).
  `probada-pr --jobs ARCHIVO` es lo mismo para el PR de release (una sola fuente, el árbol del checkout; lo usa
  `gate-final`). Las dos usan `probada_para_release`, la única función de esa definición.
- Las ocho celdas: las de Linux, `success` en su job del run `push` de S. Las locales, una entrada vigente en el
  árbol de S, en `origin/master` o en `origin/atestacion/<S>` (esa rama tiene que descender de S y diferir sólo en
  `.github/local-gate.json`). En una celda local, `cancelled` y `skipped` de su job no suman ni restan y
  `failure` bloquea. `cpp-tests-macos` sin `.sf3` válido no vale. La vieja regla de «0 salteados» salió: los
  salteados por recurso ausente se nombran en el motivo y no bloquean.
- `jobs-del-run --sha S --salida F`: lee por `gh` (sólo GET, paginado completo) el run `push` de `ci.yml` sobre S en
  master y deja `{sha, run_id, run_number, jobs: {celda: conclusión}, hay_fallido}` (`hay_fallido`: algún job del run, celda o
  no, terminó en failure/cancelled/timed_out; `probada` lo valida y con él un Linux `skipped` propone `--failed`). rc 0 terminó, **10** todavía no o la API no
  se pudo leer (reintentar), **11** negativa definitiva (una de Linux sin `success`, una celda local en `failure`).
- `bases-verdes SHA...` (hasta 30, del más nuevo al más viejo): TSV `celda<TAB>sha|-` con el primer commit cuyo run `push` de
  master tiene ese job en `success` (último intento). rc 0; 2 uso; 3 si la API no se pudo leer (nunca una salida a medias).
- `pr-de-release`: líneas `clave=valor` aptas para `$GITHUB_OUTPUT`: `corte=false`, o `corte=true`, `sha=` y `pr=`.
  rc 1 si hay más de un PR mergeado con `autorelease: pending`, si no sale de la rama de release-please de este repo
  o si la API no se pudo leer. `tag-apunta --tag T --sha S`: rc 0 si el tag (dereferenciado) apunta a S y es `v` más
  la `version=` de `gradle.properties` de S; si no, rc 1 con los comandos para borrar el release y el tag.
- `wait-for-ci.sh SHA ARCHIVO`: bucle sobre `jobs-del-run` (cada 30 s, `WAIT_INTERVAL_SECONDS`) hasta el techo
  `WAIT_CEILING_SECONDS` (default 2700). rc 0 con el JSON escrito; rc 1 con la negativa, el techo vencido o
  cualquier rc que no conozca. El workflow no se elige: `ci.yml` es una constante del script (sale `CI_WORKFLOW_FILE`).
- `probada` también informa, sin decidir (D101): si `atestacion/<S>` es fuente, una línea con autor, fecha del commit y el
  estado de firma `%G?` de su punta, saneados (los nombres de autor son datos hostiles). Sin llaves en el runner dice `N`: no
  cambia ningún veredicto. Antes de la action, el job `cortar` de `release-please.yml` vuelve a correr `pr-de-release` y se
  niega si el corte o el sha ya no son los que publicó `verificar`, o si no pudo leerlo.
- `gate-final.py`: si el filtro decidió y dice `release=true`, agrega al resumen del PR la sección «Probada para un
  release (informativo, no decide)» con lo que dice `probada-pr`.
- Los workflows: `release-please.yml` (sólo desde master) y `publish.yml` (tag `v*` o a mano sobre el tag, sin input de
  escape) tienen un job `verificar` de sólo lectura que espera y corre `probada`; el que escribe depende de él. El
  camino para el mantenedor: `docs/release.md`.

## Timeouts de pasos

- `run_with_timeout` devuelve 124 sólo si su watcher dejó la marca (`$WORK_DIR/marca-timeout.<pid>`, propia del
  intento: se borra antes y después, el paso no sabe dónde está) antes de matar. Una muerte por señal que el paso se
  buscó (un 137 o 139 de gradlew a los 0 s) conserva su rc: en un paso de simulador es rojo sin reintento, con su motivo.

## Sanitizers y nativo

- `run-cpp-tests.sh` con `SANITIZE` reusa `build-san/<config>` (borra sólo con `CLEAN=1` o si cambia la config).
  Si tocás eso, el CMakeLists de la suite o `gate.sh`: `bash scripts/test-sanitizer-builds.sh`.
- `touches-native.sh [base]`: rc 0 toca, 1 no, 2 indeterminado = toca. Es una vista de `affected-gates.py`, sin
  reglas de paths propias. Un "no toca" falso saltea los sanitizers en silencio: su test va en los guardrails.

## Qué celdas afecta un cambio

- `affected-gates.py` es la ÚNICA tabla ruta → celdas del repo: una regla de rutas en otro lado es un bug, se
  consulta el filtro. Ruta sin regla → las 8 celdas. rc 0 decidido, 3 indeterminado (= todas), 2 uso; con
  `--nativa`, 0 toca, 1 no, 3 indeterminado.
- `--auditar CELDA|todas` contrasta la tabla con los inputs reales; sin `--traza` es rojo salvo `--sin-traza`.
  `--trazar` sale 4 si el comando salió 0 y `log stream` perdió mensajes (no escribe la traza): `gate.sh` lo trata
  como «suite verde, sin auditar», que ni atesta ni borra la entrada de la celda ni es un rojo, pero sale != 0.
  La auditoría de `windows-cross` sólo mira `build/windows-cross/<prefijo propio>/` (`WMA_CROSS_PREFIX` o el
  `DEFAULT_PREFIX` de `windows-cross/check.py`, sin el guion final): los build dirs de otro toolchain no cuentan. Un
  prefijo indeterminable (ni legible, ni usable de nombre de carpeta, o con `WMA_CROSS_BUILD_DIR`) es rojo.
  🔴 Una discrepancia no se acalla ensanchando la tabla: se decide. Lo que un test lee al correr y ninja no ve
  va en `LECTURAS_EN_CORRIDA`.
- Si tocás la tabla: `python3 scripts/test-affected-gates.py` y `python3 scripts/mutate-affected-gates.py`
  (`--con-gradle` si tocás los inputs de Gradle). Su diff contra el banco es la revisión: no se ajusta una
  expectativa a lo que da. En Linux el mutador informa aparte los «no evaluables acá» (mutantes cuyos tests de
  macOS se saltearon todos; tope contra los marcados `darwin`): no son rojos ni sobrevivientes, en macOS sí.

## La atestación por celda (REQ-074)

- `gate.sh` atesta **por celda** (`build`, `ios`, `cpp-tests-macos`, `windows-cross`) en el bloque `celdas` de
  `.github/local-gate.json`. Una sola implementación: `gate-attestation.py` (digest, plan, `registrar`, estado,
  resolutor). Nada edita el JSON a mano: `gate.sh` lo escribe con tmp + `mv` lo que `registrar` emite.
  `gate-attestation.py` compila y ejecuta los mismos bytes que comparó con el índice (sin leer ni escribir `.pyc`).
  Cada línea del digest por celda termina en `\0` (cabecera `wma-gate-digest 2`): un nombre con salto de línea no
  imita dos entradas. Lo ajeno que imprime (rutas, refs, campos de otra rama) va en una línea y sin escapes.
  Una entrada con `creada_utc` que no es ISO UTC con `Z`, o `head` que no son 40 hexadecimales, no es vigente.
- `bash scripts/gate.sh --afectados [base]` (default `origin/master`): árbol limpio; guardrails siempre, y después las
  celdas afectadas, no vigentes, que esta máquina puede correr. Un rojo no frena a las demás (rc 1 al final).
  Sin herramienta: «no corrido: falta X» (rc 0 acá, rc 1 en la completa). Pin propio distinto: corre y no se atesta.
- `gate.sh` a secas corre las cuatro sin mirar la vigencia. Toda corrida que no es `--only` atesta lo que dio verde,
  aunque otra celda o los guardrails den rojo; la celda roja borra su entrada. Con deriva (digest, índice, árbol,
  ocultos, y HEAD o su rama, que se leen al arrancar y otra vez justo antes de escribir, también con `--no-amend`)
  no escribe, no borra ni enmienda nada, también con `--only`; sus notas de `registrar` no se imprimen.
  Un HEAD suelto (sin rama) anda; pasar de rama a suelto, o de una rama a otra sobre el mismo commit, es cambio.
- El documento es `schema: 2` y lleva **sólo** `schema` y `celdas` (D98): no hay `digest`, `gates` ni `versions`, y no
  hay un campo de «todo verde» que mover. Todo lector (`verificar`, `estado`, `plan`, `probada`, `probada-pr`, el
  resolutor, `registrar`) toma un `schema` que no es exactamente el entero 2 como «sin entradas» (nunca como error que
  pase ni como prueba); `registrar` sobre un archivo en schema 1 descarta sus entradas y lo reescribe en 2. El amend lleva **sólo**
  `.github/local-gate.json` (`--only`): lo que otro tenga en el índice no viaja; si git add o el amend fallan, o el
  commit no es el árbol probado, o HEAD o su rama cambiaron desde el re-chequeo, es rojo, no enmienda y no dice «commiteada» ni que
  el CI va a saltear algo. Un commit ajeno hecho durante la corrida ya es deriva (HEAD se lee al arrancar): conserva su sha.
- `--only X` no atesta ni enmienda. Si X da rojo con el árbol limpio y sin deriva, borra su entrada vigente y lo dice. `--only lints` corre los mismos guardrails que la
  completa, sin celdas; como los lints no tienen entrada, nunca toca el archivo, tampoco en rojo.
- `gate.sh --estado [base]`: una línea por cada una de las 8 celdas. No corre nada, no escribe, no exige árbol limpio.
- Un merge que conflictúa **sólo** en `local-gate.json`: `bash scripts/gate.sh --resolver-atestacion`, que deja el
  archivo en el índice (conserva de cada lado lo que prueba el árbol resultante), y después `git commit`.
  Nunca «tomar un lado» ni editar los marcadores. Con otro conflicto, o sin merge, se niega y no toca nada.
  Conserva la prueba del otro lado aunque HEAD no la traiga, y avisa por stderr (nombrando la celda) cuando HEAD
  trae el bloque `celdas` sin ella; sin bloque en HEAD, no avisa. No guarda una marca de rojo.
- El simulador es propio: `gate.sh` crea el suyo sólo si corre `ios`, lo usa por UDID y lo borra al salir por
  cualquier camino; si lo cortó una señal o el techo en pleno `create`, lo busca por su nombre (único) y lo borra por
  UDID. Nunca `shutdown all`, `killall` ni `pkill` sobre simuladores. `sim_step` reintenta UNA vez (con otro
  simulador) sólo ante un timeout o una firma de CoreSimulator que no responde, y nunca si el log del intento
  dice que un test falló: un test rojo no se tapa con un reintento (sin log, o sea con `GATE_VERBOSE`, tampoco).
- Toda llamada externa que puede colgarse (`simctl`, las herramientas observadas) se espera con `esperar_pid` (sondea
  con `kill -0` y `sleep`: bash 3.2 pierde la señal que cae entre el fork y un `wait` bloqueante) y nunca dentro de un `$(...)` en
  primer plano, que difiere el trap: la salida va a un archivo, o la observación entera a una subshell en segundo plano. Si el TERM del techo global no saca al gate, el watcher lo mata a los 10 s. El watcher y el heartbeat se
  retiran solos en ~1 s si el gate deja de ser su padre (un SIGKILL no pasa por su trap) y lo comprueban justo antes de cada TERM y KILL (`hijo_de`, con `ps -o ppid=`).
  `ps` que falla no es «ya no soy su hijo»: `hijo_de` distingue sí, no y «`ps` no contestó», `padre_confirmado` lo
  reintenta, y si sigue mudo los watchers siguen vigilando y lo dicen por stderr una vez por corrida. Sin `ps` sólo
  se retiran si `kill -0` ve que el gate no existe. Nunca se señala un pid sin haber confirmado que es el gate: si al
  vencer el techo `ps` sigue mudo, el watcher avisa una vez y reintenta cada segundo hasta confirmarlo (y ahí señala) o
  hasta que `kill -0` vea que el gate no existe; el techo se mide por reloj (`SECONDS`), no por tajadas. Con `ps` roto,
  TERM y Ctrl-C matan al menos al hijo directo (`PASO_PID`) y dicen que no pudieron listar a los descendientes.
- Los logs de los pasos de `gate.sh` van a una carpeta propia por corrida, `$TMPDIR/wma-gate-logs.XXXXXX`: con un
  nombre fijo otra sesión los pisaba y `sim_step` decidía el reintento leyendo el log ajeno. En verde se borra al salir;
  en rojo queda y se imprime su ruta.
- `run-cpp-tests.sh` deja el `LastTest.log` de la suite en `<build dir>/LastTest.suite.log` (su `ctest -N` pisa el
  original con uno vacío); `gate.sh` lee esa copia.
- Si tocás `gate.sh`, `gate-attestation.py` o `build-harness.sh`: `bash scripts/test-attestation.sh` (corre
  también `test-gate-attestation.py` y `test-gate-stubs.py`, en un clon con los pasos caros en stubs) y los
  mutantes `python3 scripts/mutate-gate.py` y `python3 scripts/mutate-gate-attestation.py`: 0 sobrevivientes.
  Tardan: `test-attestation.sh` ~5,5 min, `mutate-gate-attestation.py` ~1 min, `mutate-gate.py` ~47 min (con la
  máquina cargada, el doble; `--solo TEXTO` corre sólo los mutantes de una guarda); el detalle, en `docs/dev/lints.md`.

## Tiempo real y esperas

- `check-rt-safety.py`: el call-graph del callback sin log, alloc, lock bloqueante ni `shared_ptr` (`--graph`).
  Inofensivo: `// RT-SAFE-ALLOW: razón`; deuda con dueño: `rt-safety-baseline.txt`. `rt-coverage-baseline.txt`
  fija QUÉ alcanza el walker (`--update-coverage`): si se encoge por un homónimo, **renombrá el método**.
- `check-test-waits.py`: cada `sleep_for` es `polling` (bucle con deadline), `estimulo` (`// WAIT-OK: razón`),
  `presencia` (→ `wma_test::waitUntil`) o `ausencia` (→ `wma_test::sleepFixed`). 🔴 Una presencia no se
  arregla agrandando el sleep.
- `check-time-dependence.sh` (job `cpp-tests` de ubuntu, no `gate.sh`): corre a `WMA_TEST_WAIT_SCALE=0` y
  reporta quién cambia. Para reproducir, colapsá la espera; cargar la máquina no sirve. No ve
  esperas por condición inalcanzables ni de ausencia.
  - En el PR re-corre sólo los tests que llegaron a `sleepFixed` (traza `WMA_TEST_WAIT_TRACE` + `MANIFEST`;
    `run-cpp-tests.sh` es dueño de `$BUILD/wait-trace/`). Sin traza válida corre la suite entera y dice
    por qué (`--full` en master); exit 3 = traza ciega o corridos ≠ elegidos.
  - 🔴 Invariante: toda llamada a `sleepFixed` es incondicional en su camino; detrás de una condición escapa
    a la traza del PR.
  - Windows no traza ni escribe `MANIFEST`: el detector no corre ahí.

## Portabilidad y Windows

- `check-cpp-portability.sh`: `jni.h`/`android/` y las APIs sólo-POSIX/sólo-Windows (por header y por
  símbolo) fuera de su capa. Baselines, hoy vacíos: `cpp-portability-baseline.txt`, `windows-cross/baseline.txt`.
- `check-windows-not-run.py`: lo que no corre en Windows se declara en `tests/windows-not-run.txt`
  (`Suite.Test | razón` con `WMA_WINDOWS_NOT_RUN`, o una sección: `variante`, `ambiente`, `solo-windows`,
  `deshabilitado`, `posix-solo`, `cmake`, `fuera`), siempre con razón. Estática en `gate.sh`, CI y
  `run-cpp-tests.sh`; `--results DIR --build-dir BUILD` en Windows. Todo es por target: cada test necesita
  su XML en `gtest-xml/<target>/`. Registrá tests con `wma_gtest_discover_tests`, nunca
  `gtest_discover_tests` directo. La razón de una entrada `fuera` se revisa a mano.
- `windows-cross/check.py` (`gate.sh --only windows-cross`): objetos MinGW con `-Werror`, diff `nm`
  POSIX↔Windows por target contra `posix-solo`/`solo-windows`, y la DLL Release con
  `check-jni-symbols.py --pe/--imports`. Los nombres de test se juntan, nunca se parten por `_`.
- `gate-windows.ps1` (PC Windows, PS 5.1): no atesta, no baja nada, no escribe en el árbol. `-Only` y
  `-SkipJvm` no son corrida completa. `run-cpp-tests.ps1 -Offline` sale 2 si googletest falta o no es el
  SHA de `thirdparty/googletest.cmake`: se actualiza fuera del gate, sin `-Offline`.

## JNI

- Las tres preguntas: `audio/src/main/cpp/jni/CLAUDE.md`. La ruta del bridge es una constante: `jni_bridge_source.py`.
- `check-jni-signatures.py`: firmas; sin baseline, y falla si el parser abarca menos prototipos que el árbol.
- `check-jni-symbols.py`: nombres contra el `.so`. `--pe DLL`: exports == `external fun` menos USB y
  benchmark; `--imports DLL`: sólo `KERNEL32.dll` y `api-ms-win-crt-*`.
- `check-jni-results.py`: ninguna `JNIEXPORT` descarta un `WmaResult`. `check-jni-preinit.py`: una config
  antes del init no se pierde muda. `check-jni-usb-access.py`: cada `JNIEXPORT` entra al `LibusbBackend` por
  el accesor de su alcance.

## Build, release y dependencias

- `check-release-flags.py` (después de `assembleRelease`): flags efectivas del `.so` en las 4 ABIs, leídas
  del `build.ninja` que lo produjo, nunca del CMakeLists. Sin `-ffinite-math-only` ni lo que lo implique.
- `check-dep-pins.py`: un lugar por pin. Todo job macOS fija Xcode con `ci-select-xcode.sh`. Reglas de los workflows: arriba.
- `diff-published-artifact.py`: el gate corre sólo `--self-test`; el diff real lo corre la etapa que toca lo publicado.
- `build-ios.sh`: `gate.sh` lo corre suelto y antes de Gradle; no es redundante.

## Otros

- `check-mechanism-callers.py`: falla si los únicos llamadores de una función de producción son tests.
  Cada entrada del baseline con categoría y razón. Si un homónimo la tapa, **renombrá**, no redeclares.
- `check-tsf-load-alloc.py`: todo `TSF_MALLOC`/`TSF_REALLOC` de `tsf.h` vive en `tsf_budget_*` o en una
  función de `OUTSIDE_LOAD`.
- `check-doc-counts.py` escribe la tabla «Conteos medidos» del `CLAUDE.md` raíz: no muevas sus marcas
  `BEGIN/END conteos-medidos`. `check-doc-links.py`: las rutas de los docs vigentes existen en git.
- `check-literal-rate.py`: ningún subsistema se prepara con un sample rate literal.
  `check-ituner-implementations.py`: `TunerContractTest` ejerce toda `ITuner`.
  `check-no-ui-in-library.sh`: `harness/CLAUDE.md`.
- `c-api-gap.py` imprime; `docs/kmp/c_api_coverage.md` se actualiza a mano con su salida.
- `gen-fuzz-seeds.py`: un font hostil nuevo va a `testdata/hostile/`; uno que todavía tumba al motor, a
  `testdata/hostile/pending/`.
- Corpus y afinador: `audio/src/main/cpp/analysis/CLAUDE.md`. `sf-delta-host.py`:
  `audio/src/main/cpp/engines/CLAUDE.md`. `regen-golden.sh`: `audio/src/main/cpp/effects/CLAUDE.md`.
