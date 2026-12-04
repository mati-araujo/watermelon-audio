#!/usr/bin/env bash
# ============================================================================
# ¿La rama toca código nativo? Lo usa el gate local para decidir si paga los
# sanitizers (MINI-056 D1). El CI no lo usa: ahi `cpp-tests-asan` y
# `cpp-tests-tsan` corren en todo PR con código, que es la red de esta decision.
#
#   bash scripts/touches-native.sh [base]     # base por defecto: origin/master
#
# Mira el diff de HEAD contra su merge-base con <base>, MAS el arbol de trabajo
# (indice, cambios sin commitear y archivos nuevos no ignorados). Cuenta como
# nativo cualquier path, de cualquier lado de un rename, que sea:
#   - algo bajo audio/src/main/cpp/
#   - un CMakeLists.txt o un *.cmake, en cualquier lugar
#   - scripts/run-cpp-tests.sh
#   - scripts/gen-fuzz-seeds.py y docs/tuner/accuracy_contract.md (entradas de
#     la suite que viven afuera: ver es_nativo)
# La regla nombra paths, no modulos: no hay un mapa que pueda envejecer.
#
# Siempre imprime los paths que miro. Exit code:
#   0  toca código nativo (nombra cuales)
#   1  no toca código nativo
#   2  no se pudo decidir (base inexistente, sin merge-base): quien llama tiene
#      que tratarlo como "toca". Nunca se degrada a 1.
# ============================================================================
set -uo pipefail

# Desde la raiz: `git ls-files --others` da paths relativos al cwd y solo bajo el
# cwd, asi que desde un subdirectorio un .cpp nuevo se perdia (un "no toca" falso).
TOP="$(git rev-parse --show-toplevel 2>/dev/null)" && cd "$TOP" || {
    printf 'touches-native: no es un repo git: indeterminado\n' >&2; exit 2; }

BASE="${1:-origin/master}"

if ! git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null; then
    printf 'touches-native: la base %s no existe: indeterminado\n' "$BASE" >&2
    exit 2
fi
if ! MB="$(git merge-base HEAD "$BASE" 2>/dev/null)"; then
    printf 'touches-native: HEAD no tiene merge-base con %s: indeterminado\n' "$BASE" >&2
    exit 2
fi

# --no-renames: un rename sale como borrado + alta, asi los DOS lados quedan en
# la lista. -z y el corte por NUL: un path con espacios o comillas no se rompe.
lista() {
    {
        git diff --name-only --no-renames -z "$MB" || return 1     # commits de la rama + arbol trackeado
        git ls-files --others --exclude-standard -z || return 1    # nuevos sin trackear
    } | tr '\0' '\n' | LC_ALL=C sort -u
}
if ! PATHS="$(lista)"; then
    printf 'touches-native: git diff fallo: indeterminado\n' >&2
    exit 2
fi

es_nativo() {
    case "$1" in
        audio/src/main/cpp/*) return 0 ;;
        CMakeLists.txt|*/CMakeLists.txt) return 0 ;;
        *.cmake) return 0 ;;
        scripts/run-cpp-tests.sh) return 0 ;;
        # Entradas de la suite que viven fuera de esos paths: el generador del corpus
        # semilla que core_tests pasa a los parsers bajo ASan (DEPENDS en
        # core/tests/CMakeLists.txt) y el contrato que leen los tests de analysis.
        scripts/gen-fuzz-seeds.py|docs/tuner/accuracy_contract.md) return 0 ;;
    esac
    return 1
}

total=0
nativos=()
while IFS= read -r p; do
    [ -n "$p" ] || continue
    total=$((total + 1))
    es_nativo "$p" && nativos+=("$p")
done <<<"$PATHS"

printf 'paths mirados (%d) contra el merge-base %s con %s:\n' "$total" "$(git rev-parse --short "$MB")" "$BASE"
[ -n "$PATHS" ] && printf '%s\n' "$PATHS" | sed 's/^/  /'

if [ ${#nativos[@]} -gt 0 ]; then
    printf 'toca código nativo (%d):\n' "${#nativos[@]}"
    printf '  %s\n' "${nativos[@]}"
    exit 0
fi
printf 'no toca código nativo\n'
exit 1
