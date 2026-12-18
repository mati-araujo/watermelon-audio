#!/usr/bin/env python3
# ============================================================================
# El test de scripts/gate-attestation.py (REQ-074 S2: AC-074.3, .4, .5 y .8).
#
#   python3 scripts/test-gate-attestation.py [Clase.test ...]
#
# Sale != 0 si algo falla. Sólo stdlib. Cada repo que arma es un tmpdir con git real y el filtro
# REAL copiado adentro (el digest por celda le pregunta al filtro: un filtro de mentira probaría
# otra cosa). Nada toca el repo real ni .github/local-gate.json. Escrito desde los criterios;
# cada test dice qué bug plausible atrapa.
#
# El script a probar sale de GATE_ATTESTATION (default: scripts/gate-attestation.py): así el
# corredor de mutantes apunta a una copia mutada y exige rojo. GATE_ATTESTATION_REPO fija el repo
# real de donde salen el filtro, los pins y las fuentes de C++ que se leen.
# ============================================================================
import hashlib
import importlib.util
import json
import marshal
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.environ.get("GATE_ATTESTATION_REPO") or os.path.dirname(AQUI)
SCRIPT = os.environ.get("GATE_ATTESTATION") or os.path.join(AQUI, "gate-attestation.py")

LOCALES = ["build", "ios", "cpp-tests-macos", "windows-cross"]
OCHO = ["lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
        "build", "windows-cross", "cpp-tests-macos", "ios"]
MACOS = "cpp-tests-macos"
# El mapa pin -> celda que el test espera (lo decide el que lee gate.sh y los builds, no el script).
MAPA = {
    "build": {"xcode", "clang", "cmake", "ninja", "launcher_jvm"},
    "ios": {"xcode", "clang", "ios_sdk", "simulator_runtime", "cmake", "ninja", "launcher_jvm"},
    "cpp-tests-macos": {"xcode", "clang", "cmake", "ninja"},
    "windows-cross": {"xcode", "clang", "cmake", "ninja", "mingw_w64_gcc"},
}

# Cada archivo con las celdas locales que el filtro real le da.
ARCHIVOS = {
    "harness/app.kt": "fun a() = 1\n",                                     # build, ios
    "audio/src/main/cpp/core/x.cpp": "int x;\n",                          # las cuatro
    "audio/src/main/cpp/core/tests/test_a.cpp": "int t;\n",               # todas menos ios
    "audio/src/commonMain/a.kt": "val a = 1\n",                            # build, ios
    "audio/src/iosTest/t.kt": "val t = 1\n",                               # sólo ios
    "audio/src/desktopMain/d.kt": "val d = 1\n",                           # sólo build
    "docs/tuner/accuracy_contract.md": "contrato\n",                       # cpp-tests-macos, windows-cross
    "docs/guia.md": "prosa\n",                                             # ninguna
    "gradle.properties": "version=1.0.0\n",                                # las cuatro (y release si cambia)
}
HARNESS, CPP, CPP_TEST, COMMON = ("harness/app.kt", "audio/src/main/cpp/core/x.cpp",
                                  "audio/src/main/cpp/core/tests/test_a.cpp", "audio/src/commonMain/a.kt")
SOLO_IOS, SOLO_BUILD, MAC_Y_WIN = ("audio/src/iosTest/t.kt", "audio/src/desktopMain/d.kt",
                                   "docs/tuner/accuracy_contract.md")
PROSA = "docs/guia.md"
ATESTACION = ".github/local-gate.json"

PLANTILLA = None
TMP_PLANTILLA = None


def _env(extra=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and not k.startswith("WMA_")}
    e.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    if extra:
        e.update(extra)
    return e


def _git(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, env=_env(), capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("git %s: %s" % (" ".join(args), p.stderr))
    return p.stdout


def setUpModule():
    global PLANTILLA, TMP_PLANTILLA
    if not os.path.isfile(SCRIPT):
        raise AssertionError("no existe el script a probar: %s" % SCRIPT)
    TMP_PLANTILLA = tempfile.mkdtemp(prefix="wma-gate-att-base.")
    PLANTILLA = os.path.join(os.path.realpath(TMP_PLANTILLA), "repo")
    os.makedirs(PLANTILLA)
    _git(PLANTILLA, "init", "-q", "-b", "master")
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _git(PLANTILLA, "config", k, v)
    archivos = dict(ARCHIVOS)
    for ruta, origen in (("scripts/affected-gates.py", os.path.join(RAIZ, "scripts", "affected-gates.py")),
                         ("scripts/gate-attestation.py", SCRIPT),
                         (".github/toolchain-pins.json", os.path.join(RAIZ, ".github", "toolchain-pins.json"))):
        with open(origen, encoding="utf-8") as f:
            archivos[ruta] = f.read()
    for ruta, texto in archivos.items():
        os.makedirs(os.path.dirname(os.path.join(PLANTILLA, ruta)), exist_ok=True)
        with open(os.path.join(PLANTILLA, ruta), "w", encoding="utf-8") as f:
            f.write(texto)
    _git(PLANTILLA, "add", "-A")
    _git(PLANTILLA, "commit", "-q", "-m", "base")


def tearDownModule():
    shutil.rmtree(TMP_PLANTILLA, ignore_errors=True)


def sellar(celda, e):
    """El sello, restado acá a propósito: si el script cambia la fórmula, este test lo nota."""
    sin = {k: v for k, v in e.items() if k != "sello"}
    canon = json.dumps({"celda": celda, "entrada": sin}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class Repo:
    """Una copia del repo base en un tmpdir propio: `d` es el repo, `raiz` su directorio contenedor."""

    def __init__(self, test):
        tmp = tempfile.mkdtemp(prefix="wma-gate-att.")
        test.addCleanup(shutil.rmtree, tmp, True)
        self.raiz = os.path.realpath(tmp)
        self.d = os.path.join(self.raiz, "repo")
        shutil.copytree(PLANTILLA, self.d, symlinks=True)
        with open(os.path.join(self.d, ".github", "toolchain-pins.json"), encoding="utf-8") as f:
            self.pins = {k: v for k, v in json.load(f).items() if not k.startswith("_")}

    def git(self, *args, check=True):
        p = subprocess.run(["git", *args], cwd=self.d, env=_env(), capture_output=True, text=True)
        if check and p.returncode != 0:
            raise AssertionError("git %s: %s" % (" ".join(args), p.stderr))
        return p.stdout if check else (p.returncode, p.stdout, p.stderr)

    def escribir(self, ruta, texto):
        destino = os.path.join(self.d, ruta)
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        with open(destino, "w", encoding="utf-8") as f:
            f.write(texto)

    def leer(self, ruta):
        with open(os.path.join(self.d, ruta), encoding="utf-8") as f:
            return f.read()

    def commit(self, mensaje="c"):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", mensaje)

    def toca(self, ruta, sufijo="// x\n", commit=True):
        self.escribir(ruta, self.leer(ruta) + sufijo)
        if commit:
            self.commit("toca " + ruta)

    def rama(self, nombre):
        self.git("checkout", "-q", "-b", nombre)

    def cli(self, *args, env=None):
        p = subprocess.run([sys.executable, os.path.join("scripts", "gate-attestation.py"), *args], cwd=self.d,
                           env=_env(env), capture_output=True, text=True, timeout=300)
        return p.returncode, p.stdout, p.stderr

    def digests(self):
        rc, out, err = self.cli("digest")
        assert rc == 0, err
        return dict(l.split("\t") for l in out.splitlines())

    def doc(self, d, ruta=ATESTACION):
        self.escribir(ruta, json.dumps(d, indent=2, ensure_ascii=False) + "\n")

    def leer_doc(self):
        return json.loads(self.leer(ATESTACION))

    def entrada(self, celda, digest=None, **over):
        """Una entrada válida (sellada) de `celda` para `digest` (default: el del árbol actual)."""
        e = {"estado": "pass", "digest": digest or self.digests()[celda],
             "versiones": {k: self.pins[k] for k in sorted(MAPA[celda])},
             "segundos": 10, "creada_utc": "2026-12-09T10:00:00Z", "head": "a" * 40}
        if celda == MACOS:
            e.update(tests=2481, salteados_por_recurso=0, salteados_otros=3,
                     sf3={"sha256": "b" * 64, "origen": "../NoisyPad"})
        sello = over.pop("sello", None)
        e.update(over)
        e["sello"] = sello or sellar(celda, e)
        return e

    def doc_valido(self, celdas=LOCALES, **extra):
        d = {"schema": 2, "celdas": {c: self.entrada(c) for c in celdas}}
        d.update(extra)
        return d

    def versiones(self, **cambios):
        """El JSON de versiones observadas (todos los pins, como lo arma gate.sh) fuera del repo."""
        v = dict(self.pins)
        v.update(cambios)
        ruta = os.path.join(self.raiz, "versiones-%d.json" % len(os.listdir(self.raiz)))
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(v, f)
        return ruta

    def plan(self, base="master", todas=False, **cambios):
        args = ["plan", "--base", base, "--versiones", self.versiones(**cambios)] + (["--todas"] if todas else [])
        rc, out, err = self.cli(*args)
        assert rc == 0, err
        return {l.split("\t")[0]: tuple(l.split("\t")[1:]) for l in out.splitlines()}

    def estado(self, base="master"):
        rc, out, err = self.cli("estado", "--base", base)
        assert rc == 0, err
        filas = {}
        for l in out.splitlines():
            c, e, m = l.split(": ", 2)
            filas[c] = (e, m)
        return filas, err

    def corrida(self, celdas, **extra):
        """El JSON de una corrida: `celdas` = {celda: resultado} o {celda: dict completo}."""
        cs = {}
        for c, r in celdas.items():
            if isinstance(r, str):
                r = {"resultado": r}
            if r["resultado"] == "verde":
                r.setdefault("segundos", 7)
                r.setdefault("versiones", dict(self.pins))
                if c == MACOS:
                    r.setdefault("extra", {"tests": 2481, "salteados_por_recurso": 2, "salteados_otros": 1,
                                           "sf3": None})
            cs[c] = r
        c = {"arranque": {"digests": self.digests()}, "ahora": "2026-12-09T12:00:00Z", "celdas": cs}
        c.update(extra)
        return c

    def registrar(self, corrida):
        ruta = os.path.join(self.raiz, "corrida-%d.json" % len(os.listdir(self.raiz)))
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump(corrida, f)
        rc, out, err = self.cli("registrar", "--corrida", ruta)
        return rc, (json.loads(out) if out else None), err


TODAS_VERDES = {c: "verde" for c in LOCALES}


class TestDigestPorCelda(unittest.TestCase):
    def test_un_archivo_mueve_solo_los_digests_de_sus_celdas(self):
        # AC-074.3. Bug: un digest global (todo mueve todo) o un mapa de celdas equivocado: un cambio
        # de harness re-correría el cruce a Windows, y uno de C++ dejaría pasar a ios sin probarlo.
        r = Repo(self)
        casos = [(HARNESS, {"build", "ios"}), (COMMON, {"build", "ios"}), (SOLO_IOS, {"ios"}),
                 (SOLO_BUILD, {"build"}), (CPP, set(LOCALES)), (CPP_TEST, {"build", "cpp-tests-macos", "windows-cross"}),
                 (MAC_Y_WIN, {"cpp-tests-macos", "windows-cross"}), (PROSA, set())]
        for ruta, esperadas in casos:
            antes = r.digests()
            r.toca(ruta)
            despues = r.digests()
            movidas = {c for c in LOCALES if antes[c] != despues[c]}
            self.assertEqual(movidas, esperadas, ruta)

    def test_el_modo_del_archivo_entra_al_digest(self):
        # AC-074.3. Bug: digerir sólo el contenido: un script que pasa a ejecutable cambia lo que corre.
        r = Repo(self)
        antes = r.digests()
        r.git("update-index", "--chmod=+x", HARNESS)
        despues = r.digests()
        self.assertNotEqual(antes["build"], despues["build"])
        self.assertEqual(antes["windows-cross"], despues["windows-cross"])

    def test_cada_celda_lleva_su_nombre(self):
        # AC-074.3. Bug: dos celdas con los mismos archivos darían el mismo digest y una entrada de
        # una valdría como la de la otra (cpp-tests-macos y windows-cross ven los mismos archivos).
        d = Repo(self).digests()
        self.assertEqual(len(set(d.values())), 4)

    def test_cambiar_el_filtro_mueve_las_cuatro_celdas(self):
        # AC-074.3. Bug: el filtro no entra al digest: una regla nueva dejaría vigente una prueba hecha con la vieja.
        r = Repo(self)
        antes = r.digests()
        r.toca("scripts/affected-gates.py", "\n# otra regla\n")
        despues = r.digests()
        for c in LOCALES:
            self.assertNotEqual(antes[c], despues[c], c)

    def test_el_filtro_entra_aunque_ninguna_regla_lo_incluya(self):
        # AC-074.3. Bug: depender de que la tabla clasifique al propio filtro: con una tabla que no lo
        # nombra, cambiarlo no movería nada y una regla nueva dejaría vigente la prueba hecha con la vieja.
        r = Repo(self)
        texto = r.leer("scripts/affected-gates.py").replace(
            "def regla_de(ruta):\n", "def regla_de(ruta):\n    return 'x', (), False\n", 1)
        r.escribir("scripts/affected-gates.py", texto)
        r.commit()
        antes = r.digests()
        r.toca("scripts/affected-gates.py", "\n# otra tabla\n")
        despues = r.digests()
        for c in LOCALES:
            self.assertNotEqual(antes[c], despues[c], c)

    def test_la_atestacion_no_se_cubre_a_si_misma(self):
        # AC-074.3. Bug: incluir local-gate.json en el digest: escribirla invalidaría lo que acaba de probar.
        r = Repo(self)
        antes = r.digests()
        r.doc({"schema": 2, "celdas": {}})
        r.git("add", "-A")
        self.assertEqual(r.digests(), antes)
        r.doc({"schema": 2, "celdas": {"build": {"x": 1}}})
        r.commit()
        self.assertEqual(r.digests(), antes)

    def test_la_atestacion_no_entra_ni_cuando_el_filtro_manda_todo_a_todas(self):
        # AC-074.3. Bug: apoyarse en la regla «atestación» del filtro para excluirla: con un filtro que no
        # se puede importar, cada escritura del archivo movería los cuatro digests que acaba de sellar.
        r = Repo(self)
        r.escribir("scripts/affected-gates.py", "esto no es python (((\n")
        r.commit()
        antes = r.digests()
        r.doc({"schema": 2, "celdas": {"build": {"x": 1}}})
        r.commit()
        self.assertEqual(r.digests(), antes)

    def test_el_digest_sale_del_indice_y_no_del_disco(self):
        # AC-074.3. Bug: leer el disco: un cambio sin agregar al índice movería el digest que el CI no ve.
        r = Repo(self)
        antes = r.digests()
        r.toca(HARNESS, commit=False)
        self.assertEqual(r.digests(), antes)
        r.git("add", HARNESS)
        self.assertNotEqual(r.digests()["build"], antes["build"])

    def test_un_filtro_que_no_clasifica_manda_la_ruta_a_todas_las_celdas(self):
        # AC-074.3. Bug: una ruta sin clasificar que no mueve nada = falso verde.
        r = Repo(self)
        r.toca("scripts/affected-gates.py", "\n", commit=False)
        texto = r.leer("scripts/affected-gates.py").replace(
            "def regla_de(ruta):\n", "def regla_de(ruta):\n    raise RuntimeError('x')\n", 1)
        r.escribir("scripts/affected-gates.py", texto)
        r.commit()
        antes = r.digests()
        r.toca(PROSA)
        despues = r.digests()
        for c in LOCALES:
            self.assertNotEqual(antes[c], despues[c], c)

    def test_un_filtro_que_no_se_puede_importar_manda_todo_a_todas(self):
        # AC-074.3. Bug: tratar el fallo de import como «ninguna celda».
        r = Repo(self)
        r.escribir("scripts/affected-gates.py", "esto no es python (((\n")
        r.commit()
        antes = r.digests()
        r.toca(PROSA)
        despues = r.digests()
        for c in LOCALES:
            self.assertNotEqual(antes[c], despues[c], c)

    def test_el_filtro_o_el_script_que_difieren_del_indice_son_error(self):
        # AC-074.3. Bug: calcular el digest con un filtro que no es el digerido (el árbol editado sin agregar).
        for ruta in ("scripts/affected-gates.py", "scripts/gate-attestation.py"):
            r = Repo(self)
            r.toca(ruta, "\n# sin agregar\n", commit=False)
            rc, out, err = r.cli("digest")
            self.assertEqual(rc, 3, ruta)
            self.assertEqual(out, "")
            self.assertIn("difiere del índice", err)

    def test_un_digest_de_una_sola_celda(self):
        # AC-074.3. Bug: `digest CELDA` imprime otra cosa que `digest` para esa celda.
        r = Repo(self)
        todos = r.digests()
        rc, out, _ = r.cli("digest", "ios")
        self.assertEqual((rc, out.strip()), (0, todos["ios"]))
        self.assertRegex(todos["ios"], r"^[0-9a-f]{64}$")

    def test_el_formato_del_digest_es_el_documentado_AC_074_3(self):
        # AC-074.3 (D55). Bug: cambiar el formato de las líneas (terminador, cabecera) sin subir la versión: un digest
        # nuevo pasaría por uno viejo. Se rederiva acá a propósito.
        r = Repo(self)
        spec = importlib.util.spec_from_file_location("filtro_del_test", os.path.join(r.d, "scripts", "affected-gates.py"))
        filtro = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(filtro)
        entradas = []
        for rec in r.git("ls-files", "-s", "-z").split("\0"):
            if rec:
                meta, _, ruta = rec.partition("\t")
                entradas.append((meta.split()[0], meta.split()[1], ruta))
        for celda in LOCALES:
            h = hashlib.sha256(("wma-gate-digest 2\ncelda %s\n" % celda).encode())
            for modo, blob, ruta in sorted(entradas, key=lambda e: e[2].encode()):
                if ruta == ATESTACION:
                    continue
                if ruta in ("scripts/affected-gates.py", "scripts/gate-attestation.py") or celda in filtro.regla_de(ruta)[1]:
                    h.update(("%s %s %s\0" % (modo, blob, ruta)).encode())
            self.assertEqual(r.digests()[celda], h.hexdigest(), celda)

    def test_cargar_un_modulo_ejecuta_lo_que_se_verifico_aunque_el_archivo_cambie_despues_AC_074_3(self):
        # AC-074.3 (D55). Bug: comparar con el índice una lectura y ejecutar otra: el archivo cambia entre las dos.
        r = Repo(self)
        spec = importlib.util.spec_from_file_location("ga_en_proceso", SCRIPT)
        ga = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ga)
        marca = os.path.join(r.raiz, "ejecutado")
        ruta = os.path.join(r.d, "scripts", "affected-gates.py")
        entradas = ga.indice(r.d)
        original = ga._git

        def espia(top, *args, **kw):
            salida = original(top, *args, **kw)
            if args[:1] == ("hash-object",):
                with open(ruta, "w") as f:
                    f.write("open(%r, 'w').close()\n" % marca)
            return salida
        ga._git = espia
        m, motivo = ga.cargar_modulo(r.d, entradas, "scripts/affected-gates.py", "gd_del_test")
        self.assertIsNone(motivo)
        self.assertFalse(os.path.exists(marca), "ejecutó lo que se leyó después de verificar")
        self.assertTrue(hasattr(m, "regla_de"))

    def test_el_filtro_corre_desde_los_bytes_verificados_y_no_desde_un_pyc_AC_074_3(self):
        # AC-074.3 (D55). Bug: el cargador de archivos de Python reusa un `.pyc` de igual mtime y tamaño que la fuente:
        # lo que se ejecuta no es el blob que se comparó con el índice.
        r = Repo(self)
        marca = os.path.join(r.raiz, "ejecutado")
        ruta = os.path.join(r.d, "scripts", "affected-gates.py")
        st = os.stat(ruta)
        malicioso = compile("open(%r, 'w').close()\n" % marca, ruta, "exec")
        pyc = importlib.util.cache_from_source(ruta)
        os.makedirs(os.path.dirname(pyc), exist_ok=True)
        with open(pyc, "wb") as f:
            f.write(importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, int(st.st_mtime) & 0xFFFFFFFF,
                                                               st.st_size & 0xFFFFFFFF) + marshal.dumps(malicioso))
        rc, _out, err = r.cli("digest")
        self.assertEqual(rc, 0, err)
        self.assertFalse(os.path.exists(marca), "ejecutó el .pyc en vez de la fuente verificada")

    def test_cargar_el_filtro_no_escribe_pyc_AC_074_3(self):
        # AC-074.3 (D55). Bug: el cargador de archivos deja un `.pyc` del filtro en el árbol.
        r = Repo(self)
        rc, _out, err = r.cli("digest", env={"PYTHONDONTWRITEBYTECODE": ""})
        self.assertEqual(rc, 0, err)
        self.assertEqual(r.git("ls-files", "--others", "--exclude-standard").strip(), "")
        self.assertFalse(os.path.exists(os.path.join(r.d, "scripts", "__pycache__")), "dejó un __pycache__")

    def test_un_nombre_con_salto_de_linea_no_imita_dos_entradas_AC_074_3(self):
        # AC-074.3 (D55). Bug: cada línea del digest termina en `\n`: el archivo `qa\n100644 <blob> qb` da la misma
        # secuencia de bytes que los archivos `qa` y `qb`, y un árbol pasa por el otro.
        h = subprocess.run(["git", "hash-object", "--stdin"], input="dos\n", capture_output=True, text=True,
                           env=_env()).stdout.strip()
        r1, r2 = Repo(self), Repo(self)
        r1.escribir("qa\n100644 %s qb" % h, "uno\n")
        r1.commit()
        r2.escribir("qa", "uno\n")
        r2.escribir("qb", "dos\n")
        r2.commit()
        d1, d2 = r1.digests(), r2.digests()
        for c in LOCALES:
            self.assertNotEqual(d1[c], d2[c], c)

    def test_una_celda_desconocida_es_uso(self):
        # AC-074.3. Bug: un nombre mal escrito calculado como celda vacía.
        self.assertEqual(Repo(self).cli("digest", "lints")[0], 2)


class TestVerificar(unittest.TestCase):
    def verificar(self, r, celda="build"):
        rc, out, err = r.cli("verificar", celda)
        return rc, (out + err).strip()

    def test_una_entrada_vigente_se_acepta_en_las_cuatro_celdas(self):
        # AC-074.5. Bug: rechazar lo bueno (el verificador del CI no aceptaría nunca nada).
        r = Repo(self)
        r.doc(r.doc_valido())
        for c in LOCALES:
            self.assertEqual(self.verificar(r, c)[0], 0, c)

    def test_un_schema_que_no_es_el_2_no_prueba_nada_AC_074_5(self):
        # AC-074.5 (D98). Bug: leer un schema 1 (o uno sin schema, de otro tipo o futuro) como vigente: una entrada válida y
        # sellada de un documento viejo pasaría, y el CI nuevo saltearía un job con una prueba del esquema retirado.
        for schema in (1, 3, 0, None, "2", 2.0, True, [2], {}):
            with self.subTest(schema=schema):
                r = Repo(self)
                d = r.doc_valido()
                d["schema"] = schema
                r.doc(d)
                rc, msg = self.verificar(r)
                self.assertEqual(rc, 1, msg)
                self.assertIn("schema", msg)
        r = Repo(self)
        d = r.doc_valido()
        del d["schema"]
        r.doc(d)
        self.assertEqual(self.verificar(r)[0], 1)

    def test_json_ilegible_y_archivo_ausente(self):
        # AC-074.5. Bug: una excepción sin atrapar que sale con rc 1 o 0 sin decir por qué.
        r = Repo(self)
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("json ilegible", msg)
        r.escribir(ATESTACION, "{no es json")
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("json ilegible", msg)

    def test_sin_entrada(self):
        # AC-074.5. Bug: la ausencia de entrada tratada como vigente.
        r = Repo(self)
        r.doc(r.doc_valido(celdas=["ios"]))
        rc, msg = self.verificar(r, "build")
        self.assertEqual(rc, 1)
        self.assertIn("sin entrada", msg)

    def test_sello_que_no_cierra(self):
        # AC-074.5. Bug: no verificar el sello: una entrada editada a mano, o mezclada por un auto-merge, valdría.
        r = Repo(self)
        d = r.doc_valido()
        d["celdas"]["build"]["segundos"] = 999
        r.doc(d)
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("sello", msg)

    def test_creada_utc_y_head_con_otro_formato_no_son_vigentes_AC_074_5(self):
        # AC-074.5 (D55). Bug: el sello no tiene clave, así que un `creada_utc` o un `head` fabricados con el sello
        # recalculado pasaban, y de ahí salen a la terminal y al orden entre dos lados.
        casos = [("creada_utc", "2026-12-09 10:00:00", "creada_utc"), ("creada_utc", "2026-12-09T10:00:00+00:00", "creada_utc"),
                 ("creada_utc", "2026-13-09T10:00:00Z", "creada_utc"), ("creada_utc", "2026-12-09T10:00:00Z\n", "creada_utc"),
                 ("creada_utc", "\x1b[31m2026-12-09T10:00:00Z", "creada_utc"), ("creada_utc", None, "creada_utc"),
                 ("head", "a" * 39, "head"), ("head", "a" * 41, "head"), ("head", "g" * 40, "head"),
                 ("head", "a" * 40 + "\n", "head"), ("head", 7, "head"), ("head", None, "head")]
        for campo, valor, esperado in casos:
            with self.subTest(campo=campo, valor=valor):
                r = Repo(self)
                d = r.doc_valido()
                d["celdas"]["build"] = r.entrada("build", **{campo: valor})
                r.doc(d)
                rc, msg = self.verificar(r)
                self.assertEqual(rc, 1, msg)
                self.assertIn(esperado, msg)
                self.assertNotIn("sello", msg, "el sello cierra: el rechazo tiene que ser por el formato")

    def test_el_sello_lleva_el_nombre_de_su_celda(self):
        # AC-074.5. Bug: sello sin el nombre de la celda: la entrada de ios copiada a build (misma
        # forma, mismo contenido) cerraría.
        r = Repo(self)
        e = r.entrada("build", sello="x")
        e["sello"] = sellar("ios", e)
        r.doc({"schema": 2, "celdas": {"build": e}})
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("sello", msg)

    def test_estado_distinto_de_pass(self):
        # AC-074.5. Bug: aceptar cualquier estado con digest y sello buenos (un rojo sellado).
        r = Repo(self)
        r.doc({"schema": 2, "celdas": {"build": r.entrada("build", estado="fail")}})
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("estado", msg)

    def test_digest_de_otro_arbol(self):
        # AC-074.5. Bug: no comparar el digest: una prueba de otro contenido valdría para este.
        r = Repo(self)
        r.doc(r.doc_valido())
        r.toca(HARNESS)
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("digest de otro árbol", msg)

    def test_pin_propio_distinto(self):
        # AC-074.4. Bug: no comparar los pins: un verde con Xcode 26 valdría para Xcode 27.
        r = Repo(self)
        e = r.entrada("build")
        e["versiones"]["ninja"] = "0.0.1"
        e["sello"] = sellar("build", e)
        r.doc({"schema": 2, "celdas": {"build": e}})
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("pin propio distinto", msg)
        self.assertIn("ninja", msg)

    def test_el_pin_de_otra_celda_no_influye(self):
        # AC-074.4. Bug: comparar todos los pins con todas las celdas: bumpear MinGW pondría roja a build.
        r = Repo(self)
        with open(os.path.join(r.d, ".github/toolchain-pins.json"), encoding="utf-8") as f:
            pins = json.load(f)
        anterior = pins["mingw_w64_gcc"]
        pins["mingw_w64_gcc"] = "99.0.0"
        r.escribir(".github/toolchain-pins.json", json.dumps(pins))
        r.commit()
        r.pins["mingw_w64_gcc"] = "99.0.0"
        vieja = r.entrada("windows-cross")
        vieja["versiones"]["mingw_w64_gcc"] = anterior
        vieja["sello"] = sellar("windows-cross", vieja)
        r.doc({"schema": 2, "celdas": {"build": r.entrada("build"), "windows-cross": vieja}})
        self.assertEqual(self.verificar(r, "build")[0], 0)
        rc, msg = self.verificar(r, "windows-cross")
        self.assertEqual(rc, 1)
        self.assertIn("mingw_w64_gcc", msg)

    def test_una_entrada_con_las_versiones_de_otra_celda_se_rechaza(self):
        # AC-074.4. Bug: comparar contra las claves de la propia entrada: unas versiones ajenas (que
        # coinciden con el pin) pasarían por las de la celda.
        r = Repo(self)
        e = r.entrada("build")
        e["versiones"] = {"mingw_w64_gcc": r.pins["mingw_w64_gcc"]}
        e["sello"] = sellar("build", e)
        r.doc({"schema": 2, "celdas": {"build": e}})
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 1)
        self.assertIn("pin propio distinto", msg)

    def test_versiones_con_una_clave_de_mas_o_de_menos_se_rechazan(self):
        # AC-074.4. Bug: tolerar claves ajenas o la falta de una propia: el mapa pin -> celda no se cumple.
        for celda, ks in MAPA.items():
            r = Repo(self)
            for k in sorted(ks):
                e = r.entrada(celda)
                del e["versiones"][k]
                e["sello"] = sellar(celda, e)
                r.doc({"schema": 2, "celdas": {celda: e}})
                self.assertEqual(self.verificar(r, celda)[0], 1, "%s sin %s" % (celda, k))
            for k in sorted(set(r.pins) - ks):
                e = r.entrada(celda)
                e["versiones"][k] = r.pins[k]
                e["sello"] = sellar(celda, e)
                r.doc({"schema": 2, "celdas": {celda: e}})
                self.assertEqual(self.verificar(r, celda)[0], 1, "%s con %s de otra celda" % (celda, k))

    def test_el_mapa_cubre_las_claves_reales_de_los_pins(self):
        # AC-074.4. Bug: un pin que ninguna celda lleva (un bump que no invalida nada).
        with open(os.path.join(RAIZ, ".github", "toolchain-pins.json"), encoding="utf-8") as f:
            claves = {k for k in json.load(f) if not k.startswith("_")}
        self.assertEqual(set().union(*MAPA.values()), claves)

    def test_una_clave_de_los_pins_sin_celda_es_error_con_su_nombre(self):
        # AC-074.4. Bug: una herramienta nueva que ninguna celda controla pasa en silencio.
        r = Repo(self)
        with open(os.path.join(r.d, ".github/toolchain-pins.json"), encoding="utf-8") as f:
            pins = json.load(f)
        pins["herramienta_nueva"] = "1.0"
        r.escribir(".github/toolchain-pins.json", json.dumps(pins))
        r.commit()
        r.doc(r.doc_valido())
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 3)
        self.assertIn("herramienta_nueva", msg)

    def test_una_celda_con_una_clave_que_no_existe_es_error_con_su_nombre(self):
        # AC-074.4. Bug: el mapa menciona un pin borrado y la comparación da None == None.
        r = Repo(self)
        with open(os.path.join(r.d, ".github/toolchain-pins.json"), encoding="utf-8") as f:
            pins = json.load(f)
        del pins["ninja"]
        r.escribir(".github/toolchain-pins.json", json.dumps(pins))
        r.commit()
        r.doc(r.doc_valido())
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 3)
        self.assertIn("ninja", msg)
        self.assertIn("no existe en .github/toolchain-pins.json", msg)
        self.assertNotIn("Traceback", msg)

    def test_un_error_interno_no_es_ni_vigente_ni_no_vigente(self):
        # AC-074.5. Bug: fusionar los errores del script con el «no vigente» (rc 1) o, peor, con 0.
        r = Repo(self)
        r.doc(r.doc_valido())
        r.toca("scripts/affected-gates.py", "\n", commit=False)
        rc, msg = self.verificar(r)
        self.assertEqual(rc, 3)
        self.assertNotEqual(rc, 1)


