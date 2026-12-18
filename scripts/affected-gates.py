#!/usr/bin/env python3
# ============================================================================
# ¿Qué celdas del gate afecta un conjunto de rutas? (REQ-074, AC-074.1 y AC-074.15)
#
#   python3 scripts/affected-gates.py --base origin/master [--head HEAD]   # rango (el del CI)
#   python3 scripts/affected-gates.py --arbol --base origin/master         # árbol de trabajo
#   python3 scripts/affected-gates.py --rutas a/b.kt docs/x.md             # rutas dadas
#   ...  --nativa            # el veredicto de touches-native.sh: ¿alguna ruta es nativa?
#   ...  --formato json      # salida de máquina (default: humano)
#   python3 scripts/affected-gates.py --auditar CELDA|todas [--traza ARCHIVO | --sin-traza] [--sin-gradle]
#   python3 scripts/affected-gates.py --trazar --salida ARCHIVO -- bash scripts/run-cpp-tests.sh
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
# Con --auditar (AC-074.2): 0 verde, 1 rojo (con la lista), 2 uso.
# Con --trazar (AC-074.2): 0 traza escrita; si el comando falló, su rc (nunca 0 ni 4: un 4 del comando sale 1);
#   4 el comando salió 0 y `log stream` avisó de mensajes perdidos: la suite anduvo y la traza quedó incompleta,
#   no se escribe (ni «rojo» ni «verde»: sin auditar); 1 cualquier otra falla de la traza (sin centinela,
#   stream muerto, árbol cambiado, traza vacía); 2 uso.
# En todos los modos, una salida que no se pudo escribir (stdout cerrado, una codificación que no
# tiene la ruta) es 3: nunca 0 ni 1, que dirían «no toca» o «verde» sin haber dicho nada.
# ============================================================================
import argparse
import fnmatch
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback

# Orden fijo de las celdas: toda salida las lleva en este orden y sin repetir.
CELDAS = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
          "build", "windows-cross", "cpp-tests-macos", "ios")
RC_INDETERMINADO = 3
# `--trazar`: el comando salió 0 y la traza se perdió (no es 0, 1, 2 ni 3; ver el encabezado).
RC_TRAZA_PERDIDA = 4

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
    "cpp-portability-baseline.txt", "literal-rate-baseline.txt",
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
# (glob, celdas que lo leen, quién lo lee). Cada entrada sale de la traza real de
# `run-cpp-tests.sh` (cpp-tests-macos) o de la lectura de código (las demás celdas).
LECTURAS_EN_CORRIDA = (
    ("audio/src/main/cpp/**/CMakeLists.txt", _CPP_LINUX_Y_MACOS,
     "cmake al configurar y check-windows-not-run.py (ninja -t inputs all no lista lo que sólo regenera build.ninja)"),
    ("audio/src/main/cpp/**/*.cmake", _CPP_LINUX_Y_MACOS, "cmake al configurar (thirdparty/*.cmake)"),
    ("audio/src/main/cpp/tests/**", _CPP_LINUX_Y_MACOS,
     "check-windows-not-run.py recorre todo tests/ (fuzz, hostjni, windows-not-run.txt) antes de compilar"),
    ("scripts/check-windows-not-run.py", _CPP_LINUX_Y_MACOS, "run-cpp-tests.sh lo corre antes de compilar"),
    ("scripts/run-cpp-tests.sh", ("cpp-tests-macos",),
     "bash lo lee al correrlo (el kernel lo registra según la carga; la regla «entradas de la suite» ya lo da)"),
    ("docs/tuner/accuracy_contract.md", _CPP_LINUX_Y_MACOS, "los tests de analysis"),
    ("scripts/jni-preinit-config.txt", ("build",),
     "PreInitConfigJniTest.kt (androidUnitTest) lo lee al correr; no es dato sólo de lints (D29)"),
    ("scripts/smoke-device-fixtures/**", ("build", "ios"), "build-harness.sh (smoke-device.sh)"),
    ("scripts/smoke-device-fixtures/*/harness-smoke.txt", _CPP_LINUX_Y_MACOS,
     "analysis/tests/test_noise_control.cpp"),
    # Angosta a propósito: `*/tests/**` también tomaba usb/tests/README.md (prosa: sólo lints).
    ("audio/src/main/cpp/*/tests/testdata/**", _CPP_LINUX_Y_MACOS, "testdata de los tests de C++"),
    ("audio/src/main/cpp/*/tests/golden/**", _CPP_LINUX_Y_MACOS, "golden de los tests de C++"),
    ("audio/src/main/cpp/*/tests/baseline/**", _CPP_LINUX_Y_MACOS, "baselines de los tests de C++"),
    ("audio/src/main/cpp/*/tests/**/*.cpp", _CPP_LINUX_Y_MACOS,
     "check-windows-not-run.py lee las fuentes de test que macOS no compila (test_wav_dump_windows, tools/*_32)"),
    ("audio/src/main/cpp/*/tests/*.tsv", _CPP_LINUX_Y_MACOS, "corpus de analysis/tests"),
    ("audio/src/main/cpp/*/tests/*.txt", _CPP_LINUX_Y_MACOS, "manifiestos y baselines de los tests de C++"),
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


_ESCAPES_PROPS = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}


def _desescapar(texto):
    out, i = [], 0
    while i < len(texto):
        c = texto[i]
        if c != "\\" or i + 1 >= len(texto):
            out.append(c)
            i += 1
        elif texto[i + 1] == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", texto[i + 2:i + 6]):
            out.append(chr(int(texto[i + 2:i + 6], 16)))
            i += 6
        else:
            out.append(_ESCAPES_PROPS.get(texto[i + 1], texto[i + 1]))
            i += 2
    return "".join(out)


def _propiedades(texto):
    """Como java.util.Properties: [(clave, valor)] en orden. Comentarios `#`/`!`, continuación con
    barra final impar, clave hasta el primer `=`, `:` o blanco sin escapar, un separador opcional."""
    blancos, logicas, i = " \t\f", [], 0
    lineas = re.split(r"\r\n|\r|\n", texto)  # splitlines() corta también en \x1c, \x85, \u2028...: Properties no
    while i < len(lineas):
        linea = lineas[i].lstrip(blancos)
        i += 1
        if not linea or linea[0] in "#!":
            continue
        while (len(linea) - len(linea.rstrip("\\"))) % 2 == 1 and i < len(lineas):
            linea = linea[:-1] + lineas[i].lstrip(blancos)
            i += 1
        if (len(linea) - len(linea.rstrip("\\"))) % 2 == 1:
            linea = linea[:-1]
        j = 0
        while j < len(linea) and linea[j] not in blancos + "=:":
            j += 2 if linea[j] == "\\" else 1
        resto = linea[j:].lstrip(blancos)
        if resto[:1] in ("=", ":"):
            resto = resto[1:].lstrip(blancos)
        logicas.append((_desescapar(linea[:j]), _desescapar(resto)))
    return logicas


