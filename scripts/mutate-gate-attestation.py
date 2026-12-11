#!/usr/bin/env python3
# ============================================================================
# Los mutantes de gate-attestation.py (REQ-074 S2: AC-074.3, .4, .5 y .8).
#
#   python3 scripts/mutate-gate-attestation.py [--trabajos N]
#
# Copia el script a un tmpdir por mutante, aplica UNA sustitución textual (varias anclas si el
# mutante las necesita) y corre sólo los tests que deben cazarla con GATE_ATTESTATION apuntando
# a la copia: tienen que dar rojo. No toca el árbol. Antes de mutar corre test-gate-attestation.py
# sin mutar y exige verde, y que cada test nombrado exista (un nombre mal escrito no cuenta como «cae»).
#   - si un ancla no está exactamente una vez: ERROR del corredor (rc 2), no «sobrevivió»
#   - si un mutante sobrevive: lo nombra y sale rc 1
# Sólo stdlib.
# ============================================================================
import argparse
import concurrent.futures
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(AQUI, "gate-attestation.py")
ESPERA = os.path.join(AQUI, "wait-for-ci.sh")
ARCHIVOS = {"script": SCRIPT, "espera": ESPERA}
TESTS = os.path.join(AQUI, "test-gate-attestation.py")
TIMEOUT = 1500

V = "TestVerificar."
D = "TestDigestPorCelda."
P = "TestPlan."
G = "TestRegistrar."
E = "TestEstado."
R = "TestResolver."
S = "TestSalteados."
F = "TestSf3."
C = "TestCli."
PF = "TestProbadaFuncion."
PS = "TestProbadaSubcomando."
NG = "TestNegativas."
EN = "TestEnsayoDeRelease."
PP = "TestSalidaDePuntaAPunta."
PPR = "TestProbadaPr."
JR = "TestJobsDelRun."
PR = "TestPrDeRelease."
TA = "TestTagApunta."
EC = "TestEsperaCi."

SIN_FILTRO = "TestDigestPorCelda.test_un_filtro_que_no_clasifica_manda_la_ruta_a_todas_las_celdas"


class ErrorDelCorredor(Exception):
    pass