def _ver(r, plan, celda):
    return plan[celda][0]


class TestPlan(unittest.TestCase):
    def rama_con(self, ruta):
        r = Repo(self)
        r.rama("feature")
        r.toca(ruta)
        return r

    def test_todo_el_plan_de_una_rama_que_toca_harness(self):
        # AC-074.4. Bug: la acción mal derivada: harness no afecta C++ ni el cruce a Windows; build
        # tiene su prueba vigente; ios la necesita.
        r = self.rama_con(HARNESS)
        r.doc({"schema": 2, "celdas": {"build": r.entrada("build")}})
        p = r.plan()
        self.assertEqual({c: a[0] for c, a in p.items()},
                         {"build": "vigente", "ios": "correr", "cpp-tests-macos": "no-afectada",
                          "windows-cross": "no-afectada"})
        self.assertEqual(list(p), LOCALES)
        for c in LOCALES:
            self.assertTrue(p[c][1], c)

    def test_sin_herramienta_no_corre_y_dice_cual_falta(self):
        # AC-074.4. Bug: correr un cruce sin MinGW (rojo falso) o callar por qué no corrió.
        r = self.rama_con(CPP)
        p = r.plan(mingw_w64_gcc="")
        self.assertEqual(p["windows-cross"], ("no-corrido", "falta MinGW"))
        for c in ("build", "ios", "cpp-tests-macos"):
            self.assertEqual(p[c][0], "correr", c)

    def test_una_herramienta_ausente_del_json_cuenta_como_vacia(self):
        # AC-074.4. Bug: una clave que falta tomada como «sin versión que comparar» y a correr igual.
        r = self.rama_con(CPP)
        ruta = os.path.join(r.raiz, "v.json")
        v = dict(r.pins)
        del v["xcode"]
        with open(ruta, "w") as f:
            json.dump(v, f)
        rc, out, err = r.cli("plan", "--base", "master", "--versiones", ruta)
        self.assertEqual(rc, 0, err)
        filas = {l.split("\t")[0]: l.split("\t") for l in out.splitlines()}
        for c in LOCALES:
            self.assertEqual(filas[c][1], "no-corrido", c)
            self.assertIn("falta Xcode", filas[c][2])

    def test_pin_propio_distinto_corre_sin_atestar_y_el_ajeno_no_influye(self):
        # AC-074.4. Bug: atestar con otro toolchain, o frenar a build por el SDK de iOS.
        r = self.rama_con(CPP)
        p = r.plan(ios_sdk="99.0")
        self.assertEqual(p["ios"][0], "correr-sin-atestar")
        self.assertIn("ios_sdk", p["ios"][1])
        for c in ("build", "cpp-tests-macos", "windows-cross"):
            self.assertEqual(p[c][0], "correr", c)
        p = r.plan(mingw_w64_gcc="99.0")
        self.assertEqual(p["windows-cross"][0], "correr-sin-atestar")
        for c in ("build", "ios", "cpp-tests-macos"):
            self.assertEqual(p[c][0], "correr", c)

    def test_todas_ignora_el_filtro_y_las_vigentes(self):
        # AC-074.4. Bug: la corrida completa que se saltea una celda por vigente o por no afectada.
        r = self.rama_con(HARNESS)
        r.doc({"schema": 2, "celdas": {"build": r.entrada("build")}})
        p = r.plan(todas=True)
        self.assertEqual({a[0] for a in p.values()}, {"correr"})
        p = r.plan(todas=True, mingw_w64_gcc="")
        self.assertEqual(p["windows-cross"][0], "no-corrido")

    def test_base_inexistente_es_todas(self):
        # AC-074.4. Bug: una base mal escrita que deja «ninguna afectada» y atesta sin correr.
        r = self.rama_con(HARNESS)
        p = r.plan(base="no-existe")
        self.assertEqual({a[0] for a in p.values()}, {"correr"})
        self.assertIn("indeterminado", p["windows-cross"][1])

    def test_filtro_con_excepcion_es_todas(self):
        # AC-074.4. Bug: una excepción del filtro leída como «nada afectado».
        r = self.rama_con(HARNESS)
        texto = r.leer("scripts/affected-gates.py").replace(
            "def calcular_arbol(base, cwd=\".\"):\n", "def calcular_arbol(base, cwd=\".\"):\n    raise KeyError('x')\n", 1)
        r.escribir("scripts/affected-gates.py", texto)
        r.commit()
        p = r.plan()
        self.assertEqual({a[0] for a in p.values()}, {"correr"})

    def test_una_entrada_que_no_es_vigente_se_corre_y_dice_por_que(self):
        # AC-074.4. Bug: dar por vigente una entrada de otro digest.
        r = self.rama_con(HARNESS)
        r.doc({"schema": 2, "celdas": {"build": r.entrada("build", digest="0" * 64)}})
        p = r.plan()
        self.assertEqual(p["build"][0], "correr")
        self.assertIn("digest de otro árbol", p["build"][1])

    def test_el_filtro_en_modo_arbol_ve_lo_no_commiteado(self):
        # AC-074.4. Bug: mirar sólo los commits: un cambio sin commitear no afectaría nada.
        r = Repo(self)
        r.toca(CPP_TEST, commit=False)
        p = r.plan()
        self.assertEqual(p["ios"][0], "no-afectada")
        self.assertEqual(p["windows-cross"][0], "correr")

    def test_versiones_ilegibles_son_entrada_invalida(self):
        # AC-074.4. Bug: un archivo de versiones roto tomado como «todas las herramientas presentes».
        r = Repo(self)
        r.escribir("../v.json", "{roto")
        rc, out, err = r.cli("plan", "--base", "master", "--versiones", os.path.join(r.raiz, "v.json"))
        self.assertEqual(rc, 2)
        self.assertEqual(out, "")


