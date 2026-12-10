#!/usr/bin/env python3
# ============================================================================
# El test de scripts/gate-final.py (REQ-074: AC-074.1, .6, .7 y .8).
#
#   python3 scripts/test-gate-final.py [Clase.test ...]
#
# Sale != 0 si algo falla. Sólo stdlib. El script a probar sale de GATE_FINAL (default:
# scripts/gate-final.py): el corredor de mutantes apunta a una copia mutada y exige rojo.
# GATE_FINAL_CI es la ruta del workflow que el corredor puede mutar; el CI en sombra todavía
# no llama a esta CLI, así que ningún test la lee hasta que exista el job.
# Los tests de CLI copian gate-final.py a un tmpdir con un gate-attestation.py falso al lado:
# el script de producción no tiene ninguna puerta trasera para eso.
# Escrito desde los criterios; cada test dice qué bug plausible atrapa.
# ============================================================================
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
CON_VIEJO = ["build", "ios", "cpp-tests-macos"]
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


def caso(res=None, afectadas=None, viejos=(), att=None, evento="pull_request", changes="success",
         filtro="decidido", release="false", code="true", ajenas=(), **por_celda):
    """Corre el núcleo con todo en success y todas afectadas, salvo lo que se pida."""
    resultados = {c: "success" for c in OCHO}
    resultados.update(res or {})
    resultados = {c: r for c, r in resultados.items() if r is not None}
    afect = _afectadas_de(afectadas)
    salidas = {c: ("true" if c in afect else "false") for c in OCHO}
    salidas.update(filtro=filtro, release=release, code=code)
    viejos_d = {c: True for c in viejos}
    return GF.evaluar(changes, salidas, resultados, viejos_d, att or {}, evento, ajenas)


def celda(ev, nombre):
    for fila in ev["celdas"]:
        if fila["celda"] == nombre:
            return fila
    raise AssertionError("falta la celda %s" % nombre)


# --- CLI -------------------------------------------------------------------------------------

