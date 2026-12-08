#!/usr/bin/env python3
"""Guardrail: una ruta citada en un doc VIGENTE existe en el arbol.

POR QUE EXISTE
--------------
La auditoria de documentacion (rama `docs/auditoria-documentacion`) encontro 97
rutas rotas: 94 en docs congelados (programas cerrados y cartas, que llevan la
marca «Histórico — congelado» o «Propuesta previa» y NO se mueven porque las
specs privadas los citan por ruta) y 3 en docs vigentes. Nada del gate vigilaba
rutas: un doc vigente que apunta a un archivo que ya no existe manda al proximo
agente a buscar algo que no esta, y nadie se entera hasta que alguien lo lee.

QUE MIRA
--------
En cada doc VIGENTE (ver `in_scope`):
  - los enlaces markdown relativos `[x](ruta)`, resueltos contra la carpeta
    del doc (sin `#ancla`; http/mailto/anclas sueltas no se miran);
  - las rutas en backticks que empiezan con `docs/`, `scripts/`, `audio/`,
    `harness/` o `.github/`, resueltas contra la raiz. Se toma el primer token
    (`bash scripts/gate.sh --only ios` -> no; `scripts/gate.sh --only` -> si) y
    se saca un sufijo `:linea`. Una ruta con comodin o placeholder (`*`, `<`,
    `{`, `…`, `$`, `NNN`) no es una ruta: se ignora.
Una ruta existe si `git ls-files` la tiene, o si es un directorio con algun
archivo trackeado adentro. Los bloques de codigo cercados (```) no se miran.

QUE NO MIRA
-----------
- Los docs congelados: los que llevan, en sus primeras lineas, la marca
  `**Histórico — congelado.**` o `**Propuesta previa`. Que esten rotos es
  sabido y declarado por la marca misma.
- La correspondencia: `docs/engine/` y `docs/tuner/` (salvo
  `docs/tuner/accuracy_contract.md`, que es vigente).
- Codigo vendoreado (`/thirdparty/`).
- Las salidas de build de `BUILD_OUTPUTS`: existen al construir, nunca en git.

"NO PUDE LEER" NO ES UN PASE: un doc del alcance ilegible, un `git ls-files`
vacio o un alcance vacio son ROJOS.

    python3 scripts/check-doc-links.py --self-test   # que sabe fallar
    python3 scripts/check-doc-links.py               # el lint
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

RED, GREEN, OFF = ("\033[31m", "\033[32m", "\033[0m") if sys.stdout.isatty() else ("", "", "")

# Los docs vigentes, por nombre o por patron. Todo lo demas no se mira.
ANY_DIR_NAMES = {"CLAUDE.md", "AGENTS.md", "README.md", "CONTRIBUTING.md"}
EXACT = {
    "docs/release.md",
    "docs/tuner/accuracy_contract.md",
    "docs/kmp/c_api_coverage.md",
    "audio/src/main/cpp/README.md",
}
DIR_GLOBS = ("docs/dev/", "docs/ci/")  # sus *.md directos
CORRESPONDENCE = ("docs/engine/", "docs/tuner/")  # salvo lo que este en EXACT
VENDORED = "/thirdparty/"

FROZEN = re.compile(r"^\s*>?\s*\*\*(Histórico — congelado\.\*\*|Propuesta previa)")
FROZEN_HEAD_LINES = 10

# Salidas de build: un doc las cita para decir donde mirar despues de construir.
# Cada una con su razon; agregar una es parte de la revision.
BUILD_OUTPUTS = [
    re.compile(r"^audio/build(/|$)"),      # Gradle (p. ej. el reporte del arnes JNI)
    re.compile(r"(^|/)tests/build(/|$)"),  # la suite de host de CMake
]

ROOT_PREFIXES = ("docs/", "scripts/", "audio/", "harness/", ".github/")
MD_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
BACKTICK = re.compile(r"`([^`\n]+)`")
PLACEHOLDER = re.compile(r"[*<>{}…$|]|NNN|\.\.\.")
LINE_SUFFIX = re.compile(r"(:\d+(-\d+)?|#L\d+(-L?\d+)?)$")
FENCE = re.compile(r"^\s*(```|~~~)")


class Unreadable(Exception):
    pass


def tracked(root):
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True,
                             capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise Unreadable(f"git ls-files fallo: {exc}")
    files = [p for p in out.split("\0") if p]
    if not files:
        raise Unreadable("git ls-files no devolvio nada")
    return files


def in_scope(rel):
    if VENDORED in "/" + rel:
        return False
    if rel in EXACT:
        return True
    if rel.startswith(CORRESPONDENCE):
        return False
    if os.path.basename(rel) in ANY_DIR_NAMES:
        return True
    return any(rel.startswith(d) and rel.endswith(".md") and "/" not in rel[len(d):]
               for d in DIR_GLOBS)


def is_frozen(text):
    return any(FROZEN.match(l) for l in text.splitlines()[:FROZEN_HEAD_LINES])


def build_index(files):
    fset = set(files)
    dirs = set()
    for f in files:
        parts = f.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    return fset, dirs


def exists(path, fset, dirs):
    path = path.rstrip("/")
    return path in fset or path in dirs


def is_build_output(path):
    return any(rx.search(path) for rx in BUILD_OUTPUTS)


def candidates(doc, text):
    """(linea, ruta normalizada a la raiz, tal como se escribio)."""
    docdir = os.path.dirname(doc)
    in_fence = False
    for n, line in enumerate(text.splitlines(), 1):
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        # backticks primero, y se borran: un `[x](y)` dentro de codigo no es un enlace
        for m in BACKTICK.finditer(line):
            tok = m.group(1).strip().split()
            if not tok:
                continue
            raw = tok[0]
            if not raw.startswith(ROOT_PREFIXES) or PLACEHOLDER.search(raw):
                continue
            raw = LINE_SUFFIX.sub("", raw).rstrip(".,;:)")
            yield n, os.path.normpath(raw), m.group(0)
        prose = BACKTICK.sub("", line)
        for m in MD_LINK.finditer(prose):
            target = m.group(1)
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#"):
                continue
            target = target.split("#", 1)[0].split("?", 1)[0]
            if not target or PLACEHOLDER.search(target):
                continue
            if target.startswith("/"):
                resolved = target.lstrip("/")
            else:
                resolved = os.path.normpath(os.path.join(docdir, target))
            yield n, resolved, f"({m.group(1)})"


def check(root):
    """Devuelve (problemas, docs revisados, docs congelados salteados)."""
    files = tracked(root)
    fset, dirs = build_index(files)
    docs = [f for f in files if f.endswith(".md") and in_scope(f)]
    if not docs:
        raise Unreadable("el alcance quedo vacio: ningun doc vigente que revisar")
    problems, checked, frozen = [], 0, 0
    for doc in docs:
        try:
            text = (Path(root) / doc).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise Unreadable(f"{doc}: {exc}")
        if is_frozen(text):
            frozen += 1
            continue
        checked += 1
        for n, path, written in candidates(doc, text):
            if path.startswith(".."):
                problems.append(f"{doc}:{n}: {written} sale del repo")
            elif not exists(path, fset, dirs) and not is_build_output(path):
                problems.append(f"{doc}:{n}: {written} -> {path} no esta en git ls-files")
    return problems, checked, frozen


# ---------------------------------------------------------------------------
# El self-test. Corre ANTES del lint: si el parser se rompe (el regex deja de
# matchear, el alcance queda vacio), el lint queda verde para siempre.
# ---------------------------------------------------------------------------

def _toy_repo(tmp, docs):
    base = {
        "scripts/gate.sh": "",
        "docs/dev/arquitectura.md": "# ok\n",
        "audio/src/main/cpp/CLAUDE.md": "# ok\n",
    }
    base.update(docs)
    for rel, body in base.items():
        p = Path(tmp) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    subprocess.run(["git", "init", "-q", tmp], check=True)
    subprocess.run(["git", "-C", tmp, "add", "-A"], check=True)


def _run(docs):
    with tempfile.TemporaryDirectory() as tmp:
        _toy_repo(tmp, docs)
        return check(tmp)


def self_test():
    fallos = []
    frozen_mark = "# Viejo\n\n> **Histórico — congelado.** Ultimo cambio: 2026-04-08.\n\n"
    proposal_mark = "# Viejo\n\n**Propuesta previa** a la spec.\n\n"
    casos = [
        # (nombre, docs, debe_fallar, texto que el problema tiene que nombrar)
        ("limpio", {"CLAUDE.md": "[a](docs/dev/arquitectura.md) `scripts/gate.sh --only ios`"
                    " `audio/src/main/cpp` `docs/dev/arquitectura.md:12`\n"}, False, None),
        ("enlace roto en doc vigente", {"docs/dev/x.md": "[a](no-existe.md)\n"}, True, "no-existe.md"),
        ("enlace relativo con ../ roto", {"audio/CLAUDE.md": "[a](../docs/dev/nada.md)\n"}, True, "docs/dev/nada.md"),
        ("backtick roto en doc vigente", {"README.md": "corre `scripts/no-existe.sh`\n"}, True, "scripts/no-existe.sh"),
        ("enlace roto en doc congelado", {"docs/dev/viejo.md": frozen_mark + "[a](no-existe.md)\n"}, False, None),
        ("backtick roto en propuesta previa", {"docs/ci/p.md": proposal_mark + "`scripts/nada.sh`\n"}, False, None),
        ("correspondencia fuera del alcance", {"docs/engine/carta.md": "[a](nada.md)\n",
                                               "docs/engine/README.md": "[a](nada.md)\n"}, False, None),
        ("contrato del afinador SI en alcance", {"docs/tuner/accuracy_contract.md": "`docs/nada.md`\n"}, True, "docs/nada.md"),
        ("salida de build exceptuada", {"CLAUDE.md": "`audio/build/outputs/aar` `audio/src/main/cpp/tests/build`\n"}, False, None),
        ("placeholder ignorado", {"CLAUDE.md": "`docs/<x>.md` `scripts/check-*.py` `audio/…/foo`\n"}, False, None),
        ("cercado ignorado", {"CLAUDE.md": "```\n`scripts/nada.sh` [a](nada.md)\n```\n"}, False, None),
        ("http ignorado", {"CLAUDE.md": "[a](https://example.com/x) [b](#ancla)\n"}, False, None),
        ("ancla en enlace roto", {"CLAUDE.md": "[a](docs/dev/nada.md#seccion)\n"}, True, "docs/dev/nada.md"),
    ]
    for nombre, docs, debe_fallar, nombra in casos:
        try:
            probs, checked, _ = _run(docs)
        except Unreadable as exc:
            fallos.append(f"{nombre}: no pudo leer ({exc})")
            continue
        if checked == 0:
            fallos.append(f"{nombre}: no reviso ningun doc")
        if debe_fallar and not any(nombra in p for p in probs):
            fallos.append(f"{nombre}: NO se detecto ({probs})")
        if not debe_fallar and probs:
            fallos.append(f"{nombre}: dio rojo sin razon ({probs})")

    # "no pude leer" no es un pase: un arbol sin docs vigentes es rojo
    try:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "x.txt").write_text("", encoding="utf-8")
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "add", "-A"], check=True)
            check(tmp)
        fallos.append("un alcance vacio dio verde")
    except Unreadable:
        pass

    if fallos:
        print(f"\n{RED}self-test ROJO{OFF} — {len(fallos)} caso(s):")
        for f in fallos:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}self-test verde{OFF} — el guardrail sabe fallar ({len(casos) + 1} casos).")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Las rutas de los docs vigentes existen en git.")
    ap.add_argument("--self-test", action="store_true",
                    help="verifica que el guardrail SABE fallar. Corre ANTES del lint.")
    ap.add_argument("--root", default=str(REPO))
    args = ap.parse_args()
    if args.self_test:
        return self_test()
    try:
        problems, checked, frozen = check(args.root)
    except Unreadable as exc:
        print(f"{RED}FALLA{OFF} — {exc}")
        return 1
    if problems:
        print(f"{RED}FALLA{OFF} — {len(problems)} ruta(s) rota(s) en docs vigentes:")
        for p in problems:
            print(f"  {p}")
        print("\n  Se arregla el doc (o el doc se congela con su marca). Una salida de build")
        print("  legitima va a BUILD_OUTPUTS con su razon.")
        return 1
    print(f"{GREEN}OK{OFF} — {checked} docs vigentes sin rutas rotas ({frozen} congelados salteados).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
