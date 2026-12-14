# Contribuir a Watermelon Audio

## Entorno

```bash
git clone https://github.com/mati-araujo/watermelon-audio.git
cd watermelon-audio

# local.properties con la ruta del SDK de Android
echo "sdk.dir=$HOME/Library/Android/sdk" > local.properties   # macOS; Windows: C:\\Users\\<usuario>\\AppData\\Local\\Android\\Sdk

./gradlew :audio:assembleDebug
```

## Cambios de audio que afectan a NoisyPad

NoisyPad consume esta librería como dependencia externa, así que un cambio se coordina entre
los dos repos.

### Opción A: desarrollo local (iteración rápida)

Para cuando estás cambiando seguido.

**1. Activar el composite build en NoisyPad:**

```kotlin
// NoisyPad/settings.gradle.kts — antes de include(":app"):
includeBuild("../watermelon-audio") {
    dependencySubstitution {
        substitute(module("com.watermellonstudios:audio"))
            .using(project(":audio"))
    }
}
```

**2. Los cambios en watermelon-audio/ se ven en NoisyPad al instante** (sin publicar).

**3. Al terminar, sacar el bloque `includeBuild` y publicar:**
```bash
cd ../watermelon-audio
./gradlew :audio:publishToMavenLocal
```

**4. Verificar que NoisyPad compila contra el artefacto publicado** (no el composite).

### Opción B: Maven Local

Para cambios aislados o cuando trabajás desde otra máquina.

```bash
# 1. Cambiar watermelon-audio
cd ../watermelon-audio
# ... editar ...

# 2. Publicar local
./gradlew :audio:publishToMavenLocal

# 3. Compilar NoisyPad (lee el artefacto recién publicado en ~/.m2)
cd ../NoisyPad
./gradlew assembleDebug
```

`mavenLocal()` se lee en cada build, así que volver a publicar la misma versión se toma sin
subirla. La versión es la de `gradle.properties`, y NoisyPad tiene que pedir exactamente esa.

### Opción C: release (producción)

```bash
# 1. Prefijos de Conventional Commits en los cambios que van al release
#    (feat:, fix:, perf:, build:, docs:, chore:). Qué tipo ve el consumidor: CLAUDE.md §Commits.

# 2. Cuando decidas cortar una versión, disparar `Release Please` A MANO desde master
#    (workflow_dispatch). Abre o actualiza el PR de release; no publica.

# 3. Atestar el PR de release: en un worktree de su rama,
#    `WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend`, commit `ci:` de
#    .github/local-gate.json y push; esperar el CI y mergear. Si release-please reescribe la
#    rama, la atestación se pierde y se repite.

# 4. Disparar `Release Please` OTRA VEZ: verifica que el merge commit está probado para un
#    release (ocho celdas), crea el release y el tag vX.Y.Z. Es fácil olvidarlo; es idempotente.

# 5. Disparar `Publish` a mano sobre el tag (`gh workflow run publish.yml --ref vX.Y.Z`, o desde la
#    UI): el tag lo crea release-please con el GITHUB_TOKEN y GitHub no encadena workflows, así que
#    el push del tag no lo dispara (el trigger `push: tags` sólo cubre un tag empujado por una
#    persona). Verifica lo mismo antes de publicar y no tiene vía de escape. Si se niega, la negativa
#    trae los comandos (rama `atestacion/<sha>` para una celda local; relanzar el job fallido de Linux,
#    o un commit nuevo si el CI no corrió esa celda).

# 6. Subir la versión en NoisyPad
#    En cada build.gradle.kts: "com.watermellonstudios:audio:<versión>" (coordenada KMP)

# 7. Compilar y probar NoisyPad
cd ../NoisyPad
./gradlew assembleRelease
```

El flujo completo, la publicación de emergencia y cómo verificar en el registro:
[`docs/release.md`](docs/release.md).

## Agregar un efecto

Es el cambio cruzado más común:

```
watermelon-audio                          NoisyPad
─────────────────                         ────────
1. C++: effects/NuevoEfecto.h/.cpp
2. Registrarlo en EffectRegistry
3. Agregarlo a CMakeLists.txt
4. EffectTypes.h (C++)
5. Kotlin: enum EffectType
6. Kotlin: constantes de EffectParameter
7. Kotlin: defaults de EffectConstants
8. Publicar (local o GitHub)
                                          9. Presets en core-domain/preset/
                                          10. UI en feature-effects/
                                          11. Soporte de escenas si hace falta
```

Las trampas del lado del motor: `audio/src/main/cpp/effects/CLAUDE.md`.

## Agregar un synth engine

```
watermelon-audio                          NoisyPad
─────────────────                         ────────
1. C++: engines/NuevoEngine.h
2. Registrarlo en AudioEngine + OscillatorNode
3. Publicar
                                          4. EngineType.kt ya está en audio
                                          5. UI en feature-chaospad si hace falta
```

## Comandos

```bash
./gradlew :audio:assembleDebug                                    # build debug (4 ABIs)
./gradlew :audio:assembleRelease                                  # build release
./gradlew :audio:publishToMavenLocal                              # publica en ~/.m2/
./gradlew :audio:publishAllPublicationsToGitHubPackagesRepository  # publica en GitHub
bash scripts/gate.sh                                              # todo lo que vigila el CI de macOS
```

## Credenciales

La autenticación de GitHub Packages va en `~/.gradle/gradle.properties` (NO en el proyecto):

```properties
gpr.user=<usuario-de-github>
gpr.key=<personal-access-token-con-write:packages>
```

Un `local.properties` gitignoreado del consumidor también sirve, y es donde está hoy en la
máquina de desarrollo.

**Ese PAT es el único que puede consultar el registro.** El token de `gh auth login` es un
OAuth propio de la CLI y no trae scope de packages, así que `gh api user/packages` devuelve 403
por más que estés logueado. Para verificar un release contra el registro —que no es lo mismo
que ver el publish en verde— ver [`docs/release.md`](docs/release.md).