# (guarda, mutante, [(ancla, reemplazo)], [tests que lo cazan][, archivo]); cada ancla aparece una sola vez.
# El archivo es `script` (gate-attestation.py, por default) o `espera` (wait-for-ci.sh: los tests lo leen de WAIT_FOR_CI).
MUTANTES = [
    # --- digest por celda (AC-074.3)
    ("digest por celda", "un digest global: toda ruta va a todas las celdas",
     [("pertenece = set(CELDAS_LOCALES) if ruta in SIEMPRE else celdas_de(filtro, ruta)",
       "pertenece = set(CELDAS_LOCALES)")],
     [D + "test_un_archivo_mueve_solo_los_digests_de_sus_celdas"]),
    ("digest por celda", "el nombre de la celda no entra al digest",
     [('hashlib.sha256(("%s\\ncelda %s\\n" % (CABECERA, c)).encode())', 'hashlib.sha256(("%s\\n" % CABECERA).encode())')],
     [D + "test_cada_celda_lleva_su_nombre"]),
    ("digest por celda", "el modo del archivo no entra al digest",
     [('linea = ("%s %s %s\\0" % (modo, blob, ruta))', 'linea = ("%s %s\\0" % (blob, ruta))')],
     [D + "test_el_modo_del_archivo_entra_al_digest"]),
    ("digest por celda", "la atestación se cubre a sí misma",
     [("        if ruta == ATESTACION:\n            continue\n        linea =", "        linea =")],
     [D + "test_la_atestacion_no_entra_ni_cuando_el_filtro_manda_todo_a_todas"]),
    ("digest por celda", "el filtro no entra siempre al digest",
     [("SIEMPRE = (FILTRO, ESTE)", "SIEMPRE = ()")],
     [D + "test_cambiar_el_filtro_mueve_las_cuatro_celdas",
      D + "test_el_filtro_entra_aunque_ninguna_regla_lo_incluya"]),
    ("filtro que no clasifica", "una excepción del filtro manda la ruta a ninguna celda",
     [("    except Exception:\n        return set(CELDAS_LOCALES)\n    return celdas &", "    except Exception:\n        return set()\n    return celdas &")],
     [SIN_FILTRO]),
    ("filtro que no clasifica", "sin filtro importable la ruta no va a ninguna celda",
     [("    if filtro is None:\n        return set(CELDAS_LOCALES)\n    try:", "    if filtro is None:\n        return set()\n    try:")],
     [D + "test_un_filtro_que_no_se_puede_importar_manda_todo_a_todas"]),
    ("código digerido", "el filtro del árbol puede diferir del índice",
     [("    if h != blobs[ruta]:", "    if False:")],
     [D + "test_el_filtro_o_el_script_que_difieren_del_indice_son_error"]),
    ("código digerido", "este script del árbol puede diferir del índice",
     [("    verificar_codigo(top, entradas, (ESTE,))", "    pass")],
     [D + "test_el_filtro_o_el_script_que_difieren_del_indice_son_error"]),
    ("digest por celda (D55)", "cada línea del digest termina en salto de línea",
     [('linea = ("%s %s %s\\0" % (modo, blob, ruta))', 'linea = ("%s %s %s\\n" % (modo, blob, ruta))')],
     [D + "test_un_nombre_con_salto_de_linea_no_imita_dos_entradas_AC_074_3",
      D + "test_el_formato_del_digest_es_el_documentado_AC_074_3"]),
    ("digest por celda (D55)", "la cabecera del digest no sube de versión",
     [('CABECERA = "wma-gate-digest 2"', 'CABECERA = "wma-gate-digest 1"')],
     [D + "test_el_formato_del_digest_es_el_documentado_AC_074_3"]),
    ("código digerido (D55)", "el módulo se ejecuta con el cargador de archivos (reusa un .pyc y lo escribe)",
     [('exec(compile(datos, disco, "exec", dont_inherit=True), m.__dict__)', "spec.loader.exec_module(m)")],
     [D + "test_el_filtro_corre_desde_los_bytes_verificados_y_no_desde_un_pyc_AC_074_3",
      D + "test_cargar_el_filtro_no_escribe_pyc_AC_074_3",
      D + "test_cargar_un_modulo_ejecuta_lo_que_se_verifico_aunque_el_archivo_cambie_despues_AC_074_3"]),
    ("código digerido (D55)", "el módulo se compila de una segunda lectura del archivo",
     [('exec(compile(datos, disco, "exec", dont_inherit=True), m.__dict__)', 'exec(compile(open(disco, "rb").read(), disco, "exec", dont_inherit=True), m.__dict__)')],
     [D + "test_cargar_un_modulo_ejecuta_lo_que_se_verifico_aunque_el_archivo_cambie_despues_AC_074_3"]),
    # --- vigencia y sello (AC-074.5)
    ("vigencia de la entrada", "una entrada con una celda de otro digest aceptada",
     [('    if e.get("digest") != digest:', "    if False:")],
     [V + "test_digest_de_otro_arbol", R + "test_un_pass_copiado_de_otra_rama_se_descarta"]),
    ("vigencia de la entrada", "estado distinto de pass aceptado",
     [('    if e.get("estado") != "pass":', "    if False:")],
     [V + "test_estado_distinto_de_pass"]),
    ("vigencia de la entrada (D55)", "una fecha creada_utc con cualquier formato es vigente",
     [('    if not utc_valida(e.get("creada_utc")):', "    if False:")],
     [V + "test_creada_utc_y_head_con_otro_formato_no_son_vigentes_AC_074_5",
      R + "test_una_entrada_con_creada_utc_o_head_mal_formados_se_descarta_AC_074_5"]),
    ("vigencia de la entrada (D55)", "un head con cualquier formato es vigente",
     [('    if not isinstance(e.get("head"), str) or not RX_HEAD.fullmatch(e["head"]):', "    if False:")],
     [V + "test_creada_utc_y_head_con_otro_formato_no_son_vigentes_AC_074_5",
      R + "test_una_entrada_con_creada_utc_o_head_mal_formados_se_descarta_AC_074_5"]),
    ("vigencia de la entrada (D55)", "la fecha no se valida como fecha (mes 13)",
     [('        time.strptime(valor, "%Y-%m-%dT%H:%M:%SZ")\n    except ValueError:', '        pass\n    except ValueError:')],
     [V + "test_creada_utc_y_head_con_otro_formato_no_son_vigentes_AC_074_5"]),
    ("vigencia de la entrada (D55)", "el head acepta un sha con basura al final",
     [('RX_HEAD.fullmatch(e["head"])', 'RX_HEAD.match(e["head"])')],
     [V + "test_creada_utc_y_head_con_otro_formato_no_son_vigentes_AC_074_5"]),
    ("vigencia de la entrada", "una entrada ausente no se detecta",
     [('    if not isinstance(e, dict):\n        return "sin entrada', '    if False:\n        return "sin entrada')],
     [V + "test_sin_entrada"]),
    ("sello", "campos mezclados por un auto-merge (sello no verificado)",
     [('    if not isinstance(e.get("sello"), str) or e["sello"] != sello(celda, e):', "    if False:")],
     [V + "test_sello_que_no_cierra", R + "test_auto_merge_que_mezcla_campos_no_se_acepta_y_el_resolutor_lo_arma_de_los_lados",
      R + "test_una_entrada_con_el_digest_del_arbol_pero_sin_sello_valido_se_descarta"]),
    ("sello", "el sello no lleva el nombre de la celda",
     [('{"celda": celda, "entrada": sin}', '{"celda": "", "entrada": sin}')],
     [V + "test_el_sello_lleva_el_nombre_de_su_celda", G + "test_verde_con_pins_al_dia_es_una_entrada_nueva_y_sellada"]),
    ("sello", "el sello no cubre el estado ni los pins (se excluyen del canónico)",
     [('sin = {k: v for k, v in entrada.items() if k != "sello"}', 'sin = {k: v for k, v in entrada.items() if k not in ("sello", "estado", "versiones")}')],
     [G + "test_verde_con_pins_al_dia_es_una_entrada_nueva_y_sellada"]),
    # --- pins y mapa pin -> celda (AC-074.4)
    ("pins propios", "entrada con versiones de otra celda aceptada (se comparan las claves de la entrada)",
     [("    if not isinstance(v, dict) or set(v) != set(MAPA_PINS[celda]):", "    if not isinstance(v, dict):"),
      ("    for k in MAPA_PINS[celda]:\n        if v[k] != pins[k]:", "    for k in v:\n        if v[k] != pins[k]:")],
     [V + "test_una_entrada_con_las_versiones_de_otra_celda_se_rechaza",
      V + "test_versiones_con_una_clave_de_mas_o_de_menos_se_rechazan"]),
    ("pins propios", "un pin propio distinto aceptado",
     [("        if v[k] != pins[k]:", "        if False:")],
     [V + "test_pin_propio_distinto"]),
    ("pins propios", "claves ajenas toleradas en las versiones",
     [("    if not isinstance(v, dict) or set(v) != set(MAPA_PINS[celda]):", "    if not isinstance(v, dict) or not set(MAPA_PINS[celda]) <= set(v):")],
     [V + "test_versiones_con_una_clave_de_mas_o_de_menos_se_rechazan"]),
    ("mapa pin -> celda", "windows-cross sin la clave de MinGW",
     [('"windows-cross": ("xcode", "clang", "cmake", "ninja", "mingw_w64_gcc"),', '"windows-cross": ("xcode", "clang", "cmake", "ninja"),')],
     [V + "test_una_entrada_vigente_se_acepta_en_las_cuatro_celdas"]),
    ("mapa pin -> celda", "ios sin el runtime del simulador, con la validación del mapa apagada",
     [('"ios": ("xcode", "clang", "ios_sdk", "simulator_runtime", "cmake", "ninja", "launcher_jvm"),', '"ios": ("xcode", "clang", "ios_sdk", "cmake", "ninja", "launcher_jvm"),'),
      ("    for k in sorted(claves - usadas):", "    for k in []:")],
     [V + "test_una_entrada_vigente_se_acepta_en_las_cuatro_celdas"]),
    ("mapa pin -> celda", "una clave de los pins sin celda no es error",
     [("    for k in sorted(claves - usadas):", "    for k in []:")],
     [V + "test_una_clave_de_los_pins_sin_celda_es_error_con_su_nombre"]),
    ("mapa pin -> celda", "una celda con una clave que no existe no es error",
     [("            if k not in claves:", "            if False:")],
     [V + "test_una_celda_con_una_clave_que_no_existe_es_error_con_su_nombre"]),
    # --- plan (AC-074.4)
    ("plan", "el pin de otra celda influye (se comparan todas las claves observadas)",
     [("for k in MAPA_PINS[celda] if observadas.get(k) and observadas[k] != pins[k]]",
       "for k in observadas if k in pins and observadas[k] != pins[k]]")],
     [P + "test_pin_propio_distinto_corre_sin_atestar_y_el_ajeno_no_influye"]),
    ("plan", "una herramienta ausente del JSON no cuenta como faltante",
     [("for k in MAPA_PINS[celda] if not observadas.get(k)]", "for k in MAPA_PINS[celda] if k in observadas and not observadas.get(k)]")],
     [P + "test_una_herramienta_ausente_del_json_cuenta_como_vacia"]),
    ("plan", "la herramienta faltante no impide correr",
     [("        if faltan:\n            filas.append", "        if False:\n            filas.append")],
     [P + "test_sin_herramienta_no_corre_y_dice_cual_falta"]),
    ("plan", "--todas respeta el filtro y las vigentes",
     [('        if a.todas:\n            por_que = "corrida completa (--todas)"\n        elif c not in afectadas:',
       '        if False:\n            por_que = "corrida completa (--todas)"\n        elif c not in afectadas:'),
      ("vigente = None if a.todas else motivo_no_vigente", "vigente = motivo_no_vigente")],
     [P + "test_todas_ignora_el_filtro_y_las_vigentes"]),
    ("plan", "una base inexistente o un filtro con excepción dan ninguna celda afectada",
     [("        except Exception as e:\n            return todas, False,", "        except Exception as e:\n            return set(), False,")],
     [P + "test_base_inexistente_es_todas", P + "test_filtro_con_excepcion_es_todas",
      E + "test_base_inexistente_cuenta_todas_y_avisa"]),
    ("plan", "una entrada vigente se vuelve a correr",
     [("        elif vigente is None:\n            filas.append", "        elif False:\n            filas.append")],
     [P + "test_todo_el_plan_de_una_rama_que_toca_harness"]),
    ("plan", "una entrada de otro digest se da por vigente",
     [("        vigente = None if a.todas else motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)",
       "        vigente = None")],
     [P + "test_una_entrada_que_no_es_vigente_se_corre_y_dice_por_que"]),
    # --- registrar (AC-074.4)
    ("registrar", "campos viejos escritos en una corrida parcial",
     [("len(verdes_al_dia) == len(CELDAS_LOCALES))", "len(verdes_al_dia) >= 0)"),
      ('{n: {"status": "pass", "seconds": res[n]["segundos"]} for n in GATES_VIEJOS}',
       '{n: {"status": "pass", "seconds": res.get(n, {}).get("segundos", 0)} for n in GATES_VIEJOS}')],
     [G + "test_una_corrida_parcial_no_mueve_los_campos_viejos",
      G + "test_los_campos_viejos_se_verifican_adentro_y_no_por_un_flag"]),
    ("registrar", "los campos viejos se escriben con los guardrails en rojo",
     [('corrida.get("guardrails") == "verde" and len(verdes_al_dia)', "len(verdes_al_dia)")],
     [G + "test_guardrails_en_rojo_atestan_las_celdas_pero_no_los_campos_viejos"]),
    ("registrar", "la corrida completa se decide con los verdes sin mirar los pins",
     [("len(verdes_al_dia) == len(CELDAS_LOCALES))", 'sum(1 for r in res.values() if r["resultado"] == "verde") == len(CELDAS_LOCALES))')],
     [G + "test_un_pin_al_dia_de_menos_impide_los_campos_viejos"]),
    ("registrar", "los campos viejos no se escriben en la corrida completa",
     [("        doc.update(viejos)\n", "")],
     [G + "test_la_corrida_completa_con_guardrails_escribe_los_campos_viejos",
      G + "test_el_verificador_viejo_acepta_la_corrida_completa"]),
    ("registrar", "una celda roja conserva su entrada",
     [("            if entradas.pop(c, None) is not None:", "            if c in entradas:")],
     [G + "test_roja_borra_su_entrada_y_no_toca_las_otras"]),
    ("registrar", "el digest de arranque distinto no se detecta",
     [('        if r["resultado"] in ("verde", "rojo") and (arranque.get("digests") or {}).get(c) != ctx.digests[c]:',
       "        if False:")],
     [G + "test_digest_de_arranque_distinto_es_error_y_no_escribe", G + "test_con_deriva_tampoco_se_borra_una_roja"]),
    ("registrar", "el digest viejo de arranque distinto no se detecta",
     [('    if arranque.get("legado") != actual:', "    if False:")],
     [G + "test_deriva_del_digest_viejo_en_una_corrida_completa"]),
    ("registrar", "la entrada lleva todas las versiones observadas",
     [('"versiones": {k: r["versiones"][k] for k in MAPA_PINS[c]},', '"versiones": dict(r["versiones"]),')],
     [G + "test_la_entrada_lleva_solo_los_pins_de_su_celda"]),
    ("registrar", "se atesta con un pin propio distinto",
     [('            if faltan_herramientas(c, r["versiones"]) or distintos:', "            if False:")],
     [G + "test_un_pin_propio_distinto_no_atesta_y_conserva_la_entrada_vigente"]),
    ("registrar", "una entrada vencida se conserva",
     [('            if m is None:\n                entradas[c] = previas[c]\n            else:\n                notas.append("descartada: %s (%s)" % (c, m))',
       "            entradas[c] = previas[c]")],
     [G + "test_no_corrida_no_se_toca_y_lo_vencido_se_descarta"]),
    ("registrar", "las entradas ajenas vigentes se pierden",
     [('previas = doc.get("celdas") if isinstance(doc.get("celdas"), dict) else {}', "previas = {}")],
     [G + "test_una_celda_ajena_vigente_se_conserva", G + "test_no_corrida_no_se_toca_y_lo_vencido_se_descarta"]),
    ("registrar (D53)", "una roja deja su gates[celda] en pass",
     [("            if _quitar_gate_viejo(ctx, doc, c):", "            if False:")],
     [G + "test_una_roja_sobre_el_contenido_del_digest_viejo_quita_su_gate_AC_074_4"]),
    ("registrar (D53)", "se quita gates[celda] aunque el digest viejo sea de otro contenido",
     [('    if doc["digest"] != ctx.legado():\n        return False', "    if False:\n        return False")],
     [G + "test_una_roja_con_el_digest_viejo_de_otro_contenido_no_toca_los_campos_viejos_AC_074_4"]),
    ("registrar (D53)", "una roja quita todos los gates viejos",
     [("    del gates[celda]\n", "    gates.clear()\n")],
     [G + "test_una_roja_sobre_el_contenido_del_digest_viejo_quita_su_gate_AC_074_4"]),
    ("registrar (D53)", "se escribe gates[celda] como quitado sin quitarlo",
     [("    del gates[celda]\n", "    pass\n")],
     [G + "test_una_roja_sobre_el_contenido_del_digest_viejo_quita_su_gate_AC_074_4"]),
    ("registrar (D53)", "una roja sin gates[celda] reescribe el documento",
     [("or not isinstance(gates, dict) or celda not in gates:", "or not isinstance(gates, dict):")],
     [G + "test_una_roja_sin_gate_viejo_que_quitar_deja_el_documento_como_estaba_AC_074_4"]),
    ("registrar (D53)", "el aviso de lo quitado no se dice",
     [('                notas.append("campos viejos: gates[%s] quitado (dio rojo sobre el contenido que su digest prueba)" % c)',
       "                pass")],
     [G + "test_una_roja_sobre_el_contenido_del_digest_viejo_quita_su_gate_AC_074_4"]),
    ("registrar", "el origen del sf3 puede ser una ruta",
     [("                            or sf3[\"origen\"] not in ORIGENES_SF3\n", "")],
     [G + "test_el_extra_de_cpp_tests_macos_y_el_sf3_nunca_es_una_ruta"]),
    ("registrar", "el extra de otra celda se acepta",
     [("        if extra:\n            raise EntradaInvalida", "        if False:\n            raise EntradaInvalida")],
     [G + "test_las_otras_celdas_no_llevan_extra"]),
    ("registrar", "una atestación ilegible se pisa en silencio",
     [("    if doc is None and os.path.exists(ruta):", "    if False:")],
     [G + "test_una_atestacion_ilegible_no_se_pisa_en_silencio"]),
    ("registrar (D55)", "un `ahora` con cualquier formato se atesta",
     [('    if not utc_valida(ahora):\n        raise EntradaInvalida', '    if False:\n        raise EntradaInvalida')],
     [G + "test_un_ahora_mal_formado_es_entrada_invalida_AC_074_4"]),
    ("lo ajeno que se imprime (D55)", "los avisos no pasan por _una_linea",
     [('    print(_una_linea(texto), file=sys.stderr)', '    print(texto, file=sys.stderr)')],
     [G + "test_una_clave_ajena_hostil_se_avisa_en_una_linea_y_sin_escapes_AC_074_4",
      R + "test_lo_ajeno_que_se_imprime_va_en_una_linea_y_sin_escapes_AC_074_5"]),
    ("lo ajeno que se imprime (D55)", "_una_linea deja pasar los controles C1",
     [('r"[\\x00-\\x1f\\x7f-\\x9f]+"', 'r"[\\x00-\\x1f\\x7f]+"')],
     [G + "test_una_clave_ajena_hostil_se_avisa_en_una_linea_y_sin_escapes_AC_074_4"]),
    ("lo ajeno que se imprime (D55)", "el rechazo y los errores se imprimen sin sanear",
     [('        if sys.stderr is not None:\n            _aviso(texto)', '        if sys.stderr is not None:\n            print(texto, file=sys.stderr)')],
     [R + "test_lo_ajeno_que_se_imprime_va_en_una_linea_y_sin_escapes_AC_074_5"]),
    # --- estado (AC-074.8)
    ("estado", "atestada por la mera existencia de la entrada",
     [("            motivo = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)\n            if motivo is None:\n",
       "            motivo = None if isinstance(doc, dict) and c in (doc.get(\"celdas\") or {}) else motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)\n            if motivo is None:\n")],
     [E + "test_atestada_solo_con_una_entrada_vigente"]),
    ("estado", "build sin prueba figura como pendiente",
     [('estado = "falta" if c == "build" else "pendiente"', 'estado = "pendiente"')],
     [E + "test_pendiente_y_falta_sin_prueba"]),
    ("estado", "un release sin prueba figura como pendiente",
     [('                lineas.append("%s: falta: %s" % (c, res[c]["motivo"]))', '                lineas.append("%s: pendiente: %s" % (c, res[c]["motivo"]))')],
     [E + "test_release_sin_prueba_es_falta_y_nunca_pendiente"]),
    ("estado", "una celda no afectada se evalúa como afectada",
     [("        if c not in afectadas:\n            lineas.append", "        if False:\n            lineas.append")],
     [E + "test_no_afectada", E + "test_una_linea_por_celda_en_el_orden_del_filtro"]),
    ("estado", "lo que corre el CI figura como atestado",
     [('"%s: corrida: no se sabe (la corre el CI)" % c', '"%s: atestada: la corre el CI" % c')],
     [E + "test_lo_que_el_ci_corre_no_se_sabe_nunca_se_da_por_probado"]),
    ("estado", "el árbol sucio no se avisa",
     [("    if sucio:\n        _aviso(", "    if False:\n        _aviso(")],
     [E + "test_arbol_sucio_lo_avisa"]),
    ("estado", "no se muestra el .sf3 ni lo salteado de cpp-tests-macos",
     [("    if celda == MACOS:\n        sf3 = e.get(\"sf3\")", "    if False:\n        sf3 = e.get(\"sf3\")")],
     [E + "test_cpp_tests_macos_atestada_muestra_lo_salteado_y_el_sf3"]),
    # --- resolver (AC-074.5)
    ("resolver", "un pass copiado de otra rama aceptado (se compara con el digest de la propia entrada)",
     [("            m = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)\n            if m is None:\n                candidatas",
       "            m = motivo_no_vigente(c, doc, ((doc.get(\"celdas\") or {}).get(c) or {}).get(\"digest\", \"\"), ctx.pins)\n            if m is None:\n                candidatas")],
     [R + "test_un_pass_copiado_de_otra_rama_se_descarta",
      R + "test_una_celda_que_prueba_un_lado_pero_no_el_arbol_resultante_se_descarta"]),
    ("resolver (D54)", "no avisa cuando la prueba sale del otro lado",
     [('            if isinstance(lados[0][1].get("celdas"), dict) and c not in lados[0][1]["celdas"]:', "            if False:")],
     [R + "test_si_head_trae_celdas_y_le_falta_una_que_prueba_el_otro_lado_lo_avisa_AC_074_5"]),
    ("resolver (D54)", "avisa aunque HEAD no traiga el bloque celdas",
     [('            if isinstance(lados[0][1].get("celdas"), dict) and c not in lados[0][1]["celdas"]:',
       '            if c not in (lados[0][1].get("celdas") or {}):')],
     [R + "test_si_head_no_trae_el_bloque_celdas_no_hay_aviso_AC_074_5"]),
    ("resolver (D54)", "la prueba del otro lado no se conserva si HEAD trae el bloque",
     [('            if m is None:\n                candidatas.append((nombre, doc["celdas"][c]))',
       '            if m is None and (nombre == "HEAD" or not isinstance(lados[0][1].get("celdas"), dict)):\n                candidatas.append((nombre, doc["celdas"][c]))')],
     [R + "test_si_head_trae_celdas_y_le_falta_una_que_prueba_el_otro_lado_lo_avisa_AC_074_5"]),
    ("resolver", "sin merge en curso resuelve igual",
     [("    if not merge_heads:", "    if False:")],
     [R + "test_sin_merge_en_curso_se_niega"]),
    ("resolver", "con otro conflicto pendiente resuelve igual",
     [("    if otros:", "    if False:")],
     [R + "test_otro_conflicto_pendiente_se_niega"]),
    ("resolver", "entre dos válidas no se mira el .sf3",
     [('k1, k2 = (bool(mejor[1].get("sf3")), mejor[1].get("creada_utc", "")), (bool(cand[1].get("sf3")), cand[1].get("creada_utc", ""))',
       'k1, k2 = (False, mejor[1].get("creada_utc", "")), (False, cand[1].get("creada_utc", ""))')],
     [R + "test_dos_validas_gana_la_que_tiene_el_sf3_y_despues_la_mas_nueva"]),
    ("resolver", "entre dos válidas no se mira cuál es la más nueva",
     [('k1, k2 = (bool(mejor[1].get("sf3")), mejor[1].get("creada_utc", "")), (bool(cand[1].get("sf3")), cand[1].get("creada_utc", ""))',
       'k1, k2 = (bool(mejor[1].get("sf3")), ""), (bool(cand[1].get("sf3")), "")')],
     [R + "test_dos_validas_gana_la_que_tiene_el_sf3_y_despues_la_mas_nueva"]),
    ("resolver", "los campos viejos son siempre los de HEAD",
     [('        if actual is not None and lado[1].get("digest") == actual:', "        if False:")],
     [R + "test_los_campos_viejos_viajan_juntos_del_lado_que_coincide_con_gate_digest"]),
    ("resolver", "los campos viejos se mezclan entre los lados",
     [('        if k in elegido[1]:\n            doc[k] = elegido[1][k]',
       '        for _n, _d in reversed(lados):\n            if k in _d:\n                doc[k] = _d[k]\n                break')],
     [R + "test_si_ningun_lado_coincide_los_campos_viejos_son_los_de_head"]),
    ("resolver", "un lado ilegible rompe el resolutor",
     [('            doc = {}\n        lados.append', '            raise ErrorInterno("lado ilegible")\n        lados.append')],
     [R + "test_un_lado_sin_el_archivo_cuenta_como_vacio_y_lo_dice"]),
    # --- salteados y sf3 (AC-074.4)
    ("salteados", "todo salteo cuenta como recurso ausente",
     [('sum(1 for m in mensajes if m.startswith("sin "))', "len(mensajes)")],
     [S + "test_cuenta_tests_y_separa_los_salteados_por_recurso_de_los_otros"]),
    ("salteados", "la regla de «sin » sólo alcanza al .sf3",
     [('sum(1 for m in mensajes if m.startswith("sin "))', 'sum(1 for m in mensajes if m.startswith("sin GeneralUser"))')],
     [S + "test_los_mensajes_por_recurso_ausente_de_los_tests_de_c_mas_dinamicos"]),
    ("salteados", "los (Skipped) de ctest no se cruzan",
     [("        if skipped != len(mensajes):", "        if False:")],
     [S + "test_la_suma_tiene_que_cerrar_con_los_skipped_de_ctest"]),
    ("salteados", "el total de ctest no se cruza",
     [("    if totales and int(totales[-1]) != tests:", "    if False:")],
     [S + "test_la_suma_tiene_que_cerrar_con_los_skipped_de_ctest"]),
    ("salteados", "un salteo se reconoce por la palabra y no por ctest",
     [("        if not any(RX_SALTEADO.match(l) for l in b):", '        if not any("Skipped" in l for l in b):')],
     [S + "test_una_salida_con_la_palabra_skipped_no_es_un_salteo"]),
    ("salteados", "un log sin tests es éxito",
     [("    if tests == 0:", "    if False:")],
     [S + "test_un_log_vacio_o_ajeno_es_error"]),
    ("sf3", "el hermano gana sobre la variable de entorno",
     [('    if "WMA_GENERALUSER_SF3" in os.environ:', '    if "WMA_GENERALUSER_SF3" in os.environ and not os.path.exists(os.path.join(top, "..", *SF3_HERMANO)):')],
     [F + "test_la_variable_de_entorno_gana_sobre_el_hermano"]),
    ("sf3", "una variable que apunta a la nada cae al hermano",
     [('    if "WMA_GENERALUSER_SF3" in os.environ:', '    if os.environ.get("WMA_GENERALUSER_SF3") and os.path.exists(os.environ["WMA_GENERALUSER_SF3"]):')],
     [F + "test_una_variable_que_apunta_a_la_nada_no_cae_al_hermano"]),
    ("sf3", "el origen es la ruta",
     [('os.path.join(top, "..", *SF3_HERMANO), "../NoisyPad"', 'os.path.join(top, "..", *SF3_HERMANO), os.path.join(top, "..", *SF3_HERMANO)')],
     [F + "test_el_checkout_hermano"]),
    ("sf3", "un archivo vacío cuenta como presente",
     [("    if not datos:", "    if datos is None:")],
     [F + "test_sin_el_recurso_o_vacio_es_null"]),
    # --- rc propios
    ("rc", "un error interno sale con el rc de «no vigente»",
     [('        _a_stderr("%s: error interno: %s" % (a.cmd, e))\n        return 3', '        _a_stderr("%s: error interno: %s" % (a.cmd, e))\n        return 1')],
     [V + "test_un_error_interno_no_es_ni_vigente_ni_no_vigente", C + "test_fuera_de_un_repo_es_error_interno"]),
    ("rc", "una excepción inesperada sale con el rc de «no vigente»",
     [("        traceback.print_exc()\n        return 3", "        traceback.print_exc()\n        return 1")],
     [G + "test_una_excepcion_inesperada_sale_con_rc_3_y_sin_documento"]),
    # --- «probada para un release» (REQ-074 S4: AC-074.10 y .11)
    ("probada: .sf3", "la exigencia del .sf3 se saltea",
     [('    if m is None and celda == MACOS and not _sf3_valido(doc["celdas"][celda].get("sf3")):', "    if False:")],
     [PF + "test_cpp_tests_macos_sin_sf3_no_esta_probada", E + "test_release_con_cpp_tests_macos_sin_sf3_no_cuenta_y_con_salteados_si"]),
    ("probada: .sf3", "cualquier sf3 truthy cuenta como presente",
     [('    return (isinstance(sf3, dict) and set(sf3) == {"sha256", "origen"} and sf3["origen"] in ORIGENES_SF3\n            and isinstance(sf3["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", sf3["sha256"]) is not None)',
       "    return bool(sf3)")],
     [PF + "test_sf3_mal_formado_no_cuenta_como_presente"]),
    ("probada: salteados", "se repone la regla de 0 salteados por recurso",
     [("    return m\n\n\ndef probada_para_release(",
       '    if m is None and celda == MACOS and doc["celdas"][celda].get("salteados_por_recurso"):\n        return "release: salteó tests"\n    return m\n\n\ndef probada_para_release(')],
     [PF + "test_cpp_tests_macos_con_28_salteados_por_recurso_pasa_y_los_nombra", E + "test_release_con_cpp_tests_macos_sin_sf3_no_cuenta_y_con_salteados_si"]),
    ("probada: salteados", "los salteados por recurso no se nombran",
     [("            if c == MACOS and isinstance(n, int) and not isinstance(n, bool) and n > 0:", "            if False:")],
     [PF + "test_cpp_tests_macos_con_28_salteados_por_recurso_pasa_y_los_nombra"]),
    ("probada: corrida", "una celda local corrida sin atestar cuenta como probada",
     [('        partes, clase = [], ["atestar"]\n',
       '        if jobs and jobs.get(c) == "success":\n            res[c] = _resultado(True, "corrida", "run del CI", "ok")\n            continue\n        partes, clase = [], ["atestar"]\n')],
     [PF + "test_celda_local_corrida_sin_atestar_no_esta_probada", PS + "test_rc_0_sólo_si_las_ocho_estan_probadas"]),
    ("probada: job local", "el failure de una celda local atestada no bloquea",
     [("    if c is None or (isinstance(c, str) and c in NEUTRAS):\n        return None\n    return \"el job",
       "    if True:\n        return None\n    return \"el job")],
     [PF + "test_celda_local_en_failure_bloquea_aunque_este_atestada", PS + "test_un_failure_de_una_celda_local_atestada_se_niega_con_el_job_relanzable"]),
    ("probada: job local", "sólo failure bloquea (lista negra): timed_out o desconocida pasan",
     [("    if c is None or (isinstance(c, str) and c in NEUTRAS):\n        return None\n    return \"el job",
       "    if c != \"failure\":\n        return None\n    return \"el job")],
     [PF + "test_cualquier_otra_conclusion_de_una_celda_local_bloquea"]),
    ("probada: job local", "un cancelled de una celda local atestada bloquea",
     [('NEUTRAS = ("success", "cancelled", "skipped")', 'NEUTRAS = ("success", "skipped")')],
     [PF + "test_cancelled_skipped_o_ausente_de_una_celda_local_atestada_no_suma_ni_resta",
      JR + "test_corta_antes_si_una_celda_local_dio_failure_pero_no_por_un_cancelled"]),
    ("probada: Linux", "un skipped de Linux cuenta como success",
     [('    if c == "success":\n        return _resultado(True, "el job terminó en success', '    if c in ("success", "skipped"):\n        return _resultado(True, "el job terminó en success')],
     [PF + "test_linux_sólo_success_prueba", PS + "test_rc_0_sólo_si_las_ocho_estan_probadas"]),
    ("probada: Linux", "un job de Linux ausente del run cuenta como probado",
     [('    if celda not in jobs:\n        return _resultado(False, "el job no figura en el run del CI", None, "relanzar")',
       '    if celda not in jobs:\n        return _resultado(True, "el job no figura en el run del CI", None, "ok")')],
     [PF + "test_run_inexistente_deja_las_cuatro_de_linux_sin_probar", PF + "test_linux_sólo_success_prueba",
      EN + "test_falta_cada_una_de_las_ocho_y_se_niega_nombrandola"]),
    ("probada: Linux", "sin jobs (uso local) las de Linux figuran probadas",
     [('    if jobs is None:\n        return _resultado(False, "no se sabe acá', '    if jobs is None:\n        return _resultado(True, "no se sabe acá')],
     [PF + "test_sin_jobs_las_de_linux_no_se_saben_nunca_probadas"]),
    ("probada: fuentes", "las fuentes se consumen todas aunque la primera pruebe",
     [("    while pendientes:\n        f = next(it, None)", "    while True:\n        f = next(it, None)")],
     [PF + "test_las_fuentes_siguientes_se_consultan_sólo_si_a_la_primera_le_falta_algo"]),
    ("probada: fuentes", "vale la última fuente que prueba y no la primera",
     [("                pruebas[c] = (nombre, doc[\"celdas\"][c])\n                pendientes.remove(c)", "                pruebas[c] = (nombre, doc[\"celdas\"][c])")],
     [PF + "test_vale_la_primera_fuente_que_prueba_y_no_se_mezclan_campos"]),
    ("probada: fuentes", "una fuente ilegible aborta aunque otra pruebe",
     [("            if estado != \"ok\":\n                razones[c].append((nombre, estado, motivo))\n                continue",
       "            if estado == \"ilegible\":\n                raise ErrorInterno(\"fuente ilegible\")\n            if estado != \"ok\":\n                razones[c].append((nombre, estado, motivo))\n                continue")],
     [PF + "test_una_fuente_ilegible_no_tapa_lo_que_otra_prueba"]),
    ("probada: fuentes", "lo ilegible se confunde con lo inexistente",
     [('            if estado == "ilegible":\n                clase = ["ilegible"]', "            if False:\n                clase = [\"ilegible\"]")],
     [PF + "test_fuente_ilegible_se_dice_distinto_de_inexistente", PS + "test_json_roto_es_no_se_puede_leer_y_no_inexistente"]),
    ("probada: rama", "no se comprueba que la punta descienda de S",
     [("        if tip == s or not _es_ancestro(top, s, tip):", "        if False:")],
     [PS + "test_rama_que_no_desciende_de_S_no_prueba", PS + "test_punta_igual_a_S_no_prueba"]),
    ("probada: rama", "la descendencia no es estricta (la punta igual a S pasa a mirar el diff)",
     [("        if tip == s or not _es_ancestro(top, s, tip):", "        if not _es_ancestro(top, s, tip):")],
     [PS + "test_punta_igual_a_S_no_prueba"]),
    ("probada: rama", "no se comprueba que el diff toque sólo la atestación",
     [("    if len(cambios) != 1 or cambios[0][1] != ATESTACION:", "    if False:")],
     [PS + "test_rama_que_toca_otro_archivo_no_prueba", PS + "test_una_rama_sin_cambios_sobre_S_no_prueba"]),
    ("probada: rama", "la atestación de la rama puede no ser un archivo regular",
     [('    if len(meta) != 5 or meta[1] != "100644" or meta[4] not in ("A", "M"):', "    if False:"),
      ('        if modo != "100644" or tipo != "blob":', "        if False:")],
     [PS + "test_la_atestacion_de_la_rama_tiene_que_ser_un_archivo_regular"]),
    ("probada: historia", "master: se busca en la historia y no sólo en la punta",
     [("        doc, estado, motivo = _atestacion_en(top, tip)\n        yield (FUENTE_MASTER, doc, estado, motivo)",
       "        for c in _texto(_git(top, \"rev-list\", tip)).split():\n            doc, estado, motivo = _atestacion_en(top, c)\n            if estado == \"ok\" and doc.get(\"celdas\"):\n                break\n        yield (FUENTE_MASTER, doc, estado, motivo)")],
     [PS + "test_una_entrada_falsa_que_sólo_esta_en_la_historia_de_master_no_cuenta"]),
    ("probada: historia", "la rama: se busca en la historia y no sólo en la punta",
     [("    doc, estado, motivo = _atestacion_en(top, tip)\n    info[\"rama\"] =",
       "    for c in _texto(_git(top, \"rev-list\", s + \"..\" + tip)).split():\n        doc, estado, motivo = _atestacion_en(top, c)\n        if estado == \"ok\" and doc.get(\"celdas\"):\n            break\n    info[\"rama\"] =")],
     [PS + "test_una_entrada_falsa_que_sólo_esta_en_la_historia_de_la_rama_no_cuenta"]),
    ("probada: refs", "las refs se resuelven por nombre corto (gana una rama local)",
     [('REF_MASTER = "refs/remotes/origin/master"', 'REF_MASTER = "origin/master"'),
      ('    ref = "refs/remotes/origin/atestacion/" + s', '    ref = "atestacion/" + s')],
     [PS + "test_una_rama_o_un_tag_local_con_el_mismo_nombre_no_cuentan"]),
    ("probada: entorno", "se acepta un clon shallow",
     [('        if _texto(_git(top, "rev-parse", "--is-shallow-repository")).strip() != "false":', "        if False:")],
     [PS + "test_clon_shallow_se_niega_diciendo_que_no_se_puede_leer"]),
    ("probada: entorno", "HEAD no tiene que ser S",
     [("        if head != s:", "        if False:")],
     [PS + "test_HEAD_distinto_de_S_se_niega"]),
    ("probada: entorno", "el índice puede diferir de HEAD",
     [('        if subprocess.run(["git", "diff-index", "--cached", "--quiet", "HEAD", "--"], cwd=top).returncode != 0:', "        if False:")],
     [PS + "test_indice_o_archivo_de_decision_tocados_se_niegan"]),
    ("probada: entorno", "S no tiene que ser ancestro de origin/master",
     [("        if not _es_ancestro(top, s, tip):\n            return _negar_todo(\"S no es ancestro", "        if False:\n            return _negar_todo(\"S no es ancestro")],
     [PS + "test_S_tiene_que_ser_ancestro_de_master"]),
    ("probada: entorno", "sin la ref de master se sigue",
     [("        if tip is None:\n            return _negar_todo(\"no se puede leer %s", "        if False:\n            return _negar_todo(\"no se puede leer %s")],
     [PS + "test_sin_la_ref_de_master_se_niega_diciendo_que_no_se_puede_leer"]),
    ("probada: entorno", "el archivo de jobs puede ser de otro sha",
     [('    if s is not None and doc.get("sha") != s:', "    if False:")],
     [PS + "test_el_archivo_de_jobs_de_otro_sha_se_niega"]),
    ("probada: entorno", "un sha que no son 40 hex se acepta",
     [('RX_SHA_MIN = re.compile(r"[0-9a-f]{40}")', 'RX_SHA_MIN = re.compile(r".*")')],
     [PS + "test_S_que_no_son_40_hex_se_niega_nombrando_las_ocho", JR + "test_los_rc_de_reintento_y_de_negativa_no_se_confunden_con_traceback_ni_uso"]),
    ("probada: entorno", "un commit sin el filtro sigue y calcula con el filtro vacío",
     [("        if ESTE not in {r for _m, _b, r in ctx.entradas} or ctx.filtro is None:", "        if False:")],
     [PS + "test_un_commit_sin_el_gate_por_celda_se_niega_sin_traceback_y_sin_salida", EN + "test_2_28_0_se_niega_nombrando_lo_que_le_falta"]),
    ("probada: entorno", "el script del árbol tiene que ser el que corre",
     [("    if ajeno_ok and os.path.commonpath([os.path.realpath(top), ESTE_REAL]) != os.path.realpath(top):", "    if False:")],
     [PS + "test_el_script_puede_venir_de_otro_checkout"]),
    ("probada-pr", "el modo del PR también mira origin/master y la rama",
     [("    res = probada_para_release(ctx.digests, ctx.pins, [(FUENTE_ARBOL, doc, estado, motivo)], jobs)",
       "    res = probada_para_release(ctx.digests, ctx.pins, fuentes_de(ctx.top, s, {}), jobs)")],
     [PPR + "test_la_unica_fuente_es_el_arbol_y_no_origin_master_AC_074_10"]),
    ("probada-pr", "los jobs del PR no llegan a la función",
     [("    jobs, _ = _leer_jobs(a.jobs, None)\n    doc, estado, motivo", "    jobs, _ = _leer_jobs(a.jobs, None)\n    jobs = None\n    doc, estado, motivo")],
     [PPR + "test_los_jobs_de_needs_deciden_las_de_linux_y_un_failure_local_AC_074_10"]),
    ("probada-pr", "el modo del PR acepta un --sha que lo relaja",
     [('    s.add_argument("--jobs", required=True, metavar="ARCHIVO", help="JSON {jobs: {celda: resultado}}")',
       '    s.add_argument("--jobs", required=True, metavar="ARCHIVO", help="JSON {jobs: {celda: resultado}}")\n    s.add_argument("--sha")')],
     [PPR + "test_no_hay_flag_que_relaje_el_modo_AC_074_11"]),
    # --- --estado en un release
    ("estado en release", "--estado no usa la función en un release",
     [("    if release:\n        # D77: en un release, los mismos veredictos", "    if False:\n        # D77: en un release, los mismos veredictos")],
     [E + "test_release_con_cpp_tests_macos_sin_sf3_no_cuenta_y_con_salteados_si", E + "test_release_las_de_linux_no_se_saben_y_nunca_figuran_probadas"]),
    ("estado en release", "las de Linux figuran corridas en un release",
     [('                lineas.append("%s: no-se-sabe: %s" % (c, res[c]["motivo"]))', '                lineas.append("%s: corrida: %s" % (c, res[c]["motivo"]))')],
     [E + "test_release_las_de_linux_no_se_saben_y_nunca_figuran_probadas"]),
    # --- la salida de las negativas (4.7)
    ("negativa", "el push no lleva el sha completo de la rama",
     [('"git push origin HEAD:refs/heads/atestacion/%s" % s]', '"git push origin HEAD:refs/heads/atestacion/%s" % s12]')],
     [NG + "test_celda_local_sin_prueba_trae_celda_motivo_y_los_comandos_exactos", PP + "test_tag_sin_prueba_negativa_comandos_y_vuelve_a_pasar"]),
    ("negativa", "gate.sh sin --no-amend",
     [('"WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend"', '"WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh"')],
     [NG + "test_celda_local_sin_prueba_trae_celda_motivo_y_los_comandos_exactos"]),
    ("negativa", "una rama inválida no se borra antes",
     [('    if rama in ("invalida", "ilegible"):\n        cmds.append(', '    if False:\n        cmds.append(')],
     [NG + "test_rama_que_existe_y_no_es_valida_empieza_por_borrarla", PP + "test_rama_invalida_en_el_remoto_se_borra_con_los_comandos_impresos_y_pasa"]),
    ("negativa", "una rama válida no sirve de punto de partida",
     [('"origin/atestacion/" + s if rama == "valida" else s)', 's)')],
     [NG + "test_rama_valida_pero_incompleta_el_worktree_parte_de_su_punta", PP + "test_rama_valida_e_incompleta_el_worktree_sigue_desde_su_punta_y_pasa"]),
    ("negativa", "el redisparo es siempre el corte",
     [('"gh workflow run publish.yml --ref %s" % tag if tag else "gh workflow run release-please.yml"', '"gh workflow run release-please.yml"')],
     [NG + "test_celda_local_sin_prueba_trae_celda_motivo_y_los_comandos_exactos"]),
    ("negativa", "el rerun siempre con --failed",
     [('fallidos = [c for c in rerun if (jobs or {}).get(c) not in (None, "skipped")]', "fallidos = rerun")],
     [NG + "test_linux_trae_el_rerun_y_sin_failed_si_quedo_skipped_o_ausente"]),
    ("negativa", "el tag se acepta con cualquier nombre",
     [('RX_TAG = re.compile(r"v[0-9][0-9A-Za-z.+-]{0,60}")', 'RX_TAG = re.compile(r".*")')],
     [NG + "test_un_tag_que_no_es_v_version_es_uso_incorrecto_y_no_llega_a_los_comandos", TA + "test_un_nombre_de_tag_que_no_es_v_version_es_uso_incorrecto"]),
    ("saneo", "lo ajeno llega sin sanear a la salida y al resumen",
     [('    s = "".join(c if (c.isalnum() or c in " -_./,+=:();\'") else "?" for c in str(valor))', "    s = str(valor)")],
     [NG + "test_nada_ajeno_sin_sanear_en_la_salida_ni_en_el_resumen"]),
    ("saneo", "un `::` al inicio de línea sobrevive",
     [('re.sub(r":{2,}", ":", s)', "s")],
     [NG + "test_nada_ajeno_sin_sanear_en_la_salida_ni_en_el_resumen"]),
    ("resumen", "el resumen no lleva los comandos",
     [('        out += ["", "```"] + lineas_extra + ["```"]', "        pass")],
     [NG + "test_el_resumen_trae_las_ocho_filas_y_los_comandos"]),
    # --- la API de GitHub (4.4 y 4.5)
    ("jobs-del-run", "se toma la conclusión del run entero",
     [('        run = max(cand, key=lambda r: r["run_number"])',
       '        run = max(cand, key=lambda r: r["run_number"])\n        if run.get("status") == "completed" and run.get("conclusion") != "success":\n            raise Definitiva("la conclusión del run no es success")')],
     [JR + "test_no_mira_la_conclusion_del_run_entero"]),
    ("jobs-del-run", "se toma el primer run y no el de mayor run_number",
     [('        run = max(cand, key=lambda r: r["run_number"])', "        run = cand[0]")],
     [JR + "test_toma_el_run_de_mayor_run_number_de_push_en_master"]),
    ("jobs-del-run", "cuenta un run de otra rama",
     [('r.get("head_sha") == s and r.get("event") == "push" and r.get("head_branch") == "master":', 'r.get("head_sha") == s and r.get("event") == "push":')],
     [JR + "test_toma_el_run_de_mayor_run_number_de_push_en_master"]),
    ("jobs-del-run", "cuenta un run de otro evento",
     [('r.get("head_sha") == s and r.get("event") == "push" and r.get("head_branch") == "master":', 'r.get("head_sha") == s and r.get("head_branch") == "master":')],
     [JR + "test_toma_el_run_de_mayor_run_number_de_push_en_master"]),
    ("jobs-del-run", "cuenta un run de otro sha",
     [('r.get("head_sha") == s and r.get("event") == "push" and r.get("head_branch") == "master":', 'r.get("event") == "push" and r.get("head_branch") == "master":')],
     [JR + "test_toma_el_run_de_mayor_run_number_de_push_en_master"]),
    ("jobs-del-run", "el workflow sale de una variable de entorno",
     [('CI_WORKFLOW = "ci.yml"', 'CI_WORKFLOW = os.environ.get("CI_WORKFLOW_FILE", "ci.yml")')],
     [JR + "test_el_workflow_es_una_constante_sin_variable_de_entorno", EC + "test_el_workflow_no_se_cambia_por_variable_de_entorno"]),
    ("jobs-del-run", "se ignora total_count (paginado incompleto)",
     [('            if len(pag) < POR_PAGINA:\n                raise LecturaRota("paginado incompleto: leí %d de %d" % (len(items), total))',
       '            if len(pag) < POR_PAGINA:\n                return items')],
     [JR + "test_paginado_incompleto_es_reintentar_aunque_la_primera_pagina_traiga_las_ocho"]),
    ("jobs-del-run", "más items que total_count se aceptan",
     [("            if len(items) > total:", "            if False:")],
     [JR + "test_api_que_no_contesta_es_reintentar_y_nunca_un_archivo"]),
    ("jobs-del-run", "total_count de cualquier tipo",
     [('            if not isinstance(d, dict) or not isinstance(d.get(clave), list) or not isinstance(d.get("total_count"), int) \\\n                    or isinstance(d.get("total_count"), bool):',
       '            if not isinstance(d, dict) or not isinstance(d.get(clave), list):')],
     [JR + "test_api_que_no_contesta_es_reintentar_y_nunca_un_archivo"]),
    ("jobs-del-run", "sólo se lee la primera página de los jobs",
     [("        if total is not None:\n            if len(items) == total:\n                return items", "        if total is not None:\n            return items")],
     [JR + "test_lee_todas_las_paginas_y_la_celda_en_la_segunda_cuenta", JR + "test_paginado_incompleto_es_reintentar_aunque_la_primera_pagina_traiga_las_ocho"]),
    ("jobs-del-run", "un job de otro commit se acepta",
     [("        if hs != s:", "        if False:")],
     [JR + "test_jobs_de_otro_sha_duplicados_o_sin_campos_son_negativa_definitiva"]),
    ("jobs-del-run", "una celda duplicada se acepta",
     [("            if nombre in celdas:", "            if False:")],
     [JR + "test_jobs_de_otro_sha_duplicados_o_sin_campos_son_negativa_definitiva"]),
    ("jobs-del-run", "un job sin campos se acepta",
     [("        if not all(isinstance(x, str) and x for x in (nombre, status, hs)):", "        if False:")],
     [JR + "test_jobs_de_otro_sha_duplicados_o_sin_campos_son_negativa_definitiva"]),
    ("jobs-del-run", "no corta antes por una celda terminada en rojo",
     [('            if (c in LINUX and concl != "success") or (c not in LINUX and concl not in NEUTRAS):', "            if False:")],
     [JR + "test_corta_antes_si_una_de_linux_termino_en_algo_distinto_de_success",
      JR + "test_corta_antes_si_una_celda_local_dio_failure_pero_no_por_un_cancelled"]),
    ("jobs-del-run", "una celda ausente con el run en curso se da por terminada",
     [('    if faltan and run["status"] != "completed":', "    if False:")],
     [JR + "test_una_celda_que_no_termino_con_el_run_en_curso_es_reintentar_y_se_nombra"]),
    ("jobs-del-run", "una celda ausente con el run completo no se escribe",
     [('    if faltan and run["status"] != "completed":', "    if faltan:")],
     [JR + "test_una_celda_ausente_con_el_run_completo_es_definitiva_y_se_escribe", JR + "test_2_28_0_con_su_run_real_no_trae_lints_ni_windows_cross"]),
    ("jobs-del-run", "el reintento sale con el rc 1",
     [("    except Reintentar as e:\n        _a_stderr(\"%s: %s\" % (a.cmd, e))\n        return RC_REINTENTAR", "    except Reintentar as e:\n        _a_stderr(\"%s: %s\" % (a.cmd, e))\n        return 1")],
     [JR + "test_sin_run_todavia_es_reintentar", JR + "test_api_que_no_contesta_es_reintentar_y_nunca_un_archivo"]),
    ("jobs-del-run", "la negativa definitiva sale con el rc del reintento",
     [("    except Definitiva as e:\n        _a_stderr(\"%s: %s\" % (a.cmd, e))\n        return RC_DEFINITIVA", "    except Definitiva as e:\n        _a_stderr(\"%s: %s\" % (a.cmd, e))\n        return RC_REINTENTAR")],
     [JR + "test_jobs_de_otro_sha_duplicados_o_sin_campos_son_negativa_definitiva"]),
    ("pr-de-release", "un PR cerrado sin mergear cuenta",
     [('            if p["merged_at"] is not None and any(l["name"] == LABEL_PENDING for l in p["labels"]):', '            if any(l["name"] == LABEL_PENDING for l in p["labels"]):')],
     [PR + "test_pr_cerrado_sin_mergear_con_la_label_no_cuenta"]),
    ("pr-de-release", "dos PR pending se aceptan",
     [("        if len(cand) > 1:", "        if False:")],
     [PR + "test_dos_pr_pending_mergeados_son_negativa_con_sus_numeros", PR + "test_un_pending_en_la_primera_pagina_y_otro_en_la_segunda_son_dos"]),
    ("pr-de-release", "la label no es exacta",
     [('any(l["name"] == LABEL_PENDING for l in p["labels"])', 'any(LABEL_PENDING in l["name"] for l in p["labels"])')],
     [PR + "test_la_label_es_exacta"]),
    ("pr-de-release", "sólo se lee la primera página de PR",
     [("        elif len(pag) < POR_PAGINA:\n            return items", "        else:\n            return items")],
     [PR + "test_lee_todas_las_paginas_hasta_una_de_menos_de_100", PR + "test_un_pending_en_la_primera_pagina_y_otro_en_la_segunda_son_dos"]),
    ("pr-de-release", "el PR puede ser de otro repo",
     [('        if not (isinstance(hrepo, dict) and hrepo.get("full_name") == repo):', "        if False:")],
     [PR + "test_un_pr_con_datos_que_no_son_de_este_repo_o_de_release_please_es_negativa"]),
    ("pr-de-release", "el PR puede salir de cualquier rama",
     [("        if not (isinstance(head, dict) and head.get(\"ref\") == RAMA_RELEASE):", "        if False:")],
     [PR + "test_un_pr_con_datos_que_no_son_de_este_repo_o_de_release_please_es_negativa"]),
    ("pr-de-release", "el PR puede ser contra otra base",
     [('        if not (isinstance(base, dict) and base.get("ref") == "master"):', "        if False:")],
     [PR + "test_un_pr_con_datos_que_no_son_de_este_repo_o_de_release_please_es_negativa"]),
    ("pr-de-release", "el merge_commit_sha no se valida",
     [("        if not (isinstance(sha, str) and RX_SHA_MIN.fullmatch(sha)):", "        if False:")],
     [PR + "test_un_pr_con_datos_que_no_son_de_este_repo_o_de_release_please_es_negativa", PR + "test_la_salida_es_apta_para_github_output"]),
    ("pr-de-release", "un PR con forma rara no es negativa",
     [("            _forma_pr(p)\n", "")],
     [PR + "test_cualquier_lectura_rota_es_negativa_sin_salida"]),
    ("pr-de-release", "el repo se adivina si falta el entorno",
     [('    if not RX_REPO.fullmatch(r):', '    if False:')],
     [PR + "test_sin_el_repo_en_el_entorno_es_negativa"]),
    ("tag-apunta", "no se compara el sha del tag",
     [('    if obj["sha"] != s:', "    if False:")],
     [TA + "test_un_tag_en_otro_sha_es_negativa_con_los_comandos_para_borrarlo"]),
    ("tag-apunta", "un tag anotado no se dereferencia",
     [('            if obj.get("type") != "tag":\n                break', "            break")],
     [TA + "test_un_tag_anotado_se_dereferencia_hasta_el_commit"]),
    ("tag-apunta", "el tag no tiene que ser v + la version",
     [('    if t != "v" + version:', "    if False:")],
     [TA + "test_el_tag_tiene_que_ser_v_mas_la_version_del_gradle_de_S"]),
    ("tag-apunta", "la version sale del disco y no de S",
     [('_texto(_git(top, "show", "%s:gradle.properties" % s)).splitlines()', 'open(os.path.join(top, "gradle.properties"), encoding="utf-8").read().splitlines()')],
     [TA + "test_la_version_sale_de_S_aunque_el_checkout_sea_otro_commit"]),
    ("tag-apunta", "una respuesta por prefijo de otro ref vale",
     [('        if not isinstance(d, dict) or d.get("ref") != "refs/tags/" + t or not isinstance(d.get("object"), dict):', '        if not isinstance(d, dict) or not isinstance(d.get("object"), dict):')],
     [TA + "test_una_respuesta_por_prefijo_o_de_otro_ref_no_vale"]),
    ("tag-apunta", "el tag que no apunta a un commit se acepta",
     [('        if obj.get("type") != "commit" or not (isinstance(obj.get("sha"), str) and RX_SHA_MIN.fullmatch(obj["sha"])):', "        if False:")],
     [TA + "test_api_rota_o_tag_inexistente_es_negativa"]),
    ("tag-apunta", "la negativa no trae los comandos para borrar",
     [('"`git push origin :refs/tags/%s`." % (t, t))', '"." % (t,))')],
     [TA + "test_un_tag_en_otro_sha_es_negativa_con_los_comandos_para_borrarlo"]),
    # --- wait-for-ci.sh (el mecanismo de archivo extra: se muta el .sh y los tests lo leen de WAIT_FOR_CI)
    ("wait-for-ci", "un rc desconocido se reintenta",
     [('        *)\n            echo "jobs-del-run salió con $rc, que no es un rc que conozca — NO se publica: $ultimo" >&2\n            exit 1\n            ;;', "        *)\n            ;;")],
     [EC + "test_un_rc_desconocido_es_negativa_y_no_reintento"], "espera"),
    ("wait-for-ci", "la negativa definitiva se reintenta",
     [('        11)\n            echo "$ultimo" >&2\n            echo "negativa definitiva sobre $SHA — NO se publica" >&2\n            exit 1\n            ;;', "        11)\n            ;;")],
     [EC + "test_una_negativa_definitiva_sale_1_sin_seguir_esperando"], "espera"),
    ("wait-for-ci", "el techo no corta",
     [('    if [ "$(date +%s)" -ge "$deadline" ]; then', "    if false; then")],
     [EC + "test_techo_vencido_es_negativa_que_nombra_la_celda_y_la_salida"], "espera"),
    ("wait-for-ci", "el techo vence sin decir qué celda faltaba",
     [('        echo "último estado: $ultimo" >&2\n', "")],
     [EC + "test_techo_vencido_es_negativa_que_nombra_la_celda_y_la_salida"], "espera"),
    ("wait-for-ci", "el JSON no se deja donde lo lee `probada`",
     [('--salida "$SALIDA" 2>&1', "--salida /dev/null 2>&1")],
     [EC + "test_espera_y_sale_0_cuando_el_run_termina_dejando_el_json"], "espera"),
    ("wait-for-ci", "un «todavía no» sale como negativa",
     [("        10)\n            ;;", "        10)\n            exit 1\n            ;;")],
     [EC + "test_espera_y_sale_0_cuando_el_run_termina_dejando_el_json"], "espera"),
    ("wait-for-ci", "sin argumentos espera igual",
     [('SALIDA="${2:?uso: scripts/wait-for-ci.sh <commit-sha> <archivo-de-jobs>}"', 'SALIDA="${2:-/dev/null}"')],
     [EC + "test_sin_argumentos_es_uso_incorrecto"], "espera"),
]


