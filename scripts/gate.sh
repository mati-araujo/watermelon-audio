#!/usr/bin/env bash
# ============================================================================
# EL punto de entrada del gate local. Corre en esta maquina lo que el CI iba a
# correr en los jobs `ios`, `build` y `cpp-tests-macos` (y `windows-cross`), y deja
# una atestacion POR CELDA en .github/local-gate.json para que el CI no repita el trabajo.
#
#   bash scripts/gate.sh                     # los guardrails y las cuatro celdas, sin mirar la vigencia
#   bash scripts/gate.sh --afectados [base]  # guardrails + las celdas afectadas respecto de `base`
#                                            # (default origin/master) que no esten vigentes
#   bash scripts/gate.sh --estado [base]     # una linea por celda; no corre ni escribe nada
#   bash scripts/gate.sh --resolver-atestacion  # en pleno merge: deja en el indice la atestacion que prueba el arbol
#   bash scripts/gate.sh --only ios          # una sola celda, SIN atestar (iterar)
#   bash scripts/gate.sh --only windows-cross  # compila el arbol para Windows (MinGW), sin atestar
#   bash scripts/gate.sh --only lints        # sólo los guardrails, los mismos que corre la completa, sin atestar
#   bash scripts/gate.sh --with-sanitizers   # la completa + ASan/UBSan local (opt-in)
#   bash scripts/gate.sh --no-amend          # escribe la atestacion, no commitea (completa y --afectados)
# Una combinacion sin sentido (--only con --afectados, --estado con --with-sanitizers...) sale con rc 2.
#
# LA ATESTACION ES POR CELDA (AC-074.3 a .5): scripts/gate-attestation.py arma el digest de cada celda, el plan
# de la corrida y el documento; este script corre, mide y escribe (tmp + mv). Toda corrida que no es `--only`
# atesta lo que dio verde, tambien si otra celda o los guardrails dieron rojo; una celda roja borra su entrada.
# Una celda sin herramienta no corre («no corrido: falta X», rc 1 en la completa, rc 0 en --afectados); con un pin
# propio distinto corre y no se atesta. Los campos viejos (`digest`, `gates`, `versions`) los mueve SOLO una
# corrida con los guardrails y las cuatro celdas verdes, todos los pins al dia y ningun otro rojo (un sanitizer);
# un rojo sobre el mismo contenido que prueba el `digest` viejo sólo les quita `gates[celda]` (D53). `--only` no atesta ni enmienda;
# si su celda da rojo con el arbol limpio y sin deriva, borra su entrada vigente. `lints` no tiene entrada: `--only lints`
# nunca toca el archivo, tampoco en rojo (MINI-069).
#
# GATE_TIMINGS_FILE=<archivo>: si esta definida, cada paso AGREGA una linea
#   fecha<TAB>sha<TAB>gate:paso<TAB>segundos<TAB>rc
# La fecha (ISO 8601) es la del arranque del gate, asi que agrupa una corrida; el
# sha es el HEAD al arrancar, con `+sucio` si el arbol no estaba limpio. Se
# escribe paso a paso: un gate que muere a la mitad deja lo que alcanzo a medir.
# El archivo es de quien corre el gate; el repo no lo lee (MINI-056 D3).
# GATE_TIMINGS_DATE / GATE_TIMINGS_SHA, opcionales, fijan esas dos columnas.
#
# EL SIMULADOR ES PROPIO (AC-074.12). Cuando corre `ios`, este script crea el suyo (`wma-gate-<pid>-...`),
# lo usa por UDID —Gradle y build-harness.sh incluidos— y lo apaga y borra al salir por cualquier camino
# (verde, rojo, Ctrl-C, TERM, HUP, techo global). No apaga ni mata nada que no haya creado: otras
# sesiones comparten esta maquina. Cada celda termina con `affected-gates.py --auditar` (AC-074.2).
#
# LO QUE NO CORRE, y por que: los tres jobs de ubuntu (`cpp-tests`,
# `cpp-tests-asan`, `cpp-tests-tsan`) NUNCA se atestan y siempre corren en el
# CI. Suman 695 s de runner, corren en paralelo y jamas estan en el camino
# critico, asi que correrlos aca no ahorra un segundo. Y el TSan local esta
# PROBADO mas debil que el de Linux: una carrera sobrevivio 15 corridas locales
# y otra dio 0/60, y las dos fueron rojas a la primera en el CI. El TSan de
# Linux es la unica autoridad sobre carreras. Ver docs/ci/local_first.md §2.
#
# EL ARCHIVO DE ATESTACION LO ESCRIBE ESTE SCRIPT Y NADIE MAS. Editarlo a mano
# —o hacer que un agente lo regenere para acallar un CI rojo— no es un atajo:
# es fabricar una prueba de que se corrio algo que no se corrio. Si el gate no
# pasa, se arregla el codigo.
# ============================================================================
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

ATTESTATION=".github/local-gate.json"
PINS=".github/toolchain-pins.json"

# Timeouts. La calibracion NO se derivo de medianas por paso a proposito: un
# timeout es un detector de cuelgues, no un presupuesto de performance, y
# calibrarlo sobre una sola medicion invita falsos rojos en una maquina cargada.
#
# El riesgo de cuelgue esta CONCENTRADO en simctl: ninja, gradle, xcodebuild y
# clang terminan o fallan, pero CoreSimulator se traba. Medido el 2026-07-29 en
# esta maquina: `bootstatus` colgado 8 min, `terminate` 37 min, `install` 46 min,
# los tres sobre un simulador que ya estaba booteado. Con CoreSimulator sano el
# boot entero tarda 15,8 s.
SIMCTL_TIMEOUT=90        # holgadisimo: el boot sano tarda 16 s
GLOBAL_TIMEOUT=2700      # 45 min al gate entero, para que nada corra toda la noche
HEARTBEAT=30             # lo que dolio no fue la duracion, fue el silencio
ESCALA_ESPERA=10         # segundos que el watcher global espera a que el TERM saque al gate antes de matarlo
SIM_LIMPIEZA_INTENTOS=5  # busquedas por nombre (una por segundo) de un simulador cuyo `create` quedo a medias

# Ademas del timeout sobre las llamadas PROPIAS a simctl, hay uno POR PASO para
# los pasos que dependen del simulador. No es redundante: build-harness.sh hace
# sus propios `simctl terminate/install/launch` por dentro, y a esos no los
# alcanza el wrapper de aca. Se descubrio de la peor manera — la primera corrida
# de este script se colgo 29 min en `simctl launch`, con el timeout de 90 s
# puesto y sin efecto, exactamente en el paso donde ya habia fallado el dia
# anterior.
#
# Los valores son holgados a proposito (§5: un timeout es un detector de
# cuelgues, no un presupuesto): el harness sano tarda ~60 s y los tests de
# simulador ~60 s.
SIM_STEP_TIMEOUT=600     # 10 min a cada paso que toca el simulador

DO_SANITIZERS=0
DO_AMEND=1
NO_AMEND_PEDIDO=0
MODE=completa        # completa | only | afectados | estado | resolver
ONLY=""
BASE="origin/master"
CELDAS_LOCALES="cpp-tests-macos windows-cross ios build"    # el orden en que corren

uso() {
    [ -n "${1:-}" ] && printf '%s\n' "$1" >&2
    printf 'uso: %s [--afectados [base] | --estado [base] | --resolver-atestacion | --only ios|build|cpp-tests-macos|windows-cross|lints]\n' "$0" >&2
    printf '          [--with-sanitizers] [--no-amend]   (-h: la ayuda)\n' >&2
    exit 2
}

pedir_modo() { [ "$MODE" = completa ] || uso "los modos son excluyentes: $MODE y $1"; MODE="$1"; }

# Una base opcional: el argumento que sigue, si no es otra opcion.
base_opcional() {
    BASE_ARGS=1
    if [ "${2:-}" != "" ] && [ "${2#-}" = "$2" ]; then BASE="$2"; BASE_ARGS=2; fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --only)
            pedir_modo only
            [ -n "${2:-}" ] || uso "--only pide una celda"
            ONLY="$2"; shift 2 ;;
        --afectados)           pedir_modo afectados; base_opcional "$@"; shift "$BASE_ARGS" ;;
        --estado)              pedir_modo estado; base_opcional "$@"; shift "$BASE_ARGS" ;;
        --resolver-atestacion) pedir_modo resolver; shift ;;
        --with-sanitizers)     DO_SANITIZERS=1; shift ;;
        --no-amend)            DO_AMEND=0; NO_AMEND_PEDIDO=1; shift ;;
        -h|--help)             awk 'NR > 1 { if ($0 !~ /^#/) exit; print }' "$0"; exit 0 ;;
        *) uso "argumento desconocido: $1" ;;
    esac
done

case "$ONLY" in
    ""|ios|build|cpp-tests-macos|windows-cross|lints) ;;
    *) printf 'gate desconocido: %s (ios | build | cpp-tests-macos | windows-cross | lints)\n' "$ONLY" >&2; exit 2 ;;
esac
[ "$DO_SANITIZERS" -eq 1 ] && [ "$MODE" != completa ] && uso "--with-sanitizers sólo va con la corrida completa"
if [ "$NO_AMEND_PEDIDO" -eq 1 ] && [ "$MODE" != completa ] && [ "$MODE" != afectados ]; then
    uso "--no-amend sólo va con la corrida completa o con --afectados"
fi

# --estado y --resolver-atestacion no corren ningun gate: ni observan el toolchain ni llaman a Gradle.
# Una sola implementacion (gate-attestation.py); aca solo se escribe el archivo, con tmp + mv.
if [ "$MODE" = estado ]; then
    exec python3 scripts/gate-attestation.py estado --base "$BASE"
fi

# Escribe el documento `$1` en la atestacion con tmp + mv: nunca queda a medio escribir.
escribir_atestacion() {
    local tmp="$ATTESTATION.tmp.$$"
    if cp "$1" "$tmp" && mv -f "$tmp" "$ATTESTATION"; then return 0; fi
    rm -f "$tmp"
    return 1
}

if [ "$MODE" = resolver ]; then
    # En pleno merge el arbol esta sucio por definicion: no hay precondicion de arbol limpio.
    RES_OUT="$(mktemp "${TMPDIR:-/tmp}/wma-gate-resolver.XXXXXX")"
    trap 'rm -f "$RES_OUT"' EXIT
    if ! python3 scripts/gate-attestation.py resolver > "$RES_OUT"; then
        printf 'resolver: se niega; no se toco nada.\n' >&2
        exit 1
    fi
    escribir_atestacion "$RES_OUT" && git add "$ATTESTATION" || { printf 'resolver: no se pudo escribir %s\n' "$ATTESTATION" >&2; exit 1; }
    printf '\n%s resuelta y agregada al indice. No se commitea: termina el merge con `git commit`.\n' "$ATTESTATION"
    exit 0
fi

# --- infraestructura -------------------------------------------------------

START_EPOCH="$(date +%s)"
STEP_FILE="$(mktemp "${TMPDIR:-/tmp}/wma-gate.XXXXXX")"
HEARTBEAT_PID=""
PASO_PID=""      # el hijo directo en curso (un paso, una llamada con techo): lo unico que se mata si `ps` no lista
FAILED_STEP=""
LAST_RC=0
RC=0
STEP_LIMIT=""
CLEANING=0
# Los logs de los pasos van en una carpeta propia de la corrida: con nombre fijo en TMPDIR, otra sesion los pisa y
# sim_step decide el reintento leyendo el log de ella. En verde cleanup la borra; en rojo queda (la ruta se imprime).
LOG_DIR="$(mktemp -d "${TMPDIR:-/tmp}/wma-gate-logs.XXXXXX")"
# Todo lo que la corrida arma (versiones observadas, plan, corrida, traza de la suite) vive aca, FUERA del repo.
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/wma-gate-work.XXXXXX")"
TRAZA_DIR="$WORK_DIR/traza"
PLAN_FILE="$WORK_DIR/plan.tsv"
CELDAS_FILE="$WORK_DIR/celdas.tsv"     # celda<TAB>verde|rojo, una por celda que corrio
PALABRAS_FILE="$WORK_DIR/palabras.tsv" # celda<TAB>lo que el resumen dice de ella

