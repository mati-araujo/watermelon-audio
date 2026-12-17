#!/usr/bin/env python3
# ============================================================================
# Los mutantes de gate.sh, build-harness.sh, del `device` de Gradle y de lo que gate-attestation.py hace
# visible en gate.sh (REQ-074 S2: AC-074.2, .4, .5, .8 y .12).
#
#   python3 scripts/mutate-gate.py [--solo TEXTO]... [--lista]
#     --solo: sólo los mutantes cuya guarda o nombre contiene TEXTO (para iterar; la corrida entera no lo usa)
#
# Copia los archivos bajo prueba a un tmpdir por mutante, aplica UNA sustitución textual y corre sólo
# los tests de scripts/test-gate-stubs.py que deben cazarla (GATE_STUBS_FUENTE apunta a la copia):
# alguno tiene que dar rojo. Antes de mutar corre esos tests sin mutar y exige verde (y que cada nombre
# exista, para que un nombre mal escrito no cuente como «cae»).
#   - si el ancla no está en el archivo: ERROR del corredor (rc 2), no «sobrevivió»
#   - si un mutante sobrevive: lo nombra y sale rc 1
# Sólo stdlib; no toca el repo. Cada caso del test corre un gate entero en stubs: tarda minutos.
# ============================================================================
import concurrent.futures
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(AQUI)
TEST = os.path.join(AQUI, "test-gate-stubs.py")
GATE, HARNESS, KTS = "scripts/gate.sh", "scripts/build-harness.sh", "audio/build.gradle.kts"
ATT = "scripts/gate-attestation.py"
RUN, TGA = "scripts/run-cpp-tests.sh", "scripts/test-gate-attestation.py"
# El valor del pin sale del archivo de pins, no de un literal: este archivo también lo vigila check-dep-pins.py.
with open(os.path.join(REPO, ".github/toolchain-pins.json"), encoding="utf-8") as _f:
    PIN_MINGW = json.load(_f)["mingw_w64_gcc"]
TIMEOUT = 1500
TRABAJADORES = 3

VERDE = "TestCorridaVerde."
SIM = "TestSimuladorPropio."
AUD = "TestAuditoria."
ARBOL = "TestArbolLimpio."
HARN = "TestBuildHarness."
EST = "TestEstaticos."
AFE = "TestAfectados."
CMP = "TestCorridaCompleta."
SUI = "TestSuiteMacos."
ESD = "TestEstado."
USO = "TestUso."
RES = "TestResolver."
RUNC = "TestRunCppTests."
CHK = "TestChequeoReal."
ESP = "TestEspera."
REV = "TestCierreDeRevision."
WAT = "TestWatchers."
PER = "TestTrazaPerdida."


class ErrorDelCorredor(Exception):
    pass


