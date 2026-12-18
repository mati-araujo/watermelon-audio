#!/usr/bin/env python3
# ============================================================================
# La atestación por celda del gate local (REQ-074 S2: AC-074.3, .4, .5 y .8).
#
# UNA sola implementación del digest por celda, el sello, el mapa pin -> celda, el plan de
# una corrida, el estado y el resolutor de conflictos de .github/local-gate.json. gate.sh la
# consume; desde S3 también el verificador del CI. Nunca escribe local-gate.json: lo que
# produce un documento lo imprime por stdout y lo escribe quien llama (tmp + mv).
#
# Sólo stdlib. Corre dentro de un repo git (el toplevel del cwd) y se niega a calcular si ESTE
# archivo o scripts/affected-gates.py del árbol difieren del índice: el digest lo calcularía
# código que no es el digerido.
#
# Códigos de salida: 0 hecho · 1 «no» (verificar: no vigente; resolver: se niega; registrar:
# el digest de arranque ya no es el actual; probada y las lecturas de la API: negativa) · 2 uso o entrada mal
# formada · 3 error interno. Nunca se confunden: un error interno no es «vigente» ni «no vigente».
# Sólo `jobs-del-run` tiene dos más, para que el bucle de espera no los confunda con un traceback ni con argparse:
# 10 «todavía no, o la API no se pudo leer: reintentar» y 11 «negativa definitiva».
# ============================================================================
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import traceback

CELDAS_LOCALES = ("build", "ios", "cpp-tests-macos", "windows-cross")
CELDAS = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
          "build", "windows-cross", "cpp-tests-macos", "ios")
MACOS = "cpp-tests-macos"
ATESTACION = ".github/local-gate.json"
PINS = ".github/toolchain-pins.json"
FILTRO = "scripts/affected-gates.py"
ESTE = "scripts/gate-attestation.py"
ESTE_REAL = os.path.realpath(__file__)
SIEMPRE = (FILTRO, ESTE)
CABECERA = "wma-gate-digest 2"
SCHEMA = 2
ORIGENES_SF3 = ("../NoisyPad", "WMA_GENERALUSER_SF3")
SF3_HERMANO = ("NoisyPad", "core-soundfont-bundle", "src", "main", "assets", "soundfonts",
               "GeneralUser_GS.sf3")

# Mapa pin -> celda: qué herramienta usa de verdad cada celda; ante la duda, la celda lleva el pin.
#   build            Gradle (launcher_jvm); build-host-jni.sh compila el arnés JNI con cmake, ninja
#                    y el c++ del host, que sale del Xcode activo (clang, xcode)
#   ios              build-ios.sh (xcode, ios_sdk, clang, cmake, ninja), Gradle de K/N y el
#                    simulador (launcher_jvm, simulator_runtime)
#   cpp-tests-macos  run-cpp-tests.sh: cmake, ninja y el c++ del host (clang, xcode); no usa Gradle
#   windows-cross    el GCC del cruce (mingw_w64_gcc), cmake, ninja y el c++ del host para la suite
#                    POSIX del diff de registro (clang, xcode); su JDK sólo aporta jni.h, no es el
#                    de Gradle, así que no lleva launcher_jvm
MAPA_PINS = {
    "build": ("xcode", "clang", "cmake", "ninja", "launcher_jvm"),
    "ios": ("xcode", "clang", "ios_sdk", "simulator_runtime", "cmake", "ninja", "launcher_jvm"),
    "cpp-tests-macos": ("xcode", "clang", "cmake", "ninja"),
    "windows-cross": ("xcode", "clang", "cmake", "ninja", "mingw_w64_gcc"),
}
NOMBRES = {"xcode": "Xcode", "clang": "clang", "ios_sdk": "el SDK de iOS",
           "simulator_runtime": "el runtime del simulador", "cmake": "CMake", "ninja": "Ninja",
           "launcher_jvm": "la JVM de Gradle", "mingw_w64_gcc": "MinGW"}
PENDIBLES = ("ios", "cpp-tests-macos", "windows-cross")


class Rechazo(Exception):
    """Un «no» legítimo (rc 1)."""


class EntradaInvalida(Exception):
    """El llamador pasó algo mal formado (rc 2)."""


class ErrorInterno(Exception):
    """Lo que no se pudo calcular (rc 3)."""


# ---------------------------------------------------------------------------
# Git y el árbol: los bordes.
# ---------------------------------------------------------------------------
def _git(top, *args, entrada=None, ok=(0,)):
    try:
        p = subprocess.run(["git", *args], cwd=top, capture_output=True, input=entrada)
    except OSError as e:
        raise ErrorInterno("no se pudo ejecutar `git %s`: %s" % (" ".join(args), e))
    if p.returncode not in ok:
        raise ErrorInterno("`git %s` salió con %d: %s" % (
            " ".join(args), p.returncode, p.stderr.decode("utf-8", "replace").strip()))
    return p.stdout


def _texto(b):
    return b.decode("utf-8", "surrogateescape")


def toplevel():
    try:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True)
    except OSError as e:
        raise ErrorInterno("no se pudo ejecutar git: %s" % e)
    if p.returncode != 0:
        raise ErrorInterno("no es un repo git: %s" % p.stderr.decode("utf-8", "replace").strip())
    return _texto(p.stdout).rstrip("\n")


def indice(top):
    """[(modo, blob, ruta)] de la etapa 0, ordenado por bytes. Un conflicto fuera de la atestación es error."""
    entradas = []
    for r in _texto(_git(top, "ls-files", "-s", "-z")).split("\0"):
        if not r:
            continue
        meta, _, ruta = r.partition("\t")
        modo, blob, etapa = meta.split()
        if etapa != "0":
            if ruta == ATESTACION:
                continue
            raise ErrorInterno("el índice tiene un conflicto sin resolver en %s" % ruta)
        entradas.append((modo, blob, ruta))
    entradas.sort(key=lambda e: e[2].encode("utf-8", "surrogateescape"))
    return entradas


def leer_verificado(top, entradas, ruta):
    """Los bytes de `ruta` en el árbol, una sola lectura, ya comparados con el blob del índice."""
    blobs = {r: b for _m, b, r in entradas}
    if ruta not in blobs:
        raise ErrorInterno("%s no está en el índice" % ruta)
    disco = os.path.join(top, ruta)
    try:
        with open(disco, "rb") as f:
            datos = f.read()
    except OSError as e:
        raise ErrorInterno("%s está en el índice y no se pudo leer del árbol: %s" % (ruta, e))
    h = _texto(_git(top, "hash-object", "--stdin", "--path=" + ruta, entrada=datos)).strip()
    if h != blobs[ruta]:
        raise ErrorInterno("%s del árbol difiere del índice (git add o git checkout antes de seguir): "
                           "el digest lo calcularía código que no es el digerido" % ruta)
    return datos


def verificar_codigo(top, entradas, rutas):
    """El código que va a calcular es el digerido: lo que está en disco es el blob del índice."""
    for ruta in rutas:
        leer_verificado(top, entradas, ruta)


def _verificar_este(top, entradas, ajeno_ok=False):
    if ajeno_ok and os.path.commonpath([os.path.realpath(top), ESTE_REAL]) != os.path.realpath(top):
        return  # `probada` corre el script de OTRO checkout (el de master); el digest lo calcula ese código, no el del árbol
    if ESTE_REAL != os.path.realpath(os.path.join(top, ESTE)):
        raise ErrorInterno("este script no es %s del repo: el digest lo calcularía código que no es el digerido" % ESTE)
    verificar_codigo(top, entradas, (ESTE,))


def cargar_modulo(top, entradas, ruta, nombre):
    """El módulo `ruta` del árbol, ya verificado contra el índice; (módulo, None) o (None, motivo).

    Compila y ejecuta los MISMOS bytes que comparó con el índice y no pasa por el cargador de archivos de Python,
    que reusaría un `.pyc` de igual mtime y tamaño que la fuente (otros bytes) y lo escribiría."""
    if ruta not in {r for _m, _b, r in entradas}:
        return None, "%s no está en el índice" % ruta
    datos = leer_verificado(top, entradas, ruta)
    disco = os.path.join(top, ruta)
    try:
        spec = importlib.util.spec_from_file_location(nombre, disco)
        m = importlib.util.module_from_spec(spec)
        exec(compile(datos, disco, "exec", dont_inherit=True), m.__dict__)
    except BaseException as e:  # un SystemExit al importar también es «no se pudo»
        return None, "no se pudo importar %s: %s" % (ruta, e)
    return m, None


def leer_pins(top):
    """El toolchain-pins.json del índice, con el mapa pin -> celda ya validado contra sus claves."""
    try:
        pins = json.loads(_texto(_git(top, "show", ":0:" + PINS)))
    except ValueError as e:
        raise ErrorInterno("%s ilegible: %s" % (PINS, e))
    if not isinstance(pins, dict):
        raise ErrorInterno("%s no es un objeto" % PINS)
    claves = {k for k in pins if not k.startswith("_")}
    usadas = {k for ks in MAPA_PINS.values() for k in ks}
    for k in sorted(claves - usadas):
        raise ErrorInterno("la clave %r de %s no está en ninguna celda (MAPA_PINS)" % (k, PINS))
    for celda, ks in MAPA_PINS.items():
        for k in ks:
            if k not in claves:
                raise ErrorInterno("la celda %s nombra la clave %r, que no existe en %s" % (celda, k, PINS))
    return {k: pins[k] for k in claves}


# ---------------------------------------------------------------------------
# Digest por celda, sello y vigencia: el núcleo.
# ---------------------------------------------------------------------------
def celdas_de(filtro, ruta):
    """Las celdas locales de una ruta según el filtro; sin filtro, o si no la clasifica, todas."""
    if filtro is None:
        return set(CELDAS_LOCALES)
    try:
        celdas = set(filtro.regla_de(ruta)[1])
    except Exception:
        return set(CELDAS_LOCALES)
    return celdas & set(CELDAS_LOCALES)


