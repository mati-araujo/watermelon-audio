#!/usr/bin/env python3
# ============================================================================
# El test de scripts/gate.sh y scripts/build-harness.sh con los pasos caros en
# stubs (REQ-074 S2: AC-074.2 y AC-074.12).
#
#   python3 scripts/test-gate-stubs.py [TestClase[.test_caso]]
#
# Corre en ubuntu y en la Mac, sin toolchain: sólo git, bash y python3. Cada caso
# arma un clon descartable del repo con los pasos caros reemplazados por stubs
# COMMITEADOS EN EL CLON y un PATH con `xcrun`, `xcodebuild`, `cmake`, `ninja`,
# `g++` de MinGW, `killall`, `pkill`, `uname` y `nm` falsos. `gate.sh` no sabe que
# corre así: no hay variable ni rama de test en él.
#
# CÓMO SE AGREGA UN CASO (el armado es reusable):
#
#   c = Clon()                       # un clon nuevo, con su estado y su PATH
#   self.addCleanup(c.borrar)
#   c.plan("gradlew", "iosSimulatorArm64Test", "fail", "ok")   # qué hace cada llamada que lo contiene
#   r = c.correr("--only", "ios")    # r.rc, r.salida; bash="/bin/bash" para el 3.2 de macOS
#   c.llamadas("gradlew")            # lo que se llamó, en orden: [{clave, argv, cwd, udid_env}]
#   c.simctl()                       # sólo las llamadas a simctl: argv sin el "simctl"
#   c.sims()                         # el estado de los simuladores falsos (hay uno AJENO encendido)
#   c.agregar_sim(nombre, estado)    # otro simulador, devuelve su UDID
#   c.techos(simctl=5, paso=4, global_=30)   # commitea un gate.sh con los techos bajados
#   p = c.iniciar("--only", "ios")   # sin esperar: para mandarle una señal a mitad de un paso
#   c.esperar(c.hay_colgados)        # espera a que un stub quede colgado en su acción "hang"
#   c.git_falso("ensuciar-indice")   # un `git` delante del real (ver sus comportamientos: amend, lock del índice)
#   c.date_que_se_cuelga_con_simulador()   # una llamada en primer plano que ningún trap interrumpe, dentro del techo
#
# Una acción del plan es "ok", "fail", "rc:N", "hang" (se cuelga hasta que lo maten y anota su
# pid), "sh:COMANDO" (corre el comando en el clon y sale 0), "falla:TEXTO" (imprime TEXTO y sale 1: lo que dice el log de
# un paso que falla) "texto-y-hang:TEXTO" (lo imprime y se cuelga) o "senal:NOMBRE[:TEXTO]" (imprime TEXTO y se mata con esa señal;
# los tests usan KILL, rc 137, porque SEGV deja crash reports reales en el sistema); la última se repite. Sólo para `xcrun simctl create`:
# "crea-y-cuelga" (lo crea y se cuelga antes de imprimir el UDID) y "tarde:N" (se cuelga y N segundos después otro
# proceso, huérfano, lo crea: CoreSimulator terminando cuando el cliente ya murió). La CLAVE es la
# del stub: "gradlew", "build-ios.sh", "build-harness.sh", "run-cpp-tests.sh", "windows-cross/check.py",
# "check:<archivo>", "xcrun simctl <subcomando>", "affected-gates:auditar", "affected-gates:trazar" (con "rc:4", la traza
# perdida: el comando salió 0 y no se escribe la traza) y "xcodebuild".
#
# Los scripts del clon que NO son caros (gate-digest.py, y build-harness.sh en su propio test) son
# los reales. `scripts/affected-gates.py` queda envuelto: --auditar y --trazar son del stub (las
# partes caras: ninja, Gradle, sandbox-exec) y todo lo demás va al real, que queda en
# scripts/affected-gates-real.py. El corredor de mutantes apunta GATE_STUBS_FUENTE a una copia
# mutada de los archivos bajo prueba.
# ============================================================================
import atexit
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

AQUI = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(AQUI)
FUENTE = os.environ.get("GATE_STUBS_FUENTE") or REPO
BAJO_PRUEBA = ("scripts/gate.sh", "scripts/build-harness.sh", "audio/build.gradle.kts", "scripts/gate-attestation.py",
               "scripts/run-cpp-tests.sh", "scripts/test-gate-attestation.py")
AJENO = "00000000-0000-4000-8000-0000000000AA"
# Mensajes reales de CoreSimulator.framework (Xcode 26): los que gate.sh toma por «CoreSimulator no responde».
FIRMAS_DE_CORESIMULATOR = ("CoreSimulatorService connection became invalid", "CoreSimulatorService connection interrupted",
                           "Unable to connect to CoreSimulatorService", "Failed to load CoreSimulatorService",
                           "not connected to CoreSimulatorService")
CELDAS = ("build", "ios", "cpp-tests-macos", "windows-cross")
CAROS = ("gradlew", "build-ios.sh", "build-harness.sh", "run-cpp-tests.sh", "windows-cross/check.py")
OCHO = ("lints", "cpp-tests", "cpp-tests-asan", "cpp-tests-tsan", "build", "windows-cross", "cpp-tests-macos", "ios")

_bash_del_path = shutil.which("bash") or "bash"
BASHES = ["bash"]
if os.path.exists("/bin/bash") and os.path.realpath("/bin/bash") != os.path.realpath(_bash_del_path):
    BASHES.append("/bin/bash")  # el 3.2 de macOS: lo que corre quien escribe `/bin/bash scripts/gate.sh`


# ---------------------------------------------------------------------------
# Lo que ejecutan los stubs (se escribe en el estado de cada caso: lib.py)
# ---------------------------------------------------------------------------
LIB = r'''
import contextlib, fcntl, json, os, re, shlex, signal, subprocess, sys, time, uuid

STATE = os.environ["STUB_STATE"]


def pins():
    return json.load(open(os.environ["STUB_PINS"]))


def rt_id():
    return "com.apple.CoreSimulator.SimRuntime.iOS-" + pins()["simulator_runtime"].replace(".", "-")


@contextlib.contextmanager
def bloqueo():
    with open(os.path.join(STATE, "estado.lock"), "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        ruta = os.path.join(STATE, "estado.json")
        with open(ruta) as f:
            st = json.load(f)
        try:
            yield st
        finally:
            with open(ruta, "w") as f:
                json.dump(st, f)


def registrar(clave, argv, **extra):
    reg = {"clave": clave, "argv": argv, "cwd": os.getcwd(),
           "udid_env": os.environ.get("WMA_SIMULATOR_UDID"), "ci": os.environ.get("CI")}
    reg.update(extra)
    with open(os.path.join(STATE, "llamadas.jsonl"), "a") as f:
        f.write(json.dumps(reg) + "\n")


def accion(clave, argv):
    plan = json.load(open(os.path.join(STATE, "plan.json")))
    linea = " ".join(argv)
    with bloqueo() as st:
        for i, r in enumerate(plan):
            if r["clave"] == clave and r.get("contiene", "") in linea:
                usados = st["usados"].get(str(i), 0)
                st["usados"][str(i)] = usados + 1
                return r["acciones"][min(usados, len(r["acciones"]) - 1)]
    return "ok"


def ejecutar(acc):
    if acc == "ok":
        return 0
    if acc == "fail":
        print("stub: falla pedida por el plan", file=sys.stderr)
        return 1
    if acc.startswith("rc:"):
        return int(acc[3:])
    if acc.startswith("falla:"):
        print(acc[6:], file=sys.stderr)
        return 1
    if acc.startswith("texto-y-hang:"):
        print(acc[13:], file=sys.stderr, flush=True)
        acc = "hang"
    if acc == "hang":
        with open(os.path.join(STATE, "colgados.pids"), "a") as f:
            f.write("%d\n" % os.getpid())
        while True:
            time.sleep(1)
    if acc.startswith("senal:"):
        nombre, _, texto = acc[6:].partition(":")
        if texto:
            print(texto, file=sys.stderr, flush=True)
        os.kill(os.getpid(), getattr(signal, "SIG" + nombre))
        time.sleep(30)
    if acc.startswith("sh:"):
        subprocess.call(acc[3:], shell=True)
        return 0
    raise SystemExit("acción desconocida: %r" % acc)


def diferido(argv, segundos):
    """Un `create` que CoreSimulator termina cuando el cliente ya murio: otro proceso, fuera de la sesion y huerfano."""
    cmd = "(sleep %s; exec %s %s diferido %s) >/dev/null 2>&1 &" % (
        segundos, sys.executable, os.environ["STUB_LIB"], shlex.quote(json.dumps(argv)))
    subprocess.Popen(["sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def simctl(argv, tarde=False):
    sub, resto = argv[0], argv[1:]
    acc = "ok" if tarde else accion("xcrun simctl " + sub, argv)
    if acc == "crea-y-cuelga":  # lo crea y se cuelga antes de decirle el UDID a nadie
        sys.stdout = open(os.devnull, "w")
        simctl(argv, tarde=True)
        acc = "hang"
    elif acc.startswith("tarde:"):  # lo crea N segundos despues, aunque el cliente ya no este
        diferido(argv, acc[6:])
        acc = "hang"
    rc = ejecutar(acc)
    if rc != 0:
        return rc
    rt = rt_id()
    with bloqueo() as st:
        sims = st["sims"]

        def buscar(u):
            return next((s for s in sims if s["udid"] == u), None)

        def invalido(u):
            print("Invalid device: %s" % u, file=sys.stderr)
            return 164

        if sub == "list":
            if resto[:1] == ["runtimes"]:
                v = pins()["simulator_runtime"]
                print(json.dumps({"runtimes": [{"version": v, "identifier": rt, "platform": "iOS",
                                                "isAvailable": True, "name": "iOS " + v}]}))
            else:
                solo = [s for s in sims if "booted" not in resto or s["state"] == "Booted"]
                print(json.dumps({"devices": {rt: [dict(s, isAvailable=True) for s in solo]}}))
            return 0
        if sub == "create":
            if len(resto) < 3 or "SimDeviceType" not in resto[1] or resto[2] != rt:
                print("Invalid runtime or device type: %r" % (resto,), file=sys.stderr)
                return 164
            u = str(uuid.uuid4()).upper()
            sims.append({"udid": u, "name": resto[0], "state": "Shutdown"})
            st["creados"].append(u)
            print(u)
            return 0
        s = buscar(resto[0]) if resto else None
        if sub == "shutdown" and resto[:1] == ["all"]:
            for x in sims:
                x["state"] = "Shutdown"
            return 0
        if sub in ("boot", "bootstatus", "shutdown", "delete", "terminate", "install", "launch", "spawn"):
            if s is None:
                return invalido(resto[0] if resto else "")
        if sub == "boot":
            if s["state"] == "Booted":
                print("Unable to boot device in current state: Booted", file=sys.stderr)
                return 149
            s["state"] = "Booted"
        elif sub == "bootstatus":
            if s["state"] != "Booted" and "-b" in resto:
                s["state"] = "Booted"
        elif sub == "shutdown":
            if s["state"] != "Booted":
                print("Unable to shutdown device in current state: Shutdown", file=sys.stderr)
                return 149
            s["state"] = "Shutdown"
        elif sub == "delete":
            if s["state"] == "Booted":
                print("Unable to delete device in current state: Booted", file=sys.stderr)
                return 149
            sims.remove(s)
        elif sub in ("terminate", "install", "launch", "spawn"):
            if s["state"] != "Booted":
                print("Unable to %s device in current state: Shutdown" % sub, file=sys.stderr)
                return 149
            if sub == "launch":
                print("%s: %s" % (resto[1], os.environ["STUB_ALIVE_PID"]))
    return 0


def xcrun(argv):
    if argv[:1] == ["clang"]:
        print(pins()["clang"])
        return 0
    if "--show-sdk-version" in argv:
        print(pins()["ios_sdk"])
        return 0
    if argv[:1] == ["simctl"]:
        return simctl(argv[1:])
    return 0


def uname(argv):
    if argv == ["-s"]:
        print("Darwin")
        return 0
    os.execv("/usr/bin/uname", ["uname"] + argv)


def gradlew(argv):
    if argv == ["--version"]:
        print("Launcher JVM:  %s (Eclipse Adoptium 17+19)" % pins()["launcher_jvm"])
        return 0
    rc = ejecutar(accion("gradlew", argv))
    if rc == 0 and any("linkDebugFrameworkIosSimulatorArm64" in a for a in argv):
        d = "harness/build/bin/iosSimulatorArm64/debugFramework/HarnessKit.framework"
        os.makedirs(d + "/Headers", exist_ok=True)
        open(d + "/HarnessKit", "w").write("falso\n")
        open(d + "/Headers/HarnessKit.h", "w").write("+ (UIViewController *)MainViewController;\n")
    return rc


def affected_gates(argv):
    if "--trazar" in argv:
        salida = argv[argv.index("--salida") + 1]
        rc = subprocess.call(argv[argv.index("--") + 1:])
        if rc == 0:
            rc = ejecutar(accion("affected-gates:trazar", argv))  # "rc:4": la traza perdida
            if rc != 0:
                return rc
        token = uuid.uuid4().hex
        with open(salida, "w") as f:
            f.write("# traza falsa\n%s\n" % token)
        registrar("affected-gates:traza", argv, salida=salida, token=token)
        return rc
    celda = argv[argv.index("--auditar") + 1]
    traza = argv[argv.index("--traza") + 1] if "--traza" in argv else None
    contenido = open(traza).read() if traza and os.path.exists(traza) else None
    registrar("affected-gates:auditoria", argv, celda=celda, traza=traza, contenido=contenido)
    return ejecutar(accion("affected-gates:auditar", argv))


def ctest_falso(args):
    """Lo que deja ctest: su salida y Testing/Temporary/LastTest.log. Args: tests:por_recurso:otros[:sinlog,cuenta]."""
    n, por_recurso, otros = int(args[0]), int(args[1]), int(args[2])
    flags = args[3].split(",") if len(args) > 3 else []
    msgs = {}
    for i in range(por_recurso):
        msgs[i] = "sin GeneralUser_GS.sf3 (WMA_GENERALUSER_SF3 o el checkout hermano de NoisyPad)"
    for i in range(por_recurso, por_recurso + otros):
        msgs[i] = "el costo se mide en un build optimizado (este build es -O0)"
    log = ["Start testing: Dec 09 20:33 -03\n----------------------------------------------------------\n"]
    sal = ["Test project %s/audio/src/main/cpp/tests/build\n" % os.getcwd()]
    for i in range(n):
        nombre = "Suite.caso%d" % (i + 1)
        if i in msgs:
            salida = "[ RUN      ] %s\nf.cpp:497: Skipped\n%s\n\n[  SKIPPED ] %s (0 ms)\n" % (nombre, msgs[i], nombre)
            razon = "Test Pass Reason:\nSkip regular expression found in output. Regex=[\\[  SKIPPED \\]]\n"
            sal.append("%d/%d Test #%d: %s ...***Skipped   0.01 sec\n" % (i + 1, n, i + 1, nombre))
        else:
            salida = "[ RUN      ] %s\n[       OK ] %s (0 ms)\n" % (nombre, nombre)
            razon = "Test Passed.\n"
            sal.append("%d/%d Test #%d: %s ........   Passed    0.01 sec\n" % (i + 1, n, i + 1, nombre))
        log.append(("%d/%d Testing: %s\n%d/%d Test: %s\nCommand: \"/x/t\"\nDirectory: /x\n\"%s\" start time: Dec 09 20:33 -03\n"
                    "Output:\n----------------------------------------------------------\n%s<end of output>\nTest time =   0.01 sec\n"
                    "----------------------------------------------------------\n%s\"%s\" end time: Dec 09 20:33 -03\n"
                    "----------------------------------------------------------\n\n") % (
            i + 1, n, nombre, i + 1, n, nombre, nombre, salida, razon, nombre))
    log.append("End testing: Dec 09 20:33 -03\n")
    if "sinlog" not in flags:
        # Lo que hace run-cpp-tests.sh: ctest deja el log, el script lo copia al build dir, y su `ctest -N` (el que
        # cuenta los tests) lo pisa con uno vacio. Quien lea el original lee el vacio.
        build = "audio/src/main/cpp/tests/build"
        d = build + "/Testing/Temporary"
        os.makedirs(d, exist_ok=True)
        open(build + "/LastTest.suite.log", "w").write("".join(log))
        open(d + "/LastTest.log", "w").write("")
    sal.append("\n100%% tests passed, 0 tests failed out of %d\n\nTotal Test time (real) =   0.05 sec\n" % (n + (1 if "cuenta" in flags else 0)))
    if msgs:
        sal.append("\nThe following tests did not run:\n")
        for i in sorted(msgs):
            sal.append("\t%3d - Suite.caso%d (Skipped)\n" % (i + 1, i + 1))
    sys.stdout.write("".join(sal))
    return 0


def main(clave, argv):
    registrar(clave, argv)
    p = pins()
    if clave == "diferido":
        return simctl(json.loads(argv[0]), tarde=True)
    if clave == "xcrun":
        return xcrun(argv)
    if clave == "gradlew":
        return gradlew(argv)
    if clave == "affected-gates":
        return affected_gates(argv)
    if clave == "uname":
        return uname(argv)
    if clave == "xcodebuild" and "-version" in argv:
        m = re.match(r"(\S+) \((\S+)\)", p["xcode"])
        print("Xcode %s\nBuild version %s" % m.groups())
        return 0
    if clave == "cmake" and "--version" in argv:
        print("cmake version %s\n\nCMake suite maintained and supported by Kitware" % p["cmake"])
        return 0
    if clave == "ninja" and "--version" in argv:
        print(p["ninja"])
        return 0
    if clave == "g++" and "-dumpfullversion" in argv:
        print(p["mingw_w64_gcc"])
        return 0
    if clave in ("killall", "pkill"):
        return 0
    if clave == "nm":
        for i in range(120):
            print("0000000000000000 T _wma_f%d" % i)
        return 0
    if clave == "run-cpp-tests.sh":
        acc = accion(clave, argv)
        if acc.startswith("ctest:") or acc == "ok":
            return ctest_falso((acc[6:] if acc != "ok" else "5:0:0").split(":"))
        return ejecutar(acc)
    return ejecutar(accion(clave, argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
'''

STUB_SH = '#!/usr/bin/env bash\nexec python3 "$STUB_LIB" %s "$@"\n'
STUB_PY = ('#!/usr/bin/env python3\nimport os, sys\n'
           'os.execv(sys.executable, [sys.executable, os.environ["STUB_LIB"], %r] + sys.argv[1:])\n')
ENVUELTO = '''#!/usr/bin/env python3
# --auditar y --trazar son del stub; lo demás, el filtro real. Importado como módulo (lo hace
# gate-attestation.py) expone el del filtro real.
import os, sys
aqui = os.path.dirname(os.path.abspath(__file__))
real = os.path.join(aqui, "affected-gates-real.py")
if __name__ == "__main__":
    if "--auditar" in sys.argv or "--trazar" in sys.argv:
        os.execv(sys.executable, [sys.executable, os.environ["STUB_LIB"], "affected-gates"] + sys.argv[1:])
    os.execv(sys.executable, [sys.executable, real] + sys.argv[1:])
else:
    import importlib.util
    spec = importlib.util.spec_from_file_location("affected_gates_real", real)
    modulo = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = modulo
    spec.loader.exec_module(modulo)
    globals().update({k: v for k, v in vars(modulo).items() if not k.startswith("__")})
'''

# archivo del clon -> clave del stub
CAROS_SH = {
    "gradlew": "gradlew",
    "scripts/build-ios.sh": "build-ios.sh",
    "scripts/build-harness.sh": "build-harness.sh",
    "scripts/run-cpp-tests.sh": "run-cpp-tests.sh",
    "scripts/test-touches-native.sh": "check:test-touches-native.sh",
}
CAROS_PY = {
    "scripts/windows-cross/check.py": "windows-cross/check.py",
    "scripts/diff-published-artifact.py": "check:diff-published-artifact.py",
}
HERRAMIENTAS = ("xcrun", "xcodebuild", "cmake", "ninja", "x86_64-w64-mingw32-g++", "killall", "pkill", "uname", "nm")
CLAVE_HERRAMIENTA = {"x86_64-w64-mingw32-g++": "g++"}


# ---------------------------------------------------------------------------
# El armado
# ---------------------------------------------------------------------------
def git(*args, cwd=None):
    p = subprocess.run(("git",) + args, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), p.stderr.strip()))
    return p.stdout


def _escribir(ruta, texto, modo=0o755):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w") as f:
        f.write(texto)
    os.chmod(ruta, modo)


def _leer(ruta):
    with open(ruta) as f:
        return f.read()


def _json(ruta):
    return json.loads(_leer(ruta))


def _guardar(ruta, dato):
    with open(ruta, "w") as f:
        json.dump(dato, f)


def documento_de_partida(clon):
    """El documento con que parten los casos: el de HEAD sin entradas por celda (el esquema viejo), o, si HEAD no trae
    atestación (una rama cortada antes de que existiera), uno sembrado con los campos viejos de una corrida completa."""
    ruta = os.path.join(clon, ".github/local-gate.json")
    if os.path.exists(ruta):
        doc = _json(ruta)
        doc.pop("celdas", None)
        return doc
    pins = {k: v for k, v in _json(os.path.join(clon, ".github/toolchain-pins.json")).items() if not k.startswith("_")}
    return {"_comment": "semilla del test", "schema": 1, "digest": "0" * 64,
            "gates": {c: {"status": "pass", "seconds": 1} for c in ("cpp-tests-macos", "ios", "build", "windows-cross")},
            "versions": pins, "total_seconds": 4, "created_utc": "2026-01-01T00:00:00Z", "head": "0" * 40}


def clonar(origen, clon):
    """Un clon parado en una rama. El checkout de un PR en el CI tiene el HEAD suelto y ninguna rama, y su clon lo hereda:
    los casos que cambian de rama, o la sueltan, necesitan partir de una."""
    try:
        git("clone", "--quiet", "--no-hardlinks", "--depth", "1", "file://" + origen, clon)
    except RuntimeError:
        git("clone", "--quiet", "--no-hardlinks", "file://" + origen, clon)
    git("checkout", "--quiet", "-B", "de-partida", cwd=clon)


_BASE = []


