#!/usr/bin/env python3
# ============================================================================
# El veredicto por celda del CI (REQ-074: AC-074.1, .6, .7 y .8).
#
#   gate-final.py salidas --json ARCHIVO --rc N [--resumen ARCHIVO]
#   gate-final.py salidas-push [--resumen ARCHIVO]      (en un repo git, con GH_TOKEN y GITHUB_REPOSITORY)
#   NEEDS_JSON=... EVENTO=... REPO_ID=... HEAD_REPO_ID=... gate-final.py veredicto [--resumen ARCHIVO]
#
# `salidas` traduce la respuesta de affected-gates.py (--formato json) a líneas clave=valor para
# $GITHUB_OUTPUT: una por celda, `filtro` y `release`. Cualquier duda da las ocho celdas en true.
# `salidas-push` hace lo mismo para un push a master (AC-074.9, D97): la base de CADA celda es el último ancestro first-parent
# de `HEAD^` (tope 30) cuyo run `push` tiene ese job en success (`gate-attestation.py bases-verdes`), y el filtro y la guarda se
# evalúan sobre `base..HEAD` por cada base distinta; `release` es el OR. Antes que nada, la guarda sobre `HEAD^..HEAD`: si el
# push cambia un script de la guarda, no se consulta ni la API ni el filtro. Imprime las diez líneas de `salidas` y `base-<celda>=`
# (el sha o vacío). Cualquier duda (API, git, filtro) da las ocho celdas en true; una celda sin base también.
# `veredicto` junta el resultado de cada job (un `skipped` de build o cpp-tests-macos lo explica el output
# `atestada-<celda>` de `changes`) con la atestación por celda y dice si el CI bloquea: es el check `gate-final`.
# La atestación se consulta sólo en un `pull_request` cuya cabeza es de este repo (`HEAD_REPO_ID` igual a `REPO_ID`,
# ambos numéricos: vacío o nulo es ajena, D74). Una cabeza ajena cuyo diff toca `.github/local-gate.json` (salida
# `toca-atestacion` distinta de `false`, también vacía) bloquea (D82). Si el filtro decidió y dice release=true, agrega al
# resumen lo que dice `gate-attestation.py probada-pr` (la única función de «probada para un release»): informa, no decide.
#
# Códigos de salida: 0 el veredicto pasa · 1 bloquea (también una contradicción: una celda que el filtro dio por no
# afectada falló) · 2 uso · 3 error propio. Un error propio nunca es verde.
# Todo texto ajeno (rutas, motivos, resultados, claves) pasa por sanear(); el stdout de `salidas`
# sólo lleva un vocabulario cerrado. Sólo stdlib.
# ============================================================================
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import traceback

AQUI = os.path.dirname(os.path.abspath(__file__))
VECINO = os.path.join(AQUI, "gate-attestation.py")

CELDAS = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",
          "build", "windows-cross", "cpp-tests-macos", "ios")
LOCALES = ("build", "ios", "cpp-tests-macos", "windows-cross")
PENDIBLES = frozenset({"ios", "cpp-tests-macos"})
SALTEABLES = frozenset({"build", "ios", "cpp-tests-macos"})
TECHO_ATESTACION = 60
TOPE_ANCESTROS = 30
TECHO_API = 150
GUARDA = frozenset({"scripts/affected-gates.py", "scripts/gate-final.py", "scripts/gate-attestation.py"})
FILTRO_PY = os.path.join(AQUI, "affected-gates.py")
RX_SHA = re.compile(r"[0-9a-f]{40}")
LARGO_TEXTO = 120
TOPE_FILAS = 100
TOPE_ENTRADA = 8 * 1024 * 1024
CONOCIDOS = ("success", "failure", "cancelled", "skipped")
BLOQUEAN = ("fallo", "cancelada", "falta", "no se sabe")
NO_CORRIDA = "otro run: no se sabe"
PERMITIDOS = " -_./,+="
PERMITIDOS_TEXTO = PERMITIDOS + ":;()'"


class ErrorPropio(Exception):
    pass