def cargar_tests():
    spec = importlib.util.spec_from_file_location("test_gate_attestation", TESTS)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def verificar_nombres(modulo):
    nombres = sorted({t for m in MUTANTES for t in m[3]})
    mal = []
    for n in nombres:
        suite = unittest.defaultTestLoader.loadTestsFromName(n, modulo)
        if suite.countTestCases() != 1 or any(isinstance(t, unittest.loader._FailedTest) for t in suite):
            mal.append(n)
    return nombres, mal


def correr(script, tests, extra_env=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GATE_ATTESTATION=script, PYTHONDONTWRITEBYTECODE="1")
    env.update(extra_env or {})
    cmd = [sys.executable, TESTS] + tests
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ErrorDelCorredor("`%s` tardó más de %d s" % (" ".join(cmd[1:]), TIMEOUT))
    return p.returncode, p.stdout + p.stderr


def mutar(tmp, i, mutante):
    guarda, nombre, sustituciones, tests = mutante[:4]
    clave = mutante[4] if len(mutante) > 4 else "script"
    origen = ARCHIVOS[clave]
    texto = original = open(origen, encoding="utf-8").read()
    for ancla, reemplazo in sustituciones:
        if texto.count(ancla) != 1:
            raise ErrorDelCorredor("mutante «%s»: el ancla %r aparece %d veces en %s (se espera 1)"
                                   % (nombre, ancla, texto.count(ancla), os.path.basename(origen)))
        texto = texto.replace(ancla, reemplazo)
    if texto == original:
        raise ErrorDelCorredor("mutante «%s»: no cambió nada" % nombre)
    if not tests:
        raise ErrorDelCorredor("mutante «%s»: sin tests que lo cacen" % nombre)
    destino = os.path.join(tmp, "m%02d" % i)
    os.makedirs(destino)
    ruta = os.path.join(destino, os.path.basename(origen))
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(texto)
    rc, salida = correr(ruta, tests) if clave == "script" else correr(SCRIPT, tests, {"WAIT_FOR_CI": ruta})
    cayeron = sorted({m.group(1) for m in re.finditer(r"^(?:FAIL|ERROR): (\w+) \(", salida, re.M)})
    nombres_cortos = {t.split(".")[-1]: t for t in tests}
    caen = [nombres_cortos[c] for c in cayeron if c in nombres_cortos]
    if rc != 0 and not caen:
        caen = ["(rojo sin nombre: %s)" % ", ".join(tests)]
    return caen


