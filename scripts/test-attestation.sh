#!/usr/bin/env bash
# ============================================================================
# Los guardianes de la atestacion: lo que el CI y gate.sh se prometen entre si y que ningun otro test cubre.
# Que el verificador del CI (`gate-attestation.py verificar`) rechace lo que tiene que rechazar lo prueban
# scripts/test-gate-attestation.py y los mutantes de scripts/mutate-gate-attestation.py; que el paso `atestadas`
# de ci.yml lo llame bien, scripts/test-gate-final.py.
#
# Corre en segundos, sin toolchain: solo git y python3. Por eso vive en el job `lints` de ubuntu y no en
# ninguno de macOS.
#
#   bash scripts/test-attestation.sh
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# `mktemp -d -t NOMBRE` es un macOS-ismo: GNU coreutils exige un template con
# al menos tres X y falla. Este script corre en ubuntu, asi que va la forma que
# entienden los dos. Y se verifica: sin esta guarda, un $WORK vacio manda todo
# a la raiz y el test reporta 14 fallos por el motivo equivocado.
WORK="$(mktemp -d "${TMPDIR:-/tmp}/wma-attest-test.XXXXXX")"
[ -n "$WORK" ] && [ -d "$WORK" ] || { echo "no se pudo crear el directorio de trabajo" >&2; exit 1; }
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0

# Los guardianes leen el arbol de este checkout (D98: el clon con una atestacion fabricada, que existia para el
# verificador viejo, salio con el).
cd "$REPO_ROOT"

# La atestacion es segura porque `push: master`
# corre cada celda afectada contra su base (AC-074.9) — es la segunda linea que
# respalda al camino rapido. Pero eso sólo vale si el CI de master no se puede cancelar, y con el grupo de
# concurrencia derivado del ref se cancelaba el 21% de las veces (ver el
# comentario del bloque `concurrency:` en ci.yml, que trae la medición).
#
# ALCANCE, y hay que leerlo literal: esto detecta la DERIVA —que alguien
# simplifique el grupo y le saque el SHA— y NADA MAS. No dice que la expresión
# resuelva bien: eso no es verificable desde un job, sólo conductualmente (dos
# runs de grupos distintos que tienen que sobrevivir juntos). Un verde acá NO es
# "el esquema anda"; es "nadie borró la pieza".
printf '\n== el CI de master no puede cancelarse (ci.yml) ==\n'
if python3 - <<'PY' > "$WORK/concurrency.log" 2>&1
import re, sys

text = open(".github/workflows/ci.yml", encoding="utf-8").read()

# El bloque de nivel superior, no el de un job. Fail-closed si no hay
# exactamente uno: 0 → el bloque se movió y este chequeo quedó ciego; >1 →
# ambiguo. En los dos casos se falla, no se adivina.
blocks = re.findall(r"^concurrency:\n((?:[ \t]+\S.*\n|[ \t]*\n)+)", text, re.M)
if len(blocks) != 1:
    sys.exit(f"esperaba exactamente un bloque `concurrency:` de nivel superior, hay {len(blocks)}")

body = blocks[0]
group = re.search(r"^\s*group:\s*(.+?)\s*$", body, re.M)
cancel = re.search(r"^\s*cancel-in-progress:\s*(.+?)\s*$", body, re.M)
if not group or not cancel:
    sys.exit(f"el bloque `concurrency:` no trae group/cancel-in-progress:\n{body}")

g = group.group(1)
faltan = [t for t in ("github.event_name == 'push'", "github.sha") if t not in g]
if faltan:
    sys.exit(
        "el grupo de concurrencia ya no deriva del SHA en `push`; falta "
        + ", ".join(repr(t) for t in faltan)
        + f"\n  group: {g}\n"
        "  Con el mismo grupo para todo master, cada merge cancela el CI del\n"
        "  merge anterior — y desde local-first ese es el unico lugar donde\n"
        "  ios/build/cpp-tests-macos se ejecutan de verdad."
    )

# Si esto dejara de ser `true`, los PRs pararian de cancelar sus runs viejos: no
# es inseguro, pero es un cambio de comportamiento que nadie pidio y que este
# archivo es el unico lugar donde se afirma.
if cancel.group(1) != "true":
    sys.exit(f"cancel-in-progress dejo de ser `true` (es {cancel.group(1)!r}): los PRs ya no cancelan runs viejos")

print(f"grupo por SHA en push: {g}")
PY
then
    printf '  ok    %s\n' "$(cat "$WORK/concurrency.log")"
    PASS=$(( PASS + 1 ))
else
    printf '  FALLO el grupo de concurrencia derivó\n'
    sed 's/^/        /' "$WORK/concurrency.log"
    FAIL=$(( FAIL + 1 ))
fi

