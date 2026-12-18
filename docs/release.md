# Cómo se saca una versión

Watermelon Audio publica artefactos Maven en GitHub Packages a partir de tags `vX.Y.Z`.

## La fuente de la versión

La versión de la librería vive en `gradle.properties`:

```properties
version=X.Y.Z
```

`audio/build.gradle.kts` la lee para la versión del artefacto Maven y se la pasa a CMake, así
`wma_get_version()` devuelve lo mismo.

## Cortar una versión: gestos manuales a propósito

```mermaid
sequenceDiagram
  actor M as Mantenedor
  participant RP as Release Please
  participant GH as master / tags
  participant P as Publish
  participant R as GitHub Packages
  M->>RP: primer disparo (desde master)
  RP->>GH: abre o actualiza el PR de release
  M->>GH: atesta en la rama del PR, pushea, espera el CI
  M->>GH: mergea el PR de release
  M->>RP: segundo disparo
  RP->>RP: verificar: ¿S está probado para un release?
  RP->>GH: cortar: tag vX.Y.Z sobre S
  M->>P: dispara Publish a mano sobre el tag
  P->>P: verificar: lo mismo, sobre el tag
  P->>R: 4 publicaciones
  M->>R: verifica los 4 artefactos (ver abajo)
```

Ningún paso ocurre solo: `Release Please` corre sólo a mano (`workflow_dispatch`) y sólo desde `master`.
Si corriera en cada push, cualquier merge abriría un PR de release y arrastraría una corrida entera de CI.

1. Mergear a `master` con prefijos de Conventional Commits (`feat:`, `fix:`, `perf:`, `build:`,
   `docs:`, `chore:`). Qué tipo llega al CHANGELOG público: `CLAUDE.md` §Commits.
2. **Cuando decidas cortar una versión**, disparar `Release Please` desde `master`. El job `verificar`
   (sólo lectura) busca el PR mergeado con la label `autorelease: pending`: si no hay ninguno, no hay corte
   y el workflow sólo abre o actualiza el PR de release (`CHANGELOG.md`, `.release-please-manifest.json`,
   `gradle.properties`). Con más de uno se niega.
3. **Atestar el PR de release.** El PR cambia archivos que mueven los digests, así que su rama no trae
   prueba. En un worktree de su rama:
   ```bash
   git fetch origin
   git worktree add ../release-pr origin/release-please--branches--master
   cd ../release-pr
   cp <repo principal>/local.properties .   # un worktree nuevo no la trae
   WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend
   git add .github/local-gate.json
   git commit -m "ci: atestacion del PR de release"
   git push origin HEAD:release-please--branches--master
   ```
   Sin el `.sf3`, `cpp-tests-macos` se atesta pero para un release **no vale** (lo que depende de él no se
   probó). Después de pushear se espera el CI del PR: su `gate-final` agrega al resumen qué dice «probada
   para un release» sobre el árbol del PR (esa sección es informativa), pero `gate-final` sí bloquea: sin atestación
   vigente de `ios` (no corre en el runner de un PR) el PR de release no se puede mergear.

   > Si `Release Please` reescribe la rama del PR (otro merge a `master` y un nuevo disparo), el commit de
   > atestación se pierde. Se repite el paso: re-atestar la rama nueva. Mergear sin eso no sirve con `gate-final`
   > requerido (el PR de release no admite pendientes).
4. Mergear el PR de release.
5. **Disparar `Release Please` otra vez.** `verificar` toma el merge commit del PR como S, espera los jobs
   del run `push` del CI sobre S (`scripts/wait-for-ci.sh`) y corre `gate-attestation.py probada` sobre S. Si
   las ocho celdas están probadas, `cortar` crea el tag `vX.Y.Z` (release-please con
   `skip-github-pull-request`), comprueba que apunta a S (`tag-apunta`) y recién entonces actualiza el PR
   (`skip-github-release`).

   > 🔴 Este paso es fácil de olvidar (se olvidó en v2.10.0, 2026-08-25): con disparo manual nada observa el
   > merge del PR de release, así que `gradle.properties` dice la versión nueva y **no existe el tag**.
   > Es idempotente: sobre un PR ya mergeado sólo crea el release y el tag.

6. **Publicar.** `Publish` **se dispara a mano sobre el tag** (`gh workflow run publish.yml --ref vX.Y.Z`, o
   desde la UI de Actions): el tag lo crea release-please con el `GITHUB_TOKEN` y GitHub no encadena
   workflows, así que ese push no dispara nada. El trigger `push: tags` sólo cubre un tag empujado por una
   persona. El job `verificar` (sólo lectura) se niega si el ref no es un tag, espera los jobs del CI de ese commit y
   corre `probada` y `tag-apunta`. `publish` depende de él y hace checkout del sha verificado. El job
   `registrar` anota el deploy en ops con la misma semántica de siempre, también si `verificar` falla.
   No hay input para saltear la espera: un rescate también pasa por `verificar`.

