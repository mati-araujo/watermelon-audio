# Los lints del gate — qué vigilan y por qué

Las reglas que un agente necesita para no romper nada están en
[`scripts/CLAUDE.md`](../../scripts/CLAUDE.md), una por línea. Acá va lo que no entra ahí: por qué existe
cada lint, cómo funciona por dentro, qué **no** ve y qué se midió para decidirlo. Las mediciones citadas son
de cuando se tomaron; la fuente viva es el script (`--help` y su docstring) y su self-test.

## Dónde corre cada cosa

```mermaid
flowchart LR
  G["gate.sh<br/>(atesta)"] --> L["lints estáticos<br/>--self-test primero"]
  G --> S["run-cpp-tests.sh<br/>suite de host"]
  G --> I["build-ios.sh<br/>suelto, antes de Gradle"]
  G --> WC["--only windows-cross<br/>windows-cross/check.py"]
  S --> WNR["check-windows-not-run.py<br/>(estática)"]
  S --> TR["wait-trace/ + MANIFEST"]
  U["CI ubuntu: cpp-tests"] --> TD["check-time-dependence.sh"]
  TR --> TD
  PS["PC Windows:<br/>gate-windows.ps1"] --> RPS["run-cpp-tests.ps1 -Offline"]
  RPS --> RES["check-windows-not-run.py --results"]
  AR["assembleRelease"] --> RF["check-release-flags.py"]
```

## Dos reglas para todos

**El self-test va antes.** Un lint es un parser: si el parser se rompe y deja de reconocer lo que busca, no
encuentra nada y el lint queda en verde para siempre. Por eso `gate.sh` y el CI corren el `--self-test` de cada
lint que lo tiene antes del lint mismo: el self-test prueba que el lint todavía *sabe fallar*.

**Cada baseline es un trinquete.** Falla si aparece deuda nueva **y** si una entrada declarada ya no se
reproduce. La segunda dirección es la que importa: sin ella, una entrada pagada queda en la lista y la próxima
deuda del mismo tipo entra tapada por ella. Se redeclara con el comando de su lint, y el diff del baseline es
la revisión: quien lo lee ve exactamente qué deuda entró o salió.

## Atestación

`.github/local-gate.json` lo escribe `gate.sh` y nadie más (ver el `CLAUDE.md` raíz): con él el CI del PR
saltea los jobs que el gate ya corrió. El diseño del camino rápido, en [ci/local_first.md](../ci/local_first.md).
Una consecuencia: con `ios` atestándose en segundos, los tres jobs de ubuntu (`cpp-tests`, `-asan`, `-tsan`)
**son** el camino crítico de un PR atestado (`local_first.md` §2).

### Una prueba por celda (REQ-074)

El archivo es `schema: 2` y lleva sólo `schema` y `celdas` (D98): los campos de «todo verde» de antes (`digest`,
`gates`, `versions`) salieron con el verificador viejo, y un `schema` que no es el 2 es «sin entradas» para todo
lector. El bloque `celdas` lleva una entrada por celda local (`build`, `ios`, `cpp-tests-macos`, `windows-cross`; `lints` y las de Linux no se atestan):

| campo | qué es |
|---|---|
| `estado`, `digest` | `pass`, y el digest de **esa** celda: sólo los archivos que el filtro le da, más el propio filtro (`affected-gates.py` y `gate-attestation.py` entran en las cuatro: cambiar la tabla invalida todo) |
| `versiones` | las herramientas **de esa celda** (mapa pin → celda en `gate-attestation.py`): un MinGW distinto no invalida a `ios` |
| `segundos`, `creada_utc`, `head` | cuánto tardó, cuándo y sobre qué commit. `creada_utc` es ISO UTC con `Z` y `head` son 40 hexadecimales: con otro formato la entrada no es vigente (el sello no tiene clave, y estos campos llegan a la terminal y al orden entre dos lados) |
| `sello` | sha256 del JSON canónico de la entrada con el nombre de su celda: detecta una mezcla o un auto-merge de campos, no una falsificación |
| `tests`, `salteados_por_recurso`, `salteados_otros`, `sf3` | sólo `cpp-tests-macos` (D40): qué se salteó por un recurso ausente y el sha256 del `.sf3` con su origen (`../NoisyPad` o `WMA_GENERALUSER_SF3`), nunca la ruta |

El digest sale del **índice** (modo, blob, ruta), pero cada línea termina en `\0` y no en
`\n` (cabecera `wma-gate-digest 2`): con `\n`, un archivo llamado `a\n100644 <blob> b` daba los mismos bytes que los
archivos `a` y `b` (D55). `gate-attestation.py` es la única
implementación (digest, sello, plan, `registrar`, estado, resolutor) y **no escribe nunca** el archivo: imprime
el documento y `gate.sh` lo escribe con tmp + `mv`. Se niega a calcular si él mismo o el filtro difieren del
índice, porque el digest lo calcularía código que no es el digerido; y del filtro compila y
ejecuta **los mismos bytes** que comparó con el índice, en una sola lectura y sin pasar por el cargador de archivos
de Python, que reusaría un `.pyc` de igual mtime y tamaño que la fuente y lo escribiría. Todo lo ajeno que imprime
(rutas, refs, claves y campos de la atestación de otra rama) pasa por una sola línea sin caracteres de control ni
escapes ANSI. Ayuda y rc: `python3 scripts/gate-attestation.py --help`.

### Los modos de `gate.sh`

| modo | qué corre | qué escribe |
|---|---|---|
| `gate.sh` | guardrails y las cuatro celdas, sin mirar la vigencia | las celdas verdes |
| `--afectados [base]` | guardrails y las celdas afectadas respecto de `base` (default `origin/master`) que no estén vigentes y que esta máquina pueda correr | las verdes |
| `--only CELDA` | una celda | nada, y no enmienda; si da rojo con el árbol limpio y sin deriva, borra su entrada vigente |
| `--estado [base]` | nada | nada: una línea por cada una de las 8 celdas; no observa el toolchain ni llama a Gradle ni exige árbol limpio |
| `--resolver-atestacion` | nada | el archivo, ya en el índice, sin commitear |

Las reglas que no se ven en la tabla, y por qué:

- **Un rojo no frena a los demás** (D42). La prueba de una celda no depende de los guardrails, que el CI corre
  siempre, y el filtro está en todos los digests. Lo verde se atesta aunque otra celda o los guardrails den rojo;
  una celda roja **borra** su entrada, porque un rojo conocido no puede convivir con un `pass` del mismo digest.
- **Con deriva no se escribe nada**, tampoco un borrado: ni digest de celda, ni índice, ni árbol,
  ni archivos ocultos (`skip-worktree`, `assume-unchanged`) pueden haber cambiado desde el arranque. Sin eso no se
  sabe sobre qué contenido dio el rojo. Es el re-chequeo de siempre (`local_first.md` §7.12), antes de escribir.