def base():
    """El clon con los stubs commiteados; se arma una vez y cada caso lo copia."""
    if _BASE:
        return _BASE[0]
    raiz = tempfile.mkdtemp(prefix="wma-gate-base.")
    atexit.register(shutil.rmtree, raiz, True)
    clon = os.path.join(raiz, "repo")
    clonar(REPO, clon)
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false"),
                 ("core.hooksPath", "/dev/null")):
        git("config", k, v, cwd=clon)
    # Lo que se prueba sale de FUENTE; el resto del clon es el repo real.
    for rel in BAJO_PRUEBA:
        origen = os.path.join(FUENTE, rel)
        if os.path.exists(origen):
            destino = "scripts/build-harness-real.sh" if rel == "scripts/build-harness.sh" else rel
            shutil.copy2(origen, os.path.join(clon, destino))
    shutil.copy2(os.path.join(clon, "scripts/affected-gates.py"), os.path.join(clon, "scripts/affected-gates-real.py"))
    _escribir(os.path.join(clon, "scripts/affected-gates.py"), ENVUELTO)
    for rel, clave in CAROS_SH.items():
        _escribir(os.path.join(clon, rel), STUB_SH % clave)
    for rel, clave in CAROS_PY.items():
        _escribir(os.path.join(clon, rel), STUB_PY % clave)
    for nombre in sorted(os.listdir(os.path.join(clon, "scripts"))):
        if nombre.startswith("check-") and nombre.endswith((".py", ".sh")):
            plantilla = STUB_SH if nombre.endswith(".sh") else STUB_PY
            _escribir(os.path.join(clon, "scripts", nombre), plantilla % ("check:" + nombre))
    # Los casos parten de un documento sin entradas por celda (el esquema viejo): el que gate.sh enmienda en una rama
    # real ya las trae, y entonces «no hay entrada que borrar» y «los campos viejos quedan como estaban» no se podrían probar.
    _escribir(os.path.join(clon, ".github/local-gate.json"),
              json.dumps(documento_de_partida(clon), indent=2, ensure_ascii=False) + "\n", 0o644)
    git("add", "-A", cwd=clon)
    git("commit", "--quiet", "-m", "stubs", cwd=clon)
    _BASE.append(clon)
    return clon


def _como_desde_una_terminal():
    # Quien nos lanzó en segundo plano dejó SIGINT ignorado (y con `nohup`, SIGHUP) y un shell no puede atrapar lo
    # que hereda ignorado; con Ctrl-C o al cerrar la terminal no pasa. El caso prueba lo de la terminal.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGHUP, signal.SIG_DFL)


class Resultado:
    def __init__(self, rc, salida):
        self.rc, self.salida = rc, salida


class Clon:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="wma-gate-caso.")
        self.raiz = os.path.join(self.dir, "repo")
        subprocess.run(["cp", "-R", base(), self.raiz], check=True)
        self.estado = os.path.join(self.dir, "estado")
        self.bin = os.path.join(self.dir, "bin")
        self.tmp = os.path.join(self.dir, "tmp")
        for d in (self.estado, self.bin, self.tmp):
            os.makedirs(d)
        _escribir(os.path.join(self.estado, "lib.py"), LIB, 0o644)
        _escribir(os.path.join(self.estado, "plan.json"), "[]", 0o644)
        _escribir(os.path.join(self.estado, "estado.json"), json.dumps({
            "sims": [{"udid": AJENO, "name": "simulador de otra sesion", "state": "Booted"}],
            "creados": [], "usados": {}}), 0o644)
        for h in HERRAMIENTAS:
            _escribir(os.path.join(self.bin, h), STUB_SH % CLAVE_HERRAMIENTA.get(h, h))
        self.procesos = []

    def borrar(self):
        for p in self.procesos:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # --- el plan y el estado
    def plan(self, clave, contiene, *acciones):
        ruta = os.path.join(self.estado, "plan.json")
        reglas = _json(ruta)
        reglas.append({"clave": clave, "contiene": contiene, "acciones": list(acciones)})
        _guardar(ruta, reglas)

    def sims(self):
        return _json(os.path.join(self.estado, "estado.json"))["sims"]

    def creados(self):
        return _json(os.path.join(self.estado, "estado.json"))["creados"]

    def agregar_sim(self, nombre, estado):
        ruta = os.path.join(self.estado, "estado.json")
        st = _json(ruta)
        u = "%08X-0000-4000-8000-%012X" % (len(st["sims"]) + 1, len(st["sims"]) + 1)
        st["sims"].append({"udid": u, "name": nombre, "state": estado})
        _guardar(ruta, st)
        return u

    def llamadas(self, clave=None):
        ruta = os.path.join(self.estado, "llamadas.jsonl")
        if not os.path.exists(ruta):
            return []
        todas = [json.loads(l) for l in _leer(ruta).splitlines() if l.strip()]
        return [l for l in todas if clave is None or l["clave"] == clave]

    def simctl(self):
        return [l["argv"][1:] for l in self.llamadas("xcrun") if l["argv"][:1] == ["simctl"]]

    def colgados(self):
        ruta = os.path.join(self.estado, "colgados.pids")
        return [int(x) for x in _leer(ruta).split()] if os.path.exists(ruta) else []

    def hay_colgados(self):
        return bool(self.colgados()) and bool(self.creados())

    # --- el repo del clon
    def sh(self, comando):
        return subprocess.run(comando, shell=True, cwd=self.raiz, capture_output=True, text=True)

    def head(self):
        return git("rev-parse", "HEAD", cwd=self.raiz).strip()

    def techos(self, simctl=None, paso=None, global_=None):
        """Commitea un gate.sh con los techos (constantes) bajados; verifica que se aplicó."""
        ruta = os.path.join(self.raiz, "scripts/gate.sh")
        texto = _leer(ruta)
        for nombre, valor in (("SIMCTL_TIMEOUT", simctl), ("SIM_STEP_TIMEOUT", paso), ("GLOBAL_TIMEOUT", global_)):
            if valor is None:
                continue
            texto, n = re.subn(r"(?m)^%s=\d+" % nombre, "%s=%d" % (nombre, valor), texto)
            if n != 1:
                raise RuntimeError("no se encontró la constante %s en gate.sh" % nombre)
        _escribir(ruta, texto, 0o755)
        git("commit", "--quiet", "-am", "techos bajados", cwd=self.raiz)


    # --- la rama de trabajo y la atestación
    def partir_de_master(self):
        """origin/master es el HEAD de ahora: lo que se commitee después es «la rama»."""
        git("update-ref", "refs/remotes/origin/master", "HEAD", cwd=self.raiz)

    def cambiar(self, archivos, mensaje="cambio de la rama"):
        for rel, texto in archivos.items():
            _escribir(os.path.join(self.raiz, rel), texto, 0o644)
        git("add", "-A", cwd=self.raiz)
        git("commit", "--quiet", "-m", mensaje, cwd=self.raiz)

    def ruta_doc(self):
        return os.path.join(self.raiz, ".github/local-gate.json")

    def texto_doc(self):
        return _leer(self.ruta_doc())

    def doc(self):
        return _json(self.ruta_doc())

    def escribir_doc(self, doc):
        """El documento serializado como lo escribe gate-attestation.py: lo que el gate compara byte a byte."""
        _escribir(self.ruta_doc(), json.dumps(doc, indent=2, ensure_ascii=False) + "\n", 0o644)

    def sin_herramienta(self, nombre):
        """La herramienta no existe para el gate: su versión sale vacía. (Un `rm` dejaría pasar la de la máquina.)"""
        _escribir(os.path.join(self.bin, nombre), "#!/bin/sh\nexit 1\n")

    def pins_con(self, **cambios):
        """El env de un clon cuyas herramientas observadas difieren del pin: los stubs leen otros pins."""
        pins = _json(os.path.join(self.raiz, ".github/toolchain-pins.json"))
        pins.update(cambios)
        ruta = os.path.join(self.dir, "pins-observados.json")
        _guardar(ruta, pins)
        return {"STUB_PINS": ruta}

    def git_falso(self, *comportamientos):
        """Un `git` delante del real en el PATH del gate, para lo que el git de verdad no deja pedirle a mitad de una
        corrida. Cada comportamiento es un archivo en el estado del caso:
          ensuciar-indice     antes de todo `git commit`, un archivo ajeno entra al indice (otra terminal)
          alterar-tras-commit después del `git commit`, otro commit cambia README.md
          lock-en-commit      antes de todo `git commit`, existe .git/index.lock
          commit-ajeno        antes de la primera lectura de HEAD con la atestación ya escrita (la del amend), otra
                              terminal commitea: HEAD deja de ser el que probaron los gates
          rama-ajena          lo mismo, pero otra terminal cambia de rama sobre el mismo commit
          commit-ajeno-previo antes de la primera lectura de HEAD con el documento ya armado y todavía sin escribir (la
                              ventana de `registrar`, también con --no-amend), otra terminal commitea
          rama-ajena-previa   lo mismo, pero otra terminal cambia de rama"""
        real = shutil.which("git")
        _escribir(os.path.join(self.bin, "git"), """#!/bin/sh
REAL=%s
E="$STUB_STATE"
if [ "$1" = rev-parse ] && [ "$2" = HEAD ] && [ -f "$E/commit-ajeno" ] && [ ! -f "$E/commit-ajeno-hecho" ] \\
    && ! "$REAL" diff --quiet HEAD -- .github/local-gate.json; then
    : > "$E/commit-ajeno-hecho"; "$REAL" commit -q --allow-empty -m "commit ajeno"
fi
if [ "$1" = rev-parse ] && [ "$2" = HEAD ] && [ -f "$E/rama-ajena" ] && [ ! -f "$E/rama-ajena-hecho" ] \\
    && ! "$REAL" diff --quiet HEAD -- .github/local-gate.json; then
    : > "$E/rama-ajena-hecho"; "$REAL" checkout -q -b otra
fi
if [ "$1" = rev-parse ] && [ "$2" = HEAD ] && { [ -f "$E/commit-ajeno-previo" ] || [ -f "$E/rama-ajena-previa" ]; } \\
    && [ ! -f "$E/previo-hecho" ] && "$REAL" diff --quiet HEAD -- .github/local-gate.json; then
    for f in "$TMPDIR"/wma-gate-work.*/nuevo.json; do
        if [ -s "$f" ]; then
            : > "$E/previo-hecho"
            if [ -f "$E/commit-ajeno-previo" ]; then "$REAL" commit -q --allow-empty -m "commit ajeno"; else "$REAL" checkout -q -b otra; fi
        fi
    done
fi
if [ "$1" = commit ] && [ -f "$E/ensuciar-indice" ]; then echo ajeno > ajeno.txt; "$REAL" add ajeno.txt; fi
if [ "$1" = commit ] && [ -f "$E/lock-en-commit" ]; then : > .git/index.lock; fi
if [ "$1" = commit ] && [ -f "$E/alterar-tras-commit" ]; then
    "$REAL" "$@"; rc=$?
    echo cambio >> README.md; "$REAL" commit -qa --amend --no-edit
    exit $rc
fi
exec "$REAL" "$@"
""" % shlex.quote(real))
        for nombre in comportamientos:
            _escribir(os.path.join(self.estado, nombre), "", 0o644)

    def ps_falso(self, modo):
        """Un `ps` delante del real cuya consulta `-o ppid= -p PID` (la que usan los watchers) falla: la primera vez
        que se pregunta por cada pid (`una-vez`: el techo global y el heartbeat fallan una vez cada uno) o siempre
        (`siempre`). Todo lo demás va al `ps` real. `todo`: ningún `ps` contesta, tampoco el que lista los descendientes."""
        _escribir(os.path.join(self.bin, "ps"), """#!/bin/sh
if [ %s = todo ]; then exit 1; fi
case "$*" in
    *ppid=*-p*)
        if [ %s = siempre ]; then exit 1; fi
        if [ ! -f "$STUB_STATE/ps-fallo-$4" ]; then : > "$STUB_STATE/ps-fallo-$4"; exit 1; fi ;;
esac
exec %s "$@"
""" % (shlex.quote(modo), shlex.quote(modo), shlex.quote(shutil.which("ps"))))

    def date_que_se_cuelga_con_simulador(self):
        """Un `date` delante del real que, con el simulador propio ya creado, se cuelga: el `$(date +%s)` con que `step`
        arranca el primer paso con simulador es una llamada en primer plano de gate.sh que ningún trap puede
        interrumpir, y está pocos segundos después del arranque (dentro del techo global, sin depender de la carga)."""
        _escribir(os.path.join(self.bin, "date"), """#!/bin/sh
if grep -q '"creados": \\["' "$STUB_STATE/estado.json"; then echo $$ >> "$STUB_STATE/colgados.pids"; exec sleep 100000; fi
exec %s "$@"
""" % shlex.quote(shutil.which("date")))

    def caros(self):
        """Los pasos caros que corrieron (`gradlew --version` es observar el toolchain, no una celda)."""
        return [l["clave"] for l in self.llamadas() if l["clave"] in CAROS and l["argv"] != ["--version"]]

    # --- correr
    def env(self, **extra):
        e = {k: v for k, v in os.environ.items()
             if k not in ("CI", "WMA_SIMULATOR_UDID", "GATE_VERBOSE", "GATE_TIMINGS_FILE", "TMPDIR",
                          "WMA_CROSS_PREFIX", "GATE_TIMINGS_DATE", "GATE_TIMINGS_SHA",
                          "WMA_GENERALUSER_SF3", "CTEST_JOBS", "SANITIZE")}
        e.update(PATH=self.bin + os.pathsep + os.environ["PATH"], STUB_STATE=self.estado,
                 STUB_LIB=os.path.join(self.estado, "lib.py"),
                 STUB_PINS=os.path.join(self.raiz, ".github/toolchain-pins.json"),
                 STUB_ALIVE_PID=str(os.getpid()), TMPDIR=self.tmp)
        e.update(extra)
        return e

    def iniciar(self, *args, bash="bash", script="scripts/gate.sh", env=None):
        # A un archivo y no a un pipe: un hijo que sobreviva retendría el pipe y colgaría el test.
        self.salida_ruta = os.path.join(self.dir, "salida-%d.txt" % len(self.procesos))
        with open(self.salida_ruta, "w") as salida:
            p = subprocess.Popen([bash, script] + list(args), cwd=self.raiz, env=env or self.env(),
                                 stdout=salida, stderr=subprocess.STDOUT, start_new_session=True,
                                 preexec_fn=_como_desde_una_terminal)
        self.procesos.append(p)
        return p

    def salida_de(self, p):
        return _leer(self.salida_ruta)

    def correr(self, *args, bash="bash", script="scripts/gate.sh", env=None, timeout=420):
        p = self.iniciar(*args, bash=bash, script=script, env=env)
        try:
            rc = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            raise AssertionError("el gate no terminó en %ds (load %s):\n%s" % (timeout, os.getloadavg(), self.salida_de(p)[-2000:]))
        return Resultado(rc, self.salida_de(p))

    def esperar(self, condicion, timeout=120):
        limite = time.time() + timeout
        while time.time() < limite:
            if condicion():
                return
            time.sleep(0.2)
        raise AssertionError("no llegó la condición en %ds (load %s)" % (timeout, os.getloadavg()))

    def grupo_vacio(self, p, timeout=15):
        """¿No quedó ningún proceso de la sesión del gate? (los `sleep 1` huérfanos tardan hasta 1 s)"""
        limite = time.time() + timeout
        while time.time() < limite:
            try:
                os.killpg(p.pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.2)
        return False


