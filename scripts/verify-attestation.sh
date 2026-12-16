#!/usr/bin/env bash
# ============================================================================
# El lado CI de la atestacion local. Contesta UNA pregunta:
#
#   ¿Existe una prueba, sobre ESTE contenido exacto, de que <gate> ya corrio
#   verde en la maquina del desarrollador?
#
#   bash scripts/verify-attestation.sh <ios|build|cpp-tests-macos>
#
# Lo llama el paso `atestadas` del job `changes` (ubuntu), una vez por gate y con su propio
# GITHUB_OUTPUT: un job atestado queda `skipped` sin esperar su runner. Ese paso toma `valid=true`
# sólo si esta salida es exactamente esa línea.
#
# CONTRATO, y es lo unico que hay que tener en la cabeza al tocarlo:
#
#   1. SIEMPRE termina con exit 0. Nunca hace fallar al job. Un verificador que
#      puede morir convierte un gate en un check colgado, y un check requerido
#      que no reporta bloquea el PR PARA SIEMPRE (es lo que paso con
#      `paths-ignore` y por lo que existe el job `changes`).
#
#   2. Emite `valid=true` UNICAMENTE si todo cerro. Cualquier otra cosa —falta
#      el archivo, el digest no coincide, un pin no matchea, el JSON esta roto,
#      python no esta, el evento no es un pull_request, o algo que ni previmos—
#      emite `valid=false` y el gate corre entero. La atestacion es un camino
#      rapido, no una excepcion: ante la duda se gasta de mas, nunca se saltea.
#
#   3. `false` es el default, seteado ANTES de mirar nada. Todo camino que no
#      llegue explicitamente al final deja `false` puesto.
#
# Notese que el punto 1 y el "ponerlo rojo ante lo inesperado" no se contradicen:
# ante lo inesperado el gate CORRE, y si el codigo esta mal el gate lo pone rojo.
# El rojo lo pone el trabajo real, no el verificador.
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

GATE="${1:-}"
ATTESTATION=".github/local-gate.json"
PINS=".github/toolchain-pins.json"
SCHEMA=1

# UNA sola escritura del output, hecha por el trap de EXIT. Deliberadamente NO
# se escribe `false` al principio y `true` al final: eso dependeria de que
# Actions se quede con la ultima escritura de una misma clave, y todo el
# esquema cuelga de este valor. Con el trap hay exactamente una escritura, y el
# default es el seguro: cualquier salida —incluido un `set -u` que explote o
# una señal— deja `false`.
VALID=false
on_exit() {
    [ -n "${GITHUB_OUTPUT:-}" ] && printf 'valid=%s\n' "$VALID" >> "$GITHUB_OUTPUT"
    return 0
}
trap on_exit EXIT

reject() { printf '  RECHAZADA: %s\n' "$*"; printf '  → el gate corre entero.\n'; exit 0; }

# El runner de Actions lee como comando toda linea que empiece con `::` y todo `##[`: lo que viene
# de afuera (argumento, evento y, abajo, el contenido de local-gate.json) sale por una lista blanca.
limpio() { printf '%s' "$1" | LC_ALL=C tr -c 'A-Za-z0-9 ._=,/-' '?' | cut -c1-120; }
GATE_S="$(limpio "$GATE")"

printf '== atestacion local, gate "%s" ==\n' "$GATE_S"

case "$GATE" in
    ios|build|cpp-tests-macos) ;;
    *) reject "gate desconocido: '$GATE_S'" ;;
esac

# La atestacion vale SOLO en pull_request. En `push: master` el CI paga su costo
# entero siempre, sin excepcion: es el commit que se tagea y se publica, y es lo
# unico que verifica el resultado del squash —que ningun job vio— con el mismo
# toolchain que despues construye el artefacto.
EVENT="${GITHUB_EVENT_NAME:-}"
if [ "$EVENT" != "pull_request" ]; then
    reject "el evento es '$(limpio "${EVENT:-<vacio>}")', no pull_request"
fi

[ -f "$ATTESTATION" ] || reject "no hay $ATTESTATION"
[ -f "$PINS" ]        || reject "no hay $PINS"
command -v python3 >/dev/null 2>&1 || reject "no hay python3 para recomputar el digest"

# El digest se recomputa con la MISMA implementacion que lo emitio
# (scripts/gate-digest.py). Y como ese script esta entre los archivos que el
# digest cubre, cambiar el algoritmo invalida automaticamente toda atestacion
# vieja: no hace falta versionar nada a mano.
ACTUAL="$(python3 scripts/gate-digest.py 2>/dev/null)" || reject "no se pudo recomputar el digest"
[ -n "$ACTUAL" ] || reject "el digest recomputado salio vacio"

python3 - "$ATTESTATION" "$PINS" "$GATE" "$ACTUAL" "$SCHEMA" <<'PY'
import json, re, sys

att_path, pins_path, gate, actual, schema = sys.argv[1:6]

def san(valor, largo=120):
    # Todo lo que sale a stdout pasa por aca: el runner de Actions lee `::` al inicio de linea y `##[`
    # en cualquier parte como comandos, y el archivo atestado es del PR. Sin controles ni saltos.
    s = "".join(c if " " <= c <= "~" else "?" for c in str(valor))
    s = re.sub(r"##+\[", lambda m: " ".join(m.group()), s)
    s = re.sub(r"::+", lambda m: " ".join(m.group()), s)
    return s if len(s) <= largo else s[:largo - 3] + "..."

def reject(msg):
    print(f"  RECHAZADA: {san(msg, 200)}")
    raise SystemExit(1)

def main():
    try:
        att = json.load(open(att_path))
        pins = json.load(open(pins_path))
    except Exception as exc:
        reject(f"JSON ilegible: {type(exc).__name__}")

    if att.get("schema") != int(schema):
        reject(f"schema {att.get('schema')!r}, se esperaba {schema}")

    claimed = att.get("digest")
    if not isinstance(claimed, str) or not claimed:
        reject("no trae campo 'digest'")
    if claimed != actual:
        print(f"    atestado : {san(claimed)}")
        print(f"    real     : {san(actual)}")
        reject("el contenido cambio desde que se corrio el gate")

    entry = (att.get("gates") or {}).get(gate)
    if not isinstance(entry, dict):
        reject(f"la atestacion no cubre el gate '{gate}'")
    if entry.get("status") != "pass":
        reject(f"el gate '{gate}' figura como {entry.get('status')!r}")

    # Los pins: un verde con Xcode 26.6 no dice nada sobre Xcode 27. Se comparan
    # TODAS las claves del archivo de pins, asi que agregar una nueva endurece el
    # chequeo sin tocar este script.
    versions = att.get("versions") or {}
    for key, want in pins.items():
        if key.startswith("_"):
            continue
        got = versions.get(key)
        if got != want:
            reject(f"toolchain '{key}': atestado {got!r}, pin {want!r}")

    print(f"    digest  {san(actual)}")
    print(f"    gate    {san(gate)}: pass ({san(entry.get('seconds'))}s en local)")
    print(f"    creada  {san(att.get('created_utc'))} sobre {san(str(att.get('head'))[:8])}")

try:
    main()
except Exception as exc:  # un JSON hostil (RecursionError, tipos raros) rechaza sin traceback
    reject(f"error interno: {type(exc).__name__}")
PY

if [ $? -ne 0 ]; then
    printf '  → el gate corre entero.\n'
    exit 0
fi

printf '  VALIDA — el gate "%s" ya corrio verde sobre este contenido.\n' "$GATE"
VALID=true
exit 0