def calcular_digests(entradas, filtro):
    """{celda: digest} de las cuatro celdas locales, desde las líneas `modo blob ruta` del índice."""
    hs = {c: hashlib.sha256(("%s\ncelda %s\n" % (CABECERA, c)).encode()) for c in CELDAS_LOCALES}
    for modo, blob, ruta in entradas:
        if ruta == ATESTACION:
            continue
        linea = ("%s %s %s\0" % (modo, blob, ruta)).encode("utf-8", "surrogateescape")
        pertenece = set(CELDAS_LOCALES) if ruta in SIEMPRE else celdas_de(filtro, ruta)
        for c in pertenece:
            hs[c].update(linea)
    return {c: h.hexdigest() for c, h in hs.items()}


RX_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
RX_HEAD = re.compile(r"[0-9a-f]{40}")


def utc_valida(valor):
    if not isinstance(valor, str) or not RX_UTC.fullmatch(valor):
        return False
    try:
        time.strptime(valor, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def sello(celda, entrada):
    sin = {k: v for k, v in entrada.items() if k != "sello"}
    canon = json.dumps({"celda": celda, "entrada": sin}, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def schema_vigente(doc):
    return isinstance(doc, dict) and type(doc.get("schema")) is int and doc["schema"] == SCHEMA


def motivo_no_vigente(celda, doc, digest, pins):
    """None si la entrada de `celda` prueba este árbol; si no, el motivo en una línea."""
    if not isinstance(doc, dict):
        return "sin entrada para %s: no hay una atestación legible" % celda
    # D98: un schema que no es el 2 no aporta entradas (nunca un error que pase ni una prueba).
    if not schema_vigente(doc):
        return "sin entradas para %s: schema %s, se esperaba %d" % (celda, _una_linea(repr(doc.get("schema")))[:20], SCHEMA)
    celdas = doc.get("celdas")
    e = celdas.get(celda) if isinstance(celdas, dict) else None
    if not isinstance(e, dict):
        return "sin entrada para %s" % celda
    if not isinstance(e.get("sello"), str) or e["sello"] != sello(celda, e):
        return "el sello de %s no cierra (la entrada se mezcló o se editó)" % celda
    if e.get("estado") != "pass":
        return "estado %r de %s, no pass" % (e.get("estado"), celda)
    if not utc_valida(e.get("creada_utc")):
        return "creada_utc de %s no es una fecha ISO UTC con Z" % celda
    if not isinstance(e.get("head"), str) or not RX_HEAD.fullmatch(e["head"]):
        return "head de %s no es un sha de 40 hexadecimales" % celda
    if e.get("digest") != digest:
        return "digest de otro árbol: atestado %s, actual %s" % (str(e.get("digest"))[:12], digest[:12])
    v = e.get("versiones")
    if not isinstance(v, dict) or set(v) != set(MAPA_PINS[celda]):
        return "pin propio distinto: las versiones de %s no son las de su celda (%s)" % (
            celda, ", ".join(sorted(v)) if isinstance(v, dict) else "no es un objeto")
    for k in MAPA_PINS[celda]:
        if v[k] != pins[k]:
            return "pin propio distinto: %s atestado %r, pin %r" % (k, v[k], pins[k])
    return None


def faltan_herramientas(celda, observadas):
    return [NOMBRES[k] for k in MAPA_PINS[celda] if not observadas.get(k)]


def pins_distintos(celda, observadas, pins):
    return ["%s observado %r, pin %r" % (k, observadas[k], pins[k])
            for k in MAPA_PINS[celda] if observadas.get(k) and observadas[k] != pins[k]]


# ---------------------------------------------------------------------------
# Contexto: todo lo que un subcomando necesita del repo, calculado una vez.
# ---------------------------------------------------------------------------
class Contexto:
    def __init__(self, ajeno_ok=False):
        self.top = toplevel()
        os.chdir(self.top)
        self.entradas = indice(self.top)
        _verificar_este(self.top, self.entradas, ajeno_ok)
        self.filtro, self.motivo_filtro = cargar_modulo(self.top, self.entradas, FILTRO, "affected_gates")
        self.digests = calcular_digests(self.entradas, self.filtro)
        self._pins = None

    @property
    def pins(self):
        if self._pins is None:
            self._pins = leer_pins(self.top)
        return self._pins

    def archivo(self, ruta=None):
        return ruta or os.path.join(self.top, ATESTACION)

    def afectadas(self, base):
        """(set de las 8 celdas, release, nota): filtro indeterminado, con excepción o sin base = todas."""
        todas = set(CELDAS)
        if self.filtro is None:
            return todas, False, "filtro no disponible (%s)" % self.motivo_filtro
        try:
            r = self.filtro.calcular_arbol(base, self.top)
            if r["estado"] != "decidido":
                return todas, False, "filtro indeterminado (%s)" % r.get("motivo")
            celdas = set(r["celdas"])
            if not celdas or not celdas <= todas:
                return todas, False, "filtro con salida inválida"
            return celdas, bool(r.get("release")), None
        except Exception as e:
            return todas, False, "filtro indeterminado (%s)" % str(e).splitlines()[0][:160]


def leer_doc(ruta):
    """(doc, None) o (None, motivo)."""
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, "no existe %s" % ATESTACION
    except (OSError, ValueError) as e:
        return None, str(e).splitlines()[0][:160]


def doc_de_revision(ctx, rev):
    """(doc, None) o (None, motivo): la atestación tal como está en `rev`."""
    p = subprocess.run(["git", "show", "%s:%s" % (rev, ATESTACION)], cwd=ctx.top, capture_output=True)
    if p.returncode != 0:
        return None, "no tiene %s" % ATESTACION
    try:
        return json.loads(_texto(p.stdout)), None
    except ValueError as e:
        return None, "ilegible: %s" % str(e).splitlines()[0][:160]


def arbol_sucio(top):
    """Los motivos por los que el árbol no es el índice (D48 incluye skip-worktree y assume-unchanged)."""
    motivos = []
    sucio = [r for r in _texto(_git(top, "status", "--porcelain=v1", "-z", "--untracked-files=normal")).split("\0") if r]
    if sucio:
        motivos.append("%d archivos modificados o sin trackear" % len(sucio))
    ocultos = [e for e in _texto(_git(top, "ls-files", "-v", "-z")).split("\0") if e[:1] == "S" or e[:1].islower()]
    if ocultos:
        motivos.append("%d archivos con skip-worktree o assume-unchanged" % len(ocultos))
    return motivos


def ahora_utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _una_linea(texto):
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", str(texto)).strip()


def _aviso(texto):
    """Una línea por stderr: lo ajeno que entra (rutas, refs, campos de otra rama) no controla la terminal."""
    print(_una_linea(texto), file=sys.stderr)


# ---------------------------------------------------------------------------
# Subcomandos.
# ---------------------------------------------------------------------------
def cmd_digest(a):
    ctx = Contexto()
    if a.celda:
        return ctx.digests[a.celda] + "\n", 0
    return "".join("%s\t%s\n" % (c, ctx.digests[c]) for c in CELDAS_LOCALES), 0


def cmd_verificar(a):
    ctx = Contexto()
    doc, motivo = leer_doc(ctx.archivo(a.archivo))
    if motivo is None:
        motivo = motivo_no_vigente(a.celda, doc, ctx.digests[a.celda], ctx.pins)
    else:
        motivo = "json ilegible: " + motivo
    if motivo:
        return "no vigente: %s\n" % _una_linea(motivo), 1
    return "vigente: %s (digest %s)\n" % (a.celda, ctx.digests[a.celda][:12]), 0


def _cargar_json(ruta, que):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise EntradaInvalida("no se pudo leer %s %s: %s" % (que, ruta, e))


def cmd_plan(a):
    ctx = Contexto()
    obs = _cargar_json(a.versiones, "--versiones")
    if not isinstance(obs, dict):
        raise EntradaInvalida("--versiones tiene que ser un objeto {pin: versión}")
    doc, _ = leer_doc(ctx.archivo(a.archivo))
    afectadas, _release, nota = ctx.afectadas(a.base)
    filas = []
    for c in CELDAS_LOCALES:
        vigente = None if a.todas else motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)
        if a.todas:
            por_que = "corrida completa (--todas)"
        elif c not in afectadas:
            filas.append((c, "no-afectada", "el filtro no la afecta"))
            continue
        elif vigente is None:
            filas.append((c, "vigente", "entrada vigente (digest %s)" % ctx.digests[c][:12]))
            continue
        else:
            por_que = ("afectada" if nota is None else nota + ", se asume afectada") + "; " + vigente
        faltan = faltan_herramientas(c, obs)
        distintos = pins_distintos(c, obs, ctx.pins)
        if faltan:
            filas.append((c, "no-corrido", "falta " + ", ".join(faltan)))
        elif distintos:
            filas.append((c, "correr-sin-atestar", "pin propio distinto: " + "; ".join(distintos)))
        else:
            filas.append((c, "correr", por_que))
    return "".join("%s\t%s\t%s\n" % (c, acc, _una_linea(m)) for c, acc, m in filas), 0


def _detalle_atestada(celda, e):
    txt = "digest %s, %ss, %s sobre %s" % (e["digest"][:12], e.get("segundos"), e.get("creada_utc"),
                                           str(e.get("head"))[:8])
    if celda == MACOS:
        sf3 = e.get("sf3")
        txt += "; tests %s, salteados por recurso %s, otros %s; sf3 %s" % (
            e.get("tests"), e.get("salteados_por_recurso"), e.get("salteados_otros"),
            "ausente (lo que depende del .sf3 no se probó)" if not sf3
            else "presente (origen %s, sha256 %s)" % (sf3.get("origen"), str(sf3.get("sha256"))[:12]))
    return txt


def cmd_estado(a):
    ctx = Contexto()
    doc, motivo_doc = leer_doc(ctx.archivo(a.archivo))
    afectadas, release, nota = ctx.afectadas(a.base)
    sucio = arbol_sucio(ctx.top)
    if sucio:
        _aviso("aviso: árbol sucio (%s): el digest sale del índice, no del disco" % "; ".join(sucio))
    if nota:
        _aviso("aviso: %s: toda celda cuenta como afectada" % nota)
    lineas = []
    if release:
        # D77: en un release, los mismos veredictos que el corte y el publish, por la misma función.
        fuente = ("el archivo", doc, "ok", None) if doc is not None else (
            "el archivo", None, "ausente" if motivo_doc.startswith("no existe") else "ilegible", motivo_doc)
        res = probada_para_release(ctx.digests, ctx.pins, [fuente], None)
        for c in CELDAS:
            if c in LINUX:
                lineas.append("%s: no-se-sabe: %s" % (c, res[c]["motivo"]))
            elif res[c]["ok"]:
                lineas.append("%s: atestada: %s" % (c, _detalle_atestada(c, doc["celdas"][c])))
            else:
                lineas.append("%s: falta: %s" % (c, res[c]["motivo"]))
        return "".join(_una_linea(l) + "\n" for l in lineas), 0
    for c in CELDAS:
        if c not in afectadas:
            lineas.append("%s: no-afectada: el filtro no la afecta" % c)
        elif c not in CELDAS_LOCALES:
            lineas.append("%s: corrida: no se sabe (la corre el CI)" % c)
        else:
            motivo = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)
            if motivo is None:
                lineas.append("%s: atestada: %s" % (c, _detalle_atestada(c, doc["celdas"][c])))
            else:
                estado = "falta" if c == "build" else "pendiente"
                lineas.append("%s: %s: %s" % (c, estado, motivo))
    return "".join(_una_linea(l) + "\n" for l in lineas), 0