- **HEAD y su rama se leen al arrancar** (D52), junto a los digests, y también cuentan: si cambian cuando se
  releen —justo antes de escribir, también con `--no-amend`— es deriva, con `--only` también. Con varias sesiones en un worktree, un commit ajeno (de prosa, que no mueve ningún
  digest, o vacío) hecho durante la corrida se enmendaba y se perdía su sha. Un HEAD suelto es un estado válido y
  pasar de rama a suelto, o a otra rama sobre el mismo commit, es cambio. La guarda del amend se queda y mira
  también la rama: si HEAD o su rama cambiaron desde esa relectura es rojo y no enmienda.
- **Herramienta ausente** (versión vacía): la celda no corre, dice «no corrido: falta X» y no borra su entrada.
  Rc 0 en `--afectados`, rc 1 en la completa, que promete las cuatro. **Pin propio distinto**: la celda corre y no
  se atesta, con el motivo; un pin de otra celda no la frena. «No corrido» se imprime y no se guarda: `--estado`
  lo deriva (una lista guardada se olvida).
- **Plan ilegible, vacío o con rc ≠ 0**: corren todas las celdas. El plan sale de `gate-attestation.py plan`
  (vigencia, filtro, herramientas, pins); si no se lee, no se adivina.
- **Si `registrar` falla** es rojo y no se escribe nada. Si el documento que emite es igual al que está, no se
  escribe ni se enmienda. El amend es el de siempre (`--no-amend` lo omite).
- **Ya no hay campos viejos** (D98, retira D36, D42 en lo que movía `digest`, D45 en lo que juntaba y D53): el digest
  de todo el árbol (`gate-digest.py`, que salió con su `--check-sync`: sin digest global ya no hay un filtro de prosa que vigilar) dejó de ser el detector de deriva de `gate.sh`; lo son el digest por celda de
  arranque (que `registrar` compara con el de ahora), el árbol limpio y HEAD con su rama.
- El resumen final nombra cada celda con **su** palabra: `atestada`, `vigente`, `no-afectada`, `no corrido: …`,
  `corrida sin atestar: …` o `roja`. Nunca «verde» ni «pass» por algo que no corrió.

### `cpp-tests-macos`: lo que la suite salteó (D40)

Dieciséis archivos de test leen `GeneralUser_GS.sf3` de `../NoisyPad` (o `WMA_GENERALUSER_SF3`) y se saltean si
falta; desde un worktree `../NoisyPad` no existe. El mismo digest probaría cosas distintas, así que la celda
guarda cuántos tests se saltearon por recurso ausente y, si el `.sf3` está, su sha256. `run-cpp-tests.sh` copia el
`LastTest.log` de la suite a `LastTest.suite.log` en su build dir (su `ctest -N` pisa el original con uno vacío) y
borra la copia anterior al arrancar; `gate.sh` borra además esa copia antes de la suite (para que sea la de **esta**
corrida), la lee con
`gate-attestation.py salteados` y lo cruza con la salida de ctest: la suma de salteados tiene que cerrar con los
`(Skipped)` que ctest lista. Si el log, el cruce o el `.sf3` no se pueden obtener, la celda es roja.

### Resolver un conflicto de la atestación (AC-074.5)

Un merge casi siempre conflictúa en `local-gate.json` (los dos lados agregan celdas en el mismo lugar). Con ese
como único conflicto, `bash scripts/gate.sh --resolver-atestacion` lee la atestación de `HEAD` y de cada
`MERGE_HEAD` (no el texto con marcadores), calcula los digests del **índice** del árbol resultante y conserva de
cada lado sólo la entrada cuyo digest, sello y versiones lo prueban. Si los dos lados prueban una celda, gana
la que tiene el `.sf3` y después la más nueva. La prueba verde del otro lado se conserva aunque `HEAD` no la
traiga; si `HEAD` trae el bloque `celdas` sin esa celda, el resolutor lo avisa por stderr nombrándola (D54). No se
guarda una marca de rojo: sería un estado nuevo en el esquema para un caso raro. Un lado en `schema` 1 aporta cero
entradas (D98). Deja el archivo en el índice y no commitea. Con otro archivo en conflicto, o sin merge en curso, se niega y no toca nada. Sirve también
si git auto-mergeó el archivo sin conflicto (`git merge --no-commit`).

### El simulador es propio (AC-074.12)

Reiniciar CoreSimulator es la cura medida de sus cuelgues, pero apaga los simuladores de las otras sesiones de la
máquina. Por eso `gate.sh` crea el suyo (`simctl create wma-gate-<pid>-…`, con el runtime del pin), lo pasa por
UDID a Gradle (`-Pwma.simulatorUdid`) y a `build-harness.sh` (`WMA_SIMULATOR_UDID`) y lo borra al salir por
cualquier camino (verde, rojo, Ctrl-C, TERM, HUP, techo global). Lo crea sólo si corre `ios`. Cada paso corre en
segundo plano y se espera con `esperar_pid` (sondea con `kill -0` y `sleep`: bash 3.2 pierde la señal que
cae entre el fork y un `wait` bloqueante) para que las señales maten sólo los descendientes propios; lo mismo vale para toda
llamada externa que pueda colgarse, que nunca va dentro de un `$(...)` en primer plano (difiere el trap). Si un `create` quedó a medias por una señal o por su techo, la limpieza busca el
simulador por su nombre exacto y lo borra por UDID (reintenta unos segundos por si CoreSimulator termina después). El
reintento borra el propio y
crea otro, pero sólo si el paso venció su techo o su log (el del intento) trae una firma de CoreSimulator que no
responde (mensajes reales de `CoreSimulator.framework`); un test fallado en el log, una falla que no se reconoce o un
paso sin log (`GATE_VERBOSE`) es rojo sin reintento y el mensaje dice por qué. Con CoreSimulator colgado el gate da rojo con el comando manual en el mensaje. Un `kill -9` al gate
deja un simulador huérfano: la corrida siguiente lo nombra con el comando para borrarlo y no lo borra.

El techo global y el heartbeat son subshells del gate. Si el gate muere por un `kill -9`, no pasa por su trap y
ellos quedarían huérfanos con un pid que otro proceso puede heredar: por eso se retiran solos si el gate deja de ser
su padre y lo comprueban justo antes de cada señal. Esa comprobación usa `ps`, y un `ps` que falla una vez no es «el
gate ya no es mi padre»: `hijo_de` distingue sí, no y «`ps` no contestó»; la consulta se reintenta y, si sigue
muda, los watchers no se retiran: siguen vigilando y lo dicen por stderr una sola vez. Sin `ps` sólo se retiran si
`kill -0` ve que el gate ya no existe. Nunca se señala un pid sin haber confirmado que es el gate: si al vencer el
techo `ps` sigue mudo, no hay TERM ni KILL: se dice una vez y se reintenta cada segundo hasta confirmarlo, también
antes del KILL de la escalada.

**Un rojo sólo queda registrado si la corrida llega a atestar.** Si cortás con Ctrl-C después de ver un FALLO, o corrés
un segundo `--only` con `local-gate.json` ya modificado por el primero, el `pass` anterior de esa celda sobre el
mismo contenido sigue en el archivo. Para borrarlo, dejá terminar la corrida con el árbol limpio.

