# Watermelon Audio

Motor de síntesis en tiempo real con efectos DSP. C++20 + Oboe + Kotlin Multiplatform. **Watermelon
Studios.** Lo consume NoisyPad vía GitHub Packages.

Este es el **núcleo**: cada trampa local vive en el `CLAUDE.md` de su subdirectorio (leelo antes de
editar ahí) y los porqués, en `docs/dev/`.

## Mapa y stack

Mapa, versiones y targets KMP: `docs/dev/mapa-y-stack.md`; detalle por archivo: `docs/dev/arquitectura.md`.
Cada pin tiene **una sola fuente** (`scripts/check-dep-pins.py`).

## Conteos medidos

La tabla **la escribe `scripts/check-doc-counts.py`, nunca la mano** (REQ-021): un número stale es rojo en
`gate.sh` y en el CI. Se re-mide con `python3 scripts/check-doc-counts.py --update` y su diff es la revisión.
Lo que exige *correr* algo (suite, cobertura del arnés) lo imprime su comando. **Medí antes de citar**
cualquier otro número (`docs/dev/conteos-que-envejecen.md`).

<!-- BEGIN conteos-medidos — los escribe scripts/check-doc-counts.py, NO la mano -->
| métrica | valor | qué mide |
|---|---|---|
| `kt-commonMain` | 109 | archivos .kt en commonMain |
| `kt-androidMain` | 20 | archivos .kt en androidMain |
| `kt-iosMain` | 6 | archivos .kt en iosMain |
| `kt-jvmSharedMain` | 10 | archivos .kt en jvmSharedMain (Android + desktop) |
| `kt-desktopMain` | 5 | archivos .kt en desktopMain |
| `bridge-loc` | 4021 | LOC de AudioNativeBridge.kt |
| `bridge-external` | 379 | `external fun` en AudioNativeBridge |
| `jniexport-bridge` | 368 | JNIEXPORT en jni_audio_bridge.cpp |
| `jniexport-total` | 381 | JNIEXPORT en todo jni/*.cpp |
| `wma-api` | 309 | declaraciones WMA_API en la C API |
| `analysis-files` | 23 | fuentes .h/.cpp en cpp/analysis/ (sin tests/) |
| `callers-baseline` | 1 callback-externo / 16 deuda / 3 entrada / 93 sonda-de-tests | reparto del baseline de llamadores |
| `ver-kotlin` | 2.4.21 | version de Kotlin |
| `ver-agp` | 9.5.3 | version de AGP |
<!-- END conteos-medidos -->

## Innegociables

- **Callback de audio 100 % lock-free**: nunca mutex, new, malloc ni log (`check-rt-safety.py`; reglas en
  `audio/src/main/cpp/CLAUDE.md`). **El thread RT jamás entra a Kotlin**: el estado sale por polling o
  colas lock-free.
- **commonMain**: cero `android.*`/`java.*`. **C++**: `jni.h`/`android/` sólo en `jni/`, `usb/`,
  `OboeBackend`, `LibusbBackend`, `PlatformAndroid.cpp`; `windows.h` y las APIs sólo-POSIX/sólo-Windows
  sólo en su capa (`platform/`, los backends de su plataforma, `usb/`, `jni/`), vigilado por
  `check-cpp-portability.sh` y `windows-cross`. Los paths `const char*` son UTF-8 y se abren por `platform/`.
- **Tests**: nunca sincronizar con una duración y afirmar después (REQ-002).
- **JNI**: tres preguntas (símbolo, firma, ejecución), cada una con su gate (`audio/src/main/cpp/jni/CLAUDE.md`).
- 🔴 **`.github/local-gate.json` lo escribe `gate.sh` y NADIE MÁS**, agentes incluidos. Escribirlo o
  "regenerarlo" a mano para acallar un CI rojo es fabricar la prueba: si el gate no pasa, se arregla el código.
- **Un baseline es un trinquete y su diff es la revisión.** Si pagás una deuda, sacá la entrada; si aparece
  una nueva, se arregla el código. Cobertura del walker de RT y homónimos de mechanism-callers: **se renombra
  el método**, no se redeclara (`scripts/CLAUDE.md`).

## Commits y merges

**Master sólo acepta merge commits** (ADR-0011): cada commit de etapa llega a `master` y release-please lee
su tipo como entrada del CHANGELOG público (`docs/dev/commits-y-changelog.md`).

- Interno → `chore:`, `build:`, `ci:`, `test:`, `docs:` o `refactor:` (ocultos).
- `feat:`, `fix:`, `perf:`, `revert:` sólo si *"¿esto le cambia algo a NoisyPad?"* es sí.
- El título del PR va con prefijo convencional (nombra el merge commit).

## Comandos

`[gate]` = lo corre `bash scripts/gate.sh`, que si da verde atesta **por celda** (`build`, `ios`, `cpp-tests-macos`,
`windows-cross`). En un PR, `changes` corre sólo las celdas que el filtro afecta; `build` y `cpp-tests-macos` con atestación
vigente quedan `skipped` (sólo en una cabeza de este repo con el filtro decidido; en un PR de fork corren), `ios` no corre
en el runner (con el filtro decidido: si el PR toca la guarda, p. ej. `scripts/gate-final.py`, corre; sin atestación vigente
queda pendiente, salvo en un PR de release: ahí falta y bloquea) y `windows-cross` corre si está afectada aunque esté atestada. En push a master corre lo afectado, con base por celda, y la atestación no cuenta
(`docs/ci/local_first.md` §7). `gate-final` decide. `--only <gate>` itera sin atestar; `--with-sanitizers` suma
ASan/UBSan, tampoco atesta. Los jobs de ubuntu (`cpp-tests`, `-asan`, `-tsan`) nunca se atestan: **el TSan de Linux es la única
autoridad sobre carreras** (`docs/ci/local_first.md`).

```bash
./gradlew :audio:assembleDebug           # [gate] 4 ABIs; también :audio:assembleRelease [gate]
./gradlew :audio:testDebugUnitTest       # [gate] commonTest JVM + arnés JNI
./gradlew :audio:iosSimulatorArm64Test   # [gate] (Xcode con first-launch hecho)
./gradlew :audio:compileKotlinIosArm64   # Kotlin para iOS, por target
./gradlew :audio:compileIosMainKotlinMetadata  # [gate] si tocás iosMain (paso de `ios` en gate.sh y en ci.yml)
bash scripts/run-cpp-tests.sh            # [gate] suite C++ de host (sanitizers: cpp/CLAUDE.md)
bash scripts/build-ios.sh                # [gate] libwatermelon_audio.a, ambos slices + link
bash scripts/build-harness.sh            # [gate] :harness Android + iOS + arranque de la app
bash scripts/test-attestation.sh         # verificador de la atestación
./gradlew :audio:publishToMavenLocal     # NoisyPad local (o includeBuild en su settings)
powershell -File scripts/gate-windows.ps1     # PC Windows: suite, lint, DLL; no atesta
powershell -File scripts/run-cpp-tests.ps1    # PC Windows: sólo la suite
```

Publicar a GitHub Packages (`publishAllPublicationsToGitHubPackagesRepository`) es del workflow `Publish`
(`docs/release.md`). Lints y trinquetes: `scripts/CLAUDE.md`; medición
del afinador y del corpus: `audio/src/main/cpp/analysis/CLAUDE.md`.

## Agregar código nuevo

- Efecto → `audio/src/main/cpp/effects/CLAUDE.md`
- Synth engine → `audio/src/main/cpp/engines/CLAUDE.md`
- Función JNI → `audio/src/main/cpp/jni/CLAUDE.md`

## Links

- Qué doc leer y cuál ignorar (lo **Histórico** no es fuente de verdad): `docs/README.md`
- Consumidor principal: NoisyPad (`github.com/mati-araujo`, privado). Workflow: `CONTRIBUTING.md`
- Historia de la extracción: `docs/00_master_plan.md`
