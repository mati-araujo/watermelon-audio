#!/usr/bin/env python3
# ============================================================================
# ¿Qué celdas del gate afecta un conjunto de rutas? (REQ-074, AC-074.1 y AC-074.15)
#
#   python3 scripts/affected-gates.py --base origin/master [--head HEAD]   # rango (el del CI)
#   python3 scripts/affected-gates.py --arbol --base origin/master         # árbol de trabajo
#   python3 scripts/affected-gates.py --rutas a/b.kt docs/x.md             # rutas dadas
#   ...  --nativa            # el veredicto de touches-native.sh: ¿alguna ruta es nativa?
#   ...  --formato json      # salida de máquina (default: humano)
#
# ESTE ARCHIVO ES LA ÚNICA TABLA ruta -> celdas DEL REPO: la tabla de reglas, la
# columna «nativa», la lista cerrada de lints y la lista de lecturas en tiempo de
# corrida viven sólo acá. Quien necesite una ruta la consulta; no la repite. Un solo
# archivo y sólo stdlib: la guarda de AC-074.1 («el diff toca el filtro -> todo
# true») cubre así todo lo que el filtro importa.
#
# Códigos de salida (D24):
#   0  decidido (también con el rango vacío: celdas [lints], rutas [])
#   3  indeterminado: base inexistente, sin merge-base, git que falla, salida
#      ilegible... Imprime igual `estado: indeterminado` y las 8 celdas. Quien
#      consume lo trata como «todas», nunca como «ninguna».
#   2  uso (argparse)
# Con --nativa: 0 toca código nativo, 1 no toca, 3 indeterminado, 2 uso.
# ============================================================================
import argparse
import json
import re
import subprocess
import sys
import traceback

# Orden fijo de las celdas: toda salida las lleva en este orden y sin repetir.
CELDAS = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
          "build", "windows-cross", "cpp-tests-macos", "ios")
RC_INDETERMINADO = 3

# Lo que se hace con una ruta que ninguna regla nombra: todas, nunca ninguna.
DEFAULT = CELDAS
DEFAULT_REGLA = "sin regla"

# Lista cerrada de lints (D23): sus ids son nombres bajo scripts/, por ruta
# exacta. Entra un script sólo si nadie fuera de `lints` lo llama ni lo importa;
# cpp_callgraph.py y jni_bridge_source.py quedan afuera aunque sólo los importen lints.
LISTA_CERRADA = (
    "check-ituner-implementations.py", "check-tsf-load-alloc.py", "check-mechanism-callers.py",
    "check-doc-counts.py", "check-dep-pins.py", "check-rt-safety.py", "check-cpp-portability.sh",
    "check-doc-links.py", "check-jni-preinit.py", "check-jni-results.py",
    "check-jni-signatures.py", "check-jni-usb-access.py", "check-literal-rate.py",
    "check-test-waits.py",
    # sus datos propios
    "mechanism-callers-baseline.txt", "rt-safety-baseline.txt", "rt-coverage-baseline.txt",
    "cpp-portability-baseline.txt", "literal-rate-baseline.txt", "jni-preinit-config.txt",
)

