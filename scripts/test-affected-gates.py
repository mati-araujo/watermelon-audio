#!/usr/bin/env python3
# ============================================================================
# El test de scripts/affected-gates.py (REQ-074 S1: AC-074.1 y AC-074.13).
#
#   python3 scripts/test-affected-gates.py
#
# Sale != 0 si algo falla. Sólo stdlib. Cada repo git que arma es un tmpdir con
# `git init`: nunca toca el repo real. Escrito desde los criterios, ANTES de que
# exista el script; cada test dice qué bug plausible atrapa.
#
# El script a probar sale de la variable AFFECTED_GATES (default:
# scripts/affected-gates.py de este repo). Así un corredor de mutantes apunta a
# una copia mutada y exige que este archivo dé rojo. Cargar el módulo (las
# funciones puras `clasificar` y `version_cambiada`) y correr el CLI como
# subproceso usan siempre ESA misma ruta.
#
# Contenido:
#   - AC-074.2  : la auditoría de la tabla contra los inputs reales, con build dirs,
#                 ninja, Gradle y trazas FALSOS (fixtures en tmpdir).
#   - AC-074.1  : la tabla ruta -> celdas (casos frontera), la detección de
#                 release, el CLI (rango / árbol / rutas), el contrato de salida.
#   - AC-074.13 : el banco de PR reales (scripts/affected-gates-banco.json).
# ============================================================================
import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(AQUI)
# El corredor de mutantes corre una copia de scripts/ fuera de git: el repo real lo fija él.
REPO_REAL = os.environ.get("AFFECTED_GATES_REPO") or REPO
SCRIPT = os.environ.get("AFFECTED_GATES") or os.path.join(AQUI, "affected-gates.py")
BANCO = os.path.join(AQUI, "affected-gates-banco.json")

ORDEN = ["lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
         "build", "windows-cross", "cpp-tests-macos", "ios"]
TODAS = list(ORDEN)
LINTS = ["lints"]


def celdas(*nombres):
    """Las celdas nombradas, en el orden fijo (un test no puede equivocarse de orden)."""
    assert all(n in ORDEN for n in nombres), nombres
    return [c for c in ORDEN if c in nombres]


def todas_menos(*nombres):
    assert all(n in ORDEN for n in nombres), nombres
    return [c for c in ORDEN if c not in nombres]


_modulo = None


def modulo():
    """Carga affected-gates.py por ruta (el nombre lleva guion: no se puede `import`)."""
    global _modulo
    if _modulo is None:
        if not os.path.isfile(SCRIPT):
            raise AssertionError("no existe el script a probar: %s" % SCRIPT)
        spec = importlib.util.spec_from_file_location("affected_gates", SCRIPT)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _modulo = m
    return _modulo


def _env(extra=None):
    # Sin GIT_* heredados (un hook los fija y el repo temporal acabaria apuntando
    # al real) y sin config global: el resultado no depende de esta maquina.
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    e.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
             PYTHONDONTWRITEBYTECODE="1")
    if extra:
        e.update(extra)
    return e


def correr_cli(args, cwd, env_extra=None):
    if not os.path.isfile(SCRIPT):
        raise AssertionError("no existe el script a probar: %s" % SCRIPT)
    p = subprocess.run([sys.executable, SCRIPT, *args], cwd=cwd, env=_env(env_extra),
                       capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout, p.stderr


def correr_cli_sin_stdout(args, cwd):
    """Como `... >&-`: el fd 1 cerrado de verdad, que deja sys.stdout en None (DEVNULL no lo reproduce)."""
    p = subprocess.run(["sh", "-c", 'exec "$@" >&-', "sh", sys.executable, SCRIPT, *args], cwd=cwd, env=_env(),
                       capture_output=True, text=True, timeout=120)
    return p.returncode, p.stderr


class Repo:
    """Un repo git descartable. `d` es el toplevel real (resuelto: en macOS /var es un link)."""

    def __init__(self, test):
        tmp = tempfile.mkdtemp(prefix="wma-affected-gates.")
        test.addCleanup(shutil.rmtree, tmp, True)
        self.d = os.path.realpath(tmp)
        self.git("init", "-q", "-b", "master")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", os.devnull)

    def git(self, *a, check=True):
        p = subprocess.run(["git", *a], cwd=self.d, env=_env(), capture_output=True, text=True)
        if check and p.returncode != 0:
            raise AssertionError("git %s fallo: %s" % (" ".join(a), p.stderr))
        return p.stdout.strip()

    def escribir(self, rel, texto="x\n"):
        ruta = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(texto)

    def commit(self, msg="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")


CPP = "audio/src/main/cpp/dsp/a.cpp"
KT = "audio/src/commonMain/kotlin/A.kt"
GP = ("# Library version. Release Please updates this block.\n"
      "# x-release-please-start-version\nversion=1.0.0\n# x-release-please-end\n"
      "org.gradle.jvmargs=-Xmx1g\n")


def bifurcado(test):
    """master y una rama `etapa` que parte de el. Despues de la bifurcacion master
    AVANZA: toca C++ y sube `version=`. Con un diff de dos puntos contra master la
    rama parecería tocar C++ y ser un release (el PR 407 de verdad)."""
    r = Repo(test)
    r.escribir(CPP, "".join("int f%d(){return %d;}\n" % (i, i) for i in range(12)))
    r.escribir(KT, "".join("val k%d = %d\n" % (i, i) for i in range(12)))
    r.escribir("docs/x.md", "doc\n")
    r.escribir("gradle.properties", GP)
    r.escribir(".gitignore", "*.log\n")
    r.escribir("scripts/run-cpp-tests.sh", "echo base\n")
    r.fork = r.commit("base")
    r.git("checkout", "-q", "-b", "etapa")
    r.git("checkout", "-q", "master")
    r.escribir(CPP, "master avanzo\n")
    r.escribir("gradle.properties", GP.replace("version=1.0.0", "version=1.1.0"))
    r.commit("master avanza")
    r.git("checkout", "-q", "etapa")
    return r


def json_de(test, rc_esperado, args, cwd, env_extra=None):
    """Corre el CLI con --formato json; la salida estandar tiene que ser SOLO un JSON."""
    rc, out, err = correr_cli(["--formato", "json", *args], cwd, env_extra)
    test.assertEqual(rc, rc_esperado, "rc=%s stdout=%r stderr=%r" % (rc, out, err))
    try:
        d = json.loads(out)
    except ValueError:
        test.fail("stdout no es JSON: %r (stderr=%r)" % (out, err))
    test.assertIsInstance(d, dict)
    return d


CLAVES = {"estado", "motivo", "modo", "merge_base", "release", "celdas", "rutas"}


def verificar_esquema(test, d, modo=None):
    test.assertTrue(CLAVES <= set(d), "faltan claves: %s" % (CLAVES - set(d)))
    test.assertIn(d["estado"], ("decidido", "indeterminado"))
    test.assertIsInstance(d["release"], bool)
    test.assertIsInstance(d["celdas"], list)
    test.assertEqual(d["celdas"], [c for c in ORDEN if c in d["celdas"]],
                     "las celdas van en el orden fijo y sin repetir")
    test.assertIsInstance(d["rutas"], list)
    for e in d["rutas"]:
        test.assertTrue({"ruta", "celdas", "regla", "nativa"} <= set(e), e)
        test.assertIsInstance(e["nativa"], bool)
        test.assertIsInstance(e["regla"], str)
        test.assertTrue(e["regla"], "la regla no puede ser vacia: %r" % (e,))
        test.assertEqual(e["celdas"], [c for c in ORDEN if c in e["celdas"]])
    if modo:
        test.assertEqual(d["modo"], modo)


def por_ruta(d):
    return {e["ruta"]: e for e in d["rutas"]}


def rutas_de(d):
    return set(por_ruta(d))


# ----------------------------------------------------------------------------
# La tabla ruta -> celdas, vista por la funcion pura. Casos frontera: cada uno
# atrapa un bug plausible (un glob de mas, una precedencia al reves, una lista
# cerrada que se ensancha). (ruta, celdas esperadas, ¿nativa?)
# ----------------------------------------------------------------------------
LISTA_CERRADA = [
    "check-ituner-implementations.py", "check-tsf-load-alloc.py", "check-mechanism-callers.py",
    "check-doc-counts.py", "check-dep-pins.py", "check-rt-safety.py", "check-cpp-portability.sh",
    "check-doc-links.py", "check-jni-preinit.py", "check-jni-results.py", "check-jni-signatures.py",
    "check-jni-usb-access.py", "check-literal-rate.py", "check-test-waits.py",
]
DATOS_DE_LINTS = [
    "mechanism-callers-baseline.txt", "rt-safety-baseline.txt", "rt-coverage-baseline.txt",
    "cpp-portability-baseline.txt", "literal-rate-baseline.txt",
]
NUNCA_LINTS = [  # los usan otras celdas: meterlos en lints deja una celda sin correr
    "check-windows-not-run.py", "check-jni-symbols.py", "jni_bridge_source.py", "cpp_callgraph.py",
    "check-release-flags.py", "check-no-ui-in-library.sh", "check-time-dependence.sh",
    "smoke-device.sh", "smoke-device-fixtures/g42-x/harness-smoke.txt",
    "jni-preinit-config.txt",  # AC-074.1: PreInitConfigJniTest.kt (celda build) lo lee al correr
    "smoke-device-fixtures/audio-flinger-cm720.txt",
]
CONTRATO = celdas("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "windows-cross",
                  "cpp-tests-macos")

CASOS = (
    # sin regla -> todas (el default NUNCA es "ninguna")
    [("foo/bar.xyz", TODAS, False),
     ("sin-extension", TODAS, False),
     (".release-please-manifest.json", TODAS, False),
     (".gitattributes", TODAS, False),  # no es .gitignore
     ("audio/src/main/AndroidManifest.xml", TODAS, False),  # bajo main/, pero no bajo cpp/
     ("audio/src/androidInstrumentedTest/kotlin/T.kt", TODAS, False)]
    # .github, gradle, build-logic, kts, NOTICE -> todas
    + [(".github/workflows/ci.yml", TODAS, False),
       (".github/workflows/x.yml", TODAS, False),
       (".github/dependabot.yml", TODAS, False),
       (".github/toolchain-pins.json", TODAS, False),
       (".github/workflows/local-gate.json", TODAS, False),  # sólo .github/local-gate.json exacto
       ("gradle/libs.versions.toml", TODAS, False),
       ("gradle/wrapper/gradle-wrapper.properties", TODAS, False),
       ("gradlew", TODAS, False),
       ("gradlew.bat", TODAS, False),
       ("gradle.properties", TODAS, False),  # sin version= cambiado: todas igual, release false
       ("build-logic/convention/src/main/kotlin/KmpNativeConventionPlugin.kt", TODAS, False),
       ("build.gradle.kts", TODAS, False),
       ("settings.gradle.kts", TODAS, False),
       ("audio/build.gradle.kts", TODAS, False),
       ("harness/build.gradle.kts", TODAS, False),  # .kts le gana a harness/**
       ("audio/src/commonMain/kotlin/script.kts", TODAS, False),  # .kts le gana a commonMain
       ("NOTICE", TODAS, False)]
    # C++ de producción, CMake y las entradas de la suite -> todas, y nativa
    + [(CPP, TODAS, True),
       ("audio/src/main/cpp/jni/jni_audio_bridge.cpp", TODAS, True),
       ("audio/src/main/cpp/api/watermelon_audio.h", TODAS, True),
       ("audio/src/main/cpp/dsp/tests.cpp", TODAS, True),  # "tests" en el nombre no es un dir tests/
       ("audio/src/main/cpp/dsp/mytests/a.cpp", TODAS, True),
       ("audio/src/main/cpp/testsuite/a.cpp", TODAS, True),
       ("audio/src/main/cpp/CMakeLists.txt", TODAS, True),
       ("CMakeLists.txt", TODAS, True),
       ("harness/x/CMakeLists.txt", TODAS, True),  # CMake en CUALQUIER profundidad
       ("audio/src/main/thirdparty/googletest.cmake", TODAS, True),
       ("cmake/algo.cmake", TODAS, True),
       ("scripts/run-cpp-tests.sh", TODAS, True),
       ("scripts/gen-fuzz-seeds.py", TODAS, True)]
    # tests/** bajo cpp -> todas menos ios; build queda adentro
    + [("audio/src/main/cpp/dsp/tests/test_a.cpp", todas_menos("ios"), True),
       ("audio/src/main/cpp/core/tests/support/Helper.h", todas_menos("ios"), True),
       ("audio/src/main/cpp/looper/tests/testdata/loop.wav", todas_menos("ios"), True),
       ("audio/src/main/cpp/tests/sanitizer_canary.cpp", todas_menos("ios"), True),
       ("audio/src/main/cpp/thirdparty/libusb/tests/x.c", todas_menos("ios"), True)]
    # ...pero CMake bajo tests/ -> todas (la regla de CMake gana a la de tests/)
    + [("audio/src/main/cpp/tests/CMakeLists.txt", TODAS, True),
       ("audio/src/main/cpp/analysis/tests/CMakeLists.txt", TODAS, True),
       ("audio/src/main/cpp/dsp/tests/helpers.cmake", TODAS, True)]
    # la atestación: sólo lints
    + [(".github/local-gate.json", LINTS, False)]
    # fuentes de Kotlin
    + [("audio/src/commonMain/kotlin/A.kt", celdas("lints", "build", "ios"), False),
       ("audio/src/commonMain/resources/x.json", celdas("lints", "build", "ios"), False),
       ("audio/src/commonTest/kotlin/ATest.kt", celdas("lints", "build", "ios"), False),
       ("audio/src/jvmSharedMain/kotlin/B.kt", celdas("lints", "build", "windows-cross", "ios"), False),
       ("audio/src/androidMain/kotlin/C.kt", celdas("lints", "build"), False),
       ("audio/src/androidUnitTest/kotlin/CTest.kt", celdas("lints", "build"), False),
       ("audio/src/desktopMain/kotlin/D.kt", celdas("lints", "build"), False),
       ("audio/src/iosMain/kotlin/E.kt", celdas("lints", "build", "ios"), False),
       ("audio/src/iosTest/kotlin/ETest.kt", celdas("lints", "ios"), False),
       ("audio/src/nativeInterop/cinterop/watermelon_audio.def", celdas("lints", "ios"), False),
       ("harness/src/commonMain/kotlin/H.kt", celdas("lints", "build", "ios"), False),
       ("harness/src/androidMain/kotlin/H.kt", celdas("lints", "build", "ios"), False),
       ("harness/src/commonTest/kotlin/HTest.kt", celdas("lints", "build", "ios"), False)]
    # lista cerrada de lints y sus datos: sólo lints, por ruta exacta bajo scripts/
    + [("scripts/" + n, LINTS, False) for n in LISTA_CERRADA + DATOS_DE_LINTS]
    # los que NUNCA son lints: todas
    + [("scripts/" + n, TODAS, False) for n in NUNCA_LINTS]
    # scripts sin regla, y lints "de mentira" fuera de su ruta exacta
    + [("scripts/gate.sh", TODAS, False),
       ("scripts/unknown-lint.py", TODAS, False),
       ("scripts/sub/check-dep-pins.py", TODAS, False),
       ("scripts/check-dep-pins.py.orig", TODAS, False),
       ("tools/check-doc-counts.py", TODAS, False),  # un check-doc-counts fuera de scripts/ NO es lint
       ("audio/check-dep-pins.py", TODAS, False)]
    # el contrato del afinador: sus seis celdas; es nativa
    + [("docs/tuner/accuracy_contract.md", CONTRATO, True)]
    # prosa: sólo lints (y le gana a .github, a tests/ y a CMake: va antes en la precedencia)
    + [("CHANGELOG.md", LINTS, False),
       ("README.md", LINTS, False),
       ("CLAUDE.md", LINTS, False),
       ("scripts/CLAUDE.md", LINTS, False),
       (".github/CLAUDE.md", LINTS, False),
       ("audio/src/main/cpp/CLAUDE.md", LINTS, False),  # .md bajo cpp: prosa, NO nativa
       ("audio/src/main/cpp/effects/README.md", LINTS, False),
       ("audio/src/main/cpp/analysis/tests/NOTES.md", LINTS, False),
       ("harness/README.md", LINTS, False),
       ("docs/ci/local_first.md", LINTS, False),
       ("docs/tuner/other.md", LINTS, False),
       ("docs/accuracy_contract.md", LINTS, False),  # no es docs/tuner/accuracy_contract.md
       ("docs/img/diagram.png", LINTS, False),
       ("LICENSE", LINTS, False),
       (".gitignore", LINTS, False)]
)


# AC-074.1
class TestTablaRutaCeldas(unittest.TestCase):
    """Atrapa: un glob que se ensancha o se angosta, una precedencia al reves, el
    default que deja de ser «todas», una celda fuera del orden fijo."""

    def test_lo_que_se_lee_en_corrida_lo_da_la_tabla_para_cada_celda_que_declara(self):
        # AC-074.2. Atrapa: una entrada de LECTURAS_EN_CORRIDA más ancha que la tabla (`cpp/*/tests/**`
        # tomaba el README.md de usb/tests, que es prosa) o que declara una celda que REGLAS no da:
        # la auditoría acepta como «leída por la celda» algo que la tabla no corre.
        m = modulo()
        p = subprocess.run(["git", "ls-files", "-z"], cwd=REPO_REAL, env=_env(), capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        rastreados = [r for r in p.stdout.split("\0") if r]
        self.assertGreater(len(rastreados), 500)
        for glob, celdas, quien in m.LECTURAS_EN_CORRIDA:
            rx = m._glob_a_regex(glob)
            tomadas = [r for r in rastreados if rx.fullmatch(r)]
            with self.subTest(entrada=glob):
                self.assertTrue(tomadas, "la entrada no matchea ningún archivo trackeado: %s" % glob)
                for ruta in tomadas:
                    dadas = m.regla_de(ruta)[1]
                    self.assertTrue(set(celdas) <= set(dadas),
                                    "%s: la entrada «%s» declara %s y la tabla da %s" % (ruta, glob, list(celdas), list(dadas)))

    def test_cada_ruta_da_sus_celdas_y_su_marca_nativa(self):
        m = modulo()
        for ruta, esperadas, nativa in CASOS:
            with self.subTest(ruta=ruta):
                d = m.clasificar([ruta])
                self.assertEqual(d["estado"], "decidido")
                self.assertFalse(d["release"], "sin version= cambiado no hay release")
                self.assertEqual(d["celdas"], esperadas)
                e = por_ruta(d)[ruta]
                self.assertEqual(e["celdas"], esperadas, "la atribución por ruta")
                self.assertEqual(e["nativa"], nativa, "la columna nativa")
                self.assertIsInstance(e["regla"], str)

    def test_ruta_sin_regla_lo_dice_y_da_las_ocho(self):
        # Atrapa: el default que cae en «ninguna», o que se atribuye a una regla inventada.
        d = modulo().clasificar(["algo/que/nadie/previo.zzz"])
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(por_ruta(d)["algo/que/nadie/previo.zzz"]["regla"], "sin regla")

    def test_una_ruta_con_regla_no_se_atribuye_a_sin_regla(self):
        # Atrapa: atribuir todo a «sin regla» (el consumidor no podria saber POR QUE).
        m = modulo()
        for ruta in ("docs/x.md", "audio/src/commonMain/kotlin/A.kt", ".github/workflows/ci.yml",
                     ".github/local-gate.json", "NOTICE", "scripts/check-dep-pins.py", CPP):
            with self.subTest(ruta=ruta):
                self.assertNotEqual(por_ruta(m.clasificar([ruta]))[ruta]["regla"], "sin regla")

    def test_conjunto_vacio_es_solo_lints(self):
        # Atrapa: «nada cambio» tomado como «ninguna celda» (el invariante de AC-074.1).
        d = modulo().clasificar([])
        self.assertEqual(d["estado"], "decidido")
        self.assertEqual(d["celdas"], ["lints"])
        self.assertEqual(d["rutas"], [])
        self.assertFalse(d["release"])

    def test_varias_rutas_son_la_union_en_orden_fijo(self):
        # Atrapa: quedarse con la regla de la primera ruta o con la última, en vez de la unión.
        m = modulo()
        d = m.clasificar(["docs/x.md", "audio/src/commonMain/kotlin/A.kt"])
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))
        d = m.clasificar(["audio/src/iosTest/kotlin/T.kt", "audio/src/androidMain/kotlin/C.kt"])
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))
        d = m.clasificar(["audio/src/jvmSharedMain/kotlin/B.kt", "audio/src/iosTest/kotlin/T.kt"])
        self.assertEqual(d["celdas"], celdas("lints", "build", "windows-cross", "ios"))
        d = m.clasificar(["docs/x.md", "algo.sinregla"])
        self.assertEqual(d["celdas"], TODAS)
        d = m.clasificar(["audio/src/main/cpp/dsp/tests/test_a.cpp", "audio/src/iosTest/kotlin/T.kt"])
        self.assertEqual(d["celdas"], TODAS, "tests/ da todas menos ios; iosTest aporta ios")
        # la atribución de cada ruta no se contamina con la unión
        d = m.clasificar(["docs/x.md", CPP])
        self.assertEqual(por_ruta(d)["docs/x.md"]["celdas"], LINTS)
        self.assertEqual(por_ruta(d)["docs/x.md"]["nativa"], False)
        self.assertEqual(por_ruta(d)[CPP]["nativa"], True)

    def test_el_orden_de_las_rutas_dadas_no_cambia_el_resultado(self):
        m = modulo()
        a = ["audio/src/jvmSharedMain/kotlin/B.kt", "docs/x.md", "audio/src/iosTest/kotlin/T.kt"]
        self.assertEqual(m.clasificar(a)["celdas"], m.clasificar(list(reversed(a)))["celdas"])

    def test_gradle_properties_con_version_cambiada_es_release(self):
        # Atrapa: no marcar el release (AC-074.10 lo exige todo, sin pendientes).
        m = modulo()
        d = m.clasificar(["gradle.properties", "CHANGELOG.md"], version_cambiada=True)
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        d = m.clasificar(["gradle.properties", "CHANGELOG.md"], version_cambiada=False)
        self.assertFalse(d["release"])
        self.assertEqual(d["celdas"], TODAS, "otra línea de gradle.properties: todas por gradle*")

    def test_release_con_todo_lo_demas_es_prosa_sigue_siendo_todas(self):
        # Atrapa: que la unión de CHANGELOG.md (lints) tape el release.
        d = modulo().clasificar(["CHANGELOG.md", ".release-please-manifest.json", "gradle.properties"],
                                version_cambiada=True)
        self.assertEqual(d["celdas"], TODAS)
        self.assertTrue(d["release"])