# El simulador PROPIO (AC-074.12). El gate no toca ninguno que no haya creado el: otras sesiones
# comparten esta maquina y sus simuladores no son nuestros. El nombre lleva el pid y algo unico para
# que una corrida muerta que dejo el suyo se pueda reconocer (y nombrar, nunca borrar) despues.
SIM_DEVICE_TYPE="com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro"
SIM_NAME="wma-gate-$$-$(date +%s)-$RANDOM"
SIM_SEQ=0
SIM_UDID=""
SIM_RUNTIME_ID=""
SIM_CREATE_PENDIENTE=0   # 1 desde que se pide un `create` hasta que devuelve su UDID

# Un archivo por gate con "label<TAB>segundos<TAB>rc".
RESULTS="$(mktemp "${TMPDIR:-/tmp}/wma-gate-results.XXXXXX")"

# La historia por paso (GATE_TIMINGS_FILE, ver la cabecera). Fecha y sha se fijan
# UNA vez, al arrancar: el amend de la atestacion cambia HEAD al final.
# Quien envuelve el gate y agrega lineas propias (un TSan aparte) puede fijarlas con
# GATE_TIMINGS_DATE y GATE_TIMINGS_SHA para que su corrida agrupe con la de aca.
TIMINGS_DATE="${GATE_TIMINGS_DATE:-$(date +%Y-%m-%dT%H:%M:%S%z | sed -E 's/([0-9]{2})([0-9]{2})$/\1:\2/')}"
if [ -n "${GATE_TIMINGS_SHA:-}" ]; then
    TIMINGS_SHA="$GATE_TIMINGS_SHA"
else
    TIMINGS_SHA="$(git rev-parse --short=12 HEAD 2>/dev/null || echo desconocido)"
    [ -n "$(git status --porcelain --untracked-files=normal 2>/dev/null)" ] && TIMINGS_SHA="$TIMINGS_SHA+sucio"
fi

# Los descendientes de un pid, los mas hondos primero. Sale de `ps` y no de `jobs` porque el paso
# que cuelga es un nieto (gradle, xcrun, el stub) y `kill` sobre la subshell no lo alcanza.
descendants() {
    ps -A -o pid= -o ppid= 2>/dev/null | awk -v root="$1" '
        function walk(p,   n, a, i) { n = split(kid[p], a, " "); for (i = 1; i <= n; i++) { walk(a[i]); print a[i] } }
        { kid[$2] = kid[$2] " " $1 }
        END { walk(root) }'
}

# Mata SOLO lo que arranco esta corrida. TERM primero, KILL a lo que siga vivo un segundo despues. Si `ps` no pudo
# listar (no es lo mismo que «no hay descendientes»), cae al hijo directo, cuyo pid el gate ya conoce (PASO_PID), y lo dice.
kill_descendants() {
    local pids rc
    pids="$(descendants $$)"; rc=$?
    if [ "$rc" -ne 0 ]; then
        pids="$PASO_PID"
        printf '\n!! `ps` no pudo listar los descendientes: sólo se mata al hijo directo (pid %s); lo que haya lanzado ese paso puede seguir vivo\n' "${pids:-ninguno}" >&2
    fi
    [ -n "$pids" ] || return 0
    local p i=0 vivos=1
    # shellcheck disable=SC2086
    kill $pids 2>/dev/null
    while [ "$vivos" -eq 1 ] && [ "$i" -lt 10 ]; do
        vivos=0
        for p in $pids; do kill -0 "$p" 2>/dev/null && vivos=1; done
        [ "$vivos" -eq 1 ] && sleep 0.2
        i=$(( i + 1 ))
    done
    # shellcheck disable=SC2086
    [ "$vivos" -eq 1 ] && kill -9 $pids 2>/dev/null
    return 0
}

# Los watchers (el techo global y el heartbeat) son subshells del gate, y un SIGKILL al gate no pasa por su trap: quedan
# huerfanos. Un huerfano que sigue con `kill` le mandaria TERM y KILL a quien tenga ahora el pid del gate. Por eso
# cada uno comprueba, cada segundo y justo antes de cada señal, que su padre real sigue siendo el gate.
# BASHPID no existe en bash 3.2: el pid de la subshell lo da un `sh` lanzado directo (sin `$(...)`, que sumaria otra
# subshell), cuyo padre es ella; queda en MI_PID.
mi_pid() {
    sh -c 'echo $PPID' > "$1" 2>/dev/null
    MI_PID="$(cat "$1" 2>/dev/null)"
}

# ¿El padre de `$2` es `$1`? rc 0 si, rc 1 no, rc 2 `ps` no pudo contestar. Quien se consulta a si mismo existe: si `ps`
# no devuelve su ppid, es que fallo, y un fallo no es «el gate ya no es mi padre». Sin pid propio tampoco se puede saber.
hijo_de() {
    local ppid
    [ -n "$2" ] || return 2
    ppid="$(ps -o ppid= -p "$2" 2>/dev/null | tr -d '[:space:]')"
    case "$ppid" in
        ""|*[!0-9]*) return 2 ;;
    esac
    [ "$ppid" = "$1" ]
}

PS_REINTENTOS=3  # veces que se le pregunta a `ps` antes de darlo por mudo

# `hijo_de` con reintentos: un `ps` que falla una vez no retira a nadie. Mismo rc que `hijo_de`; 2 es «sigue mudo».
padre_confirmado() {
    local i=0 rc
    while :; do
        hijo_de "$1" "$2"; rc=$?
        [ "$rc" -ne 2 ] && return "$rc"
        i=$(( i + 1 ))
        [ "$i" -ge "$PS_REINTENTOS" ] && return 2
        sleep 0.2
    done
}

# Con `ps` mudo los watchers siguen vigilando y lo dicen UNA vez por corrida (el archivo se crea con noclobber: el
# primero que llega lo avisa, el otro watcher no).
avisar_ps_mudo() {
    ( set -C; : > "$WORK_DIR/ps-mudo" ) 2>/dev/null || return 0
    printf '\n!! `ps` no contesta: no se puede comprobar que el gate sigue siendo el padre de sus watchers. Siguen vigilando, y si al vencer el techo `ps` sigue mudo no se señala a nadie.\n' >&2
}

# Duerme `$1` s en tajadas de 1 s y se retira (rc 1) en cuanto el gate (`$2`) deja de ser el padre de la subshell `$3`.
# El plazo se mide por reloj (`SECONDS`, sin llamar a `date`) y no por cantidad de tajadas: un `ps` lento o con
# reintentos estiraria cada una y el techo con ellas.
# Tajadas y no un `sleep` largo: `kill` sobre la subshell no mata a su `sleep` hijo, que queda huerfano con el stdout
# del script y sostiene el pipe hasta vencer (medido: 45 min colgados tras un gate verde de 2m37s).
# Si `ps` esta mudo no se retira: sigue durmiendo, salvo que el pid del gate ya no exista (un SIGKILL al gate con `ps`
# roto no los deja vivos para siempre).
nap_de_hijo() {
    local fin=$(( SECONDS + $1 ))
    while [ "$SECONDS" -lt "$fin" ]; do
        padre_confirmado "$2" "$3"
        case $? in
            0) ;;
            1) return 1 ;;
            *) avisar_ps_mudo
               kill -0 "$2" 2>/dev/null || return 1 ;;
        esac
        sleep 1
    done
}

# El TERM del techo global no alcanza si el gate esta atascado en algo que no deja correr su trap. Este watcher
# sigue vivo sólo si `cleanup` nunca corrio (lo mata al empezar, como a todo descendiente): `ESCALA_ESPERA`
# segundos despues del TERM mata lo que arranco el gate, mata al gate y borra su simulador por nombre. Es lo que
# `cleanup` habria hecho; el SIGKILL se salta el trap, asi que lo hace esta funcion. `$2` es el pid de la subshell
# que la corre (ver `mi_pid`).
escalar_techo() {
    local gate="$1" yo="$2" i=0 pids lista padre avisado=0
    while [ "$i" -lt "$ESCALA_ESPERA" ]; do
        kill -0 "$gate" 2>/dev/null || return 0
        padre_confirmado "$gate" "$yo"
        [ $? -eq 1 ] && return 0
        sleep 1
        i=$(( i + 1 ))
    done
    # Con `ps` mudo se reintenta, igual que en `vigilar_techo`: rendirse dejaria al gate atascado y sin techo. Tambien si
    # no pudo listar: matar al gate sin su lista dejaria vivo, y sin nadie que lo vigile, al paso que lo atasco.
    while :; do
        pids="$(descendants "$gate")"; lista=$?
        padre_confirmado "$gate" "$yo"; padre=$?
        [ "$padre" -eq 1 ] && return 0
        [ "$padre" -eq 0 ] && [ "$lista" -eq 0 ] && break
        [ "$avisado" -eq 1 ] || printf '\n!! `ps` no contesta: no se puede confirmar que %s sigue siendo el gate, asi que todavia no se lo mata; se reintenta cada segundo\n' "$gate" >&2
        avisado=1
        kill -0 "$gate" 2>/dev/null || return 0
        sleep 1
    done
    pids="$(printf '%s\n' "$pids" | grep -vx "$yo")"
    printf '\n!! el gate no salio %ss despues del TERM — se lo mata y se borra su simulador por nombre\n' "$ESCALA_ESPERA" >&2
    # shellcheck disable=SC2086
    kill -9 $pids "$gate" 2>/dev/null
    borrar_por_nombre "$SIM_LIMPIEZA_INTENTOS"
    rm -rf "$STEP_FILE" "$RESULTS" "$WORK_DIR"
}

# El techo global, en la subshell que lo corre: espera, manda TERM y escala. Cada señal va precedida de la comprobacion
# de que el gate sigue siendo su padre. Si al vencer el techo `ps` no contesta no hay señal: se dice una vez y se
# reintenta cada segundo hasta confirmarlo (y ahi se señala) o hasta que `kill -0` vea que el gate ya no existe.
vigilar_techo() {
    local gate="$1" yo avisado=0
    mi_pid "$WORK_DIR/watcher.pid"
    yo="$MI_PID"
    nap_de_hijo "$GLOBAL_TIMEOUT" "$gate" "$yo" || return 0
    while :; do
        padre_confirmado "$gate" "$yo"
        case $? in
            0) break ;;
            1) return 0 ;;
            *) if [ "$avisado" -eq 0 ]; then
                   avisado=1
                   printf '\n!! el gate supero el techo global de %ss y `ps` no contesta: no se puede confirmar que %s es el gate, asi que no se le manda ninguna señal hasta poder confirmarlo (se reintenta cada segundo)\n' "$GLOBAL_TIMEOUT" "$gate" >&2
               fi
               kill -0 "$gate" 2>/dev/null || return 0
               sleep 1 ;;
        esac
    done
    printf '\n!! el gate supero el techo global de %ss — abortando\n' "$GLOBAL_TIMEOUT" >&2
    kill -TERM "$gate" 2>/dev/null
    escalar_techo "$gate" "$yo"
}

