#!/usr/bin/env python3
# ============================================================================
# Los mutantes de affected-gates.py y touches-native.sh (REQ-074 S1, AC-074.13).
#
#   python3 scripts/mutate-affected-gates.py [--solo TEXTO]... [--con-gradle]
#     --solo: sólo los mutantes cuya guarda o nombre contiene TEXTO (para iterar; la corrida entera la hace el CI)
#
# Copia el filtro, la vista, sus tests y el banco a un tmpdir por mutante,
# aplica UNA sustitución textual y corre sólo el test que debe cazarla: tiene
# que dar rojo. Antes de mutar corre todo sin mutar y exige verde (y cada test
# nombrado por un mutante, para que un nombre mal escrito no cuente como «cae»).
#   - si el ancla no está en el archivo: ERROR del corredor (rc 2), no «sobrevivió»
#   - si un mutante sobrevive: lo nombra y sale rc 1
# Sólo stdlib; no toca el repo. Lo corre el job `lints` (AC-074.14).
#
# «No evaluable acá»: fuera de macOS los tests de `--trazar` (`log stream`, `sandbox-exec`) se saltean. Un mutante
# cuyos tests nombrados se saltearon TODOS en la corrida sin mutar (unittest los reportó skipped) no es ni rojo ni
# sobreviviente: se informa aparte, con su cuenta y su motivo. En macOS un test salteado sigue contando como
# sobreviviente. Tope: ese conjunto tiene que ser EXACTAMENTE el de los mutantes cuyos tests están marcados en
# test-affected-gates.py con `skipUnless(... sys.platform == "darwin" ...)`; un skip nuevo no esconde mutantes (rc 2).
#
# `--con-gradle` agrega el mutante de D19, que SÍ toca el repo (un archivo, restaurado
# en un `finally` y verificado con `git diff --quiet`) y necesita Gradle y los build
# dirs de iOS: saca `**/*.md` del `exclude` de buildIosNativeLib y exige que
# `--auditar ios` dé rojo nombrando un `.md` de cpp/. Opt-in: no corre en el job `lints`.
# ============================================================================
import concurrent.futures
import json
import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
ARCHIVOS = ("affected-gates.py", "touches-native.sh", "test-affected-gates.py",
            "test-touches-native.sh", "affected-gates-banco.json", "mutate-affected-gates.py")
FILTRO, VISTA = "affected-gates.py", "touches-native.sh"
SH = "test-touches-native.sh"
TIMEOUT = 900

# Tests de test-affected-gates.py que cazan cada familia de mutantes.
CADA_RUTA = "TestTablaRutaCeldas.test_cada_ruta_da_sus_celdas_y_su_marca_nativa"
BANCO = "TestBanco.test_las_celdas_de_cada_pr"
RANGO = "TestCliRango."
ARBOL = "TestCliArbol."


def nunca(nombre):
    """Un script que usan otras celdas, metido en la lista cerrada de lints."""
    return ("lista cerrada de lints (D23)", "«%s» en la lista cerrada" % nombre, FILTRO,
            [("LISTA_CERRADA = (\n", 'LISTA_CERRADA = (\n    "%s",\n' % nombre)], [CADA_RUTA])


AUDITA = "TestAuditoria."
PERFIL = "TestPerfilDeTraza.test_ningun_archivo_trackeado_cae_bajo_una_exclusion_del_perfil"
PERFIL_REGEX = "TestPerfilDeTraza.test_el_perfil_excluye_lo_que_no_puede_ser_trackeado_y_deja_lo_trackeable"
LECTURAS = "TestTablaRutaCeldas.test_lo_que_se_lee_en_corrida_lo_da_la_tabla_para_cada_celda_que_declara"


def audit(mutante, ancla, reemplazo, tests):
    return ("auditoría contra inputs reales (AC-074.2)", mutante, FILTRO, [(ancla, reemplazo)],
            [t if t.startswith("Test") else AUDITA + t for t in tests])


