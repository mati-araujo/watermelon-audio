#!/usr/bin/env python3
# ============================================================================
# El test de scripts/gate-final.py (REQ-074: AC-074.1, .6, .7, .8 y .14).
#
#   python3 scripts/test-gate-final.py [Clase.test ...]
#
# Sale != 0 si algo falla. Sólo stdlib. El script a probar sale de GATE_FINAL (default:
# scripts/gate-final.py): el corredor de mutantes apunta a una copia mutada y exige rojo.
# GATE_FINAL_CI es la ruta del workflow que el corredor puede mutar (los tests del YAML están al final).
# Los tests de CLI copian gate-final.py a un tmpdir con un gate-attestation.py falso al lado:
# el script de producción no tiene ninguna puerta trasera para eso.
# Escrito desde los criterios; cada test dice qué bug plausible atrapa.
# ============================================================================
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.environ.get("GATE_FINAL") or os.path.join(AQUI, "gate-final.py")

OCHO = ["lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
        "build", "windows-cross", "cpp-tests-macos", "ios"]
LOCALES = ["build", "ios", "cpp-tests-macos", "windows-cross"]
PENDIBLES = ["ios", "cpp-tests-macos"]
SALTEABLES = ["build", "ios", "cpp-tests-macos"]
BLOQUEAN = ("fallo", "cancelada", "falta", "no se sabe")


def leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def cargar():
    spec = importlib.util.spec_from_file_location("gate_final", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


GF = cargar()


def _afectadas_de(afectadas):
    return set(OCHO) if afectadas is None else set(afectadas) | {"lints"}


def caso(res=None, afectadas=None, atestadas=(), att=None, evento="pull_request", changes="success",
         filtro="decidido", release="false", ajenas=(), propia=True, toca="false", ios_en_runner=None, bases=None, **por_celda):
    """Corre el núcleo con todo en success y todas afectadas, salvo lo que se pida."""
    resultados = {c: "success" for c in OCHO}
    resultados.update(res or {})
    resultados = {c: r for c, r in resultados.items() if r is not None}
    afect = _afectadas_de(afectadas)
    salidas = {c: ("true" if c in afect else "false") for c in OCHO}
    salidas.update(filtro=filtro, release=release)
    salidas["toca-atestacion"] = toca
    if ios_en_runner is not None:
        salidas["ios-en-runner"] = ios_en_runner
    salidas.update({"atestada-" + c: "true" for c in atestadas})
    salidas.update({"base-" + c: v for c, v in (bases or {}).items()})
    return GF.evaluar(changes, salidas, resultados, att or {}, evento, ajenas, cabeza_propia=propia)


def celda(ev, nombre):
    for fila in ev["celdas"]:
        if fila["celda"] == nombre:
            return fila
    raise AssertionError("falta la celda %s" % nombre)


# --- CLI -------------------------------------------------------------------------------------

FALSO = '''\
import glob, json, os, sys
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1] == "bases-verdes":
    rc, out = json.loads(os.environ.get("FAKE_BASES", "[3, \"\"]"))
    sys.stdout.write(out)
    sys.exit(rc)
if sys.argv[1] == "probada-pr":
    jl = os.environ.get("FAKE_JOBS_LOG")
    if jl:
        with open(jl, "w") as f, open(sys.argv[3]) as g:
            f.write(g.read())
    rc, out = json.loads(os.environ.get("FAKE_PR", "[3, \"\"]"))
    sys.stdout.write(out)
    sys.exit(rc)
rc, out = json.loads(os.environ.get("FAKE_ATT", "{}")).get(sys.argv[2], [3, ""])
print(out)
sys.exit(rc)
'''


class Entorno(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wma-test-gf.")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.script = os.path.join(self.tmp, "gate-final.py")
        shutil.copy(SCRIPT, self.script)
        with open(os.path.join(self.tmp, "gate-attestation.py"), "w") as f:
            f.write(FALSO)
        self.log = os.path.join(self.tmp, "llamadas.log")

    def correr(self, args, env=None, script=None, cwd=None):
        e = {k: v for k, v in os.environ.items() if k not in ("NEEDS_JSON", "EVENTO", "REPO_ID", "HEAD_REPO_ID")}
        e.update(PYTHONDONTWRITEBYTECODE="1", FAKE_LOG=self.log)
        e.update(env or {})
        p = subprocess.run([sys.executable, script or self.script] + args, env=e, cwd=cwd,
                           capture_output=True, timeout=120)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")

    def escribir(self, nombre, contenido):
        ruta = os.path.join(self.tmp, nombre)
        with open(ruta, "w", encoding="utf-8", errors="surrogatepass") as f:
            f.write(contenido)
        return ruta

    def llamadas(self):
        if not os.path.exists(self.log):
            return []
        return leer(self.log).splitlines()


def filtro_json(celdas=("lints",), rutas=(), **extra):
    d = {"estado": "decidido", "motivo": "ok", "modo": "rango", "merge_base": "a" * 40,
         "release": False, "celdas": list(celdas),
         "rutas": [{"ruta": r, "celdas": c, "regla": "x", "nativa": False} for r, c in rutas]}
    d.update(extra)
    return json.dumps(d)


def parsear(salida):
    d = {}
    for linea in salida.splitlines():
        k, _, v = linea.partition("=")
        d[k] = v
    return d


class TestSalidas(Entorno):
    def salidas(self, texto, rc=0, resumen=None):
        ruta = self.escribir("f.json", texto) if texto is not None else os.path.join(self.tmp, "no-existe.json")
        args = ["salidas", "--json", ruta, "--rc", str(rc)]
        if resumen:
            args += ["--resumen", resumen]
        return self.correr(args)

    def test_decidido_da_una_linea_por_celda_AC_074_1(self):
        # AC-074.1: la unión de celdas del filtro se traduce celda a celda; un bug que dejara todo
        # en true volvería inútil al filtro.
        rc, out, _ = self.salidas(filtro_json(["lints", "build", "ios"], [("harness/a.kt", ["build", "ios"])]))
        self.assertEqual(rc, 0)
        d = parsear(out)
        self.assertEqual({c: d[c] for c in OCHO},
                         {c: ("true" if c in ("lints", "build", "ios") else "false") for c in OCHO})
        self.assertEqual(d["filtro"], "decidido")
        self.assertEqual(d["release"], "false")

    def test_release_se_copia_AC_074_1(self):
        # AC-074.1: con release=true las pendibles dejan de serlo; perder el bit lo relaja.
        d = parsear(self.salidas(filtro_json(["lints"], release=True))[1])
        self.assertEqual(d["release"], "true")

    def test_rutas_vacias_con_lints_es_valido_y_no_es_salida_vacia_AC_074_1(self):
        # AC-074.1: «sólo prosa» (rutas vacías, celdas [lints]) decide; tomarlo por vacío lo volvería «todas».
        rc, out, _ = self.salidas(filtro_json(["lints"], []))
        d = parsear(out)
        self.assertEqual(d["filtro"], "decidido")
        self.assertEqual([c for c in OCHO if d[c] == "true"], ["lints"])

    def test_cada_entrada_invalida_da_las_ocho_en_true_AC_074_1(self):
        # AC-074.1: ante cualquier duda el filtro «no sabe» y todas las celdas corren.
        base = json.loads(filtro_json(["lints", "build"], [("a", ["build"])]))

        def con(**kw):
            d = dict(base)
            d.update(kw)
            return json.dumps(d)

        def sin(k):
            d = dict(base)
            del d[k]
            return json.dumps(d)

        casos = {
            "rc 3": (filtro_json(["lints"]), 3), "rc 2": (filtro_json(["lints"]), 2),
            "rc 1": (filtro_json(["lints"]), 1), "vacío": ("", 0), "ausente": (None, 0),
            "no json": ("{no", 0), "lista": ("[]", 0), "estado raro": (con(estado="quizá"), 0),
            "indeterminado": (con(estado="indeterminado"), 0), "sin celdas": (sin("celdas"), 0),
            "celdas null": (con(celdas=None), 0), "celdas texto": (con(celdas="lints"), 0),
            "celda desconocida": (con(celdas=["lints", "mac"], rutas=[]), 0),
            "celda repetida": (con(celdas=["lints", "build", "build"], rutas=[]), 0),
            "sin lints": (con(celdas=["build"], rutas=[]), 0),
            "celda no texto": (con(celdas=["lints", 3]), 0),
            "celda mayúscula": (con(celdas=["lints", "Build"]), 0),
            "release no bool": (con(release="false"), 0), "release null": (con(release=None), 0),
            "rutas no lista": (con(rutas="x"), 0), "ruta no dict": (con(rutas=["x"]), 0),
            "ruta sin celdas": (con(rutas=[{"ruta": "a"}]), 0),
            "ruta con celdas texto": (con(rutas=[{"ruta": "a", "celdas": "build"}]), 0),
            "la unión no cierra": (con(rutas=[{"ruta": "a", "celdas": ["ios"]}]), 0),
        }
        for nombre, (texto, rc_filtro) in casos.items():
            with self.subTest(nombre):
                rc, out, err = self.salidas(texto, rc_filtro)
                self.assertEqual(rc, 0, err)
                d = parsear(out)
                self.assertEqual([d[c] for c in OCHO], ["true"] * 8)
                self.assertNotEqual(d["filtro"], "decidido")
                self.assertEqual(d["release"], "true")

    def test_indeterminado_se_distingue_de_invalido_AC_074_1(self):
        # AC-074.1: el vocabulario cerrado distingue «el filtro no pudo» (rc 3) de «salida corrupta».
        self.assertEqual(parsear(self.salidas(filtro_json(["lints"]), 3)[1])["filtro"], "indeterminado")
        self.assertEqual(parsear(self.salidas("{no", 0)[1])["filtro"], "invalido")

    def test_stdout_solo_lleva_vocabulario_cerrado_AC_074_8(self):
        # AC-074.8: un motivo o una ruta hostil jamás llega a $GITHUB_OUTPUT.
        hostil = "::set-output name=x::1\n##[error]x\nbuild=false"
        texto = filtro_json(["lints"], [(hostil, ["lints"])], motivo=hostil)
        for t, rc in ((texto, 0), (filtro_json(["lints"], motivo=hostil, estado=hostil), 0), (texto, 3),
                      (filtro_json(["lints"], motivo=hostil, estado="indeterminado"), 0)):
            _, out, err = self.salidas(t, rc)
            patron = re.compile(r"^(%s|filtro|release)=(true|false|decidido|indeterminado|invalido)$" % "|".join(OCHO))
            for linea in out.splitlines():
                self.assertRegex(linea, patron)
            self.assertEqual(len(out.splitlines()), 10)
            self.assertNotIn("set-output", out + err)

    def test_resumen_lista_ruta_y_celdas_AC_074_1(self):
        # AC-074.1: el resumen deja ver por qué cada celda corre.
        r = os.path.join(self.tmp, "r.md")
        self.salidas(filtro_json(["lints", "build"], [("harness/app.kt", ["build"])]), resumen=r)
        t = leer(r)
        self.assertIn("harness/app.kt", t)
        self.assertIn("build", t)

    def test_resumen_con_tope_de_100_filas_AC_074_1(self):
        # AC-074.1: un PR enorme no desborda el resumen de GitHub; se dice cuántas faltan.
        rutas = [("dir/f%03d.kt" % i, ["build"]) for i in range(130)]
        r = os.path.join(self.tmp, "r.md")
        self.salidas(filtro_json(["lints", "build"], rutas), resumen=r)
        t = leer(r)
        self.assertIn("f099.kt", t)
        self.assertNotIn("f100.kt", t)
        self.assertRegex(t, r"y 30 m[aá]s")

    def test_resumen_se_agrega_no_se_pisa_AC_074_1(self):
        # AC-074.1: el archivo de resumen es compartido por todos los pasos del job.
        r = self.escribir("r.md", "previo\n")
        self.salidas(filtro_json(["lints"]), resumen=r)
        t = leer(r)
        self.assertTrue(t.startswith("previo\n"))
        self.assertGreater(len(t), 8)

    def test_resumen_invalido_dice_que_corren_todas_AC_074_1(self):
        # AC-074.1: si el filtro no decide, el resumen lo dice en vez de quedar mudo.
        r = os.path.join(self.tmp, "r.md")
        self.salidas("{no", resumen=r)
        self.assertRegex(leer(r).lower(), r"todas")

    def test_rutas_hostiles_no_rompen_el_resumen_AC_074_8(self):
        # AC-074.8: las rutas son datos hostiles: sin cerrar la tabla, sin HTML, enlaces, menciones ni comandos.
        hostiles = ["a|b", "x\ny", "<img src=x onerror=1>", "[l](http://e.com)", "@usuario", "::error::pwn",
                    "##[warning]x", "a\x1b[31m", "a b", "a‮b", "\x9b", "z" * 5000, "n\udcffm"]
        rutas = [(h, ["lints"]) for h in hostiles]
        r = os.path.join(self.tmp, "r.md")
        rc, out, err = self.salidas(filtro_json(["lints"], rutas), resumen=r)
        self.assertEqual(rc, 0, err)
        t = leer(r)
        filas = [l for l in t.splitlines() if l.startswith("| ") and "---" not in l][1:]
        self.assertEqual(len(filas), len(hostiles))
        for f in filas:
            self.assertEqual(f.count("|"), 3, f)
            self.assertLess(len(f), 400)
        for malo in ("<", ">", "@", "::", "##[", "](", "\x1b", " ", "‮", "\x9b"):
            self.assertNotIn(malo, t)
        self.assertNotRegex(t, "[\ud800-\udfff]")

    def test_resumen_del_filtro_indeterminado_sanea_su_motivo_AC_074_8(self):
        # AC-074.8: el motivo que trae el filtro es texto ajeno también en el resumen.
        r = os.path.join(self.tmp, "r.md")
        self.salidas(filtro_json(["lints"], motivo="x\n::error::pwn @alguien <b>", estado="indeterminado"), resumen=r)
        t = leer(r)
        for malo in ("::", "@", "<b>"):
            self.assertNotIn(malo, t)
        self.assertEqual(len(t.splitlines()), 3)

    def test_resumen_que_no_se_puede_escribir_es_rc_3_AC_074_7(self):
        # AC-074.7: un error propio nunca queda verde: el YAML cae a «todas».
        rc, out, err = self.salidas(filtro_json(["lints"]), resumen=os.path.join(self.tmp, "no", "r.md"))
        self.assertEqual(rc, 3)
        self.assertTrue(err.strip())


class TestSanear(unittest.TestCase):
    HOSTILES = ["a\nb", "a\rb", "a\tb", "\x1b[31mx", "a b", "a b", "a‮b", "a⁦b",
                "a\x85b", "a\x9bb", "a\x00b", "a|b", "<script>x</script>", "a&amp;b", "[l](http://e.com)",
                "![i](http://e.com/x.png)", "@usuario", "@org/equipo", "::error::x", "::set-output name=a::b",
                "##[warning]x", "#123 cierra", "a  b   c", "`código`", "*negrita*", "~~x~~", "a\\b", "a\udcffb", "z" * 10000, "", "   "]

    def test_una_sola_linea_y_sin_nada_activo_AC_074_8(self):
        # AC-074.8: una única función cubre todo texto ajeno; cada clase de inyección tiene su caso.
        for h in self.HOSTILES:
            with self.subTest(repr(h[:30])):
                s = GF.sanear(h)
                self.assertIsInstance(s, str)
                s.encode("utf-8")
                self.assertEqual(s, " ".join(s.split()) if s.strip() else s)
                self.assertLessEqual(len(s), 200)
                for malo in ("\n", "\r", "|", "<", ">", "&", "@", "::", "##[", "[", "]", "(", ")", "`",
                             "*", "~", "\\", "!", "#", " ", " ", "‮", "⁦", "\x1b", "\x85", "\x9b", "\x00"):
                    self.assertNotIn(malo, s)

    def test_lo_inocente_se_lee_AC_074_8(self):
        # AC-074.8: sanear no destruye rutas normales: un nombre ilegible no ayuda a quien revisa.
        self.assertEqual(GF.sanear("audio/src/main/cpp/core/x_y.cpp"), "audio/src/main/cpp/core/x_y.cpp")
        self.assertEqual(GF.sanear("sin cambios en rutas"), "sin cambios en rutas")

    def test_acota_el_largo_AC_074_8(self):
        # AC-074.8: una ruta de 10 000 caracteres no infla el resumen.
        self.assertLessEqual(len(GF.sanear("a" * 10000)), 200)
        self.assertLess(len(GF.sanear("a" * 10000, 20)), 40)

    def test_no_texto_tambien_se_sanea_AC_074_8(self):
        # AC-074.8: lo que el JSON trae con un tipo inesperado (número, lista, None) no rompe.
        for v in (None, 3, ["a", "b"], {"a": 1}, b"x\xffy"):
            self.assertIsInstance(GF.sanear(v), str)


class TestNucleo(unittest.TestCase):
    def test_todo_verde_AC_074_6(self):
        # AC-074.6: todas afectadas y en success corren; nada se da por atestado sin serlo.
        ev = caso()
        self.assertEqual({f["estado"] for f in ev["celdas"]}, {"corrida"})
        self.assertFalse(ev["bloquea"])
        self.assertEqual(ev["contradicciones"], [])

    def test_el_orden_y_las_ocho_celdas_AC_074_6(self):
        # AC-074.6: la tabla siempre trae las 8 celdas, en el orden del filtro.
        self.assertEqual([f["celda"] for f in caso()["celdas"]], OCHO)
        self.assertEqual(list(GF.CELDAS), OCHO)

    def test_exigible_que_falta_bloquea_AC_074_6(self):
        # AC-074.6: una celda exigible salteada y sin atestación vigente no puede dar verde.
        for c in ("build", "windows-cross", "cpp-tests", "cpp-tests-tsan"):
            with self.subTest(c):
                ev = caso({c: "skipped"})
                self.assertEqual(celda(ev, c)["estado"], "falta")
                self.assertTrue(ev["bloquea"])
                self.assertIn("otro run: no se sabe", celda(ev, c)["motivo"])

    def test_atestacion_vigente_cubre_una_celda_local_AC_074_6(self):
        # AC-074.6: la atestación vigente es la única prueba aceptada de una celda local no corrida.
        ev = caso({"build": "skipped"}, att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "atestada")
        self.assertFalse(ev["bloquea"])

    def test_atestacion_no_cubre_una_celda_linux_AC_074_6(self):
        # AC-074.6: una celda Linux sin correr es siempre exigible, aunque llegue una «vigente» inventada.
        ev = caso({"cpp-tests": "skipped"}, att={"cpp-tests": "vigente"})
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "falta")

    def test_pendible_sin_correr_no_bloquea_pero_se_nombra_AC_074_6(self):
        # AC-074.6: ios y macOS pueden no correr en CI; no se da por probadas y el resumen las nombra.
        for c in PENDIBLES:
            with self.subTest(c):
                ev = caso({c: "skipped"})
                f = celda(ev, c)
                self.assertEqual(f["estado"], "pendiente")
                self.assertFalse(f["bloquea"])
                self.assertFalse(ev["bloquea"])
                self.assertIn("otro run: no se sabe", f["motivo"])
                self.assertEqual(ev["pendientes"], [c])
                self.assertIn(c, GF.resumen(ev, "pull_request"))

    def test_pendible_con_atestacion_vigente_esta_atestada_AC_074_6(self):
        # AC-074.6: con prueba vigente la pendible deja de estar pendiente.
        ev = caso({"ios": "skipped"}, att={"ios": "vigente"})
        self.assertEqual(celda(ev, "ios")["estado"], "atestada")
        self.assertEqual(ev["pendientes"], [])

    def test_pendible_que_fallo_bloquea_AC_074_6(self):
        # AC-074.6: pendible es «puede no correr», no «puede fallar».
        for c in PENDIBLES:
            with self.subTest(c):
                ev = caso({c: "failure"})
                self.assertEqual(celda(ev, c)["estado"], "fallo")
                self.assertTrue(ev["bloquea"])
                self.assertEqual(ev["pendientes"], [])

    def test_pendible_cancelada_bloquea_AC_074_6(self):
        # AC-074.6: una cancelación no es una prueba ni una ausencia tolerable.
        for c in PENDIBLES:
            with self.subTest(c):
                ev = caso({c: "cancelled"})
                self.assertEqual(celda(ev, c)["estado"], "cancelada")
                self.assertTrue(ev["bloquea"])

    def test_changes_en_failure_bloquea_AC_074_6(self):
        # AC-074.6: si el filtro mismo falló no se sabe qué corría: todo afectado y bloqueado.
        ev = caso(changes="failure", afectadas=["build"], res={"ios": "skipped", "build": "skipped"})
        self.assertTrue(ev["bloquea"])
        self.assertIn("changes", " ".join(n for n, _ in ev["bloqueos"]))
        self.assertTrue(all(f["afectada"] for f in ev["celdas"]))
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "corrida")

    def test_changes_distinto_de_success_bloquea_AC_074_6(self):
        # AC-074.6: cancelled, skipped o ausente también.
        for ch in ("cancelled", "skipped", None, "raro"):
            with self.subTest(ch):
                self.assertTrue(caso(changes=ch)["bloquea"])

    def test_cabeza_ajena_que_toca_la_atestacion_bloquea_AC_074_6(self):
        # AC-074.6 (D82, D99): un fork que toca `.github/local-gate.json` queda en rojo aunque todo esté verde;
        # vacío, ausente o cualquier cosa que no sea exactamente «false» cuenta como que sí (fail-closed).
        salidas = {c: "true" for c in OCHO}
        salidas.update(filtro="decidido", release="false")
        for v in ("true", "", "False", "raro", " false", None):
            with self.subTest(v):
                s = dict(salidas)
                if v is not None:
                    s["toca-atestacion"] = v
                ev = GF.evaluar("success", s, {c: "success" for c in OCHO}, {}, "pull_request", cabeza_propia=False)
                self.assertTrue(ev["bloquea"])
                self.assertIn("toca-atestacion", " ".join(n for n, _ in ev["bloqueos"]))
                self.assertIn("local-gate.json", " ".join(m for _, m in ev["bloqueos"]))

    def test_cabeza_ajena_que_no_toca_la_atestacion_no_bloquea_AC_074_6(self):
        # AC-074.6 (D82): un fork que no toca el sello es mergeable con todo verde; el rojo no es por ser de un fork.
        ev = caso(propia=False, toca="false")
        self.assertFalse(ev["bloquea"])
        self.assertEqual(ev["bloqueos"], [])

    def test_cabeza_propia_o_push_con_toca_true_no_bloquea_AC_074_6(self):
        # AC-074.6 (D82): quien tiene escritura en el repo puede tocar su propio sello; en push no hay cabeza de fork.
        self.assertFalse(caso(propia=True, toca="true")["bloquea"])
        self.assertFalse(caso(propia=False, toca="true", evento="push")["bloquea"])

    def test_la_atestacion_no_cubre_a_una_cabeza_ajena_AC_074_6(self):
        # AC-074.6 (D74): aunque alguien le pase una atestación «vigente», con cabeza ajena no prueba nada.
        ev = caso({"build": "skipped"}, propia=False, toca="false", att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        ev = caso({"build": "skipped"}, propia=True, att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "atestada")

    def test_skipped_de_una_afectada_no_es_verde_AC_074_6(self):
        # AC-074.6: skipped de una celda afectada nunca figura corrida ni pasada.
        ev = caso({"cpp-tests-asan": "skipped"})
        f = celda(ev, "cpp-tests-asan")
        self.assertEqual(f["estado"], "falta")
        self.assertTrue(f["bloquea"])

    def test_ios_salteado_en_un_pr_decidido_dice_que_no_corre_en_el_runner_AC_074_6(self):
        # AC-074.6: el motivo de un `ios` pendiente nombra la regla (D10), no un salto inexplicado.
        ev = caso({"ios": "skipped"}, ios_en_runner="false")
        self.assertIn("no corre en el runner", celda(ev, "ios")["motivo"])
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        ev = caso({"ios": "skipped"}, ios_en_runner="true", release="true")
        self.assertNotIn("no corre en el runner", celda(ev, "ios")["motivo"])

    def test_filtro_indeterminado_todas_afectadas_AC_074_6(self):
        # AC-074.6: con filtro indeterminado, un «false» suelto no exime a nadie.
        ev = caso(filtro="indeterminado", res={"cpp-tests": "skipped"}, afectadas=["build"])
        self.assertTrue(all(f["afectada"] for f in ev["celdas"]))
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "falta")
        self.assertTrue(ev["bloquea"])

    def test_afectada_solo_si_es_exactamente_false_AC_074_6(self):
        # AC-074.6: «False», vacío o ausente cuentan como afectada; un bug de comparación laxa exime de más.
        for v in ("False", "", "FALSE", " false", None):
            with self.subTest(v):
                salidas = {c: "true" for c in OCHO}
                salidas.update(filtro="decidido", release="false", **{"toca-atestacion": "false"})
                if v is None:
                    del salidas["cpp-tests"]
                else:
                    salidas["cpp-tests"] = v
                ev = GF.evaluar("success", salidas, {c: "skipped" for c in OCHO}, {}, "pull_request")
                self.assertTrue(celda(ev, "cpp-tests")["afectada"])

    def test_lints_siempre_afectada_AC_074_6(self):
        # AC-074.6: el lint corre siempre; un «false» en su salida no lo exime.
        salidas = {c: "false" for c in OCHO}
        salidas.update(filtro="decidido", release="false", **{"toca-atestacion": "false"})
        ev = GF.evaluar("success", salidas, {c: "skipped" for c in OCHO}, {}, "pull_request")
        self.assertTrue(celda(ev, "lints")["afectada"])
        self.assertEqual(celda(ev, "lints")["estado"], "falta")
        self.assertEqual(celda(ev, "build")["estado"], "no-afectada")

    def test_resultado_desconocido_o_job_ausente_no_se_sabe_AC_074_6(self):
        # AC-074.6: lo que no se reconoce nunca es verde.
        for r in ("raro", "", "Success", "PASS", None):
            with self.subTest(r):
                ev = caso({"cpp-tests": r} if r is not None else {})
                if r is None:
                    ev = caso(res={"cpp-tests": None})
                    self.assertEqual(len(ev["celdas"]), 8)
                f = celda(ev, "cpp-tests")
                self.assertEqual(f["estado"], "no se sabe")
                self.assertTrue(ev["bloquea"])

    def test_clave_ajena_en_needs_bloquea_y_se_nombra_saneada_AC_074_6(self):
        # AC-074.6: un job nuevo que nadie mapeó no puede pasar inadvertido.
        ev = caso(ajenas=("gate-final\n::error::x",))
        self.assertTrue(ev["bloquea"])
        texto = " ".join(n + m for n, m in ev["bloqueos"])
        self.assertIn("gate-final", texto)
        self.assertNotIn("::", texto)
        self.assertNotIn("\n", texto)

    def test_atestacion_ilegible_nunca_prueba_AC_074_6(self):
        # AC-074.6: rc 2/3, techo o falta de lanzador es «no se sabe», no «vigente» ni «no vigente».
        ev = caso({"ios": "skipped", "build": "skipped"}, att={"ios": "no-se-sabe", "build": "no-se-sabe"})
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        for c in ("ios", "build"):
            self.assertIn("no se sabe", celda(ev, c)["motivo"].lower().replace("otro run: no se sabe", ""))

    def test_lint_rojo_con_cpp_tests_salteado_AC_074_6(self):
        # AC-074.6: el lint rojo y su cadena de saltos bloquean; no es una contradicción.
        ev = caso({"lints": "failure", "cpp-tests": "skipped"})
        self.assertEqual(celda(ev, "lints")["estado"], "fallo")
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "falta")
        self.assertTrue(ev["bloquea"])
        self.assertEqual(ev["contradicciones"], [])

    def test_celda_no_afectada_que_corrio_y_fallo_es_contradiccion_AC_074_6(self):
        # AC-074.6: si el filtro dijo «no la afecta» y rompió, el filtro miente: se nombra la celda.
        for c in ("build", "ios", "windows-cross", "cpp-tests-tsan"):
            with self.subTest(c):
                ev = caso({c: "failure"}, afectadas=[x for x in OCHO if x != c])
                self.assertEqual(ev["contradicciones"], [c])
                self.assertEqual(celda(ev, c)["estado"], "fallo")
                self.assertTrue(ev["bloquea"])

    def test_cancelada_no_es_contradiccion_AC_074_6(self):
        # AC-074.6: cancelar una celda no afectada no prueba nada contra el filtro.
        ev = caso({"build": "cancelled"}, afectadas=["ios"])
        self.assertEqual(ev["contradicciones"], [])

    def test_contradiccion_de_cpp_tests_con_lint_rojo_aclara_el_duplicado_AC_074_6(self):
        # AC-074.6: cpp-tests repite el lint; con lints rojo la contradicción puede ser eso. Sigue siéndolo.
        sin_lint = caso({"cpp-tests": "failure"}, afectadas=["build"])
        con_lint = caso({"cpp-tests": "failure", "lints": "failure"}, afectadas=["build"])
        self.assertEqual(con_lint["contradicciones"], ["cpp-tests"])
        self.assertIn("lint", celda(con_lint, "cpp-tests")["motivo"].lower())
        self.assertNotIn("duplicado", celda(sin_lint, "cpp-tests")["motivo"].lower())
        self.assertIn("duplicado", celda(con_lint, "cpp-tests")["motivo"].lower())

    def test_solo_prosa_dice_no_afectada_AC_074_6(self):
        # AC-074.6: un cambio de docs deja a todo menos lints en «no-afectada», corra o no.
        salteadas = {c: "skipped" for c in OCHO if c != "lints"}
        ev = caso(salteadas, afectadas=[])
        self.assertEqual(celda(ev, "lints")["estado"], "corrida")
        for c in OCHO[1:]:
            self.assertEqual(celda(ev, c)["estado"], "no-afectada")
        self.assertFalse(ev["bloquea"])
        ev = caso(afectadas=[])
        self.assertEqual(celda(ev, "build")["estado"], "no-afectada")
        self.assertIn("igual corrió", celda(ev, "build")["motivo"])

    def test_no_afectada_con_el_filtro_en_duda_no_se_exime_AC_074_6(self):
        # AC-074.6: «no-afectada» exige filtro decidido y changes en success.
        for kw in ({"filtro": "invalido"}, {"filtro": ""}, {"changes": "failure"}):
            with self.subTest(kw):
                ev = caso(afectadas=[], **kw)
                self.assertNotIn("no-afectada", {f["estado"] for f in ev["celdas"]})

    def test_push_con_atestacion_vigente_no_cuenta_AC_074_6(self):
        # AC-074.6: en push la atestación no cuenta; el resumen lo dice.
        ev = caso({"build": "skipped", "ios": "skipped"}, evento="push",
                  att={"build": "vigente", "ios": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        self.assertIn("no cuenta en push", celda(ev, "build")["motivo"])
        self.assertTrue(ev["bloquea"])

    def test_release_con_ios_pendiente_bloquea_AC_074_6(self):
        # AC-074.6: en un release nada es pendible.
        ev = caso({"ios": "skipped", "cpp-tests-macos": "skipped"}, release="true")
        self.assertEqual(celda(ev, "ios")["estado"], "falta")
        self.assertEqual(celda(ev, "cpp-tests-macos")["estado"], "falta")
        self.assertTrue(ev["bloquea"])
        self.assertEqual(ev["pendientes"], [])

    def test_release_que_no_es_false_no_habilita_pendientes_AC_074_6(self):
        # AC-074.6: sólo «false» exacto relaja; ausente o raro, no.
        for r in ("", "False", None, "raro"):
            with self.subTest(r):
                self.assertEqual(celda(caso({"ios": "skipped"}, release=r), "ios")["estado"], "falta")

    def test_skipped_por_la_atestacion_sin_vigente_no_prueba_AC_074_6(self):
        # AC-074.6: `changes` verificó la atestación y el job quedó skipped; sin entrada vigente por celda no probó nada.
        ev = caso({c: "skipped" for c in SALTEABLES}, atestadas=SALTEABLES, att={})
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        self.assertEqual(celda(ev, "cpp-tests-macos")["estado"], "pendiente")
        self.assertTrue(ev["bloquea"])
        for c in ("build", "ios"):
            self.assertIn("lo salteó la atestación", celda(ev, c)["motivo"])
            self.assertIn("otro run: no se sabe", celda(ev, c)["motivo"])

    def test_skipped_por_la_atestacion_con_vigente_esta_atestada_AC_074_6(self):
        # AC-074.6: con la entrada vigente por celda sí.
        ev = caso({"build": "skipped"}, atestadas=["build"], att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "atestada")
        self.assertIn("lo salteó la atestación", celda(ev, "build")["motivo"])
        self.assertFalse(ev["bloquea"])

    def test_un_success_siempre_corrio_aunque_changes_diga_atestada_AC_074_6(self):
        # AC-074.6: un job en success corrió de verdad; el flag de `changes` no lo vuelve «sin prueba».
        ev = caso(atestadas=SALTEABLES, att={})
        for c in SALTEABLES:
            self.assertEqual(celda(ev, c)["estado"], "corrida", c)
            self.assertNotIn("atestación", celda(ev, c)["motivo"], c)

    def test_atestada_solo_vale_si_es_true_AC_074_6(self):
        # AC-074.6: el output llega como texto «true»; ausente, vacío o raro no explica nada.
        for v in ("false", "", "True", "1", "raro"):
            with self.subTest(v):
                salidas = {c: "true" for c in OCHO}
                salidas.update(filtro="decidido", release="false", **{"toca-atestacion": "false", "atestada-build": v})
                ev = GF.evaluar("success", salidas, {**{c: "success" for c in OCHO}, "build": "skipped"}, {}, "pull_request")
                self.assertNotIn("lo salteó la atestación", celda(ev, "build")["motivo"])
                self.assertEqual(celda(ev, "build")["estado"], "falta")

    def test_atestada_se_ignora_fuera_de_las_tres_celdas_AC_074_6(self):
        # AC-074.6: sólo build, ios y cpp-tests-macos publican `atestada-*`; en otra celda no explica un skipped.
        ev = caso({"cpp-tests": "skipped", "windows-cross": "skipped"}, atestadas=["cpp-tests", "windows-cross"],
                  att={"windows-cross": "vigente"})
        for c in ("cpp-tests", "windows-cross"):
            self.assertNotIn("lo salteó la atestación", celda(ev, c)["motivo"], c)
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "falta")

    def test_atestada_en_push_se_ignora_AC_074_6(self):
        # AC-074.6: fuera de pull_request la atestación no cuenta: el skipped queda sin explicar.
        ev = caso({"build": "skipped"}, atestadas=["build"], evento="push", att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertNotIn("lo salteó la atestación", celda(ev, "build")["motivo"])

    def test_skipped_y_no_afectada_con_atestada_es_no_afectada_AC_074_6(self):
        # AC-074.6: si el filtro no la afecta, no se exige prueba aunque `changes` la haya dado por atestada.
        ev = caso({"build": "skipped"}, atestadas=["build"], afectadas=["ios"])
        self.assertEqual(celda(ev, "build")["estado"], "no-afectada")
        self.assertIn("no corrió", celda(ev, "build")["motivo"])

    def test_nunca_aparece_la_palabra_pass_AC_074_6(self):
        # AC-074.6: el resumen no habla de «pass»; ni skipped ni nada no corrido figura como pasado.
        for ev in (caso(), caso({"ios": "skipped", "build": "failure"}), caso(afectadas=[])):
            self.assertNotIn("pass", GF.resumen(ev, "pull_request").lower())

    def test_resultado_desconocido_hostil_va_saneado_AC_074_8(self):
        # AC-074.8: un resultado ajeno llega al resumen: sin saltos de línea ni comandos de workflow.
        ev = caso({"build": "ok\n::error::x |\n## [t](u) @alguien <b>"})
        t = GF.resumen(ev, "pull_request")
        for malo in ("::", "@", "<b>", "](u)"):
            self.assertNotIn(malo, t)
        filas = [l for l in t.splitlines() if l.startswith("| build ")]
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0].count("|"), 5)