# Sale por cualquier camino (verde, rojo, INT, TERM, HUP, techo global): mata lo que arranco y borra
# su simulador. Un `kill -9` al gate no pasa por aca; eso lo nombra la corrida siguiente (huerfanos).
cleanup() {
    local rc=$?
    CLEANING=1
    kill_descendants
    HEARTBEAT_PID=""
    delete_own_sim
    rm -f "$STEP_FILE" "$RESULTS"
    rm -rf "$WORK_DIR"
    if [ "$rc" -eq 0 ]; then rm -rf "$LOG_DIR"; else rmdir "$LOG_DIR" 2>/dev/null; fi
    exit "$rc"
}
trap cleanup EXIT

# Un trap sólo corre cuando el comando en curso termina, salvo que el script este en `wait`:
# por eso cada paso va en segundo plano (ver `step`).
on_signal() {
    [ "$CLEANING" -eq 1 ] && return 0
    printf '\n!! señal %s — abortando, matando los pasos y borrando el simulador propio\n' "$1" >&2
    exit "$2"
}
trap 'on_signal INT 130' INT
trap 'on_signal TERM 143' TERM
trap 'on_signal HUP 129' HUP

say() { printf '\n\033[1m=== %s\033[0m\n' "$*"; }

# Espera a `$1` y devuelve su rc, SONDEANDO y no con un `wait` que bloquea: en bash 3.2 una señal que cae entre el
# fork y el `wait` no lo interrumpe (su handler ya corrio) y el trap queda diferido hasta que el hijo termine
# —medido: ~1 de cada 1000 INT/TERM mandados apenas arranca el paso—. Entre un sondeo y otro el trap corre en cuanto
# vuelve el `sleep`, asi que una señal espera como mucho `0,2 s`; los primeros sondeos son cortos para que un paso
# instantaneo no pague eso. `wait` sólo recoge el rc de un hijo que ya termino.
esperar_pid() {
    local pid="$1" paso
    for paso in 0.01 0.01 0.02 0.05 0.1; do
        kill -0 "$pid" 2>/dev/null || { wait "$pid"; return $?; }
        sleep "$paso"
    done
    while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
    wait "$pid"
}

# Una llamada a `simctl` que produce salida, a un archivo (`$1`) y SIN `$(...)`: la sustitucion corre en una subshell
# y el trap de una señal espera a que vuelva, y una llamada colgada no vuelve; `simctl` en cambio corre en esta shell
# y se espera con `esperar_pid`. Sin stderr: es lo que hacian las llamadas que usan esto.
capturar() {
    local salida="$1"; shift
    "$@" > "$salida" 2>/dev/null
}

# El heartbeat: imprime cada 30 s en que paso esta y hace cuanto. Sin esto, un
# cuelgue es 37 minutos de pantalla vacia.
start_heartbeat() {
    (
        mi_pid "$WORK_DIR/heartbeat.pid"
        local yo="$MI_PID"
        while :; do
            nap_de_hijo "$HEARTBEAT" "$$" "$yo" || exit 0
            [ -f "$STEP_FILE" ] || exit 0
            printf '    ... [%s] %s\n' "$(fmt_elapsed $(( $(date +%s) - START_EPOCH )))" "$(cat "$STEP_FILE" 2>/dev/null)"
        done
    ) &
    HEARTBEAT_PID=$!
}

fmt_elapsed() { printf '%dm%02ds' $(( $1 / 60 )) $(( $1 % 60 )); }

# `timeout(1)` no existe en macOS y `gtimeout` requiere coreutils, asi que se
# implementa a mano. Devuelve 124 al vencer, como GNU timeout. Un rc >= 128 es 124 SOLO si el watcher dejo la marca
# antes de matar: una señal que el paso se busco (un 139 de gradlew a los 0 s) conserva su rc y no se toma por timeout.
# La marca es propia del intento (lleva su pid, se borra antes y despues) y el paso no sabe donde esta.
run_with_timeout() {
    local secs="$1"; shift
    "$@" &
    local pid=$!
    PASO_PID="$pid"
    local marca="$WORK_DIR/marca-timeout.$pid"
    rm -f "$marca"
    (
        local waited=0
        while [ "$waited" -lt "$secs" ]; do
            kill -0 "$pid" 2>/dev/null || exit 0
            sleep 1
            waited=$(( waited + 1 ))
        done
        # El paso puede ser una funcion (corre en una subshell): matar sólo su pid dejaba a su hijo vivo.
        : > "$marca"
        # shellcheck disable=SC2046
        kill -9 $(descendants "$pid") "$pid" 2>/dev/null
    ) &
    local watcher=$!
    esperar_pid "$pid" 2>/dev/null
    local rc=$?
    PASO_PID=""
    kill "$watcher" 2>/dev/null
    [ "$rc" -ge 128 ] && [ -e "$marca" ] && rc=124
    rm -f "$marca"
    return "$rc"
}

simctl() { run_with_timeout "$SIMCTL_TIMEOUT" xcrun simctl "$@"; }

# Corre un paso, lo cronometra y lo anota bajo su gate. El primer fallo aborta
# el gate: sin verde en todo, no hay atestacion, asi que seguir es tiempo tirado.
step() {
    local gate="$1" label="$2"; shift 2
    printf '%s / %s' "$gate" "$label" > "$STEP_FILE"
    printf '  → %-24s ' "$label"
    local t0 t1 rc pid log="$LOG_DIR/wma-gate-${gate}-${label}.log"
    t0="$(date +%s)"
    # En segundo plano y con `wait`: un trap (INT, TERM, HUP, el techo global) corre en el acto,
    # no cuando el paso se digne a terminar. Y el paso queda como descendiente que cleanup mata.
    if [ -n "${GATE_VERBOSE:-}" ]; then
        "$@" &
    else
        "$@" > "$log" 2>&1 &
    fi
    pid=$!
    PASO_PID="$pid"
    esperar_pid "$pid"; rc=$?
    PASO_PID=""
    LAST_RC="$rc"
    t1="$(date +%s)"
    printf '%s\t%s\t%s\n' "$gate:$label" "$(( t1 - t0 ))" "$rc" >> "$RESULTS"
    if [ -n "${GATE_TIMINGS_FILE:-}" ]; then
        printf '%s\t%s\t%s\t%s\t%s\n' "$TIMINGS_DATE" "$TIMINGS_SHA" "$gate:$label" "$(( t1 - t0 ))" "$rc" \
            >> "$GATE_TIMINGS_FILE" || printf '     (no se pudo escribir GATE_TIMINGS_FILE=%s)\n' "$GATE_TIMINGS_FILE" >&2
    fi
    if [ "$rc" -eq 0 ]; then
        printf 'ok  %ss\n' "$(( t1 - t0 ))"
    else
        printf 'FALLO (rc=%s, %ss)\n' "$rc" "$(( t1 - t0 ))"
        printf '     log: %s\n' "$log"
        # La cola del log: en un contenedor /tmp muere con el, y el motivo del rojo con el.
        [ -z "${GATE_VERBOSE:-}" ] && tail -n 25 "$log" | sed 's/^/     | /'
        # El techo que vencio es el del paso (sim_step lo fija), no el de simctl.
        [ "$rc" -eq 124 ] && [ -n "$STEP_LIMIT" ] && printf '     (venció el timeout de %ss)\n' "$STEP_LIMIT"
        FAILED_STEP="$gate:$label"
        return 1
    fi
}

# --- precondiciones --------------------------------------------------------

say "precondiciones"

# D48 — `git status` no ve un archivo con skip-worktree (S) ni assume-unchanged (minuscula en
# `ls-files -v`): el digest sale del indice y lo compilado sale del arbol, y con uno de esos dos
# marcados pueden ser contenidos distintos. Para toda corrida que atesta, cuenta como arbol sucio.
hidden_changes() {
    git ls-files -v | awk '/^[a-zS] / { print "  " $0 }'
}

if [ "$MODE" != only ] && [ -n "$(git status --porcelain --untracked-files=normal)" ]; then
    cat >&2 <<'EOF'
El arbol de trabajo no esta limpio.

El digest de la atestacion sale del INDICE de git, o sea del contenido exacto
que el CI va a checkoutear. Correr el gate sobre un arbol sucio atestaria algo
distinto de lo que se pushea: commitea (o stashea) y volve a correr.

Para iterar sin atestar: bash scripts/gate.sh --only <gate>
EOF
    git status --short >&2
    exit 1
fi

if [ "$MODE" != only ] && [ -n "$(hidden_changes)" ]; then
    cat >&2 <<'EOF'
Hay archivos con skip-worktree o assume-unchanged: `git status` no los ve, y cuentan como
arbol sucio. El digest sale del INDICE y los gates compilan el ARBOL; con un archivo asi
marcado pueden ser dos contenidos distintos y la atestacion firmaria uno que no se probo.
Desmarcalos (git update-index --no-skip-worktree / --no-assume-unchanged <archivo>) y volve a correr:
EOF
    hidden_changes >&2
    exit 1
fi

# `--only` no exige arbol limpio, pero su celda sólo borra su entrada si el arbol estaba limpio al arrancar.
ARRANCO_LIMPIO=0
if [ -z "$(git status --porcelain --untracked-files=normal)" ] && [ -z "$(hidden_changes)" ]; then ARRANCO_LIMPIO=1; fi

# Los digests de ARRANQUE: el de cada celda (gate-attestation.py) y el viejo. Se capturan en el mismo instante
# que la precondicion de arriba —y por eso viven pegados a ella— porque es contra esto que se re-chequea al
# final, antes de atestar. El porque entero esta en el bloque "atestacion".
DIGEST_T0=""
START_DIGESTS="$(python3 scripts/gate-attestation.py digest 2>/dev/null)" || START_DIGESTS=""
[ "$MODE" != only ] && DIGEST_T0="$(python3 scripts/gate-digest.py 2>/dev/null)"

# D52 — HEAD y la rama a la que apunta, tambien al arrancar: otra sesion en este worktree puede commitear, o cambiar de
# rama sobre el mismo commit, mientras corren los gates, y lo que el amend reescribiria seria trabajo de otro.
# `(suelto)` es un HEAD sin rama (un estado valido: `git symbolic-ref` sale 1); vacio, que git no pudo contestar.
rama_de_head() {
    local ref rc
    ref="$(git symbolic-ref -q HEAD 2>/dev/null)"; rc=$?
    case "$rc" in
        0) printf '%s' "$ref" ;;
        1) printf '(suelto)' ;;
    esac
}
HEAD_T0="$(git rev-parse HEAD 2>/dev/null)"
REF_T0="$(rama_de_head)"

# Versiones de herramienta observadas, ya como el JSON que va a `$1`. Una herramienta ausente da una version vacia:
# la celda que la usa no corre (D43). Lo que se compara con los pins de CADA celda lo decide `gate-attestation.py plan`.
# Corre en segundo plano y con `wait`: cualquiera de estas herramientas puede colgarse (CoreSimulator, Gradle) y un
# trap no corre mientras una llamada en primer plano no vuelve. `simctl` lleva su techo.
observe_versions() {
    (
    XCODE_V="$(xcodebuild -version 2>/dev/null | tr '\n' ' ' | sed -E 's/Xcode ([^ ]+) Build version ([^ ]+).*/\1 (\2)/')"
    CLANG_V="$(xcrun clang --version 2>/dev/null | head -1)"
    IOS_SDK_V="$(xcrun --sdk iphoneos --show-sdk-version 2>/dev/null)"
    CMAKE_V="$(cmake --version 2>/dev/null | head -1 | sed -E 's/cmake version //')"
    NINJA_V="$(ninja --version 2>/dev/null)"
    # El GCC del cruce a Windows: el del prefijo que usara el gate (default: Homebrew mingw-w64).
    MINGW_V="$("${WMA_CROSS_PREFIX:-x86_64-w64-mingw32-}g++" -dumpfullversion 2>/dev/null)"
    JVM_V="$(./gradlew --version 2>/dev/null | sed -nE 's/^Launcher JVM: +([0-9.]+).*/\1/p')"
    SIM_RUNTIME_V="$(simctl list runtimes -j 2>/dev/null | python3 -c '
import json,sys
rs=[r["version"] for r in json.load(sys.stdin)["runtimes"] if r["platform"]=="iOS" and r["isAvailable"]]
print(sorted(rs, key=lambda v: [int(x) for x in v.split(".")])[-1] if rs else "")' 2>/dev/null)"
    versiones_json
    ) > "$1" 2>/dev/null &
    PASO_PID=$!
    local rc
    esperar_pid "$PASO_PID"; rc=$?
    PASO_PID=""
    return "$rc"
}