def stream(mutante, ancla, reemplazo, tests):
    return ("--trazar ve las lecturas con `log stream` (D49)", mutante, FILTRO, [(ancla, reemplazo)],
            [t if t.startswith("Test") else AUDITA + t for t in tests])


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
     [("_gradle_properties(cwd, mb, r), _gradle_properties(cwd, head_sha, r)",
       "_gradle_properties(cwd, base_sha, r), _gradle_properties(cwd, head_sha, r)")],
     [RANGO + "test_la_version_se_compara_contra_el_merge_base_y_no_contra_la_base"]),
    ("release por version=", "version= del árbol comparada contra la base", FILTRO,
     [("version_cambiada(_gradle_properties(top, mb, r), _leer_arbol(top, r))",
       "version_cambiada(_gradle_properties(top, base_sha, r), _leer_arbol(top, r))")],
     [ARBOL + "test_la_version_del_arbol_se_compara_contra_el_merge_base"]),
    ("release por version=", "release no marcado", FILTRO,
     [('"release": bool(version_cambiada)', '"release": False')],
     ["TestTablaRutaCeldas.test_gradle_properties_con_version_cambiada_es_release"]),
    ("--head", "ignorar --head", FILTRO,
     [('a.head or "HEAD"', '"HEAD"')],
     [RANGO + "test_head_explicito_es_el_que_se_mira"]),
    ("tabla de reglas", "borrar la regla de commonMain (cae al default)", FILTRO,
     [('"audio/src/commonMain/**"', '"audio/src/commonMain-borrada/**"')],
     [CADA_RUTA]),  # el banco no lo caza: ningún PR del banco toca commonMain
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
     [('("contrato del afinador", ("docs/tuner/accuracy_contract.md",)', '("contrato del afinador", ("docs/tuner/accuracy_contract.mdx",)')],
     [CADA_RUTA, "TestCliRutas.test_nativa_por_rutas"]),
    ("prosa", "NOTICE como prosa", FILTRO,
     [('"LICENSE", ".gitignore"', '"LICENSE", "NOTICE", ".gitignore"')],
     [CADA_RUTA]),
    ("CMake en cualquier profundidad", "regla de CMake sólo en la raíz (harness/x/CMakeLists.txt)", FILTRO,
     [('"**/CMakeLists.txt"', '"CMakeLists.txt"')],
     [CADA_RUTA]),
    ("rango desde un subdirectorio", "el modo rango sin fijar el toplevel (ls-tree relativo al cwd)", FILTRO,
     [("    cwd = _toplevel(cwd)  # `git ls-tree` es relativo al cwd: desde un subdirectorio no vería gradle.properties\n", "")],
     [RANGO + "test_desde_un_subdirectorio_la_version_y_las_rutas_son_las_del_toplevel"]),
    ("--rutas normalizadas (D24)", "sacar la validación de rutas no normalizadas", FILTRO,
     [('if {"", ".", ".."} & set(r.split("/")):', "if False:")],
     ["TestCliRutas.test_una_ruta_no_normalizada_es_error_de_uso"]),
    ("lecturas en corrida = tabla", "volver a poner la entrada ancha cpp/*/tests/** (toma el README.md)", FILTRO,
     [('("audio/src/main/cpp/*/tests/testdata/**", ', '("audio/src/main/cpp/*/tests/**", ')],
     [LECTURAS]),
    ("lecturas en corrida = tabla", "una entrada declara una celda que la tabla no da (accuracy_contract.md en las 8)", FILTRO,
     [('("docs/tuner/accuracy_contract.md", _CPP_LINUX_Y_MACOS,', '("docs/tuner/accuracy_contract.md", CELDAS,')],
     [LECTURAS]),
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
    nunca("jni-preinit-config.txt"),  # D29: PreInitConfigJniTest.kt (celda build) lo lee al correr
    ("release por version=", "version= leída con la primera ocurrencia (Properties se queda con la última)", FILTRO,
     [("return (valores[-1] if valores else None), len(valores) > 1", "return (valores[0] if valores else None), len(valores) > 1")],
     ["TestVersionCambiada.test_la_ultima_ocurrencia_gana_y_una_clave_duplicada_es_release"]),
    ("release por version=", "clave version duplicada no fuerza release", FILTRO,
     [("return dup1 or dup2 or v1 != v2", "return v1 != v2")],
     ["TestVersionCambiada.test_la_ultima_ocurrencia_gana_y_una_clave_duplicada_es_release"]),
    ("release por version=", "separador sólo `=` (no `:` ni blanco)", FILTRO,
     [('linea[j] not in blancos + "=:"', 'linea[j] not in "="')],
     ["TestVersionCambiada.test_se_parsea_como_java_util_properties"]),
    ("release por version=", "sólo el gradle.properties de la raíz", FILTRO,
     [('return ruta == "gradle.properties" or ruta.endswith("/gradle.properties")', 'return ruta == "gradle.properties"')],
     [RANGO + "test_la_version_de_cualquier_gradle_properties_es_release",
      ARBOL + "test_la_version_de_cualquier_gradle_properties_del_arbol_es_release"]),
    ("release por version=", "la version del índice no se mira en modo árbol", FILTRO,
     [("\n                 or version_cambiada(_gradle_properties(top, mb, r), _gradle_properties_indice(top, r))", "")],
     [ARBOL + "test_una_version_staged_y_revertida_en_el_arbol_sigue_siendo_release"]),
    ("modo árbol incluye el índice (D31)", "git diff sin --cached", FILTRO,
     [('indice = _nul(_git(top, *DIFF, "--cached", mb))', "indice = []")],
     [ARBOL + "test_un_cambio_staged_y_revertido_en_el_arbol_se_sigue_viendo"]),
    ("salida humana escapada", "rutas impresas sin escapar", FILTRO,
     [('para quien la lee con grep o sed."""\n', 'para quien la lee con grep o sed."""\n    return texto\n')],
     [ARBOL + "test_la_salida_humana_no_deja_inyectar_lineas"]),
    ("salida que no sale = rc 3", "la escritura de la salida no mapea su falla a rc 3", FILTRO,
     [("except Exception as e:  # UnicodeEncodeError es ValueError; None.write es AttributeError", "except ZeroDivisionError as e:")],
     [ARBOL + "test_una_salida_que_no_se_puede_escribir_es_3_nunca_0_ni_1"]),
    ("salida que no sale = rc 3", "stdout cerrado (None.write es AttributeError): ni se mira ni se atrapa", FILTRO,
     [("except Exception as e:  # UnicodeEncodeError es ValueError; None.write es AttributeError", "except (OSError, ValueError) as e:"),
      ('        if sys.stdout is None:\n            raise OSError("stdout cerrado")\n', "")],
     [ARBOL + "test_una_salida_que_no_se_puede_escribir_es_3_nunca_0_ni_1"]),
    ("ninguna excepción sale con rc 0 o 1", "sin el handler de último nivel de main", FILTRO,
     [("        return _main(argv)\n    except Exception:", "        return _main(argv)\n    except ZeroDivisionError:")],
     [ARBOL + "test_una_excepcion_inesperada_es_3_nunca_0_ni_1"]),
    ("properties como java.util.Properties", "líneas cortadas con splitlines() (también en \\x1c, \\x85, \\u2028)", FILTRO,
     [(r'lineas = re.split(r"\r\n|\r|\n", texto)', "lineas = texto.splitlines()")],
     ["TestVersionCambiada.test_solo_cortan_linea_cr_lf_y_crlf"]),
    ("la huella incluye lo trackeado e ignorado (N2)", "índice temporal vacío (sin read-tree HEAD)", FILTRO,
     [('_git(raiz, "read-tree", "HEAD", env=env)', "pass")],
     [AUDITA + "test_la_huella_ve_un_trackeado_que_matchea_gitignore"]),
    ("--trazar sella un árbol (D2)", "sin la guarda «el árbol cambió durante la corrida»", FILTRO,
     [("    if despues != antes:\n", "    if False:\n")],
     [AUDITA + "test_trazar_con_el_arbol_cambiado_durante_la_corrida_no_escribe_la_traza"]),
    ("--trazar sella un árbol (D2)", "la traza graba otra huella que la del árbol", FILTRO,
     [("% (TRAZA_VERSION, raiz, despues,", '% (TRAZA_VERSION, raiz, "0" * 40,')],
     [AUDITA + "test_lo_que_escribe_trazar_lo_acepta_auditar"]),
    ("--salida de --trazar fuera del árbol (N3)", "una --salida dentro de la raíz y no ignorada se acepta", FILTRO,
     [("        motivo = _salida_invalida(raiz, a.salida)\n        if motivo:", "        motivo = _salida_invalida(raiz, a.salida)\n        if False:")],
     [AUDITA + "test_una_salida_dentro_de_la_raiz_y_no_ignorada_es_de_uso"]),
    ("--salida de --trazar fuera del árbol (N3)", "los symlinks se resuelven sólo en el directorio padre (y tras normalizar `..`)", FILTRO,
     [("    ruta = os.path.realpath(salida)  # todo el camino, el archivo incluido: un symlink o un `..` tras un symlink escribe donde apunta\n",
       "    ruta = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(salida))), os.path.basename(salida))\n")],
     [AUDITA + "test_una_salida_que_por_symlink_cae_dentro_de_la_raiz_es_de_uso"]),
    ("--salida de --trazar fuera del árbol (N3)", "se rechaza también la --salida ignorada", FILTRO,
     [("    if p.returncode == 0:\n        return None\n    return (", "    if False:\n        return None\n    return (")],
     [AUDITA + "test_una_salida_ignorada_dentro_de_la_raiz_se_acepta"]),
    ("la traza está atada al árbol", "no comparar la huella de la traza con el árbol actual", FILTRO,
     [('if cab.get("arbol") != actual:', "if False:")],
     [AUDITA + "test_la_traza_es_de_este_arbol"]),
    ("el árbol no se ve si el índice oculta archivos (D31)", "skip-worktree y assume-unchanged no cuentan", FILTRO,
     [("    if ocultos:\n", "    if False:\n")],
     [ARBOL + "test_un_archivo_oculto_al_indice_es_indeterminado_con_su_ruta"]),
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
    audit("la auditoría ignora el rc de ninja",
          'if rc != 0:\n                    rojos.append(_rojo("herramienta falló", "ninja', 'if False:\n                    rojos.append(_rojo("herramienta falló", "ninja',
          ["test_rc_de_ninja_distinto_de_cero_es_rojo"]),
    audit("la auditoría ignora el rc de Gradle",
          'if rc != 0:\n            rojos.append(_rojo("herramienta falló", "gradle', 'if False:\n            rojos.append(_rojo("herramienta falló", "gradle',
          ["test_rc_de_gradle_distinto_de_cero_es_rojo"]),
    audit("sin mínimo por herramienta",
          '        if n < minimo:\n            rojos.append(', '        if False:\n            rojos.append(',
          ["test_por_debajo_del_minimo_es_rojo"]),
    audit("sin mínimo por carpeta de build",
          '            if n < minimo:\n                rojos.append(', '            if False:\n                rojos.append(',
          ["test_por_debajo_del_minimo_es_rojo"]),
    audit("inventario vacío = verde",
          'if not crudas:\n                    rojos.append(_rojo("inventario vacío", "ninja', 'if False:\n                    rojos.append(_rojo("inventario vacío", "ninja',
          ["test_inventario_vacio_es_rojo"]),
    audit(".ninja_deps ausente = verde",
          "if not os.path.isfile(deps) or os.path.getsize(deps) == 0:", "if False:",
          ["test_ninja_deps_ausente_es_rojo"]),
    audit("build dir esperado ausente = verde",
          "if len(dirs) < min_dirs:", "if False:",
          ["test_un_build_dir_esperado_ausente_es_rojo"]),
    audit("no cruza con git ls-files (un generado bajo tests/ da falso rojo y cuenta para el mínimo)",
          "(a_ruta_del_repo(raiz, d, c) for c in crudas) if r in rastreados}", "(a_ruta_del_repo(raiz, d, c) for c in crudas) if r}",
          ["test_los_generados_no_cuentan_ni_dan_falso_rojo", "test_fuera_del_repo_no_cuenta"]),
    audit("windows-cross mira todos los toolchains (el resto de otro es propio)",
          'return patron.replace("{prefijo}", carpeta), None', 'return patron.replace("{prefijo}", "*"), None',
          ["test_un_resto_de_otro_toolchain_ni_da_rojo_ni_cuenta_AUDITORIA",
           "test_si_falta_el_build_dir_propio_es_rojo_aunque_haya_restos_de_otro_toolchain",
           "test_los_restos_de_otro_toolchain_no_suman_a_los_minimos"]),
    audit("el toolchain propio ignora WMA_CROSS_PREFIX",
          'prefijo = os.environ.get("WMA_CROSS_PREFIX")', "prefijo = None",
          ["test_el_prefijo_propio_es_el_de_WMA_CROSS_PREFIX"]),
    audit("el default del toolchain no sale de check.py",
          'prefijo = m.group(1) if m else ""', 'prefijo = "x86_64-w64-mingw32-"',
          ["test_sin_prefijo_en_el_entorno_se_lee_el_default_de_check_py"]),
    audit("sin toolchain propio se audita todo",
          'return None, "no se pudo determinar el toolchain propio de windows-cross: %s" % motivo',
          'return patron.replace("{prefijo}", "*"), None',
          ["test_si_no_se_puede_determinar_el_toolchain_propio_es_rojo"]),
    audit("un prefijo con barra o comodín sirve de carpeta",
          "if not RX_PREFIJO.fullmatch(carpeta):", "if False:",
          ["test_si_no_se_puede_determinar_el_toolchain_propio_es_rojo"]),
    audit("WMA_CROSS_BUILD_DIR no vuelve el toolchain indeterminado",
          'if os.environ.get("WMA_CROSS_BUILD_DIR"):', "if False:",
          ["test_si_no_se_puede_determinar_el_toolchain_propio_es_rojo"]),
    audit("el check.py ilegible no vuelve el toolchain indeterminado",
          'except (OSError, UnicodeDecodeError) as e:\n            return None, "no se pudo leer DEFAULT_PREFIX de scripts/windows-cross/check.py: %s" % e',
          'except (OSError, UnicodeDecodeError) as e:\n            m = None',
          ["test_si_no_se_puede_determinar_el_toolchain_propio_es_rojo"]),
    audit("el mínimo por carpeta no resuelve el toolchain (carpetas vacías)",
          "patron, _motivo = _resolver_patron(patron, raiz)", "_motivo = None",
          ["test_un_resto_de_otro_toolchain_ni_da_rojo_ni_cuenta_AUDITORIA"]),
    audit("la auditoría no consulta la tabla (ruta excluida = verde)",
          'if celda not in celdas:\n                    rojos.append(_rojo("ruta excluida', 'if False:\n                    rojos.append(_rojo("ruta excluida',
          ["test_una_ruta_excluida_que_es_input_es_rojo_y_se_nombra", "test_un_input_de_gradle_excluido_es_rojo"]),
    audit("el cruce con la tabla repite el rojo de una lectura de test (fuentes traza y traza-tests)",
          '        if fuente == "traza-tests":  # subconjunto de `traza`: cruzarla repetiría cada rojo\n            continue\n', "",
          ["test_un_rojo_de_una_lectura_de_test_sale_una_sola_vez"]),
    audit("tree_stamp sin exclusión (git lee todo el árbol)",
          "if procs <= excluidos:", "if False:",
          ["test_tree_stamp_queda_excluido_por_nombre"]),
    audit("una lectura no declarada se acepta",
          "if not any(r.fullmatch(rel) for r, _q in declaradas):", "if False:",
          ["test_la_lectura_trazada_no_declarada_es_rojo"]),
    audit("una traza de una corrida roja se acepta",
          'if cab.get("rc") != "0":', "if False:",
          ["test_la_traza_tiene_que_ser_valida"]),
    audit("sin traza = verde (falta la traza no es rojo)",
          'else:\n            rojos.append(_rojo("falta la traza"', 'else:\n            avisos.append(_rojo("falta la traza"',
          ["test_sin_traza_es_rojo_salvo_opt_out_explicito"]),
    audit("la traza no exige un mínimo de tests corridos (-R NadaCoincide da verde)",
          "elif tests < minimo:", "elif False:",
          ["test_la_traza_prueba_que_ctest_corrio_la_suite"]),
    audit("la traza no exige lecturas de los ejecutables de test (sólo las de python)",
          '"traza": 200, "traza-tests": 30}', '"traza": 200}',
          ["test_la_traza_exige_lecturas_de_los_ejecutables_de_test"]),
    audit("cmake, ctest, bash, sh, git y python cuentan como ejecutables de test",
          "    return proceso in ejecutables or (len(proceso)", "    return proceso not in () or (len(proceso)",
          ["test_la_traza_exige_lecturas_de_los_ejecutables_de_test", "test_traza_tests_cuenta_solo_los_ejecutables_que_ctest_registra"]),
    audit("traza-tests es lista negra (todo proceso que no sea python, cmake, ctest, bash, sh ni git cuenta)",
          "    return proceso in ejecutables or (len(proceso)",
          '    return proceso.lower().rstrip("0123456789.") not in ("python", "cmake", "ctest", "bash", "sh", "git") or (len(proceso)',
          ["test_traza_tests_cuenta_solo_los_ejecutables_que_ctest_registra"]),
    audit("el nombre truncado a MAXCOMLEN por el kernel no cuenta",
          "or (len(proceso) >= MAXCOMLEN and any(e.startswith(proceso) for e in ejecutables))", "",
          ["test_traza_tests_cuenta_solo_los_ejecutables_que_ctest_registra"]),
    audit("cualquier prefijo cuenta, no sólo el de 16 caracteres",
          "len(proceso) >= MAXCOMLEN and", "True and",
          ["test_traza_tests_cuenta_solo_los_ejecutables_que_ctest_registra"]),
    audit("ctest que sale con rc != 0 se lee como lista vacía sin rojo",
          'if rc != 0:\n                raise ValueError("salió con', 'if False:\n                raise ValueError("salió con',
          ["test_sin_ejecutables_de_test_que_ctest_registre_es_rojo"]),
    audit("el ejecutable registrado como TEST_EXECUTABLE= (gtest_discover_tests PRE_TEST) no se lee",
          'if isinstance(a, str) and a.startswith("TEST_EXECUTABLE="):', 'if False:',
          ["test_ctest_con_gtest_discover_tests_pre_test_registra_los_ejecutables_en_test_executable"]),
    audit("ctest sin ningún ejecutable de test no es rojo",
          "        if not propios:\n", "        if False:\n",
          ["test_sin_ejecutables_de_test_que_ctest_registre_es_rojo"]),
    audit("cuenta el comando de un test que no es un ejecutable del build dir (cmake -P, un compilador)",
          "if isinstance(c, str) and os.path.realpath(c).startswith(base)}", "if isinstance(c, str)}",
          ["test_sin_ejecutables_de_test_que_ctest_registre_es_rojo"]),
    audit("la traza acepta argumentos de filtro en el comando",
          '    return tuple(t[:n]) == ENTRADA_DE_LA_SUITE and (\n        len(t) == n or (len(t) == n + 2 and t[n] == "--timeout" and t[n + 1].isdigit()))',
          "    return tuple(t[:n]) == ENTRADA_DE_LA_SUITE",
          ["test_la_traza_prueba_que_ctest_corrio_la_suite"]),
    audit("una traza de ctest suelto se acepta (no es el punto de entrada real)",
          'if not _comando_de_la_suite(cab.get("comando", "")):', "if False:",
          ["test_la_traza_tiene_que_ser_valida"]),
    stream("la suite arranca sin la centinela de apertura",
           'centinelas = _esperar_centinela(raiz, ruta_perfil, ruta_log, stream, "apertura")', "centinelas = set()",
           ["test_sin_centinela_de_apertura_no_hay_traza"]),
    stream("la centinela se da por vista sin mirar el stream",
           "if any(_es_centinela(l, pids, raiz) for l in _lecturas_del_stream(archivo)[0]):", "if True:",
           ["test_sin_centinela_de_apertura_no_hay_traza"]),
    stream("el stream se cierra sin la centinela de cierre",
           'centinelas |= _esperar_centinela(raiz, ruta_perfil, ruta_log, stream, "cierre")', "centinelas |= set()",
           ["test_sin_centinela_de_cierre_no_hay_traza"]),
    stream("un stream muerto antes que el comando da traza",
           'if stream.poll() is not None:\n            raise Indeterminado("`log stream` terminó con %d antes que el comando',
           'if False:\n            raise Indeterminado("`log stream` terminó con %d antes que el comando',
           ["test_un_stream_muerto_a_mitad_de_la_corrida_no_da_traza"]),
    stream("el aviso de mensajes perdidos se ignora",
           "perdidas = AVISO_DE_PERDIDAS in texto", "perdidas = False",
           ["test_un_aviso_de_mensajes_perdidos_no_da_traza_y_tiene_su_propio_rc"]),
    stream("la traza perdida se escribe igual",
           "        return _rc_del_comando(rc) if rc != 0 else RC_TRAZA_PERDIDA\n", "        pass\n",
           ["test_un_aviso_de_mensajes_perdidos_no_da_traza_y_tiene_su_propio_rc"]),
    stream("la traza perdida sale con el rojo de siempre (rc 1)",
           "return _rc_del_comando(rc) if rc != 0 else RC_TRAZA_PERDIDA", "return RC_ROJO",
           ["test_un_aviso_de_mensajes_perdidos_no_da_traza_y_tiene_su_propio_rc", "test_el_cli_devuelve_el_rc_de_la_traza_perdida"]),
    stream("la traza perdida tapa el rc de un comando que falló",
           "return _rc_del_comando(rc) if rc != 0 else RC_TRAZA_PERDIDA", "return RC_TRAZA_PERDIDA",
           ["test_con_perdidas_manda_el_rc_del_comando_si_fallo"]),
    stream("un comando que sale con el rc de la traza perdida se confunde con ella",
           "return RC_ROJO if rc == RC_TRAZA_PERDIDA else rc", "return rc",
           ["test_un_comando_que_sale_con_el_rc_de_la_traza_perdida_sin_perdidas_sale_1",
            "test_con_perdidas_manda_el_rc_del_comando_si_fallo"]),
    stream("el rc de la traza perdida es uno que ya significa otra cosa",
           "RC_TRAZA_PERDIDA = 4", "RC_TRAZA_PERDIDA = 3",
           ["test_el_rc_de_la_traza_perdida_no_es_ninguno_de_los_otros"]),
    stream("la pérdida se mira antes que un árbol cambiado (la otra falla deja de ser rojo)",
           "    despues = huella_arbol(raiz)\n    if despues != antes:",
           "    despues = huella_arbol(raiz)\n    if perdidas:\n        return RC_TRAZA_PERDIDA\n    if despues != antes:",
           ["test_el_arbol_cambiado_con_mensajes_perdidos_sigue_siendo_una_falla_de_la_traza"]),
    stream("el perfil se angosta a file-read-data (el stream pierde lecturas de los tests)",
           '(allow file-read* (with report)', '(allow file-read-data (with report)',
           ["test_el_perfil_excluye_lo_que_no_puede_ser_trackeado_y_sigue_en_file_read_estrella"]),
    stream("el perfil reporta el build dir",
           '(require-not (regex #"^%s/(.*/)?(%s)/")) ', '',
           ["test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado", PERFIL_REGEX]),
    stream("el perfil reporta los objetos de .git",
           ' (require-not (regex #"^%s/\\\\.git/"))', '',
           ["test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado", PERFIL_REGEX]),
    stream("el perfil excluye también lo que EMPIEZA como una carpeta ignorada (build-logic)",
           '(.*/)?(%s)/"))', '(.*/)?(%s)"))',
           ["test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado", PERFIL_REGEX]),
    stream("el perfil excluye también un archivo que se llama como una carpeta ignorada",
           '(require-not (regex #"^%s/(.*/)?(%s)/"))', '(require-not (regex #"^%s/(.*/)?(%s)(/|$)"))',
           ["test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado", PERFIL_REGEX]),
    ("--trazar ve las lecturas con `log stream` (D49)", "el perfil excluye una carpeta trackeada (scripts)", FILTRO,
     [('CARPETAS_IGNORADAS = ("build", ', 'CARPETAS_IGNORADAS = ("build", "scripts", ')], [PERFIL]),
    ("--trazar ve las lecturas con `log stream` (D49)", "el perfil excluye `.git` sin la barra (se lleva .github/)", FILTRO,
     [('(require-not (regex #"^%s/\\\\.git/"))))', '(require-not (regex #"^%s/\\\\.git"))))')], [PERFIL]),
    stream("la carpeta build ya no es ignorada",
           'CARPETAS_IGNORADAS = ("build", ', 'CARPETAS_IGNORADAS = (',
           ["test_el_perfil_excluye_lo_que_no_puede_ser_trackeado_y_sigue_en_file_read_estrella",
            "test_la_traza_no_trae_el_build_dir_ni_git_y_conserva_lo_trackeado", PERFIL_REGEX]),
    stream("la raíz va tal cual a la regex del perfil",
           "    r = _regex_sbpl(raiz)\n", "    r = raiz\n",
           ["test_una_raiz_con_metacaracteres_de_regex_sigue_angostando", PERFIL_REGEX]),
    stream("el `log stream` sobrevive a un TERM (el finally no lo mata)",
           "        _matar(proc)\n        _matar(stream)\n        if proc is not None", "        _matar(proc)\n        if proc is not None",
           ["test_ningun_log_stream_queda_vivo_despues_de_un_term"]),
    stream("el TERM no pasa por el finally (sin handler)",
           "            signal.signal(s, _terminar)", "            pass",
           ["test_ningun_log_stream_queda_vivo_despues_de_un_term"]),
    stream("las centinelas cuentan como lecturas de la celda",
           "if not _es_centinela((nombre, pid, ruta), centinelas, raiz):", "if True:",
           ["test_las_centinelas_no_cuentan_como_lectura_de_la_celda"]),
    stream("la centinela se reconoce por el pid solo",
           'return pid in pids and nombre == "head" and ruta in', "return pid in pids or nombre == \"head\" and ruta in",
           ["test_una_centinela_se_descarta_solo_si_coinciden_pid_proceso_y_ruta"]),
    stream("la centinela se reconoce sin mirar el proceso",
           'return pid in pids and nombre == "head" and ruta in', "return pid in pids and ruta in",
           ["test_una_centinela_se_descarta_solo_si_coinciden_pid_proceso_y_ruta"]),
    stream("la centinela se reconoce sin mirar la ruta",
           ' and ruta in (punto_git, os.path.realpath(punto_git))', "",
           ["test_una_centinela_se_descarta_solo_si_coinciden_pid_proceso_y_ruta"]),
    stream("la centinela se reconoce sin mirar el pid",
           'return pid in pids and nombre == "head"', 'return nombre == "head"',
           ["test_una_centinela_se_descarta_solo_si_coinciden_pid_proceso_y_ruta"]),
    stream("el resumen calla que `log stream` puede perder lecturas",
           '                        "lecturas que `log stream` puede perder sin avisar (medido: 392 a 400 de 400 en procesos cortos)",\n', "",
           ["test_el_resumen_dice_que_log_stream_puede_perder_lecturas_sin_avisar"]),
    stream("`log show` en vez de `log stream`",
           '[LOG_BIN, "stream",', '[LOG_BIN, "show",',
           ["test_muchos_procesos_cortos_con_una_lectura_cada_uno_se_ven_casi_todos"]),
]


