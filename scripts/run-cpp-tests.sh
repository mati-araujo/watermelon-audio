#!/usr/bin/env bash
# ============================================================================
# Build and run the watermelon-audio host C++ test suite (dsp + effects +
# looper + usb) in a single configure / build / ctest pass.
#
# Host x86_64 only — no Android SDK build, no NDK, no Oboe, no device.
# Used by CI (ubuntu) and usable on any Linux/macOS dev box.
#
# Usage:
#   scripts/run-cpp-tests.sh                 # build + run everything
#   scripts/run-cpp-tests.sh -R Clock        # ctest -R filter (extra args pass through)
#   CLEAN=1 scripts/run-cpp-tests.sh         # wipe build dir first (keeps .deps cache)
#   SANITIZE=address,undefined scripts/run-cpp-tests.sh   # ASan+UBSan build
#   SANITIZE=thread scripts/run-cpp-tests.sh              # TSan build
#
# Los builds con sanitizer son INCREMENTALES (MINI-056 D2): uno por
# configuracion, en build-san/<config> (`address,undefined` ->
# build-san/address-undefined, `thread` -> build-san/thread). Los flags son fijos
# por directorio, asi que CMake recompila solo lo que cambio. El directorio se
# borra con CLEAN=1, o solo si su CMakeCache.txt pide otra configuracion. Que un
# build reusado siga instrumentado y detectando lo prueba
# scripts/test-sanitizer-builds.sh (pesado, a mano).
# ============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_DIR="$REPO_ROOT/audio/src/main/cpp/tests"
BUILD_DIR="$SRC_DIR/build"
DEPS_DIR="$SRC_DIR/.deps"

# AC-061.1: el listado de lo que no corre en Windows == los tests que usan WMA_WINDOWS_NOT_RUN. Es
# estatico y barato, asi que falla ANTES de compilar; la mitad de resultados la corre run-cpp-tests.ps1.
python3 "$REPO_ROOT/scripts/check-windows-not-run.py" --self-test >/dev/null
python3 "$REPO_ROOT/scripts/check-windows-not-run.py"

GEN_ARGS=()
if command -v ninja >/dev/null 2>&1; then
    GEN_ARGS=(-G Ninja)
fi