_CPP_LINUX_Y_MACOS = ("cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "cpp-tests-macos")

# La tabla, por precedencia: gana la PRIMERA regla que matchea (contrato del
# afinador -> prosa -> CMake y .kts -> la más específica -> todas). Cada regla:
# (nombre, globs, celdas, nativa). Glob: `*` no cruza `/`; `**/` es cero o más
# directorios; `**` al final es todo lo que sigue.
REGLAS = (
    ("contrato del afinador", ("docs/tuner/accuracy_contract.md",),
     ("lints", *_CPP_LINUX_Y_MACOS, "windows-cross"), True),
    ("prosa", ("**/*.md", "docs/**", "LICENSE", ".gitignore"), ("lints",), False),
    ("CMake", ("**/CMakeLists.txt", "**/*.cmake"), CELDAS, True),
    (".kts", ("**/*.kts",), CELDAS, False),
    # la atestación sólo mueve `lints`; tiene que ir antes de .github/**
    ("atestación", (".github/local-gate.json",), ("lints",), False),
    (".github/**", (".github/**",), CELDAS, False),
    ("gradle", ("gradle/**", "gradle*"), CELDAS, False),
    ("build-logic", ("build-logic/**",), CELDAS, False),
    ("NOTICE", ("NOTICE",), CELDAS, False),
    # tests/** de C++: el arnés JNI usa tests/hostjni, el backend falso de core/tests
    # y looper/tests/testdata, así que `build` queda; `ios` no los compila (D19)
    ("cpp tests", ("audio/src/main/cpp/**/tests/**",),
     tuple(c for c in CELDAS if c != "ios"), True),
    ("cpp", ("audio/src/main/cpp/**",), CELDAS, True),
    ("entradas de la suite", ("scripts/run-cpp-tests.sh", "scripts/gen-fuzz-seeds.py"), CELDAS, True),
    ("lint de la lista cerrada", tuple("scripts/" + n for n in LISTA_CERRADA), ("lints",), False),
    ("scripts", ("scripts/**",), CELDAS, False),
    ("commonMain", ("audio/src/commonMain/**",), ("lints", "build", "ios"), False),
    ("commonTest", ("audio/src/commonTest/**",), ("lints", "build", "ios"), False),
    ("jvmSharedMain", ("audio/src/jvmSharedMain/**",),
     ("lints", "build", "windows-cross", "ios"), False),
    ("androidMain", ("audio/src/androidMain/**",), ("lints", "build"), False),
    ("androidUnitTest", ("audio/src/androidUnitTest/**",), ("lints", "build"), False),
    ("desktopMain", ("audio/src/desktopMain/**",), ("lints", "build"), False),
    ("iosMain", ("audio/src/iosMain/**",), ("lints", "build", "ios"), False),
    ("iosTest", ("audio/src/iosTest/**",), ("lints", "ios"), False),
    ("nativeInterop", ("audio/src/nativeInterop/**",), ("lints", "ios"), False),
    ("harness", ("harness/**",), ("lints", "build", "ios"), False),
)

REGLA_RELEASE = "gradle.properties con version= cambiado (release)"

# Lo que los tests y los lints LEEN al correr (inputs que ninja y Gradle no ven):
# la auditoría de AC-074.2 contrasta esta lista con los accesos trazados.
# (glob, celdas que lo leen, quién lo lee). Vacía de adrede de todo lo que la
# auditoría de S1 todavía no confirmó.
LECTURAS_EN_CORRIDA = (
    ("docs/tuner/accuracy_contract.md", _CPP_LINUX_Y_MACOS, "los tests de analysis"),
    ("scripts/smoke-device-fixtures/**", ("build", "ios"), "build-harness.sh (smoke-device.sh)"),
    ("scripts/smoke-device-fixtures/*/harness-smoke.txt", _CPP_LINUX_Y_MACOS,
     "analysis/tests/test_noise_control.cpp"),
    ("audio/src/main/cpp/*/tests/**", _CPP_LINUX_Y_MACOS, "testdata y golden de los tests de C++"),
    ("audio/src/iosMain/**/IosAudioBridge.kt", ("build",), "un test JVM (audio/build.gradle.kts)"),
    ("audio/src/jvmSharedMain/**/AudioNativeBridge.kt", ("windows-cross",),
     "el chequeo de símbolos de la DLL"),
)

DIFF = ("diff", "--no-renames", "--name-only", "-z")


# ---------------------------------------------------------------------------
# Núcleo puro: sin I/O.
# ---------------------------------------------------------------------------
def _glob_a_regex(glob):
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


_COMPILADAS = tuple((nombre, tuple(_glob_a_regex(g) for g in globs), celdas, nativa)
                    for nombre, globs, celdas, nativa in REGLAS)


def regla_de(ruta):
    """(regla, celdas, nativa) de la primera regla que matchea; el default si ninguna."""
    for nombre, regexes, celdas, nativa in _COMPILADAS:
        if any(r.fullmatch(ruta) for r in regexes):
            return nombre, celdas, nativa
    return DEFAULT_REGLA, DEFAULT, False


def en_orden(celdas):
    return [c for c in CELDAS if c in set(celdas)]


def version_cambiada(viejo, nuevo):
    """¿Cambió la línea `version=` entre dos textos de gradle.properties?"""
    def version(texto):
        for linea in texto.splitlines():
            if linea.startswith("version="):
                return linea.rstrip()
        return None
    return version(viejo) != version(nuevo)


def clasificar(rutas, version_cambiada=False, modo=None, merge_base=None):
    """Celdas de un conjunto de rutas: la unión de las de cada una (vacío: sólo lints)."""
    entradas, union = [], set()
    for ruta in sorted(set(rutas)):
        nombre, celdas, nativa = regla_de(ruta)
        if version_cambiada and ruta == "gradle.properties":
            nombre = REGLA_RELEASE
        union.update(celdas)
        entradas.append({"ruta": ruta, "celdas": en_orden(celdas), "regla": nombre, "nativa": nativa})
    if version_cambiada:
        union.update(CELDAS)
    elif not entradas:
        union.add("lints")
    return {"estado": "decidido", "motivo": None, "modo": modo, "merge_base": merge_base,
            "release": bool(version_cambiada), "celdas": en_orden(union), "rutas": entradas}


def indeterminado(motivo, modo=None):
    """Lo que no se pudo decidir: las ocho celdas, nunca «ninguna»."""
    return {"estado": "indeterminado", "motivo": motivo, "modo": modo, "merge_base": None,
            "release": False, "celdas": list(CELDAS), "rutas": []}


def toca_nativo(resultado):
    return any(e["nativa"] for e in resultado["rutas"])


# ---------------------------------------------------------------------------
# Git: los bordes. Todo fallo se vuelve `Indeterminado`.
# ---------------------------------------------------------------------------
class Indeterminado(Exception):
    pass


def _git(cwd, *args):
    cmd = "git " + " ".join(args)
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True)
    except OSError as e:
        raise Indeterminado("no se pudo ejecutar `%s`: %s" % (cmd, e))
    if p.returncode != 0:
        detalle = p.stderr.decode("utf-8", "replace").strip()
        raise Indeterminado("`%s` salió con %d%s" % (cmd, p.returncode, ": " + detalle if detalle else ""))
    try:
        return p.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise Indeterminado("la salida de `%s` no es UTF-8" % cmd)