def vivo(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def ejecutando(pid):
    """Vivo y no zombi: en un contenedor sin init nadie recoge al huérfano muerto."""
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")


class Base(unittest.TestCase):
    def clon(self):
        c = Clon()
        self.addCleanup(c.borrar)
        return c

    def verificar_aislamiento(self, c):
        """AC-074.12: toda operación de simctl lleva el UDID propio, el ajeno sigue encendido,
        el propio no existe más y nadie apagó ni mató por nombre."""
        creados = c.creados()
        self.assertTrue(creados, "el gate no creó su simulador")
        for argv in c.simctl():
            if argv[0] in ("list", "create"):
                continue
            self.assertTrue(any(u in argv for u in creados), "simctl sin el UDID propio: %r" % (argv,))
            self.assertNotIn(AJENO, argv, "simctl tocó al simulador ajeno: %r" % (argv,))
            self.assertNotIn("all", argv, "simctl sobre todos los simuladores: %r" % (argv,))
        self.assertEqual([], c.llamadas("killall") + c.llamadas("pkill"), "mató procesos por nombre")
        por_udid = {s["udid"]: s for s in c.sims()}
        self.assertEqual("Booted", por_udid[AJENO]["state"], "el simulador ajeno ya no está encendido")
        for u in creados:
            self.assertNotIn(u, por_udid, "el simulador propio sigue existiendo al terminar")


# ---------------------------------------------------------------------------
# AC-074.12 y AC-074.2 sobre una corrida completa en verde (una sola, compartida)
# ---------------------------------------------------------------------------
class TestCorridaVerde(Base):
    @classmethod
    def setUpClass(cls):
        cls.c = Clon()
        cls.head0 = cls.c.head()
        cls.r = cls.c.correr()

    @classmethod
    def tearDownClass(cls):
        cls.c.borrar()

    def test_la_corrida_completa_da_verde_y_atesta(self):
        self.assertEqual(0, self.r.rc, self.r.salida[-3000:])
        self.assertIn("GATE VERDE", self.r.salida)
        self.assertNotIn("SIN atestacion", self.r.salida)
        self.assertNotEqual(self.head0, self.c.head(), "no commiteó la atestación")
        doc = _json(os.path.join(self.c.raiz, ".github/local-gate.json"))
        self.assertEqual(sorted(CELDAS), sorted(doc["gates"]))

    def test_simulador_propio_en_verde_AC_074_12(self):
        self.verificar_aislamiento(self.c)
        self.assertEqual(1, len(self.c.creados()))

    def test_el_udid_llega_a_gradle_y_al_harness_AC_074_12(self):
        propio = self.c.creados()[0]
        test = [l for l in self.c.llamadas("gradlew") if any("iosSimulatorArm64Test" in a for a in l["argv"])]
        self.assertEqual(1, len(test))
        self.assertIn("-Pwma.simulatorUdid=" + propio, test[0]["argv"])
        harness = [l for l in self.c.llamadas("build-harness.sh") if "--ios-only" in l["argv"]]
        self.assertEqual([propio], [l["udid_env"] for l in harness])
        android = [l for l in self.c.llamadas("build-harness.sh") if "--android-only" in l["argv"]]
        self.assertEqual([None], [l["udid_env"] for l in android], "el harness de Android no necesita simulador")

    def test_la_celda_ios_compila_el_source_set_compartido_AC_074_12(self):
        pedidos = [l["argv"] for l in self.c.llamadas("gradlew")]
        self.assertIn([":audio:compileIosMainKotlinMetadata"], pedidos)

    def test_cada_celda_se_audita_al_correr_AC_074_2(self):
        todas = self.c.llamadas()
        for celda in CELDAS:
            audits = [i for i, l in enumerate(todas) if l["clave"] == "affected-gates:auditoria" and l["celda"] == celda]
            self.assertEqual(1, len(audits), "la celda %s se audita una vez" % celda)
        def ultimo(pred):
            return max(i for i, l in enumerate(todas) if pred(l))
        def audit(celda):
            return next(i for i, l in enumerate(todas) if l["clave"] == "affected-gates:auditoria" and l["celda"] == celda)
        self.assertGreater(audit("build"), ultimo(lambda l: l["clave"] == "gradlew" and ":audio:assembleRelease" in l["argv"]))
        self.assertGreater(audit("ios"), ultimo(lambda l: l["clave"] == "build-harness.sh" and "--ios-only" in l["argv"]))
        self.assertGreater(audit("windows-cross"), ultimo(lambda l: l["clave"] == "windows-cross/check.py" and "--dll" in l["argv"]))
        self.assertGreater(audit("cpp-tests-macos"), ultimo(lambda l: l["clave"] == "affected-gates:traza"))

    def test_la_suite_corre_una_vez_y_su_traza_es_la_que_se_audita_AC_074_2(self):
        self.assertEqual(1, len(self.c.llamadas("run-cpp-tests.sh")), "la suite corrió más de una vez")
        trazas = self.c.llamadas("affected-gates:traza")
        self.assertEqual(1, len(trazas))
        t = trazas[0]
        self.assertEqual(["bash", "scripts/run-cpp-tests.sh"], t["argv"][t["argv"].index("--") + 1:])
        audit = next(l for l in self.c.llamadas("affected-gates:auditoria") if l["celda"] == "cpp-tests-macos")
        self.assertEqual(t["salida"], audit["traza"], "la auditoría recibió otra traza")
        self.assertEqual("# traza falsa\n%s\n" % t["token"], audit["contenido"])
        raiz = os.path.realpath(self.c.raiz)
        self.assertFalse(os.path.realpath(t["salida"]).startswith(raiz + os.sep), "la traza quedó dentro del repo")
        for celda in ("build", "ios", "windows-cross"):
            otra = next(l for l in self.c.llamadas("affected-gates:auditoria") if l["celda"] == celda)
            self.assertNotIn("--traza", otra["argv"])

    def test_la_completa_atesta_cada_celda_con_su_entrada_AC_074_4(self):
        doc = _json(os.path.join(self.c.raiz, ".github/local-gate.json"))
        self.assertEqual(sorted(CELDAS), sorted(doc["celdas"]))
        for celda, e in doc["celdas"].items():
            self.assertEqual("pass", e["estado"], celda)
            self.assertEqual(64, len(e["sello"]), celda)
            self.assertEqual(e["digest"], self.c_digest(celda), "el digest de %s no es el del índice" % celda)
        macos = doc["celdas"]["cpp-tests-macos"]
        self.assertEqual((5, 0, 0, None), (macos["tests"], macos["salteados_por_recurso"], macos["salteados_otros"], macos["sf3"]))
        self.assertEqual(["atestada"] * 4, [palabras(self.r.salida)[c] for c in CELDAS])
        self.assertIn("campos viejos: escritos", self.r.salida)

    def c_digest(self, celda):
        p = subprocess.run([sys.executable, "scripts/gate-attestation.py", "digest", celda], cwd=self.c.raiz,
                           capture_output=True, text=True)
        return p.stdout.strip()

    def test_la_atestacion_no_publica_rutas_ni_usuario_AC_074_4(self):
        texto = self.c.texto_doc()
        for ajeno in (self.c.dir, os.path.expanduser("~"), os.environ.get("USER", "\0")):
            self.assertNotIn(ajeno, texto)

    def test_el_verificador_viejo_acepta_la_corrida_completa_AC_074_4(self):
        for gate in ("ios", "build", "cpp-tests-macos"):
            salida = os.path.join(self.c.dir, "out-" + gate)
            open(salida, "w").close()
            p = subprocess.run(["bash", "scripts/verify-attestation.sh", gate], cwd=self.c.raiz, capture_output=True, text=True,
                               env=dict(os.environ, GITHUB_OUTPUT=salida, GITHUB_EVENT_NAME="pull_request"))
            self.assertIn("valid=true", _leer(salida), p.stdout)

    def test_la_atestacion_de_cada_celda_esta_vigente_AC_074_5(self):
        for celda in CELDAS:
            p = subprocess.run([sys.executable, "scripts/gate-attestation.py", "verificar", celda], cwd=self.c.raiz,
                               capture_output=True, text=True)
            self.assertEqual(0, p.returncode, p.stdout + p.stderr)

    def test_no_deja_archivos_temporales(self):
        self.assertEqual([], [f for f in os.listdir(self.c.tmp) if f.startswith("wma-gate")])


class TestCorridaVerdeConBash32(Base):
    def test_ios_en_verde_con_cada_bash_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                c = self.clon()
                r = c.correr("--only", "ios", bash=bash)
                self.assertEqual(0, r.rc, r.salida[-3000:])
                self.verificar_aislamiento(c)


# ---------------------------------------------------------------------------
# AC-074.12: el simulador propio, por todos los caminos de salida
# ---------------------------------------------------------------------------
class TestSimuladorPropio(Base):
    def test_en_rojo_el_propio_no_existe_AC_074_12(self):
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test", "fail")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.verificar_aislamiento(c)

    def test_reintento_con_simulador_nuevo_AC_074_12(self):
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test", "falla:" + FIRMAS_DE_CORESIMULATOR[0], "ok")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.verificar_aislamiento(c)
        u1, u2 = c.creados()
        self.assertNotEqual(u1, u2)
        sim = c.simctl()
        borrado = next(i for i, a in enumerate(sim) if a[:2] == ["delete", u1])
        segundo = [i for i, a in enumerate(sim) if a[0] == "create"][1]
        self.assertLess(borrado, segundo, "el segundo simulador se creó antes de borrar el primero")
        tests = [l["argv"] for l in c.llamadas("gradlew") if any("iosSimulatorArm64Test" in a for a in l["argv"])]
        self.assertEqual(["-Pwma.simulatorUdid=" + u1, "-Pwma.simulatorUdid=" + u2], [a[-1] for a in tests])
        harness = [l["udid_env"] for l in c.llamadas("build-harness.sh")]
        self.assertEqual([u2], harness, "el harness tiene que usar el simulador del reintento")

    # --- AC-074.12: el reintento sólo tapa la falla del simulador, nunca un test
    def _una_falla_sin_reintento(self, accion, motivo, **opciones):
        c = self.clon()
        if opciones.get("log_viejo"):
            _escribir(os.path.join(c.tmp, "wma-gate-ios-sim-test.log"), opciones["log_viejo"] + "\n", 0o644)
        if opciones.get("techo"):
            c.techos(paso=opciones["techo"])
        c.plan("gradlew", "iosSimulatorArm64Test", accion, "ok")
        r = c.correr("--only", "ios", env=c.env(**opciones.get("env", {})))
        self.assertNotEqual(0, r.rc, "un reintento tapó la falla:\n" + r.salida[-2500:])
        self.assertIn("GATE ROJO", r.salida)
        self.assertIn("sin reintento: ", r.salida)
        self.assertIn(motivo, r.salida, "el mensaje no dice por qué no reintentó")
        self.assertEqual(1, len(self._corridas_del_test(c)), "gradle corrió el test más de una vez")
        self.assertEqual(1, len(c.creados()), "se creó un segundo simulador para reintentar")
        self.verificar_aislamiento(c)
        for pid in c.colgados():
            self.assertFalse(vivo(pid))

    @staticmethod
    def _corridas_del_test(c):
        return [l for l in c.llamadas("gradlew") if any("iosSimulatorArm64Test" in a for a in l["argv"])]

    def test_un_test_fallado_es_rojo_sin_reintento_en_cada_formato_de_gradle_AC_074_12(self):
        # AC-074.12. Atrapa: el reintento que convierte un test inestable en verde. Los formatos son los de un log
        # real de `:audio:iosSimulatorArm64Test` (runner de Kotlin/Native bajo Gradle).
        formatos = {
            "kotlin-native": "com.example.audio.EngineTest.pausaCancelada[iosSimulatorArm64] FAILED\n    kotlin.AssertionError at null:-1",
            "jvm": "EngineTest > pausaCancelada FAILED\n    java.lang.AssertionError",
            "cuenta": "324 tests completed, 1 failed",
            "reporte": "> There were failing tests. See the report at: file:///x/index.html",
            "gtest": "[  FAILED  ] Suite.caso (3 ms)",
        }
        for nombre, texto in formatos.items():
            with self.subTest(formato=nombre):
                self._una_falla_sin_reintento("falla:" + texto, "corrieron tests y alguno fallo")

    def test_un_test_fallado_con_una_firma_de_coresimulator_en_el_log_sigue_siendo_rojo_AC_074_12(self):
        # AC-074.12. Atrapa: mirar la firma antes que el test fallado: un test rojo que además dejó un mensaje de
        # CoreSimulator en el log se reintentaría.
        self._una_falla_sin_reintento("falla:%s\n324 tests completed, 1 failed" % FIRMAS_DE_CORESIMULATOR[0],
                                      "corrieron tests y alguno fallo")

    def test_un_timeout_con_un_test_ya_fallado_en_el_log_es_rojo_sin_reintento_AC_074_12(self):
        self._una_falla_sin_reintento("texto-y-hang:324 tests completed, 1 failed", "corrieron tests y alguno fallo", techo=4)

    def test_una_falla_que_no_se_reconoce_es_rojo_sin_reintento_AC_074_12(self):
        # AC-074.12. Atrapa: reintentar todo rc != 0 (lo que hacía): cualquier falla se tapaba con un segundo intento.
        self._una_falla_sin_reintento("fail", "no es un timeout ni una firma conocida")
        self._una_falla_sin_reintento("falla:error: algo que nadie vio nunca", "rc=1")

    def test_con_gate_verbose_no_hay_log_y_no_se_reintenta_AC_074_12(self):
        # AC-074.12. Atrapa: reintentar sin poder mirar el log (con GATE_VERBOSE el paso no lo escribe).
        # Con un log viejo de otra corrida, que es lo que haría creer que hay algo que mirar.
        self._una_falla_sin_reintento("falla:" + FIRMAS_DE_CORESIMULATOR[0], "no hay log de este intento", env={"GATE_VERBOSE": "1"},
                                      log_viejo=FIRMAS_DE_CORESIMULATOR[0])

    def test_la_falla_de_la_tarea_de_un_simulador_colgado_se_reintenta_AC_074_12(self):
        # AC-074.12. Atrapa: tomar el `> Task :audio:iosSimulatorArm64Test FAILED` por un test fallado: lo imprime Gradle
        # con cualquier falla de la tarea, también la de un simulador que no responde, y ahí el reintento es el correcto.
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test",
               "falla:> Task :audio:iosSimulatorArm64Test FAILED\n%s\nBUILD FAILED in 47s" % FIRMAS_DE_CORESIMULATOR[0], "ok")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-2500:])
        self.assertEqual(2, len(self._corridas_del_test(c)))

    def test_cada_firma_de_coresimulator_reintenta_AC_074_12(self):
        for firma in FIRMAS_DE_CORESIMULATOR:
            with self.subTest(firma=firma):
                c = self.clon()
                c.plan("gradlew", "iosSimulatorArm64Test", "falla:error: %s (%s)" % (firma, "detalle"), "ok")
                r = c.correr("--only", "ios")
                self.assertEqual(0, r.rc, r.salida[-2500:])
                self.assertEqual(2, len(self._corridas_del_test(c)))
                self.verificar_aislamiento(c)

    def test_el_timeout_del_paso_reintenta_aunque_el_log_este_vacio_AC_074_12(self):
        # AC-074.12. Atrapa: exigir una firma también al timeout: un paso colgado no escribe nada.
        c = self.clon()
        c.techos(paso=4)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang", "ok")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-2500:])
        self.assertEqual(2, len(self._corridas_del_test(c)))

    @staticmethod
    def _log_del_rojo(r):
        m = re.search(r"^     log: (\S+)$", r.salida, re.M)
        return m.group(1) if m else None

    def test_el_log_de_un_paso_rojo_queda_en_una_carpeta_propia_de_la_corrida(self):
        # Atrapa: el log de nombre fijo en TMPDIR (otra sesión lo pisa y sim_step decide el reintento con el ajeno) y
        # la carpeta que se borra aun en rojo (la ruta impresa no llevaría a nada).
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test", "falla:error: algo que nadie vio nunca")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        log = self._log_del_rojo(r)
        self.assertIsNotNone(log, r.salida[-2000:])
        self.assertTrue(os.path.isfile(log), "la ruta impresa no existe: " + log)
        self.assertIn("algo que nadie vio nunca", _leer(log))
        carpeta = os.path.dirname(log)
        self.assertEqual(c.tmp, os.path.dirname(carpeta), "la carpeta de logs no cuelga de TMPDIR")
        self.assertTrue(os.path.basename(carpeta).startswith("wma-gate-logs."), carpeta)
        self.assertEqual([], [f for f in os.listdir(c.tmp) if f.startswith("wma-gate") and f != os.path.basename(carpeta)],
                         "el rojo dejó algo más que su carpeta de logs")

    def test_dos_corridas_no_comparten_carpeta_de_logs(self):
        # Atrapa: un nombre de carpeta fijo: la segunda corrida leería (y pisaría) el log de la primera.
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test", "falla:error: uno", "falla:error: dos")
        logs = []
        for _ in range(2):
            r = c.correr("--only", "ios")
            self.assertNotEqual(0, r.rc)
            logs.append(self._log_del_rojo(r))
        self.assertNotEqual(logs[0], logs[1])
        self.assertTrue(all(os.path.isfile(l) for l in logs), logs)

    def test_un_log_ajeno_con_el_nombre_viejo_ni_se_lee_ni_se_pisa(self):
        # Atrapa: seguir usando TMPDIR/wma-gate-<gate>-<paso>.log: se pisaba el de la otra sesión y se leía su firma.
        c = self.clon()
        ajeno = os.path.join(c.tmp, "wma-gate-ios-sim-test.log")
        _escribir(ajeno, FIRMAS_DE_CORESIMULATOR[0] + "\n", 0o644)
        c.plan("gradlew", "iosSimulatorArm64Test", "falla:324 tests completed, 1 failed")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertEqual(FIRMAS_DE_CORESIMULATOR[0] + "\n", _leer(ajeno))
        self.assertEqual(1, len(self._corridas_del_test(c)))

    def test_el_log_que_se_mira_es_el_del_intento_y_no_uno_viejo_AC_074_12(self):
        # AC-074.12. Atrapa: mirar un log de una corrida anterior con el mismo nombre (un test fallado de ayer
        # impediría el reintento de hoy), o no mirar el del intento.
        c = self.clon()
        c.techos(paso=4)
        viejo = os.path.join(c.tmp, "wma-gate-ios-sim-test.log")
        _escribir(viejo, "324 tests completed, 1 failed\n", 0o644)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang", "ok")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-2500:])
        self.assertEqual(2, len(self._corridas_del_test(c)))

    def test_una_muerte_por_senal_que_el_watcher_no_causo_es_rojo_sin_reintento_AC_074_12(self):
        # AC-074.12. Atrapa: tomar todo rc >= 128 por timeout (lo que hacía run_with_timeout): un 137 de gradlew a los 0 s
        # se reintentaba y el gate podía salir 0.
        self._una_falla_sin_reintento("senal:KILL", "rc=137 (puede ser la señal 9)")

    def test_una_muerte_por_senal_con_una_firma_de_coresimulator_en_el_log_sigue_roja_AC_074_12(self):
        # AC-074.12. Atrapa: mirar la firma antes que la señal: un 137 con ruido de CoreSimulator en el log se reintentaría.
        self._una_falla_sin_reintento("senal:KILL:" + FIRMAS_DE_CORESIMULATOR[0], "rc=137 (puede ser la señal 9)")

    def test_el_harness_muerto_por_senal_es_rojo_sin_reintento_AC_074_12(self):
        # AC-074.12. Atrapa: lo mismo en build-harness.sh, el otro paso de simulador.
        c = self.clon()
        c.plan("build-harness.sh", "", "senal:KILL", "ok")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc, r.salida[-2500:])
        self.assertIn("rc=137 (puede ser la señal 9)", r.salida)
        self.assertEqual(1, len(c.llamadas("build-harness.sh")))
        self.assertNotIn("venció el timeout", r.salida)

    def test_la_marca_del_timeout_no_sobrevive_al_intento_AC_074_12(self):
        # AC-074.12. Atrapa: una marca que pasa de un intento al otro: el timeout del primero haría de 124 a la señal
        # (137) del reintento, que es la que el gate tiene que ver tal cual.
        c = self.clon()
        c.techos(paso=4)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang", "senal:KILL")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc, r.salida[-2500:])
        self.assertEqual(2, len(self._corridas_del_test(c)))
        self.assertEqual(1, r.salida.count("venció el timeout de 4s"), r.salida[-2500:])
        self.assertIn("rc=137", r.salida)

    def test_el_harness_con_una_falla_sin_firma_no_reintenta_AC_074_12(self):
        c = self.clon()
        c.plan("build-harness.sh", "", "fail", "ok")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertIn("sin reintento: ", r.salida)
        self.assertEqual(1, len(c.llamadas("build-harness.sh")))

    def test_el_timeout_de_un_paso_dice_su_propio_techo(self):
        c = self.clon()
        c.techos(paso=4)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang", "ok")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("venció el timeout de 4s", r.salida)
        self.assertNotIn("timeout de 90s", r.salida)
        self.assertNotIn("timeout de 600s", r.salida)
        for pid in c.colgados():
            self.assertFalse(vivo(pid), "el paso colgado sobrevivió a su timeout")

    def test_coresimulator_colgado_es_rojo_con_el_comando_manual_AC_074_12(self):
        c = self.clon()
        c.techos(paso=4, simctl=5)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        c.plan("xcrun simctl create", "", "ok", "hang")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertIn("killall -9 com.apple.CoreSimulator.CoreSimulatorService", r.salida)
        self.assertRegex(r.salida.lower(), r"todas las sesiones")
        self.verificar_aislamiento(c)
        for pid in c.colgados():
            self.assertFalse(vivo(pid))

    def test_un_huerfano_se_nombra_con_su_comando_y_no_se_borra_AC_074_12(self):
        c = self.clon()
        huerfano = c.agregar_sim("wma-gate-99999999-1700000000-1", "Shutdown")
        vivo_ajeno = c.agregar_sim("wma-gate-%d-1700000000-1" % os.getpid(), "Shutdown")
        r = c.correr("--only", "ios")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("xcrun simctl delete " + huerfano, r.salida)
        self.assertNotIn(vivo_ajeno, r.salida, "una corrida viva de otra sesión no es un huérfano")
        existentes = [s["udid"] for s in c.sims()]
        self.assertIn(huerfano, existentes)
        self.assertIn(vivo_ajeno, existentes)
        self.assertFalse(any(huerfano in a for a in c.simctl() if a[0] != "list"))

    def test_solo_ios_necesita_simulador_AC_074_12(self):
        c = self.clon()
        r = c.correr("--only", "build")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual([], c.creados())
        self.assertEqual([], [a for a in c.simctl() if a[0] not in ("list",)])

    def _con_senal(self, senal, bash="bash", a_todo_el_grupo=False):
        c = self.clon()
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        p = c.iniciar("--only", "ios", bash=bash)
        c.esperar(c.hay_colgados)
        (os.killpg if a_todo_el_grupo else os.kill)(p.pid, senal)
        try:
            rc = p.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self.fail("el gate no terminó tras la señal:\n" + c.salida_de(p)[-2000:])
        self.assertNotEqual(0, rc)
        self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
        for pid in c.colgados():
            self.assertFalse(vivo(pid), "el paso colgado sobrevivió")
        self.verificar_aislamiento(c)

    def test_term_a_mitad_de_un_paso_comun_AC_074_12(self):
        # Un paso que no toca el simulador (no pasa por run_with_timeout): sin segundo plano + wait el
        # trap esperaria a que el paso termine, y un paso colgado no termina nunca.
        c = self.clon()
        c.plan("build-ios.sh", "", "hang")
        p = c.iniciar("--only", "ios")
        c.esperar(lambda: bool(c.colgados()))
        os.kill(p.pid, signal.SIGTERM)
        try:
            rc = p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.fail("el trap no actuó mientras el paso corría:\n" + c.salida_de(p)[-2000:])
        self.assertNotEqual(0, rc)
        self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
        for pid in c.colgados():
            self.assertFalse(vivo(pid), "el paso colgado sobrevivió")
        self.assertEqual("Booted", {x["udid"]: x for x in c.sims()}[AJENO]["state"])

    def test_ctrl_c_a_mitad_de_un_paso_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                self._con_senal(signal.SIGINT, bash=bash, a_todo_el_grupo=True)

    def test_term_a_mitad_de_un_paso_AC_074_12(self):
        self._con_senal(signal.SIGTERM)

    def test_hup_a_mitad_de_un_paso_AC_074_12(self):
        self._con_senal(signal.SIGHUP)

    def test_timeout_global_limpia_y_sale_distinto_de_cero_AC_074_12(self):
        c = self.clon()
        c.techos(global_=40)
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        p = c.iniciar("--only", "ios")
        c.esperar(c.hay_colgados)
        try:
            rc = p.wait(timeout=150)
        except subprocess.TimeoutExpired:
            self.fail("el techo global no abortó el gate:\n" + c.salida_de(p)[-2000:])
        self.assertNotEqual(0, rc)
        self.assertIn("techo global", c.salida_de(p))
        self.assertTrue(c.grupo_vacio(p))
        for pid in c.colgados():
            self.assertFalse(vivo(pid))
        self.verificar_aislamiento(c)


# ---------------------------------------------------------------------------
# AC-074.2: la auditoría de cada celda, también con --only
# ---------------------------------------------------------------------------
class TestAuditoria(Base):
    def test_cada_celda_se_audita_tambien_con_only_AC_074_2(self):
        for celda in CELDAS:
            with self.subTest(celda=celda):
                c = self.clon()
                r = c.correr("--only", celda)
                self.assertEqual(0, r.rc, r.salida[-3000:])
                audits = [l for l in c.llamadas("affected-gates:auditoria")]
                self.assertEqual([celda], [l["celda"] for l in audits])
                self.assertEqual(["--auditar", celda], audits[0]["argv"][:2])

    def test_un_rc_de_la_auditoria_distinto_de_cero_pone_roja_la_celda_AC_074_2(self):
        casos = [(celda, 3) for celda in CELDAS] + [("ios", 1), ("ios", 2), ("cpp-tests-macos", 2)]
        for celda, rc in casos:
            with self.subTest(celda=celda, rc=rc):
                c = self.clon()
                c.plan("affected-gates:auditar", "--auditar " + celda, "rc:%d" % rc)
                r = c.correr("--only", celda)
                self.assertNotEqual(0, r.rc, "la auditoría con rc %d no puso roja a %s" % (rc, celda))
                self.assertIn("GATE ROJO", r.salida)
                self.assertIn("%s:audit" % celda, r.salida)

    def test_una_celda_roja_no_se_vuelve_verde_por_su_auditoria_AC_074_2(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "fail")
        r = c.correr("--only", "cpp-tests-macos")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)


# ---------------------------------------------------------------------------
# D48: un archivo oculto a `git status` es un árbol sucio en toda corrida que atesta
# ---------------------------------------------------------------------------
class TestArbolLimpio(Base):
    def test_skip_worktree_y_assume_unchanged_no_atestan_antes_de_correr_AC_074_12(self):
        for bandera in ("--skip-worktree", "--assume-unchanged"):
            with self.subTest(bandera=bandera):
                c = self.clon()
                self.assertEqual(0, c.sh("git update-index %s README.md" % bandera).returncode)
                self.assertEqual("", c.sh("git status --porcelain").stdout, "el caso supone que git status no lo ve")
                head = c.head()
                r = c.correr()
                self.assertNotEqual(0, r.rc)
                self.assertIn("README.md", r.salida)
                self.assertEqual([], c.llamadas("gradlew"), "corrió pasos sobre un árbol sucio")
                self.assertEqual(head, c.head())
                self.assertEqual([], [f for f in os.listdir(c.tmp) if f.startswith("wma-gate")],
                                 "un rojo sin ningún log dejó una carpeta vacía")

    def test_skip_worktree_a_mitad_de_la_corrida_no_atesta_AC_074_12(self):
        c = self.clon()
        c.plan("gradlew", "compileKotlinIosArm64", "sh:git update-index --skip-worktree README.md")
        head = c.head()
        r = c.correr()
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("SIN atestacion", r.salida)
        self.assertEqual(head, c.head(), "atestó con un archivo oculto a git status")
        self.assertIn("README.md", r.salida)

    def test_only_no_exige_arbol_limpio(self):
        c = self.clon()
        c.sh("git update-index --skip-worktree README.md")
        r = c.correr("--only", "windows-cross")
        self.assertEqual(0, r.rc, r.salida[-3000:])


# ---------------------------------------------------------------------------
# AC-074.12: build-harness.sh REAL, con xcrun y xcodebuild falsos
# ---------------------------------------------------------------------------
class TestBuildHarness(Base):
    def correr(self, c, **env):
        e = c.env(**env)
        return c.correr("--ios-only", script="scripts/build-harness-real.sh", env=e, timeout=180)

    def operaciones(self, c):
        return [a for a in c.simctl() if a[0] in ("terminate", "install", "launch")]

    def test_con_udid_usa_ese_y_ningun_otro_AC_074_12(self):
        c = self.clon()
        propio = c.agregar_sim("wma-gate-1-1-1", "Booted")
        r = self.correr(c, WMA_SIMULATOR_UDID=propio)
        self.assertEqual(0, r.rc, r.salida[-2000:])
        ops = self.operaciones(c)
        self.assertEqual({"terminate", "install", "launch"}, {a[0] for a in ops})
        for a in c.simctl():
            if a[0] != "list":
                self.assertIn(propio, a)
            self.assertNotIn(AJENO, a)

    def test_con_udid_apagado_es_rojo_AC_074_12(self):
        c = self.clon()
        propio = c.agregar_sim("wma-gate-1-1-1", "Shutdown")
        r = self.correr(c, WMA_SIMULATOR_UDID=propio)
        self.assertNotEqual(0, r.rc)
        self.assertIn(propio, r.salida)
        self.assertEqual([], self.operaciones(c))

    def test_sin_udid_en_el_ci_toma_el_primero_encendido_AC_074_12(self):
        c = self.clon()
        c.agregar_sim("otro", "Booted")
        r = self.correr(c, CI="true")
        self.assertEqual(0, r.rc, r.salida[-2000:])
        ops = self.operaciones(c)
        self.assertEqual({AJENO}, {a[1] for a in ops})

    def test_sin_udid_fuera_del_ci_no_toma_ninguno_y_lo_dice_AC_074_12(self):
        c = self.clon()
        r = self.correr(c)
        self.assertEqual(0, r.rc, r.salida[-2000:])
        self.assertEqual([], self.operaciones(c), "tomó un simulador que no era suyo")
        self.assertIn("WMA_SIMULATOR_UDID", r.salida)
        self.assertIn("NO verificado", r.salida)


