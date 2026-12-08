#!/usr/bin/env python3
# ============================================================================
# Los mutantes de affected-gates.py y touches-native.sh (REQ-074 S1, AC-074.13).
#
#   python3 scripts/mutate-affected-gates.py
#
# Copia el filtro, la vista, sus tests y el banco a un tmpdir por mutante,
# aplica UNA sustitución textual y corre sólo el test que debe cazarla: tiene
# que dar rojo. Antes de mutar corre todo sin mutar y exige verde (y cada test
# nombrado por un mutante, para que un nombre mal escrito no cuente como «cae»).
#   - si el ancla no está en el archivo: ERROR del corredor (rc 2), no «sobrevivió»
#   - si un mutante sobrevive: lo nombra y sale rc 1
# Sólo stdlib; no toca el repo. Lo corre el job `lints` (AC-074.14).
# ============================================================================
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
ARCHIVOS = ("affected-gates.py", "touches-native.sh", "test-affected-gates.py",
            "test-touches-native.sh", "affected-gates-banco.json")
FILTRO, VISTA = "affected-gates.py", "touches-native.sh"
SH = "test-touches-native.sh"
TIMEOUT = 300

# Tests de test-affected-gates.py que cazan cada familia de mutantes.
CADA_RUTA = "TestTablaRutaCeldas.test_cada_ruta_da_sus_celdas_y_su_marca_nativa"
BANCO = "TestBanco.test_las_celdas_de_cada_pr"
RANGO = "TestCliRango."
ARBOL = "TestCliArbol."


def nunca(nombre):
    """Un script que usan otras celdas, metido en la lista cerrada de lints."""
    return ("lista cerrada de lints (D23)", "«%s» en la lista cerrada" % nombre, FILTRO,
            [("LISTA_CERRADA = (\n", 'LISTA_CERRADA = (\n    "%s",\n' % nombre)], [CADA_RUTA])