def _validar_extra(celda, extra):
    if celda != MACOS:
        if extra:
            raise EntradaInvalida("%s no lleva campos extra" % celda)
        return {}
    if not isinstance(extra, dict) or set(extra) != {"tests", "salteados_por_recurso", "salteados_otros", "sf3"}:
        raise EntradaInvalida("el extra de %s lleva tests, salteados_por_recurso, salteados_otros y sf3" % MACOS)
    for k in ("tests", "salteados_por_recurso", "salteados_otros"):
        if not isinstance(extra[k], int) or isinstance(extra[k], bool) or extra[k] < 0:
            raise EntradaInvalida("extra.%s tiene que ser un entero >= 0" % k)
    sf3 = extra["sf3"]
    if sf3 is not None and (not isinstance(sf3, dict) or set(sf3) != {"sha256", "origen"}
                            or sf3["origen"] not in ORIGENES_SF3
                            or not isinstance(sf3["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", sf3["sha256"])):
        raise EntradaInvalida("extra.sf3 es null o {sha256, origen} con origen %s (nunca una ruta)" % " o ".join(ORIGENES_SF3))
    return {k: extra[k] for k in ("tests", "salteados_por_recurso", "salteados_otros", "sf3")}


def _validar_corrida(corrida):
    if not isinstance(corrida, dict) or not isinstance(corrida.get("celdas"), dict):
        raise EntradaInvalida("la corrida es un objeto con `celdas`")
    res = {}
    for c, r in corrida["celdas"].items():
        if c not in CELDAS_LOCALES:
            raise EntradaInvalida("celda desconocida %r" % c)
        if not isinstance(r, dict) or r.get("resultado") not in ("verde", "rojo", "no-corrida"):
            raise EntradaInvalida("%s: `resultado` es verde, rojo o no-corrida" % c)
        if r["resultado"] == "verde":
            seg = r.get("segundos")
            if not isinstance(seg, int) or isinstance(seg, bool) or seg < 0:
                raise EntradaInvalida("%s: `segundos` es un entero >= 0" % c)
            if not isinstance(r.get("versiones"), dict):
                raise EntradaInvalida("%s: `versiones` es un objeto {pin: versión observada}" % c)
            _validar_extra(c, r.get("extra"))
        res[c] = r
    return res


def cmd_registrar(a):
    ctx = Contexto()
    corrida = _cargar_json(a.corrida, "la corrida")
    res = _validar_corrida(corrida)
    arranque = corrida.get("arranque") or {}
    ruta = ctx.archivo(a.archivo)
    doc, motivo = leer_doc(ruta)
    if doc is None and os.path.exists(ruta):
        raise ErrorInterno("%s ilegible (%s): restaurarlo con git antes de registrar" % (ATESTACION, motivo))
    doc = doc if isinstance(doc, dict) else {}
    for c, r in res.items():
        if r["resultado"] in ("verde", "rojo") and (arranque.get("digests") or {}).get(c) != ctx.digests[c]:
            raise Rechazo("deriva: el digest de %s al arrancar (%s) no es el actual (%s): no se escribe nada" % (
                c, str((arranque.get("digests") or {}).get(c))[:12], ctx.digests[c][:12]))
    ahora = corrida.get("ahora", ahora_utc())
    if not utc_valida(ahora):
        raise EntradaInvalida("`ahora` es una fecha ISO UTC con Z (AAAA-MM-DDThh:mm:ssZ)")
    head = _texto(_git(ctx.top, "rev-parse", "HEAD")).strip()
    notas = []
    entradas = {}
    previas = doc.get("celdas") if isinstance(doc.get("celdas"), dict) else {}
    if previas and not schema_vigente(doc):
        notas.append("descartadas: el archivo es schema %s y no el %d: no aporta entradas" % (
            _una_linea(repr(doc.get("schema")))[:20], SCHEMA))
        previas = {}
    for c in CELDAS_LOCALES:
        if c in previas:
            m = motivo_no_vigente(c, {"schema": SCHEMA, "celdas": previas}, ctx.digests[c], ctx.pins)
            if m is None:
                entradas[c] = previas[c]
            else:
                notas.append("descartada: %s (%s)" % (c, m))
    for c in previas:
        if c not in CELDAS_LOCALES:
            notas.append("descartada: %s (no es una celda local)" % c)
    for c, r in res.items():
        if r["resultado"] == "rojo":
            if entradas.pop(c, None) is not None:
                notas.append("borrada: %s (dio rojo sobre su digest)" % c)
            else:
                notas.append("roja: %s (no había entrada vigente)" % c)
        elif r["resultado"] == "no-corrida":
            notas.append("no corrida: %s (no se toca)" % c)
        else:
            distintos = pins_distintos(c, r["versiones"], ctx.pins)
            if faltan_herramientas(c, r["versiones"]) or distintos:
                notas.append("verde sin atestar: %s (pin propio: %s)" % (
                    c, "; ".join(distintos) or "falta " + ", ".join(faltan_herramientas(c, r["versiones"]))))
                continue
            e = {"estado": "pass", "digest": ctx.digests[c],
                 "versiones": {k: r["versiones"][k] for k in MAPA_PINS[c]},
                 "segundos": r["segundos"], "creada_utc": ahora, "head": head}
            e.update(_validar_extra(c, r.get("extra")))
            e["sello"] = sello(c, e)
            entradas[c] = e
            notas.append("atestada: %s" % c)
    nuevas = {c: entradas[c] for c in CELDAS_LOCALES if c in entradas}
    for n in notas:
        _aviso(n)
    return json.dumps({"schema": SCHEMA, "celdas": nuevas}, indent=2, ensure_ascii=False) + "\n", 0


def cmd_resolver(a):
    top = toplevel()
    ruta_mh = os.path.join(top, _texto(_git(top, "rev-parse", "--git-path", "MERGE_HEAD")).strip())
    try:
        with open(ruta_mh) as f:
            merge_heads = [l.strip() for l in f if l.strip()]
    except OSError:
        merge_heads = []
    if not merge_heads:
        raise Rechazo("no hay un merge en curso (falta MERGE_HEAD): resolver sólo se usa en pleno merge")
    conflictos = {r.partition("\t")[2] for r in _texto(_git(top, "ls-files", "-u", "-z")).split("\0") if r}
    otros = sorted(conflictos - {ATESTACION})
    if otros:
        raise Rechazo("quedan otros archivos en conflicto, resolvelos antes: %s" % ", ".join(otros[:5]))
    ctx = Contexto()
    lados = []
    for nombre, rev in [("HEAD", "HEAD")] + [("MERGE_HEAD %s" % m[:8], m) for m in merge_heads]:
        doc, motivo = doc_de_revision(ctx, rev)
        if doc is None:
            _aviso("lado vacío: %s %s" % (nombre, motivo))
            doc = {}
        lados.append((nombre, doc if isinstance(doc, dict) else {}))
    celdas = {}
    for c in CELDAS_LOCALES:
        candidatas = []
        for nombre, doc in lados:
            m = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)
            if m is None:
                candidatas.append((nombre, doc["celdas"][c]))
            elif not (isinstance(doc.get("celdas"), dict) and c in doc["celdas"]):
                continue
            else:
                _aviso("descartada: %s de %s (%s)" % (c, nombre, m))
        if candidatas:
            mejor = candidatas[0]
            for cand in candidatas[1:]:
                k1, k2 = (bool(mejor[1].get("sf3")), mejor[1].get("creada_utc", "")), (bool(cand[1].get("sf3")), cand[1].get("creada_utc", ""))
                if k2 > k1:
                    mejor = cand
            celdas[c] = mejor[1]
            _aviso("conservada: %s de %s" % (c, mejor[0]))
            if schema_vigente(lados[0][1]) and isinstance(lados[0][1].get("celdas"), dict) and c not in lados[0][1]["celdas"]:
                _aviso("aviso: HEAD trae el bloque celdas sin %s: la prueba se toma de %s" % (c, mejor[0]))
        else:
            _aviso("sin prueba: %s (ningún lado la prueba para este árbol)" % c)
    return json.dumps({"schema": SCHEMA, "celdas": celdas}, indent=2, ensure_ascii=False) + "\n", 0


RX_BLOQUE = re.compile(r"^(\d+)/(\d+) Test:\s+(.*)$")
RX_SALTEADO = re.compile(r"^Skip (regular expression|return code)|^Test Skipped")
RX_GTEST_SKIP = re.compile(r"^.*:\d+: Skipped$")
RX_RESUMEN = re.compile(r"tests passed(?:, \d+ tests failed)? out of (\d+)")
RX_NO_CORRIO = re.compile(r"^\s*\d+ - .* \(Skipped\)\s*$")


