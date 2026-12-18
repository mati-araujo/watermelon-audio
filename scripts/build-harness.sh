#!/usr/bin/env bash
#
# WA-5.5 — construye :harness para las dos plataformas y verifica que el
# framework de iOS traiga el motor adentro.
#
# Por que un script y no dos tasks sueltas en el gate: un framework que "se
# construyo" pero llega vacio pasa `linkDebugFramework...` sin chistar. Es el
# mismo modo de falla que ci.yml ya cubre para el XCFramework de WA-4.1 con
# "Verify the XCFramework carries the engine", y por el mismo motivo: el motor
# viaja como archivo estatico adentro del klib, asi que "linkeo" y "trae el
# motor" son dos afirmaciones distintas.
#
# En Linux la parte de iOS se saltea con un mensaje claro, igual que
# buildIosNativeLib.
#
# Uso:  bash scripts/build-harness.sh                 # las dos mitades (el gate local)
#       bash scripts/build-harness.sh --android-only  # solo el APK
#       bash scripts/build-harness.sh --ios-only      # solo iOS (requiere macOS)
#
# Las dos mitades se pueden pedir por separado porque en CI viven en runners
# distintos: `:harness:assembleDebug` arrastra el build NDK de :audio para las 4
# ABIs, y el job de ubuntu ya lo tiene hecho por `:audio:assembleDebug`, mientras
# que en el runner de macOS era un build frio a 10x el precio del minuto —era
# solo el 50% del job de iOS. Sin flag corre todo, que es lo que hace el gate
# local: nadie tiene que acordarse de nada.

set -euo pipefail

cd "$(dirname "$0")/.."

do_android=1
do_ios=1
case "${1:-}" in
    --android-only) do_ios=0 ;;
    --ios-only)     do_android=0 ;;
    "")             ;;
    *)  printf 'uso: %s [--android-only|--ios-only]\n' "$0" >&2; exit 2 ;;
esac

# Piso deliberadamente bajo. La cuenta exacta se mueve con cada wma_* que se
# agrega; lo que este numero detecta es la diferencia entre "el archivo entro"
# (cientos) y "no entro" (cero). ci.yml usa el mismo piso para el XCFramework.
readonly MIN_WMA_SYMBOLS=100

if (( do_android )); then
    printf '=== :harness — Android ===\n'
    # MINI-038: los tests de commonTest del harness (el formato HARNESS-SMOKE, el plan y los
    # veredictos del SoundFont) corren en la JVM junto con el APK. Van aca y no como paso propio
    # del gate porque este script ya corre en el gate Y en el CI: un solo lugar, las dos puntas.
    ./gradlew :harness:assembleDebug :harness:testDebugUnitTest

    # MINI-038: el juez de scripts/smoke-device.sh tiene que poder decir que NO. El smoke en
    # device no entra al CI (no hay device); su --self-test sobre un log grabado si.
    printf '\n=== smoke-device.sh --self-test ===\n'
    bash scripts/smoke-device.sh --self-test
fi

if (( ! do_ios )); then
    printf '\nOK — Android construido (--android-only).\n'
    exit 0
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
    printf '\n=== :harness — iOS: se saltea (requiere macOS) ===\n'
    printf '\nOK — Android construido.\n'
    exit 0
fi

printf '\n=== :harness — iOS (simulador) ===\n'
./gradlew :harness:linkDebugFrameworkIosSimulatorArm64

readonly FRAMEWORK="harness/build/bin/iosSimulatorArm64/debugFramework/HarnessKit.framework/HarnessKit"

if [[ ! -f "$FRAMEWORK" ]]; then
    printf '\nFAIL — no se produjo %s\n' "$FRAMEWORK" >&2
    exit 1
fi

wma_count="$(nm -gU "$FRAMEWORK" 2>/dev/null | grep -c ' T _wma_' || true)"
printf '  HarnessKit.framework: %s simbolos wma_*\n' "$wma_count"

if (( wma_count < MIN_WMA_SYMBOLS )); then
    printf '\nFAIL — el framework del harness no trae la C API (%s < %s).\n' \
        "$wma_count" "$MIN_WMA_SYMBOLS" >&2
    printf '       El archivo estatico no viajo adentro del klib. El harness\n' >&2
    printf '       arrancaria y moriria en la primera llamada al motor.\n' >&2
    exit 1
fi

