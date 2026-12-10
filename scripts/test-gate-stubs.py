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
#
# Una acción del plan es "ok", "fail", "rc:N", "hang" (se cuelga hasta que lo maten y anota su
# pid) o "sh:COMANDO" (corre el comando en el clon y sale 0); la última se repite. La CLAVE es la
# del stub: "gradlew", "build-ios.sh", "build-harness.sh", "run-cpp-tests.sh", "windows-cross/check.py",
# "check:<archivo>", "xcrun simctl <subcomando>", "affected-gates:auditar" y "xcodebuild".
#
# Los scripts del clon que NO son caros (gate-digest.py, y build-harness.sh en su propio test) son
# los reales. `scripts/affected-gates.py` queda envuelto: --auditar y --trazar son del stub (las
# partes caras: ninja, Gradle, sandbox-exec) y todo lo demás va al real, que queda en
# scripts/affected-gates-real.py. El corredor de mutantes apunta GATE_STUBS_FUENTE a una copia
# mutada de los archivos bajo prueba.
# ============================================================================
import atexit
import json
import os
import re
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
BAJO_PRUEBA = ("scripts/gate.sh", "scripts/build-harness.sh", "audio/build.gradle.kts")
AJENO = "00000000-0000-4000-8000-0000000000AA"
CELDAS = ("build", "ios", "cpp-tests-macos", "windows-cross")

_bash_del_path = shutil.which("bash") or "bash"
BASHES = ["bash"]
if os.path.exists("/bin/bash") and os.path.realpath("/bin/bash") != os.path.realpath(_bash_del_path):
    BASHES.append("/bin/bash")  # el 3.2 de macOS: lo que corre quien escribe `/bin/bash scripts/gate.sh`


# ---------------------------------------------------------------------------
# Lo que ejecutan los stubs (se escribe en el estado de cada caso: lib.py)
# ---------------------------------------------------------------------------
LIB = r'''
import contextlib, fcntl, json, os, re, subprocess, sys, time, uuid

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
    if acc == "hang":
        with open(os.path.join(STATE, "colgados.pids"), "a") as f:
            f.write("%d\n" % os.getpid())
        while True:
            time.sleep(1)
    if acc.startswith("sh:"):
        subprocess.call(acc[3:], shell=True)
        return 0
    raise SystemExit("acción desconocida: %r" % acc)


def simctl(argv):
    sub, resto = argv[0], argv[1:]
    rc = ejecutar(accion("xcrun simctl " + sub, argv))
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


def main(clave, argv):
    registrar(clave, argv)
    p = pins()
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
    return ejecutar(accion(clave, argv))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
'''

STUB_SH = '#!/usr/bin/env bash\nexec python3 "$STUB_LIB" %s "$@"\n'
STUB_PY = ('#!/usr/bin/env python3\nimport os, sys\n'
           'os.execv(sys.executable, [sys.executable, os.environ["STUB_LIB"], %r] + sys.argv[1:])\n')
ENVUELTO = '''#!/usr/bin/env python3
# --auditar y --trazar son del stub; lo demás, el filtro real.
import os, sys
aqui = os.path.dirname(os.path.abspath(__file__))
if "--auditar" in sys.argv or "--trazar" in sys.argv:
    os.execv(sys.executable, [sys.executable, os.environ["STUB_LIB"], "affected-gates"] + sys.argv[1:])
os.execv(sys.executable, [sys.executable, os.path.join(aqui, "affected-gates-real.py")] + sys.argv[1:])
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


_BASE = []


def base():
    """El clon con los stubs commiteados; se arma una vez y cada caso lo copia."""
    if _BASE:
        return _BASE[0]
    raiz = tempfile.mkdtemp(prefix="wma-gate-base.")
    atexit.register(shutil.rmtree, raiz, True)
    clon = os.path.join(raiz, "repo")
    try:
        git("clone", "--quiet", "--no-hardlinks", "--depth", "1", "file://" + REPO, clon)
    except RuntimeError:
        git("clone", "--quiet", "--no-hardlinks", "file://" + REPO, clon)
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
    git("add", "-A", cwd=clon)
    git("commit", "--quiet", "-m", "stubs", cwd=clon)
    _BASE.append(clon)
    return clon


def _como_desde_una_terminal():
    # Quien nos lanzó en segundo plano dejó SIGINT ignorado y un shell no puede atrapar lo que hereda
    # ignorado; con Ctrl-C en una terminal no pasa. El caso prueba lo de la terminal.
    signal.signal(signal.SIGINT, signal.SIG_DFL)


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

    # --- correr
    def env(self, **extra):
        e = {k: v for k, v in os.environ.items()
             if k not in ("CI", "WMA_SIMULATOR_UDID", "GATE_VERBOSE", "GATE_TIMINGS_FILE", "TMPDIR",
                          "WMA_CROSS_PREFIX", "GATE_TIMINGS_DATE", "GATE_TIMINGS_SHA")}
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

    def test_no_deja_archivos_temporales(self):
        self.assertEqual([], [f for f in os.listdir(self.c.tmp) if f.startswith("wma-gate") and not f.endswith(".log")])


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
        c.plan("gradlew", "iosSimulatorArm64Test", "fail", "ok")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
