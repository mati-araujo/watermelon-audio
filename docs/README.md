# Documentación — mapa por audiencia

Toda la documentación del repo cae en **una de dos audiencias**, y se escribe distinto para cada una.

| | 🤖 **Para IA** | 👤 **Para humanos** |
|---|---|---|
| Dónde | `CLAUDE.md` (raíz + uno por subdirectorio), `AGENTS.md` (puntero), `.claude/skills/` | `README.md`, `CONTRIBUTING.md`, `docs/` |
| Se carga | Automático, en **cada** sesión que toca ese directorio: cada byte se paga siempre | Cuando alguien lo abre |
| Forma | Imperativo, una regla por línea, comandos exactos, sin historia ni porqués largos | Narrativa con el porqué, diagramas Mermaid, tablas, ejemplos, enlaces |
| Números | Sólo los que mide un script (tabla «Conteos medidos», `check-doc-counts.py`) | Ninguno escrito a mano; se enlaza a la fuente |
| Si crece | Se mueve el porqué a `docs/dev/` y queda un enlace | Se parte por tema; lo cerrado se marca **Histórico** |

**Regla para agentes:** lo marcado **Histórico**, **Propuesta** o **Correspondencia** no es fuente de
verdad; no lo leas salvo que la tarea lo pida por nombre. La verdad es el código, los gates y las specs.

## Mapa

```mermaid
flowchart LR
  subgraph IA["🤖 Para IA — se carga solo"]
    C["CLAUDE.md raíz<br/>núcleo + conteos medidos"]
    S["CLAUDE.md por directorio<br/>cpp · jni · effects · engines ·<br/>analysis · scripts · .github · harness"]
    K[".claude/skills/medir-dsp"]
    A["AGENTS.md → puntero"]
  end
  subgraph VIVO["👤 Vigente"]
    R["README.md<br/>qué es, cómo se consume"]
    CT["CONTRIBUTING.md<br/>flujo con NoisyPad"]
    REL["release.md"]
    DEV["dev/ — los porqués"]
    CI["ci/local_first.md"]
    TC["tuner/accuracy_contract.md"]
    CAPI["kmp/c_api_coverage.md"]
  end
  subgraph HIST["🗄️ Congelado"]
    H1["Programas cerrados<br/>phase*, kmp, engine, usb-audio, usb_latency"]
    H2["Correspondencia<br/>engine/ · tuner/"]
    H3["Propuestas<br/>looper/ · visuals/"]
  end
  A --> C --> S
  C -. "el porqué" .-> DEV
  R --> CT --> REL
  DEV -. "historia" .-> H1
```

## ¿Qué leo?

| Quiero… | Leé |
|---|---|
| Consumir la librería | [README.md](../README.md) |
| Cambiar algo y probarlo en NoisyPad | [CONTRIBUTING.md](../CONTRIBUTING.md) |
| Sacar una versión / verificarla en el registro | [release.md](release.md) |
| Entender el árbol y el stack | [dev/mapa-y-stack.md](dev/mapa-y-stack.md) → [dev/arquitectura.md](dev/arquitectura.md) |
| Entender por qué el CI corre local | [ci/local_first.md](ci/local_first.md) |
| Saber qué cubre la C API frente al JNI | [kmp/c_api_coverage.md](kmp/c_api_coverage.md) (o `python3 scripts/c-api-gap.py`) |
| Render offline, mezcla y master, canción programada | [dev/render-offline.md](dev/render-offline.md) · [dev/mezcla-y-master.md](dev/mezcla-y-master.md) · [dev/cancion-programada.md](dev/cancion-programada.md) |
| La precisión del afinador | [tuner/accuracy_contract.md](tuner/accuracy_contract.md) |
| Sanitizers en esta máquina | [dev/sanitizers.md](dev/sanitizers.md) |
| Por qué un `feat:` aparece en el CHANGELOG | [dev/commits-y-changelog.md](dev/commits-y-changelog.md) |
| Por qué el callback es lock-free, los dos builds y los niveles de la suite | [dev/motor-cpp.md](dev/motor-cpp.md) (las reglas cortas: `audio/src/main/cpp/CLAUDE.md`) |
| Qué vigila cada lint del gate y por qué | [dev/lints.md](dev/lints.md) (las reglas cortas: `scripts/CLAUDE.md`) |
| Por qué los conteos los escribe un script | [dev/conteos-que-envejecen.md](dev/conteos-que-envejecen.md) |
| Qué hay vendorizado y cómo buscar CVEs | [VENDORED.md](../audio/src/main/cpp/thirdparty/VENDORED.md) |

