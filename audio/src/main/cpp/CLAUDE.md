# Motor C++

El porqué, la historia y las mediciones: [docs/dev/motor-cpp.md](../../../../docs/dev/motor-cpp.md).

## Audio thread (RT)

Lo verifica `scripts/check-rt-safety.py` en `gate.sh` y en el CI.

- Callback 100 % lock-free: nunca mutex, new, malloc ni log (ni periódico ni "sólo en debug").
  Para observar: `wma::RtCounter` (`platform/RtCounter.h`), leído desde el thread de control.
- `platform/Logger.h` NO es RT-safe: sólo fuera del hot path.
- Parámetros UI↔Audio en `std::atomic`, con smoothing; `incrementStateVersion()` después de modificar
  estado observable.
- También son RT: `reset()` (`EffectChain`/`Effect`), los handlers de `VoiceManager`
  (`handleNoteOn/Off/ParamChange`) y la captura (`InputNode::processInputBlock`, segundo thread RT).
- `try_lock` sí, `lock()` no. Ojo con lo que parece un getter: puede tomar un mutex.
- Denormales por thread: `flushDenormalsRtSafe()` al principio de cada callback; `flushDenormals()`
  sólo en el arranque, en el thread de control.
- Si `scripts/rt-coverage-baseline.txt` sale rojo por una función que no tocaste, un método tuyo con
  nombre común volvió ambigua una llamada: **renombrá tu método**, no redeclares la cobertura.

## Portabilidad (iOS)

- Todo cross-compila para iOS salvo `jni/`, `usb/`, `OboeBackend`, `LibusbBackend` y `PlatformAndroid.cpp`;
  `jni.h`/`android/` sólo ahí (`scripts/check-cpp-portability.sh`).
- Lo de plataforma va detrás de `IAudioBackend` o `wma::platform` (`platform/Platform.h`); lo del ISA, en
  `platform/PlatformIsa.inc`. Los backends concretos se nombran sólo en `backends/PlatformBackends.cpp`.
- El thread RT jamás entra a Kotlin.
- El build de iOS es `ios/CMakeLists.txt`, separado del de AGP: no los unifiques.

## Tests (REQ-002)

- Nunca sincronices con una duración y afirmes después. Ocurrir: `wma_test::waitUntil(pred, techo)`;
  ausencia: `wma_test::sleepFixed` (`tests/support/TestWait.h`). Un `sleep_for` crudo lleva
  `// WAIT-OK: razón` o el gate falla (`scripts/check-test-waits.py`).
- Sacar una espera ciega no es el arreglo: poné una condición en su lugar.
- Un receptor registrado en el motor vive MÁS que el motor: nunca local en el cuerpo de un test.
- Un test que mide audio renderizado: skill `medir-dsp`.

## Suite de host y sanitizers

- `bash scripts/run-cpp-tests.sh` corre ctest en paralelo (`CTEST_JOBS=n` lo baja). El total lo imprime
  ctest; no lo escribas en ningún doc.
- La suite compila a `-O1 -g` con asserts vivos (`WMA_TESTS_OPT` en `tests/CMakeLists.txt`: vacío =
  automático, `-DWMA_TESTS_OPT=-O0` para depurar, un valor explícito manda). Las excepciones a `-O0`
  (macOS D23, Windows D29, TSan D6) están medidas y viven en el mismo `if`: no las "arregles" subiendo
  el nivel. Un test de macOS que cambia de veredicto a `-O1` se nombra en `docs/dev/motor-cpp.md`.
- `core_cost_tests` (D20): todas sus TUs a `-O0` en toda plataforma, `target_compile_options(-O0)`
  ÚLTIMO (`core/tests/CMakeLists.txt`), ninguna librería del repo linkeada (D25). No mezcles niveles
  ni le agregues fuentes a `-O1`.
- Un rojo de `-Werror` que depende del optimizador o de la versión de GCC se arregla en el código,
  nunca con `-Wno-*`.
- `check-time-dependence.sh` re-corre sólo lo que esperó a ciegas (`scripts/CLAUDE.md`); la traza la
  escribe `run-cpp-tests.sh` en `tests/build/wait-trace/`.
- Los sanitizers no son opcionales. Local, siempre `CTEST_JOBS=4`; ante un timeout, bajá `CTEST_JOBS`,
  nunca subas el techo. No es el default del script a propósito:

  ```bash
  CTEST_JOBS=4 ASAN_OPTIONS=abort_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    SANITIZE=address,undefined bash scripts/run-cpp-tests.sh --timeout 180
  CTEST_JOBS=4 TSAN_OPTIONS=halt_on_error=1:second_deadlock_stack=1 \
    SANITIZE=thread bash scripts/run-cpp-tests.sh --timeout 180
  ```
- `detect_leaks=1` no existe en macOS: rompe el discovery de gtest (`discover_tests failed`, exit 8).
- El TSan local (libc++) es más débil que el del CI (libstdc++): para carreras manda el CI.
- `tests/hostjni/`: librería JNI de host con `FakeAudioBackend`; valida la frontera JNI/Kotlin, no
  audio en device. Ver `jni/CLAUDE.md`.