class ErrorDelCorredor(Exception):
    pass

KTS = "build-logic/convention/src/main/kotlin/KmpNativeConventionPlugin.kt"
D19 = ('exclude("**/*.md", "**/tests/**")', 'exclude("**/tests/**")')
GUARDA_D19 = "inputs declarados = inputs reales (D19)"
NOMBRE_D19 = "`**/*.md` de vuelta como input de buildIosNativeLib"


def _auditar_ios(repo):
    p = subprocess.run([sys.executable, os.path.join(AQUI, FILTRO), "--formato", "json", "--auditar", "ios",
                        "--raiz", repo], cwd=repo, capture_output=True, text=True, timeout=1800)
    try:
        return p.returncode, json.loads(p.stdout), p.stdout + p.stderr
    except ValueError:
        raise ErrorDelCorredor("`--auditar ios` no dio un JSON (rc %d): %s" % (p.returncode, (p.stdout + p.stderr)[-800:]))


def mutante_d19():
    """Una fila (guarda, mutante, cae) sobre el repo REAL; el archivo vuelve a su lugar pase lo que pase."""
    repo = os.path.dirname(AQUI)
    ruta = os.path.join(repo, KTS)
    rc, _, salida = _auditar_ios(repo)
    if rc != 0:
        raise ErrorDelCorredor("`--auditar ios` tiene que dar verde sin mutar (rc %d):\n%s" % (rc, salida[-1500:]))
    with open(ruta, "rb") as f:
        original = f.read()
    texto = original.decode("utf-8")
    if D19[0] not in texto:
        raise ErrorDelCorredor("mutante D19: el ancla %r no está en %s" % (D19[0], KTS))
    try:
        with open(ruta, "wb") as f:
            f.write(texto.replace(*D19).encode("utf-8"))
        rc, d, salida = _auditar_ios(repo)
    finally:
        with open(ruta, "wb") as f:
            f.write(original)
    if subprocess.run(["git", "diff", "--quiet", "--", KTS], cwd=repo).returncode != 0:
        raise ErrorDelCorredor("%s quedó distinto después del mutante D19: restauralo a mano" % KTS)
    mds = sorted(x["ruta"] for x in d["rojos"] if x.get("ruta", "").endswith(".md")
                 and x["ruta"].startswith("audio/src/main/cpp/") and x.get("fuente") == "gradle")
    print("mutante D19: rc %d, %d rutas .md nombradas, p. ej. %s" % (rc, len(mds), mds[:2]))
    return rc == 1 and bool(mds)



