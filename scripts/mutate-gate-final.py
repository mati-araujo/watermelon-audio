#!/usr/bin/env python3
# ============================================================================
# Los mutantes de gate-final.py (REQ-074: AC-074.1, .6, .7 y .8).
#
#   python3 scripts/mutate-gate-final.py [--solo TEXTO] [--trabajos N]
#
# Copia el archivo a mutar a un tmpdir por mutante, aplica UNA sustitución textual (varias anclas
# si el mutante las necesita) y corre sólo los tests que deben cazarla: tienen que dar rojo. No toca
# el árbol. Cada mutante elige su archivo: el script (default) o .github/workflows/ci.yml (quinto
# elemento «ci»); el test lee la copia de GATE_FINAL o de GATE_FINAL_CI. Antes de mutar corre
# test-gate-final.py sin mutar y exige verde, y que cada test nombrado exista.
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
SCRIPT = os.path.join(AQUI, "gate-final.py")
CI = os.path.join(os.path.dirname(AQUI), ".github", "workflows", "ci.yml")
TESTS = os.path.join(AQUI, "test-gate-final.py")
ARCHIVOS = {"script": SCRIPT, "ci": CI}
TIMEOUT = 1500

S = "TestSalidas."
N = "TestSanear."
U = "TestNucleo."
T = "TestTabla."
V = "TestVeredictoCli."
C = "TestCeldas."


class ErrorDelCorredor(Exception):
    pass


def S_(*n): return [S + x for x in n]
def N_(*n): return [N + x for x in n]
def U_(*n): return [U + x for x in n]
def V_(*n): return [V + x for x in n]


