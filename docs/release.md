# Cómo se saca una versión

Watermelon Audio publica artefactos Maven en GitHub Packages a partir de tags `vX.Y.Z`.

## La fuente de la versión

La versión de la librería vive en `gradle.properties`:

```properties
version=X.Y.Z
```

`audio/build.gradle.kts` la lee para la versión del artefacto Maven y se la pasa a CMake, así
`wma_get_version()` devuelve lo mismo.

## Cortar una versión: tres gestos manuales a propósito

```mermaid
sequenceDiagram
  actor M as Mantenedor
  participant RP as Release Please
  participant GH as master / tags
  participant P as Publish
  participant R as GitHub Packages
  M->>RP: primer disparo
  RP->>GH: abre el PR de release (CHANGELOG, manifest, gradle.properties)
  M->>GH: mergea el PR de release
  M->>RP: segundo disparo (fácil de olvidar)
  RP->>GH: GitHub release + tag vX.Y.Z
  M->>P: disparo sobre el tag
  P->>P: espera el CI verde de ese commit (fail-closed)
  P->>R: 4 publicaciones
  M->>R: verifica los 4 artefactos (ver abajo)
```

Desde el 2026-08-25 **ninguno de estos pasos ocurre solo.** `Release Please` corría en cada push
a `master`, así que cualquier merge —un `fix:` de una línea incluido— abría o actualizaba un PR
de release y arrastraba una corrida entera de CI. Eso producía ruido, no releases: una versión
por parche y PRs de release que nadie había decidido cortar.

1. Mergear a `master` con prefijos de Conventional Commits (`feat:`, `fix:`, `perf:`, `build:`,
   `docs:`, `chore:`). Qué tipo llega al CHANGELOG público: `CLAUDE.md` §Commits.
2. **Cuando decidas cortar una versión**, disparar `Release Please` a mano
   (`workflow_dispatch`). Lee todos los commits convencionales desde el último tag: esperar no
   pierde nada, sólo elegís *cuándo* mirarlo.
3. Revisar el PR de release que abre:
   - `CHANGELOG.md`
   - `.release-please-manifest.json`
   - `gradle.properties`
4. Mergear el PR de release.
5. **Disparar `Release Please` otra vez.** Ese segundo disparo crea el GitHub release y el tag
   `vX.Y.Z`.

   > 🔴 Este paso es fácil de olvidar, y se olvidó la primera vez (2026-08-25, v2.10.0).
   > Mientras el workflow corría `on: push`, mergear el PR de release *era en sí* un push, así
   > que la misma corrida que abrió el PR después lo tagueaba: el tag parecía consecuencia del
   > merge. Con disparo manual nada observa ese merge, así que `gradle.properties` dice la
   > versión nueva y **no existe el tag**. Release Please es idempotente: correrlo sobre un PR
   > de release ya mergeado sólo crea el release y el tag.

6. **Publicar como tercer gesto explícito**: disparar el workflow `Publish` sobre ese tag.

### Lo que la separación tenía que conservar

El viejo job automático de publicación era el único que esperaba el CI verde de ese commit
exacto (`scripts/wait-for-ci.sh`), fail-closed: sin CI verde, no se publica. El workflow
`Publish` a propósito *no* esperaba, porque era la salida de emergencia: así se rescató v1.8.0.

Mudar la publicación habría tirado esa garantía sin que nadie lo notara, así que `Publish` ahora
espera por defecto y expone el input `saltear_espera_ci` para un rescate de verdad. **El camino
seguro es el default; el atajo hay que pedirlo.** En los dos casos el job falla antes de compilar
si la versión del tag no coincide con `gradle.properties`.

## Verificar el release CONTRA EL REGISTRO

**Un paso de publish en verde NO prueba que el paquete esté arriba.** En v1.8.0
quedaron el tag y el GitHub Release creados con **cero artefacto** en Packages, y
todos los pasos figuraban `success`. Un `BUILD SUCCESSFUL` de Gradle y una versión
en el registro no son la misma prueba.

### La credencial, que es la parte que confunde

**No sirve el token de `gh`.** El de `gh auth login` es un OAuth propio de la CLI
(`gho_…`) y **no** trae scope de packages, así que `gh api user/packages` devuelve
`403 You need at least read:packages scope`. Ese 403 se dio por permanente durante
cuatro sesiones —y anotado como tal en este repo— hasta que se preguntó de qué
credencial se estaba hablando.

El que sirve es el **PAT que ya usás para consumir Packages** (ver
`CONTRIBUTING.md` §Credenciales). En esta máquina, hoy, está en
`NoisyPad/local.properties` como `gpr.key`, con scopes `repo, workflow,
write:packages` — alcanza para listar. Para encontrarlo sin imprimirlo:

```bash
grep -rl '^gpr\.key=' ~/.gradle/gradle.properties ~/Documents/GitHub/*/local.properties 2>/dev/null
```

### Los comandos

El token va **por entorno a un solo proceso**: no se imprime, no se exporta a la
sesión y no se escribe en ningún lado.

```bash
TOK="$(sed -n 's/^gpr\.key=//p' ~/Documents/GitHub/NoisyPad/local.properties | head -1 | tr -d '\r')"

# 1. Qué paquetes existen
GH_TOKEN="$TOK" gh api "user/packages?package_type=maven" \
  --jq '.[] | "\(.name)  versiones=\(.version_count)"'

# 2. Si la versión está en UNO de ellos (el nombre va URL-encodeado)
GH_TOKEN="$TOK" gh api "user/packages/maven/com.watermellonstudios.audio/versions?per_page=100" \
  --jq '[.[] | select(.name=="2.0.2")] | .[0] // "AUSENTE"'
```

### Los CUATRO artefactos, y hay que chequear los cuatro

Un release está completo sólo si la versión aparece en **todos**:

| paquete | qué es |
|---|---|
| `com.watermellonstudios.audio` | la metadata KMP — **es la coordenada que consume NoisyPad** |
| `com.watermellonstudios.audio-android` | el AAR |
| `com.watermellonstudios.audio-iosarm64` | el klib de device |
| `com.watermellonstudios.audio-iossimulatorarm64` | el klib de simulador |

Que aparezca sólo el `-android` es exactamente el modo de falla que dejaría a un
consumidor iOS sin nada, con el release y el changelog diciendo que salió.

> **Ojo con el grep del log**, si además querés cruzarlo contra la salida de
> Gradle: `publish[A-Za-z]+PublicationTo…` reporta **2 de 4**, porque `IosArm64` e
> `IosSimulatorArm64` llevan dígitos. Va `[A-Za-z0-9]+`. Un patrón que no matchea
> se lee igual que un release incompleto.

**2.0.2 fue el primero verificado así** (2026-08-13): presente en los cuatro.

## Chequeos para una publicación manual

Antes de publicar un release local o de emergencia:

```bash
./gradlew :audio:assembleRelease
./gradlew :audio:publishToMavenLocal
```

Para un tag de emergencia: actualizar `gradle.properties`, commitearlo y taguear exactamente
esa versión:

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

Si el tag ya existe pero el paquete no se publicó, correr `Publish` a mano desde GitHub Actions
eligiendo ese tag.

No pasar `-Pversion=...` en un release: el artefacto puede quedar con una versión distinta de la
que está versionada.