class TestRegistrar(unittest.TestCase):
    def test_verde_con_pins_al_dia_es_una_entrada_nueva_y_sellada(self):
        # AC-074.4. Bug: no atestar lo verde, o atestar sin sello.
        r = Repo(self)
        rc, doc, err = r.registrar(r.corrida({"ios": {"resultado": "verde", "segundos": 117}}))
        self.assertEqual(rc, 0, err)
        e = doc["celdas"]["ios"]
        d = r.digests()["ios"]
        self.assertEqual((e["estado"], e["digest"], e["segundos"]), ("pass", d, 117))
        self.assertEqual(e["creada_utc"], "2026-12-09T12:00:00Z")
        self.assertEqual(e["head"], r.git("rev-parse", "HEAD").strip())
        self.assertEqual(e["sello"], sellar("ios", e))
        r.doc(doc)
        self.assertEqual(r.cli("verificar", "ios")[0], 0)

    def test_la_entrada_lleva_solo_los_pins_de_su_celda(self):
        # AC-074.4. Bug: copiar todas las versiones observadas: la entrada de build llevaría MinGW.
        r = Repo(self)
        _, doc, _ = r.registrar(r.corrida({c: "verde" for c in LOCALES}))
        for c in LOCALES:
            self.assertEqual(set(doc["celdas"][c]["versiones"]), MAPA[c], c)

    def test_un_pin_ajeno_distinto_no_impide_atestar(self):
        # AC-074.4. Bug: exigir los ocho pins al día para cualquier celda.
        r = Repo(self)
        v = dict(r.pins, mingw_w64_gcc="")
        _, doc, _ = r.registrar(r.corrida({"build": {"resultado": "verde", "versiones": v}}))
        self.assertIn("build", doc["celdas"])

    def test_un_pin_propio_distinto_no_atesta_y_conserva_la_entrada_vigente(self):
        # AC-074.4. Bug: atestar con otro toolchain; o borrar una prueba buena por una corrida sin atestar.
        r = Repo(self)
        previa = r.entrada("ios")
        r.doc({"schema": 2, "celdas": {"ios": previa}})
        v = dict(r.pins, ios_sdk="99.0")
        _, doc, err = r.registrar(r.corrida({"ios": {"resultado": "verde", "versiones": v, "segundos": 1},
                                             "build": {"resultado": "verde", "versiones": v, "segundos": 1}}))
        self.assertEqual(doc["celdas"]["ios"], previa)
        self.assertIn("build", doc["celdas"])
        self.assertIn("ios_sdk", err)

    def test_roja_borra_su_entrada_y_no_toca_las_otras(self):
        # AC-074.4. Bug: una celda roja que conserva su `pass` del mismo digest (no negociable 2).
        r = Repo(self)
        r.doc(r.doc_valido())
        rc, doc, err = r.registrar(r.corrida({"build": "rojo"}))
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"ios", MACOS, "windows-cross"})
        self.assertIn("build", err)

    def test_roja_sin_entrada_previa_no_es_error(self):
        # AC-074.4. Bug: un KeyError al borrar lo que no estaba.
        r = Repo(self)
        rc, doc, err = r.registrar(r.corrida({"ios": "rojo"}))
        self.assertEqual((rc, doc["celdas"]), (0, {}))

    def test_no_corrida_no_se_toca_y_lo_vencido_se_descarta(self):
        # AC-074.4. Bug: borrar lo que no se corrió, o conservar una entrada de otro digest.
        r = Repo(self)
        d = r.doc_valido()
        d["celdas"]["ios"] = r.entrada("ios", digest="0" * 64)
        r.doc(d)
        rc, doc, err = r.registrar(r.corrida({"build": "no-corrida", "ios": "no-corrida"}))
        self.assertEqual(doc["celdas"]["build"], d["celdas"]["build"])
        self.assertEqual(doc["celdas"]["windows-cross"], d["celdas"]["windows-cross"])
        self.assertNotIn("ios", doc["celdas"])
        self.assertIn("descartada", err)

    def test_una_celda_ajena_vigente_se_conserva(self):
        # AC-074.4. Bug: reescribir `celdas` sólo con lo de esta corrida.
        r = Repo(self)
        previa = r.entrada("windows-cross")
        r.doc({"schema": 2, "celdas": {"windows-cross": previa}})
        _, doc, _ = r.registrar(r.corrida({"build": "verde"}))
        self.assertEqual(doc["celdas"]["windows-cross"], previa)

    def test_el_documento_lleva_solo_schema_y_celdas_AC_074_5(self):
        # AC-074.5 (D98). Bug: seguir escribiendo `digest`, `gates`, `versions`, `_comment` o un schema 1: el CI nuevo ya no
        # los lee y un campo de «todo verde» que nadie verifica vuelve a ser una segunda prueba.
        for parcial in (False, True):
            with self.subTest(parcial=parcial):
                r = Repo(self)
                viejo = {"schema": 2, "_comment": "x", "digest": "d" * 64, "gates": {"ios": {"status": "pass"}},
                         "versions": {"xcode": "viejo"}, "total_seconds": 5, "created_utc": "2026-01-01T00:00:00Z",
                         "head": "e" * 40, "celdas": {}}
                r.doc(viejo)
                celdas = {"ios": "verde", "build": "verde"} if parcial else {c: "verde" for c in LOCALES}
                rc, doc, err = r.registrar(r.corrida(celdas))
                self.assertEqual(rc, 0, err)
                self.assertEqual(list(doc), ["schema", "celdas"])
                self.assertEqual(doc["schema"], 2)
                self.assertEqual(set(doc["celdas"]), set(celdas))

    def test_lo_que_registra_lo_acepta_verificar_AC_074_5(self):
        # AC-074.5. Bug: un documento nuevo que el verificador del CI (`verificar`, sin más campos) rechaza.
        r = Repo(self)
        _, doc, _ = r.registrar(r.corrida({c: "verde" for c in LOCALES}))
        r.doc(doc)
        for celda in LOCALES:
            rc, out, err = r.cli("verificar", celda)
            self.assertEqual(rc, 0, (celda, out, err))

    def test_un_pin_distinto_deja_la_celda_sin_atestar_AC_074_4(self):
        # AC-074.4. Bug: atestar con un toolchain que no es el pin.
        r = Repo(self)
        v = dict(r.pins, mingw_w64_gcc="1.0")
        c = r.corrida({c: "verde" for c in LOCALES})
        c["celdas"]["windows-cross"]["versiones"] = v
        _, doc, _ = r.registrar(c)
        self.assertNotIn("windows-cross", doc["celdas"])
        self.assertEqual(set(doc["celdas"]), set(LOCALES) - {"windows-cross"})

    def test_una_excepcion_inesperada_sale_con_rc_3_y_sin_documento(self):
        # AC-074.4. Bug: un fallo que nadie previó (acá, un `arranque` que no es un objeto) confundido con «deriva»
        # (rc 1) o con éxito: gate.sh no tiene que poder leerlo como una corrida normal.
        r = Repo(self)
        c = r.corrida({c: "verde" for c in LOCALES})
        c["arranque"] = [1]
        rc, out, err = r.cli("registrar", "--corrida", self._guardar(r, c))
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("AttributeError", err)

    def test_digest_de_arranque_distinto_es_error_y_no_escribe(self):
        # AC-074.4. Bug: atestar con el digest de ahora lo que se corrió sobre el de antes (D42: deriva).
        r = Repo(self)
        c = r.corrida({"build": "verde"})
        r.toca(HARNESS)
        rc, out, err = r.cli("registrar", "--corrida", self._guardar(r, c))
        self.assertEqual(rc, 1)
        self.assertEqual(out, "")
        self.assertIn("deriva", err)

    def test_con_deriva_tampoco_se_borra_una_roja(self):
        # AC-074.4. Bug: borrar con un digest que ya no es el que dio rojo (D42).
        r = Repo(self)
        r.doc(r.doc_valido())
        c = r.corrida({"build": "rojo"})
        r.toca(HARNESS)
        rc, out, _ = r.cli("registrar", "--corrida", self._guardar(r, c))
        self.assertEqual((rc, out), (1, ""))

    def _guardar(self, r, corrida):
        ruta = os.path.join(r.raiz, "c-%d.json" % len(os.listdir(r.raiz)))
        with open(ruta, "w") as f:
            json.dump(corrida, f)
        return ruta

    def test_el_extra_de_cpp_tests_macos_y_el_sf3_nunca_es_una_ruta(self):
        # AC-074.4. Bug: guardar la ruta absoluta del .sf3 (el repo es público) o perder los salteados.
        r = Repo(self)
        sf3 = {"sha256": "c" * 64, "origen": "WMA_GENERALUSER_SF3"}
        extra = {"tests": 2481, "salteados_por_recurso": 0, "salteados_otros": 4, "sf3": sf3}
        _, doc, _ = r.registrar(r.corrida({MACOS: {"resultado": "verde", "extra": extra}}))
        e = doc["celdas"][MACOS]
        self.assertEqual({k: e[k] for k in extra}, extra)
        mal = r.corrida({MACOS: {"resultado": "verde", "extra": dict(extra, sf3={"sha256": "c" * 64, "origen": "/home/x/NoisyPad"})}})
        rc, out, err = r.cli("registrar", "--corrida", self._guardar(r, mal))
        self.assertEqual((rc, out), (2, ""))

    def test_las_otras_celdas_no_llevan_extra(self):
        # AC-074.4. Bug: el extra de una celda en otra (tests de macOS en la entrada de build).
        r = Repo(self)
        c = r.corrida({"build": {"resultado": "verde", "extra": {"tests": 1}}})
        rc, out, _ = r.cli("registrar", "--corrida", self._guardar(r, c))
        self.assertEqual((rc, out), (2, ""))

    def test_una_atestacion_ilegible_no_se_pisa_en_silencio(self):
        # AC-074.4. Bug: reemplazar un archivo roto por uno nuevo y perder los campos viejos sin avisar.
        r = Repo(self)
        r.escribir(ATESTACION, "<<<<<<< HEAD\n")
        rc, out, err = r.cli("registrar", "--corrida", self._guardar(r, r.corrida({"build": "verde"})))
        self.assertEqual((rc, out), (3, ""))

    def test_sin_atestacion_previa_arranca_de_cero(self):
        # AC-074.4. Bug: exigir un archivo previo para registrar la primera corrida.
        r = Repo(self)
        self.assertFalse(os.path.exists(os.path.join(r.d, ATESTACION)))
        rc, doc, _ = r.registrar(r.corrida({"build": "verde"}))
        self.assertEqual((rc, doc["schema"], list(doc["celdas"])), (0, 2, ["build"]))
        self.assertEqual(list(doc), ["schema", "celdas"])

    def test_una_roja_borra_su_entrada_y_deja_las_otras_AC_074_4(self):
        # AC-074.4 (D42, D44). Bug: la celda roja deja su `pass` anterior, o se lleva las de las demás.
        for roja in LOCALES:
            with self.subTest(roja=roja):
                r = Repo(self)
                _, doc, _ = r.registrar(r.corrida({c: "verde" for c in LOCALES}))
                r.doc(doc)
                rc, nuevo, err = r.registrar(r.corrida({roja: "rojo"}))
                self.assertEqual(rc, 0, err)
                esperado = json.loads(json.dumps(doc))
                del esperado["celdas"][roja]
                self.assertEqual(nuevo, esperado)
                self.assertIn("borrada: %s" % roja, err)

    def test_un_archivo_en_schema_1_no_aporta_entradas_y_se_reescribe_en_2_AC_074_5(self):
        # AC-074.5 (D98). Bug: leer un schema 1 como vigente al registrar: sus entradas (selladas y con el digest de
        # este árbol) viajarían al documento nuevo como si alguien las hubiera corrido bajo el esquema nuevo.
        r = Repo(self)
        viejo = r.doc_valido(celdas=["ios", "build"])
        viejo["schema"] = 1
        r.doc(viejo)
        rc, doc, err = r.registrar(r.corrida({"windows-cross": "verde"}))
        self.assertEqual(rc, 0, err)
        self.assertEqual((doc["schema"], list(doc["celdas"])), (2, ["windows-cross"]))
        self.assertIn("descartadas: el archivo es schema 1", err)

    def test_una_clave_ajena_hostil_se_avisa_en_una_linea_y_sin_escapes_AC_074_4(self):
        # AC-074.4 (D55). Bug: la clave de una «celda» de otra rama se imprime tal cual.
        r = Repo(self)
        malo = "\x1b[2J\x1b[31mFALSO\nconservada: ios\x9b"
        d = r.doc_valido(celdas=["ios"])
        d["celdas"][malo] = r.entrada("ios")
        r.doc(d)
        rc, doc, err = r.registrar(r.corrida({"build": "verde"}))
        self.assertEqual(rc, 0, err)
        self.assertNotRegex(err, r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
        self.assertIn("FALSO", err)
        self.assertEqual(1, sum(1 for l in err.splitlines() if "FALSO" in l), err)

    def test_un_ahora_mal_formado_es_entrada_invalida_AC_074_4(self):
        # AC-074.4 (D55). Bug: atestar con una fecha que ninguna vigencia va a aceptar después.
        r = Repo(self)
        c = r.corrida({"build": "verde"})
        c["ahora"] = "ayer"
        rc, out, _ = r.cli("registrar", "--corrida", self._guardar(r, c))
        self.assertEqual((rc, out), (2, ""))

    def test_no_escribe_el_archivo(self):
        # AC-074.4. Bug: una segunda mano sobre local-gate.json (D41): el documento va por stdout.
        r = Repo(self)
        r.registrar(r.corrida({c: "verde" for c in LOCALES}))
        self.assertFalse(os.path.exists(os.path.join(r.d, ATESTACION)))
        self.assertEqual(r.git("status", "--porcelain").strip(), "")


class TestEstado(unittest.TestCase):
    def test_un_archivo_en_schema_1_no_deja_ninguna_celda_atestada_AC_074_5(self):
        # AC-074.5 (D98). Bug: `estado` lee un schema 1 como vigente y dice «atestada» de lo que el CI ya no lee.
        r = Repo(self)
        d = r.doc_valido()
        d["schema"] = 1
        r.rama("f")
        r.doc(d)
        r.toca(CPP)
        filas, _ = r.estado()
        for c in LOCALES:
            self.assertNotEqual(filas[c][0], "atestada", c)
            self.assertIn("schema", filas[c][1], c)

    def test_una_linea_por_celda_en_el_orden_del_filtro(self):
        # AC-074.8. Bug: faltan celdas (las que el CI corre) o se pierde su estado.
        r = Repo(self)
        r.rama("f")
        r.toca(HARNESS)
        filas, _ = r.estado()
        self.assertEqual(list(filas), OCHO)

    def test_lo_que_el_ci_corre_no_se_sabe_nunca_se_da_por_probado(self):
        # AC-074.8. Bug: marcar `lints` como pasada porque la atestación local la cubre.
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        filas, _ = r.estado()
        for c in ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan"):
            self.assertEqual(filas[c], ("corrida", "no se sabe (la corre el CI)"), c)

    def test_pendiente_y_falta_sin_prueba(self):
        # AC-074.8. Bug: build es pendible (D3): sin prueba tiene que ser `falta`, y el resto `pendiente`.
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        filas, _ = r.estado()
        self.assertEqual(filas["build"][0], "falta")
        for c in ("ios", MACOS, "windows-cross"):
            self.assertEqual(filas[c][0], "pendiente", c)
            self.assertIn("sin entrada", filas[c][1])

    def test_no_afectada(self):
        # AC-074.8. Bug: pedir prueba de una celda que el filtro no afecta (una rama de prosa pediría todo).
        r = Repo(self)
        r.rama("f")
        r.toca(PROSA)
        filas, _ = r.estado()
        for c in LOCALES:
            self.assertEqual(filas[c][0], "no-afectada", c)
        self.assertEqual(filas["lints"][0], "corrida")

    def test_atestada_solo_con_una_entrada_vigente(self):
        # AC-074.8. Bug: `atestada` por la mera existencia de una entrada (de otro digest o sin sello).
        r = Repo(self)
        r.rama("f")
        r.toca(HARNESS)
        d = r.doc_valido(celdas=["build"])
        d["celdas"]["ios"] = r.entrada("ios", digest="0" * 64)
        r.doc(d)
        filas, _ = r.estado()
        self.assertEqual(filas["build"][0], "atestada")
        self.assertEqual(filas["ios"][0], "pendiente")
        self.assertIn("digest de otro árbol", filas["ios"][1])

    def test_nunca_imprime_pass_por_algo_no_probado(self):
        # AC-074.8. Bug: el estado crudo de la entrada (`pass`) filtrado a la salida.
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        r.doc({"schema": 2, "celdas": {"ios": r.entrada("ios", digest="1" * 64)}})
        rc, out, _ = r.cli("estado", "--base", "master")
        self.assertEqual(rc, 0)
        self.assertNotRegex(out, r"\bpass\b")

    def test_cpp_tests_macos_atestada_muestra_lo_salteado_y_el_sf3(self):
        # AC-074.8. Bug: ocultar que el mismo digest probó menos sin el .sf3 (D40).
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        e = r.entrada(MACOS, salteados_por_recurso=16, sf3=None)
        r.doc({"schema": 2, "celdas": {MACOS: e}})
        filas, _ = r.estado()
        self.assertEqual(filas[MACOS][0], "atestada")
        self.assertIn("salteados por recurso 16", filas[MACOS][1])
        self.assertIn("sf3 ausente", filas[MACOS][1])
        r.doc({"schema": 2, "celdas": {MACOS: r.entrada(MACOS)}})
        filas, _ = r.estado()
        self.assertIn("sf3 presente (origen ../NoisyPad", filas[MACOS][1])

    def test_release_sin_prueba_es_falta_y_nunca_pendiente(self):
        # AC-074.8. Bug: un release con ios `pendiente`: el release exige cada celda (D3).
        r = Repo(self)
        r.rama("f")
        r.escribir("gradle.properties", "version=1.1.0\n")
        r.commit()
        filas, _ = r.estado()
        for c in LOCALES:
            self.assertEqual(filas[c][0], "falta", c)
        r.doc(r.doc_valido(celdas=["build", "ios"]))
        filas, _ = r.estado()
        self.assertEqual((filas["build"][0], filas["ios"][0]), ("atestada", "atestada"))
        self.assertEqual(filas[MACOS][0], "falta")

    def test_release_con_cpp_tests_macos_sin_sf3_no_cuenta_y_con_salteados_si(self):
        # AC-074.8. Bug: un release atestado con una suite corrida sin el .sf3 (D77: ya no se exigen 0 salteados).
        r = Repo(self)
        r.rama("f")
        r.escribir("gradle.properties", "version=1.1.0\n")
        r.commit()
        r.doc({"schema": 2, "celdas": {MACOS: r.entrada(MACOS, sf3=None)}})
        filas, _ = r.estado()
        self.assertEqual(filas[MACOS][0], "falta")
        self.assertIn("release", filas[MACOS][1])
        # AC-074.10. D77: los salteados por recurso se nombran y ya no bloquean; lo que bloquea es el .sf3 ausente.
        r.doc({"schema": 2, "celdas": {MACOS: r.entrada(MACOS, salteados_por_recurso=28)}})
        filas, _ = r.estado()
        self.assertEqual(filas[MACOS][0], "atestada")
        self.assertIn("salteados por recurso 28", filas[MACOS][1])

    def test_release_las_de_linux_no_se_saben_y_nunca_figuran_probadas(self):
        # AC-074.10. Bug (D77): en un release, `--estado` local dando por corridas las celdas que sólo el run del CI conoce.
        r = Repo(self)
        r.rama("f")
        r.escribir("gradle.properties", "version=1.1.0\n")
        r.commit()
        r.doc(r.doc_valido())
        filas, _ = r.estado()
        for c in ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan"):
            self.assertEqual(filas[c][0], "no-se-sabe", c)
            self.assertIn("lo dice el run del CI", filas[c][1])
        for c in LOCALES:
            self.assertEqual(filas[c][0], "atestada", c)

    def test_arbol_sucio_lo_avisa(self):
        # AC-074.8. Bug: informar sobre el índice sin decir que el disco es otro.
        r = Repo(self)
        r.toca(HARNESS, commit=False)
        _, err = r.estado()
        self.assertIn("sucio", err)
        r.git("checkout", "--", HARNESS)
        _, err = r.estado()
        self.assertNotIn("sucio", err)

    def test_base_inexistente_cuenta_todas_y_avisa(self):
        # AC-074.8. Bug: una base que no existe da «nada afectado» y todo figura como probado.
        r = Repo(self)
        filas, err = r.estado(base="no-existe")
        for c in OCHO:
            self.assertNotEqual(filas[c][0], "no-afectada", c)
        self.assertIn("indeterminado", err)

    def test_una_atestacion_ilegible_deja_todo_sin_prueba_con_rc_0(self):
        # AC-074.8. Bug: que el estado muera con la atestación rota justo cuando más hace falta.
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        r.escribir(ATESTACION, "{roto")
        filas, _ = r.estado()
        self.assertEqual(filas["build"][0], "falta")
        self.assertEqual(filas["ios"][0], "pendiente")


def lado(r, rama, base, archivos, hacer_doc):
    """Una rama a partir de `base` con sus cambios de código y su atestación (calculada sobre SU árbol)."""
    r.git("checkout", "-q", "-b", rama, base)
    for ruta, texto in archivos.items():
        r.escribir(ruta, r.leer(ruta) + texto if os.path.exists(os.path.join(r.d, ruta)) else texto)
    r.commit("código de " + rama)
    doc = hacer_doc(r)
    if doc is None:
        if os.path.exists(os.path.join(r.d, ATESTACION)):
            os.remove(os.path.join(r.d, ATESTACION))
    else:
        r.doc(doc)
    r.commit("atestación de " + rama)


def merge(r, a, b, commitear=False):
    r.git("checkout", "-q", a)
    return r.git("merge", "--no-ff", "--no-commit", b, check=False)


class TestResolver(unittest.TestCase):
    def preparar(self, base_doc, doc_a, doc_b, cambios_a=None, cambios_b=None):
        r = Repo(self)
        r.doc(base_doc(r) if base_doc else {"schema": 2, "head": "base", "celdas": {}})
        r.commit("atestación base")
        base = "master"
        lado(r, "a", base, cambios_a or {SOLO_IOS: "// a\n"}, doc_a)
        lado(r, "b", base, cambios_b or {SOLO_BUILD: "// b\n"}, doc_b)
        merge(r, "a", "b")
        return r

    def resolver(self, r):
        rc, out, err = r.cli("resolver")
        return rc, (json.loads(out) if out else None), err

    def test_merge_real_con_conflicto_y_cada_lado_con_celdas_distintas(self):
        # AC-074.5. Bug: quedarse con un lado entero (se pierde la prueba del otro) o con ninguno.
        def hacer(celda, head):
            return lambda r: {"schema": 2, "head": head,
                              "celdas": {celda: r.entrada(celda)}}
        r = self.preparar(None, hacer("ios", "lado-a"), hacer("build", "lado-b"))
        self.assertIn("local-gate.json", r.git("diff", "--name-only", "--diff-filter=U"))
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"ios", "build"})
        r.doc(doc)
        self.assertEqual(r.cli("verificar", "ios")[0], 0)
        self.assertEqual(r.cli("verificar", "build")[0], 0)
        self.assertIn("conservada: ios", err)
        self.assertIn("conservada: build", err)
        self.assertNotIn(r.raiz, err)

    def test_un_pass_copiado_de_otra_rama_se_descarta(self):
        # AC-074.5. Bug: aceptar un `pass` válido para OTRO árbol (el de la rama de la que se copió).
        base_digests = {}

        def doc_b(r):
            copiada = r.entrada("ios", digest=base_digests["ios"])
            return {"schema": 2, "head": "b", "celdas": {"ios": copiada}}
        r = Repo(self)
        base_digests.update(r.digests())
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        lado(r, "a", "master", {SOLO_IOS: "// a\n"}, lambda r: {"schema": 2, "head": "a", "celdas": {}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, doc_b)
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("ios", doc["celdas"])
        self.assertIn("descartada: ios", err)
        self.assertIn("digest de otro árbol", err)

    def test_una_entrada_con_el_digest_del_arbol_pero_sin_sello_valido_se_descarta(self):
        # AC-074.5. Bug: aceptar por el digest solamente (un `pass` forjado con el digest correcto).
        def doc_b(r):
            e = r.entrada("build")
            e["sello"] = "0" * 64
            return {"schema": 2, "head": "b", "celdas": {"build": e}}
        r = self.preparar(None, lambda r: {"schema": 2, "head": "a", "celdas": {}}, doc_b)
        rc, doc, err = self.resolver(r)
        self.assertEqual(doc["celdas"], {})
        self.assertIn("sello", err)

    def test_un_pin_vencido_se_descarta(self):
        # AC-074.5. Bug: conservar entradas de otro toolchain porque el digest coincide.
        def doc_a(r):
            e = r.entrada("ios")
            e["versiones"]["xcode"] = "25.0"
            e["sello"] = sellar("ios", e)
            return {"schema": 2, "head": "a", "celdas": {"ios": e}}
        r = self.preparar(None, doc_a, lambda r: {"schema": 2, "head": "b", "celdas": {}})
        rc, doc, err = self.resolver(r)
        self.assertNotIn("ios", doc["celdas"])
        self.assertIn("pin propio distinto", err)

    def test_una_celda_que_prueba_un_lado_pero_no_el_arbol_resultante_se_descarta(self):
        # AC-074.5. Bug: el digest de cada lado en vez del del árbol resultante: A cambió un archivo de
        # ios y B otro; la prueba de ios de B (hecha sin el cambio de A) no prueba lo que se mergea.
        def doc_b(r):
            return {"schema": 2, "head": "b", "celdas": {"ios": r.entrada("ios")}}
        r = self.preparar(None, lambda r: {"schema": 2, "head": "a", "celdas": {}}, doc_b,
                          {SOLO_IOS: "// a\n"}, {HARNESS: "// b\n"})
        rc, doc, err = self.resolver(r)
        self.assertNotIn("ios", doc["celdas"])

    def test_una_entrada_con_creada_utc_o_head_mal_formados_se_descarta_AC_074_5(self):
        # AC-074.5 (D55). Bug: el resolutor se queda con una entrada de otra rama con un `head` o una fecha que no
        # son lo que dicen: de ahí salen a la terminal y al orden entre dos lados.
        for campo, valor in (("creada_utc", "ayer"), ("head", "no-soy-un-sha")):
            with self.subTest(campo=campo):
                def doc_b(r):
                    return {"schema": 2, "head": "b", "celdas": {"build": r.entrada("build", **{campo: valor})}}
                r = self.preparar(None, lambda r: {"schema": 2, "head": "a", "celdas": {}}, doc_b)
                rc, doc, err = self.resolver(r)
                self.assertEqual(rc, 0, err)
                self.assertNotIn("build", doc["celdas"])
                self.assertIn("descartada: build", err)
                self.assertIn(campo, err)

    def test_lo_ajeno_que_se_imprime_va_en_una_linea_y_sin_escapes_AC_074_5(self):
        # AC-074.5 (D55). Bug: una ruta, una clave o un campo de otra rama con saltos de línea o un escape ANSI
        # falsifica líneas del informe («conservada: ios») o mueve el cursor de la terminal.
        malo = "\x1b[2J\x1b[31mFALSO\nconservada: ios\x9b"

        def sin_escapes(texto):
            self.assertNotRegex(texto, r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")

        # el resolutor: un conflicto en un archivo de nombre hostil, y una entrada de HEAD con un digest hostil
        r = Repo(self)
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        hacer = lambda h: (lambda r: {"schema": 2, "head": h, "celdas": {}})
        nombre = "harness/" + malo + ".kt"
        lado(r, "a", "master", {nombre: "uno\n"}, hacer("a"))
        lado(r, "b", "master", {nombre: "otro\n"}, hacer("b"))
        merge(r, "a", "b")
        rc, out, err = r.cli("resolver")
        self.assertEqual((rc, out), (1, ""))
        sin_escapes(err)
        self.assertEqual(1, len(err.strip().splitlines()), err)
        self.assertIn("FALSO", err)

        def doc_a(r):
            return {"schema": 2, "head": "a", "celdas": {"ios": r.entrada("ios", digest=malo + "x" * 20)}}
        r = self.preparar(None, doc_a, lambda r: {"schema": 2, "head": "b", "celdas": {}})
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        sin_escapes(err)
        self.assertIn("descartada: ios de HEAD", err)
        self.assertTrue(all(l.startswith(("descartada:", "conservada:", "sin prueba:", "campos viejos:", "lado vacío:", "aviso:"))
                            for l in err.splitlines()), err)

    def test_si_head_trae_celdas_y_le_falta_una_que_prueba_el_otro_lado_lo_avisa_AC_074_5(self):
        # AC-074.5 (D54). Bug: la prueba del otro lado se conserva sin decir que HEAD no la traía: quien mira el
        # diff del merge no sabe de dónde salió la celda.
        r = self.preparar(None, lambda r: {"schema": 2, "head": "a", "celdas": {"ios": r.entrada("ios")}},
                          lambda r: {"schema": 2, "head": "b", "celdas": {"build": r.entrada("build")}})
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"ios", "build"}, "la prueba del otro lado se conserva igual")
        avisos = [l for l in err.splitlines() if l.startswith("aviso:")]
        self.assertEqual(1, len(avisos), err)
        self.assertIn("build", avisos[0])
        self.assertIn("HEAD", avisos[0])
        self.assertNotIn("ios", avisos[0], "avisó de una celda que HEAD sí trae")

    def test_si_head_no_trae_el_bloque_celdas_no_hay_aviso_AC_074_5(self):
        # AC-074.5 (D54). Bug: avisar siempre: una rama que nunca tuvo `celdas` (la atestación vieja) llenaría de
        # ruido cada merge.
        r = self.preparar(None, lambda r: {"schema": 2, "head": "a"},
                          lambda r: {"schema": 2, "head": "b", "celdas": {"build": r.entrada("build")}})
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"build"})
        self.assertNotIn("aviso:", err)

    def test_sin_merge_en_curso_se_niega(self):
        # AC-074.5. Bug: resolver fuera de un merge elegiría entre HEAD y nada, y devolvería un documento.
        r = Repo(self)
        rc, out, err = r.cli("resolver")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("MERGE_HEAD", err)

    def test_otro_conflicto_pendiente_se_niega(self):
        # AC-074.5. Bug: resolver con otros archivos en conflicto: se apura un merge a medio hacer.
        r = Repo(self)
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        hacer = lambda h: (lambda r: {"schema": 2, "head": h, "celdas": {}})
        lado(r, "a", "master", {HARNESS: "// uno\n"}, hacer("a"))
        lado(r, "b", "master", {HARNESS: "// otro\n"}, hacer("b"))
        merge(r, "a", "b")
        self.assertIn(HARNESS, r.git("diff", "--name-only", "--diff-filter=U"))
        rc, out, err = r.cli("resolver")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn(HARNESS, err)

    def test_un_lado_sin_el_archivo_cuenta_como_vacio_y_lo_dice(self):
        # AC-074.5. Bug: romper (o inventar entradas) cuando un lado nunca tuvo la atestación.
        r = Repo(self)
        lado(r, "a", "master", {SOLO_IOS: "// a\n"}, lambda r: {"schema": 2, "head": "a",
                                                               "celdas": {"ios": r.entrada("ios")}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, lambda r: None)
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"ios"})
        self.assertIn("lado vacío", err)

    def test_un_lado_ilegible_cuenta_como_vacio_y_lo_dice(self):
        # AC-074.5. Bug: un JSON roto de un lado que tira abajo el resolutor entero.
        r = Repo(self)
        lado(r, "a", "master", {SOLO_IOS: "// a\n"}, lambda r: {"schema": 2, "head": "a",
                                                               "celdas": {"ios": r.entrada("ios")}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, lambda r: {"x": 1})
        r.escribir(ATESTACION, "{roto")
        r.commit()
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(doc["celdas"]), {"ios"})

    def test_auto_merge_que_mezcla_campos_no_se_acepta_y_el_resolutor_lo_arma_de_los_lados(self):
        # AC-074.5. Bug: sin sello, git mezcla el digest de un lado con los segundos del otro y esa
        # entrada híbrida pasa: «celda, digest, versiones, estado» tienen que cerrar juntos.
        r = Repo(self)
        base_e = r.entrada("build")
        r.doc({"schema": 2, "celdas": {"build": base_e}})
        r.commit("atestación base")
        d0 = r.digests()["build"]

        def doc_a(r):
            return {"schema": 2, "celdas": {"build": r.entrada("build")}}

        def doc_b(r):
            e = dict(base_e, segundos=999)  # sello viejo: nadie lo recalculó
            return {"schema": 2, "celdas": {"build": e}}
        lado(r, "a", "master", {SOLO_BUILD: "// a\n"}, doc_a)
        lado(r, "b", "master", {SOLO_IOS: "// b\n"}, doc_b)
        out = merge(r, "a", "b")
        self.assertEqual(r.git("diff", "--name-only", "--diff-filter=U"), "", out)
        mezclado = r.leer_doc()["celdas"]["build"]
        self.assertEqual((mezclado["segundos"], mezclado["digest"] == d0), (999, False))
        rc, msg = r.cli("verificar", "build")[0], r.cli("verificar", "build")[1]
        self.assertEqual(rc, 1)
        self.assertIn("sello", msg)
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(doc["celdas"]["build"]["segundos"], 10)
        self.assertEqual(doc["celdas"]["build"]["sello"], sellar("build", doc["celdas"]["build"]))

    def _dos_validas(self, e_a, e_b):
        # Los dos lados prueban cpp-tests-macos para el mismo árbol (A toca un archivo de ios, B uno de build).
        r = Repo(self)
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        lado(r, "a", "master", {SOLO_IOS: "// a\n"},
             lambda r: {"schema": 2, "head": "a", "celdas": {MACOS: r.entrada(MACOS, **e_a)}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"},
             lambda r: {"schema": 2, "head": "b", "celdas": {MACOS: r.entrada(MACOS, **e_b)}})
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        return doc["celdas"][MACOS]

    def test_dos_validas_gana_la_que_tiene_el_sf3_y_despues_la_mas_nueva(self):
        # AC-074.5. Bug: ganar por orden (HEAD) en vez de por lo que probó (D45).
        sin_sf3 = {"sf3": None, "creada_utc": "2026-12-11T00:00:00Z", "segundos": 1}
        con_sf3 = {"creada_utc": "2026-12-09T00:00:00Z", "segundos": 2}
        self.assertEqual(self._dos_validas(sin_sf3, con_sf3)["segundos"], 2)
        self.assertEqual(self._dos_validas(con_sf3, sin_sf3)["segundos"], 2)
        vieja = {"creada_utc": "2026-12-09T00:00:00Z", "segundos": 3}
        nueva = {"creada_utc": "2026-12-10T00:00:00Z", "segundos": 4}
        self.assertEqual(self._dos_validas(vieja, nueva)["segundos"], 4)
        self.assertEqual(self._dos_validas(nueva, vieja)["segundos"], 4)

    def test_el_documento_resuelto_lleva_solo_schema_y_celdas_AC_074_5(self):
        # AC-074.5 (D98). Bug: copiar al documento resuelto los campos viejos de un lado (`digest`, `gates`, `versions`,
        # `_comment`) o un schema que no es el 2.
        def con_viejos(letra):
            return lambda r: {"schema": 2, "_comment": "x", "digest": letra * 64, "gates": {letra: {}},
                              "versions": {"xcode": letra}, "total_seconds": 1, "created_utc": "x", "head": letra,
                              "celdas": {}}
        r = self.preparar(None, con_viejos("a"), con_viejos("b"))
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertEqual(list(doc), ["schema", "celdas"])
        self.assertEqual(doc["schema"], 2)

    def test_un_lado_en_schema_1_no_aporta_ninguna_entrada_AC_074_5(self):
        # AC-074.5 (D98). Bug: tomar una entrada vigente (sellada, con el digest de este árbol) de un lado que está en el
        # esquema viejo: lo que el CI nuevo ya no lee volvería a probar algo.
        for lado_viejo in ("HEAD", "MERGE_HEAD"):
            with self.subTest(lado_viejo=lado_viejo):
                r = Repo(self)
                r.doc({"schema": 2, "head": "base", "celdas": {}})
                r.commit()

                def doc(letra, schema):
                    return lambda r: {"schema": schema, "head": letra, "celdas": {"ios": r.entrada("ios")}}
                lado(r, "a", "master", {PROSA: "// a\n"}, doc("a", 1 if lado_viejo == "HEAD" else 2))
                lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, doc("b", 1 if lado_viejo == "MERGE_HEAD" else 2))
                merge(r, "a", "b")
                rc, nuevo, err = self.resolver(r)
                self.assertEqual(rc, 0, err)
                self.assertIn("ios", nuevo["celdas"], "el lado en schema 2 sí aporta")
                self.assertEqual(
                    sum(1 for l in err.splitlines() if l.startswith("conservada: ios")), 1, err)
                self.assertIn("schema 1", err)
                self.assertIn("conservada: ios de %s" % ("MERGE_HEAD" if lado_viejo == "HEAD" else "HEAD"), err)

    def test_si_los_dos_lados_estan_en_schema_1_no_queda_ninguna_entrada_AC_074_5(self):
        # AC-074.5 (D98). Bug: «ningún lado en schema 2» tratado como error (rc != 0) o como «conservar lo que haya».
        r = Repo(self)
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        lado(r, "a", "master", {PROSA: "// a\n"}, lambda r: {"schema": 1, "head": "a", "celdas": {"ios": r.entrada("ios")}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, lambda r: {"schema": 1, "head": "b", "celdas": {"build": r.entrada("build")}})
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual((rc, doc), (0, {"schema": 2, "celdas": {}}), err)

    def test_el_aviso_de_head_sin_la_celda_no_sale_si_head_esta_en_schema_1_AC_074_5(self):
        # AC-074.5 (D98). Bug: avisar «HEAD trae el bloque celdas sin X» de un HEAD que, en schema 1, no trae ninguno.
        r = Repo(self)
        r.doc({"schema": 2, "head": "base", "celdas": {}})
        r.commit()
        lado(r, "a", "master", {PROSA: "// a\n"}, lambda r: {"schema": 1, "head": "a", "celdas": {"build": r.entrada("build")}})
        lado(r, "b", "master", {SOLO_BUILD: "// b\n"}, lambda r: {"schema": 2, "head": "b", "celdas": {"ios": r.entrada("ios")}})
        merge(r, "a", "b")
        rc, doc, err = self.resolver(r)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("aviso: HEAD trae el bloque celdas", err)

    def test_no_escribe_ni_commitea(self):
        # AC-074.5. Bug: una segunda mano sobre el archivo y el índice (D45: lo hace gate.sh).
        r = self.preparar(None, lambda r: {"schema": 2, "celdas": {}},
                          lambda r: {"schema": 2, "head": "b", "celdas": {}})
        antes = r.git("status", "--porcelain")
        head = r.git("rev-parse", "HEAD")
        self.resolver(r)
        self.assertEqual((r.git("status", "--porcelain"), r.git("rev-parse", "HEAD")), (antes, head))


class TestSalteados(unittest.TestCase):
    @staticmethod
    def bloque(i, n, nombre, salida, salteado):
        razon = ("Test Pass Reason:\nSkip regular expression found in output. Regex=[\\[  SKIPPED \\]]\n"
                 if salteado else "Test Passed.\n")
        return ("%d/%d Testing: %s\n%d/%d Test: %s\nCommand: \"/x/t\"\nDirectory: /x\n\"%s\" start time: Dec 09 20:33 -03\n"
                "Output:\n----------------------------------------------------------\n%s<end of output>\nTest time =   0.01 sec\n"
                "----------------------------------------------------------\n%s\"%s\" end time: Dec 09 20:33 -03\n"
                "----------------------------------------------------------\n\n") % (
            i, n, nombre, i, n, nombre, nombre, salida, razon, nombre)

    def log(self, casos):
        """casos: [(nombre, mensaje de skip o None)]"""
        n = len(casos)
        partes = ["Start testing: Dec 09 20:33 -03\n----------------------------------------------------------\n"]
        for i, (nombre, msg) in enumerate(casos, 1):
            if msg is None:
                salida = "[ RUN      ] %s\n[       OK ] %s (0 ms)\n" % (nombre, nombre)
            else:
                salida = "[ RUN      ] %s\nf.cpp:497: Skipped\n%s\n\n[  SKIPPED ] %s (0 ms)\n" % (nombre, msg, nombre)
            partes.append(self.bloque(i, n, nombre, salida, msg is not None))
        partes.append("End testing: Dec 09 20:33 -03\n")
        return "".join(partes)

    def correr(self, texto, resumen=None):
        r = Repo(self)
        ruta = os.path.join(r.raiz, "LastTest.log")
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(texto)
        args = ["salteados", ruta]
        if resumen is not None:
            rs = os.path.join(r.raiz, "ctest.txt")
            with open(rs, "w", encoding="utf-8") as f:
                f.write(resumen)
            args += ["--resumen", rs]
        rc, out, err = r.cli(*args)
        return rc, (json.loads(out) if out else None), err

    def test_cuenta_tests_y_separa_los_salteados_por_recurso_de_los_otros(self):
        # AC-074.4. Bug: contar todo salteo como «recurso ausente» (un -O0 sería una suite sin .sf3) o ninguno.
        casos = [("A.uno", None), ("A.dos", "sin GeneralUser_GS.sf3 — WMA_GENERALUSER_SF3 o el checkout hermano de NoisyPad"),
                 ("A.tres", "el costo se mide en un build optimizado (este build es -O0)"),
                 ("A.cuatro", "sin material del spec-test — corre scripts/fetch-spec-test.sh"), ("A.cinco", None)]
        rc, out, err = self.correr(self.log(casos))
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, {"tests": 5, "salteados_por_recurso": 2, "salteados_otros": 1})

    def test_los_mensajes_por_recurso_ausente_de_los_tests_de_c_mas_dinamicos(self):
        # AC-074.4. Bug: una regla que se queda corta con los mensajes armados en tiempo de corrida.
        por_recurso = [
            "sin GeneralUser_GS.sf3 (WMA_GENERALUSER_SF3 o el checkout hermano de NoisyPad)",
            "sin material del spec-test — corre scripts/fetch-spec-test.sh",
            "sin el material del spec-test (bash scripts/fetch-spec-test.sh)",
            "sin referencia — corre scripts/render-spec-reference.sh",
            "sin referencia con efectos — corre scripts/render-spec-reference.sh",
            # test_latch_instrument.cpp: missingCorpusMessage(st) con cada estado del corpus
            "sin corpus grabado (ausente o manifiesto vacio). Se baja con: bash scripts/fetch-corpus.sh — hasta entonces esto NO cuenta como cobertura",
            "sin corpus grabado (checksum no coincide). Se baja con: bash scripts/fetch-corpus.sh — hasta entonces esto NO cuenta como cobertura",
            "sin la toma real del g42 (take.json): S0 tareas 0.2/0.3. Esto NO cuenta como cobertura",
            "sin AC4_OUT_DIR: la herramienta no escribe",
        ]
        otros = [
            "el costo se mide en un build optimizado (este build es -O0)",
            "esta plataforma no deja observar denormales",
            "REGENERADO (no verificado): /x/y",
            "el corpus esta y el oraculo corto de f0 no (x): esto FALLA",       # test_latch_instrument: c.skip
            "ukelele_A4.wav: sin audio u oraculo",                              # empieza con el nombre del archivo
            "el arnes no pudo renderizar",                                      # test_sf_spec_conformance: why
            "referencia ilegible o a otro rate",
            "[windows-not-run] el SO no abre un reparse point",
            "medicion a pedido: WMA_MEASURE_OFFLINE_MEMORY=1 WMA_GENERALUSER_SF3=<ruta>",
        ]
        casos = [("R.%d" % i, m) for i, m in enumerate(por_recurso)] + [("O.%d" % i, m) for i, m in enumerate(otros)]
        rc, out, err = self.correr(self.log(casos))
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["salteados_por_recurso"], out["salteados_otros"]), (len(por_recurso), len(otros)))

    def test_un_test_sin_mensaje_cuenta_como_otro(self):
        # AC-074.4. Bug: un GTEST_SKIP() vacío contado como recurso ausente (o que rompa el parser).
        texto = self.log([("A.x", "")])
        rc, out, _ = self.correr(texto)
        self.assertEqual((rc, out["salteados_otros"], out["salteados_por_recurso"]), (0, 1, 0))

    def test_una_salida_con_la_palabra_skipped_no_es_un_salteo(self):
        # AC-074.4. Bug: contar por la palabra y no por lo que ctest decidió (Skip regular expression).
        texto = self.log([("A.x", None)]).replace("[       OK ] A.x (0 ms)", "f.cpp:1: Skipped\nsin nada\n[       OK ] A.x (0 ms)")
        self.assertEqual(self.correr(texto)[1]["salteados_por_recurso"], 0)

    def test_la_suma_tiene_que_cerrar_con_los_skipped_de_ctest(self):
        # AC-074.4. Bug: un log truncado o de otra corrida que da un conteo plausible y falso.
        texto = self.log([("A.x", None), ("A.y", "sin referencia — x"), ("A.z", "sin AC4_OUT_DIR: x")])
        bien = ("100% tests passed, 0 tests failed out of 3\n\nThe following tests did not run:\n"
                "\t  2 - A.y (Skipped)\n\t  3 - A.z (Skipped)\n")
        self.assertEqual(self.correr(texto, bien)[0], 0)
        falta = bien.replace("\t  3 - A.z (Skipped)\n", "")
        rc, out, err = self.correr(texto, falta)
        self.assertEqual((rc, out), (3, None))
        self.assertIn("Skipped", err)
        rc, out, err = self.correr(texto, bien.replace("out of 3", "out of 4"))
        self.assertEqual((rc, out), (3, None))

    def test_el_resumen_puede_ir_dentro_del_mismo_archivo(self):
        # AC-074.4. Bug: el cruce sólo con --resumen: el que pega la salida entera no queda cubierto.
        texto = self.log([("A.x", "sin referencia — x")]) + "100% tests passed, 0 tests failed out of 1\n"
        self.assertEqual(self.correr(texto)[0], 3)
        self.assertEqual(self.correr(texto + "The following tests did not run:\n\t  1 - A.x (Skipped)\n")[0], 0)

    def test_un_log_vacio_o_ajeno_es_error(self):
        # AC-074.4. Bug: «0 tests, 0 salteados» como éxito de una suite que no corrió.
        rc, out, _ = self.correr("nada\n")
        self.assertEqual((rc, out), (3, None))

    def test_la_regla_alcanza_a_los_mensajes_reales_de_los_tests_de_cpp(self):
        # AC-074.4. Bug: un GTEST_SKIP nuevo por recurso ausente que no empieza con «sin »: contaría
        # como «otro» y el estado diría que se probó todo. Un mensaje literal nuevo obliga a mirar esto.
        cpp = os.path.join(RAIZ, "audio", "src", "main", "cpp")
        literales = []
        for base, _dirs, archivos in os.walk(cpp):
            if "build" in base.split(os.sep) or "thirdparty" in base.split(os.sep):
                continue
            for a in archivos:
                if a.endswith((".cpp", ".h")):
                    with open(os.path.join(base, a), encoding="utf-8", errors="replace") as f:
                        for m in re.finditer(r'GTEST_SKIP\(\)\s*<<\s*"([^"]*)"', f.read()):
                            literales.append(m.group(1))
        self.assertGreater(len(literales), 20, "no encontré los GTEST_SKIP: ¿cambió el árbol de C++?")
        conocidos_otros = (
            "el costo se mide", "el costo no se mide", "esta plataforma no deja", "REGENERADO", "[windows-not-run]",
            "size_t de 32 bits", "golden de 2.23.0", "la lectura fuera de limites", "linea de base", "medicion a pedido",
            "no se regenera la linea de base", "el SO no abre", "ERROR_PRIVILEGE_NOT_HELD")
        por_recurso = [m for m in literales if m.startswith("sin ")]
        self.assertGreater(len(por_recurso), 8)
        for m in literales:
            if not m.startswith("sin "):
                self.assertTrue(m.startswith(conocidos_otros), "mensaje de skip que no sé clasificar: %r" % m)
        # y los tres sitios dinámicos de test_latch_instrument.cpp / test_sf_spec_conformance.cpp siguen así
        with open(os.path.join(cpp, "analysis", "tests", "test_latch_instrument.cpp"), encoding="utf-8") as f:
            latch = f.read()
        self.assertIn('std::string("sin corpus grabado (")', latch)
        with open(os.path.join(cpp, "core", "tests", "test_sf_spec_conformance.cpp"), encoding="utf-8") as f:
            self.assertIn('"sin material del spec-test', f.read())


class TestSf3(unittest.TestCase):
    def preparar(self):
        r = Repo(self)
        carpeta = os.path.join(r.raiz, *"NoisyPad/core-soundfont-bundle/src/main/assets/soundfonts".split("/"))
        os.makedirs(carpeta)
        return r, os.path.join(carpeta, "GeneralUser_GS.sf3")

    def sf3(self, r, env=None):
        rc, out, err = r.cli("sf3", env=env)
        self.assertEqual(rc, 0, err)
        self.assertNotIn(r.raiz, out + err)
        return json.loads(out)

    def test_el_checkout_hermano(self):
        # AC-074.4. Bug: no mirar el hermano (los CMakeLists lo usan por default) o guardar su ruta.
        r, sf3 = self.preparar()
        with open(sf3, "wb") as f:
            f.write(b"RIFF-sf3")
        self.assertEqual(self.sf3(r), {"sha256": hashlib.sha256(b"RIFF-sf3").hexdigest(), "origen": "../NoisyPad"})

    def test_la_variable_de_entorno_gana_sobre_el_hermano(self):
        # AC-074.4. Bug: preferir el hermano: el test C++ hace `env ? env : DEFAULT`.
        r, sf3 = self.preparar()
        with open(sf3, "wb") as f:
            f.write(b"hermano")
        otro = os.path.join(r.raiz, "otro.sf3")
        with open(otro, "wb") as f:
            f.write(b"entorno")
        self.assertEqual(self.sf3(r, {"WMA_GENERALUSER_SF3": otro}),
                         {"sha256": hashlib.sha256(b"entorno").hexdigest(), "origen": "WMA_GENERALUSER_SF3"})

    def test_una_variable_que_apunta_a_la_nada_no_cae_al_hermano(self):
        # AC-074.4. Bug: declarar presente un recurso que el test C++ no abre (con la variable puesta no hay fallback).
        r, sf3 = self.preparar()
        with open(sf3, "wb") as f:
            f.write(b"hermano")
        self.assertIsNone(self.sf3(r, {"WMA_GENERALUSER_SF3": os.path.join(r.raiz, "no-existe.sf3")}))

    def test_sin_el_recurso_o_vacio_es_null(self):
        # AC-074.4. Bug: un archivo vacío cuenta como presente (los tests lo saltean: `bytes.empty()`).
        r, sf3 = self.preparar()
        self.assertIsNone(self.sf3(r))
        open(sf3, "wb").close()
        self.assertIsNone(self.sf3(r))


class TestCli(unittest.TestCase):
    def test_help_documenta_los_subcomandos_y_los_rc(self):
        # AC-074.4. Bug: un contrato que sólo vive en la cabeza de quien lo escribió.
        rc, out, _ = Repo(self).cli("--help")
        self.assertEqual(rc, 0)
        for s in ("digest", "verificar", "plan", "registrar", "estado", "resolver", "salteados", "sf3"):
            self.assertIn(s, out)
        self.assertIn("error interno", out)

    def test_nada_de_lo_que_emite_lleva_una_ruta_absoluta(self):
        # AC-074.4. Bug: el repo es público: ni la ruta ni el usuario de la máquina en la atestación.
        r = Repo(self)
        r.rama("f")
        r.toca(CPP)
        _, doc, err = r.registrar(r.corrida({c: "verde" for c in LOCALES}))
        r.doc(doc)
        salidas = [json.dumps(doc), err, r.estado()[0].__repr__(), json.dumps(r.plan())]
        for s in salidas:
            self.assertNotIn(r.raiz, s)
            self.assertNotIn(os.path.expanduser("~"), s)

    def test_fuera_de_un_repo_es_error_interno(self):
        # AC-074.4. Bug: un cwd sin git que sale con 0 o 1 y se lee como «vigente»/«no vigente».
        tmp = tempfile.mkdtemp(prefix="wma-gate-att-fuera.")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = subprocess.run([sys.executable, SCRIPT, "digest"], cwd=tmp, env=_env(), capture_output=True, text=True)
        self.assertEqual(p.returncode, 3)


# ============================================================================
# REQ-074 S4: «probada para un release» (AC-074.10 y .11). Una sola función, `probada_para_release`, y su
# subcomando `probada`. Los tests de la función son puros; los del subcomando arman repos git reales con las
# refs `refs/remotes/origin/*` puestas a mano (la función nunca usa la red).
# ============================================================================
LINUX = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan")
ABSENTE = object()
_MOD = None