def sanear(valor, largo=LARGO_TEXTO, permitidos=PERMITIDOS):
    """Una línea sin tabla, HTML, markdown, menciones ni comandos de workflow.
    Lista blanca: letras, dígitos y unos signos; el resto es «?», también los controles y surrogates.
    No es a prueba de enlaces: con la lista por defecto `:` cae y `https://` no queda como esquema, pero con `PERMITIDOS_TEXTO`
    (`sanear_texto`) pasa, y un `www.dominio` pasa con ambas; GitHub puede autolinkearlos."""
    if isinstance(valor, bytes):
        valor = valor.decode("utf-8", "replace")
    elif not isinstance(valor, str):
        valor = repr(valor)
    s = "".join(c if (c.isalnum() or c in permitidos) else "?" for c in valor)
    s = " ".join(s.split())
    return s if len(s) <= largo else s[:largo - 3] + "..."


# --- salidas ---------------------------------------------------------------------------------

def _no_decide(filtro, motivo, motivo_filtro=""):
    return {"celdas": {c: True for c in CELDAS}, "filtro": filtro, "release": True, "rutas": [],
            "motivo": motivo, "motivo_filtro": motivo_filtro}


def traducir_filtro(texto, rc):
    if rc == 3:
        return _no_decide("indeterminado", "el filtro no pudo decidir (rc 3)")
    if rc != 0:
        return _no_decide("invalido", "el filtro salió con rc %s" % sanear(rc))
    if texto is None or not texto.strip():
        return _no_decide("invalido", "la salida del filtro falta o está vacía")
    try:
        doc = json.loads(texto)
    except (ValueError, RecursionError):
        return _no_decide("invalido", "la salida del filtro no es JSON")
    if not isinstance(doc, dict):
        return _no_decide("invalido", "la salida del filtro no es un objeto")
    estado = doc.get("estado")
    if estado == "indeterminado":
        return _no_decide("indeterminado", "el filtro no pudo decidir", sanear(doc.get("motivo")))
    if estado != "decidido":
        return _no_decide("invalido", "el estado del filtro no es decidido")
    celdas = doc.get("celdas")
    if not isinstance(celdas, list) or not all(isinstance(c, str) and c in CELDAS for c in celdas):
        return _no_decide("invalido", "`celdas` falta o trae una celda desconocida")
    if len(set(celdas)) != len(celdas) or "lints" not in celdas:
        return _no_decide("invalido", "`celdas` repite una celda o no trae lints")
    release = doc.get("release")
    if not isinstance(release, bool):
        return _no_decide("invalido", "`release` no es booleano")
    rutas = doc.get("rutas", [])
    if not isinstance(rutas, list):
        return _no_decide("invalido", "`rutas` no es una lista")
    filas = []
    for r in rutas:
        cs = r.get("celdas") if isinstance(r, dict) else None
        if not isinstance(cs, list) or not all(isinstance(c, str) and c in celdas for c in cs):
            return _no_decide("invalido", "una ruta trae celdas que no están en la unión")
        filas.append((r.get("ruta"), cs))
    return {"celdas": {c: c in celdas for c in CELDAS}, "filtro": "decidido", "release": release,
            "rutas": filas, "motivo": "", "motivo_filtro": ""}


def lineas_salidas(t):
    ls = ["%s=%s" % (c, "true" if t["celdas"][c] else "false") for c in CELDAS]
    ls.append("filtro=%s" % t["filtro"])
    ls.append("release=%s" % ("true" if t["release"] else "false"))
    return ls