### Qué exige «probada para un release»

Una sola función (`probada_para_release` en `scripts/gate-attestation.py`) decide para el corte, el
publish, el `gate-final` del PR y `--estado`. Pide las **ocho** celdas:

- **Las cuatro de Linux** (`lints`, `cpp-tests`, `cpp-tests-asan`, `cpp-tests-tsan`): su job en el run `push`
  del CI de S tiene que terminar en `success`. No se atestan.
- **Las cuatro locales** (`build`, `ios`, `cpp-tests-macos`, `windows-cross`): una entrada vigente en la
  atestación, leída del árbol de S, de `origin/master` o de la rama `atestacion/<S>` (vale la primera que la
  pruebe, celda por celda). Que su job en el CI de S sea `success`, `skipped` o `cancelled` no suma ni resta;
  `failure` (o cualquier otra conclusión) **bloquea** aunque esté atestada.
- `cpp-tests-macos` sin el `.sf3` no vale. Los tests salteados por recurso ausente **no bloquean**, pero se
  nombran en el motivo («N tests salteados por recurso ausente: no bloquean»).

### Cuando el corte o el publish se niegan

La negativa imprime, por celda, el motivo y los comandos exactos. Para una celda local sin atestar, la salida
es una rama de atestación desde S:

```bash
git fetch origin
git worktree add --detach ../atestacion-<S12> <S completo>
cd ../atestacion-<S12>
cp <repo principal>/local.properties .
WMA_GENERALUSER_SF3=<ruta al .sf3> bash scripts/gate.sh --no-amend
git add .github/local-gate.json          # sólo ese archivo
git commit -m "ci: atestacion de <S12>"
git push origin HEAD:refs/heads/atestacion/<S completo>
```

Después se vuelve a disparar (`gh workflow run release-please.yml`, o `gh workflow run publish.yml --ref
<tag>`). La rama tiene que descender de S y diferir de él **sólo** en `.github/local-gate.json`; si no, es
inválida y la negativa da el comando para borrarla (`git push origin --delete atestacion/<S>`).

Si el `.github/local-gate.json` del árbol de S no se puede leer (marcas de conflicto, JSON roto), S no
cambia: los comandos de la negativa lo sacan primero en un commit propio (`git rm` + commit `ci:`) para que
`gate.sh` escriba uno nuevo, y la rama sigue difiriendo de S sólo en ese archivo. Si la ilegible es la de
`origin/master`, se arregla en master, aparte (no impide atestar S: la negativa trae los comandos igual); si es la de
la rama `atestacion/<S>`, se borra y se rehace con esos comandos.

Para una celda de Linux que falló o se canceló la salida es relanzar el job en el run de S:
`gh run rerun <run> --failed`; después, volver a disparar. Lo mismo vale para una celda de Linux `skipped` si
algún job del run (por ejemplo `changes`, del que dependen) terminó en failure, cancelled o timed_out: quedó
sin correr por la dependencia y `--failed` relanza el fallido con sus dependientes. Si ningún job falló, una
celda `skipped` o ausente no la corrió el CI de ese commit y relanzar el run no la hace correr (el skip viene
del filtro `changes`): la salida es un commit nuevo, otra versión. `--failed` sólo lo acepta GitHub con el run
terminado: con el run en curso se espera, o se cancela (`gh run cancel <run>`) y se relanza después. Si la
espera vence (techo de 45 min, `WAIT_CEILING_SECONDS`), lo mismo.

Un commit sin el gate por celda (anterior a REQ-074) no tiene salida: hay que cortar otra versión.

**Un tag a mano sobre un commit anterior** usa el `publish.yml` **de ese commit**: el viejo, con su input
`saltear_espera_ci` y sin `verificar`. Nada de lo de arriba se le aplica.

### Lo que la separación tenía que conservar

La garantía es que no se publica sin CI verde de ese commit exacto. Hoy la espera y la prueba de las ocho
celdas son del job `verificar`, fail-closed, y `publish` no arranca sin él. `tag-apunta` falla si el tag no
apunta al commit verificado o no es `v` más la `version=` de `gradle.properties` de ese commit.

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
eligiendo ese tag (pasa por `verificar`: ver «Cuando el corte o el publish se niegan»).

No pasar `-Pversion=...` en un release: el artefacto puede quedar con una versión distinta de la
que está versionada.
