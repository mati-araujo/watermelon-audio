#!/usr/bin/env python3
"""
check-tsf-load-alloc.py — toda reserva de la carga de un SoundFont pasa por el presupuesto (REQ-048 S5, D12).

`tsf.h` lleva un contador unico (`tsf_load_budget`) por el que pasa TODA reserva que depende del
contenido del font: `tsf_budget_malloc` / `tsf_budget_realloc` chequean ANTES de pedir el limite de su
categoria y el techo T. Un `TSF_MALLOC` / `TSF_REALLOC` nuevo en el camino de carga, fuera de esos dos, es
una reserva que ningun limite ve: este lint lo rechaza.

Que se permite, por NOMBRE DE FUNCION (no por numero de linea):
  - los dos envoltorios (`WRAPPERS`);
  - las funciones que reservan fuera de la carga (`OUTSIDE_LOAD`): la copia de un tsf cargado, las voces y
    los canales, cuyo tamano no depende del contenido del font. Una entrada que ya no existe sobra y falla
    (trinquete en las dos direcciones), y si un envoltorio desaparece el lint falla en vez de quedar vacio.

Uso: python3 scripts/check-tsf-load-alloc.py [ruta/a/tsf.h]     |     --self-test
"""
import re
import sys
from pathlib import Path

DEFAULT_HEADER = Path(__file__).resolve().parent.parent / "audio/src/main/cpp/thirdparty/tinysoundfont/tsf.h"

WRAPPERS = {"tsf_budget_malloc", "tsf_budget_realloc"}
OUTSIDE_LOAD = {
    "tsf_copy",          # refCount y struct del tsf ya cargado
    "tsf_set_max_voices",  # voces
    "tsf_note_on",       # voces (crece al disparar una nota)
    "tsf_channel_init",  # canales
}
ALLOC = re.compile(r"\bTSF_(?:MALLOC|REALLOC)\b")
# Las lineas que DEFINEN o COMPRUEBAN la macro no son llamadas.
MACRO_PLUMBING = re.compile(r"^\s*#\s*(?:if|ifdef|ifndef|elif|define\s+TSF_(?:MALLOC|REALLOC|FREE))\b")


def strip_comments_and_strings(text):
    """Quita comentarios y literales conservando los saltos de linea (los numeros de linea no se mueven)."""
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append("\n" * text.count("\n", i, end))
            i = end
        elif c in "\"'":
            quote = c
            i += 1
            while i < n and text[i] != quote:
                i += 2 if text[i] == "\\" else 1
            i += 1
            out.append('""')
        else:
            out.append(c)
            i += 1
    return "".join(out)


def find_allocations(text):
    """Devuelve [(linea, funcion)] de cada TSF_MALLOC / TSF_REALLOC; `funcion` es la definicion de nivel 0 que la contiene."""
    code = strip_comments_and_strings(text)
    found = []
    depth = 0
    header = ""      # texto de nivel 0 desde el ultimo `;` o `}`
    current = None   # funcion de nivel 0 en curso
    continued = False  # la linea anterior es una directiva que sigue con `\`
    for lineno, line in enumerate(code.split("\n"), 1):
        directive = continued or line.lstrip().startswith("#")
        continued = directive and line.rstrip().endswith("\\")
        if MACRO_PLUMBING.match(line):
            continue
        starts = {m.start() for m in ALLOC.finditer(line)}
        for pos, ch in enumerate(line):
            if pos in starts:
                found.append((lineno, current if depth > 0 else "<nivel de archivo>"))
            if directive and depth == 0:
                continue  # una directiva a nivel de archivo no es el encabezado de ninguna funcion
            if ch == "{" and depth == 0 and re.search(r'\bextern\s*""\s*$', header):
                header = ""  # `extern "C" {` no es una funcion: el archivo entero vive dentro
                continue
            if ch == "}" and depth == 0:
                continue  # el cierre de ese `extern "C"`
            if ch == "{":
                if depth == 0:
                    names = re.findall(r"(\w+)\s*\(", header)
                    current = names[-1] if names else "<anonimo>"
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
                if depth == 0:
                    header = ""
                    current = None
            elif ch == ";" and depth == 0:
                header = ""
            elif depth == 0:
                header += ch
        if depth == 0:
            header += "\n"
    return found


def functions_of(text):
    code = strip_comments_and_strings(text)
    return set(re.findall(r"\b(\w+)\s*\([^;{}]*\)\s*\{", code))