# Optional sanitizers: SANITIZE=address,undefined | thread. Instruments the
# whole host-test graph (see tests/CMakeLists.txt). Un directorio por
# configuracion, DEBAJO de build-san/: asi .gitignore, las exclusiones de Gradle y
# los lints que saltean `build-san` siguen valiendo sin tocarlos. Antes era un
# solo build-san con `rm -rf` en cada corrida, y ASan y TSan se borraban el build
# uno al otro.
SAN_ARGS=()
if [[ -n "${SANITIZE:-}" ]]; then
    echo "Sanitizers enabled: $SANITIZE"
    SAN_ARGS=(-DWMA_TESTS_SANITIZE="$SANITIZE")
    SAN_ROOT="$SRC_DIR/build-san"
    BUILD_DIR="$SAN_ROOT/$(printf '%s' "$SANITIZE" | tr ',' '-')"
    # El layout viejo (un build plano en build-san/) se limpia una vez: lo que no
    # es un build por configuracion son GB muertos.
    if [[ -f "$SAN_ROOT/CMakeCache.txt" ]]; then
        echo "build-san: se limpia el layout viejo (un build plano en $SAN_ROOT)"
        for e in "$SAN_ROOT"/* "$SAN_ROOT"/.[!.]*; do
            [[ -e "$e" ]] || continue
            [[ -d "$e" && -f "$e/CMakeCache.txt" ]] || rm -rf "$e"
        done
    fi
    # Un cache que pide OTRA configuracion no se reusa: sus objetos tienen otros
    # flags. Este script no lo produce (el directorio sale de la configuracion),
    # pero un configure a mano sobre el directorio si.
    if [[ -f "$BUILD_DIR/CMakeCache.txt" ]]; then
        cached="$(sed -n 's/^WMA_TESTS_SANITIZE:[A-Z]*=//p' "$BUILD_DIR/CMakeCache.txt")"
        if [[ "$cached" != "$SANITIZE" ]]; then
            echo "build-san: $BUILD_DIR tenia WMA_TESTS_SANITIZE='$cached' y se pide '$SANITIZE': se reconstruye"
            rm -rf "$BUILD_DIR"
        fi
    fi
fi

if [[ "${CLEAN:-0}" == "1" ]]; then
    echo "Cleaning $BUILD_DIR ..."
    rm -rf "$BUILD_DIR"
fi

# El LastTest.log de ESTA corrida de la suite, en una copia propia dentro del build dir: el `ctest -N`
# de mas abajo (y cualquier `ctest --show-only`) lo pisa con uno vacio, y quien lee el log (gate.sh) lo
# necesita entero. La copia anterior se borra al arrancar para que nunca sea la de otra corrida.
SUITE_LOG="$BUILD_DIR/LastTest.suite.log"
rm -f "$SUITE_LOG"

# The "${arr[@]+"${arr[@]}"}" dance is required, not decorative: macOS ships
# bash 3.2, where `set -u` treats an empty array as unbound and aborts the
# script. GEN_ARGS is empty whenever ninja is absent, and SAN_ARGS is empty on
# every non-sanitizer run — so a plain "${arr[@]}" breaks every macOS run.
cmake -S "$SRC_DIR" -B "$BUILD_DIR" "${GEN_ARGS[@]+"${GEN_ARGS[@]}"}" \
    -DCMAKE_BUILD_TYPE=Debug \
    -DFETCHCONTENT_BASE_DIR="$DEPS_DIR" \
    "${SAN_ARGS[@]+"${SAN_ARGS[@]}"}"

JOBS="$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)"

# LA TRAZA DE ESPERAS CIEGAS (MINI-057). Este script es su DUENO: `sleepFixed` deja un
# archivo vacio por test que la llama en $BUILD_DIR/wait-trace/ (TestWait.h), y
# `check-time-dependence.sh` re-corre solo esos. Un directorio viejo no puede colarse:
# se VACIA antes de ctest, y el MANIFEST se escribe despues y solo si la traza es de
# una corrida COMPLETA:
#   - sin filtro: un -R/-E/-L/-I (o cualquier otra forma de elegir tests) deja tests
#     sin correr, y sus esperas faltan de la traza;
#   - con ctest en verde (rc 0): un test que aborta porque no pudo escribir la traza
#     (AC-057.4) no deja su archivo, asi que una suite roja tiene la traza incompleta;
#   - con el arbol quieto: el sello se toma ANTES del build y se vuelve a tomar despues de
#     ctest, y el MANIFEST solo se escribe si coinciden. Sellar solo al final daria fe de un
#     arbol que pudo cambiar entre lo que se compilo y lo que se midio.
# La traza se vacia antes del build, no solo antes de ctest.
TRACE_DIR="$BUILD_DIR/wait-trace"
rm -rf "$TRACE_DIR"
mkdir -p "$TRACE_DIR"

filtered=0
for arg in "$@"; do
    case "$arg" in
        -R*|-E*|-L*|-I*|-F*|-N*|-U*|--tests-*|--exclude-*|--label-*|--rerun-failed|--fixture-*|--show-only*|--stop-on-failure) filtered=1 ;;
    esac
done

# Sello del arbol: tree-id de HEAD + cambios + archivos nuevos no ignorados, via un
# indice temporal (no toca el real). Cambia si cambia cualquier fuente. IDENTICA a la
# de check-time-dependence.sh; si divergen, el SHA no coincide y el detector corre todo.
tree_stamp() {
    local d idx
    d="$(mktemp -d)" || return 0
    idx="$d/index"
    ( cd "$REPO_ROOT" && export GIT_INDEX_FILE="$idx" \
        && git read-tree HEAD >/dev/null 2>&1 \
        && git add -A . >/dev/null 2>&1 \
        && git write-tree 2>/dev/null ) || true
    rm -rf "$d"
}

stamp_before="$(tree_stamp)"

cmake --build "$BUILD_DIR" -j"$JOBS"

# ctest corria EN SERIE, y era el 85 % del job mas caro del CI: bajo TSan son
# 539 s de ctest contra 95 s de build. Medido en esta suite, con los 883 tests:
# 177 s en serie contra 24,6 s con -j8, y el `user` time casi igual (107 s
# contra 116 s) — o sea paralelismo puro, no un efecto de cache.
#
# Los tests son aislables por construccion: cada uno que escribe usa un nombre
# de archivo propio. Los dos nombres que se repiten (`/tmp/nope.wav`, `x.wav`)
# estan en aserciones de camino negativo que nunca escriben.
#
# CTEST_JOBS lo baja quien lo necesite —un runner con poca RAM bajo TSan, o
# depurar un flake— y un `-j` en "$@" tambien gana, porque va despues.
#
rc=0
WMA_TEST_WAIT_TRACE="$TRACE_DIR" \
    ctest --test-dir "$BUILD_DIR" --output-on-failure -j "${CTEST_JOBS:-$JOBS}" "$@" || rc=$?

if [[ -f "$BUILD_DIR/Testing/Temporary/LastTest.log" ]]; then
    cp "$BUILD_DIR/Testing/Temporary/LastTest.log" "$SUITE_LOG" \
        || echo "run-cpp-tests: no se pudo copiar el LastTest.log a $SUITE_LOG" >&2
fi

if [[ $rc -eq 0 && $filtered -eq 0 ]]; then
    stamp="$(tree_stamp)"
    if [[ -z "$stamp_before" || "$stamp" != "$stamp_before" ]]; then
        echo "wait-trace: el arbol cambio (o no se pudo sellar) entre el build y el fin de ctest; sin MANIFEST (el detector correra todo)" >&2
    else
        total="$(ctest --test-dir "$BUILD_DIR" -N | sed -n 's/^Total Tests: //p')"
        traced="$(find "$TRACE_DIR" -maxdepth 1 -type f | wc -l | tr -d ' ')"
        printf 'tree=%s\ntests=%s\ntraced=%s\n' "$stamp" "$total" "$traced" >"$TRACE_DIR/MANIFEST.tmp"
        mv "$TRACE_DIR/MANIFEST.tmp" "$TRACE_DIR/MANIFEST"
    fi
fi
exit "$rc"