# (guarda, mutante, archivo, [(ancla, reemplazo)], [tests que lo cazan])
MUTANTES = [
    ("sin `shutdown all` (AC-074.12)", "`shutdown all` de vuelta", GATE,
     [("    if [ \"$c\" = ios ]; then sim_orphans; fi\n", "    if [ \"$c\" = ios ]; then sim_orphans; xcrun simctl shutdown all >/dev/null 2>&1; fi\n")],
     [EST + "test_gate_y_harness_no_apagan_ni_matan_simuladores_ajenos_AC_074_12",
      SIM + "test_en_rojo_el_propio_no_existe_AC_074_12"]),
    ("sin `killall` del servicio (AC-074.12)", "`killall` de vuelta en el reintento", GATE,
     [("    delete_own_sim\n    if ! new_simulator; then",
       "    delete_own_sim\n    killall -9 com.apple.CoreSimulator.CoreSimulatorService\n    if ! new_simulator; then")],
     [EST + "test_gate_y_harness_no_apagan_ni_matan_simuladores_ajenos_AC_074_12",
      SIM + "test_reintento_con_simulador_nuevo_AC_074_12"]),
    ("el propio se borra en rojo (AC-074.12)", "sin borrado en rojo", GATE,
     [('    delete_own_sim\n    rm -f "$STEP_FILE" "$RESULTS"', '    [ "$rc" -eq 0 ] && delete_own_sim\n    rm -f "$STEP_FILE" "$RESULTS"')],
     [SIM + "test_en_rojo_el_propio_no_existe_AC_074_12"]),
    ("el propio se borra con señal (AC-074.12)", "sin borrado con señal", GATE,
     [('    exit "$2"\n}', '    trap - EXIT\n    exit "$2"\n}')],
     [SIM + "test_term_a_mitad_de_un_paso_AC_074_12"]),
    ("el propio se borra con el techo global (AC-074.12)", "watcher global con `kill -9`", GATE,
     [('kill -TERM "$gate" 2>/dev/null\n', 'kill -9 "$gate" 2>/dev/null\n')],
     [SIM + "test_timeout_global_limpia_y_sale_distinto_de_cero_AC_074_12"]),
    ("los pasos corren en segundo plano con wait (D46)", "paso en primer plano: el trap espera al paso", GATE,
     [('    else\n        "$@" > "$log" 2>&1 &\n    fi\n    pid=$!\n    PASO_PID="$pid"\n    esperar_pid "$pid"; rc=$?',
       '    else\n        "$@" > "$log" 2>&1\n    fi\n    rc=$?')],
     [SIM + "test_term_a_mitad_de_un_paso_comun_AC_074_12"]),
    ("el UDID llega a Gradle (AC-074.12)", "UDID sin pasar a Gradle", GATE,
     [('sim_test_cmd() { ./gradlew :audio:iosSimulatorArm64Test "-Pwma.simulatorUdid=$SIM_UDID"; }',
       "sim_test_cmd() { ./gradlew :audio:iosSimulatorArm64Test; }")],
     [VERDE + "test_el_udid_llega_a_gradle_y_al_harness_AC_074_12"]),
    ("el UDID llega al harness (AC-074.12)", "UDID sin pasar al harness", GATE,
     [('harness_cmd()  { WMA_SIMULATOR_UDID="$SIM_UDID" bash scripts/build-harness.sh --ios-only; }',
       "harness_cmd()  { bash scripts/build-harness.sh --ios-only; }")],
     [VERDE + "test_el_udid_llega_a_gradle_y_al_harness_AC_074_12"]),
    ("el reintento usa un simulador nuevo (AC-074.12)", "reintento sobre el mismo simulador", GATE,
     [("    delete_own_sim\n    if ! new_simulator; then", "    if false; then")],
     [SIM + "test_reintento_con_simulador_nuevo_AC_074_12"]),
    ("el timeout dice su techo (D46)", "el mensaje de timeout vuelve a decir el de simctl", GATE,
     [("(venció el timeout de %ss)\\n' \"$STEP_LIMIT\"", "(venció el timeout de %ss)\\n' \"$SIMCTL_TIMEOUT\"")],
     [SIM + "test_el_timeout_de_un_paso_dice_su_propio_techo"]),
    ("CoreSimulator colgado da el comando manual (AC-074.12)", "el mensaje sin el comando", GATE,
     [("    killall -9 com.apple.CoreSimulator.CoreSimulatorService\n", "    reinicia CoreSimulator\n")],
     [SIM + "test_coresimulator_colgado_es_rojo_con_el_comando_manual_AC_074_12"]),
    ("un huérfano se nombra y no se borra (D46)", "el huérfano se borra", GATE,
     [("        found=1\n", '        found=1\n        simctl delete "$udid" >/dev/null 2>&1\n')],
     [SIM + "test_un_huerfano_se_nombra_con_su_comando_y_no_se_borra_AC_074_12"]),
    ("el harness usa el UDID propio (AC-074.12)", "harness que cae al primer encendido fuera del CI", HARNESS,
     [('elif [[ "${CI:-}" == "true" ]]; then', "else")],
     [HARN + "test_sin_udid_fuera_del_ci_no_toma_ninguno_y_lo_dice_AC_074_12"]),
    ("el harness exige su simulador encendido (D47)", "UDID apagado no es rojo", HARNESS,
     [("        exit 1\n    fi\nelif [[", '        device=""\n    fi\nelif [[')],
     [HARN + "test_con_udid_apagado_es_rojo_AC_074_12"]),
    ("la celda ios compila iosMain (AC-074.12)", "sin el paso de iosMain", GATE,
     [("    step ios compile-iosmain      ./gradlew :audio:compileIosMainKotlinMetadata || return 1\n", "")],
     [VERDE + "test_la_celda_ios_compila_el_source_set_compartido_AC_074_12"]),
    ("todo rc != 0 de la auditoría es rojo (D34)", "auditoría que sólo mira rc 1", GATE,
     [('run_audit() { python3 scripts/affected-gates.py --auditar "$@"; }',
       'run_audit() { python3 scripts/affected-gates.py --auditar "$@"; [ "$?" -ne 1 ]; }')],
     [AUD + "test_un_rc_de_la_auditoria_distinto_de_cero_pone_roja_la_celda_AC_074_2"]),
    ("la auditoría de cpp-tests-macos recibe la traza (D39)", "auditoría sin traza", GATE,
     [(' --traza "$TRAZA_DIR/suite.traza"', "")],
     [VERDE + "test_la_suite_corre_una_vez_y_su_traza_es_la_que_se_audita_AC_074_2"]),
    ("la suite no corre dos veces (D39)", "la suite corre otra vez, sin traza", GATE,
     [("    step cpp-tests-macos audit    run_audit",
       "    step cpp-tests-macos suite2   bash scripts/run-cpp-tests.sh || return 1\n    step cpp-tests-macos audit    run_audit")],
     [VERDE + "test_la_suite_corre_una_vez_y_su_traza_es_la_que_se_audita_AC_074_2"]),
    ("cada celda se audita al correr ella (AC-074.2)", "la celda windows-cross sin auditar", GATE,
     [("    step windows-cross audit      run_audit windows-cross || return 1\n", "")],
     [VERDE + "test_cada_celda_se_audita_al_correr_AC_074_2", AUD + "test_cada_celda_se_audita_tambien_con_only_AC_074_2"]),
    ("skip-worktree y assume-unchanged son árbol sucio (D48)", "skip-worktree ignorado", GATE,
     [("hidden_changes() {\n    git ls-files -v | awk '/^[a-zS] / { print \"  \" $0 }'\n}", "hidden_changes() {\n    :\n}")],
     [ARBOL + "test_skip_worktree_y_assume_unchanged_no_atestan_antes_de_correr_AC_074_12"]),
    ("el re-chequeo mira también lo oculto (D48)", "skip-worktree ignorado en el re-chequeo", GATE,
     [('HIDDEN="$(hidden_changes)"\n', 'HIDDEN=""\n')],
     [ARBOL + "test_skip_worktree_a_mitad_de_la_corrida_no_atesta_AC_074_12"]),
    ("Gradle toma el device de una propiedad (AC-074.12)", "la propiedad no llega al device", KTS,
     [("        device.set(udid)\n", "")],
     [EST + "test_gradle_toma_el_device_de_una_propiedad_AC_074_12"]),

    # --- la atestación por celda (AC-074.3 a .5 y .8) ---
    ("una celda roja no frena a las demás (D42)", "una roja corta a las demás", GATE,
     [('            correr|correr-sin-atestar) run_cell "$c" ;;', '            correr|correr-sin-atestar) [ "$RC" -eq 0 ] && run_cell "$c" ;;')],
     [AFE + "test_una_roja_da_rc_distinto_de_cero_y_las_otras_se_atestan_AC_074_4",
      AFE + "test_guardrails_rojos_atestan_las_verdes_y_dejan_los_campos_viejos_AC_074_4"]),
    ("una celda roja da rc distinto de 0 (AC-074.4)", "la celda roja no cambia el rc", GATE,
     [("        printf '%s\\trojo\\n' \"$c\" >> \"$CELDAS_FILE\"\n        RC=1\n", "        printf '%s\\trojo\\n' \"$c\" >> \"$CELDAS_FILE\"\n")],
     [AFE + "test_una_roja_da_rc_distinto_de_cero_y_las_otras_se_atestan_AC_074_4"]),
    ("una celda roja borra su entrada (D42)", "celda roja que conserva su entrada", GATE,
     [("            rojo)  printf '\"%s\":{\"resultado\":\"rojo\"}' \"$c\" ;;", "            rojo)  printf '\"%s\":{\"resultado\":\"no-corrida\"}' \"$c\" ;;")],
     [AFE + "test_una_roja_borra_su_entrada_previa_y_deja_los_campos_viejos_AC_074_4"]),
    ("lo que no corrió no se atesta (D36)", "campos viejos y entradas por una corrida parcial que declara verdes las no corridas", GATE,
     [("            *)     printf '\"%s\":{\"resultado\":\"no-corrida\"}' \"$c\" ;;",
       "            *)     printf '\"%s\":{\"resultado\":\"verde\",\"segundos\":1,\"versiones\":%s}' \"$c\" \"$(cat \"$WORK_DIR/versiones.json\")\" ;;")],
     [AFE + "test_una_rama_que_solo_toca_harness_corre_guardrails_build_e_ios_AC_074_4"]),
    ("los campos viejos sólo con guardrails verdes (D36)", "guardrails rojos declarados verdes", GATE,
     [("    if ! gate_guardrails; then GUARD=rojo; RC=1; nota_fallo; fi", "    if ! gate_guardrails; then RC=1; nota_fallo; fi"),
      ('    [ "$RC" -ne 0 ] && [ "$guardrails" = verde ] && guardrails=rojo\n', "")],
     [AFE + "test_guardrails_rojos_atestan_las_verdes_y_dejan_los_campos_viejos_AC_074_4"]),
    ("los guardrails corren siempre (AC-074.4)", "--afectados sin guardrails", GATE,
     [("    if ! gate_guardrails; then GUARD=rojo; RC=1; nota_fallo; fi", "    GUARD=verde")],
     [AFE + "test_una_rama_que_solo_toca_harness_corre_guardrails_build_e_ios_AC_074_4"]),
    ("--only nunca atesta (D44)", "--only verde también registra", GATE,
     [('if [ "$MODE" != only ] || [ "$(resultado_celda "$ONLY")" = rojo ]; then', "if true; then")],
     [AFE + "test_only_verde_no_atesta_ni_enmienda_AC_074_4"]),
    ("--only lints corre los guardrails (MINI-069)", "--only lints corre build", GATE,
     [("        lints)           fn=gate_guardrails ;;\n", "        lints)           fn=gate_build ;;\n")],
     [AFE + "test_only_lints_corre_los_guardrails_de_la_completa_y_ninguna_celda_AC_069_1"]),
    ("--only lints no pasa por la atestación (MINI-069)", "un lint rojo llama a registrar", GATE,
     [('if [ "$ONLY" = lints ]; then\n    ATT_MOTIVO', "if false; then\n    ATT_MOTIVO")],
     [AFE + "test_only_lints_no_toca_la_atestacion_en_verde_ni_en_rojo_AC_069_2_AC_069_3"]),
    ("--only lints dice su resultado (MINI-069)", "el resumen no nombra a lints", GATE,
     [("for c in $CELDAS_LOCALES lints; do\n    case", "for c in $CELDAS_LOCALES; do\n    case")],
     [AFE + "test_only_lints_no_toca_la_atestacion_en_verde_ni_en_rojo_AC_069_2_AC_069_3"]),
    ("--only no enmienda (D44)", "--only rojo enmienda", GATE,
     [("    if [ \"$MODE\" = only ]; then\n        printf '  (--only: la entrada vigente de %s se borro del archivo; no se commitea)\\n' \"$ONLY\"\n    elif [ \"$DO_AMEND\" -eq 1 ]; then",
       "    if false; then\n        :\n    elif [ \"$DO_AMEND\" -eq 1 ]; then")],
     [AFE + "test_only_rojo_borra_su_entrada_vigente_y_lo_dice_AC_074_4"]),
    ("--only rojo borra sólo con el árbol limpio (D44)", "borra con árbol sucio", GATE,
     [('        if [ "$ARRANCO_LIMPIO" -ne 1 ]; then\n', '        if false; then\n'),
      ('        elif [ -n "$DIRT" ]; then\n            DRIFT="el arbol de trabajo se ensucio MIENTRAS corria la celda"', '        elif false; then\n            DRIFT="el arbol de trabajo se ensucio MIENTRAS corria la celda"')],
     [AFE + "test_only_rojo_con_arbol_sucio_no_toca_la_atestacion_AC_074_4"]),
    ("con deriva no se escribe nada (D42)", "escribir con deriva", GATE,
     [('    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi\n\n    armar_corrida', '    if false; then informar_deriva; return 0; fi\n\n    armar_corrida')],
     [AFE + "test_deriva_a_mitad_de_la_corrida_no_escribe_nada_AC_074_4",
      AFE + "test_una_deriva_tampoco_borra_la_entrada_de_una_roja_AC_074_4"]),
    ("el digest de cada celda se re-chequea (D42)", "deriva por celda ignorada", GATE,
     [('    if [ "$reg_rc" -eq 1 ]; then', "    if false; then")],
     [AFE + "test_el_digest_de_cada_celda_se_re_chequea_aunque_el_viejo_no_se_mueva_AC_074_4"]),
    ("si registrar falla es rojo y no se escribe (AC-074.4)", "rc de registrar ignorado", GATE,
     [('    elif [ "$reg_rc" -ne 0 ]; then', "    elif false; then")],
     [AFE + "test_si_registrar_falla_es_rojo_y_no_escribe_AC_074_4"]),
    ("un documento que no cambia no se enmienda (AC-074.4)", "siempre se reescribe y se enmienda", GATE,
     [('    if [ -f "$ATTESTATION" ] && cmp -s "$WORK_DIR/nuevo.json" "$ATTESTATION"; then', "    if false; then")],
     [AFE + "test_un_documento_que_no_cambia_ni_se_escribe_ni_se_enmienda_AC_074_4"]),
    ("--no-amend no commitea (AC-074.4)", "--no-amend enmienda igual", GATE,
     [('    elif [ "$DO_AMEND" -eq 1 ]; then', "    elif true; then")],
     [AFE + "test_no_amend_escribe_y_no_commitea_AC_074_4"]),
    ("un plan roto corre todas las celdas (AC-074.4)", "plan roto = ninguna celda", GATE,
     [("printf '%s\\tcorrer\\tel plan no se pudo leer\\n'", "printf '%s\\tno-afectada\\tel plan no se pudo leer\\n'")],
     [AFE + "test_un_plan_roto_vacio_o_con_rc_distinto_de_cero_corre_todas_AC_074_4"]),
    ("un plan que no cierra no vale (AC-074.4)", "plan sin validar", GATE,
     [("plan_valido() {\n", "plan_valido() {\n    return 0\n")],
     [AFE + "test_un_plan_roto_vacio_o_con_rc_distinto_de_cero_corre_todas_AC_074_4"]),
    ("--afectados no repite lo vigente (AC-074.4)", "--afectados corre todo como la completa", GATE,
     [('    [ "$MODE" = completa ] && args+=(--todas)', "    args+=(--todas)")],
     [AFE + "test_segunda_corrida_todo_vigente_no_corre_celdas_ni_enmienda_AC_074_4"]),
    ("la completa no mira la vigencia (AC-074.4)", "la completa salta lo vigente", GATE,
     [('    [ "$MODE" = completa ] && args+=(--todas)', "    :")],
     [CMP + "test_la_completa_corre_las_cuatro_sin_mirar_la_vigencia_AC_074_4"]),
    ("una celda sin herramienta no frena a las demás y la completa da rc 1 (D43)", "completa sin herramienta con rc 0", GATE,
     [('                [ "$MODE" = completa ] && INCOMPLETA=1 ;;', "                : ;;")],
     [CMP + "test_completa_sin_una_herramienta_es_rc_1_y_deja_los_campos_viejos_AC_074_4"]),
    ("las versiones observadas llegan al plan (D43)", "ios_sdk siempre vacío", GATE,
     [('"$(json_str "$IOS_SDK_V")"', '"$(json_str "")"')],
     [AFE + "test_una_rama_que_solo_toca_harness_corre_guardrails_build_e_ios_AC_074_4"]),
    ("un pin propio distinto corre y no se atesta (D43)", "la celda con pin propio distinto no corre", GATE,
     [('            correr|correr-sin-atestar) run_cell "$c" ;;', '            correr) run_cell "$c" ;;')],
     [AFE + "test_un_pin_de_otra_celda_no_frena_y_uno_propio_si_AC_074_4"]),
    ("el árbol tiene que estar limpio (AC-074.4)", "--afectados sobre un árbol sucio", GATE,
     [('if [ "$MODE" != only ] && [ -n "$(git status --porcelain --untracked-files=normal)" ]; then', "if false; then")],
     [AFE + "test_arbol_sucio_no_corre_nada_AC_074_4"]),
    ("el simulador se crea sólo si ios corre (AC-074.4)", "simulador creado por cualquier celda", GATE,
     [('    if [ "$c" = ios ]; then sim_orphans; fi', "    sim_orphans; new_simulator")],
     [AFE + "test_el_simulador_se_crea_solo_si_ios_corre_AC_074_4"]),
    ("--estado no observa el toolchain ni llama a Gradle (AC-074.8)", "--estado que llama a Gradle", GATE,
     [('if [ "$MODE" = estado ]; then\n    exec python3', 'if [ "$MODE" = estado ]; then\n    ./gradlew --version >/dev/null 2>&1\n    exec python3')],
     [ESD + "test_estado_imprime_las_ocho_celdas_y_no_toca_nada_AC_074_8"]),
    ("los modos son excluyentes (AC-074.4)", "--only con --afectados", GATE,
     [('pedir_modo() { [ "$MODE" = completa ] || uso "los modos son excluyentes: $MODE y $1"; MODE="$1"; }', 'pedir_modo() { MODE="$1"; }')],
     [USO + "test_las_combinaciones_sin_sentido_son_rc_2_y_no_corren_nada_AC_074_4"]),
    ("los sanitizers sólo van con la completa (AC-074.4)", "--estado con --with-sanitizers", GATE,
     [('[ "$DO_SANITIZERS" -eq 1 ] && [ "$MODE" != completa ] && uso "--with-sanitizers sólo va con la corrida completa"', ":")],
     [USO + "test_las_combinaciones_sin_sentido_son_rc_2_y_no_corren_nada_AC_074_4"]),
    ("--no-amend sólo donde hay amend (AC-074.4)", "--no-amend con --only", GATE,
     [('if [ "$NO_AMEND_PEDIDO" -eq 1 ] && [ "$MODE" != completa ] && [ "$MODE" != afectados ]; then', "if false; then")],
     [USO + "test_las_combinaciones_sin_sentido_son_rc_2_y_no_corren_nada_AC_074_4"]),
    ("la ayuda nombra los modos (AC-074.4)", "la ayuda sin --afectados", GATE,
     [("#   bash scripts/gate.sh --afectados [base]  # guardrails", "#   bash scripts/gate.sh --nada [base]  # guardrails")],
     [USO + "test_la_ayuda_nombra_los_modos_AC_074_4"]),
    ("el LastTest.log es el de esta corrida (D40)", "no se borra el log viejo", GATE,
     [('    rm -f "$LASTTEST_LOG"\n', "")],
     [SUI + "test_el_log_tiene_que_ser_el_de_esta_corrida_AC_074_4"]),
    ("el log se cruza con el resumen de ctest (D40)", "salteados sin --resumen", GATE,
     [(' --resumen "$TRAZA_DIR/suite.out"', "")],
     [SUI + "test_si_el_log_y_el_resumen_no_cierran_la_celda_es_roja_AC_074_4"]),
    ("sin los salteados la celda es roja (D40)", "salteados que no frena la celda", GATE,
     [("    step cpp-tests-macos salteados salteados_cmd || return 1", "    step cpp-tests-macos salteados salteados_cmd")],
     [SUI + "test_si_el_log_y_el_resumen_no_cierran_la_celda_es_roja_AC_074_4"]),
    ("sin el sf3 obtenible la celda es roja (D40)", "sf3 que no frena la celda", GATE,
     [("    step cpp-tests-macos sf3      sf3_cmd || return 1", "    step cpp-tests-macos sf3      sf3_cmd")],
     [SUI + "test_si_no_se_puede_obtener_el_sf3_la_celda_es_roja_AC_074_4"]),
    ("la entrada de cpp-tests-macos lleva sus extras (D40)", "extra sin el sf3", GATE,
     [(""",\"sf3\":%s}' \\\n        \"$(tr -d '\\n' < \"$TRAZA_DIR/salteados.json\" | sed -e 's/^{//' -e 's/}[[:space:]]*$//')\" \\\n        \"$(tr -d '\\n' < \"$TRAZA_DIR/sf3.json\")\"""",
       """,\"sf3\":%s}' \\\n        \"$(tr -d '\\n' < \"$TRAZA_DIR/salteados.json\" | sed -e 's/^{//' -e 's/}[[:space:]]*$//')\" \\\n        null""")],
     [SUI + "test_con_el_sf3_la_entrada_guarda_su_sha256_y_de_donde_salio_nunca_la_ruta_AC_074_4"]),
    ("resolver deja el archivo en el índice (AC-074.5)", "resolver sin `git add`", GATE,
     [('escribir_atestacion "$RES_OUT" && git add "$ATTESTATION" || {', 'escribir_atestacion "$RES_OUT" || {')],
     [RES + "test_conserva_lo_que_prueba_el_arbol_resultante_y_queda_solo_commitear_AC_074_5"]),
    ("resolver no commitea (AC-074.5)", "resolver que termina el merge", GATE,
     [("No se commitea: termina el merge con `git commit`.\\n' \"$ATTESTATION\"\n", "No se commitea: termina el merge con `git commit`.\\n' \"$ATTESTATION\"\n    git commit -q --no-edit\n")],
     [RES + "test_conserva_lo_que_prueba_el_arbol_resultante_y_queda_solo_commitear_AC_074_5"]),
    ("resolver que se niega no toca nada (AC-074.5)", "resolver que escribe aunque se niegue", GATE,
     [('    if ! python3 scripts/gate-attestation.py resolver > "$RES_OUT"; then', "    if false; then")],
     [RES + "test_con_otro_conflicto_se_niega_y_no_toca_nada_AC_074_5"]),
    ("resolver exige que la atestación sea el único conflicto (AC-074.5)", "`resolver` que no mira otros conflictos", ATT,
     [("    otros = sorted(conflictos - {ATESTACION})\n", "    otros = []\n")],
     [RES + "test_con_otro_conflicto_se_niega_y_no_toca_nada_AC_074_5"]),
    ("resolver sólo corre en pleno merge (AC-074.5)", "`resolver` sin merge en curso", ATT,
     [("    if not merge_heads:\n", "    if False:\n")],
     [RES + "test_sin_merge_en_curso_se_niega_y_no_toca_nada_AC_074_5"]),

    # --- el cierre de la revisión de REQ-074.2 ---
    ("una roja sin entrada que borrar no toca el archivo", "`celdas` escrito siempre, también `{}`", ATT,
     [('    if nuevas or "celdas" in doc or not existia:\n        doc["celdas"] = nuevas\n', '    doc["celdas"] = nuevas\n')],
     [AFE + "test_una_roja_sin_entrada_que_borrar_no_reescribe_el_archivo_AC_074_4"]),
    ("el log de la suite es la copia de run-cpp-tests.sh (punto 1)", "gate.sh lee el original, que el `ctest -N` pisa", GATE,
     [('LASTTEST_LOG="audio/src/main/cpp/tests/build/LastTest.suite.log"', 'LASTTEST_LOG="audio/src/main/cpp/tests/build/Testing/Temporary/LastTest.log"')],
     [REV + "test_la_suite_atesta_aunque_ctest_N_pise_el_log_AC_074_4", RUNC + "test_la_copia_es_donde_la_lee_gate_sh_AC_074_4"]),
    ("run-cpp-tests.sh conserva el log de la suite (punto 1)", "sin la copia", RUN,
     [('if [[ -f "$BUILD_DIR/Testing/Temporary/LastTest.log" ]]; then', "if false; then")],
     [RUNC + "test_conserva_el_log_de_la_suite_aunque_el_ctest_N_lo_pise_AC_074_4",
      RUNC + "test_con_la_suite_roja_el_rc_se_conserva_y_la_copia_tambien_AC_074_4",
      RUNC + "test_con_sanitizer_la_copia_va_a_su_build_dir_AC_074_4"]),
    ("la copia vieja no sobrevive (punto 1)", "la copia de otra corrida no se borra", RUN,
     [('rm -f "$SUITE_LOG"', ":")],
     [RUNC + "test_la_copia_de_una_corrida_anterior_se_borra_al_arrancar_AC_074_4"]),
    ("un pin sale de toolchain-pins.json, no de un literal (punto 2)", "el literal del pin vuelve al test", TGA,
     [('vieja["versiones"]["mingw_w64_gcc"] = anterior', 'vieja["versiones"]["mingw_w64_gcc"] = "%s"' % PIN_MINGW)],
     [CHK + "test_check_dep_pins_real_sobre_el_arbol_AC_074_4"]),
    ("cualquier rojo deja los campos viejos (punto 3)", "un sanitizer rojo no cuenta", GATE,
     [('    [ "$RC" -ne 0 ] && [ "$guardrails" = verde ] && guardrails=rojo\n', "")],
     [REV + "test_un_sanitizer_rojo_atesta_las_celdas_y_deja_los_campos_viejos_AC_074_4"]),
    ("un create pedido se busca por nombre al limpiar (punto 4)", "sin la busqueda por nombre", GATE,
     [('        [ "$pendiente" -eq 1 ] && { borrar_por_nombre "$SIM_LIMPIEZA_INTENTOS"; return $?; }\n', "")],
     [REV + "test_term_durante_create_borra_el_simulador_que_se_creo_AC_074_12",
      REV + "test_un_create_que_vence_el_techo_no_deja_el_simulador_AC_074_12"]),
    ("el create pendiente se marca antes de pedirlo (punto 4)", "el create no se marca pendiente", GATE,
     [("    SIM_CREATE_PENDIENTE=1\n", "")],
     [REV + "test_term_durante_create_borra_el_simulador_que_se_creo_AC_074_12"]),
    ("un create que termina tarde se espera, acotado (punto 4)", "un solo intento de busqueda", GATE,
     [('        i=$(( i + 1 ))\n        [ "$i" -lt "$intentos" ] && sleep 1\n', "        return 0\n")],
     [REV + "test_term_durante_un_create_que_termina_despues_de_muerto_el_paso_AC_074_12"]),
    ("el amend lleva sólo la atestación (punto 5)", "amend de todo el índice", GATE,
     [(' --quiet --only -- "$ATTESTATION"', " --quiet")],
     [REV + "test_el_amend_lleva_solo_la_atestacion_y_deja_el_indice_ajeno_AC_074_4"]),
    ("el árbol enmendado es el que se probó (punto 5)", "sin la verificación posterior", GATE,
     [('        if [ -z "$ahora" ] || [ "$tocados" != "$ATTESTATION" ]; then', "        if false; then")],
     [REV + "test_si_el_commit_enmendado_no_es_el_arbol_probado_es_rojo_y_lo_dice_AC_074_4"]),
    ("observar el toolchain se deja interrumpir (punto 6)", "observe_versions en primer plano", GATE,
     [('    ) > "$1" 2>/dev/null &\n    PASO_PID=$!\n    local rc\n    esperar_pid "$PASO_PID"; rc=$?\n    PASO_PID=""\n    return "$rc"\n}', '    ) > "$1" 2>/dev/null\n}')],
     [REV + "test_term_durante_la_observacion_del_toolchain_sale_sin_esperar_a_simctl_AC_074_12"]),
    ("el create se deja interrumpir (punto 6)", "create dentro de un `$(...)` en primer plano", GATE,
     [('''    capturar "$WORK_DIR/create.out" simctl create "$SIM_NAME-$SIM_SEQ" "$SIM_DEVICE_TYPE" "$runtime" || :
    SIM_UDID="$(tail -n 1 "$WORK_DIR/create.out")"''', '''    SIM_UDID="$(simctl create "$SIM_NAME-$SIM_SEQ" "$SIM_DEVICE_TYPE" "$runtime" 2>/dev/null | tail -n 1)"''')],
     [REV + "test_term_durante_create_borra_el_simulador_que_se_creo_AC_074_12"]),
    ("el techo global escala si el TERM no alcanza (punto 6)", "el watcher manda TERM y se rinde", GATE,
     [('    escalar_techo "$gate" "$yo"\n}', "}")],
     [REV + "test_si_el_TERM_del_techo_no_alcanza_se_escala_y_el_simulador_se_borra_AC_074_12"]),
    ("el heartbeat se retira si el gate ya no es su padre (punto 11)", "el heartbeat duerme sin mirar a su padre", GATE,
     [('            nap_de_hijo "$HEARTBEAT" "$$" "$yo" || exit 0', '            sleep "$HEARTBEAT"')],
     [REV + "test_un_SIGKILL_al_gate_no_deja_watcher_ni_heartbeat_vivos_AC_074_12"]),
    ("el watcher global se retira si el gate ya no es su padre (punto 11)", "el watcher duerme hasta el techo sin mirar a su padre", GATE,
     [('    nap_de_hijo "$GLOBAL_TIMEOUT" "$gate" "$yo" || return 0', '    sleep "$GLOBAL_TIMEOUT"')],
     [REV + "test_un_SIGKILL_al_gate_no_deja_watcher_ni_heartbeat_vivos_AC_074_12"]),
    ("el padre se averigua de verdad (punto 11)", "`hijo_de` siempre cierto", GATE,
     [('    [ "$ppid" = "$1" ]\n}', "    true\n}")],
     [REV + "test_un_SIGKILL_al_gate_no_deja_watcher_ni_heartbeat_vivos_AC_074_12",
      WAT + "test_escalar_techo_no_mata_a_un_proceso_que_no_es_el_gate_AC_074_12"]),
    ("la escalada se retira apenas el gate no es su padre (punto 11)", "la espera de la escalada no mira al padre", GATE,
     [('        padre_confirmado "$gate" "$yo"\n        [ $? -eq 1 ] && return 0\n        sleep 1', "        sleep 1")],
     [WAT + "test_escalar_techo_no_mata_a_un_proceso_que_no_es_el_gate_AC_074_12"]),
    ("la escalada comprueba el padre justo antes del KILL (punto 11)", "KILL sin la comprobación final", GATE,
     [('        padre_confirmado "$gate" "$yo"; padre=$?\n', '        padre=0\n')],
     [WAT + "test_escalar_techo_comprueba_el_padre_justo_antes_del_KILL_AC_074_12"]),
    ("el watcher comprueba el padre justo antes del TERM (punto 11)", "TERM sin la comprobación final", GATE,
     [('            0) break ;;\n            1) return 0 ;;\n            *) if', '            0|1) break ;;\n            *) if')],
     [WAT + "test_el_watcher_comprueba_el_padre_justo_antes_del_TERM_AC_074_12"]),
    # --- D52: HEAD y la rama al arrancar
    ("HEAD de arranque contra el del re-chequeo (D52)", "un commit ajeno a mitad de la corrida no es deriva", GATE,
     [('    if [ "$HEAD_T" != "$HEAD_T0" ]; then', "    if false; then")],
     [REV + "test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4"]),
    ("la rama de arranque contra la del re-chequeo (D52)", "un cambio de rama sobre el mismo commit no es deriva", GATE,
     [('    elif [ "$REF_T" != "$REF_T0" ]; then', "    elif false; then")],
     [REV + "test_un_cambio_de_rama_sobre_el_mismo_commit_a_mitad_de_la_corrida_es_deriva_AC_074_4",
      REV + "test_con_HEAD_suelto_la_corrida_atesta_y_enmienda_y_pasar_de_rama_a_suelto_es_deriva_AC_074_4"]),
    ("HEAD suelto es un estado válido (D52)", "un HEAD suelto se lee como rama vacía", GATE,
     [("        1) printf '(suelto)' ;;", "        1) ;;")],
     [REV + "test_con_HEAD_suelto_la_corrida_atesta_y_enmienda_y_pasar_de_rama_a_suelto_es_deriva_AC_074_4"]),
    ("pasar de suelto a rama es cambio (D52)", "el HEAD suelto no se distingue de cualquier rama", GATE,
     [("        1) printf '(suelto)' ;;", "        1) printf '%s' \"$ref\" ;;")],
     [REV + "test_con_HEAD_suelto_la_corrida_atesta_y_enmienda_y_pasar_de_rama_a_suelto_es_deriva_AC_074_4"]),
    ("la deriva de HEAD vale también con --only (D52)", "--only no mira HEAD", GATE,
     [('    DRIFT="$(deriva_de_head)"\n', '    [ "$MODE" = only ] || DRIFT="$(deriva_de_head)"\n')],
     [REV + "test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4",
      REV + "test_un_cambio_de_rama_sobre_el_mismo_commit_a_mitad_de_la_corrida_es_deriva_AC_074_4"]),
    ("la deriva de HEAD no escribe (D52)", "con HEAD cambiado se escribe igual", GATE,
     [('    DRIFT="$(deriva_de_head)"\n    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi\n', '    DRIFT="$(deriva_de_head)"\n')],
     [REV + "test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4"]),
    ("el re-chequeo lee HEAD de verdad (D52)", "el HEAD del re-chequeo es el de arranque", GATE,
     [('    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"\n    REF_T=', '    HEAD_T="$HEAD_T0"\n    REF_T=')],
     [REV + "test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4"]),
    ("el re-chequeo lee la rama de verdad (D52)", "la rama del re-chequeo es la de arranque", GATE,
     [('    REF_T="$(rama_de_head)"\n    DRIFT="$(deriva_de_head)"', '    REF_T="$REF_T0"\n    DRIFT="$(deriva_de_head)"')],
     [REV + "test_un_cambio_de_rama_sobre_el_mismo_commit_a_mitad_de_la_corrida_es_deriva_AC_074_4"]),
    # --- D53: una celda roja quita su gates[celda] y el mensaje lo dice
    ("el mensaje dice qué gates se quitaron (D53)", "nunca dice que quitó gates[celda]", GATE,
     [('    [ -n "$GATES_QUITADOS" ] || return 0', "    return 0")],
     [AFE + "test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4"]),
    ("el mensaje dice qué gates se quitaron (D53)", "la completa roja no lo dice", GATE,
     [('"${ATESTADAS% }" "$(quito_gates)"', '"${ATESTADAS% }" ""')],
     [AFE + "test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4"]),
    ("el mensaje dice qué gates se quitaron (D53)", "--only rojo no lo dice", GATE,
     [('"$ONLY" "$(quito_gates)"', '"$ONLY" ""')],
     [AFE + "test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4"]),
    ("el mensaje dice qué gates se quitaron (D53)", "la corrida sin ninguna celda atestada no lo dice", GATE,
     [("printf 'No se atesto ninguna celda.%s' \"$(quito_gates)\"", "printf 'No se atesto ninguna celda.%s' \"\"")],
     [AFE + "test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4"]),
    ("lo quitado se lee de lo que registrar dijo (D53)", "se nombra siempre la misma celda", GATE,
     [("""s/^campos viejos: gates\\[\\([a-z-]*\\)\\] quitado.*/\\1/p""", """s/^campos viejos: gates\\[\\([a-z-]*\\)\\] quitado.*/ios/p""")],
     [AFE + "test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4"]),
    # --- punto 6: un `ps` que falla no es «el gate ya no es mi padre»
    ("un ps mudo no retira (punto 6)", "un ps que no contesta se lee como «no soy su hijo»", GATE,
     [('        ""|*[!0-9]*) return 2 ;;', '        ""|*[!0-9]*) return 1 ;;')],
     [WAT + "test_un_ps_que_falla_una_vez_no_retira_al_watcher_AC_074_12",
      WAT + "test_con_ps_mudo_el_watcher_sigue_y_lo_dice_una_sola_vez_AC_074_12",
      REV + "test_un_ps_que_falla_una_vez_no_deja_al_gate_sin_techo_AC_074_12"]),
    ("un ps que falla una vez se reintenta (punto 6)", "sin reintentos", GATE,
     [('        [ "$i" -ge "$PS_REINTENTOS" ] && return 2', "        return 2")],
     [WAT + "test_un_ps_que_falla_una_vez_no_retira_al_watcher_AC_074_12",
      WAT + "test_con_ps_mudo_al_vencer_el_techo_no_se_senala_a_nadie_y_se_dice_AC_074_12",
      REV + "test_un_ps_que_falla_una_vez_no_deja_al_gate_sin_techo_AC_074_12"]),
    ("con ps mudo el watcher sigue (punto 6)", "ps mudo retira al watcher", GATE,
     [('            *) avisar_ps_mudo\n               kill -0 "$2" 2>/dev/null || return 1 ;;', "            *) return 1 ;;")],
     [WAT + "test_con_ps_mudo_el_watcher_sigue_y_lo_dice_una_sola_vez_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12"]),
    ("con ps mudo el watcher se retira si el gate murió (punto 6)", "ps mudo y gate muerto: duerme hasta el techo", GATE,
     [('               kill -0 "$2" 2>/dev/null || return 1 ;;', "               : ;;")],
     [WAT + "test_con_ps_mudo_el_watcher_se_retira_si_el_gate_ya_no_existe_AC_074_12",
      REV + "test_un_SIGKILL_al_gate_con_ps_mudo_tampoco_deja_watcher_ni_heartbeat_vivos_AC_074_12"]),
    ("el aviso de ps mudo va una vez (punto 6)", "se avisa en cada vuelta", GATE,
     [('    ( set -C; : > "$WORK_DIR/ps-mudo" ) 2>/dev/null || return 0', "    :")],
     [WAT + "test_con_ps_mudo_el_watcher_sigue_y_lo_dice_una_sola_vez_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12"]),
    ("ps mudo se dice (punto 6)", "nunca se avisa", GATE,
     [("    printf '\\n!! `ps` no contesta: no se puede comprobar", "    printf '' '\\n!! `ps` no contesta: no se puede comprobar")],
     [WAT + "test_con_ps_mudo_el_watcher_sigue_y_lo_dice_una_sola_vez_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12"]),
    ("sin confirmar el pid no hay TERM (punto 6)", "con ps mudo al vencer el techo se manda TERM", GATE,
     [('            0) break ;;\n            1) return 0 ;;\n            *) if', '            0|2) break ;;\n            1) return 0 ;;\n            *) if')],
     [WAT + "test_con_ps_mudo_al_vencer_el_techo_no_se_senala_a_nadie_y_se_dice_AC_074_12",
      WAT + "test_con_ps_mudo_un_rato_al_vencer_el_techo_se_reintenta_y_se_senala_al_volver_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12"]),
    ("sin confirmar el pid no hay TERM (punto 6)", "con ps mudo al vencer el techo no se dice", GATE,
     [('            *) if [ "$avisado" -eq 0 ]; then', '            *) if false; then')],
     [WAT + "test_con_ps_mudo_al_vencer_el_techo_no_se_senala_a_nadie_y_se_dice_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12"]),
    # --- punto 3: el techo con ps mudo se reintenta, por reloj
    ("con ps mudo al vencer el techo se reintenta (punto 3)", "se retira tras avisar, como antes", GATE,
     [('               kill -0 "$gate" 2>/dev/null || return 0\n               sleep 1 ;;', "               return 0 ;;")],
     [WAT + "test_con_ps_mudo_un_rato_al_vencer_el_techo_se_reintenta_y_se_senala_al_volver_AC_074_12"]),
    ("con ps mudo al vencer el techo se sale si el gate murió (punto 3)", "reintenta sin mirar `kill -0`", GATE,
     [('               kill -0 "$gate" 2>/dev/null || return 0\n               sleep 1 ;;', "               sleep 1 ;;")],
     [WAT + "test_con_ps_mudo_al_vencer_el_techo_el_watcher_sale_cuando_el_gate_ya_no_existe_AC_074_12",
      REV + "test_con_ps_mudo_al_vencer_el_techo_y_un_SIGKILL_al_gate_el_watcher_y_el_heartbeat_terminan_solos_AC_074_12"]),
    ("el aviso del techo con ps mudo va una vez (punto 3)", "se avisa en cada reintento", GATE,
     [('            *) if [ "$avisado" -eq 0 ]; then', '            *) if true; then')],
     [WAT + "test_con_ps_mudo_un_rato_al_vencer_el_techo_se_reintenta_y_se_senala_al_volver_AC_074_12",
      WAT + "test_con_ps_mudo_al_vencer_el_techo_no_se_senala_a_nadie_y_se_dice_AC_074_12"]),
    ("el techo se mide por reloj (punto 3)", "se cuentan tajadas, como antes", GATE,
     [('    local fin=$(( SECONDS + $1 ))\n    while [ "$SECONDS" -lt "$fin" ]; do', '    local left="$1"\n    while [ "$left" -gt 0 ]; do'),
      ('               kill -0 "$2" 2>/dev/null || return 1 ;;\n        esac\n        sleep 1\n', '               kill -0 "$2" 2>/dev/null || return 1 ;;\n        esac\n        sleep 1\n        left=$(( left - 1 ))\n')],
     [WAT + "test_el_techo_se_mide_por_reloj_y_no_por_tajadas_AC_074_12"]),
    # --- punto 5: con `ps` roto la señal mata al menos al hijo directo
    ("sin ps se mata al hijo directo (punto 5)", "sin ps no se mata a nadie, como antes", GATE,
     [('        pids="$PASO_PID"\n', '        pids=""\n')],
     [REV + "test_con_ps_roto_la_senal_mata_al_hijo_directo_y_dice_que_no_pudo_listar_AC_074_12"]),
    ("sin ps se dice que no se pudo listar (punto 5)", "se mata al hijo y no se dice", GATE,
     [('        pids="$PASO_PID"\n        printf ', '        pids="$PASO_PID"\n        : ')],
     [REV + "test_con_ps_roto_la_senal_mata_al_hijo_directo_y_dice_que_no_pudo_listar_AC_074_12"]),
    ("el gate conoce a su hijo directo (punto 5)", "el paso no se anota", GATE,
     [('    pid=$!\n    PASO_PID="$pid"\n    esperar_pid "$pid"; rc=$?', '    pid=$!\n    esperar_pid "$pid"; rc=$?')],
     [REV + "test_con_ps_roto_la_senal_mata_al_hijo_directo_y_dice_que_no_pudo_listar_AC_074_12"]),
    ("sin confirmar el pid no hay KILL (punto 6)", "con ps mudo la escalada mata igual", GATE,
     [('        [ "$padre" -eq 0 ] && [ "$lista" -eq 0 ] && break\n', '        break\n')],
     [WAT + "test_con_ps_mudo_la_escalada_no_mata_y_se_dice_AC_074_12"]),
    ("sin confirmar el pid no hay KILL (punto 6)", "con ps mudo la escalada no lo dice", GATE,
     [('        [ "$avisado" -eq 1 ] || printf ', '        : ')],
     [WAT + "test_con_ps_mudo_la_escalada_no_mata_y_se_dice_AC_074_12"]),
    ("sin la lista de descendientes no hay KILL (review final)", "mata al gate y deja vivo su paso", GATE,
     [('        [ "$padre" -eq 0 ] && [ "$lista" -eq 0 ] && break\n', '        [ "$padre" -eq 0 ] && break\n')],
     [WAT + "test_si_ps_no_pudo_listar_la_escalada_vuelve_a_listar_antes_de_matar_AC_074_12"]),
    ("la escalada reintenta con ps mudo (review final)", "se rinde tras avisar, como antes", GATE,
     [('        avisado=1\n        kill -0 "$gate" 2>/dev/null || return 0\n', '        return 0\n')],
     [WAT + "test_con_ps_mudo_un_rato_la_escalada_reintenta_y_mata_al_volver_AC_074_12"]),
    ("la escalada sale si el gate murió (review final)", "reintenta sin mirar `kill -0`", GATE,
     [('        avisado=1\n        kill -0 "$gate" 2>/dev/null || return 0\n', '        avisado=1\n')],
     [WAT + "test_con_ps_mudo_la_escalada_sale_si_el_gate_ya_no_existe_AC_074_12"]),
    ("el aviso de la escalada va una vez (review final)", "se avisa en cada reintento", GATE,
     [('        avisado=1\n        kill -0 "$gate" 2>/dev/null || return 0\n', '        kill -0 "$gate" 2>/dev/null || return 0\n')],
     [WAT + "test_con_ps_mudo_la_escalada_no_mata_y_se_dice_AC_074_12"]),
    ("la observación anota a su hijo (review final)", "el hijo de la observación no se anota", GATE,
     [('    PASO_PID=$!\n    local rc\n    esperar_pid "$PASO_PID"; rc=$?', '    local rc\n    esperar_pid $!; rc=$?')],
     [REV + "test_con_ps_roto_la_senal_durante_la_observacion_mata_al_hijo_directo_AC_074_12"]),
    ("el amend compara HEAD con el del re-chequeo (punto 12)", "enmienda el commit ajeno", GATE,
     [('    elif [ "$antes" != "$HEAD_T" ]; then', "    elif false; then")],
     [REV + "test_si_otra_terminal_commitea_antes_del_amend_es_rojo_sin_enmendar_y_lo_dice_AC_074_4"]),
    ("el cierre no promete saltear sin commit (punto 12)", "promete saltear con --no-amend", GATE,
     [('elif [ "$AMENDADO" -eq 1 ]; then', "elif true; then")],
     [REV + "test_con_no_amend_el_cierre_no_promete_que_el_CI_saltea_AC_074_4"]),
    ("el cierre promete saltear con el amend hecho (punto 12)", "nunca marca el amend", GATE,
     [('    AMENDADO=1\n    printf \'  commiteada', "    printf '  commiteada")],
     [REV + "test_con_el_amend_hecho_el_cierre_dice_que_el_CI_saltea_AC_074_4"]),
    ("la limpieza por nombre no toca el simulador de otro gate (punto 13)", "busca cualquier `wma-gate-*`", GATE,
     [('patron = re.escape(sys.argv[1]) + r"-\\d+"', 'patron = r"wma-gate-.*"')],
     [REV + "test_term_durante_create_borra_el_simulador_que_se_creo_AC_074_12",
      REV + "test_term_durante_un_create_que_termina_despues_de_muerto_el_paso_AC_074_12",
      REV + "test_un_create_que_vence_el_techo_no_deja_el_simulador_AC_074_12"]),
    ("la espera sondea (punto 7)", "un único wait bloqueante", GATE,
     [('    local pid="$1" paso\n', '    local pid="$1" paso\n    wait "$pid"; return $?\n')],
     [ESP + "test_la_espera_sondea_en_vez_de_bloquear_en_un_wait_AC_074_12"]),
    ("los pasos esperan con esperar_pid (punto 7)", "step con un wait pelado", GATE,
     [('    esperar_pid "$pid"; rc=$?\n    PASO_PID=""\n    LAST_RC="$rc"', '    wait "$pid"; rc=$?\n    PASO_PID=""\n    LAST_RC="$rc"')],
     [ESP + "test_ningun_wait_pelado_fuera_de_esperar_pid_AC_074_12"]),
    ("un fallo de git add es rojo (punto 8)", "rc de git add ignorado", GATE,
     [('    elif ! git add -- "$ATTESTATION"; then', '    elif git add -- "$ATTESTATION" && false; then')],
     [REV + "test_si_git_add_falla_es_rojo_con_su_mensaje_y_no_dice_commiteada_AC_074_4"]),
    ("un fallo del amend es rojo (punto 8)", "rc del amend ignorado", GATE,
     [('    elif ! git commit --amend --no-edit --quiet --only -- "$ATTESTATION"; then', '    elif git commit --amend --no-edit --quiet --only -- "$ATTESTATION" && false; then')],
     [REV + "test_si_el_amend_falla_es_rojo_con_su_mensaje_y_no_dice_commiteada_AC_074_4"]),
    ("el mensaje final dice lo que pasó con la atestación (punto 9)", "«se atesto igual» siempre", GATE,
     [('"${FALLOS:-?}" "$(que_paso_con_la_atestacion)" \\\n', '"${FALLOS:-?}" "Lo que dio verde se atesto igual; lo rojo, no." \\\n')],
     [REV + "test_con_deriva_y_rojo_no_dice_que_se_atesto_igual_AC_074_4",
      REV + "test_con_registrar_fallido_y_rojo_no_dice_que_se_atesto_igual_AC_074_4",
      REV + "test_con_only_rojo_dice_que_only_no_atesta_AC_074_4",
      REV + "test_con_una_roja_dice_exactamente_que_se_atesto_AC_074_4"]),
    ("el rojo de la creación del simulador la nombra (punto 10)", "el rojo queda atribuido al paso anterior", GATE,
     [('    new_simulator || { FAILED_STEP="ios:simulador-propio"; return 1; }', "    new_simulator || return 1")],
     [REV + "test_si_falla_la_creacion_del_simulador_el_rojo_la_nombra_y_no_a_otro_paso_AC_074_12"]),
    ("el quito de gates dice la verdad del archivo (D53, punto 1)", "siempre «el CI ya no da esa celda por probada»", GATE,
     [('    if [ "$AMENDADO" -eq 1 ]; then\n        printf \' Quito', '    if true; then\n        printf \' Quito')],
     [AFE + "test_el_quito_de_gates_dice_que_el_CI_sigue_con_HEAD_si_el_archivo_quedo_sin_commitear_AC_074_4"]),
    ("el quito de gates dice la verdad del archivo (D53, punto 1)", "nunca dice que el CI ya no la da por probada", GATE,
     [('    if [ "$AMENDADO" -eq 1 ]; then\n        printf \' Quito', '    if false; then\n        printf \' Quito')],
     [AFE + "test_el_quito_de_gates_dice_que_el_CI_sigue_con_HEAD_si_el_archivo_quedo_sin_commitear_AC_074_4"]),
    ("HEAD y la rama se releen justo antes de escribir (punto 2)", "se leen antes de `registrar`, como antes", GATE,
     [('    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"\n    REF_T="$(rama_de_head)"\n    DRIFT="$(deriva_de_head)"', '    DRIFT="$(deriva_de_head)"'),
      ('    DIGEST="$(python3 scripts/gate-digest.py)"\n    DIRT=', '    DIGEST="$(python3 scripts/gate-digest.py)"\n    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"\n    REF_T="$(rama_de_head)"\n    DIRT=')],
     [REV + "test_un_commit_o_un_cambio_de_rama_mientras_registrar_trabaja_no_escribe_ni_con_no_amend_AC_074_4"]),
    ("el amend compara la rama con la del re-chequeo (punto 2)", "enmienda en otra rama", GATE,
     [('    elif [ "$rama" != "$REF_T" ]; then', "    elif false; then")],
     [REV + "test_un_cambio_de_rama_antes_del_amend_es_rojo_sin_enmendar_y_lo_dice_AC_074_4"]),
    ("--only con deriva de HEAD no escribe ni borra (punto 4)", "--only sigue y borra con HEAD distinto", GATE,
     [('    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi\n    sed \'s/^/  /\' "$WORK_DIR/registrar.err"\n',
       '    if [ -n "$DRIFT" ]; then informar_deriva; [ "$MODE" = only ] || return 0; fi\n    sed \'s/^/  /\' "$WORK_DIR/registrar.err"\n')],
     [REV + "test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4",
      REV + "test_un_cambio_de_rama_sobre_el_mismo_commit_a_mitad_de_la_corrida_es_deriva_AC_074_4",
      REV + "test_un_commit_o_un_cambio_de_rama_mientras_registrar_trabaja_no_escribe_ni_con_no_amend_AC_074_4"]),
    ("con deriva de HEAD no se imprimen las notas de registrar (punto 7)", "las imprime antes de decir que no escribe", GATE,
     [('    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi\n    sed \'s/^/  /\' "$WORK_DIR/registrar.err"\n',
       '    if [ -n "$DRIFT" ]; then informar_deriva; return 0; fi\n'),
      ('    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"\n    REF_T="$(rama_de_head)"\n    DRIFT="$(deriva_de_head)"',
       '    sed \'s/^/  /\' "$WORK_DIR/registrar.err"\n    HEAD_T="$(git rev-parse HEAD 2>/dev/null)"\n    REF_T="$(rama_de_head)"\n    DRIFT="$(deriva_de_head)"')],
     [REV + "test_un_commit_o_un_cambio_de_rama_mientras_registrar_trabaja_no_escribe_ni_con_no_amend_AC_074_4"]),
    # --- AC-074.2: la suite verde con la traza perdida no es un rojo ni se atesta
    ("la traza perdida no es un test rojo (AC-074.2)", "el rc 4 de --trazar es un rojo de la suite", GATE,
     [('    if [ "$rc" -eq "$RC_TRAZA_PERDIDA" ]; then\n', '    if false; then\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("la traza perdida no es un test rojo (AC-074.2)", "cualquier rc de --trazar es «traza perdida»", GATE,
     [('    if [ "$rc" -eq "$RC_TRAZA_PERDIDA" ]; then\n', '    if [ "$rc" -ne 0 ]; then\n')],
     [PER + "test_una_traza_que_falla_por_otra_causa_sigue_siendo_roja_AC_074_2", PER + "test_una_suite_roja_manda_sobre_la_traza_AC_074_2"]),
    ("el rc de la traza perdida es el mismo en gate.sh y en affected-gates.py (AC-074.2)", "el 4 de gate.sh se desfasa", GATE,
     [("RC_TRAZA_PERDIDA=4\n", "RC_TRAZA_PERDIDA=5\n")],
     [PER + "test_el_rc_de_la_traza_perdida_de_gate_sh_es_el_de_affected_gates_AC_074_2"]),
    ("sin traza no hay auditoría ni repetición de la suite (AC-074.2)", "la celda sigue a salteados, sf3 y audit", GATE,
     [('        return "$CELDA_SIN_AUDITAR"\n', '        :\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("la traza perdida no es verde (AC-074.2)", "la celda devuelve 0 y se atesta", GATE,
     [('        return "$CELDA_SIN_AUDITAR"\n', '        return 0\n')],
     [PER + "test_con_afectados_atesta_lo_demas_y_no_mueve_nada_de_la_celda_AC_074_2"]),
    ("la traza perdida no es un rojo de la celda (AC-074.2)", "la celda devuelve 1 y borra su entrada", GATE,
     [('        return "$CELDA_SIN_AUDITAR"\n', '        return 1\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("la traza perdida no es un rojo de la celda (AC-074.2)", "run_cell no distingue el estado", GATE,
     [('    elif [ "$rc_celda" -eq "$CELDA_SIN_AUDITAR" ]; then\n', '    elif false; then\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("la traza perdida no borra la entrada vigente (AC-074.2)", "la celda sin auditar se registra como roja", GATE,
     [("        printf '%s\\tsin-auditar\\n' \"$c\" >> \"$CELDAS_FILE\"\n", "        printf '%s\\trojo\\n' \"$c\" >> \"$CELDAS_FILE\"\n")],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("la traza perdida no se anota como atestada (AC-074.2)", "el resumen dice atestada", GATE,
     [('        sin-auditar) palabra "$c" "sin auditar: la suite dio verde pero la traza de lecturas se perdio; no se atesta" ;;\n',
       '        sin-auditar) palabra "$c" "atestada" ;;\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("el aviso de la celda dice «suite verde, sin auditar» (AC-074.2)", "el aviso de la celda sin su texto", GATE,
     [("suite verde, sin auditar: `log stream` perdio", "`log stream` perdio")],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("el final sale distinto de cero con un mensaje propio (AC-074.2)", "sin auditar sale 0", GATE,
     [('"$NO_AUDITADAS" "$(que_paso_con_la_atestacion)" >&2\n    exit 1\n', '"$NO_AUDITADAS" "$(que_paso_con_la_atestacion)" >&2\n    exit 0\n')],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("el final sale distinto de cero con un mensaje propio (AC-074.2)", "sin auditar se dice «GATE ROJO»", GATE,
     [("GATE SIN AUDITAR", "GATE ROJO")],
     [PER + "test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2"]),
    ("sin auditar no se pierde tras una deriva (AC-074.2)", "el aviso va después de la deriva", GATE,
     [("if [ -n \"$NO_AUDITADAS\" ]; then\n    printf '\\n\\033[1mGATE SIN AUDITAR", "if [ -n \"$NO_AUDITADAS\" ] && [ -z \"$DRIFT\" ]; then\n    printf '\\n\\033[1mGATE SIN AUDITAR")],
     [PER + "test_con_deriva_tambien_sale_distinto_de_cero_AC_074_2"]),
    ("sin auditar no se pierde tras un rojo (AC-074.2)", "el rojo no nombra la celda sin auditar", GATE,
     [('        "${NO_AUDITADAS:+ Sin auditar (suite verde, traza perdida): $NO_AUDITADAS.}" >&2\n', '        "" >&2\n')],
     [PER + "test_la_traza_perdida_junto_a_otro_rojo_dice_las_dos_cosas_AC_074_2"]),
    ("sin auditar no pone RC ni nota un fallo (AC-074.2)", "sin auditar anota un fallo", GATE,
     [('        NO_AUDITADAS="${NO_AUDITADAS:+$NO_AUDITADAS, }$c"\n', '        NO_AUDITADAS="${NO_AUDITADAS:+$NO_AUDITADAS, }$c"\n        nota_fallo\n')],
     [PER + "test_un_rojo_de_los_guardrails_no_se_anota_dos_veces_si_despues_hay_una_celda_sin_auditar_AC_074_2"]),
    ("sin auditar no mueve los campos viejos (AC-074.2)", "la celda sin auditar cuenta como verde al armar la corrida", GATE,
     [('            *)     printf \'"%s":{"resultado":"no-corrida"}\' "$c" ;;', '            sin-auditar) printf \'"%s":{"resultado":"rojo"}\' "$c" ;;\n            *)     printf \'"%s":{"resultado":"no-corrida"}\' "$c" ;;')],
     [PER + "test_la_completa_conserva_la_entrada_y_el_gates_viejo_de_la_celda_AC_074_2"]),

    # --- AC-074.12: el reintento sólo tapa la falla del simulador
    ("el reintento exige un timeout o una firma (AC-074.12)", "se reintenta toda falla", GATE,
     [('        SIM_MOTIVO="la falla (rc=$rc) no es un timeout ni una firma conocida de CoreSimulator que no responde"\n    fi\n    return 1',
       '        return 0\n    fi\n    return 1')],
     [SIM + "test_una_falla_que_no_se_reconoce_es_rojo_sin_reintento_AC_074_12"]),
    ("el reintento exige un timeout o una firma (AC-074.12)", "el mensaje no dice por qué no reintentó (falla desconocida)", GATE,
     [('SIM_MOTIVO="la falla (rc=$rc) no es un timeout ni una firma conocida de CoreSimulator que no responde"', 'SIM_MOTIVO="no"')],
     [SIM + "test_una_falla_que_no_se_reconoce_es_rojo_sin_reintento_AC_074_12"]),
    ("un test fallado no se reintenta (AC-074.12)", "el reintento ignora un test fallado", GATE,
     [('    elif sim_test_fallado "$log"; then\n', '    elif false; then\n')],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("un test fallado no se reintenta (AC-074.12)", "el mensaje no dice por qué no reintentó (test fallado)", GATE,
     [('SIM_MOTIVO="el log dice que corrieron tests y alguno fallo: un test rojo no se tapa con un reintento"', 'SIM_MOTIVO="no"')],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("un test fallado no se reintenta ni con timeout (AC-074.12)", "el timeout manda sobre el test fallado", GATE,
     [('    elif sim_test_fallado "$log"; then\n', '    elif [ "$rc" -ne 124 ] && sim_test_fallado "$log"; then\n')],
     [SIM + "test_un_timeout_con_un_test_ya_fallado_en_el_log_es_rojo_sin_reintento_AC_074_12"]),
    ("un test fallado no se reintenta ni con firma (AC-074.12)", "la firma manda sobre el test fallado", GATE,
     [('    elif sim_test_fallado "$log"; then\n', '    elif sim_test_fallado "$log" && ! sim_no_responde "$log"; then\n')],
     [SIM + "test_un_test_fallado_con_una_firma_de_coresimulator_en_el_log_sigue_siendo_rojo_AC_074_12"]),
    ("un timeout se reintenta (AC-074.12)", "el timeout no reintenta", GATE,
     [('    elif [ "$rc" -eq 124 ]; then\n        return 0\n', '    elif false; then\n        return 0\n')],
     [SIM + "test_el_timeout_del_paso_reintenta_aunque_el_log_este_vacio_AC_074_12"]),
    ("un timeout se reintenta con el log vacío (AC-074.12)", "el timeout exige una firma", GATE,
     [('    elif [ "$rc" -eq 124 ]; then\n        return 0\n', '    elif [ "$rc" -eq 124 ] && sim_no_responde "$log"; then\n        return 0\n')],
     [SIM + "test_el_timeout_del_paso_reintenta_aunque_el_log_este_vacio_AC_074_12"]),
    ("una señal que el watcher no causó no es timeout (AC-074.12)", "todo rc >= 128 es timeout", GATE,
     [('    [ "$rc" -ge 128 ] && [ -e "$marca" ] && rc=124\n', '    [ "$rc" -ge 128 ] && rc=124\n')],
     [SIM + "test_una_muerte_por_senal_que_el_watcher_no_causo_es_rojo_sin_reintento_AC_074_12",
      SIM + "test_el_harness_muerto_por_senal_es_rojo_sin_reintento_AC_074_12"]),
    ("un timeout real sigue siendo 124 (AC-074.12)", "el watcher mata sin dejar la marca", GATE,
     [('        : > "$marca"\n', '')],
     [SIM + "test_el_timeout_del_paso_reintenta_aunque_el_log_este_vacio_AC_074_12"]),
    ("la marca del timeout es de cada intento (AC-074.12)", "la marca no se borra y es común a los intentos", GATE,
     [('    local marca="$WORK_DIR/marca-timeout.$pid"\n    rm -f "$marca"\n', '    local marca="$WORK_DIR/marca-timeout"\n'),
      ('    rm -f "$marca"\n    return "$rc"', '    return "$rc"')],
     [SIM + "test_la_marca_del_timeout_no_sobrevive_al_intento_AC_074_12"]),
    ("una muerte por señal es roja sin reintento (AC-074.12)", "la señal reintenta", GATE,
     [('    elif [ "$rc" -ge 128 ]; then\n        SIM_MOTIVO=', '    elif [ "$rc" -ge 128 ]; then\n        return 0\n        SIM_MOTIVO=')],
     [SIM + "test_una_muerte_por_senal_que_el_watcher_no_causo_es_rojo_sin_reintento_AC_074_12"]),
    ("una muerte por señal es roja sin reintento (AC-074.12)", "la firma de CoreSimulator manda sobre la señal", GATE,
     [('    elif [ "$rc" -ge 128 ]; then\n', '    elif [ "$rc" -ge 128 ] && ! sim_no_responde "$log"; then\n')],
     [SIM + "test_una_muerte_por_senal_con_una_firma_de_coresimulator_en_el_log_sigue_roja_AC_074_12"]),
    ("una muerte por señal es roja sin reintento (AC-074.12)", "el mensaje no dice el rc ni la señal posible", GATE,
     [('SIM_MOTIVO="el paso termino con rc=$rc (puede ser la señal $(( rc - 128 ))) sin que venciera su timeout: no es un simulador que no responde"', 'SIM_MOTIVO="no"')],
     [SIM + "test_una_muerte_por_senal_que_el_watcher_no_causo_es_rojo_sin_reintento_AC_074_12"]),
    ("una firma de CoreSimulator se reintenta (AC-074.12)", "las firmas no reintentan", GATE,
     [('    elif sim_no_responde "$log"; then\n        return 0\n', '    elif false; then\n        return 0\n')],
     [SIM + "test_reintento_con_simulador_nuevo_AC_074_12"]),
    ("sin log del intento no se reintenta (AC-074.12)", "GATE_VERBOSE no impide el reintento", GATE,
     [('    if [ -n "${GATE_VERBOSE:-}" ] || [ ! -e "$log" ]; then', '    if [ ! -e "$log" ]; then')],
     [SIM + "test_con_gate_verbose_no_hay_log_y_no_se_reintenta_AC_074_12"]),
    ("sin log del intento no se reintenta (AC-074.12)", "sin log se reintenta", GATE,
     [('    if [ -n "${GATE_VERBOSE:-}" ] || [ ! -e "$log" ]; then', '    if false; then')],
     [SIM + "test_con_gate_verbose_no_hay_log_y_no_se_reintenta_AC_074_12"]),
    ("los logs de los pasos son de la corrida", "la carpeta de logs es la de todos (TMPDIR)", GATE,
     [('LOG_DIR="$(mktemp -d "${TMPDIR:-/tmp}/wma-gate-logs.XXXXXX")"', 'LOG_DIR="${TMPDIR:-/tmp}"')],
     [SIM + "test_dos_corridas_no_comparten_carpeta_de_logs",
      SIM + "test_un_log_ajeno_con_el_nombre_viejo_ni_se_lee_ni_se_pisa",
      SIM + "test_el_log_de_un_paso_rojo_queda_en_una_carpeta_propia_de_la_corrida"]),
    ("el log de un rojo sobrevive", "cleanup borra los logs aun en rojo", GATE,
     [('if [ "$rc" -eq 0 ]; then rm -rf "$LOG_DIR"; else rmdir "$LOG_DIR" 2>/dev/null; fi', 'rm -rf "$LOG_DIR"')],
     [SIM + "test_el_log_de_un_paso_rojo_queda_en_una_carpeta_propia_de_la_corrida"]),
    ("el verde no deja basura", "cleanup no borra los logs en verde", GATE,
     [('if [ "$rc" -eq 0 ]; then rm -rf "$LOG_DIR"; else rmdir "$LOG_DIR" 2>/dev/null; fi', 'rmdir "$LOG_DIR" 2>/dev/null')],
     [VERDE + "test_no_deja_archivos_temporales"]),
    ("un rojo sin logs no deja carpeta", "cleanup no quita la carpeta vacia", GATE,
     [('if [ "$rc" -eq 0 ]; then rm -rf "$LOG_DIR"; else rmdir "$LOG_DIR" 2>/dev/null; fi', 'if [ "$rc" -eq 0 ]; then rm -rf "$LOG_DIR"; fi')],
     [ARBOL + "test_skip_worktree_y_assume_unchanged_no_atestan_antes_de_correr_AC_074_12"]),
    ("el log que se mira es el del intento (AC-074.12)", "se mira el log de otro paso", GATE,
     [('    local log="$LOG_DIR/wma-gate-${gate}-${label}.log"\n    STEP_LIMIT="$SIM_STEP_TIMEOUT"', '    local log="$LOG_DIR/wma-gate-${gate}-audit.log"\n    STEP_LIMIT="$SIM_STEP_TIMEOUT"')],
     [SIM + "test_el_timeout_del_paso_reintenta_aunque_el_log_este_vacio_AC_074_12",
      SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("la falla sin reintento se dice y es roja (AC-074.12)", "sin reintento no dice nada", GATE,
     [("        printf '     sin reintento: %s\\n' \"$SIM_MOTIVO\"\n", "")],
     [SIM + "test_una_falla_que_no_se_reconoce_es_rojo_sin_reintento_AC_074_12"]),
    ("la falla sin reintento se dice y es roja (AC-074.12)", "sin reintento devuelve verde", GATE,
     [('        STEP_LIMIT=""\n        return 1\n    fi\n    printf \'     el paso toca el simulador y no respondio', '        STEP_LIMIT=""\n        return 0\n    fi\n    printf \'     el paso toca el simulador y no respondio')],
     [SIM + "test_una_falla_que_no_se_reconoce_es_rojo_sin_reintento_AC_074_12"]),
    ("el harness también reintenta sólo lo reconocible (AC-074.12)", "el harness reintenta toda falla", GATE,
     [('    if ! sim_reintentable "$LAST_RC" "$log"; then\n', '    if false; then\n')],
     [SIM + "test_el_harness_con_una_falla_sin_firma_no_reintenta_AC_074_12"]),
    ("un test fallado en formato Kotlin/Native o JVM (AC-074.12)", "el formato `Clase.test[target] FAILED` no se reconoce", GATE,
     [("-e '^[^>[:space:]].*(\\[[A-Za-z0-9_]+\\]| > .+) FAILED$'", "-e 'ZZZ-nunca'")],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("un test fallado en formato Gradle (AC-074.12)", "«N tests completed, M failed» no se reconoce", GATE,
     [("-e '^[0-9]+ tests? completed, [0-9]+ failed'", "-e 'ZZZ-nunca'")],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("un test fallado en formato Gradle (AC-074.12)", "«There were failing tests» no se reconoce", GATE,
     [("-e 'There were failing tests'", "-e 'ZZZ-nunca'")],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("un test fallado en formato gtest (AC-074.12)", "«[  FAILED  ]» no se reconoce", GATE,
     [("-e '^\\[  FAILED  \\]'", "-e 'ZZZ-nunca'")],
     [SIM + "test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12"]),
    ("el `> Task :x FAILED` no es un test fallado (AC-074.12)", "la tarea fallada cuenta como test fallado", GATE,
     [("-e '^[^>[:space:]].*(\\[[A-Za-z0-9_]+\\]| > .+) FAILED$'", "-e ' FAILED$'")],
     [SIM + "test_la_falla_de_la_tarea_de_un_simulador_colgado_se_reintenta_AC_074_12"]),
    ("la firma «CoreSimulatorService connection became invalid» de CoreSimulator reintenta (AC-074.12)", "la firma ya no se reconoce", GATE,
     [("    'CoreSimulatorService connection became invalid'\n", "    'ZZZ-nunca'\n")],
     [SIM + "test_cada_firma_de_coresimulator_reintenta_AC_074_12"]),
    ("la firma «CoreSimulatorService connection interrupted» de CoreSimulator reintenta (AC-074.12)", "la firma ya no se reconoce", GATE,
     [("    'CoreSimulatorService connection interrupted'\n", "    'ZZZ-nunca'\n")],
     [SIM + "test_cada_firma_de_coresimulator_reintenta_AC_074_12"]),
    ("la firma «Unable to connect to CoreSimulatorService» de CoreSimulator reintenta (AC-074.12)", "la firma ya no se reconoce", GATE,
     [("    'Unable to connect to CoreSimulatorService'\n", "    'ZZZ-nunca'\n")],
     [SIM + "test_cada_firma_de_coresimulator_reintenta_AC_074_12"]),
    ("la firma «Failed to load CoreSimulatorService» de CoreSimulator reintenta (AC-074.12)", "la firma ya no se reconoce", GATE,
     [("    'Failed to load CoreSimulatorService'\n", "    'ZZZ-nunca'\n")],
     [SIM + "test_cada_firma_de_coresimulator_reintenta_AC_074_12"]),
    ("la firma «not connected to CoreSimulatorService» de CoreSimulator reintenta (AC-074.12)", "la firma ya no se reconoce", GATE,
     [("    'not connected to CoreSimulatorService'\n", "    'ZZZ-nunca'\n")],
     [SIM + "test_cada_firma_de_coresimulator_reintenta_AC_074_12"]),
]


def preparar(destino, fuente):
    for rel in (GATE, HARNESS, KTS, ATT, RUN, TGA):
        origen = os.path.join(fuente, rel)
        os.makedirs(os.path.dirname(os.path.join(destino, rel)), exist_ok=True)
        shutil.copy2(origen, os.path.join(destino, rel))


def correr(fuente, tests):
    env = dict(os.environ, GATE_STUBS_FUENTE=fuente)
    try:
        p = subprocess.run([sys.executable, TEST] + list(tests), cwd=REPO, env=env,
                           capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    return p.returncode, p.stdout + p.stderr


def mutar(tmp, i, mutante):
    nombre, archivo, sustituciones, tests = mutante[1], mutante[2], mutante[3], mutante[4]
    destino = os.path.join(tmp, "m%d" % i)
    preparar(destino, REPO)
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
        rc, out = correr(destino, [t])
        if rc != 0:
            caen.append(t)
    return caen


def nombres_validos(tests):
    spec = importlib.util.spec_from_file_location("test_gate_stubs", TEST)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    malos = []
    for t in tests:
        suite = unittest.defaultTestLoader.loadTestsFromName(t, modulo)
        if any(x.__class__.__name__ == "_FailedTest" for x in suite) or suite.countTestCases() == 0:
            malos.append(t)
    return malos


def anclas_rotas():
    """Los mutantes cuya ancla no aparece exactamente una vez. Se mira antes de correr nada: un cambio en gate.sh que
    corre un ancla se ve en un segundo y no después de media hora de tests."""
    rotas = []
    for guarda, nombre, archivo, cambios, _ in MUTANTES:
        with open(os.path.join(REPO, archivo), encoding="utf-8") as f:
            texto = f.read()
        for ancla, reemplazo in cambios:
            if texto.count(ancla) != 1:
                rotas.append("%s: el ancla aparece %d veces" % (nombre, texto.count(ancla)))
                break
            texto = texto.replace(ancla, reemplazo)
    return rotas


def main(argv):
    solo = []
    while argv[:1] == ["--solo"] and len(argv) >= 2:
        solo.append(argv[1])
        argv = argv[2:]
    if argv not in ([], ["--lista"]):
        print("uso: mutate-gate.py [--solo TEXTO]... [--lista]", file=sys.stderr)
        return 2
    rotas = anclas_rotas()
    if rotas:
        print("ERROR del corredor: anclas rotas:\n  %s" % "\n  ".join(rotas), file=sys.stderr)
        return 2
    mutantes = [m for m in MUTANTES if not solo or any(t in m[0] or t in m[1] for t in solo)]
    if not mutantes:
        print("ningún mutante coincide con --solo", file=sys.stderr)
        return 2
    if argv:
        for m in mutantes:
            print("%s | %s | %s" % (m[0], m[1], ", ".join(m[4])))
        return 0
    especificos = sorted({t for m in mutantes for t in m[4]})
    malos = nombres_validos(especificos)
    if malos:
        print("ERROR del corredor: tests que no existen: %s" % ", ".join(malos), file=sys.stderr)
        return 2
    tmp = tempfile.mkdtemp(prefix="wma-mutate-gate.")
    try:
        base = os.path.join(tmp, "base")
        preparar(base, REPO)
        rc, out = correr(base, especificos)
        if rc != 0:
            print("ROJO sin mutar:\n%s\nel corredor exige verde antes de mutar" % out[-3000:], file=sys.stderr)
            return 2
        print("sin mutar: %d tests nombrados, verdes" % len(especificos), flush=True)

        with concurrent.futures.ThreadPoolExecutor(max_workers=TRABAJADORES) as ex:
            futuros = [ex.submit(mutar, tmp, i, m) for i, m in enumerate(mutantes)]
            resultados = []
            for fut in futuros:
                try:
                    resultados.append(fut.result())
                except ErrorDelCorredor as e:
                    print("ERROR del corredor: %s" % e, file=sys.stderr)
                    for f in futuros:
                        f.cancel()
                    return 2

        print("\n| guarda | mutante | test que cae |\n|---|---|---|")
        sobrevivientes = []
        for (guarda, nombre, _, _, _), caen in zip(mutantes, resultados):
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