# ---------------------------------------------------------------------------
# Lo que comparten los casos de la atestación por celda
# ---------------------------------------------------------------------------
def palabras(salida):
    """{celda: lo que el resumen dice de ella}, de la sección «celdas»."""
    cola = salida.split("=== celdas", 1)[1] if "=== celdas" in salida else ""
    res = {}
    for linea in cola.splitlines():
        m = re.match(r"^  (build|ios|cpp-tests-macos|windows-cross|lints) +(\S.*)$", linea)
        if m:
            res[m.group(1)] = m.group(2)
    return res


def sin_celdas(texto):
    """El documento sin su bloque por celda, serializado como lo escribe el gate: lo que vale en el esquema viejo."""
    d = json.loads(texto)
    d.pop("celdas", None)
    return json.dumps(d, indent=2, ensure_ascii=False) + "\n"


def sin_gate(texto, celda):
    """`sin_celdas` y además sin `gates[celda]`: lo que D53 quita de los campos viejos cuando `celda` da rojo."""
    d = json.loads(texto)
    del d["gates"][celda]
    return sin_celdas(json.dumps(d))


def valido_para_el_ci(c, gate):
    """Lo que el verificador del CI (el real) dice de `gate` sobre el documento de ahora, en un pull_request."""
    salida = os.path.join(c.dir, "out-%s-%d" % (gate, len(os.listdir(c.dir))))
    open(salida, "w").close()
    subprocess.run(["bash", "scripts/verify-attestation.sh", gate], cwd=c.raiz, capture_output=True, text=True,
                   env=dict(os.environ, GITHUB_OUTPUT=salida, GITHUB_EVENT_NAME="pull_request"))
    return "valid=true" in _leer(salida)


def valido_en_head(c, gate):
    """Lo mismo, pero sobre el HEAD COMMITEADO y no sobre el disco: lo que el CI ve de un PR si el archivo quedó sin commitear."""
    destino = os.path.join(c.dir, "head-%s-%d" % (gate, len(os.listdir(c.dir))))
    subprocess.run(["git", "clone", "-q", c.raiz, destino], check=True, capture_output=True)
    salida = destino + ".out"
    open(salida, "w").close()
    subprocess.run(["bash", "scripts/verify-attestation.sh", gate], cwd=destino, capture_output=True, text=True,
                   env=dict(os.environ, GITHUB_OUTPUT=salida, GITHUB_EVENT_NAME="pull_request"))
    return "valid=true" in _leer(salida)


class BaseAtestacion(Base):
    def rama(self, archivos):
        """Un clon cuya rama (un commit sobre origin/master) toca `archivos`."""
        c = self.clon()
        c.partir_de_master()
        c.cambiar(archivos)
        return c

    def celdas(self, c):
        return sorted(c.doc().get("celdas", {}))

    def sin_sucio(self, c):
        self.assertEqual("", c.sh("git status --porcelain").stdout)


HARNESS_NUEVO = {"harness/Nuevo.kt": "fun nuevo() = 1\n"}
CPP_NUEVO = {"audio/src/main/cpp/core/nuevo_afectados.cpp": "int nuevo_afectados;\n"}
CPP_SIN_IOS = {"audio/src/main/cpp/core/tests/test_nuevo_afectados.cpp": "int test_nuevo_afectados;\n"}


# ---------------------------------------------------------------------------
# AC-074.4: gate.sh --afectados [base] y la atestación por celda de toda corrida que atesta
# ---------------------------------------------------------------------------
class TestAfectados(BaseAtestacion):
    def test_una_rama_que_solo_toca_harness_corre_guardrails_build_e_ios_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        antes, head0 = c.texto_doc(), c.head()
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["build", "ios"], self.celdas(c))
        w = palabras(r.salida)
        self.assertEqual(["atestada", "atestada"], [w["build"], w["ios"]])
        for celda in ("cpp-tests-macos", "windows-cross"):
            self.assertTrue(w[celda].startswith("no-afectada"), w)
        self.assertTrue(c.llamadas("check:check-rt-safety.py"), "los guardrails corren siempre")
        self.assertEqual([], c.llamadas("run-cpp-tests.sh") + c.llamadas("windows-cross/check.py"))
        self.assertEqual(1, len(c.creados()), "el simulador se crea porque ios corre")
        self.verificar_aislamiento(c)
        self.assertNotEqual(head0, c.head(), "no enmendó el commit")
        self.assertEqual(antes, sin_celdas(c.texto_doc()), "una corrida parcial movió los campos viejos")

    def test_el_simulador_se_crea_solo_si_ios_corre_AC_074_4(self):
        c = self.rama(CPP_SIN_IOS)
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual([], c.creados())
        self.assertEqual([], [a for a in c.simctl() if a[0] != "list"])
        self.assertEqual([], c.llamadas("build-ios.sh"))
        self.assertTrue(palabras(r.salida)["ios"].startswith("no-afectada"), r.salida)

    def test_una_mac_sin_mingw_y_un_cambio_de_cpp_atesta_tres_y_nombra_la_cuarta_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.sin_herramienta("x86_64-w64-mingw32-g++")
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["build", "cpp-tests-macos", "ios"], self.celdas(c))
        self.assertEqual("no corrido: falta MinGW", palabras(r.salida)["windows-cross"])
        self.assertEqual([], c.llamadas("windows-cross/check.py"))
        self.assertNotIn("windows-cross", c.doc()["celdas"], "«no corrido» no se guarda")

    def test_segunda_corrida_todo_vigente_no_corre_celdas_ni_enmienda_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        self.assertEqual(0, c.correr("--afectados").rc)
        head1, texto1, caros1 = c.head(), c.texto_doc(), c.caros()
        guardrails1 = len(c.llamadas("check:check-rt-safety.py"))
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(caros1, c.caros(), "corrió una celda vigente")
        self.assertEqual(2 * guardrails1, len(c.llamadas("check:check-rt-safety.py")), "los guardrails corren siempre")
        self.assertEqual(head1, c.head(), "enmendó sin que el documento cambiara")
        self.assertEqual(texto1, c.texto_doc())
        w = palabras(r.salida)
        self.assertTrue(w["build"].startswith("vigente") and w["ios"].startswith("vigente"), w)
        self.sin_sucio(c)

    def test_un_pin_de_otra_celda_no_frena_y_uno_propio_si_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        r = c.correr("--afectados", env=c.env(**c.pins_con(mingw_w64_gcc="0.0.1")))
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["build", "cpp-tests-macos", "ios"], self.celdas(c), "el MinGW de otra celda frenó a las demás")
        w = palabras(r.salida)
        self.assertTrue(w["windows-cross"].startswith("corrida sin atestar: pin propio distinto"), w)
        self.assertIn("mingw_w64_gcc", w["windows-cross"])
        self.assertTrue(c.llamadas("windows-cross/check.py"), "la celda con pin propio distinto tiene que correr")
        c2 = self.rama(HARNESS_NUEVO)
        r2 = c2.correr("--afectados", env=c2.env(**c2.pins_con(ios_sdk="0.0")))
        self.assertEqual(0, r2.rc, r2.salida[-3000:])
        self.assertEqual(["build"], self.celdas(c2))
        self.assertTrue(palabras(r2.salida)["ios"].startswith("corrida sin atestar: pin propio distinto"), r2.salida)

    def test_una_roja_da_rc_distinto_de_cero_y_las_otras_se_atestan_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.plan("run-cpp-tests.sh", "", "fail")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertEqual(["build", "ios", "windows-cross"], self.celdas(c), "un rojo frenó a las demás o se atestó")
        self.assertEqual("roja", palabras(r.salida)["cpp-tests-macos"])
        self.assertTrue(c.llamadas("gradlew") and c.llamadas("windows-cross/check.py"), "las demás tienen que correr")

    def test_una_roja_borra_su_entrada_previa_y_deja_los_campos_viejos_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.plan("run-cpp-tests.sh", "", "ok", "fail")
        self.assertEqual(0, c.correr().rc)
        self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], self.celdas(c))
        viejos = sin_celdas(c.texto_doc())
        r = c.correr()
        self.assertNotEqual(0, r.rc)
        self.assertEqual(["build", "ios", "windows-cross"], self.celdas(c), "la roja conservó su entrada")
        self.assertEqual(sin_gate(viejos, "cpp-tests-macos"), sin_celdas(c.texto_doc()),
                         "una corrida roja movió los campos viejos más allá de gates[cpp-tests-macos] (D53)")

    def test_una_roja_quita_su_gate_viejo_y_el_CI_ya_no_la_da_por_probada_AC_074_4(self):
        # AC-074.4 (D53). Bug: la celda roja borra su entrada nueva y deja `gates[celda]` en pass: el verificador del CI
        # sigue diciendo VALIDA sobre un rojo conocido y el PR saltea el job. En la completa, en --afectados y en --only.
        def completa_roja(c, celda):
            c.plan("run-cpp-tests.sh", "", "fail")
            return c.correr()

        def afectados_roja(c, celda):
            doc = c.doc()
            del doc["celdas"][celda]  # la celda ya no está vigente: --afectados la corre
            c.escribir_doc(doc)
            c.sh("git commit -qam 'sin la entrada'")
            c.plan("gradlew", "iosSimulatorArm64Test", "fail")
            return c.correr("--afectados")

        def only_rojo(c, celda):
            c.plan("gradlew", "iosSimulatorArm64Test", "fail")
            return c.correr("--only", celda)

        for nombre, correr, celda in (("completa", completa_roja, "cpp-tests-macos"), ("--afectados", afectados_roja, "ios"),
                                      ("--only", only_rojo, "ios")):
            with self.subTest(modo=nombre):
                c = self.rama(CPP_NUEVO)
                self.assertEqual(0, c.correr().rc)
                for gate in ("ios", "build", "cpp-tests-macos"):
                    self.assertTrue(valido_para_el_ci(c, gate), "el fixture parte de un documento que el CI acepta")
                antes = c.doc()
                r = correr(c, celda)
                self.assertNotEqual(0, r.rc, r.salida[-3000:])
                despues = c.doc()
                self.assertNotIn(celda, despues["gates"])
                esperado = dict(antes["gates"])
                del esperado[celda]
                self.assertEqual(esperado, despues["gates"], "quitó más que la celda roja")
                self.assertEqual({k: antes[k] for k in antes if k not in ("gates", "celdas")},
                                 {k: despues[k] for k in despues if k not in ("gates", "celdas")}, "movió otro campo viejo")
                self.assertIn("Quito gates[%s] de los campos viejos" % celda, r.salida)
                self.assertIn("el resto de los campos viejos queda intacto", r.salida)
                for gate in ("ios", "build", "cpp-tests-macos"):
                    self.assertEqual(gate != celda, valido_para_el_ci(c, gate), "%s con %s roja (%s)" % (gate, celda, nombre))

    def test_el_quito_de_gates_dice_que_el_CI_sigue_con_HEAD_si_el_archivo_quedo_sin_commitear_AC_074_4(self):
        # AC-074.4 (D53). Bug: «el CI ya no da esa celda por probada» con el archivo sin commitear (--no-amend, --only):
        # el CI lee el HEAD, donde `gates[celda]` sigue en pass, y el mensaje prometía lo contrario.
        def completa(c):
            c.plan("run-cpp-tests.sh", "", "fail")
            return c.correr("--no-amend"), "cpp-tests-macos"

        def only(c):
            c.plan("gradlew", "iosSimulatorArm64Test", "fail")
            return c.correr("--only", "ios"), "ios"

        def enmendada(c):
            c.plan("run-cpp-tests.sh", "", "fail")
            return c.correr(), "cpp-tests-macos"

        for nombre, correr, commiteado in (("completa --no-amend", completa, False), ("--only", only, False), ("completa", enmendada, True)):
            with self.subTest(modo=nombre):
                c = self.rama(CPP_NUEVO)
                self.assertEqual(0, c.correr().rc)
                r, celda = correr(c)
                self.assertNotEqual(0, r.rc, r.salida[-3000:])
                self.assertIn("Quito gates[%s] de los campos viejos" % celda, r.salida)
                self.assertEqual(commiteado, "el CI ya no da esa celda por probada" in r.salida, r.salida[-1500:])
                self.assertEqual(not commiteado, "sigue decidiendo con el de HEAD" in r.salida, r.salida[-1500:])
                self.assertFalse(valido_para_el_ci(c, celda), "el disco ya no la prueba")
                self.assertEqual(not commiteado, valido_en_head(c, celda), "lo que el CI ve en el HEAD commiteado de %s" % nombre)

    def test_una_roja_con_el_digest_viejo_de_otro_contenido_no_quita_nada_AC_074_4(self):
        # AC-074.4 (D53). Bug: quitar `gates[celda]` de una prueba que no es de este contenido, o decirlo igual.
        c = self.rama(CPP_NUEVO)
        self.assertEqual(0, c.correr().rc)
        c.cambiar({"audio/src/main/cpp/core/otro_afectados.cpp": "int otro_afectados;\n"})
        c.plan("gradlew", "iosSimulatorArm64Test", "fail")
        antes = c.texto_doc()
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertEqual(json.loads(antes)["gates"], c.doc()["gates"])
        self.assertNotIn("Quito gates", r.salida)

    def test_una_roja_sin_gate_viejo_que_quitar_no_reescribe_el_archivo_AC_074_4(self):
        # AC-074.4 (D53). Bug: reescribir el documento (y ensuciar el árbol) cuando no había nada que quitar.
        c = self.rama(CPP_NUEVO)
        self.assertEqual(0, c.correr().rc)
        doc = c.doc()
        del doc["gates"]["ios"]
        del doc["celdas"]["ios"]
        c.escribir_doc(doc)
        c.sh("git commit -qam 'sin ios'")
        c.plan("gradlew", "iosSimulatorArm64Test", "fail")
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertEqual((texto, head), (c.texto_doc(), c.head()), "tocó el archivo")
        self.sin_sucio(c)
        self.assertNotIn("Quito gates", r.salida)

    def test_guardrails_rojos_atestan_las_verdes_y_dejan_los_campos_viejos_AC_074_4(self):
        c = self.clon()
        viejos = c.texto_doc()
        c.plan("check:check-rt-safety.py", "", "fail")
        r = c.correr()
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], self.celdas(c))
        self.assertEqual(viejos, sin_celdas(c.texto_doc()), "guardrails rojos movieron los campos viejos")

    def test_arbol_sucio_no_corre_nada_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        with open(os.path.join(c.raiz, "README.md"), "a") as f:
            f.write("sucio\n")
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("README.md", r.salida)
        self.assertEqual([], c.caros(), "corrió pasos sobre un árbol sucio")
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))

    def test_deriva_a_mitad_de_la_corrida_no_escribe_nada_AC_074_4(self):
        casos = [("el índice", "echo extra > harness/Extra.kt && git add harness/Extra.kt"),
                 ("el árbol", "echo extra >> README.md")]
        for nombre, accion in casos:
            with self.subTest(deriva=nombre):
                c = self.rama(HARNESS_NUEVO)
                texto, head = c.texto_doc(), c.head()
                c.plan("gradlew", "testDebugUnitTest", "sh:" + accion)
                r = c.correr("--afectados")
                self.assertEqual(0, r.rc, r.salida[-3000:])
                self.assertIn("SIN atestacion", r.salida)
                self.assertEqual((texto, head), (c.texto_doc(), c.head()), "atestó con deriva")
                w = palabras(r.salida)
                self.assertTrue(w["build"].startswith("corrida sin atestar"), w)

    def test_una_deriva_tampoco_borra_la_entrada_de_una_roja_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.plan("gradlew", "testDebugUnitTest", "ok", "fail")
        c.plan("windows-cross/check.py", "--dll", "ok", "sh:echo extra > harness/Extra.kt && git add harness/Extra.kt")
        self.assertEqual(0, c.correr().rc)
        texto, head = c.texto_doc(), c.head()
        self.assertIn("build", c.doc()["celdas"])
        r = c.correr()
        self.assertNotEqual(0, r.rc)
        self.assertEqual((texto, head), (c.texto_doc(), c.head()), "escribió (o borró) con deriva")

    def test_el_digest_de_cada_celda_se_re_chequea_aunque_el_viejo_no_se_mueva_AC_074_4(self):
        # El contrato del afinador es prosa para el digest viejo, pero para el filtro es de cpp-tests-macos y windows-cross;
        # commitearlo a mitad de la corrida deja el árbol limpio y el digest viejo igual: sólo el de cada celda lo ve.
        c = self.rama(CPP_NUEVO)
        antes = c.texto_doc()
        c.plan("gradlew", "testDebugUnitTest",
               "sh:echo nota >> docs/tuner/accuracy_contract.md && git add -A && git commit -qm nota")
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("SIN atestacion", r.salida)
        self.assertIn("el digest de una celda cambio", r.salida)
        self.assertEqual(antes, c.texto_doc(), "atestó sobre un digest de celda que ya no era el de arranque")

    def test_una_base_inexistente_corre_todas_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        r = c.correr("--afectados", "no-existe/esta-base")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], self.celdas(c))

    def test_la_base_se_pasa_como_argumento_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.sh("git update-ref refs/heads/otra-base HEAD")
        head = c.head()
        r = c.correr("--afectados", "otra-base")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual([], c.caros(), "sin cambios sobre su base no hay celda afectada")
        self.assertEqual([], self.celdas(c))
        self.assertEqual(head, c.head(), "enmendó sin nada que atestar")

    def test_only_verde_no_atesta_ni_enmienda_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--only", "build")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))
        self.sin_sucio(c)
        self.assertTrue(palabras(r.salida)["build"].startswith("corrida sin atestar"), r.salida)

    def test_only_rojo_borra_su_entrada_vigente_y_lo_dice_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.plan("gradlew", "testDebugUnitTest", "ok", "fail")
        self.assertEqual(0, c.correr("--afectados").rc)
        self.assertEqual(["build", "ios"], self.celdas(c))
        head = c.head()
        r = c.correr("--only", "build")
        self.assertNotEqual(0, r.rc)
        self.assertEqual(["ios"], self.celdas(c), "una roja conviviendo con su pass")
        self.assertEqual(head, c.head(), "--only enmendó")
        self.assertRegex(r.salida, r"borr")
        self.assertEqual(" M .github/local-gate.json", c.sh("git status --porcelain").stdout.rstrip("\n"))

    def test_only_lints_corre_los_guardrails_de_la_completa_y_ninguna_celda_AC_069_1(self):
        # Contra la completa y no contra una lista: un guardrail nuevo entra en los dos o el caso da rojo.
        def guardrails(c):
            return [(l["clave"], l["argv"]) for l in c.llamadas() if l["clave"].startswith("check:")]
        completa, solo = self.clon(), self.clon()
        with open(os.path.join(solo.raiz, "README.md"), "a", encoding="utf-8") as f:
            f.write("sucio\n")  # «cualquier árbol»: la precondición de árbol limpio no alcanza a --only lints
        pasos = []
        for c, args in ((completa, ()), (solo, ("--only", "lints"))):
            tiempos = os.path.join(c.dir, "tiempos.tsv")
            r = c.correr(*args, env=c.env(GATE_TIMINGS_FILE=tiempos))
            self.assertEqual(0, r.rc, r.salida[-3000:])
            pasos.append([l.split("\t")[2] for l in _leer(tiempos).splitlines()])
        self.assertTrue(pasos[1])
        self.assertEqual([p for p in pasos[0] if p.startswith("guardrails:")], pasos[1])
        self.assertEqual(guardrails(completa)[:len(guardrails(solo))], guardrails(solo))
        self.assertEqual([], solo.caros())
        self.assertEqual([], [a for a in solo.simctl() if a[0] != "list"])

    def test_only_lints_no_toca_la_atestacion_en_verde_ni_en_rojo_AC_069_2_AC_069_3(self):
        c = self.rama(HARNESS_NUEVO)
        self.assertEqual(0, c.correr("--afectados").rc)
        self.assertEqual(["build", "ios"], self.celdas(c), "el caso supone entradas que un borrado indebido se llevaría")
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--only", "lints")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual({"lints": "corrida sin atestar: --only no atesta"}, palabras(r.salida))
        self.assertIn("OK (--only lints). NO atesta", r.salida)
        c.plan("check:check-rt-safety.py", "", "fail")
        r = c.correr("--only", "lints")
        self.assertEqual(1, r.rc, r.salida[-3000:])
        self.assertIn("fallo guardrails:rt-safety", r.salida)
        self.assertIn("los lints no tienen entrada", r.salida)
        self.assertNotIn("=== atestacion", r.salida)
        self.assertEqual({"lints": "roja"}, palabras(r.salida))
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))
        self.sin_sucio(c)

    def test_una_roja_sin_entrada_que_borrar_no_reescribe_el_archivo_AC_074_4(self):
        # Atrapa: `doc["celdas"] = {}` escrito siempre: una corrida roja sin nada que borrar ni atestar dejaba el
        # archivo modificado (un `"celdas": {}` de más) en --only y en --afectados (la completa atesta las celdas que dieron verde).
        for args in (("--only", "build"), ("--afectados",)):
            with self.subTest(args=args):
                c = self.rama(HARNESS_NUEVO)
                self.assertNotIn("celdas", c.doc(), "el fixture parte de un archivo sin `celdas`")
                for gradle in ("testDebugUnitTest", "iosSimulatorArm64Test"):
                    c.plan("gradlew", gradle, "fail")
                texto, head = c.texto_doc(), c.head()
                r = c.correr(*args)
                self.assertNotEqual(0, r.rc, r.salida[-3000:])
                self.assertEqual((texto, head), (c.texto_doc(), c.head()), "tocó el archivo")
                self.sin_sucio(c)

    def test_only_rojo_con_arbol_sucio_no_toca_la_atestacion_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.plan("gradlew", "testDebugUnitTest", "ok", "fail")
        self.assertEqual(0, c.correr("--afectados").rc)
        texto = c.texto_doc()
        with open(os.path.join(c.raiz, "README.md"), "a") as f:
            f.write("sucio\n")
        r = c.correr("--only", "build")
        self.assertNotEqual(0, r.rc)
        self.assertEqual(texto, c.texto_doc(), "borró con un árbol sucio")

    def test_si_registrar_falla_es_rojo_y_no_escribe_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.sh("printf '{ no soy json' > .github/local-gate.json && git commit -qam roto")
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))

    def test_no_amend_escribe_y_no_commitea_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        head = c.head()
        r = c.correr("--afectados", "--no-amend")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(head, c.head())
        self.assertEqual(["build", "ios"], self.celdas(c))
        self.assertEqual(" M .github/local-gate.json", c.sh("git status --porcelain").stdout.rstrip("\n"))

    def test_un_plan_roto_vacio_o_con_rc_distinto_de_cero_corre_todas_AC_074_4(self):
        casos = [("rc 3", "    raise ErrorInterno('plan roto')\n"), ("vacío", "    return '', 0\n"),
                 ("ilegible", "    return 'esto no es un plan\\n', 0\n"), ("incompleto", "    return 'ios\\tcorrer\\tsolo una\\n', 0\n")]
        for nombre, cuerpo in casos:
            with self.subTest(plan=nombre):
                c = self.rama(HARNESS_NUEVO)
                ruta = os.path.join(c.raiz, "scripts/gate-attestation.py")
                texto = _leer(ruta)
                roto = texto.replace("def cmd_plan(a):\n", "def cmd_plan(a):\n" + cuerpo, 1)
                self.assertNotEqual(texto, roto)
                c.cambiar({"scripts/gate-attestation.py": roto})
                r = c.correr("--afectados")
                self.assertEqual(0, r.rc, r.salida[-3000:])
                self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], self.celdas(c), "un plan roto tiene que correr todas")
                self.assertIn("el plan no se pudo leer", r.salida)

    def test_un_documento_que_no_cambia_ni_se_escribe_ni_se_enmienda_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.plan("run-cpp-tests.sh", "", "fail")
        r1 = c.correr("--afectados")
        self.assertNotEqual(0, r1.rc)
        texto, head = c.texto_doc(), c.head()
        r2 = c.correr("--afectados")
        self.assertNotEqual(0, r2.rc)
        self.assertIn("el documento no cambia", r2.salida)
        self.assertNotIn("commiteada", r2.salida)
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))

    def test_con_bash_32_AC_074_4(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                c = self.rama(HARNESS_NUEVO)
                r = c.correr("--afectados", bash=bash)
                self.assertEqual(0, r.rc, r.salida[-3000:])
                self.assertEqual(["build", "ios"], self.celdas(c))


class TestCorridaCompleta(BaseAtestacion):
    def test_completa_sin_una_herramienta_es_rc_1_y_deja_los_campos_viejos_AC_074_4(self):
        c = self.clon()
        c.sin_herramienta("x86_64-w64-mingw32-g++")
        viejos = c.texto_doc()
        r = c.correr()
        self.assertEqual(1, r.rc, r.salida[-3000:])
        self.assertEqual("no corrido: falta MinGW", palabras(r.salida)["windows-cross"])
        self.assertEqual(["build", "cpp-tests-macos", "ios"], self.celdas(c), "lo verde se atesta aunque falte una")
        self.assertEqual(viejos, sin_celdas(c.texto_doc()))
        self.assertNotIn("GATE VERDE", r.salida)

    def test_completa_con_pin_distinto_sale_0_atesta_lo_demas_y_no_toca_lo_viejo_AC_074_4(self):
        c = self.clon()
        viejos = c.texto_doc()
        r = c.correr(env=c.env(**c.pins_con(mingw_w64_gcc="0.0.1")))
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["build", "cpp-tests-macos", "ios"], self.celdas(c))
        self.assertTrue(palabras(r.salida)["windows-cross"].startswith("corrida sin atestar: pin propio distinto"), r.salida)
        self.assertEqual(viejos, sin_celdas(c.texto_doc()))
        self.assertRegex(r.salida, r"campos viejos: intactos")

    def test_la_completa_corre_las_cuatro_sin_mirar_la_vigencia_AC_074_4(self):
        c = self.clon()
        self.assertEqual(0, c.correr().rc)
        n = len(c.llamadas("run-cpp-tests.sh"))
        self.assertEqual(0, c.correr().rc)
        self.assertEqual(2 * n, len(c.llamadas("run-cpp-tests.sh")), "una completa no repite sólo lo no vigente")


