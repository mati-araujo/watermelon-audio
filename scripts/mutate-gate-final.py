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
VERIFY = os.path.join(AQUI, "verify-attestation.sh")
ARCHIVOS = {"script": SCRIPT, "ci": CI, "verify": VERIFY}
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
def T_(*n): return [T + x for x in n]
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
     [("c.isalnum() or c in permitidos", "c.isalnum() or c in permitidos or c.isprintable()")],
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
     [('        elif r == "success":\n            estado, motivo = "corrida"', '        elif r in ("success", "skipped"):\n            estado, motivo = "corrida"')],
     U_("test_skipped_de_una_afectada_no_es_verde", "test_exigible_que_falta_bloquea")),
    ("estados", "un skipped no afectado no se reconoce",
     [('            if not afectada:\n                estado, motivo = "no-afectada", "el filtro no la afecta; no corrió"', '            if False:\n                estado, motivo = "no-afectada", "el filtro no la afecta; no corrió"')],
     U_("test_solo_prosa_dice_no_afectada")),
    ("estados", "un resultado desconocido se trata como skipped",
     [('        elif r == "skipped":\n            if not afectada:', '        elif r not in ("failure", "cancelled"):\n            if not afectada:')],
     U_("test_resultado_desconocido_o_job_ausente_no_se_sabe")),
    ("estados", "un job ausente figura corrido",
     [('estado, motivo = "no se sabe", "el job no figura en needs"', 'estado, motivo = "corrida", "el job no figura en needs"')],
     U_("test_resultado_desconocido_o_job_ausente_no_se_sabe") + V_("test_job_ausente_no_se_sabe")),
    ("estados", "el motivo de una no afectada no dice que igual corrió",
     [('"el filtro no la afecta; igual corrió por el esquema de hoy"', '"el filtro no la afecta"')],
     U_("test_solo_prosa_dice_no_afectada")),
    ("estados", "el motivo no distingue lo salteado por el esquema de hoy",
     [("                if code_false:", "                if False:")],
     U_("test_skipped_por_code_dice_que_lo_salto_el_esquema_de_hoy")),
    ("estados", "las celdas no corridas no dicen que se desconoce el otro run",
     [('NO_CORRIDA = "otro run: no se sabe"', 'NO_CORRIDA = "no corrió"')],
     U_("test_exigible_que_falta_bloquea", "test_pendible_sin_correr_no_bloquea_pero_se_nombra")),
    # --- lo que `changes` verificó (`atestada-<celda>`) y la atestación vigente (AC-074.6)
    ("atestada", "el skipped que explica la atestación de changes queda sin explicar",
     [('salteada = en_pr and c in SALTEABLES and salidas.get("atestada-" + c) == "true"', "salteada = False")],
     U_("test_skipped_por_la_atestacion_sin_vigente_no_prueba", "test_skipped_por_la_atestacion_con_vigente_esta_atestada")
     + V_("test_atestada_de_punta_a_punta")),
    ("atestada", "el motivo no dice que lo salteó la atestación",
     [('                elif salteada:\n                    prefijo = "el job lo salteó la atestación (esquema de hoy)"', '                elif False:\n                    prefijo = "el job lo salteó la atestación (esquema de hoy)"')],
     U_("test_skipped_por_la_atestacion_sin_vigente_no_prueba")),
    ("atestada", "atestada-* vale en todas las celdas",
     [('en_pr and c in SALTEABLES and salidas', "en_pr and salidas")],
     U_("test_atestada_se_ignora_fuera_de_las_tres_celdas")),
    ("atestada", "atestada-* vale también en push",
     [('salteada = en_pr and c in SALTEABLES', "salteada = c in SALTEABLES")],
     U_("test_atestada_en_push_se_ignora")),
    ("atestada", "atestada-* se lee de cualquier valor",
     [('salidas.get("atestada-" + c) == "true"', 'bool(salidas.get("atestada-" + c))')],
     U_("test_atestada_solo_vale_si_es_true")),
    ("atestada", "el flag de changes quita la corrida a un job en success",
     [('        elif r == "success":\n            estado, motivo = "corrida"', '        elif r == "success" and not salteada:\n            estado, motivo = "corrida"')],
     U_("test_un_success_siempre_corrio_aunque_changes_diga_atestada")),
    ("atestada", "una no afectada skipped por la atestación deja de ser no afectada",
     [('            if not afectada:\n                estado, motivo = "no-afectada", "el filtro no la afecta; no corrió"', '            if not afectada and not salteada:\n                estado, motivo = "no-afectada", "el filtro no la afecta; no corrió"')],
     U_("test_skipped_y_no_afectada_con_atestada_es_no_afectada")),
    ("atestada", "el skipped sin atestación vigente queda atestado",
     [("                if vigente:\n", "                if vigente or salteada:\n")],
     U_("test_skipped_por_la_atestacion_sin_vigente_no_prueba")),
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
     [('"verificar", celda], capture_output=True,\n                           stdin=subprocess.DEVNULL, timeout=techo)', '"verificar", celda], capture_output=True,\n                           stdin=subprocess.DEVNULL)')],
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


# --- ci.yml en sombra (AC-074.1, .6, .7, .8, .12 y .14): cada guarda del workflow, mutada en una copia del YAML ----
SO = "TestCiSombra."
GU = "TestCiGuarda."
LI = "TestCiLints."
WC = "TestCiWindowsCross."
AZ = "TestCiAtestadas."
SA = "TestCiSaltoPorAtestacion."
IO = "TestCiIosMetadata."
GFN = "TestCiGateFinal."
CO = ("      - uses: actions/checkout@{CK}\n"
      "        with:\n          persist-credentials: false\n")


def _checkout_del_yaml():
    # El sha y el tag de actions/checkout salen del propio ci.yml: aquí no se copian.
    m = re.search(r"actions/checkout@([0-9a-f]{40}) # (\S+)", open(CI, encoding="utf-8").read())
    if not m:
        raise ErrorDelCorredor("ci.yml no trae un checkout con sha de 40 hexadecimales y su tag")
    return m.group(1), m.group(2)


def _con_checkout(texto):
    sha, tag = _checkout_del_yaml()
    otro = ("0" if sha[0] != "0" else "1") + sha[1:]
    return texto.replace("{CK_CORTO}", "%s # %s" % (sha[:39], tag)).replace("{CK_OTRO}", "%s # %s" % (otro, tag)).replace("{CK}", "%s # %s" % (sha, tag))


def G_(*n): return [GU + x for x in n]
def L_(*n): return [LI + x for x in n]
def W_(*n): return [WC + x for x in n]
def A_(*n): return [AZ + x for x in n]
def SA_(*n): return [SA + x for x in n]
def F_(*n): return [GFN + x for x in n]
def O_(*n): return [SO + x for x in n]


def ci(guarda, nombre, subs, tests):
    return (guarda, nombre, subs, tests, "ci")


def sin(texto): return (texto, "")


def cmd_paso(nombre, run):
    return "      - name: %s\n        run: %s\n" % (nombre, run)