def parsear_log(texto):
    """(tests, [mensaje de cada salteado]) de un LastTest.log de ctest."""
    bloques, actual = [], None
    for linea in texto.splitlines():
        if RX_BLOQUE.match(linea):
            actual = []
            bloques.append(actual)
        elif actual is not None:
            actual.append(linea)
    mensajes = []
    for b in bloques:
        if not any(RX_SALTEADO.match(l) for l in b):
            continue
        msg = ""
        for i, l in enumerate(b):
            if RX_GTEST_SKIP.match(l):
                sig = b[i + 1] if i + 1 < len(b) else ""
                msg = "" if sig.startswith("[  SKIPPED ]") else sig.strip()
                break
        mensajes.append(msg)
    return len(bloques), mensajes


def cmd_salteados(a):
    try:
        with open(a.log, encoding="utf-8", errors="replace") as f:
            texto = f.read()
    except OSError as e:
        raise ErrorInterno("no se pudo leer %s: %s" % (a.log, e))
    tests, mensajes = parsear_log(texto)
    if tests == 0:
        raise ErrorInterno("%s no tiene ningún test de ctest (se espera Testing/Temporary/LastTest.log)" % a.log)
    resumen = texto
    if a.resumen:
        try:
            with open(a.resumen, encoding="utf-8", errors="replace") as f:
                resumen = f.read()
        except OSError as e:
            raise ErrorInterno("no se pudo leer %s: %s" % (a.resumen, e))
    totales = RX_RESUMEN.findall(resumen)
    if totales and int(totales[-1]) != tests:
        raise ErrorInterno("el log tiene %d tests y el resumen de ctest dice %s" % (tests, totales[-1]))
    if a.resumen or totales:
        skipped = sum(1 for l in resumen.splitlines() if RX_NO_CORRIO.match(l))
        if skipped != len(mensajes):
            raise ErrorInterno("el log tiene %d tests salteados y ctest lista %d (Skipped)" % (len(mensajes), skipped))
    por_recurso = sum(1 for m in mensajes if m.startswith("sin "))
    out = {"tests": tests, "salteados_por_recurso": por_recurso, "salteados_otros": len(mensajes) - por_recurso}
    return json.dumps(out) + "\n", 0


def cmd_sf3(a):
    top = toplevel()
    if "WMA_GENERALUSER_SF3" in os.environ:
        ruta, origen = os.environ["WMA_GENERALUSER_SF3"], "WMA_GENERALUSER_SF3"
    else:
        ruta, origen = os.path.join(top, "..", *SF3_HERMANO), "../NoisyPad"
    try:
        with open(ruta, "rb") as f:
            datos = f.read()
    except OSError:
        datos = b""
    if not datos:
        return "null\n", 0
    return json.dumps({"sha256": hashlib.sha256(datos).hexdigest(), "origen": origen}) + "\n", 0


# ---------------------------------------------------------------------------
# «Probada para un release» (REQ-074 S4, AC-074.10 y .11; D77, D79): UNA función, que usan el corte, el publish,
# `gate-final` y `--estado`. Pura: no lee git ni red; sus fuentes de atestación le llegan ya leídas.
# ---------------------------------------------------------------------------
LINUX = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan")
NEUTRAS = ("success", "cancelled", "skipped")
CONCL_RELANZABLES = ("failure", "cancelled", "timed_out")  # las que `--failed` de un rerun acepta
FUENTE_ARBOL = "el árbol de S"
FUENTE_MASTER = "origin/master"
REF_MASTER = "refs/remotes/origin/master"
TOPE_DOC = 1024 * 1024
RX_CONCLUSION = re.compile(r"[a-z_]{1,40}")
RX_SHA_MIN = re.compile(r"[0-9a-f]{40}")
RX_TAG = re.compile(r"v[0-9][0-9A-Za-z.+-]{0,60}")


def _concl(valor):
    """La conclusión de un job como texto seguro: lo que no es un identificador de GitHub es «desconocida»."""
    return valor if isinstance(valor, str) and RX_CONCLUSION.fullmatch(valor) else "desconocida"


def _sf3_valido(sf3):
    return (isinstance(sf3, dict) and set(sf3) == {"sha256", "origen"} and sf3["origen"] in ORIGENES_SF3
            and isinstance(sf3["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", sf3["sha256"]) is not None)


def _resultado(ok, motivo, fuente, *clase):
    return {"ok": ok, "motivo": motivo, "fuente": fuente, "clase": tuple(clase)}


def _celda_linux(celda, jobs):
    if jobs is None:
        return _resultado(False, "no se sabe acá: lo dice el run del CI", None, "no-se-sabe")
    if celda not in jobs:
        return _resultado(False, "el job no figura en el run del CI", None, "relanzar")
    c = jobs[celda]
    if c == "success":
        return _resultado(True, "el job terminó en success en el run del CI", "run del CI", "ok")
    if c is None:
        return _resultado(False, "el job no terminó en el run del CI", None, "relanzar")
    return _resultado(False, "el job terminó en %s y no en success" % _concl(c), None, "relanzar")


def _bloqueo_local(celda, jobs):
    """El motivo si el job de una celda local en el run la bloquea; None si no suma ni resta."""
    if not jobs or celda not in jobs:
        return None
    c = jobs[celda]
    if c is None or (isinstance(c, str) and c in NEUTRAS):
        return None
    return "el job terminó en %s en el run del CI: bloquea aunque esté atestada" % _concl(c)


def _motivo_para_release(celda, doc, digest, pins):
    """None si la entrada de `celda` en `doc` la prueba para un release; si no, el motivo."""
    m = motivo_no_vigente(celda, doc, digest, pins)
    if m is None and celda == MACOS and not _sf3_valido(doc["celdas"][celda].get("sf3")):
        return "para un release: la entrada se corrió sin el .sf3 (o su sf3 está mal formado): lo que depende de él no se probó"
    return m


def probada_para_release(digests, pins, fuentes, jobs):
    """{celda: {ok, motivo, fuente, clase}} de las ocho celdas.

    digests: {celda local: digest} del árbol de S. fuentes: iterable perezoso de (nombre, doc, estado, motivo), en orden;
    estado es ok | ausente | invalida | ilegible, y sólo se consume lo que haga falta. jobs: {celda: conclusión}
    del run de S, o None si no hay run (uso local). Celda por celda vale la primera fuente que la pruebe."""
    razones = {c: [] for c in CELDAS_LOCALES}
    pruebas = {}
    pendientes = list(CELDAS_LOCALES)
    it = iter(fuentes)
    while pendientes:
        f = next(it, None)
        if f is None:
            break
        nombre, doc, estado, motivo = f
        for c in list(pendientes):
            if estado != "ok":
                razones[c].append((nombre, estado, motivo))
                continue
            m = _motivo_para_release(c, doc, digests[c], pins)
            if m is None:
                pruebas[c] = (nombre, doc["celdas"][c])
                pendientes.remove(c)
            else:
                razones[c].append((nombre, "vigente", m))
    res = {}
    for c in CELDAS:
        if c in LINUX:
            res[c] = _celda_linux(c, jobs)
            continue
        bloqueo = _bloqueo_local(c, jobs)
        if c in pruebas:
            nombre, e = pruebas[c]
            motivo = "atestada (digest %s) en %s" % (digests[c][:12], nombre)
            n = e.get("salteados_por_recurso")
            if c == MACOS and isinstance(n, int) and not isinstance(n, bool) and n > 0:
                motivo += "; %d tests salteados por recurso ausente: no bloquean" % n
            res[c] = _resultado(False, bloqueo, None, "relanzar") if bloqueo else _resultado(True, motivo, nombre, "ok")
            continue
        partes, roto, roto_en_s = [], False, False
        for nombre, estado, m in razones[c]:
            if estado == "ilegible":
                roto = True
                roto_en_s = roto_en_s or nombre == FUENTE_ARBOL
                partes.append("%s: no se puede leer (%s)" % (nombre, m))
            else:
                partes.append("%s: %s" % (nombre, m or "no existe"))
        # Una fuente ilegible que no es el árbol de S es una fuente menos: la salida por atestacion/<S> sigue ahí. Si lo
        # roto es el árbol de S (inmutable), además hay que sacarlo en un commit propio antes de correr el gate.
        clase = ["atestar"] + (["ilegible"] if roto else []) + (["arbol-roto"] if roto_en_s else [])
        motivo = "; ".join(partes) or "sin fuente de atestación"
        if bloqueo:
            motivo, clase = bloqueo + "; " + motivo, ["relanzar"] + clase
        res[c] = _resultado(False, motivo, None, *clase)
    return res


# --- las fuentes de atestación de un commit S, leídas de refs ya bajadas -----------------------------------------

def _commit_de_ref(top, ref):
    """El sha del commit al que apunta la ref completa, o None si no existe."""
    out = _texto(_git(top, "rev-parse", "--verify", "--quiet", ref + "^{commit}", ok=(0, 1))).strip()
    return out or None


def _es_ancestro(top, a, b):
    try:
        p = subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=top, capture_output=True)
    except OSError as e:
        raise ErrorInterno("no se pudo ejecutar git: %s" % e)
    if p.returncode not in (0, 1):
        raise ErrorInterno("`git merge-base --is-ancestor` salió con %d: %s" % (
            p.returncode, p.stderr.decode("utf-8", "replace").strip()))
    return p.returncode == 0