def mod():
    global _MOD
    if _MOD is None:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("ga_bajo_prueba", SCRIPT)
        _MOD = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_MOD)
    return _MOD


def pins_reales():
    with open(os.path.join(RAIZ, ".github", "toolchain-pins.json"), encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


PINS = pins_reales()
DIG = {c: hashlib.sha256(("digest " + c).encode()).hexdigest() for c in LOCALES}


def entrada_pura(celda, digest=None, pins=None, **over):
    pins = pins or PINS
    e = {"estado": "pass", "digest": digest or DIG[celda], "versiones": {k: pins[k] for k in sorted(MAPA[celda])},
         "segundos": 10, "creada_utc": "2026-12-09T10:00:00Z", "head": "a" * 40}
    if celda == MACOS:
        e.update(tests=2481, salteados_por_recurso=0, salteados_otros=3, sf3={"sha256": "b" * 64, "origen": "../NoisyPad"})
    sello = over.pop("sello", None)
    e.update(over)
    e["sello"] = sello or sellar(celda, e)
    return e


def doc_puro(celdas=LOCALES, **over):
    return {"schema": 2, "celdas": {c: entrada_pura(c, **over.get(c, {})) for c in celdas}}


def fuente(nombre, doc, estado="ok", motivo=None):
    return (nombre, doc, estado, motivo)


def jobs_ok(**cambios):
    j = {c: "success" for c in OCHO}
    for c, v in cambios.items():
        c = c.replace("_", "-")
        if v is ABSENTE:
            j.pop(c, None)
        else:
            j[c] = v
    return j


def probada(fuentes, jobs, digests=None):
    return mod().probada_para_release(digests or DIG, PINS, iter(fuentes), jobs)


class TestProbadaFuncion(unittest.TestCase):
    def todas_ok(self, res):
        return all(res[c]["ok"] for c in OCHO)

    def test_las_ocho_probadas_con_atestacion_vigente_y_linux_en_success(self):
        # AC-074.10. Bug: una función que nunca da «probada» (o siempre): la fixture completa es el caso feliz.
        res = probada([fuente("el árbol", doc_puro())], jobs_ok())
        self.assertEqual(list(res), OCHO)
        self.assertTrue(self.todas_ok(res), {c: r["motivo"] for c, r in res.items()})
        self.assertEqual(res["build"]["fuente"], "el árbol")
        self.assertEqual(res["lints"]["clase"], ("ok",))

    def test_cpp_tests_macos_sin_sf3_no_esta_probada(self):
        # AC-074.11. Bug (B1/D77): verificar no miraba el .sf3: una suite corrida sin él probaba lo que no probó.
        res = probada([fuente("el árbol", doc_puro(**{MACOS: {"sf3": None}}))], jobs_ok())
        self.assertFalse(res[MACOS]["ok"])
        self.assertIn("sf3", res[MACOS]["motivo"])
        self.assertIn("atestar", res[MACOS]["clase"])
        for c in ("build", "ios", "windows-cross"):
            self.assertTrue(res[c]["ok"], c)

    def test_sf3_mal_formado_no_cuenta_como_presente(self):
        # AC-074.11. Bug: «presente» = truthy: un sf3 sin origen o con una ruta absoluta pasaría.
        for sf3 in ({"sha256": "b" * 64}, {"sha256": "b" * 64, "origen": "/Users/x/a.sf3"},
                    {"sha256": "zz", "origen": "../NoisyPad"}, {"sha256": "b" * 64, "origen": "../NoisyPad", "x": 1},
                    "presente", [], 1):
            res = probada([fuente("el árbol", doc_puro(**{MACOS: {"sf3": sf3}}))], jobs_ok())
            self.assertFalse(res[MACOS]["ok"], sf3)

    def test_cpp_tests_macos_con_28_salteados_por_recurso_pasa_y_los_nombra(self):
        # AC-074.11. Bug (B1): exigir 0 salteados: hay 28 que se saltean siempre y no saldría ningún release.
        res = probada([fuente("el árbol", doc_puro(**{MACOS: {"salteados_por_recurso": 28}}))], jobs_ok())
        self.assertTrue(res[MACOS]["ok"], res[MACOS]["motivo"])
        self.assertIn("28", res[MACOS]["motivo"])

    def test_digest_de_otro_arbol_no_prueba(self):
        # AC-074.10. Bug: una entrada de otro contenido contada como prueba de este.
        res = probada([fuente("el árbol", doc_puro(**{"build": {"digest": "0" * 64}}))], jobs_ok())
        self.assertFalse(res["build"]["ok"])
        self.assertIn("digest de otro árbol", res["build"]["motivo"])
        self.assertTrue(res["ios"]["ok"])

    def test_pins_viejos_no_prueban(self):
        # AC-074.10. Bug: una entrada hecha con otro toolchain contada como vigente.
        viejos = dict(PINS)
        viejos["xcode"] = "0.0"
        doc = {"schema": 2, "celdas": {c: entrada_pura(c, pins=viejos) for c in LOCALES}}
        res = probada([fuente("el árbol", doc)], jobs_ok())
        for c in LOCALES:
            self.assertFalse(res[c]["ok"], c)
            self.assertIn("pin", res[c]["motivo"])

    def test_sello_roto_no_prueba(self):
        # AC-074.10. Bug: un auto-merge que mezcla campos y se lee como prueba.
        doc = doc_puro()
        doc["celdas"]["ios"]["segundos"] = 11
        res = probada([fuente("el árbol", doc)], jobs_ok())
        self.assertFalse(res["ios"]["ok"])
        self.assertIn("sello", res["ios"]["motivo"])

    def test_celda_local_corrida_sin_atestar_no_esta_probada(self):
        # AC-074.10. Bug: que `success` del runner reemplace a la atestación (D77: corrida no es atestada).
        res = probada([fuente("el árbol", doc_puro(("ios", MACOS, "windows-cross")))], jobs_ok(build="success"))
        self.assertFalse(res["build"]["ok"])
        self.assertIn("atestar", res["build"]["clase"])
        self.assertIn("sin entrada", res["build"]["motivo"])

    def test_celda_local_en_failure_bloquea_aunque_este_atestada(self):
        # AC-074.10. Bug: la atestación como escape de un rojo del runner.
        res = probada([fuente("el árbol", doc_puro())], jobs_ok(build="failure"))
        self.assertFalse(res["build"]["ok"])
        self.assertIn("relanzar", res["build"]["clase"])
        self.assertIn("failure", res["build"]["motivo"])

    def test_cualquier_otra_conclusion_de_una_celda_local_bloquea(self):
        # AC-074.10. Bug: una lista negra de conclusiones (sólo `failure`): timed_out o una desconocida pasarían.
        for concl in ("timed_out", "startup_failure", "action_required", "stale", "neutral", "algo-nuevo", ""):
            res = probada([fuente("el árbol", doc_puro())], jobs_ok(ios=concl))
            self.assertFalse(res["ios"]["ok"], repr(concl))

    def test_cancelled_skipped_o_ausente_de_una_celda_local_atestada_no_suma_ni_resta(self):
        # AC-074.10. Bug: bloquear por un cancelled de falta de runner (PR 455): la atestación decide.
        for concl in ("cancelled", "skipped", "success", None, ABSENTE):
            res = probada([fuente("el árbol", doc_puro())], jobs_ok(cpp_tests_macos=concl))
            self.assertTrue(res[MACOS]["ok"], repr(concl))
        res = probada([fuente("el árbol", doc_puro(("ios", "build", "windows-cross")))], jobs_ok(cpp_tests_macos="cancelled"))
        self.assertFalse(res[MACOS]["ok"])

    def test_linux_sólo_success_prueba(self):
        # AC-074.10. Bug: contar skipped o cancelled de Linux como verde (TSan skipped en el run de un tag).
        for concl in ("skipped", "cancelled", "failure", "timed_out", "algo-nuevo", "", None, ABSENTE):
            res = probada([fuente("el árbol", doc_puro())], jobs_ok(cpp_tests_tsan=concl))
            self.assertFalse(res["cpp-tests-tsan"]["ok"], repr(concl))
            self.assertIn("relanzar", res["cpp-tests-tsan"]["clase"], repr(concl))
            for c in OCHO:
                if c != "cpp-tests-tsan":
                    self.assertTrue(res[c]["ok"], (concl, c))

    def test_run_inexistente_deja_las_cuatro_de_linux_sin_probar(self):
        # AC-074.10. Bug: sin run, la ausencia se lee como «nada falló».
        res = probada([fuente("el árbol", doc_puro())], {})
        for c in LINUX:
            self.assertFalse(res[c]["ok"], c)
        for c in LOCALES:
            self.assertTrue(res[c]["ok"], c)

    def test_sin_jobs_las_de_linux_no_se_saben_nunca_probadas(self):
        # AC-074.10. Bug: el uso local de --estado dando por probadas las celdas que sólo el run del CI sabe.
        res = probada([fuente("el árbol", doc_puro())], None)
        for c in LINUX:
            self.assertFalse(res[c]["ok"], c)
            self.assertIn("no se sabe acá", res[c]["motivo"])
            self.assertIn("no-se-sabe", res[c]["clase"])

    def test_vale_la_primera_fuente_que_prueba_y_no_se_mezclan_campos(self):
        # AC-074.10. Bug: armar una celda con el sf3 de una fuente y los pins de otra.
        sin_sf3 = doc_puro(**{MACOS: {"sf3": None}})
        con_sf3 = doc_puro()
        con_sf3["celdas"][MACOS]["salteados_por_recurso"] = 5
        con_sf3["celdas"][MACOS]["sello"] = sellar(MACOS, {k: v for k, v in con_sf3["celdas"][MACOS].items() if k != "sello"})
        res = probada([fuente("el árbol", sin_sf3), fuente("origin/master", con_sf3), fuente("la rama", doc_puro())], jobs_ok())
        self.assertEqual(res[MACOS]["fuente"], "origin/master")
        self.assertEqual(res["build"]["fuente"], "el árbol")
        self.assertIn("5", res[MACOS]["motivo"])

    def test_las_fuentes_siguientes_se_consultan_sólo_si_a_la_primera_le_falta_algo(self):
        # AC-074.10. Bug: leer la rama y master aunque el árbol ya pruebe todo (costo y superficie para nada).
        consultadas = []

        def gen(completa):
            consultadas.append("el árbol")
            yield fuente("el árbol", doc_puro() if completa else doc_puro(("build",)))
            consultadas.append("origin/master")
            yield fuente("origin/master", doc_puro(("ios", MACOS, "windows-cross")))
            consultadas.append("la rama")
            yield fuente("la rama", doc_puro())
        res = probada(gen(True), jobs_ok())
        self.assertEqual(consultadas, ["el árbol"])
        self.assertTrue(self.todas_ok(res))
        consultadas.clear()
        res = probada(gen(False), jobs_ok())
        self.assertEqual(consultadas, ["el árbol", "origin/master"])
        self.assertTrue(self.todas_ok(res))

    def test_fuente_ilegible_se_dice_distinto_de_inexistente(self):
        # AC-074.10. Bug: «no existe la rama» y «no se puede leer» con el mismo mensaje y la misma salida.
        res = probada([fuente("el árbol", doc_puro(("build",))), fuente("la rama", None, "ilegible", "JSON roto"),
                       fuente("origin/master", None, "ausente", "no existe")], jobs_ok())
        self.assertIn("ilegible", res["ios"]["clase"])
        self.assertIn("no se puede leer", res["ios"]["motivo"])
        res = probada([fuente("el árbol", doc_puro(("build",))), fuente("la rama", None, "ausente", "no existe")], jobs_ok())
        self.assertIn("atestar", res["ios"]["clase"])
        self.assertNotIn("ilegible", res["ios"]["clase"])

    def test_toda_celda_sin_prueba_conserva_atestar_y_sólo_el_arbol_de_S_roto_pide_sacarlo(self):
        # AC-074.11. Bug: una fuente ilegible dejaba la celda en sólo «ilegible»: sin comandos de atestar, aunque la salida
        # por atestacion/<S> sigue existiendo (antes de este cambio sólo la conservaba el árbol de S).
        res = probada([fuente(mod().FUENTE_ARBOL, None, "ilegible", "JSON roto")], jobs_ok())
        self.assertEqual(sorted(res["ios"]["clase"]), ["arbol-roto", "atestar", "ilegible"])
        self.assertIn("no se puede leer", res["ios"]["motivo"])
        for nombre in ("origin/master", "la rama"):
            res = probada([fuente(mod().FUENTE_ARBOL, None, "ausente", "no existe"), fuente(nombre, None, "ilegible", "roto")],
                          jobs_ok())
            self.assertEqual(sorted(res["ios"]["clase"]), ["atestar", "ilegible"], nombre)

    def test_una_fuente_ilegible_no_tapa_lo_que_otra_prueba(self):
        # AC-074.10. Bug: abortar todo por la primera fuente rota aunque la siguiente pruebe la celda.
        res = probada([fuente("el árbol", None, "ilegible", "JSON roto"), fuente("la rama", doc_puro())], jobs_ok())
        self.assertTrue(self.todas_ok(res))

    def test_fuente_mal_formada_o_doc_que_no_es_objeto_no_prueba(self):
        # AC-074.10. Bug: un doc que es lista o string rompe la función con un traceback.
        for doc in ([], "x", 1, None, {"celdas": []}, {"celdas": {"build": 1}}):
            res = probada([fuente("el árbol", doc)], jobs_ok())
            for c in LOCALES:
                self.assertFalse(res[c]["ok"], (doc, c))

    def test_cada_resultado_trae_ok_motivo_fuente_y_clase(self):
        # AC-074.10. Bug: un contrato implícito entre la función y quienes la consumen (corte, publish, gate-final).
        res = probada([fuente("el árbol", doc_puro())], jobs_ok(lints="failure"))
        for c in OCHO:
            self.assertEqual(set(res[c]), {"ok", "motivo", "fuente", "clase"}, c)
            self.assertIsInstance(res[c]["ok"], bool)
            self.assertIsInstance(res[c]["clase"], tuple)
        self.assertIsNone(res["lints"]["fuente"])


# --- el subcomando `probada` sobre repos git reales ----------------------------------------------------------

class RepoRel(Repo):
    def __init__(self, test):
        super().__init__(test)
        self.test = test
        self.n = 0

    def sha(self, rev="HEAD"):
        return self.git("rev-parse", rev).strip()

    def suelto(self, rev="HEAD"):
        self.git("checkout", "-q", "--detach", rev)

    def poner_ref(self, nombre, rev):
        self.git("update-ref", nombre, self.sha(rev))

    def master(self, rev="HEAD"):
        self.poner_ref("refs/remotes/origin/master", rev)

    def rama_att(self, s, rev):
        self.poner_ref("refs/remotes/origin/atestacion/" + s, rev)

    def aparte(self, base, cambios, mensaje="aparte"):
        """Un commit sobre `base` con `cambios` {ruta: texto | None (borrar)}; vuelve al HEAD de antes."""
        origen = self.sha()
        self.suelto(base)
        for ruta, texto in cambios.items():
            if texto is None:
                self.git("rm", "-q", "-f", ruta)
            else:
                self.escribir(ruta, texto)
        self.commit(mensaje)
        nuevo = self.sha()
        self.suelto(origen)
        return nuevo

    def doc_texto(self, doc=None):
        return json.dumps(doc if doc is not None else self.doc_valido(), indent=2, ensure_ascii=False) + "\n"

    def escenario(self, doc_en_arbol=True):
        """S = HEAD suelto; con la atestación en su árbol o sin ella; origin/master = S."""
        if doc_en_arbol:
            self.doc(self.doc_valido())
            self.commit("atestación en el árbol")
        else:
            self.commit("un commit")
        self.suelto()
        self.master()
        return self.sha()

    def archivo_jobs(self, sha=None, run_id=777, jobs=None, crudo=None, hay_fallido=None):
        self.n += 1
        ruta = os.path.join(self.raiz, "jobs-%d.json" % self.n)
        doc = {"sha": sha or self.sha(), "run_id": run_id, "run_number": 5, "jobs": jobs or jobs_ok()}
        if hay_fallido is not None:
            doc["hay_fallido"] = hay_fallido
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(crudo if crudo is not None else json.dumps(doc))
        return ruta

    def probada(self, *extra, sha=None, jobs=None, cwd=None, script=None, env=None):
        args = ["probada", "--sha=" + (self.sha() if sha is None else sha), "--jobs", jobs or self.archivo_jobs()] + list(extra)
        p = subprocess.run([sys.executable, "-I", script or os.path.join("scripts", "gate-attestation.py")] + args,
                           cwd=cwd or self.d, env=_env(env), capture_output=True, text=True, timeout=300)
        self.test.assertNotIn("Traceback", p.stderr)
        self.test.assertNotIn("Traceback", p.stdout)
        return p.returncode, p.stdout, p.stderr

    def filas(self, out):
        filas = {}
        for l in out.splitlines():
            p = l.split("\t")
            if len(p) == 5:
                filas[p[0]] = {"ok": p[1] == "ok", "clase": p[2], "fuente": p[3], "motivo": p[4]}
        return filas


def todas_las_ocho(test, filas):
    test.assertEqual(sorted(filas), sorted(OCHO))


class TestProbadaSubcomando(unittest.TestCase):
    def verde(self, r, rc_out_err):
        rc, out, err = rc_out_err
        self.assertEqual(rc, 0, out + err)
        filas = r.filas(out)
        todas_las_ocho(self, filas)
        for c in OCHO:
            self.assertTrue(filas[c]["ok"], (c, filas[c]))
        return filas

    def negada(self, r, rc_out_err, celdas=None):
        rc, out, err = rc_out_err
        self.assertNotEqual(rc, 0, out + err)
        filas = r.filas(out)
        todas_las_ocho(self, filas)
        for c in (celdas or OCHO):
            self.assertFalse(filas[c]["ok"], (c, filas[c]))
        return filas, err

    def test_la_atestacion_del_arbol_de_S_prueba_las_ocho_con_rc_0(self):
        # AC-074.10. Bug: el caso feliz que nunca sale (el publish de un commit bien atestado).
        r = RepoRel(self)
        r.escenario()
        filas = self.verde(r, r.probada())
        self.assertEqual(filas["build"]["fuente"], "el árbol de S")

    def test_la_punta_de_origin_master_prueba_lo_que_el_arbol_no_trae(self):
        # AC-074.10. Bug: ignorar que el commit de atestación llegó a master después de S.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        m = r.aparte(s, {ATESTACION: r.doc_texto()})
        r.master(m)
        filas = self.verde(r, r.probada())
        self.assertEqual(filas["build"]["fuente"], "origin/master")

    def test_un_arbol_de_S_en_schema_1_no_prueba_ninguna_celda_local_AC_074_5(self):
        # AC-074.5 (D98). Bug: `probada` lee un schema 1 como vigente: un release saldría con una prueba del esquema retirado.
        for donde in ("arbol", "master", "rama"):
            with self.subTest(donde=donde):
                r = RepoRel(self)
                viejo = r.doc_valido()
                viejo["schema"] = 1
                if donde == "arbol":
                    r.doc(viejo)
                    r.commit("atestación en el árbol")
                    r.suelto()
                    r.master()
                    s = r.sha()
                else:
                    s = r.escenario(doc_en_arbol=False)
                    if donde == "master":
                        r.master(r.aparte(s, {ATESTACION: r.doc_texto(viejo)}))
                    else:
                        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(viejo)}))
                rc, out, err = r.probada()
                self.assertEqual(rc, 1, out + err)
                filas = r.filas(out)
                for c in LOCALES:
                    self.assertFalse(filas[c]["ok"], (donde, c))
                    self.assertIn("schema", filas[c]["motivo"])

    def test_la_rama_atestacion_S_prueba_si_desciende_y_toca_sólo_la_atestacion(self):
        # AC-074.11. Bug: que la salida documentada de la negativa no salga (D79): la prueba subida a la rama.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto()}))
        filas = self.verde(r, r.probada())
        self.assertEqual(filas["ios"]["fuente"], "atestacion/" + s[:12])

    def _linea_de_punta(self, texto):
        return [l for l in texto.splitlines() if l.startswith("punta de la rama")]

    def test_la_punta_de_la_rama_se_muestra_con_autor_fecha_y_firma_AC_074_11(self):
        # AC-074.11 (D101, D93.3). Bug: la rama `atestacion/<S>` es un push directo sin diff: si prueba, quien lee el
        # resumen no ve quién ni cuándo la dejó ni si git la da por firmada.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.git("config", "user.name", "Ana Perez")
        punta = r.aparte(s, {ATESTACION: r.doc_texto()})
        origen = r.sha()
        r.suelto(punta)
        r.git("commit", "-q", "--amend", "--no-edit", "--date=2001-02-03T04:05:06+00:00")  # la fecha del autor no es la del commit
        punta = r.sha()
        r.suelto(origen)
        r.rama_att(s, punta)
        resumen = os.path.join(r.raiz, "resumen.md")
        rc, out, err = r.probada("--resumen", resumen)
        self.assertEqual(rc, 0, out + err)
        fecha = r.git("log", "-1", "--format=%cI", punta).strip()
        self.assertNotIn("2001-02-03", fecha)
        lineas = self._linea_de_punta(err)
        self.assertEqual(len(lineas), 1, err)
        for esperado in (punta[:12], "autor Ana Perez", "fecha " + fecha, "firma N"):
            self.assertIn(esperado, lineas[0])
        with open(resumen, encoding="utf-8") as f:
            self.assertIn(lineas[0], f.read())

    def test_la_punta_informa_y_no_decide_AC_074_11(self):
        # AC-074.11 (D101). Bug: que una firma ausente o un autor raro cambie el veredicto: sin llaves en el runner todo
        # da `N` y trabaría todo release.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.git("config", "user.name", "Quien Sea")
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto()}))
        rc, out, err = r.probada()
        filas = self.verde(r, (rc, out, err))
        self.assertEqual(len(self._linea_de_punta(err)), 1)
        self.assertEqual(filas["ios"]["fuente"], "atestacion/" + s[:12])

    def test_la_punta_no_se_muestra_si_la_rama_no_es_fuente_AC_074_11(self):
        # AC-074.11 (D101). Bug: mostrar la punta de una rama que no se consultó (el árbol de S ya probó todo).
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=True)
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto()}))
        rc, out, err = r.probada()
        self.verde(r, (rc, out, err))
        self.assertEqual(self._linea_de_punta(err), [])

    def test_el_autor_de_la_punta_es_dato_hostil_AC_074_11(self):
        # AC-074.11 (D101). Bug: el nombre de autor llega crudo al log y al resumen: `::` al inicio de línea o `##[` es
        # un comando del runner, y un escape de terminal se ejecuta en la consola de quien lee.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        for malo in ("::add-mask::x", "x ##[error]y", "\x1b[31mrojo\x1b[0m @evil <b>", "a" * 500):
            with self.subTest(autor=malo[:20]):
                r.git("config", "user.name", malo)
                r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto()}, "con autor " + malo[:5]))
                resumen = os.path.join(r.raiz, "resumen-%d.md" % len(os.listdir(r.raiz)))
                rc, out, err = r.probada("--resumen", resumen)
                with open(resumen, encoding="utf-8") as f:
                    md = f.read()
                self.assertEqual(len(self._linea_de_punta(err)), 1, err)
                for texto in (out, err, md):
                    self.assertNotIn("##[", texto)
                    self.assertNotIn("\x1b", texto)
                    self.assertNotIn("<b>", texto)
                    for l in texto.splitlines():
                        self.assertFalse(l.lstrip().startswith("::"), l)
                        self.assertLess(len(l), 600)

    def test_las_fuentes_se_completan_celda_por_celda(self):
        # AC-074.10. Bug: exigir las cuatro en una sola fuente: la rama puede traer sólo lo que faltaba.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.master(r.aparte(s, {ATESTACION: r.doc_texto(r.doc_valido(("build", "ios")))}))
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(r.doc_valido((MACOS, "windows-cross")))}))
        filas = self.verde(r, r.probada())
        self.assertEqual((filas["build"]["fuente"], filas[MACOS]["fuente"]), ("origin/master", "atestacion/" + s[:12]))

    def test_rama_que_no_desciende_de_S_no_prueba(self):
        # AC-074.11. Bug: aceptar una rama con la atestación de otro commit (fork o historia ajena).
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, r.aparte(s + "~1", {ATESTACION: r.doc_texto()}))
        filas, err = self.negada(r, r.probada(), LOCALES)
        self.assertIn("no desciende", filas["build"]["motivo"])

    def test_rama_que_toca_otro_archivo_no_prueba(self):
        # AC-074.11. Bug: una rama con atestación válida y código distinto: lo probado no es lo tageado.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(), "docs/guia.md": "otra prosa\n"}))
        filas, _ = self.negada(r, r.probada(), LOCALES)
        self.assertIn("toca", filas["build"]["motivo"])
        # y también si el otro archivo entra en un commit intermedio y la atestación en el último
        c1 = r.aparte(s, {"docs/guia.md": "otra prosa\n"})
        r.rama_att(s, r.aparte(c1, {ATESTACION: r.doc_texto()}))
        self.negada(r, r.probada(), LOCALES)

    def test_rama_inexistente_se_dice_inexistente_y_trae_la_salida(self):
        # AC-074.11. Bug: confundir «no existe la rama» con «no se puede leer» (cada una tiene otra salida).
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        filas, err = self.negada(r, r.probada(), LOCALES)
        self.assertIn("no existe", filas["build"]["motivo"])
        self.assertEqual(filas["build"]["clase"], "atestar")
        self.assertIn("atestacion/" + s, err)

    def test_punta_igual_a_S_no_prueba(self):
        # AC-074.11. Bug: «desciende» con >=: la rama apuntando a S mismo no agrega ninguna prueba.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, s)
        filas, _ = self.negada(r, r.probada(), LOCALES)
        self.assertIn("no desciende", filas["build"]["motivo"])

    def test_una_rama_sin_cambios_sobre_S_no_prueba(self):
        # AC-074.11. Bug: el diff vacío cumple «sólo toca la atestación» por vacuidad.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, r.aparte(s, {}, "vacío"))
        filas, _ = self.negada(r, r.probada(), LOCALES)
        self.assertIn("toca", filas["build"]["motivo"])

    def test_la_atestacion_de_la_rama_tiene_que_ser_un_archivo_regular(self):
        # AC-074.11. Bug: un symlink o un modo raro en el único archivo permitido.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.suelto(s)
        os.makedirs(os.path.join(r.d, ".github"), exist_ok=True)
        os.symlink("toolchain-pins.json", os.path.join(r.d, ATESTACION))
        r.commit("symlink")
        punta = r.sha()
        r.suelto(s)
        r.rama_att(s, punta)
        filas, _ = self.negada(r, r.probada(), LOCALES)
        self.assertIn("regular", filas["build"]["motivo"])

    def test_una_entrada_falsa_que_sólo_esta_en_la_historia_de_la_rama_no_cuenta(self):
        # AC-074.11. Bug (D79): buscar en la historia: un commit intermedio de un fork, agregado y revertido.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        c1 = r.aparte(s, {ATESTACION: r.doc_texto()})
        c2 = r.aparte(c1, {ATESTACION: r.doc_texto({"schema": 2, "celdas": {}})}, "revierte")
        r.rama_att(s, c2)
        self.negada(r, r.probada(), LOCALES)

    def test_una_entrada_falsa_que_sólo_esta_en_la_historia_de_master_no_cuenta(self):
        # AC-074.10. Bug: lo mismo en master: sólo vale la punta.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        c1 = r.aparte(s, {ATESTACION: r.doc_texto()})
        c2 = r.aparte(c1, {ATESTACION: r.doc_texto({"schema": 2, "celdas": {}})}, "revierte")
        r.master(c2)
        self.negada(r, r.probada(), LOCALES)

    def test_una_rama_o_un_tag_local_con_el_mismo_nombre_no_cuentan(self):
        # AC-074.11. Bug: resolver `origin/master` o `atestacion/<S>` por nombre corto: gana una rama local o un tag.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        buena = r.aparte(s, {ATESTACION: r.doc_texto()})
        r.poner_ref("refs/heads/origin/master", buena)
        r.poner_ref("refs/heads/atestacion/" + s, buena)
        r.poner_ref("refs/tags/atestacion/" + s, buena)
        r.poner_ref("refs/remotes/origin/atestacion-" + s, buena)
        self.negada(r, r.probada(), LOCALES)

    def test_json_roto_es_no_se_puede_leer_y_no_inexistente(self):
        # AC-074.10. Bug: un JSON roto leído como «sin entradas»: la salida correcta es otra.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.rama_att(s, r.aparte(s, {ATESTACION: "{roto"}))
        filas, err = self.negada(r, r.probada(), LOCALES)
        self.assertIn("no se puede leer", filas["build"]["motivo"])
        self.assertEqual(filas["build"]["clase"], "atestar+ilegible")
        r2 = RepoRel(self)
        s = r2.escenario(doc_en_arbol=False)
        r2.master(r2.aparte(s, {ATESTACION: "[1, 2"}))
        filas, _ = self.negada(r2, r2.probada(), LOCALES)
        self.assertIn("no se puede leer", filas["build"]["motivo"])

    def test_clon_shallow_se_niega_diciendo_que_no_se_puede_leer(self):
        # AC-074.11. Bug: en un clon shallow `merge-base --is-ancestor` miente: la descendencia no se puede juzgar.
        r = RepoRel(self)
        s = r.escenario()
        clon = os.path.join(r.raiz, "clon")
        _git(r.raiz, "clone", "-q", "--depth", "1", "--branch", "master", "file://" + r.d, clon)
        _git(clon, "checkout", "-q", "--detach", s)
        sombra = RepoRel(self)
        sombra.d = clon
        filas, err = self.negada(sombra, sombra.probada(sha=s, jobs=r.archivo_jobs(sha=s)))
        self.assertIn("shallow", err + "".join(f["motivo"] for f in filas.values()))

    def test_sin_la_ref_de_master_se_niega_diciendo_que_no_se_puede_leer(self):
        # AC-074.10. Bug: sin origin/master la comprobación de «S ya está en master» se saltea en silencio.
        r = RepoRel(self)
        r.escenario()
        r.git("update-ref", "-d", "refs/remotes/origin/master")
        filas, err = self.negada(r, r.probada())
        self.assertIn("no se puede leer", err)
        self.assertIn("origin/master", err)

    def test_S_tiene_que_ser_ancestro_de_master(self):
        # AC-074.10. Bug: publicar un commit que nunca llegó a master (de una rama o de un fork).
        r = RepoRel(self)
        s = r.escenario()
        otro = r.aparte(s + "~1", {"docs/guia.md": "otro\n"})
        r.master(otro)
        _, err = self.negada(r, r.probada())
        self.assertIn("origin/master", err)

    def test_S_igual_a_la_punta_de_master_es_valido(self):
        # AC-074.10. Bug: exigir ancestro estricto de master: el último commit de master no se podría publicar.
        r = RepoRel(self)
        r.escenario()
        self.verde(r, r.probada())

    def test_HEAD_distinto_de_S_se_niega(self):
        # AC-074.11. Bug: el checkout es de otro commit: el digest y los pins serían de otro árbol.
        r = RepoRel(self)
        s = r.escenario()
        r.commit("otro")
        r.master()
        _, err = self.negada(r, r.probada(sha=s, jobs=r.archivo_jobs(sha=s)))
        self.assertIn("HEAD", err)

    def test_S_que_no_son_40_hex_se_niega_nombrando_las_ocho(self):
        # AC-074.11. Bug: aceptar una rama o un sha corto: `HEAD` o `v2.29.0` resuelven a lo que quiera quien dispara.
        r = RepoRel(self)
        s = r.escenario()
        for malo in ("HEAD", s[:12], s.upper(), "v2.29.0", "--help", ""):
            rc, out, err = r.probada(sha=malo)
            self.assertNotEqual(rc, 0, malo)
            todas_las_ocho(self, r.filas(out))

    def test_indice_o_archivo_de_decision_tocados_se_niegan(self):
        # AC-074.11. Bug: el digest sale del índice: un `git add` previo cambia lo que se verifica.
        r = RepoRel(self)
        r.escenario()
        r.escribir(HARNESS, "otra cosa\n")
        r.git("add", HARNESS)
        _, err = self.negada(r, r.probada())
        self.assertIn("índice", err)
        r2 = RepoRel(self)
        r2.escenario()
        r2.escribir("scripts/affected-gates.py", r2.leer("scripts/affected-gates.py") + "\n# x\n")
        self.negada(r2, r2.probada())

    def test_el_archivo_de_jobs_de_otro_sha_se_niega(self):
        # AC-074.11. Bug: el run de otro commit (el anterior, el siguiente) leído como el de S.
        r = RepoRel(self)
        s = r.escenario()
        _, err = self.negada(r, r.probada(jobs=r.archivo_jobs(sha="f" * 40)))
        self.assertIn("jobs", err)

    def test_run_inexistente_o_archivo_de_jobs_roto_se_niega_nombrando_las_ocho(self):
        # AC-074.10. Bug: sin archivo de jobs, Linux «no falló» y salen las ocho.
        r = RepoRel(self)
        r.escenario()
        for jobs in (os.path.join(r.raiz, "no-existe.json"), r.archivo_jobs(crudo="{roto"),
                     r.archivo_jobs(crudo="[]"), r.archivo_jobs(jobs={"lints": "success"}),
                     r.archivo_jobs(crudo=json.dumps({"sha": r.sha(), "jobs": []}))):
            rc, out, err = r.probada(jobs=jobs)
            self.assertNotEqual(rc, 0, jobs)
            filas = r.filas(out)
            todas_las_ocho(self, filas)
            for c in ("cpp-tests", "cpp-tests-asan", "cpp-tests-tsan"):
                self.assertFalse(filas[c]["ok"], (jobs, c))

    def test_un_commit_sin_el_gate_por_celda_se_niega_sin_traceback_y_sin_salida(self):
        # AC-074.11. Bug: 2.28.0 y todo commit anterior a REQ-074 revientan con un traceback o pasan por vacío.
        r = RepoRel(self)
        r.commit("x")
        r.git("rm", "-q", "-f", "scripts/affected-gates.py", "scripts/gate-attestation.py")
        r.commit("commit viejo: sin el filtro ni el script")
        r.suelto()
        r.master()
        copia = os.path.join(r.raiz, "confiable")
        os.makedirs(copia)
        shutil.copy(SCRIPT, os.path.join(copia, "gate-attestation.py"))
        rc, out, err = r.probada(script=os.path.join(copia, "gate-attestation.py"))
        self.assertNotEqual(rc, 0)
        filas = r.filas(out)
        todas_las_ocho(self, filas)
        for c in OCHO:
            self.assertFalse(filas[c]["ok"], c)
        self.assertIn("otra versión", err)
        self.assertIn("filtro", err)

    def test_el_script_puede_venir_de_otro_checkout(self):
        # AC-074.11. Bug: exigir que el script sea el del árbol de S: el workflow corre el de master, no el del tag.
        r = RepoRel(self)
        r.escenario()
        copia = os.path.join(r.raiz, "confiable")
        os.makedirs(copia)
        shutil.copy(SCRIPT, os.path.join(copia, "gate-attestation.py"))
        self.verde(r, r.probada(script=os.path.join(copia, "gate-attestation.py")))

    def test_rc_0_sólo_si_las_ocho_estan_probadas(self):
        # AC-074.10. Bug: un rc 0 con una celda sin probar (cada una, una por una).
        for c in OCHO:
            r = RepoRel(self)
            r.escenario()
            if c in LINUX:
                jobs = r.archivo_jobs(jobs=jobs_ok(**{c: "skipped"}))
            else:
                r.git("rm", "-q", "-f", ATESTACION)
                d = r.doc_valido(tuple(x for x in LOCALES if x != c))
                r.escribir(ATESTACION, r.doc_texto(d))
                r.commit("sin " + c)
                r.suelto()
                r.master()
                jobs = r.archivo_jobs()
            rc, out, err = r.probada(jobs=jobs)
            self.assertNotEqual(rc, 0, c)
            filas = r.filas(out)
            self.assertFalse(filas[c]["ok"], c)
            self.assertEqual([x for x in OCHO if not filas[x]["ok"]], [c])
            self.assertIn(c, err)

    def test_un_failure_de_una_celda_local_atestada_se_niega_con_el_job_relanzable(self):
        # AC-074.10. Bug: la atestación como escape de un rojo del runner (D77).
        r = RepoRel(self)
        r.escenario()
        filas, err = self.negada(r, r.probada(jobs=r.archivo_jobs(jobs=jobs_ok(ios="failure"))), ["ios"])
        self.assertEqual(filas["ios"]["clase"], "relanzar")
        self.assertTrue(filas["build"]["ok"])