class TestTabla(unittest.TestCase):
    def test_tabla_exhaustiva_invariantes_AC_074_6(self):
        # AC-074.6: el producto resultado x afectada x atestación x atestada x release x celda cumple
        # invariantes simples; atrapa la combinación que un caso a mano no pensó.
        resultados = ["success", "failure", "cancelled", "skipped", None, "raro"]
        n = 0
        for res, afect, att, atestada, release, c, evento in itertools.product(
                resultados, (True, False), ("vigente", "no-vigente", "no-se-sabe", "no-aplica"),
                (True, False), ("false", "true"), OCHO, ("pull_request", "push")):
            n += 1
            ev = caso({c: res}, afectadas=[c] if afect else [], atestadas=[c] if atestada else [],
                      att={c: att}, release=release, evento=evento)
            f = celda(ev, c)
            msg = "%s %s afect=%s att=%s atestada=%s rel=%s %s -> %s" % (c, res, afect, att, atestada, release, evento, f["estado"])
            afectada = afect or c == "lints"
            self.assertEqual(f["afectada"], afectada, msg)
            self.assertEqual(f["bloquea"], f["estado"] in BLOQUEAN, msg)
            if f["bloquea"]:
                self.assertTrue(ev["bloquea"], msg)
            if res == "failure":
                self.assertEqual(f["estado"], "fallo", msg)
            if res == "cancelled":
                self.assertEqual(f["estado"], "cancelada", msg)
            if res in (None, "raro"):
                self.assertEqual(f["estado"], "no se sabe", msg)
            if f["estado"] == "corrida":
                self.assertEqual(res, "success", msg)
                self.assertTrue(afectada, msg)
            if res == "success" and afectada:
                self.assertEqual(f["estado"], "corrida", msg)
            if f["estado"] == "atestada":
                self.assertEqual(res, "skipped", msg)
                self.assertTrue(afectada, msg)
                self.assertEqual(att, "vigente", msg)
                self.assertEqual(evento, "pull_request", msg)
                self.assertIn(c, LOCALES, msg)
            if f["estado"] == "pendiente":
                self.assertIn(c, PENDIBLES, msg)
                self.assertEqual(release, "false", msg)
                self.assertEqual(res, "skipped", msg)
                self.assertFalse(f["bloquea"], msg)
            if f["estado"] == "falta":
                self.assertEqual(res, "skipped", msg)
                self.assertTrue(afectada, msg)
            if f["estado"] == "no-afectada":
                self.assertFalse(afectada, msg)
                self.assertIn(res, ("success", "skipped"), msg)
            if not afectada and res in ("success", "skipped") and not (evento == "push" and res == "skipped"):
                self.assertEqual(f["estado"], "no-afectada", msg)
            if not afectada and evento == "push" and res == "skipped":  # AC-074.8: sin base legible no es probada
                self.assertEqual(f["estado"], "no se sabe", msg)
            if f["estado"] in ("pendiente", "falta"):
                self.assertIn("otro run: no se sabe", f["motivo"], msg)
            # Ningún motivo afirma una corrida que el job no hizo (lo negado, «no corrió», no cuenta).
            afirma_corrida = re.search(r"(?<!no )corrió", f["motivo"]) is not None
            if afirma_corrida:
                self.assertEqual(res, "success", msg)
            if "lo salteó la atestación" in f["motivo"]:
                self.assertEqual(res, "skipped", msg)
                self.assertTrue(atestada and c in SALTEABLES and evento == "pull_request", msg)
            self.assertEqual(c in ev["contradicciones"], (not afectada and res == "failure"), msg)
        self.assertEqual(n, 6 * 2 * 4 * 2 * 2 * 8 * 2)