# La tercera pieza del mismo trato, y la que cubre el lado EMISOR. El verificador
# del CI es incapaz de ver este modo de falla: compara el digest atestado
# contra el arbol pusheado y los dos coinciden. Lo que no coincide es lo que los
# gates realmente ejecutaron.
#
# `gate.sh` chequea que el arbol este limpio ANTES de correr los gates y arma la
# atestacion DESPUES. Entre las dos cosas hay entre 2 y 25 minutos, y todo lo que
# entre al indice en esa ventana se atesta sin haber corrido por ningun gate.
# Auditado el 2026-08-05 sobre 12 PRs: nunca se disparo. El arreglo es
# re-chequear el digest de cada celda y el arbol antes de escribir la atestacion.
#
# Desde REQ-074 S2 la escritura la hace `gate-attestation.py registrar` (una sola
# implementacion; el heredoc de Python de gate.sh desaparecio), asi que el guardian
# busca esa llamada como el punto de no retorno. Sigue vigilando lo mismo:
# el digest de arranque, su paso a `registrar` (que lo compara con el de ahora) y el
# re-chequeo del arbol, todo ANTES de escribir.
#
# ALCANCE, literal, igual que el guardian de arriba: esto detecta que alguien
# BORRE el re-chequeo, y nada mas. No prueba que la ventana este cerrada —eso
# solo se ve corriendo el gate con una mutacion en el medio, que es lo que hace
# test-gate-stubs.py—. Un verde aca es "nadie saco la pieza", no "el esquema anda".
# Para que el guardian no sea decorativo, abajo se lo corre sobre copias de gate.sh a las
# que se les saca cada pieza y tiene que ponerse rojo con cada una.
cat > "$WORK/guardian-toctou.py" <<'PY'
import sys

ruta = sys.argv[1]
lines = [ln for ln in open(ruta, encoding="utf-8").read().splitlines() if not ln.lstrip().startswith("#")]

def first(pred, desc):
    for i, ln in enumerate(lines):
        if pred(ln):
            return i
    sys.exit(f"no se encontro {desc} en {ruta}")

# El digest de arranque de cada celda tiene que existir y salir de gate-attestation.py: sin el, no
# hay contra que comparar y el re-chequeo de abajo seria decorativo.
t0 = first(
    lambda ln: "START_DIGESTS=" in ln and "gate-attestation.py digest" in ln,
    "la captura del digest de arranque (`START_DIGESTS=...gate-attestation.py digest`)",
)

# El punto de no retorno: la linea que arma el documento que se escribe. Todo
# chequeo tiene que estar ANTES; uno posterior no evita nada.
write = first(
    lambda ln: "gate-attestation.py registrar" in ln,
    "la escritura de la atestacion (`gate-attestation.py registrar`)",
)
if any('python3 - "$ATTESTATION"' in ln for ln in lines):
    sys.exit("gate.sh volvio a escribir la atestacion con un heredoc de Python: tiene que haber una sola implementacion")
if t0 > write:
    sys.exit("la captura del digest de arranque quedo DESPUES de escribir la atestacion")

# La comparacion la hace `registrar` (D98: el digest viejo de todo el arbol salio): gate.sh tiene que pasarle
# los digests de arranque en la corrida (`"arranque":{"digests":...}`, que arma `armar_corrida`).
cmp_ = [i for i, ln in enumerate(lines) if '"arranque"' in ln and "digests_json" in ln]
if not cmp_:
    sys.exit(
        "gate.sh ya no le pasa a registrar el digest de arranque de cada celda.\n"
        "  Sin esa comparacion, un `git add` durante los gates queda atestado sin\n"
        "  que ningun gate lo haya visto, y el CI lo honra: el digest atestado y el\n"
        "  real coinciden, porque los dos son el contenido nuevo."
    )
if min(cmp_) > write:
    sys.exit("la comparacion de digests quedo DESPUES de escribir la atestacion: no evita nada")

# Y el arbol: un cambio de prosa no mueve el digest, asi que el digest solo no
# alcanza para afirmar que los gates corrieron sobre lo que hay ahora.
dirt = [i for i, ln in enumerate(lines) if "git status --porcelain" in ln]
if len(dirt) < 2:
    sys.exit("gate.sh dejo de re-chequear el arbol antes de atestar (falta el segundo `git status --porcelain`)")
if not any(t0 < i < write for i in dirt):
    sys.exit("el re-chequeo del arbol no esta entre la captura del digest y la escritura de la atestacion")

print(f"re-chequeo presente: digest en linea {min(cmp_) + 1}, arbol antes de la linea {write + 1}")
PY
printf '\n== gate.sh no atesta lo que los gates no corrieron ==\n'
if python3 "$WORK/guardian-toctou.py" scripts/gate.sh > "$WORK/toctou.log" 2>&1
then
    printf '  ok    %s\n' "$(cat "$WORK/toctou.log")"
    PASS=$(( PASS + 1 ))