json_str() { printf '%s' "$1" | tr -d '\000-\037' | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }

versiones_json() {
    printf '{"xcode":"%s","clang":"%s","ios_sdk":"%s","simulator_runtime":"%s","cmake":"%s","ninja":"%s","launcher_jvm":"%s","mingw_w64_gcc":"%s"}' \
        "$(json_str "$XCODE_V")" "$(json_str "$CLANG_V")" "$(json_str "$IOS_SDK_V")" "$(json_str "$SIM_RUNTIME_V")" \
        "$(json_str "$CMAKE_V")" "$(json_str "$NINJA_V")" "$(json_str "$JVM_V")" "$(json_str "$MINGW_V")"
}

digests_json() {
    printf '%s\n' "$START_DIGESTS" | awk -F'\t' 'BEGIN { printf "{" } NF == 2 { printf "%s\"%s\":\"%s\"", (n++ ? "," : ""), $1, $2 } END { printf "}" }'
}

plan_accion() { awk -F'\t' -v c="$1" '$1 == c { print $2 }' "$PLAN_FILE"; }
plan_motivo() { awk -F'\t' -v c="$1" '$1 == c { print $3 }' "$PLAN_FILE"; }

# Cuatro filas y ni una mas, una por celda local y cada una con una accion conocida.
plan_valido() {
    awk -F'\t' 'NF == 3 && $2 ~ /^(no-afectada|vigente|correr|correr-sin-atestar|no-corrido)$/ && $1 ~ /^(build|ios|cpp-tests-macos|windows-cross)$/ && !visto[$1]++ { n++ }
                 END { exit !(n == 4 && NR == 4) }' "$PLAN_FILE"
}

# El plan sale de gate-attestation.py (vigencia, filtro, herramientas, pins). Ilegible, vacio o con rc != 0:
# corren todas (fail-closed sobre el trabajo, nunca sobre la prueba).
hacer_plan() {
    local args=(plan --base "$BASE" --versiones "$WORK_DIR/versiones.json") c
    [ "$MODE" = completa ] && args+=(--todas)
    observe_versions "$WORK_DIR/versiones.json"
    if python3 scripts/gate-attestation.py "${args[@]}" > "$PLAN_FILE" 2> "$WORK_DIR/plan.err" && plan_valido; then
        return 0
    fi
    printf '  el plan no se pudo leer; corren todas las celdas:\n'
    sed 's/^/    /' "$WORK_DIR/plan.err"
    : > "$PLAN_FILE"
    for c in $CELDAS_LOCALES; do printf '%s\tcorrer\tel plan no se pudo leer\n' "$c" >> "$PLAN_FILE"; done
}

# El simulador propio (AC-074.12, D38). CoreSimulator acumula estado ENTRE SESIONES en una maquina de
# desarrollo, cosa que un runner del CI nunca sufre: sin higiene, tres operaciones de simctl seguidas
# se colgaron. La cura ya no es apagar todo: este gate crea SU simulador, lo usa por UDID y lo borra al
# salir. Lo unico que hace sin UDID propio es LEER (`simctl list`) y crear.

# Un simulador `wma-gate-*` de una corrida muerta (un SIGKILL no pasa por el trap): se NOMBRA con su
# comando de borrado y no se borra, porque borrar por nombre es tocar un UDID que no es de esta corrida.
# Si el pid del nombre sigue vivo es otra sesion corriendo su gate: no es un huerfano.
sim_orphans() {
    local name udid pid found=0 listado
    capturar "$WORK_DIR/huerfanos.json" simctl list devices -j
    listado="$(python3 -c '
import json, re, sys
for devs in json.load(sys.stdin)["devices"].values():
    for d in devs:
        if re.match(r"wma-gate-\d+-", d["name"]):
            print(d["name"] + "\t" + d["udid"])' < "$WORK_DIR/huerfanos.json" 2>/dev/null)"
    while IFS="$(printf '\t')" read -r name udid; do
        [ -n "$udid" ] || continue
        pid="${name#wma-gate-}"; pid="${pid%%-*}"
        kill -0 "$pid" 2>/dev/null && continue
        [ "$found" -eq 0 ] && say "simuladores huerfanos de corridas muertas (no se borran)"
        found=1
        printf '  %s (%s)\n    para borrarlo: xcrun simctl delete %s\n' "$name" "$udid" "$udid"
    done <<<"$listado"
}

# El runtime iOS del pin si esta instalado; si no, el mas nuevo observado (el gate corre igual, sin atestar).
# Queda en SIM_RUNTIME_ID (no se imprime: un `$(...)` en primer plano no se deja interrumpir).
sim_runtime_id() {
    capturar "$WORK_DIR/runtimes.json" simctl list runtimes -j
    SIM_RUNTIME_ID="$(python3 -c '
import json, sys
pin = json.load(open(sys.argv[1])).get("simulator_runtime", "")
rs = [r for r in json.load(sys.stdin)["runtimes"] if r["platform"] == "iOS" and r["isAvailable"]]
rs.sort(key=lambda r: [int(x) for x in r["version"].split(".")])
elegidos = [r for r in rs if r["version"] == pin] or rs[-1:]
print(elegidos[0]["identifier"] if elegidos else "")' "$PINS" < "$WORK_DIR/runtimes.json" 2>/dev/null)"
}

sim_colgado() {
    cat >&2 <<EOF

  CoreSimulator no responde.
  El gate NO lo reinicia: eso apagaria los simuladores de TODAS las sesiones de esta maquina,
  y esa decision es de quien la corre. Si estas seguro de que ninguna otra sesion los usa:

    killall -9 com.apple.CoreSimulator.CoreSimulatorService

  y volve a correr el gate. (El simulador propio, $SIM_NAME, se borra solo al salir.)
EOF
}

# Crea, enciende y deja listo el simulador propio. SIM_UDID queda con el UDID.
new_simulator() {
    local runtime
    SIM_SEQ=$(( SIM_SEQ + 1 ))
    sim_runtime_id
    runtime="$SIM_RUNTIME_ID"
    if [ -z "$runtime" ]; then
        printf '  no hay ningun runtime de iOS disponible en este Xcode\n' >&2
        return 1
    fi
    # Desde aca un `create` pudo crearlo sin que nos enteremos (señal, techo): la limpieza lo busca por nombre.
    SIM_CREATE_PENDIENTE=1
    capturar "$WORK_DIR/create.out" simctl create "$SIM_NAME-$SIM_SEQ" "$SIM_DEVICE_TYPE" "$runtime" || :
    SIM_UDID="$(tail -n 1 "$WORK_DIR/create.out")"
    if [ -z "$SIM_UDID" ]; then
        printf '  no se pudo crear el simulador propio (%s, %s)\n' "$SIM_DEVICE_TYPE" "$runtime" >&2
        sim_colgado
        return 1
    fi
    SIM_CREATE_PENDIENTE=0
    simctl boot "$SIM_UDID" >/dev/null 2>&1
    if ! simctl bootstatus "$SIM_UDID" -b >/dev/null 2>&1; then
        printf '  el simulador propio %s no termino de encender\n' "$SIM_UDID" >&2
        sim_colgado
        return 1
    fi
    printf '  simulador propio listo: %s\n' "$SIM_UDID"
}

# Los simuladores de ESTA corrida por su nombre exacto (`$SIM_NAME-N`: el pid, el epoch y el azar lo hacen unico):
# lo que un `create` cortado por una señal o por su techo pudo crear sin que SIM_UDID se enterara. Imprime UDIDs.
sims_de_esta_corrida() {
    capturar "$WORK_DIR/propios.json" simctl list devices -j
    python3 -c '
import json, re, sys
patron = re.escape(sys.argv[1]) + r"-\d+"
for devs in json.load(sys.stdin)["devices"].values():
    for d in devs:
        if re.fullmatch(patron, d["name"]):
            print(d["udid"])' "$SIM_NAME" < "$WORK_DIR/propios.json" 2>/dev/null
}

# Borra por UDID cada simulador que la busqueda por nombre encuentra. Un `create` cortado puede terminar DESPUES de
# muerto su paso (CoreSimulator lo sigue haciendo): si no hay nada todavia, se vuelve a mirar, hasta `$1` veces.
borrar_por_nombre() {
    local intentos="$1" i=0 udid hallados rc=0
    while [ "$i" -lt "$intentos" ]; do
        hallados=0
        for udid in $(sims_de_esta_corrida); do
            hallados=1
            simctl shutdown "$udid" >/dev/null 2>&1
            simctl delete "$udid" >/dev/null 2>&1 \
                || { printf '\n  no se pudo borrar el simulador propio. Para borrarlo a mano: xcrun simctl delete %s\n' "$udid" >&2; rc=1; }
        done
        [ "$hallados" -eq 1 ] && return "$rc"
        i=$(( i + 1 ))
        [ "$i" -lt "$intentos" ] && sleep 1
    done
    return 0
}

delete_own_sim() {
    if [ -z "$SIM_UDID" ]; then
        local pendiente="$SIM_CREATE_PENDIENTE"
        SIM_CREATE_PENDIENTE=0
        [ "$pendiente" -eq 1 ] && { borrar_por_nombre "$SIM_LIMPIEZA_INTENTOS"; return $?; }
        return 0
    fi
    local udid="$SIM_UDID"
    simctl shutdown "$udid" >/dev/null 2>&1
    if simctl delete "$udid" >/dev/null 2>&1; then
        SIM_UDID=""
        return 0
    fi
    printf '\n  no se pudo borrar el simulador propio. Para borrarlo a mano: xcrun simctl delete %s\n' "$udid" >&2
    SIM_UDID=""
    return 1
}

# --- los gates -------------------------------------------------------------