# (guarda, mutante, archivo, [(ancla, reemplazo)], [tests que lo cazan])
MUTANTES = [
    ("merge-base y --no-renames", "sacar --no-renames", FILTRO,
     [('"--no-renames", ', "")],
     [RANGO + "test_un_rename_cuenta_los_dos_lados", ARBOL + "test_rename_en_el_indice_cuenta_los_dos_lados"]),
    ("merge-base y --no-renames", "base con dos puntos (diff contra la base)", FILTRO,
     [("*DIFF, mb, head_sha", "*DIFF, base_sha, head_sha")],
     [RANGO + "test_el_rango_sale_del_merge_base_no_de_dos_puntos"]),
    ("merge-base y --no-renames", "base con dos puntos en el árbol", FILTRO,
     [("*DIFF, mb))", "*DIFF, base_sha))")],
     [ARBOL + "test_cambio_sin_commitear_y_contra_el_merge_base"]),
    ("release por version=", "version= comparada contra la base y no contra el merge-base", FILTRO,
     [("_gradle_properties(cwd, mb), _gradle_properties(cwd, head_sha)",
       "_gradle_properties(cwd, base_sha), _gradle_properties(cwd, head_sha)")],
     [RANGO + "test_la_version_se_compara_contra_el_merge_base_y_no_contra_la_base"]),
    ("release por version=", "version= del árbol comparada contra la base", FILTRO,
     [("_gradle_properties(top, mb), _leer_arbol(top)", "_gradle_properties(top, base_sha), _leer_arbol(top)")],
     [ARBOL + "test_la_version_del_arbol_se_compara_contra_el_merge_base"]),
    ("release por version=", "release no marcado", FILTRO,
     [('"release": bool(version_cambiada)', '"release": False')],
     ["TestTablaRutaCeldas.test_gradle_properties_con_version_cambiada_es_release"]),
    ("--head", "ignorar --head", FILTRO,
     [('a.head or "HEAD"', '"HEAD"')],
     [RANGO + "test_head_explicito_es_el_que_se_mira"]),
    ("tabla de reglas", "borrar la regla de commonMain (cae al default)", FILTRO,
     [('"audio/src/commonMain/**"', '"audio/src/commonMain-borrada/**"')],
     [CADA_RUTA, BANCO]),
    ("tabla de reglas", "borrar la regla de la atestación (cae a .github/**)", FILTRO,
     [('("atestación", (".github/local-gate.json",)', '("atestación", (".github/local-gate-borrada.json",)')],
     [CADA_RUTA]),
    ("default «todas»", "angostar el default a vacío", FILTRO,
     [("\nDEFAULT = CELDAS\n", "\nDEFAULT = ()\n")],
     ["TestTablaRutaCeldas.test_ruta_sin_regla_lo_dice_y_da_las_ocho",
      "TestCliRutas.test_ruta_sin_regla_en_el_cli"]),
    ("un solo script que corre", "romper el script (sintaxis)", FILTRO,
     [("import argparse\n", "import argparse\nesto no es python (((\n")],
     ["TestCliRutas.test_json_trae_el_contrato_completo"]),
    ("exclusiones cerradas", "ios fuera de commonMain", FILTRO,
     [('("audio/src/commonMain/**",), ("lints", "build", "ios")',
       '("audio/src/commonMain/**",), ("lints", "build")')],
     [CADA_RUTA, BANCO]),
    ("exclusiones cerradas", "windows-cross fuera de cpp/**/tests/**", FILTRO,
     [('tuple(c for c in CELDAS if c != "ios"), True',
       'tuple(c for c in CELDAS if c not in ("ios", "windows-cross")), True')],
     [CADA_RUTA]),
    ("exclusiones cerradas", "windows-cross fuera de jvmSharedMain", FILTRO,
     [('("lints", "build", "windows-cross", "ios"), False)', '("lints", "build", "ios"), False)')],
     [CADA_RUTA]),
    ("prosa", "prosa sin celdas (CLAUDE.md da [] en vez de [lints])", FILTRO,
     [('("**/*.md", "docs/**", "LICENSE", ".gitignore"), ("lints",), False',
       '("**/*.md", "docs/**", "LICENSE", ".gitignore"), (), False')],
     [CADA_RUTA, BANCO]),
    ("prosa", "accuracy_contract.md como prosa", FILTRO,
     [('"docs/tuner/accuracy_contract.md"', '"docs/tuner/accuracy_contract.mdx"')],
     [CADA_RUTA, "TestCliRutas.test_nativa_por_rutas"]),
    ("prosa", "NOTICE como prosa", FILTRO,
     [('"LICENSE", ".gitignore"', '"LICENSE", "NOTICE", ".gitignore"')],
     [CADA_RUTA]),
    ("CMake en cualquier profundidad", "regla de CMake sólo en la raíz (harness/x/CMakeLists.txt)", FILTRO,
     [('"**/CMakeLists.txt"', '"CMakeLists.txt"')],
     [CADA_RUTA]),
    ("rango vacío ≠ salida inválida", "rango vacío tomado como «ninguna celda»", FILTRO,
     [('    elif not entradas:\n        union.add("lints")', "    elif not entradas:\n        pass")],
     ["TestTablaRutaCeldas.test_conjunto_vacio_es_solo_lints",
      RANGO + "test_rango_vacio_no_es_salida_invalida"]),
    ("indeterminado fail-closed", "indeterminado con rc 1 (se confunde con «no toca»)", FILTRO,
     [("RC_INDETERMINADO = 3", "RC_INDETERMINADO = 1")],
     ["TestIndeterminado.test_nativa_indeterminada_es_3_nunca_1", "TestIndeterminado.test_base_inexistente"]),
    ("indeterminado fail-closed", "indeterminado con las celdas vacías", FILTRO,
     [('"release": False, "celdas": list(CELDAS)', '"release": False, "celdas": []')],
     ["TestIndeterminado.test_base_inexistente"]),
    ("modo árbol", "modo árbol sin untracked", FILTRO,
     [('nuevos = _nul(_git(top, "ls-files", "--others", "--exclude-standard", "-z"))', "nuevos = []")],
     [ARBOL + "test_untracked_no_ignorado_cuenta"]),
    nunca("check-windows-not-run.py"),
    nunca("check-jni-symbols.py"),
    nunca("jni_bridge_source.py"),
    nunca("cpp_callgraph.py"),
    nunca("check-release-flags.py"),
    nunca("check-no-ui-in-library.sh"),
    nunca("check-time-dependence.sh"),
    nunca("smoke-device.sh"),
    nunca("smoke-device-fixtures/g42-x/harness-smoke.txt"),
    ("touches-native es una vista", "salida vacía del filtro tomada como «no toca» (rc 1)", VISTA,
     [('*) indeterminado "salida del filtro vacia o invalida" ;;', "*) exit 1 ;;")],
     [SH]),
    ("touches-native es una vista", "indeterminado degradado a rc 1", VISTA,
     [("exit 2; }", "exit 1; }")],
     [SH]),
    ("touches-native es una vista", "una regla propia que contradice al filtro (*.cmake → no toca)", VISTA,
     [('exit "$RC"',
       'if [ "$RC" -eq 0 ]; then\n    RC=1\n'
       "    while IFS= read -r p; do case \"$p\" in *.cmake) ;; *) RC=0 ;; esac; done"
       " < <(sed -n '/^toca código nativo/,$ s/^  //p' <<<\"$OUT\")\nfi\nexit \"$RC\"")],
     [SH]),
]