# AC-074.1
class TestVersionCambiada(unittest.TestCase):
    """Atrapa: confundir «gradle.properties cambió» con «version= cambió»."""

    VIEJO = ("# Library version.\n# x-release-please-start-version\nversion=2.28.0\n"
             "# x-release-please-end\norg.gradle.jvmargs=-Xmx2g\nndk.version=26.1\n")

    def test_iguales(self):
        self.assertFalse(modulo().version_cambiada(self.VIEJO, self.VIEJO))

    def test_version_subida(self):
        self.assertTrue(modulo().version_cambiada(self.VIEJO, self.VIEJO.replace("2.28.0", "2.29.0")))

    def test_otra_linea_cambiada_no_es_release(self):
        nuevo = self.VIEJO.replace("-Xmx2g", "-Xmx4g")
        self.assertFalse(modulo().version_cambiada(self.VIEJO, nuevo))
        nuevo = self.VIEJO + "kotlin.code.style=official\n"
        self.assertFalse(modulo().version_cambiada(self.VIEJO, nuevo))

    def test_un_comentario_cambiado_no_es_release(self):
        nuevo = self.VIEJO.replace("Library version.", "La version de la libreria.")
        self.assertFalse(modulo().version_cambiada(self.VIEJO, nuevo))

    def test_una_clave_que_termina_en_version_no_cuenta(self):
        # Atrapa: buscar «version=» como subcadena en vez de la línea `version=`.
        nuevo = self.VIEJO.replace("ndk.version=26.1", "ndk.version=27.0")
        self.assertFalse(modulo().version_cambiada(self.VIEJO, nuevo))

    def test_la_linea_movida_sin_cambiar_su_valor_no_es_release(self):
        nuevo = ("org.gradle.jvmargs=-Xmx2g\nndk.version=26.1\n"
                 "# x-release-please-start-version\nversion=2.28.0\n# x-release-please-end\n")
        self.assertFalse(modulo().version_cambiada(self.VIEJO, nuevo))

    def test_vacios(self):
        self.assertFalse(modulo().version_cambiada("", ""))

    def test_se_parsea_como_java_util_properties(self):
        # AC-074.1. Atrapa: mirar sólo `version=` al principio de línea. Gradle lee `version : x`,
        # `version x`, con blancos delante o alrededor del separador, y `version=1` y `version = 1` son lo mismo.
        m = modulo()
        base = "org.gradle.jvmargs=-Xmx2g\n"
        for linea in ("version : 2.0.0", "version 2.0.0", "version\t2.0.0", "  version=2.0.0",
                      "version   =   2.0.0", "version:2.0.0", "vers\\u0069on=2.0.0"):
            with self.subTest(linea=linea):
                self.assertTrue(m.version_cambiada(base, base + linea + "\n"), "una versión nueva es release")
                self.assertFalse(m.version_cambiada(base + linea + "\n", base + "version=2.0.0\n"),
                                 "misma versión, otra sintaxis")
        self.assertTrue(m.version_cambiada(base + "version : 1.0.0\n", base + "version : 1.0.1\n"))

    def test_comentarios_y_continuaciones(self):
        # AC-074.1. Atrapa: contar como `version` una línea comentada (`#`/`!`) o el valor partido en dos líneas.
        m = modulo()
        base = "a=1\nversion=1.0.0\n"
        self.assertFalse(m.version_cambiada(base, base + "# version=9.9.9\n! version=8.8.8\n"))
        self.assertTrue(m.version_cambiada(base, "a=1\nversion=1.0.\\\n   1\n"))
        self.assertFalse(m.version_cambiada(base, "a=1\nversion=1.0.\\\n   0\n"))

    def test_la_ultima_ocurrencia_gana_y_una_clave_duplicada_es_release(self):
        # AC-074.1. Atrapa: tomar la primera ocurrencia (Properties se queda con la última) o confiar
        # en cuál gana cuando hay dos: una clave duplicada en cualquier lado es release (fail-closed).
        m = modulo()
        self.assertTrue(m.version_cambiada("version=1.0.0\n", "version=1.0.0\nversion=2.0.0\n"))
        self.assertTrue(m.version_cambiada("version=1.0.0\nversion=2.0.0\n", "version=1.0.0\n"))
        self.assertTrue(m.version_cambiada("version=1.0.0\nversion=2.0.0\n", "version=1.0.0\nversion=2.0.0\n"),
                        "duplicada en los dos lados e igual: igual es release")
        self.assertTrue(m.version_cambiada("x=1\n", "x=1\nversion=1\nversion=1\n"))
        self.assertTrue(m.version_cambiada("version=2.0.0\nversion=1.0.0\n", "version=2.0.0\n"))
        self.assertEqual(m._version_de("version=1\nndk.version=3\nversion=2\n"), ("2", True))

    def test_solo_cortan_linea_cr_lf_y_crlf(self):
        # AC-074.1. Atrapa: `str.splitlines()`, que también corta en \x1c, \x1d, \x1e, \x85, \x0b, \x0c y \u2028:
        # java.util.Properties no, así que `a=1\x1cversion=2` es UNA propiedad (a = "1\x1cversion=2") y no hay `version`.
        m = modulo()
        for corte in ("\x1c", "\x1d", "\x1e", "\x85", "\x0b", "\u2028", "\u2029"):
            with self.subTest(corte=repr(corte)):
                self.assertEqual(m._propiedades("a=1%sversion=2\n" % corte), [("a", "1%sversion=2" % corte)])
                self.assertEqual(m._version_de("a=1%sversion=2\n" % corte), (None, False))
        for corte in ("\n", "\r", "\r\n"):
            with self.subTest(corte=repr(corte)):
                self.assertEqual(m._propiedades("a=1%sversion=2\n" % corte), [("a", "1"), ("version", "2")])


# AC-074.1
class TestUnSoloArchivoSoloStdlib(unittest.TestCase):
    """AC-074.1: «un solo archivo, sólo stdlib, para que la guarda cubra todo lo que el
    filtro importa». Atrapa: un `import` de un script hermano (p. ej. cpp_callgraph) o de
    un paquete de pip, que dejaria código fuera de la guarda y rompe el CI en frio."""

    def test_los_imports_son_stdlib(self):
        if not os.path.isfile(SCRIPT):
            self.fail("no existe el script a probar: %s" % SCRIPT)
        with open(SCRIPT, encoding="utf-8") as f:
            arbol = ast.parse(f.read(), SCRIPT)
        ajenos = []
        for n in ast.walk(arbol):
            if isinstance(n, ast.Import):
                ajenos += [a.name for a in n.names if a.name.split(".")[0] not in sys.stdlib_module_names]
            elif isinstance(n, ast.ImportFrom):
                if n.level or (n.module or "").split(".")[0] not in sys.stdlib_module_names:
                    ajenos.append("." * n.level + (n.module or ""))
        self.assertEqual(ajenos, [], "imports que no son de la stdlib")


# ----------------------------------------------------------------------------
# El CLI como subproceso.
# ----------------------------------------------------------------------------
# AC-074.1
class TestCliRutas(unittest.TestCase):
    """El modo `--rutas`: sin git; el contrato de salida."""

    def setUp(self):
        self.sin_git = os.path.realpath(tempfile.mkdtemp(prefix="wma-ag-sin-git."))
        self.addCleanup(shutil.rmtree, self.sin_git, True)

    def test_una_ruta_no_normalizada_es_error_de_uso(self):
        # AC-074.1. Atrapa: `./docs/tuner/accuracy_contract.md` clasificada como prosa (cae a `**/*.md`,
        # sólo lints) en vez de la regla de su ruta: el test de analysis no correría.
        for ruta in ("./docs/tuner/accuracy_contract.md", "docs/./x.md", "../x.md", "docs/../x.md",
                     "/docs/x.md", "docs//x.md", "docs/x.md/", ".", "..", ""):
            with self.subTest(ruta=ruta):
                rc, out, err = correr_cli(["--rutas", "docs/x.md", ruta], self.sin_git)
                self.assertEqual(rc, 2, out + err)
                self.assertEqual(out, "")
                self.assertIn(repr(ruta), err)
        rc, _, _ = correr_cli(["--rutas", "docs/x.md", ".github/x.yml", "a..b/c.kt"], self.sin_git)
        self.assertEqual(rc, 0)

    def test_json_trae_el_contrato_completo(self):
        d = json_de(self, 0, ["--rutas", "docs/x.md", "audio/src/commonMain/kotlin/A.kt", CPP],
                    self.sin_git)
        verificar_esquema(self, d, "rutas")
        self.assertEqual(d["estado"], "decidido")
        self.assertIsNone(d["motivo"])
        self.assertIsNone(d["merge_base"])
        self.assertFalse(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        e = por_ruta(d)
        self.assertEqual(set(e), {"docs/x.md", "audio/src/commonMain/kotlin/A.kt", CPP})
        self.assertEqual(e["docs/x.md"]["celdas"], LINTS)
        self.assertEqual(e["audio/src/commonMain/kotlin/A.kt"]["celdas"], celdas("lints", "build", "ios"))
        self.assertEqual(e[CPP]["celdas"], TODAS)
        self.assertEqual([e[r]["nativa"] for r in ("docs/x.md", "audio/src/commonMain/kotlin/A.kt", CPP)],
                         [False, False, True])

    def test_las_celdas_de_arriba_son_la_union_de_las_de_cada_ruta(self):
        d = json_de(self, 0, ["--rutas", "docs/x.md", "audio/src/commonMain/kotlin/A.kt"], self.sin_git)
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))

    def test_ruta_sin_regla_en_el_cli(self):
        d = json_de(self, 0, ["--rutas", "algo/raro.zzz"], self.sin_git)
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(por_ruta(d)["algo/raro.zzz"]["regla"], "sin regla")

    def test_release_solo_con_version_cambiada(self):
        # Atrapa: inferir el release del nombre del archivo, sin mirar `version=`.
        d = json_de(self, 0, ["--rutas", "gradle.properties"], self.sin_git)
        self.assertFalse(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        d = json_de(self, 0, ["--rutas", "gradle.properties", "--version-cambiada"], self.sin_git)
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)

    def test_formato_humano_es_el_default_y_no_sale_vacio(self):
        # Atrapa: una salida vacia, que el consumidor debe tratar como «todas».
        rc, out, err = correr_cli(["--rutas", "docs/x.md"], self.sin_git)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.strip())
        self.assertIn("lints", out)
        self.assertIn("docs/x.md", out)
        rc2, out2, _ = correr_cli(["--formato", "humano", "--rutas", "docs/x.md"], self.sin_git)
        self.assertEqual((rc2, out2), (rc, out))

    def test_nativa_por_rutas(self):
        # La columna nativa da el veredicto de touches-native; NO es «afecta a Linux».
        casos = [
            (CPP, 0), ("audio/src/main/cpp/dsp/tests/test_a.cpp", 0), ("audio/src/main/cpp/CMakeLists.txt", 0),
            ("harness/x/CMakeLists.txt", 0), ("a/b.cmake", 0), ("scripts/run-cpp-tests.sh", 0),
            ("scripts/gen-fuzz-seeds.py", 0), ("docs/tuner/accuracy_contract.md", 0),
            ("audio/src/main/cpp/CLAUDE.md", 1), (".github/workflows/x.yml", 1), (".github/local-gate.json", 1),
            ("gradle/libs.versions.toml", 1), ("audio/build.gradle.kts", 1), ("NOTICE", 1),
            ("scripts/check-dep-pins.py", 1), ("algo/sin/regla.zzz", 1), ("docs/x.md", 1),
            ("audio/src/commonMain/kotlin/A.kt", 1),
        ]
        for ruta, rc_esperado in casos:
            with self.subTest(ruta=ruta):
                rc, out, err = correr_cli(["--nativa", "--rutas", ruta], self.sin_git)
                self.assertEqual(rc, rc_esperado, "stdout=%r stderr=%r" % (out, err))
        rc, _, _ = correr_cli(["--nativa", "--rutas", "docs/x.md", "NOTICE", CPP], self.sin_git)
        self.assertEqual(rc, 0, "basta UNA ruta nativa entre varias")


