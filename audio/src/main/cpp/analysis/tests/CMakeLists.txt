cmake_minimum_required(VERSION 3.22.1)
project(watermelon-analysis-tests CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
enable_testing()

include(FetchContent)
# El pin de googletest vive en UN solo lugar (REQ-047 S4).
include(${CMAKE_CURRENT_LIST_DIR}/../../thirdparty/googletest.cmake)

if(NOT TARGET watermelon-dsp)
    add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/../../dsp ${CMAKE_BINARY_DIR}/dsp)
endif()

# Las primitivas de disco del volcado dependen del SO (REQ-061 AC-061.4): Win32 o POSIX.
if(WIN32)
    set(WMA_DUMP_FILE_SOURCE ${CMAKE_CURRENT_SOURCE_DIR}/../../platform/DumpFileWindows.cpp)
else()
    set(WMA_DUMP_FILE_SOURCE ${CMAKE_CURRENT_SOURCE_DIR}/../../platform/DumpFilePosix.cpp)
endif()

# El ring se compila DENTRO del ejecutable de test, no se linkea desde
# `watermelon-analysis`: la compuerta de `WMA_TEST_HOOKS` tiene que estar
# activa, y activarla en la libreria la metería en el artefacto que se publica.
add_executable(analysis_tests
    test_foreign_note.cpp
    test_analysis_ring.cpp
    test_analysis_thread.cpp
    test_phase_slope.cpp
    test_phase_slope_golden.cpp
    test_mcleod_pitch.cpp
    test_strobe_tracker.cpp
    test_stretched_fit.cpp
    test_attack_in_window.cpp
    test_inharmonicity.cpp
    test_intonation.cpp
    test_fast_mode.cpp
    test_fast_mode_wiring.cpp
    test_accuracy_contract.cpp
    test_corpus_gate.cpp
    test_non_contiguous.cpp
    test_absence_gate.cpp
    test_silence_gate.cpp
    test_sign_outside_range.cpp
    test_discontinuity_count.cpp
    test_offline_analysis.cpp
    test_partial_admission.cpp
    test_convergence_honesty.cpp
    test_poor_stimulus_matrix.cpp
    test_offline_regression.cpp
    test_corpus_sweep.cpp
    test_latch_instrument.cpp
    test_temporal_oracle.cpp
    test_spectral_support.cpp
    test_interleaved_grids.cpp
    test_block_invariance.cpp
    test_input_dump.cpp
    test_input_dump_cuts.cpp
    test_take_manifest.cpp
    test_take_feeder.cpp
    test_wav_file_dump_sink.cpp
    test_early_reading.cpp
    test_noise_control.cpp
    test_noise_ladder.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../../dsp/McLeodPitch.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../../dsp/BiquadFilter.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../AnalysisRing.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../AnalysisThread.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../TunerInputDump.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../WavFileDumpSink.cpp
    ${WMA_DUMP_FILE_SOURCE}
    ${CMAKE_CURRENT_SOURCE_DIR}/../SpectralSupportProbe.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../OfflineAnalysis.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../PhaseSlopeEstimator.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../StrobeTracker.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../InharmonicityEstimator.cpp
    ${CMAKE_CURRENT_SOURCE_DIR}/../FastModeTracker.cpp
)

# AC-061.4: las garantias del dump en Windows (junction, symlink, no pisar). Solo existe ahi.
if(WIN32)
    target_sources(analysis_tests PRIVATE test_wav_dump_windows.cpp)
endif()

target_compile_definitions(analysis_tests PRIVATE
    WMA_TEST_HOOKS=1
    # Los golden viven al lado de los tests, no en el build: se commitean, y su
    # diff es la revision de una recaptura (REQ-001 S2 · 2.12).
    WMA_ANALYSIS_GOLDEN_DIR="${CMAKE_CURRENT_SOURCE_DIR}/golden"
    # 10.9: el contrato se verifica contra los golden, asi que el test tiene que
    # poder leerlo. Es un artefacto commiteado, igual que ellos.
    WMA_TUNER_CONTRACT_MD="${CMAKE_CURRENT_SOURCE_DIR}/../../../../../../docs/tuner/accuracy_contract.md"
)
target_include_directories(analysis_tests PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/..
    ${CMAKE_CURRENT_SOURCE_DIR}/../..
    ${CMAKE_CURRENT_SOURCE_DIR}/../../dsp
)
target_link_libraries(analysis_tests PRIVATE GTest::gtest_main)

include(GoogleTest)
wma_gtest_discover_tests(analysis_tests)
