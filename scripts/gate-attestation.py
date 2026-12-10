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
# el digest de arranque ya no es el actual) · 2 uso o entrada mal formada · 3 error interno.
# Nunca se confunden: un error interno no es «vigente» ni «no vigente».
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
LEGADO = "scripts/gate-digest.py"
SIEMPRE = (FILTRO, ESTE)
CABECERA = "wma-gate-digest 2"
SCHEMA = 1
COMENTARIO = ("Prueba de que el gate local corrio sobre ESTE contenido. La escribe "
              "scripts/gate.sh y nadie mas; el CI la verifica con "
              "scripts/verify-attestation.sh. Editarla a mano fabrica una prueba falsa.")
CAMPOS_VIEJOS = ("digest", "gates", "versions", "total_seconds", "created_utc", "head")
GATES_VIEJOS = ("cpp-tests-macos", "ios", "build", "windows-cross")
ORDEN_PINS = ("xcode", "clang", "ios_sdk", "simulator_runtime", "cmake", "ninja",
              "launcher_jvm", "mingw_w64_gcc")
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


def _verificar_este(top, entradas):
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


def motivo_no_vigente(celda, doc, digest, pins):
    """None si la entrada de `celda` prueba este árbol; si no, el motivo en una línea."""
    if not isinstance(doc, dict):
        return "sin entrada para %s: no hay una atestación legible" % celda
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
    def __init__(self):
        self.top = toplevel()
        os.chdir(self.top)
        self.entradas = indice(self.top)
        _verificar_este(self.top, self.entradas)
        self.filtro, self.motivo_filtro = cargar_modulo(self.top, self.entradas, FILTRO, "affected_gates")
        self.digests = calcular_digests(self.entradas, self.filtro)
        self._pins = None
        self._legado = None

    def legado(self):
        """El digest viejo (gate-digest.py) del índice de ahora, calculado una vez."""
        if self._legado is None:
            mod, motivo = cargar_modulo(self.top, self.entradas, LEGADO, "gate_digest")
            if mod is None:
                raise ErrorInterno("no se puede armar el digest viejo: %s" % motivo)
            self._legado = mod.digest(mod.tracked_entries())
        return self._legado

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
    doc, _ = leer_doc(ctx.archivo(a.archivo))
    afectadas, release, nota = ctx.afectadas(a.base)
    sucio = arbol_sucio(ctx.top)
    if sucio:
        _aviso("aviso: árbol sucio (%s): el digest sale del índice, no del disco" % "; ".join(sucio))
    if nota:
        _aviso("aviso: %s: toda celda cuenta como afectada" % nota)
    lineas = []
    for c in CELDAS:
        if c not in afectadas:
            lineas.append("%s: no-afectada: el filtro no la afecta" % c)
        elif c not in CELDAS_LOCALES:
            lineas.append("%s: corrida: no se sabe (la corre el CI)" % c)
        else:
            motivo = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)
            if motivo is None and release and c == MACOS and not (doc["celdas"][c].get("sf3")):
                motivo = "release: la entrada se corrió sin el .sf3, lo que depende de él no se probó"
            if motivo is None and release and c == MACOS and doc["celdas"][c].get("salteados_por_recurso"):
                motivo = "release: la entrada salteó %s tests por recurso ausente" % doc["celdas"][c]["salteados_por_recurso"]
            if motivo is None:
                lineas.append("%s: atestada: %s" % (c, _detalle_atestada(c, doc["celdas"][c])))
            else:
                estado = "falta" if (c == "build" or release) else "pendiente"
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
    existia = isinstance(doc, dict)
    doc = doc if isinstance(doc, dict) else {"_comment": COMENTARIO, "schema": SCHEMA}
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
    for c in CELDAS_LOCALES:
        if c in previas:
            m = motivo_no_vigente(c, {"celdas": previas}, ctx.digests[c], ctx.pins)
            if m is None:
                entradas[c] = previas[c]
            else:
                notas.append("descartada: %s (%s)" % (c, m))
    for c in previas:
        if c not in CELDAS_LOCALES:
            notas.append("descartada: %s (no es una celda local)" % c)
    verdes_al_dia = {}
    quitadas = []
    for c, r in res.items():
        if r["resultado"] == "rojo":
            if entradas.pop(c, None) is not None:
                notas.append("borrada: %s (dio rojo sobre su digest)" % c)
            else:
                notas.append("roja: %s (no había entrada vigente)" % c)
            if _quitar_gate_viejo(ctx, doc, c):
                quitadas.append(c)
                notas.append("campos viejos: gates[%s] quitado (dio rojo sobre el contenido que su digest prueba)" % c)
        elif r["resultado"] == "no-corrida":
            notas.append("no corrida: %s (no se toca)" % c)
        else:
            distintos = pins_distintos(c, r["versiones"], ctx.pins)
            if faltan_herramientas(c, r["versiones"]) or distintos:
                notas.append("verde sin atestar: %s (pin propio: %s)" % (
                    c, "; ".join(distintos) or "falta " + ", ".join(faltan_herramientas(c, r["versiones"]))))
                continue
            verdes_al_dia[c] = r
            e = {"estado": "pass", "digest": ctx.digests[c],
                 "versiones": {k: r["versiones"][k] for k in MAPA_PINS[c]},
                 "segundos": r["segundos"], "creada_utc": ahora, "head": head}
            e.update(_validar_extra(c, r.get("extra")))
            e["sello"] = sello(c, e)
            entradas[c] = e
            notas.append("atestada: %s" % c)
    completa = (corrida.get("guardrails") == "verde" and len(verdes_al_dia) == len(CELDAS_LOCALES))
    if completa:
        viejos = _campos_viejos(ctx, corrida, arranque, res, ahora, head)
        doc.update(viejos)
        notas.append("campos viejos: escritos (corrida completa, guardrails y las cuatro celdas verdes)")
    else:
        notas.append("campos viejos: %s (la corrida no fue completa con guardrails y las cuatro celdas verdes)" % (
            "el resto, intactos" if quitadas else "intactos"))
    nuevas = {c: entradas[c] for c in CELDAS_LOCALES if c in entradas}
    if nuevas or "celdas" in doc or not existia:
        doc["celdas"] = nuevas
    for n in notas:
        _aviso(n)
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n", 0