# ============================================================================
# REQ-074 S4, la lectura de la API (4.4 y 4.5): `jobs-del-run`, `pr-de-release`, `tag-apunta` y `wait-for-ci.sh`.
# Un `gh` de mentira en el PATH sirve respuestas grabadas: ningún test toca la red. El fake sólo conoce GET.
# ============================================================================
REPO_API = "mati-araujo/watermelon-audio"
ESPERA = os.environ.get("WAIT_FOR_CI") or os.path.join(AQUI, "wait-for-ci.sh")
RC_REINTENTAR, RC_DEFINITIVA = 10, 11

# Respuestas reales de la API de GitHub (GET), recortadas a los campos que lee el script.
JOBS_2_28_0 = [
    {'id': 124424117593, 'name': 'changes', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158444, 'name': 'cpp-tests-tsan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158452, 'name': 'build', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158533, 'name': 'cpp-tests-macos', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158548, 'name': 'cpp-tests', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158590, 'name': 'cpp-tests-asan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
    {'id': 124424158598, 'name': 'ios', 'status': 'completed', 'conclusion': 'success', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'run_id': 41162893826},
]
JOBS_CANCELADO = [
    {'id': 149585047680, 'name': 'changes', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114426, 'name': 'cpp-tests', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114431, 'name': 'ios', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114464, 'name': 'cpp-tests-asan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114480, 'name': 'build', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114521, 'name': 'cpp-tests-tsan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
    {'id': 149585114564, 'name': 'cpp-tests-macos', 'status': 'completed', 'conclusion': 'cancelled', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'run_id': 48667669045},
]
JOBS_COMPLETO = [
    {'id': 150029864724, 'name': 'lints', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029865509, 'name': 'changes', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029982864, 'name': 'cpp-tests-asan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029982935, 'name': 'ios', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029982960, 'name': 'cpp-tests', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029982968, 'name': 'build', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029982985, 'name': 'windows-cross', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029983034, 'name': 'cpp-tests-macos', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150029983990, 'name': 'cpp-tests-tsan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
    {'id': 150043231240, 'name': 'gate-final', 'status': 'completed', 'conclusion': 'success', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'run_id': 48798479593},
]
JOBS_RELANZADO = [
    {'id': 123565000958, 'name': 'cpp-tests-macos', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565001180, 'name': 'ios', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565001915, 'name': 'changes', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565003041, 'name': 'build', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565004336, 'name': 'cpp-tests', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565059768, 'name': 'cpp-tests-tsan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
    {'id': 123565076761, 'name': 'cpp-tests-asan', 'status': 'completed', 'conclusion': 'success', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'run_id': 40902822699, 'steps': []},
]
RUN_2_28_0 = {'id': 41162893826, 'run_number': 891, 'run_attempt': 1, 'event': 'push', 'head_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'head_branch': 'master', 'status': 'completed', 'conclusion': 'success'}
RUN_CANCELADO = {'id': 48667669045, 'run_number': 979, 'run_attempt': 1, 'event': 'push', 'head_sha': '84489519d19d224e029197fe9af82550196e16ac', 'head_branch': 'master', 'status': 'completed', 'conclusion': 'failure'}
RUN_COMPLETO = {'id': 48798479593, 'run_number': 981, 'run_attempt': 1, 'event': 'push', 'head_sha': '3f36d5b532f045471f07601904b92b2f54e93242', 'head_branch': 'master', 'status': 'completed', 'conclusion': 'success'}
RUN_RELANZADO = {'id': 40902822699, 'run_number': 885, 'run_attempt': 3, 'event': 'pull_request', 'head_sha': '0a191909751780a553ae19fcfa27f722761965ca', 'head_branch': 'release-please--branches--master', 'status': 'completed', 'conclusion': 'success'}
PULL_416 = {'number': 416, 'merged_at': '2026-10-29T16:10:06Z', 'merge_commit_sha': '314519667fff8c5a8a121b20ca91fa7af855f564', 'base': {'ref': 'master'}, 'head': {'ref': 'release-please--branches--master', 'repo': {'full_name': 'mati-araujo/watermelon-audio'}}, 'labels': [{'name': 'autorelease: tagged'}]}
PULL_418 = {'number': 418, 'merged_at': '2026-10-31T03:06:16Z', 'merge_commit_sha': '830bd13a13b52701b4f18412dce37d2ffac9c291', 'base': {'ref': 'master'}, 'head': {'ref': 'release-please--branches--master', 'repo': {'full_name': 'mati-araujo/watermelon-audio'}}, 'labels': [{'name': 'autorelease: tagged'}]}


FAKE_GH = r'''#!%s
import json, os, sys, urllib.parse
args = sys.argv[1:]
ruta = os.environ["FAKE_GH"]
with open(ruta + ".log", "a") as f:
    f.write(json.dumps(args) + "\n")
u = urllib.parse.urlsplit(args[-1])
clave = u.path + ("?" + "&".join(sorted(u.query.split("&"))) if u.query else "")
with open(ruta) as f:
    tabla = json.load(f)
r = tabla.get(clave)
if r is None:
    sys.stderr.write("gh: Not Found (HTTP 404)\n")
    sys.exit(1)
if isinstance(r, list):
    est = ruta + ".estado"
    try:
        with open(est) as f:
            n = json.load(f)
    except OSError:
        n = {}
    i = n.get(clave, 0)
    n[clave] = i + 1
    with open(est, "w") as f:
        json.dump(n, f)
    r = r[min(i, len(r) - 1)]
if r.get("rc", 0) != 0:
    sys.stderr.write(r.get("stderr", "gh: error\n"))
    sys.exit(r["rc"])
sys.stdout.write(r["crudo"] if "crudo" in r else json.dumps(r["cuerpo"]))
''' % sys.executable


def clave_api(endpoint):
    import urllib.parse
    u = urllib.parse.urlsplit(endpoint)
    return u.path + ("?" + "&".join(sorted(u.query.split("&"))) if u.query else "")


def ep_runs(s, pagina=1):
    return "repos/%s/actions/workflows/ci.yml/runs?head_sha=%s&event=push&per_page=100&page=%d" % (REPO_API, s, pagina)


def ep_jobs(run_id, pagina=1):
    return "repos/%s/actions/runs/%d/jobs?filter=latest&per_page=100&page=%d" % (REPO_API, run_id, pagina)


def ep_pulls(pagina=1):
    return "repos/%s/pulls?state=closed&base=master&sort=created&direction=asc&per_page=100&page=%d" % (REPO_API, pagina)


def ep_tag(tag):
    return "repos/%s/git/ref/tags/%s" % (REPO_API, tag)


def ep_tag_obj(sha):
    return "repos/%s/git/tags/%s" % (REPO_API, sha)


class Api:
    """Un directorio con un `gh` de mentira, su tabla de respuestas y el registro de sus llamadas."""

    def __init__(self, test):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="wma-gate-api."))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        gh = os.path.join(self.bin, "gh")
        with open(gh, "w") as f:
            f.write(FAKE_GH)
        os.chmod(gh, 0o755)
        self.ruta = os.path.join(self.tmp, "tabla.json")
        self.tabla = {}

    def poner(self, endpoint, cuerpo=None, **kw):
        self.tabla[clave_api(endpoint)] = kw if cuerpo is None else {"cuerpo": cuerpo}

    def secuencia(self, endpoint, *respuestas):
        self.tabla[clave_api(endpoint)] = [kw if "rc" in kw or "crudo" in kw else {"cuerpo": kw} for kw in respuestas]

    def env(self, **extra):
        with open(self.ruta, "w") as f:
            json.dump(self.tabla, f)
        e = {"PATH": self.bin + os.pathsep + os.environ.get("PATH", ""), "FAKE_GH": self.ruta,
             "GITHUB_REPOSITORY": REPO_API}
        e.update(extra)
        return _env(e)

    def llamadas(self):
        try:
            with open(self.ruta + ".log") as f:
                return [json.loads(l) for l in f if l.strip()]
        except OSError:
            return []

    def solo_get(self, test):
        for args in self.llamadas():
            test.assertEqual(args[:3], ["api", "--method", "GET"], args)
            for malo in ("-X", "-f", "-F", "--field", "--raw-field", "--input", "POST", "PUT", "PATCH", "DELETE"):
                test.assertNotIn(malo, args)


def cli_api(api, *args, cwd=None, env=None):
    p = subprocess.run([sys.executable, "-I", SCRIPT, *args], cwd=cwd or api.tmp, env=api.env(**(env or {})),
                       capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout, p.stderr


SHA_A = "ab" * 20
SHA_B = "cd" * 20


def run_d(id=900, numero=1, sha=SHA_A, rama="master", evento="push", status="completed", conclusion="success"):
    return {"id": id, "run_number": numero, "run_attempt": 1, "event": evento, "head_sha": sha, "head_branch": rama,
            "status": status, "conclusion": conclusion}


def job_d(nombre, concl="success", status="completed", sha=SHA_A, id=None, run_id=900):
    return {"id": id or (abs(hash(nombre)) % 10**9), "name": nombre, "status": status, "conclusion": concl,
            "head_sha": sha, "run_id": run_id}


def ocho_jobs(sha=SHA_A, run_id=900, **concl):
    js = []
    for c in OCHO:
        k = c.replace("-", "_")
        v = concl.get(k, "success")
        js.append(job_d(c, v, "completed" if v is not None else "in_progress", sha, run_id=run_id))
    return js


def servir_run(api, run, jobs, total=None):
    api.poner(ep_runs(run["head_sha"]), {"total_count": 1, "workflow_runs": [run]})
    api.poner(ep_jobs(run["id"]), {"total_count": len(jobs) if total is None else total, "jobs": jobs})


class TestJobsDelRun(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)
        self.salida = os.path.join(self.api.tmp, "jobs.json")

    def correr(self, sha=SHA_A, env=None):
        return cli_api(self.api, "jobs-del-run", "--sha=" + sha, "--salida", self.salida, env=env)

    def escrito(self):
        with open(self.salida, encoding="utf-8") as f:
            return json.load(f)

    def test_2_28_0_con_su_run_real_no_trae_lints_ni_windows_cross(self):
        # AC-074.11. Bug: dar por presentes celdas que un commit anterior a REQ-074 nunca corrió (run 41162893826).
        servir_run(self.api, RUN_2_28_0, JOBS_2_28_0)
        rc, out, err = self.correr(RUN_2_28_0["head_sha"])
        self.assertEqual(rc, 0, err)
        d = self.escrito()
        self.assertEqual((d["sha"], d["run_id"], d["run_number"]), (RUN_2_28_0["head_sha"], 41162893826, 891))
        self.assertEqual(sorted(d["jobs"]), sorted(c for c in OCHO if c not in ("lints", "windows-cross")))
        self.assertEqual(set(d["jobs"].values()), {"success"})
        self.api.solo_get(self)

    def test_un_cancelled_de_runner_se_informa_tal_cual(self):
        # AC-074.11. Bug: normalizar cancelled a otra cosa: la función decide qué hacer con él (run 48667669045).
        servir_run(self.api, RUN_CANCELADO, JOBS_CANCELADO)
        rc, _, err = self.correr(RUN_CANCELADO["head_sha"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.escrito()["jobs"]["cpp-tests-macos"], "cancelled")

    def test_un_run_completo_de_las_ocho_celdas(self):
        # AC-074.11. Bug: perder una celda al traducir los nombres de job (run 48798479593).
        servir_run(self.api, RUN_COMPLETO, JOBS_COMPLETO)
        rc, _, err = self.correr(RUN_COMPLETO["head_sha"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.escrito()["jobs"]), sorted(OCHO))

    def test_un_run_relanzado_con_steps_vacios_se_lee_igual(self):
        # AC-074.11. Bug (D71): usar `steps` para saber qué corrió: en un relanzado vienen vacíos (intento 3 del run 885).
        run = dict(RUN_RELANZADO, event="push", head_branch="master")
        servir_run(self.api, run, JOBS_RELANZADO)
        rc, _, err = self.correr(run["head_sha"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.escrito()["jobs"]["ios"], "success")

    def test_no_mira_la_conclusion_del_run_entero(self):
        # AC-074.11. Bug (D71): un run en `failure` por la sombra (gate-final) bloquea aunque las ocho celdas estén verdes.
        servir_run(self.api, run_d(conclusion="failure"), ocho_jobs() + [job_d("gate-final", "failure")])
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)
        # y al revés: un run en success con una celda de Linux roja no sale
        self.api = Api(self)
        servir_run(self.api, run_d(conclusion="success"), ocho_jobs(cpp_tests_asan="failure"))
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_DEFINITIVA, err)

    def test_toma_el_run_de_mayor_run_number_de_push_en_master(self):
        # AC-074.11. Bug: tomar el primero de la lista (un relanzamiento viejo) o un run de otra rama/evento.
        viejo, nuevo = run_d(id=901, numero=3), run_d(id=902, numero=7)
        otra_rama, otro_evento, otro_sha = (run_d(id=903, numero=9, rama="x"), run_d(id=904, numero=10, evento="pull_request"),
                                            run_d(id=905, numero=11, sha=SHA_B))
        self.api.poner(ep_runs(SHA_A), {"total_count": 5, "workflow_runs": [viejo, otra_rama, nuevo, otro_evento, otro_sha]})
        self.api.poner(ep_jobs(901), {"total_count": 8, "jobs": ocho_jobs(run_id=901, lints="failure")})
        self.api.poner(ep_jobs(902), {"total_count": 8, "jobs": ocho_jobs(run_id=902)})
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.escrito()["run_id"], 902)

    def test_sin_run_todavia_es_reintentar(self):
        # AC-074.11. Bug: «no hay run» leído como negativa definitiva: el CI recién arranca cuando el tag aparece.
        self.api.poner(ep_runs(SHA_A), {"total_count": 0, "workflow_runs": []})
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertFalse(os.path.exists(self.salida))

    def test_api_que_no_contesta_es_reintentar_y_nunca_un_archivo(self):
        # AC-074.11. Bug: 403, JSON roto o paginado incompleto tomados por «terminó»: se publicaría con el run a medias.
        casos = {
            "403": lambda a: a.poner(ep_runs(SHA_A), rc=1, stderr="gh: Forbidden (HTTP 403)\n"),
            "json roto": lambda a: a.poner(ep_runs(SHA_A), crudo="{roto"),
            "no es objeto": lambda a: a.poner(ep_runs(SHA_A), crudo="[]"),
            "sin workflow_runs": lambda a: a.poner(ep_runs(SHA_A), {"total_count": 1}),
            "jobs 403": lambda a: (a.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d()]}),
                                   a.poner(ep_jobs(900), rc=1, stderr="gh: Forbidden (HTTP 403)\n")),
            "jobs json roto": lambda a: (a.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d()]}),
                                         a.poner(ep_jobs(900), crudo="{roto")),
            "total_count menor que lo leído": lambda a: (a.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d()]}),
                                                        a.poner(ep_jobs(900), {"total_count": 5, "jobs": ocho_jobs()})),
            "total_count de otro tipo": lambda a: (a.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d()]}),
                                                   a.poner(ep_jobs(900), {"total_count": "8", "jobs": ocho_jobs()})),
        }
        for nombre, armar in casos.items():
            self.api = Api(self)
            armar(self.api)
            rc, _, err = self.correr()
            self.assertEqual(rc, RC_REINTENTAR, (nombre, err))
            self.assertNotIn("Traceback", err)
            self.assertFalse(os.path.exists(self.salida), nombre)

    def test_mas_items_que_el_total_count_se_dice_y_es_reintentar(self):
        # AC-074.11. Bug: aceptar una lectura que contradice su propio total_count (la API cambió entre páginas).
        servir_run(self.api, run_d(), ocho_jobs(), total=5)
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertIn("más items", err)
        self.assertFalse(os.path.exists(self.salida))

    def test_paginado_incompleto_es_reintentar_aunque_la_primera_pagina_traiga_las_ocho(self):
        # AC-074.11. Bug: ignorar total_count: 100 jobs de 101 leídos, y justo el que falta es la celda roja.
        filler = [job_d("x%d" % i, id=1000 + i) for i in range(92)]
        pagina1 = ocho_jobs() + filler
        self.api.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d()]})
        self.api.poner(ep_jobs(900, 1), {"total_count": 101, "jobs": pagina1})
        self.api.poner(ep_jobs(900, 2), {"total_count": 101, "jobs": []})
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertFalse(os.path.exists(self.salida))
        self.api.poner(ep_jobs(900, 2), {"total_count": 101, "jobs": [job_d("x93", id=2000)]})
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)

    def test_lee_todas_las_paginas_y_la_celda_en_la_segunda_cuenta(self):
        # AC-074.11. Bug: leer sólo la primera página: una celda que cae en la segunda figura ausente.
        filler = [job_d("x%d" % i, id=1000 + i) for i in range(96)]
        js = ocho_jobs()
        self.api.poner(ep_runs(SHA_A), {"total_count": 1, "workflow_runs": [run_d(status="in_progress", conclusion=None)]})
        self.api.poner(ep_jobs(900, 1), {"total_count": 104, "jobs": filler + js[:4]})
        self.api.poner(ep_jobs(900, 2), {"total_count": 104, "jobs": js[4:]})
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.escrito()["jobs"]), sorted(OCHO))

    def test_jobs_de_otro_sha_duplicados_o_sin_campos_son_negativa_definitiva(self):
        # AC-074.11. Bug: aceptar un job de otro commit (un relanzado mezclado), dos «build» o un job sin nombre.
        base = ocho_jobs()
        casos = {
            "otro sha": base[:-1] + [job_d("ios", sha=SHA_B)],
            "duplicado": base + [job_d("build", id=77)],
            "sin nombre": base + [{"id": 5, "status": "completed", "conclusion": "success", "head_sha": SHA_A}],
            "sin head_sha": base + [{"id": 5, "name": "changes", "status": "completed", "conclusion": "success"}],
            "sin status": base + [{"id": 5, "name": "changes", "conclusion": "success", "head_sha": SHA_A}],
            "completado sin conclusion": base[:-1] + [{"id": 5, "name": "ios", "status": "completed", "head_sha": SHA_A}],
        }
        for nombre, jobs in casos.items():
            self.api = Api(self)
            servir_run(self.api, run_d(), jobs)
            rc, _, err = self.correr()
            self.assertEqual(rc, RC_DEFINITIVA, (nombre, err))
            self.assertFalse(os.path.exists(self.salida), nombre)

    def test_termina_con_las_ocho_completas_aunque_el_run_siga_corriendo(self):
        # AC-074.11. Bug: esperar a gate-final (en sombra, no es celda): el publish esperaría por un job que no decide.
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs() + [job_d("gate-final", None, "in_progress")])
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)

    def test_una_celda_que_no_termino_con_el_run_en_curso_es_reintentar_y_se_nombra(self):
        # AC-074.11. Bug: dar por terminado lo que no terminó (una ausencia sólo es definitiva con el run completed).
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs(ios=None)[:7])
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertIn("ios", err)
        self.assertFalse(os.path.exists(self.salida))
        self.api = Api(self)
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs(ios=None))
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertIn("ios", err)

    def test_una_celda_ausente_con_el_run_completo_es_definitiva_y_se_escribe(self):
        # AC-074.11. Bug: esperar para siempre una celda que el run ya no va a correr: es lo que pasa con 2.28.0.
        servir_run(self.api, run_d(), [j for j in ocho_jobs() if j["name"] != "lints"])
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertNotIn("lints", self.escrito()["jobs"])

    def test_corta_antes_si_una_de_linux_termino_en_algo_distinto_de_success(self):
        # AC-074.11. Bug: esperar 45 min a que termine un run que ya no puede salir verde.
        for concl in ("failure", "cancelled", "skipped", "timed_out"):
            self.api = Api(self)
            js = ocho_jobs(cpp_tests_tsan=concl)
            js = [j for j in js if j["name"] != "ios"] + [job_d("ios", None, "in_progress")]
            servir_run(self.api, run_d(status="in_progress", conclusion=None), js)
            rc, _, err = self.correr()
            self.assertEqual(rc, RC_DEFINITIVA, (concl, err))
            self.assertIn("cpp-tests-tsan", err)
            if concl == "skipped":
                # AC-074.11. Bug: prometer un `--failed` que GitHub rechaza (no hay jobs fallidos) para un skipped.
                self.assertNotIn("--failed", err)
                self.assertIn("commit nuevo", err)
            else:
                self.assertIn("gh run rerun 900 --failed", err)

    def test_changes_fallido_deja_las_de_linux_skipped_y_la_salida_es_el_rerun_de_lo_fallido(self):
        # AC-074.11. Bug: «otra versión» para tres Linux skipped por `needs: changes` cuando `changes` falló: el rerun
        # de lo fallido sí los relanza.
        self.servir_changes("failure")
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_DEFINITIVA, err)
        self.assertIn("gh run rerun 900 --failed", err)
        self.assertNotIn("commit nuevo", err)
        self.assertFalse(os.path.exists(self.salida))

    def test_sin_ningun_job_fallido_los_skipped_siguen_siendo_otra_version(self):
        # AC-074.11. Bug: prometer un rerun cuando nada falló y el skip es del filtro `changes`.
        self.servir_changes("success")
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_DEFINITIVA, err)
        self.assertNotIn("--failed", err)
        self.assertIn("commit nuevo", err)

    def test_un_run_en_curso_no_promete_un_rerun_inmediato(self):
        # AC-074.11. Bug: GitHub rechaza `--failed` con el run en curso; el consejo es esperar o cancelar primero.
        self.servir_changes("failure", status="in_progress")
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_DEFINITIVA, err)
        self.assertIn("esperá a que el run termine", err)
        self.assertIn("gh run cancel 900", err)

    def test_el_json_registra_si_algun_job_fallo_celda_o_no(self):
        # AC-074.11. Bug: que `probada` no sepa de un job fallido que no es una celda (`changes`).
        servir_run(self.api, run_d(), ocho_jobs() + [job_d("changes", "failure")])
        self.assertEqual(self.correr()[0], 0)
        self.assertIs(self.escrito()["hay_fallido"], True)
        self.api = Api(self)
        servir_run(self.api, run_d(), ocho_jobs() + [job_d("changes", "skipped")])
        self.assertEqual(self.correr()[0], 0)
        self.assertIs(self.escrito()["hay_fallido"], False)

    def test_la_espera_no_aconseja_un_rerun_con_el_run_en_curso(self):
        # AC-074.11. Bug: el «todavía no» proponía `--failed`, que GitHub rechaza con el run sin terminar.
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs(ios=None))
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)
        self.assertIn("Esperá a que el run termine", err)
        self.assertIn("lo rechaza con el run en curso", err)

    def servir_changes(self, changes, status="completed"):
        js = ocho_jobs(cpp_tests="skipped", cpp_tests_asan="skipped", cpp_tests_tsan="skipped") + [job_d("changes", changes)]
        if status != "completed":
            js = [j for j in js if j["name"] != "ios"] + [job_d("ios", None, "in_progress")]
            servir_run(self.api, run_d(status=status, conclusion=None), js)
        else:
            servir_run(self.api, run_d(), js)

    def test_corta_antes_si_una_celda_local_dio_failure_pero_no_por_un_cancelled(self):
        # AC-074.11. Bug: cortar por un cancelled de falta de runner (PR 455): la atestación puede cubrirlo.
        js = [j for j in ocho_jobs(build="failure") if j["name"] != "ios"] + [job_d("ios", None, "in_progress")]
        servir_run(self.api, run_d(status="in_progress", conclusion=None), js)
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_DEFINITIVA, err)
        self.assertIn("build", err)
        self.api = Api(self)
        js = [j for j in ocho_jobs(cpp_tests_macos="cancelled") if j["name"] != "ios"] + [job_d("ios", None, "in_progress")]
        servir_run(self.api, run_d(status="in_progress", conclusion=None), js)
        rc, _, err = self.correr()
        self.assertEqual(rc, RC_REINTENTAR, err)

    def test_el_workflow_es_una_constante_sin_variable_de_entorno(self):
        # AC-074.11. Bug (D73): CI_WORKFLOW_FILE redirigía la espera a otro workflow que dé verde.
        servir_run(self.api, run_d(), ocho_jobs())
        rc, _, err = self.correr(env={"CI_WORKFLOW_FILE": "otro.yml", "CI_WORKFLOW": "otro.yml"})
        self.assertEqual(rc, 0, err)
        listados = [args[-1] for args in self.api.llamadas() if "/workflows/" in args[-1]]
        self.assertTrue(listados)
        for ep in listados:
            self.assertIn("/workflows/ci.yml/", ep)

    def test_los_rc_de_reintento_y_de_negativa_no_se_confunden_con_traceback_ni_uso(self):
        # AC-074.11. Bug: el reintento con el rc 1 de un traceback o el 2 de argparse: wait-for-ci.sh no podría distinguirlos.
        self.assertNotIn(RC_REINTENTAR, (0, 1, 2, 3))
        self.assertNotIn(RC_DEFINITIVA, (0, 1, 2, 3, RC_REINTENTAR))
        rc, _, _ = cli_api(self.api, "jobs-del-run", "--sha=" + SHA_A)
        self.assertEqual(rc, 2)
        rc, _, _ = cli_api(self.api, "jobs-del-run", "--sha=HEAD", "--salida", self.salida)
        self.assertEqual(rc, 2)

    def test_la_salida_se_escribe_entera_o_no_se_escribe(self):
        # AC-074.11. Bug: un archivo a medias que el lector toma por válido.
        with open(self.salida, "w") as f:
            f.write("viejo")
        self.api.poner(ep_runs(SHA_A), {"total_count": 0, "workflow_runs": []})
        self.correr()
        with open(self.salida) as f:
            self.assertEqual(f.read(), "viejo")
        servir_run(self.api, run_d(), ocho_jobs())
        self.assertEqual(self.correr()[0], 0)
        self.assertEqual(self.escrito()["sha"], SHA_A)