gate_guardrails() {
    say "guardrails (segundos, y fallan rapido)"
    step guardrails portability-self bash scripts/check-cpp-portability.sh --self-test || return 1
    step guardrails portability   bash scripts/check-cpp-portability.sh || return 1
    # REQ-061 AC-061.1 — lo que no corre en Windows se declara. Su --self-test primero, como los demas; la parte
    # estatica vigila los CMake de tests (incluido thirdparty/googletest.cmake) y las fuentes. El diff real de
    # registro (nm) vive en windows-cross; los resultados, en run-cpp-tests.ps1.
    step guardrails not-run-self  python3 scripts/check-windows-not-run.py --self-test || return 1
    step guardrails not-run       python3 scripts/check-windows-not-run.py || return 1
    # MINI-056 D1: el clasificador con el que el gate local decide si paga sanitizers. Un
    # "no toca" equivocado los saltea en silencio, asi que su test va en cada gate.
    step guardrails touches-native bash scripts/test-touches-native.sh || return 1
    step guardrails no-ui         bash scripts/check-no-ui-in-library.sh || return 1
    # WD-1.1 — el --self-test va PRIMERO y no es ceremonia: si el parser se
    # rompe, el lint queda en verde permanente, que es el peor estado posible
    # para un guardrail. Verificarlo cuesta 2 s.
    step guardrails rt-safety-self python3 scripts/check-rt-safety.py --self-test || return 1
    step guardrails rt-safety     python3 scripts/check-rt-safety.py || return 1
    # REQ-002 · S4 — misma disciplina que arriba: el self-test PRIMERO.
    # Este lint no busca "esperas sospechosas" por su forma —eso se evade sin
    # querer— sino que toda espera cruda en un test este CLASIFICADA. De 28, la
    # mayoria NO eran defectos: 13 polling y 8 estimulo. Clasificar era el trabajo.
    step guardrails waits-self    python3 scripts/check-test-waits.py --self-test || return 1
    step guardrails waits         python3 scripts/check-test-waits.py || return 1

    # REQ-006.4 — que un subsistema no vuelva a prepararse con un rate LITERAL.
    # No persigue el numero: persigue las LLAMADAS a preparar, que es donde el
    # rate real casi siempre esta disponible. El self-test va primero por la
    # misma razon que los otros dos: si el parser se rompe, el lint queda verde
    # para siempre.
    step guardrails rate-self     python3 scripts/check-literal-rate.py --self-test || return 1
    step guardrails literal-rate  python3 scripts/check-literal-rate.py || return 1

    # MINI-004 — que el contrato de ITuner ejerza TODA implementacion del modulo.
    # Kotlin/Native no tiene reflection, asi que las implementaciones se descubren
    # LEYENDO EL FUENTE y se comparan contra la lista de TunerSubjects.kt en las dos
    # direcciones. Sin esto la parametrizacion seria cosmetica: el tercer implementador
    # entra, nadie lo suma a la lista, y el contrato vuelve a probar dos — verde, y
    # todavia llamandose "contrato".
    step guardrails ituner-self   python3 scripts/check-ituner-implementations.py --self-test || return 1
    step guardrails ituner-impls  python3 scripts/check-ituner-implementations.py || return 1
    # REQ-048 S5 (D12) — toda reserva de la carga de un SoundFont pasa por el presupuesto (tsf.h), source-only.
    step guardrails tsf-alloc-self python3 scripts/check-tsf-load-alloc.py --self-test || return 1
    step guardrails tsf-alloc     python3 scripts/check-tsf-load-alloc.py || return 1
    # REQ-013 — "?quien LLAMA a esto?". REQ-012 entrego un mecanismo completo,
    # verificado con TSan y mutacion, que nadie llamaba en produccion: en un
    # telefono el DSP de entrada seguia sin seguir al rate, con la suite entera
    # en verde. Lo destapo un `grep` al terminar S3.
    #
    # El self-test PRIMERO, igual que los cuatro de arriba y por lo mismo: este
    # lint tiene una degradacion silenciosa propia —si `DEF_RE` deja de matchear,
    # el conjunto detectado queda vacio, coincide con "no hay deuda nueva" y el
    # lint queda VERDE PARA SIEMPRE revisando nada.
    step guardrails callers-self  python3 scripts/check-mechanism-callers.py --self-test || return 1
    step guardrails callers       python3 scripts/check-mechanism-callers.py || return 1
    step guardrails doc-self      python3 scripts/check-doc-counts.py --self-test || return 1
    step guardrails doc-counts    python3 scripts/check-doc-counts.py || return 1
    # Las rutas de los docs VIGENTES existen en git (los congelados llevan su marca y no
    # se miran). Source-only; --self-test primero, misma razon que arriba.
    step guardrails doc-links-self python3 scripts/check-doc-links.py --self-test || return 1
    step guardrails doc-links     python3 scripts/check-doc-links.py || return 1
    # REQ-025 — la FIRMA del cruce JNI, no solo el nombre. Va en guardrails y no en
    # `build` porque es source-only: no necesita .so ni NDK, al reves que su primo
    # check-jni-symbols. El --self-test primero, misma razon que los de arriba.
    step guardrails jni-sig-self  python3 scripts/check-jni-signatures.py --self-test || return 1
    step guardrails jni-signatures python3 scripts/check-jni-signatures.py || return 1
    # REQ-045 — que el RESULTADO del cruce llegue a algun lado. Es la cuarta pregunta
    # del camino JNI y ninguna de las otras tres la contesta: una firma perfecta sobre
    # un `WmaResult` tirado al piso le devuelve `Result.success` al consumidor con el
    # stream sin abrir. Source-only, y el --self-test primero por lo mismo que arriba.
    step guardrails jni-res-self  python3 scripts/check-jni-results.py --self-test || return 1
    step guardrails jni-results   python3 scripts/check-jni-results.py || return 1

    # REQ-045 S2 — que la CONFIGURACION llegue cuando todavia no hay motor. Es la QUINTA
    # pregunta del cruce, y las otras cuatro no la ven: un setter puede tener nombre,
    # firma y resultado impecables y seguir siendo un no-op mudo antes del init — no hay
    # crash, no hay log y no hay retorno. Eran 50. Source-only, --self-test primero.
    step guardrails jni-pre-self  python3 scripts/check-jni-preinit.py --self-test || return 1
    step guardrails jni-preinit   python3 scripts/check-jni-preinit.py || return 1

    # MINI-042 (D8) — cada JNIEXPORT entra al LibusbBackend por SU accesor: lo lento
    # (start/stop/select) bajo mOpMutex, lo corto bajo mMutex. Un start() bajo el lock de
    # estado congela a Main y ningun test de host lo ve: el arnes JNI usa un backend vacio.
    # Source-only, --self-test primero.
    step guardrails jni-usb-self  python3 scripts/check-jni-usb-access.py --self-test || return 1
    step guardrails jni-usb       python3 scripts/check-jni-usb-access.py || return 1

    # REQ-047 S4 — UN lugar por pin: googletest, el NDK/CMake del SDK, java-version,
    # el Xcode del CI y el SHA de cada action. Un pin escrito dos veces se bumpea en
    # uno y en el otro no, con el build verde. Source-only; --self-test primero.
    step guardrails dep-pins-self python3 scripts/check-dep-pins.py --self-test || return 1
    step guardrails dep-pins      python3 scripts/check-dep-pins.py || return 1

    # REQ-047 S4 (4.10) — el instrumento que diffea el artefacto publicado contra el
    # registro (AC-047.2) tiene que poder fallar: un caso por comparador. Sólo el
    # self-test: el diff real necesita un publish y la credencial del registro, así
    # que lo corre a mano la etapa que toca lo publicado. Source-only, un segundo.
    step guardrails artifact-diff-self python3 scripts/diff-published-artifact.py --self-test || return 1
}

# AC-074.2 (D39) — cada celda termina auditada: sus exclusiones contra lo que de verdad lee. Todo rc != 0
# es rojo (D34: 1 es «rojo», 2 es uso y 3 es «no se pudo»; ninguno vale como verde).
run_audit() { python3 scripts/affected-gates.py --auditar "$@"; }

# El LastTest.log de la suite: la COPIA que run-cpp-tests.sh deja en el build dir. El original lo pisa con uno
# vacio el `ctest -N` con el que ese script cuenta los tests (y cualquier `ctest --show-only`).
LASTTEST_LOG="audio/src/main/cpp/tests/build/LastTest.suite.log"

# La suite, bajo --trazar. Su salida se copia aparte (tee) para cruzar los `(Skipped)` de ctest con el log, haya o no
# log del paso (GATE_VERBOSE no lo escribe).
# RC_TRAZA_PERDIDA es el rc de `--trazar` para «el comando salio 0 y la traza se perdio» (encabezado de affected-gates.py).
# Eso NO es una suite roja: la suite anduvo y lo que falta es la prueba de lo que leyo. Se deja un marcador y el paso
# cierra bien; la celda decide que hacer con el (gate_cpp_tests_macos).
RC_TRAZA_PERDIDA=4
suite_cmd() {
    python3 scripts/affected-gates.py --trazar --salida "$TRAZA_DIR/suite.traza" -- bash scripts/run-cpp-tests.sh 2>&1 | tee "$TRAZA_DIR/suite.out"
    local rc="${PIPESTATUS[0]}"
    if [ "$rc" -eq "$RC_TRAZA_PERDIDA" ]; then
        : > "$TRAZA_DIR/perdida"
        return 0
    fi
    return "$rc"
}
salteados_cmd() { python3 scripts/gate-attestation.py salteados "$LASTTEST_LOG" --resumen "$TRAZA_DIR/suite.out" > "$TRAZA_DIR/salteados.json"; }
sf3_cmd()       { python3 scripts/gate-attestation.py sf3 > "$TRAZA_DIR/sf3.json"; }

gate_cpp_tests_macos() {
    say "cpp-tests-macos — la suite bajo Apple clang + libc++"
    # La suite corre UNA vez, bajo --trazar, y esa traza es la que se audita. La traza va FUERA del repo
    # y nada la toca entre que termina la suite y la auditoria: si el arbol cambia, la huella la invalida.
    mkdir -p "$TRAZA_DIR"
    # El log de una corrida anterior no vale: sin este borrado, una suite que no escribio el suyo atestaria el viejo.
    rm -f "$LASTTEST_LOG"
    step cpp-tests-macos suite    suite_cmd || return 1
    # Suite verde y traza perdida: la celda no se atesta y tampoco es un rojo (no borra su entrada vigente). La suite no se
    # repite y una traza incompleta no se acepta: `log stream` perdio lecturas y la auditoria las tomaria por inexistentes.
    if [ -e "$TRAZA_DIR/perdida" ]; then
        printf '  suite verde, sin auditar: `log stream` perdio mensajes durante la suite (la traza de lecturas esta incompleta y no se acepta);\n'
        printf '  la celda NO se atesta y su entrada vigente, si la hay, no se toca. No es un test rojo: volve a correr la celda.\n'
        return "$CELDA_SIN_AUDITAR"
    fi
    # D40: lo que la suite salteo por un recurso ausente y el .sf3 que vio. Sin poder obtenerlos, la celda es roja.
    step cpp-tests-macos salteados salteados_cmd || return 1
    step cpp-tests-macos sf3      sf3_cmd || return 1
    step cpp-tests-macos audit    run_audit cpp-tests-macos --traza "$TRAZA_DIR/suite.traza" || return 1
}

gate_windows_cross() {
    say "windows-cross — el arbol compila para Windows (MinGW-w64, -Werror, sin ejecutar)"
    # REQ-061: compila los OBJETOS de desktop/ y de la suite de host, y la DLL Release. El self-test primero,
    # como los lints: un parser de `FAILED:` roto dejaria el gate verde para siempre.
    # Baseline-trinquete en scripts/windows-cross/baseline.txt (lo vacia REQ-061 S2).
    step windows-cross self-test  python3 scripts/windows-cross/check.py --self-test || return 1
    step windows-cross objects    python3 scripts/windows-cross/check.py || return 1
    # AC-061.5: la DLL Release (-O3, -Werror, -static), con sus exports e imports verificados.
    step windows-cross dll        python3 scripts/windows-cross/check.py --dll || return 1
    step windows-cross audit      run_audit windows-cross || return 1
}