MUTANTES_CI = [
    # --- A. el paso `celdas` y su guarda
    ci("celdas", "la base que no es un sha pasa",
       [('[[ "$BASE" =~ $HEX ]] || todas guarda "la base no es un sha"', '[[ "$BASE" =~ $HEX ]] || true')],
       G_("test_base_inexistente_vacia_o_rara")),
    ci("celdas", "la cabeza que no es un sha pasa",
       [('[[ "$HEAD" =~ $HEX ]] || todas guarda "la cabeza no es un sha"', '[[ "$HEAD" =~ $HEX ]] || true')],
       G_("test_cabeza_inexistente_o_rara")),
    ci("celdas", "sin merge-base se sigue con la base",
       [('|| todas guarda "base inalcanzable o sin merge-base"', '|| MB="$BASE"')],
       G_("test_base_inexistente_vacia_o_rara", "test_sin_merge_base")),
    ci("celdas", "el diff sale de la base y no del merge-base",
       [('"$MB" "$HEAD" > "$T/rutas"', '"$BASE" "$HEAD" > "$T/rutas"')],
       G_("test_la_base_adelantada_manda_el_merge_base")),
    ci("celdas", "el diff detecta renombres",
       [("--name-only --no-renames -z", "--name-only -z")],
       G_("test_renombrar_el_filtro_tambien_dispara_la_guarda")),
    ci("celdas", "el diff no es -z",
       [('--no-renames -z "$MB"', '--no-renames "$MB"')],
       G_("test_tocar_el_filtro_con_el_filtro_roto_da_todas_sin_ejecutarlo", "test_tocar_gate_final_da_todas_sin_ejecutarlo")),
    ci("celdas", "el diff ignora los borrados",
       [("--name-only --no-renames", "--name-only --diff-filter=AMT --no-renames")],
       G_("test_borrar_el_filtro_dispara_la_guarda")),
    ci("celdas", "un diff ilegible no dispara la guarda",
       [('> "$T/rutas" 2>/dev/null || todas guarda "diff ilegible"', '> "$T/rutas" 2>/dev/null || true')],
       G_("test_un_diff_ilegible_da_todas")),
    ci("celdas", "la guarda no mira el filtro",
       [("              scripts/affected-gates.py|scripts/gate-final.py)", "              scripts/gate-final.py)")],
       G_("test_tocar_el_filtro_con_el_filtro_roto_da_todas_sin_ejecutarlo", "test_el_filtro_que_miente_sobre_si_mismo",
          "test_renombrar_el_filtro_tambien_dispara_la_guarda", "test_borrar_el_filtro_dispara_la_guarda")),
    ci("celdas", "la guarda no mira gate-final",
       [("              scripts/affected-gates.py|scripts/gate-final.py)", "              scripts/affected-gates.py)")],
       G_("test_tocar_gate_final_da_todas_sin_ejecutarlo")),
    ci("celdas", "la guarda no sale con todas",
       [('todas guarda "el diff toca el filtro o su traductor" ;;', 'echo "toca el filtro" ;;')],
       G_("test_tocar_el_filtro_con_el_filtro_roto_da_todas_sin_ejecutarlo", "test_tocar_gate_final_da_todas_sin_ejecutarlo")),
    ci("celdas", "sin directorio temporal se sigue",
       [('|| todas guarda "sin directorio temporal"', "|| true")],
       G_("test_sin_directorio_temporal_da_todas")),
    ci("celdas", "el directorio temporal queda",
       [("          trap 'rm -rf \"$T\"' EXIT\n\n          # Sólo shas", "\n          # Sólo shas")],
       G_("test_no_deja_temporales")),
    ci("celdas", "las ocho en true con release false",
       [('echo "filtro=$1"; echo "release=true"; }', 'echo "filtro=$1"; echo "release=false"; }')],
       G_("test_tocar_gate_final_da_todas_sin_ejecutarlo")),
    ci("celdas", "la guarda no dice cuál fue el filtro",
       [('echo "filtro=$1"; echo "release=true"; }', 'echo "filtro=invalido"; echo "release=true"; }')],
       G_("test_tocar_gate_final_da_todas_sin_ejecutarlo", "test_base_inexistente_vacia_o_rara")),
    ci("celdas", "una de las ocho celdas queda en false",
       [('for c in $CELDAS; do echo "$c=true"; done;', 'for c in $CELDAS; do echo "$c=true"; done | sed "s/^ios=true/ios=false/";')],
       G_("test_tocar_gate_final_da_todas_sin_ejecutarlo")),
    ci("celdas", "la guarda no escribe el resumen",
       [("corren todas las celdas.\\n' \"$1\" \"$2\" >> \"$GITHUB_STEP_SUMMARY\"", "corren todas las celdas.\\n' \"$1\" \"$2\" > /dev/null")],
       G_("test_el_resumen_dice_que_hubo_guarda")),
    ci("celdas", "el evento se lee al revés",
       [('if [ "$EVENTO" = "pull_request" ]; then\n            BASE="${BASE_PR:-}"', 'if [ "$EVENTO" != "pull_request" ]; then\n            BASE="${BASE_PR:-}"')],
       G_("test_un_diff_de_prosa_da_solo_lints", "test_un_push_usa_before_y_sha")),
    ci("celdas", "el filtro no recibe la cabeza",
       [('--base "$BASE" --head "$HEAD" --formato json', '--base "$BASE" --formato json')],
       G_("test_el_rango_sale_de_las_variables_y_no_del_arbol")),
    ci("celdas", "el filtro no pide json",
       [('--head "$HEAD" --formato json', '--head "$HEAD"')],
       G_("test_un_diff_de_prosa_da_solo_lints")),
    ci("celdas", "el rc del filtro se pierde",
       [('2> "$T/filtro.err" || RC=$?', '2> "$T/filtro.err" || RC=0')],
       G_("test_el_filtro_con_rc_distinto_de_cero_da_todas")),
    ci("celdas", "gate-final no recibe el rc del filtro",
       [('--json "$T/filtro.json" --rc "$RC"', '--json "$T/filtro.json" --rc 0')],
       G_("test_el_filtro_con_rc_distinto_de_cero_da_todas")),
    ci("celdas", "un gate-final roto se acepta",
       [('|| todas invalido "gate-final.py no pudo traducir la salida del filtro"', "|| true")],
       G_("test_gate_final_que_sale_distinto_de_cero_da_todas")),
    ci("celdas", "una salida incompleta se acepta",
       [('|| todas invalido "la salida del filtro está incompleta"', "|| true")],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "un valor de filtro inventado se acepta",
       [('|| todas invalido "valor de filtro inválido"', "|| true")],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "una línea fuera del vocabulario se acepta",
       [('                        todas invalido "línea inesperada en la salida del filtro"', "                        true")],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "lints en false se acepta",
       [('[ "$clave" != "lints" ] || todas invalido "lints no puede ser false"', '[ "$clave" != "lints" ] || true')],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "sobran líneas y se acepta",
       [('then todas invalido "sobran líneas en la salida del filtro"; fi', "then true; fi")],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "un filtro sin decidir con celdas en false se acepta",
       [('then todas invalido "filtro sin decidir con celdas en false"; fi', "then true; fi")],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "el filtro se da siempre por decidido",
       [('FILTRO="${linea#filtro=}"', 'FILTRO="decidido"')],
       G_("test_una_salida_que_no_es_el_vocabulario_exacto_da_todas")),
    ci("celdas", "las salidas no llegan a GITHUB_OUTPUT",
       [('cat "$T/salidas.txt" >> "$GITHUB_OUTPUT"', 'cat "$T/salidas.txt" > /dev/null')],
       G_("test_un_diff_de_prosa_da_solo_lints", "test_una_salida_valida_de_gate_final_se_acepta")),
    ci("celdas", "el resumen del filtro no se agrega",
       [('cat "$T/resumen.md" >> "$GITHUB_STEP_SUMMARY"', 'cat "$T/resumen.md" > /dev/null')],
       G_("test_un_diff_de_prosa_da_solo_lints")),
    ci("celdas", "las celdas salen en otro orden",
       [('CELDAS="lints cpp-tests cpp-tests-asan', 'CELDAS="cpp-tests lints cpp-tests-asan')],
       G_("test_tocar_gate_final_da_todas_sin_ejecutarlo", "test_un_diff_de_prosa_da_solo_lints")),
    ci("celdas", "el paso pierde continue-on-error",
       [("        continue-on-error: true\n        timeout-minutes: 3\n        env:\n          EVENTO", "        timeout-minutes: 3\n        env:\n          EVENTO")],
       O_("test_celdas_va_despues_del_filtro_y_no_puede_poner_rojo")),
    ci("celdas", "el paso pierde su techo corto",
       [("        timeout-minutes: 3\n        env:\n          EVENTO", "        env:\n          EVENTO")],
       O_("test_celdas_va_despues_del_filtro_y_no_puede_poner_rojo")),
    ci("celdas", "el paso tiene un techo largo",
       [("        timeout-minutes: 3\n        env:\n          EVENTO", "        timeout-minutes: 30\n        env:\n          EVENTO")],
       O_("test_celdas_va_despues_del_filtro_y_no_puede_poner_rojo")),
    ci("celdas", "el paso va antes del filtro",
       [("      - id: filter\n", "      - id: celdas0\n"), ("      - id: celdas\n", "      - id: filter\n"), ("      - id: celdas0\n", "      - id: celdas\n")],
       O_("test_celdas_va_despues_del_filtro_y_no_puede_poner_rojo", "test_el_filtro_actual_queda_byte_a_byte")),
    ci("celdas", "el evento se interpola en el run",
       [('BASE="${BASE_PR:-}"; HEAD="${HEAD_PR:-}"', 'BASE="${{ github.event.pull_request.base.sha }}"; HEAD="${HEAD_PR:-}"')],
       O_("test_los_datos_del_evento_entran_por_env")),
    ci("celdas", "la base del PR no entra por env",
       [("          BASE_PR: ${{ github.event.pull_request.base.sha }}\n", "")],
       O_("test_los_datos_del_evento_entran_por_env")),
    ci("celdas", "el sha del push no entra por env",
       [("          HEAD_PUSH: ${{ github.sha }}\n", "")],
       O_("test_los_datos_del_evento_entran_por_env")),
    ci("celdas", "el evento no entra por env",
       [("          EVENTO: ${{ github.event_name }}\n          BASE_PR", "          BASE_PR")],
       O_("test_los_datos_del_evento_entran_por_env")),
    ci("celdas", "la salida ios no se publica",
       [("      ios: ${{ steps.celdas.outputs.ios }}\n", "")],
       O_("test_los_outputs_de_changes_son_las_ocho_celdas_filtro_y_release")),
    ci("celdas", "la salida lints no se publica",
       [("      lints: ${{ steps.celdas.outputs.lints }}\n", "")],
       O_("test_los_outputs_de_changes_son_las_ocho_celdas_filtro_y_release")),
    ci("celdas", "la salida release no se publica",
       [("      release: ${{ steps.celdas.outputs.release }}\n", "")],
       O_("test_los_outputs_de_changes_son_las_ocho_celdas_filtro_y_release")),
    ci("celdas", "la salida filtro apunta a otro paso",
       [("      filtro: ${{ steps.celdas.outputs.filtro }}\n", "      filtro: ${{ steps.filter.outputs.filtro }}\n")],
       O_("test_los_outputs_de_changes_son_las_ocho_celdas_filtro_y_release")),
    ci("celdas", "el paso filter cambia un byte",
       [('echo "sin cambios: no hay nada que compilar"', 'echo "sin cambios: no hay nada que compilar."')],
       O_("test_el_filtro_actual_queda_byte_a_byte")),
    ci("celdas", "la salida code apunta a otro paso",
       [("      code: ${{ steps.filter.outputs.code }}\n", "      code: ${{ steps.celdas.outputs.lints }}\n")],
       O_("test_el_filtro_actual_queda_byte_a_byte")),
    # --- H. los siete requeridos
    ci("requeridos", "changes depende de lints",
       [("    timeout-minutes: 5  # peor medido: 0.1 min\n", "    timeout-minutes: 5  # peor medido: 0.1 min\n    needs: lints\n")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "cpp-tests-asan depende también de lints",
       [("(run 43206186559, 5 intentos, 2026-11-12)\n    needs: changes\n    if: needs.changes.outputs.code == 'true'\n    steps:\n      - uses: actions/checkout@{CK}\n        with:\n          persist-credentials: false\n      # Instala SOLO lo que falte.",
         "(run 43206186559, 5 intentos, 2026-11-12)\n    needs: [changes, lints]\n    if: needs.changes.outputs.code == 'true'\n    steps:\n      - uses: actions/checkout@{CK}\n        with:\n          persist-credentials: false\n      # Instala SOLO lo que falte.")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "cpp-tests-macos depende de windows-cross",
       [("MINI-057 D23)\n    needs: changes\n", "MINI-057 D23)\n    needs: [changes, windows-cross]\n")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "build ya no se saltea con la atestación del filtro",
       [("    timeout-minutes: 20  # peor medido: 6.4 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-build != 'true'\n",
         "    timeout-minutes: 20  # peor medido: 6.4 min\n    needs: changes\n")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "ios se saltea con otro if",
       [("    timeout-minutes: 40  # peor medido: 16.6 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-ios != 'true'\n",
         "    timeout-minutes: 40  # peor medido: 16.6 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true' && needs.changes.outputs.ios == 'true'\n")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "cpp-tests-tsan se saltea según una celda",
       [("el peor del MINI sigue siendo 26.6 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true'\n",
         "el peor del MINI sigue siendo 26.6 min\n    needs: changes\n    if: needs.changes.outputs.cpp-tests-tsan == 'true'\n")],
       O_("test_los_siete_requeridos_intactos")),
    ci("requeridos", "cpp-tests depende de gate-final",
       [("en push a master corre --full y ese camino no se midio)\n    needs: changes\n", "en push a master corre --full y ese camino no se midio)\n    needs: [changes, gate-final]\n")],
       O_("test_los_siete_requeridos_intactos")),
    # --- G. seguridad
    ci("seguridad", "el checkout de changes persiste credenciales",
       [("          fetch-depth: 0\n          persist-credentials: false\n", "          fetch-depth: 0\n")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "el checkout de gate-final persiste credenciales",
       [(CO + "\n      - name: Veredicto por celda", "      - uses: actions/checkout@{CK}\n\n      - name: Veredicto por celda")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "el checkout de lints persiste credenciales",
       [("    steps:\n" + CO + "\n      - name: Portabilidad — self-test", "    steps:\n      - uses: actions/checkout@{CK}\n\n      - name: Portabilidad — self-test")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "el checkout de windows-cross persiste credenciales",
       [(CO + "\n      - name: Construir la imagen", "      - uses: actions/checkout@{CK}\n\n      - name: Construir la imagen")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "un checkout con otro sha",
       [("    steps:\n" + CO + "\n      - name: Portabilidad — self-test", "    steps:\n" + CO.replace("{CK}", "{CK_OTRO}") + "\n      - name: Portabilidad — self-test")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "un checkout con un sha que no son 40 hexadecimales",
       [("    steps:\n" + CO + "\n      - name: Portabilidad — self-test", "    steps:\n" + CO.replace("{CK}", "{CK_CORTO}") + "\n      - name: Portabilidad — self-test")],
       O_("test_todo_checkout_con_el_mismo_sha_y_sin_credenciales")),
    ci("seguridad", "lints pide permisos propios",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: write\n")],
       O_("test_ningun_job_nuevo_sube_permisos")),
    ci("seguridad", "gate-final pide permisos propios",
       [("    if: ${{ always() }}\n", "    if: ${{ always() }}\n    permissions:\n      checks: read\n")],
       O_("test_ningun_job_nuevo_sube_permisos")),
    ci("seguridad", "el token de todo el workflow pide escritura",
       [("\npermissions:\n  contents: read\n", "\npermissions:\n  contents: write\n")],
       O_("test_ningun_job_nuevo_sube_permisos")),
    ci("seguridad", "pull_request_target en el disparo",
       [("  pull_request:\n    branches: [master]\n", "  pull_request:\n    branches: [master]\n  pull_request_target:\n    branches: [master]\n")],
       O_("test_ningun_job_nuevo_sube_permisos")),
    # --- B. lints
    ci("lints", "falta el self-test de un lint",
       [(cmd_paso("WmaResult en el cruce JNI — self-test", "python3 scripts/check-jni-results.py --self-test") + "\n", "")],
       L_("test_los_14_de_la_lista_cerrada_con_self_test_antes", "test_lints_contiene_todo_gate_guardrails")),
    ci("lints", "el self-test va después del lint",
       [(cmd_paso("Un lugar por pin — self-test", "python3 scripts/check-dep-pins.py --self-test") + "\n"
         + cmd_paso("Un lugar por pin", "python3 scripts/check-dep-pins.py"),
         cmd_paso("Un lugar por pin", "python3 scripts/check-dep-pins.py") + "\n"
         + cmd_paso("Un lugar por pin — self-test", "python3 scripts/check-dep-pins.py --self-test"))],
       L_("test_los_14_de_la_lista_cerrada_con_self_test_antes")),
    ci("lints", "falta un lint de la lista cerrada",
       [("\n" + cmd_paso("El contrato de ITuner ejerce toda implementación", "python3 scripts/check-ituner-implementations.py"), "")],
       L_("test_los_14_de_la_lista_cerrada_con_self_test_antes", "test_lints_contiene_todo_gate_guardrails")),
    ci("lints", "falta la declaración de lo que no corre en Windows",
       [("\n" + cmd_paso("Lo que no corre en Windows está declarado", "python3 scripts/check-windows-not-run.py"), "")],
       L_("test_lints_contiene_todo_gate_guardrails", "test_los_14_de_la_lista_cerrada_con_self_test_antes")),
    ci("lints", "lints trae de vuelta el guardrail de la UI, que necesita Gradle",
       [("      - name: Clasificador de código nativo (touches-native)\n", cmd_paso("La UI no entra al artefacto publicado — WA-5.5", "bash scripts/check-no-ui-in-library.sh") + "\n      - name: Clasificador de código nativo (touches-native)\n")],
       L_("test_la_excepcion_de_check_no_ui_esta_justificada_y_su_paso_sigue_en_build")),
    ci("build", "build pierde el guardrail de la UI",
       [("      - name: UI guardrail — WA-5.5\n        run: bash scripts/check-no-ui-in-library.sh\n", "")],
       L_("test_la_excepcion_de_check_no_ui_esta_justificada_y_su_paso_sigue_en_build")),
    ci("lints", "falta el diff del artefacto publicado",
       [("\n" + cmd_paso("Diff del artefacto publicado — self-test", "python3 scripts/diff-published-artifact.py --self-test"), "")],
       L_("test_lints_contiene_todo_gate_guardrails", "test_lints_contiene_todo_lint_o_test_de_script_de_cpp_tests")),
    ci("lints", "falta el test del clasificador nativo",
       [("\n" + cmd_paso("Clasificador de código nativo (touches-native)", "bash scripts/test-touches-native.sh"), "")],
       L_("test_lints_contiene_todo_gate_guardrails", "test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "faltan los tests del filtro",
       [("\n" + cmd_paso("Tests del filtro de celdas", "python3 scripts/test-affected-gates.py"), "")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "faltan los tests de gate-final",
       [("\n" + cmd_paso("Tests de gate-final y del YAML en sombra", "python3 scripts/test-gate-final.py"), "")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "falta el verificador de atestaciones",
       [("\n" + cmd_paso("Verificador de atestaciones (tests)", "bash scripts/test-attestation.sh"), "")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints", "test_lints_contiene_todo_lint_o_test_de_script_de_cpp_tests")),
    ci("lints", "faltan los mutantes del filtro",
       [("\n" + cmd_paso("Mutantes del filtro de celdas", "python3 scripts/mutate-affected-gates.py"), "")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "faltan los mutantes de gate-final",
       [("\n" + cmd_paso("Mutantes de gate-final y del YAML en sombra", "python3 scripts/mutate-gate-final.py"), "")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "un test de scripts corre antes que los lints",
       [("\n" + cmd_paso("Tests del filtro de celdas", "python3 scripts/test-affected-gates.py"), ""),
        ("    steps:\n" + CO + "\n      - name: Portabilidad — self-test",
         "    steps:\n" + CO + "\n" + cmd_paso("Tests del filtro de celdas", "python3 scripts/test-affected-gates.py") + "\n      - name: Portabilidad — self-test")],
       L_("test_los_tests_de_scripts_van_despues_de_los_lints")),
    ci("lints", "lints espera a changes",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: ubuntu-latest\n    needs: changes\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "lints se saltea con el if de los demás",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: ubuntu-latest\n    if: needs.changes.outputs.code == 'true'\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "lints no puede poner rojo",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: ubuntu-latest\n    continue-on-error: true\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "un lint con continue-on-error",
       [("      - name: Rate literal — self-test\n", "      - name: Rate literal — self-test\n        continue-on-error: true\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "un lint con if",
       [("      - name: Conteos de CLAUDE.md\n", "      - name: Conteos de CLAUDE.md\n        if: always()\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "un lint con if en la forma de guión",
       [("      - name: Rutas de los docs vigentes\n", "      - if: success()\n        name: Rutas de los docs vigentes\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "lints corre en otro sistema",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: macos-latest\n")],
       L_("test_lints_corre_siempre")),
    ci("lints", "lints pierde su techo medido",
       [("    timeout-minutes: 25  # peor medido: 8.7 min en el runner", "    timeout-minutes: 25  # 8.7 min en el runner")],
       L_("test_lints_corre_siempre")),
    ci("lints", "lints sin timeout",
       [("    timeout-minutes: 25  # peor medido: 8.7 min en el runner (run 48793944082, 2026-12-11); 4.7 min en el contenedor ubuntu:24.04 --cpus 4, sin checkout (2026-12-10)\n", "")],
       L_("test_lints_corre_siempre")),
    ci("lints", "cpp-tests pierde un lint",
       [(cmd_paso("Toda espera cruda en un test esta clasificada", "python3 scripts/check-test-waits.py") + "\n", "")],
       L_("test_los_lints_siguen_tambien_en_cpp_tests")),
    ci("lints", "cpp-tests pierde un self-test",
       [(cmd_paso("Portability guardrail — self-test (WA-0.4)", "bash scripts/check-cpp-portability.sh --self-test") + "\n", "")],
       L_("test_los_lints_siguen_tambien_en_cpp_tests")),
    ci("lints", "cpp-tests pierde el verificador de atestaciones",
       [(cmd_paso("El verificador de atestaciones no da falsos verdes", "bash scripts/test-attestation.sh"), "")],
       L_("test_los_lints_siguen_tambien_en_cpp_tests")),
    ci("lints", "cpp-tests gana un lint que lints no tiene",
       [(cmd_paso("Un lugar por pin — REQ-047", "python3 scripts/check-dep-pins.py"),
         cmd_paso("Un lugar por pin — REQ-047", "python3 scripts/check-dep-pins.py") + "\n" + cmd_paso("Lint nuevo", "python3 scripts/check-nuevo-lint.py"))],
       L_("test_lints_contiene_todo_lint_o_test_de_script_de_cpp_tests")),
    ci("lints", "cpp-tests gana un paso multilínea sin clasificar",
       [(cmd_paso("Un lugar por pin — REQ-047", "python3 scripts/check-dep-pins.py"),
         cmd_paso("Un lugar por pin — REQ-047", "python3 scripts/check-dep-pins.py") + "\n      - name: Paso nuevo\n        run: |\n          echo uno\n          echo dos\n")],
       L_("test_lints_contiene_todo_lint_o_test_de_script_de_cpp_tests")),
    ci("lints", "lints corre la suite",
       [("\n" + cmd_paso("Mutantes de gate-final y del YAML en sombra", "python3 scripts/mutate-gate-final.py"),
         "\n" + cmd_paso("Mutantes de gate-final y del YAML en sombra", "python3 scripts/mutate-gate-final.py") + "\n" + cmd_paso("La suite", "bash scripts/run-cpp-tests.sh"))],
       L_("test_las_excepciones_son_nombradas_y_justificadas")),
    # --- C. windows-cross
    ci("windows-cross", "windows-cross no espera a changes",
       [("  windows-cross:\n    runs-on: ubuntu-latest\n", "  windows-cross:\n    runs-on: ubuntu-latest\n    needs: lints\n"),
        ("    needs: changes\n    if: needs.changes.outputs.code == 'true'\n    steps:\n" + CO + "\n      - name: Construir la imagen",
         "    if: needs.changes.outputs.code == 'true'\n    steps:\n" + CO + "\n      - name: Construir la imagen")],
       W_("test_job_requerido_de_hoy_se_comporta_como_los_demas")),
    ci("windows-cross", "windows-cross siempre corre",
       [("    needs: changes\n    if: needs.changes.outputs.code == 'true'\n    steps:\n" + CO + "\n      - name: Construir la imagen",
         "    needs: changes\n    steps:\n" + CO + "\n      - name: Construir la imagen")],
       W_("test_job_requerido_de_hoy_se_comporta_como_los_demas")),
    ci("windows-cross", "windows-cross con continue-on-error",
       [("  windows-cross:\n    runs-on: ubuntu-latest\n", "  windows-cross:\n    runs-on: ubuntu-latest\n    continue-on-error: true\n")],
       W_("test_job_requerido_de_hoy_se_comporta_como_los_demas")),
    ci("windows-cross", "windows-cross sin techo",
       [("    timeout-minutes: 30  # peor medido: 13.2 min en el runner (run 48793944082, 2026-12-11; 643 s de objetos, ~1.5 min de imagen); 5.2 min el gate adentro en arm64 --cpus 4 (2026-12-10)\n", "")],
       W_("test_job_requerido_de_hoy_se_comporta_como_los_demas")),
    ci("windows-cross", "la imagen no sale de build-image.sh",
       [("bash scripts/windows-cross/build-image.sh >", "docker build -t x . >")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el gate no es windows-cross",
       [("bash scripts/gate.sh --only windows-cross < /dev/null || rc=$?", "bash scripts/gate.sh --only build < /dev/null || rc=$?")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el contenedor sin --init",
       [("docker run --init --rm -i \\\n", "docker run --rm -i \\\n")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el contenedor corre como root",
       [('            --user "$(id -u):$(id -g)" \\\n', "")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el contenedor sin HOME escribible",
       [("            -e HOME=/tmp/home \\\n", "")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el contenedor sin safe.directory",
       [("            -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/src \\\n", "")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro", "test_el_safe_directory_esta_acotado_al_repo")),
    ci("windows-cross", "safe.directory abierto a todo",
       [("-e GIT_CONFIG_VALUE_0=/src", "-e GIT_CONFIG_VALUE_0=*")],
       W_("test_el_safe_directory_esta_acotado_al_repo")),
    ci("windows-cross", "windows-cross interpola datos en el run",
       [('echo "imagen: $TAG"', 'echo "imagen: $TAG ${{ github.head_ref }}"')],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "windows-cross usa una acción nueva",
       [("      - name: Objetos y exports del cruce (informa)\n", "      - uses: docker/setup-buildx-action@" + "a" * 40 + " # v3.0.0\n\n      - name: Objetos y exports del cruce (informa)\n")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el resumen no cuenta los símbolos",
       [("echo \"- símbolos globales T de la DLL (nm -g): no se pudo contar (no hay DLL o nm no contestó)\"", "echo \"- sin dato\"")],
       W_("test_el_resumen_cuenta_objetos_y_exports", "test_lo_que_no_se_puede_contar_se_dice_y_no_se_inventa")),
    ci("windows-cross", "el resumen no cuenta los exports JNI",
       [("echo \"- exports JNI de la DLL (objdump -p): no se pudo contar (no hay DLL o objdump no contestó)\"", "echo \"- sin dato\"")],
       W_("test_el_resumen_cuenta_objetos_y_exports", "test_lo_que_no_se_puede_contar_se_dice_y_no_se_inventa")),
    ci("windows-cross", "el resumen no dice cuando no pudo contar objetos",
       [("echo \"- objetos compilados: no se pudo contar (el log no trae WMA_OBJETOS: el gate no llegó a compilar)\"", "echo \"- objetos: 0\"")],
       W_("test_el_resumen_cuenta_objetos_y_exports", "test_lo_que_no_se_puede_contar_se_dice_y_no_se_inventa")),
    ci("windows-cross", "el resumen no se escribe",
       [("          } >> \"$GITHUB_STEP_SUMMARY\"\n", "          } > /dev/null\n")],
       W_("test_el_resumen_cuenta_objetos_y_exports", "test_lo_que_no_se_puede_contar_se_dice_y_no_se_inventa")),
    ci("windows-cross", "los objetos toman el primer valor",
       [("WMA_OBJETOS=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | tail -n 1)", "WMA_OBJETOS=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | head -n 1)")],
       W_("test_el_resumen_cuenta_objetos_y_exports")),
    ci("windows-cross", "el contenedor no cuenta los objetos",
       [('          if [ "$objetos" -gt 0 ]; then echo "WMA_OBJETOS=$objetos"; fi\n', "")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el contenedor cuenta sólo los .obj",
       [("\\( -name '*.obj' -o -name '*.o' \\)", "-name '*.obj'")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "los símbolos toman el primer valor",
       [("WMA_SIMBOLOS_T=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | tail -n 1)", "WMA_SIMBOLOS_T=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | head -n 1)")],
       W_("test_el_resumen_cuenta_objetos_y_exports")),
    ci("windows-cross", "los exports JNI toman el primer valor",
       [("WMA_EXPORTS_JNI=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | tail -n 1)", "WMA_EXPORTS_JNI=\\([0-9][0-9]*\\)$/\\1/p' \"$log\" | head -n 1)")],
       W_("test_el_resumen_cuenta_objetos_y_exports")),
    ci("windows-cross", "los símbolos se cuentan con la tabla de exports (objdump) y no con nm -g",
       [("\"${WMA_CROSS_PREFIX}nm\" -g \"$dll\" | awk '$2 == \"T\"' | wc -l | tr -d ' '", "\"${WMA_CROSS_PREFIX}objdump\" -p \"$dll\" | grep -c '+base\\[' || true")],
       W_("test_construye_la_imagen_y_corre_el_gate_adentro")),
    ci("windows-cross", "el resumen del cruce sólo se escribe si todo salió bien",
       [("      - name: Objetos y exports del cruce (informa)\n        if: always()\n", "      - name: Objetos y exports del cruce (informa)\n")],
       W_("test_el_resumen_cuenta_objetos_y_exports")),
    # --- D. `changes` verifica la atestación y el job ya atestado queda skipped
    ci("atestadas", "el paso atestadas bloquea a changes",
       [("        name: ¿Ya corrió el gate local? (build, cpp-tests-macos, ios)\n        continue-on-error: true\n", "        name: ¿Ya corrió el gate local? (build, cpp-tests-macos, ios)\n")],
       A_("test_el_paso_va_despues_de_celdas_y_no_puede_poner_rojo")),
    ci("atestadas", "el paso atestadas no tiene techo",
       [("        continue-on-error: true\n        timeout-minutes: 1\n        run: |\n          T=\"$(mktemp -d \"${TMPDIR:-/tmp}/atestadas.XXXXXX\")\"", "        continue-on-error: true\n        run: |\n          T=\"$(mktemp -d \"${TMPDIR:-/tmp}/atestadas.XXXXXX\")\"")],
       A_("test_el_paso_va_despues_de_celdas_y_no_puede_poner_rojo")),
    ci("atestadas", "el paso atestadas tiene un techo largo",
       [("        continue-on-error: true\n        timeout-minutes: 1\n        run: |\n          T=\"$(mktemp -d \"${TMPDIR:-/tmp}/atestadas.XXXXXX\")\"", "        continue-on-error: true\n        timeout-minutes: 30\n        run: |\n          T=\"$(mktemp -d \"${TMPDIR:-/tmp}/atestadas.XXXXXX\")\"")],
       A_("test_el_paso_va_despues_de_celdas_y_no_puede_poner_rojo")),
    ci("atestadas", "el run interpola una expresión",
       [('            echo "atestada-$gate=$valor" >> "$GITHUB_OUTPUT"', '            echo "atestada-$gate=$valor" "${{ github.sha }}" >> "$GITHUB_OUTPUT"')],
       A_("test_el_paso_va_despues_de_celdas_y_no_puede_poner_rojo")),
    ci("atestadas", "el paso va antes que celdas",
       [("      - id: celdas\n        name: Celdas que habría exigido el esquema nuevo (en sombra)\n", "      - id: atestadas0\n        name: x\n        run: echo\n      - id: celdas\n        name: Celdas que habría exigido el esquema nuevo (en sombra)\n")],
       O_("test_celdas_va_despues_del_filtro_y_no_puede_poner_rojo")),
    ci("atestadas", "changes no publica atestada-ios",
       [("      atestada-ios: ${{ steps.atestadas.outputs.atestada-ios }}\n", "")],
       A_("test_changes_publica_las_tres_atestadas")),
    ci("atestadas", "atestada-build apunta a otro paso",
       [("      atestada-build: ${{ steps.atestadas.outputs.atestada-build }}\n", "      atestada-build: ${{ steps.celdas.outputs.atestada-build }}\n")],
       A_("test_changes_publica_las_tres_atestadas")),
    ci("atestadas", "todos los gates comparten un GITHUB_OUTPUT",
       [("if GITHUB_OUTPUT=\"$T/$gate\" bash scripts/verify-attestation.sh \"$gate\" && printf 'valid=true\\n' | cmp -s - \"$T/$gate\"; then", "if GITHUB_OUTPUT=\"$T/salida\" bash scripts/verify-attestation.sh \"$gate\" && printf 'valid=true\\n' | cmp -s - \"$T/salida\"; then")],
       A_("test_valido_es_true", "test_el_valid_true_de_un_gate_no_contamina_a_otro")),
    ci("atestadas", "basta que la salida mencione valid=true",
       [("printf 'valid=true\\n' | cmp -s - \"$T/$gate\"", "grep -q 'valid=true' \"$T/$gate\"")],
       A_("test_invalido_o_raro_es_false")),
    ci("atestadas", "la salida del script no se mira",
       [("&& printf 'valid=true\\n' | cmp -s - \"$T/$gate\"; then", "; then")],
       A_("test_invalido_o_raro_es_false")),
    ci("atestadas", "el rc del script no se mira",
       [("bash scripts/verify-attestation.sh \"$gate\" && printf", "bash scripts/verify-attestation.sh \"$gate\"; printf")],
       A_("test_un_script_caido_o_ausente_es_false")),
    ci("atestadas", "el valor por defecto es true",
       [("            valor=false\n", "            valor=true\n")],
       A_("test_invalido_o_raro_es_false", "test_un_script_caido_o_ausente_es_false")),
    ci("atestadas", "falta un gate en el bucle",
       [("for gate in build cpp-tests-macos ios; do", "for gate in build ios; do")],
       A_("test_valido_es_true")),
    ci("atestadas", "se pregunta siempre por el mismo gate",
       [('bash scripts/verify-attestation.sh "$gate" &&', 'bash scripts/verify-attestation.sh build &&')],
       A_("test_valido_es_true", "test_el_valid_true_de_un_gate_no_contamina_a_otro")),
    ci("atestadas", "el paso fuerza el evento de pull_request",
       [('if GITHUB_OUTPUT="$T/$gate" bash', 'if GITHUB_EVENT_NAME=pull_request GITHUB_OUTPUT="$T/$gate" bash')],
       A_("test_en_push_los_tres_son_false_con_el_script_real")),
    ci("atestadas", "los temporales no se borran",
       [("          trap 'rm -rf \"$T\"' EXIT\n          for gate in", "          for gate in")],
       A_("test_no_deja_temporales")),
    ci("saltos", "cpp-tests-macos no se saltea por la atestación",
       [("needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-cpp-tests-macos != 'true'", "needs.changes.outputs.code == 'true'")],
       SA_("test_el_if_exacto_de_los_tres_jobs") + O_("test_los_siete_requeridos_intactos")),
    ci("saltos", "ios no se saltea por la atestación",
       [("needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-ios != 'true'", "needs.changes.outputs.code == 'true'")],
       SA_("test_el_if_exacto_de_los_tres_jobs") + O_("test_los_siete_requeridos_intactos")),
    ci("saltos", "build no se saltea por la atestación",
       [("needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-build != 'true'", "needs.changes.outputs.code == 'true'")],
       SA_("test_el_if_exacto_de_los_tres_jobs") + O_("test_los_siete_requeridos_intactos")),
    ci("saltos", "ios lee la atestación de build",
       [("atestada-ios != 'true'", "atestada-build != 'true'")],
       SA_("test_el_if_exacto_de_los_tres_jobs") + O_("test_los_siete_requeridos_intactos")),
    ci("saltos", "build se saltea cuando la atestación NO es true",
       [("atestada-build != 'true'", "atestada-build == 'true'")],
       SA_("test_el_if_exacto_de_los_tres_jobs")),
    ci("saltos", "cpp-tests-tsan también se saltea por la atestación",
       [("el peor del MINI sigue siendo 26.6 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true'\n",
         "el peor del MINI sigue siendo 26.6 min\n    needs: changes\n    if: needs.changes.outputs.code == 'true' && needs.changes.outputs.atestada-build != 'true'\n")],
       SA_("test_los_otros_jobs_no_llevan_atestada")),
    ci("saltos", "un paso vuelve a leer steps.attest",
       [("      - name: UI guardrail — WA-5.5\n        run: bash scripts/check-no-ui-in-library.sh\n", "      - name: UI guardrail — WA-5.5\n        if: steps.attest.outputs.valid != 'true'\n        run: bash scripts/check-no-ui-in-library.sh\n")],
       SA_("test_sale_el_esquema_viejo")),
    ci("saltos", "un job vuelve a publicar atestado_viejo",
       [("needs.changes.outputs.atestada-build != 'true'\n    steps:", "needs.changes.outputs.atestada-build != 'true'\n    outputs:\n      atestado_viejo: x\n    steps:")],
       SA_("test_sale_el_esquema_viejo")),
    ci("saltos", "el XCFramework corre también en el PR",
       [("      - name: Assemble XCFramework — WA-4.1\n        if: github.event_name != 'pull_request'\n", "      - name: Assemble XCFramework — WA-4.1\n")],
       SA_("test_los_pasos_con_otro_if_lo_conservan")),
    ("verificador", 'el saneo deja pasar saltos de línea y no ASCII',
     [('s = "".join(c if " " <= c <= "~" else "?" for c in str(valor))', 's = str(valor)')],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_rechazada', 'TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'el saneo no rompe `##[`',
     [('    s = re.sub(r"##+\\[", lambda m: " ".join(m.group()), s)\n', '')],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_rechazada', 'TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'el saneo no rompe `::`',
     [('    s = re.sub(r"::+", lambda m: " ".join(m.group()), s)\n', '')],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_rechazada', 'TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'el saneo no recorta',
     [('    return s if len(s) <= largo else s[:largo - 3] + "..."', '    return s')],
     ['TestCiVerificadorEnvenenado.test_el_digest_ajeno_que_se_imprime_va_acotado'], "verify"),
    ("verificador", 'el rechazo imprime el mensaje crudo',
     [('print(f"  RECHAZADA: {san(msg, 200)}")', 'print(f"  RECHAZADA: {msg}")')],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_rechazada', 'TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'el digest atestado se imprime crudo',
     [('print(f"    atestado : {san(claimed)}")', 'print(f"    atestado : {claimed}")')],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_rechazada'], "verify"),
    ("verificador", 'los segundos se imprimen crudos',
     [("{san(entry.get('seconds'))}s en local", "{entry.get('seconds')}s en local")],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'la fecha se imprime cruda',
     [("creada  {san(att.get('created_utc'))}", "creada  {att.get('created_utc')}")],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'el head se imprime crudo',
     [("{san(str(att.get('head'))[:8])}", "{str(att.get('head'))[:8]}")],
     ['TestCiVerificadorEnvenenado.test_campos_envenenados_en_una_atestacion_valida'], "verify"),
    ("verificador", 'un JSON de otro tipo da traceback',
     [('except Exception as exc:  # un JSON hostil', 'except ZeroDivisionError as exc:  # un JSON hostil')],
     ['TestCiVerificadorEnvenenado.test_json_de_otro_tipo_rechaza_sin_traceback'], "verify"),
    ("verificador", 'el gate y el evento salen crudos',
     [("tr -c 'A-Za-z0-9 ._=,/-' '?'", 'cat')],
     ['TestCiVerificadorEnvenenado.test_gate_y_evento_hostiles'], "verify"),
    ("verificador", 'el gate hostil no se recorta',
     [('| cut -c1-120; }', '; }')],
     ['TestCiVerificadorEnvenenado.test_gate_y_evento_largos_van_acotados'], "verify"),
    ("verificador", 'el saneo acepta menos y rechaza distinto (una atestación sana)',
     [('    if att.get("schema") != int(schema):', '    if att.get("schema") != int(schema) + 1:')],
     ['TestCiVerificadorEnvenenado.test_una_atestacion_sana_sigue_valida'], "verify"),
    ci("filtro", "el filtro vuelve a la tubería printf | grep -q",
       [("grep -qvE '(\\.md$|^docs/|^\\.gitignore$|^LICENSE$)' <<< \"$CHANGED\"", "printf '%s\\n' \"$CHANGED\" | grep -qvE '(\\.md$|^docs/|^\\.gitignore$|^LICENSE$)'")],
       ["TestCiFiltroNombresHostiles.test_una_lista_enorme_de_codigo_da_code_true"]),
    ci("filtro", 'el filtro vuelve a imprimir los nombres crudos',
       [('          printf \'%s\\n\' "$CHANGED" | sed -e \'s/##\\[/# #[/g\' -e \'s/^/> /\'\n', '          echo "$CHANGED"\n')],
       ['TestCiFiltroNombresHostiles.test_los_nombres_de_archivo_no_son_comandos']),
    ci("filtro", 'el filtro no rompe `##[`',
       [("sed -e 's/##\\[/# #[/g' -e 's/^/> /'", "sed -e 's/^/> /'")],
       ['TestCiFiltroNombresHostiles.test_los_nombres_de_archivo_no_son_comandos']),
    ci("filtro", 'el filtro no prefija las líneas',
       [("sed -e 's/##\\[/# #[/g' -e 's/^/> /'", "sed -e 's/##\\[/# #[/g'")],
       ['TestCiFiltroNombresHostiles.test_los_nombres_de_archivo_no_son_comandos']),
    ci("filtro", 'el paso atestadas suma más que el job',
       [('        continue-on-error: true\n        timeout-minutes: 1\n        run: |\n          T=', '        continue-on-error: true\n        timeout-minutes: 4\n        run: |\n          T=')],
       A_("test_los_techos_de_los_pasos_de_changes_caben_en_el_del_job")),
    # --- windows-cross: el script entra por stdin y tiene que llegar a su final
    ci("windows-cross-stdin", "el gate lee el script del contenedor (sin < /dev/null)",
       [("bash scripts/gate.sh --only windows-cross < /dev/null || rc=$?", "bash scripts/gate.sh --only windows-cross || rc=$?")],
       W_("test_el_gate_no_lee_el_script_del_contenedor")),
    ci("windows-cross-stdin", "el paso no exige la línea final del contenedor",
       [("          if ! grep -qx 'WMA_RC=[0-9][0-9]*' \"$RUNNER_TEMP/cruce.log\"; then", "          if false; then")],
       W_("test_un_contenedor_que_no_llega_al_final_es_rojo")),
    ci("windows-cross-stdin", "el contenedor no imprime la línea final",
       [('          echo "WMA_RC=$rc"\n', "")],
       W_("test_el_gate_no_lee_el_script_del_contenedor", "test_un_contenedor_que_no_llega_al_final_es_rojo")),
    ci("windows-cross-stdin", "sin línea final el rc de docker se pierde",
       [("            [ \"$rc\" -ne 0 ] || rc=1\n", "            rc=1\n")],
       W_("test_un_contenedor_que_no_llega_al_final_es_rojo")),

    # --- -I: un scripts/glob.py o json.py del PR no tapa la stdlib de lo que decide o informa
    ci("aislamiento", "el filtro corre sin -I",
       [('python3 -I scripts/affected-gates.py --base', 'python3 scripts/affected-gates.py --base')],
       G_("test_un_glob_o_json_agregado_por_el_pr_no_tapa_la_stdlib_del_filtro")),
    ("aislamiento", "gate-final lanza el verificador sin -I",
     [('[sys.executable, "-I", script, "verificar", celda]', '[sys.executable, script, "verificar", celda]')],
     V_("test_el_verificador_corre_aislado_y_un_modulo_vecino_no_tapa_la_stdlib")),
    ci("aislamiento", "la traducción del filtro corre sin -I",
       [('python3 -I scripts/gate-final.py salidas', 'python3 scripts/gate-final.py salidas')],
       G_("test_un_glob_o_json_agregado_por_el_pr_no_tapa_la_stdlib_del_filtro")),
    ci("aislamiento", "el veredicto corre sin -I",
       [('python3 -I scripts/gate-final.py veredicto', 'python3 scripts/gate-final.py veredicto')],
       F_("test_el_veredicto_recibe_needs_y_evento_por_env")),

    # --- E. iosMain compartido
    ci("iosMain", "el paso de iosMain se pierde",
       [("      - name: Compile the shared iosMain source set — AC-074.12\n        run: ./gradlew :audio:compileIosMainKotlinMetadata\n", "")],
       [IO + "test_compila_el_source_set_compartido_de_ios"]),
    ci("iosMain", "el paso de iosMain vuelve a depender de steps.attest",
       [("      - name: Compile the shared iosMain source set — AC-074.12\n", "      - name: Compile the shared iosMain source set — AC-074.12\n        if: steps.attest.outputs.valid != 'true'\n")],
       [IO + "test_compila_el_source_set_compartido_de_ios"]),
    ci("iosMain", "el paso de iosMain compila otra task",
       [("./gradlew :audio:compileIosMainKotlinMetadata", "./gradlew :audio:compileKotlinMetadata")],
       [IO + "test_compila_el_source_set_compartido_de_ios"]),
    ci("iosMain", "el paso de iosMain no cita su AC",
       [("      # AC-074.12 — el source set COMPARTIDO", "      # el source set COMPARTIDO"), ("— AC-074.12\n        run", "\n        run")],
       [IO + "test_compila_el_source_set_compartido_de_ios"]),
    ci("iosMain", "la task de iosMain va en el job build",
       [("        run: ./gradlew :audio:compileKotlinIosArm64 :audio:compileKotlinIosSimulatorArm64\n", "        run: ./gradlew :audio:compileKotlinIosArm64\n")],
       [IO + "test_compila_el_source_set_compartido_de_ios"]),
    # --- F. gate-final
    ci("gate-final", "gate-final no espera a lints",
       [("needs: [changes, lints, cpp-tests,", "needs: [changes, cpp-tests,")],
       F_("test_needs_es_exactamente_el_resto_de_los_jobs")),
    ci("gate-final", "gate-final no espera a windows-cross",
       [("cpp-tests-tsan, build, windows-cross, cpp-tests-macos, ios]", "cpp-tests-tsan, build, cpp-tests-macos, ios]")],
       F_("test_needs_es_exactamente_el_resto_de_los_jobs")),
    ci("gate-final", "gate-final espera a un job que no existe",
       [("cpp-tests-macos, ios]\n    if: ${{ always() }}", "cpp-tests-macos, ios, otro]\n    if: ${{ always() }}")],
       F_("test_needs_es_exactamente_el_resto_de_los_jobs")),
    ci("gate-final", "gate-final se saltea si algo falla",
       [("    if: ${{ always() }}\n", "")],
       F_("test_corre_siempre_y_con_checkout")),
    ci("gate-final", "gate-final se saltea con cancelación",
       [("    if: ${{ always() }}\n", "    if: ${{ success() }}\n")],
       F_("test_corre_siempre_y_con_checkout")),
    ci("gate-final", "gate-final sin checkout",
       [(CO + "\n      - name: Veredicto por celda (en sombra, informa y no bloquea)", "\n      - name: Veredicto por celda (en sombra, informa y no bloquea)")],
       F_("test_corre_siempre_y_con_checkout", "test_el_veredicto_recibe_needs_y_evento_por_env")),
    ci("gate-final", "gate-final no recibe needs",
       [("          NEEDS_JSON: ${{ toJSON(needs) }}\n", "")],
       F_("test_el_veredicto_recibe_needs_y_evento_por_env")),
    ci("gate-final", "gate-final no recibe el evento",
       [("          EVENTO: ${{ github.event_name }}\n        run: python3 -I scripts/gate-final.py veredicto", "        run: python3 -I scripts/gate-final.py veredicto")],
       F_("test_el_veredicto_recibe_needs_y_evento_por_env")),
    ci("gate-final", "gate-final interpola needs en el run",
       [('run: python3 -I scripts/gate-final.py veredicto --resumen "$GITHUB_STEP_SUMMARY"', 'run: NEEDS_JSON=\'${{ toJSON(needs) }}\' python3 -I scripts/gate-final.py veredicto --resumen "$GITHUB_STEP_SUMMARY"')],
       F_("test_el_veredicto_recibe_needs_y_evento_por_env")),
    ci("gate-final", "gate-final no escribe el resumen del run",
       [('python3 -I scripts/gate-final.py veredicto --resumen "$GITHUB_STEP_SUMMARY"', "python3 -I scripts/gate-final.py veredicto")],
       F_("test_el_veredicto_recibe_needs_y_evento_por_env")),
    ci("gate-final", "gate-final no puede quedar rojo por un paso en sombra",
       [("    needs: [changes, lints,", "    continue-on-error: true\n    needs: [changes, lints,")],
       F_("test_corre_siempre_y_con_checkout")),
    ci("gate-final", "una celda sin job",
       [("  windows-cross:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30", "  windows-cruce:\n    runs-on: ubuntu-latest\n    timeout-minutes: 30"),
        ("cpp-tests-tsan, build, windows-cross, cpp-tests-macos, ios]", "cpp-tests-tsan, build, windows-cruce, cpp-tests-macos, ios]")],
       F_("test_las_celdas_coinciden_con_las_claves_de_job")),
    ci("gate-final", "un job que no es celda ni changes ni gate-final",
       [("  lints:\n    runs-on: ubuntu-latest\n", "  lints:\n    runs-on: ubuntu-latest\n    outputs: {}\n"),
        ("\n  # REQ-074 (en sombra): la celda `lints`", "\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n\n  # REQ-074 (en sombra): la celda `lints`")],
       F_("test_las_celdas_coinciden_con_las_claves_de_job", "test_needs_es_exactamente_el_resto_de_los_jobs")),
]
MUTANTES += MUTANTES_CI

# --- el PR de release informa «probada para un release» (AC-074.10): informa y no bloquea
RE = "TestVeredictoRelease."


def R_(*n): return [RE + x for x in n]


MUTANTES_RELEASE = [
    ("release", "informa también sin release=true",
     [('    if salidas.get("filtro") == "decidido" and salidas.get("release") == "true":', "    if True:")],
     R_("test_sin_release_o_sin_filtro_decidido_no_llama_a_la_funcion")),
    ("release", "informa también con el filtro sin decidir",
     [('    if salidas.get("filtro") == "decidido" and salidas.get("release") == "true":', '    if salidas.get("release") == "true":')],
     R_("test_sin_release_o_sin_filtro_decidido_no_llama_a_la_funcion")),
    ("release", "nunca informa",
     [('    if salidas.get("filtro") == "decidido" and salidas.get("release") == "true":', "    if False:")],
     R_("test_en_un_release_decidido_informa_con_la_funcion_y_sigue_en_sombra",
        "test_en_push_tambien_informa")),
    ("release", "un NO de la función cambia el rc del veredicto",
     [('    return 1 if ev["contradicciones"] else 0', '    return 1 if ev["contradicciones"] or "| NO |" in md else 0')],
     R_("test_el_rc_no_cambia_con_lo_que_diga_la_funcion")),
    ("release", "no le pasa los jobs del PR a la función",
     [('json.dump({"jobs": {c: r for c, r in resultados.items() if c in CELDAS}}, f)', 'json.dump({"jobs": {}}, f)')],
     R_("test_le_pasa_a_la_funcion_los_resultados_de_los_jobs_del_pr")),
    ("release", "una salida truncada se lee como las ocho probadas",
     [('    if [f[0] for f in filas] != list(CELDAS) or any(len(f) != 5 or f[1] not in ("ok", "no") for f in filas):', "    if False:")],
     R_("test_si_la_funcion_no_se_puede_leer_lo_dice_y_no_inventa_un_veredicto")),
    ("release", "un rc de uso de la función se toma por veredicto",
     [("    if p.returncode not in (0, 1):", "    if False:")],
     R_("test_si_la_funcion_no_se_puede_leer_lo_dice_y_no_inventa_un_veredicto")),
    ("release", "el motivo de la función llega sin sanear",
     [('sanear_texto(f, 60), sanear_texto(m)) for c, ok, f, m in r]', 'f, m) for c, ok, f, m in r]')],
     R_("test_lo_ajeno_se_sanea_en_el_resumen")),
    ("release", "un `::` al inicio de línea sobrevive al saneo",
     [('    return re.sub(r":{2,}", ":", sanear(valor, largo, PERMITIDOS_TEXTO))', "    return sanear(valor, largo, PERMITIDOS_TEXTO)")],
     R_("test_lo_ajeno_se_sanea_en_el_resumen")),
    ("release", "el saneo del motivo come la puntuación legible",
     [("PERMITIDOS_TEXTO = PERMITIDOS + \":;()'\"", "PERMITIDOS_TEXTO = PERMITIDOS")],
     R_("test_el_motivo_conserva_la_puntuacion_legible")),
]
MUTANTES += MUTANTES_RELEASE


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


def correr(tests, script=SCRIPT, ci=CI, verify=VERIFY):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GATE_FINAL=script, GATE_FINAL_CI=ci, GATE_VERIFY=verify, PYTHONDONTWRITEBYTECODE="1")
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
        ancla, reemplazo = _con_checkout(ancla), _con_checkout(reemplazo)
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
    rc, salida = correr(tests, script=ruta if clave == "script" else SCRIPT, ci=ruta if clave == "ci" else CI,
                        verify=ruta if clave == "verify" else VERIFY)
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