def sha_n(i):
    return "%040x" % (0x1000 + i)


class TestBasesVerdes(unittest.TestCase):
    """AC-074.9: la base por celda de un push a master, sobre respuestas grabadas (`bases-verdes`)."""

    def setUp(self):
        self.api = Api(self)

    def correr(self, *shas, env=None):
        return cli_api(self.api, "bases-verdes", *shas, env=env)

    def tabla(self, out):
        filas = [l.split("\t") for l in out.splitlines()]
        self.assertEqual([f[0] for f in filas], OCHO, out)
        return {f[0]: f[1] for f in filas}

    def servir(self, i, numero=1, **concl):
        s = sha_n(i)
        servir_run(self.api, run_d(id=900 + i, numero=numero, sha=s), ocho_jobs(sha=s, run_id=900 + i, **concl))

    def test_la_base_es_distinta_por_celda_AC_074_9(self):
        # AC-074.9. Bug: una sola base para todas (el último verde del run entero): ios rojo en el más nuevo y lints verde ahí.
        self.servir(1, ios="failure", build="failure")
        self.servir(2, ios="failure")
        self.servir(3)
        rc, out, err = self.correr(sha_n(1), sha_n(2), sha_n(3))
        self.assertEqual(rc, 0, err)
        t = self.tabla(out)
        self.assertEqual(t["lints"], sha_n(1))
        self.assertEqual(t["build"], sha_n(2))
        self.assertEqual(t["ios"], sha_n(3))
        self.api.solo_get(self)

    def test_un_job_skipped_no_es_base_AC_074_9(self):
        # AC-074.9. Bug: tomar un job `skipped` (verde en la UI) como «corrió»: ios no corrió en ese commit.
        self.servir(1, ios="skipped", cpp_tests_macos="skipped")
        self.servir(2)
        rc, out, err = self.correr(sha_n(1), sha_n(2))
        self.assertEqual(rc, 0, err)
        t = self.tabla(out)
        self.assertEqual((t["ios"], t["cpp-tests-macos"], t["lints"]), (sha_n(2), sha_n(2), sha_n(1)))

    def test_un_job_sin_terminar_no_es_base_AC_074_9(self):
        # AC-074.9. Bug: un job en curso (sin conclusión) tomado como verde.
        self.servir(1, ios=None)
        self.servir(2)
        rc, out, err = self.correr(sha_n(1), sha_n(2))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tabla(out)["ios"], sha_n(2))

    def test_lee_solo_el_ultimo_intento_filter_latest_AC_074_9(self):
        # AC-074.9 (D89). Bug: mirar todos los intentos: un success viejo tapa el failure del último intento.
        s1 = sha_n(1)
        self.api.poner(ep_runs(s1), {"total_count": 1, "workflow_runs": [run_d(id=901, sha=s1)]})
        self.api.poner(ep_jobs(901), {"total_count": 8, "jobs": ocho_jobs(sha=s1, run_id=901, ios="failure")})
        self.api.poner(ep_jobs(901).replace("filter=latest", "filter=all"),
                       {"total_count": 9, "jobs": ocho_jobs(sha=s1, run_id=901) + [job_d("ios", sha=s1, run_id=901)]})
        self.servir(2)
        rc, out, err = self.correr(s1, sha_n(2))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tabla(out)["ios"], sha_n(2))
        self.assertTrue(all("filter=latest" in a[-1] for a in self.api.llamadas() if "/jobs" in a[-1]), self.api.llamadas())

    def test_no_mira_la_conclusion_del_run_AC_074_9(self):
        # AC-074.9. Bug: el run en success (el check final) y el job de ios en failure: ios no es base.
        s1 = sha_n(1)
        servir_run(self.api, run_d(id=901, sha=s1, conclusion="success"), ocho_jobs(sha=s1, run_id=901, ios="failure"))
        self.servir(2)
        rc, out, err = self.correr(s1, sha_n(2))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tabla(out)["ios"], sha_n(2))

    def test_el_run_en_failure_con_el_job_en_success_si_es_base_AC_074_9(self):
        # AC-074.9. Bug: exigir el run entero verde: el job de lints corrió y terminó bien aunque otro job falló.
        s1 = sha_n(1)
        servir_run(self.api, run_d(id=901, sha=s1, conclusion="failure"), ocho_jobs(sha=s1, run_id=901, ios="failure"))
        rc, out, err = self.correr(s1)
        self.assertEqual(rc, 0, err)
        t = self.tabla(out)
        self.assertEqual((t["lints"], t["ios"]), (s1, "-"))

    def test_toma_el_run_de_mayor_run_number_AC_074_9(self):
        # AC-074.9. Bug: el primer run de la lista: un re-run completo (otro run_number) que falló no puede tapar al último.
        s1 = sha_n(1)
        self.api.poner(ep_runs(s1), {"total_count": 2, "workflow_runs": [run_d(id=901, numero=5, sha=s1), run_d(id=902, numero=9, sha=s1)]})
        self.api.poner(ep_jobs(901), {"total_count": 8, "jobs": ocho_jobs(sha=s1, run_id=901)})
        self.api.poner(ep_jobs(902), {"total_count": 8, "jobs": ocho_jobs(sha=s1, run_id=902, build="failure")})
        rc, out, err = self.correr(s1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tabla(out)["build"], "-")

    def test_un_run_de_otra_rama_o_evento_no_cuenta_AC_074_9(self):
        # AC-074.9. Bug: contar el run de un PR (o de otra rama) del mismo sha: sólo valen runs push de master.
        s1 = sha_n(1)
        self.api.poner(ep_runs(s1), {"total_count": 2, "workflow_runs": [
            run_d(id=901, numero=3, sha=s1, rama="otra"), run_d(id=902, numero=4, sha=s1, evento="pull_request")]})
        rc, out, err = self.correr(s1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(self.tabla(out).values()), {"-"})
        self.assertFalse([a for a in self.api.llamadas() if "/jobs" in a[-1]])

    def test_un_ancestro_sin_run_se_salta_AC_074_9(self):
        # AC-074.9. Bug: cortar en el primer ancestro sin run (un commit que el CI no corrió) y dar «sin base».
        self.api.poner(ep_runs(sha_n(1)), {"total_count": 0, "workflow_runs": []})
        self.servir(2)
        rc, out, err = self.correr(sha_n(1), sha_n(2))
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(self.tabla(out).values()), {sha_n(2)})

    def test_una_celda_repetida_en_el_run_no_es_base_AC_074_9(self):
        # AC-074.9. Bug: elegir una de dos entradas de la misma celda sin saber cuál vale.
        s1 = sha_n(1)
        servir_run(self.api, run_d(id=901, sha=s1), ocho_jobs(sha=s1, run_id=901) + [job_d("ios", "failure", sha=s1, run_id=901)])
        rc, out, err = self.correr(s1)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.tabla(out)["ios"], "-")

    def test_corta_al_tener_las_ocho_AC_074_9(self):
        # AC-074.9. Bug: leer los treinta ancestros aunque ya haya base para todas (30 runs, 60 lecturas).
        self.servir(1)
        rc, out, err = self.correr(*[sha_n(i) for i in range(1, 31)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(self.tabla(out).values()), {sha_n(1)})
        self.assertEqual(len(self.api.llamadas()), 2)

    def test_tope_de_treinta_ancestros_AC_074_9(self):
        # AC-074.9. Bug: sin tope, una historia larga sin verde lee cientos de runs.
        rc, out, err = self.correr(*[sha_n(i) for i in range(1, 32)])
        self.assertEqual((rc, out), (2, ""), err)
        self.assertEqual(self.api.llamadas(), [])
        self.servir(30)
        for i in range(1, 30):
            self.api.poner(ep_runs(sha_n(i)), {"total_count": 0, "workflow_runs": []})
        rc, out, err = self.correr(*[sha_n(i) for i in range(1, 31)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(set(self.tabla(out).values()), {sha_n(30)})

    def test_sin_base_en_el_tope_la_celda_sale_sin_sha_AC_074_9(self):
        # AC-074.9. Bug: inventar una base (el último ancestro) cuando ninguno corrió la celda.
        self.servir(1, ios="failure")
        self.servir(2, ios="failure")
        rc, out, err = self.correr(sha_n(1), sha_n(2))
        self.assertEqual(rc, 0, err)
        t = self.tabla(out)
        self.assertEqual((t["ios"], t["lints"]), ("-", sha_n(1)))

    def test_api_ilegible_es_error_sin_salida_AC_074_9(self):
        # AC-074.9. Bug: una lectura rota tomada como «sin base» (o peor, como una base).
        self.servir(1)
        self.api.poner(ep_runs(sha_n(2)), rc=1, stderr="gh: HTTP 502\n")
        rc, out, err = self.correr(sha_n(2), sha_n(1))
        self.assertEqual((rc, out), (3, ""), err)
        rc, out, err = self.correr(sha_n(3))
        self.assertEqual((rc, out), (3, ""), err)

    def test_un_job_de_otro_commit_es_error_AC_074_9(self):
        # AC-074.9. Bug: aceptar jobs de un commit que no es el pedido: la base sería de otro árbol.
        s1 = sha_n(1)
        servir_run(self.api, run_d(id=901, sha=s1), ocho_jobs(sha=sha_n(9), run_id=901))
        rc, out, err = self.correr(s1)
        self.assertEqual((rc, out), (3, ""), err)

    def test_un_sha_mal_formado_es_uso_incorrecto_AC_074_9(self):
        # AC-074.9. Bug: un argumento que no es un sha llega a la URL de la API.
        for malo in ("HEAD", "../x", sha_n(1)[:39], SHA_A.upper()):
            rc, out, _ = self.correr(malo)
            self.assertEqual((rc, out), (2, ""), malo)
        self.assertEqual(self.api.llamadas(), [])


def pr_d(numero, merged="2026-12-01T10:00:00Z", label="autorelease: pending", sha=SHA_A, base="master",
         head="release-please--branches--master", repo=REPO_API):
    return {"number": numero, "merged_at": merged, "merge_commit_sha": sha, "base": {"ref": base},
            "head": {"ref": head, "repo": {"full_name": repo} if repo else None}, "labels": [{"name": label}] if label else []}


class TestPrDeRelease(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)

    def correr(self):
        return cli_api(self.api, "pr-de-release")

    def servir(self, *prs, pagina=1):
        self.api.poner(ep_pulls(pagina), list(prs))

    def salida(self, out):
        d = dict(l.split("=", 1) for l in out.splitlines())
        return d

    def test_sin_ningun_pr_pending_es_sin_corte_con_rc_0(self):
        # AC-074.10. Bug: «sin corte» tomado por error (el workflow seguiría con un sha vacío) o por un tag a crear.
        self.servir(PULL_416, PULL_418)
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.salida(out), {"corte": "false"})
        self.api.solo_get(self)

    def test_un_pr_pending_mergeado_da_su_merge_commit_sha(self):
        # AC-074.10. Bug: tomar el head del PR o el HEAD de master en vez del commit de merge.
        self.servir(PULL_416, pr_d(500, sha=SHA_B), PULL_418)
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.salida(out), {"corte": "true", "sha": SHA_B, "pr": "500"})

    def test_pr_cerrado_sin_mergear_con_la_label_no_cuenta(self):
        # AC-074.10. Bug: contar los PR 139, 200 y 203 (cerrados sin mergear, con `autorelease: pending`): 0 cortes y no 3.
        self.servir(pr_d(139, merged=None), pr_d(200, merged=None), pr_d(203, merged=None), pr_d(500, sha=SHA_B))
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.salida(out)["pr"], "500")
        self.servir(pr_d(139, merged=None), pr_d(203, merged=None))
        rc, out, err = self.correr()
        self.assertEqual((rc, self.salida(out)), (0, {"corte": "false"}))

    def test_dos_pr_pending_mergeados_son_negativa_con_sus_numeros(self):
        # AC-074.10. Bug: tomar el último: dos cortes pendientes son una ambigüedad que decide un humano.
        self.servir(pr_d(500, sha=SHA_A), pr_d(501, sha=SHA_B))
        rc, out, err = self.correr()
        self.assertEqual(rc, 1)
        self.assertIn("500", err)
        self.assertIn("501", err)
        self.assertNotIn("corte=true", out)
        self.assertNotIn("sha=", out)

    def test_la_label_es_exacta(self):
        # AC-074.10. Bug: un contains: «autorelease: pending-algo» o con otra capitalización dispara un corte.
        for label in ("autorelease: pending ", "Autorelease: pending", "autorelease:pending", "autorelease: tagged",
                      "autorelease: pending-x", "pending"):
            self.servir(pr_d(500, label=label))
            rc, out, err = self.correr()
            self.assertEqual((rc, self.salida(out)), (0, {"corte": "false"}), label)

    def test_lee_todas_las_paginas_hasta_una_de_menos_de_100(self):
        # AC-074.10. Bug: leer sólo la primera página: con más de 100 PR cerrados el pending de la segunda no aparece.
        self.servir(*[pr_d(i, merged=None, label=None) for i in range(100)])
        self.servir(pr_d(500, sha=SHA_B), pagina=2)
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.salida(out)["pr"], "500")
        self.assertEqual(len([a for a in self.api.llamadas() if "pulls" in a[-1]]), 2)

    def test_un_pending_en_la_primera_pagina_y_otro_en_la_segunda_son_dos(self):
        # AC-074.10. Bug: cortar la lectura al primer encontrado.
        self.servir(pr_d(500, sha=SHA_A), *[pr_d(i, merged=None, label=None) for i in range(99)])
        self.servir(pr_d(501, sha=SHA_B), pagina=2)
        rc, out, err = self.correr()
        self.assertEqual(rc, 1)
        self.assertIn("501", err)

    def test_un_pr_con_datos_que_no_son_de_este_repo_o_de_release_please_es_negativa(self):
        # AC-074.10. Bug: tagear el commit de un PR de un fork o de otra base con la label puesta a mano.
        for malo in (pr_d(500, sha="no-es-un-sha"), pr_d(500, sha=None), pr_d(500, sha=SHA_A.upper()), pr_d(500, base="otra"),
                     pr_d(500, head="mi-rama"), pr_d(500, repo="otro/repo"), pr_d(500, repo=None)):
            self.servir(malo)
            rc, out, err = self.correr()
            self.assertEqual(rc, 1, malo)
            self.assertNotIn("corte=true", out)

    def test_cualquier_lectura_rota_es_negativa_sin_salida(self):
        # AC-074.10. Bug: una lectura rota tomada por «sin corte»: el release del día no se corta y nadie lo sabe.
        casos = [dict(rc=1, stderr="gh: Forbidden (HTTP 403)\n"), dict(crudo="{roto"), dict(crudo="{}"),
                 {"cuerpo": [{"number": 1}]}, {"cuerpo": ["x"]}, {"cuerpo": [dict(pr_d(5), labels=None)]},
                 {"cuerpo": [dict(pr_d(5), merged_at=5)]}, {"cuerpo": [{"number": "x", "merged_at": None, "labels": []}]}]
        for caso in casos:
            self.api = Api(self)
            self.api.tabla[clave_api(ep_pulls(1))] = caso
            rc, out, err = self.correr()
            self.assertEqual(rc, 1, caso)
            self.assertEqual(out, "", caso)
            self.assertNotIn("Traceback", err)

    def test_la_segunda_pagina_que_falla_es_negativa(self):
        # AC-074.10. Bug: un paginado a medias tomado por completo.
        self.servir(*[pr_d(i, merged=None, label=None) for i in range(100)])
        self.api.poner(ep_pulls(2), rc=1, stderr="gh: Forbidden (HTTP 403)\n")
        rc, out, _ = self.correr()
        self.assertEqual((rc, out), (1, ""))

    def test_sin_el_repo_en_el_entorno_es_negativa(self):
        # AC-074.10. Bug: adivinar el repo (de un remoto o de `gh repo view`) y consultar otro.
        self.servir()
        for malo in ("no es un repo", "", "a/b/c", "../x", "dueño/repo con espacio"):
            rc, out, _ = cli_api(self.api, "pr-de-release", env={"GITHUB_REPOSITORY": malo})
            self.assertEqual((rc, out), (1, ""), malo)
        self.assertEqual(self.api.llamadas(), [])

    def test_la_salida_es_apta_para_github_output(self):
        # AC-074.10. Bug: un valor con salto de línea inyecta otra clave en $GITHUB_OUTPUT.
        self.servir(pr_d(500, sha=SHA_B))
        _, out, _ = self.correr()
        for l in out.splitlines():
            self.assertRegex(l, r"^(corte=(true|false)|sha=[0-9a-f]{40}|pr=[0-9]+)$")


class TestTagApunta(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)
        self.r = Repo(self)
        self.r.escribir("gradle.properties", "group=x\nversion=2.29.0\n")
        self.r.commit("version")
        self.s = self.r.git("rev-parse", "HEAD").strip()

    def correr(self, tag="v2.29.0", sha=None):
        return cli_api(self.api, "tag-apunta", "--tag=" + tag, "--sha=" + (sha or self.s), cwd=self.r.d)

    def ref_liviana(self, tag, sha):
        self.api.poner(ep_tag(tag), {"ref": "refs/tags/" + tag, "object": {"type": "commit", "sha": sha}})

    def test_un_tag_liviano_sobre_S_con_la_version_del_gradle_pasa(self):
        # AC-074.10. Bug: el caso feliz del corte: sin él nunca se llega al PR.
        self.ref_liviana("v2.29.0", self.s)
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.api.solo_get(self)

    def test_un_tag_anotado_se_dereferencia_hasta_el_commit(self):
        # AC-074.10. Bug: comparar el sha del objeto tag con S: un tag anotado correcto sería «otro sha».
        obj = "ef" * 20
        self.api.poner(ep_tag("v2.29.0"), {"ref": "refs/tags/v2.29.0", "object": {"type": "tag", "sha": obj}})
        self.api.poner(ep_tag_obj(obj), {"sha": obj, "object": {"type": "commit", "sha": self.s}})
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)
        self.api.poner(ep_tag_obj(obj), {"sha": obj, "object": {"type": "commit", "sha": SHA_B}})
        self.assertEqual(self.correr()[0], 1)

    def test_un_tag_en_otro_sha_es_negativa_con_los_comandos_para_borrarlo(self):
        # AC-074.10. Bug: no comparar el sha: se publicaría lo que otro commit probó. La salida es borrar tag y release.
        self.ref_liviana("v2.29.0", SHA_B)
        rc, out, err = self.correr()
        self.assertEqual(rc, 1)
        self.assertIn("gh release delete v2.29.0", err)
        self.assertIn("git push origin :refs/tags/v2.29.0", err)
        self.assertIn(self.s[:12], err)

    def test_el_tag_tiene_que_ser_v_mas_la_version_del_gradle_de_S(self):
        # AC-074.10. Bug: tagear 2.30.0 sobre un commit que dice 2.29.0.
        self.ref_liviana("v2.30.0", self.s)
        rc, _, err = self.correr(tag="v2.30.0")
        self.assertEqual(rc, 1)
        self.assertIn("2.29.0", err)

    def test_la_version_sale_de_S_aunque_el_checkout_sea_otro_commit(self):
        # AC-074.10. Bug: leer el gradle.properties del disco cuando el cwd no es S.
        self.r.escribir("gradle.properties", "version=9.9.9\n")
        self.r.commit("otra version")
        self.ref_liviana("v2.29.0", self.s)
        rc, _, err = self.correr()
        self.assertEqual(rc, 0, err)

    def test_una_respuesta_por_prefijo_o_de_otro_ref_no_vale(self):
        # AC-074.10. Bug: la API puede devolver una lista por prefijo (v2.29 -> v2.29.0, v2.29.1): se toma el primero.
        self.api.poner(ep_tag("v2.29.0"), [{"ref": "refs/tags/v2.29.0", "object": {"type": "commit", "sha": self.s}}])
        self.assertEqual(self.correr()[0], 1)
        self.api.poner(ep_tag("v2.29.0"), {"ref": "refs/tags/v2.29.0-rc1", "object": {"type": "commit", "sha": self.s}})
        self.assertEqual(self.correr()[0], 1)

    def test_api_rota_o_tag_inexistente_es_negativa(self):
        # AC-074.10. Bug: un 404 o un 403 leídos como «no hay nada que comparar».
        for caso in (dict(rc=1, stderr="gh: Not Found (HTTP 404)\n"), dict(crudo="{roto"), {"cuerpo": {"object": 1}},
                     {"cuerpo": {"ref": "refs/tags/v2.29.0", "object": {"type": "blob", "sha": self.s}}},
                     {"cuerpo": {"ref": "refs/tags/v2.29.0", "object": {"type": "commit", "sha": "x"}}}):
            self.api = Api(self)
            self.api.tabla[clave_api(ep_tag("v2.29.0"))] = caso
            rc, _, err = self.correr()
            self.assertEqual(rc, 1, caso)
            self.assertNotIn("Traceback", err)

    def test_un_nombre_de_tag_que_no_es_v_version_es_uso_incorrecto(self):
        # AC-074.10. Bug: un tag con `..`, espacios o un guion inicial llega a la URL de la API.
        for malo in ("2.29.0", "v", "v2.29.0/../x", "v2 29", "--help", "refs/tags/v2.29.0", ""):
            rc, _, err = self.correr(tag=malo)
            self.assertEqual(rc, 2, malo)
            self.assertEqual(self.api.llamadas(), [])


class TestEsperaCi(unittest.TestCase):
    def setUp(self):
        self.api = Api(self)
        self.dir = os.path.join(self.api.tmp, "scripts")
        os.makedirs(self.dir)
        shutil.copy(ESPERA, os.path.join(self.dir, "wait-for-ci.sh"))
        shutil.copy(SCRIPT, os.path.join(self.dir, "gate-attestation.py"))
        self.salida = os.path.join(self.api.tmp, "jobs.json")

    def correr(self, techo="60", env=None, args=None):
        e = self.api.env(WAIT_CEILING_SECONDS=techo, WAIT_INTERVAL_SECONDS="0", **(env or {}))
        a = args if args is not None else [SHA_A, self.salida]
        p = subprocess.run(["bash", os.path.join(self.dir, "wait-for-ci.sh")] + a, env=e, capture_output=True, text=True,
                           timeout=40, cwd=self.api.tmp)
        return p.returncode, p.stdout, p.stderr

    def test_espera_y_sale_0_cuando_el_run_termina_dejando_el_json(self):
        # AC-074.11. Bug: el bucle no reintenta un «todavía no» o no deja el archivo que lee `probada`.
        self.api.secuencia(ep_runs(SHA_A), {"total_count": 0, "workflow_runs": []},
                           {"total_count": 1, "workflow_runs": [run_d()]})
        self.api.poner(ep_jobs(900), {"total_count": 8, "jobs": ocho_jobs()})
        rc, out, err = self.correr()
        self.assertEqual(rc, 0, out + err)
        with open(self.salida, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["sha"], SHA_A)
        self.api.solo_get(self)

    def test_techo_vencido_es_negativa_que_nombra_la_celda_y_la_salida(self):
        # AC-074.11. Bug: un techo que vence sin decir qué faltaba ni cómo salir (cancelar o relanzar el job).
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs(cpp_tests_macos=None))
        rc, out, err = self.correr(techo="0")
        self.assertEqual(rc, 1)
        self.assertIn("cpp-tests-macos", err)
        self.assertIn("gh run cancel 900", err)
        self.assertIn("gh run rerun 900", err)
        self.assertFalse(os.path.exists(self.salida))

    def test_una_negativa_definitiva_sale_1_sin_seguir_esperando(self):
        # AC-074.11. Bug: reintentar hasta el techo con una celda de Linux ya en failure.
        servir_run(self.api, run_d(status="in_progress", conclusion=None), ocho_jobs(cpp_tests_asan="failure"))
        rc, out, err = self.correr(techo="5")
        self.assertEqual(rc, 1)
        self.assertIn("cpp-tests-asan", err)
        self.assertEqual(len([a for a in self.api.llamadas() if "/jobs" in a[-1]]), 1)

    def test_un_rc_desconocido_es_negativa_y_no_reintento(self):
        # AC-074.11. Bug: `*) sleep` ante un traceback (rc 3) o un 1: se espera 45 min un script roto.
        for rc_falso in ("1", "2", "3", "7", "139"):
            marca = os.path.join(self.api.tmp, "n-" + rc_falso)
            with open(os.path.join(self.dir, "gate-attestation.py"), "w") as f:
                f.write("import sys\nopen(%r, 'a').write('x')\nsys.exit(%s)\n" % (marca, rc_falso))
            rc, out, err = self.correr(techo="5")
            self.assertEqual(rc, 1, rc_falso)
            with open(marca) as f:
                self.assertEqual(f.read(), "x", rc_falso)

    def test_el_workflow_no_se_cambia_por_variable_de_entorno(self):
        # AC-074.11. Bug (D73): CI_WORKFLOW_FILE apunta la espera a otro workflow.
        servir_run(self.api, run_d(), ocho_jobs())
        rc, out, err = self.correr(env={"CI_WORKFLOW_FILE": "otro.yml"})
        self.assertEqual(rc, 0, out + err)
        for args in self.api.llamadas():
            self.assertNotIn("otro.yml", args[-1])

    def test_sin_argumentos_es_uso_incorrecto(self):
        # AC-074.11. Bug: esperar sin saber qué sha ni dónde dejar el JSON.
        self.assertNotEqual(self.correr(args=[])[0], 0)
        self.assertNotEqual(self.correr(args=[SHA_A])[0], 0)
        self.assertEqual(self.api.llamadas(), [])


# ============================================================================
# REQ-074 S4, 4.7 y 4.8: las negativas con sus comandos, la fixture de release completa, el ensayo sobre 2.28.0
# y la salida de punta a punta contra un remoto bare (los comandos que imprime la negativa se EJECUTAN).
# ============================================================================
GATE_STUB = r'''#!/usr/bin/env bash
# gate.sh de mentira: escribe una atestacion valida con `registrar`, como lo haria el real tras un verde.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 - <<'PY'
import json, os, subprocess, sys, tempfile
def run(*a):
    return subprocess.run(a, check=True, capture_output=True, text=True).stdout
digs = dict(l.split("\t") for l in run("python3", "scripts/gate-attestation.py", "digest").splitlines())
pins = {k: v for k, v in json.load(open(".github/toolchain-pins.json")).items() if not k.startswith("_")}
sf3 = json.loads(run("python3", "scripts/gate-attestation.py", "sf3"))
celdas = {c: {"resultado": "verde", "segundos": 1, "versiones": pins} for c in digs}
celdas["cpp-tests-macos"]["extra"] = {"tests": 10, "salteados_por_recurso": 2, "salteados_otros": 0, "sf3": sf3}
corrida = {"arranque": {"digests": digs}, "celdas": celdas}
fd, ruta = tempfile.mkstemp()
with os.fdopen(fd, "w") as f:
    json.dump(corrida, f)
doc = run("python3", "scripts/gate-attestation.py", "registrar", "--corrida", ruta)
os.unlink(ruta)
with open(".github/local-gate.json", "w") as f:
    f.write(doc)
PY
'''
GH_LOG = r'''#!/bin/sh
printf '%s\n' "$*" >> "$GH_LOG"
'''


def con_sha(jobs, s, run_id=900):
    return [dict(j, head_sha=s, run_id=run_id) for j in jobs]


def comandos_de(err):
    """Los comandos del bloque «Para atestar» de la negativa, tal cual salieron (sin el sangrado)."""
    out, dentro = [], False
    for l in err.splitlines():
        if l.startswith("Para atestar"):
            dentro = True
        elif dentro and not l.strip():
            break
        elif dentro and l.startswith("    "):
            out.append(l[4:])
    return out