# AC-074.1
class TestCliUso(unittest.TestCase):
    """rc 2 es de uso (argparse): no se confunde con indeterminado (3) ni con «no toca» (1)."""

    def setUp(self):
        self.cwd = os.path.realpath(tempfile.mkdtemp(prefix="wma-ag-uso."))
        self.addCleanup(shutil.rmtree, self.cwd, True)

    def test_uso_invalido_es_rc_2(self):
        for args in ([], ["--bogus"], ["--formato", "xml", "--rutas", "a"], ["--base"], ["--rutas"]):
            with self.subTest(args=args):
                rc, _, _ = correr_cli(args, self.cwd)
                self.assertEqual(rc, 2)


# AC-074.1
class TestCliRango(unittest.TestCase):
    """El modo CI: merge-base, --no-renames, borrados, rango vacío."""

    def setUp(self):
        self.r = bifurcado(self)

    def rango(self, *extra, rc=0):
        return json_de(self, rc, ["--base", "master", *extra], self.r.d)

    def test_el_rango_sale_del_merge_base_no_de_dos_puntos(self):
        # Atrapa: `git diff base head` (dos puntos): con master adelantado, la rama parece
        # tocar el C++ y el version= que cambio master (el PR 407 aparentaba ser release).
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        d = self.rango()
        verificar_esquema(self, d, "rango")
        self.assertEqual(d["estado"], "decidido")
        self.assertEqual(rutas_de(d), {"docs/y.md"})
        self.assertEqual(d["celdas"], LINTS)
        self.assertFalse(d["release"])
        self.assertTrue(len(d["merge_base"]) >= 7 and self.r.fork.startswith(d["merge_base"]),
                        "merge_base %r != %s" % (d["merge_base"], self.r.fork))

    def test_master_adelantado_con_version_distinta_no_es_release(self):
        # El caso del PR 407 en chico: master subio version=; la rama no la toco.
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        d = self.rango()
        self.assertFalse(d["release"])
        self.assertNotIn("gradle.properties", rutas_de(d))

    def test_la_rama_que_sube_la_version_es_release(self):
        self.r.escribir("gradle.properties", GP.replace("version=1.0.0", "version=1.0.1"))
        self.r.commit("release")
        d = self.rango()
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        self.assertIn("gradle.properties", rutas_de(d))

    def test_otra_linea_de_gradle_properties_son_todas_pero_no_release(self):
        self.r.escribir("gradle.properties", GP.replace("-Xmx1g", "-Xmx2g"))
        self.r.commit("jvmargs")
        d = self.rango()
        self.assertFalse(d["release"])
        self.assertEqual(d["celdas"], TODAS)

    def test_la_version_de_cualquier_gradle_properties_es_release(self):
        # AC-074.1. Atrapa: mirar sólo el gradle.properties de la raíz: Gradle lee también el de un
        # subproyecto, y un `version=` nuevo ahí cambia el artefacto sin que el filtro lo vea.
        self.r.escribir("audio/gradle.properties", "a=1\nversion=1.0.1\n")
        self.r.commit("sub")
        d = self.rango()
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(por_ruta(d)["audio/gradle.properties"]["regla"], modulo().REGLA_RELEASE)

    def test_otra_linea_de_un_gradle_properties_de_subproyecto_no_es_release(self):
        self.r.escribir("audio/gradle.properties", "a=1\n")
        self.r.commit("sub")
        self.r.escribir("audio/gradle.properties", "a=2\n")
        self.r.commit("sub2")
        self.assertFalse(self.rango()["release"])

    def test_la_version_se_compara_contra_el_merge_base_y_no_contra_la_base(self):
        # AC-074.1 (merge-base, no dos puntos). Atrapa: leer `version=` de la punta de master
        # cuando la rama SÍ toca gradle.properties: master subió la versión después de la
        # bifurcación y la rama sólo cambió jvmargs; con la base en vez del merge-base,
        # un PR común aparenta ser un release (el PR 407 con otra puerta de entrada).
        self.r.escribir("gradle.properties", GP.replace("-Xmx1g", "-Xmx2g"))
        self.r.commit("jvmargs")
        self.assertFalse(self.rango()["release"])

    def test_desde_un_subdirectorio_la_version_y_las_rutas_son_las_del_toplevel(self):
        # AC-074.1. Atrapa: `git ls-tree` es relativo al cwd; corrido desde docs/ no ve gradle.properties
        # y un PR de release da `release: false` (sólo las celdas de sus rutas: un release sin gates).
        self.r.escribir("gradle.properties", GP.replace("version=1.0.0", "version=1.0.1"))
        self.r.escribir("docs/y.md")
        self.r.commit("release")
        d = json_de(self, 0, ["--base", "master"], os.path.join(self.r.d, "docs"))
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(rutas_de(d), {"gradle.properties", "docs/y.md"})

    def test_head_explicito_es_el_que_se_mira(self):
        # Atrapa: ignorar --head y mirar siempre HEAD (y el árbol).
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        self.r.git("checkout", "-q", "master")
        d = json_de(self, 0, ["--base", "master", "--head", "etapa"], self.r.d)
        self.assertEqual(rutas_de(d), {"docs/y.md"})
        self.assertEqual(d["celdas"], LINTS)
        # sin --head, head es HEAD (= master = base): rango vacio
        d = self.rango()
        self.assertEqual(d["rutas"], [])

    def test_el_rango_no_mira_el_arbol_de_trabajo(self):
        # Atrapa: un diff contra el arbol que en el CI (checkout limpio) no pasaria, pero
        # que haria depender el veredicto de basura local.
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        self.r.escribir("audio/src/main/cpp/dsp/sin_commitear.cpp")
        self.r.escribir(KT, "cambio sin commitear\n")
        d = self.rango()
        self.assertEqual(rutas_de(d), {"docs/y.md"})

    def test_un_rename_cuenta_los_dos_lados(self):
        # Atrapa: sacar --no-renames: `--name-only` mostraria sólo el nombre nuevo y el
        # Kotlin de commonMain que se fue (build, ios) no se contaria.
        self.r.git("mv", KT, "docs/A.kt.txt")
        self.r.commit("mv")
        d = self.rango()
        self.assertEqual(rutas_de(d), {KT, "docs/A.kt.txt"})
        self.assertEqual(por_ruta(d)[KT]["celdas"], celdas("lints", "build", "ios"))
        self.assertEqual(por_ruta(d)["docs/A.kt.txt"]["celdas"], LINTS)
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))

    def test_un_rename_que_saca_un_cpp_del_arbol_nativo_son_todas(self):
        self.r.git("mv", CPP, "docs/a.cpp.txt")
        self.r.commit("mv")
        d = self.rango()
        self.assertEqual(rutas_de(d), {CPP, "docs/a.cpp.txt"})
        self.assertEqual(d["celdas"], TODAS)
        self.assertTrue(por_ruta(d)[CPP]["nativa"])

    def test_un_borrado_cuenta(self):
        # Atrapa: --diff-filter=AM (un borrado de C++ cambia el build igual).
        self.r.git("rm", "-q", CPP)
        self.r.commit("rm")
        d = self.rango()
        self.assertEqual(rutas_de(d), {CPP})
        self.assertEqual(d["celdas"], TODAS)
        self.r.git("rm", "-q", KT)
        self.r.commit("rm kt")
        d = self.rango()
        self.assertEqual(por_ruta(d)[KT]["celdas"], celdas("lints", "build", "ios"))

    def test_altas_modificaciones_y_borrados_juntos(self):
        self.r.escribir("docs/nuevo.md")
        self.r.escribir(KT, "modificado\n")
        self.r.git("rm", "-q", "docs/x.md")
        self.r.commit("mezcla")
        d = self.rango()
        self.assertEqual(rutas_de(d), {"docs/nuevo.md", KT, "docs/x.md"})
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))

    def test_ruta_sin_regla_en_el_rango_son_todas_y_lo_dice(self):
        self.r.escribir("algo/raro.zzz")
        self.r.commit("raro")
        d = self.rango()
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(por_ruta(d)["algo/raro.zzz"]["regla"], "sin regla")

    def test_rango_vacio_no_es_salida_invalida(self):
        # Atrapa: confundir «sin cambios» (sólo lints, rc 0) con «salida vacia/invalida»
        # (todas): la tercera distinción de AC-074.1.
        d = self.rango()
        verificar_esquema(self, d, "rango")
        self.assertEqual(d["estado"], "decidido")
        self.assertIsNone(d["motivo"])
        self.assertEqual(d["rutas"], [])
        self.assertEqual(d["celdas"], ["lints"])
        self.assertFalse(d["release"])
        self.assertTrue(self.r.fork.startswith(d["merge_base"]))
        rc, out, err = correr_cli(["--base", "master"], self.r.d)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out.strip(), "el rango vacio imprime igual (una salida vacia significa «todas»)")
        self.assertIn("lints", out)

    def test_rango_vacio_con_base_igual_a_head(self):
        d = json_de(self, 0, ["--base", "etapa"], self.r.d)
        self.assertEqual((d["estado"], d["rutas"], d["celdas"]), ("decidido", [], ["lints"]))

    def test_nativa_en_el_rango(self):
        rc, _, err = correr_cli(["--nativa", "--base", "master"], self.r.d)
        self.assertEqual(rc, 1, "master toco C++ despues de la bifurcacion; la rama no: " + err)
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        self.assertEqual(correr_cli(["--nativa", "--base", "master"], self.r.d)[0], 1)
        self.r.escribir("audio/src/main/cpp/dsp/b.cpp")
        self.r.commit("cpp")
        self.assertEqual(correr_cli(["--nativa", "--base", "master"], self.r.d)[0], 0)


