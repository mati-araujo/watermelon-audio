# Motor C++ — tiempo real, portabilidad y la suite de host

Las reglas cortas para un agente viven en
[`audio/src/main/cpp/CLAUDE.md`](../../audio/src/main/cpp/CLAUDE.md). Acá va el porqué de cada una, lo que
pasó para que existan y lo que se midió. Los números son de cuando se midieron; lo vigente lo dice el código.

## El audio thread

```mermaid
flowchart LR
  subgraph RT["Threads RT — sin locks, sin alloc, sin log"]
    OUT["onAudioReady<br/>(salida)"] --> RST["EffectChain::reset / Effect::reset"]
    OUT --> Q["cola lock-free"] --> VM["VoiceManager::handleNoteOn/Off/ParamChange"]
    IN["InputNode::processInputBlock<br/>(stream de entrada de Oboe)"]
  end
  subgraph CTRL["Thread de control"]
    UI["setters / UI"] -- "std::atomic + smoothing" --> OUT
    CNT["lee wma::RtCounter"]
  end
  OUT -. "fetch_add relajado" .-> CNT
  OUT -. "jamás" .-> K["Kotlin ✗"]
```

El callback de audio tiene un deadline de unos pocos milisegundos y no puede bloquearse: un mutex tomado por
otro thread, una reserva de memoria o un log pueden tardar lo que quieran, y el resultado es un click. Por eso
es 100 % lock-free. El estado que comparte con la UI va en `std::atomic`, con smoothing para no producir
*zipper noise*, y `incrementStateVersion()` avisa a quien observa que algo cambió.

El thread RT **jamás** entra a Kotlin: el GC de Kotlin/Native no es RT-safe. El estado sale por polling o
colas lock-free.

### Lo que encontró el lint

`scripts/check-rt-safety.py` (WD-1.1; detalle en [lints.md](lints.md)) camina el call-graph del callback. La
primera vez que corrió, el callback violaba estas reglas en **65 lugares**. Dos sobrevivían a `NDEBUG` porque
llamaban a `wma::logMessage` directo en vez de usar los macros `LOGI/LOGW`, que sí se compilan afuera en
release. Lo que se aprendió para no reintroducirlas:

- **No se loguea en el callback**, ni "periódicamente" ni "sólo en debug". Los bloques `WMA_AUDIT` que había
  eran un defecto, no un precedente. Para observar está `wma::RtCounter` (`platform/RtCounter.h`): un
  `fetch_add` relajado que se lee desde el thread de control.
- **Hay más RT del que parece.** `EffectChain::reset()` y `Effect::reset()` los despacha `onAudioReady`. Los
  handlers de voces (`VoiceManager::handleNoteOn/Off/ParamChange`) los despacha la cola lock-free desde el
  thread de audio. Y la captura es un **segundo** thread RT: `InputNode::processInputBlock` corre en el thread
  del stream de entrada de Oboe con su propio DSP, y lo que vale para la salida vale ahí.
- **`try_lock` sí, `lock()` no, y ojo con los getters.** `findVocoderIndex()` parecía un getter, pero tomaba
  `chainMutex`, y cuatro setters lo llamaban desde el thread de audio (WD-1.6).
- **El flush de denormales es por thread.** `flushDenormalsRtSafe()` va al principio de cada callback.
  `flushDenormals()` loguea, así que es sólo para el arranque, en el thread de control.

### Un nombre común apaga parte del lint

El walker sigue sólo las llamadas que resuelven a **una** definición. Un segundo `run`, `analyze` o `read` en
cualquier parte del árbol vuelve ambigua una llamada, y todo lo que había detrás sale del análisis con el lint
en verde. Pasó dos veces el 2026-08-19. Desde entonces `scripts/rt-coverage-baseline.txt` fija qué funciones
alcanza el walker: si sale en rojo una función que no tocaste, la salida es renombrar el método nuevo, no
redeclarar la cobertura (que aceptaría el agujero).

## Portabilidad

