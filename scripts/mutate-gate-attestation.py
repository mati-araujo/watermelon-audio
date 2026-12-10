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

SIN_FILTRO = "TestDigestPorCelda.test_un_filtro_que_no_clasifica_manda_la_ruta_a_todas_las_celdas"


class ErrorDelCorredor(Exception):
    pass


# (guarda, mutante, [(ancla, reemplazo)], [tests que lo cazan]); cada ancla aparece una sola vez.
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
     [("            motivo = motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)\n            if motivo is None and release and c == MACOS and not",
       "            motivo = None if isinstance(doc, dict) and c in (doc.get(\"celdas\") or {}) else motivo_no_vigente(c, doc, ctx.digests[c], ctx.pins)\n            if motivo is None and release and c == MACOS and not")],
     [E + "test_atestada_solo_con_una_entrada_vigente"]),
    ("estado", "build sin prueba figura como pendiente",
     [('estado = "falta" if (c == "build" or release) else "pendiente"', 'estado = "falta" if release else "pendiente"')],
     [E + "test_pendiente_y_falta_sin_prueba"]),
    ("estado", "un release sin prueba figura como pendiente",
     [('estado = "falta" if (c == "build" or release) else "pendiente"', 'estado = "falta" if c == "build" else "pendiente"')],
     [E + "test_release_sin_prueba_es_falta_y_nunca_pendiente"]),
    ("estado", "un release acepta cpp-tests-macos sin el .sf3",
     [('            if motivo is None and release and c == MACOS and not (doc["celdas"][c].get("sf3")):', "            if False:")],
     [E + "test_release_con_cpp_tests_macos_sin_sf3_o_con_salteados_no_cuenta"]),
    ("estado", "un release acepta cpp-tests-macos con salteados por recurso",
     [('            if motivo is None and release and c == MACOS and doc["celdas"][c].get("salteados_por_recurso"):', "            if False:")],
     [E + "test_release_con_cpp_tests_macos_sin_sf3_o_con_salteados_no_cuenta"]),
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
    cmd = [sys.executable, TESTS] + tests
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ErrorDelCorredor("`%s` tardó más de %d s" % (" ".join(cmd[1:]), TIMEOUT))
    return p.returncode, p.stdout + p.stderr


def mutar(tmp, i, mutante):
    guarda, nombre, sustituciones, tests = mutante
    texto = original = open(SCRIPT, encoding="utf-8").read()
    for ancla, reemplazo in sustituciones:
        if texto.count(ancla) != 1:
            raise ErrorDelCorredor("mutante «%s»: el ancla %r aparece %d veces en gate-attestation.py (se espera 1)"
                                   % (nombre, ancla, texto.count(ancla)))
        texto = texto.replace(ancla, reemplazo)
    if texto == original:
        raise ErrorDelCorredor("mutante «%s»: no cambió nada" % nombre)
    if not tests:
        raise ErrorDelCorredor("mutante «%s»: sin tests que lo cacen" % nombre)
    destino = os.path.join(tmp, "m%02d" % i)
    os.makedirs(destino)
    ruta = os.path.join(destino, "gate-attestation.py")
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(texto)
    rc, salida = correr(ruta, tests)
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
        for (guarda, nombre, _s, _t), caen in zip(mutantes, resultados):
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