# El punto de entrada que envuelve el proyecto de Xcode. Si no se exporta, el
# shell de Swift compila y no encuentra nada que instanciar.
#
# Se afirma contra el HEADER GENERADO y no contra la tabla de simbolos, y la
# diferencia no es de estilo. Kotlin/Native nombra la clase ObjC por el ARCHIVO
# (MainViewController.kt -> HarnessKitMainViewControllerKt), no por la funcion:
# renombrar `MainViewController` a cualquier otra cosa deja el simbolo intacto y
# el check pasaba igual. O sea que la version anterior afirmaba "el archivo
# existe", no "el punto de entrada existe". El header sí lleva la firma real, y
# es ademas exactamente lo que compila Swift.
readonly HEADER="harness/build/bin/iosSimulatorArm64/debugFramework/HarnessKit.framework/Headers/HarnessKit.h"

if [[ ! -f "$HEADER" ]]; then
    printf '\nFAIL — no se genero el header del framework (%s).\n' "$HEADER" >&2
    exit 1
fi

# La firma completa, con tipo de retorno: un `MainViewController` que devolviera
# otra cosa no le sirve al UIViewControllerRepresentable de Swift.
entry_count="$(grep -c '+ (UIViewController \*)MainViewController' "$HEADER" || true)"
if (( entry_count == 0 )); then
    printf '\nFAIL — el framework no exporta MainViewController(): UIViewController.\n' >&2
    printf '       El shell de Swift compilaria sin nada que instanciar.\n' >&2
    printf '       Lo que el header sí declara:\n' >&2
    grep -E '^\+ \(' "$HEADER" | sed 's/^/         /' >&2 || true
    exit 1
fi
printf '  MainViewController(): UIViewController — exportado\n'

# ---------------------------------------------------------------------------
# El shell de Xcode: compilar, instalar y VER SI SOBREVIVE.
#
# Los dos pasos son distintos y el segundo es el que gana su lugar.
#
# `xcodebuild` agarra lo de siempre: el proyecto no parsea, el framework no
# linkea, Swift no compila contra el header generado. Todo eso es valioso y
# barato.
#
# Lo que NO agarra —ni el, ni Gradle, ni el link check, ni nada de lo que ya
# habia en el gate— es un Info.plist incompleto. Compose Multiplatform corre
# `PlistSanityCheck` AL ARRANCAR y aborta el proceso: sin
# CADisableMinimumFrameDurationOnPhone la app moria con SIGABRT antes de dibujar
# un pixel, mientras los ocho comandos del gate daban verde. Es exactamente la
# clase de falla silenciosa que este repo persigue, y la unica forma de verla es
# lanzarla y preguntar si sigue viva.
#
# Se saltea con un mensaje claro si no hay simulador; no se saltea en silencio.
# ---------------------------------------------------------------------------
readonly XCODE_PROJECT="harness/iosApp/iosApp.xcodeproj"
readonly BUNDLE_ID="com.watermellonstudios.audio.harness"

printf '\n=== :harness — shell de Xcode ===\n'
xcodebuild -project "$XCODE_PROJECT" -scheme iosApp -configuration Debug \
    -sdk iphonesimulator -destination 'generic/platform=iOS Simulator' \
    -derivedDataPath harness/iosApp/build/DerivedData \
    build > /tmp/wma-harness-xcodebuild.log 2>&1 || {
        printf '\nFAIL — no compila el shell de Xcode. Ultimas lineas:\n' >&2
        grep -E 'error:|BUILD FAILED' /tmp/wma-harness-xcodebuild.log | head -15 >&2
        exit 1
    }
printf '  xcodebuild: OK\n'

readonly APP="harness/iosApp/build/DerivedData/Build/Products/Debug-iphonesimulator/iosApp.app"

# AC-074.12 — QUE simulador se usa. El de WMA_SIMULATOR_UDID (el que crea scripts/gate.sh), y si esta y
# no esta encendido es rojo: caer a otro seria tocar el de otra sesion. Sin la variable, en el CI
# (CI=true) el runner no comparte simuladores y se toma el primero encendido, como siempre; en una
# maquina de desarrollo el primero encendido puede ser de otra sesion, asi que no se toma ninguno.
device=""
if [[ -n "${WMA_SIMULATOR_UDID:-}" ]]; then
    device="$(xcrun simctl list devices booted -j 2>/dev/null \
        | python3 -c 'import json,sys;d=json.load(sys.stdin)["devices"];print(next((x["udid"] for v in d.values() for x in v if x["udid"]==sys.argv[1]),""))' \
            "$WMA_SIMULATOR_UDID" 2>/dev/null || true)"
    if [[ -z "$device" ]]; then
        printf '\nFAIL — el simulador %s (WMA_SIMULATOR_UDID) no esta encendido.\n' "$WMA_SIMULATOR_UDID" >&2
        exit 1
    fi
