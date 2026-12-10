#!/usr/bin/env python3
# ============================================================================
# Los mutantes de gate.sh, build-harness.sh y del `device` de Gradle (REQ-074 S2: AC-074.2 y
# AC-074.12).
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
TIMEOUT = 1500
TRABAJADORES = 3

VERDE = "TestCorridaVerde."
SIM = "TestSimuladorPropio."
AUD = "TestAuditoria."
ARBOL = "TestArbolLimpio."
HARN = "TestBuildHarness."
EST = "TestEstaticos."


class ErrorDelCorredor(Exception):
    pass


# (guarda, mutante, archivo, [(ancla, reemplazo)], [tests que lo cazan])
MUTANTES = [
    ("sin `shutdown all` (AC-074.12)", "`shutdown all` de vuelta", GATE,
     [("    sim_orphans\nfi\n", "    sim_orphans\n    xcrun simctl shutdown all >/dev/null 2>&1\nfi\n")],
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
]


def preparar(destino, fuente):
    for rel in (GATE, HARNESS, KTS):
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