# ---------------------------------------------------------------------------
# AC-074.2: la suite verde con la traza perdida no es un rojo ni se atesta
# ---------------------------------------------------------------------------
class TestTrazaPerdida(BaseAtestacion):
    PERDIDA = ("affected-gates:trazar", "", "rc:4")

    def _verificar_sin_auditar(self, c, r, antes, desde=0):
        """`desde`: cuántas llamadas había antes de esta corrida (las de una corrida previa no cuentan)."""
        nuevas = [l for l in c.llamadas()[desde:]]
        self.assertNotEqual(0, r.rc, "una traza perdida dio verde:\n" + r.salida[-2500:])
        self.assertIn("suite verde, sin auditar", r.salida)
        self.assertIn("GATE SIN AUDITAR", r.salida)
        self.assertNotIn("GATE ROJO", r.salida, "una traza perdida no es un test rojo")
        self.assertNotIn("GATE VERDE", r.salida)
        self.assertTrue(palabras(r.salida)["cpp-tests-macos"].startswith("sin auditar"), r.salida)
        self.assertNotRegex(palabras(r.salida)["cpp-tests-macos"], r"atestada|pass|roja")
        self.assertEqual(1, len([l for l in nuevas if l["clave"] == "run-cpp-tests.sh"]), "la suite se repitió")
        self.assertEqual([], [l for l in nuevas if l["clave"] == "affected-gates:auditoria" and l["celda"] == "cpp-tests-macos"],
                         "se auditó una traza incompleta")
        self.assertEqual(antes, c.doc().get("celdas", {}).get("cpp-tests-macos"), "tocó la entrada de la celda")

    def test_con_only_no_atesta_no_borra_la_entrada_y_sale_distinto_de_cero_AC_074_2(self):
        # AC-074.2. Atrapa: tratar la traza perdida como una celda roja (`--only` borraría la entrada vigente y
        # `gates[celda]`), o como verde (la atestaría).
        c = self.clon()
        c.partir_de_master()
        c.cambiar(CPP_NUEVO)
        self.assertEqual(0, c.correr("--afectados").rc)
        antes = c.doc()["celdas"]["cpp-tests-macos"]
        texto, desde = c.texto_doc(), len(c.llamadas())
        c.plan(*self.PERDIDA)
        r = c.correr("--only", "cpp-tests-macos")
        self._verificar_sin_auditar(c, r, antes, desde)
        self.assertEqual(texto, c.texto_doc(), "el documento de atestación cambió")

    def test_con_afectados_atesta_lo_demas_y_no_mueve_nada_de_la_celda_AC_074_2(self):
        c = self.clon()
        c.partir_de_master()
        c.cambiar(CPP_NUEVO)
        viejos = c.texto_doc()
        c.plan(*self.PERDIDA)
        r = c.correr("--afectados")
        self._verificar_sin_auditar(c, r, None)
        self.assertEqual(["build", "ios", "windows-cross"], self.celdas(c), "lo verde y auditado se atesta, la celda sin auditar no")
        self.assertEqual(viejos, sin_celdas(c.texto_doc()), "movió los campos viejos")
        self.assertEqual("atestada", palabras(r.salida)["build"])

    def test_con_la_completa_sale_distinto_de_cero_y_no_mueve_los_campos_viejos_AC_074_2(self):
        c = self.clon()
        viejos = c.texto_doc()
        c.plan(*self.PERDIDA)
        r = c.correr()
        self._verificar_sin_auditar(c, r, None)
        self.assertEqual(["build", "ios", "windows-cross"], self.celdas(c))
        self.assertEqual(viejos, sin_celdas(c.texto_doc()))

    def test_la_completa_conserva_la_entrada_y_el_gates_viejo_de_la_celda_AC_074_2(self):
        # AC-074.2. Atrapa: que `registrar` reciba la celda sin auditar como roja: borraría su entrada vigente y su
        # `gates[celda]` de los campos viejos (D53) por algo que no es un rojo.
        c = self.clon()
        self.assertEqual(0, c.correr().rc)
        entrada, gates = c.doc()["celdas"]["cpp-tests-macos"], c.doc()["gates"]["cpp-tests-macos"]
        c.plan(*self.PERDIDA)
        r = c.correr()
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE SIN AUDITAR", r.salida)
        self.assertEqual(entrada, c.doc()["celdas"]["cpp-tests-macos"], "borró la entrada vigente de la celda")
        self.assertEqual(gates, c.doc()["gates"]["cpp-tests-macos"], "quitó gates[celda] de los campos viejos")
        self.assertNotIn("borrada: cpp-tests-macos", r.salida)

    def test_un_rojo_de_los_guardrails_no_se_anota_dos_veces_si_despues_hay_una_celda_sin_auditar_AC_074_2(self):
        # AC-074.2. Atrapa: que la celda sin auditar llame a `nota_fallo` con el FAILED_STEP de otro paso: el resumen
        # del rojo nombraría dos veces el mismo fallo (o uno que no es de esta celda).
        c = self.clon()
        c.plan("check:check-rt-safety.py", "", "fail")
        c.plan(*self.PERDIDA)
        r = c.correr()
        m = re.search(r"GATE ROJO\S* — fallo ([^.]+)\. ", r.salida)
        self.assertTrue(m, r.salida[-800:])
        self.assertNotIn(",", m.group(1), "nombra más de un fallo: " + m.group(1))
        self.assertIn("Sin auditar (suite verde, traza perdida): cpp-tests-macos", r.salida)

    def test_con_deriva_tambien_sale_distinto_de_cero_AC_074_2(self):
        # AC-074.2. Atrapa: que la deriva («GATE VERDE, pero SIN atestacion», rc 0) se coma el aviso: sin auditar sale != 0
        # también cuando no se pudo atestar nada por otra razón.
        c = self.clon()
        c.plan("gradlew", "compileKotlinIosArm64", "sh:git update-index --skip-worktree README.md")
        c.plan(*self.PERDIDA)
        r = c.correr()
        self.assertNotEqual(0, r.rc, r.salida[-2500:])
        self.assertIn("GATE SIN AUDITAR", r.salida)
        self.assertNotIn("GATE VERDE", r.salida)

    def test_una_traza_que_falla_por_otra_causa_sigue_siendo_roja_AC_074_2(self):
        # AC-074.2. Atrapa: que cualquier rc != 0 de `--trazar` se tome por «traza perdida»: el rc 1 (sin centinela,
        # stream muerto, árbol cambiado) es del instrumento y es rojo.
        for rc in (1, 3):
            with self.subTest(rc=rc):
                c = self.clon()
                c.plan("affected-gates:trazar", "", "rc:%d" % rc)
                r = c.correr("--only", "cpp-tests-macos")
                self.assertNotEqual(0, r.rc)
                self.assertIn("GATE ROJO", r.salida)
                self.assertNotIn("sin auditar", r.salida)
                self.assertNotIn("GATE SIN AUDITAR", r.salida)

    def test_una_suite_roja_manda_sobre_la_traza_AC_074_2(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "fail")
        c.plan(*self.PERDIDA)
        r = c.correr("--only", "cpp-tests-macos")
        self.assertIn("GATE ROJO", r.salida)
        self.assertNotIn("GATE SIN AUDITAR", r.salida)

    def test_la_traza_perdida_junto_a_otro_rojo_dice_las_dos_cosas_AC_074_2(self):
        c = self.clon()
        c.plan("windows-cross/check.py", "", "fail")
        c.plan(*self.PERDIDA)
        r = c.correr("--afectados", "no-existe")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertIn("Sin auditar (suite verde, traza perdida): cpp-tests-macos", r.salida)

    def test_el_rc_de_la_traza_perdida_de_gate_sh_es_el_de_affected_gates_AC_074_2(self):
        # AC-074.2. Atrapa: el 4 escrito en dos lugares que se desfasan.
        gate = _leer(os.path.join(base(), "scripts/gate.sh"))
        ag = _leer(os.path.join(base(), "scripts/affected-gates-real.py"))
        self.assertEqual(re.search(r"(?m)^RC_TRAZA_PERDIDA=(\d+)", gate).group(1),
                         re.search(r"(?m)^RC_TRAZA_PERDIDA = (\d+)", ag).group(1))


# ---------------------------------------------------------------------------
# D40: lo que la entrada de cpp-tests-macos dice de la suite que corrió
# ---------------------------------------------------------------------------
class TestSuiteMacos(BaseAtestacion):
    def entrada(self, c):
        return c.doc()["celdas"]["cpp-tests-macos"]

    def test_la_entrada_trae_los_tests_y_el_recurso_ausente_AC_074_4(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "ctest:6:2:1")
        self.assertEqual(0, c.correr("--afectados", "no-existe").rc)
        e = self.entrada(c)
        self.assertEqual((6, 2, 1, None), (e["tests"], e["salteados_por_recurso"], e["salteados_otros"], e["sf3"]))

    def test_con_el_sf3_la_entrada_guarda_su_sha256_y_de_donde_salio_nunca_la_ruta_AC_074_4(self):
        c = self.clon()
        sf3 = os.path.join(c.dir, "GeneralUser_GS.sf3")
        with open(sf3, "wb") as f:
            f.write(b"RIFF falso")
        import hashlib
        r = c.correr("--afectados", "no-existe", env=c.env(WMA_GENERALUSER_SF3=sf3))
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual({"sha256": hashlib.sha256(b"RIFF falso").hexdigest(), "origen": "WMA_GENERALUSER_SF3"},
                         self.entrada(c)["sf3"])
        self.assertNotIn(c.dir, c.texto_doc(), "la atestación publica una ruta de esta máquina")
        self.assertNotIn(os.path.expanduser("~"), c.texto_doc())

    def test_el_log_tiene_que_ser_el_de_esta_corrida_AC_074_4(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "ctest:5:0:0", "ctest:5:0:0:sinlog")
        self.assertEqual(0, c.correr("--only", "cpp-tests-macos").rc)
        self.assertTrue(os.path.exists(os.path.join(c.raiz, "audio/src/main/cpp/tests/build/LastTest.suite.log")))
        r = c.correr("--only", "cpp-tests-macos")
        self.assertNotEqual(0, r.rc, "tomó el LastTest.log de la corrida anterior")
        self.assertIn("GATE ROJO", r.salida)

    def test_si_el_log_y_el_resumen_no_cierran_la_celda_es_roja_AC_074_4(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "ctest:5:2:1:cuenta")
        r = c.correr("--only", "cpp-tests-macos")
        self.assertNotEqual(0, r.rc)
        self.assertIn("cpp-tests-macos:salteados", r.salida)

    def test_si_no_se_puede_obtener_el_sf3_la_celda_es_roja_AC_074_4(self):
        c = self.clon()
        ruta = os.path.join(c.raiz, "scripts/gate-attestation.py")
        texto = _leer(ruta)
        roto = texto.replace("def cmd_sf3(a):\n", "def cmd_sf3(a):\n    raise ErrorInterno('sf3 de mentira')\n", 1)
        self.assertNotEqual(texto, roto)
        c.cambiar({"scripts/gate-attestation.py": roto})
        r = c.correr("--only", "cpp-tests-macos")
        self.assertNotEqual(0, r.rc)
        self.assertIn("cpp-tests-macos:sf3", r.salida)


# ---------------------------------------------------------------------------
# AC-074.8: gate.sh --estado
# ---------------------------------------------------------------------------
class TestEstado(BaseAtestacion):
    def test_estado_imprime_las_ocho_celdas_y_no_toca_nada_AC_074_8(self):
        c = self.rama(HARNESS_NUEVO)
        self.assertEqual(0, c.correr("--afectados").rc)
        with open(os.path.join(c.raiz, "README.md"), "a") as f:
            f.write("sucio\n")
        texto, head = c.texto_doc(), c.head()
        antes = len(c.llamadas())
        r = c.correr("--estado")
        self.assertEqual(0, r.rc, r.salida)
        lineas = [l for l in r.salida.splitlines() if re.match(r"^[a-z-]+: ", l) and not l.startswith("aviso")]
        self.assertEqual(list(OCHO), [l.split(":")[0] for l in lineas])
        estados = {l.split(": ")[0]: l.split(": ")[1] for l in lineas}
        self.assertEqual("atestada", estados["build"])
        self.assertEqual("atestada", estados["ios"])
        self.assertEqual("no-afectada", estados["cpp-tests-macos"])
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))
        self.assertEqual([], c.llamadas()[antes:], "--estado llamó a una herramienta (Gradle, xcodebuild, xcrun...)")
        self.assertEqual(" M README.md", c.sh("git status --porcelain").stdout.rstrip("\n"), "--estado escribió")

    def test_estado_sin_atestacion_nombra_lo_pendiente_AC_074_8(self):
        c = self.rama(CPP_NUEVO)
        r = c.correr("--estado")
        self.assertEqual(0, r.rc, r.salida)
        estados = dict(l.split(": ", 2)[:2] for l in r.salida.splitlines() if re.match(r"^[a-z-]+: ", l) and not l.startswith("aviso"))
        for celda in ("ios", "cpp-tests-macos", "windows-cross"):
            self.assertEqual("pendiente", estados[celda])
        self.assertEqual("falta", estados["build"])
        self.assertNotIn("atestada", estados.values())


# ---------------------------------------------------------------------------
# Las combinaciones sin sentido y la ayuda
# ---------------------------------------------------------------------------
class TestUso(BaseAtestacion):
    def test_las_combinaciones_sin_sentido_son_rc_2_y_no_corren_nada_AC_074_4(self):
        casos = [("--only", "ios", "--afectados"), ("--afectados", "--only", "ios"), ("--only", "ios", "--estado"),
                 ("--estado", "--with-sanitizers"), ("--afectados", "--estado"), ("--estado", "--no-amend"),
                 ("--afectados", "--with-sanitizers"), ("--only", "ios", "--no-amend"),
                 ("--only", "ios", "--with-sanitizers"), ("--resolver-atestacion", "--no-amend"),
                 ("--resolver-atestacion", "--afectados"), ("--resolver-atestacion", "--only", "ios"),
                 ("--resolver-atestacion", "--estado"), ("--only"), ("--only", "no-existe"), ("--only", "lints", "--afectados"),
                 ("--only", "lints", "--no-amend"), ("--no-existe",)]
        for args in casos:
            with self.subTest(args=args):
                c = self.clon()
                head = c.head()
                r = c.correr(*((args,) if isinstance(args, str) else args))
                self.assertEqual(2, r.rc, r.salida)
                self.assertEqual([], c.llamadas(), "corrió algo con argumentos sin sentido")
                self.assertEqual(head, c.head())

    def test_la_ayuda_nombra_los_modos_AC_074_4(self):
        c = self.clon()
        r = c.correr("-h")
        self.assertEqual(0, r.rc)
        for modo in ("gate.sh --afectados [base]", "gate.sh --estado [base]", "gate.sh --resolver-atestacion",
                     "gate.sh --only ios", "gate.sh --only lints", "gate.sh --with-sanitizers", "gate.sh --no-amend"):
            self.assertIn(modo, r.salida)
        self.assertNotIn("set -uo", r.salida)


# ---------------------------------------------------------------------------
# AC-074.5: gate.sh --resolver-atestacion, con merges de verdad
# ---------------------------------------------------------------------------
class TestResolver(BaseAtestacion):
    def dos_ramas(self, extra_b=None):
        """lado-a (harness) y lado-b (contrato de C++, y `extra_b`), cada una con su atestación, partiendo de la misma base."""
        c = self.clon()
        c.partir_de_master()
        c.sh("git checkout -q -b base-comun")
        for lado, archivos in (("lado-a", {"harness/A.kt": "fun a() = 1\n"}),
                               ("lado-b", dict({"docs/tuner/accuracy_contract.md": "contrato de la rama b\n"}, **(extra_b or {})))):
            c.sh("git checkout -q -b %s base-comun" % lado)
            c.cambiar(archivos)
            r = c.correr("--afectados")
            self.assertEqual(0, r.rc, r.salida[-3000:])
        c.sh("git checkout -q lado-a")
        m = c.sh("git merge --no-edit lado-b")
        self.assertIn(".github/local-gate.json", c.sh("git ls-files -u").stdout, "el caso supone un conflicto en la atestación:\n" + m.stdout + m.stderr)
        return c

    def test_conserva_lo_que_prueba_el_arbol_resultante_y_queda_solo_commitear_AC_074_5(self):
        c = self.dos_ramas()
        head = c.head()
        r = c.correr("--resolver-atestacion")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual("", c.sh("git ls-files -u").stdout, "quedó el conflicto")
        self.assertEqual(head, c.head(), "commiteó")
        self.assertEqual(0, c.sh("git rev-parse -q --verify MERGE_HEAD").returncode, "terminó el merge")
        self.assertIn(".github/local-gate.json", c.sh("git diff --cached --name-only").stdout)
        self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], self.celdas(c))
        self.assertEqual(0, c.sh("git commit -q --no-edit").returncode)
        for celda in CELDAS:
            v = c.sh("python3 scripts/gate-attestation.py verificar %s" % celda)
            self.assertEqual(0, v.returncode, v.stdout + v.stderr)

    def test_descarta_lo_que_el_otro_lado_invalida_AC_074_5(self):
        c = self.dos_ramas(extra_b={"harness/B.kt": "fun b() = 1\n"})
        r = c.correr("--resolver-atestacion")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertEqual(["cpp-tests-macos", "windows-cross"], self.celdas(c), "conservó un pass de otro árbol")

    def test_con_otro_conflicto_se_niega_y_no_toca_nada_AC_074_5(self):
        c = self.clon()
        c.partir_de_master()
        c.sh("git checkout -q -b base-comun")
        for lado in ("lado-a", "lado-b"):
            c.sh("git checkout -q -b %s base-comun" % lado)
            c.cambiar({"harness/%s.kt" % lado: "x\n"})
            with open(os.path.join(c.raiz, "README.md"), "a") as f:
                f.write("%s\n" % lado)
            c.sh("git commit -qam readme")
            self.assertEqual(0, c.correr("--afectados").rc)
        c.sh("git checkout -q lado-a")
        c.sh("git merge --no-edit lado-b")
        self.assertIn("README.md", c.sh("git ls-files -u").stdout)
        antes = (c.sh("git ls-files -u").stdout, c.texto_doc(), c.sh("git status --porcelain").stdout)
        r = c.correr("--resolver-atestacion")
        self.assertNotEqual(0, r.rc)
        self.assertIn("quedan otros archivos en conflicto", r.salida)
        self.assertIn("README.md", r.salida)
        self.assertEqual(antes, (c.sh("git ls-files -u").stdout, c.texto_doc(), c.sh("git status --porcelain").stdout))

    def test_sin_merge_en_curso_se_niega_y_no_toca_nada_AC_074_5(self):
        c = self.rama(HARNESS_NUEVO)
        self.assertEqual(0, c.correr("--afectados").rc)
        texto, head = c.texto_doc(), c.head()
        r = c.correr("--resolver-atestacion")
        self.assertNotEqual(0, r.rc)
        self.assertEqual((texto, head), (c.texto_doc(), c.head()))
        self.sin_sucio(c)
        self.assertEqual([], [f for f in os.listdir(os.path.join(c.raiz, ".github")) if "tmp" in f], "dejó un temporal")

    def test_resolver_no_corre_ninguna_celda_AC_074_5(self):
        c = self.dos_ramas()
        antes = c.caros()
        self.assertEqual(0, c.correr("--resolver-atestacion").rc)
        self.assertEqual(antes, c.caros())