### Tests y mutantes

Sin toolchain, sólo git, bash y python3 (corren en el job `lints` de ubuntu): `bash scripts/test-attestation.sh`
verifica el verificador contra árboles mutados, el guardián de `gate.sh` (digest de arranque, comparación y
re-chequeo del árbol antes de escribir, y que se pone rojo si se saca cada pieza), el XCFramework y llama a:

- `python3 scripts/test-gate-attestation.py` y `python3 scripts/mutate-gate-attestation.py`: el módulo, en repos
  git descartables con el filtro real.
- `python3 scripts/test-gate-stubs.py [Clase.caso]` y `python3 scripts/mutate-gate.py`: `gate.sh` en un clon con los
  pasos caros en stubs commiteados en el clon y un `PATH` con `xcrun`, `xcodebuild`, `cmake`, `ninja`, el `g++` de
  MinGW y compañía falsos; `gate.sh` no sabe que corre así. El stub de la suite deja el log y una salida de ctest
  con la forma de los reales, y reproduce el pisado del `ctest -N`. Sin argumentos reparte los casos en procesos. La cabecera trae el recetario
  para agregar uno. `mutate-gate.py` aplica una sustitución por mutante y exige que el test nombrado se ponga rojo.

Cuánto tardan, medido el 2026-12-10 en la Mac de 10 núcleos con carga de 2 a 4 (con la máquina muy cargada, el
doble o más; un timeout con carga alta es infraestructura, no se sube el techo):

| comando | tarda |
|---|---|
| `test-gate-attestation.py` (117 casos) | 58 s |
| `mutate-gate-attestation.py` (93 mutantes) | 1 min |
| `test-gate-stubs.py` (138 casos, un proceso por CPU) | 4,3 min con 10 procesos |
| `mutate-gate.py` (131 mutantes, 3 en paralelo) | 32 min |
| `test-attestation.sh` entero | 5,5 min |

## Sanitizers locales (MINI-056)

`run-cpp-tests.sh` con `SANITIZE` construye en `build-san/<config>` (`address-undefined`, `thread`) y lo
**reusa**: borra sólo con `CLEAN=1` o si el `CMakeCache.txt` pide otra configuración. Como un reuso mal hecho
daría un build viejo en verde, `bash scripts/test-sanitizer-builds.sh` lo verifica: segunda corrida sin
recompilar, `nm` del canario y mutaciones rojas sobre el build reusado. Es pesado; se corre al tocar esa
lógica, el CMakeLists de la suite o `gate.sh`.

`touches-native.sh [base]` decide si una rama toca código nativo (rc 0 toca, 1 no, 2 indeterminado = toca). Su
test (`test-touches-native.sh`) va en los guardrails porque un "no toca" falso saltea los sanitizers locales
en silencio. La red de fondo es el CI, que corre ASan y TSan en todo PR con código. Cómo correrlos en esta
máquina: [sanitizers.md](sanitizers.md).

Es una **vista** de `affected-gates.py` (columna «nativa»), sin reglas de paths propias. Si el filtro falla, no
hay `python3` o su salida no cierra, da 2, nunca 1.

## Qué celdas afecta un cambio (REQ-074)

`affected-gates.py` es la única tabla ruta → celdas del repo: las 8 celdas, la columna «nativa», la lista cerrada
de lints y la de lecturas en corrida, ordenada por precedencia, en un solo archivo y sólo con stdlib. Hoy la
consume `touches-native.sh` y el paso `celdas` del CI; todavía no decide qué corre `gate.sh`.

| modo | qué mira |
|---|---|
| `--base B [--head H]` | el rango desde el **merge-base**, con `--no-renames`; vacío → sólo `lints` |
| `--arbol --base B` | árbol, índice y untracked (el de `touches-native`) |
| `--rutas ...` | las rutas dadas |

`--formato humano|json` y `--nativa` valen para los tres. Todo lo que no se puede decidir sale rc 3 con las 8
celdas, y quien consume lo trata como «todas».

**La auditoría** (`--auditar CELDA|todas [--traza ARCHIVO | --sin-traza] [--sin-gradle]`) contrasta la tabla con
los inputs reales de `build`, `ios`, `cpp-tests-macos` y `windows-cross`: `ninja -t deps|inputs` de sus build
dirs (los de `windows-cross`, sólo bajo `build/windows-cross/<prefijo propio>/`: `WMA_CROSS_PREFIX` o el `DEFAULT_PREFIX` de
`windows-cross/check.py` sin el guion final, y un prefijo que no se puede determinar es rojo), los inputs que Gradle mismo resuelve y la traza de la suite bajo `sandbox-exec`, que produce
`--trazar --salida T -- bash scripts/run-cpp-tests.sh`. Da rc 1 si una celda usa una ruta que la tabla le
excluye. Falla cerrado (build dir o `.ninja_deps` ausente, inventario vacío o bajo el mínimo, traza de otro
árbol) y el resumen dice qué **no** cubre.

Las lecturas las junta un `log stream` abierto **antes** del comando, no un `log show` después: `log show`
entrega los reportes del sandbox con minutos de retraso y perdía casi todos (0 a 5 de 29; con 400 procesos
cortos, 89 a 225), mientras que el stream los ve a los 2 s. Una lectura centinela (`head` sobre `.git`, bajo el
mismo perfil, repetida hasta verla) confirma que el stream ve antes de arrancar la suite, y otra después
confirma que ya entregó todo lo del comando; las centinelas no cuentan como lecturas de la celda, y sólo es
centinela la lectura que coincide en pid, proceso `head` y ruta `.git` (un pid solo se reutiliza). El perfil
no reporta lo que no puede ser una lectura trackeada (`.git/` y las carpetas ignoradas: `build`, `.cxx`, `.gradle`...):
sobre la suite entera baja los eventos de ~19800 a ~4500 con las mismas 1372 lecturas trackeadas. Sigue siendo
`file-read*`: con `file-read-data` solo, el stream pierde la lectura de varios archivos que hace el ejecutable de test. Sin
centinela dentro del límite, con el stream muerto antes que el comando o con el árbol cambiado, no hay traza (rc 1,
con el motivo). Con el aviso de mensajes perdidos tampoco, pero el comando anduvo: rc 4 (el del comando, si falló), y
`gate.sh` da la celda por «suite verde, sin auditar»: no atesta, no borra la entrada vigente, no repite la suite y sale != 0. `log stream` puede perder alguna lectura sin avisar (medido: 392 a 400 de 400),
y el resumen lo declara en NO CUBRE. `log stream` muere siempre, también con TERM, INT o HUP; un KILL directo a
`affected-gates.py` lo deja huérfano, y por eso `gate.sh` mata a los descendientes del paso.