def resumen_salidas(t):
    out = ["### Filtro de celdas", ""]
    if t["filtro"] != "decidido":
        extra = (" Motivo del filtro: %s." % t["motivo_filtro"]) if t["motivo_filtro"] else ""
        out.append("El filtro no decidió (%s): %s; corren todas las celdas.%s" % (t["filtro"], t["motivo"], extra))
        return "\n".join(out) + "\n"
    afectadas = [c for c in CELDAS if t["celdas"][c]]
    out.append("Celdas afectadas: %s. Release: %s." % (", ".join(afectadas), "sí" if t["release"] else "no"))
    out.append("")
    if not t["rutas"]:
        out.append("Sin rutas con reglas propias: sólo prosa.")
        return "\n".join(out) + "\n"
    out += ["| ruta | celdas |", "|---|---|"]
    for ruta, cs in t["rutas"][:TOPE_FILAS]:
        out.append("| %s | %s |" % (sanear(ruta), ", ".join(cs)))
    if len(t["rutas"]) > TOPE_FILAS:
        out += ["", "y %d más" % (len(t["rutas"]) - TOPE_FILAS)]
    return "\n".join(out) + "\n"


def sanear_texto(valor, largo=220):
    """Un motivo legible (con `:` y `;`) que ya pasó por el saneo de `gate-attestation.py`; `::` al inicio es un comando del runner."""
    return re.sub(r":{2,}", ":", sanear(valor, largo, PERMITIDOS_TEXTO))


def agregar(ruta, texto):
    try:
        with open(ruta, "a", encoding="utf-8", errors="replace") as f:
            f.write(texto)
    except OSError as e:
        raise ErrorPropio("no pude escribir el resumen: %s" % sanear(e.strerror or e))


def emitir(texto):
    sys.stdout.flush()
    sys.stdout.buffer.write(texto.encode("utf-8", "replace"))
    sys.stdout.buffer.flush()


def cmd_salidas(a):
    texto = None
    try:
        with open(a.json, "rb") as f:
            datos = f.read(TOPE_ENTRADA + 1)
        texto = None if len(datos) > TOPE_ENTRADA else datos.decode("utf-8", "replace")
    except OSError:
        pass
    t = traducir_filtro(texto, a.rc)
    if a.resumen:
        agregar(a.resumen, resumen_salidas(t))
    emitir("\n".join(lineas_salidas(t)) + "\n")
    return 0


# --- salidas-push (AC-074.9) -----------------------------------------------------------------