gate_ios() {
    say "ios"
    # ESTE PASO ES OBLIGATORIO Y VA PRIMERO. No es redundante con Gradle, aunque
    # lo parezca: los inputs declarados de `buildIosNativeLib` son SOLO el arbol
    # de C++ (build-logic/.../KmpNativeConventionPlugin.kt), no este script. Un
    # cambio en scripts/build-ios.sh sin cambios en C++ dejaria la task
    # UP-TO-DATE y el .a viejo sobreviviria. Corriendolo suelto, CMake reconstruye
    # y, como cinterop declara el CONTENIDO del .a como input, la invalidacion
    # cascadea. Medido el 2026-07-29: con el .a cambiado, 7 de 12 tasks se
    # re-ejecutan y iosSimulatorArm64Test pasa de 2,4 s (UP-TO-DATE) a 58,6 s.
    step ios build-ios            bash scripts/build-ios.sh || return 1

    step ios compile-kotlin       ./gradlew :audio:compileKotlinIosArm64 :audio:compileKotlinIosSimulatorArm64 || return 1

    # AC-074.12 — el source set COMPARTIDO iosMain: ni este gate ni el CI lo compilaban, y es lo que
    # compila un consumidor KMP con targets iOS. Los compile de arriba son por target.
    step ios compile-iosmain      ./gradlew :audio:compileIosMainKotlinMetadata || return 1

    new_simulator || { FAILED_STEP="ios:simulador-propio"; return 1; }
    sim_step ios sim-test         sim_test_cmd || return 1

    # EL XCFRAMEWORK NO VA ACA, y es deliberado (2026-08-05). En `ci.yml` sus dos
    # pasos corren SOLO fuera de `pull_request`, asi que el gate tampoco los
    # corre: el contrato de este script es reproducir lo que el CI iba a correr
    # en el PR, no mas.
    #
    # Por que se lo saco del camino caliente, medido:
    #   - CERO consumidores. Ni NoisyPad (consume la coordenada Gradle KMP), ni
    #     :harness (embebe su propio HarnessKit.framework), ni nada afuera. Y no
    #     se distribuye: los releases no llevan assets y a Packages sube el
    #     artefacto KMP, no el XCFramework.
    #   - Su justificacion unica —"es lo unico que prueba que el .a embebido en
    #     el klib resuelve al linkear un binario"— ya la cubre el harness:
    #     HarnessKit.framework lleva los MISMOS 253 simbolos wma_*, y ademas
    #     arranca la app.
    #   - Costaba 138 s de los 637 s del job `ios`, y aca era el paso que hizo
    #     saltar DOS VECES el techo global de 45 min: 2 s con el build caliente,
    #     772 s tras un bump de toolchain, 2097 s tras tocar AudioEngine.h.
    #
    # Lo que se pierde pre-merge es UNA cosa y esta acotada: el link del
    # framework para el slice de DEVICE (ios-arm64). El simulador lo cubre el
    # harness y el .a de device lo cubre build-ios.sh; una rotura de ese link
    # ahora aparece como master rojo, no como PR rojo. Cada merge a master lo
    # sigue verificando, asi que nunca se convierte en sorpresa de release.
    #
    # `scripts/test-attestation.sh` tiene el guardian de paridad: si el paso
    # vuelve al camino de PR de ci.yml sin volver aca, falla.
    sim_step ios harness          harness_cmd || return 1

    step ios audit                run_audit ios || return 1
}

# Los pasos que tocan el simulador leen SIM_UDID al ARRANCAR (no al definirse): el reintento los vuelve a
# correr con el simulador nuevo. El UDID viaja como argumento (Gradle) y como variable de ese solo comando
# (el harness), nunca exportado: lo demas que corre el gate no tiene que verlo.
sim_test_cmd() { ./gradlew :audio:iosSimulatorArm64Test "-Pwma.simulatorUdid=$SIM_UDID"; }
harness_cmd()  { WMA_SIMULATOR_UDID="$SIM_UDID" bash scripts/build-harness.sh --ios-only; }

# Un paso que toca el simulador: con techo de tiempo, y con UN reintento sobre un simulador NUEVO, pero sólo si la
# falla es la del simulador (AC-074.12). Un reintento que se traga un test inestable lo declara verde: por eso un test
# fallado, o una falla que no se reconoce, es rojo sin reintento. El reintento no es optimismo: con CoreSimulator
# podrido las operaciones cuelgan indefinidamente y un simulador recien creado sale del mal estado del anterior. Ya no
# se resetea el servicio (apagaria los simuladores de otras sesiones): se borra el propio y se crea otro. Un solo
# reintento: si vuelve a colgarse, el gate es rojo y el CI corre entero, que es el default seguro.

# Lo que CoreSimulator dice cuando no responde. Son mensajes reales de CoreSimulator.framework (Xcode 26; `strings` sobre
# el framework), no formas inventadas. Un mensaje nuevo que no esta aca no reintenta: el costo es un rojo de mas.
SIM_FIRMAS_NO_RESPONDE=(
    'CoreSimulatorService connection became invalid'
    'CoreSimulatorService connection interrupted'
    'Unable to connect to CoreSimulatorService'
    'Failed to load CoreSimulatorService'
    'not connected to CoreSimulatorService'
)

sim_no_responde() {
    local f args=()
    for f in "${SIM_FIRMAS_NO_RESPONDE[@]}"; do args+=(-e "$f"); done
    grep -qF "${args[@]}" "$1" 2>/dev/null
}

# ¿Corrieron tests y alguno fallo? Los formatos de `:audio:iosSimulatorArm64Test` (Gradle sobre el runner de Kotlin/Native,
# medidos en un log real): `<Clase>.<test>[iosSimulatorArm64] FAILED`, `324 tests completed, 1 failed` y `There were failing
# tests`; el `> Task :x FAILED` NO cuenta (tambien lo da un simulador colgado), y `[  FAILED  ]` es el de gtest.
sim_test_fallado() {
    grep -qE -e '^[0-9]+ tests? completed, [0-9]+ failed' -e 'There were failing tests' \
        -e '^[^>[:space:]].*(\[[A-Za-z0-9_]+\]| > .+) FAILED$' -e '^\[  FAILED  \]' "$1" 2>/dev/null
}

# 0 si el intento que termino con rc $1 y log $2 puede reintentarse; si no, 1 y SIM_MOTIVO dice por que no.
sim_reintentable() {
    local rc="$1" log="$2"
    SIM_MOTIVO=""
    if [ -n "${GATE_VERBOSE:-}" ] || [ ! -e "$log" ]; then
        SIM_MOTIVO="no hay log de este intento para mirar (GATE_VERBOSE no lo escribe): no se sabe si corrieron tests"
    elif sim_test_fallado "$log"; then
        SIM_MOTIVO="el log dice que corrieron tests y alguno fallo: un test rojo no se tapa con un reintento"
    elif [ "$rc" -eq 124 ]; then
        return 0
    elif [ "$rc" -ge 128 ]; then
        SIM_MOTIVO="el paso termino con rc=$rc (puede ser la señal $(( rc - 128 ))) sin que venciera su timeout: no es un simulador que no responde"
    elif sim_no_responde "$log"; then
        return 0
    else
        SIM_MOTIVO="la falla (rc=$rc) no es un timeout ni una firma conocida de CoreSimulator que no responde"
    fi
    return 1
}

sim_step() {
    local gate="$1" label="$2"; shift 2
    local log="$LOG_DIR/wma-gate-${gate}-${label}.log"
    STEP_LIMIT="$SIM_STEP_TIMEOUT"
    if step "$gate" "$label" run_with_timeout "$SIM_STEP_TIMEOUT" "$@"; then
        STEP_LIMIT=""
        return 0
    fi
    if ! sim_reintentable "$LAST_RC" "$log"; then
        printf '     sin reintento: %s\n' "$SIM_MOTIVO"
        STEP_LIMIT=""
        return 1
    fi
    printf '     el paso toca el simulador y no respondio (rc=%s) — borrando el simulador propio y reintentando UNA vez con otro\n' "$LAST_RC"
    delete_own_sim
    if ! new_simulator; then
        FAILED_STEP="$gate:simulador-propio"
        STEP_LIMIT=""
        return 1
    fi
    step "$gate" "$label-retry" run_with_timeout "$SIM_STEP_TIMEOUT" "$@"
    local rc=$?
    [ "$rc" -ne 0 ] && [ "$LAST_RC" -eq 124 ] && sim_colgado
    STEP_LIMIT=""
    return "$rc"
}

gate_build() {
    say "build — la mitad Android"
    step build kotlin-unit        ./gradlew :audio:testDebugUnitTest || return 1
    # REQ-055 S1 — el target JVM es lo UNICO que prueba que jvmSharedMain no toca
    # `android.*`: el compile de Android ve esas fuentes con android.jar en el
    # classpath y no rechaza nada. Sin este paso, la primera compilacion de
    # desktop seria la del publish, con publicaciones ya subidas a medias.
    step build compile-desktop    ./gradlew :audio:compileKotlinDesktop || return 1
    step build assemble-debug     ./gradlew :audio:assembleDebug || return 1
    step build harness-android    bash scripts/build-harness.sh --android-only || return 1
    step build assemble-release   ./gradlew :audio:assembleRelease || return 1

    # MINI-001 — toda `external fun` del bridge tiene su simbolo JNI en el .so.
    #
    # VA ACA Y NO EN guardrails, y no es acomodo: necesita el .so, que recien
    # existe despues de assemble-release. Los guardrails corren en segundos y
    # ANTES de construir nada.
    #
    # El self-test va PRIMERO, con la misma disciplina que rt-safety y waits: un
    # chequeo que no sabe fallar da verde para siempre y se ve identico a uno que
    # anda. Y el chequeo real FALLA si no pudo chequear (sin .so, sin nm, cero
    # declaraciones): "no pude mirar" nunca es un pase.
    step build jni-symbols-self   python3 scripts/check-jni-symbols.py --self-test || return 1
    step build jni-symbols        python3 scripts/check-jni-symbols.py || return 1

    # MINI-036 — el .so que se publica compila con las flags de release. Hasta
    # MINI-036 el bloque de optimizaciones del CMakeLists pedia "Release", AGP
    # construye RelWithDebInfo, y todas las versiones salieron a -O2 sin LTO con
    # el CMakeLists diciendo lo contrario. Por eso lee las flags EFECTIVAS del
    # build.ninja que produjo el .so empaquetado (atado por contenido), no el
    # CMakeLists. Va aca por lo mismo que jni-symbols: necesita el build de
    # assemble-release. El --self-test primero.
    step build release-flags-self python3 scripts/check-release-flags.py --self-test || return 1
    step build release-flags      python3 scripts/check-release-flags.py || return 1

    step build audit              run_audit build || return 1
}

gate_sanitizers() {
    say "sanitizers locales (opt-in — NO se atestan, el CI es la autoridad)"
    step sanitizers asan-ubsan \
        env SANITIZE=address,undefined \
            ASAN_OPTIONS=abort_on_error=1 \
            UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
            bash scripts/run-cpp-tests.sh || return 1
}

# --- corrida ---------------------------------------------------------------

palabra()         { printf '%s\t%s\n' "$1" "$2" >> "$PALABRAS_FILE"; }
palabra_de()      { awk -F'\t' -v c="$1" '$1 == c { w = $2 } END { print w }' "$PALABRAS_FILE"; }
resultado_celda() { awk -F'\t' -v c="$1" '$1 == c { r = $2 } END { print (r == "" ? "no-corrida" : r) }' "$CELDAS_FILE"; }
segundos_celda()  { awk -F'\t' -v c="$1" 'index($1, c ":") == 1 { s += $2 } END { print s + 0 }' "$RESULTS"; }

FALLOS=""
NO_AUDITADAS=""      # celdas cuya suite dio verde pero no se pudieron auditar: ni verdes ni rojas (resultado `sin-auditar`)
CELDA_SIN_AUDITAR=9  # lo que devuelve la funcion de una celda en ese caso
nota_fallo() { FALLOS="${FALLOS:+$FALLOS, }$FAILED_STEP"; }