def _version_de(texto):
    """(valor de la última `version`, ¿hay más de una?)."""
    valores = [v for k, v in _propiedades(texto) if k == "version"]
    return (valores[-1] if valores else None), len(valores) > 1


def version_cambiada(viejo, nuevo):
    """¿Cambió `version` entre dos textos de gradle.properties? Una clave duplicada en cualquier lado
    es «sí» (fail-closed): cuál gana depende de quien lea."""
    (v1, dup1), (v2, dup2) = _version_de(viejo), _version_de(nuevo)
    return dup1 or dup2 or v1 != v2


def es_gradle_properties(ruta):
    return ruta == "gradle.properties" or ruta.endswith("/gradle.properties")


def clasificar(rutas, version_cambiada=False, modo=None, merge_base=None):
    """Celdas de un conjunto de rutas: la unión de las de cada una (vacío: sólo lints)."""
    entradas, union = [], set()
    for ruta in sorted(set(rutas)):
        nombre, celdas, nativa = regla_de(ruta)
        if version_cambiada and es_gradle_properties(ruta):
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


def _git(cwd, *args, env=None):
    cmd = "git " + " ".join(args)
    try:
        p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, env=env)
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


def _gradle_properties(cwd, rev, ruta="gradle.properties"):
    """El texto de `ruta` en `rev`, o "" si ahí no existe."""
    if not _git(cwd, "ls-tree", "-z", rev, "--", ruta):
        return ""
    return _git(cwd, "show", rev + ":" + ruta)


def _gradle_properties_indice(cwd, ruta):
    if not _git(cwd, "ls-files", "-z", "--stage", "--", ruta):
        return ""
    return _git(cwd, "show", ":0:" + ruta)