# AC-074.1
class TestCliArbol(unittest.TestCase):
    """El modo de touches-native: merge-base contra el árbol de trabajo + índice +
    sin commitear + untracked no ignorados, desde el toplevel."""

    def setUp(self):
        self.r = bifurcado(self)

    def arbol(self, cwd=None, rc=0):
        return json_de(self, rc, ["--arbol", "--base", "master"], cwd or self.r.d)

    def test_arbol_limpio_es_vacio(self):
        d = self.arbol()
        verificar_esquema(self, d, "arbol")
        self.assertEqual((d["estado"], d["rutas"], d["celdas"]), ("decidido", [], ["lints"]))
        self.assertTrue(self.r.fork.startswith(d["merge_base"]))

    def test_cambio_sin_commitear_y_contra_el_merge_base(self):
        # Atrapa: comparar contra la punta de master (veria el C++ y el version= que master
        # cambio) o ignorar el arbol.
        self.r.escribir(KT, "cambio\n")
        d = self.arbol()
        self.assertEqual(rutas_de(d), {KT})
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))
        self.assertFalse(d["release"])

    def test_cambio_en_el_indice(self):
        self.r.escribir(CPP, "cambio en el indice\n")
        self.r.git("add", "-A")
        d = self.arbol()
        self.assertEqual(rutas_de(d), {CPP})
        self.assertEqual(d["celdas"], TODAS)

    def test_un_archivo_oculto_al_indice_es_indeterminado_con_su_ruta(self):
        # AC-074.1. Atrapa: un `skip-worktree` o `assume-unchanged` hace que `git diff` no vea el cambio
        # (un C++ editado oculto daría «no toca» y se saltearían los sanitizers): el árbol no se puede
        # decidir, rc 3 (también con --nativa) y el motivo nombra la ruta. El modo rango no mira el índice.
        for bandera in ("--skip-worktree", "--assume-unchanged"):
            with self.subTest(bandera=bandera):
                self.setUp()
                self.r.git("update-index", bandera, CPP)
                self.r.escribir(CPP, "cambio oculto\n")
                d = json_de(self, 3, ["--arbol", "--base", "master"], self.r.d)
                self.assertEqual((d["estado"], d["modo"], d["celdas"]), ("indeterminado", "arbol", TODAS))
                self.assertIn(CPP, d["motivo"])
                self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "master"], self.r.d)[0], 3)
                self.assertEqual(json_de(self, 0, ["--base", "master"], self.r.d)["estado"], "decidido")

    def test_untracked_no_ignorado_cuenta(self):
        # Atrapa: el mutante «modo árbol sin untracked».
        self.r.escribir("audio/src/main/cpp/dsp/nuevo.h")
        d = self.arbol()
        self.assertEqual(rutas_de(d), {"audio/src/main/cpp/dsp/nuevo.h"})
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "master"], self.r.d)[0], 0)

    def test_ignorado_no_cuenta(self):
        # Atrapa: `git status`/`add -A` en vez de `ls-files --exclude-standard`.
        self.r.escribir("audio/src/main/cpp/dsp/salida.log")
        d = self.arbol()
        self.assertEqual(d["rutas"], [])
        self.assertEqual(d["celdas"], ["lints"])
        self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "master"], self.r.d)[0], 1)

    def test_borrado_sin_commitear_cuenta(self):
        os.remove(os.path.join(self.r.d, CPP))
        d = self.arbol()
        self.assertEqual(rutas_de(d), {CPP})
        self.assertEqual(d["celdas"], TODAS)

    def test_rename_en_el_indice_cuenta_los_dos_lados(self):
        self.r.git("mv", KT, "docs/A.kt.txt")
        d = self.arbol()
        self.assertEqual(rutas_de(d), {KT, "docs/A.kt.txt"})
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))

    def test_la_version_del_arbol_se_compara_contra_el_merge_base(self):
        # AC-074.1. Atrapa: comparar `version=` del árbol contra la punta de master (que subió
        # la versión) cuando el cambio sin commitear es otra línea de gradle.properties.
        self.r.escribir("gradle.properties", GP.replace("-Xmx1g", "-Xmx2g"))
        d = self.arbol()
        self.assertEqual(rutas_de(d), {"gradle.properties"})
        self.assertFalse(d["release"])
        self.r.escribir("gradle.properties", GP.replace("version=1.0.0", "version=1.0.1"))
        self.assertTrue(self.arbol()["release"])

    def test_la_version_de_cualquier_gradle_properties_del_arbol_es_release(self):
        # AC-074.1. Atrapa: mirar sólo la raíz también en modo árbol.
        self.r.escribir("audio/gradle.properties", "version=1.0.1\n")
        d = self.arbol()
        self.assertTrue(d["release"])
        self.assertEqual(d["celdas"], TODAS)

    def test_un_cambio_staged_y_revertido_en_el_arbol_se_sigue_viendo(self):
        # AC-074.1 (D31). Atrapa: `git diff <mb>` sin --cached no ve lo que está sólo en el índice: el
        # árbol de trabajo vuelve a ser el de la base pero el índice (lo que un `git commit` se llevaría)
        # todavía tiene el C++ cambiado. El filtro es un superconjunto de lo que compila el gate.
        with open(os.path.join(self.r.d, CPP), encoding="utf-8") as f:
            original = f.read()
        self.r.escribir(CPP, "cambio staged\n")
        self.r.git("add", CPP)
        self.r.escribir(CPP, original)
        self.assertEqual(self.r.git("diff", "--name-only", "HEAD"), "", "el árbol de trabajo es el de la base")
        self.assertEqual(self.r.git("diff", "--name-only", "--cached", "HEAD"), CPP)
        d = self.arbol()
        self.assertEqual(rutas_de(d), {CPP})
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "master"], self.r.d)[0], 0)

    def test_una_version_staged_y_revertida_en_el_arbol_sigue_siendo_release(self):
        # AC-074.1 (D31). Atrapa: leer `version=` sólo del árbol de trabajo cuando el índice la cambió.
        self.r.escribir("gradle.properties", GP.replace("version=1.0.0", "version=1.0.1"))
        self.r.git("add", "gradle.properties")
        self.r.escribir("gradle.properties", GP)
        self.assertEqual(self.r.git("diff", "--name-only", "--cached", "HEAD"), "gradle.properties")
        self.assertTrue(self.arbol()["release"])

    def test_commits_de_la_rama_mas_arbol(self):
        self.r.escribir("docs/y.md")
        self.r.commit("doc")
        self.r.escribir(KT, "sin commitear\n")
        self.r.escribir("audio/src/iosTest/kotlin/Nuevo.kt")
        d = self.arbol()
        self.assertEqual(rutas_de(d), {"docs/y.md", KT, "audio/src/iosTest/kotlin/Nuevo.kt"})
        self.assertEqual(d["celdas"], celdas("lints", "build", "ios"))

    def test_desde_un_subdirectorio_las_rutas_son_del_toplevel(self):
        # Atrapa: `ls-files --others` es relativo al cwd y sólo baja de él: desde docs/sub
        # un .cpp nuevo de otro lado se perdia (un «no toca» falso).
        self.r.escribir("audio/src/main/cpp/dsp/nuevo b.cpp")
        self.r.escribir("docs/sub/n.md")
        self.r.escribir(KT, "cambio\n")
        sub = os.path.join(self.r.d, "docs", "sub")
        d = self.arbol(cwd=sub)
        self.assertEqual(rutas_de(d), {"audio/src/main/cpp/dsp/nuevo b.cpp", "docs/sub/n.md", KT})
        self.assertEqual(d["celdas"], TODAS)
        self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "master"], sub)[0], 0)

    def test_nombres_raros_sin_escapar(self):
        # Atrapa: la salida de git sin -z (comillas y escapes en el nombre).
        raros = ['audio/src/main/cpp/dsp/con"comilla.cpp', "audio/src/main/cpp/dsp/con espacio.cpp"]
        for n in raros:
            self.r.escribir(n)
        d = self.arbol()
        self.assertEqual(rutas_de(d), set(raros))

    def test_la_salida_humana_no_deja_inyectar_lineas(self):
        # AC-074.1. Atrapa: imprimir la ruta cruda: un archivo untracked con `\n` en el nombre fabrica una
        # línea `celdas: lints` (o el `no toca código nativo` que touches-native.sh lee como veredicto).
        self.r.escribir("audio/src/main/cpp/dsp/a\nno toca código nativo")
        self.r.escribir("docs/x\ncontrol\x1b[2Jceldas: lints.md")
        rc, out, _ = correr_cli(["--arbol", "--base", "master"], self.r.d)
        self.assertEqual(rc, 0)
        lineas = out.splitlines()
        self.assertEqual([l for l in lineas if l.startswith("celdas:")], ["celdas: " + " ".join(TODAS)])
        self.assertEqual(out.count("\x1b"), 0)
        self.assertIn("a\\nno toca código nativo", out)
        rc, out, _ = correr_cli(["--nativa", "--arbol", "--base", "master"], self.r.d)
        self.assertEqual(rc, 0)
        lineas = out.splitlines()
        self.assertNotIn("no toca código nativo", lineas, "la línea que touches-native.sh lee como «no toca» no se inyecta")
        self.assertEqual(sum(l.startswith("toca código nativo (") for l in lineas), 1)
        self.assertEqual(out.count("\x1b"), 0)
        self.assertIn("\\x1b", out)

    def test_una_salida_que_no_se_puede_escribir_es_3_nunca_0_ni_1(self):
        # AC-074.1. Atrapa: la escritura fuera del try: con stdout ASCII y una ruta no-ASCII Python
        # revienta con un traceback y rc 1, que touches-native.sh entiende como «no toca».
        self.r.escribir("audio/src/main/cpp/dsp/ñandú.cpp")
        ascii_ = {"PYTHONIOENCODING": "ascii"}
        for extra in ([], ["--nativa"], ["--formato", "json"], ["--nativa", "--formato", "json"]):
            with self.subTest(extra=extra):
                rc, out, err = correr_cli(["--arbol", "--base", "master", *extra], self.r.d, ascii_)
                self.assertEqual(rc, 3, "stdout=%r stderr=%r" % (out, err))
                self.assertEqual(out, "")
                self.assertIn("no se pudo escribir", err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(correr_cli(["--arbol", "--base", "master", *extra], self.r.d)[0],
                                 0, "sin la codificación rota, rc 0")

        # AC-074.1. Atrapa: `--nativa ... >&-`: sys.stdout es None, `.write` lanza AttributeError, el
        # traceback sale con rc 1 y touches-native.sh lo lee como «no toca código nativo».
        for args in (["--nativa", "--rutas", "audio/src/main/cpp/dsp/x.cpp"],
                     ["--nativa", "--rutas", "docs/x.md"],
                     ["--rutas", "docs/x.md"],
                     ["--formato", "json", "--rutas", "docs/x.md"],
                     ["--nativa", "--arbol", "--base", "master"]):
            with self.subTest(args=args):
                rc, err = correr_cli_sin_stdout(args, self.r.d)
                self.assertEqual(rc, 3, err)
                self.assertIn("no se pudo escribir", err)
                self.assertNotIn("Traceback", err)

    def test_una_excepcion_inesperada_es_3_nunca_0_ni_1(self):
        # AC-074.1. Atrapa: un fallo propio fuera de los try (aquí, la vista humana de las rutas)
        # que termina con el rc 1 del traceback no atrapado.
        codigo = ("import importlib.util, sys\n"
                  "s = importlib.util.spec_from_file_location('ag', %r)\nm = importlib.util.module_from_spec(s)\n"
                  "s.loader.exec_module(m)\n"
                  "def roto(r): raise RuntimeError('boom')\nm.humano = roto\n"
                  "sys.exit(m.main(['--rutas', 'docs/x.md']))\n" % SCRIPT)
        p = subprocess.run([sys.executable, "-c", codigo], cwd=self.r.d, env=_env(), capture_output=True, text=True)
        self.assertEqual(p.returncode, 3, p.stderr)
        self.assertIn("RuntimeError", p.stderr)

    def test_nativa_en_el_arbol(self):
        base = ["--nativa", "--arbol", "--base", "master"]
        self.assertEqual(correr_cli(base, self.r.d)[0], 1)
        self.r.escribir("docs/y.md")
        self.r.escribir(".github/workflows/x.yml")
        self.assertEqual(correr_cli(base, self.r.d)[0], 1, ".github no paga sanitizers locales")
        self.r.escribir("docs/tuner/accuracy_contract.md", "otro\n")
        self.assertEqual(correr_cli(base, self.r.d)[0], 0)


# AC-074.1
class TestIndeterminado(unittest.TestCase):
    """Las tres distinciones: `indeterminado` tiene rc propio (3) y nunca es «ninguna»."""

    def setUp(self):
        self.r = bifurcado(self)
        # una rama sin ancestro comun con master
        vacio = subprocess.run(["git", "mktree"], cwd=self.r.d, env=_env(), input="",
                               capture_output=True, text=True).stdout.strip()
        huerfano = self.r.git("commit-tree", vacio, "-m", "huerfano")
        self.r.git("branch", "huerfana", huerfano)

    def verificar(self, d):
        verificar_esquema(self, d)
        self.assertEqual(d["estado"], "indeterminado")
        self.assertIsInstance(d["motivo"], str)
        self.assertTrue(d["motivo"].strip(), "el motivo dice por que no se pudo decidir")
        self.assertEqual(d["celdas"], TODAS, "indeterminado = las ocho, nunca «ninguna»")
        self.assertIsNone(d["merge_base"])

    def test_base_inexistente(self):
        d = json_de(self, 3, ["--base", "no-existe-esta-ref"], self.r.d)
        self.verificar(d)
        self.assertEqual(d["modo"], "rango")

    def test_base_inexistente_en_humano_dice_indeterminado_y_las_ocho(self):
        rc, out, err = correr_cli(["--base", "no-existe-esta-ref"], self.r.d)
        self.assertEqual(rc, 3, err)
        self.assertIn("indeterminado", out.lower())
        for c in ORDEN:
            self.assertIn(c, out)

    def test_head_inexistente(self):
        self.verificar(json_de(self, 3, ["--base", "master", "--head", "no-existe"], self.r.d))

    def test_sin_merge_base(self):
        # Atrapa: caer al diff directo (o a vacio) cuando no hay ancestro comun.
        self.verificar(json_de(self, 3, ["--base", "huerfana"], self.r.d))
        self.verificar(json_de(self, 3, ["--arbol", "--base", "huerfana"], self.r.d))

    def test_arbol_con_base_inexistente(self):
        d = json_de(self, 3, ["--arbol", "--base", "no-existe-esta-ref"], self.r.d)
        self.verificar(d)
        self.assertEqual(d["modo"], "arbol")

    def test_nativa_indeterminada_es_3_nunca_1(self):
        # Atrapa: el indeterminado degradado a «no toca» (se saltearian los sanitizers).
        self.assertEqual(correr_cli(["--nativa", "--base", "no-existe-esta-ref"], self.r.d)[0], 3)
        self.assertEqual(correr_cli(["--nativa", "--arbol", "--base", "no-existe-esta-ref"], self.r.d)[0], 3)
        self.assertEqual(correr_cli(["--nativa", "--base", "huerfana"], self.r.d)[0], 3)

    def test_fuera_de_un_repo_git(self):
        sin_git = os.path.realpath(tempfile.mkdtemp(prefix="wma-ag-sin-git."))
        self.addCleanup(shutil.rmtree, sin_git, True)
        self.verificar(json_de(self, 3, ["--base", "master"], sin_git))
        self.verificar(json_de(self, 3, ["--arbol", "--base", "master"], sin_git))

    def test_git_que_no_esta_o_falla(self):
        # Atrapa: un traceback (rc 1, salida vacia) cuando git no se puede ejecutar: lo
        # unico que dice «todas» es el rc 3 con las ocho celdas.
        vacio = os.path.realpath(tempfile.mkdtemp(prefix="wma-ag-sin-bin."))
        self.addCleanup(shutil.rmtree, vacio, True)
        d = json_de(self, 3, ["--base", "master"], self.r.d, env_extra={"PATH": vacio})
        self.verificar(d)
        self.assertEqual(correr_cli(["--nativa", "--base", "master"], self.r.d, {"PATH": vacio})[0], 3)


# ----------------------------------------------------------------------------
# AC-074.13: el banco de PR reales.
# ----------------------------------------------------------------------------
PR_DEL_BANCO = (set(range(396, 428)) - {423, 424}) | {442, 447}   # 30 mergeados + 2 posteriores
CELDAS_DEL_BANCO = {
    427: LINTS,
    404: celdas("lints", "build", "ios"), 396: celdas("lints", "build", "ios"),
}
for _n in (418, 416, 413, 411, 409, 406, 400):
    CELDAS_DEL_BANCO[_n] = TODAS
for _n in (426, 425, 422, 421, 417, 415, 412, 410, 407, 405, 403, 402, 401, 398, 397,
           408, 420, 419, 399, 414, 447, 442):
    CELDAS_DEL_BANCO[_n] = TODAS
RELEASES = {418, 416, 413, 411, 409, 406, 400}


def cargar_banco():
    with open(BANCO, encoding="utf-8") as f:
        return json.load(f)


def texto_version(linea):
    return "# x-release-please-start-version\n%s\n# x-release-please-end\norg.gradle.jvmargs=-Xmx1g\n" % linea


# AC-074.13
class TestBanco(unittest.TestCase):
    """Los 30 PR mergeados de 396 a 427 más 447 y 442, con las listas de archivos y las
    líneas `version=` capturadas del historial real (sin red). Atrapa: una regla que se
    ensancha o se angosta, un release que no se ve, un PR que baja de celdas sin que
    nadie lo mire. Las celdas esperadas son las de la tabla «Banco» de la spec: no se
    ajustan a lo que da el script."""

    @classmethod
    def setUpClass(cls):
        cls.banco = cargar_banco()
        cls.prs = {p["pr"]: p for p in cls.banco["prs"]}

    def test_el_banco_tiene_exactamente_los_pr_de_la_spec(self):
        # Atrapa: sacar del dato un PR incomodo para que el banco dé verde.
        self.assertEqual(set(self.prs), PR_DEL_BANCO)
        self.assertEqual(len(self.banco["prs"]), 32)
        self.assertEqual(set(CELDAS_DEL_BANCO), PR_DEL_BANCO, "cada PR del banco tiene su fila esperada")
        self.assertTrue(self.banco["captura"].strip(), "el banco guarda el comando de captura")

    def test_cada_pr_trae_su_captura_completa(self):
        for n, p in self.prs.items():
            with self.subTest(pr=n):
                self.assertTrue(p["archivos"], "un PR mergeado cambia al menos un archivo")
                self.assertEqual(len(p["archivos"]), len(set(p["archivos"])))
                for k in ("merge", "base", "head", "primer_padre"):
                    self.assertRegex(p[k], r"^[0-9a-f]{40}$")
                for k in ("version_mb", "version_head", "version_primer_padre"):
                    self.assertRegex(p[k], r"^version=\S+$")
                self.assertEqual(p["celdas"], CELDAS_DEL_BANCO[n], "el JSON y la spec dicen lo mismo")
                self.assertEqual(p["release"], n in RELEASES)

    def test_las_celdas_de_cada_pr(self):
        # AC-074.13: cada fila del banco.
        m = modulo()
        for n in sorted(self.prs):
            p = self.prs[n]
            with self.subTest(pr=n):
                vc = m.version_cambiada(texto_version(p["version_mb"]), texto_version(p["version_head"]))
                d = m.clasificar(p["archivos"], version_cambiada=vc)
                self.assertEqual(d["estado"], "decidido")
                self.assertEqual(d["celdas"], CELDAS_DEL_BANCO[n])
                self.assertEqual(d["release"], n in RELEASES)

    def test_las_celdas_de_cada_pr_por_el_cli(self):
        # La misma fila, por el camino que usa el CI (subproceso, --rutas).
        cwd = os.path.realpath(tempfile.mkdtemp(prefix="wma-ag-banco."))
        self.addCleanup(shutil.rmtree, cwd, True)
        for n in sorted(self.prs):
            p = self.prs[n]
            with self.subTest(pr=n):
                extra = ["--version-cambiada"] if n in RELEASES else []
                d = json_de(self, 0, [*extra, "--rutas", *p["archivos"]], cwd)
                self.assertEqual(d["celdas"], CELDAS_DEL_BANCO[n])
                self.assertEqual(d["release"], n in RELEASES)
                self.assertEqual(rutas_de(d), set(p["archivos"]))

    def test_los_release_son_los_que_cambian_version_y_ningun_otro(self):
        # Atrapa: un release que no se detecta (sale sin «sin pendientes») o un PR común
        # que se detecta como release (pide las ocho celdas atestadas).
        m = modulo()
        for n, p in sorted(self.prs.items()):
            with self.subTest(pr=n):
                vc = m.version_cambiada(texto_version(p["version_mb"]), texto_version(p["version_head"]))
                self.assertEqual(vc, n in RELEASES)
                self.assertEqual("gradle.properties" in p["archivos"], n in RELEASES)

    def test_407_no_es_release_pero_con_dos_puntos_lo_seria(self):
        # AC-074.1: «con dos puntos, el PR 407 aparenta ser un release». Con el merge-base
        # las líneas version= son iguales; contra la punta de master (M^1) cambian.
        m = modulo()
        p = self.prs[407]
        self.assertFalse(m.version_cambiada(texto_version(p["version_mb"]), texto_version(p["version_head"])))
        self.assertTrue(m.version_cambiada(texto_version(p["version_primer_padre"]),
                                           texto_version(p["version_head"])),
                        "dato: M^1 de 407 tiene otra version=, por eso el diff de dos puntos miente")
        self.assertNotEqual(p["version_mb"], p["version_primer_padre"])
        self.assertFalse(m.clasificar(p["archivos"], version_cambiada=False)["release"])


# ----------------------------------------------------------------------------
# La auditoría (--auditar). Todo es falso: un repo git descartable, build dirs con
# `fake-deps.txt` / `fake-inputs.txt`, un `ninja` falso en el PATH y un `gradlew`
# falso en la raíz. Los mínimos son los REALES del script: el fixture los cumple con
# margen y cada test rompe UNA cosa.
# ----------------------------------------------------------------------------
N_AUD = 400
PREFIJO_BREW = "x86_64-w64-mingw32"        # DEFAULT_PREFIX de scripts/windows-cross/check.py, sin el guion final
PREFIJO_CONTENEDOR = "x86_64-w64-mingw32ucrt"
# Lo que ctest registra en el build dir falso; el nombre largo es el que el kernel trunca a MAXCOMLEN (16).
EJECUTABLES_DE_TEST = ("core_tests", "effects_tests", "libusb_backend_lifetime_tests")
CPP_DIR = "audio/src/main/cpp/dsp"
NINJA_FALSO = """#!/bin/sh
# ninja -C DIR -t deps | ninja -C DIR -t inputs all
d="$2"; t="$4"
if [ -f "$d/fake-rc" ]; then echo "boom de ninja" >&2; exit "$(cat "$d/fake-rc")"; fi
cat "$d/fake-$t.txt"
"""
CTEST_FALSO = """#!/bin/sh
# ctest --test-dir DIR --show-only=json-v1
d="$2"
cat "$d/fake-ctest.json"
if [ -f "$d/fake-ctest-rc" ]; then echo "boom de ctest" >&2; exit "$(cat "$d/fake-ctest-rc")"; fi
"""
GRADLEW_FALSO = """#!/bin/sh
d="$(dirname "$0")"
if [ -f "$d/.fake-gradle-rc" ]; then echo "boom de gradle" >&2; exit "$(cat "$d/.fake-gradle-rc")"; fi
cat "$d/.fake-gradle-$WMA_AUDITAR_TAREA.txt"
"""


class Auditoria:
    """Un repo con N_AUD .cpp y N_AUD .h trackeados y los build dirs falsos de las 4 celdas."""

    def __init__(self, test):
        self.m = modulo()
        self.r = Repo(test)
        self.d = self.r.d
        for i in range(N_AUD):
            self.r.escribir("%s/f%03d.cpp" % (CPP_DIR, i), "int f%d;\n" % i)
            self.r.escribir("%s/h%03d.h" % (CPP_DIR, i), "int h%d;\n" % i)
        for extra in ("NOTAS.md", "OTRO.txt", "tests/t.cpp", "tests/testdata/x.bin"):
            self.r.escribir("%s/%s" % (CPP_DIR, extra))
        self.r.escribir("scripts/windows-cross/check.py", 'DEFAULT_PREFIX = "%s-"\n' % PREFIJO_BREW)
        self.r.commit("fixture")
        self.cpps = ["%s/f%03d.cpp" % (CPP_DIR, i) for i in range(N_AUD)]
        self.hdrs = ["%s/h%03d.h" % (CPP_DIR, i) for i in range(N_AUD)]
        self.bin = tempfile.mkdtemp(prefix="wma-ag-bin.")
        test.addCleanup(shutil.rmtree, self.bin, True)
        self.fake("ninja", NINJA_FALSO, self.bin)
        self.fake("ctest", CTEST_FALSO, self.bin)
        self.fake("gradlew", GRADLEW_FALSO, self.d)
        for tarea in ("buildHostJniLib", "buildIosNativeLib"):
            self.escribir_gradle(tarea, self.cpps + self.hdrs)
        self.dirs = {c: self.construir(c) for c in modulo().CELDAS_AUDITADAS}

    @staticmethod
    def fake(nombre, texto, donde):
        ruta = os.path.join(donde, nombre)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(texto)
        os.chmod(ruta, 0o755)

    def escribir_gradle(self, tarea, rutas):
        with open(os.path.join(self.d, ".fake-gradle-%s.txt" % tarea), "w", encoding="utf-8") as f:
            f.write("".join("WMA-INPUT %s\n" % os.path.join(self.d, r) for r in rutas))

    def construir(self, celda, prefijo=PREFIJO_BREW):
        dirs = []
        for _n, patron, min_dirs, _m in self.m.AUDITORIA[celda]["carpetas"]:
            for i in range(max(min_dirs, 1)):
                d = os.path.join(self.d, patron.replace("{prefijo}", prefijo).replace("*", "x%d" % i))
                os.makedirs(d)
                for f, t in (("build.ninja", ""), (".ninja_deps", "x")):
                    with open(os.path.join(d, f), "w") as h:
                        h.write(t)
                self.poner(d, "deps", self.hdrs)
                self.poner(d, "inputs", self.cpps)
                self.registrar(d, EJECUTABLES_DE_TEST)
                dirs.append(d)
        return dirs

    @staticmethod
    def registrar(d, nombres, fuera=(), pre_test=False, de_otro=()):
        """Lo que `ctest --show-only=json-v1` va a decir en `d`: un test por ejecutable de `nombres` (en `d`) y
        uno por cada comando de `fuera` (rutas absolutas). Con `pre_test`, la forma real de
        `gtest_discover_tests` en PRE_TEST: `cmake -D TEST_EXECUTABLE=<ruta> ... -P LaunchTest.cmake`; `de_otro`
        son ejecutables de fuera del build dir registrados de esa forma."""
        if pre_test:
            cmds = [["/usr/bin/cmake", "-D", "TEST_EXECUTABLE=%s" % e, "-D", "TEST_EXECUTOR=", "-D", "TEST_FILTER=S.C",
                     "-P", "LaunchTest.cmake"] for e in [os.path.join(d, n) for n in nombres] + list(de_otro)]
            cmds += [[c, "-P", "x.cmake"] for c in fuera]
        else:
            cmds = [[os.path.join(d, n), "--gtest_filter=Suite.Caso"] for n in nombres] + [[c, "-P", "x.cmake"] for c in fuera]
        with open(os.path.join(d, "fake-ctest.json"), "w", encoding="utf-8") as f:
            json.dump({"kind": "ctestInfo", "tests": [{"name": "t%d" % i, "command": c} for i, c in enumerate(cmds)]}, f)

    def poner(self, d, herramienta, rutas):
        """Lo que `ninja -t deps|inputs` va a decir en la carpeta `d` (rutas desde la raíz)."""
        rel = [os.path.relpath(os.path.join(self.d, r), d) for r in rutas]
        if herramienta == "deps":
            texto = "obj/a.o: #deps %d, deps mtime 1 (VALID)\n%s\n" % (len(rel), "".join("    %s\n" % r for r in rel))
        else:
            texto = "".join(r + "\n" for r in rel)
        with open(os.path.join(d, "fake-%s.txt" % herramienta), "w", encoding="utf-8") as f:
            f.write(texto)

    def traza(self, extra=(), rc=0, comando="bash scripts/run-cpp-tests.sh", raiz=None, nombre="traza.txt",
              tests="2481", arbol=True, de_test=320):
        """`arbol`: True = la huella del árbol de ahora; None = sin la línea; un texto = esa huella."""
        ruta = os.path.join(self.bin, nombre)
        if arbol is True:
            arbol = self.m.huella_arbol(self.d)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write("# wma-traza 1\n# raiz: %s\n" % (raiz or self.d))
            if arbol is not None:
                f.write("# arbol: %s\n" % arbol)
            f.write("# comando: %s\n# rc: %s\n" % (comando, rc))
            if tests is not None:
                f.write("# tests: %s\n" % tests)
            for i, r in enumerate(self.cpps[:320]):  # `de_test` lecturas de un ejecutable de test, el resto del intérprete
                f.write("%s/%s\t%s\n" % (self.d, r, "core_tests" if i < de_test else "Python"))
            for r, procs in extra:
                f.write("%s/%s\t%s\n" % (self.d, r, procs))
        return ruta

    def auditar(self, celda, *extra, rc=0, test=None, entorno=None):
        # vacío = sin definir: el caso no hereda el WMA_CROSS_PREFIX de la máquina que lo corre (el contenedor lo exporta)
        env = {"PATH": self.bin + os.pathsep + os.environ.get("PATH", ""), "WMA_CROSS_PREFIX": "", "WMA_CROSS_BUILD_DIR": ""}
        env.update(entorno or {})
        d = json_de(test, rc, ["--auditar", celda, "--raiz", self.d, *extra], self.d, env)
        return d

    @staticmethod
    def tipos(d):
        return {x["tipo"] for x in d["rojos"]}


RC_TRAZA_SIN_LECTURAS = 1  # un comando que no leyó nada bajo la raíz: la traza vacía es rojo


# AC-074.2
class TestAuditoria(unittest.TestCase):
    """AC-074.2: «comprobar las exclusiones contra los inputs reales». Cada test rompe UNA cosa del
    fixture sano y dice qué bug plausible atrapa."""

    def setUp(self):
        self.a = Auditoria(self)

    def aud(self, celda, *extra, rc=0, entorno=None):
        return self.a.auditar(celda, *extra, rc=rc, test=self, entorno=entorno)

    def rojo(self, celda, tipo, *extra, entorno=None):
        d = self.aud(celda, *extra, rc=1, entorno=entorno)
        self.assertEqual(d["estado"], "rojo")
        self.assertIn(tipo, self.a.tipos(d), d["rojos"])
        return d

    def test_el_caso_sano_es_verde_en_cada_celda_y_en_todas(self):
        # Atrapa: un fixture o una auditoría que da rojo sin motivo (todos los demás tests lo suponen).
        for c in self.a.m.CELDAS_AUDITADAS:
            with self.subTest(celda=c):
                d = self.aud(c, *(["--traza", self.a.traza()] if c == "cpp-tests-macos" else []))
                self.assertEqual((d["estado"], d["rojos"]), ("verde", []))
        d = self.aud("todas", "--traza", self.a.traza())
        self.assertEqual((d["estado"], d["rojos"]), ("verde", []))
        self.assertEqual([c["celda"] for c in d["celdas"]], list(self.a.m.CELDAS_AUDITADAS))

    def test_una_ruta_excluida_que_es_input_es_rojo_y_se_nombra(self):
        # Atrapa: la prosa (`.md`) o un test de C++ que ninja compila o Gradle declara y la tabla le
        # saca a la celda (el D19 de verdad): el rojo tiene que nombrar ruta, fuente y carpeta.
        casos = (("ios", "ninja-deps", "%s/NOTAS.md" % CPP_DIR),
                 ("ios", "ninja-inputs", "%s/tests/t.cpp" % CPP_DIR),
                 ("windows-cross", "ninja-inputs", "%s/NOTAS.md" % CPP_DIR),
                 ("build", "ninja-deps", "%s/NOTAS.md" % CPP_DIR))
        for celda, fuente, ruta in casos:
            with self.subTest(celda=celda, fuente=fuente):
                self.setUp()
                d0 = self.a.dirs[celda][0]
                herr = "deps" if fuente == "ninja-deps" else "inputs"
                self.a.poner(d0, herr, (self.a.hdrs if herr == "deps" else self.a.cpps) + [ruta])
                d = self.rojo(celda, "ruta excluida de la celda es input")
                x = [x for x in d["rojos"] if x.get("ruta") == ruta]
                self.assertEqual(len(x), 1, d["rojos"])
                self.assertEqual(x[0]["fuente"], fuente)
                self.assertEqual(x[0]["carpeta"], os.path.relpath(d0, self.a.d))
                self.assertEqual(x[0]["celda"], celda)

    def test_un_input_de_gradle_excluido_es_rojo(self):
        # Atrapa: Gradle declara un `.md` como input de buildIosNativeLib (D19 sin angostar): la
        # auditoría de Gradle no puede dar verde sólo porque ninja no lo ve.
        self.a.escribir_gradle("buildIosNativeLib", self.a.cpps + self.a.hdrs + ["%s/NOTAS.md" % CPP_DIR])
        d = self.rojo("ios", "ruta excluida de la celda es input")
        x = [x for x in d["rojos"] if x.get("ruta") == "%s/NOTAS.md" % CPP_DIR]
        self.assertEqual([y["fuente"] for y in x], ["gradle"])
        self.assertEqual(x[0]["carpeta"], "buildIosNativeLib")

    def test_inventario_vacio_es_rojo(self):
        # Atrapa: «no hay inputs» leído como «no hay discrepancias» (una carpeta UP-TO-DATE).
        for herr, fuente in (("inputs", "ninja-inputs"), ("deps", "ninja-deps")):
            with self.subTest(herramienta=herr):
                self.setUp()
                self.a.poner(self.a.dirs["ios"][0], herr, [])
                d = self.rojo("ios", "inventario vacío")
                self.assertIn(fuente, {x.get("fuente") for x in d["rojos"]})
        self.setUp()
        self.a.escribir_gradle("buildIosNativeLib", [])
        d = self.rojo("ios", "inventario vacío")
        self.assertIn("gradle", {x.get("fuente") for x in d["rojos"]})

    def test_ninja_deps_ausente_es_rojo(self):
        # Atrapa: una carpeta que nunca compiló (o se limpió) y ninja -t deps da vacío con rc 0.
        os.remove(os.path.join(self.a.dirs["ios"][0], ".ninja_deps"))
        self.rojo("ios", "build dir ausente")

    def test_un_build_dir_esperado_ausente_es_rojo(self):
        # Atrapa: auditar menos carpetas de las esperadas (un slice de iOS, un ABI) y dar verde.
        shutil.rmtree(self.a.dirs["ios"][1])
        d = self.rojo("ios", "build dir ausente")
        self.assertIn("iphone", json.dumps(d["rojos"]))
        self.setUp()
        for d_ in self.a.dirs["cpp-tests-macos"]:
            shutil.rmtree(d_)
        self.rojo("cpp-tests-macos", "build dir ausente", "--traza", self.a.traza())

    # --- windows-cross audita sólo el toolchain de ESTA máquina (S4 4.10)
    def _resto_de_otro_toolchain(self, prefijo=PREFIJO_CONTENEDOR, n=4):
        """Build dirs de otro toolchain bajo build/windows-cross, con inventarios que darían rojo si se miraran."""
        dirs = self.a.construir("windows-cross", prefijo)[:n]
        for d in dirs:
            self.a.poner(d, "inputs", self.a.cpps + ["%s/NOTAS.md" % CPP_DIR])
        return dirs

    def test_un_resto_de_otro_toolchain_ni_da_rojo_ni_cuenta_AUDITORIA(self):
        # Atrapa: el glob `build/windows-cross/*/*` (el contenedor deja x86_64-w64-mingw32ucrt en el mismo árbol y la
        # auditoría de la Mac lo tomaba por propio: rojo del 2026-12-11 con 0 rutas).
        restos = self._resto_de_otro_toolchain()
        d = self.aud("windows-cross")
        self.assertEqual((d["estado"], d["rojos"]), ("verde", []))
        self.assertEqual({os.path.relpath(x, self.a.d) for x in restos} & set(d["celdas"][0]["carpetas"]), set())
        self.assertEqual(len(d["celdas"][0]["carpetas"]), 4, "sólo las carpetas del toolchain propio")

    def test_si_falta_el_build_dir_propio_es_rojo_aunque_haya_restos_de_otro_toolchain(self):
        # Atrapa: los restos de otro toolchain tapando que el propio no corrió (fail-closed).
        for d_ in self.a.dirs["windows-cross"]:
            shutil.rmtree(d_)
        self._resto_de_otro_toolchain()
        d = self.rojo("windows-cross", "build dir ausente")
        self.assertIn(PREFIJO_BREW, json.dumps(d["rojos"]), "el rojo nombra el prefijo propio")

    def test_los_restos_de_otro_toolchain_no_suman_a_los_minimos(self):
        # Atrapa: contar las rutas del otro para llegar al mínimo de la celda.
        for d_ in self.a.dirs["windows-cross"]:
            self.a.poner(d_, "deps", self.a.hdrs[:3])
            self.a.poner(d_, "inputs", self.a.cpps[:3])
        self._resto_de_otro_toolchain()
        d = self.rojo("windows-cross", "por debajo del mínimo")
        self.assertEqual({x.get("fuente") for x in d["rojos"] if x.get("fuente")}, {"ninja-deps", "ninja-inputs"})

    def test_el_prefijo_propio_es_el_de_WMA_CROSS_PREFIX(self):
        # Atrapa: fijar el prefijo de Homebrew: en el contenedor (WMA_CROSS_PREFIX con ucrt) se auditaría lo ajeno.
        propios = self.a.construir("windows-cross", PREFIJO_CONTENEDOR)
        for d_ in self.a.dirs["windows-cross"]:  # los de Homebrew, ahora el resto de otro
            self.a.poner(d_, "inputs", self.a.cpps + ["%s/NOTAS.md" % CPP_DIR])
        d = self.aud("windows-cross", entorno={"WMA_CROSS_PREFIX": PREFIJO_CONTENEDOR + "-"})
        self.assertEqual((d["estado"], d["rojos"]), ("verde", []))
        self.assertEqual(set(d["celdas"][0]["carpetas"]), {os.path.relpath(x, self.a.d) for x in propios})

    def test_sin_prefijo_en_el_entorno_se_lee_el_default_de_check_py(self):
        # Atrapa: un default propio en affected-gates.py que se desvía del de check.py (dos fuentes).
        self.a.r.escribir("scripts/windows-cross/check.py", 'DEFAULT_PREFIX = "%s-"\n' % PREFIJO_CONTENEDOR)
        self.rojo("windows-cross", "build dir ausente")  # los build dirs de la Mac ya no son los propios
        self.a.construir("windows-cross", PREFIJO_CONTENEDOR)
        d = self.aud("windows-cross")
        self.assertEqual((d["estado"], d["rojos"]), ("verde", []))

    def test_si_no_se_puede_determinar_el_toolchain_propio_es_rojo(self):
        # Atrapa: caer a «todos los toolchains» cuando no se sabe cuál es el propio.
        casos = {
            "sin check.py": (lambda: os.remove(os.path.join(self.a.d, "scripts/windows-cross/check.py")), "no se pudo leer"),
            "check.py sin DEFAULT_PREFIX": (lambda: self.a.r.escribir("scripts/windows-cross/check.py", "X = 1\n"), "no sirve"),
            "DEFAULT_PREFIX vacío": (lambda: self.a.r.escribir("scripts/windows-cross/check.py", 'DEFAULT_PREFIX = ""\n'), "no sirve"),
        }
        for nombre, (romper, texto) in casos.items():
            with self.subTest(caso=nombre):
                self.setUp()
                romper()
                d = self.rojo("windows-cross", "build dir ausente")
                self.assertIn("toolchain", json.dumps(d["rojos"], ensure_ascii=False))
                self.assertIn(texto, json.dumps(d["rojos"], ensure_ascii=False))
        for nombre, entorno in (("con una barra", {"WMA_CROSS_PREFIX": "../x-"}), ("con un comodín", {"WMA_CROSS_PREFIX": "x*-"}),
                                ("sólo guiones", {"WMA_CROSS_PREFIX": "--"}),
                                ("con WMA_CROSS_BUILD_DIR", {"WMA_CROSS_BUILD_DIR": "/tmp/otro"})):
            with self.subTest(caso=nombre):
                self.setUp()
                self.rojo("windows-cross", "build dir ausente", entorno=entorno)

    def test_rc_de_ninja_distinto_de_cero_es_rojo(self):
        # Atrapa: ignorar el rc de ninja y auditar su salida parcial (o vacía).
        with open(os.path.join(self.a.dirs["windows-cross"][0], "fake-rc"), "w") as f:
            f.write("7")
        d = self.rojo("windows-cross", "herramienta falló")
        self.assertIn("boom de ninja", json.dumps(d["rojos"]))

    def test_rc_de_gradle_distinto_de_cero_es_rojo(self):
        # Atrapa: un Gradle que no arrancó (o una tarea que ya no existe) leído como «sin inputs».
        with open(os.path.join(self.a.d, ".fake-gradle-rc"), "w") as f:
            f.write("1")
        d = self.rojo("build", "herramienta falló")
        self.assertIn("gradle", {x.get("fuente") for x in d["rojos"]})

    def test_por_debajo_del_minimo_es_rojo(self):
        # Atrapa: una carpeta o una herramienta con unas pocas rutas (UP-TO-DATE, build parcial)
        # que da «cero discrepancias» porque casi no mira nada.
        d0 = self.a.dirs["ios"][0]
        self.a.poner(d0, "deps", self.a.hdrs[:3])
        self.a.poner(d0, "inputs", self.a.cpps[:3])
        d = self.rojo("ios", "por debajo del mínimo")
        self.assertIn(os.path.relpath(d0, self.a.d), json.dumps(d["rojos"]), "nombra la carpeta chica")
        self.setUp()
        for d_ in self.a.dirs["ios"]:
            self.a.poner(d_, "deps", self.a.hdrs[:3])
        d = self.rojo("ios", "por debajo del mínimo")
        self.assertIn("ninja-deps", {x.get("fuente") for x in d["rojos"]}, "por herramienta, no sólo por carpeta")
        self.setUp()
        self.a.escribir_gradle("buildIosNativeLib", self.a.cpps[:3])
        d = self.rojo("ios", "por debajo del mínimo")
        self.assertIn("gradle", {x.get("fuente") for x in d["rojos"]})

    def test_los_generados_no_cuentan_ni_dan_falso_rojo(self):
        # Atrapa: no cruzar con git ls-files. Un generado bajo tests/ (que la tabla le saca a ios)
        # no es del repo: ni discrepancia, ni suma al mínimo.
        d0 = self.a.dirs["ios"][0]
        gen = "audio/src/main/cpp/ios/build/gen/tests/g.h"
        os.makedirs(os.path.dirname(os.path.join(self.a.d, gen)))
        with open(os.path.join(self.a.d, gen), "w") as f:
            f.write("x")
        self.a.poner(d0, "deps", self.a.hdrs + [gen])
        d = self.aud("ios")
        self.assertEqual((d["estado"], d["rojos"]), ("verde", []))
        self.setUp()
        d0 = self.a.dirs["ios"][0]
        gens = []
        for i in range(300):
            g = "audio/src/main/cpp/ios/build/gen/g%03d.h" % i
            os.makedirs(os.path.dirname(os.path.join(self.a.d, g)), exist_ok=True)
            with open(os.path.join(self.a.d, g), "w") as f:
                f.write("x")
            gens.append(g)
        self.a.poner(d0, "deps", self.a.hdrs[:3] + gens)
        self.a.poner(d0, "inputs", self.a.cpps[:3] + gens)
        self.rojo("ios", "por debajo del mínimo")

    def test_fuera_del_repo_no_cuenta(self):
        # Atrapa: una ruta fuera de la raíz (headers del SDK, el NDK) tratada como del repo.
        self.a.poner(self.a.dirs["ios"][0], "deps", self.a.hdrs + ["/usr/include/stdio.h", "../../../../../../../../x.md"])
        d = self.aud("ios")
        self.assertEqual(d["rojos"], [])

    def test_la_lectura_trazada_no_declarada_es_rojo(self):
        # Atrapa: un test que lee un archivo del repo que ni ninja ni la lista declarada conocen: un
        # cambio ahí no re-corre la celda y la lista miente.
        t = self.a.traza([("%s/OTRO.txt" % CPP_DIR, "ctest")])
        d = self.rojo("cpp-tests-macos", "lectura no declarada", "--traza", t)
        x = [x for x in d["rojos"] if x["tipo"] == "lectura no declarada"]
        self.assertEqual([y["ruta"] for y in x], ["%s/OTRO.txt" % CPP_DIR])
        self.assertIn("ctest", x[0]["detalle"], "dice quién la lee")

    def test_un_rojo_de_una_lectura_de_test_sale_una_sola_vez(self):
        # AC-074.2. Atrapa: `traza-tests` es un subconjunto de `traza`: cruzar las dos fuentes con la tabla
        # repite el rojo de una lectura de un test (fuentes `traza` y `traza-tests`) y lo infla en el resumen.
        ruta = "%s/NOTAS.md" % CPP_DIR  # la tabla se la saca a la celda
        t = self.a.traza([(ruta, "core_tests")])
        d = self.rojo("cpp-tests-macos", "ruta excluida de la celda es input", "--traza", t)
        x = [(y["tipo"], y["ruta"], y["fuente"]) for y in d["rojos"] if y.get("ruta") == ruta]
        self.assertEqual(sorted(x), [("lectura no declarada", ruta, "traza"),
                                     ("ruta excluida de la celda es input", ruta, "traza")], d["rojos"])
        self.assertEqual(len({(y["tipo"], y.get("ruta")) for y in d["rojos"]}), len(d["rojos"]), "ningún rojo repetido")

    def test_la_lectura_trazada_declarada_es_verde(self):
        # Atrapa: la lista declarada que no se aplica (todo lo no-ninja daría rojo).
        t = self.a.traza([("%s/tests/testdata/x.bin" % CPP_DIR, "test_foo")])
        d = self.aud("cpp-tests-macos", "--traza", t)
        self.assertEqual(d["rojos"], [])

    def test_tree_stamp_queda_excluido_por_nombre(self):
        # Atrapa: `git add -A` de tree_stamp lee todo el árbol; sin la exclusión nombrada cada archivo
        # del repo sería «lectura no declarada».
        t = self.a.traza([("%s/OTRO.txt" % CPP_DIR, "git")])
        d = self.aud("cpp-tests-macos", "--traza", t)
        self.assertEqual(d["rojos"], [])
        c = d["celdas"][0]
        self.assertEqual(c["traza_excluidas"], 1)
        self.assertIn("tree_stamp", " ".join(c["excluidas_de_la_traza"]))
        t = self.a.traza([("%s/OTRO.txt" % CPP_DIR, "git,ctest")])
        self.rojo("cpp-tests-macos", "lectura no declarada", "--traza", t)

    def test_la_traza_tiene_que_ser_valida(self):
        # Atrapa: una traza de otro comando (ctest suelto), de una corrida roja, de otra raíz, ilegible
        # o con pocas lecturas, aceptada como prueba.
        for t, tipo in ((self.a.traza(comando="ctest -j4", nombre="a.txt"), "traza inválida"),
                        (self.a.traza(rc=1, nombre="b.txt"), "traza inválida"),
                        (self.a.traza(raiz="/otra", nombre="c.txt"), "traza inválida"),
                        (os.path.join(self.a.bin, "no-existe.txt"), "inventario vacío")):
            with self.subTest(tipo=tipo, t=os.path.basename(t)):
                d = self.rojo("cpp-tests-macos", tipo, "--traza", t)
                self.assertEqual(len([x for x in d["rojos"] if x["tipo"] == tipo]), 1, "un rojo por causa: %s" % d["rojos"])
        with open(os.path.join(self.a.bin, "chica.txt"), "w") as f:
            f.write("# wma-traza 1\n# raiz: %s\n# arbol: %s\n# comando: bash scripts/run-cpp-tests.sh\n# rc: 0\n# tests: 2481\n%s/%s\tc++\n"
                    % (self.a.d, self.a.m.huella_arbol(self.a.d), self.a.d, self.a.cpps[0]))
        self.rojo("cpp-tests-macos", "por debajo del mínimo", "--traza", os.path.join(self.a.bin, "chica.txt"))

    def test_la_traza_prueba_que_ctest_corrio_la_suite(self):
        # AC-074.2. Atrapa: `run-cpp-tests.sh -R NadaCoincide` (compila todo, no corre ningún test) o
        # una traza sin la cuenta de tests, aceptadas como prueba de lo que leen los tests.
        casos = (("0 tests", dict(tests="0"), "por debajo del mínimo"),
                 ("1999 tests (bajo el mínimo)", dict(tests="1999"), "por debajo del mínimo"),
                 ("sin la cuenta", dict(tests=None), "traza inválida"),
                 ("cuenta ilegible", dict(tests="?"), "traza inválida"),
                 ("filtro -R", dict(comando="bash scripts/run-cpp-tests.sh -R NadaCoincide"), "traza inválida"),
                 ("filtro -E", dict(comando="bash scripts/run-cpp-tests.sh -E Foo"), "traza inválida"),
                 ("--timeout sin número", dict(comando="bash scripts/run-cpp-tests.sh --timeout x"), "traza inválida"),
                 ("--timeout y un filtro", dict(comando="bash scripts/run-cpp-tests.sh --timeout 180 -R X"), "traza inválida"),
                 ("otro intérprete", dict(comando="sh scripts/run-cpp-tests.sh"), "traza inválida"),
                 ("envuelto", dict(comando="echo bash scripts/run-cpp-tests.sh"), "traza inválida"))
        for i, (nombre, kw, tipo) in enumerate(casos):
            with self.subTest(caso=nombre):
                self.rojo("cpp-tests-macos", tipo, "--traza", self.a.traza(nombre="c%d.txt" % i, **kw))
        for i, cmd in enumerate(("bash scripts/run-cpp-tests.sh", "bash scripts/run-cpp-tests.sh --timeout 180")):
            with self.subTest(sana=cmd):
                d = self.aud("cpp-tests-macos", "--traza", self.a.traza(nombre="s%d.txt" % i, comando=cmd))
                self.assertEqual(d["rojos"], [])
                self.assertEqual(d["celdas"][0]["tests"], 2481)

    def test_la_traza_es_de_este_arbol(self):
        # AC-074.2. Atrapa: una traza vieja (de otro contenido) aceptada como prueba de lo que leen los
        # tests de ahora: tocar un archivo trackeado, agregar un untracked o borrar uno después de trazar
        # la vuelve inválida; una traza sin huella también. Tocar lo ignorado no la invalida.
        t = self.a.traza()
        self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [])
        with open(os.path.join(self.a.d, ".gitignore"), "w") as f:
            f.write("ignorado.log\n")
        self.a.r.commit("ignora")
        t = self.a.traza()
        self.a.r.escribir("ignorado.log")
        self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [], "lo ignorado no cambia el árbol")
        cambios = (("un trackeado cambia", lambda: self.a.r.escribir(self.a.cpps[3], "int otro;\n")),
                   ("un untracked aparece", lambda: self.a.r.escribir("nuevo.txt")),
                   ("un trackeado se borra", lambda: os.remove(os.path.join(self.a.d, self.a.hdrs[5]))))
        for nombre, cambiar in cambios:
            with self.subTest(cambio=nombre):
                t = self.a.traza(nombre="v-%s.txt" % nombre[:4])
                self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [])
                cambiar()
                d = self.rojo("cpp-tests-macos", "traza inválida", "--traza", t)
                self.assertIn("no es de este árbol", " ".join(x["detalle"] for x in d["rojos"]))
        for i, arbol in enumerate((None, "0" * 40)):
            with self.subTest(arbol=arbol):
                self.rojo("cpp-tests-macos", "traza inválida", "--traza", self.a.traza(arbol=arbol, nombre="h%d.txt" % i))

    def test_la_traza_exige_lecturas_de_los_ejecutables_de_test(self):
        # AC-074.2. Atrapa: una traza cuyas 200+ lecturas son del intérprete de python (check-windows-not-run.py
        # lee casi todo el árbol) aceptada como prueba de lo que LEEN LOS TESTS; sin ejecutables de test que
        # lean, cualquier sandbox que no hereda a los hijos da verde.
        for nombre, kw in (("sólo python", dict(de_test=0)), ("sólo un test", dict(de_test=1)),
                           ("29", dict(de_test=29))):
            with self.subTest(nombre):
                d = self.rojo("cpp-tests-macos", "por debajo del mínimo", "--traza",
                              self.a.traza(nombre="t%s.txt" % kw["de_test"], **kw))
                self.assertIn("traza-tests", {x["fuente"] for x in d["rojos"] if x["tipo"] == "por debajo del mínimo"})
        t = self.a.traza(nombre="ok.txt", de_test=30)
        self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [])
        # cmake, ctest, bash, sh, git y python3.x tampoco son tests (40 lecturas de ellos no alcanzan)...
        extra = [("%s/f%03d.cpp" % (CPP_DIR, i), "cmake,ctest,bash,sh,git,python3.11") for i in range(40)]
        d = self.rojo("cpp-tests-macos", "por debajo del mínimo", "--traza",
                      self.a.traza(nombre="mix.txt", de_test=0, extra=extra))
        self.assertIn("traza-tests", {x["fuente"] for x in d["rojos"]})
        # ...y un ejecutable de test que comparte la lectura con git sí cuenta
        extra = [("%s/f%03d.cpp" % (CPP_DIR, i), "git,core_tests") for i in range(30)]
        self.assertEqual(self.aud("cpp-tests-macos", "--traza",
                                  self.a.traza(nombre="mix2.txt", de_test=0, extra=extra))["rojos"], [])

    def test_traza_tests_cuenta_solo_los_ejecutables_que_ctest_registra(self):
        # AC-074.2. Atrapa: la lista negra de procesos (todo lo que no sea python, cmake, ctest, bash, sh ni
        # git «es un test»): en una traza en frío clang, ninja y ld leen cientos de headers y harían verde
        # `traza-tests` sin que ningún test leyera nada. Cuentan los ejecutables que ctest registra, también
        # con el nombre truncado a MAXCOMLEN (16) por el log del kernel, pero no un prefijo corto.
        def reads(procs):
            return [("%s/f%03d.cpp" % (CPP_DIR, i), procs) for i in range(40)]
        sanas = (("el nombre completo", "effects_tests"),
                 ("el nombre truncado a 16 por el kernel", "libusb_backend_l"),
                 ("registrado y con git", "git,core_tests"))
        for i, (nombre, procs) in enumerate(sanas):
            with self.subTest(sana=nombre):
                t = self.a.traza(nombre="w%d.txt" % i, de_test=0, extra=reads(procs))
                self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [])
        ajenas = (("una traza en frío", "clang++,ninja,ld,rm,find,cc1plus"),
                  ("un test que ctest no registra", "otros_tests"),
                  ("un prefijo corto de un registrado", "core"),
                  ("16 caracteres que no son prefijo de ninguno", "libusb_backend_x"))
        for i, (nombre, procs) in enumerate(ajenas):
            with self.subTest(ajena=nombre):
                t = self.a.traza(nombre="a%d.txt" % i, de_test=0, extra=reads(procs))
                d = self.rojo("cpp-tests-macos", "por debajo del mínimo", "--traza", t)
                self.assertIn("traza-tests", {x["fuente"] for x in d["rojos"] if x["tipo"] == "por debajo del mínimo"})

    def test_sin_ejecutables_de_test_que_ctest_registre_es_rojo(self):
        # AC-074.2. Atrapa: la lista blanca vacía o ilegible leída como «nada que contar» (o como «todo cuenta»):
        # ctest que falla, que no devuelve JSON, que no registra tests o sólo registra comandos que no son
        # ejecutables del build dir (cmake -P, un compilador) deja `traza-tests` sin fuente: rojo que lo nombra.
        d0 = None  # lo fija cada caso tras su setUp; los lambdas lo leen al llamarse
        casos = (("ctest sale con rc 1", "herramienta falló", lambda: self.escribir(d0, "fake-ctest-rc", "1")),
                 ("ctest no devuelve JSON", "herramienta falló", lambda: self.escribir(d0, "fake-ctest.json", "no es json")),
                 ("el JSON no es un objeto con tests", "herramienta falló", lambda: self.escribir(d0, "fake-ctest.json", "[]")),
                 ("ctest no registra ningún test", "inventario vacío", lambda: self.a.registrar(d0, ())),
                 ("sólo comandos de fuera del build dir", "inventario vacío",
                  lambda: self.a.registrar(d0, (), fuera=("/opt/homebrew/bin/cmake", "/usr/bin/clang++"))))
        for nombre, tipo, romper in casos:
            with self.subTest(caso=nombre):
                self.setUp()
                d0 = self.a.dirs["cpp-tests-macos"][0]
                t = self.a.traza()
                romper()
                d = self.rojo("cpp-tests-macos", tipo, "--traza", t)
                self.assertIn("traza-tests", {x.get("fuente") for x in d["rojos"] if x["tipo"] == tipo}, d["rojos"])

    def test_ctest_con_gtest_discover_tests_pre_test_registra_los_ejecutables_en_test_executable(self):
        # AC-074.2. Atrapa: leer sólo `command[0]` (con CMake 4.4 y `gtest_discover_tests` en PRE_TEST es
        # `cmake -D TEST_EXECUTABLE=<ruta> ... -P`): el inventario sale vacío y la auditoría real queda roja.
        d0 = self.a.dirs["cpp-tests-macos"][0]
        self.a.registrar(d0, EJECUTABLES_DE_TEST, pre_test=True)
        t = self.a.traza()
        self.assertEqual(self.aud("cpp-tests-macos", "--traza", t)["rojos"], [])
        # un TEST_EXECUTABLE de fuera del build dir no es de la celda: sin ninguno propio, rojo
        self.a.registrar(d0, (), pre_test=True, de_otro=("/usr/bin/clang++",))
        d = self.rojo("cpp-tests-macos", "inventario vacío", "--traza", t)
        self.assertIn("traza-tests", {x.get("fuente") for x in d["rojos"]})

    def escribir(self, d, nombre, texto):
        with open(os.path.join(d, nombre), "w", encoding="utf-8") as f:
            f.write(texto)

    def test_declarada_y_no_trazada_es_aviso_no_rojo(self):
        # Atrapa: tratar un test salteado (su lectura no aparece) como rojo, o callarlo del todo.
        d = self.aud("cpp-tests-macos", "--traza", self.a.traza())
        self.assertEqual(d["rojos"], [])
        self.assertTrue(any("declarada y no trazada" in x for x in d["celdas"][0]["avisos"]), d["celdas"][0]["avisos"])

    def test_sin_traza_o_sin_gradle_el_resumen_dice_que_no_cubre(self):
        # Atrapa: un alcance reducido que se calla: el verde parece más fuerte de lo que es.
        os.remove(os.path.join(self.a.d, "gradlew"))
        d = self.aud("todas", "--sin-gradle", "--sin-traza")
        self.assertEqual(d["rojos"], [])
        por = {c["celda"]: " | ".join(c["no_cubre"]) for c in d["celdas"]}
        self.assertIn("--sin-traza", por["cpp-tests-macos"])
        self.assertIn("bash", por["cpp-tests-macos"])  # el kernel no registra la lectura de bash de su script
        self.assertIn("--sin-gradle", por["ios"])
        self.assertIn("--sin-gradle", por["build"])
        self.assertIn("simulador", por["ios"])
        rc, out, _ = correr_cli(["--auditar", "ios", "--raiz", self.a.d, "--sin-gradle"], self.a.d,
                                {"PATH": self.a.bin + os.pathsep + os.environ["PATH"]})
        self.assertEqual(rc, 0)
        self.assertIn("NO CUBRE", out)
        self.assertIn("VERDE", out)

    def test_sin_traza_es_rojo_salvo_opt_out_explicito(self):
        # Atrapa: una celda con traza que da verde porque nadie la pasó (el verde parece más fuerte de lo que es).
        for args in ([], ["--sin-gradle"]):
            self.rojo("cpp-tests-macos", "falta la traza", *args)
        d = self.rojo("todas", "falta la traza")
        self.assertEqual({x["celda"] for x in d["rojos"] if x["tipo"] == "falta la traza"}, {"cpp-tests-macos"})
        d = self.aud("cpp-tests-macos", "--sin-traza")
        self.assertEqual(d["rojos"], [])
        self.assertIn("--sin-traza", " ".join(d["celdas"][0]["no_cubre"]))

    def test_uso(self):
        # Atrapa: una celda mal escrita que audita nada y sale 0.
        cwd = self.a.d
        for args in (["--auditar", "lints"], ["--auditar", "ios", "--rutas", "a"], ["--traza", "x"],
                     ["--trazar", "--salida", "x"], ["--trazar", "--", "true"]):
            with self.subTest(args=args):
                rc, _, _ = correr_cli(args, cwd)
                self.assertEqual(rc, 2)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_trazar_junta_las_lecturas_reales_bajo_la_raiz(self):
        # Atrapa: un `--trazar` que corre pero no ve nada (perfil sin `report`, log mal filtrado).
        archivo = os.path.join(self.a.d, CPP_DIR, "f007.cpp")
        salida = os.path.join(self.a.bin, "real.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "/bin/cat", archivo], self.a.d)
        self.assertEqual(rc, 0, out + err)
        cab, lecturas = modulo().leer_traza(salida)
        self.assertEqual(cab["rc"], "0")
        self.assertIn("cat", lecturas.get(archivo, set()), sorted(lecturas)[:5])
        self.assertEqual(cab["tests"], "?", "sin el resumen de ctest la cuenta es ilegible, no 0")

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_las_centinelas_no_cuentan_como_lectura_de_la_celda(self):
        # AC-074.2. Atrapa: la lectura de apertura o de cierre (un `head` sobre `.git`) anotada en la traza
        # como si la hubiera hecho la suite: la celda parecería leer `.git` y la auditoría la juzgaría.
        archivo = os.path.join(self.a.d, CPP_DIR, "f007.cpp")
        salida = os.path.join(self.a.bin, "centinelas.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "/bin/cat", archivo], self.a.d)
        self.assertEqual(rc, 0, out + err)
        _, lecturas = modulo().leer_traza(salida)
        self.assertEqual([r for r, quienes in lecturas.items() if "head" in quienes], [], sorted(lecturas))

    def test_una_centinela_se_descarta_solo_si_coinciden_pid_proceso_y_ruta(self):
        # AC-074.2. Atrapa: descartar por pid solo (el sistema reutiliza pids: una lectura REAL de la suite con el
        # pid de una centinela ya terminada se perdería de la traza) o por nombre o ruta solos.
        m = modulo()
        raiz = os.path.realpath(self.a.d)
        git = os.path.join(raiz, ".git")
        casos = [("la centinela", ("head", 11, git), True),
                 ("otro pid", ("head", 12, git), False),
                 ("otro proceso con su pid", ("cat", 11, git), False),
                 ("otra ruta con su pid y proceso", ("head", 11, os.path.join(raiz, "src", "a.cpp")), False),
                 ("dentro de .git, no .git", ("head", 11, os.path.join(git, "config")), False),
                 ("un .git de otra raíz", ("head", 11, os.path.join(os.path.dirname(raiz), "otra", ".git")), False)]
        for nombre, lectura, esperado in casos:
            with self.subTest(caso=nombre):
                self.assertEqual(esperado, m._es_centinela(lectura, {11}, raiz))

    def test_el_resumen_dice_que_log_stream_puede_perder_lecturas_sin_avisar(self):
        # AC-074.2. Atrapa: un verde de la traza que calla que `log stream` pierde alguna lectura sin avisar
        # (medido: 392 a 400 de 400): parece más fuerte de lo que es.
        d = self.aud("cpp-tests-macos", "--traza", self.a.traza())
        por = " | ".join(d["celdas"][0]["no_cubre"])
        self.assertIn("log stream", por)
        self.assertIn("sin avisar", por)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_muchos_procesos_cortos_con_una_lectura_cada_uno_se_ven_casi_todos(self):
        # AC-074.2. Atrapa: la traza que pierde la lectura de un proceso que termina enseguida (`log show`
        # entrega los reportes del sandbox con minutos de retraso: veía 0 a 5 de 29). Medido con `log stream`
        # abierto antes: 392 a 400 de 400 y 199 de 200 (tres veces). Con 200 el umbral es 180 (90 %): holgado contra lo medido (98 a
        # 100 %) y lejos de lo que ve `log show` (menos del 25 %), así que no depende del azar de un proceso.
        n, minimo = 200, 180
        for i in range(n):
            self.a.r.escribir("lecturas/f%03d.txt" % i, "x\n")
        self.a.r.commit("lecturas")
        archivos = [os.path.join(self.a.d, "lecturas", "f%03d.txt" % i) for i in range(n)]
        salida = os.path.join(self.a.bin, "muchos.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "bash", "-c",
                                   'for f in "${@:2}"; do /bin/cat "$f" >/dev/null; done', "bash", *archivos], self.a.d)
        self.assertEqual(rc, 0, out + err)
        _, lecturas = modulo().leer_traza(salida)
        vistas = sum(1 for a in archivos if "cat" in lecturas.get(a, set()))
        self.assertGreaterEqual(vistas, minimo, "se vieron %d de %d lecturas" % (vistas, n))

    # Un `log` falso: reenvía el `log stream` real y se porta distinto según el modo. Se inyecta cambiando
    # LOG_BIN del módulo cargado (nada en producción lo lee del entorno).
    LOG_FALSO = """#!/usr/bin/env python3
import os, signal, subprocess, sys, threading, time
modo, marca = %r, %r
p = subprocess.Popen(["/usr/bin/log"] + sys.argv[1:], stdout=subprocess.PIPE, text=True)
signal.signal(signal.SIGTERM, lambda *a: (p.kill(), os._exit(0)))
if modo == "perdidas":
    print("=== Messages dropped during live streaming (use `log show` to see what they were)", flush=True)
def reenviar():
    for l in p.stdout:
        if modo == "mudo" or (modo == "sin-cierre" and os.path.exists(marca)):
            continue
        print(l, end="", flush=True)
threading.Thread(target=reenviar, daemon=True).start()
while True:
    if modo == "muere" and os.path.exists(marca):
        p.kill()
        os._exit(1)
    time.sleep(0.05)
"""

    def _trazar_con_log_falso(self, modo, comando):
        m = modulo()
        marca = os.path.join(self.a.bin, "marca-" + modo)
        falso = os.path.join(self.a.bin, "log-" + modo)
        with open(falso, "w") as f:
            f.write(self.LOG_FALSO % (modo, marca))
        os.chmod(falso, 0o755)
        viejos = (m.LOG_BIN, m.CENTINELA_LIMITE)
        m.LOG_BIN, m.CENTINELA_LIMITE = falso, 3.0
        self.addCleanup(lambda: (setattr(m, "LOG_BIN", viejos[0]), setattr(m, "CENTINELA_LIMITE", viejos[1])))
        salida = os.path.join(self.a.bin, "falso-%s.txt" % modo)
        self.rc_trazar, self.err_trazar = None, io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(self.err_trazar):
            try:
                self.rc_trazar = m.trazar(self.a.d, [c.replace("MARCA", marca) for c in comando], salida)
            except m.Indeterminado as e:
                return str(e), salida
        return None, salida

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_sin_centinela_de_apertura_no_hay_traza(self):
        # AC-074.2. Atrapa: arrancar la suite sin saber si el stream ya ve las lecturas (un stream que
        # nunca vio nada daría una traza vacía o parcial tomada por completa).
        motivo, salida = self._trazar_con_log_falso("mudo", ["/usr/bin/true"])
        self.assertIn("centinela de apertura", motivo or "")
        self.assertFalse(os.path.exists(salida))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_sin_centinela_de_cierre_no_hay_traza(self):
        # AC-074.2. Atrapa: cerrar el stream apenas termina el comando, sin saber si ya entregó todo lo suyo.
        motivo, salida = self._trazar_con_log_falso("sin-cierre", ["/usr/bin/touch", "MARCA"])
        self.assertIn("centinela de cierre", motivo or "")
        self.assertFalse(os.path.exists(salida))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_un_stream_muerto_a_mitad_de_la_corrida_no_da_traza(self):
        # AC-074.2. Atrapa: un `log stream` que murió con el comando andando y una traza escrita igual con
        # lo que alcanzó a ver.
        motivo, salida = self._trazar_con_log_falso("muere", ["/bin/sh", "-c", "touch MARCA; sleep 1"])
        self.assertIn("antes que el comando", motivo or "")
        self.assertFalse(os.path.exists(salida))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_un_aviso_de_mensajes_perdidos_no_da_traza_y_tiene_su_propio_rc(self):
        # AC-074.2. Atrapa: ignorar el aviso de `log stream` ("Messages dropped during live streaming"): faltan
        # lecturas y la auditoría las tomaría por inexistentes; o convertirlo en el rc 1 de un test rojo: el gate
        # no distinguiría «la suite anduvo y la traza se perdió» de una traza rota.
        m = modulo()
        motivo, salida = self._trazar_con_log_falso("perdidas", ["/usr/bin/true"])
        self.assertIsNone(motivo, "la pérdida no es una excepción: es el rc propio")
        self.assertEqual(self.rc_trazar, m.RC_TRAZA_PERDIDA)
        self.assertIn("mensajes perdidos", self.err_trazar.getvalue())
        self.assertFalse(os.path.exists(salida))

    def test_el_rc_de_la_traza_perdida_no_es_ninguno_de_los_otros(self):
        # AC-074.2. Atrapa: elegir un rc que ya significa otra cosa (0 verde, 1 rojo, 2 uso, 3 indeterminado) y el
        # encabezado que no lo documenta.
        m = modulo()
        self.assertNotIn(m.RC_TRAZA_PERDIDA, (0, m.RC_ROJO, m.RC_USO, m.RC_INDETERMINADO))
        with open(SCRIPT, encoding="utf-8") as f:
            cabecera = f.read().split("import argparse")[0]
        self.assertRegex(cabecera, r"(?m)^#\s+%d\s.*mensajes perdidos" % m.RC_TRAZA_PERDIDA)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_con_perdidas_manda_el_rc_del_comando_si_fallo(self):
        # AC-074.2. Atrapa: tapar con el rc de «traza perdida» un comando que falló (un test rojo parecería sólo
        # «sin auditar»), y un comando que sale con el mismo número que la traza perdida (se lo confundiría con ella).
        m = modulo()
        for nombre, comando, esperado in (("falla", ["/bin/sh", "-c", "exit 5"], 5),
                                         ("sale-con-el-rc-propio", ["/bin/sh", "-c", "exit %d" % m.RC_TRAZA_PERDIDA], m.RC_ROJO)):
            with self.subTest(nombre):
                motivo, salida = self._trazar_con_log_falso("perdidas", comando)
                self.assertIsNone(motivo)
                self.assertEqual(self.rc_trazar, esperado)
                self.assertFalse(os.path.exists(salida))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_un_comando_que_sale_con_el_rc_de_la_traza_perdida_sin_perdidas_sale_1(self):
        # AC-074.2. Atrapa: devolver tal cual el rc del comando cuando coincide con el de la traza perdida.
        m = modulo()
        archivo = os.path.join(self.a.d, CPP_DIR, "f007.cpp")
        salida = os.path.join(self.a.bin, "rc4.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "/bin/sh", "-c",
                                   '/bin/cat "$0" >/dev/null; exit %d' % m.RC_TRAZA_PERDIDA, archivo], self.a.d)
        self.assertEqual(rc, m.RC_ROJO, out + err)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_el_cli_devuelve_el_rc_de_la_traza_perdida(self):
        # AC-074.2. Atrapa: que `_main_auditoria` convierta la pérdida en rojo (1), que es lo que hacía con todo lo que
        # lanzaba Indeterminado.
        m = modulo()
        falso = os.path.join(self.a.bin, "log-perdidas-cli")
        with open(falso, "w") as f:
            f.write(self.LOG_FALSO % ("perdidas", os.path.join(self.a.bin, "marca-cli")))
        os.chmod(falso, 0o755)
        viejos = (m.LOG_BIN, m.CENTINELA_LIMITE)
        m.LOG_BIN, m.CENTINELA_LIMITE = falso, 3.0
        self.addCleanup(lambda: (setattr(m, "LOG_BIN", viejos[0]), setattr(m, "CENTINELA_LIMITE", viejos[1])))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = m.main(["--trazar", "--raiz", self.a.d, "--salida", os.path.join(self.a.bin, "cli.txt"), "--", "/usr/bin/true"])
        self.assertEqual(rc, m.RC_TRAZA_PERDIDA)

    def test_el_perfil_excluye_lo_que_no_puede_ser_trackeado_y_sigue_en_file_read_estrella(self):
        # AC-074.2 (D60). Atrapa: un perfil que reporta todo el build dir y los objetos de git (`log stream` perdía
        # mensajes con ese volumen), o que se angosta a `file-read-data`: medido sobre la suite entera, el stream deja de
        # ver la lectura que hace el ejecutable de test de varios archivos que `git` ya había leído.
        m = modulo()
        perfil = m.perfil_de_traza("/r/repo")
        self.assertIn("(allow file-read* (with report)", perfil)
        for carpeta in m.CARPETAS_IGNORADAS:
            self.assertIn(carpeta, perfil.replace("\\", ""))
        self.assertIn(".git/", perfil.replace("\\", ""))

    def _lecturas_de(self, repo, comando, nombre):
        """Lo que `--trazar` anota para `comando` en `repo` (un Repo)."""
        salida = os.path.join(self.a.bin, nombre)
        rc, out, err = correr_cli(["--trazar", "--raiz", repo.d, "--salida", salida, "--", *comando], repo.d)
        self.assertEqual(rc, 0, out + err)
        return modulo().leer_traza(salida)[1]

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado(self):
        # AC-074.2 (D60). Atrapa: seguir registrando las lecturas del build dir y de `.git/` (volumen que hace
        # perder mensajes), o pasarse y perder una lectura trackeada: una carpeta cuyo nombre EMPIEZA como una
        # ignorada (`build-logic/`, `buildSrc/`) o un archivo que se llama como ella.
        r = self.a.r
        for rel in ("build-logic/s.kts", "buildSrc/b.kt", "docs/build", "x/builder/y.txt", "x/.gradlew"):
            r.escribir(rel)
        r.commit("nombres que parecen ignorados")
        d = r.d
        ignorados = [os.path.join(d, "audio/src/main/cpp/tests/build/ninja.log"), os.path.join(d, "audio/.cxx/x/y.o"),
                     os.path.join(d, "x/build/z.txt"), os.path.join(d, "build/w.txt"), os.path.join(d, ".gradle/g.bin")]
        for i in ignorados:
            os.makedirs(os.path.dirname(i), exist_ok=True)
            with open(i, "w") as f:
                f.write("x\n")
        trackeados = [os.path.join(d, x) for x in ("build-logic/s.kts", "buildSrc/b.kt", "docs/build", "x/builder/y.txt", "x/.gradlew", CPP_DIR + "/f007.cpp")]
        git_head = os.path.join(d, ".git", "HEAD")
        lecturas = self._lecturas_de(r, ["/bin/sh", "-c", 'for f in "$@"; do /bin/cat "$f" >/dev/null; done', "sh", *ignorados, git_head, *trackeados], "angosta.txt")
        self.assertEqual(sorted(a for a in ignorados + [git_head] if a in lecturas), [], "lecturas que no pueden ser trackeadas")
        self.assertEqual(sorted(t for t in trackeados if "cat" not in lecturas.get(t, set())), [], "lecturas trackeadas perdidas")

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_una_raiz_con_metacaracteres_de_regex_sigue_angostando(self):
        # AC-074.2 (D60). Atrapa: la raíz pegada tal cual en la regex del perfil: con `(`, `+` o `.` la regex no es
        # la ruta, y el build dir vuelve a reportarse (o el perfil no compila y no hay traza).
        class RepoRaro(Repo):
            def __init__(self, test):
                tmp = tempfile.mkdtemp(prefix="wma-ag.")
                test.addCleanup(shutil.rmtree, tmp, True)
                self.d = os.path.join(os.path.realpath(tmp), "a.b(c)+d[e]")
                os.makedirs(self.d)
                self.git("init", "-q", "-b", "master")
                for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false"), ("core.hooksPath", os.devnull)):
                    self.git("config", k, v)
        r = RepoRaro(self)
        r.escribir("src/a.txt")
        r.commit("c")
        os.makedirs(os.path.join(r.d, "build"))
        build = os.path.join(r.d, "build", "z.txt")
        with open(build, "w") as f:
            f.write("x\n")
        a = os.path.join(r.d, "src", "a.txt")
        lecturas = self._lecturas_de(r, ["/bin/sh", "-c", '/bin/cat "$0" "$1" >/dev/null', build, a], "rara.txt")
        self.assertIn("cat", lecturas.get(a, set()))
        self.assertNotIn(build, lecturas)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_ningun_log_stream_queda_vivo_despues_de_un_term(self):
        # AC-074.2. Atrapa: un `log stream` huérfano cuando `gate.sh` (o quien sea) corta `--trazar` con TERM
        # en mitad de la corrida: queda vivo, leyendo el log del sistema, sin dueño.
        listo = os.path.join(self.a.bin, "listo")
        p = subprocess.Popen([sys.executable, SCRIPT, "--trazar", "--raiz", self.a.d, "--salida",
                              os.path.join(self.a.bin, "term.txt"), "--", "/bin/sh", "-c", 'touch "$0"; exec sleep 60', listo],
                             cwd=self.a.d, env=_env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        fin = time.monotonic() + 60
        while not os.path.exists(listo) and p.poll() is None and time.monotonic() < fin:
            time.sleep(0.1)
        self.assertTrue(os.path.exists(listo), "la corrida no arrancó")
        # errors="replace": el `ps` lista procesos de toda la máquina y uno ajeno puede traer bytes que no son UTF-8
        vivos = lambda: [l for l in subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, errors="replace").stdout.splitlines()
                         if "log stream" in l and self.a.d in l]
        # si el código está roto, el huérfano que deja este test no sobrevive al test (por pid, el de su raíz única)
        self.addCleanup(lambda: [os.kill(int(l.split()[0]), signal.SIGKILL) for l in vivos()])
        self.assertEqual(len(vivos()), 1, "el stream está abierto durante la corrida")
        p.terminate()
        p.communicate(timeout=60)
        self.assertEqual(vivos(), [], "ningún `log stream` queda vivo")

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_trazar_registra_cuantos_tests_corrio_ctest(self):
        # AC-074.2. Atrapa: una traza que no dice cuántos tests corrieron (`-R NadaCoincide` compila
        # todo y no corre ninguno) o que lee mal el resumen de ctest (con y sin fallos).
        for i, (linea, esperados) in enumerate((("100% tests passed out of 2481", "2481"),
                                                ("100% tests passed, 0 tests failed out of 12", "12"))):
            with self.subTest(linea=linea):
                salida = os.path.join(self.a.bin, "ct%d.txt" % i)
                rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "/bin/echo", linea],
                                          self.a.d)
                self.assertEqual(rc, RC_TRAZA_SIN_LECTURAS, out + err)
                self.assertIn(linea, out, "la salida del comando se ve, no se la come la traza")
                self.assertEqual(modulo().leer_traza(salida)[0]["tests"], esperados)

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_trazar_con_el_arbol_cambiado_durante_la_corrida_no_escribe_la_traza(self):
        # AC-074.2. Atrapa: una traza escrita de un árbol que el comando mismo modificó (un test que
        # escribe un trackeado): no sería de ningún árbol y `--auditar` la aceptaría con la huella de uno de los dos.
        archivo = os.path.join(self.a.d, CPP_DIR, "f007.cpp")
        salida = os.path.join(self.a.bin, "cambio.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "sh", "-c",
                                   'cat "$0" >/dev/null; echo x >> "$0"', archivo], self.a.d)
        self.assertNotEqual(rc, 0, out + err)
        self.assertIn("el árbol cambió durante la corrida", err)
        self.assertFalse(os.path.exists(salida), "no se escribe la traza")

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_el_arbol_cambiado_con_mensajes_perdidos_sigue_siendo_una_falla_de_la_traza(self):
        # AC-074.2. Atrapa: que la pérdida de mensajes mande sobre las demás fallas: sólo ella da el rc propio (sin
        # auditar); un árbol cambiado es del instrumento y da rojo (Indeterminado, rc 1 por el CLI).
        archivo = os.path.join(self.a.d, CPP_DIR, "f007.cpp")
        motivo, salida = self._trazar_con_log_falso("perdidas", ["sh", "-c", 'echo x >> "$0"', archivo])
        self.assertIn("el árbol cambió durante la corrida", motivo or "")
        self.assertFalse(os.path.exists(salida))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_lo_que_escribe_trazar_lo_acepta_auditar(self):
        # AC-074.2. Atrapa: un `--trazar` que escribe una cabecera (huella, comando, rc, tests, raíz) que
        # `--auditar` rechaza como inválida, o con una huella que no es la del árbol. La suite real es un
        # script falso con el mismo nombre (el formato exige el comando exacto); la huella la fija el árbol
        # ya con ese script commiteado, y no cambia entre `--trazar` y `--auditar`.
        self.a.r.escribir("scripts/run-cpp-tests.sh", "#!/bin/bash\ncat \"%s\" >/dev/null\n"
                          "echo '100%% tests passed, 0 tests failed out of 2481'\n" % os.path.join(self.a.d, self.a.cpps[0]))
        self.a.r.commit("suite falsa")
        salida = os.path.join(self.a.bin, "e2e.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "bash",
                                   "scripts/run-cpp-tests.sh"], self.a.d)
        self.assertEqual(rc, 0, out + err)
        cab, _ = modulo().leer_traza(salida)
        self.assertEqual(cab["arbol"], modulo().huella_arbol(self.a.d))
        d = self.a.auditar("cpp-tests-macos", "--traza", salida, rc=1, test=self)
        self.assertNotIn("traza inválida", self.a.tipos(d), d["rojos"])
        self.assertEqual(d["celdas"][0]["tests"], 2481)

    def test_una_salida_dentro_de_la_raiz_y_no_ignorada_es_de_uso(self):
        # AC-074.2. Atrapa: `--salida` bajo la raíz sin ignorar: escribir la traza cambia el árbol (untracked)
        # y la huella que la traza sella ya no es la de después. Rc 2, sin correr el comando.
        for salida in ("traza.txt", "sub/traza.txt"):
            with self.subTest(salida=salida):
                marca = os.path.join(self.a.bin, "corrio-" + salida.replace("/", "_"))
                rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", os.path.join(self.a.d, salida),
                                           "--", "touch", marca], self.a.d)
                self.assertEqual(rc, 2, out + err)
                self.assertIn("no está ignorada", err)
                self.assertFalse(os.path.exists(marca), "el comando no corre")
                self.assertFalse(os.path.exists(os.path.join(self.a.d, salida)))

    def test_una_salida_que_por_symlink_cae_dentro_de_la_raiz_es_de_uso(self):
        # AC-074.2. Atrapa: resolver los symlinks sólo del directorio padre y sólo después de normalizar
        # los `..` de forma léxica: `--salida` por un symlink (el archivo mismo, el padre, o un padre
        # seguido de `..`) escribe dentro de la raíz y cambia la huella. Rc 2, sin correr el comando.
        self.a.r.escribir("sub/x.txt")
        os.symlink(os.path.join(self.a.d, "sub"), os.path.join(self.a.bin, "padre"))
        os.symlink(os.path.join(self.a.d, "traza.txt"), os.path.join(self.a.bin, "archivo.txt"))
        casos = (("el archivo es un symlink", os.path.join(self.a.bin, "archivo.txt")),
                 ("el padre es un symlink", os.path.join(self.a.bin, "padre", "traza.txt")),
                 ("un padre symlink y `..`", os.path.join(self.a.bin, "padre", "..", "traza.txt")))
        for i, (nombre, salida) in enumerate(casos):
            with self.subTest(caso=nombre):
                marca = os.path.join(self.a.bin, "corrio%d" % i)
                rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "touch", marca],
                                          self.a.d)
                self.assertEqual(rc, 2, out + err)
                self.assertIn("no está ignorada", err)
                self.assertFalse(os.path.exists(marca), "el comando no corre")
                self.assertFalse(os.path.exists(os.path.join(self.a.d, "traza.txt")))

    @unittest.skipUnless(os.path.exists("/usr/bin/sandbox-exec") and sys.platform == "darwin", "sólo macOS")
    def test_una_salida_ignorada_dentro_de_la_raiz_se_acepta(self):
        # AC-074.2. Atrapa: rechazar toda --salida bajo la raíz (la ignorada no cambia la huella).
        self.a.r.escribir(".gitignore", "traza-ignorada.txt\n")
        self.a.r.commit("ignorar")
        salida = os.path.join(self.a.d, "traza-ignorada.txt")
        rc, out, err = correr_cli(["--trazar", "--raiz", self.a.d, "--salida", salida, "--", "/bin/cat",
                                   os.path.join(self.a.d, self.a.cpps[0])], self.a.d)
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(os.path.exists(salida))

    def test_la_huella_ve_un_trackeado_que_matchea_gitignore(self):
        # AC-074.2. Atrapa: la huella con un índice VACÍO: un trackeado que matchea .gitignore (`add -f`)
        # no entra en `add -A` y cambiarlo no cambia la huella (una traza vieja pasaría por de este árbol).
        r = Repo(self)
        r.escribir(".gitignore", "*.dat\n")
        r.escribir("a.txt")
        r.escribir("forzado.dat", "uno\n")
        r.git("add", "-A")
        r.git("add", "-f", "forzado.dat")
        r.git("commit", "-q", "-m", "c")
        m = modulo()
        h0 = m.huella_arbol(r.d)
        self.assertEqual(h0, r.git("rev-parse", "HEAD^{tree}"), "el árbol limpio es el de HEAD")
        r.escribir("forzado.dat", "dos\n")
        self.assertNotEqual(m.huella_arbol(r.d), h0, "el trackeado ignorado cambió")
        os.unlink(os.path.join(r.d, "forzado.dat"))
        self.assertNotEqual(m.huella_arbol(r.d), h0, "y borrado también")
        r.escribir("forzado.dat", "uno\n")
        r.escribir("ignorado.dat", "x\n")
        self.assertEqual(m.huella_arbol(r.d), h0, "lo ignorado y no trackeado no cuenta")