def preparar(destino):
    os.makedirs(destino)
    for f in ARCHIVOS:
        shutil.copy2(os.path.join(AQUI, f), os.path.join(destino, f))


def correr(destino, test):
    """rc, salida de un test dentro de `destino` (una copia de scripts/)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(AFFECTED_GATES=os.path.join(destino, FILTRO), AFFECTED_GATES_REPO=os.path.dirname(AQUI),
               PYTHONDONTWRITEBYTECODE="1")
    cmd = ["bash", SH] if test == SH else [sys.executable, "test-affected-gates.py"] + ([test] if test else [])
    try:
        p = subprocess.run(cmd, cwd=destino, env=env, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ErrorDelCorredor("`%s` tardó más de %d s en %s" % (" ".join(cmd), TIMEOUT, destino))
    return p.returncode, p.stdout + p.stderr


def anclas_rotas():
    """Los mutantes cuya ancla no aparece exactamente una vez (se mira antes de correr nada)."""
    rotas = []
    for _guarda, nombre, archivo, cambios, _tests in MUTANTES:
        with open(os.path.join(AQUI, archivo), encoding="utf-8") as f:
            texto = f.read()
        for ancla, reemplazo in cambios:
            if texto.count(ancla) != 1:
                rotas.append("%s: el ancla %r aparece %d veces en %s" % (nombre, ancla[:70], texto.count(ancla), archivo))
                break
            texto = texto.replace(ancla, reemplazo)
    return rotas


def salteado(rc, salida):
    """True si unittest reportó que el único test de la corrida se saltó (fail-closed: cualquier otra cosa es no)."""
    return (rc == 0 and re.search(r"^Ran 1 test in ", salida, re.M) is not None
            and re.search(r"^OK \(skipped=1\)\s*$", salida, re.M) is not None)


def motivo_del_skip(salida):
    m = re.search(r"skipped '([^']*)'", salida)
    return m.group(1) if m else "sin motivo"


def tests_solo_macos(archivo):
    """Los `Clase.test` de `archivo` cuyo decorador condiciona a `sys.platform == "darwin"`."""
    with open(archivo, encoding="utf-8") as f:
        arbol = ast.parse(f.read())
    marcados = set()
    for c in arbol.body:
        if not isinstance(c, ast.ClassDef):
            continue
        for f in c.body:
            if isinstance(f, ast.FunctionDef) and any(
                    "skip" in ast.unparse(d) and "darwin" in ast.unparse(d) for d in f.decorator_list):
                marcados.add("%s.%s" % (c.name, f.name))
    return marcados


def no_evaluables(mutantes, previos, plataforma):
    """{nombre: motivo} de los mutantes que esta plataforma no puede evaluar: fuera de macOS y con TODOS sus tests
    nombrados saltados en la corrida sin mutar. `previos`: {test: (rc, salida)}."""
    if plataforma == "darwin":
        return {}
    res = {}
    for _g, nombre, _a, _c, tests in mutantes:
        runs = [previos.get(t) for t in tests]
        if tests and all(r is not None and salteado(*r) for r in runs):
            res[nombre] = ", ".join(sorted({motivo_del_skip(r[1]) for r in runs}))
    return res


def tope(mutantes, no_eval, marcados):
    """Mensaje de error si lo no evaluable no es exactamente lo marcado como sólo-macOS; None si coincide."""
    esperados = {n for _g, n, _a, _c, tests in mutantes if tests and all(t in marcados for t in tests)}
    if set(no_eval) == esperados:
        return None
    return "no evaluables %d != %d mutantes marcados sólo-macOS; de más: %s; de menos: %s" % (
        len(no_eval), len(esperados), sorted(set(no_eval) - esperados), sorted(esperados - set(no_eval)))


def mutar(tmp, i, mutante):
    guarda, nombre, archivo, sustituciones, tests = mutante
    destino = os.path.join(tmp, "m%02d" % i, "scripts")
    preparar(destino)
    ruta = os.path.join(destino, archivo)
    with open(ruta, encoding="utf-8") as f:
        texto = f.read()
    for ancla, reemplazo in sustituciones:
        if texto.count(ancla) != 1:
            raise ErrorDelCorredor("mutante «%s»: el ancla %r aparece %d veces en %s" % (nombre, ancla, texto.count(ancla), archivo))
        texto = texto.replace(ancla, reemplazo)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(texto)
    caen = []
    for t in tests:
        rc, _ = correr(destino, t)
        if rc != 0:
            caen.append(t)
    return caen


def main(argv):
    solo = []
    while argv[:1] == ["--solo"] and len(argv) >= 2:
        solo.append(argv[1])
        argv = argv[2:]
    if argv not in ([], ["--con-gradle"]):
        print("uso: mutate-affected-gates.py [--solo TEXTO]... [--con-gradle]", file=sys.stderr)
        return 2
    rotas = anclas_rotas()
    if rotas:
        print("ERROR del corredor: anclas rotas:\n  %s" % "\n  ".join(rotas), file=sys.stderr)
        return 2
    mutantes = [m for m in MUTANTES if not solo or any(t in m[0] or t in m[1] for t in solo)]
    if not mutantes:
        print("ningún mutante coincide con --solo", file=sys.stderr)
        return 2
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

        no_eval = no_evaluables(mutantes, {t: r for t, r in previos if t}, sys.platform)
        if sys.platform != "darwin":
            error = tope(mutantes, no_eval, tests_solo_macos(os.path.join(AQUI, "test-affected-gates.py")))
            if error:
                print("ERROR del corredor: %s" % error, file=sys.stderr)
                return 2
        mutantes = [m for m in mutantes if m[1] not in no_eval]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futuros = [ex.submit(mutar, tmp, i, m) for i, m in enumerate(mutantes)]
            resultados = []
            for m, fut in zip(mutantes, futuros):
                try:
                    resultados.append(fut.result())
                except ErrorDelCorredor as e:
                    print("ERROR del corredor: %s" % e, file=sys.stderr)
                    return 2

        print("\n| guarda | mutante | test que cae |\n|---|---|---|")
        sobrevivientes = []
        for (guarda, nombre, _, _, _), caen in zip(mutantes, resultados):
            print("| %s | %s | %s |" % (guarda, nombre, ", ".join(caen) if caen else "NINGUNO (sobrevivió)"))
            if not caen:
                sobrevivientes.append(nombre)
        total = len(mutantes)
        if argv:
            try:
                cae = mutante_d19()
            except ErrorDelCorredor as e:
                print("ERROR del corredor: %s" % e, file=sys.stderr)
                return 2
            total += 1
            print("| %s | %s | --auditar ios (rojo nombrando el .md) |" % (GUARDA_D19, NOMBRE_D19) if cae else
                  "| %s | %s | NINGUNO (sobrevivió) |" % (GUARDA_D19, NOMBRE_D19))
            if not cae:
                sobrevivientes.append(NOMBRE_D19)
        if no_eval:
            print("\nno evaluables acá (%s): %d, sus tests se saltearon todos" % (sys.platform, len(no_eval)))
            for nombre, motivo in sorted(no_eval.items()):
                print("  - %s [%s]" % (nombre, motivo))
        print("\n%d mutantes, %d rojos, %d no evaluables acá, %d sobrevivieron" % (
            total, total - len(sobrevivientes), len(no_eval), len(sobrevivientes)))
        for nombre in sobrevivientes:
            print("SOBREVIVIÓ: %s" % nombre, file=sys.stderr)
        return 1 if sobrevivientes else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