**Los tests.** `python3 scripts/test-affected-gates.py [Clase.test]` usa un banco de 32 PR reales
(`affected-gates-banco.json`, sin red); `AFFECTED_GATES=<copia>` lo apunta a otro script. Tarda de 2 a 5 min con
la máquina cargada. `mutate-affected-gates.py` corre cada mutante sobre una copia y exige rojo con el test que
lo caza; si el ancla no está, es error del corredor. Fuera de macOS informa aparte los mutantes «no evaluables acá»
(todos sus tests se saltearon, con tope contra los marcados `darwin`). `TestPerfilDeTraza` (corre en Linux) exige que
ningún archivo trackeado del repo caiga bajo una exclusión del perfil de `--trazar`, derivadas del código.

## El CI por celda (REQ-074)

`ci.yml` decide por celda desde S5: cada job requerido se saltea sólo con un `false` explícito de su celda (`!cancelled()
&& needs.changes.outputs.<celda> != 'false'`), de modo que un `changes` caído hace correr todo, y `gate-final` bloquea.

- **`changes` → `celdas`.** Sin `continue-on-error`: corre `affected-gates.py` sobre el rango y publica las 8 celdas,
  `filtro`, `release`, `ios-en-runner` y `toca-atestacion`. Los datos del evento entran por `env:`. La guarda de AC-074.1
  está en el `run:` y no en Python porque un filtro roto no puede decidir sobre su propio cambio: si el diff toca
  `affected-gates.py`, `gate-final.py` o `gate-attestation.py`, o la base no es un sha, o no hay merge-base, salen las 8
  celdas y `filtro=guarda` y no se ejecuta ninguno. `gate-final.py` toma cualquier `filtro` distinto de `decidido` como
  «todas»; el resumen del paso dice en claro que hubo guarda. Si el filtro corre, su salida va a un archivo,
  `gate-final.py salidas` la traduce y el paso exige exactamente las 10 líneas esperadas antes de agregarlas a
  `$GITHUB_OUTPUT` de una vez, con las dos propias: nada a medias ni una ruta con salto de línea que inyecte una clave.
  `ios-en-runner` es `false` sólo en un `pull_request` con el filtro `decidido`: `ios` queda `skipped` (pendiente) y corre
  en el push a master, con guarda o sin decisión. `toca-atestacion` dice si el diff toca `.github/local-gate.json`
  (`true` también si no se pudo leer el diff).
  En un `push` el paso llama a `gate-final.py salidas-push` en lugar del filtro del rango (AC-074.9): la base de cada celda
  es su último ancestro first-parent de `HEAD^` con el job en `success` (tope 30; `gate-attestation.py bases-verdes`), y la
  guarda y el filtro corren sobre `base..HEAD` por cada base distinta. Salen además `base-<celda>=` (sha o vacío), `filtro=guarda`
  es válido sólo ahí, y `changes` declara `permissions: {actions: read, contents: read}` y recibe `GH_TOKEN` sólo en un push.
  `gate-final` lee las bases: una celda no afectada es `corrida` en su base (sha corto), y el resumen de un push lista las no
  probadas; sin base legible, «no se sabe».
- **`lints`.** Un paso por lint, cada `--self-test` antes. Contiene todo `gate_guardrails`, los 14 de la lista
  cerrada de `affected-gates.py`, y los tests de `test-touches-native.sh`, `affected-gates`, `gate-final` y
  `test-attestation.sh` y los mutantes del filtro y de `gate-final`. En Linux los mutantes de `--trazar` de
  `mutate-affected-gates.py` no se pueden evaluar (sus tests, de macOS por `log stream` y `sandbox-exec`, se saltean):
  se informan aparte como «no evaluables acá», con su cuenta y su motivo, ni rojos ni sobrevivientes; en macOS un
  test salteado sigue siendo un sobreviviente, y un tope exige que lo no evaluable sea exactamente lo marcado
  `skipUnless(... "darwin")` en `test-affected-gates.py`. `check-no-ui-in-library.sh` no está: resuelve el classpath
  con Gradle (JDK, SDK de Android, NDK) y es un paso de `build`, su celda en la tabla; `test-gate-final.py` nombra la
  excepción y comprueba que el paso siga ahí. `cpp-tests` ya no tiene copias de los lints (D102): `test-gate-final.py`
  exige que sólo conserve la suite, el bloque de 32 bits, `check-time-dependence.sh` y el self-test del diff del artefacto.
- **`windows-cross`.** La imagen sale de `windows-cross/build-image.sh` (base por digest) y `gate.sh --only
  windows-cross` corre adentro con el uid del runner, `HOME` escribible y `safe.directory` acotado al repo. El
  resumen cuenta objetos y símbolos globales `T` de la DLL (`nm -g`, el método de la referencia de la Mac: 6077) para
  compararlos a mano; los exports JNI (`objdump -p`, 676) van aparte, con su nombre.
- **`gate-final`.** Espera a todos los demás jobs (`always()`) y es el check que bloquea: rc 1 si una celda exigible falta,
  si cualquier celda corrió y terminó en `failure` o `cancelled` (pendible o no), si `changes` no terminó en `success` o si la
  cabeza del PR es de otro repo y su diff toca `local-gate.json`. Un job nuevo va en su `needs`.
- **Atestada en `changes`.** El paso `atestadas` de `changes` corre `gate-attestation.py verificar` por `build`,
  `cpp-tests-macos` e `ios`, sólo en un `pull_request` de este repo con el filtro `decidido`, y publica
  `atestada-<celda>` (`true` sólo con rc 0; lo que imprime va a un archivo, no al log); el `if:` de `build` y
  `cpp-tests-macos` lo lee y un job ya atestado queda `skipped`, sin esperar runner (el de `ios` lee `ios-en-runner`). `gate-final.py` lee los mismos
  outputs para explicar el `skipped`. `ios` también compila `compileIosMainKotlinMetadata` (AC-074.12).
- **Cómo se prueba.** `test-gate-final.py` lee `ci.yml` con un parser de indentación y corre el `run:` de `celdas`
  y el de `atestadas` contra un `gate-attestation.py` de mentira, y contra repos descartables: diff de prosa, filtro roto tocado, `gate-attestation.py` tocado, `local-gate.json` tocado, los G/W/T de S5 de punta a punta, base inexistente o adelantada, renombre y borrado
  del filtro, filtro con rc 3 o con salida vacía, ruta con salto de línea y salida de `gate-final` fuera de
  vocabulario. `mutate-gate-final.py` muta `ci.yml` (guarda por guarda) y exige rojo.