# Corre UNA celda entera. Un rojo se anota y el resto sigue: cada celda es independiente (D42).
run_cell() {
    local c="$1" fn
    case "$c" in
        cpp-tests-macos) fn=gate_cpp_tests_macos ;;
        windows-cross)   fn=gate_windows_cross ;;
        ios)             fn=gate_ios ;;
        build)           fn=gate_build ;;
        lints)           fn=gate_guardrails ;;
    esac
    # Sólo `ios` usa simulador: es la unica celda que nombra huerfanos y la unica que crea el suyo.
    if [ "$c" = ios ]; then sim_orphans; fi
    "$fn"
    local rc_celda=$?
    if [ "$rc_celda" -eq 0 ]; then
        printf '%s\tverde\n' "$c" >> "$CELDAS_FILE"
    elif [ "$rc_celda" -eq "$CELDA_SIN_AUDITAR" ]; then
        # No es un rojo: no pone RC ni anota un fallo, y `registrar` la ve como «no-corrida» (no toca su entrada).
        printf '%s\tsin-auditar\n' "$c" >> "$CELDAS_FILE"
        NO_AUDITADAS="${NO_AUDITADAS:+$NO_AUDITADAS, }$c"
    else
        printf '%s\trojo\n' "$c" >> "$CELDAS_FILE"
        RC=1
        nota_fallo
    fi
    return 0
}

start_heartbeat

# El techo global. Si el gate entero se pasa de 45 min, algo se colgo de una
# forma que los timeouts de simctl no cubren.
#
# `nap_de_hijo` y no `sleep`, por lo explicado en su comentario: era ESTE watcher el que
# dejaba el huerfano de 45 min sosteniendo el stdout del gate. Y `>/dev/null`
# porque no escribe una sola linea a stdout —su aviso va a stderr—, asi que
# ademas le sacamos la posibilidad estructural de retener el pipe.
#
# Manda TERM, no `kill -9`: un SIGKILL se salta el trap y deja el simulador propio vivo y los pasos
# huerfanos. Con TERM el trap mata a los descendientes, borra el simulador y sale con rc != 0.
( vigilar_techo $$ ) >/dev/null &
GLOBAL_WATCHER=$!

: > "$CELDAS_FILE"
: > "$PALABRAS_FILE"
GUARD=no-corrida
INCOMPLETA=0

if [ "$MODE" = only ]; then
    run_cell "$ONLY"
else
    hacer_plan
    say "plan  (base ${BASE})"
    awk -F'\t' '{ printf "  %-16s %-20s %s\n", $1, $2, $3 }' "$PLAN_FILE"
    # Los guardrails corren SIEMPRE y un rojo no frena a las celdas: lo que dieron verde se atesta igual (D42).
    GUARD=verde
    if ! gate_guardrails; then GUARD=rojo; RC=1; nota_fallo; fi
    for c in $CELDAS_LOCALES; do
        case "$(plan_accion "$c")" in
            correr|correr-sin-atestar) run_cell "$c" ;;
            no-corrido)
                palabra "$c" "no corrido: $(plan_motivo "$c")"
                [ "$MODE" = completa ] && INCOMPLETA=1 ;;
            vigente)       palabra "$c" "vigente: $(plan_motivo "$c")" ;;
            *)             palabra "$c" "no-afectada: $(plan_motivo "$c")" ;;
        esac
    done
    if [ "$MODE" = completa ] && [ "$RC" -eq 0 ] && [ "$DO_SANITIZERS" -eq 1 ]; then
        gate_sanitizers || { RC=1; nota_fallo; }
    fi
fi

kill "$GLOBAL_WATCHER" 2>/dev/null
kill "$HEARTBEAT_PID" 2>/dev/null; HEARTBEAT_PID=""

TOTAL=$(( $(date +%s) - START_EPOCH ))

say "resumen  ($(fmt_elapsed "$TOTAL"))"
awk -F'\t' '{ printf "  %-34s %5ss  rc=%s\n", $1, $2, $3 }' "$RESULTS"

# --- la atestacion ---------------------------------------------------------

# La corrida que se le da a `registrar`, en JSON. Las versiones van enteras en cada celda verde: `registrar`
# se queda con las de su celda (MAPA_PINS) y decide si estan al dia.
extra_celda() {
    [ "$1" = cpp-tests-macos ] || return 0
    printf ',"extra":{%s,"sf3":%s}' \
        "$(tr -d '\n' < "$TRAZA_DIR/salteados.json" | sed -e 's/^{//' -e 's/}[[:space:]]*$//')" \
        "$(tr -d '\n' < "$TRAZA_DIR/sf3.json")"
}

armar_corrida() {
    local c sep="" guardrails="$GUARD"
    [ "$MODE" = only ] && guardrails=no-corrida
    # Los campos viejos prometen «todo verde»: un rojo de CUALQUIER parte de la corrida (guardrails, una celda, un
    # sanitizer) los deja donde estaban, salvo `gates[celda]` de una celda roja sobre el mismo contenido (D53: lo quita
    # `registrar`). Las entradas por celda verdes se atestan igual.
    [ "$RC" -ne 0 ] && [ "$guardrails" = verde ] && guardrails=rojo
    printf '{"arranque":{"digests":%s,"legado":"%s"},"guardrails":"%s","total_seconds":%s,"celdas":{' \
        "$(digests_json)" "$DIGEST_T0" "$guardrails" "$TOTAL"
    for c in $CELDAS_LOCALES; do
        printf '%s' "$sep"
        sep=","
        case "$(resultado_celda "$c")" in
            verde) printf '"%s":{"resultado":"verde","segundos":%s,"versiones":%s%s}' \
                       "$c" "$(segundos_celda "$c")" "$(cat "$WORK_DIR/versiones.json")" "$(extra_celda "$c")" ;;
            rojo)  printf '"%s":{"resultado":"rojo"}' "$c" ;;
            *)     printf '"%s":{"resultado":"no-corrida"}' "$c" ;;
        esac
    done
    printf '}}\n'
}

# Enmienda el commit con la atestacion. El amend sólo agrega el archivo de atestacion, que esta EXCLUIDO de los
# digests, asi que los que acaban de calcularse siguen siendo correctos despues. Y lo agrega SOLO a el (`--only`):
# lo que otro tenga en el indice no viaja a un commit que ya probo otra cosa. Cualquier falla es rojo, y lo que
# no se commiteo no se dice commiteado.
enmendar() {
    local antes ahora tocados motivo="" rama
    antes="$(git rev-parse HEAD 2>/dev/null)"
    rama="$(rama_de_head)"
    if [ -z "$antes" ] || [ -z "$HEAD_T" ]; then
        motivo="no se pudo leer HEAD antes de enmendar"
    elif [ "$antes" != "$HEAD_T" ]; then
        motivo="HEAD cambio desde el re-chequeo (era ${HEAD_T:0:12}, ahora ${antes:0:12}): otro commit entro en el medio y no se lo enmienda"
    elif [ "$rama" != "$REF_T" ]; then
        motivo="la rama de HEAD cambio desde el re-chequeo (era ${REF_T#refs/heads/}, ahora ${rama#refs/heads/}): no se enmienda una rama que no es la que se probo"
    elif ! git add -- "$ATTESTATION"; then
        motivo="git add $ATTESTATION fallo: la atestacion quedo escrita y sin commitear"
    elif ! git commit --amend --no-edit --quiet --only -- "$ATTESTATION"; then
        motivo="git commit --amend fallo: la atestacion quedo escrita y sin commitear"
    else
        ahora="$(git rev-parse HEAD 2>/dev/null)"
        tocados="$(git diff --name-only "$antes" "$ahora" 2>/dev/null)"
        if [ -z "$ahora" ] || [ "$tocados" != "$ATTESTATION" ]; then
            motivo="el commit enmendado no es el arbol que se probo (HEAD era ${antes:0:12}, ahora ${ahora:0:12}; cambia: $(printf '%s' "$tocados" | tr '\n' ' '))"
        fi
    fi
    if [ -n "$motivo" ]; then
        ATT_OK=0
        ATT_MOTIVO="$motivo"
        RC=1
        FALLOS="${FALLOS:+$FALLOS, }atestacion:commit"
        printf '  %s\n' "$motivo" >&2
        return 0
    fi
    AMENDADO=1
    printf '  commiteada en %s\n' "$(git rev-parse --short HEAD)"
}

# Lo que se dice de una deriva: con `--only` la entrada no se toca; en las demas, no se escribe nada. Lee DRIFT, y los
# DIGEST, DIRT y HIDDEN de `atestar` (que la llama).
informar_deriva() {
    ATT_MOTIVO="$DRIFT"
    if [ "$MODE" = only ]; then
        printf '  la entrada de %s no se toca: %s.\n' "$ONLY" "$DRIFT"
    else
        printf '  no se escribe nada: %s.\n' "$DRIFT"
        if [ -n "$DIGEST_T0" ] && [ -n "$DIGEST" ] && [ "$DIGEST" != "$DIGEST_T0" ]; then
            printf '    al arrancar : %s\n    ahora       : %s\n' "$DIGEST_T0" "$DIGEST"
        fi
        [ -n "$DIRT" ] && { git status --short; [ -n "$HIDDEN" ] && printf '%s\n' "$HIDDEN"; }
    fi
}

# D52 — ¿HEAD o su rama cambiaron entre el arranque y el re-chequeo? Imprime el motivo, o nada. Un HEAD que no se
# pudo leer en uno de los dos momentos es vacio contra un sha: cambio. Ni el commit ni el HEAD suelto son un problema,
# lo es que cambien.
deriva_de_head() {
    if [ "$HEAD_T" != "$HEAD_T0" ]; then
        printf 'HEAD cambio MIENTRAS corrian los gates (era %s, ahora %s): otro commit entro en el medio' "${HEAD_T0:0:12}" "${HEAD_T:0:12}"
    elif [ "$REF_T" != "$REF_T0" ]; then
        printf 'la rama de HEAD cambio MIENTRAS corrian los gates (era %s, ahora %s)' "${REF_T0#refs/heads/}" "${REF_T#refs/heads/}"
    fi
}

AMENDADO=0       # 1: la atestacion esta commiteada en HEAD (el CI la ve)
HEAD_T=""        # HEAD justo antes de escribir; si es el de arranque, el amend enmienda ese commit y no uno ajeno
REF_T=""         # la rama de HEAD en ese mismo instante
ATT_OK=0         # 1: el documento en disco es el que sale de esta corrida
ATT_MOTIVO=""    # por que no se atesto
DRIFT=""