else
    printf '  FALLO gate.sh puede atestar contenido que no corrio\n'
    sed 's/^/        /' "$WORK/toctou.log"
    FAIL=$(( FAIL + 1 ))
fi

# El guardian tiene que saber fallar: a cada copia le falta una pieza del re-chequeo.
guardian_rojo() {  # guardian_rojo <nombre> <motivo esperado> <awk programa>
    local name="$1" reason="$2" prog="$3"
    local copia="$WORK/gate-sin-$name.sh"
    awk "$prog" scripts/gate.sh > "$copia"
    if cmp -s "$copia" scripts/gate.sh; then
        printf '  FALLO guardian sin %s — la mutacion no cambio gate.sh (ancla perdida)\n' "$name"
        FAIL=$(( FAIL + 1 ))
        return
    fi
    if python3 "$WORK/guardian-toctou.py" "$copia" > "$WORK/guardian-$name.log" 2>&1; then
        printf '  FALLO guardian sin %s — el guardian siguio verde\n' "$name"
        FAIL=$(( FAIL + 1 ))
    elif ! grep -qF "$reason" "$WORK/guardian-$name.log"; then
        printf '  FALLO guardian sin %s — se puso rojo por otro motivo (esperaba "%s"): %s\n' "$name" "$reason" "$(head -1 "$WORK/guardian-$name.log")"
        FAIL=$(( FAIL + 1 ))
    else
        printf '  ok    guardian rojo sin %s\n' "$name"
        PASS=$(( PASS + 1 ))
    fi
}
guardian_rojo la-captura-de-arranque "no se encontro la captura del digest de arranque" '!/START_DIGESTS="\$\(python3 scripts\/gate-attestation.py digest/'
guardian_rojo la-comparacion "ya no le pasa a registrar el digest de arranque" '!(index($0, "\"arranque\"") && index($0, "digests_json"))'
guardian_rojo el-recheck-del-arbol "el re-chequeo del arbol no esta entre" '!/DIRT="\$\(git status --porcelain/'
guardian_rojo el-orden "la comparacion de digests quedo DESPUES" '{ print } /START_DIGESTS="\$\(python3 scripts\/gate-attestation.py digest/ { print "python3 scripts/gate-attestation.py registrar --corrida x" }'
guardian_rojo la-implementacion-unica "volvio a escribir la atestacion con un heredoc" '{ print } /^atestar\(\) \{/ { print "    python3 - \"$ATTESTATION\" <<PY" }'

# La paridad ci.yml ⇄ gate.sh, que es de lo que cuelga que la atestacion
# signifique algo. `gate.sh` promete correr en local lo que el CI iba a correr en
# el PR; si los dos se separan, el gate atesta un `ios` que no cubre lo que el CI
# si ejecuta, y eso es un falso verde con todos los logs en orden.
#
# Se agrega al congelar el XCFramework (2026-08-05): sus dos pasos salieron del
# camino de PR en ci.yml Y del gate, juntos y a proposito. Lo que este guardian
# vigila es que sigan juntos — que nadie reponga uno sin el otro.
#
# ALCANCE, literal como los otros dos: detecta la DERIVA entre los dos archivos.
# No dice que la decision siga siendo correcta, ni que el XCFramework este sano.
printf '\n== paridad ci.yml ⇄ gate.sh (el XCFramework fuera del PR) ==\n'
if python3 - <<'PY' > "$WORK/parity.log" 2>&1
import re, sys

ci = open(".github/workflows/ci.yml", encoding="utf-8").read()
gate = open("scripts/gate.sh", encoding="utf-8").read()

TASK = "assembleWatermelonReleaseXCFramework"
XCF_PATH = "XCFrameworks/release/Watermelon.xcframework"

# --- lado ci.yml: los pasos que tocan el XCFramework y su `if:` --------------
# Se parte el YAML en bloques de paso por `- name:`; alcanza y sobra para leer
# el `if:` de cada uno, y no depende de tener un parser de YAML en el runner.
steps = re.split(r"\n(?=\s*- name:)", ci)
touching = [s for s in steps if TASK in s or XCF_PATH in s]
if len(touching) != 2:
    sys.exit(
        f"esperaba exactamente 2 pasos de ci.yml tocando el XCFramework, hay {len(touching)}.\n"
        "  El guardian quedo ciego: o se agrego/saco un paso, o cambio su forma."
    )

ci_runs_on_pr = []
for s in touching:
    name = re.search(r"- name:\s*(.+)", s)
    cond = re.search(r"^\s*if:\s*(.+?)\s*$", s, re.M)
    if not cond:
        # Sin `if:` corre siempre, incluido pull_request.
        ci_runs_on_pr.append((name.group(1).strip() if name else "?", "<sin if>"))
        continue
    expr = cond.group(1)
    if "github.event_name != 'pull_request'" not in expr:
        ci_runs_on_pr.append((name.group(1).strip() if name else "?", expr))