FALSO = '''\
import json, os, sys
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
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

    def correr(self, args, env=None, script=None):
        e = {k: v for k, v in os.environ.items() if k not in ("NEEDS_JSON", "EVENTO")}
        e.update(PYTHONDONTWRITEBYTECODE="1", FAKE_LOG=self.log)
        e.update(env or {})
        p = subprocess.run([sys.executable, script or self.script] + args, env=e,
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

    def test_skipped_de_una_afectada_no_es_verde_AC_074_6(self):
        # AC-074.6: skipped de una celda afectada nunca figura corrida ni pasada.
        ev = caso({"cpp-tests-asan": "skipped"})
        f = celda(ev, "cpp-tests-asan")
        self.assertEqual(f["estado"], "falta")
        self.assertTrue(f["bloquea"])

    def test_skipped_por_code_dice_que_lo_salto_el_esquema_de_hoy_AC_074_6(self):
        # AC-074.6: el motivo distingue «la salteó el esquema de hoy» de un salto inexplicado.
        ev = caso({"cpp-tests": "skipped"}, code="false")
        self.assertIn("la salteó el esquema de hoy", celda(ev, "cpp-tests")["motivo"])
        ev = caso({"cpp-tests": "skipped"}, code="true")
        self.assertNotIn("la salteó el esquema de hoy", celda(ev, "cpp-tests")["motivo"])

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
                salidas.update(filtro="decidido", release="false", code="true")
                if v is None:
                    del salidas["cpp-tests"]
                else:
                    salidas["cpp-tests"] = v
                ev = GF.evaluar("success", salidas, {c: "skipped" for c in OCHO}, {}, {}, "pull_request")
                self.assertTrue(celda(ev, "cpp-tests")["afectada"])

    def test_lints_siempre_afectada_AC_074_6(self):
        # AC-074.6: el lint corre siempre; un «false» en su salida no lo exime.
        salidas = {c: "false" for c in OCHO}
        salidas.update(filtro="decidido", release="false", code="true")
        ev = GF.evaluar("success", salidas, {c: "skipped" for c in OCHO}, {}, {}, "pull_request")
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

    def test_success_por_atestacion_vieja_sin_vigente_no_prueba_AC_074_6(self):
        # AC-074.6: el job «verde» saltó sus pasos con la atestación del esquema viejo; sin entrada
        # vigente por celda no probó nada.
        ev = caso(viejos=["build", "ios", "cpp-tests-macos"], att={})
        self.assertEqual(celda(ev, "build")["estado"], "falta")
        self.assertEqual(celda(ev, "ios")["estado"], "pendiente")
        self.assertEqual(celda(ev, "cpp-tests-macos")["estado"], "pendiente")
        self.assertTrue(ev["bloquea"])
        for c in ("build", "ios"):
            self.assertIn("atestación vieja", celda(ev, c)["motivo"])
            self.assertIn("otro run: no se sabe", celda(ev, c)["motivo"])

    def test_success_por_atestacion_vieja_con_vigente_esta_atestada_AC_074_6(self):
        # AC-074.6: con la entrada vigente por celda sí.
        ev = caso(viejos=["build"], att={"build": "vigente"})
        self.assertEqual(celda(ev, "build")["estado"], "atestada")
        self.assertFalse(ev["bloquea"])

    def test_atestado_viejo_solo_vale_si_es_true_AC_074_6(self):
        # AC-074.6: el output llega como texto «true»; el núcleo sólo acepta el booleano verdadero.
        salidas = {c: "true" for c in OCHO}
        salidas.update(filtro="decidido", release="false", code="true")
        ev = GF.evaluar("success", salidas, {c: "success" for c in OCHO}, {"build": "false"}, {}, "pull_request")
        self.assertEqual(celda(ev, "build")["estado"], "corrida")

    def test_atestado_viejo_se_ignora_fuera_de_los_tres_jobs_AC_074_6(self):
        # AC-074.6: sólo build, ios y cpp-tests-macos traen el output; en otra celda no puede quitar una corrida.
        ev = caso(viejos=["cpp-tests", "windows-cross"])
        self.assertEqual(celda(ev, "cpp-tests")["estado"], "corrida")
        self.assertEqual(celda(ev, "windows-cross")["estado"], "corrida")

    def test_success_y_no_afectada_con_viejo_es_no_afectada_AC_074_6(self):
        # AC-074.6: si el filtro no la afecta, no se exige prueba aunque haya saltado por la atestación vieja.
        ev = caso(viejos=["build"], afectadas=["ios"])
        self.assertEqual(celda(ev, "build")["estado"], "no-afectada")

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
        # AC-074.6: el producto resultado x afectada x atestación x viejo x release x celda cumple
        # invariantes simples; atrapa la combinación que un caso a mano no pensó.
        resultados = ["success", "failure", "cancelled", "skipped", None, "raro"]
        n = 0
        for res, afect, att, viejo, release, c, evento in itertools.product(
                resultados, (True, False), ("vigente", "no-vigente", "no-se-sabe", "no-aplica"),
                (True, False), ("false", "true"), OCHO, ("pull_request", "push")):
            n += 1
            ev = caso({c: res}, afectadas=[c] if afect else [], viejos=[c] if viejo else [],
                      att={c: att}, release=release, evento=evento)
            f = celda(ev, c)
            msg = "%s %s afect=%s att=%s viejo=%s rel=%s %s -> %s" % (c, res, afect, att, viejo, release, evento, f["estado"])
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
                self.assertFalse(viejo and c in CON_VIEJO, msg)
            if res == "success" and afectada and not (viejo and c in CON_VIEJO):
                self.assertEqual(f["estado"], "corrida", msg)
            if f["estado"] == "atestada":
                self.assertIn(res, ("success", "skipped"), msg)
                self.assertTrue(afectada, msg)
                self.assertEqual(att, "vigente", msg)
                self.assertEqual(evento, "pull_request", msg)
                self.assertIn(c, LOCALES, msg)
            if f["estado"] == "pendiente":
                self.assertIn(c, PENDIBLES, msg)
                self.assertEqual(release, "false", msg)
                self.assertIn(res, ("success", "skipped"), msg)
                self.assertFalse(f["bloquea"], msg)
            if f["estado"] == "falta":
                self.assertIn(res, ("success", "skipped"), msg)
                self.assertTrue(afectada, msg)
            if f["estado"] == "no-afectada":
                self.assertFalse(afectada, msg)
                self.assertIn(res, ("success", "skipped"), msg)
            if not afectada and res in ("success", "skipped"):
                self.assertEqual(f["estado"], "no-afectada", msg)
            if f["estado"] in ("pendiente", "falta"):
                self.assertIn("otro run: no se sabe", f["motivo"], msg)
            self.assertEqual(c in ev["contradicciones"], (not afectada and res == "failure"), msg)
        self.assertEqual(n, 6 * 2 * 4 * 2 * 2 * 8 * 2)


class TestVeredictoCli(Entorno):
    def needs(self, res=None, afectadas=None, viejos=(), changes="success", filtro="decidido",
              release="false", code="true", extra=None):
        afect = _afectadas_de(afectadas)
        n = {c: {"result": (res or {}).get(c, "success"), "outputs": {}} for c in OCHO}
        for c, r in list((res or {}).items()):
            if r is None:
                del n[c]
        for c in viejos:
            n[c]["outputs"]["atestado_viejo"] = "true"
        salidas = {c: ("true" if c in afect else "false") for c in OCHO}
        salidas.update(filtro=filtro, release=release, code=code)
        n["changes"] = {"result": changes, "outputs": salidas}
        n.update(extra or {})
        return json.dumps(n)

    def veredicto(self, needs, evento="pull_request", att=None, resumen=True, extra_args=()):
        env = {"EVENTO": evento, "FAKE_ATT": json.dumps(att or {})}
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

    def test_todo_verde_habria_pasado_y_rc_0_AC_074_7(self):
        # AC-074.7: en sombra el veredicto informa y sale 0; el resumen dice «habría pasado».
        rc, out, err, md = self.veredicto(self.needs())
        self.assertEqual(rc, 0, err)
        self.assertIn("habría pasado", md)
        self.assertNotIn("habría bloqueado", md)
        self.assertEqual(out.strip(), md.strip())
        self.assertRegex(md.splitlines()[0].lower(), r"informativo")
        self.assertRegex(md.splitlines()[0].lower(), r"sombra")
        self.assertNotIn("pass", md.lower())

    def test_resumen_con_la_tabla_de_las_ocho_AC_074_7(self):
        # AC-074.7: celda | afectada | estado | motivo, una fila por celda.
        _, _, _, md = self.veredicto(self.needs())
        self.assertRegex(md, r"\| *celda *\| *afectada *\| *estado *\| *motivo *\|")
        for c in OCHO:
            self.assertEqual(len([l for l in md.splitlines() if l.startswith("| %s " % c)]), 1, c)

    def test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado_AC_074_7(self):
        # AC-074.7: un bloqueo no rompe el CI en sombra; nombra cada celda con su motivo.
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped", "cpp-tests": "failure"}))
        self.assertEqual(rc, 0)
        self.assertIn("habría bloqueado", md)
        self.assertNotIn("habría pasado", md)
        self.assertRegex(md, r"(?s)habría bloqueado.*build")
        self.assertRegex(md, r"(?s)habría bloqueado.*cpp-tests")

    def test_habria_pasado_nombra_los_pendientes_AC_074_7(self):
        # AC-074.7: pasar con pendientes lo dice.
        rc, _, _, md = self.veredicto(self.needs(res={"ios": "skipped"}))
        self.assertEqual(rc, 0)
        self.assertIn("habría pasado", md)
        self.assertRegex(md, r"(?s)habría pasado.*ios")

    def test_contradiccion_es_rc_1_y_nombra_la_celda_AC_074_7(self):
        # AC-074.7: la única señal que rompe en sombra es la que desmiente al filtro.
        rc, out, err, md = self.veredicto(self.needs(res={"windows-cross": "failure"}, afectadas=["build"]))
        self.assertEqual(rc, 1)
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
                self.assertNotIn("habría pasado", out + md)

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
        self.assertIn("habría bloqueado", md)
        self.assertEqual(rc, 0)

    def test_push_con_atestacion_vigente_no_salva_a_build_AC_074_6(self):
        # AC-074.6: el caso de arriba, de punta a punta en la CLI, mirando la fila de build.
        _, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), evento="push", att=self.vigentes("build"))
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("falta", fila)

    def test_atestacion_vigente_en_pull_request_cubre_a_la_celda_AC_074_6(self):
        # AC-074.6: de punta a punta: skipped + vigente = atestada, habría pasado.
        rc, _, _, md = self.veredicto(self.needs(res={"build": "skipped"}), att=self.vigentes("build"))
        fila = [l for l in md.splitlines() if l.startswith("| build ")][0]
        self.assertIn("atestada", fila)
        self.assertIn("habría pasado", md)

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
        self.assertEqual(rc, 0, err)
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
        self.assertEqual(rc, 0, err)
        for malo in ("::error", "@alguien", "<b>", "](http"):
            self.assertNotIn(malo, md + out + err)
        for l in md.splitlines():
            self.assertFalse(l.startswith("::"))
            self.assertFalse(l.startswith("##["))

    def test_clave_ajena_bloquea_AC_074_6(self):
        # AC-074.6: de punta a punta.
        rc, _, _, md = self.veredicto(self.needs(extra={"otro-job": {"result": "success"}}))
        self.assertEqual(rc, 0)
        self.assertIn("habría bloqueado", md)
        self.assertIn("otro-job", md)

    def test_changes_en_failure_habria_bloqueado_AC_074_6(self):
        # AC-074.6: de punta a punta.
        rc, _, _, md = self.veredicto(self.needs(changes="failure", res={"build": "skipped"}))
        self.assertEqual(rc, 0)
        self.assertIn("habría bloqueado", md)

    def test_job_ausente_no_se_sabe_AC_074_6(self):
        # AC-074.6: un job que falta en needs no es verde.
        rc, _, _, md = self.veredicto(self.needs(res={"cpp-tests-tsan": None}))
        fila = [l for l in md.splitlines() if l.startswith("| cpp-tests-tsan ")][0]
        self.assertIn("no se sabe", fila)
        self.assertIn("habría bloqueado", md)

    def test_outputs_no_texto_no_eximen_AC_074_6(self):
        # AC-074.6: outputs con tipos raros (bool, null) cuentan como afectada.
        n = json.loads(self.needs(afectadas=[], res={c: "skipped" for c in OCHO[1:]}))
        n["changes"]["outputs"]["build"] = False
        n["changes"]["outputs"]["ios"] = None
        rc, _, _, md = self.veredicto(json.dumps(n))
        self.assertEqual(rc, 0)
        for c in ("build", "ios"):
            fila = [l for l in md.splitlines() if l.startswith("| %s " % c)][0]
            self.assertRegex(fila, r"falta|pendiente")

    def test_resumen_se_agrega_AC_074_7(self):
        # AC-074.7: el archivo de resumen es compartido; se agrega, no se pisa.
        r = self.escribir("compartido.md", "previo\n")
        rc, out, _, md = self.veredicto(self.needs(), resumen=False, extra_args=["--resumen", r])
        t = leer(r)
        self.assertTrue(t.startswith("previo\n"))
        self.assertIn("habría pasado", t)

    def test_error_sin_stdout_verde_AC_074_7(self):
        # AC-074.7: el error propio no imprime «habría pasado» por ningún canal.
        rc, out, err, md = self.veredicto("{no")
        self.assertEqual(rc, 3)
        self.assertNotIn("habría pasado", out + err + md)

    def test_atestado_viejo_de_punta_a_punta_AC_074_6(self):
        # AC-074.6: el output atestado_viejo de un job success lo vuelve «sin prueba» si no hay vigente.
        _, _, _, md = self.veredicto(self.needs(viejos=["build", "ios"]), att=self.vigentes("ios"))
        fila = lambda c: [l for l in md.splitlines() if l.startswith("| %s " % c)][0]
        self.assertIn("falta", fila("build"))
        self.assertIn("atestada", fila("ios"))
        self.assertIn("habría bloqueado", md)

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


if __name__ == "__main__":
    unittest.main()