def a_cadena(valor, defecto):
    return valor if isinstance(valor, str) and valor else defecto


def _quitar_gate_viejo(ctx, doc, celda):
    """D53: si el digest viejo prueba este mismo contenido, `gates[celda]` no puede seguir diciendo pass tras un rojo.
    Con un digest viejo de otro contenido no prueba nada de este árbol y no se toca."""
    gates = doc.get("gates")
    if not isinstance(doc.get("digest"), str) or not isinstance(gates, dict) or celda not in gates:
        return False
    if doc["digest"] != ctx.legado():
        return False
    del gates[celda]
    return True


def _campos_viejos(ctx, corrida, arranque, res, ahora, head):
    actual = ctx.legado()
    if arranque.get("legado") != actual:
        raise Rechazo("deriva: el digest viejo al arrancar (%s) no es el actual (%s): no se escribe nada" % (
            str(arranque.get("legado"))[:12], actual[:12]))
    total = corrida.get("total_seconds")
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise EntradaInvalida("`total_seconds` es un entero >= 0")
    versions = {k: ctx.pins[k] for k in list(ORDEN_PINS) + sorted(set(ctx.pins) - set(ORDEN_PINS))}
    return {"digest": actual,
            "gates": {n: {"status": "pass", "seconds": res[n]["segundos"]} for n in GATES_VIEJOS},
            "versions": versions, "total_seconds": total, "created_utc": ahora, "head": head}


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
            if isinstance(lados[0][1].get("celdas"), dict) and c not in lados[0][1]["celdas"]:
                _aviso("aviso: HEAD trae el bloque celdas sin %s: la prueba se toma de %s" % (c, mejor[0]))
        else:
            _aviso("sin prueba: %s (ningún lado la prueba para este árbol)" % c)
    mod, motivo = cargar_modulo(ctx.top, ctx.entradas, LEGADO, "gate_digest")
    actual = mod.digest(mod.tracked_entries()) if mod else None
    if mod is None:
        _aviso("campos viejos: sin gate-digest.py del árbol (%s), van los de HEAD" % motivo)
    elegido = lados[0]
    for lado in lados:
        if actual is not None and lado[1].get("digest") == actual:
            elegido = lado
            break
    _aviso("campos viejos: de %s" % elegido[0])
    doc = {"_comment": a_cadena(lados[0][1].get("_comment"), COMENTARIO), "schema": SCHEMA}
    for k in CAMPOS_VIEJOS:
        if k in elegido[1]:
            doc[k] = elegido[1][k]
    doc["celdas"] = celdas
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n", 0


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
                           "JSON {arranque: {digests: {celda: digest}, legado: digest}, guardrails: "
                           "verde|rojo|no-corrida, total_seconds, ahora?, celdas: {celda: {resultado: "
                           "verde|rojo|no-corrida, segundos, versiones: {pin: observada}, extra?}}}; "
                           "extra de cpp-tests-macos: {tests, salteados_por_recurso, salteados_otros, sf3}")
    s.add_argument("--corrida", required=True, metavar="ARCHIVO", help="el JSON de la corrida")
    s.add_argument("--archivo", help="la atestación actual (default: .github/local-gate.json del repo)")
    s = nuevo("estado", "una línea `celda: estado: motivo` por cada una de las 8 celdas")
    s.add_argument("--base", required=True, help="ref base del filtro (modo árbol)")
    s.add_argument("--archivo", help="la atestación a leer (default: .github/local-gate.json del repo)")
    nuevo("resolver", "en pleno merge, emite la atestación que prueba el árbol resultante (stdout) y qué "
                      "conservó y descartó (stderr)")
    s = nuevo("salteados", "desde un LastTest.log de ctest, JSON con tests, salteados_por_recurso y salteados_otros")
    s.add_argument("log")
    s.add_argument("--resumen", metavar="ARCHIVO", help="la salida de ctest, para cruzar los (Skipped)")
    nuevo("sf3", "el recurso GeneralUser_GS.sf3 como lo resuelven los CMakeLists de los tests: "
                 "{sha256, origen} o null")
    return p


COMANDOS = {"digest": cmd_digest, "verificar": cmd_verificar, "plan": cmd_plan, "registrar": cmd_registrar,
            "estado": cmd_estado, "resolver": cmd_resolver, "salteados": cmd_salteados, "sf3": cmd_sf3}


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
