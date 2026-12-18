#!/usr/bin/env bash
# ============================================================================
# Espera a que terminen las ocho celdas del run `push` del CI para UN commit y deja
# el JSON de sus jobs, para que `gate-attestation.py probada` decida.
#
#   scripts/wait-for-ci.sh <commit-sha> <archivo-de-jobs>
#
# Es un bucle fino: toda la lectura de la API (el run de mayor run_number, sus jobs
# en la ultima ejecucion, el paginado completo, el total_count) vive en
# `gate-attestation.py jobs-del-run`, que se prueba con respuestas grabadas. Nada de
# `steps` ni de la conclusion del run entero (D71: gate-final no es una celda y el
# publish decide por las ocho celdas, no por el). El workflow no se elige: es una constante del script.
#
# CONTRATO — fail-closed:
#   exit 0  el run termino, el archivo quedo escrito.
#   exit 1  TODO lo demas: negativa definitiva (una de Linux sin success, una celda
#           en failure), techo vencido, un rc que no conozco. Ante la duda NO se
#           publica: se arregla la causa (lo que dice la negativa) y se vuelve a disparar.
# rc de `jobs-del-run`: 0 listo · 10 todavia no o API ilegible (reintentar) · 11 negativa.
# ============================================================================
set -uo pipefail

SHA="${1:?uso: scripts/wait-for-ci.sh <commit-sha> <archivo-de-jobs>}"
SALIDA="${2:?uso: scripts/wait-for-ci.sh <commit-sha> <archivo-de-jobs>}"
AQUI="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CEILING="${WAIT_CEILING_SECONDS:-2700}"   # 45 min: el CI tarda ~17, con margen
INTERVAL="${WAIT_INTERVAL_SECONDS:-30}"    # 30 s: la API de Actions tiene rate limit

echo "esperando a que terminen las celdas del CI (push) sobre $SHA"
deadline=$(( $(date +%s) + CEILING ))

while :; do
    ultimo="$(python3 -I "$AQUI/gate-attestation.py" jobs-del-run --sha="$SHA" --salida "$SALIDA" 2>&1 >/dev/null)"
    rc=$?
    case "$rc" in
        0)
            echo "CI terminado sobre $SHA: jobs en $SALIDA"
            exit 0
            ;;
        10)
            ;;
        11)
            echo "$ultimo" >&2
            echo "negativa definitiva sobre $SHA — NO se publica" >&2
            exit 1
            ;;
        *)
            echo "jobs-del-run salió con $rc, que no es un rc que conozca — NO se publica: $ultimo" >&2
            exit 1
            ;;
    esac

    if [ "$(date +%s)" -ge "$deadline" ]; then
        echo "venció el techo de ${CEILING}s esperando al CI de $SHA — NO se publica" >&2
        echo "último estado: $ultimo" >&2
        echo "sale así: si el último estado nombra un run, esperá a que termine o cancelalo (gh run cancel <run>) y relanzá lo fallido; si dice que no hay run push de S o que la API no se pudo leer, no hay nada que cancelar: esperá a que corra o arreglá el acceso a gh; volvé a disparar" >&2
        exit 1
    fi
    echo "  ... $ultimo"
    sleep "$INTERVAL"
done