def _nul(texto):
    return [r for r in texto.split("\0") if r]


def _toplevel(cwd):
    return _git(cwd, "rev-parse", "--show-toplevel").rstrip("\n")


def _commit(cwd, ref):
    return _git(cwd, "rev-parse", "--verify", "--quiet", ref + "^{commit}").strip()


def _merge_base(cwd, base, head):
    return _git(cwd, "merge-base", base, head).strip()


def _gradle_properties(cwd, rev):
    """El texto de gradle.properties en `rev`, o "" si ahí no existe."""
    if not _git(cwd, "ls-tree", "-z", rev, "--", "gradle.properties"):
        return ""
    return _git(cwd, "show", rev + ":gradle.properties")


def _leer_arbol(top):
    try:
        with open(top + "/gradle.properties", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as e:
        raise Indeterminado("no se pudo leer gradle.properties: %s" % e)


def calcular_rango(base, head, cwd="."):
    base_sha, head_sha = _commit(cwd, base), _commit(cwd, head)
    mb = _merge_base(cwd, base_sha, head_sha)
    rutas = _nul(_git(cwd, *DIFF, mb, head_sha))
    cambio = "gradle.properties" in rutas and version_cambiada(
        _gradle_properties(cwd, mb), _gradle_properties(cwd, head_sha))
    return clasificar(rutas, cambio, "rango", mb[:12])


def calcular_arbol(base, cwd="."):
    top = _toplevel(cwd)
    base_sha, head_sha = _commit(top, base), _commit(top, "HEAD")
    mb = _merge_base(top, base_sha, head_sha)
    rutas = _nul(_git(top, *DIFF, mb))
    nuevos = _nul(_git(top, "ls-files", "--others", "--exclude-standard", "-z"))
    rutas = sorted(set(rutas + nuevos))
    cambio = "gradle.properties" in rutas and version_cambiada(
        _gradle_properties(top, mb), _leer_arbol(top))
    return clasificar(rutas, cambio, "arbol", mb[:12])


# ---------------------------------------------------------------------------
# Salida.
# ---------------------------------------------------------------------------
def humano(r):
    lineas = ["estado: " + r["estado"]]
    if r["motivo"]:
        lineas.append("motivo: " + r["motivo"])
    lineas += ["modo: %s" % r["modo"],
               "merge-base: %s" % (r["merge_base"] or "-"),
               "release: %s" % ("sí" if r["release"] else "no"),
               "celdas: " + " ".join(r["celdas"]),
               "rutas (%d):" % len(r["rutas"])]
    for e in r["rutas"]:
        lineas.append("  %s -> %s [%s%s]" % (e["ruta"], " ".join(e["celdas"]), e["regla"],
                                             ", nativa" if e["nativa"] else ""))
    return "\n".join(lineas) + "\n"


def humano_nativa(r, base):
    """El formato de touches-native.sh (MINI-056), que su consumidor conserva."""
    lineas = ["paths mirados (%d) contra el merge-base %s con %s:" % (len(r["rutas"]), r["merge_base"], base)]
    lineas += ["  " + e["ruta"] for e in r["rutas"]]
    nativas = [e["ruta"] for e in r["rutas"] if e["nativa"]]
    if nativas:
        lineas.append("toca código nativo (%d):" % len(nativas))
        lineas += ["  " + p for p in nativas]
    else:
        lineas.append("no toca código nativo")
    return "\n".join(lineas) + "\n"


def _parser():
    p = argparse.ArgumentParser(
        prog="affected-gates.py",
        description="Calcula qué celdas del gate (%s) afecta un conjunto de rutas. "
                    "Tres modos: rango (--base [--head]), árbol de trabajo (--arbol --base) "
                    "y rutas dadas (--rutas)." % ", ".join(CELDAS),
        epilog="rc 0 decidido, 3 indeterminado (las 8 celdas), 2 uso. Con --nativa: 0 toca "
               "código nativo, 1 no, 3 indeterminado. Quien consume trata rc != 0, salida vacía "
               "o JSON inválido como «todas».")
    p.add_argument("--base", help="ref base; el diff sale de su merge-base con la cabeza (nunca dos puntos)")
    p.add_argument("--head", help="ref de la cabeza en modo rango (default: HEAD)")
    p.add_argument("--arbol", action="store_true",
                   help="modo árbol de trabajo: merge-base contra árbol + índice + sin commitear + "
                        "untracked no ignorados, con rutas desde el toplevel (requiere --base)")
    p.add_argument("--rutas", nargs="+", metavar="RUTA", help="clasifica estas rutas, sin git")
    p.add_argument("--version-cambiada", action="store_true",
                   help="con --rutas: el `version=` de gradle.properties cambió (release)")
    p.add_argument("--nativa", action="store_true",
                   help="el veredicto de touches-native.sh: rc 0 si alguna ruta lleva la marca nativa")
    p.add_argument("--formato", choices=("humano", "json"), default="humano")
    return p


def _validar(p, a):
    for ref in (a.base, a.head):
        if ref is not None and ref.startswith("-"):
            p.error("una ref no puede empezar con «-»: %s" % ref)
    if a.rutas:
        if a.base or a.head or a.arbol:
            p.error("--rutas no se combina con --base, --head ni --arbol")
    else:
        if a.version_cambiada:
            p.error("--version-cambiada es sólo de --rutas")
        if not a.base:
            p.error("falta --base (o --rutas)")
        if a.arbol and a.head:
            p.error("--arbol mira HEAD: no admite --head")


def main(argv=None):
    p = _parser()
    a = p.parse_args(argv)
    _validar(p, a)
    modo = "rutas" if a.rutas else "arbol" if a.arbol else "rango"
    try:
        if a.rutas:
            r = clasificar(a.rutas, a.version_cambiada, "rutas")
        elif a.arbol:
            r = calcular_arbol(a.base)
        else:
            r = calcular_rango(a.base, a.head or "HEAD")
    except Indeterminado as e:
        print("affected-gates: indeterminado: %s" % e, file=sys.stderr)
        r = indeterminado(str(e), modo)
    except Exception as e:  # un fallo propio también es «todas», pero a la vista
        traceback.print_exc()
        r = indeterminado("error interno: %s" % e, modo)
    if a.formato == "json":
        sys.stdout.write(json.dumps(r, ensure_ascii=False, indent=2) + "\n")
    elif a.nativa and r["estado"] == "decidido" and modo != "rutas":
        sys.stdout.write(humano_nativa(r, a.base))
    else:
        sys.stdout.write(humano(r))
    if r["estado"] == "indeterminado":
        return RC_INDETERMINADO
    if a.nativa:
        return 0 if toca_nativo(r) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