class TestPerfilDeTraza(unittest.TestCase):
    """AC-074.2 (D60): lo que el perfil de `--trazar` deja de registrar. Corre también fuera de macOS: sólo lee el texto
    del perfil y la lista de archivos trackeados."""

    @staticmethod
    def _exclusiones(raiz):
        perfil = modulo().perfil_de_traza(raiz)
        return [re.compile(r.replace('\\"', '"')) for r in re.findall(r'regex #"((?:[^"\\]|\\.)*)"', perfil)]

    def test_ningun_archivo_trackeado_cae_bajo_una_exclusion_del_perfil(self):
        # AC-074.2. Atrapa: una exclusión que tapa una carpeta trackeada (`scripts`, o `.git` sin la barra, que se lleva
        # `.github/`): la traza no vería sus lecturas y la auditoría daría verde sin haberlas contrastado.
        raiz = os.path.realpath(REPO_REAL)
        regex = self._exclusiones(raiz)
        self.assertGreaterEqual(len(regex), 2, "el perfil ya no excluye por regex: este test quedaría vacío")
        p = subprocess.run(["git", "-C", raiz, "ls-files", "-z"], env=_env(), capture_output=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)
        trackeados = [x.decode("utf-8", "surrogateescape") for x in p.stdout.split(b"\0") if x]
        self.assertGreater(len(trackeados), 100)
        tapados = sorted(t for t in trackeados if any(r.search(raiz + "/" + t) for r in regex))
        self.assertEqual(tapados[:5], [], "trackeados bajo una exclusión del perfil (%d)" % len(tapados))

    def test_el_perfil_excluye_lo_que_no_puede_ser_trackeado_y_deja_lo_trackeable(self):
        # AC-074.2 (D60). Atrapa: un perfil que vuelve a reportar el build dir o los objetos de `.git` (`log stream`
        # pierde mensajes), o que se pasa y tapa un nombre parecido: `build-logic/`, un archivo `docs/build`. Es el
        # mismo caso que el de macOS con `sandbox-exec`, sobre las regex del perfil, y corre también en Linux; las
        # raíces con metacaracteres de regex tienen que seguir angostando.
        for raiz in ("/r/repo", "/r/a.b(c)+d[e]"):
            regex = self._exclusiones(raiz)
            tapa = lambda ruta: any(r.search(ruta) for r in regex)
            for rel in ("audio/src/main/cpp/tests/build/ninja.log", "audio/.cxx/x/y.o", "x/build/z.txt", "build/w.txt",
                        ".gradle/g.bin", ".deps/d", ".bench-build/b", "build-san/s", ".kotlin/k", ".git/objects/ab/cd"):
                self.assertTrue(tapa(raiz + "/" + rel), "se reporta: %s (raíz %s)" % (rel, raiz))
            for rel in ("build-logic/s.kts", "buildSrc/b.kt", "docs/build", "x/builder/y.txt", "x/.gradlew", ".github/ci.yml",
                        ".gitignore", "audio/src/main/cpp/f007.cpp"):
                self.assertFalse(tapa(raiz + "/" + rel), "se pierde: %s (raíz %s)" % (rel, raiz))
            self.assertFalse(tapa("/otra" + raiz + "/build/z.txt"), "la regex está anclada a la raíz")