- **`check-dep-pins.py` y los workflows.** Tres claves, sobre **todos** los workflows y no sólo `ci.yml` (cero
  workflows es rojo): `ci-persist-credentials` (todo checkout, haya o no escritura), `ci-pull-request-target` y
  `ci-inyeccion` (lista blanca, fail-closed). Todo `${{` vive bajo un padre `env:`, `with:`, `outputs:` o `concurrency:`
  (`concurrency:` es un padre seguro) o en una clave `if:`, `group:` o `runs-on:`. `with:` no vale para `script`, `args`,
  `entrypoint`, `command`, `cmd`, `run` ni `shell`; una expresión en `shell:` o en `BASH_ENV`, `ENV` y afines es rojo,
  también bajo `env:`. Adentro de un escalar (un `run: |`, aunque imite esas claves) o en cualquier otro sitio cuenta
  como un `run:` y sólo admite `github.event_name` y `github.sha`; un comentario fuera de todo escalar no se interpola.
  La excepción del paso `filter` de `changes` (tres expresiones exactas) sigue declarada aunque el paso ya no exista. No es un parser de YAML: es un recorrido
  por indentación y lo que no entiende es rojo: anclas, alias, `<<:`, claves entre comillas, un `$` o `{` armado por
  escape o por continuación de línea, y los saltos U+2028, U+2029 y U+0085. Que ningún job suba de `contents: read`
  ya lo cubre `permissions`.

## El release: «probada para un release» (REQ-074 S4)

Antes de crear el tag y antes de publicar hay que probar que el commit S (el merge commit del PR de release, o el que
apunta el tag) está probado en las ocho celdas. Es **una** función pura, `probada_para_release`
(`gate-attestation.py`), que usan el corte, el publish, `gate-final` y `--estado`: no lee git ni red, sus fuentes de
atestación le llegan ya leídas. La definición normativa está en la spec; el camino del mantenedor, en
[`docs/release.md`](../release.md).

| subcomando | qué hace | rc |
|---|---|---|
| `probada --sha S --jobs F [--tag T] [--resumen F]` | las ocho celdas de S; stdout TSV `celda\tok\|no\tclase\tfuente\tmotivo`, stderr la negativa con los comandos | 0 las ocho; 1 alguna no; 2 uso; 3 interno |
| `probada-pr --jobs F` | lo mismo con una sola fuente, el árbol del checkout (el PR de release, para `gate-final`) | ídem |
| `jobs-del-run --sha S --salida F` | el run `push` de `ci.yml` sobre S por `gh` (sólo GET, paginado completo, `total_count` comprobado); deja `{sha, run_id, run_number, jobs, hay_fallido}` | 0 terminó; 10 todavía no o API ilegible; 11 negativa definitiva |
| `bases-verdes SHA...` | por celda, el primero de hasta 30 commits cuyo run `push` de master tiene ese job en `success` (último intento, `filter=latest`); TSV `celda\tsha\|-` | 0; 2 uso; 3 API ilegible |
| `pr-de-release` | `corte=false`, o `corte=true`, `sha=` y `pr=` (apto para `$GITHUB_OUTPUT`) | 0; 1 si son más de uno, no sale de la rama de release-please de este repo o la API no se leyó |
| `tag-apunta --tag T --sha S` | el tag, dereferenciado, apunta a S y es `v` + la `version=` de `gradle.properties` de S | 0; 1 con los comandos para borrar el release y el tag |

Las reglas, y por qué:

- **Linux** (`lints`, `cpp-tests`, `cpp-tests-asan`, `cpp-tests-tsan`): su job en el run `push` de S en `success`.
  Un job ausente, sin terminar o en otra conclusión no prueba. **Las locales** (`build`, `ios`, `cpp-tests-macos`,
  `windows-cross`): una entrada vigente en el árbol de S, en `origin/master` o en `origin/atestacion/<S>`; vale la
  primera que la pruebe, celda por celda, y no se lee la siguiente fuente si ya están todas. La rama tiene que
  descender de S y diferir de él sólo en `.github/local-gate.json`, como archivo regular.
- Para una celda local, el job de CI de S en `cancelled` o `skipped` no suma ni resta (la celda se atestó acá y el
  CI la salteó, o se canceló); `failure` u otra conclusión **bloquea** aunque haya entrada vigente.
- `cpp-tests-macos` sin `sf3` bien formado no prueba para un release: lo que depende de ese recurso no se corrió. La
  regla vieja de «0 salteados» salió; los tests salteados por recurso ausente se nombran en el motivo y no bloquean.
- Todo lo que no se puede leer (clon shallow, HEAD distinto de S, índice sucio, S que no es ancestro de
  `origin/master`, jobs de otro sha) es una negativa de las ocho celdas, nunca una prueba. Un S sin el filtro ni el
  script por celda es anterior a REQ-074 y «no tiene salida». Lo ajeno que imprime pasa por `_seguro` (lista blanca).
- `jobs-del-run` toma el run de mayor `run_number` del evento `push` en `master` y sus jobs en la última ejecución.
  Una celda de Linux sin `success` o una local en `failure` es rc 11 en cuanto se ve, sin esperar al resto.
  `wait-for-ci.sh` sólo hace el bucle (30 s, techo `WAIT_CEILING_SECONDS` = 2700) y sale 1 con todo lo que no sea 0.
- `gate-final.py` agrega a su resumen, sin decidir, lo que dice `probada-pr` cuando el filtro decidió y `release=true`.

Los workflows (`release-please.yml`, `publish.yml`) tienen un job `verificar` de lectura que corre estas piezas y un
job que escribe que depende de él; se prueban con `test-gate-attestation.py` (respuestas grabadas de la API) y los
mutantes de `mutate-gate-attestation.py`.

## Tiempo real

### `check-rt-safety.py` (WD-1.1)

Camina el call-graph del callback de audio y falla por logging, allocation, un lock que bloquee o
`shared_ptr`. `--graph` imprime lo alcanzado. Dos salidas legítimas: `// RT-SAFE-ALLOW: razón` para lo
inofensivo, y `rt-safety-baseline.txt` para deuda con dueño.

Tiene un **segundo trinquete, sobre la cobertura**: `rt-coverage-baseline.txt` declara *qué* funciones alcanza
el walker y falla si el conjunto cambia en cualquier dirección (`--update-coverage`). Existe porque la
cobertura se encoge sola: un método nuevo con un nombre común vuelve ambigua una llamada, el walker deja de
seguirla y todo lo que había detrás desaparece del análisis sin que nada falle. La salida es renombrar el
método, no redeclarar la cobertura.

## Esperas en los tests

### `check-test-waits.py` (REQ-002)

Toda espera cruda en un test está **clasificada**, no detectada por su forma (una forma se evade sin querer).
Cada `sleep_for` es una de cuatro cosas:

| clase | qué es | cómo se escribe |
|---|---|---|
| `polling` | bucle con deadline | lo reconoce solo |
| `estimulo` | la duración **es** el experimento: jitter, intervalo, forzar un orden | `// WAIT-OK: razón` |
| `presencia` | espera y después afirma | `wma_test::waitUntil` |
| `ausencia` | espera a que algo **no** pase | `wma_test::sleepFixed` |

Una espera de presencia no se arregla agrandando el sleep: alcanza en la máquina de desarrollo y se queda
corta en el runner. Por qué sincronizar con una duración y afirmar después está prohibido:
[motor-cpp.md](motor-cpp.md).

### `check-time-dependence.sh`

