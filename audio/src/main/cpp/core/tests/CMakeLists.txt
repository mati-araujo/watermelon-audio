# ============================================================================
# core/AudioEngine unit tests (dev host — no NDK, no Oboe, no device)
#
# The first host suite for core/. It exists because WA-2.0 + WA-2.7 removed the
# two things that made AudioEngine untestable off-device: AudioEngine.cpp no
# longer includes Oboe outside __ANDROID__, and BackendManager no longer names a
# concrete backend.
#
# Scope: the BackendManager audio path — the one USB uses today and CoreAudio
# will use on iOS. The legacy direct-Oboe path is Android-only by construction
# (WMA_HAS_OBOE) and stays out of host scope.
#
# ONE SOURCE IS SUBSTITUTED, under support/ and marked as a stub:
#
#   backends/PlatformBackends.cpp -> support/test_platform_backends.cpp
#       Hands BackendManager a FakeAudioBackend. The real file returns nullptr
#       off Android, which leaves nothing able to report a running stream.
#
# `nodes/InputNode.cpp` USED TO BE THE SECOND, and is not anymore.
#
# The comment that justified it said the file "does not compile on the host (its
# capture adapter inherits from oboe::AudioStreamDataCallback)". That stopped
# being true in WA-2.0 / WA-2.2 (`0ba3d25`, `cdd75e4`), which moved every Oboe
# dependency behind `#if defined(__ANDROID__)` — the file compiles clean on the
# host and has for months. The same comment also called the double "link-time
# bodies only, no behaviour", and that was stale in the OPPOSITE direction: the
# double had been deliberately extended twice, once with a real monitoring ring
# and once with the WD-1.3 observability hooks.
#
# Keeping the substitution had a measured cost. `InputNode.cpp` was compiled by
# nobody but Android and iOS, so a call to `wma::platform::flushDenormalsRtSafe()`
# written without the `Platform.h` include passed the whole host suite — normal,
# ASan and TSan — and was caught only by the iOS build. REQ-001 S1 edits
# `InputNode::processInputBlock` directly (it writes the analysis ring), so that
# blind spot sits right on top of the next requirement.
#
# What the double did that the real file does not, moved with it: the two WD-1.3
# hooks now live in `InputNode.cpp` behind `WMA_TEST_HOOKS`, defined below and
# nowhere else. See the long note at the top of that file.
#
# Build & run standalone:
#   cd audio/src/main/cpp/core/tests
#   mkdir -p build && cd build
#   cmake .. && cmake --build . && ctest --output-on-failure
# ============================================================================

