# Inventario de lo vendorizado

Este archivo **se mantiene a mano**. Un bump de cualquier cosa vendorizada actualiza su fila
**en el mismo PR**. Todo lo de abajo se midio el 2026-09-30 con el comando que figura al lado (pffft, el 2026-11-25; el diff de `tsf.h`, el 2026-12-02);
`libusb.cmake`, `tinysoundfont.cmake`, `tinymidiloader.cmake`, `pffft.cmake`, `tsf_ext.h` y `tsf_impl.cpp`
son nuestros (como se compila / extensiones), no parte de lo vendorizado.

## libusb

| | |
|---|---|
| Version | 1.0.30 (tag `v1.0.30`, lightweight: apunta directo al commit) |
| Upstream | https://github.com/libusb/libusb |
| Commit | `87a55632db62c9bdc58cd31d3ccfa673f1bb017f` (2026-05-17) |
| Como se verifico | `gh api repos/libusb/libusb/git/ref/tags/v1.0.30 --jq .object` y `git clone --depth 1 --branch v1.0.30` + `diff -r --strip-trailing-cr -x .git <clone> audio/src/main/cpp/thirdparty/libusb` |
| Modificado localmente | ninguno, byte a byte igual al commit (incluye dotfiles; el tarball de GitHub los omite por `export-ignore`, usar clone) |
| Entro por | `bf24397` (REQ-047 S1). Antes: snapshot de master `102ab657` que decia 1.0.29. Arregla CVE-2026-47104 y CVE-2026-23679 |
| CVEs | `curl -s 'https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=libusb'` (9 resultados hoy) |

## TinySoundFont (`tinysoundfont/tsf.h`) — FORK

| | |
|---|---|
| Version | base v0.9 + cambios propios |
| Upstream | https://github.com/schellingb/TinySoundFont |
| Commit base | `790a219810cb0fca5defa8cdbd88e2487e5efc7a` (2025-06-05), el ultimo que toco `tsf.h` upstream (`gh api 'repos/schellingb/TinySoundFont/commits?path=tsf.h&per_page=1'`) |
| Como se verifico | la extraccion inicial (`d66ac4d`) es identica al commit base: `git show d66ac4d:<ruta>/tsf.h` vs `curl .../790a219.../tsf.h`, `diff` = 0 lineas |
| Modificado localmente | `diff --strip-trailing-cr` upstream vs local: **251 lineas quitadas, 803 agregadas**, en 40 hunks (`git diff --ignore-cr-at-eol --numstat d66ac4d:<ruta>/tsf.h HEAD:<ruta>/tsf.h`). Commits: `git log --oneline --follow -- audio/src/main/cpp/thirdparty/tinysoundfont/tsf.h` (tras la extraccion: `21570f1`, `2ea53d7`, `2d79d1f`, `352f9f7`, `f096719`, `d3a7e5a`, `0c96096`, `3d3929d`, `2ca6065`, `9f591a7` de REQ-048 S2, `0fe0c15` de S3, `e34c6af` de S4 y `f068b77`, `d07e64a`, `32657d6`, `0461a02`, `dbeecb1`, `f4eeb53`, `1d1819e`, `59d7954` y `ed2baaa` de S5, y `2880d99`, `ff20c6e`, `70a651f` y `91e5e88` de MINI-063) |
| `tsf_ext.h`, `tsf_impl.cpp` | nuestros: no existen en el arbol upstream del commit base |
| Politica | **NO se actualiza desde upstream** (decision tomada; upstream sin cambios en `tsf.h` desde 2025-06-05, su ultimo commit en master es de 2026-07-19). Los arreglos se hacen aca |
| Abierto | upstream issue #123 (heap over-read por indices del hydra SF2 en `tsf_load_presets`, abierto upstream): aca lo cierra REQ-048 S2 (validacion del hydra en `tsf_load`). REQ-048 S4 cerro la memoria de la carga y S5 los presupuestos: `tsf_load_budget` (un contador por el que pasa toda reserva que depende del contenido, techo T = 640 MiB; `scripts/check-tsf-load-alloc.py` lo vigila), sin API publica (`tsf_ext_load_headroom` es interno) |
| CVEs | `curl -s 'https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=TinySoundFont'` da 0 hoy; la fuente real son los issues: `gh api 'repos/schellingb/TinySoundFont/issues?state=open'` |