elif [[ "${CI:-}" == "true" ]]; then
    device="$(xcrun simctl list devices booted -j 2>/dev/null \
        | python3 -c 'import json,sys;d=json.load(sys.stdin)["devices"];print(next((x["udid"] for v in d.values() for x in v),""))' 2>/dev/null || true)"
fi

if [[ -z "$device" ]]; then
    if [[ -n "${WMA_SIMULATOR_UDID:-}" || "${CI:-}" == "true" ]]; then
        printf '  no hay simulador booteado — se saltea el chequeo de arranque.\n'
        printf '    (booteá uno con `xcrun simctl boot <udid>` para que corra)\n'
    else
        printf '  sin WMA_SIMULATOR_UDID no se toma ningun simulador: podria ser de otra sesion.\n'
        printf '    Para verificar el arranque: WMA_SIMULATOR_UDID=<udid de un simulador encendido y tuyo> bash %s\n' "$0"
    fi
    printf '\nOK — :harness construye en las dos plataformas, el framework trae el\n'
    printf '     motor, y el shell de Xcode compila. Arranque NO verificado.\n'
    exit 0
fi

xcrun simctl terminate "$device" "$BUNDLE_ID" >/dev/null 2>&1 || true
xcrun simctl install "$device" "$APP" >/dev/null 2>&1 || {
    printf '\nFAIL — no se pudo instalar la app en el simulador.\n' >&2
    exit 1
}

pid="$(xcrun simctl launch "$device" "$BUNDLE_ID" 2>/dev/null | awk -F': ' '{print $2}')"
if [[ -z "$pid" ]]; then
    printf '\nFAIL — la app no arranco.\n' >&2
    exit 1
fi

# Tres segundos alcanzan: PlistSanityCheck corre en el primer frame, y un
# SIGABRT de arranque llega mucho antes de eso.
sleep 3

# `ps -p` sobre el PID que devolvio simctl, y no `simctl spawn ... launchctl
# list | grep`, por dos razones. La primera es que pregunta exactamente lo que
# importa —¿sigue vivo ESTE proceso?— en vez de si algun listado menciona el
# bundle. La segunda es que no hay pipeline: la version con `| grep -q` daba
# FAIL con la app corriendo, porque grep -q corta al primer match y bajo
# `set -o pipefail` el SIGPIPE del productor hunde el pipeline entero.
#
# Es la SEGUNDA vez que ese mismo error aparece en este archivo — ya estaba
# arreglado quince lineas mas arriba, para `nm`, y volvi a escribirlo igual.
# Regla para este repo: `grep -q` no va en un pipeline bajo pipefail. Nunca.
# Los procesos del simulador son procesos del host, asi que `ps -p` los ve.
if ! ps -p "$pid" > /dev/null 2>&1; then
    printf '\nFAIL — la app arranco (pid %s) y MURIO en los primeros 3 segundos.\n' "$pid" >&2
    printf '       Compilar no alcanza: mira el crash report mas nuevo en\n' >&2
    printf '       ~/Library/Logs/DiagnosticReports/iosApp-*.ips\n' >&2
    printf '       Sospechoso numero uno: una clave que falta en el Info.plist —\n' >&2
    printf '       Compose aborta el proceso desde PlistSanityCheck.\n' >&2
    exit 1
fi
xcrun simctl terminate "$device" "$BUNDLE_ID" >/dev/null 2>&1 || true
printf '  arranca y sobrevive los primeros 3s (pid %s)\n' "$pid"

if (( do_android )); then
    printf '\nOK — :harness construye en las dos plataformas, el framework trae el\n'
    printf '     motor, y la app de iOS arranca sin morirse.\n'
else
    printf '\nOK — el framework de iOS trae el motor y la app arranca sin morirse\n'
    printf '     (--ios-only; el APK lo construye el job de ubuntu).\n'
fi