def _atestacion_en(top, commit):
    """(doc, estado, motivo) de la atestación tal como está en `commit` (sólo plumbing: nada se ejecuta)."""
    try:
        ent = _texto(_git(top, "ls-tree", "-z", commit, "--", ATESTACION)).rstrip("\0")
        if not ent:
            return None, "ausente", "no tiene %s" % ATESTACION
        meta, _, _ruta = ent.partition("\t")
        modo, tipo, blob = meta.split()
        if modo != "100644" or tipo != "blob":
            return None, "invalida", "%s no es un archivo regular (modo %s)" % (ATESTACION, _concl(modo))
        datos = _git(top, "cat-file", "blob", blob)
    except (ErrorInterno, ValueError) as e:
        return None, "ilegible", _una_linea(e)[:160]
    if len(datos) > TOPE_DOC:
        return None, "ilegible", "%s pesa más de %d bytes" % (ATESTACION, TOPE_DOC)
    try:
        return json.loads(_texto(datos)), "ok", None
    except (ValueError, RecursionError) as e:
        return None, "ilegible", "JSON roto: %s" % str(e).splitlines()[0][:100]


def _rama_de_atestacion(top, s, info):
    """La atestación de `origin/atestacion/<S>` si su punta desciende de S y difiere de S sólo en la atestación."""
    ref = "refs/remotes/origin/atestacion/" + s
    nombre = "atestacion/" + s[:12]
    try:
        tip = _commit_de_ref(top, ref)
        if tip is None:
            info["rama"] = "ausente"
            return (nombre, None, "ausente", "no existe la rama atestacion/%s" % s)
        info["punta"] = tip
        if tip == s or not _es_ancestro(top, s, tip):
            info["rama"] = "invalida"
            return (nombre, None, "invalida", "la punta de la rama no desciende de S")
        crudo = _texto(_git(top, "diff-tree", "-r", "--no-renames", "--raw", "-z", "--no-abbrev", s, tip))
    except ErrorInterno as e:
        info["rama"] = "ilegible"
        return (nombre, None, "ilegible", _una_linea(e)[:160])
    campos = crudo.split("\0")
    cambios = [(campos[i], campos[i + 1]) for i in range(0, len(campos) - 1, 2)]
    if len(cambios) != 1 or cambios[0][1] != ATESTACION:
        info["rama"] = "invalida"
        return (nombre, None, "invalida", "la rama no toca exactamente %s (cambios: %d)" % (ATESTACION, len(cambios)))
    meta = cambios[0][0].split()
    if len(meta) != 5 or meta[1] != "100644" or meta[4] not in ("A", "M"):
        info["rama"] = "invalida"
        return (nombre, None, "invalida", "la atestación de la rama no es un archivo regular (modo %s)" % _concl(
            meta[1] if len(meta) > 1 else ""))
    doc, estado, motivo = _atestacion_en(top, tip)
    info["rama"] = "valida" if estado == "ok" else estado
    return (nombre, doc, estado, motivo)


def linea_de_punta(top, tip):
    """D101 (D93.3): quién y cuándo dejó la punta de atestacion/<S> y qué dice git de su firma. Informa, no decide."""
    try:
        p = subprocess.run(["git", "log", "-1", "--format=%an%x00%cI%x00%G?", tip, "--"], cwd=top, capture_output=True)
    except OSError as e:
        return "punta de la rama %s: no se pudo leer (%s)" % (tip[:12], _seguro(e.strerror or e, 60))
    campos = _texto(p.stdout).rstrip("\n").split("\0")
    if p.returncode != 0 or len(campos) != 3:
        return "punta de la rama %s: no se pudo leer el commit" % tip[:12]
    autor, fecha, firma = campos
    return "punta de la rama %s: autor %s, fecha %s, firma %s (git %%G?; sin llaves en el runner sólo dice N: no decide)" % (
        tip[:12], _seguro(autor, 80), _seguro(fecha, 40), _seguro(firma, 4))


def fuentes_de(top, s, info):
    """El árbol de S, la punta de origin/master y la rama atestacion/<S>, en ese orden y sin leer lo que no hace falta."""
    doc, estado, motivo = _atestacion_en(top, s)
    yield (FUENTE_ARBOL, doc, estado, motivo)
    try:
        tip = _commit_de_ref(top, REF_MASTER)
        motivo = "falta %s" % REF_MASTER
    except ErrorInterno as e:
        tip, motivo = None, _una_linea(e)[:160]
    if tip is None:
        yield (FUENTE_MASTER, None, "ilegible", motivo)
    else:
        doc, estado, motivo = _atestacion_en(top, tip)
        yield (FUENTE_MASTER, doc, estado, motivo)
    yield _rama_de_atestacion(top, s, info)


# --- la salida de `probada`: TSV para quien la consume, mensaje para quien la lee --------------------------------

def _seguro(valor, largo=220):
    """Texto ajeno apto para un log y para el resumen de Actions: lista blanca, sin nada activo."""
    s = "".join(c if (c.isalnum() or c in " -_./,+=:();'") else "?" for c in str(valor))
    s = " ".join(re.sub(r":{2,}", ":", s).split())  # `::` al empezar una línea es un comando del runner
    return s if len(s) <= largo else s[:largo - 3] + "..."


def tsv_probada(res):
    return "".join("%s\t%s\t%s\t%s\t%s\n" % (
        c, "ok" if res[c]["ok"] else "no", "+".join(res[c]["clase"]), _seguro(res[c]["fuente"] or "-", 60),
        _seguro(res[c]["motivo"])) for c in CELDAS)


def _comandos_atestar(s, tag, rama, sacar_la_de_s=False):
    s12 = s[:12]
    cmds = []
    if rama in ("invalida", "ilegible"):
        cmds.append("git push origin --delete atestacion/%s" % s)
    cmds += ["git fetch origin",
             'git worktree add --detach "../atestacion-%s" %s' % (s12, "origin/atestacion/" + s if rama == "valida" else s),
             'cd "../atestacion-%s"' % s12,
             'cp "$(git rev-parse --git-common-dir)/../local.properties" .']
    if sacar_la_de_s and rama != "valida":
        # `registrar` se niega a leer una atestación rota: se saca en un commit propio para que el gate escriba una nueva.
        cmds += ["git rm -q .github/local-gate.json", 'git commit -m "ci: saca la atestacion ilegible de %s"' % s12]
    cmds += ["WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend",
             "git add .github/local-gate.json",
             'git commit -m "ci: atestacion de %s"' % s12,
             "git push origin HEAD:refs/heads/atestacion/%s" % s]
    cmds.append("gh workflow run publish.yml --ref %s" % tag if tag else "gh workflow run release-please.yml")
    return cmds


def mensaje_negativa(res, s, tag=None, run_id=None, jobs=None, rama=None, hay_fallido=False):
    """Las líneas de la negativa: cada celda con su motivo y los comandos exactos para salir."""
    mal = [c for c in CELDAS if not res[c]["ok"]]
    clases = {k for c in mal for k in res[c]["clase"]}
    roto_en_s = any("arbol-roto" in res[c]["clase"] for c in mal)
    out = ["NO probada para un release: %s (%d de 8 celdas sin probar)" % (s[:12], len(mal))]
    if "entorno" in clases or "sin-salida" in clases:
        out.append("  las ocho celdas (%s): %s" % (", ".join(mal), _seguro(res[mal[0]]["motivo"])))
    else:
        out += ["  - %s: %s" % (c, _seguro(res[c]["motivo"])) for c in mal]
    if "sin-salida" in clases:
        out += ["", "Este commit no tiene el gate por celda: no tiene salida. Hay que cortar otra versión."]
        return out
    if "entorno" in clases:
        out += ["", "Corregí lo anterior y volvé a correr la comprobación."]
        return out
    if "atestar" in clases or rama == "ilegible":
        celdas = [c for c in mal if "atestar" in res[c]["clase"]]
        out += ["", "Para atestar %s sobre %s (worktree suelto fuera del repo; gate.sh necesita local.properties,"
                    " que un worktree nuevo no trae):" % (", ".join(celdas) or "las celdas", s)]
        out += ["    " + k for k in _comandos_atestar(s, tag, rama, roto_en_s)]
    rerun = [c for c in mal if "relanzar" in res[c]["clase"]]
    if rerun:
        if run_id is None:
            out += ["", "No hay run de ci.yml para %s en master: sin él Linux no se puede probar; esperá a que corra." % s[:12]]
        else:
            fallidos = [c for c in rerun if (jobs or {}).get(c) in CONCL_RELANZABLES]
            sin_terminar = [c for c in rerun if c in (jobs or {}) and jobs[c] is None]
            sin_correr = [c for c in rerun if c not in fallidos and c not in sin_terminar]
            out += ["", "Celdas del run %d sin success: %s." % (run_id, ", ".join(rerun))]
            if fallidos:
                out += ["  los que fallaron o se cancelaron (%s):" % ", ".join(fallidos), "    gh run rerun %d --failed" % run_id]
            if sin_terminar:
                out.append("  %s: el job no terminó; esperá a que termine el run y volvé a disparar." % ", ".join(sin_terminar))
            if sin_correr and hay_fallido:
                # needs: changes -> un job del que dependen falló: quedaron skipped por la dependencia y `--failed` los relanza.
                out.append("  %s: no corrieron porque un job del que dependen falló o se canceló en ese run%s" % (
                    ", ".join(sin_correr), "; el mismo comando los relanza." if fallidos else ":"))
                if not fallidos:
                    out.append("    gh run rerun %d --failed" % run_id)
            elif sin_correr:
                out += ["  %s: ese commit no corrió esa celda en el CI (skipped o ausente) y relanzar el run"
                        " no la hace correr: la salida es un commit nuevo, otra versión." % ", ".join(sin_correr)]
            if fallidos or (sin_correr and hay_fallido):
                out.append("  y después volvé a disparar el workflow.")
    if "ilegible" in clases:
        out += ["", "Lo que no se puede leer no cuenta como probado."]
        if roto_en_s:
            out += ["  El .github/local-gate.json del árbol de S no se puede leer: S no cambia, por eso los comandos de"
                    " arriba lo sacan en un commit propio antes de correr el gate."]
        out += ["  Si es la rama atestacion/<S>: se borra y se rehace con los comandos de arriba (el primero la borra)."
                " Si es origin/master: se arregla en master, aparte; no impide atestar S, la rama atestacion/<S> la prueba."]
    return out