# ---------------------------------------------------------------------------
# Cierre de la revisión de REQ-074.2: lo que el gate hace cuando el camino feliz se tuerce
# ---------------------------------------------------------------------------
def funcion_de_gate(nombre):
    """El texto de una función de gate.sh (la que empieza en `nombre() {` y cierra en `}` al margen)."""
    m = re.search(r"^%s\(\) \{\n.*?^\}\n" % re.escape(nombre), _leer(os.path.join(FUENTE, "scripts/gate.sh")), re.M | re.S)
    if not m:
        raise AssertionError("no se encontró la función %s en gate.sh" % nombre)
    return m.group(0)


class TestRunCppTests(unittest.TestCase):
    """Punto 1: run-cpp-tests.sh REAL, con cmake y ctest falsos. Su `ctest -N` pisa el LastTest.log con uno vacío."""

    CTEST = """#!/bin/sh
dir=""; lista=""
while [ $# -gt 0 ]; do
    case "$1" in --test-dir) dir="$2"; shift ;; -N) lista=1 ;; esac
    shift
done
mkdir -p "$dir/Testing/Temporary"
if [ -n "$lista" ]; then : > "$dir/Testing/Temporary/LastTest.log"; echo "Total Tests: 3"; exit 0; fi
[ -n "$FALSO_SIN_LOG" ] || printf 'log de la suite\\n' > "$dir/Testing/Temporary/LastTest.log"
exit "${FALSO_RC:-0}"
"""

    def armar(self):
        d = tempfile.mkdtemp(prefix="wma-run-cpp.")
        self.addCleanup(shutil.rmtree, d, True)
        raiz = os.path.join(d, "repo")
        for rel in ("scripts/run-cpp-tests.sh",):
            _escribir(os.path.join(raiz, rel), _leer(os.path.join(FUENTE, rel)))
        _escribir(os.path.join(raiz, "scripts/check-windows-not-run.py"), "#!/usr/bin/env python3\n")
        os.makedirs(os.path.join(raiz, "audio/src/main/cpp/tests"))
        _escribir(os.path.join(d, "bin/cmake"), "#!/bin/sh\nexit 0\n")
        _escribir(os.path.join(d, "bin/ctest"), self.CTEST)
        # El script sólo cuenta los tests con `ctest -N` si pudo sellar el árbol (git) y el sello no se movió.
        _escribir(os.path.join(raiz, ".gitignore"), "audio/src/main/cpp/tests/build*/\n", 0o644)
        git("init", "--quiet", cwd=raiz)
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
            git("config", k, v, cwd=raiz)
        git("add", "-A", cwd=raiz)
        git("commit", "--quiet", "-m", "base", cwd=raiz)
        return raiz, os.path.join(d, "bin")

    def correr(self, raiz, bin_, **env):
        e = {k: v for k, v in os.environ.items() if k not in ("SANITIZE", "CLEAN", "CTEST_JOBS")}
        e.update(PATH=bin_ + os.pathsep + os.environ["PATH"], **env)
        return subprocess.run(["bash", os.path.join(raiz, "scripts/run-cpp-tests.sh")], cwd=raiz, env=e,
                              capture_output=True, text=True, timeout=120)

    def test_conserva_el_log_de_la_suite_aunque_el_ctest_N_lo_pise_AC_074_4(self):
        raiz, bin_ = self.armar()
        p = self.correr(raiz, bin_)
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        build = os.path.join(raiz, "audio/src/main/cpp/tests/build")
        self.assertEqual("log de la suite\n", _leer(os.path.join(build, "LastTest.suite.log")))
        self.assertEqual("", _leer(os.path.join(build, "Testing/Temporary/LastTest.log")), "el caso supone que `ctest -N` pisa el log")

    def test_la_copia_es_donde_la_lee_gate_sh_AC_074_4(self):
        raiz, bin_ = self.armar()
        self.assertEqual(0, self.correr(raiz, bin_).returncode)
        leido = re.search(r'^LASTTEST_LOG="([^"]+)"', _leer(os.path.join(FUENTE, "scripts/gate.sh")), re.M).group(1)
        self.assertTrue(os.path.isfile(os.path.join(raiz, leido)), "gate.sh lee %s y run-cpp-tests.sh no lo deja ahi" % leido)

    def test_la_copia_de_una_corrida_anterior_se_borra_al_arrancar_AC_074_4(self):
        raiz, bin_ = self.armar()
        build = os.path.join(raiz, "audio/src/main/cpp/tests/build")
        _escribir(os.path.join(build, "LastTest.suite.log"), "de otra corrida\n", 0o644)
        p = self.correr(raiz, bin_, FALSO_SIN_LOG="1")
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        self.assertFalse(os.path.exists(os.path.join(build, "LastTest.suite.log")), "quedó la copia de otra corrida")

    def test_con_la_suite_roja_el_rc_se_conserva_y_la_copia_tambien_AC_074_4(self):
        raiz, bin_ = self.armar()
        p = self.correr(raiz, bin_, FALSO_RC="3")
        self.assertEqual(3, p.returncode)
        self.assertEqual("log de la suite\n", _leer(os.path.join(raiz, "audio/src/main/cpp/tests/build/LastTest.suite.log")))

    def test_con_sanitizer_la_copia_va_a_su_build_dir_AC_074_4(self):
        raiz, bin_ = self.armar()
        p = self.correr(raiz, bin_, SANITIZE="thread")
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)
        self.assertEqual("log de la suite\n", _leer(os.path.join(raiz, "audio/src/main/cpp/tests/build-san/thread/LastTest.suite.log")))


class TestChequeoReal(unittest.TestCase):
    """Punto 2: los lints de guardrails de verdad sobre el árbol, no los stubs."""

    def test_check_dep_pins_real_sobre_el_arbol_AC_074_4(self):
        raiz = tempfile.mkdtemp(prefix="wma-dep-pins.")
        self.addCleanup(shutil.rmtree, raiz, True)
        clon = os.path.join(raiz, "repo")
        clonar(REPO, clon)
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false"), ("core.hooksPath", "/dev/null")):
            git("config", k, v, cwd=clon)
        for rel in BAJO_PRUEBA:
            origen = os.path.join(FUENTE, rel)
            if os.path.exists(origen):
                shutil.copy2(origen, os.path.join(clon, rel))
        git("add", "-A", cwd=clon)
        p = subprocess.run([sys.executable, "scripts/check-dep-pins.py"], cwd=clon, capture_output=True, text=True)
        self.assertEqual(0, p.returncode, p.stdout + p.stderr)