Corre la suite con las esperas **ciegas** colapsadas (`WMA_TEST_WAIT_SCALE=0`) y dice qué test cambia de
veredicto. Lo corre el job `cpp-tests` de ubuntu, no `gate.sh`.

**No carga la máquina a propósito, y está medido.** La contención no reproduce esta clase de bug: 40 quemadores
sobre 10 núcleos dieron 0/10; `taskpolicy -c background` más carga, 1/10, y fue un timeout. Un
`sleep_for(120ms)` es tiempo absoluto, y un render lento le da *más* margen. Colapsar la espera: 10/10 en 2 s.

Cubre **una** clase. No ve una espera *por condición* que se vuelve inalcanzable, ni las esperas de ausencia
(darían un falso verde). El script lo imprime.

**Qué re-corre (MINI-057).** Hasta su primera llamada a `sleepFixed`, un test hace lo mismo a escala 1 que a 0,
así que sólo los que llegaron a `sleepFixed` pueden cambiar de veredicto. Con `WMA_TEST_WAIT_TRACE=<dir>`,
`sleepFixed` deja un archivo vacío por test (nombre gtest con percent-encoding, `tests/support/TestWait.h`) y
**aborta** si no puede escribirlo o no hay test en curso: una traza perdida en silencio daría verde por ceguera.

- `run-cpp-tests.sh` es el dueño de `$BUILD/wait-trace/`: la vacía antes del build, sella el árbol (tree-id con
  índice temporal) antes del build y lo re-sella tras ctest, y escribe el `MANIFEST` (`tree`, `tests`, `traced`)
  sólo si ctest dio rc 0, no hubo filtros (`-R -E -L -I -F -N -U ...` en `"$@"`) y los dos sellos coinciden.
- El detector, por defecto, exige el `MANIFEST` con el sello actual y la cuenta de trazas igual a la del
  directorio. Lee `ctest --show-only=json-v1` y mapea cada test de ctest por el `--gtest_filter=` de su comando
  (el nombre que registra ctest es otro: pretty, sin `DISABLED_`, `#GetParam()=…`), y elige por **número** con
  `-I`. Un nombre puede ser varios tests de ctest (el mismo `.cpp` en dos binarios): se corren todos y la
  afirmación es «corridos == números elegidos»; imprime ambas cantidades. `-j` como `run-cpp-tests.sh`
  (`CTEST_JOBS`; si no, `nproc`; si no, `sysctl -n hw.ncpu`; si no, 4).
- **Falla cerrado:** sin `MANIFEST`, de otro árbol, con la cuenta rota, un nombre que ctest no registra, una
  numeración de `ctest -N` que no cuadra con json-v1 o sin `python3`, corre la suite **entera** y dice el
  motivo. `--full` fuerza eso (push a master).
- **exit 3**: traza ciega (`MANIFEST` válido pero sin el probe positivo en la traza; no cae a la suite entera,
  porque taparía justo eso), ctest sin resumen legible, o corridos ≠ elegidos. El self-test corre **sin** la
  variable, así que el probe de la traza no es una tautología.
- **Invariante (D4):** hoy las llamadas a `sleepFixed` son incondicionales en su camino. Un `sleepFixed`
  detrás de una condición que a escala 1 no se cumple escapa a la traza en el PR; lo cubre sólo el barrido
  completo de master. Quien lo agregue así rompe el atajo a sabiendas.
- **Windows (D22):** `run-cpp-tests.ps1` no exporta `WMA_TEST_WAIT_TRACE` ni escribe `MANIFEST` (el detector no
  corre allí), así que `sleepFixed` no escribe nada. Windows compila y corre a `-O0` (D29). MinGW a `-O1` se
  midió una sola vez en D22 (0 warnings en 262 TUs y la DLL) y ningún gate lo cubre hoy (seguimiento de D29).

## Portabilidad y Windows (REQ-061)

### `check-cpp-portability.sh` (WA-0.4, AC-061.7)

- Regla 1: `jni.h` / `android/` fuera de su capa.
- Regla 2: una API sólo-POSIX o sólo-Windows fuera de su capa (`platform/`, el backend de su plataforma,
  `usb/`, `jni/`), por header **y** por símbolo suelto medido (`lstat`, `link(`, `O_NOFOLLOW`…). Los símbolos
  hacen falta porque viven en headers que MinGW sí tiene, así que un lint de headers no los ve. Comentarios y
  strings se ignoran.

Dos baselines, trinquetes en las dos direcciones y hoy vacíos: `cpp-portability-baseline.txt` (`ruta|API`) y
`windows-cross/baseline.txt` (fuentes cuyo objeto no compila para Windows). Nunca se agrega una entrada para
acallar un rojo.

### `check-windows-not-run.py` (AC-061.1)

Lo que no corre en Windows se declara, no se esconde. El listado `tests/windows-not-run.txt` lleva
`Suite.Test | razón` (test POSIX por naturaleza: `WMA_WINDOWS_NOT_RUN("razón")`, `tests/support/WindowsNotRun.h`)
y estas secciones, todas con razón y trinquete en las dos direcciones:

| sección | qué declara |
|---|---|
| `variante` | un cuerpo de TEST con un `#if` de plataforma |
| `ambiente` | el prefijo exacto de un skip de ambiente |
| `solo-windows` | test que sólo existe en Windows |
| `deshabilitado` | TEST con prefijo `DISABLED_` |
| `posix-solo \| target \| Suite.Test \| razón` | se compila en POSIX y no en Windows |
| `cmake \| ruta \| construcción \| razón` | hallazgo en CMake (ver abajo) |
| `fuera \| ruta \| condición \| razón` | todo `#if` de plataforma fuera de los cuerpos de TEST, sin números de línea; N apariciones = N entradas |

Son **tres partes**, y cada una ve una cosa distinta:

1. **Diff de registro** (`windows-cross/check.py`, abajo): la verdad. Qué tests se compilan en cada lado, por `nm`.
2. **Estática** (`python3 scripts/check-windows-not-run.py`, en `gate.sh`, CI y `run-cpp-tests.sh`, con su
   `--self-test` antes): lo que (1) no ve porque el TEST sí se registra pero queda vacío o filtrado.
   - Fuentes: ningún TEST/INSTANTIATE bajo un `#if` de plataforma/compilador (`_WIN32`, `__APPLE__`, `__GNUC__`,
     `__clang__`, `_POSIX_*`, `GTEST_OS_*`…), ningún `#if` así en un cuerpo sin declarar (`variante`) ni fuera de
     los cuerpos sin declarar (`fuera`).
   - CMake (los CMakeLists de tests y los `.cmake` que incluyen, `thirdparty/googletest.cmake` incluido;
     paréntesis balanceados): bajo un `if()` de plataforma o de compilador (`WIN32`, `UNIX`, `APPLE`, `MINGW`,
     `MSVC`, `CMAKE_SYSTEM_*`, `CMAKE_HOST_*`, `CMAKE_*_COMPILER*`, `ENV{MSYSTEM}`), todo `return()`, target,
     `list(FILTER|REMOVE_*)`, fuente de test, definición (`target_compile_definitions`, `add_definitions`, `-D`)
     o propiedad (`set_*_properties`, `TIMEOUT`); en cualquier lado, un genex con `PLATFORM_ID`/`*_COMPILER_ID`,
     un `${WIN32}`, y `DISABLED`/`TEST_FILTER`/`EXTRA_ARGS`/`SKIP_REGULAR_EXPRESSION`/`WILL_FAIL`/
     `EXCLUDE_FROM_ALL` sobre algo que ctest registra. Cada hallazgo se declara `cmake | ruta | clave | razón`.
   - **Límite:** es una lista de construcciones. Lo que se le escape lo caza (1) si saca el TEST, y **nadie** si
     lo deja registrado y lo vacía por una variable que el parser no sigue (`set(X ${Y})`).