def resumen_markdown(res, lineas_extra, s, titulo="Probada para un release", informe=()):
    out = ["### %s: %s" % (titulo, s[:12]), "", "| celda | estado | fuente | motivo |", "|---|---|---|---|"]
    for c in CELDAS:
        r = res[c]
        out.append("| %s | %s | %s | %s |" % (c, "ok" if r["ok"] else "NO", _seguro(r["fuente"] or "-", 60), _seguro(r["motivo"])))
    if informe:
        out += [""] + ["- " + l for l in informe]
    if lineas_extra:
        out += ["", "```"] + lineas_extra + ["```"]
    return "\n".join(out) + "\n"


def _agregar(ruta, texto):
    try:
        with open(ruta, "a", encoding="utf-8", errors="replace") as f:
            f.write(texto)
    except OSError as e:
        raise ErrorInterno("no se pudo escribir el resumen %s: %s" % (ruta, e.strerror or e))


def _informar(res, s, a, run_id, jobs, rama, hay_fallido=False, informe=()):
    todas = all(r["ok"] for r in res.values())
    lineas = [] if todas else mensaje_negativa(res, s, getattr(a, "tag", None), run_id, jobs, rama, hay_fallido)
    for l in list(informe) + lineas:
        print(l, file=sys.stderr)
    if getattr(a, "resumen", None):
        _agregar(a.resumen, resumen_markdown(res, lineas, s, informe=informe))
    return tsv_probada(res), 0 if todas else 1


def _negar_todo(motivo, s, clase, a):
    res = {c: _resultado(False, motivo, None, clase) for c in CELDAS}
    return _informar(res, s, a, None, None, None)