class TestEspera(unittest.TestCase):
    """Punto 7: la espera de un paso sondea y no depende de un único `wait` (bash 3.2 pierde la señal que cae antes de él)."""

    def correr_bash(self, bash, cuerpo, timeout=60):
        d = tempfile.mkdtemp(prefix="wma-espera.")
        self.addCleanup(shutil.rmtree, d, True)
        ruta = os.path.join(d, "espera.sh")
        _escribir(ruta, funcion_de_gate("esperar_pid") + cuerpo)
        return subprocess.run([bash, ruta], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def test_un_paso_largo_devuelve_su_rc_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                p = self.correr_bash(bash, '( sleep 3; exit 7 ) &\nesperar_pid $!; rc=$?\necho "rc=$rc"\n')
                self.assertIn("rc=7", p.stdout, p.stdout + p.stderr)

    def test_la_espera_sondea_en_vez_de_bloquear_en_un_wait_AC_074_12(self):
        # Un `sleep` por sondeo: con un único `wait` bloqueante (el que pierde la señal en bash 3.2) no hay ninguno.
        for bash in BASHES:
            with self.subTest(bash=bash):
                p = self.correr_bash(bash, 'n=0\nsleep() { n=$((n+1)); command sleep "$@"; }\n'
                                           '( command sleep 1; exit 0 ) &\nesperar_pid $!; rc=$?\necho "rc=$rc n=$n"\n')
                m = re.search(r"rc=(\d+) n=(\d+)", p.stdout)
                self.assertIsNotNone(m, p.stdout + p.stderr)
                self.assertGreaterEqual(int(m.group(2)), 3, "la espera no sondea: " + p.stdout)

    def test_un_paso_corto_no_paga_latencia_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                t0 = time.time()
                p = self.correr_bash(bash, 'for i in 1 2 3 4 5 6 7 8 9 10; do ( exit 3 ) & esperar_pid $!; rc=$?; done\necho "rc=$rc"\n')
                self.assertIn("rc=3", p.stdout)
                self.assertLess(time.time() - t0, 5, "diez pasos instantáneos tardaron más de 5 s")

    def _rafaga(self, bash, repeticiones, trabajadores=4):
        d = tempfile.mkdtemp(prefix="wma-rafaga.")
        self.addCleanup(shutil.rmtree, d, True)
        ruta = os.path.join(d, "rafaga.sh")
        _escribir(ruta, funcion_de_gate("esperar_pid") + """
trap 'kill $(jobs -p) 2>/dev/null; exit 143' TERM
echo START
sleep 30 &
esperar_pid $!
echo FIN
""")
        import random
        import threading
        lentos, lock = [], threading.Lock()

        def trabajador():
            azar = random.Random()
            for _ in range(repeticiones):
                p = subprocess.Popen([bash, ruta], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                                     preexec_fn=_como_desde_una_terminal)
                p.stdout.readline()
                time.sleep(azar.uniform(0, 0.004))
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    with lock:
                        lentos.append(p.pid)
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.stdout.close()
        hilos = [threading.Thread(target=trabajador) for _ in range(trabajadores)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        return lentos

    def test_un_TERM_apenas_arrancado_el_paso_no_espera_a_que_termine_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                self.assertEqual([], self._rafaga(bash, 400), "un TERM mandado apenas arrancó el paso se difirió hasta que terminó")

    def test_ningun_wait_pelado_fuera_de_esperar_pid_AC_074_12(self):
        codigo = ejecutable(_leer(os.path.join(FUENTE, "scripts/gate.sh")))
        sin = codigo.replace(funcion_de_gate("esperar_pid"), "")
        self.assertEqual([], re.findall(r"(?m)(?:^[ \t]*|[;&|({][ \t]*|\bdo\s+|\bthen\s+)wait\b.*", sin),
                         "un `wait` suelto vuelve a depender de un único wait")


class TestWatchers(unittest.TestCase):
    """Punto 11: el watcher del techo global sólo señala al gate si sigue siendo su padre (las funciones REALES de gate.sh)."""
    FUNCIONES = ("mi_pid", "hijo_de", "padre_confirmado", "avisar_ps_mudo", "nap_de_hijo", "descendants", "escalar_techo",
                 "vigilar_techo")

    def correr_bash(self, bash, cuerpo, timeout=60):
        d = tempfile.mkdtemp(prefix="wma-watchers.")
        self.addCleanup(shutil.rmtree, d, True)
        trabajo = os.path.join(d, "trabajo")  # `escalar_techo` lo borra entero
        os.makedirs(trabajo)
        previa = 'WORK_DIR="%s"; LOG="%s/log"; ESCALA_ESPERA=1; GLOBAL_TIMEOUT=1; SIM_LIMPIEZA_INTENTOS=1; PS_REINTENTOS=3\n' % (trabajo, d)
        previa += 'STEP_FILE="%s/paso"; RESULTS="%s/res"\nborrar_por_nombre() { echo borrado >> "$LOG"; }\n' % (d, d)
        ruta = os.path.join(d, "watchers.sh")
        _escribir(ruta, previa + "".join(funcion_de_gate(f) for f in self.FUNCIONES) + cuerpo)
        p = subprocess.run([bash, ruta], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        log = _leer(os.path.join(d, "log")) if os.path.exists(os.path.join(d, "log")) else ""
        return p, log

    def test_escalar_techo_no_mata_a_un_proceso_que_no_es_el_gate_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                t0 = time.time()
                p, log = self.correr_bash(bash, 'sleep 300 &\nvictima=$!\nESCALA_ESPERA=30\n'
                                                '( mi_pid "$WORK_DIR/w.pid"; escalar_techo "$victima" "$MI_PID" )\n'
                                                'kill -0 "$victima" 2>/dev/null && echo VIVA || echo MUERTA\nkill "$victima"\n')
                self.assertIn("VIVA", p.stdout, p.stdout + p.stderr)
                self.assertEqual("", log, "escaló sobre algo que no es su gate")
                self.assertLess(time.time() - t0, 10, "el watcher esperó la escalada entera en vez de retirarse al ver que el gate no es su padre")

    def test_escalar_techo_comprueba_el_padre_justo_antes_del_KILL_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                # el padre es el gate durante la espera y deja de serlo justo después: no hay KILL
                p, log = self.correr_bash(bash, 'sleep 300 &\nvictima=$!\nn=0\nhijo_de() { n=$((n+1)); [ "$n" -le 1 ]; }\n'
                                                '( escalar_techo "$victima" 4242 )\n'
                                                'kill -0 "$victima" 2>/dev/null && echo VIVA || echo MUERTA\nkill "$victima"\n')
                self.assertIn("VIVA", p.stdout, p.stdout + p.stderr)
                self.assertEqual("", log)

    def test_el_watcher_comprueba_el_padre_justo_antes_del_TERM_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash, caso="deja de ser su padre"):
                p, log = self.correr_bash(bash, 'kill() { echo "kill $*" >> "$LOG"; }\nn=0\n'
                                                'hijo_de() { n=$((n+1)); [ "$n" -le 1 ]; }\n( vigilar_techo 4242 )\n')
                self.assertEqual("", log, p.stdout + p.stderr)
            with self.subTest(bash=bash, caso="sigue siendo su padre"):
                p, log = self.correr_bash(bash, 'kill() { echo "kill $*" >> "$LOG"; }\nhijo_de() { true; }\n( vigilar_techo 4242 )\n')
                self.assertIn("kill -TERM 4242", log, p.stdout + p.stderr)


    # ---- un `ps` que falla no es «el gate ya no es mi padre»
    # El `ps` falso responde de verdad salvo en la consulta del ppid de un pid (`-o ppid= -p`), que falla la primera
    # vez (`una-vez`), siempre (`siempre`), mientras no exista `ps-vuelve` (`un-rato`: falla por un rato y vuelve) o que
    # tarda un segundo en contestar (`lento`).
    PS_FALSO = ('ps() { case "$*" in *"ppid="*) '
                'if [ "$PS_MODO" = siempre ]; then return 1; fi\n'
                'if [ "$PS_MODO" = un-rato ] && [ ! -f "$WORK_DIR/../ps-vuelve" ]; then return 1; fi\n'
                'if [ "$PS_MODO" = lento ]; then sleep 1; fi\n'
                'if [ "$PS_MODO" = una-vez ] && [ ! -f "$WORK_DIR/../ps-fallo" ]; then : > "$WORK_DIR/../ps-fallo"; return 1; fi ;; esac\n'
                'command ps "$@"; }\n')

    # Espera a que el watcher diga algo en su stderr: se sincroniza por lo que pasó y no por cuánto tardó (REQ-002).
    ESPERAR_EN = ('ERR="$(dirname "$WORK_DIR")/err"; : > "$ERR"\n'
                  'esperar_en() { local n=0; until grep -q "$1" "$ERR"; do n=$((n+1)); '
                  '[ "$n" -gt 200 ] && { echo "esperar_en: se agotó la espera" >&2; return 1; }; sleep 0.2; done; }\n')

    def watcher(self, bash, modo, cuerpo, timeout=60):
        return self.correr_bash(bash, 'PS_MODO=%s\n%s%sgate=$$\n' % (modo, self.PS_FALSO, self.ESPERAR_EN) + cuerpo, timeout)

    def test_un_ps_que_falla_una_vez_no_retira_al_watcher_AC_074_12(self):
        # AC-074.12. Bug: `hijo_de` leía un `ps` fallido como «el gate no es mi padre» y el watcher del techo global (y
        # el heartbeat) se retiraba para siempre: el gate quedaba sin techo.
        for bash in BASHES:
            for modo in ("una-vez", "ninguno"):
                with self.subTest(bash=bash, ps=modo):
                    p, _log = self.watcher(bash, modo, '( mi_pid "$WORK_DIR/w.pid"; nap_de_hijo 2 "$gate" "$MI_PID"; echo "rc=$?" )\n')
                    self.assertIn("rc=0", p.stdout, p.stdout + p.stderr)
                    self.assertNotIn("no contesta", p.stderr)

    def test_con_ps_mudo_el_watcher_sigue_y_lo_dice_una_sola_vez_AC_074_12(self):
        # AC-074.12. Bug: retirarse en silencio con `ps` mudo, o avisar en cada vuelta (el aviso no es por watcher
        # sino por corrida: el archivo se crea con noclobber).
        for bash in BASHES:
            with self.subTest(bash=bash):
                p, _log = self.watcher(bash, "siempre", '( mi_pid "$WORK_DIR/w.pid"; nap_de_hijo 2 "$gate" "$MI_PID"; echo "rc=$?" )\n'
                                                        '( mi_pid "$WORK_DIR/w2.pid"; nap_de_hijo 1 "$gate" "$MI_PID"; echo "rc=$?" )\n')
                self.assertEqual(["rc=0", "rc=0"], p.stdout.split(), p.stdout + p.stderr)
                self.assertEqual(1, p.stderr.count("no contesta"), p.stderr)

    def test_con_ps_mudo_el_watcher_se_retira_si_el_gate_ya_no_existe_AC_074_12(self):
        # AC-074.12. Bug: con `ps` roto y el gate muerto (un SIGKILL no pasa por su trap) el watcher no se retiraba nunca:
        # sin `ps` sólo queda `kill -0` para saber que el gate no está.
        for bash in BASHES:
            with self.subTest(bash=bash):
                t0 = time.time()
                p, _log = self.watcher(bash, "siempre", 'sleep 1 &\ng=$!\n'
                                                        '( mi_pid "$WORK_DIR/w.pid"; nap_de_hijo 30 "$g" "$MI_PID"; echo "rc=$?" > "$WORK_DIR/../rc" ) &\n'
                                                        'w=$!\nwait "$g"\nwait "$w"\ncat "$WORK_DIR/../rc"\n')
                self.assertEqual("rc=1", p.stdout.strip(), p.stdout + p.stderr)
                self.assertLess(time.time() - t0, 15)

    def test_con_ps_mudo_al_vencer_el_techo_no_se_senala_a_nadie_y_se_dice_AC_074_12(self):
        # AC-074.12. Bug: mandar TERM sin haber confirmado que el pid es el gate. Con `ps` que falla una vez, en cambio,
        # el techo SÍ vence: la consulta se reintenta.
        for bash in BASHES:
            with self.subTest(bash=bash, ps="siempre"):
                # reintenta para siempre: se espera a que avise, se lo deja dar un par de vueltas más y se lo retira
                p, log = self.watcher(bash, "siempre", 'kill() { echo "kill $*" >> "$LOG"; }\n'
                                                        '( vigilar_techo "$gate" ) 2> "$ERR" &\nw=$!\n'
                                                        'esperar_en "no se puede confirmar"; sleep 3\nbuiltin kill "$w"\ncat "$ERR" >&2\n')
                self.assertEqual([], [l for l in log.splitlines() if l != "kill -0 %s" % l.split()[-1]],
                                 "señaló sin confirmar que el pid es el gate: " + log)  # `kill -0` sólo sondea
                self.assertEqual(1, p.stderr.count("no se puede confirmar"), p.stderr)
            with self.subTest(bash=bash, ps="una-vez"):
                p, log = self.watcher(bash, "una-vez", 'kill() { echo "kill $*" >> "$LOG"; }\n( vigilar_techo "$gate" )\n')
                self.assertIn("kill -TERM", log, p.stdout + p.stderr)

    def test_con_ps_mudo_un_rato_al_vencer_el_techo_se_reintenta_y_se_senala_al_volver_AC_074_12(self):
        # AC-074.12. Bug: con `ps` mudo justo al vencer el techo el watcher se retiraba para siempre: el techo no se
        # cumplía nunca. Ahora avisa una vez, reintenta cada segundo y señala recién cuando `ps` confirma que es el gate.
        for bash in BASHES:
            with self.subTest(bash=bash):
                p, log = self.watcher(bash, "un-rato", 'kill() { [ -f "$WORK_DIR/../ps-vuelve" ] && echo "con-ps $*" >> "$LOG" || echo "sin-ps $*" >> "$LOG"; }\n'
                                                        '( esperar_en "no se puede confirmar"; : > "$WORK_DIR/../ps-vuelve" ) &\n( vigilar_techo "$gate" ) 2> "$ERR"\ncat "$ERR" >&2\n')
                señales = [l for l in log.splitlines() if " -0 " not in l]
                self.assertTrue(any(l.startswith("con-ps -TERM") for l in señales), "no señaló cuando ps volvió:\n%s\n%s" % (log, p.stderr))
                self.assertEqual([], [l for l in señales if l.startswith("sin-ps")], "señaló sin haber confirmado el pid: " + log)
                self.assertEqual(1, p.stderr.count("no se puede confirmar que"), p.stderr)

    def test_con_ps_mudo_al_vencer_el_techo_el_watcher_sale_cuando_el_gate_ya_no_existe_AC_074_12(self):
        # AC-074.12. Bug: reintentar sin mirar `kill -0`: con `ps` roto y el gate muerto (un SIGKILL) el watcher quedaba vivo.
        for bash in BASHES:
            with self.subTest(bash=bash):
                t0 = time.time()
                p, log = self.watcher(bash, "siempre", 'GLOBAL_TIMEOUT=1\nsleep 300 &\ng=$!\n( vigilar_techo "$g" ) 2> "$ERR" &\nw=$!\n'
                                                        'esperar_en "no se puede confirmar"; kill -9 "$g"; wait "$g" 2>/dev/null\n'
                                                        'wait "$w"\necho "rc=$?"\ncat "$ERR" >&2\n')
                self.assertEqual("rc=0", p.stdout.strip(), p.stdout + p.stderr)
                self.assertNotIn("abortando", p.stderr)
                self.assertEqual(1, p.stderr.count("no se puede confirmar que"), p.stderr)
                self.assertLess(time.time() - t0, 15)

    def test_el_techo_se_mide_por_reloj_y_no_por_tajadas_AC_074_12(self):
        # AC-074.12. Bug: contar tajadas de 1 s: un `ps` que tarda 1 s por consulta estiraba cada tajada a 2 s y un techo de 10 s
        # a 20 s. El valor del techo no cambia: sólo se mide con reloj.
        for bash in BASHES:
            with self.subTest(bash=bash):
                t0 = time.time()
                p, _log = self.watcher(bash, "lento", '( mi_pid "$WORK_DIR/w.pid"; nap_de_hijo 10 "$gate" "$MI_PID"; echo "rc=$?" )\n')
                self.assertIn("rc=0", p.stdout, p.stdout + p.stderr)
                self.assertLess(time.time() - t0, 17, "un ps lento estiró el techo")
                self.assertGreaterEqual(time.time() - t0, 8, "el techo venció antes de tiempo")

    def test_con_ps_mudo_la_escalada_no_mata_y_se_dice_AC_074_12(self):
        # AC-074.12. Bug: el KILL de la escalada sin haber confirmado que el pid es el gate.
        for bash in BASHES:
            with self.subTest(bash=bash, ps="siempre"):
                p, log = self.watcher(bash, "siempre", 'kill() { echo "kill $*" >> "$LOG"; }\n'
                                                        '( mi_pid "$WORK_DIR/w.pid"; escalar_techo "$gate" "$MI_PID" ) 2> "$ERR" &\nw=$!\n'
                                                        'esperar_en "no se puede confirmar"; sleep 3\nbuiltin kill "$w"\ncat "$ERR" >&2\n')
                self.assertNotIn("kill -9", log)
                self.assertEqual(1, p.stderr.count("no se puede confirmar"), p.stderr)
                self.assertIn("no se puede confirmar", p.stderr)
            with self.subTest(bash=bash, ps="una-vez"):
                p, log = self.watcher(bash, "una-vez", 'kill() { echo "kill $*" >> "$LOG"; }\n'
                                                        '( mi_pid "$WORK_DIR/w.pid"; escalar_techo "$gate" "$MI_PID" )\n')
                self.assertIn("kill -9", log, p.stdout + p.stderr)


    def test_con_ps_mudo_un_rato_la_escalada_reintenta_y_mata_al_volver_AC_074_12(self):
        # AC-074.12. Bug: con `ps` mudo en la confirmación final la escalada se rendía para siempre: con `ps` de vuelta, el
        # gate atascado y su simulador seguían vivos y ya no quedaba ningún techo.
        for bash in BASHES:
            with self.subTest(bash=bash):
                p, log = self.watcher(bash, "un-rato", 'kill() { [ -f "$WORK_DIR/../ps-vuelve" ] && echo "con-ps $*" >> "$LOG" || echo "sin-ps $*" >> "$LOG"; }\n'
                                                        '( esperar_en "no se puede confirmar"; : > "$WORK_DIR/../ps-vuelve" ) &\n'
                                                        '( mi_pid "$WORK_DIR/w.pid"; escalar_techo "$gate" "$MI_PID" ) 2> "$ERR"\ncat "$ERR" >&2\n')
                self.assertIn("con-ps -9", log, p.stdout + p.stderr)
                self.assertNotIn("sin-ps -9", log, "mató sin haber confirmado el pid")
                self.assertEqual(1, p.stderr.count("no se puede confirmar"), p.stderr)

    def test_si_ps_no_pudo_listar_la_escalada_vuelve_a_listar_antes_de_matar_AC_074_12(self):
        # AC-074.12. Bug: `ps` falla al listar y enseguida confirma al padre: moría sólo el gate y el paso que lo atascó
        # quedaba vivo, sin nadie que lo vigile.
        for bash in BASHES:
            with self.subTest(bash=bash):
                p, log = self.correr_bash(bash, 'kill() { echo "kill $*" >> "$LOG"; }\nhijo_de() { true; }\n'
                                                'descendants() { [ -f "$WORK_DIR/../listo" ] && { echo 5151; return 0; }; : > "$WORK_DIR/../listo"; return 1; }\n'
                                                '( escalar_techo 4242 77 )\n')
                self.assertIn("kill -9 5151 4242", log, p.stdout + p.stderr)
                self.assertEqual(1, log.count("kill -9"), log)

    def test_con_ps_mudo_la_escalada_sale_si_el_gate_ya_no_existe_AC_074_12(self):
        # AC-074.12. Bug: reintentar sin mirar `kill -0`: con `ps` roto y el gate muerto la escalada no terminaba nunca.
        for bash in BASHES:
            with self.subTest(bash=bash):
                p, _log = self.watcher(bash, "siempre", 'sleep 300 &\ng=$!\n'
                                                         '( mi_pid "$WORK_DIR/w.pid"; escalar_techo "$g" "$MI_PID" ) 2> "$ERR" &\nw=$!\n'
                                                         'esperar_en "no se puede confirmar"; kill -9 "$g"; wait "$g" 2>/dev/null\n'
                                                         'wait "$w"\necho "rc=$?"\ncat "$ERR" >&2\n')
                self.assertEqual("rc=0", p.stdout.strip(), p.stdout + p.stderr)
                self.assertEqual(1, p.stderr.count("no se puede confirmar"), p.stderr)
                self.assertNotIn("se lo mata y se borra", p.stderr)


class TestCierreDeRevision(BaseAtestacion):
    # ---- punto 1: el LastTest.log sobrevive al `ctest -N`
    def test_la_suite_atesta_aunque_ctest_N_pise_el_log_AC_074_4(self):
        c = self.clon()
        c.plan("run-cpp-tests.sh", "", "ctest:6:2:1")
        r = c.correr("--only", "cpp-tests-macos")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        build = os.path.join(c.raiz, "audio/src/main/cpp/tests/build")
        self.assertEqual("", _leer(os.path.join(build, "Testing/Temporary/LastTest.log")), "el stub no reprodujo el pisado")

    # ---- punto 3: cualquier rojo deja los campos viejos
    def test_un_sanitizer_rojo_atesta_las_celdas_y_deja_los_campos_viejos_AC_074_4(self):
        c = self.clon()
        viejos = c.texto_doc()
        c.plan("run-cpp-tests.sh", "", "ok", "fail")
        r = c.correr("--with-sanitizers")
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertIn("sanitizers:asan-ubsan", r.salida)
        self.assertEqual(["build", "cpp-tests-macos", "ios", "windows-cross"], sorted(c.doc()["celdas"]), "las celdas verdes se atestan igual")
        self.assertEqual(viejos, sin_celdas(c.texto_doc()), "un sanitizer rojo movió los campos viejos")
        self.assertIn("campos viejos: intactos", r.salida)

    # ---- punto 4: el simulador de un `create` interrumpido
    def _de_otro_gate(self, c):
        """El simulador de OTRO gate vivo (su pid no es el de esta corrida): la búsqueda por nombre no puede llevárselo."""
        return c.agregar_sim("wma-gate-%d-%d-4242-1" % (os.getpid(), int(time.time())), "Booted")

    def _sigue_el_de_otro_gate(self, c, udid):
        propios = {s["udid"]: s for s in c.sims()}
        self.assertIn(udid, propios, "la limpieza por nombre borró el simulador de otro gate")
        self.assertEqual("Booted", propios[udid]["state"], "la limpieza por nombre apagó el simulador de otro gate")

    def _create_con_señal(self, bash, accion):
        c = self.clon()
        otro = self._de_otro_gate(c)
        c.plan("xcrun simctl create", "", accion)
        p = c.iniciar("--only", "ios", bash=bash)
        c.esperar(lambda: bool(c.colgados()))
        os.kill(p.pid, signal.SIGTERM)
        try:
            rc = p.wait(timeout=45)  # bien por debajo de los 90 s del techo de simctl: lo que se mide es el trap, no el techo
        except subprocess.TimeoutExpired:
            self.fail("el gate no terminó tras el TERM durante `create`:\n" + c.salida_de(p)[-2000:])
        self.assertNotEqual(0, rc)
        self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
        for pid in c.colgados():
            self.assertFalse(vivo(pid), "el create colgado sobrevivió")
        self.verificar_aislamiento(c)
        self._sigue_el_de_otro_gate(c, otro)

    def test_term_durante_create_borra_el_simulador_que_se_creo_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                self._create_con_señal(bash, "crea-y-cuelga")

    def test_term_durante_un_create_que_termina_despues_de_muerto_el_paso_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                self._create_con_señal(bash, "tarde:2")

    def test_un_create_que_vence_el_techo_no_deja_el_simulador_AC_074_12(self):
        for accion in ("crea-y-cuelga", "tarde:7"):  # como `coresimulator_colgado`: techo de 5 s, y el create tardío cae después
            for bash in BASHES:
                with self.subTest(accion=accion, bash=bash):
                    c = self.clon()
                    otro = self._de_otro_gate(c)
                    c.techos(simctl=5)
                    c.plan("xcrun simctl create", "", accion)
                    r = c.correr("--only", "ios", bash=bash)
                    self.assertNotEqual(0, r.rc)
                    self.assertIn("no se pudo crear el simulador propio", r.salida)
                    self.verificar_aislamiento(c)
                    self._sigue_el_de_otro_gate(c, otro)

    # ---- punto 5 y 8: el amend
    def test_el_amend_lleva_solo_la_atestacion_y_deja_el_indice_ajeno_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.git_falso("ensuciar-indice")
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("commiteada en", r.salida)
        enmendado = c.sh("git show --name-only --format= HEAD").stdout.split()
        self.assertIn(".github/local-gate.json", enmendado)
        self.assertNotIn("ajeno.txt", enmendado)
        self.assertNotEqual(0, c.sh("git cat-file -e HEAD:ajeno.txt").returncode, "el amend se llevó lo que había en el índice")
        self.assertEqual("ajeno.txt", c.sh("git diff --cached --name-only").stdout.strip(), "el índice ajeno ya no está")

    def test_si_el_commit_enmendado_no_es_el_arbol_probado_es_rojo_y_lo_dice_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.git_falso("alterar-tras-commit")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("no es el arbol que se probo", r.salida)
        self.assertIn("README.md", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertIn("GATE ROJO", r.salida)

    def test_si_otra_terminal_commitea_antes_del_amend_es_rojo_sin_enmendar_y_lo_dice_AC_074_4(self):
        c = self.clon()
        c.git_falso("commit-ajeno")
        r = c.correr()
        self.assertNotEqual(0, r.rc, r.salida[-3000:])
        self.assertTrue(os.path.exists(os.path.join(c.estado, "commit-ajeno-hecho")), "el git falso no hizo el commit ajeno")
        self.assertIn("HEAD cambio desde el re-chequeo", r.salida)
        self.assertIn("GATE ROJO", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertNotIn("va a saltear", r.salida)
        self.assertEqual("commit ajeno", c.sh("git log -1 --format=%s").stdout.strip(), "el gate enmendó el commit ajeno")
        self.assertEqual("", c.sh("git show --name-only --format= HEAD").stdout.strip(), "el commit ajeno se llevó la atestación")

    # ---- D52: HEAD y la rama se leen al arrancar; si cambian a mitad de la corrida no se escribe, ni se borra, ni se enmienda
    def _no_toca_lo_ajeno(self, c, r, head_ajeno, texto, motivo, nombres):
        self.assertIn(motivo, r.salida)
        self.assertIn("SIN atestacion" if r.rc == 0 else "GATE ROJO", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertEqual(texto, c.texto_doc(), "escribió o borró con HEAD cambiado")
        self.assertEqual(head_ajeno, c.head(), "enmendó el commit ajeno (su sha cambió)")
        self.assertEqual(nombres, c.sh("git show --name-only --format= HEAD").stdout.split(), "el commit ajeno se llevó la atestación")
        self.sin_sucio(c)

    def test_un_commit_ajeno_a_mitad_de_la_corrida_no_se_enmienda_ni_se_atesta_ni_se_borra_AC_074_4(self):
        # AC-074.4 (D52). Bug: HEAD se leía recién en el re-chequeo, así que un commit de otra sesión hecho durante la
        # corrida (de prosa: no mueve ningún digest; o vacío) era «el commit probado» y el amend lo reescribía.
        guardar = ' && git rev-parse HEAD > "$STUB_STATE/ajeno.sha"'  # el sha del commit ajeno, para ver que nadie lo reescribe
        casos = [("de prosa", "echo ajeno >> README.md && git commit -qam 'docs: ajeno'" + guardar, ["README.md"]),
                 ("vacío", "git commit -q --allow-empty -m 'ajeno vacio'" + guardar, [])]
        for modo in ("completa", "--afectados", "--only"):
            for nombre, accion, nombres in casos:
                with self.subTest(modo=modo, commit=nombre):
                    c = self.rama(HARNESS_NUEVO)
                    if modo == "--only":  # parte de una completa verde: así hay una entrada que un borrado indebido se llevaría
                        self.assertEqual(0, c.correr().rc)
                    texto = c.texto_doc()
                    if modo == "--only":  # rojo: es el único camino de --only que escribe (borra su entrada)
                        c.plan("gradlew", "compileKotlinDesktop", "sh:" + accion)
                        c.plan("gradlew", "assembleDebug", "fail")
                    else:
                        c.plan("gradlew", "testDebugUnitTest", "sh:" + accion)
                    args = () if modo == "completa" else (modo, "build") if modo == "--only" else (modo,)
                    r = c.correr(*args)
                    self.assertEqual(["ajeno vacio" if not nombres else "docs: ajeno"], c.sh("git log -1 --format=%s").stdout.splitlines())
                    self._no_toca_lo_ajeno(c, r, _leer(os.path.join(c.estado, "ajeno.sha")).strip(), texto,
                                           "HEAD cambio MIENTRAS corrian los gates", nombres)

    def test_un_cambio_de_rama_sobre_el_mismo_commit_a_mitad_de_la_corrida_es_deriva_AC_074_4(self):
        # AC-074.4 (D52). Bug: comparar sólo el sha: `git checkout -b otra` deja el mismo commit y la corrida
        # enmendaba (y movía) una rama que no es la que arrancó.
        for modo in ("completa", "--afectados", "--only"):
            with self.subTest(modo=modo):
                c = self.rama(HARNESS_NUEVO)
                if modo == "--only":  # parte de una completa verde: así hay una entrada que un borrado indebido se llevaría
                    self.assertEqual(0, c.correr().rc)
                texto, head = c.texto_doc(), c.head()
                if modo == "--only":
                    c.plan("gradlew", "compileKotlinDesktop", "sh:git checkout -q -b otra")
                    c.plan("gradlew", "assembleDebug", "fail")
                else:
                    c.plan("gradlew", "testDebugUnitTest", "sh:git checkout -q -b otra")
                r = c.correr(*(() if modo == "completa" else (modo, "build") if modo == "--only" else (modo,)))
                self.assertEqual("otra", c.sh("git symbolic-ref --short HEAD").stdout.strip())
                self._no_toca_lo_ajeno(c, r, head, texto, "la rama de HEAD cambio MIENTRAS corrian los gates",
                                       c.sh("git show --name-only --format= %s" % head).stdout.split())

    def test_un_commit_o_un_cambio_de_rama_mientras_registrar_trabaja_no_escribe_ni_con_no_amend_AC_074_4(self):
        # AC-074.4 (D52). Bug: HEAD y la rama se leían antes de `registrar`, que tarda: lo que otra sesión hacía en esa
        # ventana no era deriva y, con --no-amend (que no relee nada), la atestación se escribía igual. Y con deriva
        # tampoco se imprimen las notas de `registrar` («campos viejos: escritos»): no se escribe nada.
        for comportamiento, motivo in (("commit-ajeno-previo", "HEAD cambio MIENTRAS corrian los gates"),
                                       ("rama-ajena-previa", "la rama de HEAD cambio MIENTRAS corrian los gates")):
            for modo in (("--no-amend",), ("--afectados", "--no-amend"), ("--only", "build")):
                with self.subTest(comportamiento=comportamiento, modo=modo):
                    c = self.rama(HARNESS_NUEVO)
                    if modo[0] == "--only":  # una completa verde antes: hay una entrada que un borrado indebido se llevaría
                        self.assertEqual(0, c.correr().rc)
                        c.plan("gradlew", "assembleDebug", "fail")
                    c.git_falso(comportamiento)
                    texto, head = c.texto_doc(), c.head()
                    r = c.correr(*modo)
                    self.assertTrue(os.path.exists(os.path.join(c.estado, "previo-hecho")), "el git falso no actuó en la ventana")
                    if comportamiento == "commit-ajeno-previo":
                        head, nombres = c.head(), []
                        self.assertEqual("commit ajeno", c.sh("git log -1 --format=%s").stdout.strip())
                    else:
                        self.assertEqual("otra", c.sh("git symbolic-ref --short HEAD").stdout.strip())
                        nombres = c.sh("git show --name-only --format= HEAD").stdout.split()
                    self._no_toca_lo_ajeno(c, r, head, texto, motivo, nombres)
                    self.assertNotIn("campos viejos:", r.salida, "imprimió las notas de `registrar` con deriva")
                    self.assertNotIn("sin commitear", r.salida)

    def test_un_cambio_de_rama_antes_del_amend_es_rojo_sin_enmendar_y_lo_dice_AC_074_4(self):
        # AC-074.4 (D52). Bug: el amend sólo comparaba el sha de HEAD con el del re-chequeo: `git checkout -b otra` deja el
        # mismo commit y el amend lo movía en una rama que no es la que probaron los gates.
        c = self.clon()
        c.git_falso("rama-ajena")
        head = c.head()
        r = c.correr()
        self.assertNotEqual(0, r.rc, r.salida[-3000:])
        self.assertTrue(os.path.exists(os.path.join(c.estado, "rama-ajena-hecho")), "el git falso no cambió de rama")
        self.assertIn("la rama de HEAD cambio desde el re-chequeo", r.salida)
        self.assertIn("GATE ROJO", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertNotIn("va a saltear", r.salida)
        self.assertEqual(head, c.head(), "enmendó en la otra rama")

    def test_con_HEAD_suelto_la_corrida_atesta_y_enmienda_y_pasar_de_rama_a_suelto_es_deriva_AC_074_4(self):
        # AC-074.4 (D52). Bug: leer la rama con `git symbolic-ref` sin distinguir «suelto» de «no se pudo leer», o
        # comparar «sin rama» contra «sin rama» como un error: un HEAD suelto es un estado válido.
        c = self.rama(HARNESS_NUEVO)
        c.sh("git checkout -q --detach")
        head0 = c.head()
        r = c.correr("--afectados")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("commiteada en", r.salida)
        self.assertNotEqual(head0, c.head(), "con HEAD suelto no enmendó")
        self.assertEqual(["build", "ios"], self.celdas(c))
        for desde, accion, a_donde in (("rama", "git checkout -q --detach", "(suelto)"), ("suelto", "git checkout -q -b nueva", "nueva")):
            with self.subTest(desde=desde):
                c = self.rama(HARNESS_NUEVO)
                rama0 = c.sh("git symbolic-ref --short HEAD").stdout.strip()
                if desde == "suelto":
                    c.sh("git checkout -q --detach")
                motivo = "la rama de HEAD cambio MIENTRAS corrian los gates (era %s, ahora %s)" % (
                    rama0 if desde == "rama" else "(suelto)", a_donde)
                texto, head = c.texto_doc(), c.head()
                c.plan("gradlew", "testDebugUnitTest", "sh:" + accion)
                r = c.correr("--afectados")
                self._no_toca_lo_ajeno(c, r, head, texto, motivo, c.sh("git show --name-only --format= %s" % head).stdout.split())

    def test_con_no_amend_el_cierre_no_promete_que_el_CI_saltea_AC_074_4(self):
        c = self.clon()
        r = c.correr("--no-amend")
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertNotIn("va a saltear", r.salida)
        self.assertIn("SIN commitear", r.salida)

    def test_con_el_amend_hecho_el_cierre_dice_que_el_CI_saltea_AC_074_4(self):
        c = self.clon()
        r = c.correr()
        self.assertEqual(0, r.rc, r.salida[-3000:])
        self.assertIn("va a saltear", r.salida)

    def test_si_git_add_falla_es_rojo_con_su_mensaje_y_no_dice_commiteada_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.plan("gradlew", "assembleRelease", "sh:touch .git/index.lock")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("git add", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertIn("GATE ROJO", r.salida)
        self.assertIn("atestacion:commit", r.salida)
        self.assertIn("No se atesto nada", r.salida)

    def test_si_el_amend_falla_es_rojo_con_su_mensaje_y_no_dice_commiteada_AC_074_4(self):
        c = self.rama(HARNESS_NUEVO)
        c.git_falso("lock-en-commit")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("git commit --amend fallo", r.salida)
        self.assertNotIn("commiteada en", r.salida)
        self.assertIn("GATE ROJO", r.salida)

    # ---- punto 6: toda llamada externa se deja interrumpir
    def test_term_durante_la_observacion_del_toolchain_sale_sin_esperar_a_simctl_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                c = self.rama(HARNESS_NUEVO)
                c.plan("xcrun simctl list", "runtimes", "hang")
                p = c.iniciar("--afectados", bash=bash)
                c.esperar(lambda: bool(c.colgados()))
                os.kill(p.pid, signal.SIGTERM)
                try:
                    rc = p.wait(timeout=45)  # el techo de simctl es 90 s: sin un trap interrumpible se pasa
                except subprocess.TimeoutExpired:
                    self.fail("el trap no actuó mientras se observaban las versiones:\n" + c.salida_de(p)[-2000:])
                self.assertNotEqual(0, rc)
                self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
                for pid in c.colgados():
                    self.assertFalse(vivo(pid))

    def test_si_el_TERM_del_techo_no_alcanza_se_escala_y_el_simulador_se_borra_AC_074_12(self):
        c = self.clon()
        c.techos(global_=40)
        c.date_que_se_cuelga_con_simulador()
        p = c.iniciar("--only", "ios")
        c.esperar(lambda: bool(c.colgados()), timeout=170)
        try:
            rc = p.wait(timeout=170)
        except subprocess.TimeoutExpired:
            self.fail("el gate no salió ni con la escalada:\n" + c.salida_de(p)[-2000:])
        self.assertNotEqual(0, rc)
        self.assertIn("se lo mata y se borra su simulador por nombre", c.salida_de(p))
        self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
        for pid in c.colgados():
            self.assertFalse(vivo(pid), "lo que colgó sobrevivió a la escalada")
        self.verificar_aislamiento(c)

    # ---- punto 11: un SIGKILL al gate no deja watchers que le manden señales a nadie
    def test_un_SIGKILL_al_gate_no_deja_watcher_ni_heartbeat_vivos_AC_074_12(self):
        for bash in BASHES:
            with self.subTest(bash=bash):
                c = self.clon()
                c.techos(global_=300)  # el watcher dormiría 5 min: que termine en segundos es cosa suya, no del techo
                c.plan("gradlew", "iosSimulatorArm64Test", "hang")
                p = c.iniciar("--only", "ios", bash=bash)
                c.esperar(c.hay_colgados)
                pids = []
                for nombre in ("watcher.pid", "heartbeat.pid"):
                    rutas = glob.glob(os.path.join(c.tmp, "wma-gate-work.*", nombre))
                    self.assertEqual(1, len(rutas), "el gate no dejó %s: %r" % (nombre, rutas))
                    pids.append(int(_leer(rutas[0]).strip()))
                for pid in pids:
                    self.assertTrue(ejecutando(pid), "el pid %d de %r no es un proceso vivo antes del SIGKILL" % (pid, pids))
                os.kill(p.pid, signal.SIGKILL)
                p.wait(timeout=30)
                try:
                    c.esperar(lambda: not any(ejecutando(x) for x in pids), timeout=20)
                except AssertionError:
                    self.fail("el watcher o el heartbeat sobrevivieron al SIGKILL del gate: %r" % ([x for x in pids if ejecutando(x)],))

    # ---- un `ps` que falla no retira el techo global ni el heartbeat, y nunca se señala sin confirmar que el pid es el gate
    def test_un_ps_que_falla_una_vez_no_deja_al_gate_sin_techo_AC_074_12(self):
        # AC-074.12. Bug: el primer `ps` fallido retiraba al watcher del techo global: un paso colgado ya no vencía nunca.
        c = self.clon()
        c.techos(global_=40)  # holgado: el gate tiene que llegar a `sim-test` antes de que venza, también con carga
        c.ps_falso("una-vez")
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        p = c.iniciar("--only", "ios")
        c.esperar(c.hay_colgados)
        try:
            rc = p.wait(timeout=90)
        except subprocess.TimeoutExpired:
            self.fail("el techo global no venció (el watcher se retiró por un ps fallido):\n" + c.salida_de(p)[-1500:])
        self.assertNotEqual(0, rc)
        self.assertIn("supero el techo global", c.salida_de(p))
        self.assertTrue(c.grupo_vacio(p), "quedaron procesos de la corrida vivos")
        self.verificar_aislamiento(c)

    def test_con_ps_mudo_al_vencer_el_techo_nadie_recibe_una_senal_y_se_dice_AC_074_12(self):
        # AC-074.12. Bug: señalar al pid del gate sin haber podido confirmar que lo es; o retirarse en silencio.
        c = self.clon()
        c.techos(global_=6)
        c.ps_falso("siempre")
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        p = c.iniciar("--only", "ios")
        c.esperar(c.hay_colgados)
        c.esperar(lambda: "no se puede confirmar" in c.salida_de(p), timeout=60)
        time.sleep(3)  # la escalada, de haberla, ya habría pasado
        self.assertIsNone(p.poll(), "el gate murió con ps mudo: lo señalaron sin confirmar:\n" + c.salida_de(p)[-1500:])
        salida = c.salida_de(p)
        self.assertEqual(1, salida.count("no se puede comprobar que el gate sigue siendo el padre"), "el aviso va una sola vez")
        self.assertNotIn("abortando", salida)
        for pid in c.colgados():
            self.assertTrue(vivo(pid), "mataron a un paso sin confirmar que el pid era el gate")

    def test_un_SIGKILL_al_gate_con_ps_mudo_tampoco_deja_watcher_ni_heartbeat_vivos_AC_074_12(self):
        # AC-074.12. Bug: con `ps` roto los watchers no tenían cómo saber que el gate murió y quedaban vivos.
        for bash in BASHES:
            with self.subTest(bash=bash):
                c = self.clon()
                c.techos(global_=300)
                c.ps_falso("siempre")
                c.plan("gradlew", "iosSimulatorArm64Test", "hang")
                p = c.iniciar("--only", "ios", bash=bash)
                c.esperar(c.hay_colgados)
                pids = []
                for nombre in ("watcher.pid", "heartbeat.pid"):
                    rutas = glob.glob(os.path.join(c.tmp, "wma-gate-work.*", nombre))
                    self.assertEqual(1, len(rutas), "el gate no dejó %s: %r" % (nombre, rutas))
                    pids.append(int(_leer(rutas[0]).strip()))
                time.sleep(3)  # más de una vuelta de los watchers con ps mudo
                for pid in pids:
                    self.assertTrue(ejecutando(pid), "el pid %d se retiró antes del SIGKILL: ps mudo no es «ya no soy hijo»" % pid)
                os.kill(p.pid, signal.SIGKILL)
                p.wait(timeout=30)
                try:
                    c.esperar(lambda: not any(ejecutando(x) for x in pids), timeout=20)
                except AssertionError:
                    self.fail("el watcher o el heartbeat sobrevivieron al SIGKILL con ps mudo: %r" % ([x for x in pids if ejecutando(x)],))

    def test_con_ps_mudo_al_vencer_el_techo_y_un_SIGKILL_al_gate_el_watcher_y_el_heartbeat_terminan_solos_AC_074_12(self):
        # AC-074.12. Bug: el reintento del techo sin `kill -0`: con el gate muerto y `ps` roto, el watcher quedaba vivo.
        c = self.clon()
        c.techos(global_=6)
        c.ps_falso("siempre")
        c.plan("gradlew", "iosSimulatorArm64Test", "hang")
        p = c.iniciar("--only", "ios")
        c.esperar(c.hay_colgados)
        pids = []
        for nombre in ("watcher.pid", "heartbeat.pid"):
            rutas = glob.glob(os.path.join(c.tmp, "wma-gate-work.*", nombre))
            self.assertEqual(1, len(rutas), "el gate no dejó %s: %r" % (nombre, rutas))
            pids.append(int(_leer(rutas[0]).strip()))
        c.esperar(lambda: "no se puede confirmar" in c.salida_de(p), timeout=60)  # el watcher ya está en el reintento
        for pid in pids:
            self.assertTrue(ejecutando(pid), "el pid %d se retiró: ps mudo no es «ya no soy hijo»" % pid)
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=30)
        try:
            c.esperar(lambda: not any(ejecutando(x) for x in pids), timeout=20)
        except AssertionError:
            self.fail("el watcher o el heartbeat sobrevivieron al SIGKILL con ps mudo: %r" % ([x for x in pids if ejecutando(x)],))

    # ---- con `ps` roto, TERM y Ctrl-C matan al menos al hijo directo y dicen que no pudieron listar
    def test_con_ps_roto_la_senal_mata_al_hijo_directo_y_dice_que_no_pudo_listar_AC_074_12(self):
        # AC-074.12. Bug: sin `ps` la lista de descendientes salía vacía, el gate decía «matando los pasos» y no mataba nada.
        for senal in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(senal=senal.name):
                c = self.clon()
                c.ps_falso("todo")
                c.plan("gradlew", "testDebugUnitTest", "hang")
                p = c.iniciar("--only", "build")
                c.esperar(lambda: bool(c.colgados()))
                (hijo,) = c.colgados()
                self.assertTrue(ejecutando(hijo))
                os.kill(p.pid, senal)
                try:
                    p.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    self.fail("el gate no salió con la señal:\n" + c.salida_de(p)[-1500:])
                salida = c.salida_de(p)
                self.assertIn("`ps` no pudo listar los descendientes", salida)
                self.assertIn("pid %d" % hijo, salida)
                try:
                    c.esperar(lambda: not ejecutando(hijo), timeout=20)
                except AssertionError:
                    self.fail("el hijo directo (pid %d) sigue vivo tras la señal con ps roto:\n%s" % (hijo, salida[-1500:]))

    def test_con_ps_roto_la_senal_durante_la_observacion_mata_al_hijo_directo_AC_074_12(self):
        # AC-074.12. Bug: la observación del toolchain no anotaba a su hijo: decía «pid ninguno» y no mataba nada.
        c = self.rama(HARNESS_NUEVO)
        c.ps_falso("todo")
        c.plan("xcrun simctl list", "runtimes", "hang")
        p = c.iniciar("--afectados")
        c.esperar(lambda: bool(c.colgados()))
        os.kill(p.pid, signal.SIGTERM)
        try:
            try:
                p.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.fail("el gate no salió con la señal:\n" + c.salida_de(p)[-1500:])
            salida = c.salida_de(p)
            m = re.search(r"sólo se mata al hijo directo \(pid (\d+)\)", salida)
            self.assertTrue(m, salida[-1500:])
            # ANTES de matar al nieto colgado: muerto el nieto, el hijo directo puede terminar solo y la comprobación pasaría
            # aunque el gate no lo hubiera matado.
            try:
                c.esperar(lambda: not ejecutando(int(m.group(1))), timeout=20)
            except AssertionError:
                self.fail("el hijo directo sobrevivió a la señal:\n" + salida[-1500:])
        finally:
            for pid in c.colgados():  # es nieto del gate: sin `ps` no se lo puede listar, y acá no tiene que quedar
                if vivo(pid):
                    os.kill(pid, signal.SIGKILL)

    # ---- punto 9: lo que se dice de la atestación es lo que pasó
    def test_con_deriva_y_rojo_no_dice_que_se_atesto_igual_AC_074_4(self):
        c = self.clon()
        c.plan("gradlew", "compileKotlinIosArm64", "sh:git update-index --skip-worktree README.md")
        c.plan("run-cpp-tests.sh", "", "fail")
        r = c.correr()
        self.assertNotEqual(0, r.rc)
        self.assertIn("GATE ROJO", r.salida)
        self.assertNotIn("se atesto igual", r.salida)
        self.assertIn("No se atesto nada: el arbol de trabajo se ensucio", r.salida)

    def test_con_registrar_fallido_y_rojo_no_dice_que_se_atesto_igual_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.sh("printf '{ no soy json' > .github/local-gate.json && git commit -qam roto")
        c.plan("run-cpp-tests.sh", "", "fail")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertNotIn("se atesto igual", r.salida)
        self.assertIn("No se atesto nada: registrar fallo", r.salida)

    def test_con_only_rojo_dice_que_only_no_atesta_AC_074_4(self):
        c = self.clon()
        c.plan("gradlew", "assembleRelease", "fail")
        r = c.correr("--only", "build")
        self.assertNotEqual(0, r.rc)
        self.assertNotIn("se atesto igual", r.salida)
        self.assertIn("--only no atesta", r.salida)

    def test_con_una_roja_dice_exactamente_que_se_atesto_AC_074_4(self):
        c = self.rama(CPP_NUEVO)
        c.plan("run-cpp-tests.sh", "", "fail")
        r = c.correr("--afectados")
        self.assertNotEqual(0, r.rc)
        self.assertIn("Se atesto: windows-cross ios build; lo rojo y lo no corrido, no.", r.salida)

    # ---- punto 10: el rojo del simulador lleva su nombre
    def test_si_falla_la_creacion_del_simulador_el_rojo_la_nombra_y_no_a_otro_paso_AC_074_12(self):
        c = self.clon()
        c.plan("xcrun simctl create", "", "fail")
        r = c.correr("--only", "ios")
        self.assertNotEqual(0, r.rc)
        self.assertRegex(r.salida, r"fallo ios:simulador-propio\.")
        c2 = self.clon()
        c2.plan("run-cpp-tests.sh", "", "fail")
        c2.plan("xcrun simctl create", "", "fail")
        r2 = c2.correr()
        self.assertNotEqual(0, r2.rc)
        self.assertRegex(r2.salida, r"fallo cpp-tests-macos:suite, ios:simulador-propio\.")
        self.assertEqual(1, r2.salida.count("cpp-tests-macos:suite,"), "el rojo de ios se atribuyó al paso de otra celda")


# ---------------------------------------------------------------------------
# Estáticos: lo que gate.sh y build-harness.sh no pueden volver a ejecutar
# ---------------------------------------------------------------------------
def ejecutable(texto):
    """El texto sin comentarios de línea ni cuerpos de heredoc: lo que el shell puede ejecutar."""
    salida, fin = [], None
    for linea in texto.splitlines():
        if fin is not None:
            if linea.strip() == fin:
                fin = None
            continue
        if linea.lstrip().startswith("#"):
            continue
        m = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", linea)
        if m:
            fin = m.group(1)
        salida.append(linea)
    return "\n".join(salida)


COMANDO = r"(?:^|[;&|({`]|\b(?:then|do|else|exec|command|env|sudo|xargs)\s)\s*(?:\S*/)?"
PROHIBIDOS = (
    ("shutdown all", re.compile(r"\bshutdown\s+all\b")),
    ("killall", re.compile(COMANDO + r"killall\b", re.M)),
    ("pkill sobre simctl", re.compile(COMANDO + r"pkill\b[^\n]*(?:simctl|CoreSimulator)", re.M)),
)


def prohibidos(texto):
    codigo = ejecutable(texto)
    return [nombre for nombre, rx in PROHIBIDOS if rx.search(codigo)]


class TestPartida(unittest.TestCase):
    def clon_con(self, doc):
        d = tempfile.mkdtemp(prefix="wma-gate-partida.")
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, ".github"))
        shutil.copy2(os.path.join(REPO, ".github/toolchain-pins.json"), os.path.join(d, ".github/toolchain-pins.json"))
        if doc is not None:
            _guardar(os.path.join(d, ".github/local-gate.json"), doc)
        return d

    def test_un_HEAD_sin_atestacion_parte_de_una_sembrada_AC_074_4(self):
        # AC-074.4. Bug: `_json()` sobre un archivo que no existe: la suite entera no arrancaba en una rama cortada
        # antes de que existiera .github/local-gate.json.
        doc = documento_de_partida(self.clon_con(None))
        self.assertNotIn("celdas", doc)
        self.assertEqual(sorted(doc["gates"]), sorted(CELDAS))
        self.assertEqual(1, doc["schema"])

    def test_con_y_sin_celdas_los_casos_parten_de_lo_mismo_AC_074_4(self):
        # AC-074.4. Bug: que los casos dependan de si HEAD ya traía el bloque por celda.
        viejo = {"schema": 1, "digest": "d" * 64, "gates": {"ios": {"status": "pass", "seconds": 3}}, "head": "e" * 40}
        con = documento_de_partida(self.clon_con(dict(viejo, celdas={"ios": {"estado": "pass"}})))
        sin = documento_de_partida(self.clon_con(viejo))
        self.assertEqual(viejo, con)
        self.assertEqual(viejo, sin)

    def test_la_base_queda_en_una_rama_aunque_el_repo_este_suelto_y_sin_ramas_AC_074_4(self):
        # AC-074.4. Bug: heredar el HEAD suelto del checkout del CI. Con una rama en el mismo commit `git clone` la
        # adivina, así que en una máquina de desarrollo no se veía: hay que borrarlas todas.
        raiz = tempfile.mkdtemp(prefix="wma-suelto.")
        self.addCleanup(shutil.rmtree, raiz, True)
        origen, clon = os.path.join(raiz, "origen"), os.path.join(raiz, "clon")
        git("init", "--quiet", "-b", "unica", origen)
        git("-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
            "commit", "--quiet", "--allow-empty", "-m", "x", cwd=origen)
        git("checkout", "--quiet", "--detach", cwd=origen)
        git("branch", "--quiet", "-D", "unica", cwd=origen)
        clonar(origen, clon)
        p = subprocess.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=clon, capture_output=True, text=True)
        self.assertEqual((0, "de-partida"), (p.returncode, p.stdout.strip()))


    def test_la_base_de_los_casos_esta_en_una_rama_y_no_en_un_HEAD_suelto_AC_074_4(self):
        # AC-074.4. Bug: el test de arriba prueba `clonar` aparte; si `base()` dejara de usarlo, o lo reemplazara por
        # un `git clone` a secas, los casos que cambian de rama volverían a partir de un HEAD suelto sin que nada rompa.
        p = subprocess.run(["git", "symbolic-ref", "-q", "--short", "HEAD"], cwd=base(), capture_output=True, text=True)
        self.assertEqual((0, "de-partida"), (p.returncode, p.stdout.strip()))


class TestEstaticos(unittest.TestCase):
    def test_el_detector_sabe_fallar_y_no_confunde_prosa(self):
        self.assertEqual(["shutdown all"], prohibidos("  simctl shutdown all >/dev/null\n"))
        self.assertEqual(["killall"], prohibidos("sleep 1; killall -9 com.apple.CoreSimulator.CoreSimulatorService\n"))
        self.assertEqual(["killall"], prohibidos("if x; then killall -9 foo; fi\n"))
        self.assertEqual(["pkill sobre simctl"], prohibidos("pkill -f 'simctl (launch|install)' 2>/dev/null\n"))
        self.assertEqual([], prohibidos("# killall -9 x y shutdown all\n"))
        self.assertEqual([], prohibidos("cat <<'EOF'\n  killall -9 x\n  simctl shutdown all\nEOF\n"))
        self.assertEqual([], prohibidos("printf 'cura: killall -9 x\\n'\n"))

    def test_gate_y_harness_no_apagan_ni_matan_simuladores_ajenos_AC_074_12(self):
        for rel in ("scripts/gate.sh", "scripts/build-harness.sh"):
            with self.subTest(archivo=rel):
                self.assertEqual([], prohibidos(_leer(os.path.join(FUENTE, rel))))

    def test_gradle_toma_el_device_de_una_propiedad_AC_074_12(self):
        kts = _leer(os.path.join(FUENTE, "audio/build.gradle.kts"))
        self.assertIn('providers.gradleProperty("wma.simulatorUdid")', kts)
        self.assertRegex(kts, r"KotlinNativeSimulatorTest")
        self.assertRegex(kts, r"device\.set\(")
        self.assertRegex(kts, r"standalone\.set\(false\)")


def setUpModule():
    base()


# ---------------------------------------------------------------------------
# Sin argumentos corre todo EN PARALELO: cada caso es un gate entero en stubs (decenas de segundos con la
# máquina cargada) y no comparten nada, así que se reparten en procesos. Con argumentos (o GATE_STUBS_SERIE=1)
# corre esos casos en este proceso, como siempre; el corredor de mutantes pasa nombres. Las clases con un
# estado compartido de clase (setUpClass) van enteras al mismo proceso.
# ---------------------------------------------------------------------------
PESADOS = ("senal", "ctrl_c", "term_", "hup_", "timeout", "reintento", "coresimulator")


def _ids():
    ids = []

    def recorrer(suite):
        for x in suite:
            if isinstance(x, unittest.TestSuite):
                recorrer(x)
            else:
                ids.append(x.id())
    recorrer(unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]))
    return [i.split(".", 1)[1] for i in ids]


def _repartir(ids, n):
    """Los casos en n grupos de peso parecido (los más pesados primero, siempre al grupo más liviano)."""
    entero = [c for c in sorted({i.split(".")[0] for i in ids}) if "setUpClass" in vars(globals()[c])]
    unidades = {}
    for i in ids:
        clase = i.split(".")[0]
        clave = clase if clase in entero else i
        unidades.setdefault(clave, []).append(i)

    def peso(clave):
        if clave in entero:
            return 4
        return 3 if any(p in clave for p in PESADOS) else (0.2 if clave.startswith(("TestEstaticos", "TestBuildHarness")) else 1)
    grupos = [[0, []] for _ in range(n)]
    for clave in sorted(unidades, key=lambda k: -peso(k) * len(unidades[k])):
        g = min(grupos, key=lambda x: x[0])
        g[0] += peso(clave) * len(unidades[clave])
        g[1].extend(unidades[clave])
    return [g[1] for g in grupos if g[1]]


def main(argv):
    if argv or os.environ.get("GATE_STUBS_SERIE"):
        unittest.main(verbosity=2, argv=[sys.argv[0]] + argv)
        return 0
    ids = _ids()
    trabajadores = int(os.environ.get("GATE_STUBS_TRABAJADORES") or min(10, os.cpu_count() or 1))
    grupos = _repartir(ids, max(1, trabajadores))
    t0 = time.time()
    tmp = tempfile.mkdtemp(prefix="wma-gate-stubs-run.")
    try:
        procesos = []
        for k, grupo in enumerate(grupos):
            salida = open(os.path.join(tmp, "grupo-%d.txt" % k), "w")
            procesos.append((subprocess.Popen([sys.executable, os.path.abspath(__file__)] + grupo, stdout=salida,
                                              stderr=subprocess.STDOUT, env=dict(os.environ, GATE_STUBS_SERIE="1")), salida))
        rcs = []
        for k, (p, salida) in enumerate(procesos):
            rcs.append(p.wait())
            salida.close()
            texto = _leer(os.path.join(tmp, "grupo-%d.txt" % k))
            sys.stdout.write(texto if rcs[-1] != 0 else "\n".join(l for l in texto.splitlines() if l.endswith(" ok")) + "\n")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nRan %d tests in %.3fs (%d procesos)\n\n%s" % (len(ids), time.time() - t0, len(grupos), "OK" if not any(rcs) else "FAILED"))
    return 1 if any(rcs) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