3. **Resultados** (`--results DIR --build-dir BUILD`, lo corre `run-cpp-tests.ps1` en Windows): cada test que
   lista cada exe de la suite (`<exe> --gtest_list_tests`; suites parametrizadas y typed incluidas) tiene su XML
   (sin XML = ctest no lo corrió: `-E`, `TEST_FILTER`, `DISABLED`), ningún `<failure>` aunque ctest haya salido
   0, y todo skip declarado (marcador contra el listado, ambiente por prefijo, sin mensaje = rojo). `--partial`
   (`-Filter`/`-Fast`) tolera los registrados sin XML; un `<failure>` sigue rojo. Si Smart App Control no deja
   ejecutar un exe para listarlo, es rojo.
   - **Todo es por target.** El XML de `gtest-xml/<target>/` ata cada test a su exe: `looper_tests` y
     `looper_tests_dense` registraban los mismos 207 nombres al medirlo, y un conjunto global dejaba que el XML
     de uno tapara al otro. Un test registrado por un exe necesita **su** XML en **su** directorio; el skip del
     listado se compara por target (corre en uno y se saltea en otro = rojo).
   - También rojo: un `*_include.cmake` sin `TEST_XML_OUTPUT_DIR` (o que no termina en el nombre del target) y,
     en la estática, un `gtest_discover_tests` directo fuera de `function(wma_gtest_discover_tests)` (se
     declara como `cmake`).

El inventario `fuera` obliga a declarar cada `#if` de plataforma fuera de un cuerpo, pero no juzga si la razón
es cierta: que no cambie lo que el test afirma se revisa a mano.

### `windows-cross/check.py`

`gate.sh --only windows-cross`. En la Mac usa Homebrew; si no, un contenedor Fedora (`build-image.sh`).

- **(a)** Compila los objetos de `desktop/` y de la suite de host para Windows (MinGW-w64, Debug, `-Werror`),
  con baseline-trinquete sobre fuentes (`windows-cross/baseline.txt`).
- **(b)** Compila la suite POSIX con el compilador nativo del host (Mac: el de Xcode; contenedor: `gcc-c++`,
  pineado en `toolchain-pins.json`) en `build/windows-cross/<prefijo>/tests-posix`, y compara con `nm` las
  clases `<Suite>_<Test>_Test::TestBody` que define cada target de test (TEST_P y plantillas de TYPED_TEST
  incluidas; el espacio de nombres y los argumentos de plantilla se descartan): POSIX − Windows == `posix-solo`
  y Windows − POSIX == `solo-windows`, por target. Un target que el host no construye es «no verificable en
  este host» (se informa, en verde).
- **(c)** Compila la DLL Release de `desktop/` (`--dll`: `-O3`, `-Werror`, `-static`) y corre
  `check-jni-symbols.py --pe/--imports` sobre ella.

**No ve:** un `INSTANTIATE_TEST_SUITE_P` que sólo existe en un lado (la clase del TEST_P está en los dos; lo
caza la estática), ni nada que cambie sin cambiar la lista de clases (eso es el `--results` de Windows), ni
corre nada.

Una fuente de tests que no compila para Windows (en el baseline) no frena el diff: se excluyen sus objetos de
los dos lados (sus clases no se cuentan en ninguno) y se informa cuál; un target de test sin ningún objeto vivo
es rojo. TYPED_TEST_P (`gtest_suite_<S>_::<N><T>::TestBody()`) se mapea a `S_N_Test`. Los nombres se juntan,
nunca se parten por `_`: el árbol tiene tests con `_` y ninguna suite con `_` (`Suite_With_Underscores` está en
el self-test). En la Mac el diff usa `nm` + `c++filt` de Xcode; se midió el 2026-11-25 (lo único distinto es lo
declarado).

### `gate-windows.ps1`

El gate **local** de la PC Windows (MSYS2 UCRT64), PowerShell 5.1. No atesta, no baja nada y no escribe en el
árbol: lo compara por contenido antes y después (`git status --porcelain=v1 --untracked-files=all`, hash de
`git diff HEAD --binary` y de cada untracked). La suite escribe en `audio/src/main/cpp/tests/build` (declarado) y
en `.../tests/.deps/googletest-build` (no declarable: `.deps` está ignorado entero y preexiste, así que el
chequeo no ve lo de adentro). Los untracked se leen como UTF-8: PowerShell 5.1 usa OEM y un `diseño.md` rompía
el snapshot. Tiene `-SelfTest`. **Límite:** una escritura dentro de un directorio ignorado preexistente no se ve.

Pasos:

| paso | qué hace |
|---|---|
| `pin` | el GCC es el de `toolchain-pins.json` (lógica compartida en `windows-toolchain.ps1` con `run-cpp-tests.ps1`) |
| `lint` | los lints |
| `suite` | `run-cpp-tests.ps1 -Offline -TimeoutSec 180` (ctest con timeout por test) |
| `dll` | build Release en `%LOCALAPPDATA%\Temp\wma-gate-windows`, `--pe`/`--imports` |
| `jvm` | `System.loadLibrary` + `nativeIsEngineInitialized()==false` con PATH reducido; `-SkipJvm` lo salta, deja la corrida parcial y lo dice |
| `repo` | el árbol no cambió |

Fija `SetErrorMode` antes de lanzar hijos: un crash o `abort()` vuelve solo, sin diálogo de WER. `-Only <paso>`
sirve para iterar y no cuenta como corrida completa.

`run-cpp-tests.ps1 -Offline` configura sin red y sale 2 con mensaje si falta googletest o si su `HEAD` no es el
SHA de `thirdparty/googletest.cmake` (se lee de ahí): sin ese chequeo, un bump correría en verde contra el
checkout viejo. googletest se actualiza fuera del gate, sin `-Offline`.

## JNI

Las tres preguntas (símbolo, firma, ejecución) y su gate: `audio/src/main/cpp/jni/CLAUDE.md`. La ruta del bridge
Kotlin que leen `check-jni-symbols`, `check-jni-signatures` y `check-doc-counts` es **una** constante:
`jni_bridge_source.py` (el source set, REQ-055 S1).