# (guarda, mutante, [(ancla, reemplazo)], [tests que lo cazan] [, archivo]); cada ancla aparece una sola vez.
MUTANTES = [
    # --- salidas (AC-074.1)
    ("salidas", "el rc del filtro distinto de 0 se ignora",
     [('    if rc != 0:\n        return _no_decide("invalido"', '    if False:\n        return _no_decide("invalido"')],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "el rc 3 del filtro no es indeterminado",
     [('_no_decide("indeterminado", "el filtro no pudo decidir (rc 3)")', '_no_decide("invalido", "x")')],
     S_("test_indeterminado_se_distingue_de_invalido")),
    ("salidas", "rc 3 con un JSON decidido se acepta",
     [("    if rc == 3:", "    if rc == 99:")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true", "test_indeterminado_se_distingue_de_invalido")),
    ("salidas", "un estado desconocido cuenta como decidido",
     [('    if estado != "decidido":', "    if False:")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "una celda desconocida se acepta",
     [("all(isinstance(c, str) and c in CELDAS for c in celdas)", "all(isinstance(c, str) for c in celdas)")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "una celda repetida se acepta",
     [("len(set(celdas)) != len(celdas) or ", "")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "un filtro sin lints se acepta",
     [(' or "lints" not in celdas', "")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "release que no es booleano se acepta",
     [("    if not isinstance(release, bool):", "    if False:")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "la unión de rutas no se cruza con celdas",
     [("all(isinstance(c, str) and c in celdas for c in cs)", "all(isinstance(c, str) and c in CELDAS for c in cs)")],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "lo no decidido deja release en false",
     [('"filtro": filtro, "release": True,', '"filtro": filtro, "release": False,')],
     S_("test_cada_entrada_invalida_da_las_ocho_en_true")),
    ("salidas", "todas las celdas en true aunque el filtro decida",
     [('{c: c in celdas for c in CELDAS}', '{c: True for c in CELDAS}')],
     S_("test_decidido_da_una_linea_por_celda", "test_rutas_vacias_con_lints_es_valido_y_no_es_salida_vacia")),
    ("salidas", "release no se copia del filtro",
     [('"filtro": "decidido", "release": release,', '"filtro": "decidido", "release": False,')],
     S_("test_release_se_copia")),
    ("salidas", "stdout lleva un texto del filtro",
     [('ls.append("filtro=%s" % t["filtro"])', 'ls.append("filtro=%s" % (t["motivo_filtro"] or t["filtro"]))')],
     S_("test_stdout_solo_lleva_vocabulario_cerrado")),
    ("salidas", "el resumen no cierra el tope de 100 filas",
     [("t[\"rutas\"][:TOPE_FILAS]", "t[\"rutas\"][:TOPE_FILAS + 5]")],
     S_("test_resumen_con_tope_de_100_filas")),
    ("salidas", "el resumen no dice cuántas filas faltan",
     [('"y %d más" % (len(t["rutas"]) - TOPE_FILAS)', '"y %d más" % len(t["rutas"])')],
     S_("test_resumen_con_tope_de_100_filas")),
    ("salidas", "el resumen pisa lo que otro paso escribió",
     [('open(ruta, "a", encoding', 'open(ruta, "w", encoding')],
     S_("test_resumen_se_agrega_no_se_pisa") + V_("test_resumen_se_agrega")),
    ("salidas", "la ruta va al resumen sin sanear",
     [('% (sanear(ruta), ", ".join(cs))', '% (ruta, ", ".join(cs))')],
     S_("test_rutas_hostiles_no_rompen_el_resumen")),
    ("salidas", "el motivo del filtro va al resumen sin sanear",
     [('sanear(doc.get("motivo")))', 'doc.get("motivo"))')],
     S_("test_resumen_del_filtro_indeterminado_sanea_su_motivo")),
    ("salidas", "un filtro que no decide no lo dice el resumen",
     [('corren todas las celdas.%s" % (t["filtro"], t["motivo"], extra))', 'x%s" % (t["filtro"], t["motivo"], extra))')],
     S_("test_resumen_invalido_dice_que_corren_todas")),
    ("salidas", "el resumen no lista las rutas",
     [('out.append("| %s | %s |" % (sanear(ruta), ", ".join(cs)))', "pass")],
     S_("test_resumen_lista_ruta_y_celdas")),
    ("rc", "un resumen que no se puede escribir se calla",
     [('        raise ErrorPropio("no pude escribir el resumen: %s" % sanear(e.strerror or e))', "        return")],
     S_("test_resumen_que_no_se_puede_escribir_es_rc_3") + V_("test_resumen_imposible_de_escribir_es_rc_3")),
    # --- saneo (AC-074.8)
    ("saneo", "los controles y todo lo imprimible pasan",
     [("c.isalnum() or c in PERMITIDOS", "c.isalnum() or c in PERMITIDOS or c.isprintable()")],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permite la barra vertical (cierra la celda)",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=|"')],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permite la arroba (menciones)",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=@"')],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permiten los dos puntos (comandos de workflow)",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=:"')],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permite el menor (HTML)",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=<>"')],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permiten los corchetes y paréntesis (enlaces)",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=[]()"')],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "se permite la almohadilla",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " -_./,+=#"')],
     N_("test_una_sola_linea_y_sin_nada_activo") + S_("test_rutas_hostiles_no_rompen_el_resumen")),
    ("saneo", "los espacios no se colapsan",
     [('    s = " ".join(s.split())\n', "")],
     N_("test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "el largo no se acota",
     [('    return s if len(s) <= largo else s[:largo - 3] + "..."', "    return s")],
     N_("test_acota_el_largo", "test_una_sola_linea_y_sin_nada_activo")),
    ("saneo", "un valor que no es texto rompe",
     [("    elif not isinstance(valor, str):\n        valor = repr(valor)\n", "")],
     N_("test_no_texto_tambien_se_sanea")),
    ("saneo", "sanear destruye lo inocente",
     [('PERMITIDOS = " -_./,+="', 'PERMITIDOS = " "')],
     N_("test_lo_inocente_se_lee")),
    ("saneo", "el resultado desconocido va sin sanear",
     [('"resultado desconocido: %s" % sanear(r)', '"resultado desconocido: %s" % r')],
     U_("test_resultado_desconocido_hostil_va_saneado") + V_("test_resultado_hostil_no_inyecta_en_el_resumen")),
    ("saneo", "la clave ajena va sin sanear",
     [("bloqueos.append((sanear(k),", "bloqueos.append((k,")],
     U_("test_clave_ajena_en_needs_bloquea_y_se_nombra_saneada")),
    ("saneo", "el evento va sin sanear",
     [('% sanear(evento)]', '% evento]')],
     V_("test_evento_y_changes_hostiles_van_saneados")),
    ("saneo", "el resultado de changes va sin sanear",
     [('terminó en %s: no se sabe qué celdas corrían" % sanear(changes)', 'terminó en %s: no se sabe qué celdas corrían" % changes')],
     V_("test_evento_y_changes_hostiles_van_saneados")),
    # --- reglas de afectada y pendible (AC-074.6)
    ("afectada", "«False» o en mayúsculas exime a la celda",
     [('not (decidido and salidas.get(c) == "false")', 'not (decidido and str(salidas.get(c)).lower() == "false")')],
     U_("test_afectada_solo_si_es_exactamente_false")),
    ("afectada", "lints no es siempre afectada",
     [('afectada = c == "lints" or not (', "afectada = not (")],
     U_("test_lints_siempre_afectada")),
    ("afectada", "el filtro no tiene que estar decidido para eximir",
     [('decidido = ch_ok and salidas.get("filtro") == "decidido"', "decidido = ch_ok")],
     U_("test_filtro_indeterminado_todas_afectadas", "test_no_afectada_con_el_filtro_en_duda_no_se_exime")),
    ("afectada", "gate-final con changes en failure: el filtro sigue valiendo",
     [('decidido = ch_ok and salidas.get("filtro") == "decidido"', 'decidido = salidas.get("filtro") == "decidido"')],
     U_("test_changes_en_failure_bloquea", "test_no_afectada_con_el_filtro_en_duda_no_se_exime")),
    ("changes", "changes distinto de success no bloquea",
     [('    if not ch_ok:\n        bloqueos.append(("changes"', '    if False:\n        bloqueos.append(("changes"')],
     U_("test_changes_distinto_de_success_bloquea", "test_changes_en_failure_bloquea") + V_("test_changes_en_failure_habria_bloqueado")),
    ("pendibles", "build es pendible",
     [('PENDIBLES = frozenset({"ios", "cpp-tests-macos"})', 'PENDIBLES = frozenset({"ios", "cpp-tests-macos", "build"})')],
     U_("test_exigible_que_falta_bloquea")),
    ("pendibles", "windows-cross es pendible",
     [('PENDIBLES = frozenset({"ios", "cpp-tests-macos"})', 'PENDIBLES = frozenset({"ios", "cpp-tests-macos", "windows-cross"})')],
     U_("test_exigible_que_falta_bloquea")),
    ("pendibles", "macOS deja de ser pendible",
     [('PENDIBLES = frozenset({"ios", "cpp-tests-macos"})', 'PENDIBLES = frozenset({"ios"})')],
     U_("test_pendible_sin_correr_no_bloquea_pero_se_nombra")),
    ("pendibles", "con release las pendibles siguen pendientes",
     [('pendible_hoy = salidas.get("release") == "false"', "pendible_hoy = True")],
     U_("test_release_con_ios_pendiente_bloquea")),
    ("pendibles", "sólo un release explícito quita los pendientes",
     [('pendible_hoy = salidas.get("release") == "false"', 'pendible_hoy = salidas.get("release") != "true"')],
     U_("test_release_que_no_es_false_no_habilita_pendientes")),
    ("pendibles", "una pendible sin correr bloquea",
     [('estado = "pendiente" if pendible else "falta"', 'estado = "falta"')],
     U_("test_pendible_sin_correr_no_bloquea_pero_se_nombra", "test_pendible_con_atestacion_vigente_esta_atestada")),
    ("pendibles", "una exigible sin correr queda pendiente",
     [('estado = "pendiente" if pendible else "falta"', 'estado = "pendiente"')],
     U_("test_exigible_que_falta_bloquea")),
    ("pendibles", "celda pendible que corrió y falló, tomada como pendiente",
     [('        if r == "failure":\n            estado, motivo = "fallo", "falló en este run"',
       '        if r == "failure" and pendible:\n            estado, motivo = "pendiente", "falló"\n        elif r == "failure":\n            estado, motivo = "fallo", "falló en este run"')],
     U_("test_pendible_que_fallo_bloquea")),
    ("pendibles", "celda pendible cancelada, tomada como pendiente",
     [('        elif r == "cancelled":\n            estado, motivo = "cancelada", "se canceló en este run"',
       '        elif r == "cancelled" and pendible:\n            estado, motivo = "pendiente", "cancelada"\n        elif r == "cancelled":\n            estado, motivo = "cancelada", "se canceló en este run"')],
     U_("test_pendible_cancelada_bloquea")),
    ("estados", "un failure no bloquea",
     [('bloquea = estado in BLOQUEAN', 'bloquea = estado in ("cancelada", "falta", "no se sabe")')],
     U_("test_pendible_que_fallo_bloquea", "test_celda_no_afectada_que_corrio_y_fallo_es_contradiccion")),
    ("estados", "un cancelled no bloquea",
     [('bloquea = estado in BLOQUEAN', 'bloquea = estado in ("fallo", "falta", "no se sabe")')],
     U_("test_pendible_cancelada_bloquea")),
    ("estados", "un falta no bloquea",
     [('bloquea = estado in BLOQUEAN', 'bloquea = estado in ("fallo", "cancelada", "no se sabe")')],
     U_("test_exigible_que_falta_bloquea", "test_skipped_de_una_afectada_no_es_verde")),
    ("estados", "un no se sabe no bloquea",
     [('bloquea = estado in BLOQUEAN', 'bloquea = estado in ("fallo", "cancelada", "falta")')],
     U_("test_resultado_desconocido_o_job_ausente_no_se_sabe")),
    ("estados", "el bloqueo de una celda no entra a la lista",
     [("        if bloquea:\n            bloqueos.append((c, motivo))", "        if False:\n            bloqueos.append((c, motivo))")],
     U_("test_exigible_que_falta_bloquea") + V_("test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado")),
    ("estados", "un skipped de una afectada figura corrida",
     [('elif r == "success" and not viejo:', 'elif r in ("success", "skipped") and not viejo:')],
     U_("test_skipped_de_una_afectada_no_es_verde", "test_exigible_que_falta_bloquea")),
    ("estados", "un skipped no afectado no se reconoce",
     [('if r == "skipped" and not afectada:', "if False:")],
     U_("test_solo_prosa_dice_no_afectada")),
    ("estados", "un resultado desconocido se trata como skipped",
     [('elif r == "success" or r == "skipped":', 'elif r not in ("failure", "cancelled"):')],
     U_("test_resultado_desconocido_o_job_ausente_no_se_sabe")),
    ("estados", "un job ausente figura corrido",
     [('estado, motivo = "no se sabe", "el job no figura en needs"', 'estado, motivo = "corrida", "el job no figura en needs"')],
     U_("test_resultado_desconocido_o_job_ausente_no_se_sabe") + V_("test_job_ausente_no_se_sabe")),
    ("estados", "el motivo de una no afectada no dice que igual corrió",
     [('"el filtro no la afecta; igual corrió por el esquema de hoy"', '"el filtro no la afecta"')],
     U_("test_solo_prosa_dice_no_afectada")),
    ("estados", "el motivo no distingue lo salteado por el esquema de hoy",
     [("                    if code_false:", "                    if False:")],
     U_("test_skipped_por_code_dice_que_lo_salto_el_esquema_de_hoy")),
    ("estados", "las celdas no corridas no dicen que se desconoce el otro run",
     [('NO_CORRIDA = "otro run: no se sabe"', 'NO_CORRIDA = "no corrió"')],
     U_("test_exigible_que_falta_bloquea", "test_pendible_sin_correr_no_bloquea_pero_se_nombra")),
    # --- atestación vieja y vigente (AC-074.6)
    ("atestación vieja", "el job que salteó por la atestación vieja figura corrido",
     [("viejo = c in CON_VIEJO and viejos.get(c) is True", "viejo = False")],
     U_("test_success_por_atestacion_vieja_sin_vigente_no_prueba") + V_("test_atestado_viejo_de_punta_a_punta")),
    ("atestación vieja", "el salto por atestación vieja vale en todas las celdas",
     [("viejo = c in CON_VIEJO and viejos.get(c) is True", "viejo = viejos.get(c) is True")],
     U_("test_atestado_viejo_se_ignora_fuera_de_los_tres_jobs")),
    ("atestación vieja", "viejo se lee de cualquier valor",
     [("viejos.get(c) is True", "bool(viejos.get(c))")],
     U_("test_atestado_viejo_solo_vale_si_es_true")),
    ("atestación vieja", "el output atestado_viejo no se lee del job",
     [('viejos[c] = isinstance(o, dict) and o.get("atestado_viejo") == "true"', "viejos[c] = False")],
     V_("test_atestado_viejo_de_punta_a_punta")),
    ("atestación vieja", "el viejo exime a una no afectada de ser no-afectada",
     [('        elif r == "success" and not afectada:\n            estado, motivo = "no-afectada", "el filtro no la afecta; igual',
       '        elif r == "success" and not afectada and not viejo:\n            estado, motivo = "no-afectada", "el filtro no la afecta; igual')],
     U_("test_success_y_no_afectada_con_viejo_es_no_afectada")),
    ("atestación", "la vigente no cubre a la pendible",
     [("                if vigente:", "                if vigente and c not in PENDIBLES:")],
     U_("test_pendible_con_atestacion_vigente_esta_atestada")),
    ("atestación", "toda celda sin correr queda atestada",
     [("                if vigente:", "                if True:")],
     U_("test_exigible_que_falta_bloquea", "test_skipped_de_una_afectada_no_es_verde")),
    ("atestación", "la atestación cuenta en push",
     [('vigente = en_pr and att == "vigente"', 'vigente = att == "vigente"')],
     U_("test_push_con_atestacion_vigente_no_cuenta") + V_("test_push_con_atestacion_vigente_no_salva_a_build")),
    ("atestación", "un no se sabe cuenta como vigente",
     [('vigente = en_pr and att == "vigente"', 'vigente = en_pr and att in ("vigente", "no-se-sabe")')],
     U_("test_atestacion_ilegible_nunca_prueba")),
    ("atestación", "un no vigente cuenta como vigente",
     [('vigente = en_pr and att == "vigente"', 'vigente = en_pr and att != "no-aplica"')],
     V_("test_no_vigente_y_codigos_de_error")),
    ("atestación", "una celda Linux se puede atestar",
     [('att = atestacion.get(c, "no-aplica") if c in LOCALES else "no-aplica"', 'att = atestacion.get(c, "no-aplica")')],
     U_("test_atestacion_no_cubre_una_celda_linux")),
    ("atestación", "no se avisa que en push no cuenta (motivo)",
     [('    if evento != "pull_request":\n        return "la atestación no cuenta en push"\n', "")],
     U_("test_push_con_atestacion_vigente_no_cuenta")),
    ("atestación", "no se avisa que en push no cuenta (encabezado)",
     [('    if evento != "pull_request":\n        out.append(', "    if False:\n        out.append(")],
     V_("test_el_resumen_dice_en_push_que_la_atestacion_no_cuenta")),
    ("atestación", "la atestación ilegible no se dice",
     [('    if att == "no-se-sabe":\n', "    if False:\n")],
     U_("test_atestacion_ilegible_nunca_prueba") + V_("test_atestacion_ilegible_se_dice")),
    ("atestación", "se pregunta la atestación también en push",
     [('    if evento == "pull_request":\n        atestacion =', "    if True:\n        atestacion =")],
     V_("test_en_push_no_consulta_y_dice_que_no_cuenta")),
    ("atestación", "se omite windows-cross al preguntar",
     [('LOCALES = ("build", "ios", "cpp-tests-macos", "windows-cross")', 'LOCALES = ("build", "ios", "cpp-tests-macos")')],
     V_("test_en_pull_request_consulta_las_cuatro_locales")),
    ("atestación", "rc 1 con «vigente» cuenta como vigente",
     [('    if p.returncode == 0 and texto.startswith("vigente"):', '    if texto.startswith("vigente"):')],
     V_("test_no_vigente_y_codigos_de_error")),
    ("atestación", "rc 0 sin «vigente» cuenta como vigente",
     [('    if p.returncode == 0 and texto.startswith("vigente"):', "    if p.returncode == 0:")],
     V_("test_no_vigente_y_codigos_de_error")),
    ("atestación", "lo que no es rc 1 también es no vigente",
     [('    if p.returncode == 1 and texto.startswith("no vigente"):', '    if texto.startswith("no vigente"):')],
     V_("test_la_nota_de_atestacion_distingue_no_vigente_de_ilegible")),
    ("atestación", "el rc 0 vigente se devuelve como no vigente",
     [('        return "vigente"\n    if p.returncode == 1', '        return "no-vigente"\n    if p.returncode == 1')],
     V_("test_atestacion_vigente_en_pull_request_cubre_a_la_celda")),
    ("atestación", "un verificador que no se puede lanzar rompe el veredicto",
     [("    except (OSError, subprocess.SubprocessError):\n        return", "    except FileNotFoundError:\n        return")],
     V_("test_techo_de_la_atestacion_es_no_se_sabe")),
    ("atestación", "el verificador no tiene techo",
     [("stdin=subprocess.DEVNULL, timeout=techo)", "stdin=subprocess.DEVNULL)")],
     V_("test_techo_de_la_atestacion_es_no_se_sabe")),
    ("atestación", "el techo del verificador es de 120 s",
     [("TECHO_ATESTACION = 60", "TECHO_ATESTACION = 120")],
     V_("test_el_techo_por_defecto_es_60_s")),
    # --- contradicción, claves ajenas y rc (AC-074.6, .7)
    ("contradicción", "una no afectada que falló no se nombra",
     [("                contradicciones.append(c)", "                pass")],
     U_("test_celda_no_afectada_que_corrio_y_fallo_es_contradiccion") + V_("test_contradiccion_es_rc_1_y_nombra_la_celda")),
    ("contradicción", "un cancelled de una no afectada es contradicción",
     [('            estado, motivo = "cancelada", "se canceló en este run"',
       '            estado, motivo = "cancelada", "se canceló en este run"\n            if not afectada:\n                contradicciones.append(c)')],
     U_("test_cancelada_no_es_contradiccion")),
    ("contradicción", "no se aclara el lint duplicado",
     [('if c == "cpp-tests" and resultados.get("lints") == "failure":', "if False:")],
     U_("test_contradiccion_de_cpp_tests_con_lint_rojo_aclara_el_duplicado")),
    ("contradicción", "se aclara el lint duplicado aunque lints no falló",
     [(' and resultados.get("lints") == "failure":', ":")],
     U_("test_contradiccion_de_cpp_tests_con_lint_rojo_aclara_el_duplicado")),
    ("contradicción", "la contradicción deja de ser contradicción con el lint rojo",
     [('            if not afectada:\n                contradicciones.append(c)', '            if not afectada and resultados.get("lints") != "failure":\n                contradicciones.append(c)')],
     U_("test_contradiccion_de_cpp_tests_con_lint_rojo_aclara_el_duplicado")),
    ("contradicción", "el rc 1 se da por bloquear y no por contradicción",
     [('return 1 if ev["contradicciones"] else 0', 'return 1 if ev["bloquea"] else 0')],
     V_("test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado", "test_contradiccion_es_rc_1_y_nombra_la_celda")),
    ("contradicción", "la contradicción no sale rc 1",
     [('return 1 if ev["contradicciones"] else 0', "return 0")],
     V_("test_contradiccion_es_rc_1_y_nombra_la_celda")),
    ("contradicción", "el resumen no nombra la celda en rojo",
     [('    if ev["contradicciones"]:', "    if False:")],
     V_("test_contradiccion_es_rc_1_y_nombra_la_celda")),
    ("claves ajenas", "una clave de needs ajena no bloquea",
     [("    for k in ajenas:", "    for k in ():")],
     U_("test_clave_ajena_en_needs_bloquea_y_se_nombra_saneada")),
    ("claves ajenas", "las claves ajenas no se leen de needs",
     [('ajenas = sorted(k for k in doc if k not in CELDAS and k != "changes")', "ajenas = []")],
     V_("test_clave_ajena_bloquea", "test_resultado_hostil_no_inyecta_en_el_resumen")),
    ("rc", "un error propio sale con otro rc",
     [("    return 3\n\n\nif __name__", "    return 1\n\n\nif __name__")],
     V_("test_error_propio_es_rc_3_y_nunca_verde", "test_resumen_imposible_de_escribir_es_rc_3")),
    ("rc", "un needs sin changes se acepta",
     [('    if not isinstance(doc, dict) or not isinstance(doc.get("changes"), dict):', "    if not isinstance(doc, dict):"),
      ('    ch = doc["changes"]', '    ch = doc.get("changes") or {}')],
     V_("test_error_propio_es_rc_3_y_nunca_verde")),
    ("rc", "un NEEDS_JSON que no es JSON se acepta como vacío",
     [('    except (ValueError, RecursionError):\n        raise ErrorPropio("NEEDS_JSON no es JSON")', '    except (ValueError, RecursionError):\n        doc = {"changes": {}}')],
     V_("test_error_propio_es_rc_3_y_nunca_verde")),
    ("rc", "sin subcomando no es rc 2",
     [('    sub = ap.add_subparsers(dest="cmd", required=True)', '    sub = ap.add_subparsers(dest="cmd")')],
     V_("test_subcomando_desconocido_es_rc_2")),
    ("sombra", "el veredicto de bloquear sale rc 1",
     [('return 1 if ev["contradicciones"] else 0', 'return 1 if (ev["contradicciones"] or ev["bloquea"]) else 0')],
     V_("test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado")),
    ("sombra", "el resumen no se imprime por stdout",
     [("    emitir(md)", "    pass")],
     V_("test_todo_verde_habria_pasado_y_rc_0")),
    ("sombra", "habría pasado y habría bloqueado invertidos",
     [('    if ev["bloquea"]:\n        out.append("**Veredicto', '    if not ev["bloquea"]:\n        out.append("**Veredicto')],
     V_("test_todo_verde_habria_pasado_y_rc_0", "test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado")),
    ("sombra", "los pendientes no se nombran",
     [('        if ev["pendientes"]:', "        if False:")],
     V_("test_habria_pasado_nombra_los_pendientes")),
    ("sombra", "el título no dice que es informativo",
     [('"## CI en sombra: veredicto por celda (informativo, no decide)"', '"## Veredicto por celda"')],
     V_("test_todo_verde_habria_pasado_y_rc_0")),
    ("sombra", "el resumen no lleva la columna afectada",
     [('"sí" if f["afectada"] else "no"', '"sí"')],
     V_("test_columna_afectada")),
    ("sombra", "el resumen omite una celda",
     [("    for f in ev[\"celdas\"]:\n        out.append(\"| %s", "    for f in ev[\"celdas\"][:-1]:\n        out.append(\"| %s")],
     V_("test_resumen_con_la_tabla_de_las_ocho")),
    ("sombra", "los bloqueos no se listan",
     [('        out += ["- %s: %s" % (n, m) for n, m in ev["bloqueos"]]', "        pass")],
     V_("test_bloqueo_en_sombra_es_rc_0_y_dice_habria_bloqueado")),
    ("sombra", "el resumen del veredicto no se escribe",
     [("    if a.resumen:\n        agregar(a.resumen, md)", "    if False:\n        agregar(a.resumen, md)")],
     V_("test_todo_verde_habria_pasado_y_rc_0")),
    ("sombra", "el resumen dice la palabra pass",
     [('"**Veredicto: habría pasado.**"', '"**Veredicto: habría pasado (pass).**"')],
     U_("test_nunca_aparece_la_palabra_pass")),
    ("celdas", "el orden de las celdas cambia",
     [('"cpp-tests", "cpp-tests-asan", "cpp-tests-tsan",\n          "build"', '"cpp-tests-asan", "cpp-tests", "cpp-tests-tsan",\n          "build"')],
     U_("test_el_orden_y_las_ocho_celdas") + [C + "test_celdas_igual_a_la_del_filtro_AC_074_1"]),
    ("celdas", "el tope de filas es 101",
     [("TOPE_FILAS = 100", "TOPE_FILAS = 101")],
     S_("test_resumen_con_tope_de_100_filas")),
    ("celdas", "el largo del texto saneado es 5000",
     [("LARGO_TEXTO = 120", "LARGO_TEXTO = 5000")],
     N_("test_una_sola_linea_y_sin_nada_activo", "test_acota_el_largo")),
]


def cargar_tests():
    spec = importlib.util.spec_from_file_location("test_gate_final", TESTS)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def resolver(modulo, corto):
    """«Clase.test» -> nombre completo (los tests llevan el literal AC-074.N al final)."""
    clase, _, nombre = corto.partition(".")
    cls = getattr(modulo, clase, None)
    if cls is None:
        return None
    cand = [n for n in dir(cls) if n == nombre or n.startswith(nombre + "_AC_")]
    return "%s.%s" % (clase, cand[0]) if len(cand) == 1 else None


def verificar_nombres(modulo):
    cortos = sorted({t for m in MUTANTES for t in m[3]})
    mal = [t for t in cortos if resolver(modulo, t) is None]
    for t in cortos:
        if resolver(modulo, t) is None:
            continue
        suite = unittest.defaultTestLoader.loadTestsFromName(resolver(modulo, t), modulo)
        if suite.countTestCases() != 1 or any(isinstance(x, unittest.loader._FailedTest) for x in suite):
            mal.append(t)
    return cortos, mal


def correr(tests, script=SCRIPT, ci=CI):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GATE_FINAL=script, GATE_FINAL_CI=ci, PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, TESTS] + tests
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ErrorDelCorredor("`%s` tardó más de %d s" % (" ".join(cmd[1:]), TIMEOUT))
    return p.returncode, p.stdout + p.stderr


def mutar(tmp, i, mutante, modulo):
    guarda, nombre, sustituciones, cortos = mutante[:4]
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
    if not cortos:
        raise ErrorDelCorredor("mutante «%s»: sin tests que lo cacen" % nombre)
    destino = os.path.join(tmp, "m%03d" % i)
    os.makedirs(destino)
    ruta = os.path.join(destino, os.path.basename(origen))
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(texto)
    tests = [resolver(modulo, t) for t in cortos]
    rc, salida = correr(tests, script=ruta if clave == "script" else SCRIPT, ci=ruta if clave == "ci" else CI)
    cayeron = sorted({m.group(1) for m in re.finditer(r"^(?:FAIL|ERROR): (\w+) \(", salida, re.M)})
    por_corto = {t.split(".")[-1]: t for t in tests}
    caen = [por_corto[c] for c in cayeron if c in por_corto]
    if rc != 0 and not caen:
        caen = ["(rojo sin nombre: %s)" % ", ".join(tests)]
    return caen


def main(argv):
    ap = argparse.ArgumentParser(description="Los mutantes de gate-final.py: cada uno tiene que dar rojo.")
    ap.add_argument("--solo", metavar="TEXTO", help="sólo los mutantes cuyo nombre lleva TEXTO (para iterar; el cierre corre todos)")
    ap.add_argument("--trabajos", type=int, default=4, help="mutantes en paralelo (default 4)")
    a = ap.parse_args(argv)
    mutantes = [m for m in MUTANTES if not a.solo or a.solo in m[1]]
    modulo = cargar_tests()
    cortos, mal = verificar_nombres(modulo)
    if mal:
        print("ERROR del corredor: tests nombrados que no existen: %s" % ", ".join(mal), file=sys.stderr)
        return 2
    tmp = tempfile.mkdtemp(prefix="wma-mutate-gf.")
    try:
        rc, salida = correr([])
        if rc != 0:
            print("ROJO sin mutar:\n%s\nel corredor exige verde antes de mutar" % salida[-3000:], file=sys.stderr)
            return 2
        print("sin mutar: test-gate-final.py verde; %d tests nombrados existen" % len(cortos))
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.trabajos) as ex:
            futuros = [ex.submit(mutar, tmp, i, m, modulo) for i, m in enumerate(mutantes)]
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
        for m, caen in zip(mutantes, resultados):
            print("| %s | %s | %s |" % (m[0], m[1], ", ".join(caen) if caen else "NINGUNO (sobrevivió)"))
            if not caen:
                sobrevivientes.append(m[1])
        print("\n%d mutantes, %d rojos, %d sobrevivieron" % (
            len(mutantes), len(mutantes) - len(sobrevivientes), len(sobrevivientes)))
        for nombre in sobrevivientes:
            print("SOBREVIVIÓ: %s" % nombre, file=sys.stderr)
        return 1 if sobrevivientes else 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