class ErrorDelCorredor(Exception):
    pass


def preparar(destino):
    os.makedirs(destino)
    for f in ARCHIVOS:
        shutil.copy2(os.path.join(AQUI, f), os.path.join(destino, f))


def correr(destino, test):
    """rc, salida de un test dentro de `destino` (una copia de scripts/)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(AFFECTED_GATES=os.path.join(destino, FILTRO), PYTHONDONTWRITEBYTECODE="1")
    cmd = ["bash", SH] if test == SH else [sys.executable, "test-affected-gates.py"] + ([test] if test else [])
    try:
        p = subprocess.run(cmd, cwd=destino, env=env, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ErrorDelCorredor("`%s` tardó más de %d s en %s" % (" ".join(cmd), TIMEOUT, destino))
    return p.returncode, p.stdout + p.stderr


def mutar(tmp, i, mutante):
    guarda, nombre, archivo, sustituciones, tests = mutante
    destino = os.path.join(tmp, "m%02d" % i, "scripts")
    preparar(destino)
    ruta = os.path.join(destino, archivo)
    with open(ruta, encoding="utf-8") as f:
        texto = f.read()
    for ancla, reemplazo in sustituciones:
        if ancla not in texto:
            raise ErrorDelCorredor("mutante «%s»: el ancla %r no está en %s" % (nombre, ancla, archivo))
        texto = texto.replace(ancla, reemplazo)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(texto)
    caen = []
    for t in tests:
        rc, _ = correr(destino, t)
        if rc != 0:
            caen.append(t)
    return caen


def main():
    tmp = tempfile.mkdtemp(prefix="wma-mutate-ag.")
    try:
        base = os.path.join(tmp, "base", "scripts")
        preparar(base)
        especificos = sorted({t for m in MUTANTES for t in m[4]})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            previos = list(ex.map(lambda t: (t, correr(base, t)), [None, SH] + especificos))
        rojos = [(t, out) for t, (rc, out) in previos if rc != 0]
        if rojos:
            for t, out in rojos:
                print("ROJO sin mutar: %s\n%s" % (t or "test-affected-gates.py", out[-1500:]), file=sys.stderr)
            print("el corredor exige verde antes de mutar", file=sys.stderr)
            return 2
        print("sin mutar: test-affected-gates.py, %s y %d tests nombrados, verdes" % (SH, len(especificos)))

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futuros = [ex.submit(mutar, tmp, i, m) for i, m in enumerate(MUTANTES)]
            resultados = []
            for m, fut in zip(MUTANTES, futuros):
                try:
                    resultados.append(fut.result())
                except ErrorDelCorredor as e:
                    print("ERROR del corredor: %s" % e, file=sys.stderr)
                    return 2

        print("\n| guarda | mutante | test que cae |\n|---|---|---|")
        sobrevivientes = []
        for (guarda, nombre, _, _, _), caen in zip(MUTANTES, resultados):
            print("| %s | %s | %s |" % (guarda, nombre, ", ".join(caen) if caen else "NINGUNO (sobrevivió)"))
            if not caen:
                sobrevivientes.append(nombre)
        print("\n%d mutantes, %d rojos, %d sobrevivieron" % (
            len(MUTANTES), len(MUTANTES) - len(sobrevivientes), len(sobrevivientes)))
        for nombre in sobrevivientes:
            print("SOBREVIVIÓ: %s" % nombre, file=sys.stderr)
        return 1 if sobrevivientes else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
