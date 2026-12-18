# googletest — EL pin unico de la suite de host (REQ-047 S4).
#
# No esta vendorizado: FetchContent lo baja al configurar. Hasta REQ-047 S4 la
# version estaba escrita en NUEVE CMakeLists.txt (el raiz de tests/ y cada suite
# hija, que lo re-declaraba para poder configurarse suelta), y subirla era editar
# nueve lugares y confiar en no olvidarse uno. Ahora todos incluyen este archivo, y
# `scripts/check-dep-pins.py` falla si un `FetchContent_Declare(googletest` o un
# `GIT_TAG` de googletest aparece en cualquier otro lado.
#
#   version  1.18.0
#   commit   063de7e9578f82b369302001269680b4b1553359  (el tag v1.18.0, liviano:
#            apunta al commit, medido con `gh api repos/google/googletest/git/ref/tags/v1.18.0`)
#
# Se fija por el SHA y no por el tag (REQ-047 S4, 4.13, del security-auditor): un
# tag se puede mover, un commit no. El tag queda en el comentario de la linea, igual
# que las actions. Un bump cambia las dos cosas, verificadas con `gh api`.
#
# Un bump de googletest se verifica igual que el de REQ-047 S4 (AC-047.12): el
# conjunto de NOMBRES de `ctest -N` antes y despues tiene que ser identico. Un test
# que deja de listarse es un verde con menos tests, y nada mas lo ve.
#
# Dependabot NO ve esta dependencia: la cubre el inventario de
# thirdparty/VENDORED.md.
#
# Usage: include() este archivo. Deja los targets GTest::gtest / GTest::gtest_main
# (y gtest / gtest_main). `include_guard(GLOBAL)`: el raiz de tests/ lo incluye
# primero y las suites hijas, al entrar por add_subdirectory, no lo repiten.

include_guard(GLOBAL)

include(FetchContent)
FetchContent_Declare(googletest
    GIT_REPOSITORY https://github.com/google/googletest.git
    GIT_TAG 063de7e9578f82b369302001269680b4b1553359  # v1.18.0
    # El FUENTE se comparte en FETCHCONTENT_BASE_DIR (.deps), el BUILD no (MINI-056): cada build de
    # la suite (build/, build-san/address-undefined, build-san/thread) compila gtest con SUS flags.
    # Con el build compartido en .deps, alternar configuraciones recompilaba gtest-all y gmock-all y
    # relinkeaba todo ejecutable con gtest en cada corrida, y "incremental" dejaba de serlo.
    BINARY_DIR ${CMAKE_BINARY_DIR}/_deps/googletest-build
)
set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(googletest)

# Registra los tests de `target` con ctest. Si WMA_GTEST_XML_DIR esta definido (lo pasa run-cpp-tests.ps1),
# cada test escribe SU XML en <WMA_GTEST_XML_DIR>/<target>/<Suite>.<Test>.xml: con GTEST_OUTPUT y ctest en
# paralelo, el "nombre unico" que elige gtest es chequear-y-despues-crear y los resultados se pueden perder.
# El XML es lo que lee scripts/check-windows-not-run.py (REQ-061 AC-061.1).
function(wma_gtest_discover_tests target)
    if(WMA_GTEST_XML_DIR)
        gtest_discover_tests(${target} XML_OUTPUT_DIR "${WMA_GTEST_XML_DIR}/${target}" ${ARGN})
    else()
        gtest_discover_tests(${target} ${ARGN})
    endif()
endfunction()