cmake_minimum_required(VERSION 3.22.1)
project(watermelon-core-tests CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Harmless when this directory is pulled in by ../../tests (which already
# enabled testing); required for the standalone flow documented above to
# actually register the discovered tests with CTest.
enable_testing()

include(FetchContent)
# El pin de googletest vive en UN solo lugar (REQ-047 S4).
include(${CMAKE_CURRENT_LIST_DIR}/../../thirdparty/googletest.cmake)

set(WMA_CPP_ROOT ${CMAKE_CURRENT_SOURCE_DIR}/../..)

# Guarded so the unified test root (../../tests) can pull this suite in
# alongside the other suites without defining the shared libs twice.
if(NOT TARGET watermelon-dsp)
    add_subdirectory(${WMA_CPP_ROOT}/dsp     ${CMAKE_BINARY_DIR}/dsp)
endif()
if(NOT TARGET watermelon-effects)
    add_subdirectory(${WMA_CPP_ROOT}/effects ${CMAKE_BINARY_DIR}/effects)
endif()
if(NOT TARGET watermelon-engines)
    add_subdirectory(${WMA_CPP_ROOT}/engines ${CMAKE_BINARY_DIR}/engines)
endif()
if(NOT TARGET watermelon-voice)
    add_subdirectory(${WMA_CPP_ROOT}/voice   ${CMAKE_BINARY_DIR}/voice)
endif()
if(NOT TARGET watermelon-analysis)
    add_subdirectory(${WMA_CPP_ROOT}/analysis ${CMAKE_BINARY_DIR}/analysis)
endif()
if(NOT TARGET watermelon-looper)
    add_subdirectory(${WMA_CPP_ROOT}/looper  ${CMAKE_BINARY_DIR}/looper)
endif()
if(NOT TARGET tinysoundfont)
    include(${WMA_CPP_ROOT}/thirdparty/tinysoundfont.cmake)
endif()
# REQ-048 S3: las sondas de tsf/stb_vorbis para tests (tsf_ext.h). Solo en la suite de host:
# el producto compila tinysoundfont sin ella. PUBLIC para que los tests vean sus declaraciones.
target_compile_definitions(tinysoundfont PUBLIC WMA_TSF_TEST_PROBES=1)
# REQ-039 — el parser de MIDI del arnes de conformidad. Header-only e INTERFACE:
# no agrega una TU ni un artefacto, solo el include. Va aca y no en engines/tests
# porque el arnes necesita `tinysoundfont`, y engines/tests NO lo linkea a
# proposito ("SoundFontEngine is intentionally out of host scope").
if(NOT TARGET tinymidiloader)
    include(${WMA_CPP_ROOT}/thirdparty/tinymidiloader.cmake)
endif()

# The slice of the engine AudioEngine.cpp needs to link. Mirrors the
# watermelon-core target in ios/CMakeLists.txt, with the two substitutions
# described in the header above.
#
# api/ joined the target in WA-2.6 (category `lifecycle`): once the JNI became a
# one-line wrapper over the C API, the behaviour the JNI used to own — the value
# a query returns with no engine, the difference between the engine's default
# fade and an explicit one — lives in watermelon_audio.cpp. Testing AudioEngine
# alone would no longer cover it. See test_c_api_lifecycle.cpp.
# La capa de plataforma de la suite de host: Windows (REQ-061) o POSIX. En macOS y Linux sigue siendo
# PlatformAndroid.cpp, como siempre (ver el comentario de la lista).
if(WIN32)
    set(WMA_PLATFORM_OS_SOURCES
        ${WMA_CPP_ROOT}/platform/PlatformWindows.cpp
        ${WMA_CPP_ROOT}/platform/MappedFileWindows.cpp)
else()
    set(WMA_PLATFORM_OS_SOURCES
        ${WMA_CPP_ROOT}/platform/PlatformAndroid.cpp
        ${WMA_CPP_ROOT}/platform/MappedFilePosix.cpp)
endif()

set(CORE_TESTED_SOURCES
    ${WMA_CPP_ROOT}/api/watermelon_audio.cpp
    ${WMA_CPP_ROOT}/core/AudioEngine.cpp
    ${WMA_CPP_ROOT}/nodes/InputNode.cpp
    ${WMA_CPP_ROOT}/core/SynthEngineDispatcher.cpp
    ${WMA_CPP_ROOT}/core/OutputStage.cpp
    ${WMA_CPP_ROOT}/core/OscillatorBank.cpp
    ${WMA_CPP_ROOT}/core/MusicalScale.cpp
    ${WMA_CPP_ROOT}/core/XYMapper.cpp
    ${WMA_CPP_ROOT}/nodes/OscillatorNode.cpp
    ${WMA_CPP_ROOT}/nodes/EffectChainNode.cpp
    ${WMA_CPP_ROOT}/nodes/MixerNode.cpp
    ${WMA_CPP_ROOT}/looper/LooperExporter.cpp
    ${WMA_CPP_ROOT}/platform/Logger.cpp
    # Despite the name, PlatformAndroid.cpp is plain POSIX + inline asm with the only
    # __ANDROID__ guard inside setAudioThreadPriority(). AudioEngine::start()
    # calls flushDenormals(), so the real implementation is compiled in rather
    # than stubbed — one less divergence between host and device behaviour.
    ${WMA_PLATFORM_OS_SOURCES}
    ${WMA_CPP_ROOT}/backends/BackendManager.cpp
    ${WMA_CPP_ROOT}/backends/SplitBackend.cpp
    ${WMA_CPP_ROOT}/backends/DriftResampler.cpp
)

add_executable(core_tests
    test_rate_reconfiguration.cpp
    test_current_sample_rate.cpp
    test_output_stage_protection.cpp
    test_denormal_flush.cpp
    test_input_node_retire.cpp
    test_input_node_dsp.cpp
    test_capture_discontinuity.cpp
    test_capture_quiesce.cpp
    test_input_reconfigure.cpp
    test_reconfigure_seam.cpp
    test_rate_cableado.cpp
    test_capture_gap_mailbox.cpp
    test_capture_sample_rate.cpp
    test_offline_render.cpp
    test_offline_handle.cpp
    test_offline_static_state.cpp
    test_offline_render_checks.cpp
    test_offline_rerender.cpp
    test_c_api_detect_onsets.cpp
    test_fx_track_routing.cpp
    test_input_bus.cpp
    test_fade_lifecycle.cpp
    test_usb_stream_start.cpp
    test_usb_selection_request.cpp
    test_capture_requests.cpp
    test_capture_ownership.cpp
    test_c_api_lifecycle.cpp
    test_c_api_master_bus.cpp
    test_c_api_input.cpp
    test_c_api_effects.cpp
    test_c_api_synth.cpp
    test_c_api_engine_params.cpp
    test_soundfont_load.cpp
    test_mapped_file.cpp
    test_utf8_paths.cpp
    test_minimal_soundfont_modulators.cpp
    test_soundfont_note_on.cpp
    test_soundfont_default_two_identity.cpp
    test_sf3_decode_baseline.cpp
    test_hostile_corpus.cpp
    test_tsf_memory_safety.cpp
    test_tsf_load_budget.cpp
    test_tsf_note_on_budget.cpp
    test_stb_vorbis_alloc_buffer.cpp
    test_fuzz_seed_corpus.cpp
    test_soundfont_fine_tune_keytrack.cpp
    test_soundfont_envelopes.cpp
    test_soundfont_note_on_destinations.cpp
    test_soundfont_filter.cpp
    support/tml_impl.cpp
    test_sf_spec_conformance.cpp
    test_touch_expression.cpp
    test_touch_expression_surface.cpp
    test_touch_expression_channel_layer.cpp
    test_dual_touch_envelope.cpp
    test_initial_attenuation_generator.cpp
    test_c_api_voice.cpp
    test_c_api_soundfont_ambience.cpp
    test_c_api_mode.cpp
    test_c_api_analysis.cpp
    test_c_api_tuner.cpp
    test_c_api_tuner_dump.cpp
    test_c_api_transport.cpp
    test_c_api_diagnostics.cpp
    test_c_api_looper.cpp
    test_c_api_looper_analysis.cpp
    test_c_api_song.cpp
    test_song_mix.cpp
    test_output_profiles.cpp
    test_c_api_mix.cpp
    support/rtalloc_counter.cpp
    test_time_dependence_probe.cpp
    test_c_api_routing.cpp
    test_c_api_logcapture.cpp
    test_c_api_start_without_select.cpp
    support/test_platform_backends.cpp
    ${CORE_TESTED_SOURCES}
)

# Activa los dos ganchos de observabilidad de WD-1.3 dentro de InputNode.cpp.
# Se define AQUI Y EN NINGUN OTRO LADO: el build de Android (AGP) y el de iOS
# (cpp/ios/CMakeLists.txt) no lo pasan, asi que en el binario que shippea esos
# bloques compilan a nada. Ver la nota al tope de nodes/InputNode.cpp.
# REQ-048 S3 (3.6): el corpus semilla del fuzzer del camino del motor, generado por script en el
# build (sin binarios versionados). `test_fuzz_seed_corpus.cpp` lo re-ejecuta.
find_package(Python3 REQUIRED COMPONENTS Interpreter)
set(WMA_FUZZ_SEED_DIR ${CMAKE_CURRENT_BINARY_DIR}/fuzz-seeds)
set(WMA_FUZZ_SEED_SCRIPT ${WMA_CPP_ROOT}/../../../../scripts/gen-fuzz-seeds.py)
file(GLOB WMA_FUZZ_SEED_INPUTS CONFIGURE_DEPENDS
    ${CMAKE_CURRENT_SOURCE_DIR}/testdata/hostile/*
    ${CMAKE_CURRENT_SOURCE_DIR}/testdata/sf3-decoder-control/sine441.ogg)
# La carpeta pending/ no entra: el script no recorre subcarpetas.
list(FILTER WMA_FUZZ_SEED_INPUTS EXCLUDE REGEX "/pending$")
add_custom_command(
    OUTPUT ${CMAKE_CURRENT_BINARY_DIR}/fuzz-seeds.stamp
    COMMAND ${Python3_EXECUTABLE} ${WMA_FUZZ_SEED_SCRIPT} --out ${WMA_FUZZ_SEED_DIR}
    COMMAND ${CMAKE_COMMAND} -E touch ${CMAKE_CURRENT_BINARY_DIR}/fuzz-seeds.stamp
    DEPENDS ${WMA_FUZZ_SEED_SCRIPT} ${WMA_FUZZ_SEED_INPUTS}
    VERBATIM)
add_custom_target(wma_fuzz_seeds DEPENDS ${CMAKE_CURRENT_BINARY_DIR}/fuzz-seeds.stamp)
add_dependencies(core_tests wma_fuzz_seeds)

target_compile_definitions(core_tests PRIVATE
    WMA_TEST_HOOKS=1
    # REQ-039 — donde `fetch-spec-test.sh` deja el material. No se versiona (.gitignore);
    # sin el, los tests de conformidad salen SKIPPED y nunca passed.
    WMA_SPEC_TEST_DIR="${CMAKE_CURRENT_SOURCE_DIR}/spec-test"
    # MINI-028 — el font real, en el bundle de NoisyPad (checkout hermano). Misma
    # regla que en engines/tests: sin el, SKIPPED y nunca passed.
    WMA_GENERALUSER_SF3_DEFAULT="${CMAKE_CURRENT_SOURCE_DIR}/../../../../../../../NoisyPad/core-soundfont-bundle/src/main/assets/soundfonts/GeneralUser_GS.sf3"
    # REQ-048 S1 (AC-048.4) — el PCM de GeneralUser tras la carga, tomado con stb_vorbis 1.22.
    WMA_SF3_PCM_BASELINE="${CMAKE_CURRENT_SOURCE_DIR}/testdata/sf3-pcm-baseline/GeneralUser_GS.tsv"
    # REQ-048 S1 (AC-048.1) — el corpus hostil versionado (artefactos del fuzzer de S0).
    WMA_HOSTILE_TESTDATA_DIR="${CMAKE_CURRENT_SOURCE_DIR}/testdata/hostile"
    # REQ-048 S3 (3.6) — el corpus semilla del fuzzer, que genera el build (abajo).
    WMA_FUZZ_SEED_DIR="${WMA_FUZZ_SEED_DIR}"
    # REQ-048 S2 (2.2d) — el Ogg legitimo del control positivo del decoder, con su receta.
    WMA_SF3_DECODER_CONTROL_DIR="${CMAKE_CURRENT_SOURCE_DIR}/testdata/sf3-decoder-control"
    # REQ-043 — los fixtures versionados del looper (glide-voz.*), de solo lectura, para el
    # test que entra por la C API. Mismo directorio que usa looper/tests.
    WMA_LOOPER_TESTDATA_DIR="${WMA_CPP_ROOT}/looper/tests/testdata")

target_include_directories(core_tests PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}
    ${WMA_CPP_ROOT}
)

# El bloque que demotaba -Wunused-variable / -Wunused-private-field para este
# target se fue: las tres declaraciones muertas que lo justificaban —el
# `rootNote` de MusicalScale, el `normalizedPos` de BurstModulator y el
# `mLastBpm` de AudioEngine— estan borradas, asi que el -Werror de
# ../../tests/CMakeLists.txt aplica a core/ en full, que es lo que ese comentario
# pedia. Si vuelve a hacer falta demotarlo, el valor a mirar es por que.

find_package(Threads REQUIRED)
target_link_libraries(core_tests PRIVATE
    watermelon-analysis
    watermelon-voice
    watermelon-looper
    watermelon-engines
    watermelon-effects
    watermelon-dsp
    tinysoundfont
    tinymidiloader
    GTest::gtest_main
    Threads::Threads
)

include(GoogleTest)
wma_gtest_discover_tests(core_tests)

# MINI-057 D20: el test de costo pareado de la compuerta de envios (SoundFontEffectsSendEngine.
# TheUnitsCostLessThanTheVoicesAndTheGateAFractionOfThat) vive en SU PROPIO ejecutable, todo a -O0.
# Compara lambdas cuyo costo relativo depende del optimizador y a -O1 cambia de veredicto:
# AppleClang daba la compuerta a 3,45x contra su techo de 1,5x (run 42928259678) y GCC 15.2 a 3,66x
# en un intento (run 42971401043). La premisa escrita del test es que NINGUN lado de sus dos pares
# vectoriza, y eso vive en lo que ejecutan las lambdas (reverb, chorus y tsf), no en la TU.
# Por que no un -O0 por archivo dentro de core_tests (D17, revertido): SoundFontReverb::
# addReverbWetFromMono y SoundFontChorus::addChorusWetFromMono son `inline`; otras TUs a -O1 del
# mismo ejecutable (test_c_api_engine_params.cpp, test_soundfont_load.cpp) emiten su copia COMDAT y
# GNU ld se queda con la primera: el test medido a -O0 ejecutaba reverb y chorus a -O1 (unidades/tsf
# 0,32x-0,39x contra ~1,08x en master; run 42950016735). Ningun orden de archivos ni lista de TUs lo
# arregla de forma estable. Lo unico que no depende de quien emite la copia es que en el binario que
# mide NO exista ninguna TU a -O1: el test, tsf, SoundFontManager.cpp y Logger.cpp (lo unico que
# el link pide) son fuentes DEL TARGET, y el -O0 de target_compile_options va ULTIMO en la linea,
# despues del WMA_TESTS_OPT de tests/CMakeLists.txt. Ninguna libreria del repo se linkea (D25): una
# dependencia nueva a -O1 falla en el link en vez de mezclar niveles sin aviso. GTest (gtest y
# gtest_main) SI queda al nivel de la suite (-O1; -O0 en TSan, Windows D29 y macOS D23); no importa porque el test gana el COMDAT por orden de objeto (los
# objetos del ejecutable van antes que las .a) y gtest no emite nada de lo medido. El resto de la
# suite: -O1 (TSan -O0, D6; Windows -O0, D29; macOS -O0, D23).
add_executable(core_cost_tests
    test_soundfont_effects_send.cpp
    ${WMA_CPP_ROOT}/engines/SoundFontManager.cpp
    ${WMA_CPP_ROOT}/platform/Logger.cpp
    ${WMA_CPP_ROOT}/thirdparty/tinysoundfont/tsf_impl.cpp
)
# Mismo `-w` que el target `tinysoundfont`: es codigo de terceros.
set_source_files_properties(${WMA_CPP_ROOT}/thirdparty/tinysoundfont/tsf_impl.cpp
    PROPERTIES COMPILE_OPTIONS -w)
target_compile_options(core_cost_tests PRIVATE -O0)
target_include_directories(core_cost_tests PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}
    ${WMA_CPP_ROOT}
    ${WMA_CPP_ROOT}/engines
    ${WMA_CPP_ROOT}/thirdparty/tinysoundfont
)
target_link_libraries(core_cost_tests PRIVATE
    GTest::gtest_main
    Threads::Threads
)
wma_gtest_discover_tests(core_cost_tests)

# REQ-048 S5: la herramienta que mide la carga de un font contra cada limite (tools/measure_load_budget.cpp). No es un test
# (ctest no la corre: necesita fonts que no se versionan), pero SE COMPILA con la suite: asi no se pudre cuando cambian las
# definiciones de los limites. Incluye `tsf_impl.cpp` adentro (ve `struct tsf` y cuenta las reservas con la sonda), por eso no
# se linkea contra `tinysoundfont`.
add_executable(measure_load_budget tools/measure_load_budget.cpp)
target_include_directories(measure_load_budget PRIVATE ${CMAKE_CURRENT_SOURCE_DIR} ${WMA_CPP_ROOT}
    ${WMA_CPP_ROOT}/engines ${WMA_CPP_ROOT}/thirdparty/tinysoundfont)
# `-w`: incluye `tsf_impl.cpp` + stb_vorbis.c, que la libreria `tinysoundfont` compila sin `-Werror` (codigo vendorizado).
target_compile_options(measure_load_budget PRIVATE -w)

# REQ-040, criterio de muerte (I-2): el render de host que produce el Δ_host = 1/1 − 0/0 por
# preset. EXCLUDE_FROM_ALL a proposito: no es un test, no lo construye el gate ni el CI, y no
# le cuesta nada a `run-cpp-tests.sh`. Lo construye `scripts/sf-delta-host.py` a pedido con
# `cmake --build <build> --target sf_render_preset`. Comparte fuentes con core_tests (no un
# OBJECT lib) para no tocar como se compila la suite: el precio es recompilar CORE_TESTED_SOURCES
# una vez, solo cuando alguien pide la herramienta.
add_executable(sf_render_preset EXCLUDE_FROM_ALL
    tools/sf_render_preset.cpp
    support/tml_impl.cpp
    support/test_platform_backends.cpp
    ${CORE_TESTED_SOURCES}
)
target_compile_definitions(sf_render_preset PRIVATE WMA_TEST_HOOKS=1)
target_include_directories(sf_render_preset PRIVATE ${CMAKE_CURRENT_SOURCE_DIR} ${WMA_CPP_ROOT})
target_link_libraries(sf_render_preset PRIVATE
    watermelon-analysis
    watermelon-voice
    watermelon-looper
    watermelon-engines
    watermelon-effects
    watermelon-dsp
    tinysoundfont
    tinymidiloader
    Threads::Threads
)