def _leer_jobs(ruta, s):
    """({celda: conclusión}, run_id, hay_fallido) del archivo de `jobs-del-run`; falla si no es del mismo S."""
    try:
        with open(ruta, "rb") as f:
            crudo = f.read(TOPE_DOC + 1)
    except OSError as e:
        raise EntradaInvalida("no se pudo leer el archivo de jobs: %s" % (e.strerror or e))
    if len(crudo) > TOPE_DOC:
        raise EntradaInvalida("el archivo de jobs pesa demasiado")
    try:
        doc = json.loads(crudo.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        raise EntradaInvalida("el archivo de jobs no es JSON")
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not all(k in CELDAS and (v is None or isinstance(v, str)) for k, v in jobs.items()):
        raise EntradaInvalida("el archivo de jobs no trae {jobs: {celda: conclusión}}")
    if s is not None and doc.get("sha") != s:
        raise EntradaInvalida("el archivo de jobs no es del sha %s (dice %s): los jobs de otro commit no prueban S" % (
            s[:12], _seguro(doc.get("sha"), 12)))
    hay_fallido = doc.get("hay_fallido", False)
    if not isinstance(hay_fallido, bool):
        raise EntradaInvalida("el archivo de jobs trae un hay_fallido que no es booleano")
    run_id = doc.get("run_id")
    return jobs, run_id if isinstance(run_id, int) and not isinstance(run_id, bool) else None, hay_fallido


def cmd_probada(a):
    s = a.sha
    if not RX_SHA_MIN.fullmatch(s):
        return _negar_todo("el sha pedido no son 40 hexadecimales en minúscula", "0" * 40, "entorno", a)
    if a.tag is not None and not RX_TAG.fullmatch(a.tag):
        raise EntradaInvalida("--tag no es un nombre de tag v<versión>")
    try:
        top = toplevel()
        if _texto(_git(top, "rev-parse", "--is-shallow-repository")).strip() != "false":
            return _negar_todo("el clon es shallow: no se puede leer la historia para juzgar la descendencia de la rama (git fetch --unshallow origin)", s, "entorno", a)
        head = _texto(_git(top, "rev-parse", "--verify", "HEAD")).strip()
        if head != s:
            return _negar_todo("HEAD (%s) no es S (%s): la comprobación corre con el checkout de S" % (head[:12], s[:12]), s, "entorno", a)
        if subprocess.run(["git", "diff-index", "--cached", "--quiet", "HEAD", "--"], cwd=top).returncode != 0:
            return _negar_todo("el índice difiere de HEAD: el digest sale del índice", s, "entorno", a)
        tip = _commit_de_ref(top, REF_MASTER)
        if tip is None:
            return _negar_todo("no se puede leer %s: falta la ref (¿git fetch origin?)" % REF_MASTER, s, "entorno", a)
        if not _es_ancestro(top, s, tip):
            return _negar_todo("S no es ancestro de origin/master: el commit no llegó a master", s, "entorno", a)
        try:
            jobs, run_id, hay_fallido = _leer_jobs(a.jobs, s)
        except EntradaInvalida as e:
            return _negar_todo(str(e), s, "entorno", a)
        ctx = Contexto(ajeno_ok=True)
        if ESTE not in {r for _m, _b, r in ctx.entradas} or ctx.filtro is None:
            return _negar_todo("el árbol de S no trae el filtro ni el script del gate por celda (%s): es un commit anterior" % (
                ctx.motivo_filtro or ESTE), s, "sin-salida", a)
        info = {}
        res = probada_para_release(ctx.digests, ctx.pins, fuentes_de(top, s, info), jobs)
        informe = [linea_de_punta(top, info["punta"])] if info.get("punta") else []
    except ErrorInterno as e:
        return _negar_todo("no se puede leer el árbol de S: %s" % _una_linea(e)[:160], s, "entorno", a)
    return _informar(res, s, a, run_id, jobs, info.get("rama"), hay_fallido, informe)


def cmd_probada_pr(a):
    """El modo del PR de release (`gate-final`): una sola fuente, el árbol del checkout; los jobs, de `needs`."""
    ctx = Contexto()
    s = _texto(_git(ctx.top, "rev-parse", "--verify", "HEAD")).strip()
    jobs, _, _ = _leer_jobs(a.jobs, None)
    doc, estado, motivo = _atestacion_en(ctx.top, "HEAD")
    res = probada_para_release(ctx.digests, ctx.pins, [(FUENTE_ARBOL, doc, estado, motivo)], jobs)
    if a.resumen:
        _agregar(a.resumen, resumen_markdown(res, [], s, "Probada para un release (PR)"))
    return tsv_probada(res), 0 if all(r["ok"] for r in res.values()) else 1


# ---------------------------------------------------------------------------
# La API de GitHub (sólo GET, por `gh`): el run de S, los PR de release y el tag. Todo lo que dice la API es dato:
# se valida su forma antes de usarlo y una lectura rota nunca es «terminó», «sin corte» ni «el tag está bien».
# ---------------------------------------------------------------------------
CI_WORKFLOW = "ci.yml"
RAMA_RELEASE = "release-please--branches--master"
LABEL_PENDING = "autorelease: pending"
RX_REPO = re.compile(r"(?!\.{1,2}/)[A-Za-z0-9_.-]{1,100}/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}")
POR_PAGINA = 100
TOPE_PAGINAS = 100
RC_REINTENTAR = 10
RC_DEFINITIVA = 11


class LecturaRota(Exception):
    """La API no contestó, contestó otra cosa o dejó una lectura a medias."""


class Reintentar(Exception):
    """jobs-del-run: todavía no, o la API no se pudo leer; vale volver a preguntar (rc 10)."""


class Definitiva(Exception):
    """jobs-del-run: una negativa que esperar no arregla (rc 11)."""


def _repo():
    r = os.environ.get("GITHUB_REPOSITORY", "")
    if not RX_REPO.fullmatch(r):
        raise LecturaRota("GITHUB_REPOSITORY falta o no es dueño/repo")
    return r


def _gh(endpoint):
    try:
        p = subprocess.run(["gh", "api", "--method", "GET", "-H", "Accept: application/vnd.github+json", endpoint],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        raise LecturaRota("no se pudo ejecutar gh: %s" % _seguro(type(e).__name__))
    if p.returncode != 0:
        raise LecturaRota("gh api salió con %d: %s" % (
            p.returncode, _seguro((p.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[0], 120)))
    try:
        return json.loads(p.stdout.decode("utf-8"))
    except (ValueError, RecursionError):
        raise LecturaRota("la respuesta de la API no es JSON")


def _paginar(base, clave):
    """Los items de TODAS las páginas de `base`. Con `clave` el cuerpo es {total_count, <clave>: [...]} y el total se
    comprueba contra lo leído; sin ella es una lista y se lee hasta una página de menos de 100."""
    items, total = [], None
    for pagina in range(1, TOPE_PAGINAS + 1):
        d = _gh("%s&per_page=%d&page=%d" % (base, POR_PAGINA, pagina))
        if clave:
            if not isinstance(d, dict) or not isinstance(d.get(clave), list) or not isinstance(d.get("total_count"), int) \
                    or isinstance(d.get("total_count"), bool):
                raise LecturaRota("la respuesta no trae total_count y %s" % clave)
            if total is not None and d["total_count"] != total:
                raise LecturaRota("total_count cambió entre páginas (%d y %d)" % (total, d["total_count"]))
            total, pag = d["total_count"], d[clave]
        elif isinstance(d, list):
            pag = d
        else:
            raise LecturaRota("la respuesta no es una lista")
        items += pag
        if total is not None:
            if len(items) == total:
                return items
            if len(items) > total:
                raise LecturaRota("la API devolvió más items (%d) que su total_count (%d)" % (len(items), total))
            if len(pag) < POR_PAGINA:
                raise LecturaRota("paginado incompleto: leí %d de %d" % (len(items), total))
        elif len(pag) < POR_PAGINA:
            return items
    raise LecturaRota("más de %d páginas" % TOPE_PAGINAS)


def _escribir_json_atomico(ruta, doc):
    tmp = "%s.tmp.%d" % (ruta, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, ruta)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise ErrorInterno("no se pudo escribir %s: %s" % (ruta, e.strerror or e))


def _jobs_de_celdas(jobs, s):
    """{celda: (status, conclusión)} de los jobs de un run; una forma rara o un job de otro commit es negativa."""
    celdas = {}
    for j in jobs:
        if not isinstance(j, dict):
            raise Definitiva("un job de la API no es un objeto")
        nombre, status, hs = j.get("name"), j.get("status"), j.get("head_sha")
        if not all(isinstance(x, str) and x for x in (nombre, status, hs)):
            raise Definitiva("un job de la API no trae name, status o head_sha")
        if hs != s:
            raise Definitiva("el job %s es del commit %s y no de S (%s)" % (_seguro(nombre, 40), _seguro(hs, 12), s[:12]))
        concl = None
        if status == "completed":
            concl = j.get("conclusion")
            if not isinstance(concl, str) or not concl:
                raise Definitiva("el job %s terminó sin conclusión legible" % _seguro(nombre, 40))
        if nombre in CELDAS:
            if nombre in celdas:
                raise Definitiva("la celda %s figura dos veces en el run" % nombre)
            celdas[nombre] = (status, concl)
    return celdas


def cmd_jobs_del_run(a):
    s = a.sha
    if not RX_SHA_MIN.fullmatch(s):
        raise EntradaInvalida("--sha tiene que ser un commit de 40 hexadecimales en minúscula")
    try:
        repo = _repo()
        runs = _paginar("repos/%s/actions/workflows/%s/runs?head_sha=%s&event=push" % (repo, CI_WORKFLOW, s), "workflow_runs")
        cand = []
        for r in runs:
            if not isinstance(r, dict):
                raise LecturaRota("un run de la API no es un objeto")
            if r.get("head_sha") == s and r.get("event") == "push" and r.get("head_branch") == "master":
                if not all(isinstance(r.get(k), int) and not isinstance(r.get(k), bool) for k in ("id", "run_number")) \
                        or not isinstance(r.get("status"), str):
                    raise Definitiva("el run de S no trae id, run_number y status")
                cand.append(r)
        if not cand:
            raise Reintentar("todavía no hay un run push de %s para %s en master" % (CI_WORKFLOW, s[:12]))
        run = max(cand, key=lambda r: r["run_number"])
        rid = run["id"]
        todos = _paginar("repos/%s/actions/runs/%d/jobs?filter=latest" % (repo, rid), "jobs")
        celdas = _jobs_de_celdas(todos, s)
        hay_fallido = any(j["status"] == "completed" and j["conclusion"] in CONCL_RELANZABLES for j in todos)
    except LecturaRota as e:
        raise Reintentar("la API no se pudo leer: %s" % e)
    if run["status"] == "completed":
        rerun = "`gh run rerun %d --failed`" % rid
    else:
        rerun = "esperá a que el run termine (o cancelalo con `gh run cancel %d`) y después `gh run rerun %d --failed`" % (rid, rid)
    salida = ("Esperá a que el run termine; si quedó colgado, cancelalo (`gh run cancel %d`) y después relanzá lo fallido "
              "(`gh run rerun %d --failed`: GitHub lo rechaza con el run en curso)." % (rid, rid))
    for c in CELDAS:
        if c in celdas and celdas[c][0] == "completed":
            concl = celdas[c][1]
            if (c in LINUX and concl != "success") or (c not in LINUX and concl not in NEUTRAS):
                if concl in CONCL_RELANZABLES:
                    raise Definitiva("la celda %s terminó en %s en el run %d: no sale verde sin relanzarla. "
                                     "Para relanzarla: %s." % (c, _concl(concl), rid, rerun))
                if hay_fallido:
                    raise Definitiva("la celda %s terminó en %s en el run %d: quedó sin correr porque un job del que depende "
                                     "falló o se canceló. Para relanzarlo con sus dependientes: %s." % (
                                         c, _concl(concl), rid, rerun))
                raise Definitiva("la celda %s terminó en %s en el run %d: ese commit no la corrió en el CI y relanzar el "
                                 "run no la hace correr. La salida es un commit nuevo, otra versión." % (c, _concl(concl), rid))
    faltan = [c for c in CELDAS if c not in celdas or celdas[c][0] != "completed"]
    if faltan and run["status"] != "completed":
        raise Reintentar("todavía no terminaron: %s (run %d). %s" % (", ".join(faltan), rid, salida))
    _escribir_json_atomico(a.salida, {"sha": s, "run_id": rid, "run_number": run["run_number"],
                                      "jobs": {c: celdas[c][1] for c in CELDAS if c in celdas},
                                      "hay_fallido": hay_fallido})
    return "run %d de %s: %d de 8 celdas con job\n" % (rid, CI_WORKFLOW, len(celdas)), 0


TOPE_ANCESTROS = 30


def _verdes_de_run(jobs, s):
    """Las celdas cuyo job (último intento) terminó en `success`; una celda repetida no es verde (no se sabe cuál vale)."""
    nombres, verdes = [], set()
    for j in jobs:
        if not isinstance(j, dict):
            raise LecturaRota("un job de la API no es un objeto")
        nombre, status, hs = j.get("name"), j.get("status"), j.get("head_sha")
        if not all(isinstance(x, str) and x for x in (hs, nombre, status)):
            raise LecturaRota("un job de la API no trae name, status o head_sha")
        if s != hs:
            raise LecturaRota("el job %s es del commit %s y no de %s" % (_seguro(nombre, 40), _seguro(hs, 12), s[:12]))
        if nombre in CELDAS:
            nombres.append(nombre)
            if status == "completed" and j.get("conclusion") == "success":
                verdes.add(nombre)
    return {c for c in verdes if nombres.count(c) == 1}


def cmd_bases_verdes(a):
    """AC-074.9: por celda, el primero de los ancestros dados (del más nuevo al más viejo) cuyo run `push` de master tiene
    ese job en `success`. Sólo el job del último intento: nunca `steps`, nunca la conclusión del run, nunca `skipped`."""
    if not a.shas or len(a.shas) > TOPE_ANCESTROS:
        raise EntradaInvalida("hay que pasar de 1 a %d commits" % TOPE_ANCESTROS)
    if not all(RX_SHA_MIN.fullmatch(s) for s in a.shas):
        raise EntradaInvalida("cada commit tiene que ser de 40 hexadecimales en minúscula")
    base = {}
    try:
        repo = _repo()
        for s in a.shas:
            if len(base) == len(CELDAS):
                break
            runs = _paginar("repos/%s/actions/workflows/%s/runs?head_sha=%s&event=push" % (repo, CI_WORKFLOW, s), "workflow_runs")
            cand = []
            for r in runs:
                if not isinstance(r, dict):
                    raise LecturaRota("un run de la API no es un objeto")
                if r.get("event") == "push" and r.get("head_branch") == "master" and r.get("head_sha") == s:
                    if not all(isinstance(r.get(k), int) and not isinstance(r.get(k), bool) for k in ("id", "run_number")):
                        raise LecturaRota("un run de la API no trae id y run_number")
                    cand.append(r)
            if not cand:
                continue
            ultimo = max(cand, key=lambda r: r["run_number"])
            jobs = _paginar("repos/%s/actions/runs/%d/jobs?filter=latest" % (repo, ultimo["id"]), "jobs")
            for c in sorted(_verdes_de_run(jobs, s)):
                base.setdefault(c, s)
    except LecturaRota as e:
        raise ErrorInterno("la API no se pudo leer: %s" % e)
    return "".join("%s\t%s\n" % (c, base.get(c, "-")) for c in CELDAS), 0


def _forma_pr(p):
    ok = (isinstance(p, dict) and isinstance(p.get("number"), int) and not isinstance(p.get("number"), bool)
          and (p.get("merged_at") is None or isinstance(p.get("merged_at"), str)) and isinstance(p.get("labels"), list)
          and all(isinstance(l, dict) and isinstance(l.get("name"), str) for l in p["labels"]))
    if not ok:
        raise LecturaRota("un PR de la API no trae number, merged_at y labels con la forma esperada")


def cmd_pr_de_release(a):
    try:
        repo = _repo()
        prs = _paginar("repos/%s/pulls?state=closed&base=master&sort=created&direction=asc" % repo, None)
        cand = []
        for p in prs:
            _forma_pr(p)
            if p["merged_at"] is not None and any(l["name"] == LABEL_PENDING for l in p["labels"]):
                cand.append(p)
        if len(cand) > 1:
            raise Rechazo("hay %d PR mergeados con la label %s (%s): no se sabe cuál cortar; resolvelo a mano" % (
                len(cand), LABEL_PENDING, ", ".join("#%d" % p["number"] for p in cand)))
        if not cand:
            _aviso("sin corte: ningún PR mergeado con la label %s" % LABEL_PENDING)
            return "corte=false\n", 0
        p = cand[0]
        head, base = p.get("head"), p.get("base")
        sha = p.get("merge_commit_sha")
        if not (isinstance(sha, str) and RX_SHA_MIN.fullmatch(sha)):
            raise Rechazo("el PR #%d no trae un merge_commit_sha de 40 hexadecimales" % p["number"])
        if not (isinstance(base, dict) and base.get("ref") == "master"):
            raise Rechazo("el PR #%d no es contra master" % p["number"])
        if not (isinstance(head, dict) and head.get("ref") == RAMA_RELEASE):
            raise Rechazo("el PR #%d no sale de la rama %s" % (p["number"], RAMA_RELEASE))
        hrepo = head.get("repo")
        if not (isinstance(hrepo, dict) and hrepo.get("full_name") == repo):
            raise Rechazo("el PR #%d no sale de este repo: la label la puede poner cualquiera" % p["number"])
    except LecturaRota as e:
        raise Rechazo("no se pudieron leer los PR de release: %s" % e)
    return "corte=true\nsha=%s\npr=%d\n" % (sha, p["number"]), 0


def _version_de(top, s):
    lineas = [l for l in _texto(_git(top, "show", "%s:gradle.properties" % s)).splitlines() if l.startswith("version=")]
    if len(lineas) != 1 or not lineas[0][len("version="):].strip():
        raise Rechazo("gradle.properties de %s no tiene exactamente una línea version=" % s[:12])
    return lineas[0][len("version="):].strip()


def cmd_tag_apunta(a):
    t, s = a.tag, a.sha
    if not RX_TAG.fullmatch(t):
        raise EntradaInvalida("--tag tiene que ser v<versión>")
    if not RX_SHA_MIN.fullmatch(s):
        raise EntradaInvalida("--sha tiene que ser un commit de 40 hexadecimales en minúscula")
    salida = ("Para salir, borrá el release y el tag y volvé a cortar: `gh release delete %s --yes` (si hay release) y "
              "`git push origin :refs/tags/%s`." % (t, t))
    try:
        repo = _repo()
        d = _gh("repos/%s/git/ref/tags/%s" % (repo, t))
        if not isinstance(d, dict) or d.get("ref") != "refs/tags/" + t or not isinstance(d.get("object"), dict):
            raise LecturaRota("la API no devolvió exactamente el ref refs/tags/%s" % t)
        obj = d["object"]
        for _ in range(5):
            if obj.get("type") != "tag":
                break
            if not (isinstance(obj.get("sha"), str) and RX_SHA_MIN.fullmatch(obj["sha"])):
                raise LecturaRota("el tag anotado no trae un sha")
            d = _gh("repos/%s/git/tags/%s" % (repo, obj["sha"]))
            if not isinstance(d, dict) or not isinstance(d.get("object"), dict):
                raise LecturaRota("la API no devolvió el objeto del tag anotado")
            obj = d["object"]
        if obj.get("type") != "commit" or not (isinstance(obj.get("sha"), str) and RX_SHA_MIN.fullmatch(obj["sha"])):
            raise LecturaRota("el tag no apunta a un commit")
    except LecturaRota as e:
        raise Rechazo("no se pudo leer el tag %s: %s" % (t, e))
    if obj["sha"] != s:
        raise Rechazo("el tag %s apunta a %s y no al commit verificado %s. %s" % (t, obj["sha"][:12], s[:12], salida))
    version = _version_de(toplevel(), s)
    if t != "v" + version:
        raise Rechazo("el tag %s no es v más la version= de gradle.properties de %s (%s). %s" % (
            t, s[:12], _seguro(version, 40), salida))
    return "el tag %s apunta a %s y es v%s\n" % (t, s[:12], _seguro(version, 40)), 0


# ---------------------------------------------------------------------------
# CLI.
# ---------------------------------------------------------------------------
def _parser():
    p = argparse.ArgumentParser(
        prog="gate-attestation.py", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="La atestación por celda del gate local (digest, sello, plan, estado, resolutor). "
                    "Nunca escribe .github/local-gate.json: imprime el documento por stdout.",
        epilog="rc 0 hecho · 1 «no» (verificar: no vigente; resolver: se niega; registrar: deriva) · "
               "2 uso o entrada mal formada · 3 error interno. Un error interno nunca es «vigente» ni «no vigente».")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="SUBCOMANDO")

    def nuevo(nombre, ayuda):
        return sub.add_parser(nombre, help=ayuda, description=ayuda)

    s = nuevo("digest", "imprime el digest de una celda, o los cuatro como TSV `celda<TAB>digest`")
    s.add_argument("celda", nargs="?", choices=CELDAS_LOCALES)
    s = nuevo("verificar", "rc 0 si la entrada de CELDA prueba este árbol; rc 1 con el motivo en una línea")
    s.add_argument("celda", choices=CELDAS_LOCALES)
    s.add_argument("--archivo", help="la atestación a leer (default: .github/local-gate.json del repo)")
    s = nuevo("plan", "TSV `celda<TAB>acción<TAB>motivo`, acción: no-afectada | vigente | correr | "
                      "correr-sin-atestar | no-corrido")
    s.add_argument("--base", required=True, help="ref base del filtro (modo árbol)")
    s.add_argument("--versiones", required=True, metavar="ARCHIVO",
                   help="JSON {pin: versión observada}; vacía o ausente = herramienta que falta")
    s.add_argument("--todas", action="store_true", help="corrida completa: ignora el filtro y las vigentes")
    s.add_argument("--archivo", help="la atestación a leer (default: .github/local-gate.json del repo)")
    s = nuevo("registrar", "emite el documento resultante de una corrida (nunca lo escribe). La corrida es un "
                           "JSON {arranque: {digests: {celda: digest}}, ahora?, celdas: {celda: {resultado: "
                           "verde|rojo|no-corrida, segundos, versiones: {pin: observada}, extra?}}}; "
                           "extra de cpp-tests-macos: {tests, salteados_por_recurso, salteados_otros, sf3}")
    s.add_argument("--corrida", required=True, metavar="ARCHIVO", help="el JSON de la corrida")
    s.add_argument("--archivo", help="la atestación actual (default: .github/local-gate.json del repo)")
    s = nuevo("estado", "una línea `celda: estado: motivo` por cada una de las 8 celdas")
    s.add_argument("--base", required=True, help="ref base del filtro (modo árbol)")
    s.add_argument("--archivo", help="la atestación a leer (default: .github/local-gate.json del repo)")
    s = nuevo("probada", "¿está S probado para un release? Corre en un checkout de S (el script puede ser de otro "
                         "checkout, con `python3 -I`): stdout una fila TSV `celda<TAB>ok|no<TAB>clase<TAB>fuente<TAB>motivo` "
                         "por celda, stderr la negativa con los comandos de salida; rc 0 sólo si las ocho están probadas")
    s.add_argument("--sha", required=True, help="el commit S (40 hexadecimales en minúscula); HEAD tiene que ser S")
    s.add_argument("--jobs", required=True, metavar="ARCHIVO", help="el JSON que deja `jobs-del-run` para S")
    s.add_argument("--resumen", metavar="ARCHIVO", help="agrega el veredicto en markdown (GITHUB_STEP_SUMMARY)")
    s.add_argument("--tag", help="el tag a publicar: la salida de la negativa vuelve a disparar `publish` sobre él")
    s = nuevo("probada-pr", "lo mismo para el PR de release (`gate-final`): una sola fuente, el árbol del checkout; "
                            "los jobs salen del `needs` del PR")
    s.add_argument("--jobs", required=True, metavar="ARCHIVO", help="JSON {jobs: {celda: resultado}}")
    s.add_argument("--resumen", metavar="ARCHIVO")
    s = nuevo("jobs-del-run", "lee por `gh` el run push de %s de S y deja el JSON {sha, run_id, run_number, jobs: "
                              "{celda: conclusión}, hay_fallido}; rc 0 terminó, 10 todavía no o la API no se pudo leer (reintentar), "
                              "11 negativa definitiva" % CI_WORKFLOW)
    s.add_argument("--sha", required=True, help="el commit S (40 hexadecimales en minúscula)")
    s.add_argument("--salida", required=True, metavar="ARCHIVO", help="dónde dejar el JSON (se escribe entero o no se escribe)")
    s = nuevo("bases-verdes", "AC-074.9: TSV `celda<TAB>sha|-` por celda: el primero de los commits dados (del más nuevo al más "
                              "viejo, tope %d) cuyo run push de %s en master tiene ese job en success (último intento)" % (TOPE_ANCESTROS, CI_WORKFLOW))
    s.add_argument("shas", nargs="+", metavar="SHA")
    nuevo("pr-de-release", "el PR de release mergeado con la label `autorelease: pending`: líneas clave=valor aptas para "
                           "GITHUB_OUTPUT (corte=false, o corte=true, sha= y pr=); rc 1 si son más de uno o no se pudo leer")
    s = nuevo("tag-apunta", "rc 0 si el tag T apunta a S (dereferenciado) y es v + la version= de gradle.properties de S; "
                            "si no, rc 1 con los comandos para borrar el tag y el release")
    s.add_argument("--tag", required=True)
    s.add_argument("--sha", required=True)
    nuevo("resolver", "en pleno merge, emite la atestación que prueba el árbol resultante (stdout) y qué "
                      "conservó y descartó (stderr)")
    s = nuevo("salteados", "desde un LastTest.log de ctest, JSON con tests, salteados_por_recurso y salteados_otros")
    s.add_argument("log")
    s.add_argument("--resumen", metavar="ARCHIVO", help="la salida de ctest, para cruzar los (Skipped)")
    nuevo("sf3", "el recurso GeneralUser_GS.sf3 como lo resuelven los CMakeLists de los tests: "
                 "{sha256, origen} o null")
    return p


COMANDOS = {"digest": cmd_digest, "verificar": cmd_verificar, "plan": cmd_plan, "registrar": cmd_registrar,
            "estado": cmd_estado, "probada": cmd_probada, "probada-pr": cmd_probada_pr, "jobs-del-run": cmd_jobs_del_run,
            "bases-verdes": cmd_bases_verdes, "pr-de-release": cmd_pr_de_release, "tag-apunta": cmd_tag_apunta, "resolver": cmd_resolver, "salteados": cmd_salteados, "sf3": cmd_sf3}


def _a_stderr(texto):
    try:
        if sys.stderr is not None:
            _aviso(texto)
    except Exception:
        pass


def main(argv=None):
    a = _parser().parse_args(argv)
    try:
        texto, rc = COMANDOS[a.cmd](a)
    except Rechazo as e:
        _a_stderr("%s: %s" % (a.cmd, e))
        return 1
    except Reintentar as e:
        _a_stderr("%s: %s" % (a.cmd, e))
        return RC_REINTENTAR
    except Definitiva as e:
        _a_stderr("%s: %s" % (a.cmd, e))
        return RC_DEFINITIVA
    except EntradaInvalida as e:
        _a_stderr("%s: entrada inválida: %s" % (a.cmd, e))
        return 2
    except ErrorInterno as e:
        _a_stderr("%s: error interno: %s" % (a.cmd, e))
        return 3
    except Exception:
        traceback.print_exc()
        return 3
    try:
        sys.stdout.write(texto)
        sys.stdout.flush()
    except Exception as e:
        _a_stderr("%s: no se pudo escribir la salida: %s" % (a.cmd, e))
        return 3
    return rc


if __name__ == "__main__":
    sys.exit(main())