# --- lado gate.sh: ¿lo corre? (ignorando comentarios) ------------------------
gate_code = "\n".join(
    ln for ln in gate.splitlines() if not ln.lstrip().startswith("#")
)
gate_runs = TASK in gate_code or "verify_xcframework" in gate_code

# --- la invariante ----------------------------------------------------------
if bool(ci_runs_on_pr) != gate_runs:
    if ci_runs_on_pr:
        detalle = "\n".join(f"    - {n}  →  if: {c}" for n, c in ci_runs_on_pr)
        sys.exit(
            "ci.yml volvio a correr el XCFramework en `pull_request`, pero gate.sh NO lo corre:\n"
            f"{detalle}\n"
            "  El gate atestaria un `ios` que no cubre lo que el CI ejecuta en el PR.\n"
            "  Reponelo tambien en scripts/gate.sh, o volve a excluir el PR con\n"
            "  `if: github.event_name != 'pull_request'`."
        )
    sys.exit(
        "gate.sh corre el XCFramework pero ci.yml lo excluye del `pull_request`:\n"
        "  el gate gasta tiempo local en algo que el CI del PR no iba a correr.\n"
        "  Sacalo de gate.sh, o volve a habilitarlo en ci.yml."
    )

estado = "ambos lo corren en el PR" if gate_runs else "ninguno lo corre en el PR (congelado)"
print(f"paridad ok: {estado}")
PY
then
    printf '  ok    %s\n' "$(cat "$WORK/parity.log")"
    PASS=$(( PASS + 1 ))
else
    printf '  FALLO ci.yml y gate.sh se separaron\n'
    sed 's/^/        /' "$WORK/parity.log"
    FAIL=$(( FAIL + 1 ))
fi

# Un grupo unittest en rojo: cada caso rojo con su traza y el log ENTERO en una copia fuera del arbol (el
# $WORK se borra al salir, y un recorte de la cola no dice que caso fue).
fallo_unittest() {  # fallo_unittest <log>
    local log="$1" copia casos
    casos="$(awk '/^(FAIL|ERROR): /{p=1} /^={20,}$/{p=0} /^Ran [0-9]+ tests/{p=0} p' "$log")"
    # sin caso rojo con nombre (no importó, murió antes de correr): la cola es lo único que hay
    [ -n "$casos" ] || casos="$(tail -n 30 "$log")"
    printf '%s\n' "$casos" | sed 's/^/        /'
    copia="$(mktemp "${TMPDIR:-/tmp}/wma-attest-fallo.XXXXXX")" && cp "$log" "$copia" \
        && printf '        log entero: %s\n' "$copia"
}

# El emisor de verdad, corrido: gate.sh y build-harness.sh en un clon con los pasos caros en stubs y un
# `xcrun` falso que lleva el estado de sus simuladores (AC-074.2 y AC-074.12): el simulador propio y por
# UDID, borrado por todos los caminos de salida, la auditoria de cada celda, el arbol limpio con skip-worktree.
# Es un test unittest aparte (scripts/test-gate-stubs.py) porque arma su propio clon; aca se lo invoca.
printf '\n== gate.sh en stubs (--afectados, --estado, resolver, simulador propio, auditoria, arbol limpio) ==\n'
if python3 "$REPO_ROOT/scripts/test-gate-stubs.py" > "$WORK/gate-stubs.log" 2>&1; then
    printf '  ok    %s\n' "$(grep -E '^Ran [0-9]+ tests' "$WORK/gate-stubs.log" | head -1)"
    PASS=$(( PASS + 1 ))
else
    printf '  FALLO test-gate-stubs.py\n'
    fallo_unittest "$WORK/gate-stubs.log"
    FAIL=$(( FAIL + 1 ))
fi

# El modulo que arma la atestacion por celda (digest, sello, plan, estado, resolutor): su test usa repos git
# descartables y el filtro real. Sin toolchain; sólo git y python3.
printf '\n== gate-attestation.py (digest, sello, plan, estado, resolutor) ==\n'
if python3 "$REPO_ROOT/scripts/test-gate-attestation.py" > "$WORK/gate-attestation.log" 2>&1; then
    printf '  ok    %s\n' "$(grep -E '^Ran [0-9]+ tests' "$WORK/gate-attestation.log" | head -1)"
    PASS=$(( PASS + 1 ))
else
    printf '  FALLO test-gate-attestation.py\n'
    fallo_unittest "$WORK/gate-attestation.log"
    FAIL=$(( FAIL + 1 ))
fi

printf '\n== %s ok, %s fallos ==\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
