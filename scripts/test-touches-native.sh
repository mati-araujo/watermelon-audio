#!/usr/bin/env bash
# ============================================================================
# El test de scripts/touches-native.sh (MINI-056 D1). Arma repos descartables y
# afirma el veredicto Y la lista de paths mirados, porque un clasificador que
# dice "no toca" sin decir que miro es indistinguible de uno que no miro nada.
#
# Corre en segundos, sin toolchain: solo git y bash.
#
#   bash scripts/test-touches-native.sh
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUT="$REPO_ROOT/scripts/touches-native.sh"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/wma-touches-native.XXXXXX")"
[ -n "$WORK" ] && [ -d "$WORK" ] || { echo "no se pudo crear el directorio de trabajo" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0
ok() { PASS=$((PASS + 1)); printf '  ok    %s\n' "$1"; }
ko() { FAIL=$((FAIL + 1)); printf '  FALLO %s\n' "$1"; [ -n "${2:-}" ] && printf '%s\n' "$2" | sed 's/^/        | /'; }

# Un repo con master y una rama `etapa` que parte de el. Cada caso es un repo
# nuevo: un caso no puede heredar el arbol de otro.
n=0
nuevo_repo() {
    n=$((n + 1))
    local d="$WORK/r$n"
    mkdir -p "$d" && cd "$d" || exit 1
    git init -q -b master .
    git config user.email t@t && git config user.name t && git config commit.gpgsign false && git config core.hooksPath /dev/null
    mkdir -p audio/src/main/cpp/dsp audio/src/commonMain/kotlin scripts docs
    echo base >audio/src/main/cpp/dsp/a.cpp
    echo base >audio/src/commonMain/kotlin/A.kt
    echo base >scripts/run-cpp-tests.sh
    echo base >docs/x.md
    git add -A && git commit -qm base
    # master avanza DESPUES del punto de partida con un cambio nativo: si el
    # clasificador comparara contra la punta de master en vez del merge-base,
    # todo caso "no toca" daria "toca".
    git checkout -qb etapa
    git checkout -q master
    echo master-avanzo >audio/src/main/cpp/dsp/a.cpp
    git commit -qam "master avanza"
    git checkout -q etapa
}

# corre el clasificador; deja la salida en $OUT y el exit code en $RC
clasificar() { OUT="$(bash "$SUT" master 2>&1)"; RC=$?; }

caso_no_toca() { # $1 nombre
    clasificar
    if [ "$RC" -eq 1 ] && grep -q 'no toca código nativo' <<<"$OUT"; then ok "$1"; else ko "$1 (rc=$RC, esperaba 1)" "$OUT"; fi
}
caso_toca() { # $1 nombre, $2 path que tiene que nombrar
    clasificar
    if [ "$RC" -eq 0 ] && grep -qF -- "$2" <<<"$OUT"; then ok "$1"; else ko "$1 (rc=$RC, esperaba 0 nombrando $2)" "$OUT"; fi
}

echo "touches-native.sh"

# AC-056.1: una etapa que no toca ningun path de D1 -> no toca, y LISTA lo que miro.
nuevo_repo
echo cambio >audio/src/commonMain/kotlin/A.kt && echo nuevo >docs/y.md
git add -A && git commit -qm kotlin
clasificar
if [ "$RC" -eq 1 ] && grep -q 'no toca código nativo' <<<"$OUT" \
    && grep -qF 'audio/src/commonMain/kotlin/A.kt' <<<"$OUT" && grep -qF 'docs/y.md' <<<"$OUT"; then
    ok "AC-056.1 sólo Kotlin y docs: no toca, y lista los dos paths mirados"
else
    ko "AC-056.1 sólo Kotlin y docs (rc=$RC)" "$OUT"
fi

# AC-056.1: sin ningun cambio tambien es "no toca" (y lo dice: cero paths).
nuevo_repo
clasificar
if [ "$RC" -eq 1 ] && grep -q 'mirados (0)' <<<"$OUT"; then ok "AC-056.1 etapa vacía: no toca, cero paths mirados"; else ko "AC-056.1 etapa vacía (rc=$RC)" "$OUT"; fi

# AC-056.1: un .cpp FUERA de audio/src/main/cpp no es de D1.
nuevo_repo
mkdir -p harness/src && echo x >harness/src/b.cpp && git add -A && git commit -qm harness
caso_no_toca "AC-056.1 un .cpp fuera de audio/src/main/cpp no cuenta"

# AC-056.2: un .cpp bajo audio/src/main/cpp, commiteado -> toca.
nuevo_repo
echo cambio >audio/src/main/cpp/dsp/a.cpp && git commit -qam cpp
caso_toca "AC-056.2 .cpp commiteado bajo audio/src/main/cpp" "audio/src/main/cpp/dsp/a.cpp"

# AC-056.2: el arbol de trabajo cuenta: un cambio sin commitear...
nuevo_repo
echo cambio >audio/src/main/cpp/dsp/a.cpp
caso_toca "AC-056.2 .cpp modificado sin commitear" "audio/src/main/cpp/dsp/a.cpp"

# ...uno en el indice...
nuevo_repo
echo cambio >audio/src/main/cpp/dsp/a.cpp && git add -A
caso_toca "AC-056.2 .cpp en el índice" "audio/src/main/cpp/dsp/a.cpp"

# ...y un archivo nuevo sin trackear.
nuevo_repo
echo nuevo >audio/src/main/cpp/dsp/nuevo.h
caso_toca "AC-056.2 header nuevo sin trackear" "audio/src/main/cpp/dsp/nuevo.h"

# AC-056.2: un borrado tambien toca (el build cambia igual).
nuevo_repo
git rm -q audio/src/main/cpp/dsp/a.cpp && git commit -qm borra
caso_toca "AC-056.2 .cpp borrado" "audio/src/main/cpp/dsp/a.cpp"

# AC-056.2: cualquier CMakeLists.txt, en cualquier profundidad.
nuevo_repo
mkdir -p harness/x && echo x >harness/x/CMakeLists.txt && git add -A && git commit -qm cmake
caso_toca "AC-056.2 CMakeLists.txt fuera de audio/" "harness/x/CMakeLists.txt"

# AC-056.2: cualquier *.cmake.
nuevo_repo
mkdir -p audio/src/main/thirdparty && echo x >audio/src/main/thirdparty/googletest.cmake && git add -A && git commit -qm pin
caso_toca "AC-056.2 un .cmake" "audio/src/main/thirdparty/googletest.cmake"

# AC-056.2: scripts/run-cpp-tests.sh (decide como se compila la suite).
nuevo_repo
echo cambio >scripts/run-cpp-tests.sh && git commit -qam script
caso_toca "AC-056.2 scripts/run-cpp-tests.sh" "scripts/run-cpp-tests.sh"

# Un rename: cuenta el lado nativo aunque el otro no lo sea.
nuevo_repo
git mv audio/src/main/cpp/dsp/a.cpp docs/a.cpp.txt && git commit -qm mv
caso_toca "AC-056.2 rename que saca un .cpp del árbol nativo" "audio/src/main/cpp/dsp/a.cpp"

# Entradas de la suite fuera de audio/src/main/cpp (revision de MINI-056).
nuevo_repo
echo x >scripts/gen-fuzz-seeds.py && git add -A && git commit -qm seeds
caso_toca "AC-056.2 scripts/gen-fuzz-seeds.py (DEPENDS del corpus de core_tests)" "scripts/gen-fuzz-seeds.py"

# Desde un subdirectorio: ls-files --others es relativo al cwd; el veredicto no puede cambiar.
nuevo_repo
echo nuevo >"audio/src/main/cpp/dsp/nuevo b.cpp"
mkdir -p docs/sub && cd docs/sub || exit 1
clasificar
if [ "$RC" -eq 0 ] && grep -qF 'audio/src/main/cpp/dsp/nuevo b.cpp' <<<"$OUT"; then
    ok "AC-056.2 .cpp nuevo (con espacio) visto aunque se corra desde un subdirectorio"
else
    ko "AC-056.2 desde un subdirectorio (rc=$RC)" "$OUT"
fi

# Si no se puede calcular el merge-base, el veredicto NO puede ser "no toca":
# rc 2, y quien lo llama corre los sanitizers.
nuevo_repo
OUT="$(bash "$SUT" no-existe-esta-ref 2>&1)"; RC=$?
if [ "$RC" -eq 2 ]; then ok "base inexistente: rc 2 (indeterminado), nunca 1"; else ko "base inexistente (rc=$RC, esperaba 2)" "$OUT"; fi

cd "$REPO_ROOT" || exit 1
printf '\n%d ok, %d fallos\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