Todo el motor cross-compila para iOS salvo `jni/`, `usb/`, `OboeBackend`, `LibusbBackend` y
`PlatformAndroid.cpp`. Lo específico de plataforma va detrás de `IAudioBackend` o de `wma::platform`
(`platform/Platform.h`); lo que depende sólo del ISA, en `platform/PlatformIsa.inc`; y un solo archivo nombra
backends concretos, `backends/PlatformBackends.cpp`. `scripts/check-cpp-portability.sh` (WA-0.4) hace fallar
un `jni.h`/`android/` o una API de una sola plataforma fuera de su capa.

**Dos builds a propósito.** El de iOS vive en `ios/CMakeLists.txt`, separado del que maneja AGP. El de AGP es
Android de punta a punta: Oboe, libusb, JNI y flags de linker GNU que el `ld` de Apple rechaza. Unificarlos
obligaría a tocar el build que se publica para Android; separados, ese build queda en riesgo cero.

## Cómo esperan los tests (REQ-002)

Sincronizar con una duración y afirmar después da verde en una máquina ociosa y rojo en un runner con siete
jobs: así se cayó `master` tres veces el 2026-08-20. Por eso hay dos esperas con nombre, en
`tests/support/TestWait.h`:

- `wma_test::waitUntil(pred, techo)`, para esperar a que algo **ocurra**;
- `wma_test::sleepFixed`, para las esperas de **ausencia** (que algo no pase).

Un `sleep_for` crudo declara qué es (`// WAIT-OK: razón`) o `scripts/check-test-waits.py` falla; el polling
con deadline lo reconoce solo. Las cuatro clases, en [lints.md](lints.md).

**Sacar la espera no alcanza.** Al quitar un `sleep` sin poner una condición en su lugar, un test dejó de
matar un mutante que antes mataba 20 contra 0: la espera era la que le daba tiempo al motor de producir lo que
el test afirmaba.

**Un receptor vive más que el motor.** Un receptor registrado en el motor declarado local en el cuerpo de un
test es un use-after-free con abort (medido 5/5; ver el KDoc de `wma_looper_set_event_callback`).

Los tests que miden audio renderizado (nivel, dB, release, clicks) tienen su propia guía: la skill
`medir-dsp`.

## La suite de host

`bash scripts/run-cpp-tests.sh` corre ctest en paralelo: al cambiarlo, el 2026-08-18, la suite pasó de
149,7 s a 20,4 s. `CTEST_JOBS=n` lo baja. El total de tests lo imprime ctest y no se escribe en ningún doc
(REQ-021; por qué, en [conteos-que-envejecen.md](conteos-que-envejecen.md)).

### Nivel de optimización

La suite compila a **`-O1 -g` con asserts vivos** (`Debug`, sin `NDEBUG`), por `WMA_TESTS_OPT` en
`tests/CMakeLists.txt`: vacío = automático, `-DWMA_TESTS_OPT=-O0` para depurar, y un valor explícito siempre
manda. A `-O0`, los tests que miden DSP pagaban de 4 a 12 veces el costo optimizado.

Las excepciones están declaradas y **medidas**, y viven en el mismo `if` de `tests/CMakeLists.txt`. Subirlas a
`-O1` no es un arreglo:

| dónde | nivel | decisión | por qué |
|---|---|---|---|
| Linux (GCC), ASan/UBSan incluidos | `-O1` | — | el default |
| macOS (Apple clang), toda la suite y sus sanitizers | `-O0` | D23 | a `-O1` cambia el veredicto de `SongMix.ABurstOfMixSettersAgainstTheCallbackAllocatesNothingAndStaysInsideThePeriod` (run 43206186559, intento 5: un callback de 10 902 875 ns contra un período de 5 333 333 ns). A `-O0` esa aserción del máximo no se evalúa (`__OPTIMIZE__`), igual que en master |
| Windows (MinGW) | `-O0` | D29 | la suite no se puede verificar desde la PC de desarrollo (App Control bloquea los `.exe`), y a `-O1` activaría skips por `__OPTIMIZE__` (`tests/windows-not-run.txt`) y techos de pared sin medir. Pasarlo a `-O1` es seguimiento |
| TSan | `-O0` | D6 | a `-O1` GCC expande en línea el `memcpy` del payload del anillo SPSC y TSan no ve la carrera (carrera sembrada: 0/5 y 0/300 a `-O1`; run 42942604293). ASan/UBSan sí ven sus mutaciones 5/5 a `-O1` |
| `core_cost_tests`, toda plataforma | `-O0` en todas sus TUs | D20, D25 | ver abajo |