class TestVeredictoCli(Entorno):
    def needs(self, res=None, afectadas=None, atestadas=(), changes="success", filtro="decidido",
              release="false", toca="false", extra=None):
        afect = _afectadas_de(afectadas)
        n = {c: {"result": (res or {}).get(c, "success"), "outputs": {}} for c in OCHO}
        for c, r in list((res or {}).items()):
            if r is None:
                del n[c]
        salidas = {c: ("true" if c in afect else "false") for c in OCHO}
        salidas.update(filtro=filtro, release=release)
        salidas["toca-atestacion"] = toca
        salidas.update({"atestada-" + c: "true" for c in atestadas})
        n["changes"] = {"result": changes, "outputs": salidas}
        n.update(extra or {})
        return json.dumps(n)

    def veredicto(self, needs, evento="pull_request", att=None, resumen=True, extra_args=(), repo_id="987", head_repo_id="987"):
        env = {"EVENTO": evento, "FAKE_ATT": json.dumps(att or {}), "REPO_ID": repo_id, "HEAD_REPO_ID": head_repo_id}
        if needs is not None:
            env["NEEDS_JSON"] = needs
        r = os.path.join(self.tmp, "resumen.md")
        if os.path.exists(r):
            os.remove(r)
        args = ["veredicto"] + (["--resumen", r] if resumen else []) + list(extra_args)
        rc, out, err = self.correr(args, env)
        return rc, out, err, (leer(r) if os.path.exists(r) else "")

    def vigentes(self, *celdas):
        return {c: [0, "vigente: la prueba cubre el árbol"] for c in celdas}

    def test_todo_verde_pasa_y_rc_0_AC_074_7(self):
        # AC-074.7: el veredicto decide: verde es rc 0 y el resumen dice que pasa, sin hablar de sombra.
        rc, out, err, md = self.veredicto(self.needs())
        self.assertEqual(rc, 0, err)
        self.assertIn("Veredicto: pasa", md)
        self.assertNotIn("Veredicto: bloquea", md)
        self.assertEqual(out.strip(), md.strip())
        self.assertNotRegex(md.lower(), r"sombra|habría|informativo")
        self.assertNotIn("pass", md.lower())

    def test_resumen_con_la_tabla_de_las_ocho_AC_074_7(self):
        # AC-074.7: celda | afectada | estado | motivo, una fila por celda.
        _, _, _, md = self.veredicto(self.needs())
        self.assertRegex(md, r"\| *celda *\| *afectada *\| *estado *\| *motivo *\|")
        for c in OCHO:
            self.assertEqual(len([l for l in md.splitlines() if l.startswith("| %s " % c)]), 1, c)

    def test_un_bloqueo_es_rc_1_y_dice_que_bloquea_AC_074_7(self):
        # AC-074.7: gate-final deja de ser sombra: un veredicto bloqueante es rc 1 y nombra cada celda con su motivo.
        # Bug: salir 0 con «Veredicto: bloquea» deja mergeable un PR con una celda exigible sin prueba.
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped", "cpp-tests": "failure"}))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)
        self.assertNotIn("Veredicto: pasa", md)
        self.assertRegex(md, r"(?s)Veredicto: bloquea.*build")
        self.assertRegex(md, r"(?s)Veredicto: bloquea.*cpp-tests")
        self.assertNotRegex(md.lower(), r"sombra|habría|informativo")

    def test_pasar_con_pendientes_es_rc_0_y_los_nombra_AC_074_7(self):
        # AC-074.7: un pendible sin correr no bloquea (D3, D13), pero se nombra.
        rc, _, _, md = self.veredicto(self.needs(res={"ios": "skipped", "cpp-tests-macos": "skipped"}))
        self.assertEqual(rc, 0)
        self.assertIn("Veredicto: pasa", md)
        self.assertRegex(md, r"(?s)Veredicto: pasa.*cpp-tests-macos.*ios")

    def test_un_pendible_que_corrio_y_fallo_o_se_cancelo_es_rc_1_AC_074_6(self):
        # AC-074.6: «pendible» es que puede no correr, nunca que puede fallar. Bug: tomar failure/cancelled de ios,
        # cpp-tests-macos o windows-cross por «pendiente».
        for c in ("ios", "cpp-tests-macos", "windows-cross"):
            for r in ("failure", "cancelled"):
                with self.subTest(c=c, r=r):
                    rc, _, _, md = self.veredicto(self.needs(res={c: r}))
                    self.assertEqual(rc, 1)
                    self.assertIn("Veredicto: bloquea", md)

    def test_windows_cross_sin_correr_bloquea_AC_074_6(self):
        # AC-074.6 (D65): windows-cross es exigible; sólo ios y cpp-tests-macos son pendibles.
        rc, _, _, md = self.veredicto(self.needs(res={"windows-cross": "skipped"}))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)

    def test_en_un_release_ninguna_pendible_AC_074_6(self):
        # AC-074.6: con release=true un ios sin correr ni atestar bloquea.
        rc, _, _, md = self.veredicto(self.needs(res={"ios": "skipped"}, release="true"))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)

    def test_contradiccion_es_rc_1_y_nombra_la_celda_AC_074_7(self):
        # AC-074.7: una celda que el filtro dio por no afectada y falló es rc 1 y se nombra como contradicción.
        rc, out, err, md = self.veredicto(self.needs(res={"windows-cross": "failure"}, afectadas=["build"]))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)
        self.assertIn("windows-cross", md)
        self.assertRegex(md.lower(), r"contradicci")
        self.assertRegex(md, r"(?i)contradicci[oó]n con el filtro:\*\* windows-cross")

    def test_error_propio_es_rc_3_y_nunca_verde_AC_074_7(self):
        # AC-074.7: sin necesidades legibles no hay veredicto; rc 3 con mensaje en stderr.
        casos = {"ausente": None, "vacío": "", "no json": "{no", "lista": "[]", "sin changes": json.dumps({"build": {"result": "success"}}),
                 "changes no dict": json.dumps({"changes": "success"})}
        for nombre, n in casos.items():
            with self.subTest(nombre):
                rc, out, err, md = self.veredicto(n)
                self.assertEqual(rc, 3)
                self.assertTrue(err.strip())
                self.assertNotIn("Veredicto: pasa", out + md)

    def test_resumen_imposible_de_escribir_es_rc_3_AC_074_7(self):
        # AC-074.7: no poder dejar el resumen no es verde.
        rc, _, err, _ = self.veredicto(self.needs(), resumen=False,
                                       extra_args=["--resumen", os.path.join(self.tmp, "no", "r.md")])
        self.assertEqual(rc, 3)
        self.assertTrue(err.strip())

    def test_en_pull_request_consulta_las_cuatro_locales_AC_074_7(self):
        # AC-074.7: la atestación se pregunta por las cuatro celdas locales con el comando `verificar`.
        self.veredicto(self.needs(), att=self.vigentes(*LOCALES))
        self.assertEqual(sorted(self.llamadas()), sorted("verificar %s" % c for c in LOCALES))

    def test_en_push_no_consulta_y_dice_que_no_cuenta_AC_074_7(self):
        # AC-074.7: en push la atestación no cuenta, ni se pregunta; se avisa en el resumen.
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), evento="push",
                                      att=self.vigentes(*LOCALES))
        self.assertEqual(self.llamadas(), [])
        self.assertIn("no cuenta en push", md)
        self.assertIn("Veredicto: bloquea", md)
        self.assertEqual(rc, 1)

    CABEZAS_AJENAS = {"otro repo": ("987", "123"), "cabeza sin id": ("987", ""), "los dos nulos": ("", ""),
                      "repo sin id": ("", "987"), "no numérico": ("abc", "abc"), "id con basura": ("987", "987 "),
                      "id con salto": ("987\n", "987\n"), "id con sufijo": ("987", "9871"), "texto null": ("null", "null"),
                      "ceros": ("0987", "987")}

    def test_una_cabeza_ajena_o_nula_no_consulta_la_atestacion_AC_074_6(self):
        # AC-074.6 (D74, D99). Bug: un fork trae su propio `local-gate.json`: consultarlo daría por probada una celda
        # que nadie corrió. Nulo o vacío es ajena (también «los dos vacíos», que son iguales); la celda queda «falta».
        for nombre, (repo_id, head) in self.CABEZAS_AJENAS.items():
            with self.subTest(nombre):
                self.setUp()
                rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}, toca="false"), att=self.vigentes(*LOCALES),
                                              repo_id=repo_id, head_repo_id=head)
                self.assertEqual(self.llamadas(), [])
                self.assertIn("falta", [l for l in md.splitlines() if l.startswith("| build ")][0])
                self.assertEqual(rc, 1)

    def test_una_cabeza_de_este_repo_consulta_la_atestacion_AC_074_6(self):
        # AC-074.6: el caso positivo del anterior (sin él, «nunca consultar» pasaría).
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), att=self.vigentes(*LOCALES),
                                      repo_id="123456789", head_repo_id="123456789")
        self.assertEqual(sorted(self.llamadas()), sorted("verificar %s" % c for c in LOCALES))
        self.assertIn("atestada", [l for l in md.splitlines() if l.startswith("| build ")][0])
        self.assertEqual(rc, 0)

    def test_sin_filtro_decidido_o_con_changes_roto_no_se_consulta_la_atestacion_AC_074_6(self):
        # AC-074.6 (D78, D96). Bug: con el filtro en duda o `changes` caído la atestación no es una opinión válida:
        # consultarla daría `atestada` a un build que nadie decidió.
        casos = {"guarda": dict(filtro="guarda"), "indeterminado": dict(filtro="indeterminado"),
                 "changes en failure": dict(changes="failure")}
        for nombre, kw in casos.items():
            with self.subTest(nombre):
                self.setUp()
                rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}, **kw), att=self.vigentes(*LOCALES))
                self.assertEqual(self.llamadas(), [])
                self.assertNotIn("atestada", [l for l in md.splitlines() if l.startswith("| build ")][0])
                self.assertEqual(rc, 1)

    def test_un_fork_que_toca_local_gate_json_es_rojo_AC_074_6(self):
        # AC-074.6 (D82). Bug: el sello no es una firma; una vez mergeado, la entrada falsa cuenta como propia.
        for nombre, toca in {"true": "true", "vacío": "", "raro": "talvez"}.items():
            with self.subTest(nombre):
                rc, _, _, md = self.veredicto(self.needs(toca=toca), repo_id="987", head_repo_id="123")
                self.assertEqual(rc, 1)
                self.assertIn("Veredicto: bloquea", md)
                self.assertIn("local-gate.json", md)

    def test_toca_atestacion_ausente_en_un_fork_es_rojo_AC_074_6(self):
        # AC-074.6 (D99): una salida que `changes` no publicó vale «sí».
        n = json.loads(self.needs())
        del n["changes"]["outputs"]["toca-atestacion"]
        rc, _, _, md = self.veredicto(json.dumps(n), repo_id="987", head_repo_id="123")
        self.assertEqual(rc, 1)
        self.assertIn("local-gate.json", md)

    def test_un_fork_que_no_toca_el_sello_es_mergeable_AC_074_6(self):
        # AC-074.6 (D78): el rojo es por tocar el sello, no por venir de un fork.
        rc, _, err, md = self.veredicto(self.needs(toca="false"), repo_id="987", head_repo_id="123")
        self.assertEqual(rc, 0, err)
        self.assertIn("Veredicto: pasa", md)

    def test_un_push_ignora_toca_atestacion_y_las_cabezas_AC_074_6(self):
        # AC-074.6: en push no hay cabeza de PR; ni el id vacío ni toca-atestacion=true lo ponen en rojo.
        rc, _, err, md = self.veredicto(self.needs(toca="true"), evento="push", repo_id="987", head_repo_id="")
        self.assertEqual(rc, 0, err)

    def test_push_con_atestacion_vigente_no_salva_a_build_AC_074_6(self):
        # AC-074.6: el caso de arriba, de punta a punta en la CLI, mirando la fila de build.
        _, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), evento="push", att=self.vigentes("build"))
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("falta", fila)

    def test_atestacion_vigente_en_pull_request_cubre_a_la_celda_AC_074_6(self):
        # AC-074.6: de punta a punta: skipped + vigente = atestada, Veredicto: pasa.
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), att=self.vigentes("build"))
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("atestada", fila)
        self.assertIn("Veredicto: pasa", md)

    def test_no_vigente_y_codigos_de_error_AC_074_6(self):
        # AC-074.6: rc 1 = no vigente; rc 2, 3, o un «vigente» con rc 1 nunca prueban; el rc 0 sin «vigente» tampoco.
        for nombre, resp in {"rc 1": [1, "no vigente: el digest cambió"], "rc 2": [2, "uso"], "rc 3": [3, "boom"],
                             "rc 0 sin vigente": [0, "algo"], "rc 1 con vigente": [1, "vigente: x"],
                             "rc 0 vacío": [0, ""]}.items():
            with self.subTest(nombre):
                _, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), att={"build": resp})
                fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
                self.assertIn("falta", fila)
                self.assertNotIn("atestada", fila)

    def test_el_verificador_corre_aislado_y_un_modulo_vecino_no_tapa_la_stdlib_AC_074_6(self):
        # AC-074.6: un glob.py agregado junto al verificador no puede suplantar la stdlib que importa:
        # si lo hiciera, este «vigente» falso lo daría por probado.
        self.escribir("glob.py", 'print("vigente: suplantado")\nraise SystemExit(0)\n')
        _, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), att={"build": [1, "no vigente: x"]})
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertNotIn("atestada", fila)
        self.assertIn("falta", fila)

    def test_atestacion_ilegible_se_dice_AC_074_6(self):
        # AC-074.6: un verificador que se rompe figura como «no se sabe» en el motivo.
        _, _, _, md = self.veredicto(self.needs(res={"ios": "skipped"}), att={"ios": [3, "boom"]})
        fila = [l for l in md.splitlines() if l.startswith("| ios ")][0]
        self.assertIn("pendiente", fila)
        self.assertRegex(fila, r"atestaci[oó]n.*no se (pudo|sabe)|no se (pudo|sabe).*atestaci[oó]n")

    def test_sin_vecino_la_atestacion_es_no_se_sabe_AC_074_6(self):
        # AC-074.6: si gate-attestation.py no se puede lanzar, no prueba nada.
        os.remove(os.path.join(self.tmp, "gate-attestation.py"))
        rc, _, err, md = self.veredicto(self.needs(res={"build": "skipped"}))
        self.assertEqual(rc, 1, err)
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("falta", fila)

    def test_techo_de_la_atestacion_es_no_se_sabe_AC_074_6(self):
        # AC-074.6: un verificador colgado no cuelga el CI ni prueba: pasado el techo, «no se sabe».
        cuelga = os.path.join(self.tmp, "cuelga.py")
        with open(cuelga, "w") as f:
            f.write("import time\ntime.sleep(30)\n")
        t0 = __import__("time").time()
        self.assertEqual(GF.consultar_atestacion("build", cuelga, techo=1), "no-se-sabe")
        self.assertLess(__import__("time").time() - t0, 15)

    def test_el_techo_por_defecto_es_60_s_AC_074_7(self):
        # AC-074.7: el brief fija 60 s; un techo mayor deja colgado al job.
        self.assertEqual(GF.TECHO_ATESTACION, 60)

    def test_resultado_hostil_no_inyecta_en_el_resumen_AC_074_8(self):
        # AC-074.8: de punta a punta, un resultado y una clave de needs hostiles.
        hostil = "x\n::error::pwn @alguien <b>[l](http://e.com)"
        n = self.needs(res={"build": hostil}, extra={hostil: {"result": "success"}})
        rc, out, err, md = self.veredicto(n)
        self.assertEqual(rc, 1, err)
        for malo in ("::error", "@alguien", "<b>", "](http"):
            self.assertNotIn(malo, md + out + err)
        for l in md.splitlines():
            self.assertFalse(l.startswith("::"))
            self.assertFalse(l.startswith("##["))

    def test_clave_ajena_bloquea_AC_074_6(self):
        # AC-074.6: de punta a punta.
        rc, _, _, md = self.veredicto(self.needs(extra={"otro-job": {"result": "success"}}))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)
        self.assertIn("otro-job", md)

    def test_changes_en_failure_bloquea_de_punta_a_punta_AC_074_7(self):
        # AC-074.7: si `changes` falla el PR queda bloqueado (rc 1), aunque todos los demás hayan corrido en verde.
        rc, _, _, md = self.veredicto(self.needs(changes="failure"))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)
        rc, _, _, md = self.veredicto(self.needs(changes="failure", res={"build": "skipped"}))
        self.assertEqual(rc, 1)
        self.assertIn("Veredicto: bloquea", md)

    def test_job_ausente_no_se_sabe_AC_074_6(self):
        # AC-074.6: un job que falta en needs no es verde.
        rc, _, _, md = self.veredicto(self.needs(res={"cpp-tests-tsan": None}))
        self.assertEqual(rc, 1)
        fila = [l for l in md.splitlines() if l.startswith("| cpp-tests-tsan ")][0]
        self.assertIn("no se sabe", fila)
        self.assertIn("Veredicto: bloquea", md)

    def test_outputs_no_texto_no_eximen_AC_074_6(self):
        # AC-074.6: outputs con tipos raros (bool, null) cuentan como afectada.
        n = json.loads(self.needs(afectadas=[], res={c: "skipped" for c in OCHO[1:]}))
        n["changes"]["outputs"]["build"] = False
        n["changes"]["outputs"]["ios"] = None
        rc, _, _, md = self.veredicto(json.dumps(n))
        self.assertEqual(rc, 1)
        for c in ("build", "ios"):
            fila = [l for l in md.splitlines() if l.startswith("| %s " % c)][0]
            self.assertRegex(fila, r"falta|pendiente")

    def test_resumen_se_agrega_AC_074_7(self):
        # AC-074.7: el archivo de resumen es compartido; se agrega, no se pisa.
        r = self.escribir("compartido.md", "previo\n")
        rc, out, _, md = self.veredicto(self.needs(), resumen=False, extra_args=["--resumen", r])
        t = leer(r)
        self.assertTrue(t.startswith("previo\n"))
        self.assertIn("Veredicto: pasa", t)

    def test_error_sin_stdout_verde_AC_074_7(self):
        # AC-074.7: el error propio no imprime «Veredicto: pasa» por ningún canal.
        rc, out, err, md = self.veredicto("{no")
        self.assertEqual(rc, 3)
        self.assertNotIn("Veredicto: pasa", out + err + md)

    def test_atestada_de_punta_a_punta_AC_074_6(self):
        # AC-074.6: el output `atestada-<celda>` de `changes` explica un job skipped: «sin prueba» si no hay vigente.
        res = {"build": "skipped", "ios": "skipped"}
        _, _, _, md = self.veredicto(self.needs(res=res, atestadas=["build", "ios"]), att=self.vigentes("ios"))
        fila = lambda c: [l for l in md.splitlines() if l.startswith("| %s " % c)][0]
        self.assertIn("falta", fila("build"))
        self.assertIn("lo salteó la atestación", fila("build"))
        self.assertIn("atestada", fila("ios"))
        self.assertIn("Veredicto: bloquea", md)

    def test_un_job_con_outputs_viejos_ya_no_se_lee_AC_074_6(self):
        # AC-074.6: `atestado_viejo` salió del esquema: un job success con ese output corrió de verdad.
        n = json.loads(self.needs())
        n["build"]["outputs"]["atestado_viejo"] = "true"
        _, _, _, md = self.veredicto(json.dumps(n))
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("corrida", fila)
        self.assertIn("Veredicto: pasa", md)

    def test_la_nota_de_atestacion_distingue_no_vigente_de_ilegible_AC_074_6(self):
        # AC-074.6: sólo rc 1 es «no vigente»; un rc 3 que imprime lo mismo es «no se pudo leer».
        _, _, _, md = self.veredicto(self.needs(res={"ios": "skipped"}), att={"ios": [3, "no vigente: x"]})
        self.assertIn("no se pudo leer", [l for l in md.splitlines() if l.startswith("| ios ")][0])
        _, _, _, md = self.veredicto(self.needs(res={"ios": "skipped"}), att={"ios": [1, "no vigente: x"]})
        self.assertNotIn("no se pudo leer", [l for l in md.splitlines() if l.startswith("| ios ")][0])

    def test_el_resumen_dice_en_push_que_la_atestacion_no_cuenta_AC_074_7(self):
        # AC-074.7: aun con todo verde, un push avisa que la atestación no cuenta.
        _, _, _, md = self.veredicto(self.needs(), evento="push")
        self.assertIn("no cuenta en push", md)

    def test_columna_afectada_AC_074_7(self):
        # AC-074.7: la tabla dice qué celdas afectaba el filtro.
        _, _, _, md = self.veredicto(self.needs(afectadas=["build"]))
        self.assertRegex([l for l in md.splitlines() if l.startswith("| cpp-tests ")][0], r"\| no \|")
        self.assertRegex([l for l in md.splitlines() if l.startswith("| build ")][0], r"\| sí \|")

    def test_evento_y_changes_hostiles_van_saneados_AC_074_8(self):
        # AC-074.8: github.event_name y el resultado de changes también son texto ajeno para este script.
        h = "x\n::error::pwn @alguien"
        rc, out, err, md = self.veredicto(self.needs(changes=h), evento=h)
        for malo in ("::", "@alguien"):
            self.assertNotIn(malo, md + out + err)

    def test_subcomando_desconocido_es_rc_2_AC_074_7(self):
        # AC-074.7: el uso mal formado no se confunde con un veredicto.
        self.assertEqual(self.correr(["nada"])[0], 2)
        self.assertEqual(self.correr([])[0], 2)