def main(argv):
    ap = argparse.ArgumentParser(description="Los mutantes de gate-attestation.py: cada uno tiene que dar rojo.")
    ap.add_argument("--solo", metavar="TEXTO", help="sólo los mutantes cuyo nombre lleva TEXTO (para iterar; el cierre corre todos)")
    ap.add_argument("--trabajos", type=int, default=4, help="mutantes en paralelo (default 4: la máquina suele estar cargada)")
    a = ap.parse_args(argv)
    mutantes = [m for m in MUTANTES if not a.solo or a.solo in m[1]]
    modulo = cargar_tests()
    nombres, mal = verificar_nombres(modulo)
    if mal:
        print("ERROR del corredor: tests nombrados que no existen: %s" % ", ".join(mal), file=sys.stderr)
        return 2
    tmp = tempfile.mkdtemp(prefix="wma-mutate-ga.")
    try:
        rc, salida = correr(SCRIPT, [])
        if rc != 0:
            print("ROJO sin mutar:\n%s\nel corredor exige verde antes de mutar" % salida[-3000:], file=sys.stderr)
            return 2
        print("sin mutar: test-gate-attestation.py verde; %d tests nombrados existen" % len(nombres))
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.trabajos) as ex:
            futuros = [ex.submit(mutar, tmp, i, m) for i, m in enumerate(mutantes)]
            resultados = []
            for m, fut in zip(mutantes, futuros):
                try:
                    resultados.append(fut.result())
                except ErrorDelCorredor as e:
                    for f in futuros:
                        f.cancel()
                    print("ERROR del corredor: %s" % e, file=sys.stderr)
                    return 2
        print("\n| guarda | mutante | test que cae |\n|---|---|---|")
        sobrevivientes = []
        for (guarda, nombre, *_), caen in zip(mutantes, resultados):
            print("| %s | %s | %s |" % (guarda, nombre, ", ".join(caen) if caen else "NINGUNO (sobrevivió)"))
            if not caen:
                sobrevivientes.append(nombre)
        print("\n%d mutantes, %d rojos, %d sobrevivieron" % (
            len(mutantes), len(mutantes) - len(sobrevivientes), len(sobrevivientes)))
        for nombre in sobrevivientes:
            print("SOBREVIVIÓ: %s" % nombre, file=sys.stderr)
        return 1 if sobrevivientes else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