## stb_vorbis (`tinysoundfont/stb_vorbis.c`) — FORK de SDL_mixer

| | |
|---|---|
| Version | 1.22 + los arreglos del linaje de SDL_mixer (el archivo sigue diciendo `v1.22`) |
| Upstream | https://github.com/libsdl-org/SDL_mixer, `src/stb_vorbis/stb_vorbis.h` (fork mantenido de https://github.com/nothings/stb, que no cambia `stb_vorbis.c` desde 2021) |
| Commit | `df66ae893c91b0f6fa5d026a195bb278213d007d` (HEAD de `main` el 2026-09-29). Ultimos commits que tocan el archivo: `01a5783` (2026-07-13, `inverse_db_table`) y `52afb20` (2026-06-05, `setup_malloc` a uint64) |
| Como se verifico | `curl -sSfL https://raw.githubusercontent.com/libsdl-org/SDL_mixer/df66ae8.../src/stb_vorbis/stb_vorbis.h` da sha256 `e66e2922bad7679e4f714129f978e56b8bd19840b4ac2d7807e74c90e724670a`, igual al archivo de `e17144f`; desde ahi, `git diff e17144f -- <ruta>` muestra solo los parches propios de abajo |
| Modificado localmente | **2 parches**, comentados en el codigo con `watermelon-audio (REQ-048)`. (1) REQ-048 S1: `lookup1_values` compara `pow(r+1, dim)` en punto flotante sin el cast `(int)` (con `dim` grande da `inf` y el cast era UB; el resultado no cambia donde estaba definido, verificado por fuerza bruta en la revision de S1) y suma una guarda defensiva `entries <= 0 \|\| dim <= 0`; se quita el `STB_NO_SANITIZE("float-cast-overflow")` con que el fork lo silenciaba (upstream nothings/stb#1168). Lo cubre la firma F5 del corpus hostil. (2) REQ-048 S3 (decision del humano, 2026-11-30): el chequeo de `start_decoder` con `stb_vorbis_alloc` redondea a 8 `sizeof(*f)` y `temp_memory_required`, como ya lo hacen `setup_malloc` y `setup_temp_malloc`. Sin eso, en 32 bits (`sizeof(stb_vorbis)` = 1540, 4 mod 8) y con canales impares el chequeo pasaba con 8 bytes de menos y `decode_residue` escribia sobre NULL; lo abrio el buffer de 1 MiB que tsf le pasa desde S3 (antes stb usaba `work_buffer`). Lo cubren `core/tests/test_stb_vorbis_alloc_buffer.cpp` y, en 32 bits, `core/tests/tools/stb_alloc_buffer_32.cpp` con `g++ -m32` en el job `cpp-tests` (rojo sin el parche, medido en armeabi-v7a: SIGSEGV en `decode_residue`) |
| Entro por | REQ-048 S1: `e17144f` (el fork tal cual) y el parche (`git log --oneline -- <ruta>`: `chore(sf): lookup1_values rechaza el codebook…`). Antes: nothings/stb `1ee679ca2ef753a528db5ba6801e1067b40481b8` (1.22, 2021-07-12), byte a byte |
| Uso | `tsf_impl.cpp` lo incluye con `STB_VORBIS_NO_STDIO`; lo propio de SDL (`SDL_IOStream`, `SDL_ReadIO`) esta detras de `STB_VORBIS_SDL`, que no se define. tsf solo llama `stb_vorbis_open_memory`, `stb_vorbis_get_frame_float` y `stb_vorbis_close`, y le pasa un `stb_vorbis_alloc` de 1 MiB por carga (REQ-048 S3): stb no va al heap, y un Ogg que necesite mas es un font rechazado |
| CVEs de 1.22 que cierra | con reproductor del fuzzer (corpus `core/tests/testdata/hostile/`, F1-F5): CVE-2023-45675/45676/45677, CVE-2023-45681 (stb#2005), CVE-2023-47212, CVE-2026-89266 (su clase), CVE-2023-45680. **Por el diff del fork, sin reproductor** (decision del lider, 2026-09-29): CVE-2023-45678 (`submap_*[16]`; escritura intra-objeto, ASan no la ve), CVE-2023-45679 (guardas en deinit), CVE-2023-45682 (`valid_bits < 0`), stb#1934 (`inverse_db_table[ly&255]`), stb#1949 (`lookup_values`/`multiplicands` en uint64), CVE-2026-5316/5317 (sin detalle publico: la correspondencia con #1934/#1949 no esta verificada). Fuera de nuestro camino: stb#1925 (`seek_to_sample_coarse`; tsf no hace seek) |
| CVEs | NVD por id (`curl -s 'https://services.nvd.nist.gov/rest/json/cves/2.0?cveId=<id>'`) para los de arriba, y `keywordSearch=stb_vorbis` para los nuevos; un CVE nuevo contra stb_vorbis <= 1.22 se revisa contra el `git log` del archivo en SDL_mixer |
| Alcanzables | el consumidor (NoisyPad) importa y descarga `.sf3` (SoundFont con muestras Vorbis) |
| Fuera del fork | Lo que el fork no cierra y se arregla en `tsf.h`: el `shdr->end` sin acotar a `smpl` (firma F6, REQ-048 S2) y la memoria y el tiempo que el header de un Ogg le hace pedir a stb (hasta ~2 GB, REQ-048 S3) |

🔴 OSV **no conoce** CVE-2026-5316, CVE-2026-5317 ni CVE-2026-89266 (`/v1/vulns/<id>` devuelve 404); los 9 de 2023 si. Para stb_vorbis, NVD es la fuente, OSV sola da un falso limpio.

## TinyMidiLoader (`tinymidiloader/tml.h`)

| | |
|---|---|
| Version | 0.7 |
| Upstream | https://github.com/schellingb/TinySoundFont (mismo repo) |
| Commit | `472abcff8be97ff23f8196412041624fc3e34ce4` (2021-11-14), el ultimo que toco `tml.h` |
| Como se verifico | `curl .../472abcf.../tml.h` + `diff --strip-trailing-cr` contra el local |
| Modificado localmente | ninguno, byte a byte igual al commit |
| Uso | **solo tests** (`core/tests/CMakeLists.txt`, `MidiSpecHarness.h`, `tml_impl.cpp`); `git grep -n 'tml.h\|tinymidiloader' -- . ':!audio/src/main/cpp/thirdparty'`. No entra al artefacto publicado |
| CVEs | `keywordSearch=TinySoundFont` en NVD (0 hoy, y 0 con `keywordSearch=TinyMidiLoader`) |

## pffft (`pffft/`)

| | |
|---|---|
| Version | 1.3.1 (tag `v1.3.1`, anotado) |
| Upstream | https://github.com/marton78/pffft (fork mantenido del de Julien Pommier) |
| Commit | `fbe9c2b96530ce274f12e008336a8202e15b859b` (2026-11-20) |
| Que entro | sólo la FFT `float`: `LICENSE.txt`, `include/pffft/pffft.h`, `src/pffft.c`, `src/pffft_common.c`, `src/pffft_priv_impl.h` y, de `src/simd/`, los `pf_*float.h` y `pf_fma_x86.h` (14 archivos). Afuera: `double`, `pffft.hpp`, fastconv, mixers, `sse2neon.h`, benchmarks y tests |
| Como se verifico | `gh api 'repos/marton78/pffft/git/trees/<commit>?recursive=1'`: el sha de blob de cada archivo vs `git hash-object --no-filters`. Contra un clon en ese commit: `diff -r --strip-trailing-cr <clon> audio/src/main/cpp/thirdparty/pffft`, que sólo da lineas `Only in <clon>` |
| Modificado localmente | ninguno, byte a byte igual al commit |
| Licencia | FFTPACKv5 de UCAR, tipo BSD (`pffft/LICENSE.txt`). Pide reproducir el aviso en lo que acompaña al binario. Los headers de `src/simd/` son sólo macros y `pf_sse1_float.h` los preprocesa en todos los builds: `pf_fma_x86.h` trae otro aviso propio, estilo BSD-3, de Hayati Ayguen (2024) y Pommier, y `pf_wasm_float.h`, `pf_helium_float.h` y `pf_rvv_float.h` suman titulares (Danoczy, Neuling, 2026) bajo el texto de UCAR. Todos estan en `NOTICE`. `NOTICE` viaja como `META-INF/watermelon-audio/NOTICE` en el AAR y en el JAR de desktop (`audio/build.gradle.kts`, MINI-058; tras `bundleReleaseAar` y `desktopJar` una task abre el archivo y falla si no esta); el klib de iOS no lleva recursos, asi que ahi el aviso lo tiene que reproducir la app |
| Simbolos | los `pffft_*` quedan con visibilidad por defecto en el `.so` y en el `.a`: un consumidor que linkee otra pffft (por ejemplo, la de WebRTC en iOS) puede chocar con simbolos duplicados |
| Uso | sólo `dsp/RealFFT.cpp`. Con `PFFFT_STATIC_DEFINE` (lo pone `pffft.cmake`): sin el, el header declara `dllimport` en Windows |
| Entro por | MINI-058 |
| CVEs | `curl -s 'https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=pffft'` (0 el 2026-11-25) |

## googletest (no vendorizado)

Lo baja CMake con `FetchContent` para la suite de host. Version **v1.18.0**, commit
`063de7e9578f82b369302001269680b4b1553359` (2026-08-10; `gh api repos/google/googletest/git/ref/tags/v1.18.0 --jq .object`,
el tag es lightweight: `type` es `commit`). El pin vive en un solo lugar, `thirdparty/googletest.cmake`, fijado por ese SHA (`GIT_TAG <sha>  # v1.18.0`), y
`scripts/check-dep-pins.py` falla si aparece otro. Un bump se verifica con el diff de nombres de `ctest -N`
antes y despues (tiene que dar vacio: REQ-047 S4 lo midio con 1465 nombres, 1.15.2 -> 1.18.0).
Solo corre en tests, no entra al artefacto.

## Lo que no es vendorizado pero Dependabot tampoco ve

Cada uno tiene UNA fuente; cambiarlo en otro lado es un bug:

- **NDK y CMake de AGP**: `gradle/libs.versions.toml`; los workflows lo leen con `scripts/android-sdk-packages.py`.
- **Xcode del CI**: la clave `xcode` de `.github/toolchain-pins.json`; los jobs de macOS la aplican con `scripts/ci-select-xcode.sh`.
- **googletest**: `audio/src/main/cpp/thirdparty/googletest.cmake` (vigilado por `scripts/check-dep-pins.py`).

Oboe no va aca: es una dependencia Maven y Dependabot la ve.

## Procedimiento

1. **Cuando**: antes de cada release y cuando Dependabot abre su PR mensual.
2. Por cada dependencia de arriba, correr su consulta de NVD (`keywordSearch=<nombre>` o `cveId=<id>`). NVD rate-limitea sin API key: dejar ~6 s entre requests (con esa pausa no hubo rechazos).
3. Consultar tambien OSV por commit: `curl -s https://api.osv.dev/v1/query -d '{"commit":"<sha>"}'`. Hoy devuelve `{}` para libusb, TinySoundFont, tml.h, pffft y googletest; para el commit de stb devuelve un ruido de `stb_image` (OSV-2020-1372), no de vorbis. **`{}` no es "limpio"**: OSV no conoce todo (ver 🔴 arriba).
4. Si aparece un CVE alcanzable: abrir un REQ o MINI **con un test de reproduccion** (un `.sf2`/`.sf3` hostil, un descriptor USB); el arreglo va con su test rojo primero.
5. Si el arreglo es un bump upstream: re-vendorizar desde el tag/commit, recorrer el `diff` de esta tabla y actualizar la fila (version, commit, fecha, resultado del `diff`) en el mismo PR.
6. Si upstream no arregla (stb_vorbis, TinySoundFont): el parche es nuestro y se lista en la fila con su commit.