def _leer_arbol(top, ruta="gradle.properties"):
    try:
        with open(os.path.join(top, ruta), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as e:
        raise Indeterminado("no se pudo leer %s: %s" % (ruta, e))


def huella_arbol(raiz):
    """El tree-id de todo lo que el árbol de trabajo tiene (contenido y modo de lo trackeado y de los
    untracked no ignorados), con un índice temporal que parte de HEAD (como `tree_stamp` de
    run-cpp-tests.sh): `add -A` lee el disco, no el índice real (que podría traer skip-worktree o
    contenido viejo), y un trackeado que matchea .gitignore (`add -f`) no queda fuera."""
    tmp = tempfile.mkdtemp(prefix="wma-huella-")
    try:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        if subprocess.run(["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=raiz, env=env,
                          capture_output=True).returncode == 0:
            _git(raiz, "read-tree", "HEAD", env=env)
        _git(raiz, "add", "-A", env=env)
        return _git(raiz, "write-tree", env=env).strip()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def calcular_rango(base, head, cwd="."):
    cwd = _toplevel(cwd)  # `git ls-tree` es relativo al cwd: desde un subdirectorio no vería gradle.properties
    base_sha, head_sha = _commit(cwd, base), _commit(cwd, head)
    mb = _merge_base(cwd, base_sha, head_sha)
    rutas = _nul(_git(cwd, *DIFF, mb, head_sha))
    cambio = any(version_cambiada(_gradle_properties(cwd, mb, r), _gradle_properties(cwd, head_sha, r))
                 for r in rutas if es_gradle_properties(r))
    return clasificar(rutas, cambio, "rango", mb[:12])


def _ocultos_al_indice(top):
    """Rutas marcadas `skip-worktree` (`S`) o `assume-unchanged` (minúscula) en `git ls-files -v`."""
    return [e[2:] for e in _nul(_git(top, "ls-files", "-v", "-z")) if e[:1] == "S" or e[:1].islower()]


def calcular_arbol(base, cwd="."):
    top = _toplevel(cwd)
    ocultos = _ocultos_al_indice(top)
    if ocultos:
        raise Indeterminado("%d archivos con skip-worktree o assume-unchanged (git diff no ve sus cambios), "
                            "p. ej. %s" % (len(ocultos), esc(ocultos[0])))
    base_sha, head_sha = _commit(top, base), _commit(top, "HEAD")
    mb = _merge_base(top, base_sha, head_sha)
    # La unión del árbol, el índice y los untracked: superconjunto de lo que compila el gate (el árbol).
    rutas = _nul(_git(top, *DIFF, mb))
    indice = _nul(_git(top, *DIFF, "--cached", mb))
    nuevos = _nul(_git(top, "ls-files", "--others", "--exclude-standard", "-z"))
    rutas = sorted(set(rutas + indice + nuevos))
    cambio = any(version_cambiada(_gradle_properties(top, mb, r), _leer_arbol(top, r))
                 or version_cambiada(_gradle_properties(top, mb, r), _gradle_properties_indice(top, r))
                 for r in rutas if es_gradle_properties(r))
    return clasificar(rutas, cambio, "arbol", mb[:12])


# ---------------------------------------------------------------------------
# Auditoría de la tabla contra los inputs reales (AC-074.2).
#
# Para cada celda con build propio, junta los inputs que sus herramientas dicen
# que usa (`ninja -t deps`, `ninja -t inputs all`, los inputs que Gradle mismo
# resuelve, la traza de lecturas de la suite), los cruza con `git ls-files` y
# exige que la tabla incluya la celda en cada uno. Falla CERRADO: lo que no se
# pudo mirar es rojo, nunca verde.
# ---------------------------------------------------------------------------
RC_ROJO = 1
RC_USO = 2
CELDAS_AUDITADAS = ("build", "ios", "cpp-tests-macos", "windows-cross")
TRAZA_VERSION = "# wma-traza 1"
ENTRADA_DE_LA_SUITE = ("bash", "scripts/run-cpp-tests.sh")
RX_TESTS = re.compile(r"tests passed(?:, \d+ tests failed)? out of (\d+)")

# celda -> carpetas de build esperadas y mínimos. `carpetas`: (nombre, glob de la
# carpeta desde la raíz, mínimo de carpetas, mínimo de rutas trackeadas por carpeta:
# deps + inputs). `minimos`: por herramienta, sobre la celda entera. Cada mínimo va
# bien por debajo de lo medido (2026-12-08, S0 y S1 1.8: el medido está al lado):
# un build dir UP-TO-DATE o recién borrado da un inventario chico, no uno vacío.
AUDITORIA = {
    "build": {
        # medido: Android 8 carpetas de 314 rutas; arnés JNI 279; deps 319, inputs 103, gradle 812
        "carpetas": (("Android", "audio/.cxx/*/*/*", 4, 200),
                     ("arnés JNI de host", "audio/build/hostjni", 1, 170)),
        "minimos": {"ninja-deps": 200, "ninja-inputs": 60, "gradle": 500},
        "gradle": "buildHostJniLib",
        "traza": False,
    },
    "ios": {
        # medido: 2 carpetas de 249 rutas; deps 249, inputs 78, gradle 470
        "carpetas": (("slices de iOS", "audio/src/main/cpp/ios/build/iphone*", 2, 150),),
        "minimos": {"ninja-deps": 150, "ninja-inputs": 45, "gradle": 300},
        "gradle": "buildIosNativeLib",
        "traza": False,
    },
    "cpp-tests-macos": {
        # medido: 1 carpeta de 569 rutas; deps 534, inputs 319, traza 295 en caliente, 630 en frío; el mínimo caza un sandbox que no hereda, ≈ 0
        # traza-tests (lecturas de los ejecutables que ctest registra en el build dir):
        # medido 65 de 334 en caliente con `log stream` (2026-12-10; el resto lo leen python, cmake, ctest, ninja y git)
        "carpetas": (("suite de host", "audio/src/main/cpp/tests/build", 1, 300),),
        "minimos": {"ninja-deps": 300, "ninja-inputs": 190, "traza": 200, "traza-tests": 30},
        # medido: ctest corrió 2481 tests (2026-12-08); un comando que filtra o compila sin correr queda debajo
        "tests": 2000,
        "gradle": None,
        "traza": True,
    },
    "windows-cross": {
        # medido: 4 carpetas (desktop 248, dll 248, tests 536, tests-posix 555); deps 533, inputs 326
        # {prefijo}: el del toolchain que corrió en ESTA máquina (`_resolver_patron`); otro dejado en el mismo árbol no cuenta
        "carpetas": (("MinGW (objetos y DLL)", "build/windows-cross/{prefijo}/*", 4, 150),),
        "minimos": {"ninja-deps": 320, "ninja-inputs": 190},
        "gradle": None,
        "traza": False,
    },
}

_IFDEF = "headers bajo un #ifdef de otra plataforma (ninja -t deps sólo conoce lo que esta configuración compiló)"
NO_CUBRE = {
    "build": ("lo que lee el daemon de Gradle y los tests JVM al correr (el sandbox no hereda: otro proceso)", _IFDEF),
    "ios": ("lo que lee el simulador al correr los tests (CoreSimulator lanza el proceso: el sandbox no hereda)", _IFDEF),
    "cpp-tests-macos": ("los tests salteados (sus lecturas no se observan)",
                        "lecturas de procesos que el sandbox no hereda",
                        "lecturas que `log stream` puede perder sin avisar (medido: 392 a 400 de 400 en procesos cortos)",
                        "la lectura que bash hace de su propio script y de los .sh que ejecuta (el kernel no la registra)",
                        "lecturas fuera de la raíz del repo (p. ej. el .sf3 de NoisyPad)"),
    "windows-cross": ("lecturas en corrida: la celda sólo compila, no ejecuta", _IFDEF),
}

# El log del kernel trunca el nombre del proceso a MAXCOMLEN (16): un nombre de esa longitud es un prefijo.
MAXCOMLEN = 16


def _ejecutable_del_comando(comando):
    """El ejecutable de test de un `command` de ctest: `command[0]` si es directo, o el `TEST_EXECUTABLE=` del
    `cmake -D ... -P` que `gtest_discover_tests` (PRE_TEST) registra. Otra forma no es un ejecutable: None."""
    for a in comando:
        if isinstance(a, str) and a.startswith("TEST_EXECUTABLE="):
            return a[len("TEST_EXECUTABLE="):]
    return comando[0]


def ejecutables_de_test(carpetas, raiz):
    """({nombres}, rojos): los ejecutables que ctest registra dentro de los build dirs de la celda
    (`ctest --show-only=json-v1`: la lista no se desactualiza sola al sumar un target de test)."""
    nombres, rojos = set(), []
    for d in carpetas:
        rel = os.path.relpath(d, raiz)
        rc, out, err = _ejecutar(["ctest", "--test-dir", d, "--show-only=json-v1"], raiz, timeout=300)
        try:
            if rc != 0:
                raise ValueError("salió con %s: %s" % (rc, err.strip()[:200]))
            comandos = [_ejecutable_del_comando(t["command"]) for t in json.loads(out)["tests"] if t.get("command")]
        except (ValueError, KeyError, TypeError, IndexError) as e:
            rojos.append(_rojo("herramienta falló", "ctest --show-only=json-v1 no dio los tests: %s" % e,
                               carpeta=rel, fuente="traza-tests"))
            continue
        base = os.path.realpath(d) + os.sep
        propios = {os.path.basename(c) for c in comandos
                   if isinstance(c, str) and os.path.realpath(c).startswith(base)}
        if not propios:
            rojos.append(_rojo("inventario vacío", "ctest no registra ningún ejecutable de test dentro de %s" % rel,
                               carpeta=rel, fuente="traza-tests"))
        nombres |= propios
    return nombres, rojos


def _es_de_test(proceso, ejecutables):
    return proceso in ejecutables or (len(proceso) >= MAXCOMLEN and any(e.startswith(proceso) for e in ejecutables))


# Lecturas de la traza que no son del test sino de quien sella el árbol.
EXCLUIDAS_DE_LA_TRAZA = (
    ("tree_stamp (`git add -A` de run-cpp-tests.sh lee todo el árbol)", ("git",)),
)

# El init script que le pide a Gradle MISMO los inputs de una tarea (no se parsea el .kts).
INIT_GRADLE = """\
gradle.projectsEvaluated {
    if (gradle.parent != null) { return }  // el init script también corre en build-logic, que es un build incluido
    def nombre = System.getenv("WMA_AUDITAR_TAREA")
    def tarea = null
    gradle.rootProject.allprojects.each { p -> if (tarea == null) { tarea = p.tasks.findByName(nombre) } }
    if (tarea == null) { throw new GradleException("WMA: no existe la tarea " + nombre) }
    tarea.inputs.files.files.each { f -> println("WMA-INPUT " + f.absolutePath) }
}
"""


def _ejecutar(cmd, cwd, env=None, timeout=1800):
    """(rc, stdout, stderr); un binario que no está o un timeout es rc None."""
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                           errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "", "no se pudo ejecutar `%s`: %s" % (" ".join(cmd), e)
    return p.returncode, p.stdout, p.stderr


def a_ruta_del_repo(raiz, base, ruta):
    """La ruta relativa a la raíz, o None si queda fuera. `raiz` es un realpath."""
    a = os.path.realpath(os.path.join(base, ruta))
    if not a.startswith(raiz + os.sep):
        return None
    return os.path.relpath(a, raiz)


def parsear_deps(texto):
    """`ninja -t deps`: la cabecera `obj: #deps N ...` no está indentada; cada dep sí."""
    return [l.strip() for l in texto.splitlines() if l[:1].isspace() and l.strip()]


def parsear_inputs(texto):
    return [l.strip() for l in texto.splitlines() if l.strip()]


def parsear_gradle(texto):
    return [l[len("WMA-INPUT "):].strip() for l in texto.splitlines() if l.startswith("WMA-INPUT ")]


def _rojo(tipo, detalle, **extra):
    return dict(extra, tipo=tipo, detalle=detalle)


RX_DEFAULT_PREFIX = re.compile(r'^DEFAULT_PREFIX\s*=\s*"([^"]*)"\s*$', re.M)
RX_PREFIJO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")


def prefijo_windows_cross(raiz):
    """(carpeta, motivo): la carpeta de build/windows-cross del toolchain que corrió acá, derivada como lo hace
    scripts/windows-cross/check.py (WMA_CROSS_PREFIX, o su DEFAULT_PREFIX; sin el guion final). Una sola fuente:
    el default se lee de check.py y no se repite. Si no se puede determinar, (None, motivo): es rojo."""
    if os.environ.get("WMA_CROSS_BUILD_DIR"):
        return None, "WMA_CROSS_BUILD_DIR cambia el build dir y esta auditoría no sabe cuál es el propio"
    prefijo = os.environ.get("WMA_CROSS_PREFIX")
    if not prefijo:
        try:
            with open(os.path.join(raiz, "scripts", "windows-cross", "check.py"), encoding="utf-8") as f:
                m = RX_DEFAULT_PREFIX.search(f.read())
        except (OSError, UnicodeDecodeError) as e:
            return None, "no se pudo leer DEFAULT_PREFIX de scripts/windows-cross/check.py: %s" % e
        prefijo = m.group(1) if m else ""
    carpeta = prefijo.rstrip("-")
    if not RX_PREFIJO.fullmatch(carpeta):
        return None, "el prefijo %r (WMA_CROSS_PREFIX o DEFAULT_PREFIX de check.py) no sirve de nombre de carpeta" % prefijo
    return carpeta, None


def _resolver_patron(patron, raiz):
    """(patron, motivo): sustituye {prefijo} por el toolchain propio; sin {prefijo} el patrón queda igual."""
    if "{prefijo}" not in patron:
        return patron, None
    carpeta, motivo = prefijo_windows_cross(raiz)
    if carpeta is None:
        return None, "no se pudo determinar el toolchain propio de windows-cross: %s" % motivo
    return patron.replace("{prefijo}", carpeta), None


def inventariar(celda, raiz, rastreados, sin_gradle):
    """(inventario, rojos, carpetas): inventario[fuente][carpeta] = rutas trackeadas."""
    spec, inv, rojos, carpetas = AUDITORIA[celda], {}, [], []
    for nombre, patron, min_dirs, _min in spec["carpetas"]:
        patron, motivo = _resolver_patron(patron, raiz)
        if patron is None:
            rojos.append(_rojo("build dir ausente", "%s: %s" % (nombre, motivo), carpeta=nombre))
            continue
        dirs = sorted(d for d in glob.glob(os.path.join(raiz, patron))
                      if os.path.isfile(os.path.join(d, "build.ninja")))
        if len(dirs) < min_dirs:
            rojos.append(_rojo("build dir ausente", "%s: se esperaban %d carpetas con build.ninja en %s y hay %d"
                               % (nombre, min_dirs, patron, len(dirs)), carpeta=patron))
        for d in dirs:
            rel = os.path.relpath(d, raiz)
            carpetas.append(d)
            deps = os.path.join(d, ".ninja_deps")
            if not os.path.isfile(deps) or os.path.getsize(deps) == 0:
                rojos.append(_rojo("build dir ausente", ".ninja_deps ausente o vacío: la carpeta nunca compiló",
                                   carpeta=rel, fuente="ninja-deps"))
            for fuente, args, parsear in (("ninja-deps", ("deps",), parsear_deps),
                                          ("ninja-inputs", ("inputs", "all"), parsear_inputs)):
                rc, out, err = _ejecutar(["ninja", "-C", d, "-t", *args], raiz)
                if rc != 0:
                    rojos.append(_rojo("herramienta falló", "ninja -t %s salió con %s: %s"
                                       % (" ".join(args), rc, err.strip()[:200]), carpeta=rel, fuente=fuente))
                    continue
                crudas = parsear(out)
                if not crudas:
                    rojos.append(_rojo("inventario vacío", "ninja -t %s no devolvió ninguna ruta" % " ".join(args),
                                       carpeta=rel, fuente=fuente))
                    continue
                rutas = {r for r in (a_ruta_del_repo(raiz, d, c) for c in crudas) if r in rastreados}
                inv.setdefault(fuente, {}).setdefault(rel, set()).update(rutas)
    tarea = spec["gradle"]
    if tarea and not sin_gradle:
        fd, init = tempfile.mkstemp(suffix=".gradle", prefix="wma-auditar-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(INIT_GRADLE)
            rc, out, err = _ejecutar([os.path.join(raiz, "gradlew"), "-q", "--no-configuration-cache",
                                      "--console=plain", "-I", init, "help"], raiz,
                                     env=dict(os.environ, WMA_AUDITAR_TAREA=tarea))
        finally:
            os.unlink(init)
        if rc != 0:
            rojos.append(_rojo("herramienta falló", "gradle (inputs de %s) salió con %s: %s"
                               % (tarea, rc, (err or out).strip()[-200:]), carpeta=tarea, fuente="gradle"))
        else:
            crudas = parsear_gradle(out)
            if not crudas:
                rojos.append(_rojo("inventario vacío", "Gradle no devolvió inputs para %s" % tarea,
                                   carpeta=tarea, fuente="gradle"))
            else:
                inv.setdefault("gradle", {})[tarea] = {
                    r for r in (a_ruta_del_repo(raiz, raiz, c) for c in crudas) if r in rastreados}
    return inv, rojos, carpetas


def leer_traza(ruta):
    """(cabecera, {ruta absoluta: {procesos}}); ValueError si no es una traza."""
    try:
        with open(ruta, encoding="utf-8") as f:
            lineas = f.read().splitlines()
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError("no se pudo leer la traza %s: %s" % (ruta, e))
    if not lineas or lineas[0] != TRAZA_VERSION:
        raise ValueError("%s no es una traza (falta %r)" % (ruta, TRAZA_VERSION))
    cab, lecturas = {}, {}
    for l in lineas[1:]:
        if l.startswith("# "):
            k, _, v = l[2:].partition(": ")
            cab[k] = v
        elif "\t" in l:
            r, _, procs = l.partition("\t")
            lecturas[r] = set(procs.split(","))
    return cab, lecturas


def _comando_de_la_suite(comando):
    """¿Es exactamente `bash scripts/run-cpp-tests.sh`, con a lo sumo `--timeout N`?"""
    t = comando.split()
    n = len(ENTRADA_DE_LA_SUITE)
    return tuple(t[:n]) == ENTRADA_DE_LA_SUITE and (
        len(t) == n or (len(t) == n + 2 and t[n] == "--timeout" and t[n + 1].isdigit()))


def _tests_de(cab):
    v = cab.get("tests", "")
    return int(v) if v.isdigit() else None


def auditar_traza(celda, raiz, rastreados, carpetas, conocidas, archivo):
    """(leidas, rojos, avisos, excluidas): las lecturas trackeadas de la suite contra la lista declarada."""
    try:
        cab, lecturas = leer_traza(archivo)
    except ValueError as e:
        return set(), [_rojo("inventario vacío", str(e), fuente="traza")], [], 0, None, set()
    rojos, avisos = [], []
    if cab.get("rc") != "0":
        rojos.append(_rojo("traza inválida", "la corrida trazada terminó con rc %s" % cab.get("rc"), fuente="traza"))
    if not _comando_de_la_suite(cab.get("comando", "")):
        rojos.append(_rojo("traza inválida", "la traza no es de `%s` sin filtros (a lo sumo --timeout N): %r"
                           % (" ".join(ENTRADA_DE_LA_SUITE), cab.get("comando")), fuente="traza"))
    tests = _tests_de(cab)
    minimo = AUDITORIA[celda]["tests"]
    if tests is None:
        rojos.append(_rojo("traza inválida", "la traza no dice cuántos tests corrió ctest: %r" % cab.get("tests"),
                           fuente="traza"))
    elif tests < minimo:
        rojos.append(_rojo("por debajo del mínimo", "tests corridos: %d y el mínimo es %d" % (tests, minimo),
                           fuente="traza"))
    if cab.get("raiz") != raiz:
        rojos.append(_rojo("traza inválida", "la traza es de otra raíz: %r" % cab.get("raiz"), fuente="traza"))
    try:
        actual = huella_arbol(raiz)
    except Indeterminado as e:
        rojos.append(_rojo("traza inválida", "no se pudo fijar la huella del árbol actual: %s" % e, fuente="traza"))
    else:
        if cab.get("arbol") != actual:
            rojos.append(_rojo("traza inválida", "la traza no es de este árbol: huella %r y el árbol actual da %r "
                               "(se trazó otro contenido: volver a correr --trazar)" % (cab.get("arbol"), actual),
                               fuente="traza"))
    ejecutables, r_ctest = ejecutables_de_test(carpetas, raiz)
    rojos += r_ctest
    excluidos = {p for _n, procs in EXCLUIDAS_DE_LA_TRAZA for p in procs}
    leidas, excluidas = {}, 0
    for abs_, procs in lecturas.items():
        rel = a_ruta_del_repo(raiz, raiz, abs_)
        if rel is None or rel not in rastreados or any(abs_.startswith(d + os.sep) for d in carpetas):
            continue
        if procs <= excluidos:
            excluidas += 1
            continue
        leidas[rel] = procs
    declaradas = [(_glob_a_regex(g), q) for g, c, q in LECTURAS_EN_CORRIDA if celda in c]
    for rel in sorted(set(leidas) - conocidas):
        if not any(r.fullmatch(rel) for r, _q in declaradas):
            rojos.append(_rojo("lectura no declarada", "%s (la leen: %s)" % (rel, ", ".join(sorted(leidas[rel]))),
                               ruta=rel, fuente="traza"))
    for r, quien in declaradas:
        if not any(r.fullmatch(x) for x in leidas):
            avisos.append("declarada y no trazada (¿un test salteado?): %s (%s)" % (r.pattern, quien))
    return set(leidas), rojos, avisos, excluidas, tests, {r for r, procs in leidas.items() if any(_es_de_test(p, ejecutables) for p in procs)}


def auditar_celda(celda, raiz, rastreados, traza=None, sin_gradle=False, sin_traza=False):
    spec = AUDITORIA[celda]
    inv, rojos, carpetas = inventariar(celda, raiz, rastreados, sin_gradle)
    avisos, excluidas, tests_corridos = [], 0, None
    no_cubre = list(NO_CUBRE[celda])
    if sin_gradle and spec["gradle"]:
        no_cubre.append("los inputs que Gradle declara para %s (--sin-gradle)" % spec["gradle"])
    if spec["traza"]:
        if traza:
            conocidas = set().union(*(r for f in ("ninja-deps", "ninja-inputs") for r in inv.get(f, {}).values()))
            leidas, r, a, excluidas, tests, de_test = auditar_traza(celda, raiz, rastreados, carpetas, conocidas, traza)
            rojos += r
            tests_corridos = tests
            avisos += a
            inv["traza"] = {"lecturas de la suite": leidas}
            inv["traza-tests"] = {"lecturas de los ejecutables de test": de_test}
        elif sin_traza:
            no_cubre.append("lo que los tests leen al correr (--sin-traza)")
        else:
            rojos.append(_rojo("falta la traza", "falta la traza de lecturas de la suite: --traza ARCHIVO "
                               "(o --sin-traza, explícito)", fuente="traza"))
    for fuente, por_carpeta in sorted(inv.items()):
        if fuente == "traza-tests":  # subconjunto de `traza`: cruzarla repetiría cada rojo
            continue
        for carpeta, rutas in sorted(por_carpeta.items()):
            for ruta in sorted(rutas):
                regla, celdas, _ = regla_de(ruta)
                if celda not in celdas:
                    rojos.append(_rojo("ruta excluida de la celda es input",
                                       "%s: input de %s (fuente %s, %s) y la regla «%s» no incluye la celda"
                                       % (ruta, celda, fuente, carpeta, regla),
                                       ruta=ruta, fuente=fuente, carpeta=carpeta))
    herramientas = {}
    for fuente, minimo in spec["minimos"].items():
        if (fuente in ("traza", "traza-tests") and not traza) or (fuente == "gradle" and sin_gradle):
            continue
        n = len(set().union(*inv.get(fuente, {}).values()))
        herramientas[fuente] = {"rutas": n, "minimo": minimo}
        if n < minimo:
            rojos.append(_rojo("por debajo del mínimo", "%s: %d rutas trackeadas y el mínimo es %d" % (fuente, n, minimo),
                               fuente=fuente))
    por_carpeta = {}
    for _nombre, patron, _n, minimo in spec["carpetas"]:
        patron, _motivo = _resolver_patron(patron, raiz)  # sin patrón ya hay un rojo, y `carpetas` no trae nada suyo
        for d in carpetas if patron else ():
            rel = os.path.relpath(d, raiz)
            if not fnmatch.fnmatchcase(rel, patron):
                continue
            n = len(set().union(*(inv[f][rel] for f in ("ninja-deps", "ninja-inputs") if rel in inv.get(f, {}))))
            por_carpeta[rel] = {"rutas": n, "minimo": minimo}
            if n < minimo:
                rojos.append(_rojo("por debajo del mínimo", "%s: %d rutas trackeadas y el mínimo es %d" % (rel, n, minimo),
                                   carpeta=rel))
    return {"celda": celda, "estado": "rojo" if rojos else "verde", "carpetas": por_carpeta,
            "herramientas": herramientas, "rojos": rojos, "avisos": avisos, "no_cubre": no_cubre,
            "traza_excluidas": excluidas, "tests": tests_corridos, "excluidas_de_la_traza": [n for n, _p in EXCLUIDAS_DE_LA_TRAZA]}


def auditar(celdas, raiz, traza=None, sin_gradle=False, sin_traza=False):
    try:
        rastreados = set(_nul(_git(raiz, "ls-files", "-z")))
    except Indeterminado as e:
        rastreados = set()
        motivo = str(e)
    else:
        motivo = "git ls-files no devolvió nada en %s" % raiz
    if not rastreados:
        return {"estado": "rojo", "raiz": raiz, "celdas": [],
                "rojos": [_rojo("inventario vacío", motivo, celda="todas")]}
    res = [auditar_celda(c, raiz, rastreados, traza, sin_gradle, sin_traza) for c in celdas]
    rojos = [dict(r, celda=x["celda"]) for x in res for r in x["rojos"]]
    return {"estado": "rojo" if rojos else "verde", "raiz": raiz, "celdas": res, "rojos": rojos}


def humano_auditoria(r):
    lineas = ["auditoría AC-074.2: %s  (raíz %s)" % (r["estado"].upper(), esc(r["raiz"]))]
    for c in r["celdas"]:
        lineas.append("celda %s: %s" % (c["celda"], c["estado"]))
        for rel, d in sorted(c["carpetas"].items()):
            lineas.append("  carpeta %s: %d rutas (mínimo %d)" % (esc(rel), d["rutas"], d["minimo"]))
        for f, d in sorted(c["herramientas"].items()):
            lineas.append("  %s: %d rutas (mínimo %d)" % (f, d["rutas"], d["minimo"]))
        if "traza" in c["herramientas"]:
            lineas.append("  tests corridos por la suite: %s (mínimo %d)" % (c["tests"], AUDITORIA[c["celda"]]["tests"]))
            lineas.append("  traza: %d lecturas excluidas por nombre: %s"
                          % (c["traza_excluidas"], "; ".join(c["excluidas_de_la_traza"])))
        lineas += ["  aviso: " + esc(a) for a in c["avisos"]]
    if r["rojos"]:
        lineas.append("ROJOS (%d):" % len(r["rojos"]))
        for x in r["rojos"]:
            lineas.append("  [%s] %s: %s" % (x.get("celda", "-"), x["tipo"], esc(x["detalle"])))
    lineas.append("NO CUBRE:")
    for c in r["celdas"]:
        lineas += ["  [%s] %s" % (c["celda"], n) for n in c["no_cubre"]]
    return "\n".join(lineas) + "\n"


LOG_BIN = "/usr/bin/log"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
CENTINELA_LIMITE = 30.0  # s para ver una centinela en el stream; sin ella no hay traza
RX_LECTURA = re.compile(r"Sandbox: (\S+)\((\d+)\) allow file-read-data (/.*)$")
# `log stream` lo imprime (sin --ignore-dropped) cuando el kernel descartó mensajes en vivo.
AVISO_DE_PERDIDAS = "Messages dropped during live streaming"


def _lecturas_del_stream(archivo):
    """([(proceso, pid, ruta)], texto) de lo que `log stream` volcó hasta ahora."""
    with open(archivo, encoding="utf-8", errors="replace") as f:
        texto = f.read()
    return [(m.group(1), int(m.group(2)), m.group(3)) for m in map(RX_LECTURA.search, texto.splitlines()) if m], texto


def _matar(proc, espera=5.0):
    """TERM y después KILL; no hace nada con un proceso que ya terminó."""
    if proc is None or proc.poll() is not None:
        return
    for senal in (signal.SIGTERM, signal.SIGKILL):
        try:
            proc.send_signal(senal)
            proc.wait(timeout=espera)
            return
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            return


def _es_centinela(lectura, pids, raiz):
    """¿Esta lectura del stream es la de una centinela? Sólo si coinciden el pid de una lanzada, el proceso `head` y la
    ruta `.git` de la raíz: un pid solo no alcanza, que el sistema los reutiliza."""
    nombre, pid, ruta = lectura
    punto_git = os.path.join(raiz, ".git")
    return pid in pids and nombre == "head" and ruta in (punto_git, os.path.realpath(punto_git))


def _esperar_centinela(raiz, ruta_perfil, archivo, stream, que):
    """Lee `.git` bajo el mismo perfil, una y otra vez, hasta ver alguna de esas lecturas en el stream:
    el stream tarda en estar listo y no avisa cuándo lo está. Devuelve los pids de las centinelas lanzadas."""
    pids, fin = set(), time.monotonic() + CENTINELA_LIMITE
    while time.monotonic() < fin:
        if stream.poll() is not None:
            raise Indeterminado("`log stream` terminó con %d antes de ver la centinela de %s" % (stream.returncode, que))
        c = subprocess.Popen([SANDBOX_EXEC, "-f", ruta_perfil, "/usr/bin/head", "-c1", os.path.join(raiz, ".git")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pids.add(c.pid)
        c.wait()
        time.sleep(0.3)
        if any(_es_centinela(l, pids, raiz) for l in _lecturas_del_stream(archivo)[0]):
            return pids
    raise Indeterminado("sin la centinela de %s en `log stream` tras %g s: no se sabe si el stream ve las lecturas"
                        % (que, CENTINELA_LIMITE))


# Lo que NO puede ser una lectura trackeada y la auditoría descarta o no usa: lo de `.git/` (la centinela lee
# `.git` mismo, sin barra) y las carpetas que el .gitignore del repo deja fuera. Sin esto el perfil reportaba cada
# lectura del build dir y de los objetos de git, y `log stream` perdía mensajes.
CARPETAS_IGNORADAS = ("build", ".cxx", ".gradle", ".deps", ".bench-build", "build-san", ".kotlin")


def _regex_sbpl(texto):
    """`texto` como literal #"..." de SBPL que lo matchea tal cual (la ruta de la raíz puede traer metacaracteres)."""
    return "".join("\\" + c if c in '\\.^$*+?()[]{}|"' else c for c in texto)


def perfil_de_traza(raiz):
    """El perfil de sandbox-exec: las lecturas bajo la raíz, menos `.git/` y las carpetas ignoradas. Es `file-read*` y no
    sólo `file-read-data` a propósito: medido sobre la suite entera, con `file-read-data` solo el stream pierde la
    lectura que hace el ejecutable de test de varios archivos que `git` ya había leído (60 de 65 contra 64 de 65)."""
    q = raiz.replace("\\", "\\\\").replace('"', '\\"')
    r = _regex_sbpl(raiz)
    ignoradas = "|".join(re.escape(c) for c in CARPETAS_IGNORADAS)
    return ('(version 1)\n(allow default)\n'
            '(allow file-read* (with report) (require-all (subpath "%s") '
            '(require-not (regex #"^%s/(.*/)?(%s)/")) (require-not (regex #"^%s/\\.git/"))))\n' % (q, r, ignoradas, r))


def _rc_del_comando(rc):
    """El rc del comando como rc de `--trazar`: el de la traza perdida es del script, no se confunde con uno suyo."""
    return RC_ROJO if rc == RC_TRAZA_PERDIDA else rc


def trazar(raiz, comando, salida):
    """Corre `comando` bajo sandbox-exec con las lecturas de `raiz` reportadas y escribe la traza.
    Las lecturas salen de un `log stream` abierto ANTES del comando: `log show` las entrega con minutos de
    retraso. Una centinela antes (el stream ya ve) y otra después (ya vio todo lo del comando) lo acotan."""
    antes = huella_arbol(raiz)
    perfil = perfil_de_traza(raiz)
    q = raiz.replace("\\", "\\\\").replace('"', '\\"')
    fd, ruta_perfil = tempfile.mkstemp(suffix=".sb", prefix="wma-traza-")
    fd_log, ruta_log = tempfile.mkstemp(suffix=".log", prefix="wma-traza-")
    stream = proc = None
    previos = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}

    def _terminar(signum, _frame):
        raise SystemExit(128 + signum)

    try:
        for s in previos:
            signal.signal(s, _terminar)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(perfil)
        with os.fdopen(fd_log, "w") as f_log:
            stream = subprocess.Popen([LOG_BIN, "stream", "--style", "compact", "--predicate",
                                       'eventMessage CONTAINS "allow file-read-data %s/"' % q],
                                      stdout=f_log, stderr=subprocess.STDOUT)
        centinelas = _esperar_centinela(raiz, ruta_perfil, ruta_log, stream, "apertura")
        proc = subprocess.Popen([SANDBOX_EXEC, "-f", ruta_perfil, *comando], cwd=raiz,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors="replace")
        salida_del_comando = []
        for linea in proc.stdout:
            sys.stdout.write(linea)
            sys.stdout.flush()
            salida_del_comando.append(linea)
        rc = proc.wait()
        if stream.poll() is not None:
            raise Indeterminado("`log stream` terminó con %d antes que el comando: faltan lecturas" % stream.returncode)
        centinelas |= _esperar_centinela(raiz, ruta_perfil, ruta_log, stream, "cierre")
        _matar(stream)
        vistas, texto = _lecturas_del_stream(ruta_log)
        perdidas = AVISO_DE_PERDIDAS in texto
    finally:
        _matar(proc)
        _matar(stream)
        if proc is not None:
            proc.stdout.close()
        for s, h in previos.items():
            signal.signal(s, h)
        for r in (ruta_perfil, ruta_log):
            try:
                os.unlink(r)
            except OSError:
                pass
    despues = huella_arbol(raiz)
    if despues != antes:
        raise Indeterminado("el árbol cambió durante la corrida trazada (%s -> %s): la traza no sería de un árbol" % (antes, despues))
    if perdidas:
        # Sólo acá: las demás fallas son del instrumento y dan rojo. Un comando rojo manda su rc.
        _a_stderr("affected-gates: `log stream` avisó de mensajes perdidos: la traza estaría incompleta y no se escribe "
                  "(el comando salió con rc %d)" % rc)
        return _rc_del_comando(rc) if rc != 0 else RC_TRAZA_PERDIDA
    m = RX_TESTS.findall("".join(salida_del_comando))
    corridos = m[-1] if m else "?"
    lecturas = {}
    for nombre, pid, ruta in vistas:
        if not _es_centinela((nombre, pid, ruta), centinelas, raiz):
            lecturas.setdefault(ruta, set()).add(nombre)
    with open(salida, "w", encoding="utf-8") as f:
        f.write("%s\n# raiz: %s\n# arbol: %s\n# comando: %s\n# rc: %d\n# tests: %s\n"
                % (TRAZA_VERSION, raiz, despues, " ".join(comando), rc, corridos))
        for r in sorted(lecturas):
            f.write("%s\t%s\n" % (r, ",".join(sorted(lecturas[r]))))
    print("traza: %d rutas leídas bajo %s, comando rc %d, tests corridos %s -> %s"
          % (len(lecturas), raiz, rc, corridos, salida))
    return _rc_del_comando(rc) if rc != 0 else (0 if lecturas else RC_ROJO)


# ---------------------------------------------------------------------------
# Salida.
# ---------------------------------------------------------------------------
_ESCAPES_SALIDA = {"\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r"}


def esc(texto):
    """Una ruta (o lo que la nombra) para la salida humana: sin caracteres de control, que podrían
    inyectar una línea falsa (`celdas: lints`) para quien la lee con grep o sed."""
    return "".join(_ESCAPES_SALIDA.get(c) or ("\\x%02x" % ord(c) if ord(c) < 32 or 0x7f <= ord(c) < 0xa0
                                              else "\\u%04x" % ord(c) if c in "\u2028\u2029" else c)
                   for c in texto)


def humano(r):
    lineas = ["estado: " + r["estado"]]
    if r["motivo"]:
        lineas.append("motivo: " + esc(r["motivo"]))
    lineas += ["modo: %s" % r["modo"],
               "merge-base: %s" % (r["merge_base"] or "-"),
               "release: %s" % ("sí" if r["release"] else "no"),
               "celdas: " + " ".join(r["celdas"]),
               "rutas (%d):" % len(r["rutas"])]
    for e in r["rutas"]:
        lineas.append("  %s -> %s [%s%s]" % (esc(e["ruta"]), " ".join(e["celdas"]), e["regla"],
                                             ", nativa" if e["nativa"] else ""))
    return "\n".join(lineas) + "\n"


def humano_nativa(r, base):
    """El formato de touches-native.sh (MINI-056), que su consumidor conserva."""
    lineas = ["paths mirados (%d) contra el merge-base %s con %s:" % (len(r["rutas"]), r["merge_base"], esc(base))]
    lineas += ["  " + esc(e["ruta"]) for e in r["rutas"]]
    nativas = [e["ruta"] for e in r["rutas"] if e["nativa"]]
    if nativas:
        lineas.append("toca código nativo (%d):" % len(nativas))
        lineas += ["  " + esc(p) for p in nativas]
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
    p.add_argument("--auditar", metavar="CELDA|todas",
                   help="AC-074.2: audita la tabla contra los inputs reales de la celda (%s) o de todas; "
                        "rc 0 verde, 1 rojo" % ", ".join(CELDAS_AUDITADAS))
    p.add_argument("--traza", metavar="ARCHIVO", help="con --auditar: la traza de lecturas de la suite (--trazar)")
    p.add_argument("--sin-gradle", action="store_true",
                   help="con --auditar: sin los inputs de Gradle (el resumen lo dice)")
    p.add_argument("--sin-traza", action="store_true",
                   help="con --auditar: sin la traza de lecturas (opt-out explícito; sin él, falta la traza es rojo)")
    p.add_argument("--raiz", metavar="DIR", help="con --auditar o --trazar: la raíz del repo (default: el toplevel de cwd)")
    p.add_argument("--trazar", action="store_true",
                   help="corre el comando que sigue a `--` bajo sandbox-exec y escribe la traza de lecturas en --salida")
    p.add_argument("--salida", metavar="ARCHIVO", help="con --trazar: dónde escribir la traza")
    return p


def _validar(p, a, comando):
    if a.trazar or a.auditar:
        if a.rutas or a.base or a.head or a.arbol or a.nativa or a.version_cambiada:
            p.error("--auditar y --trazar no se combinan con los modos de rutas")
    if a.trazar:
        if a.auditar or not a.salida or not comando:
            p.error("--trazar pide --salida ARCHIVO y el comando después de `--`")
        return
    if comando or a.salida:
        p.error("el comando después de `--` y --salida son sólo de --trazar")
    if a.auditar:
        if a.auditar != "todas" and a.auditar not in CELDAS_AUDITADAS:
            p.error("--auditar: celda desconocida %r (%s o todas)" % (a.auditar, ", ".join(CELDAS_AUDITADAS)))
        return
    if a.traza or a.sin_gradle or a.sin_traza or a.raiz:
        p.error("--traza, --sin-traza, --sin-gradle y --raiz son sólo de --auditar")
    for ref in (a.base, a.head):
        if ref is not None and ref.startswith("-"):
            p.error("una ref no puede empezar con «-»: %s" % ref)
    if a.rutas:
        if a.base or a.head or a.arbol:
            p.error("--rutas no se combina con --base, --head ni --arbol")
        for r in a.rutas:
            if {"", ".", ".."} & set(r.split("/")):
                p.error("ruta no normalizada %r: va relativa al toplevel, sin `./`, `../`, `/` inicial o final ni `//`" % r)
    else:
        if a.version_cambiada:
            p.error("--version-cambiada es sólo de --rutas")
        if not a.base:
            p.error("falta --base (o --rutas)")
        if a.arbol and a.head:
            p.error("--arbol mira HEAD: no admite --head")


def _emitir(texto):
    """Escribe la salida; False si no se pudo (stdout cerrado: `>&-` deja sys.stdout en None;
    codificación sin la ruta...)."""
    try:
        if sys.stdout is None:
            raise OSError("stdout cerrado")
        sys.stdout.write(texto)
        sys.stdout.flush()
    except Exception as e:  # UnicodeEncodeError es ValueError; None.write es AttributeError
        _a_stderr("affected-gates: no se pudo escribir la salida: %s" % e)
        try:  # sin esto, Python vuelve a volcar el buffer al salir y cambia el rc
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except Exception:
            pass
        return False
    return True


def _a_stderr(texto):
    """A stderr si existe: con `2>&-` sería None, y avisar no puede cambiar el rc."""
    try:
        if sys.stderr is not None:
            print(texto, file=sys.stderr)
    except Exception:
        pass


def _salida_invalida(raiz, salida):
    """Una --salida dentro de la raíz y no ignorada cambia la huella del árbol que la traza sella."""
    ruta = os.path.realpath(salida)  # todo el camino, el archivo incluido: un symlink o un `..` tras un symlink escribe donde apunta
    if os.path.commonpath([raiz, ruta]) != raiz:
        return None
    p = subprocess.run(["git", "check-ignore", "-q", "--", os.path.relpath(ruta, raiz)], cwd=raiz, capture_output=True)
    if p.returncode == 0:
        return None
    return ("--salida %s está dentro de la raíz del repo y no está ignorada: invalidaría su propia huella "
            "(escribila fuera del repo o en una ruta ignorada)" % esc(salida))


def _main_auditoria(a, comando):
    try:
        raiz = os.path.realpath(a.raiz) if a.raiz else os.path.realpath(_toplevel("."))
    except Indeterminado as e:
        print("affected-gates: no se pudo fijar la raíz: %s" % e, file=sys.stderr)
        return RC_ROJO
    if a.trazar:
        motivo = _salida_invalida(raiz, a.salida)
        if motivo:
            _a_stderr("affected-gates: %s" % motivo)
            return RC_USO
        try:
            return trazar(raiz, comando, a.salida)
        except (Indeterminado, OSError, ValueError) as e:
            print("affected-gates: la traza falló: %s" % e, file=sys.stderr)
            return RC_ROJO
    celdas = CELDAS_AUDITADAS if a.auditar == "todas" else (a.auditar,)
    r = auditar(celdas, raiz, a.traza, a.sin_gradle, a.sin_traza)
    texto = (json.dumps(r, ensure_ascii=False, indent=2, default=sorted) + "\n" if a.formato == "json"
             else humano_auditoria(r))
    if not _emitir(texto):
        return RC_INDETERMINADO
    return RC_ROJO if r["estado"] == "rojo" else 0


def main(argv=None):
    """Ningún camino de salida por excepción termina en 0 o 1 (touches-native.sh lee el 1 como «no toca»)."""
    try:
        return _main(argv)
    except Exception:
        try:
            if sys.stderr is not None:
                traceback.print_exc()
        except Exception:
            pass
        return RC_INDETERMINADO


def _main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    comando = []
    if "--" in argv:
        i = argv.index("--")
        argv, comando = argv[:i], argv[i + 1:]
    p = _parser()
    a = p.parse_args(argv)
    _validar(p, a, comando)
    if a.auditar or a.trazar:
        return _main_auditoria(a, comando)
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
        texto = json.dumps(r, ensure_ascii=False, indent=2) + "\n"
    elif a.nativa and r["estado"] == "decidido" and modo != "rutas":
        texto = humano_nativa(r, a.base)
    else:
        texto = humano(r)
    if not _emitir(texto):
        return RC_INDETERMINADO
    if r["estado"] == "indeterminado":
        return RC_INDETERMINADO
    if a.nativa:
        return 0 if toca_nativo(r) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
