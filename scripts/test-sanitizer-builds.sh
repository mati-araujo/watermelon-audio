#!/usr/bin/env bash
# ============================================================================
# El test de los builds de sanitizers locales (MINI-056 D2, D3, D5). PESADO:
# compila la suite de host bajo TSan y bajo ASan/UBSan (la primera vez, la
# suite entera; despues, incremental). No va en gate.sh ni en el CI: se corre a
# mano cuando se toca run-cpp-tests.sh, el CMakeLists de la suite o gate.sh.
#
#   bash scripts/test-sanitizer-builds.sh                  # todo
#   bash scripts/test-sanitizer-builds.sh thread           # un tramo: thread | asan | alterna | tiempos
#
# Que afirma, y por que asi:
#   - Tocar el canario recompila SOLO el canario (D2), y una corrida sin cambios
#     no recompila nada; tampoco alternando configuraciones. Se lee la salida de
#     `cmake --build`, no el reloj: un reloj bajo carga no prueba nada.
#   - El canario RECOMPILADO en el build reusado conserva la instrumentacion
#     (`nm`: `__tsan_`/`__asan_`). Un build reusado sin flags pasaria la suite en
#     verde sin ver una sola carrera.
#   - El build reusado DETECTA: el canario (tests/sanitizer_canary.cpp) siembra
#     una carrera y un desborde de heap; el sanitizer los tiene que ver. Y su
#     control (`ninguno`) sale en 0, para que el rojo no sea un crash cualquiera.
#   - GATE_TIMINGS_FILE (D3): gate.sh deja una linea por paso.
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_DIR="$REPO_ROOT/audio/src/main/cpp/tests"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/wma-san-builds.XXXXXX")"
[ -n "$WORK" ] && [ -d "$WORK" ] || { echo "no se pudo crear el directorio de trabajo" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT
cd "$REPO_ROOT" || exit 1

TRAMOS=("$@")
[ ${#TRAMOS[@]} -eq 0 ] && TRAMOS=(thread asan alterna tiempos)

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); printf '  ok    %s\n' "$1"; }
ko() { FAIL=$((FAIL + 1)); printf '  FALLO %s\n' "$1"; [ -n "${2:-}" ] && tail -n 30 "$2" | sed 's/^/        | /'; }

# Un filtro chico y real: la corrida ejerce ctest sin pagar la suite entera.
FILTRO='LockFreeRingBuffer'

# $1 config (SANITIZE), $2 log. Corre run-cpp-tests.sh como lo corre el ci-l2.
correr() {
    env SANITIZE="$1" CTEST_JOBS=4 \
        ASAN_OPTIONS=abort_on_error=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
        TSAN_OPTIONS=halt_on_error=1:second_deadlock_stack=1 \
        bash scripts/run-cpp-tests.sh -R "$FILTRO" >"$2" 2>&1
}

# Lineas de `cmake --build` que delatan trabajo (Ninja y Makefiles).
recompilo() { grep -qE 'Building (CXX|C) object|Linking (CXX|C) (executable|static library)' "$1"; }

# Lo que recompilo una corrida: los objetos de `cmake --build`, uno por linea.
objetos() { grep -oE 'Building (CXX|C) object [^ ]+' "$1" | sed 's/^Building [A-Z]* object //'; }

CANARIO_SRC="$SRC_DIR/sanitizer_canary.cpp"

# $1 config, $2 dir esperado, $3 simbolo del runtime, $4 mutacion, $5 lo que el sanitizer tiene que decir
tramo() {
    local cfg="$1" dir="$SRC_DIR/build-san/$2" sym="$3" mut="$4" msg="$5"
    local l1="$WORK/$2-1.log" l2="$WORK/$2-2.log" l3="$WORK/$2-3.log" lc="$WORK/$2-canario.log"
    echo "== $cfg -> build-san/$2"

    correr "$cfg" "$l1"; local rc1=$?
    # Por separado: el directorio es D2; el rc de la corrida puede caer por otra cosa
    # (un discovery de gtest que vence bajo carga) y no tiene que tapar el resto.
    if [ ! -f "$dir/CMakeCache.txt" ]; then
        ko "AC-056.4 la corrida no construyó en build-san/$2 (rc=$rc1)" "$l1"; return
    fi
    if [ "$rc1" -eq 0 ]; then ok "AC-056.4 primera corrida verde, en build-san/$2"; else ko "AC-056.4 primera corrida roja (rc=$rc1)" "$l1"; fi

    # El camino que D2 abre: recompilar UNA unidad en un directorio que ya no se borra.
    # `touch` cambia solo el mtime: el arbol sigue limpio. La corrida tiene que
    # recompilar el canario y NADA mas, y el canario recompilado tiene que seguir
    # instrumentado y detectando: eso es lo que un build reusado sin flags perderia.
    touch "$CANARIO_SRC"
    correr "$cfg" "$l2"; local rc2=$?
    local objs; objs="$(objetos "$l2")"
    if [ "$rc2" -eq 0 ] && [ -n "$objs" ] && ! grep -qv 'sanitizer_canary.cpp' <<<"$objs"; then
        ok "AC-056.4 tras tocar el canario ($cfg) recompila sólo el canario"
    else
        ko "AC-056.4 tras tocar el canario ($cfg): rc=$rc2, objetos recompilados: $(printf '%s' "$objs" | tr '\n' ' ')" "$l2"
    fi

    # AC-056.4: el binario recompilado en el build reusado conserva la instrumentacion.
    if [ -x "$dir/sanitizer_canary" ] && nm "$dir/sanitizer_canary" 2>/dev/null | grep -q "$sym"; then
        ok "AC-056.4 build-san/$2 reusado conserva $sym (nm del canario recompilado)"
    else
        ko "AC-056.4 build-san/$2 sin canario o sin $sym"
    fi

    # El control: sin mutacion, el canario sale en 0.
    if [ -x "$dir/sanitizer_canary" ] && "$dir/sanitizer_canary" ninguno >"$lc" 2>&1; then
        ok "AC-056.3 control: el canario sin mutación sale en 0"
    else
        ko "AC-056.3 control: el canario sin mutación no salió en 0" "$lc"
    fi

    # AC-056.3: la mutacion sembrada es ROJA sobre el build reusado, y por el motivo correcto.
    env ASAN_OPTIONS=abort_on_error=1 TSAN_OPTIONS=halt_on_error=1 \
        "$dir/sanitizer_canary" "$mut" >"$lc" 2>&1; local rcm=$?
    if [ "$rcm" -ne 0 ] && grep -q "$msg" "$lc"; then
        ok "AC-056.3 $mut sembrado: rojo ($msg) sobre build-san/$2 reusado"
    else
        ko "AC-056.3 $mut sembrado: rc=$rcm, sin '$msg'" "$lc"
    fi

    # AC-056.4: dos corridas seguidas sin cambios: la segunda no recompila nada.
    correr "$cfg" "$l3"; local rc3=$?
    if [ "$rc3" -eq 0 ] && ! recompilo "$l3"; then
        ok "AC-056.4 corrida siguiente sin cambios ($cfg): no recompila"
    else
        ko "AC-056.4 corrida siguiente sin cambios ($cfg) recompiló o falló (rc=$rc3)" "$l3"
    fi
}

# Alternar configuraciones (la secuencia real del ci-l2: suite normal, ASan, TSan) no puede
# recompilar nada que no cambio. Lo rompia el build de googletest compartido en .deps: cada
# configuracion recompilaba gtest-all/gmock-all con sus flags y relinkeaba todo.
tramo_alterna() {
    echo "== alternar: normal -> thread -> address,undefined -> thread"
    local la="$WORK/alt-normal.log" lt="$WORK/alt-thread.log" lu="$WORK/alt-asan.log" l="$WORK/alt-thread-2.log"
    env CTEST_JOBS=4 bash scripts/run-cpp-tests.sh -R "$FILTRO" >"$la" 2>&1
    correr thread "$lt"
    correr address,undefined "$lu"
    correr thread "$l"; local rc=$?
    if [ "$rc" -eq 0 ] && ! recompilo "$l"; then
        ok "AC-056.4 thread tras normal y asan: no recompila nada"
    else
        ko "AC-056.4 thread tras normal y asan recompiló (rc=$rc): $(objetos "$l" | head -5 | tr '\n' ' ')" "$l"
    fi
}

tramo_tiempos() {
    echo "== GATE_TIMINGS_FILE"
    local tf="$WORK/tiempos.tsv" lg="$WORK/gate.log"
    # AC-056.5: definida la variable, gate.sh deja una linea por paso.
    GATE_TIMINGS_FILE="$tf" bash scripts/gate.sh --only cpp-tests-macos >"$lg" 2>&1; local rc=$?
    if [ "$rc" -ne 0 ]; then ko "AC-056.5 gate.sh --only cpp-tests-macos rojo (rc=$rc)" "$lg"; return; fi
    if [ ! -s "$tf" ]; then ko "AC-056.5 el archivo de tiempos no existe o está vacío" "$lg"; return; fi
    local pasos lineas
    pasos="$(grep -cE '^  [a-z0-9-]+:[a-z0-9-]+ +[0-9]+s +rc=' "$lg")"
    lineas="$(wc -l <"$tf" | tr -d ' ')"
    # fecha ISO 8601 \t sha (hex, quizas +sucio) \t gate:paso \t segundos \t rc
    local malas
    malas="$(awk -F'\t' 'NF != 5 || $1 !~ /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+[-+][0-9:]+$/ || $2 !~ /^[0-9a-f]{7,40}(\+sucio)?$/ || $3 !~ /^[a-z0-9-]+:[a-z0-9-]+$/ || $4 !~ /^[0-9]+$/ || $5 !~ /^[0-9]+$/' "$tf")"
    if [ -n "$malas" ] || [ "$lineas" -ne "$pasos" ] || [ "$lineas" -lt 1 ]; then
        ko "AC-056.5 líneas=$lineas pasos del resumen=$pasos; mal formadas: ${malas:-ninguna}" "$tf"
    elif ! awk -F'\t' '$3 == "cpp-tests-macos:suite" { f = 1 } END { exit !f }' "$tf"; then
        ko "AC-056.5 falta cpp-tests-macos:suite en el archivo" "$tf"
    else
        ok "AC-056.5 una línea por paso ($lineas) con fecha, sha, paso, segundos y rc"
    fi
}

for t in "${TRAMOS[@]}"; do
    case "$t" in
        thread)  tramo thread thread __tsan_ race 'ThreadSanitizer: data race' ;;
        asan)    tramo address,undefined address-undefined __asan_ heap-overflow 'AddressSanitizer: heap-buffer-overflow' ;;
        alterna) tramo_alterna ;;
        tiempos) tramo_tiempos ;;
        *) echo "tramo desconocido: $t (thread | asan | alterna | tiempos)" >&2; exit 2 ;;
    esac
done

printf '\n%d ok, %d fallos\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