atestar() {
    say "atestacion"

    # LA PRECONDICION DE ARBOL LIMPIO VALE PARA UN INSTANTE: el de su propia
    # ejecucion. Los gates tardan entre 2 y 25 minutos y el digest se computa ACA,
    # al final — asi que sin re-chequear, cualquier cosa que entre al indice en el
    # medio (vos que seguis trabajando, otra terminal, un agente que aplica un fix)
    # queda atestada sin que ningun gate la haya visto. Y el CI la honra igual: el
    # digest atestado y el real coinciden, porque los dos son el contenido NUEVO.
    # Es un falso verde que no deja rastro en ningun log.
    #
    # Auditado el 2026-08-05 sobre los 12 PRs de 405474c..702dac1: nunca se disparo.
    # El agujero era latente, no observado — pero es reproducible en tres comandos.
    # Ver docs/ci/local_first.md §7.12.
    #
    # Se re-chequean las DOS cosas que la precondicion garantizaba, porque prueban
    # cosas distintas: el DIGEST es lo que el CI compara, y el ARBOL LIMPIO es lo
    # que hace que los gates hayan corrido sobre el indice y no sobre otra cosa. Un
    # cambio de prosa mueve el segundo y no el primero, y se rechaza igual: enumerar
    # que prosa puede o no influir en un gate es probar una ausencia, y sale mas
    # caro que la corrida de CI que cuesta equivocarse. El digest de CADA celda lo
    # re-chequea `registrar` contra el de arranque (el viejo, ademas, si la corrida es completa).
    #
    # Va ANTES de escribir la atestacion, y eso es load-bearing: una corrida deja el
    # arbol con EXACTAMENTE un archivo modificado —.github/local-gate.json— y lo
    # escribe este script unas lineas mas abajo. Aca todavia esta limpio; ningun gate
    # toca un archivo trackeado.
    #
    # Falla cualquiera de los dos → GATE VERDE, SIN atestacion, y no se escribe NADA
    # (tampoco un borrado: con deriva no se sabe que contenido dio rojo). Fail-closed
    # sobre la PRUEBA, nunca sobre el gate: el unico costo es que el CI corra lo que
    # no quedo atestado.
    local DIGEST DIRT HIDDEN
    DIGEST="$(python3 scripts/gate-digest.py)"
    DIRT="$(git status --porcelain --untracked-files=normal)"
    HIDDEN="$(hidden_changes)"
    [ -n "$HIDDEN" ] && DIRT="$DIRT${DIRT:+$'\n'}$HIDDEN"

    if [ -z "$START_DIGESTS" ]; then
        DRIFT="no se pudo computar el digest de cada celda al arrancar"
    elif [ "$MODE" = only ]; then
        if [ "$ARRANCO_LIMPIO" -ne 1 ]; then
            DRIFT="el arbol no estaba limpio al arrancar"
        elif [ -n "$DIRT" ]; then
            DRIFT="el arbol de trabajo se ensucio MIENTRAS corria la celda"
        elif [ ! -f "$ATTESTATION" ]; then
            DRIFT="no hay $ATTESTATION de donde borrar"
        fi
    elif [ -z "$DIGEST_T0" ]; then
        DRIFT="no se pudo computar el digest al arrancar"
    elif [ -z "$DIGEST" ]; then
        DRIFT="no se pudo recomputar el digest"
    elif [ "$DIGEST" != "$DIGEST_T0" ]; then
        DRIFT="el contenido cambio MIENTRAS corrian los gates"
    elif [ -n "$DIRT" ]; then
        DRIFT="el arbol de trabajo se ensucio MIENTRAS corrian los gates"
    fi

    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi

    armar_corrida > "$WORK_DIR/corrida.json"
    local reg_rc
    python3 scripts/gate-attestation.py registrar --corrida "$WORK_DIR/corrida.json" > "$WORK_DIR/nuevo.json" 2> "$WORK_DIR/registrar.err"
    reg_rc=$?
    if [ "$reg_rc" -eq 1 ]; then
        sed 's/^/  /' "$WORK_DIR/registrar.err"
        DRIFT="el digest de una celda cambio MIENTRAS corrian los gates"
        ATT_MOTIVO="$DRIFT"
        return 0
    elif [ "$reg_rc" -ne 0 ]; then
        sed 's/^/  /' "$WORK_DIR/registrar.err"
        ATT_MOTIVO="registrar fallo (rc=$reg_rc): no se escribio nada"
        printf '  %s\n' "$ATT_MOTIVO" >&2
        RC=1
        FALLOS="${FALLOS:+$FALLOS, }atestacion:registrar"
        return 0
    fi

    # Despues de `registrar`, que dice primero la deriva de un digest, y JUSTO antes de escribir (tambien con
    # `--no-amend`): HEAD y la rama se leen aca y no al empezar a atestar, porque `registrar` tarda y es una ventana
    # en la que otra sesion puede commitear o cambiar de rama. Si hay deriva no se imprimen sus notas: hablan de lo
    # que se iba a escribir («escritos», «quitado») y no se escribe nada.
    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"
    REF_T="$(rama_de_head)"
    DRIFT="$(deriva_de_head)"
    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi
    sed 's/^/  /' "$WORK_DIR/registrar.err"

    if [ -f "$ATTESTATION" ] && cmp -s "$WORK_DIR/nuevo.json" "$ATTESTATION"; then
        ATT_OK=1
        git diff --quiet HEAD -- "$ATTESTATION" 2>/dev/null && AMENDADO=1
        printf '  el documento no cambia: ni se escribe ni se enmienda.\n'
        return 0
    fi
    if ! escribir_atestacion "$WORK_DIR/nuevo.json"; then
        ATT_MOTIVO="no se pudo escribir $ATTESTATION"
        printf '  %s\n' "$ATT_MOTIVO" >&2
        RC=1
        FALLOS="${FALLOS:+$FALLOS, }atestacion:escribir"
        return 0
    fi
    ATT_OK=1
    printf '  %s\n' "$ATTESTATION"
    if [ "$MODE" = only ]; then
        printf '  (--only: la entrada vigente de %s se borro del archivo; no se commitea)\n' "$ONLY"
    elif [ "$DO_AMEND" -eq 1 ]; then
        enmendar
    else
        printf '  (--no-amend: el archivo quedo sin commitear)\n'
    fi
}

if [ "$ONLY" = lints ]; then
    ATT_MOTIVO="los lints no se atestan"
elif [ "$MODE" != only ] || [ "$(resultado_celda "$ONLY")" = rojo ]; then
    if [ -s "$CELDAS_FILE" ]; then
        atestar
    else
        ATT_MOTIVO="ninguna celda corrio: no hay nada que atestar"
    fi
fi

# Lo que el resumen dice de cada celda que corrio: nunca «verde» ni «pass» por algo que no se atesto.
for c in $CELDAS_LOCALES lints; do
    case "$(resultado_celda "$c")" in
        rojo) palabra "$c" "roja" ;;
        sin-auditar) palabra "$c" "sin auditar: la suite dio verde pero la traza de lecturas se perdio; no se atesta" ;;
        verde)
            if [ "$MODE" = only ]; then
                palabra "$c" "corrida sin atestar: --only no atesta"
            elif [ "$(plan_accion "$c")" = correr-sin-atestar ]; then
                palabra "$c" "corrida sin atestar: $(plan_motivo "$c")"
            elif [ "$ATT_OK" -ne 1 ]; then
                palabra "$c" "corrida sin atestar: ${ATT_MOTIVO:-no se escribio la atestacion}"
            elif VIGENCIA="$(python3 scripts/gate-attestation.py verificar "$c" 2>&1)"; then
                palabra "$c" "atestada"
            else
                palabra "$c" "corrida sin atestar: ${VIGENCIA#no vigente: }"
            fi ;;
    esac
done

say "celdas"
for c in $CELDAS_LOCALES lints; do
    [ "$MODE" = only ] && [ "$c" != "$ONLY" ] && continue
    [ "$MODE" != only ] && [ "$c" = lints ] && continue
    printf '  %-16s %s\n' "$c" "$(palabra_de "$c")"
done
if grep -q 'corrida sin atestar: pin propio' "$PALABRAS_FILE"; then
    cat <<'EOF'

  Una celda con el toolchain distinto del pin corre igual, pero NO se atesta: una prueba que dice
  «verificado» sin decir con que, no prueba nada. Si el toolchain nuevo es el que corresponde,
  actualiza .github/toolchain-pins.json — eso cambia los digests y fuerza una corrida completa en CI.
  OJO con la clave `xcode`: desde REQ-047 S4 TAMBIEN fija el Xcode de los jobs de macOS del CI
  (scripts/ci-select-xcode.sh). Bumpearla a un Xcode que la imagen del runner no trae pone rojos
  ios, cpp-tests-macos y publish.
EOF
fi

ATESTADAS="$(for c in $CELDAS_LOCALES; do [ "$(palabra_de "$c")" = atestada ] && printf '%s ' "$c"; done)"

# D53: una celda roja sobre el contenido que prueba el digest viejo quita su `gates[celda]` (registrar lo dice en su
# salida). Sólo se lo nombra donde el documento quedo escrito (ver `que_paso_con_la_atestacion`).
GATES_QUITADOS=""
if [ -f "$WORK_DIR/registrar.err" ]; then
    GATES_QUITADOS="$(sed -n 's/^campos viejos: gates\[\([a-z-]*\)\] quitado.*/\1/p' "$WORK_DIR/registrar.err" | tr '\n' ',' | sed -e 's/,$//' -e 's/,/, /g')"
fi
quito_gates() {
    [ -n "$GATES_QUITADOS" ] || return 0
    if [ "$AMENDADO" -eq 1 ]; then
        printf ' Quito gates[%s] de los campos viejos: el CI ya no da esa celda por probada; el resto de los campos viejos queda intacto.' "$GATES_QUITADOS"
    else
        printf ' Quito gates[%s] de los campos viejos, pero el archivo quedo sin commitear: el CI sigue decidiendo con el de HEAD; el resto de los campos viejos queda intacto.' "$GATES_QUITADOS"
    fi
}

# Lo que paso con la atestacion en una corrida roja, dicho como fue: «se atesto igual» sólo si se atesto.
que_paso_con_la_atestacion() {
    if [ "$ONLY" = lints ]; then
        printf -- '--only no atesta, y los lints no tienen entrada.'
    elif [ "$MODE" = only ]; then
        if [ "$ATT_OK" -eq 1 ]; then printf -- '--only no atesta: borro la entrada vigente de %s, si la habia.%s' "$ONLY" "$(quito_gates)"
        else printf -- '--only no atesta%s.' "${ATT_MOTIVO:+; la entrada de $ONLY no se toco: $ATT_MOTIVO}"; fi
    elif [ "$ATT_OK" -ne 1 ]; then
        printf 'No se atesto nada: %s.' "${ATT_MOTIVO:-no se escribio la atestacion}"
    elif [ -n "$ATESTADAS" ]; then
        printf 'Se atesto: %s; lo rojo y lo no corrido, no.%s' "${ATESTADAS% }" "$(quito_gates)"
    else
        printf 'No se atesto ninguna celda.%s' "$(quito_gates)"
    fi
}

if [ "$RC" -ne 0 ]; then
    printf '\n\033[1mGATE ROJO\033[0m — fallo %s. %s%s\n' "${FALLOS:-?}" "$(que_paso_con_la_atestacion)" \
        "${NO_AUDITADAS:+ Sin auditar (suite verde, traza perdida): $NO_AUDITADAS.}" >&2
    exit 1
fi

# AC-074.2: ni rojo ni verde. Sale != 0 antes de cualquier «GATE VERDE» (con `--only`, con deriva o sin ella).
if [ -n "$NO_AUDITADAS" ]; then
    printf '\n\033[1mGATE SIN AUDITAR\033[0m — la suite de %s dio verde pero su traza de lecturas se perdio (no es un test rojo). %s\n' \
        "$NO_AUDITADAS" "$(que_paso_con_la_atestacion)" >&2
    exit 1
fi

if [ "$INCOMPLETA" -eq 1 ]; then
    printf '\n\033[1mGATE INCOMPLETO\033[0m — la corrida completa promete las cuatro celdas y una no se pudo correr aca (ver «no corrido»).\n' >&2
    exit 1
fi

if [ "$MODE" = only ]; then
    printf '\nOK (--only %s). NO atesta ni enmienda: sólo la corrida completa y --afectados atestan.\n' "$ONLY"
    exit 0
fi

if [ -n "$DRIFT" ]; then
    printf '\n\033[1mGATE VERDE, pero SIN atestacion\033[0m: %s.\n' "$DRIFT" >&2
    cat >&2 <<'EOF'

Los gates corrieron sobre el contenido que habia al arrancar, asi que atestar el
de ahora seria firmar algo que no se verifico. El CI va a correr lo que no quedo atestado.
Si el cambio es intencional, volve a correr el gate.
EOF
    exit 0
fi

if ! grep -q 'campos viejos: escritos' "$WORK_DIR/registrar.err" 2>/dev/null; then
    CI_DICE="Los campos viejos no se tocaron: el CI sigue decidiendo con ellos."
elif [ "$AMENDADO" -eq 1 ]; then
    CI_DICE="El CI va a saltear ios, build y cpp-tests-macos en el PR."
else
    CI_DICE="Los campos viejos quedaron escritos SIN commitear: el CI sigue decidiendo con los de HEAD."
fi
printf '\n\033[1mGATE VERDE\033[0m en %s. Atestadas: %s. %s\n' "$(fmt_elapsed "$TOTAL")" "${ATESTADAS:-ninguna}" "$CI_DICE"
