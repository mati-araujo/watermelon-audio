#!/usr/bin/env bash
# ============================================================================
# ¿La rama toca código nativo? Lo usa el gate local para decidir si paga los
# sanitizers (MINI-056 D1). El CI no lo usa: ahi `cpp-tests-asan` y
# `cpp-tests-tsan` corren en todo PR con código, que es la red de esta decision.
#
#   bash scripts/touches-native.sh [base]     # base por defecto: origin/master
#
# Es una VISTA de scripts/affected-gates.py (REQ-074, AC-074.15): la marca
# «nativa» es una columna de la tabla de ese filtro, y acá no hay ninguna regla
# de paths. Mira el diff de HEAD contra su merge-base con <base>, MAS el arbol de
# trabajo (indice, sin commitear y archivos nuevos no ignorados).
#
# Siempre imprime los paths que miro. Exit code:
#   0  toca código nativo (nombra cuales)
#   1  no toca código nativo
#   2  no se pudo decidir (base inexistente, sin merge-base, filtro roto o sin
#      python3, salida vacia o invalida): quien llama tiene que tratarlo como
#      "toca". Nunca se degrada a 1.
# ============================================================================
set -uo pipefail

FILTRO="$(dirname "$0")/affected-gates.py"
BASE="${1:-origin/master}"

indeterminado() { printf 'touches-native: %s: indeterminado\n' "$1" >&2; exit 2; }

command -v python3 >/dev/null 2>&1 || indeterminado "no hay python3"
OUT="$(python3 "$FILTRO" --arbol --nativa --base "$BASE")"; RC=$?
case "$RC" in
    0|1) ;;
    *) [ -z "$OUT" ] || printf '%s\n' "$OUT" >&2
       indeterminado "el filtro no pudo decidir (rc $RC)" ;;
esac

# Un rc 1 de un filtro que ni arranco (Python con un error de sintaxis sale 1) es
# justo un "no toca" falso: sólo vale con la salida completa y coherente.
case "$OUT" in
    "paths mirados ("*) ;;
    *) indeterminado "salida del filtro vacia o invalida" ;;
esac
if [ "$RC" -eq 0 ]; then
    grep -q '^toca código nativo (' <<<"$OUT" || indeterminado "rc 0 sin «toca código nativo»"
else
    [ "${OUT##*$'\n'}" = 'no toca código nativo' ] || indeterminado "rc 1 sin «no toca código nativo»"
fi

printf '%s\n' "$OUT"
exit "$RC"