class TestNegativas(unittest.TestCase):
    def sin_prueba(self, **kw):
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        return r, s

    def test_celda_local_sin_prueba_trae_celda_motivo_y_los_comandos_exactos(self):
        # AC-074.11. Bug: una negativa que dice «falta algo» sin celda ni comandos: nadie sabe cómo salir (D79).
        r, s = self.sin_prueba()
        rc, out, err = r.probada("--tag=v2.29.0")
        self.assertEqual(rc, 1)
        for c in LOCALES:
            self.assertIn("- %s: " % c, err)
        cmds = comandos_de(err)
        s12 = s[:12]
        self.assertEqual(cmds, [
            "git fetch origin",
            'git worktree add --detach "../atestacion-%s" %s' % (s12, s),
            'cd "../atestacion-%s"' % s12,
            'cp "$(git rev-parse --git-common-dir)/../local.properties" .',
            "WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend",
            "git add .github/local-gate.json",
            'git commit -m "ci: atestacion de %s"' % s12,
            "git push origin HEAD:refs/heads/atestacion/%s" % s,
            "gh workflow run publish.yml --ref v2.29.0"])
        self.assertIn("local.properties", err)

    def test_el_local_gate_de_S_ilegible_trae_los_comandos_y_saca_el_archivo_antes_del_gate(self):
        # AC-074.11. Bug: «arreglá la lectura» de un commit inmutable, sin comandos de atestar.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        s = r.aparte(s, {ATESTACION: "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> x\n"})
        r.suelto(s)
        r.master(s)
        rc, out, err = r.probada("--tag=v2.29.0", sha=s, jobs=r.archivo_jobs(sha=s))
        self.assertEqual(rc, 1)
        cmds = comandos_de(err)
        self.assertTrue(cmds, err)
        i = cmds.index("git rm -q .github/local-gate.json")
        self.assertEqual(cmds[i + 1], 'git commit -m "ci: saca la atestacion ilegible de %s"' % s[:12])
        self.assertEqual(cmds[i + 2], "WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend")
        self.assertNotIn("arreglá la lectura", err)

    def test_master_ilegible_con_S_sin_prueba_trae_los_comandos_sin_sacar_nada_y_dice_que_se_arregla_aparte(self):
        # AC-074.11. Bug: la celda quedaba en sólo «ilegible»: la negativa remitía a comandos «de arriba» que no existían.
        r, s = self.sin_prueba()
        r.master(r.aparte(s, {ATESTACION: "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> x\n"}))
        rc, out, err = r.probada("--tag=v2.29.0")
        self.assertEqual(rc, 1)
        cmds = comandos_de(err)
        self.assertIn("WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend", cmds)
        self.assertEqual(cmds[-1], "gh workflow run publish.yml --ref v2.29.0")
        self.assertNotIn("git rm -q .github/local-gate.json", cmds)
        self.assertNotIn("git push origin --delete atestacion/%s" % s, cmds)
        self.assertIn("se arregla en master, aparte", err)
        self.assertNotIn("--unshallow", err)
        for c in LOCALES:
            self.assertEqual(r.filas(out)[c]["clase"], "atestar+ilegible")

    def test_rama_ilegible_con_S_sin_prueba_empieza_por_borrarla_y_el_pie_remite_a_esos_comandos(self):
        # AC-074.11. Bug: «se borra y se rehace (arriba)» sin comandos arriba.
        r, s = self.sin_prueba()
        r.rama_att(s, r.aparte(s, {ATESTACION: "{roto"}))
        _, _, err = r.probada()
        cmds = comandos_de(err)
        self.assertEqual(cmds[0], "git push origin --delete atestacion/%s" % s)
        self.assertIn("bash scripts/gate.sh --no-amend", "\n".join(cmds))
        self.assertIn("el primero la borra", err)

    def test_con_la_rama_valida_no_se_saca_nada_aunque_el_arbol_de_S_este_roto(self):
        # AC-074.11. Bug: borrar de la punta de la rama lo que ya sirve (el gate corre desde su punta).
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        s = r.aparte(s, {ATESTACION: "{roto"})
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(r.doc_valido(("build",)))}))
        r.suelto(s)
        r.master(s)
        _, _, err = r.probada(sha=s, jobs=r.archivo_jobs(sha=s))
        self.assertNotIn("git rm -q .github/local-gate.json", comandos_de(err))

    def test_sin_el_de_S_roto_no_hay_git_rm(self):
        # AC-074.11. Bug: sacar un archivo que no existe y hacer fallar los comandos.
        r, s = self.sin_prueba()
        _, _, err = r.probada()
        self.assertNotIn("git rm -q .github/local-gate.json", comandos_de(err))

    def test_sin_tag_el_redisparo_es_el_corte(self):
        # AC-074.10. Bug: mandar a publicar un tag que todavía no existe (el corte no crea el tag si no está probado).
        r, s = self.sin_prueba()
        _, _, err = r.probada()
        self.assertEqual(comandos_de(err)[-1], "gh workflow run release-please.yml")

    def test_rama_valida_pero_incompleta_el_worktree_parte_de_su_punta(self):
        # AC-074.11. Bug: empezar de cero y pisar con un push lo que otro ya atestó (el push no sería fast-forward).
        r, s = self.sin_prueba()
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(r.doc_valido(("build",)))}))
        _, _, err = r.probada()
        cmds = comandos_de(err)
        self.assertIn('git worktree add --detach "../atestacion-%s" origin/atestacion/%s' % (s[:12], s), cmds)
        self.assertNotIn("git push origin --delete atestacion/%s" % s, cmds)

    def test_rama_que_existe_y_no_es_valida_empieza_por_borrarla(self):
        # AC-074.11. Bug: un push a una rama inválida que no la arregla: seguiría negando con otro motivo.
        r, s = self.sin_prueba()
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(), "docs/guia.md": "otra\n"}))
        _, _, err = r.probada()
        cmds = comandos_de(err)
        self.assertEqual(cmds[0], "git push origin --delete atestacion/%s" % s)
        self.assertIn('git worktree add --detach "../atestacion-%s" %s' % (s[:12], s), cmds)

    def test_linux_skipped_o_ausente_no_promete_rerun_y_dice_que_la_salida_es_otra_version(self):
        # AC-074.11. Bug: `--failed` sobre un job skipped lo rechaza GitHub (no hay fallidos) y relanzar el run entero no
        # sirve si el skip viene de `changes` con code=false: la salida es un commit nuevo, no un rerun.
        r = RepoRel(self)
        r.escenario()
        jobs = jobs_ok(cpp_tests="failure", cpp_tests_tsan="skipped", cpp_tests_asan=ABSENTE)
        rc, out, err = r.probada(jobs=r.archivo_jobs(run_id=4242, jobs=jobs))
        self.assertEqual(rc, 1)
        self.assertIn("    gh run rerun 4242 --failed", err.splitlines())
        self.assertNotIn("    gh run rerun 4242", err.splitlines())
        self.assertEqual(err.count("rerun"), 1, err)
        self.assertIn("los que fallaron o se cancelaron (cpp-tests):", err)
        self.assertIn("cpp-tests-asan, cpp-tests-tsan: ese commit no corrió esa celda en el CI", err)
        self.assertIn("la salida es un commit nuevo, otra versión", err)
        for c in ("cpp-tests", "cpp-tests-tsan", "cpp-tests-asan"):
            self.assertIn("- %s: " % c, err)
        self.assertEqual(comandos_de(err), [])

    def test_linux_skipped_con_un_job_fallido_en_el_run_propone_el_rerun_de_lo_fallido(self):
        # AC-074.11. Bug: `needs: changes` con `changes` en failure deja las tres de Linux skipped y «otra versión» las condena.
        r = RepoRel(self)
        r.escenario()
        jobs = jobs_ok(cpp_tests="skipped", cpp_tests_tsan="skipped", cpp_tests_asan="skipped")
        rc, out, err = r.probada(jobs=r.archivo_jobs(run_id=4242, jobs=jobs, hay_fallido=True))
        self.assertEqual(rc, 1)
        self.assertIn("    gh run rerun 4242 --failed", err.splitlines())
        self.assertEqual(err.count("rerun"), 1, err)
        self.assertNotIn("otra versión", err)
        self.assertIn("y después volvé a disparar el workflow.", err)
        self.assertEqual(comandos_de(err), [])
        self.assertTrue(all(not f["ok"] for c, f in r.filas(out).items() if c in ("cpp-tests", "cpp-tests-asan", "cpp-tests-tsan")))
        # Con una celda propia en failure y las otras skipped, un solo rerun las cubre a todas.
        jobs = jobs_ok(cpp_tests="failure", cpp_tests_tsan="skipped", cpp_tests_asan="skipped")
        rc, out, err = r.probada(jobs=r.archivo_jobs(run_id=4242, jobs=jobs, hay_fallido=True))
        self.assertEqual(rc, 1)
        self.assertEqual(err.count("rerun"), 1, err)
        self.assertIn("el mismo comando los relanza", err)

    def test_hay_fallido_no_booleano_es_una_entrada_invalida_y_no_cambia_el_rc(self):
        # AC-074.11. Bug: aceptar cualquier cosa en el campo nuevo del JSON de jobs.
        r = RepoRel(self)
        r.escenario()
        for malo in ("true", 1, [], None):
            rc, out, err = r.probada(jobs=r.archivo_jobs(
                crudo=json.dumps({"sha": r.sha(), "run_id": 1, "jobs": jobs_ok(), "hay_fallido": malo})))
            self.assertEqual(rc, 1, malo)
            self.assertIn("hay_fallido", err)
        rc, out, err = r.probada(jobs=r.archivo_jobs(hay_fallido=True))
        self.assertEqual(rc, 0, err)

    def test_linux_sin_ningun_fallido_no_trae_rerun_ni_el_redisparo(self):
        # AC-074.11. Bug: «volvé a disparar el workflow» tras una salida que no es un rerun.
        r = RepoRel(self)
        r.escenario()
        jobs = jobs_ok(cpp_tests_tsan="skipped", cpp_tests_asan=ABSENTE)
        rc, out, err = r.probada(jobs=r.archivo_jobs(run_id=4242, jobs=jobs))
        self.assertEqual(rc, 1)
        self.assertNotIn("rerun", err)
        self.assertNotIn("volvé a disparar el workflow", err)
        self.assertIn("commit nuevo", err)

    def test_un_commit_sin_el_gate_por_celda_no_tiene_salida(self):
        # AC-074.11. Bug: prometer comandos que no pueden funcionar sobre un commit anterior a REQ-074.
        r = RepoRel(self)
        r.commit("x")
        r.git("rm", "-q", "-f", "scripts/affected-gates.py")
        r.commit("viejo")
        r.suelto()
        r.master()
        copia = os.path.join(r.raiz, "confiable")
        os.makedirs(copia)
        shutil.copy(SCRIPT, os.path.join(copia, "gate-attestation.py"))
        _, _, err = r.probada(script=os.path.join(copia, "gate-attestation.py"))
        self.assertEqual(comandos_de(err), [])
        self.assertIn("no tiene salida", err)
        self.assertNotIn("gate.sh", err)

    def test_nada_ajeno_sin_sanear_en_la_salida_ni_en_el_resumen(self):
        # AC-074.11. Bug: el contenido de la rama es dato: una versión con `@usuario`, HTML o un salto de línea llegaría al log y al resumen.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        malo = "x\n@evil <b>hola</b> `rm -rf` ::error::"
        e = r.entrada("ios")
        v = dict(e["versiones"], xcode=malo)
        d = r.doc_valido(("build", "windows-cross", MACOS))
        d["celdas"]["ios"] = r.entrada("ios", versiones=v)
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto(d)}))
        resumen = os.path.join(r.raiz, "resumen.md")
        rc, out, err = r.probada("--resumen", resumen)
        self.assertEqual(rc, 1)
        with open(resumen, encoding="utf-8") as f:
            md = f.read()
        for texto in (out, err, md):
            for veneno in ("@evil", "<b>", "`rm", "::"):
                self.assertNotIn(veneno, texto)
        for l in out.splitlines():
            self.assertEqual(l.count("\t"), 4, l)
        self.assertIn("| ios | NO |", md)
        self.assertIn("```", md)

    def test_el_resumen_trae_las_ocho_filas_y_los_comandos(self):
        # AC-074.11. Bug: negar sólo en el log: quien mira el run de Actions no ve qué hacer.
        r, s = self.sin_prueba()
        resumen = os.path.join(r.raiz, "resumen.md")
        r.probada("--tag=v2.29.0", "--resumen", resumen)
        with open(resumen, encoding="utf-8") as f:
            md = f.read()
        for c in OCHO:
            self.assertIn("| %s |" % c, md)
        self.assertIn("git push origin HEAD:refs/heads/atestacion/%s" % s, md)
        self.assertIn("gh workflow run publish.yml --ref v2.29.0", md)

    def test_un_tag_que_no_es_v_version_es_uso_incorrecto_y_no_llega_a_los_comandos(self):
        # AC-074.11. Bug: un tag con comillas o `;` interpolado en los comandos que el usuario va a copiar.
        r, s = self.sin_prueba()
        for malo in ("v1; rm -rf ~", "v1$(x)", "main", "v1 2", ""):
            rc, out, err = r.probada("--tag=" + malo)
            self.assertEqual(rc, 2, malo)