**Tests de macOS que cambian de veredicto a `-O1`:** hoy sólo el de `SongMix` de la tabla. Si aparece otro, se
nombra acá.

### `core_cost_tests`: un binario entero a `-O0` (D20)

El test de costo de la compuerta de envíos (`core/tests/test_soundfont_effects_send.cpp`) mide una proporción
de tiempos, y esa proporción depende de qué copia del código DSP termina en el binario.

- Con GCC 15.2 a `-O1`, la compuerta dio 3,66x contra 1,5x en un intento (run 42971401043).
- Un `-O0` por archivo dentro de `core_tests` (D17, revertido) no alcanzaba: reverb y chorus son `inline`,
  otras TUs a `-O1` del mismo ejecutable emiten su copia COMDAT y GNU ld se queda con la primera (unidades/tsf
  0,32x–0,39x contra ~1,08x).

Por eso vive en su propio target, `core_cost_tests`, con **todas** sus TUs a `-O0` en todas las plataformas: el
test, `tsf_impl.cpp`, `SoundFontManager.cpp` y `Logger.cpp` son fuentes del target, y
`target_compile_options(-O0)` va **último** en la línea (`core/tests/CMakeLists.txt`). Ninguna librería del
repo se linkea (D25: una dependencia nueva a `-O1` falla en el link). gtest queda al nivel de la suite (`-O1`
en Linux; `-O0` en TSan, Windows y macOS), y el test gana el COMDAT por orden de objeto. La excepción de macOS de
D15 (para este test) salió porque el test ya corre aislado a `-O0`; macOS volvió a `-O0` por otro test (D23).
Mezclar niveles en ese binario o agregarle una fuente a `-O1` vuelve a abrir el problema del COMDAT.

### `-Werror` y la versión de GCC

Con `-Werror`, el gate queda atado a warnings que dependen del optimizador y de la versión de GCC del runner,
que no está fijada (al escribir esto, GCC 15.2.0 en `ubuntu-latest`; GCC 16 marca más, por ejemplo
`trebleFreq`). Un rojo así se arregla en el código: un `-Wno-*` apagaría el warning para todo el árbol.

### El detector de reloj

`check-time-dependence.sh` re-corre sólo los tests que esperaron a ciegas, leyendo la traza que
`run-cpp-tests.sh` deja en `tests/build/wait-trace/`. Cómo funciona y su invariante: [lints.md](lints.md).

### Sanitizers

No son opcionales: el CI tiene un job para cada uno y encontraron dos bugs reales que el resto del gate no ve.
Localmente van **siempre con `CTEST_JOBS=4`**: a full, TSan da timeout en `RateInvariance.*` y `NyquistLimits.*`
por contención de memoria. Ante un timeout se baja `CTEST_JOBS`, nunca se sube el techo. No es el default del
script porque el CI no pasa `--timeout` y ahí el `-j` completo mide 45 % mejor. Números y el porqué completo:
[sanitizers.md](sanitizers.md).

- `detect_leaks=1` (el de `ci.yml`) no existe en macOS y rompe el discovery de gtest. Con
  `DISCOVERY_MODE PRE_TEST` el síntoma es `discover_tests failed to run command` (exit 8 de ctest), no un error
  de build.
- El TSan local (libc++) es más débil que el del CI (libstdc++): para carreras, manda el CI.

### `tests/hostjni/`

La librería JNI para el host, con `FakeAudioBackend`. Valida la frontera JNI/Kotlin, no audio en device. El
arnés que la usa: `audio/src/main/cpp/jni/CLAUDE.md`.