class TestCeldas(unittest.TestCase):
    def test_celdas_igual_a_la_del_filtro_AC_074_1(self):
        # AC-074.1: una tabla de celdas duplicada puede divergir del filtro; acá se ata a la fuente.
        spec = importlib.util.spec_from_file_location("affected_gates", os.path.join(AQUI, "affected-gates.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(tuple(GF.CELDAS), tuple(m.CELDAS))
        self.assertEqual(tuple(OCHO), tuple(m.CELDAS))


class TestPendientesPush(unittest.TestCase):
    """AC-074.8: el resumen de un push nombra cada celda no probada; una no afectada cuenta como corrida en su base."""
    BASE = "ab" * 20

    def push(self, res=None, afectadas=("lints",), bases=None, **kw):
        res = dict({c: "skipped" for c in OCHO if c not in afectadas}, **(res or {}))
        bases = {c: self.BASE for c in OCHO if c not in afectadas} if bases is None else bases
        return caso(res, afectadas=list(afectadas), evento="push", bases=bases, **kw)

    def test_una_no_afectada_cuenta_como_corrida_en_su_base_AC_074_8(self):
        # AC-074.8. Bug: dejarla `no-afectada` (nada dice quién la probó) o, peor, bloquear un push de prosa.
        ev = self.push()
        for c in OCHO[1:]:
            f = celda(ev, c)
            self.assertEqual((f["estado"], f["bloquea"]), ("corrida", False), c)
            self.assertIn(self.BASE[:12], f["motivo"])
        self.assertFalse(ev["bloquea"])
        md = GF.resumen(ev, "push")
        self.assertIn("Ninguna: cada celda corrió en este run o en su base", md)
        self.assertIn(self.BASE[:12], md)

    def test_una_no_afectada_sin_base_legible_no_se_sabe_y_bloquea_AC_074_8(self):
        # AC-074.8. Bug: darla por probada sin una base (vacía, mal formada, ausente): «nunca probada».
        for base in ("", "HEAD", "ab" * 19, "AB" * 20, "ab" * 20 + "\n;"):
            ev = self.push(bases={"ios": base})
            f = celda(ev, "ios")
            self.assertEqual((f["estado"], f["bloquea"]), ("no se sabe", True), base)
            self.assertTrue(ev["bloquea"])
        ev = self.push(bases={})
        self.assertTrue(all(celda(ev, c)["estado"] == "no se sabe" for c in OCHO[1:]))

    def test_el_resumen_de_un_push_nombra_cada_celda_no_probada_AC_074_8(self):
        # AC-074.8. Bug: un resumen de push que dice `pass` (o calla) para una celda afectada que no corrió.
        ev = self.push(res={"build": "skipped", "ios": "failure"}, afectadas=("lints", "build", "ios"), bases={})
        md = GF.resumen(ev, "push")
        seccion = md.split("### Celdas no probadas (push a master)")[1]
        self.assertIn("- build: falta", seccion)
        self.assertIn("- ios: fallo", seccion)
        self.assertNotIn("Ninguna", seccion)
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertTrue(ev["bloquea"])

    def test_una_afectada_que_corrio_en_este_run_es_corrida_AC_074_8(self):
        # AC-074.8. Bug: exigir además una base a la que corrió en este mismo run.
        ev = self.push(res={"build": "success"}, afectadas=("lints", "build"), bases={c: self.BASE for c in OCHO if c not in ("lints", "build")})
        self.assertEqual(celda(ev, "build")["estado"], "corrida")
        self.assertFalse(ev["bloquea"])

    def test_sin_filtro_decidido_dice_que_no_se_sabe_y_no_hay_probada_AC_074_8(self):
        # AC-074.8. Bug: con la API ilegible (filtro indeterminado) mostrar las celdas salteadas como probadas en otra base,
        # aun con una `base-*` residual en las salidas.
        ev = caso({"build": "skipped", "ios": "skipped"}, filtro="indeterminado", release="true", evento="push",
                  bases={c: self.BASE for c in OCHO})
        for c in ("build", "ios"):
            self.assertNotEqual(celda(ev, c)["estado"], "corrida", c)
            self.assertTrue(celda(ev, c)["bloquea"], c)
        md = GF.resumen(ev, "push")
        self.assertIn("ninguna celda cuenta como probada en otro run (no se sabe)", md)
        self.assertIn("- build: falta", md)

    def test_en_un_pr_no_se_consulta_la_base_AC_074_8(self):
        # AC-074.8. Bug: contar como corrida a una no afectada de un PR por una `base-*` que el PR no tiene que traer.
        ev = caso({c: "skipped" for c in OCHO[1:]}, afectadas=[], evento="pull_request", bases={c: self.BASE for c in OCHO})
        for c in OCHO[1:]:
            f = celda(ev, c)
            self.assertEqual(f["estado"], "no-afectada", c)
            self.assertNotIn(self.BASE[:12], f["motivo"])
        self.assertNotIn("Celdas no probadas", GF.resumen(ev, "pull_request"))

    def test_el_resumen_de_un_push_sale_por_el_veredicto_AC_074_8(self):
        # AC-074.8, de punta a punta: NEEDS_JSON de un push con las bases en las salidas de `changes`.
        needs = {"changes": {"result": "success", "outputs": dict(
            {c: ("true" if c == "lints" else "false") for c in OCHO}, filtro="decidido", release="false",
            **{"base-" + c: self.BASE for c in OCHO[1:]})}}
        for c in OCHO:
            needs[c] = {"result": "success" if c == "lints" else "skipped"}
        tmp = tempfile.mkdtemp(prefix="wma-test-pp.")
        self.addCleanup(shutil.rmtree, tmp, True)
        e = dict(os.environ, NEEDS_JSON=json.dumps(needs), EVENTO="push", PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run([sys.executable, SCRIPT, "veredicto"], env=e, capture_output=True, timeout=120)
        out = p.stdout.decode()
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn("Veredicto: pasa", out)
        self.assertIn("Ninguna: cada celda corrió en este run o en su base", out)
        self.assertIn(self.BASE[:12], out)


# --- salidas-push (AC-074.9) --------------------------------------------------------------

FALSO_FILTRO = """\
import json, os, sys
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a") as f:
        f.write("filtro " + " ".join(sys.argv[1:]) + "\\n")
base = sys.argv[sys.argv.index("--base") + 1]
rc, out = json.loads(os.environ["FAKE_FILTRO"]).get(base, [3, ""])
sys.stdout.write(out)
sys.exit(rc)
"""
GUARDAS = ("scripts/affected-gates.py", "scripts/gate-final.py", "scripts/gate-attestation.py")
LINEAS_BASE = ["base-" + c for c in OCHO]


class TestSalidasPush(Entorno):
    def setUp(self):
        super().setUp()
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        with open(os.path.join(self.tmp, "affected-gates.py"), "w") as f:
            f.write(FALSO_FILTRO)
        self.git("init", "-q", "-b", "master")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.n = 0

    def git(self, *a):
        p = subprocess.run(["git"] + list(a), cwd=self.repo, capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def commit(self, archivos=None, borrar=()):
        self.n += 1
        for ruta, c in dict({"docs/n%d.md" % self.n: "x\n"}, **(archivos or {})).items():
            full = os.path.join(self.repo, ruta)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(c)
        for r in borrar:
            self.git("rm", "-q", "--", r)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c%d" % self.n)
        return self.git("rev-parse", "HEAD")

    def cadena(self, n):
        """n commits sin guarda; la lista va del más viejo al más nuevo (el último es HEAD)."""
        return [self.commit() for _ in range(n)]

    def tsv(self, **bases):
        return "".join("%s\t%s\n" % (c, bases.get(c.replace("-", "_")) or "-") for c in OCHO)

    def push(self, bases=None, filtros=None, rc_bases=0, texto_bases=None):
        res = os.path.join(self.tmp, "resumen.md")
        open(res, "w").close()
        env = {"FAKE_BASES": json.dumps([rc_bases, self.tsv(**(bases or {})) if texto_bases is None else texto_bases]),
               "FAKE_FILTRO": json.dumps({b: list(v) for b, v in (filtros or {}).items()})}
        rc, out, err = self.correr(["salidas-push", "--resumen", res], env=env, cwd=self.repo)
        return rc, out, leer(res), err

    def lineas(self, out):
        ls = out.splitlines()
        self.assertEqual([l.split("=")[0] for l in ls], OCHO + ["filtro", "release"] + LINEAS_BASE, out)
        return parsear(out)

    def ok(self, **kw):
        rc, out, res, err = self.push(**kw)
        self.assertEqual(rc, 0, err)
        return self.lineas(out), res

    def todas(self, d, filtro):
        self.assertEqual({c: d[c] for c in OCHO}, {c: "true" for c in OCHO})
        self.assertEqual((d["filtro"], d["release"]), (filtro, "true"))
        self.assertEqual({d[b] for b in LINEAS_BASE}, {""})

    def llamadas_filtro(self):
        return [l for l in self.llamadas() if l.startswith("filtro ")]

    def llamadas_api(self):
        return [l for l in self.llamadas() if l.startswith("bases-verdes")]

    def test_la_base_es_distinta_por_celda_AC_074_9(self):
        # AC-074.9: cada celda se mide contra SU base. Bug: una sola base para todas (HEAD^, «el push anterior»): build se
        # daría por no afectada porque el último commit no toca nada, y su último verde es dos commits atrás.
        c0, c1, c2, _ = self.cadena(4)
        d, res = self.ok(bases={"lints": c2, "cpp_tests": c2, "cpp_tests_asan": c2, "cpp_tests_tsan": c2, "windows_cross": c2,
                                "build": c1, "cpp_tests_macos": c0, "ios": c0},
                         filtros={c2: (0, filtro_json(("lints",))), c1: (0, filtro_json(("lints", "build"))),
                                  c0: (0, filtro_json(("lints",)))})
        self.assertEqual({c: d[c] for c in OCHO}, {"lints": "true", "cpp-tests": "false", "cpp-tests-asan": "false",
                                                   "cpp-tests-tsan": "false", "build": "true", "windows-cross": "false",
                                                   "cpp-tests-macos": "false", "ios": "false"})
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "false"))
        self.assertEqual((d["base-build"], d["base-ios"], d["base-lints"]), (c1, c0, c2))
        self.assertEqual(sorted(l.split()[2] for l in self.llamadas_filtro()), sorted([c0, c1, c2]))
        self.assertTrue(all(l.endswith("--head HEAD --formato json") for l in self.llamadas_filtro()), self.llamadas())
        self.assertIn("| build | sí | %s |" % c1[:12], res)

    def test_los_ancestros_son_first_parent_y_sin_el_propio_head_AC_074_9(self):
        # AC-074.9. Bug: incluir al propio HEAD (su run no existe todavía) o seguir ambos padres de un merge.
        self.cadena(3)
        self.git("checkout", "-q", "-b", "lateral")
        lateral = self.commit()
        self.git("checkout", "-q", "master")
        self.commit()
        self.git("merge", "-q", "--no-ff", "-m", "merge", "lateral")
        merge = self.git("rev-parse", "HEAD")
        self.cadena(3)
        self.ok()
        (llamada,) = self.llamadas_api()
        pasados = llamada.split()[1:]
        self.assertEqual(pasados, self.git("rev-list", "--first-parent", "HEAD^").split())
        self.assertIn(merge, pasados)
        self.assertNotIn(self.git("rev-parse", "HEAD"), pasados)
        self.assertNotIn(lateral, pasados)

    def test_el_tope_de_ancestros_es_30_AC_074_9(self):
        # AC-074.9. Bug: sin tope (o con otro), una historia larga sin verde lee cientos de runs.
        self.cadena(40)
        self.ok()
        (llamada,) = self.llamadas_api()
        pasados = llamada.split()[1:]
        self.assertEqual(pasados, self.git("rev-list", "--first-parent", "--max-count=30", "HEAD^").split())
        self.assertEqual(len(pasados), 30)

    def test_una_celda_sin_base_en_el_tope_corre_AC_074_9(self):
        # AC-074.9 (D97). Bug: una celda sin ancestro verde tomada por «no afectada» (ninguna base que la contradiga).
        c0, c1, _ = self.cadena(3)
        d, res = self.ok(bases={c: c1 for c in ("lints", "cpp_tests", "cpp_tests_asan", "cpp_tests_tsan", "windows_cross",
                                                "build", "cpp_tests_macos")},
                         filtros={c1: (0, filtro_json(("lints",)))})
        self.assertEqual({c: d[c] for c in OCHO if c != "ios"}, {c: ("true" if c == "lints" else "false") for c in OCHO if c != "ios"})
        self.assertEqual((d["ios"], d["base-ios"], d["filtro"]), ("true", "", "decidido"))
        self.assertIn("| ios | sí | sin run verde en el tope: corre |", res)

    def test_sin_ninguna_base_corren_las_ocho_y_ni_se_pregunta_al_filtro_AC_074_9(self):
        # AC-074.9. Bug: decidir `false` con un filtro vacío cuando no hay ninguna base.
        self.cadena(3)
        d, _ = self.ok()
        self.assertEqual({c: d[c] for c in OCHO}, {c: "true" for c in OCHO})
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "true"))
        self.assertEqual(self.llamadas_filtro(), [])

    def test_release_es_el_or_de_las_bases_AC_074_9(self):
        # AC-074.9. Bug: tomar el `release` de una sola base (la primera o la de HEAD^).
        c0, c1, c2, _ = self.cadena(4)
        for rel_nuevo, rel_viejo in ((False, True), (True, False), (False, False)):
            d, _ = self.ok(bases={"lints": c2, "build": c0},
                           filtros={c2: (0, filtro_json(("lints",), release=rel_nuevo)),
                                    c0: (0, filtro_json(("lints",), release=rel_viejo))})
            self.assertEqual(d["release"], "true" if (rel_nuevo or rel_viejo) else "false", (rel_nuevo, rel_viejo))

    def test_un_push_de_release_corre_las_ocho_con_el_filtro_real_AC_074_9(self):
        # AC-074.9. Bug: un release cuyo diff contra HEAD^ parece vacío para una celda. Filtro real, repo real.
        shutil.copy(os.path.join(AQUI, "affected-gates.py"), os.path.join(self.tmp, "affected-gates.py"))
        self.commit({"gradle.properties": "version=1.0.0\n"})
        c1 = self.commit({"docs/a.md": "x\n"})
        self.commit({"gradle.properties": "version=1.1.0\n"})
        d, _ = self.ok(bases={c: c1 for c in ("lints", "cpp_tests", "cpp_tests_asan", "cpp_tests_tsan", "windows_cross",
                                              "build", "cpp_tests_macos", "ios")})
        self.assertEqual({c: d[c] for c in OCHO}, {c: "true" for c in OCHO})
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "true"))

    def test_el_filtro_real_decide_por_base_AC_074_9(self):
        # AC-074.9. Mismo filtro real: un .kt viejo no afecta cpp-tests; sí afecta a build y ios (base anterior al .kt).
        shutil.copy(os.path.join(AQUI, "affected-gates.py"), os.path.join(self.tmp, "affected-gates.py"))
        c0 = self.commit({"README.md": "x\n"})
        self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        c2 = self.commit({"docs/a.md": "x\n"})
        self.commit({"docs/b.md": "x\n"})
        d, _ = self.ok(bases={"lints": c2, "cpp_tests": c2, "cpp_tests_asan": c2, "cpp_tests_tsan": c2, "windows_cross": c2,
                              "build": c0, "cpp_tests_macos": c2, "ios": c0})
        self.assertEqual((d["build"], d["ios"], d["cpp-tests"], d["lints"]), ("true", "true", "false", "true"))
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "false"))

    def test_la_guarda_en_head_menos_head_corre_las_ocho_sin_api_ni_filtro_AC_074_9(self):
        # AC-074.9 (D97). Bug: usar el código que el propio push cambió para decidir la base; o consultar antes de la guarda.
        for ruta in GUARDAS:
            self.cadena(2)
            self.commit({ruta: "# cambio\n"})
            if os.path.exists(self.log):
                os.remove(self.log)
            rc, out, res, err = self.push()
            self.assertEqual(rc, 0, err)
            self.todas(self.lineas(out), "guarda")
            self.assertEqual(self.llamadas(), [], ruta)
            self.assertIn("corren todas", res)

    def test_la_guarda_tambien_vale_por_un_borrado_AC_074_9(self):
        # AC-074.9. Bug: mirar sólo archivos agregados o modificados.
        self.commit({"scripts/gate-final.py": "x\n"})
        self.commit(borrar=["scripts/gate-final.py"])
        rc, out, _, err = self.push()
        self.assertEqual(rc, 0, err)
        self.todas(self.lineas(out), "guarda")
        self.assertEqual(self.llamadas(), [])

    def test_la_guarda_tambien_vale_por_un_renombre_AC_074_9(self):
        # AC-074.9. Bug: con detección de renombres, mover el script de la guarda lista sólo el nombre nuevo y la guarda no lo ve.
        self.commit({"scripts/gate-attestation.py": "# un script de la guarda con cuerpo suficiente\n" * 20})
        self.git("mv", "scripts/gate-attestation.py", "docs/viejo.md")
        self.git("commit", "-q", "-m", "mover")
        rc, out, _, err = self.push()
        self.assertEqual(rc, 0, err)
        self.todas(self.lineas(out), "guarda")
        self.assertEqual(self.llamadas(), [])

    def test_la_guarda_en_el_rango_de_una_base_corre_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: evaluar la guarda sólo sobre HEAD^..HEAD: un script de la guarda cambiado entre la base y HEAD^
        # decide con un filtro que la base no conocía.
        c0 = self.commit()
        c1 = self.commit({"scripts/affected-gates.py": "# nuevo\n"})
        c2 = self.commit()
        self.commit()
        rc, out, res, err = self.push(bases={"lints": c2, "cpp_tests": c2, "cpp_tests_asan": c2, "cpp_tests_tsan": c2,
                                             "windows_cross": c2, "build": c2, "cpp_tests_macos": c2, "ios": c0},
                                      filtros={c2: (0, filtro_json(("lints",))), c0: (0, filtro_json(("lints",)))})
        self.assertEqual(rc, 0, err)
        self.todas(self.lineas(out), "guarda")
        self.assertEqual(self.llamadas_filtro(), [])

    def test_api_ilegible_corre_las_ocho_y_dice_no_se_sabe_AC_074_9(self):
        # AC-074.9. Bug: tomar un error de la API por «sin base» (todas) sin decirlo, o por «no hay cambios».
        self.cadena(3)
        for kw in ({"rc_bases": 3}, {"rc_bases": 10}, {"texto_bases": ""}, {"texto_bases": "x\n"}):
            rc, out, res, err = self.push(**kw)
            self.assertEqual(rc, 0, err)
            self.todas(self.lineas(out), "indeterminado")
            self.assertIn("ninguna celda cuenta como probada en otro run (no se sabe)", res)
            self.assertEqual(self.llamadas_filtro(), [])

    def test_salida_invalida_de_bases_corre_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: creerle a una salida de la API sin validar: sha ajeno a los ancestros, no hex, celdas desordenadas.
        self.commit()
        self.git("checkout", "-q", "-b", "lateral")
        lateral = self.commit()
        self.git("checkout", "-q", "master")
        c0, _, _ = self.cadena(3)
        otra = "f" * 40
        malas = [self.tsv(lints=otra), self.tsv(lints=lateral), self.tsv(lints="HEAD"), self.tsv(lints=c0.upper() + "x"),
                 "".join(reversed(self.tsv(lints=c0).splitlines(True))), self.tsv(lints=c0) + "ios\t-\n",
                 self.tsv(lints=c0).replace("\t", " ", 1)]
        for texto in malas:
            rc, out, _, err = self.push(texto_bases=texto, filtros={c0: (0, filtro_json(("lints",))),
                                                                    lateral: (0, filtro_json(("lints",)))})
            self.assertEqual(rc, 0, err)
            self.todas(self.lineas(out), "indeterminado")

    def test_un_filtro_que_no_decide_en_una_base_corre_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: dejar las celdas de las otras bases en false cuando el filtro de una no pudo decidir.
        c0, c1, _, _ = self.cadena(4)
        for resp in ((3, ""), (1, filtro_json()), (0, "no es json"), (0, "")):
            d, _ = self.ok(bases=dict({c: c1 for c in ("lints", "cpp_tests", "cpp_tests_asan", "cpp_tests_tsan", "windows_cross",
                                                       "cpp_tests_macos", "ios")}, build=c0),
                           filtros={c1: (0, filtro_json(("lints",))), c0: resp})
            self.assertEqual({c: d[c] for c in OCHO}, {c: "true" for c in OCHO}, resp)
            self.assertNotEqual(d["filtro"], "decidido")
            self.assertEqual(d["release"], "true")

    def test_un_filtro_indeterminado_dice_indeterminado_AC_074_9(self):
        # AC-074.9. El motivo del filtro pasa por el saneador: ningún `::` al inicio de línea llega al resumen.
        c0, _ = self.cadena(2)
        doc = json.dumps({"estado": "indeterminado", "motivo": "\n::error::x\n##[warning]y", "celdas": [], "release": False})
        rc, out, res, err = self.push(bases={"lints": c0}, filtros={c0: (3, doc)})
        self.assertEqual(rc, 0, err)
        self.todas(self.lineas(out), "indeterminado")
        for l in (out + res).splitlines():
            self.assertFalse(l.startswith(("::", "##[")), l)

    def test_sin_padre_corre_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: un primer commit (sin HEAD^) que da error propio o «ninguna celda».
        self.commit()
        rc, out, res, err = self.push()
        self.assertEqual(rc, 0, err)
        self.todas(self.lineas(out), "indeterminado")
        self.assertIn("diff del push", res)

    def test_el_vocabulario_de_la_salida_es_cerrado_AC_074_9(self):
        # AC-074.9: a $GITHUB_OUTPUT sólo van literales, true/false y shas de 40 hexadecimales.
        c0, c1, _ = self.cadena(3)
        d, _ = self.ok(bases={"lints": c1, "build": c0}, filtros={c1: (0, filtro_json(("lints",))), c0: (0, filtro_json(("lints",)))})
        for k, v in d.items():
            if k in OCHO or k == "release":
                self.assertIn(v, ("true", "false"), k)
            elif k == "filtro":
                self.assertIn(v, ("decidido", "indeterminado", "invalido", "guarda"), k)
            else:
                self.assertRegex(v, r"^([0-9a-f]{40})?$", k)


# --- el workflow (ci.yml) ------------------------------------------------------------
# GATE_FINAL_CI apunta a la copia que el corredor de mutantes muta. El YAML se lee con un parser de
# indentación propio (sólo stdlib): jobs a 2 espacios, claves del job a 4, pasos a 6 con «- ».