def check(text):
    problems = []
    seen = {fn for _, fn in find_allocations(text)}
    for lineno, fn in find_allocations(text):
        if fn not in WRAPPERS and fn not in OUTSIDE_LOAD:
            problems.append(f"linea {lineno}: TSF_MALLOC/TSF_REALLOC en `{fn}`, fuera del envoltorio del presupuesto "
                            f"(usa tsf_budget_malloc / tsf_budget_realloc, o declara la funcion en OUTSIDE_LOAD si no depende del font)")
    defined = functions_of(text)
    for w in sorted(WRAPPERS):
        if w not in seen:
            problems.append(f"el envoltorio `{w}` ya no reserva con TSF_MALLOC/TSF_REALLOC: el lint quedaria vacio")
    for fn in sorted(OUTSIDE_LOAD):
        if fn not in defined:
            problems.append(f"`{fn}` esta en OUTSIDE_LOAD y ya no existe en tsf.h: saca la entrada")
    return problems


SELF_TEST_OK = """
static void* tsf_budget_malloc(struct b* b, int cat, unsigned long long bytes)
{
    void* p = TSF_MALLOC((size_t)bytes);   /* TSF_MALLOC en un comentario no cuenta */
    return p;
}
static void* tsf_budget_realloc(struct b* b, int cat, void* ptr, unsigned long long o, unsigned long long n)
{
    return TSF_REALLOC(ptr, (size_t)n);
}
TSFDEF tsf* tsf_copy(tsf* f) { int* r = (int*)TSF_MALLOC(sizeof(int)); return 0; }
TSFDEF int tsf_set_max_voices(tsf* f, int n) { f->v = TSF_REALLOC(f->v, n); return 1; }
TSFDEF int tsf_note_on(tsf* f) { f->v = TSF_REALLOC(f->v, 4); return 1; }
static struct tsf_channel* tsf_channel_init(tsf* f, int c) { f->c = TSF_MALLOC(4); return 0; }
#if !defined(TSF_MALLOC) || !defined(TSF_REALLOC)
#  define TSF_MALLOC  malloc
#  define TSF_REALLOC realloc
#endif
TSFDEF tsf* tsf_load(struct tsf_stream* s)
{
    TSF_FREE(x);
    x = tsf_budget_malloc(&b, 0, 4);
    return 0;
}
"""


def self_test():
    failures = []

    def expect(name, text, want_problem):
        got = check(text)
        if bool(got) != want_problem:
            failures.append(f"{name}: esperaba {'un problema' if want_problem else 'nada'}, dio {got}")

    expect("el envoltorio y la allow-list se aceptan", SELF_TEST_OK, False)
    expect("un TSF_MALLOC en tsf_load se detecta",
           SELF_TEST_OK.replace("x = tsf_budget_malloc(&b, 0, 4);", "x = TSF_MALLOC(4);"), True)
    expect("un TSF_REALLOC en una funcion de carga se detecta",
           SELF_TEST_OK + "static int tsf_load_samples(void) { p = (float*)TSF_REALLOC(p, 8); return 1; }\n", True)
    expect("un TSF_MALLOC dentro de una macro de tsf_load se detecta",
           SELF_TEST_OK.replace("    TSF_FREE(x);", "    #define H(n) (x = TSF_MALLOC(n))\n    TSF_FREE(x);"), True)
    expect("un TSF_MALLOC a nivel de archivo se detecta", SELF_TEST_OK + "static void* g = TSF_MALLOC(4);\n", True)
    wrapped = 'extern "C" {\n' + SELF_TEST_OK + '\n}\n'
    expect("dentro de extern \"C\" tambien se acepta", wrapped, False)
    expect("dentro de extern \"C\" tambien se detecta", wrapped.replace("x = tsf_budget_malloc(&b, 0, 4);", "x = TSF_REALLOC(x, 4);"), True)
    expect("sin el envoltorio de malloc el lint no queda vacio",
           SELF_TEST_OK.replace("void* p = TSF_MALLOC((size_t)bytes);", "void* p = 0;"), True)
    expect("una entrada de la allow-list que ya no existe sobra",
           SELF_TEST_OK.replace("tsf_channel_init", "tsf_channel_start"), True)
    if failures:
        print("check-tsf-load-alloc --self-test ROJO:", *failures, sep="\n  ", file=sys.stderr)
        return 1
    print("check-tsf-load-alloc --self-test: OK")
    return 0


def main(argv):
    if argv[1:] == ["--self-test"]:
        return self_test()
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_HEADER
    problems = check(path.read_text(encoding="utf-8"))
    if problems:
        print(f"check-tsf-load-alloc: {len(problems)} problema(s) en {path}", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 1
    print(f"check-tsf-load-alloc: OK ({path.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