class TestCorredorDeMutantes(unittest.TestCase):
    """AC-074.13: la lógica de «no evaluable acá» de mutate-affected-gates.py. Corre en Linux y en macOS: los tests
    salteados salen de un módulo falso corrido con el unittest real, y la plataforma se pasa."""

    FALSO = (
        "import shutil, sys, unittest\n"
        "class T(unittest.TestCase):\n"
        "    @unittest.skip('sólo macOS')\n"
        "    def test_salta(self): pass\n"
        "    def test_corre(self): pass\n"
        "    def test_cae(self): self.fail('x')\n"
        "    @unittest.skipUnless(sys.platform == 'darwin', 'sólo macOS')\n"
        "    def test_darwin(self): pass\n"
        "    @unittest.skipUnless(shutil.which('no-existe'), 'sin la herramienta')\n"
        "    def test_otro_skip(self): pass\n"
        "    def test_sin_decorar(self): pass\n")

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("mutate_ag", os.path.join(AQUI, "mutate-affected-gates.py"))
        cls.mut = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mut)
        cls.tmp = tempfile.mkdtemp(prefix="wma-mut-falso.")
        cls.archivo = os.path.join(cls.tmp, "t_falso.py")
        with open(cls.archivo, "w", encoding="utf-8") as f:
            f.write(cls.FALSO)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def corrida(self, nombre):
        p = subprocess.run([sys.executable, "-m", "unittest", "-v", "t_falso.T." + nombre], cwd=self.tmp, env=_env(),
                           capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr

    def mutante(self, nombre, *tests):
        return ("g", nombre, "f.py", [], ["T." + t for t in tests])

    def test_un_test_saltado_se_reconoce_y_ninguno_mas_AC_074_13(self):
        # Atrapa: tomar por «saltado» un test que corrió y pasó o que cayó (un mutante que SÍ corre quedaría fuera).
        self.assertTrue(self.mut.salteado(*self.corrida("test_salta")))
        self.assertFalse(self.mut.salteado(*self.corrida("test_corre")))
        self.assertFalse(self.mut.salteado(*self.corrida("test_cae")))
        self.assertFalse(self.mut.salteado(*self.corrida("test_noexiste")))
        self.assertFalse(self.mut.salteado(0, ""))
        self.assertFalse(self.mut.salteado(1, "Ran 1 test in 0.0s\n\nOK (skipped=1)\n"))
        self.assertEqual(self.mut.motivo_del_skip(self.corrida("test_salta")[1]), "sólo macOS")

    def previos(self, *nombres):
        return {"T." + n: self.corrida(n) for n in nombres}

    def test_no_evaluable_es_todo_saltado_y_fuera_de_macos_AC_074_13(self):
        # Atrapa: dar por no evaluable un mutante con algún test que corrió (esconde un sobreviviente), o hacerlo en
        # macOS (donde un test salteado es un sobreviviente de verdad).
        previos = self.previos("test_salta", "test_corre", "test_cae")
        todos = [self.mutante("A", "test_salta"), self.mutante("B", "test_salta", "test_corre"),
                 self.mutante("C", "test_corre"), self.mutante("D", "test_cae"),
                 self.mutante("E", "test_noexiste"), ("g", "F", "f.py", [], [])]
        self.assertEqual(self.mut.no_evaluables(todos, previos, "linux"), {"A": "sólo macOS"})
        self.assertEqual(self.mut.no_evaluables(todos, previos, "darwin"), {})
        self.assertEqual(self.mut.no_evaluables(todos, previos, "win32"), {"A": "sólo macOS"})

    def test_los_marcados_salen_de_los_decoradores_con_darwin_AC_074_13(self):
        # Atrapa: marcar un skip que no es de plataforma (un `skipUnless` por falta de herramienta) o perder uno.
        self.assertEqual(self.mut.tests_solo_macos(self.archivo), {"T.test_darwin"})
        real = self.mut.tests_solo_macos(os.path.join(AQUI, "test-affected-gates.py"))
        self.assertGreater(len(real), 10)
        self.assertTrue(all(x.startswith("TestAuditoria.") for x in real), sorted(real))

    def test_el_tope_exige_que_lo_no_evaluable_sea_exactamente_lo_marcado_AC_074_13(self):
        # Atrapa: un skip nuevo (o un decorador sin `darwin`) que esconde mutantes sin que nadie lo vea, o un marcado
        # que en realidad corre.
        mut = [self.mutante("A", "test_salta"), self.mutante("B", "test_corre"), self.mutante("C", "test_darwin")]
        marcados = {"T.test_salta", "T.test_darwin"}
        self.assertIsNone(self.mut.tope(mut, {"A": "m", "C": "m"}, marcados))
        self.assertIn("de más: ['A']", self.mut.tope(mut, {"A": "m", "C": "m"}, {"T.test_darwin"}))
        self.assertIn("de menos: ['C']", self.mut.tope(mut, {"A": "m"}, marcados))
        self.assertIn("2 != 1", self.mut.tope([mut[0]], {"A": "m", "B": "m"}, marcados))
        self.assertIsNone(self.mut.tope(mut, {}, set()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