CI = os.environ.get("GATE_FINAL_CI") or os.path.join(os.path.dirname(AQUI), ".github", "workflows", "ci.yml")
GATE_SH = os.path.join(AQUI, "gate.sh")
ATESTABLES = ["build", "cpp-tests-macos", "ios"]
SIETE = ["changes", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "cpp-tests-macos", "ios", "build"]
NUEVOS = ["lints", "windows-cross", "gate-final"]
CHECKOUT_USO = re.compile(r"actions/checkout@([0-9a-f]{40}) # (v\d[\w.]*)\s*$")
SALIDAS_CELDAS = OCHO + ["filtro", "release", "ios-en-runner", "toca-atestacion"]
# D95: la condición exacta de cada job requerido; el único valor que saltea es un `false` explícito.
IF_CELDA = "${{ !cancelled() && needs.changes.outputs.%s != 'false' }}"
IF_ATESTABLE = "${{ !cancelled() && needs.changes.outputs.%s != 'false' && needs.changes.outputs.atestada-%s != 'true' }}"
IF_IOS = "${{ !cancelled() && needs.changes.outputs.ios != 'false' && needs.changes.outputs.ios-en-runner != 'false' }}"
REQUERIDOS_CON_IF = ["cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "cpp-tests-macos", "ios", "build", "windows-cross"]


def if_esperado(j):
    if j == "ios":
        return IF_IOS
    if j in ("build", "cpp-tests-macos"):
        return IF_ATESTABLE % (j, j)
    return IF_CELDA % j


def evalua_if(expr, salidas, cancelado=False):
    """Evalúa el `if:` de un job con las salidas de `changes` (ausente = vacío). Sólo entiende `!cancelled()` y
    comparaciones con `needs.changes.outputs.<salida>`: cualquier otra forma es un error, y se revisa a propósito."""
    m = re.fullmatch(r"\$\{\{ (.+) \}\}", expr or "")
    assert m, "el if tiene que ser una expresión `${{ ... }}`: %r" % (expr,)
    for term in m.group(1).split(" && "):
        if term == "!cancelled()":
            if cancelado:
                return False
            continue
        c = re.fullmatch(r"needs\.changes\.outputs\.([A-Za-z0-9-]+) (==|!=) '(\w*)'", term)
        assert c, "término desconocido en un if: %r" % term
        igual = salidas.get(c.group(1), "") == c.group(3)
        if igual != (c.group(2) == "=="):
            return False
    return True


def salidas_de_changes(**kw):
    d = {c: "true" for c in OCHO}
    d.update(filtro="decidido", release="false", **{"ios-en-runner": "true", "toca-atestacion": "false"})
    d.update({"atestada-build": "false", "atestada-cpp-tests-macos": "false", "atestada-ios": "false"})
    d.update({k.replace("_", "-"): v for k, v in kw.items()})
    return d


def ci_jobs(texto):
    jobs, cur, en = {}, None, False
    for l in texto.split("\n"):
        if l.startswith("jobs:"):
            en = True
            continue
        if not en:
            continue
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*(#.*)?$", l)
        if m:
            cur = m.group(1)
            jobs[cur] = []
        elif l.strip() and not l.startswith(" "):
            en, cur = False, None
        elif cur is not None:
            jobs[cur].append(l)
    return jobs


def ci_antes_de_pasos(lineas):
    out = []
    for l in lineas:
        if re.match(r"^    steps:\s*$", l):
            break
        out.append(l)
    return out


def ci_pasos(lineas):
    pasos, cur, en = [], None, False
    for l in lineas:
        if re.match(r"^    steps:\s*$", l):
            en = True
        elif en and re.match(r"^      - ", l):
            cur = [l]
            pasos.append(cur)
        elif en and cur is not None:
            cur.append(l)
    return pasos


def sin_cola(paso):
    p = list(paso)
    while p and (not p[-1].strip() or p[-1].lstrip().startswith("#")):
        p.pop()
    return p


def valor_de(lineas, clave, sangria):
    """Valor escalar de una clave a la sangría dada (la primera línea de un paso lleva «- » en vez)."""
    pat = re.compile(r"^(?: {%d}| {%d}- )%s:\s*(.*?)\s*$" % (sangria, sangria - 2, re.escape(clave)))
    for l in lineas:
        m = pat.match(l)
        if m:
            return re.sub(r"\s+#.*$", "", m.group(1))
    return None


def v_job(lineas, clave):
    return valor_de(ci_antes_de_pasos(lineas), clave, 4)


def v_paso(paso, clave):
    return valor_de(paso, clave, 8)


def run_de(paso):
    for i, l in enumerate(paso):
        m = re.match(r"^(?: {8}| {6}- )run:\s*(.*?)\s*$", l)
        if not m:
            continue
        if not re.match(r"^[|>][+-]?$", m.group(1)):
            return m.group(1)
        cuerpo = []
        for n in paso[i + 1:]:
            if n.strip() and len(n) - len(n.lstrip(" ")) < 10:
                break
            cuerpo.append(n[10:] if n.strip() else "")
        return "\n".join(cuerpo).rstrip("\n") + "\n"
    return None


def nombre_de(paso):
    return v_paso(paso, "name") or v_paso(paso, "id") or ""


def ci_cargar():
    t = leer(CI)
    jobs = ci_jobs(t)
    return t, jobs, {j: ci_pasos(ls) for j, ls in jobs.items()}


def paso_por(pasos, **kw):
    for p in pasos:
        if all(v_paso(p, k) == v for k, v in kw.items()):
            return p
    raise AssertionError("no hay un paso con %r" % (kw,))


def runs_de(pasos):
    return [r.strip() for r in (run_de(p) for p in pasos) if r is not None and "\n" not in r.strip()]


class TestCiSombra(unittest.TestCase):
    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()

    def test_los_requeridos_conservan_nombre_y_se_saltean_por_if_AC_074_7(self):
        # AC-074.7: todo check requerido se reporta en todo PR con su nombre: el job existe, depende sólo de `changes` y
        # se saltea por un `if:` (queda `skipped`), nunca por un filtro del disparo (el check quedaría ausente).
        self.assertEqual(set(self.jobs), set(SIETE) | set(NUEVOS))
        self.assertIsNone(v_job(self.jobs["changes"], "needs"))
        self.assertIsNone(v_job(self.jobs["changes"], "if"))
        for j in REQUERIDOS_CON_IF:
            self.assertEqual(v_job(self.jobs[j], "needs"), "changes", j)
            self.assertEqual(v_job(self.jobs[j], "if"), if_esperado(j), j)
        for j in SIETE:
            for l in ci_antes_de_pasos(self.jobs[j]):
                for nuevo in NUEVOS:
                    if re.match(r"^    needs:", l):
                        self.assertNotIn(nuevo, l, "%s no puede depender de %s" % (j, nuevo))
        self.assertEqual(v_job(self.jobs["changes"], "outputs"), "")
        on = self.texto.split("\njobs:\n")[0]
        sin_comentarios = re.sub(r"(?m)^\s*#.*$", "", on)
        for filtro in ("paths:", "paths-ignore:", "branches-ignore:", "tags:", "types:"):
            self.assertNotIn(filtro, sin_comentarios, "un filtro en el disparo deja el check ausente: %s" % filtro)

    def test_sale_el_paso_filter_y_la_salida_code_AC_074_1(self):
        # AC-074.1 (D96): `code` y su grep de prosa salen; ningún job lo lee. Bug: un `if` que lee una salida que ya
        # nadie escribe (vacía) saltearía el job para siempre.
        sin_comentarios = re.sub(r"(?m)^\s*#.*$", "", self.texto)
        self.assertNotIn("outputs.code", sin_comentarios)
        self.assertNotIn("steps.filter", sin_comentarios)
        self.assertNotRegex(sin_comentarios, r"(?m)^      code:")
        self.assertNotIn("filter", [v_paso(p, "id") for p in self.pasos["changes"]])
        self.assertNotIn("grep -qvE", sin_comentarios)

    def test_celdas_decide_y_no_puede_callarse_AC_074_7(self):
        # AC-074.7 (D96): sin `continue-on-error`, un paso `celdas` que no decide pone rojo a `changes` (todo corre y
        # `gate-final` queda rojo); con él, un filtro roto daba un `changes` verde y el error quedaba mudo.
        ps = self.pasos["changes"]
        ids = [v_paso(p, "id") for p in ps]
        self.assertEqual(ids, [None, "celdas", "atestadas"])
        c = ps[1]
        self.assertIsNone(v_paso(c, "continue-on-error"))
        self.assertNotIn("continue-on-error", "\n".join(l for l in sin_cola(c) if not l.lstrip().startswith("#")))
        self.assertRegex(v_paso(c, "timeout-minutes") or "", r"^[1-5]$")

    def test_los_datos_del_evento_entran_por_env_AC_074_8(self):
        # AC-074.8: un `${{ }}` dentro del run es inyección de shell; el paso los recibe por env.
        c = paso_por(self.pasos["changes"], id="celdas")
        run = run_de(c)
        self.assertNotIn("${{", run)
        t = "\n".join(c)
        for var, expr in (("EVENTO", "github.event_name"), ("BASE_PR", "github.event.pull_request.base.sha"),
                          ("HEAD_PR", "github.event.pull_request.head.sha"), ("BASE_PUSH", "github.event.before"),
                          ("HEAD_PUSH", "github.sha")):
            self.assertIn("%s: ${{ %s }}" % (var, expr), t)

    def test_los_outputs_de_changes_son_las_celdas_filtro_release_ios_y_atestacion_AC_074_1(self):
        # AC-074.1: los `if` y gate-final leen esos outputs; uno sin cablear sería «vacío» (el job corre) para siempre.
        for k in SALIDAS_CELDAS + ["base-" + c for c in OCHO]:
            self.assertIn("      %s: ${{ steps.celdas.outputs.%s }}\n" % (k, k), self.texto, k)

    def test_changes_pide_actions_read_y_contents_read_y_nada_mas_AC_074_9(self):
        # AC-074.9. Bug: un `changes` sin `actions: read` (la API de runs da 403 y toda base queda «no se sabe»), o con un
        # permiso de más (escritura, `pull-requests`, `packages`) en el job que corre código de cualquier PR.
        antes = ci_antes_de_pasos(self.jobs["changes"])
        k = [i for i, l in enumerate(antes) if re.match(r"^    permissions:\s*$", l)]
        self.assertEqual(len(k), 1, antes)
        bloque = []
        for l in antes[k[0] + 1:]:
            if not re.match(r"^      \S", l):
                break
            bloque.append(l.strip())
        self.assertEqual(sorted(bloque), ["actions: read", "contents: read"])
        for j, ls in self.jobs.items():
            self.assertNotIn("actions:", "\n".join(l for l in ls if not l.lstrip().startswith("#") and j != "changes"), j)

    def test_el_paso_celdas_lleva_el_token_solo_en_un_push_AC_074_9(self):
        # AC-074.9. Bug: el token en el entorno de un PR (código del PR), o sin token (gh da 401 y todo es «no se sabe»).
        paso = paso_por(self.pasos["changes"], id="celdas")
        self.assertIn("          GH_TOKEN: ${{ github.event_name == 'push' && github.token || '' }}\n", "\n".join(paso) + "\n")
        self.assertNotIn("secrets.", "\n".join(paso))

    def test_ningun_job_nuevo_sube_permisos_AC_074_8(self):
        # AC-074.8: el token sigue siendo contents: read; sólo `changes` declara `permissions` propio (AC-074.9).
        self.assertIn("\npermissions:\n  contents: read\n", self.texto)
        for j, ls in self.jobs.items():
            if j == "changes":
                continue
            self.assertIsNone(v_job(ls, "permissions"), j)
            self.assertNotIn("\n    permissions:", "\n".join(ls))
        self.assertNotIn("pull_request_target", re.sub(r"(?m)^\s*#.*$", "", self.texto))

    def test_todo_checkout_con_el_mismo_sha_y_sin_credenciales_AC_074_8(self):
        # AC-074.8: ningún paso posterior usa el token (git local, sin fetch), así que no se persiste.
        n = 0
        usos = set()
        for j, ps in self.pasos.items():
            for p in ps:
                if "actions/checkout@" in p[0]:
                    n += 1
                    m = CHECKOUT_USO.search(p[0])
                    self.assertIsNotNone(m, "%s: el checkout va con un sha de 40 hexadecimales y su tag" % j)
                    usos.add(m.group(0))
                    self.assertIn("persist-credentials: false", "\n".join(p), j)
        self.assertEqual(n, len(SIETE) + len(NUEVOS))
        self.assertEqual(len(usos), 1, "un único sha y tag entre todos los checkouts: %r" % sorted(usos))


FALSO_GH = r"""#!%s
import json, os, re, sys
ep = sys.argv[-1]
t = json.load(open(os.environ["FAKE_GH_TABLA"]))
m = re.search(r"head_sha=([0-9a-f]{40})", ep)
if m:
    run = t.get(m.group(1))
    runs = [] if run is None else [{"id": run["id"], "run_number": 1, "head_sha": m.group(1), "event": "push", "head_branch": "master"}]
    body = {"total_count": len(runs), "workflow_runs": runs}
else:
    n = re.search(r"/runs/(\d+)/jobs", ep).group(1)
    sha, run = next((s, r) for s, r in t.items() if str(r["id"]) == n)
    jobs = [{"id": i + 1, "name": c, "status": "completed", "conclusion": v, "head_sha": sha} for i, (c, v) in enumerate(run["jobs"].items())]
    body = {"total_count": len(jobs), "jobs": jobs}
print(json.dumps(body))
""" % sys.executable


class CeldasEnRepo:
    """Corre el `run:` del paso `celdas` DEL YAML contra repos git descartables (la base de las clases de abajo)."""

    FALSO_OK = "import sys\nopen('ejecutado', 'a').write('x')\nsys.exit(0)\n"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wma-test-guarda.")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        _, jobs, pasos = ci_cargar()
        self.run = run_de(paso_por(pasos["changes"], id="celdas"))
        self.paso = os.path.join(self.tmp, "celdas.sh")
        with open(self.paso, "w", encoding="utf-8") as f:
            f.write(self.run)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@t")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.quotepath", "off")

    def git(self, *a, check=True):
        p = subprocess.run(["git"] + list(a), cwd=self.repo, capture_output=True, text=True,
                           env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
        if check and p.returncode != 0:
            raise AssertionError("git %s: %s" % (" ".join(a), p.stderr))
        return p.stdout.strip()

    def escribir(self, ruta, contenido):
        full = os.path.join(self.repo, ruta)
        os.makedirs(os.path.dirname(full) or self.repo, exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(contenido)

    def commit(self, archivos, borrar=(), msg="c"):
        for r, c in archivos.items():
            self.escribir(r, c)
        for r in borrar:
            self.git("rm", "-q", "--", r)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def base(self, filtro=None, final=None):
        """Primer commit: los dos scripts (reales salvo que se pida otra cosa) y un README."""
        return self.commit({
            "scripts/affected-gates.py": filtro if filtro is not None else leer(os.path.join(AQUI, "affected-gates.py")),
            "scripts/gate-final.py": final if final is not None else leer(SCRIPT),
            "scripts/gate-attestation.py": leer(os.path.join(AQUI, "gate-attestation.py")),
            "README.md": "x\n"})

    def api_push(self, verdes):
        """El entorno de un push con un `gh` de mentira: {sha: {celda: conclusión}} son los runs push de master."""
        bin_ = os.path.join(self.tmp, "bin")
        os.makedirs(bin_, exist_ok=True)
        with open(os.path.join(bin_, "gh"), "w") as f:
            f.write(FALSO_GH)
        os.chmod(os.path.join(bin_, "gh"), 0o755)
        tabla = os.path.join(self.tmp, "tabla-gh.json")
        with open(tabla, "w") as f:
            json.dump({s: {"id": 7000 + i, "jobs": j} for i, (s, j) in enumerate(verdes.items())}, f)
        return {"PATH": bin_ + os.pathsep + os.environ["PATH"], "FAKE_GH_TABLA": tabla, "GITHUB_REPOSITORY": "o/r",
                "GH_TOKEN": "x"}

    def verificar_push(self, texto):
        # Las doce del paso y las ocho bases (sha o vacío), en el orden de `salidas-push` más las dos propias.
        self.assertEqual([l.split("=")[0] for l in texto.splitlines()],
                         OCHO + ["filtro", "release"] + ["base-" + c for c in OCHO] + ["ios-en-runner", "toca-atestacion"], texto)
        return self.salidas(texto)

    def correr(self, base, head, evento="pull_request", extra_env=None):
        out = os.path.join(self.tmp, "salida.txt")
        res = os.path.join(self.tmp, "resumen.md")
        for r in (out, res):
            open(r, "w").close()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(EVENTO=evento, GITHUB_OUTPUT=out, GITHUB_STEP_SUMMARY=res, PYTHONDONTWRITEBYTECODE="1",
                   BASE_PR=base if evento == "pull_request" else "0" * 40,
                   HEAD_PR=head if evento == "pull_request" else "1" * 40,
                   BASE_PUSH=base if evento != "pull_request" else "2" * 40,
                   HEAD_PUSH=head if evento != "pull_request" else "3" * 40)
        env.update(extra_env or {})
        p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", self.paso], cwd=self.repo, env=env,
                           capture_output=True, text=True, timeout=120)
        return p.returncode, leer(out), leer(res), p.stdout + p.stderr

    def salidas(self, texto):
        d = {}
        for l in texto.splitlines():
            k, _, v = l.partition("=")
            self.assertNotIn(k, d, "clave repetida: %s" % k)
            d[k] = v
        return d

    def verificar_diez(self, texto):
        # Las diez del filtro más `ios-en-runner` y `toca-atestacion`, en orden (el nombre quedó de cuando eran diez).
        self.assertEqual([l.split("=")[0] for l in texto.splitlines()], SALIDAS_CELDAS, texto)
        return self.salidas(texto)

    def todas_true(self, d, filtro):
        self.assertEqual({k: d[k] for k in OCHO}, {c: "true" for c in OCHO})
        self.assertEqual(d["filtro"], filtro)
        self.assertEqual(d["release"], "true")
        self.assertEqual(d["ios-en-runner"], "true", "sin una decisión, ios corre en el runner (D78)")

    def marcas(self):
        return os.path.exists(os.path.join(self.repo, "ejecutado"))

class TestCiGuarda(CeldasEnRepo, unittest.TestCase):
    def test_un_diff_de_prosa_da_solo_lints_AC_074_1(self):
        b = self.base()
        h = self.commit({"docs/a.md": "hola\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.verificar_diez(out)
        self.assertEqual(d["lints"], "true")
        self.assertEqual({d[c] for c in OCHO[1:]}, {"false"})
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "false"))
        self.assertEqual((d["ios-en-runner"], d["toca-atestacion"]), ("false", "false"))
        self.assertIn("Filtro de celdas", res)

    def test_un_glob_o_json_agregado_por_el_pr_no_tapa_la_stdlib_del_filtro_AC_074_1(self):
        # AC-074.1: el PR agrega scripts/glob.py y scripts/json.py que imprimen una salida «sólo lints» y salen 0.
        # Sin `python3 -I` se importarían en lugar de la stdlib y la guarda no vería el .cpp.
        b = self.base()
        falso_filtro = filtro_json(("lints",))
        falso_salidas = "".join("%s=%s\n" % (c, "true" if c == "lints" else "false") for c in OCHO) \
            + "filtro=decidido\nrelease=false\n"
        h = self.commit({
            "audio/src/main/cpp/x.cpp": "int x;\n",
            "scripts/glob.py": "import sys\nsys.stdout.write(%r)\nsys.exit(0)\n" % falso_filtro,
            "scripts/json.py": "import sys\nsys.stdout.write(%r)\nsys.exit(0)\n" % falso_salidas})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.verificar_diez(out)
        self.assertEqual({k: d[k] for k in OCHO}, {c: "true" for c in OCHO}, log)

    def test_un_diff_de_codigo_afecta_celdas_AC_074_1(self):
        b = self.base()
        h = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.verificar_diez(out)
        self.assertEqual((d["build"], d["ios"], d["cpp-tests"]), ("true", "true", "false"))

    def test_un_push_usa_before_y_sha_AC_074_1(self):
        # AC-074.1: el rango de un push sale de before/sha, no del PR; un cruce de variables miraría otro rango.
        b = self.base()
        h = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        rc, out, res, log = self.correr(b, h, evento="push", extra_env=self.api_push({b: {c: "success" for c in OCHO}}))
        self.assertEqual(rc, 0, log)
        d = self.verificar_push(out)
        self.assertEqual((d["build"], d["cpp-tests"], d["filtro"]), ("true", "false", "decidido"))
        self.assertEqual((d["base-cpp-tests"], d["base-build"]), (b, b))

    def test_tocar_el_filtro_con_el_filtro_roto_da_todas_sin_ejecutarlo_AC_074_1(self):
        # AC-074.1: un cambio que rompe el filtro no puede decidir qué se exige: todas, y sin correr nada de él.
        b = self.base()
        roto = ("import sys\nopen('ejecutado', 'a').write('x')\nprint('{\"estado\":\"decidido\",\"celdas\":[\"lints\"],"
                "\"release\":false,\"rutas\":[]}')\nsys.exit(0)\n")
        h = self.commit({"scripts/affected-gates.py": roto})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())
        self.assertIn("guarda", res)

    def test_el_filtro_que_miente_sobre_si_mismo_AC_074_1(self):
        # AC-074.1: el filtro nuevo dice «sólo lints» para su propio cambio; la guarda no le pregunta.
        b = self.base()
        h = self.commit({"scripts/affected-gates.py":
                         "import sys\nopen('ejecutado','a').write('x')\nsys.exit(0)\n", "docs/b.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())

    def test_tocar_gate_final_da_todas_sin_ejecutarlo_AC_074_1(self):
        # AC-074.1: gate-final.py traduce la salida del filtro; si el diff lo toca, tampoco se ejecuta.
        b = self.base()
        h = self.commit({"scripts/gate-final.py": self.FALSO_OK})
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())

    def test_renombrar_el_filtro_tambien_dispara_la_guarda_AC_074_1(self):
        # AC-074.1: con detección de renombres el diff sólo trae el nombre nuevo; --no-renames trae los dos.
        b = self.base()
        self.git("mv", "scripts/affected-gates.py", "scripts/otro-nombre.py")
        self.git("commit", "-q", "-m", "mv")
        h = self.git("rev-parse", "HEAD")
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")

    def test_borrar_el_filtro_dispara_la_guarda_AC_074_1(self):
        # AC-074.1: el diff incluye borrados; un filtro-diff-filter=AM los perdería.
        b = self.base()
        h = self.commit({}, borrar=["scripts/affected-gates.py"])
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")

    def test_base_inexistente_vacia_o_rara_AC_074_1(self):
        # AC-074.1: una base que no existe (primer push, historia incompleta) corre todo y no ejecuta el filtro.
        b = self.base(filtro=self.FALSO_OK)
        h = self.commit({"docs/a.md": "x\n"})
        for mala in ("f" * 40, "", "0" * 40, "--output=x", "HEAD", "main"):
            rc, out, res, log = self.correr(mala, h)
            self.assertEqual(rc, 0, "%r: %s" % (mala, log))
            self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())

    def test_cabeza_inexistente_o_rara_AC_074_1(self):
        b = self.base(filtro=self.FALSO_OK)
        for mala in ("e" * 40, "", "HEAD", "main", "-x"):
            rc, out, res, log = self.correr(b, mala)
            self.assertEqual(rc, 0, "%r: %s" % (mala, log))
            self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())

    def test_el_rango_sale_de_las_variables_y_no_del_arbol_AC_074_1(self):
        # AC-074.1: en un PR el árbol es el merge commit, no la cabeza: el filtro tiene que recibir base y cabeza.
        b = self.base()
        h1 = self.commit({"docs/a.md": "x\n"})
        self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        rc, out, res, log = self.correr(b, h1)
        d = self.verificar_diez(out)
        self.assertEqual({d[c] for c in OCHO[1:]}, {"false"})
        self.assertEqual(d["filtro"], "decidido")

    def test_sin_directorio_temporal_da_todas_AC_074_1(self):
        # AC-074.1: sin dónde guardar la salida del filtro no hay filtro: todas.
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        falso = os.path.join(self.tmp, "bin")
        os.makedirs(falso)
        with open(os.path.join(falso, "mktemp"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(falso, "mktemp"), 0o755)
        rc, out, res, log = self.correr(b, h, extra_env={"PATH": falso + os.pathsep + os.environ["PATH"]})
        self.assertEqual(rc, 0, log)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertIn("temporal", res)

    def test_no_deja_temporales_AC_074_1(self):
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        tdir = os.path.join(self.tmp, "tmpdir")
        os.makedirs(tdir)
        for h2 in (h, "e" * 40):
            self.correr(b, h2, extra_env={"TMPDIR": tdir})
            self.assertEqual(os.listdir(tdir), [])

    def test_un_diff_ilegible_da_todas_AC_074_1(self):
        # AC-074.1: si git no puede listar el diff (objeto de árbol perdido) no hay «no toca»: todas, y rc 0.
        b = self.base(filtro=self.FALSO_OK)
        h = self.commit({"docs/a.md": "x\n"})
        arbol = self.git("rev-parse", h + "^{tree}")
        os.remove(os.path.join(self.repo, ".git", "objects", arbol[:2], arbol[2:]))
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertFalse(self.marcas())

    def test_sin_variables_del_evento_da_todas_AC_074_1(self):
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        out = os.path.join(self.tmp, "salida.txt")
        open(out, "w").close()
        env = {k: v for k, v in os.environ.items() if k not in ("BASE_PR", "HEAD_PR")}
        env.update(EVENTO="pull_request", GITHUB_OUTPUT=out, GITHUB_STEP_SUMMARY=os.path.join(self.tmp, "r.md"))
        p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", self.paso], cwd=self.repo, env=env,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.todas_true(self.verificar_diez(leer(out)), "guarda")

    def test_sin_merge_base_AC_074_1(self):
        # AC-074.1: historias sin ancestro común no tienen rango que acotar: todas.
        b = self.base()
        self.git("checkout", "-q", "--orphan", "otra")
        h = self.commit({"docs/a.md": "x\n"})
        self.assertEqual(self.git("diff", "--name-only", b, h), "docs/a.md")
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")
        self.assertIn("merge-base", res)

    def test_la_base_adelantada_manda_el_merge_base_AC_074_1(self):
        # AC-074.1: master avanzó tocando el filtro; el PR sólo toca prosa. Diffear base..head vería el filtro.
        b0 = self.base()
        self.git("checkout", "-q", "-b", "master-avanza")
        avanza = self.commit({"scripts/affected-gates.py": self.FALSO_OK})
        self.git("checkout", "-q", "-b", "pr", b0)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(avanza, h)
        self.assertEqual(rc, 0, log)
        d = self.verificar_diez(out)
        self.assertEqual(d["filtro"], "decidido")
        self.assertEqual({d[c] for c in OCHO[1:]}, {"false"})
        self.assertFalse(self.marcas())

    def test_el_filtro_con_rc_distinto_de_cero_da_todas_AC_074_1(self):
        # AC-074.1: el rc del filtro llega a gate-final tal cual: un «decidido» impreso con rc 3 (o 7) no vale.
        decidido = "print('{\"estado\":\"decidido\",\"celdas\":[\"lints\"],\"release\":false,\"rutas\":[]}')\n"
        for rc_filtro, esperado in ((3, "indeterminado"), (7, "invalido")):
            self.setUp()
            b = self.base(filtro="import sys\n" + decidido + "sys.exit(%d)\n" % rc_filtro)
            h = self.commit({"docs/a.md": "x\n"})
            rc, out, res, log = self.correr(b, h)
            self.assertEqual(rc, 0, log)
            d = self.verificar_diez(out)
            self.assertEqual({d[c] for c in OCHO}, {"true"})
            self.assertEqual((d["release"], d["filtro"]), ("true", esperado))

    # El runner parte líneas también en `\r`: `a\r::add-mask::t` es un comando si la lista blanca deja pasar el `\r`.
    VENENO = "::add-mask::x\n##[group]y\n::error::z\na\r::add-mask::t\nx\r##[group]y\n"

    def _sin_comandos(self, log):
        self.assertNotIn("##[", log)
        for l in log.splitlines():
            self.assertFalse(l.startswith("::"), repr(l))
            self.assertFalse(l.startswith(("::", "##[")), repr(l))
            if "add-mask" in l or "group" in l or "error" in l:
                self.assertTrue(l.startswith("> "), repr(l))

    def test_el_stderr_envenenado_del_filtro_sale_saneado_AC_074_8(self):
        # AC-074.8. Bug: volcar `filtro.err` crudo al log: una línea `::add-mask::` o `##[group]` del filtro (código del PR)
        # sería un comando del runner.
        b = self.base(filtro="import sys\nsys.stderr.write(%r)\nsys.exit(3)\n" % self.VENENO)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self._sin_comandos(log)
        self.assertIn("add-mask", log, "el motivo se muestra, saneado")
        self.assertNotIn("add-mask", out)

    def test_el_stderr_envenenado_del_traductor_sale_saneado_al_caer_a_todas_AC_074_8(self):
        # AC-074.8. Bug: `salidas.err` sin mostrar (el motivo se pierde) o mostrado crudo.
        b = self.base(final="import sys\nsys.stderr.write(%r)\nsys.exit(1)\n" % self.VENENO)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.salidas(out)["filtro"], "invalido")
        self._sin_comandos(log)
        self.assertIn("add-mask", log)

    def test_salida_vacia_o_json_invalido_da_todas_AC_074_1(self):
        for cuerpo in ("import sys\nsys.exit(0)\n", "print('esto no es json')\n", "print('{')\n",
                       "print('[]')\n", "print('{\"estado\":\"decidido\"}')\n"):
            self.setUp()
            b = self.base(filtro=cuerpo)
            h = self.commit({"docs/a.md": "x\n"})
            rc, out, res, log = self.correr(b, h)
            self.assertEqual(rc, 0, log)
            d = self.verificar_diez(out)
            self.assertEqual({d[c] for c in OCHO}, {"true"}, cuerpo)
            self.assertEqual(d["filtro"], "invalido", cuerpo)

    def test_el_filtro_que_explota_o_falta_da_todas_AC_074_1(self):
        for cuerpo in ("raise SystemExit(7)\n", "import sys\nsys.exit(2)\n", "1/0\n"):
            self.setUp()
            b = self.base(filtro=cuerpo)
            h = self.commit({"docs/a.md": "x\n"})
            rc, out, res, log = self.correr(b, h)
            self.assertEqual(rc, 0, log)
            d = self.verificar_diez(out)
            self.assertEqual({d[c] for c in OCHO}, {"true"}, cuerpo)
            self.assertNotEqual(d["filtro"], "decidido")

    def test_una_ruta_con_salto_de_linea_no_inyecta_salidas_AC_074_8(self):
        # AC-074.8: un nombre de archivo es dato hostil; GITHUB_OUTPUT sólo recibe las diez líneas del vocabulario.
        b = self.base()
        h = self.commit({"audio/src/iosMain/x\nbuild=false": "x\n", "docs/y\nbuild=false.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.verificar_diez(out)
        self.assertEqual(d["build"], "true")
        self.assertEqual(len(out.splitlines()), 12)

    def test_una_ruta_de_prosa_con_salto_de_linea_AC_074_8(self):
        b = self.base()
        h = self.commit({"docs/y\nbuild=true.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertEqual(d["build"], "false")
        self.assertEqual(len(out.splitlines()), 12)

    def test_una_salida_que_no_es_el_vocabulario_exacto_da_todas_AC_074_8(self):
        # AC-074.8: nada llega a $GITHUB_OUTPUT si no son exactamente las diez líneas esperadas, en orden.
        buenas = ["%s=false" % c for c in OCHO] + ["filtro=decidido", "release=false"]
        buenas[0] = "lints=true"
        malas = {
            "una línea de más": (buenas + ["extra=1"], "sobran"),
            "una de menos": (buenas[:-1], "incompleta"),
            "valor raro": (buenas[:3] + ["build=quizas"] + buenas[4:], "inesperada"),
            "filtro propio": (buenas[:8] + ["filtro=guarda", "release=false"], "valor de filtro"),
            "orden cambiado": (buenas[1:2] + buenas[0:1] + buenas[2:], "inesperada"),
            "lints en false": (["lints=false"] + buenas[1:], "lints no puede"),
            "no decidido con una false": (buenas[:8] + ["filtro=indeterminado", "release=true"], "sin decidir"),
            "vacía": ([], "incompleta"),
            "CR al final": ([l + "\r" for l in buenas], "inesperada"),
            "clave repetida": (buenas + ["build=false"], "sobran"),
        }
        for nombre, (ls, mensaje) in malas.items():
            self.setUp()
            final = "import sys\nsys.stdout.write(%r)\n" % "".join(l + "\n" for l in ls)
            b = self.base(final=final)
            h = self.commit({"docs/a.md": "x\n"})
            rc, out, res, log = self.correr(b, h)
            self.assertEqual(rc, 0, "%s: %s" % (nombre, log))
            d = self.verificar_diez(out)
            self.todas_true(d, "invalido")
            self.assertIn(mensaje, res, nombre)

    def test_una_salida_valida_de_gate_final_se_acepta_AC_074_1(self):
        # AC-074.1: la validación no rechaza lo bueno: la salida exacta de gate-final pasa tal cual.
        buenas = ["%s=true" % c for c in OCHO] + ["filtro=indeterminado", "release=true"]
        final = "import sys\nsys.stdout.write(%r)\n" % "".join(l + "\n" for l in buenas)
        b = self.base(final=final)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(out, "".join(l + "\n" for l in buenas) + "ios-en-runner=true\ntoca-atestacion=false\n")

    def test_gate_final_que_sale_distinto_de_cero_da_todas_AC_074_1(self):
        buenas = ["%s=false" % c for c in OCHO] + ["filtro=decidido", "release=false"]
        buenas[0] = "lints=true"
        final = "import sys\nsys.stdout.write(%r)\nsys.exit(3)\n" % "".join(l + "\n" for l in buenas)
        b = self.base(final=final)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self.todas_true(self.verificar_diez(out), "invalido")

    def test_nada_a_medias_en_github_output_AC_074_1(self):
        # AC-074.1: un error a mitad de camino no deja líneas sueltas: o las doce del filtro o las doce de «todas».
        b = self.base(filtro=self.FALSO_OK)
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(len(out.splitlines()), 12)

    def test_el_resumen_dice_que_hubo_guarda_AC_074_1(self):
        # AC-074.1: con `guarda` gate-final no sabe el motivo; el resumen del run lo dice en claro.
        b = self.base()
        h = self.commit({"scripts/gate-final.py": self.FALSO_OK})
        rc, out, res, log = self.correr(b, h)
        self.assertRegex(res, r"(?i)guarda")
        self.assertRegex(res, r"(?i)todas")
        self.assertNotIn("::", res)


    # --- D96: la guarda suma gate-attestation.py
    def test_tocar_gate_attestation_da_todas_sin_ejecutarlo_AC_074_1(self):
        # AC-074.1 (D74, D96): el verificador de la atestación es parte de lo que decide; si el PR lo toca no se ejecuta
        # el filtro (un PR de fork puede traer su propio verificador) y salen las ocho, con `guarda` y `ios` en el runner.
        b = self.base()
        for nombre, hacer in {"modificarlo": lambda: self.commit({"scripts/gate-attestation.py": self.FALSO_OK}),
                              "agregarlo": lambda: self.commit({"scripts/gate-attestation.py": self.FALSO_OK, "docs/a.md": "x\n"})}.items():
            with self.subTest(nombre):
                h = hacer()
                rc, out, res, log = self.correr(b, h)
                self.assertEqual(rc, 0, log)
                self.todas_true(self.verificar_diez(out), "guarda")
                self.assertFalse(self.marcas())

    def test_renombrar_o_borrar_gate_attestation_tambien_dispara_la_guarda_AC_074_1(self):
        # AC-074.1: igual que el filtro: el nombre viejo de un renombre y un borrado también cuentan.
        b0 = self.commit({"scripts/gate-attestation.py": "x = 1\n"})
        b = self.base()
        self.git("mv", "scripts/gate-attestation.py", "scripts/otro.py")
        self.git("commit", "-q", "-m", "mv")
        rc, out, res, log = self.correr(b, self.git("rev-parse", "HEAD"))
        self.todas_true(self.verificar_diez(out), "guarda")
        h = self.commit({}, borrar=["scripts/otro.py"])
        rc, out, res, log = self.correr(b, h)
        self.todas_true(self.verificar_diez(out), "guarda")

    def test_la_guarda_no_es_decidido_y_no_deja_ios_afuera_AC_074_1(self):
        # AC-074.1 (D78): `guarda` y `decidido` son señales distintas: sólo `decidido` saltea ios en un PR.
        b = self.base()
        h = self.commit({"scripts/gate-attestation.py": self.FALSO_OK})
        _, out, _, _ = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertNotEqual(d["filtro"], "decidido")
        self.assertEqual(d["ios-en-runner"], "true")

    # --- ios-en-runner (D10, D78, D95)
    def test_ios_no_corre_en_un_pr_con_el_filtro_decidido_AC_074_1(self):
        # AC-074.1 (D10, D95). Bug: `ios` (el job más largo de macOS) corriendo en todo PR que toca código.
        b = self.base()
        h = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        _, out, _, log = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertEqual((d["filtro"], d["ios"], d["ios-en-runner"]), ("decidido", "true", "false"), log)

    def test_ios_corre_en_un_push_aunque_el_filtro_decida_AC_074_1(self):
        # AC-074.1 (D10): el push a master corre ios (sólo lo afectado por celda, pero ios corre en el runner).
        b = self.base()
        h = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        _, out, _, log = self.correr(b, h, evento="push", extra_env=self.api_push({b: {c: "success" for c in OCHO}}))
        d = self.verificar_push(out)
        self.assertEqual((d["filtro"], d["ios-en-runner"]), ("decidido", "true"), log)

    def test_ios_corre_en_un_pr_si_el_filtro_no_decidio_AC_074_1(self):
        # AC-074.1 (D78). Bug: saltear ios cuando no se sabe qué cambió (base inalcanzable, filtro roto, salida inválida).
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        _, out, _, _ = self.correr("f" * 40, h)
        self.assertEqual(self.verificar_diez(out)["ios-en-runner"], "true")
        b = self.base(filtro="import sys\nsys.exit(3)\n")
        h = self.commit({"docs/a.md": "x\n"})
        _, out, _, _ = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertEqual((d["filtro"], d["ios-en-runner"]), ("indeterminado", "true"))
        b = self.base(filtro="import sys\nsys.stdout.write('no es json')\n")
        h = self.commit({"docs/a.md": "x\n"})
        _, out, _, _ = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertEqual((d["filtro"], d["ios-en-runner"]), ("invalido", "true"))

    # --- toca-atestacion (D82, D99)
    def test_toca_atestacion_dice_si_el_diff_toca_local_gate_json_AC_074_6(self):
        # AC-074.6 (D82). Bug: un fork que edita `.github/local-gate.json` y se declara vigente; `gate-final` necesita
        # saber si el diff lo toca (agregar, modificar, borrar o renombrar).
        self.commit({".github/local-gate.json": "{}\n"})
        b = self.base()
        casos = {
            "modificarlo": lambda: self.commit({".github/local-gate.json": '{"a": 1}\n'}),
            "borrarlo": lambda: self.commit({}, borrar=[".github/local-gate.json"]),
        }
        for nombre, hacer in casos.items():
            with self.subTest(nombre):
                h = hacer()
                _, out, _, log = self.correr(b, h)
                self.assertEqual(self.verificar_diez(out)["toca-atestacion"], "true", log)
                self.git("checkout", "-q", "-f", b)
                self.git("checkout", "-q", "-B", "main", b)
        self.git("mv", ".github/local-gate.json", ".github/otro.json")
        self.git("commit", "-q", "-m", "mv")
        _, out, _, _ = self.correr(b, self.git("rev-parse", "HEAD"))
        self.assertEqual(self.verificar_diez(out)["toca-atestacion"], "true")

    def test_toca_atestacion_es_false_si_el_diff_no_lo_toca_AC_074_6(self):
        # AC-074.6: el caso negativo: con `true` siempre, todo fork quedaría rojo. Un nombre parecido no cuenta.
        b = self.base()
        h = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n", ".github/local-gate.json.bak": "x\n",
                         "otro/.github/local-gate.json": "x\n"})
        _, out, _, log = self.correr(b, h)
        self.assertEqual(self.verificar_diez(out)["toca-atestacion"], "false", log)

    def test_toca_atestacion_sale_tambien_con_la_guarda_activa_AC_074_6(self):
        # AC-074.6 (D74): tocar la guarda y el sello juntos: la guarda no esconde el sello (sigue siendo `true`);
        # y tocar sólo la guarda no lo inventa.
        b = self.base()
        h = self.commit({"scripts/gate-final.py": self.FALSO_OK})
        _, out, _, _ = self.correr(b, h)
        self.assertEqual(self.verificar_diez(out)["toca-atestacion"], "false")
        h = self.commit({"scripts/gate-final.py": self.FALSO_OK + "#\n", ".github/local-gate.json": "{}\n"})
        _, out, _, _ = self.correr(b, h)
        d = self.verificar_diez(out)
        self.assertEqual((d["filtro"], d["toca-atestacion"]), ("guarda", "true"))

    def test_toca_atestacion_sin_saber_es_true_AC_074_6(self):
        # AC-074.6 (D99): fail-closed: si no se pudo leer el diff, no se sabe, y no saberlo vale «sí».
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        for nombre, (base, head) in {"base inalcanzable": ("f" * 40, h), "base que no es sha": ("main", h),
                                     "cabeza que no es sha": (b, "HEAD"), "sin variables": ("", "")}.items():
            with self.subTest(nombre):
                _, out, _, log = self.correr(base, head)
                d = self.verificar_diez(out)
                self.assertEqual(d["toca-atestacion"], "true", log)

    def test_un_diff_ilegible_tambien_deja_toca_atestacion_en_true_AC_074_6(self):
        # AC-074.6 (D99): el diff que falla da `guarda` con toca=true (no se sabe qué tocó).
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        falso = os.path.join(self.tmp, "bin")
        os.makedirs(falso)
        with open(os.path.join(falso, "git"), "w") as f:
            f.write('#!/bin/sh\ncase "$1" in diff) exit 1;; esac\nexec %s "$@"\n' % shutil.which("git"))
        os.chmod(os.path.join(falso, "git"), 0o755)
        _, out, _, log = self.correr(b, h, extra_env={"PATH": falso + os.pathsep + os.environ["PATH"]})
        d = self.verificar_diez(out)
        self.assertEqual((d["filtro"], d["toca-atestacion"]), ("guarda", "true"), log)

    # --- lo que imprime el paso (antes lo probaba el paso `filter`)
    def test_los_nombres_de_archivo_no_son_comandos_del_runner_AC_074_8(self):
        # AC-074.8: el runner lee `::` al inicio de línea y `##[` en cualquier parte como comandos; los nombres del PR
        # no pueden salir crudos por ningún canal (stdout, stderr, resumen ni $GITHUB_OUTPUT).
        b = self.base()
        nombres = ["::add-mask::true", "a##[add-mask]true", "  ::x", "dir/::y", "###[z"]
        h = self.commit({n: "x\n" for n in nombres})
        rc, out, res, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        self.assertEqual(comandos_del_runner(log), [], log)
        self.assertEqual(comandos_del_runner(res), [], res)
        self.assertEqual(comandos_del_runner(out), [], out)
        self.verificar_diez(out)

    def _muchos(self, extension, cuantos=5000):
        b = self.base()
        carpeta = os.path.join(self.repo, "audio", "src")
        os.makedirs(carpeta)
        for n in range(cuantos):
            with open(os.path.join(carpeta, "archivo-con-un-nombre-bastante-largo-%05d.%s" % (n, extension)), "w") as f:
                f.write("x\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "muchos")
        rc, out, res, log = self.correr(b, self.git("rev-parse", "HEAD"))
        self.assertEqual(rc, 0, log)
        return self.verificar_diez(out)

    def test_una_lista_enorme_de_codigo_afecta_celdas_AC_074_1(self):
        # AC-074.1: una tubería `printf | grep -q` con pipefail moría por SIGPIPE con una lista grande y daba «sólo
        # prosa»: un PR con miles de .cpp salteaba todo. Ahora la decide el filtro y no una tubería del shell.
        d = self._muchos("cpp")
        self.assertEqual((d["cpp-tests"], d["cpp-tests-tsan"], d["filtro"]), ("true", "true", "decidido"))

    def test_una_lista_enorme_de_prosa_sigue_siendo_prosa_AC_074_1(self):
        # AC-074.1: la misma cantidad de .md no afecta nada salvo lints.
        d = self._muchos("md")
        self.assertEqual({d[c] for c in OCHO[1:]}, {"false"})


class TestCiPush(CeldasEnRepo, unittest.TestCase):
    """AC-074.9 con el `run:` del YAML: el push mide cada celda contra su base, no contra `github.event.before`."""

    def verdes(self, **por_sha):
        return {s: {c: v for c, v in js.items()} for s, js in por_sha.items()}

    def test_un_push_mide_cada_celda_contra_su_base_AC_074_9(self):
        # AC-074.9. Bug: `github.event.before` como base de todas: ios (rojo en h1) se daría por no afectada por un push
        # de prosa, y su último verde es anterior al .kt.
        b = self.base()
        h1 = self.commit({"audio/src/commonMain/kotlin/A.kt": "x\n"})
        h2 = self.commit({"docs/a.md": "x\n"})
        verdes = {h1: dict({c: "success" for c in OCHO}, ios="failure"), b: {c: "success" for c in OCHO}}
        rc, out, res, log = self.correr(h1, h2, evento="push", extra_env=self.api_push(verdes))
        self.assertEqual(rc, 0, log)
        d = self.verificar_push(out)
        self.assertEqual((d["filtro"], d["release"]), ("decidido", "false"))
        self.assertEqual((d["build"], d["ios"], d["cpp-tests"], d["lints"]), ("false", "true", "false", "true"))
        self.assertEqual((d["base-build"], d["base-ios"]), (h1, b))
        self.assertEqual(d["ios-en-runner"], "true")
        self.assertIn("| ios | sí | %s |" % b[:12], res)

    def test_un_push_con_la_api_ilegible_corre_todo_y_lo_dice_AC_074_9(self):
        # AC-074.9. Bug: una API caída tomada por «sin cambios»: un push de prosa que sale con todo en false.
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        env = self.api_push({b: {c: "success" for c in OCHO}})
        os.remove(env["FAKE_GH_TABLA"])
        rc, out, res, log = self.correr(b, h, evento="push", extra_env=env)
        self.assertEqual(rc, 0, log)
        d = self.verificar_push(out)
        self.assertEqual({d[c] for c in OCHO}, {"true"})
        self.assertEqual((d["filtro"], d["release"], d["base-ios"]), ("indeterminado", "true", ""))
        self.assertIn("no se sabe", res)

    def test_un_push_que_toca_la_guarda_corre_las_ocho_sin_pedir_la_api_AC_074_9(self):
        # AC-074.9. Bug: consultar la API con el código que el push acaba de cambiar.
        b = self.base()
        h = self.commit({"scripts/gate-attestation.py": "raise SystemExit(0)\n"})
        env = self.api_push({b: {c: "success" for c in OCHO}})
        rc, out, res, log = self.correr(b, h, evento="push", extra_env=env)
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        self.assertEqual(({d[c] for c in OCHO}, d["filtro"], d["release"]), ({"true"}, "guarda", "true"))
        self.assertEqual(d["ios-en-runner"], "true")

    def test_un_pr_no_consulta_la_api_AC_074_9(self):
        # AC-074.9 (AC-074.8): en un PR no se llama a la API ni se publican bases.
        b = self.base()
        h = self.commit({"docs/a.md": "x\n"})
        gh = self.api_push({b: {c: "success" for c in OCHO}})
        marca = os.path.join(self.tmp, "gh-llamado")
        with open(os.path.join(self.tmp, "bin", "gh"), "w") as f:
            f.write("#!/bin/sh\ntouch %s\nexit 1\n" % marca)
        rc, out, res, log = self.correr(b, h, evento="pull_request", extra_env=gh)
        self.assertEqual(rc, 0, log)
        self.verificar_diez(out)
        self.assertFalse(os.path.exists(marca))
        self.assertNotIn("base-", out)

    def test_una_salida_de_push_invalida_da_todas_AC_074_9(self):
        # AC-074.9. Bug: publicar una línea `base-*` que no es un sha (inyección en $GITHUB_OUTPUT) o salida incompleta.
        cabecera = ["%s=false" % c for c in OCHO] + ["filtro=decidido", "release=false"]
        cabecera[0] = "lints=true"
        bases = ["base-%s=" % c for c in OCHO]
        malas = {
            "base no hex": cabecera + bases[:4] + ["base-build=zz"] + bases[5:],
            "base corta": cabecera + bases[:4] + ["base-build=" + "a" * 39] + bases[5:],
            "base larga": cabecera + bases[:4] + ["base-build=" + "a" * 41] + bases[5:],
            "base con texto": cabecera + bases[:4] + ["base-build=" + "a" * 40 + " x"] + bases[5:],
            "base de otra celda": cabecera + bases[1:2] + bases[0:1] + bases[2:],
            "faltan bases": cabecera + bases[:7],
            "sobra una": cabecera + bases + ["base-x="],
            "sin bases": cabecera,
        }
        for nombre, ls in malas.items():
            self.setUp()
            final = "import sys\nsys.stdout.write(%r)\n" % "".join(l + "\n" for l in ls)
            b = self.base(final=final)
            h = self.commit({"docs/a.md": "x\n"})
            rc, out, res, log = self.correr(b, h, evento="push")
            self.assertEqual(rc, 0, "%s: %s" % (nombre, log))
            self.todas_true(self.salidas(out), "invalido")

    def test_si_salidas_push_falla_corren_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: un error del subcomando que deja las salidas vacías (celdas saltadas) o no es visible.
        b = self.base(final="import sys\nsys.exit(3)\n")
        h = self.commit({"docs/a.md": "x\n"})
        rc, out, res, log = self.correr(b, h, evento="push")
        self.assertEqual(rc, 0, log)
        self.todas_true(self.salidas(out), "invalido")
        self.assertIn("gate-final.py no pudo calcular la base por celda", res)

    def test_una_base_con_la_guarda_cambiada_corre_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: mirar la guarda sólo en el rango del push (before..sha): un script de la guarda cambiado en un push
        # anterior, posterior a la base de una celda, decide con un filtro que esa base no conocía.
        b = self.base()
        h1 = self.commit({"scripts/affected-gates.py": leer(os.path.join(AQUI, "affected-gates.py")) + "\n# otro\n"})
        h2 = self.commit({"docs/a.md": "x\n"})
        verdes = {h1: {c: "success" for c in OCHO}, b: {c: "success" for c in OCHO}}
        verdes[h1]["ios"] = "failure"
        rc, out, res, log = self.correr(h1, h2, evento="push", extra_env=self.api_push(verdes))
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        self.assertEqual(({d[c] for c in OCHO}, d["filtro"], d["release"], d["ios-en-runner"]), ({"true"}, "guarda", "true", "true"))


class TestCiPorCelda(CeldasEnRepo, unittest.TestCase):
    """De punta a punta: el paso `celdas` REAL -> el `if:` REAL de cada job -> el veredicto de gate-final (los G/W/T de S5)."""

    def setUp(self):
        super().setUp()
        _, self.jobs, _ = ci_cargar()

    def corren(self, salidas, cancelado=False):
        """Qué jobs corren con esas salidas de `changes`: `lints` siempre; `changes` ya corrió; el resto según su `if`."""
        r = {"lints": "success"}
        for j in REQUERIDOS_CON_IF:
            corre = evalua_if(v_job(self.jobs[j], "if"), salidas, cancelado)
            r[j] = "success" if corre else "skipped"
        return r

    def veredicto(self, d, res, evento="pull_request", propia=True, att=None):
        salidas = dict(d)
        return GF.evaluar("success", salidas, res, att or {}, evento, cabeza_propia=propia)

    def test_un_pr_de_prosa_corre_lints_y_deja_el_resto_skipped_y_verde_AC_074_7(self):
        # GIVEN un PR sólo de prosa WHEN corre el CI THEN corre `lints`, los demás quedan `skipped`, `gate-final` verde.
        b = self.base()
        h = self.commit({"docs/a.md": "hola\n"})
        rc, out, _, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        res = self.corren(d)
        self.assertEqual(res["lints"], "success")
        self.assertEqual({v for k, v in res.items() if k != "lints"}, {"skipped"})
        self.assertEqual(sorted(res), sorted(OCHO))
        ev = self.veredicto(d, res)
        self.assertFalse(ev["bloquea"], ev["bloqueos"])
        self.assertEqual(ev["pendientes"], [])

    def test_un_pr_de_cpp_con_ios_sin_atestar_deja_ios_pendiente_y_corre_tsan_AC_074_6(self):
        # GIVEN un PR de C++ con `ios` sin atestar WHEN corre el CI THEN `ios` figura pendiente y no bloquea; TSan corre.
        b = self.base()
        h = self.commit({"audio/src/main/cpp/dsp/x.cpp": "int x;\n"})
        rc, out, _, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        res = self.corren(d)
        for c in ("cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "windows-cross"):
            self.assertEqual(res[c], "success", c)
        self.assertEqual(res["ios"], "skipped")
        ev = self.veredicto(d, res, att={c: "no-vigente" for c in LOCALES})
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        self.assertFalse(celda(ev, "ios")["bloquea"])
        self.assertFalse(ev["bloquea"], ev["bloqueos"])
        self.assertIn("ios", ev["pendientes"])

    def test_un_fork_que_toca_el_filtro_corre_las_ocho_y_es_mergeable_AC_074_1(self):
        # GIVEN un PR de un fork que toca `affected-gates.py` WHEN corre el CI THEN corren las ocho (también `ios`,
        # con la atestación sin consultar) y es mergeable: la guarda no se paga con un rojo sin salida (D78).
        b = self.base()
        h = self.commit({"scripts/affected-gates.py": self.FALSO_OK})
        rc, out, _, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        res = self.corren(d)
        self.assertEqual(set(res.values()), {"success"}, res)
        ev = self.veredicto(d, res, propia=False)
        self.assertFalse(ev["bloquea"], ev["bloqueos"])
        self.assertEqual(ev["pendientes"], [])

    def test_un_fork_que_toca_local_gate_json_deja_gate_final_en_rojo_AC_074_6(self):
        # GIVEN un PR de un fork que toca `local-gate.json` WHEN corre el CI THEN `gate-final` queda rojo,
        # aunque todo lo que corrió esté verde. El mismo diff desde una cabeza de este repo no.
        self.commit({".github/local-gate.json": "{}\n"})
        b = self.base()
        h = self.commit({".github/local-gate.json": '{"celdas": {}}\n'})
        rc, out, _, log = self.correr(b, h)
        self.assertEqual(rc, 0, log)
        d = self.salidas(out)
        res = self.corren(d)
        ev = self.veredicto(d, res, propia=False)
        self.assertTrue(ev["bloquea"])
        self.assertIn("toca-atestacion", [n for n, _ in ev["bloqueos"]])
        self.assertFalse(self.veredicto(d, res, propia=True)["bloquea"])

    def test_si_changes_cae_corre_todo_y_gate_final_queda_rojo_AC_074_7(self):
        # AC-074.7: un `changes` caído deja las salidas vacías: cada job corre (nada se saltea por una salida vacía)
        # y el veredicto es rojo por `changes`.
        res = self.corren({})
        self.assertEqual(set(res.values()), {"success"}, res)
        ev = GF.evaluar("failure", {}, res, {}, "pull_request", cabeza_propia=True)
        self.assertTrue(ev["bloquea"])
        self.assertIn("changes", [n for n, _ in ev["bloqueos"]])

    def test_un_changes_cancelado_no_corre_nada_pero_gate_final_no_lo_da_por_verde_AC_074_7(self):
        # AC-074.7: cancelled() saltea los jobs; el veredicto de un run cancelado no puede ser verde.
        res = self.corren({}, cancelado=True)
        self.assertEqual(set(v for k, v in res.items() if k != "lints"), {"skipped"})
        ev = GF.evaluar("cancelled", {}, {**res, "lints": "cancelled"}, {}, "pull_request", cabeza_propia=True)
        self.assertTrue(ev["bloquea"])


class TestCiLints(unittest.TestCase):
    # Lo único que `cpp-tests` conserva (D102): la suite y lo que necesita la suite compilada. El diff del artefacto
    # (su self-test) sigue en los dos jobs. Todo lo demás vive en `lints`, que corre siempre.
    SOLO_EN_CPP_TESTS = ["bash scripts/run-cpp-tests.sh", "python3 scripts/diff-published-artifact.py --self-test"]
    # Lo de `cpp-tests` que `lints` NO corre, con su razón: una excepción nueva es una decisión.
    EXCEPCIONES_SIMPLES = {
        "bash scripts/run-cpp-tests.sh": "compila y corre la suite: necesita el toolchain y es lo que `cpp-tests` mide",
    }
    EXCEPCIONES_PASOS = {
        "Install build tools": "instala cmake/ninja/g++ para la suite; `lints` no compila nada",
        "stb_vorbis con buffer acotado": "compila TUs en 32 bits (g++-multilib): es toolchain, no un lint",
        "Ningun test depende del reloj": "check-time-dependence.sh necesita la suite compilada y su traza",
    }
    TESTS_DE_SCRIPTS = ["bash scripts/test-touches-native.sh", "python3 scripts/test-affected-gates.py",
                        "python3 scripts/test-gate-final.py", "bash scripts/test-attestation.sh",
                        "python3 scripts/mutate-affected-gates.py", "python3 scripts/mutate-gate-final.py"]
    # Lo de `gate_guardrails` que `lints` NO corre, con su razón (una excepción nueva es una decisión, no un olvido).
    EXCEPCIONES_GUARDRAILS = {
        "bash scripts/check-no-ui-in-library.sh":
            "resuelve el classpath con Gradle (JDK, SDK de Android y NDK): es un paso del job `build`, su celda en la tabla",
    }

    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()
        self.lints = self.pasos["lints"]
        self.runs = runs_de(self.lints)
        spec = importlib.util.spec_from_file_location("affected_gates", os.path.join(AQUI, "affected-gates.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.lista = [n for n in m.LISTA_CERRADA if n.endswith((".py", ".sh"))]

    @staticmethod
    def cmd(nombre):
        return ("bash " if nombre.endswith(".sh") else "python3 ") + "scripts/" + nombre

    def guardrails(self):
        t = leer(GATE_SH)
        cuerpo = t.split("gate_guardrails() {\n", 1)[1].split("\n}\n", 1)[0]
        cmds = []
        for l in cuerpo.splitlines():
            m = re.match(r"^\s*step guardrails \S+\s+(.*?)\s*\|\|\s*return 1\s*$", l)
            if m:
                cmds.append(m.group(1))
        return cmds

    def test_lints_contiene_todo_gate_guardrails_AC_074_14(self):
        # AC-074.14: el job `lints` es la celda de lints del esquema nuevo; lo que el gate local corre y a él le falta
        # es un lint que el CI nuevo no ejecutaría.
        gg = self.guardrails()
        self.assertGreaterEqual(len(gg), 30)
        faltan = [c for c in gg if c not in self.runs and c not in self.EXCEPCIONES_GUARDRAILS]
        self.assertEqual(faltan, [])

    def test_lints_contiene_todo_lint_o_test_de_script_de_cpp_tests_AC_074_14(self):
        # AC-074.14: un paso nuevo de cpp-tests sin clasificar no puede escaparse de `lints`.
        for p in self.pasos["cpp-tests"]:
            run = run_de(p)
            if run is None:
                continue
            nombre = nombre_de(p)
            if "\n" in run.strip():
                ok = any(nombre.startswith(k) or k in nombre for k in self.EXCEPCIONES_PASOS)
                self.assertTrue(ok, "paso multilínea de cpp-tests sin clasificar: %s" % nombre)
                continue
            r = run.strip()
            if r in self.EXCEPCIONES_SIMPLES:
                continue
            if re.match(r"^(python3|bash) scripts/", r):
                self.assertIn(r, self.runs, "falta en lints: %s" % r)

    def test_la_excepcion_de_check_no_ui_esta_justificada_y_su_paso_sigue_en_build_AC_074_14(self):
        # AC-074.14: lo que `lints` no trae queda dicho en un solo lugar, con su porqué, y sigue corriendo en su celda.
        (cmd, razon), = self.EXCEPCIONES_GUARDRAILS.items()
        self.assertGreater(len(razon), 60)
        self.assertIn(cmd, self.guardrails())
        self.assertNotIn(cmd, self.runs)
        self.assertIn(cmd, runs_de(self.pasos["build"]))
        self.assertNotRegex("\n".join(self.jobs["lints"]), r"setup-java|setup-android|setup-gradle|sdkmanager|android-sdk-packages")

    def test_las_excepciones_son_nombradas_y_justificadas_AC_074_14(self):
        for k, razon in list(self.EXCEPCIONES_SIMPLES.items()) + list(self.EXCEPCIONES_PASOS.items()):
            self.assertGreater(len(razon), 20, k)
        self.assertEqual(sorted(self.EXCEPCIONES_SIMPLES), ["bash scripts/run-cpp-tests.sh"])
        nombres = [nombre_de(p) for p in self.pasos["cpp-tests"]]
        for k in self.EXCEPCIONES_PASOS:
            self.assertTrue(any(k in n for n in nombres), "la excepción %r ya no existe en cpp-tests" % k)
        self.assertNotIn("bash scripts/run-cpp-tests.sh", self.runs)

    def test_los_14_de_la_lista_cerrada_con_self_test_antes_AC_074_14(self):
        # AC-074.14: un lint sin su --self-test antes queda verde para siempre si su parser se rompe.
        self.assertEqual(len(self.lista), 14)
        for n in self.lista:
            c = self.cmd(n)
            self.assertIn(c + " --self-test", self.runs, n)
            self.assertIn(c, self.runs, n)
            self.assertLess(self.runs.index(c + " --self-test"), self.runs.index(c), n)
        self.assertIn("python3 scripts/check-windows-not-run.py", self.runs)
        self.assertIn("python3 scripts/check-windows-not-run.py --self-test", self.runs)
        self.assertIn("python3 scripts/diff-published-artifact.py --self-test", self.runs)

    def test_los_tests_de_scripts_van_despues_de_los_lints_AC_074_14(self):
        # AC-074.14: los lints baratos primero; los tests y mutantes de scripts, al final y en este orden.
        idx = [self.runs.index(c) for c in self.TESTS_DE_SCRIPTS]
        self.assertEqual(idx, sorted(idx))
        ultimo_lint = max(self.runs.index(self.cmd(n)) for n in self.lista)
        for c in self.TESTS_DE_SCRIPTS[1:]:
            self.assertGreater(self.runs.index(c), ultimo_lint, c)
        self.assertGreater(self.runs.index("bash scripts/test-touches-native.sh"), -1)

    def test_lints_corre_siempre_AC_074_14(self):
        # AC-074.14: `lints` es la única celda que nunca se saltea: sin needs, sin if y sin continue-on-error.
        j = self.jobs["lints"]
        for l in j:
            s = l.strip()
            s = s[2:] if s.startswith("- ") else s
            self.assertFalse(re.match(r"^(needs|if|continue-on-error):", s), l)
        self.assertEqual(v_job(j, "runs-on"), "ubuntu-latest")
        self.assertRegex(v_job(j, "timeout-minutes") or "", r"^\d+$")
        self.assertIn("peor medido", "\n".join(j))

    def test_cpp_tests_no_tiene_copias_de_los_lints_AC_074_14(self):
        # AC-074.14 (D102): los lints viven en `lints`, que corre siempre; una copia en `cpp-tests` es tiempo del job más
        # caro de Linux y dos fuentes de verdad. Bug: un lint copiado de vuelta (o `test-attestation.sh`).
        runs = runs_de(self.pasos["cpp-tests"])
        scripts = [r for r in runs if re.match(r"^(python3|bash) scripts/", r)]
        self.assertEqual(sorted(scripts), sorted(self.SOLO_EN_CPP_TESTS))
        for n in self.lista:
            c = self.cmd(n)
            self.assertNotIn(c, runs, n)
            self.assertNotIn(c + " --self-test", runs, n)
            self.assertIn(c, self.runs, "falta en lints: %s" % n)
        for c in ("bash scripts/test-attestation.sh", "bash scripts/test-touches-native.sh"):
            self.assertNotIn(c, runs)
            self.assertIn(c, self.runs)
        for r in runs:
            self.assertNotRegex(r, r"scripts/check-", r)
            self.assertNotRegex(r, r"scripts/test-", r)

    def test_cpp_tests_conserva_la_suite_y_check_time_dependence_AC_074_14(self):
        # AC-074.14 (D66, D102): check-time-dependence.sh necesita la suite compilada y su traza: se queda donde está
        # la suite, y después de ella. Bug: moverlo a `lints` (que no compila nada) o perderlo.
        nombres = [nombre_de(p) for p in self.pasos["cpp-tests"]]
        suite = [i for i, p in enumerate(self.pasos["cpp-tests"]) if (run_de(p) or "").strip() == "bash scripts/run-cpp-tests.sh"]
        tiempo = [i for i, p in enumerate(self.pasos["cpp-tests"]) if "check-time-dependence.sh" in (run_de(p) or "")]
        self.assertEqual(len(suite), 1, nombres)
        self.assertEqual(len(tiempo), 1, nombres)
        self.assertLess(suite[0], tiempo[0])
        self.assertNotIn("check-time-dependence", "\n".join(self.jobs["lints"]))


class TestCiWindowsCross(unittest.TestCase):
    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()
        self.j = self.jobs["windows-cross"]
        self.ps = self.pasos["windows-cross"]
        self.todo = "\n".join(self.j)

    def test_job_requerido_de_hoy_se_comporta_como_los_demas_AC_074_1(self):
        # AC-074.1 (D58, D95): igual que los otros jobs de código: needs changes, su `if` por celda y sin continue-on-error.
        self.assertEqual(v_job(self.j, "needs"), "changes")
        self.assertEqual(v_job(self.j, "if"), IF_CELDA % "windows-cross")
        self.assertEqual(v_job(self.j, "runs-on"), "ubuntu-latest")
        self.assertIsNone(v_job(self.j, "continue-on-error"))
        self.assertNotRegex(self.todo, r"(?m)^\s*(- )?continue-on-error:")
        self.assertRegex(v_job(self.j, "timeout-minutes") or "", r"^\d+$")

    def test_construye_la_imagen_y_corre_el_gate_adentro_AC_074_1(self):
        # AC-074.1 (D58): la imagen sale de build-image.sh (base por digest) y el gate corre adentro, sin acciones nuevas.
        corridas = [run_de(p) for p in self.ps if run_de(p)]
        run = "\n".join(corridas)
        self.assertIn("bash scripts/windows-cross/build-image.sh", run)
        self.assertIn("bash scripts/gate.sh --only windows-cross", run)
        self.assertRegex(run, r"docker run --init --rm")
        self.assertIn("-name '*.obj' -o -name '*.o'", run)
        self.assertIn('echo "WMA_OBJETOS=$objetos"', run)
        self.assertIn('echo "WMA_SIMBOLOS_T=$n"', run)
        self.assertIn('echo "WMA_EXPORTS_JNI=$e"', run)
        self.assertIn("\"${WMA_CROSS_PREFIX}nm\" -g \"$dll\" | awk '$2 == \"T\"' | wc -l", run)
        self.assertIn('--user "$(id -u):$(id -g)"', run)
        self.assertRegex(run, r"HOME=")
        self.assertRegex(run, r"safe\.directory")
        self.assertNotIn("${{", run)
        usos = [p[0] for p in self.ps if "uses:" in p[0]]
        self.assertEqual(len(usos), 1)
        self.assertRegex(usos[0], CHECKOUT_USO)

    DOCKER_REAL = '#!/bin/bash\n[ "$1" = run ] || exit 9\nexec bash -s\n'
    DOCKER_MUERTO = '#!/bin/bash\n[ "$1" = run ] || exit 9\ncat > /dev/null\necho "Killed"\nexit 0\n'

    def cruce(self, gate_sh, docker):
        """Corre el `run:` real del paso del contenedor con un docker falso que ejecuta el script de stdin."""
        tmp = tempfile.mkdtemp(prefix="wma-test-wc.")
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = os.path.join(tmp, "repo")
        for ruta, texto in (("scripts/windows-cross/build-image.sh", "echo imagen-falsa\n"),
                            ("scripts/gate.sh", gate_sh), ("../bin/docker", docker)):
            full = os.path.normpath(os.path.join(repo, ruta))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(texto)
            os.chmod(full, 0o755)
        paso = paso_por(self.ps, name="Construir la imagen y correr windows-cross adentro")
        runner = os.path.join(tmp, "runner")
        os.makedirs(runner)
        env = dict(os.environ, RUNNER_TEMP=runner, HOME=os.path.join(tmp, "home"),
                   PATH=os.path.join(tmp, "bin") + os.pathsep + os.environ["PATH"])
        p = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", run_de(paso)], cwd=repo, env=env,
                           capture_output=True, text=True, timeout=120)
        return p.returncode, p.stdout + p.stderr

    def test_el_gate_no_lee_el_script_del_contenedor_AC_074_1(self):
        # AC-074.1: el script entra por stdin (`bash -s`); un comando del gate que lea stdin se comería el
        # `exit "$rc"` y el paso saldría verde con el gate en rojo. El rc del gate tiene que llegar.
        for rc in (0, 7):
            with self.subTest(rc=rc):
                codigo, log = self.cruce("cat > /dev/null\nexit %d\n" % rc, self.DOCKER_REAL)
                self.assertEqual(codigo, rc, log)
                self.assertIn("WMA_RC=%d" % rc, log)

    def test_un_contenedor_que_no_llega_al_final_es_rojo_AC_074_1(self):
        # AC-074.1: sin la línea final con el rc el gate no terminó: aunque docker salga 0, el paso es rojo.
        codigo, log = self.cruce("exit 0\n", self.DOCKER_MUERTO)
        self.assertNotEqual(codigo, 0, log)
        self.assertIn("sin llegar al final", log)
        # Y un docker que ya falló conserva su rc.
        codigo, log = self.cruce("exit 0\n", self.DOCKER_MUERTO.replace("exit 0", "exit 137"))
        self.assertEqual(codigo, 137, log)

    def resumen(self, log):
        """Corre el paso «Objetos y exports» del YAML con un log de cruce dado; devuelve el resumen del run."""
        tmp = tempfile.mkdtemp(prefix="wma-test-wc.")
        self.addCleanup(shutil.rmtree, tmp, True)
        paso = paso_por(self.ps, name="Objetos y exports del cruce (informa)")
        self.assertEqual(v_paso(paso, "if"), "always()")
        if log is not None:
            with open(os.path.join(tmp, "cruce.log"), "w", encoding="utf-8") as f:
                f.write(log)
        res = os.path.join(tmp, "resumen.md")
        open(res, "w").close()
        p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run_de(paso)],
                           env=dict(os.environ, RUNNER_TEMP=tmp, GITHUB_STEP_SUMMARY=res),
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return leer(res)

    def test_el_resumen_cuenta_objetos_y_exports_AC_074_1(self):
        # AC-074.1 (D58): objetos y exports van al resumen para compararlos con la Mac.
        r = self.resumen("windows-cross: x\nWMA_OBJETOS=1\nruido\nWMA_OBJETOS=809\nWMA_SIMBOLOS_T=1\nWMA_SIMBOLOS_T=6077\nWMA_EXPORTS_JNI=1\nWMA_EXPORTS_JNI=676\n")
        self.assertIn("objetos compilados (desktop, tests, tests-posix y DLL): 809", r)
        self.assertIn("símbolos globales T de la DLL (nm -g): 6077 (la Mac da 6077)", r)
        self.assertIn("exports JNI de la DLL (objdump -p): 676", r)
        self.assertNotIn("no se pudo contar", r)

    def test_lo_que_no_se_puede_contar_se_dice_y_no_se_inventa_AC_074_1(self):
        # AC-074.1 (D58): sin log, sin objetos o sin export, el resumen lo dice y no da número.
        for log in (None, "", "  desktop: 100 objetos, 0 fallan\n", "WMA_OBJETOS=\nWMA_SIMBOLOS_T=\nWMA_EXPORTS_JNI=\n",
                    "WMA_OBJETOS=abc\nWMA_SIMBOLOS_T=abc\nWMA_EXPORTS_JNI=abc\n", "WMA_EXPORTS_DLL=6077\n", " WMA_OBJETOS=5\n"):
            r = self.resumen(log)
            self.assertIn("objetos compilados: no se pudo contar", r, repr(log))
            self.assertIn("símbolos globales T de la DLL (nm -g): no se pudo contar", r, repr(log))
            self.assertIn("exports JNI de la DLL (objdump -p): no se pudo contar", r, repr(log))
            self.assertNotRegex(r, r"(objetos|símbolos|exports)[^\n]*: \d", repr(log))
        r = self.resumen("WMA_OBJETOS=3\n")
        self.assertIn("objetos compilados (desktop, tests, tests-posix y DLL): 3", r)
        self.assertIn("símbolos globales T de la DLL (nm -g): no se pudo contar", r)
        r = self.resumen("WMA_SIMBOLOS_T=7\n")
        self.assertIn("símbolos globales T de la DLL (nm -g): 7", r)
        self.assertIn("exports JNI de la DLL (objdump -p): no se pudo contar", r)
        self.assertIn("objetos compilados: no se pudo contar", r)

    def test_el_safe_directory_esta_acotado_al_repo_AC_074_1(self):
        # AC-074.1: `safe.directory=*` abriría cualquier repo del contenedor; sólo el montado.
        run = "\n".join(r for r in (run_de(p) for p in self.ps) if r)
        self.assertNotIn("safe.directory *", run)
        self.assertNotRegex(run, r"safe\.directory['\"=\s]+\*")
        self.assertRegex(run, r"GIT_CONFIG_VALUE_0=/src")


class TestCiAtestadas(unittest.TestCase):
    """Corre el `run:` del paso `atestadas` DEL YAML con un `scripts/gate-attestation.py` de mentira (D98, AC-074.5)."""

    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()
        self.paso = paso_por(self.pasos["changes"], id="atestadas")
        self.tmp = tempfile.mkdtemp(prefix="wma-test-atestadas.")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "scripts"))
        self.sh = os.path.join(self.tmp, "paso.sh")
        with open(self.sh, "w", encoding="utf-8") as f:
            f.write(run_de(self.paso))

    def verificador(self, cuerpo):
        # Registra cómo lo llamaron (celda y si Python corre aislado, -I) y deja que `cuerpo` decida qué imprime y su rc.
        with open(os.path.join(self.tmp, "scripts", "gate-attestation.py"), "w") as f:
            f.write("import os, sys\n"
                    "with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'preguntados'), 'a') as _f:\n"
                    "    _f.write(' '.join(sys.argv[1:]) + ' aislado=%d\\n' % sys.flags.isolated)\n"
                    "celda = sys.argv[2]\n" + cuerpo)

    def correr(self, evento="pull_request", filtro="decidido", repo_id="123", head_repo_id="123"):
        salida = os.path.join(self.tmp, "out")
        open(salida, "w").close()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_"))}
        env.update(GITHUB_OUTPUT=salida, EVENTO=evento, FILTRO=filtro, REPO_ID=repo_id, HEAD_REPO_ID=head_repo_id,
                   TMPDIR=self.tmp)
        p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", self.sh], cwd=self.tmp, env=env,
                           capture_output=True, text=True, timeout=60)
        d = {}
        for l in leer(salida).splitlines():
            k, _, v = l.partition("=")
            self.assertNotIn(k, d, "clave repetida: %s" % k)
            d[k] = v
        return p, d

    def preguntados(self):
        ruta = os.path.join(self.tmp, "preguntados")
        return leer(ruta).splitlines() if os.path.exists(ruta) else []

    TODAS_FALSAS = {"atestada-build": "false", "atestada-cpp-tests-macos": "false", "atestada-ios": "false"}
    TODAS_VERDADERAS = {"atestada-build": "true", "atestada-cpp-tests-macos": "true", "atestada-ios": "true"}

    def test_el_paso_va_despues_de_celdas_y_no_puede_poner_rojo_AC_074_5(self):
        # AC-074.5: un fallo acá no puede tumbar a `changes`: continue-on-error y techo corto; sin `${{ }}` en el run.
        self.assertEqual(v_paso(self.paso, "continue-on-error"), "true")
        self.assertEqual(v_paso(self.paso, "timeout-minutes"), "1")
        self.assertIsNone(v_paso(self.paso, "if"))
        self.assertNotIn("${{", run_de(self.paso))
        ids = [v_paso(p, "id") for p in self.pasos["changes"]]
        self.assertLess(ids.index("celdas"), ids.index("atestadas"))

    def test_los_datos_del_evento_entran_por_env_y_nada_mas_AC_074_5(self):
        # AC-074.5 (D98): el id del repo de la cabeza y el del repo, y el filtro, llegan por `env:`; ninguna otra expresión.
        i = self.paso.index(next(l for l in self.paso if l.strip() == "env:"))
        env = {}
        for l in self.paso[i + 1:]:
            if not l.startswith("          "):
                break
            k, _, v = l.strip().partition(": ")
            env[k] = v
        self.assertEqual(env, {"EVENTO": "${{ github.event_name }}", "REPO_ID": "${{ github.repository_id }}",
                               "HEAD_REPO_ID": "${{ github.event.pull_request.head.repo.id }}",
                               "FILTRO": "${{ steps.celdas.outputs.filtro }}"})

    def test_los_techos_de_los_pasos_de_changes_caben_en_el_del_job_AC_074_5(self):
        # AC-074.5: pasos que sumen más que el techo del job lo matarían a él (rojo) y no al paso que falla.
        ps = self.pasos["changes"]
        suma = sum(int(v_paso(p, "timeout-minutes") or 0) for p in ps)
        self.assertGreater(suma, 0)
        self.assertLessEqual(suma, int(v_job(self.jobs["changes"], "timeout-minutes")))

    def test_changes_publica_las_tres_atestadas_AC_074_5(self):
        # AC-074.5: gate-final y los `if:` leen esos outputs; una sin cablear sería «el job corre» para siempre.
        for g in ATESTABLES:
            self.assertIn("      atestada-%s: ${{ steps.atestadas.outputs.atestada-%s }}\n" % (g, g), self.texto, g)
        self.assertEqual(len(re.findall(r"(?m)^      atestada-", self.texto)), 3)

    def test_el_script_viejo_no_existe_ni_se_nombra_AC_074_5(self):
        # AC-074.5 (D98). Bug: volver a un segundo verificador (con su propio digest) al lado de `gate-attestation.py`.
        self.assertFalse(os.path.exists(os.path.join(AQUI, "verify-attestation.sh")))
        self.assertNotIn("verify-attestation", self.texto)
        self.assertNotIn("atestado_viejo", self.texto)

    def test_rc_0_de_verificar_es_true_y_cada_celda_se_pregunta_por_su_nombre_AC_074_5(self):
        # AC-074.5: `verificar` rc 0 da true; se pregunta por build, cpp-tests-macos e ios, en modo aislado (-I).
        self.verificador("sys.exit(0)\n")
        p, d = self.correr()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(d, self.TODAS_VERDADERAS)
        self.assertEqual(sorted(self.preguntados()), sorted("verificar %s aislado=1" % g for g in ATESTABLES))

    def test_cualquier_rc_que_no_sea_0_es_false_y_la_salida_no_cuenta_AC_074_5(self):
        # AC-074.5: sólo el rc dice true; «vigente» impreso con rc 1, un rc raro o un script ausente son false.
        for rc in (1, 2, 3, 10, 255):
            with self.subTest(rc=rc):
                self.verificador("print('vigente: %%s' %% celda)\nsys.exit(%d)\n" % rc)
                p, d = self.correr()
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(d, self.TODAS_FALSAS)
        os.remove(os.path.join(self.tmp, "scripts", "gate-attestation.py"))
        p, d = self.correr()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(d, self.TODAS_FALSAS)

    def test_el_veredicto_de_una_celda_no_contamina_a_otra_AC_074_5(self):
        # AC-074.5: cada celda con el rc de su propia llamada.
        self.verificador("sys.exit(0 if celda == 'ios' else 1)\n")
        _, d = self.correr()
        self.assertEqual(d, dict(self.TODAS_FALSAS, **{"atestada-ios": "true"}))
        self.verificador("sys.exit(0 if celda == 'build' else 1)\n")
        _, d = self.correr()
        self.assertEqual(d, dict(self.TODAS_FALSAS, **{"atestada-build": "true"}))

    def test_sin_pull_request_no_se_consulta_AC_074_5(self):
        # AC-074.5 (AC-074.9): en push, master paga entero; el paso ni pregunta.
        self.verificador("sys.exit(0)\n")
        for evento in ("push", "workflow_dispatch", "schedule", ""):
            with self.subTest(evento=evento):
                p, d = self.correr(evento=evento)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(d, self.TODAS_FALSAS)
                self.assertEqual(self.preguntados(), [])

    def test_con_el_filtro_sin_decidir_no_se_consulta_AC_074_5(self):
        # AC-074.5 (D98). Bug: saltear un job por una atestación cuando el filtro no pudo decir qué cambió (guarda,
        # indeterminado, inválido o ausente): ante la duda corre todo.
        self.verificador("sys.exit(0)\n")
        for filtro in ("guarda", "indeterminado", "invalido", "", "Decidido", "decidido "):
            with self.subTest(filtro=filtro):
                p, d = self.correr(filtro=filtro)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(d, self.TODAS_FALSAS)
                self.assertEqual(self.preguntados(), [])

    def test_una_cabeza_ajena_o_sin_id_no_se_consulta_AC_074_5(self):
        # AC-074.5 (D98, D82). Bug: un fork puede traer su propio `local-gate.json` y `gate-attestation.py`: lo que
        # ejecuta el paso sería suyo. Nulo o vacío es ajena; sólo cuenta el id numérico igual al del repo.
        self.verificador("sys.exit(0)\n")
        casos = {"otro repo": ("123", "456"), "cabeza sin id": ("123", ""), "repo sin id": ("", ""), "repo sin id y cabeza": ("", "123"),
                 "no numérico": ("abc", "abc"), "id con basura": ("123", "123 "), "id con salto": ("123\n", "123\n"),
                 "id con sufijo": ("123", "1234"), "texto null": ("null", "null")}
        for nombre, (repo_id, head) in casos.items():
            with self.subTest(nombre):
                p, d = self.correr(repo_id=repo_id, head_repo_id=head)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(d, self.TODAS_FALSAS)
                self.assertEqual(self.preguntados(), [])

    def test_la_cabeza_de_este_repo_si_se_consulta_AC_074_5(self):
        # AC-074.5: el caso positivo de los tres filtros juntos (el negativo de arriba no puede pasar por no consultar nunca).
        self.verificador("sys.exit(0)\n")
        p, d = self.correr(repo_id="987654321", head_repo_id="987654321")
        self.assertEqual(d, self.TODAS_VERDADERAS)
        self.assertEqual(len(self.preguntados()), 3)

    def test_nada_de_lo_que_imprime_el_script_llega_crudo_al_log_AC_074_5(self):
        # AC-074.5 (D81). Bug: stdout/stderr de `verificar` van al log del job y llevan datos del PR (pins, digest, rutas):
        # una línea que empieza con `::` o con `##[` es un comando del runner (`::add-mask::` descarta outputs).
        for veneno in VENENOS + ["x" * 5000, "\x1b[2J\x1b]0;t\x07", "a\r::stop-commands::t"]:
            with self.subTest(veneno=veneno[:30]):
                self.verificador("sys.stdout.write(%r + '\\n')\nsys.stderr.write(%r + '\\n')\nsys.exit(1)\n" % (veneno, veneno))
                p, d = self.correr()
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(d, self.TODAS_FALSAS)
                texto = p.stdout + p.stderr
                self.assertEqual(comandos_del_runner(texto), [], texto)
                self.assertNotIn("##[", texto)
                for c in "\r\u2028\u2029\u0085\x00\x1b\x07":
                    self.assertNotIn(c, texto)
                for l in texto.split("\n"):
                    self.assertRegex(l, r"^(verificar (build|cpp-tests-macos|ios): rc=\d+|> .*|)$", repr(l))
                    self.assertLess(len(l), 450)

    def test_el_veneno_tampoco_pasa_si_el_script_sale_0_AC_074_5(self):
        # AC-074.5: el rama de «vigente» también imprime lo del archivo atestado (digest, pins): mismo saneo.
        self.verificador("print('::add-mask::true')\nprint('##[error]x')\nsys.exit(0)\n")
        p, d = self.correr()
        self.assertEqual(d, self.TODAS_VERDADERAS)
        self.assertEqual(comandos_del_runner(p.stdout + p.stderr), [])

    def test_no_deja_temporales_AC_074_5(self):
        # AC-074.5: los logs de cada llamada son temporales y se borran al salir.
        self.verificador("print('x')\nsys.exit(0)\n")
        self.correr()
        self.assertEqual([x for x in os.listdir(self.tmp) if x.startswith("atestadas.")], [])


def comandos_del_runner(salida):
    """Líneas que el runner de Actions leería como comando: `::` al inicio (tras espacios) o `##[` en cualquier parte."""
    out = []
    for l in re.split(r"[\n\r]", salida) + salida.splitlines():
        if l.lstrip().startswith("::") or "##[" in l:
            out.append(l)
    return out


VENENOS = ["x\n::add-mask::true", "x\n##[add-mask]true", "x\r  ::add-mask::true", "x\u2028::add-mask::true",
           "x\u0085##[add-mask]true", "::add-mask::true", "x\n\n:::add-mask::true", "###[add-mask]true"]


class TestCiSaltoPorAtestacion(unittest.TestCase):
    """Los tres jobs de macOS y Linux que se saltean por la atestación, y nada más."""

    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()

    def test_el_if_exacto_de_los_tres_jobs_AC_074_5(self):
        # AC-074.5 (D95): un job ya atestado queda `skipped` sin esperar runner; build y cpp-tests-macos nombran su propio
        # output. `ios` no: en un PR con el filtro decidido ya no corre en el runner (`ios-en-runner`), que es el único
        # caso en que `atestada-ios` puede ser true; leerlo además sería una condición que nunca cambia nada.
        for j in ("build", "cpp-tests-macos"):
            self.assertEqual(v_job(self.jobs[j], "if"), IF_ATESTABLE % (j, j), j)
        self.assertEqual(v_job(self.jobs["ios"], "if"), IF_IOS)

    def test_atestada_true_saltea_y_cualquier_otra_cosa_corre_AC_074_5(self):
        # AC-074.5 (D95): sólo un `true` explícito de su propia celda saltea; vacío, ausente o raro hacen correr.
        for j in ("build", "cpp-tests-macos"):
            e = v_job(self.jobs[j], "if")
            self.assertFalse(evalua_if(e, salidas_de_changes(**{"atestada_" + j: "true"})), j)
            for v in ("false", "", "True", "1", "raro"):
                self.assertTrue(evalua_if(e, salidas_de_changes(**{"atestada_" + j: v})), (j, v))
            otra = [x for x in ("build", "cpp-tests-macos") if x != j][0]
            self.assertTrue(evalua_if(e, salidas_de_changes(**{"atestada_" + otra: "true"})), j)
            s = salidas_de_changes()
            del s["atestada-" + j]
            self.assertTrue(evalua_if(e, s), j)

    def test_los_otros_jobs_no_llevan_atestada_AC_074_5(self):
        # AC-074.5: un `atestada-*` en el `if` de otro job lo saltearía sin que nadie lo haya atestado.
        for j, ls in self.jobs.items():
            if j in ("build", "cpp-tests-macos"):
                continue
            self.assertNotIn("atestada", v_job(ls, "if") or "", j)
            self.assertNotIn("needs.changes.outputs.atestada", "\n".join(ls), j)

    def test_sale_el_esquema_viejo_AC_074_5(self):
        # AC-074.5: ni el paso attest, ni el informe por celda de los jobs, ni `atestado_viejo`, ni un `if` que los lea.
        sin_comentarios = re.sub(r"(?m)^\s*#.*$", "", self.texto)
        self.assertNotIn("steps.attest", sin_comentarios)
        self.assertNotIn("atestado_viejo", self.texto)
        self.assertNotIn("Atestación por celda", self.texto)
        for j in ATESTABLES:
            self.assertNotIn("attest", [v_paso(p, "id") for p in self.pasos[j]], j)
            self.assertNotIn("gate-attestation.py verificar", "\n".join(self.jobs[j]), j)
            for p in self.pasos[j]:
                self.assertNotIn("steps.", v_paso(p, "if") or "", j)

    def test_los_pasos_con_otro_if_lo_conservan_AC_074_5(self):
        # AC-074.5: el XCFramework sigue fuera del PR: su `if` propio no se pierde con el de la atestación.
        for n in ("Assemble XCFramework — WA-4.1", "Verify the XCFramework carries the engine — WA-4.1"):
            p = paso_por(self.pasos["ios"], name=n)
            self.assertEqual(v_paso(p, "if"), "github.event_name != 'pull_request'", n)


class TestCiIosMetadata(unittest.TestCase):
    def test_compila_el_source_set_compartido_de_ios_AC_074_12(self):
        # AC-074.12: iosMain compartido lo compila un consumidor KMP; gate.sh ya lo compila y el job ios no.
        t, jobs, pasos = ci_cargar()
        ps = pasos["ios"]
        nombres = [nombre_de(p) for p in ps]
        i = [k for k, n in enumerate(nombres) if n.startswith("Compile iOS targets")][0]
        nuevo = ps[i + 1]
        self.assertEqual(run_de(nuevo).strip(), "./gradlew :audio:compileIosMainKotlinMetadata")
        self.assertIsNone(v_paso(nuevo, "if"))
        self.assertEqual(v_paso(ps[i], "if"), v_paso(nuevo, "if"))
        self.assertIn("AC-074.12", "\n".join(jobs["ios"]))
        self.assertEqual(run_de(ps[i]).strip(),
                         "./gradlew :audio:compileKotlinIosArm64 :audio:compileKotlinIosSimulatorArm64")
        self.assertNotIn("compileIosMainKotlinMetadata", "\n".join(jobs["build"] + jobs["cpp-tests"]))


class TestCiIf(unittest.TestCase):
    """D95: el `if:` REAL de cada job requerido, evaluado con las salidas de `changes` (vacías incluidas)."""

    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()

    def corre(self, j, **kw):
        return evalua_if(v_job(self.jobs[j], "if"), salidas_de_changes(**kw))

    def test_un_changes_caido_hace_correr_a_todos_AC_074_7(self):
        # AC-074.7. Bug: un `if` que exige `== 'true'` (o lee `code`): con las salidas vacías de un `changes` caído el
        # job se saltearía y nadie sabría que no corrió. Fail-closed por construcción: el valor vacío corre.
        for j in REQUERIDOS_CON_IF:
            self.assertTrue(evalua_if(v_job(self.jobs[j], "if"), {}), j)
            self.assertTrue(evalua_if(v_job(self.jobs[j], "if"), {k: "" for k in salidas_de_changes()}), j)

    def test_cada_job_se_saltea_solo_con_un_false_explicito_de_su_celda_AC_074_1(self):
        # AC-074.1 (D95). Cada celda: false -> skipped; true, vacío o raro -> corre; y la salida de OTRA celda no la saltea.
        for j in REQUERIDOS_CON_IF:
            self.assertFalse(self.corre(j, **{j: "false"}), j)
            for v in ("true", "", "False", "FALSE", "raro", "0"):
                self.assertTrue(self.corre(j, **{j: v}), (j, v))
            for otra in OCHO:
                if otra != j:
                    self.assertTrue(self.corre(j, **{otra: "false"}), "%s no depende de %s" % (j, otra))

    def test_cancelled_saltea_a_todos_AC_074_7(self):
        # AC-074.7: `!cancelled()` primero: un run cancelado no arranca jobs nuevos.
        for j in REQUERIDOS_CON_IF:
            self.assertFalse(evalua_if(v_job(self.jobs[j], "if"), salidas_de_changes(), cancelado=True), j)

    def test_ios_no_corre_en_el_runner_si_ios_en_runner_es_false_AC_074_1(self):
        # AC-074.1 (D10, D95): un PR con el filtro decidido no corre `ios`; sólo un `false` explícito lo saltea.
        self.assertFalse(self.corre("ios", **{"ios_en_runner": "false"}))
        for v in ("true", "", "False", "raro"):
            self.assertTrue(self.corre("ios", **{"ios_en_runner": v}), v)
        for j in REQUERIDOS_CON_IF:
            if j != "ios":
                self.assertTrue(self.corre(j, **{"ios_en_runner": "false"}), "%s no lee ios-en-runner" % j)

    def test_la_atestacion_no_saltea_a_las_celdas_de_linux_ni_a_windows_cross_AC_074_5(self):
        # AC-074.5 (D95): la atestación no cubre a Linux (D9) y windows-cross no se saltea por atestación (corre en ubuntu).
        for j in ("cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "windows-cross", "ios"):
            self.assertTrue(self.corre(j, atestada_build="true", atestada_cpp_tests_macos="true", atestada_ios="true"), j)

    def test_los_ocho_checks_se_reportan_siempre_AC_074_7(self):
        # AC-074.7: cada requerido es un job de primer nivel que se saltea por `if` y nunca por matrix, strategy o un
        # `needs` que no sea `changes`: así un job no necesario es `skipped` y no desaparece del PR.
        for j in REQUERIDOS_CON_IF + ["lints", "gate-final", "changes"]:
            self.assertIn(j, self.jobs)
            cuerpo = "\n".join(ci_antes_de_pasos(self.jobs[j]))
            self.assertNotRegex(cuerpo, r"(?m)^    (strategy|matrix|uses):", j)
        self.assertEqual(v_job(self.jobs["gate-final"], "if"), "${{ always() }}")
        self.assertEqual(v_job(self.jobs["gate-final"], "needs"), "[changes, lints, cpp-tests, cpp-tests-asan, cpp-tests-tsan, build, windows-cross, cpp-tests-macos, ios]")


class TestCiGateFinal(unittest.TestCase):
    def setUp(self):
        self.texto, self.jobs, self.pasos = ci_cargar()
        self.j = self.jobs["gate-final"]
        self.ps = self.pasos["gate-final"]

    def test_needs_es_exactamente_el_resto_de_los_jobs_AC_074_7(self):
        # AC-074.7: un job que gate-final no espera no figura en NEEDS_JSON y su resultado se vería como «falta».
        v = v_job(self.j, "needs")
        self.assertTrue(v.startswith("[") and v.endswith("]"), v)
        necesarios = [x.strip() for x in v[1:-1].split(",")]
        self.assertEqual(len(necesarios), len(set(necesarios)))
        self.assertEqual(set(necesarios), set(self.jobs) - {"gate-final"})

    def test_corre_siempre_y_con_checkout_AC_074_7(self):
        # AC-074.7: `always()` evita que un job rojo lo saltee; sin checkout no hay gate-final.py que correr.
        self.assertEqual(v_job(self.j, "if"), "${{ always() }}")
        self.assertEqual(v_job(self.j, "runs-on"), "ubuntu-latest")
        self.assertRegex(self.ps[0][0], CHECKOUT_USO)
        self.assertIsNone(v_job(self.j, "continue-on-error"))

    def test_el_veredicto_recibe_needs_y_evento_por_env_AC_074_8(self):
        # AC-074.8: toJSON(needs) por env (nunca dentro del run) y el resumen en el archivo del run; aislado con -I.
        p = self.ps[-1]
        t = "\n".join(p)
        self.assertIn("NEEDS_JSON: ${{ toJSON(needs) }}", t)
        self.assertIn("EVENTO: ${{ github.event_name }}", t)
        # D99: los dos ids que deciden si la cabeza es de este repo entran por env, igual que en `atestadas`.
        self.assertIn("REPO_ID: ${{ github.repository_id }}", t)
        self.assertIn("HEAD_REPO_ID: ${{ github.event.pull_request.head.repo.id }}", t)
        self.assertNotRegex(nombre_de(p).lower(), r"sombra|informa")
        self.assertEqual(run_de(p).strip(), 'python3 -I scripts/gate-final.py veredicto --resumen "$GITHUB_STEP_SUMMARY"')
        self.assertEqual(len(self.ps), 2)

    def test_las_celdas_coinciden_con_las_claves_de_job_AC_074_7(self):
        # AC-074.7: gate-final lee needs[<celda>]; una celda sin job del mismo nombre es siempre «no figura».
        self.assertTrue(set(GF.CELDAS) <= set(self.jobs))
        self.assertEqual(set(self.jobs), set(GF.CELDAS) | {"changes", "gate-final"})


# --- el PR de release informa «probada para un release» (REQ-074 S4; informa y no decide) -----------------

def tsv_release(no=(), motivo="atestada en el árbol de S", extra=None):
    """La salida de `gate-attestation.py probada-pr`: una fila por celda, `celda<TAB>ok|no<TAB>clase<TAB>fuente<TAB>motivo`."""
    filas = []
    for c in OCHO:
        ok = c not in no
        filas.append("\t".join([c, "ok" if ok else "no", "ok" if ok else "atestar", "el árbol de S" if ok else "-",
                                motivo if ok else (extra or {}).get(c, "sin entrada para %s" % c)]))
    return "\n".join(filas) + "\n"


class TestVeredictoRelease(Entorno):
    needs = TestVeredictoCli.needs

    def veredicto(self, needs, pr=None, evento="pull_request"):
        env = {"EVENTO": evento, "FAKE_ATT": "{}", "NEEDS_JSON": needs,
               "FAKE_JOBS_LOG": os.path.join(self.tmp, "jobs-pr.json")}
        if pr is not None:
            env["FAKE_PR"] = json.dumps(pr)
        r = os.path.join(self.tmp, "resumen.md")
        if os.path.exists(r):
            os.remove(r)
        rc, out, err = self.correr(["veredicto", "--resumen", r], env)
        return rc, out, err, (leer(r) if os.path.exists(r) else "")

    def test_en_un_release_decidido_informa_con_la_funcion_AC_074_10(self):
        # AC-074.10. Bug: que `gate-final` reimplemente «probada» (D77: una sola función) o que la deje decidir el rc.
        rc, out, err, md = self.veredicto(self.needs(release="true"), pr=[1, tsv_release(no=["ios", "lints"])])
        self.assertEqual(rc, 0, err)
        self.assertIn("probada-pr", "\n".join(self.llamadas()))
        self.assertRegex(md, r"(?i)probada para un release")
        self.assertRegex(md, r"(?m)^\| *ios *\| *NO ")
        self.assertRegex(md, r"(?m)^\| *build *\| *ok ")
        self.assertRegex(md, r"(?i)informativo")
        self.assertIn("Veredicto: pasa", md)

    def test_le_pasa_a_la_funcion_los_resultados_de_los_jobs_del_pr_AC_074_10(self):
        # AC-074.10. Bug: pasarle los jobs de otro run o inventar los que faltan.
        n = self.needs(release="true", res={"cpp-tests-tsan": "skipped", "ios": "failure", "lints": None})
        self.veredicto(n, pr=[0, tsv_release()])
        with open(os.path.join(self.tmp, "jobs-pr.json"), encoding="utf-8") as f:
            jobs = json.load(f)["jobs"]
        esperado = {c: "success" for c in OCHO if c != "lints"}
        esperado.update({"cpp-tests-tsan": "skipped", "ios": "failure"})
        self.assertEqual(jobs, esperado)

    def test_sin_release_o_sin_filtro_decidido_no_llama_a_la_funcion_AC_074_10(self):
        # AC-074.10. Bug: informar en un PR normal o cuando el filtro no decidió: cambiaría la salida de hoy.
        for kw in ({"release": "false"}, {"release": "true", "filtro": "indeterminado"},
                   {"release": "true", "filtro": "invalido"}, {"release": "true", "filtro": "guarda"}):
            self.setUp()
            rc, out, err, md = self.veredicto(self.needs(**kw), pr=[0, tsv_release()])
            self.assertEqual(rc, 0, (kw, err))
            self.assertNotIn("probada-pr", "\n".join(self.llamadas()), kw)
            self.assertNotRegex(md, r"(?i)probada para un release", kw)

    def test_el_rc_no_cambia_con_lo_que_diga_la_funcion_AC_074_10(self):
        # AC-074.10. Bug: bloquear en S4 lo que S5 va a bloquear: un rc 1 de la función no es un rc 1 del veredicto.
        for pr in ([1, tsv_release(no=OCHO)], [0, tsv_release()], [3, ""], [2, "uso"], [1, "basura"], [0, tsv_release()[:-40]]):
            rc, out, err, md = self.veredicto(self.needs(release="true"), pr=pr)
            self.assertEqual(rc, 0, pr)
        rc, *_ = self.veredicto(self.needs(release="true", res={"windows-cross": "failure"}, afectadas=["build"]), pr=[1, tsv_release()])
        self.assertEqual(rc, 1)

    def test_si_la_funcion_no_se_puede_leer_lo_dice_y_no_inventa_un_veredicto_AC_074_10(self):
        # AC-074.10. Bug: una salida rota leída como «las ocho probadas».
        for pr in ([3, ""], [0, ""], [0, tsv_release()[:-40]], [0, "x\ty\n"], [2, tsv_release()]):
            rc, out, err, md = self.veredicto(self.needs(release="true"), pr=pr)
            self.assertRegex(md, r"(?i)no se pudo leer", pr)
            self.assertNotRegex(md, r"(?m)^\| *build *\| *ok ")

    def test_en_push_tambien_informa_AC_074_10(self):
        # AC-074.10. Bug: el commit de release que llega a master sin informe.
        self.veredicto(self.needs(release="true"), pr=[0, tsv_release()], evento="push")
        self.assertIn("probada-pr", "\n".join(self.llamadas()))

    def test_lo_ajeno_se_sanea_en_el_resumen_AC_074_10(self):
        # AC-074.10. Bug: el motivo viene de la atestación de una rama: `@usuario`, HTML o `::` llegan al resumen de Actions.
        malo = "x @evil <b>hola</b> `rm -rf` ::error::boom | otra celda"
        _, out, _, md = self.veredicto(self.needs(release="true"), pr=[1, tsv_release(no=["ios"], extra={"ios": malo})])
        for veneno in ("@evil", "<b>", "`rm", "::", "| otra celda"):
            self.assertNotIn(veneno, md)
            self.assertNotIn(veneno, out)

    def test_el_motivo_conserva_la_puntuacion_legible_AC_074_10(self):
        # AC-074.10. Bug: sanear tanto que el motivo quede ilegible («?» por cada dos puntos).
        _, _, _, md = self.veredicto(self.needs(release="true"),
                                     pr=[1, tsv_release(no=["ios"], extra={"ios": "el árbol de S: sin entrada para ios; origin/master: no existe"})])
        self.assertIn("sin entrada para ios; origin/master: no existe", md)


if __name__ == "__main__":
    unittest.main()