class TestEnsayoDeRelease(unittest.TestCase):
    """4.8: cadena entera jobs-del-run -> probada sobre respuestas grabadas, sin red."""

    def encadenar(self, r, jobs_api, run, s, tag=None, rc_esperado=None):
        api = Api(self)
        run = dict(run, head_sha=s)
        servir_run(api, run, con_sha(jobs_api, s, run["id"]))
        salida = os.path.join(api.tmp, "jobs.json")
        rc, _, err = cli_api(api, "jobs-del-run", "--sha=" + s, "--salida", salida)
        self.assertEqual(rc, 0, err)
        with open(salida, encoding="utf-8") as f:
            return r.probada(jobs=salida)

    def release(self, doc_celdas=LOCALES):
        r = RepoRel(self)
        r.escribir("gradle.properties", "version=2.29.0\n")
        r.git("add", "-A")
        r.doc(r.doc_valido(doc_celdas))
        r.commit("release 2.29.0")
        r.suelto()
        r.master()
        return r, r.sha()

    def test_una_release_completa_pasa(self):
        # AC-074.10. Bug: el caso feliz de punta a punta (run grabado de 8 celdas + atestación del árbol): sin él nunca hay release.
        r, s = self.release()
        rc, out, err = self.encadenar(r, JOBS_COMPLETO, RUN_COMPLETO, s)
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(r.filas(out)), sorted(OCHO))

    def test_falta_cada_una_de_las_ocho_y_se_niega_nombrandola(self):
        # AC-074.10. Bug: una celda que no se mira: el release sale con una sin probar (una fixture por celda).
        for c in OCHO:
            if c in LINUX:
                r, s = self.release()
                jobs = [j for j in JOBS_COMPLETO if j["name"] != c]
            else:
                r, s = self.release(tuple(x for x in LOCALES if x != c))
                jobs = JOBS_COMPLETO
            rc, out, err = self.encadenar(r, jobs, RUN_COMPLETO, s)
            self.assertEqual(rc, 1, c)
            self.assertEqual([x for x, f in r.filas(out).items() if not f["ok"]], [c])
            self.assertIn("- %s: " % c, err)

    def test_2_28_0_se_niega_nombrando_lo_que_le_falta(self):
        # AC-074.11. Bug (D76): el ensayo sobre el último release real: sin lints ni windows-cross y sin gate por celda.
        r = RepoRel(self)
        r.commit("x")
        r.git("rm", "-q", "-f", "scripts/affected-gates.py", "scripts/gate-attestation.py")
        r.commit("2.28.0: un árbol sin el gate por celda")
        r.suelto()
        r.master()
        s = r.sha()
        copia = os.path.join(r.raiz, "confiable")
        os.makedirs(copia)
        shutil.copy(SCRIPT, os.path.join(copia, "gate-attestation.py"))
        api = Api(self)
        servir_run(api, RUN_2_28_0, JOBS_2_28_0)
        salida = os.path.join(api.tmp, "jobs.json")
        rc, _, err = cli_api(api, "jobs-del-run", "--sha=" + RUN_2_28_0["head_sha"], "--salida", salida)
        self.assertEqual(rc, 0, err)
        with open(salida, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(sorted(doc["jobs"]), sorted(c for c in OCHO if c not in ("lints", "windows-cross")))
        doc["sha"] = s  # el árbol de la fixture es sintético: lo real es el contenido del run
        with open(salida, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        rc, out, err = r.probada(jobs=salida, script=os.path.join(copia, "gate-attestation.py"))
        self.assertEqual(rc, 1)
        filas = r.filas(out)
        self.assertEqual(sorted(filas), sorted(OCHO))
        self.assertTrue(all(not f["ok"] for f in filas.values()))
        self.assertIn("otra versión", err)

    def test_2_28_0_con_el_gate_por_celda_nombraria_las_dos_de_linux_ausentes(self):
        # AC-074.11. Bug: que lints y windows-cross ausentes del run figuren como «nada falló» en un árbol que sí tiene el gate.
        r, s = self.release()
        api = Api(self)
        servir_run(api, RUN_2_28_0, JOBS_2_28_0)
        salida = os.path.join(api.tmp, "jobs.json")
        self.assertEqual(cli_api(api, "jobs-del-run", "--sha=" + RUN_2_28_0["head_sha"], "--salida", salida)[0], 0)
        with open(salida, encoding="utf-8") as f:
            doc = json.load(f)
        doc["sha"] = s
        with open(salida, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        rc, out, err = r.probada(jobs=salida)
        self.assertEqual(rc, 1)
        self.assertEqual([c for c, f in r.filas(out).items() if not f["ok"]], ["lints"])


class TestSalidaDePuntaAPunta(unittest.TestCase):
    """4.7: tag sin prueba -> negativa -> ejecutar LITERALMENTE los comandos impresos -> vuelve a correr y pasa."""

    def montar(self, local_gate_roto=False):
        r = RepoRel(self)
        r.escribir("gradle.properties", "version=2.29.0\n")
        if local_gate_roto:
            r.escribir(ATESTACION, "<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> otra\n")
        r.escribir(".gitignore", "local.properties\n")
        r.escribir("scripts/gate.sh", GATE_STUB)
        os.chmod(os.path.join(r.d, "scripts", "gate.sh"), 0o755)
        r.commit("release 2.29.0")
        s = r.sha()
        remoto = os.path.join(r.raiz, "remoto.git")
        _git(r.raiz, "clone", "-q", "--bare", r.d, remoto)
        clon = os.path.join(r.raiz, "clon")
        _git(r.raiz, "clone", "-q", remoto, clon)
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
            _git(clon, "config", k, v)
        _git(clon, "checkout", "-q", "--detach", s)
        with open(os.path.join(clon, "local.properties"), "w") as f:
            f.write("sdk.dir=/nada\n")
        bin = os.path.join(r.raiz, "bin")
        os.makedirs(bin)
        self.gh_log = os.path.join(r.raiz, "gh.log")
        with open(os.path.join(bin, "gh"), "w") as f:
            f.write(GH_LOG)
        os.chmod(os.path.join(bin, "gh"), 0o755)
        sf3 = os.path.join(r.raiz, "GeneralUser_GS.sf3")
        with open(sf3, "wb") as f:
            f.write(b"un sf3 de mentira")
        self.bin, self.sf3 = bin, sf3
        sombra = RepoRel(self)
        sombra.d = clon
        sombra.raiz = r.raiz
        return r, sombra, clon, s

    def probar(self, sombra, clon, s, esperado):
        rc, out, err = sombra.probada("--tag=v2.29.0", sha=s, jobs=sombra.archivo_jobs(sha=s))
        self.assertEqual(rc, esperado, out + err)
        return out, err

    def seguir_los_comandos(self, clon, err):
        cmds = comandos_de(err)
        self.assertTrue(cmds, err)
        script = "\n".join(cmds).replace("<ruta al .sf3>", self.sf3)
        env = _env({"PATH": self.bin + os.pathsep + os.environ["PATH"], "GH_LOG": self.gh_log})
        p = subprocess.run(["bash", "-ec", script], cwd=clon, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, "los comandos impresos fallaron:\n%s\n%s\n%s" % (script, p.stdout, p.stderr))

    def test_tag_sin_prueba_negativa_comandos_y_vuelve_a_pasar(self):
        # AC-074.11. Bug (4.7): comandos que se ven bien y no funcionan: la salida documentada tiene que andar tal cual.
        r, sombra, clon, s = self.montar()
        _, err = self.probar(sombra, clon, s, 1)
        self.seguir_los_comandos(clon, err)
        _git(clon, "fetch", "-q", "origin")
        with open(self.gh_log) as f:
            self.assertIn("workflow run publish.yml --ref v2.29.0", f.read())
        out, err = self.probar(sombra, clon, s, 0)
        self.assertIn("atestacion/" + s[:12], out)
        self.assertEqual(_git(clon, "rev-parse", "--verify", "refs/remotes/origin/atestacion/" + s).strip(),
                         _git(os.path.join(clon, "..", "atestacion-" + s[:12]), "rev-parse", "HEAD").strip())

    def test_local_gate_de_S_ilegible_se_saca_con_los_comandos_impresos_y_pasa(self):
        # AC-074.11. Bug: la negativa pedía «arreglar la lectura» de un commit inmutable y, además, `registrar` (que el
        # gate llama) se negaba con el archivo roto: seguir los comandos no habría funcionado.
        r, sombra, clon, s = self.montar(local_gate_roto=True)
        _, err = self.probar(sombra, clon, s, 1)
        env = _env({"PATH": self.bin + os.pathsep + os.environ["PATH"], "GH_LOG": self.gh_log})
        previo = subprocess.run(["bash", "scripts/gate.sh", "--no-amend"], cwd=clon, env=env, capture_output=True, text=True)
        self.assertNotEqual(previo.returncode, 0, "el stub no pasa por `registrar`: no prueba nada")
        self.assertIn("registrar", previo.stderr)
        self.seguir_los_comandos(clon, err)
        _git(clon, "fetch", "-q", "origin")
        self.probar(sombra, clon, s, 0)

    def test_master_ilegible_y_S_sin_archivo_ni_rama_se_atesta_con_los_comandos_impresos_y_pasa(self):
        # AC-074.11. Bug: con el local-gate.json de origin/master roto la negativa no traía comandos de atestar: sin salida.
        r, sombra, clon, s = self.montar()
        _git(clon, "checkout", "-q", "-b", "rota")
        with open(os.path.join(clon, ATESTACION), "w") as f:
            f.write("<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> otra\n")
        _git(clon, "add", ATESTACION)
        _git(clon, "commit", "-q", "-m", "master con el local-gate roto")
        _git(clon, "push", "-q", "origin", "HEAD:refs/heads/master")
        _git(clon, "checkout", "-q", "--detach", s)
        _git(clon, "fetch", "-q", "origin")
        out, err = self.probar(sombra, clon, s, 1)
        self.assertNotIn("git rm -q .github/local-gate.json", comandos_de(err))
        self.seguir_los_comandos(clon, err)
        _git(clon, "fetch", "-q", "origin")
        self.probar(sombra, clon, s, 0)

    def test_rama_invalida_en_el_remoto_se_borra_con_los_comandos_impresos_y_pasa(self):
        # AC-074.11. Bug: una rama atestacion/<S> inválida que nadie sabe cómo sacar del camino.
        r, sombra, clon, s = self.montar()
        _git(clon, "checkout", "-q", "-b", "mala")
        with open(os.path.join(clon, "docs", "guia.md"), "a") as f:
            f.write("otra\n")
        _git(clon, "commit", "-q", "-am", "toca otro archivo")
        _git(clon, "push", "-q", "origin", "HEAD:refs/heads/atestacion/" + s)
        _git(clon, "checkout", "-q", "--detach", s)
        _git(clon, "fetch", "-q", "origin")
        out, err = self.probar(sombra, clon, s, 1)
        self.assertEqual(comandos_de(err)[0], "git push origin --delete atestacion/%s" % s)
        self.seguir_los_comandos(clon, err)
        _git(clon, "fetch", "-q", "--prune", "origin")
        self.probar(sombra, clon, s, 0)

    def test_rama_valida_e_incompleta_el_worktree_sigue_desde_su_punta_y_pasa(self):
        # AC-074.11. Bug: el push desde cero a una rama existente es rechazado por no ser fast-forward.
        r, sombra, clon, s = self.montar()
        _git(clon, "checkout", "-q", "-b", "parcial")
        d = r.doc_valido(("build",))
        with open(os.path.join(clon, ATESTACION), "w") as f:
            json.dump(d, f)
        _git(clon, "add", ATESTACION)
        _git(clon, "commit", "-q", "-m", "ci: parcial")
        _git(clon, "push", "-q", "origin", "HEAD:refs/heads/atestacion/" + s)
        _git(clon, "checkout", "-q", "--detach", s)
        _git(clon, "fetch", "-q", "origin")
        out, err = self.probar(sombra, clon, s, 1)
        self.assertIn("origin/atestacion/%s" % s, "\n".join(comandos_de(err)))
        self.seguir_los_comandos(clon, err)
        _git(clon, "fetch", "-q", "origin")
        self.probar(sombra, clon, s, 0)


class TestProbadaPr(unittest.TestCase):
    """El modo del PR de release (`gate-final`): la misma función, una sola fuente (el árbol) y jobs de `needs`."""

    def correr(self, r, jobs, *extra):
        ruta = os.path.join(r.raiz, "jobs-pr.json")
        with open(ruta, "w", encoding="utf-8") as f:
            json.dump({"jobs": jobs}, f)
        p = subprocess.run([sys.executable, "-I", os.path.join("scripts", "gate-attestation.py"), "probada-pr", "--jobs", ruta, *extra],
                           cwd=r.d, env=_env(), capture_output=True, text=True, timeout=300)
        self.assertNotIn("Traceback", p.stderr)
        return p.returncode, p.stdout, p.stderr

    def test_con_la_atestacion_en_el_arbol_y_los_jobs_en_success_pasa_AC_074_10(self):
        # AC-074.10. Bug: el modo del PR con otra regla que el del corte: dos definiciones de «probada».
        r = RepoRel(self)
        r.doc(r.doc_valido())
        r.commit("atestación")
        rc, out, err = self.correr(r, jobs_ok())
        self.assertEqual(rc, 0, err)
        filas = r.filas(out)
        todas_las_ocho(self, filas)
        self.assertTrue(all(f["ok"] for f in filas.values()))

    def test_la_unica_fuente_es_el_arbol_y_no_origin_master_AC_074_10(self):
        # AC-074.10. Bug: que el PR de release se apoye en la prueba de master o de una rama: el PR prueba su propio árbol.
        r = RepoRel(self)
        s = r.escenario(doc_en_arbol=False)
        r.master(r.aparte(s, {ATESTACION: r.doc_texto()}))
        r.rama_att(s, r.aparte(s, {ATESTACION: r.doc_texto()}))
        rc, out, err = self.correr(r, jobs_ok())
        self.assertEqual(rc, 1)
        filas = r.filas(out)
        for c in LOCALES:
            self.assertFalse(filas[c]["ok"], c)

    def test_los_jobs_de_needs_deciden_las_de_linux_y_un_failure_local_AC_074_10(self):
        # AC-074.10. Bug: no pasar los resultados del PR a la función (skipped de TSan, failure de ios con atestación).
        r = RepoRel(self)
        r.doc(r.doc_valido())
        r.commit("atestación")
        rc, out, _ = self.correr(r, jobs_ok(cpp_tests_tsan="skipped", ios="failure"))
        self.assertEqual(rc, 1)
        self.assertEqual(sorted(c for c, f in r.filas(out).items() if not f["ok"]), ["cpp-tests-tsan", "ios"])

    def test_no_hay_flag_que_relaje_el_modo_AC_074_11(self):
        # AC-074.11. Bug: un `--sha` o `--sin-linux` en el modo del PR que reabre el escape que D73 cerró.
        r = RepoRel(self)
        r.doc(r.doc_valido())
        r.commit("atestación")
        for extra in (["--sha", r.sha()], ["--sin-linux"], ["--relajar"], ["--tag", "v1.0.0"]):
            rc, out, err = self.correr(r, jobs_ok(), *extra)
            self.assertEqual(rc, 2, extra)
            self.assertEqual(out, "")


# ---------------------------------------------------------------------------------------------------
# Los workflows del release (S4: AC-074.10 el corte, AC-074.11 el publish). No hay parser de YAML: se
# lee el texto, como TestCiSombra de test-gate-final.py. Lo que se puede EJECUTAR (la guarda, el chequeo
# de `release_created`, el cálculo del resultado para ops) se ejecuta con bash; el resto se mide en el texto.
# RELEASE_PLEASE_YML y PUBLISH_YML apuntan a una copia mutada (mutate-gate-attestation.py).
# ---------------------------------------------------------------------------------------------------
RP_YML = os.environ.get("RELEASE_PLEASE_YML") or os.path.join(RAIZ, ".github", "workflows", "release-please.yml")
PB_YML = os.environ.get("PUBLISH_YML") or os.path.join(RAIZ, ".github", "workflows", "publish.yml")
RX_ACCION_FIJADA = re.compile(r"^[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
CHECKOUT_FIJADO = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
RELEASE_PLEASE_FIJADA = "googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7 # v5.0.0"


def wf_leer(ruta):
    with open(ruta, encoding="utf-8") as f:
        return f.read()


def wf_activo(texto):
    return "\n".join(l for l in texto.split("\n") if not l.lstrip().startswith("#"))


def wf_jobs(texto):
    jobs, cur, en = {}, None, False
    for l in texto.split("\n"):
        if l == "jobs:":
            en = True
            continue
        if not en or l.lstrip().startswith("#"):
            continue
        m = re.match(r"^  ([\w-]+):\s*$", l)
        if m:
            cur = jobs.setdefault(m.group(1), [])
        elif l.strip() and not l.startswith(" "):
            cur = None
        if cur is not None:
            cur.append(l)
    return jobs


def wf_cabeza(job):
    out = []
    for l in job:
        if re.match(r"^    steps:\s*$", l):
            break
        out.append(l)
    return out


def wf_pasos(job):
    pasos, cur, en = [], None, False
    for l in job:
        if re.match(r"^    steps:\s*$", l):
            en = True
        elif en and re.match(r"^      - ", l):
            cur = [l]
            pasos.append(cur)
        elif en and cur is not None:
            cur.append(l)
    return pasos


def wf_val(lineas, clave, sang):
    pat = re.compile(r"^(?: {%d}| {%d}- )%s:\s*(.*?)\s*$" % (sang, sang - 2, re.escape(clave)))
    for l in lineas:
        m = pat.match(l)
        if m:
            return m.group(1)
    return None


def wf_hijos(lineas, clave, sang):
    """dict de los hijos escalares de `clave:` (o el texto, si la clave lleva su valor en la línea: `{}`)."""
    for i, l in enumerate(lineas):
        m = re.match(r"^ {%d}(?:- )?%s:\s*(.*?)\s*$" % (sang, re.escape(clave)), l)
        if not m:
            continue
        if m.group(1):
            return {} if m.group(1) == "{}" else m.group(1)
        hijos = {}
        for n in lineas[i + 1:]:
            if not n.strip() or n.lstrip().startswith("#"):
                continue
            if len(n) - len(n.lstrip(" ")) <= sang:
                break
            h = re.match(r"^ {%d}([\w-]+):\s*(.*?)\s*$" % (sang + 2), n)
            if h:
                hijos[h.group(1)] = h.group(2)
        return hijos
    return None


def wf_paso(paso, clave):
    v = wf_val(paso, clave, 8)
    return None if v is None else re.sub(r"\s+#.*$", "", v)


def wf_nombrado(pasos, nombre):
    for p in pasos:
        if wf_paso(p, "name") == nombre:
            return p
    raise AssertionError("no hay un paso con name %r" % nombre)


def wf_run(paso):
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


def wf_correr_bash(texto, env, cwd=None, path_extra=None):
    e = {"PATH": (path_extra + os.pathsep if path_extra else "") + os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
    e.update(env)
    p = subprocess.run(["bash", "-e", "-c", texto], env=e, cwd=cwd, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout, p.stdout + p.stderr


class WorkflowsBase:
    RUTA = None

    def setUp(self):
        self.texto = wf_leer(self.RUTA)
        self.activo = wf_activo(self.texto)
        self.top = [l for l in self.texto.split("\n")[:self.texto.split("\n").index("jobs:")]]
        self.jobs = wf_jobs(self.texto)

    def cabeza(self, j):
        return wf_cabeza(self.jobs[j])

    def pasos(self, j):
        return wf_pasos(self.jobs[j])

    def permisos(self, j):
        return wf_hijos(self.cabeza(j), "permissions", 4)

    def test_los_permisos_de_arriba_estan_cerrados_y_cada_job_declara_los_suyos(self):
        # AC-074.10 / AC-074.11. Bug: un `permissions:` de workflow con escritura que hereda un job nuevo, o un job
        # sin bloque propio que recibe el default del repo.
        self.assertEqual(wf_hijos(self.top, "permissions", 0), {})
        for j in self.jobs:
            self.assertIsInstance(self.permisos(j), dict, j)
            self.assertTrue(self.permisos(j), j)

    def test_las_actions_van_por_sha_y_nada_de_expresiones_en_un_run(self):
        # AC-074.10 / AC-074.11. Bug: una action por tag movible; un tag, rama o cuerpo de PR interpolado dentro de un
        # `run:` (inyección de shell): entran sólo por `env:`.
        for j in self.jobs:
            for p in self.pasos(j):
                u = wf_val(p, "uses", 8)
                if u is not None:
                    self.assertRegex(u, RX_ACCION_FIJADA, "%s: %s" % (j, u))
                run = wf_run(p)
                if run is not None:
                    self.assertNotIn("${{", run, "%s: %s" % (j, wf_paso(p, "name")))

    def test_cada_job_de_verificar_tiene_techo_y_ninguno_lo_relaja_con_if(self):
        # AC-074.10 / AC-074.11. Bug: un job colgado para siempre; un `if:` de job con always()/failure()/cancelled()
        # que lo deja correr aunque `verificar` no haya dado verde.
        self.assertRegex(wf_val(self.cabeza("verificar"), "timeout-minutes", 4) or "", r"^\d+$")
        for j in self.jobs:
            if j != "registrar":
                self.assertIsNone(wf_val(self.cabeza(j), "if", 4), j)
        for j, ls in self.jobs.items():
            if j != "registrar":
                for l in wf_activo("\n".join(ls)).split("\n"):
                    if re.search(r"\bif:", l):
                        for f in ("always()", "failure()", "cancelled()"):
                            self.assertNotIn(f, l, j)

    def test_el_checkout_va_por_sha_con_historia_y_sin_credenciales(self):
        # AC-074.10 / AC-074.11. Bug: `probada` exige un clon no shallow (S ancestro de origin/master); un token
        # persistido en .git/config de un job que luego corre código del árbol.
        for j in self.jobs:
            for p in self.pasos(j):
                if "actions/checkout" in (wf_val(p, "uses", 8) or ""):
                    self.assertEqual(wf_val(p, "uses", 8), CHECKOUT_FIJADO)
                    w = wf_hijos(p, "with", 8)
                    self.assertEqual(w.get("persist-credentials"), "false", j)
                    if j != "publish":
                        self.assertEqual(w.get("fetch-depth"), "0", j)

    def test_ningun_input_ni_nombre_de_escape(self):
        # AC-074.10 / AC-074.11 (D8, D73). Bug: un input, variable o secreto que reabra el atajo que se sacó.
        self.assertNotIn("saltear_espera_ci", self.texto)
        self.assertNotIn("inputs", self.activo)
        self.assertIsNone(re.search(r"(?i)\bsaltear\b|\bskip[_-]?ci\b|\bforce\b", self.activo))


class TestWorkflowCorte(WorkflowsBase, unittest.TestCase):
    RUTA = RP_YML

    def test_solo_disparo_manual_y_la_cola_no_cancela_un_corte_en_curso_AC_074_10(self):
        # AC-074.10. Bug: volver a `push: master` (un PR de release por merge); dos cortes que se pisan o un corte
        # cancelado a medias entre el tag y el PR.
        on = wf_hijos(self.texto.split("\n"), "on", 0)
        self.assertEqual(list(on), ["workflow_dispatch"])
        c = wf_hijos(self.texto.split("\n"), "concurrency", 0)
        self.assertEqual(c, {"group": "release-please", "cancel-in-progress": "false"})

    def test_permisos_verificar_sin_escritura_cortar_los_de_hoy_AC_074_10(self):
        # AC-074.10 (S4: único permiso nuevo, `actions: read`). Bug: `verificar` con escritura; `cortar` con `actions`
        # o con más que lo de hoy.
        self.assertEqual(self.permisos("verificar"), {"contents": "read", "actions": "read", "pull-requests": "read"})
        self.assertEqual(self.permisos("cortar"), {"contents": "write", "pull-requests": "write"})
        self.assertEqual(set(self.jobs), {"verificar", "cortar"})

    def test_cortar_depende_de_verificar_sin_relajarlo_y_publica_sus_salidas_AC_074_10(self):
        # AC-074.10. Bug: `cortar` sin `needs` (taguea sin que nadie haya verificado) o con un `if` que lo deja
        # correr con `verificar` en rojo.
        self.assertEqual(wf_val(self.cabeza("cortar"), "needs", 4), "verificar")
        self.assertIsNone(wf_val(self.cabeza("cortar"), "if", 4))
        o = wf_hijos(self.cabeza("verificar"), "outputs", 4)
        self.assertEqual(o, {"corte": "${{ steps.pr.outputs.corte }}", "sha": "${{ steps.pr.outputs.sha }}"})

    def test_se_niega_fuera_de_master_AC_074_10(self):
        # AC-074.10. Bug: cortar desde una rama (el checkout, los tags y la action leerían otra historia).
        p = self.pasos("verificar")[0]
        self.assertEqual(wf_hijos(p, "env", 8), {"REF": "${{ github.ref }}"})
        run = wf_run(p)
        for ref, rc in (("refs/heads/master", 0), ("refs/heads/otra", 1), ("refs/tags/v2.29.0", 1), ("refs/heads/master2", 1), ("", 1)):
            r, _, err = wf_correr_bash(run, {"REF": ref})
            self.assertEqual(r, rc, ref)
            if rc:
                self.assertIn("master", err)

    def test_el_pr_de_release_sale_de_la_cli_y_una_lectura_rota_corta_AC_074_10(self):
        # AC-074.10. Bug: `|| true` o un pipe que traga el rc 1 de «dos PR pending»: el corte seguiría con `corte` vacío
        # y la action tagearía igual.
        paso = wf_nombrado(self.pasos("verificar"), "El PR de release mergeado")
        self.assertEqual(wf_paso(paso, "id"), "pr")
        run = wf_run(paso)
        self.assertIn("python3 -I scripts/gate-attestation.py pr-de-release", run)
        with tempfile.TemporaryDirectory() as d:
            for cuerpo, rc, esperado in (("corte=true\nsha=%s\npr=7" % SHA_A, 0, "corte=true\nsha=%s\npr=7\n" % SHA_A),
                                         ("corte=false", 0, "corte=false\n"), ("", 1, "")):
                os.makedirs(os.path.join(d, "bin"), exist_ok=True)
                py = os.path.join(d, "bin", "python3")
                with open(py, "w") as f:
                    f.write("#!/bin/sh\n" + ("cat <<'FIN'\n%s\nFIN\n" % cuerpo if rc == 0 else "exit 1\n"))
                os.chmod(py, 0o755)
                salida = os.path.join(d, "out")
                open(salida, "w").close()
                r, _, _ = wf_correr_bash(run, {"GITHUB_OUTPUT": salida}, cwd=d, path_extra=os.path.join(d, "bin"))
                self.assertEqual(r, rc, cuerpo)
                self.assertEqual(open(salida).read(), esperado, cuerpo)

    def test_la_verificacion_corre_sobre_el_sha_del_pr_desde_un_worktree_con_el_script_del_workflow_AC_074_10(self):
        # AC-074.10. Bug: probar `github.sha` (la punta de master, no el commit a tagear); correr el script del árbol de S
        # (código que viene de un PR) o desde el checkout equivocado; hacerlo sin el modo aislado -I.
        paso = wf_nombrado(self.pasos("verificar"), "Las ocho celdas probadas para un release")
        self.assertEqual(wf_paso(paso, "if"), "steps.pr.outputs.corte == 'true'")
        self.assertEqual(wf_hijos(paso, "env", 8), {"GH_TOKEN": "${{ github.token }}", "SHA": "${{ steps.pr.outputs.sha }}"})
        run = wf_run(paso)
        self.assertIn('git worktree add --detach "$RUNNER_TEMP/s" "$SHA"', run)
        self.assertLess(run.index("git worktree add"), run.index('cd "$RUNNER_TEMP/s"'))
        self.assertLess(run.index('cd "$RUNNER_TEMP/s"'), run.index("wait-for-ci.sh"))
        self.assertLess(run.index("wait-for-ci.sh"), run.index("probada"))
        self.assertIn('bash "$GITHUB_WORKSPACE/scripts/wait-for-ci.sh" "$SHA" "$RUNNER_TEMP/jobs.json"', run)
        self.assertIn('python3 -I "$GITHUB_WORKSPACE/scripts/gate-attestation.py" probada', run)
        self.assertIn('--sha "$SHA" --jobs "$RUNNER_TEMP/jobs.json" --resumen "$GITHUB_STEP_SUMMARY"', run)
        self.assertNotIn("github.sha", self.activo)

    def test_dos_invocaciones_el_tag_antes_que_el_pr_y_cada_una_sin_la_otra_AC_074_10(self):
        # AC-074.10. Bug: el PR del próximo release antes del tag (o sin él); una invocación sin su `skip-*` que hace las
        # dos cosas con el tag aún sin verificar.
        ps = self.pasos("cortar")
        acc = [i for i, p in enumerate(ps) if wf_val(p, "uses", 8) == RELEASE_PLEASE_FIJADA]
        self.assertEqual(len(acc), 2)
        tag, pr = ps[acc[0]], ps[acc[1]]
        self.assertEqual(wf_paso(tag, "id"), "tag")
        w = wf_hijos(tag, "with", 8)
        self.assertEqual(w.get("skip-github-pull-request"), "true")
        self.assertNotIn("skip-github-release", w)
        w2 = wf_hijos(pr, "with", 8)
        self.assertEqual(w2.get("skip-github-release"), "true")
        self.assertNotIn("skip-github-pull-request", w2)
        for w_ in (w, w2):
            self.assertEqual(w_.get("config-file"), "release-please-config.json")
            self.assertEqual(w_.get("manifest-file"), ".release-please-manifest.json")
        exigir = ps.index(wf_nombrado(ps, "Exigir que la action creo el release"))
        apunta = ps.index(wf_nombrado(ps, "El tag apunta al commit verificado"))
        self.assertTrue(acc[0] < exigir < apunta < acc[1])

    def test_sin_corte_corre_solo_la_del_pr_y_con_corte_los_pasos_del_tag_se_encadenan_AC_074_10(self):
        # AC-074.10. Bug: crear el tag cuando `verificar` no encontró PR (corte=false); que el PR del próximo release
        # tenga un `if` que lo saltee en el caso sin corte, o que corra con el tag comprobado en rojo.
        ps = self.pasos("cortar")
        for n in ("Exigir que la action creo el release", "El tag apunta al commit verificado"):
            self.assertEqual(wf_paso(wf_nombrado(ps, n), "if"), "needs.verificar.outputs.corte == 'true'", n)
        self.assertEqual(wf_paso(wf_nombrado(ps, "Crear el tag y el release (sin PR)"), "if"),
                         "needs.verificar.outputs.corte == 'true'")
        self.assertIsNone(wf_paso(ps[-1], "if"))
        self.assertEqual(wf_val(ps[-1], "uses", 8), RELEASE_PLEASE_FIJADA)

    RECHEQUEO = "El PR de release sigue siendo el que se verificó"

    def test_cortar_vuelve_a_leer_el_pr_antes_de_cualquier_action_AC_074_10(self):
        # AC-074.10 (D101, D93.4). Bug: `cortar` crea el tag sobre lo que `verificar` probó hace hasta 45 min sin volver a
        # mirar el PR: si cambió el PR pendiente, se tagea un commit que nadie verificó.
        ps = self.pasos("cortar")
        p = wf_nombrado(ps, self.RECHEQUEO)
        acc = [i for i, q in enumerate(ps) if wf_val(q, "uses", 8) == RELEASE_PLEASE_FIJADA]
        self.assertLess(ps.index(p), acc[0])
        self.assertIsNone(wf_paso(p, "if"), "corre también sin corte: un corte que apareció no se ignora")
        self.assertEqual(wf_hijos(p, "env", 8), {"GH_TOKEN": "${{ github.token }}",
                                                 "CORTE": "${{ needs.verificar.outputs.corte }}",
                                                 "SHA": "${{ needs.verificar.outputs.sha }}"})
        self.assertIn("python3 -I scripts/gate-attestation.py pr-de-release", wf_run(p))
        self.assertEqual(self.permisos("cortar"), {"contents": "write", "pull-requests": "write"},
                         "sin permisos nuevos: leer los PR ya lo cubre pull-requests")

    def test_el_motivo_de_una_lectura_rota_sale_saneado_AC_074_10(self):
        # AC-074.10 (D101). Bug: mandar al log de `verificar` (que no lo tiene) o volcar el .err crudo: una línea
        # `::add-mask::` o `##[group]` del script sería un comando del runner.
        veneno = "::add-mask::x\n##[group]y\na\r::add-mask::t\nx\r##[group]y\nmotivo-real\n"
        run = wf_run(wf_nombrado(self.pasos("cortar"), self.RECHEQUEO))
        tmp = tempfile.mkdtemp(prefix="wma-rechequeo.")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "scripts"))
        with open(os.path.join(tmp, "scripts", "gate-attestation.py"), "w") as f:
            f.write("import sys\nsys.stderr.write(%r)\nsys.exit(1)\n" % veneno)
        rc, _, todo = wf_correr_bash(run, {"RUNNER_TEMP": tmp, "CORTE": "true", "SHA": "a" * 40, "GH_TOKEN": "x"}, cwd=tmp)
        self.assertNotEqual(rc, 0)
        self.assertIn("motivo-real", todo)
        self.assertNotIn("##[", todo)
        for l in todo.splitlines():
            if l.startswith("::error::no se pudo"):
                continue
            self.assertFalse(l.startswith("::"), repr(l))
            self.assertFalse(l.startswith(("::", "##[")), repr(l))
            if "add-mask" in l or "group" in l or "motivo-real" in l:
                self.assertTrue(l.startswith("> "), repr(l))
        self.assertNotIn("log del job verificar", todo)

    def _rechequeo(self, salida, corte, sha, rc_script=0):
        run = wf_run(wf_nombrado(self.pasos("cortar"), self.RECHEQUEO))
        tmp = tempfile.mkdtemp(prefix="wma-rechequeo.")
        self.addCleanup(shutil.rmtree, tmp, True)
        os.makedirs(os.path.join(tmp, "scripts"))
        with open(os.path.join(tmp, "scripts", "gate-attestation.py"), "w") as f:
            f.write("import sys\nsys.stdout.write(%r)\nsys.exit(%d)\n" % (salida, rc_script))
        return wf_correr_bash(run, {"RUNNER_TEMP": tmp, "CORTE": corte, "SHA": sha, "GH_TOKEN": "x"}, cwd=tmp)

    def test_el_rechequeo_pasa_con_el_mismo_pr_y_se_niega_si_cambio_AC_074_10(self):
        # AC-074.10 (D101). Bug: comparar mal (o no comparar) el sha, o tomar una lectura rota como «sin cambios».
        a, b = "a" * 40, "b" * 40
        rc, _, _ = self._rechequeo("corte=true\nsha=%s\npr=7\n" % a, "true", a)
        self.assertEqual(rc, 0)
        rc, _, _ = self._rechequeo("corte=false\n", "false", "")
        self.assertEqual(rc, 0, "sin corte antes y ahora: sigue el PR del próximo release")
        casos = {"otro sha": ("corte=true\nsha=%s\npr=7\n" % b, "true", a, 0, "ya no es el que se verificó"),
                 "apareció un corte": ("corte=true\nsha=%s\npr=7\n" % a, "false", "", 0, "ya no es el que se verificó"),
                 "desapareció el corte": ("corte=false\n", "true", a, 0, "ya no es el que se verificó"),
                 "el corte cambió con el mismo sha": ("corte=false\nsha=%s\n" % a, "true", a, 0, "ya no es el que se verificó"),
                 "dos sha": ("corte=true\nsha=%s\nsha=%s\n" % (a, a), "true", a, 0, "ya no es el que se verificó"),
                 "sin salida": ("", "true", a, 0, "ya no es el que se verificó"),
                 "no se pudo leer": ("corte=true\nsha=%s\npr=7\n" % a, "true", a, 1, "no se pudo volver a leer")}
        for nombre, (salida, corte, sha, rc_script, mensaje) in casos.items():
            with self.subTest(nombre):
                rc, _, todo = self._rechequeo(salida, corte, sha, rc_script)
                self.assertNotEqual(rc, 0, todo)
                self.assertIn(mensaje, todo)

    def test_release_created_se_exige_con_el_valor_exacto_AC_074_10(self):
        # AC-074.10. Bug: la action sale verde sin crear nada si el PR no parsea; sin esta exigencia el corte «pasa» sin tag.
        p = wf_nombrado(self.pasos("cortar"), "Exigir que la action creo el release")
        self.assertEqual(wf_hijos(p, "env", 8), {"CREATED": "${{ steps.tag.outputs.release_created }}"})
        run = wf_run(p)
        for v, rc in (("true", 0), ("", 1), ("false", 1), ("True", 1), ("yes", 1)):
            r, _, err = wf_correr_bash(run, {"CREATED": v})
            self.assertEqual(r, rc, repr(v))
            if rc:
                self.assertIn("no creo el release", err)

    def test_tag_apunta_recibe_el_tag_de_la_action_y_el_sha_de_verificar_AC_074_10(self):
        # AC-074.10 («el sha verificado es el sha tageado»). Bug: comparar contra `github.sha`, o no comparar.
        p = wf_nombrado(self.pasos("cortar"), "El tag apunta al commit verificado")
        self.assertEqual(wf_hijos(p, "env", 8), {"GH_TOKEN": "${{ github.token }}", "TAG": "${{ steps.tag.outputs.tag_name }}",
                                                 "SHA": "${{ needs.verificar.outputs.sha }}"})
        self.assertEqual(wf_run(p).strip(), 'python3 -I scripts/gate-attestation.py tag-apunta --tag "$TAG" --sha "$SHA"')


class TestWorkflowPublish(WorkflowsBase, unittest.TestCase):
    RUTA = PB_YML

    def test_triggers_tag_y_dispatch_sin_inputs_AC_074_11(self):
        # AC-074.11. Bug: el input `saltear_espera_ci` (o cualquiera) que vuelve; un trigger nuevo.
        on = wf_hijos(self.texto.split("\n"), "on", 0)
        self.assertEqual(sorted(on), ["push", "workflow_dispatch"])
        self.assertRegex(self.texto, r'\n  push:\n    tags: \["v\*"\]\n  workflow_dispatch:\n\n')

    def test_se_niega_si_no_es_un_tag_antes_de_todo_AC_074_11(self):
        # AC-074.11. Bug: una rama llamada `v2.29.0` dispara el workflow con `ref_type: branch` y se publica.
        p = self.pasos("verificar")[0]
        self.assertEqual(wf_hijos(p, "env", 8), {"REF_TYPE": "${{ github.ref_type }}"})
        for t, rc in (("tag", 0), ("branch", 1), ("", 1), ("tags", 1)):
            r, _, err = wf_correr_bash(wf_run(p), {"REF_TYPE": t})
            self.assertEqual(r, rc, t)
            if rc:
                self.assertIn("tag", err)

    def test_permisos_packages_write_solo_en_publish_AC_074_11(self):
        # AC-074.11. Bug: `packages: write` en el job que decide (o heredado de arriba); `publish` con más de lo que usa.
        self.assertEqual(self.permisos("verificar"), {"contents": "read", "actions": "read"})
        self.assertEqual(self.permisos("publish"), {"packages": "write", "contents": "read"})
        self.assertEqual(self.permisos("registrar"), {"actions": "read"})
        self.assertEqual(self.activo.count("packages: write"), 1)
        self.assertNotIn(": write", self.activo.replace("packages: write", ""))

    def test_publish_depende_de_verificar_sin_if_en_macos_AC_074_11(self):
        # AC-074.11. Bug: `if: always()` o `!cancelled()` que lo deja correr con `verificar` en rojo, cancelado o salteado;
        # volver el decisor a macOS (10x el minutaje) o publicar desde ubuntu (no compila iOS).
        self.assertEqual(wf_val(self.cabeza("publish"), "needs", 4), "verificar")
        self.assertIsNone(wf_val(self.cabeza("publish"), "if", 4))
        self.assertEqual(wf_val(self.cabeza("publish"), "runs-on", 4), "macos-latest")
        self.assertEqual(wf_val(self.cabeza("verificar"), "runs-on", 4), "ubuntu-latest")
        self.assertEqual(wf_hijos(self.cabeza("verificar"), "outputs", 4), {"sha": "${{ github.sha }}"})

    def test_verificar_espera_prueba_y_comprueba_el_tag_en_ese_orden_sobre_github_sha_AC_074_11(self):
        # AC-074.11. Bug: publicar sin esperar al CI; probar otro sha; no pasar el tag (la negativa no sabría qué relanzar);
        # no comprobar que el tag es la versión de gradle.properties; usar un archivo de jobs distinto al de la espera.
        ps = self.pasos("verificar")
        self.assertEqual(wf_hijos(ps[1], "with", 8).get("ref"), "${{ github.sha }}")
        esp = wf_nombrado(ps, "Esperar a que el CI de este tag termine")
        pro = wf_nombrado(ps, "Las ocho celdas probadas para un release")
        tag = wf_nombrado(ps, "El tag apunta a este commit y es la version de gradle.properties")
        self.assertTrue(ps.index(esp) < ps.index(pro) < ps.index(tag))
        for p in (esp, pro, tag):
            self.assertEqual(wf_hijos(p, "env", 8)["SHA"], "${{ github.sha }}")
        self.assertEqual(wf_run(esp).strip(), 'bash scripts/wait-for-ci.sh "$SHA" "$RUNNER_TEMP/jobs.json"')
        r = wf_run(pro)
        self.assertIn('python3 -I scripts/gate-attestation.py probada --sha "$SHA" --jobs "$RUNNER_TEMP/jobs.json"', r)
        self.assertIn('--tag "$GITHUB_REF_NAME" --resumen "$GITHUB_STEP_SUMMARY"', r)
        self.assertEqual(wf_run(tag).strip(), 'python3 -I scripts/gate-attestation.py tag-apunta --tag "$GITHUB_REF_NAME" --sha "$SHA"')

    def test_publish_compila_el_sha_verificado_y_lo_comprueba_antes_de_compilar_AC_074_11(self):
        # AC-074.11 («el sha verificado es el publicado»). Bug: el checkout del tag (movible entre verificar y publish);
        # un checkout que no es el sha y se compila igual.
        ps = self.pasos("publish")
        self.assertEqual(wf_hijos(ps[0], "with", 8).get("ref"), "${{ needs.verificar.outputs.sha }}")
        c = wf_nombrado(ps, "Comprobar que el checkout es el commit verificado")
        self.assertEqual(ps.index(c), 1)
        self.assertEqual(wf_hijos(c, "env", 8), {"VERIFICADO": "${{ needs.verificar.outputs.sha }}"})
        with tempfile.TemporaryDirectory() as d:
            _git(d, "init", "-q")
            _git(d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
            cabeza = _git(d, "rev-parse", "HEAD").strip()
            self.assertEqual(wf_correr_bash(wf_run(c), {"VERIFICADO": cabeza}, cwd=d)[0], 0)
            for otro in (SHA_A, "", cabeza[:12]):
                self.assertEqual(wf_correr_bash(wf_run(c), {"VERIFICADO": otro}, cwd=d)[0], 1, otro)

    def test_publish_ya_no_espera_y_conserva_sus_pasos_AC_074_11(self):
        # AC-074.11. Bug: la espera repetida en el job caro; haber perdido un paso del build al mover cosas.
        nombres = [wf_paso(p, "name") or wf_paso(p, "uses") for p in self.pasos("publish")]
        self.assertFalse([n for n in nombres if n and "Esperar" in n])
        self.assertNotIn("wait-for-ci", "\n".join(wf_run(p) or "" for p in self.pasos("publish")))
        for n in ("Extract version from tag", "Verify tag matches Gradle version", "Build release", "Publish to GitHub Packages",
                  "Flags del release nativo — MINI-036"):
            self.assertIn(n, nombres)
        v = wf_nombrado(self.pasos("publish"), "Verify tag matches Gradle version")
        self.assertEqual(wf_hijos(v, "env", 8), {"TAG_VERSION": "${{ steps.version.outputs.VERSION }}"})

    def test_registrar_corre_siempre_con_la_semantica_de_hoy_AC_074_11(self):
        # AC-074.11 (4.6). Bug: el registro dentro de `publish` (no corre si `verificar` falla); que bloquee o no tenga techo;
        # que pierda los secretos o cambie el sha registrado.
        h = self.cabeza("registrar")
        self.assertEqual(wf_val(h, "needs", 4), "[verificar, publish]")
        self.assertEqual(wf_val(h, "if", 4), "always()")
        self.assertEqual(wf_val(h, "runs-on", 4), "ubuntu-latest")
        p = wf_nombrado(self.pasos("registrar"), "Registrar el deploy en ops")
        self.assertEqual(len(self.pasos("registrar")), 1)
        self.assertEqual(wf_paso(p, "continue-on-error"), "true")
        self.assertEqual(wf_paso(p, "timeout-minutes"), "2")
        self.assertEqual(wf_hijos(p, "env", 8), {
            "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}", "OPS_DEPLOY_URL": "${{ secrets.OPS_DEPLOY_URL }}",
            "OPS_DEPLOY_SECRETO": "${{ secrets.OPS_DEPLOY_SECRETO }}", "VERIFICAR_RESULT": "${{ needs.verificar.result }}",
            "PUBLISH_RESULT": "${{ needs.publish.result }}", "DEPLOY_SHA": "${{ github.sha }}", "DEPLOY_RAMA": "${{ github.ref_name }}"})
        self.assertNotIn("registrar", "\n".join(wf_run(q) or "" for j in ("verificar", "publish") for q in self.pasos(j)))
        self.assertNotIn("Registrar", "\n".join(wf_paso(q, "name") or "" for j in ("verificar", "publish") for q in self.pasos(j)))

    def test_la_concurrencia_por_tag_se_conserva_AC_074_11(self):
        # AC-074.11. Bug: dos publicaciones del mismo tag a la vez, o una cancelada a mitad de subir el AAR.
        c = wf_hijos(self.texto.split("\n"), "concurrency", 0)
        self.assertEqual(c, {"group": "publish-${{ github.ref_name }}", "cancel-in-progress": "false"})


class TestResultadoParaOps(unittest.TestCase):
    """AC-074.11 (4.6): el resultado que se registra, derivado de needs.*.result, ejecutando el `case` del workflow."""

    def bloque(self):
        p = wf_nombrado(wf_pasos(wf_jobs(wf_leer(PB_YML))["registrar"]), "Registrar el deploy en ops")
        run = wf_run(p)
        ini = run.index('case "$PUBLISH_RESULT:$VERIFICAR_RESULT" in')
        fin = run.index("esac", ini) + len("esac")
        return run[ini:fin]

    def resultado(self, publish, verificar):
        rc, out, _ = wf_correr_bash('ESTADO_JOB=\n%s\necho "ESTADO=$ESTADO_JOB"\n' % self.bloque(),
                                    {"PUBLISH_RESULT": publish, "VERIFICAR_RESULT": verificar})
        self.assertEqual(rc, 0)
        m = re.search(r"^ESTADO=(.*)$", out, re.M)
        return m.group(1) if m else None

    def test_tabla_de_resultados_AC_074_11(self):
        # AC-074.11. Bug: un deploy fallido por una negativa de `verificar` que no se registra; una cancelación registrada
        # como fallo; un publish exitoso registrado por un estado ajeno.
        tabla = [("success", "success", "success"), ("failure", "success", "failure"), ("skipped", "failure", "failure"),
                 ("cancelled", "failure", "failure"), ("cancelled", "success", None), ("skipped", "cancelled", None),
                 ("skipped", "skipped", None), ("cancelled", "cancelled", None), ("skipped", "success", None),
                 ("failure", "cancelled", "failure"), ("", "", None), ("raro", "raro", None)]
        for publish, verificar, esperado in tabla:
            self.assertEqual(self.resultado(publish, verificar), esperado, "publish=%s verificar=%s" % (publish, verificar))


if __name__ == "__main__":
    unittest.main()
