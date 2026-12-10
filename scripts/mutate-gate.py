#!/usr/bin/env python3
# ============================================================================
# Los mutantes de gate.sh, build-harness.sh, del `device` de Gradle y de lo que gate-attestation.py hace
# visible en gate.sh (REQ-074 S2: AC-074.2, .4, .5, .8 y .12).
#
#   python3 scripts/mutate-gate.py [--lista]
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
     [("kill -TERM $$ 2>/dev/null )", "kill -9 $$ 2>/dev/null )")],
     [SIM + "test_timeout_global_limpia_y_sale_distinto_de_cero_AC_074_12"]),
    ("los pasos corren en segundo plano con wait (D46)", "paso en primer plano: el trap espera al paso", GATE,
     [('    else\n        "$@" > "$log" 2>&1 &\n    fi\n    pid=$!\n    wait "$pid"; rc=$?',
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
     [("    if ! gate_guardrails; then GUARD=rojo; RC=1; nota_fallo; fi", "    if ! gate_guardrails; then RC=1; nota_fallo; fi")],
     [AFE + "test_guardrails_rojos_atestan_las_verdes_y_dejan_los_campos_viejos_AC_074_4"]),
    ("los guardrails corren siempre (AC-074.4)", "--afectados sin guardrails", GATE,
     [("    if ! gate_guardrails; then GUARD=rojo; RC=1; nota_fallo; fi", "    GUARD=verde")],
     [AFE + "test_una_rama_que_solo_toca_harness_corre_guardrails_build_e_ios_AC_074_4"]),
    ("--only nunca atesta (D44)", "--only verde también registra", GATE,
     [('if [ "$MODE" != only ] || [ "$(resultado_celda "$ONLY")" = rojo ]; then', "if true; then")],
     [AFE + "test_only_verde_no_atesta_ni_enmienda_AC_074_4"]),
    ("--only no enmienda (D44)", "--only rojo enmienda", GATE,
     [("    if [ \"$MODE\" = only ]; then\n        printf '  (--only: la entrada vigente de %s se borro del archivo; no se commitea)\\n' \"$ONLY\"\n    elif [ \"$DO_AMEND\" -eq 1 ]; then",
       "    if false; then\n        :\n    elif [ \"$DO_AMEND\" -eq 1 ]; then")],
     [AFE + "test_only_rojo_borra_su_entrada_vigente_y_lo_dice_AC_074_4"]),
    ("--only rojo borra sólo con el árbol limpio (D44)", "borra con árbol sucio", GATE,
     [('        if [ "$ARRANCO_LIMPIO" -ne 1 ]; then\n', '        if false; then\n'),
      ('        elif [ -n "$DIRT" ]; then\n            DRIFT="el arbol de trabajo se ensucio MIENTRAS corria la celda"', '        elif false; then\n            DRIFT="el arbol de trabajo se ensucio MIENTRAS corria la celda"')],
     [AFE + "test_only_rojo_con_arbol_sucio_no_toca_la_atestacion_AC_074_4"]),
    ("con deriva no se escribe nada (D42)", "escribir con deriva", GATE,
     [('    if [ -n "$DRIFT" ]; then\n        ATT_MOTIVO="$DRIFT"', '    if false; then\n        ATT_MOTIVO="$DRIFT"')],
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
]


def preparar(destino, fuente):
    for rel in (GATE, HARNESS, KTS, ATT):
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


def main(argv):
    if argv not in ([], ["--lista"]):
        print("uso: mutate-gate.py [--lista]", file=sys.stderr)
        return 2
    if argv:
        for m in MUTANTES:
            print("%s | %s | %s" % (m[0], m[1], ", ".join(m[4])))
        return 0
    especificos = sorted({t for m in MUTANTES for t in m[4]})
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
            futuros = [ex.submit(mutar, tmp, i, m) for i, m in enumerate(MUTANTES)]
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
    sys.exit(main(sys.argv[1:]))