def _git(*args):
    try:
        p = subprocess.run(["git", *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return 1, b""
    return p.returncode, p.stdout


def toca_guarda(base, head):
    """True si `base..head` cambia un script de la guarda (con borrados, sin renombres); None si no se pudo leer el diff."""
    rc, out = _git("diff", "--name-only", "--no-renames", "-z", base, head)
    if rc != 0:
        return None
    return any(r.decode("utf-8", "replace") in GUARDA for r in out.split(b"\0") if r)


def ancestros_first_parent(head):
    """Hasta TOPE_ANCESTROS shas first-parent de `head^`, del más nuevo al más viejo; None si no se pudo leer."""
    rc, out = _git("rev-list", "--first-parent", "--max-count=%d" % TOPE_ANCESTROS, head + "^")
    lineas = out.decode("utf-8", "replace").split()
    if rc != 0 or not lineas or not all(RX_SHA.fullmatch(l) for l in lineas):
        return None
    return lineas


def leer_bases(shas, script=VECINO, techo=TECHO_API):
    """{celda: sha o None} de `gate-attestation.py bases-verdes`; None ante cualquier duda (rc, forma, orden)."""
    try:
        p = subprocess.run([sys.executable, "-I", script, "bases-verdes", *shas], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=techo)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    filas = [l.split("\t") for l in p.stdout.decode("utf-8", "replace").splitlines()]
    if [f[0] for f in filas] != list(CELDAS) or any(len(f) != 2 for f in filas):
        return None
    if any(f[1] != "-" and (not RX_SHA.fullmatch(f[1]) or f[1] not in shas) for f in filas):
        return None
    return {f[0]: (None if f[1] == "-" else f[1]) for f in filas}


def filtro_sobre(base, head, script=FILTRO_PY, techo=TECHO_API):
    try:
        p = subprocess.run([sys.executable, "-I", script, "--base", base, "--head", head, "--formato", "json"],
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=techo)
    except (OSError, subprocess.TimeoutExpired):
        return _no_decide("indeterminado", "no pude ejecutar el filtro")
    return traducir_filtro(p.stdout.decode("utf-8", "replace"), p.returncode)


def combinar_push(bases, por_base):
    """Núcleo puro. bases: celda -> sha o None; por_base: sha -> traducción decidida del filtro sobre `sha..HEAD`.
    Una celda sin base corre; `release` es el OR de los filtros usados (sin ninguno, true)."""
    usados = [b for b in dict.fromkeys(bases[c] for c in CELDAS) if b is not None]
    celdas = {c: True if bases[c] is None else por_base[bases[c]]["celdas"][c] for c in CELDAS}
    release = any(por_base[b]["release"] for b in usados) if usados else True
    return {"celdas": celdas, "release": release, "filtro": "decidido", "rutas": [], "motivo": "", "motivo_filtro": "",
            "bases": {c: bases[c] or "" for c in CELDAS}}


def _todas_push(filtro, motivo):
    t = _no_decide(filtro, motivo)
    t["bases"] = {}
    return t


def calcular_push(script=VECINO):
    propia = toca_guarda("HEAD^", "HEAD")
    if propia is None:
        return _todas_push("indeterminado", "no pude leer el diff del push")
    if propia:
        return _todas_push("guarda", "el push toca el filtro, su traductor o el verificador de la atestación")
    ancestros = ancestros_first_parent("HEAD")
    if ancestros is None:
        return _todas_push("indeterminado", "no pude leer los ancestros del push")
    bases = leer_bases(ancestros, script)
    if bases is None:
        return _todas_push("indeterminado", "no se pudo leer la API de Actions: no se sabe la base por celda")
    distintas = [b for b in dict.fromkeys(bases[c] for c in CELDAS) if b is not None]
    for b in distintas:
        guarda = toca_guarda(b, "HEAD")
        if guarda is None:
            return _todas_push("indeterminado", "no pude leer el diff de una base")
        if guarda:
            return _todas_push("guarda", "una base ve cambios en el filtro, su traductor o el verificador de la atestación")
    por_base = {}
    for b in distintas:
        t = filtro_sobre(b, "HEAD")
        if t["filtro"] != "decidido":
            return {**t, "bases": {}}
        por_base[b] = t
    return combinar_push(bases, por_base)


def lineas_push(t):
    return lineas_salidas(t) + ["base-%s=%s" % (c, t["bases"].get(c, "")) for c in CELDAS]


def resumen_push(t):
    if t["filtro"] != "decidido":
        return resumen_salidas(t) + "\nSin base por celda: ninguna celda cuenta como probada en otro run (no se sabe).\n"
    out = ["### Filtro de celdas (push a master)", "",
           "Cada celda se mide contra su última ejecución en success (último intento) entre los %d ancestros first-parent. "
           "Release: %s." % (TOPE_ANCESTROS, "sí" if t["release"] else "no"), "",
           "| celda | afectada | base |", "|---|---|---|"]
    for c in CELDAS:
        b = t["bases"].get(c, "")
        out.append("| %s | %s | %s |" % (c, "sí" if t["celdas"][c] else "no", b[:12] if b else "sin run verde en el tope: corre"))
    return "\n".join(out) + "\n"


def cmd_salidas_push(a):
    t = calcular_push()
    if a.resumen:
        agregar(a.resumen, resumen_push(t))
    emitir("\n".join(lineas_push(t)) + "\n")
    return 0


# --- veredicto -------------------------------------------------------------------------------

def _nota_atestacion(c, evento, att, propia):
    if c not in LOCALES:
        return "una celda Linux no se atesta"
    if evento != "pull_request":
        return "la atestación no cuenta en push"
    if not propia:
        return "la cabeza del PR es de otro repo: la atestación no cuenta"
    if att == "no-se-sabe":
        return "la atestación no se pudo leer: no prueba (no se sabe)"
    return "sin atestación vigente"


def evaluar(changes, salidas, resultados, atestacion, evento, ajenas=(), cabeza_propia=False):
    """Núcleo puro. changes: resultado del job changes; salidas: sus outputs (`atestada-<celda>` en true: `changes`
    verificó la atestación de esa celda); resultados: celda -> resultado (ausente = el job no figura en needs);
    atestacion: celda -> vigente|no-vigente|no-se-sabe|no-aplica; cabeza_propia: la cabeza del PR es de este repo
    (default: no; sin eso la atestación no cuenta y `toca-atestacion` decide). Un job en success siempre corrió de verdad."""
    ch_ok = changes == "success"
    decidido = ch_ok and salidas.get("filtro") == "decidido"
    pendible_hoy = salidas.get("release") == "false"
    en_pr = evento == "pull_request"
    en_push = evento == "push"
    filas, bloqueos, pendientes, contradicciones = [], [], [], []
    for c in CELDAS:
        r = resultados.get(c)
        afectada = c == "lints" or not (decidido and salidas.get(c) == "false")
        att = atestacion.get(c, "no-aplica") if c in LOCALES else "no-aplica"
        vigente = en_pr and cabeza_propia and att == "vigente"
        pendible = c in PENDIBLES and pendible_hoy
        salteada = en_pr and c in SALTEABLES and salidas.get("atestada-" + c) == "true"
        ios_afuera = en_pr and c == "ios" and salidas.get("ios-en-runner") == "false"

        def sin_prueba(prefijo):
            estado = "pendiente" if pendible else "falta"
            partes = [prefijo, _nota_atestacion(c, evento, att, cabeza_propia)]
            if c in PENDIBLES and not pendible_hoy:
                partes.append("con release o sin filtro decidido no hay pendientes")
            partes.append(NO_CORRIDA)
            return estado, "; ".join(partes)

        if r == "failure":
            estado, motivo = "fallo", "falló en este run"
            if not afectada:
                contradicciones.append(c)
                motivo = "CONTRADICCIÓN: el filtro la dio por no afectada y falló"
                if c == "cpp-tests" and resultados.get("lints") == "failure":
                    motivo += "; lints también falló: puede ser el lint duplicado"
        elif r == "cancelled":
            estado, motivo = "cancelada", "se canceló en este run"
        elif r == "success" and not afectada:
            estado = "no-afectada"
            motivo = "el filtro no la afecta; igual corrió"
        elif r == "success":
            estado, motivo = "corrida", "corrió y dio success"
        elif r == "skipped":
            if not afectada:
                base = salidas.get("base-" + c, "")
                if en_push and RX_SHA.fullmatch(base):
                    estado, motivo = "corrida", "no la afecta contra su base; corrió en %s" % base[:12]
                elif en_push:
                    estado, motivo = "no se sabe", "no la afecta, pero no se sabe contra qué base: no cuenta como probada"
                else:
                    estado, motivo = "no-afectada", "el filtro no la afecta; no corrió"
            else:
                prefijo = "el job se salteó"
                if ios_afuera:
                    prefijo = "ios no corre en el runner de un PR con el filtro decidido"
                elif salteada:
                    prefijo = "el job lo salteó la atestación"
                if vigente:
                    estado, motivo = "atestada", prefijo + "; la atestación por celda está vigente"
                else:
                    estado, motivo = sin_prueba(prefijo)
        elif isinstance(r, str) and r != "":
            estado, motivo = "no se sabe", "resultado desconocido: %s" % sanear(r)
        else:
            estado, motivo = "no se sabe", "el job no figura en needs"
        if estado == "pendiente":
            pendientes.append(c)
        bloquea = estado in BLOQUEAN
        if bloquea:
            bloqueos.append((c, motivo))
        filas.append({"celda": c, "afectada": afectada, "estado": estado, "motivo": motivo, "bloquea": bloquea})
    if not ch_ok:
        bloqueos.append(("changes", "terminó en %s: no se sabe qué celdas corrían" % sanear(changes)))
    if en_pr and not cabeza_propia and salidas.get("toca-atestacion") != "false":
        bloqueos.append(("toca-atestacion", "la cabeza del PR es de otro repo y su diff toca .github/local-gate.json"
                         " (o no se sabe): una entrada falsa del sello contaría como propia al mergear"))
    for k in ajenas:
        bloqueos.append((sanear(k), "job que este veredicto no conoce"))
    return {"celdas": filas, "bloqueos": bloqueos, "pendientes": pendientes,
            "contradicciones": contradicciones, "bloquea": bool(bloqueos), "evento": evento, "decidido": decidido}


def resumen(ev, evento):
    out = ["## CI: veredicto por celda", "",
           "Este veredicto bloquea: `gate-final` queda rojo si alguna celda exigible falta o falló. Evento: %s." % sanear(evento)]
    if evento != "pull_request":
        out.append("La atestación no cuenta en push: sólo prueba lo que corrió este run.")
    out += ["", "| celda | afectada | estado | motivo |", "|---|---|---|---|"]
    for f in ev["celdas"]:
        out.append("| %s | %s | %s | %s |" % (f["celda"], "sí" if f["afectada"] else "no", f["estado"], f["motivo"]))
    out.append("")
    if ev["bloquea"]:
        out.append("**Veredicto: bloquea.**")
        out.append("")
        out += ["- %s: %s" % (n, m) for n, m in ev["bloqueos"]]
    else:
        out.append("**Veredicto: pasa.**")
        if ev["pendientes"]:
            out += ["", "Con pendientes (no probadas en este run): %s." % ", ".join(ev["pendientes"])]
    if evento == "push":
        out += ["", "### Celdas no probadas (push a master)", ""]
        no_probadas = [f for f in ev["celdas"] if f["estado"] not in ("corrida", "no-afectada")]
        if not ev.get("decidido"):
            out += ["No se pudo determinar la base por celda: ninguna celda cuenta como probada en otro run (no se sabe).", ""]
        if no_probadas:
            out += ["- %s: %s: %s" % (f["celda"], f["estado"], f["motivo"]) for f in no_probadas]
        else:
            out.append("Ninguna: cada celda corrió en este run o en su base.")
    if ev["contradicciones"]:
        out += ["", "**Contradicción con el filtro:** %s." % ", ".join(ev["contradicciones"])]
    return "\n".join(out) + "\n"


def consultar_atestacion(celda, script=VECINO, techo=TECHO_ATESTACION):
    try:
        p = subprocess.run([sys.executable, "-I", script, "verificar", celda], capture_output=True,
                           stdin=subprocess.DEVNULL, timeout=techo)
    except (OSError, subprocess.SubprocessError):
        return "no-se-sabe"
    texto = (p.stdout.decode("utf-8", "replace").strip() or p.stderr.decode("utf-8", "replace").strip())
    if p.returncode == 0 and texto.startswith("vigente"):
        return "vigente"
    if p.returncode == 1 and texto.startswith("no vigente"):
        return "no-vigente"
    return "no-se-sabe"


def consultar_release(resultados, script=VECINO, techo=TECHO_ATESTACION):
    """[(celda, ok, fuente, motivo)] de `gate-attestation.py probada-pr` (la única función de «probada para un release»,
    D77), o el texto de por qué no se pudo leer. Informa: nada de lo que dé cambia el rc del veredicto."""
    try:
        with tempfile.TemporaryDirectory(prefix="wma-gate-final.") as d:
            ruta = os.path.join(d, "jobs.json")
            with open(ruta, "w", encoding="utf-8") as f:
                json.dump({"jobs": {c: r for c, r in resultados.items() if c in CELDAS}}, f)
            p = subprocess.run([sys.executable, "-I", script, "probada-pr", "--jobs", ruta], capture_output=True,
                               stdin=subprocess.DEVNULL, timeout=techo)
    except (OSError, subprocess.SubprocessError) as e:
        return "No se pudo leer: %s." % sanear(type(e).__name__)
    if p.returncode not in (0, 1):
        return "No se pudo leer: la función salió con rc %s." % sanear(p.returncode)
    filas = [l.split("\t") for l in p.stdout.decode("utf-8", "replace").splitlines()]
    if [f[0] for f in filas] != list(CELDAS) or any(len(f) != 5 or f[1] not in ("ok", "no") for f in filas):
        return "No se pudo leer: la salida de la función no trae las ocho celdas."
    return [(f[0], f[1] == "ok", f[3], f[4]) for f in filas]


def resumen_release(r):
    out = ["", "### Probada para un release (informativo, no decide)", ""]
    if isinstance(r, str):
        return "\n".join(out + [r]) + "\n"
    out += ["| celda | probada | fuente | motivo |", "|---|---|---|---|"]
    out += ["| %s | %s | %s | %s |" % (c, "ok" if ok else "NO", sanear_texto(f, 60), sanear_texto(m)) for c, ok, f, m in r]
    return "\n".join(out) + "\n"


def leer_needs(texto):
    try:
        doc = json.loads(texto)
    except (ValueError, RecursionError):
        raise ErrorPropio("NEEDS_JSON no es JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("changes"), dict):
        raise ErrorPropio("NEEDS_JSON no trae el job changes")
    ch = doc["changes"]
    outputs = ch.get("outputs")
    salidas = {k: v for k, v in (outputs if isinstance(outputs, dict) else {}).items() if isinstance(v, str)}
    resultados = {}
    for c in CELDAS:
        j = doc.get(c)
        if not isinstance(j, dict) or "result" not in j:
            continue
        resultados[c] = j["result"] if isinstance(j["result"], str) else "tipo inesperado"
    ajenas = sorted(k for k in doc if k not in CELDAS and k != "changes")
    cr = ch.get("result")
    return (cr if isinstance(cr, str) else None), salidas, resultados, ajenas


def es_de_este_repo(head_id, repo_id):
    """Sólo dos ids numéricos y iguales: nulo, vacío, con basura o distinto es una cabeza ajena."""
    return bool(head_id) and bool(repo_id) and re.fullmatch(r"[0-9]+", repo_id) is not None and head_id == repo_id


def cmd_veredicto(a):
    texto = os.environ.get("NEEDS_JSON")
    if not texto or not texto.strip():
        raise ErrorPropio("falta NEEDS_JSON")
    evento = os.environ.get("EVENTO", "")
    changes, salidas, resultados, ajenas = leer_needs(texto)
    propia = evento == "pull_request" and es_de_este_repo(os.environ.get("HEAD_REPO_ID"), os.environ.get("REPO_ID"))
    atestacion = {}
    if propia and salidas.get("filtro") == "decidido" and changes == "success":
        atestacion = {c: consultar_atestacion(c) for c in LOCALES}
    ev = evaluar(changes, salidas, resultados, atestacion, evento, ajenas, cabeza_propia=propia)
    md = resumen(ev, evento)
    if salidas.get("filtro") == "decidido" and salidas.get("release") == "true":
        md += resumen_release(consultar_release(resultados))
    if a.resumen:
        agregar(a.resumen, md)
    emitir(md)
    return 1 if ev["bloquea"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="El veredicto por celda del CI.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("salidas", help="traduce la respuesta del filtro a líneas clave=valor")
    s.add_argument("--json", required=True, metavar="ARCHIVO")
    s.add_argument("--rc", required=True, type=int, metavar="N")
    s.add_argument("--resumen", metavar="ARCHIVO")
    sp = sub.add_parser("salidas-push", help="la base por celda de un push a master (AC-074.9)")
    sp.add_argument("--resumen", metavar="ARCHIVO")
    v = sub.add_parser("veredicto", help="lee NEEDS_JSON y EVENTO del entorno")
    v.add_argument("--resumen", metavar="ARCHIVO")
    a = ap.parse_args(argv)
    try:
        return {"salidas": cmd_salidas, "salidas-push": cmd_salidas_push}.get(a.cmd, cmd_veredicto)(a)
    except ErrorPropio as e:
        print("gate-final: %s" % sanear(e), file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - un error propio nunca es verde
        print("gate-final: error interno: %s (%s)" % (sanear(e), sanear(traceback.format_exc().splitlines()[-3:])),
              file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())