- **`check-jni-signatures.py` (REQ-025):** la firma del cruce JNI. Lo sostiene su guarda de completitud: si el
  parser abarca menos prototipos de los que hay en el árbol, falla. Sin baseline: nació en cero desajustes.
- **`check-jni-symbols.py` (MINI-001):** sólo nombres contra el `.so`. Para la DLL (REQ-061): `--pe DLL` exige
  exports == `external fun` menos USB y menos el benchmark de Oboe (REQ-061 D12: regiones `#if WMA_JNI_USB`,
  `jni_usb.cpp`, `jni_benchmark.cpp`, restados por archivo), más `JNI_OnLoad`/`JNI_OnUnload`, sin stubs. No hay
  `.def` ni `--export-all-symbols`: salen sólo los `JNIEXPORT`. `--imports DLL` exige que la DLL importe sólo
  `KERNEL32.dll` y `api-ms-win-crt-*`: un runtime que no viaja dentro, como `libwinpthread-1.dll`, es rojo.
  Ambos leen `objdump -p` (`--objdump X` o `$OBJDUMP`).
- **`check-jni-results.py` (REQ-045):** ninguna `JNIEXPORT` descarta un `WmaResult`.
- **`check-jni-preinit.py` (REQ-045):** una configuración llamada antes del init no se pierde muda.
- **`check-jni-usb-access.py` (MINI-042):** cada `JNIEXPORT` entra al `LibusbBackend` por el accesor con el
  alcance que le toca. Es lint porque ningún test de host lo ve: el arnés compila un backend vacío.

## Build y release

### `check-release-flags.py` (MINI-036)

Las flags **efectivas** del `.so` de `assembleRelease` en las 4 ABIs: `-O3`, FP seguras, `-ftree-vectorize`,
`-flto=thin` y `-g` en cada objeto, con la semántica del driver (gana la última: un `-fno-lto` al final anula);
sin `-ffinite-math-only` ni lo que lo implique (`-ffast-math`, `-ffp-model=*`); link LTO a `-O3`; la copia sin
strip con `.symtab/.debug_info/.debug_line` y el `.so` del AAR sin `.debug_*`, leídos con `readelf`. Le pregunta
a ninja (`-n`) si el `.so` está al día. Corre después de assemble-release.

**No lee el CMakeLists, y ese es el punto.** El CMakeLists pedía "Release", AGP construía RelWithDebInfo, y todo
salió a `-O2` sin LTO hasta MINI-036. El lint lee el `build.ninja` que produjo el `.so` **empaquetado**, atado
por contenido, porque `.cxx/` acumula un hash por configuración.

### `build-ios.sh`

`gate.sh` lo corre suelto y antes de Gradle, y no es redundante: el porqué está en el comentario de
`KmpNativeConventionPlugin.kt`.

## Dependencias y publicación

- **`check-dep-pins.py` (REQ-047 S4):** un lugar por pin: googletest, NDK/CMake del SDK, `java-version`, el
  Xcode del CI (aplicado por `ci-select-xcode.sh` en todo job de macOS) y el SHA+tag de cada action. Reglas de
  los workflows: ver «El CI por celda».
- **`diff-published-artifact.py --self-test` (REQ-047 S4, 4.10):** el instrumento de AC-047.2 puede fallar, y el
  self-test lo prueba. El diff real contra el registro no es gate (necesita publish y credencial): lo corre la
  etapa que toca lo publicado.

## Llamadores, carga y conteos

### `check-mechanism-callers.py` (REQ-013)

Falla si una función de producción tiene sus **únicos** llamadores en tests. Nació porque REQ-012 entregó un
mecanismo verificado que nadie llamaba. El baseline lleva categoría y razón por entrada (sin razón falla). El
reparto por categoría se deriva, no se escribe:

```bash
grep -v '^#' scripts/mechanism-callers-baseline.txt | grep -v '^$' | sed 's/ | .*//' | awk -F'::' '{print $NF}' | sort | uniq -c
```

**No es** detector de código muerto (si no la llama nadie, no se reporta) y no ve el hueco del JNI. Tiene un
falso negativo medido: nombres simples con homónimos en producción quedan tapados (`reset` tenía ~96
definiciones y había 117 nombres tapados al medirlo). La salida es renombrar.

### `check-tsf-load-alloc.py` (REQ-048 S5, D12)

Todo `TSF_MALLOC`/`TSF_REALLOC` de `tsf.h` vive en `tsf_budget_malloc`/`tsf_budget_realloc` o en una función de
`OUTSIDE_LOAD` (copia, voces, canales; por nombre, no por línea). Una reserva de la carga fuera del envoltorio
no la ve ningún límite. Trinquete en las dos direcciones.

### `check-doc-counts.py` (REQ-021) y `check-doc-links.py`

`check-doc-counts.py` escribe la tabla «Conteos medidos» del `CLAUDE.md` raíz. Lee el bloque entre sus marcas
`BEGIN/END conteos-medidos`: no lo muevas de archivo. Por qué los conteos los escribe un script:
[conteos-que-envejecen.md](conteos-que-envejecen.md).

`check-doc-links.py`: los enlaces relativos y las rutas en backticks (`docs/`, `scripts/`, `audio/`, `harness/`,
`.github/`) de los docs vigentes existen en `git ls-files`. No mira los marcados «Histórico — congelado» /
«Propuesta previa» ni la correspondencia (`docs/engine/`, `docs/tuner/`); el alcance y las salidas de build
exceptuadas están en el script.

## Los lints de una línea

| lint | origen | qué vigila |
|---|---|---|
| `check-literal-rate.py` | REQ-006.4 | ningún subsistema se prepara con un sample rate literal |
| `check-ituner-implementations.py` | MINI-004 | `TunerContractTest` ejerce toda implementación de `ITuner`: un test paramétrico sólo protege a las que alguien registró |
| `check-no-ui-in-library.sh` | WA-5.5 | ver `harness/CLAUDE.md` |

## Otros scripts

- **`c-api-gap.py` (WA-2.6):** gap C API vs JNI más delegación. Imprime;
  [kmp/c_api_coverage.md](../kmp/c_api_coverage.md) se actualiza a mano con esa salida.
- **`gen-fuzz-seeds.py` (REQ-048 S3):** el corpus semilla del fuzzer del camino del motor
  (`audio/src/main/cpp/tests/fuzz/`). Lo corren el build de la suite de host (`FuzzSeedCorpus` lo re-ejecuta) y
  `.github/workflows/fuzz.yml`, que es manual, no requerido, y donde viven los flags. Local: Apple clang no trae
  libFuzzer; el LLVM de Homebrew sí, y con LSan anda en macOS. Un font hostil nuevo entra a `testdata/hostile/`
  y es semilla sólo; uno que todavía tumba al motor va a `testdata/hostile/pending/`, que nadie corre.
- Los del corpus y del afinador: `audio/src/main/cpp/analysis/CLAUDE.md`. `sf-delta-host.py`:
  `audio/src/main/cpp/engines/CLAUDE.md`. `regen-golden.sh`: `audio/src/main/cpp/effects/CLAUDE.md`.