## Inventario

### 👤 Vigente

| doc | qué es |
|---|---|
| [README.md](../README.md) | Portada para consumidores (inglés) |
| [CONTRIBUTING.md](../CONTRIBUTING.md) | Flujo cruzado con NoisyPad y credenciales |
| [CHANGELOG.md](../CHANGELOG.md) | **Generado** por release-please; no se edita a mano |
| [release.md](release.md) | Cortar, publicar y verificar una versión |
| [dev/](dev/) | Los porqués que salieron de `CLAUDE.md` (mapa, arquitectura, render, mezcla, canción, sanitizers, commits, conteos, lints, motor C++) |
| [ci/local_first.md](ci/local_first.md) | Análisis medido del CI local-first |
| [kmp/c_api_coverage.md](kmp/c_api_coverage.md) | Cobertura C API vs JNI (§3 medido; el detalle, por script) |
| [tuner/accuracy_contract.md](tuner/accuracy_contract.md) | Contrato de precisión del afinador |
| [cpp/README.md](../audio/src/main/cpp/README.md) · [usb/tests/README.md](../audio/src/main/cpp/usb/tests/README.md) | Notas del motor y de la suite USB |
| [agent-loop-bench.csv](agent-loop-bench.csv) | Datos de `scripts/bench-agent-loop.{sh,ps1}`: costo del loop edit→build→test |

### 🗄️ Congelado (llevan una marca al principio)

| grupo | docs | período |
|---|---|---|
| Extracción desde NoisyPad | `00_master_plan.md`, `phase0…phase4*.md` | abr–jun 2026 |
| Driver USB | [usb-audio/](usb-audio/) (stages 01–07, auditorías, logging) | abr–jul 2026 |
| Latencia USB | [usb_latency/](usb_latency/00_indice.md), `auditoria_usb_uac_latencia.md` | jun 2026 |
| Looper | `looper_pro_memory_plan.md`, `audits/looper_audit_2026-05-11.md` | may–jul 2026 |
| Programa KMP/iOS (WA-\*) | [kmp/kmp_requirements.md](kmp/kmp_requirements.md) | jul–ago 2026 |
| Programa de solidez (WD-\*) | [engine/engine_requirements.md](engine/engine_requirements.md) | ago 2026 |
| Propuestas | [looper/](looper/looper_evolution_requirements.md), [visuals/](visuals/visual_features_requirements.md) | jul 2026 |
| Correspondencia NoisyPad | [engine/](engine/README.md) — índice con fecha y dirección | sep–oct 2026 |
| Correspondencia Tunio | [tuner/](tuner/README.md) — índice con fecha y dirección | sep 2026 |

Desde el flujo de specs, los requerimientos, decisiones (ADR) y journals viven en el repo de
specs privado, no acá. Lo congelado **no se mueve**: las specs lo citan por ruta.

## Cómo escribir

- **¿Para quién es?** Si un agente lo necesita en cada sesión que toca un directorio, va al
  `CLAUDE.md` de ese directorio, corto. Si es el porqué, una historia o una medición, va a
  `docs/dev/` y el `CLAUDE.md` lo enlaza en una línea.
- **Sin números a mano.** Conteo o versión: enlace a su única fuente (`check-dep-pins.py` y
  `check-doc-counts.py` lo vigilan donde pueden).
- **Diagramas en Mermaid** dentro del `.md` (GitHub los dibuja): se versionan como texto y el diff
  es la revisión. Nada de imágenes de diagramas.
- **Idioma:** `README.md` en inglés (lo lee el consumidor); todo lo demás en español.
- **Algo se cierra → marca de Histórico** arriba, con la fecha; no se borra ni se mueve.
