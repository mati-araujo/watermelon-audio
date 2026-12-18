# Requerimiento: Solidez del motor de audio — watermelon-audio

> [!NOTE]
> **Histórico — congelado.** Programa de solidez del motor (WD-*), de antes del flujo de specs. Último cambio: 2026-08-20. Rutas, conteos y estados de acá pueden no existir más: no es fuente de verdad (lo es el código, los gates y las specs). Mapa: [docs/README.md](../README.md).

**Proyecto:** watermelon-audio (**v2.0.2**). Coordenada KMP: `com.watermellonstudios:audio`
**Prefijo de items:** `WD-N.N` (Watermelon Durability). **No** continúa la numeración `WA-N.N`:
esa pertenece al programa KMP/iOS Readiness (`docs/kmp/kmp_requirements.md`), que cerró
funcionalmente el 2026-08-13 y tiene otro objetivo.
**Origen:** auditoría arquitectónica del 2026-08-13 contra `master` @ `c9f3ca9`.
**Fecha:** 2026-08-13

**Objetivo estratégico:** que el motor sea **correcto y verificable** en las dimensiones que
hoy no lo son —seguridad del thread RT, contrato de los efectos, invariancia de sample rate y
verificación del DSP— sin convertir la librería en un SDK de terceros.

---

> [!IMPORTANT]
> ## Las tres decisiones que dan forma a este documento
>
> Se tomaron el 2026-08-13, antes de escribir un solo requerimiento, porque cada una cambia
> **qué** se hace, no cómo.
>
> | Decisión | Elegido | Consecuencia directa |
> |---|---|---|
> | **D1 — Qué es Watermelon a 3 años** | **Motor de apps musicales propias, sin abrir a terceros** | Entra la solidez (C1–C4, C7, C8). **No** entra el split `:wma-instrument`, ni la API pública para terceros, ni la doc de usuario completa, ni BCV. **Sí** entra `getLatencySamples()` y un `AudioBufferView` **interno** — porque uno arregla un defecto vivo y el otro se encarece monótonamente |
> | **D2 — Orden vs. validación en device (G2)** | **Arreglar el thread RT primero, device después** | La sesión de hardware se gasta una vez, sobre código arreglado. Validar 2.0.2 mediría los bugs, no el motor — y el arreglo de FTZ es justo lo que cambia el costo de CPU que Instruments iba a medir |
> | **D3 — libusb LGPL-2.1 en artefacto MIT** | **Separar el artefacto ahora** | 3 días. Cierra la exposición antes de que exista un tercer consumidor, achica el AAR por defecto y saca libusb de los builds iOS/desktop donde no hace nada |
>
> **El lema de D1: no construyas el SDK, pero no lo cierres.** Cada cosa diferida en §10 lleva
> un **disparador explícito** — la condición que la reabre. Diferir no es descartar.

---

> [!WARNING]
> ## D1-bis — la decisión de arriba caducó a los tres días, y la caducó el roadmap de producto
>
> **2026-08-13, después de cerrar la Fase 1.** Al plantear hacia dónde va NoisyPad aparecieron
> cuatro vectores: **versión desktop**, **latencia profesional por USB para guitar mode**,
> **integración con DAWs** (Ableton, FL Studio) y **el teléfono conectado a la PC sin cable para
> grabar en vivo**.
>
> Los cuatro son, los cuatro, *"existe un segundo consumidor"* — que es el disparador textual de
> nueve de los diez ítems diferidos en §10. Y uno es peor que un segundo consumidor: **un host
> DAW no acepta tu API, te dicta la suya.**
>
> ### Lo decidido
>
> | | |
> |---|---|
> | **El plugin de DAW** | **Exploratorio, NO comprometido.** No se rehace el programa alrededor de él |
> | **El criterio de corte** | **Relación costo/beneficio, por encima de la forma estricta** |
> | **La regla que reemplaza al lema de D1** | *No construyas el plugin, pero que cada paso que des sea uno que el plugin habría necesitado* |
>
> ### Lo que cambia, concretamente
>
> 1. **WD-2.1 deja de ser un seam de test y pasa a ser una capacidad del producto.** Un plugin no
>    abre un dispositivo: el host le pasa un buffer. "Motor sin device" es exactamente eso, y
>    además es lo que hace posible la suite golden y testear el desktop. Es el ítem de mayor
>    palanca del programa entero.
> 2. **La Fase 7 (`AudioBufferView`) arranca en paralelo desde temprano**, no al final. No porque
>    el plugin esté comprometido, sino porque es **el único ítem cuyo costo crece con cada efecto
>    que se agrega**, y es el bloqueante duro si algún día se compromete. Con un requisito nuevo:
>    **soporte planar de verdad**, no sólo el tipo — VST3 entrega `float**` y AU entrega buffers
>    separados; ningún host de DAW te da interleaved.
> 3. **Entran tres vectores de producto** como fases propias (§13): latencia profesional, desktop
>    y superficie de control remota. Los tres dan producto vendible **sin tocar el modelo de
>    buffer**.
> 4. **Sigue afuera:** el split `:wma-instrument`, BCV, la doc de usuario completa, MIDI in,
>    automatización con offset de muestra y serialización de estado versionada. Todos con el
>    disparador actualizado en §10: **"se compromete el plugin"**.
>
> ### Una corrección sobre el vector inalámbrico
>
> Lo que se descarta es **el audio por red**, no la conexión inalámbrica. Streamear audio del
> teléfono a la PC es jitter de WiFi de 5–30 ms, dos dominios de reloj y buffer adaptativo:
> 20–50 ms de latencia realista, y con eso no se toca en vivo. Es un producto aparte.
>
> **El concepto sobrevive entero con el teléfono como superficie de control**: por el WiFi viajan
> los toques y el XY, el audio se genera en la PC en un solo dominio de reloj, y la latencia de
> control tolera 10–20 ms sin que se note — la misma tolerancia que cualquier controlador
> inalámbrico. Y la C API ya **es** un control remoto del motor: son 253 funciones que hacen
> exactamente eso. Ver WD-10.1.

---

## 1. Objetivo y no-alcance

### Objetivo

1. Que el thread de audio **cumpla las reglas que el propio repo documenta** — hoy no las cumple
   en cuatro lugares del path que shippea en release.
2. Que exista una forma de **probar que el DSP hace lo que dice** — hoy hay 696 tests de gtest y
   cero que midan una respuesta en frecuencia, un THD, una RT60 o una latencia.
3. Que el contrato de `Effect` sea **completo**: que declare su latencia, que su `reset()` sea
   obligatorio, y que no compense su falta de contrato con un normalizador por bloque.
4. Que el sample rate sea **un dato, no una suposición** — hoy hay 242 ocurrencias no-test de
   `48000` y dieciséis engines preparados a ese valor sin releerlo nunca.
5. Que el host pueda **saber cómo está el audio** sin leer logcat.
6. Que los puentes Kotlin↔C **se generen**, para que un cambio en la C API cueste una vez y no tres.

### No-alcance (consecuencia de D1)

- Separar `:wma-instrument` del motor. El API público sigue siendo el de NoisyPad y está bien.
- API pública para consumidores externos, `explicitApi()`, binary-compatibility-validator.
- Documentación de usuario (los nueve documentos de la auditoría §23). **Excepción:** corregir el
  README, que hoy afirma que la librería es sólo Android y no menciona iOS — eso es falso, no
  incompleto.
- Grafo de audio, procesadores multi-entrada, resampler como procesador, AEC, beamforming.
- Refactor del god object `AudioEngine` (3.637 LOC).
- Builds reproducibles, SBOM, path Swift verificado.

Todo lo de arriba está en §7 con su disparador.

---

## 2. Diagnóstico

La auditoría del 2026-08-13 leyó el código, no los docs, y encontró 25 red flags. El resumen
honesto en una línea: **la capa de backends, el aislamiento de plataforma, el build system y la
cultura de ingeniería son fuertes; el contrato de DSP, el modelo de buffer y la verificación no.**

Lo que hay que retener del diagnóstico, porque justifica el orden de las fases:

- **El thread RT no respeta sus propias reglas.** `IAudioBackend.h:181–187` lista exactamente las
  prohibiciones correctas, incluido `std::shared_ptr`. El callback las viola en cuatro lugares, y
  dos de ellos **sobreviven a `NDEBUG`**.
- **La mitigación de denormales está inerte.** `flushDenormals()` es estado **por thread** —
  el propio header lo dice— y los dos únicos call sites corren en el thread del llamador. El
  thread RT nunca la ejecuta, en ninguna plataforma. Los flushes manuales a `1e-20f` repartidos
  por ocho archivos son el fallback, y faltan justo en `BiquadFilter`, `StateVariableFilter`,
  `DelayLine` y `ParametricEQ`.
- **No hay un solo test de correctitud de DSP.** El censo de aserciones sobre 696 casos: 481
  `EXPECT_EQ`, 199 `EXPECT_FALSE`, 170 `EXPECT_FLOAT_EQ`. Cero FFT, cero THD, cero golden. Los
  tests de efectos verifican que están cableados, no que suenan.
- **`setRoutingMode(0–5)` está expuesto en `IEffectManager`.** Los cinco modos paralelos suman
  ramas alineadas por muestra, y ningún efecto declara latencia. Un limiter (5 ms = 240 muestras
  @48k) en una rama y un filtro en la otra dan un peine con notches cada ~200 Hz. **Esto es
  alcanzable por NoisyPad hoy**, no es un riesgo futuro.

---

## 3. Fases y el orden que no es libre

```
Fase 1  El thread RT  ──────────────┐
            (WD-1.x)                │  D2: el device va acá, no antes
                                    ├──► G2 · validación en hardware
Fase 2  Verificabilidad ◄───────────┘
            (WD-2.x)   el baseline golden se toma DESPUÉS de WD-1.2
                                    │
Fase 3  Contrato de Effect ◄────────┘   verificado contra ese baseline
            (WD-3.x)
                                    │
Fase 4  Puentes generados ──────────┤   antes de tocar la C API
            (WD-4.x)                │
                                    │
Fase 5  Observabilidad ─────────────┤   mide el beneficio de la Fase 1
            (WD-5.x)                │
                                    │
Fase 6  Distribución (WD-6.1) ──────┤   independiente, paralelizable
                                    │
Fase 7  AudioBufferView interno ◄───┘   necesita la Fase 4 hecha
            (WD-7.1)
```

**Tres restricciones de orden, con su porqué:**

1. **WD-1.2 (FTZ) va antes del baseline golden de WD-2.2.** Activar flush-to-zero **cambia
   resultados numéricos** — no es sólo una optimización, es un cambio de modo de punto flotante.
   Tomar el baseline antes lo invalida entero al día siguiente. El orden es: arreglar FTZ →
   capturar golden → arreglar el resto contra ese golden.
2. **La Fase 4 va antes de la Fase 7.** WD-7.1 toca la C API. Con los puentes a mano, cada cambio
   de la C API se paga tres veces (JNI + cinterop + interfaz común, 4.604 LOC espejados).
   Generarlos primero convierte la Fase 7 de seis semanas en cuatro.
3. **La Fase 3 va después de la Fase 2.** Sin golden vectors no se puede probar que sacar el
   auto-gain o cambiar el clamp de coeficientes no cambió lo que no debía cambiar. Arreglar DSP
   sin baseline es cambiar el sonido a ciegas.

---

## 4. Fase 1 — El thread RT (C1)

> **Qué la cierra:** el lint de RT-safety verde, ASan/TSan verdes, y `bash scripts/gate.sh`
> pasando. Nada acá necesita hardware para ser *correcto* — son violaciones de regla
> independientemente de lo que muestre un device. El hardware sirve para medir el *beneficio*,
> y por eso G2 va después (D2).

---

### WD-1.1 — Sacar el logging del path RT, y un lint que lo impida volver

**Problema.** `wma::logMessage` se llama desde adentro de `AudioEngine::onAudioReady` en builds
de release. Los macros `LOGI`/`LOGW` sí se compilan a `((void)0)` bajo `NDEBUG`
(`AudioEngine.cpp:108–124`), pero dos bloques **saltean los macros** y llaman a la función
directo, así que sobreviven. Un tercer caso: `EffectChain.cpp` define `LOGE` sin condicional
(línea 16) y lo llama desde `processOneEffect` al detectar NaN — o sea, por bloque.

**Evidencia inicial (la de la auditoría).**
- `core/AudioEngine.cpp:2078–2103` — bloque `WMA_AUDIT` / `USB_CB`, cada 300 callbacks
- `core/AudioEngine.cpp:2158–2172` — bloque `USB_DIRECT_OUT`, cada 300 callbacks
- `effects/EffectChain.cpp:16` + `processOneEffect` — `LOGE` en la detección de NaN

> ⚠️ **La auditoría subestimó esto por un factor de diez.** El lint encontró **65** violaciones
> en 424 funciones alcanzables, no tres. Lo que faltaba:
>
> | Dónde | Qué | Por qué se me escapó |
> |---|---|---|
> | `nodes/InputNode.cpp` | **13 logs**, y el archivo define `LOGI/LOGW/LOGE` **sin condicional de `NDEBUG`** | Miré el archivo por su ring buffer, no por sus macros. Es la concentración más grande de logging RT que sobrevive a release — mayor que los dos bloques `WMA_AUDIT` que sí reporté |
> | `core/AudioEngine.cpp` `renderInputFx` | 2 `wma::logMessage` directos más | Leí `onAudioReady` y no seguí el call-graph |
> | `voice/VoiceManager.cpp`, `VoicePool.cpp` | 9 logs en los handlers de note-on/off | No sabía que los despacha la cola lock-free **desde el thread de audio** |
> | `sequencer/ArpSequencer.h` | 2 logs en `rebuildPattern()` | Usa un macro con prefijo propio (`ARP_LOGI`); mi grep buscaba `LOGI` |
> | `looper/AudioLooper.h` | `LOOPER_LOGE` junto a un `resize()` en el path RT | Ídem — prefijo propio |
> | `effects/EffectChain.cpp` | 3 más: `reset()`, buffer overflow, silence detection | `reset()` no parece RT por el nombre, pero `Effect.h` documenta que lo despacha `onAudioReady` |
>
> **La lección para el resto del programa: leer no alcanza para inventariar una superficie.**
> El lint no fue el entregable de WD-1.1, fue el instrumento que hizo el diagnóstico.

**Escenario de falla.** A 48 kHz con buffer de 128 frames, 300 callbacks son 800 ms. Cada 800 ms
el thread de audio hace un `vsnprintf` de once argumentos más un syscall de logging adentro de un
deadline de 2,7 ms. En un Android de gama media con throttling térmico esto es una causa
plausible de xrun, y se manifiesta como un click intermitente que no se reproduce en un flagship.

**Criterio de aceptación.**
1. Ninguna función alcanzable desde `onAudioReady` llama a `wma::logMessage`, `LOGI`, `LOGW`,
   `LOGE`, `printf`, `snprintf` ni ningún formateador.
2. Existe `scripts/check-rt-safety.py` que recorre el call-graph del callback y falla si aparece
   cualquiera de esos símbolos, más `new`, `malloc`, `resize`, `reserve`, `push_back`,
   `shared_ptr`, `lock()` (permitido `try_lock`), `sleep`, `std::string`.
3. El script está en `scripts/gate.sh` y en `ci.yml`.
4. La detección de NaN pasa a incrementar un contador (consumido por WD-5.1), no a loguear.

**Dos mecanismos que el plan no preveía y que resultaron necesarios:**

- **`// RT-SAFE-ALLOW: <razón>`** — escape hatch por línea, con razón **obligatoria** (el lint
  falla si falta). Hay falsos positivos legítimos: una *referencia* a una `condition_variable`
  no es una espera, y el `resize()` de `AudioLooper` es un fallback deliberado y documentado.
  Una excepción tiene que costar escribir por qué, no ser gratis.
- **`scripts/rt-safety-baseline.txt`** — trinquete para la deuda que un WD **posterior** cierra.
  Hoy tiene dos entradas, las dos de WD-1.3 (`shared_ptr` en el callback). No es una lista de
  excepciones: el lint falla si aparece una violación que no está ahí, **y también si una
  entrada de ahí ya no se reproduce**. Lo segundo es lo que impide que el archivo se pudra —
  un baseline con entradas muertas deja de decir la verdad sobre la deuda.

  Lo importante es la distinción: `RT-SAFE-ALLOW` es para lo que **se sabe inofensivo**; el
  baseline es para lo que **es un problema y todavía no está arreglado**. Meter WD-1.3 en un
  `RT-SAFE-ALLOW` habría sido mentir en un comentario.

**Verificación — tres modos de falla, los tres ejercitados:**

| Modo | Cómo se probó | Resultado |
|---|---|---|
| El lint detecta una violación | `--self-test` inyecta un `LOGE` en un cuerpo alcanzable | exit 1 ✅ |
| El lint detecta una violación **real** | mutación: se reinsertó un `LOGE` en `processOneEffect` | exit 1, señalando el archivo ✅ |
| El baseline no se pudre | se agregó una entrada a una función inexistente | exit 1 ✅ |

El `--self-test` corre **antes** que el lint, en `gate.sh` y en `ci.yml`. No es ceremonia: si el
parser se rompe, el lint queda en verde permanente, que es el peor estado posible para un
guardrail. Cuesta 2 s.

**Resultado medido:** 65 → 2 violaciones (las dos del baseline, con dueño). 795/795 tests verdes.

**Esfuerzo** 3 d estimados · **real ~1 d de edición + el lint** · **Riesgo** bajo

---

### WD-1.2 — Flush-to-zero en el thread RT (no en el del llamador)

**Problema.** FPCR (ARM) y MXCSR (x86) son estado **por thread**. `platform/Platform.h:37` lo
documenta: *"Call once per thread that processes audio (audio callback thread…)"*. Hay
exactamente dos call sites y ninguno corre en un thread RT:

- `core/AudioEngine.cpp:374` — dentro de `AudioEngine::start()`, bajo `mStateMutex`, en el thread
  del llamador (JNI/UI).
- `backends/OboeBackend.cpp:54` — dentro de `OboeBackend::start()`, mismo caso.

`CoreAudioBackend` no la llama en ningún lado. El render block de `AVAudioSourceNode` corre en un
thread creado por AVFoundation que jamás pasa por código de Watermelon que toque FPCR.

**Escenario de falla.** Una cola de reverb decayendo a través de un `BiquadFilter` —que **no**
tiene flush manual— entra en rango subnormal a los pocos cientos de ms de silencio. Ahí el costo
es 10–100× por operación. El repo claramente sabe que importa: hay flushes manuales a `1e-20f` en
`FilterEffect`, `TapeEchoEffect`, `HallReverbEffect`, `RiserReverbEffect`, `HpfDelayEffect`,
`ReverbEffect`, `FDN` y `Oscillators`. Faltan en `BiquadFilter`, `StateVariableFilter`,
`DelayLine`, `EarlyReflections`, `VocoderBank`, `ParametricEQ` y los envelope followers.

> ⚠️ **Y había un segundo defecto, más silencioso, que sólo apareció al escribir el test.**
> La rama de arm64 estaba gateada por `#if defined(__aarch64__) && defined(USE_NEON)`. **FPCR
> es del ISA base de ARM64, no de NEON** — no existe un arm64 sin FPCR. Atarlo a un define de
> capacidad SIMD hacía que cualquier build que no lo seteara se quedara sin flush **en
> silencio**, y el build de los tests de host es exactamente uno de esos: toda la suite de 795
> tests y los tres jobs de sanitizers venían corriendo con denormales habilitados, sin que
> nadie pudiera notarlo. Lo destapó el test de WD-1.2 fallando en sus cuatro aserciones.
>
> Un guard mal puesto que apaga una mitigación sin dejar rastro es peor que la ausencia de la
> mitigación: la ausencia se nota al buscarla, esto no.

**Criterio de aceptación.**
1. `flushDenormalsRtSafe()` se ejecuta en cada entrada al callback, **sin guarda
   `thread_local`**. Aplica a los tres paths: Oboe, CoreAudio y libusb.

   > **Desvío deliberado del plan original**, que pedía una guarda `thread_local bool`. En una
   > librería compartida el primer acceso a un `thread_local` puede pasar por `__tls_get_addr`
   > y alocar el bloque de TLS — o sea un malloc en el thread de audio, que es justo lo que se
   > quiere evitar. El trabajo que la guarda ahorraba es un read-modify-write de un registro
   > de control (~decenas de ciclos, ~375 veces por segundo): del orden del 0,001% de un core.
   > **La guarda costaba más riesgo que el trabajo que evitaba.**
2. Se borran los flushes manuales a `1e-20f` que quedan redundantes. **No antes** de que el punto
   1 esté verificado — si se borran primero, se pierde la única mitigación que hay.
3. Un test lee FPCR/MXCSR desde adentro del callback (vía `FakeAudioBackend`) y afirma que el bit
   FZ está seteado.

> ⚠️ **Este requerimiento cambia resultados numéricos.** Es la razón de la restricción de orden
> #1 de §3: el baseline golden de WD-2.2 se captura **después** de que esto esté mergeado.

**Esfuerzo** 1 d (+1 d para el borrado de los manuales) · **Riesgo** bajo · **Depende de** —

---

### WD-1.3 — `shared_ptr` fuera del callback

**Problema.** `core/AudioEngine.cpp:2181–2190` copia un `std::shared_ptr<InputNode>` adentro de
`onAudioReady`. `IAudioBackend.h:186` lo prohíbe explícitamente.

```cpp
std::shared_ptr<InputNode> inputNodePtr;
if (mInputNodeMutex.try_lock()) {
    inputNodePtr = mInputNode;      // incremento atómico de refcount
    mInputNodeMutex.unlock();
}
…                                    // salida de scope: decremento
```

El `try_lock` es defendible. La copia no. Y el costo del refcount es lo de menos: si el thread de
UI llama `setInputNode(nullptr)` y suelta su referencia mientras el thread de audio tiene la
última, **el destructor de `InputNode` corre en el thread de audio** — liberando dos
`LockFreeRingBuffer` de 96.000 floats cada uno, dos `std::vector`, y cerrando el stream de captura
a través de `BackendAdapterDeleter`. Eso es `free()` más un teardown de dispositivo adentro del
deadline.

**Criterio de aceptación.**
1. El callback lee un `std::atomic<InputNode*>` crudo. Cero operaciones de refcount en el path RT.
2. La reclamación del nodo ocurre en el thread de control, detrás de una barrera de drenaje.
3. Existe un test que hace `setInputNode(nullptr)` mientras un thread bombea callbacks, y
   TSan/ASan quedan verdes.

> ⚠️ **Y de paso apareció que la barrera no cubría todo lo que decía cubrir.** El `CallbackGuard`
> vivía adentro de `processAudioBlock()`, y el fast-path de USB de `onAudioReady()` retorna
> **antes** de llegar ahí. Esos bloques no contaban como callback en vuelo, así que ni el
> drenaje de `stop()` ni el del retiro los veían. Subirlo al punto de entrada arregló `stop()`
> gratis.

> 🔴 **La lección que más vale de este WD no es el arreglo, es el test.**
>
> Los primeros tres tests que escribí verificaban el contrato nuevo y pasaban. Los mutê
> —restauré el `shared_ptr` en el callback y quité el drenaje— y **pasaron igual, quince
> corridas**. No detectaban el bug. La ventana de la carrera dura microsegundos y bombear
> callbacks a ciegas no la pega.
>
> El test que sirve necesita **una compuerta en el doble**: atrapar al callback adentro, con el
> nodo en uso, y recién ahí retirar desde otro thread. Ahí el código viejo falla determinísticamente
> y el nuevo pasa.
>
> Generalizable al resto del programa: **para un bug de concurrencia, un test que no bloquea
> deliberadamente la ventana casi nunca la pega.** Y si no se muta, no hay forma de saberlo —
> se ve verde igual.

**Esfuerzo** 2 d estimados · **real ~1 d** · **Riesgo** medio · **Verificado** por mutación en
las dos direcciones, más ASan y TSan

---

### WD-1.4 — Reclamación de efectos sin `sleep`

**Problema.** `effects/EffectChain.cpp:166` y `:214` usan `std::this_thread::sleep_for(20ms)` como
barrera antes de destruir un `Effect`. El swap de snapshot es correcto y genuinamente lock-free
del lado del lector; la **reclamación** es una adivinanza de timing.

```cpp
// Asumiendo ~10ms de latencia de audio, 20ms es seguro
std::this_thread::sleep_for(std::chrono::milliseconds(20));
```

Es segura bajo esa suposición e insegura afuera: un thread de audio desalojado por uno de mayor
prioridad, un evento de throttling térmico, una migración big.LITTLE, o simplemente un device
configurado con buffer de 1024 frames a 44,1 kHz (23,2 ms) la rompen. El resultado es un
use-after-free sobre una llamada virtual desde el thread de audio. Además bloquea el thread
llamador 20 ms por cada `removeEffect`, que es por qué hubo que inventar `clearAllEffects()`.

**Criterio de aceptación.**
1. El callback publica un contador de generación (`relaxed`). El thread de control recicla cuando
   observa dos incrementos, o tras un timeout — y si el timeout vence, **loguea y filtra** en vez
   de liberar. Filtrar es preferible a un UAF.
2. `removeEffect` no bloquea al llamador más de lo que tarda el mutex de estructura.
3. Test: `removeEffect` con el motor **parado** (cero callbacks) no cuelga ni libera antes de
   tiempo. Test: `removeEffect` bajo carga con buffers de 1024 frames, verde bajo ASan.

**Esfuerzo** 2 d · **Riesgo** medio · **Depende de** —

---

### WD-1.6 — El vocoder toma el mutex de la cadena desde el thread de audio

> **Este requerimiento no salió de la auditoría. Lo encontró el lint de WD-1.1**, en su
> primera corrida, y es más grave que varias cosas que sí estaban en el informe.

**Problema.** La cadena era:

```
AudioEngine::feedVocoderModulator()          [thread de audio, por bloque]
  -> EffectChain::setVocoderModulatorBuffer()
     -> findVocoderIndex()
        -> std::lock_guard<std::mutex> lock(chainMutex)   <-- BLOQUEA
```

`chainMutex` es el mismo que sostienen `addEffect()`, `removeEffect()` y `clearAllEffects()`
— y este último lo sostiene mientras construye y destruye efectos, o sea **mientras aloca**.
Agregar un efecto con el vocoder corriendo ponía al thread de audio a esperar a un thread de
UI que estaba adentro del allocator: inversión de prioridad de manual, y un dropout garantizado.

Y además era una carrera. Después de soltar el lock, los cuatro callers indexaban `effects`
—el vector **propio**, no el snapshot— apoyados en un comentario que decía *"effects vector is
stable once added"*. Es falso: `removeEffect()` hace `effects.erase()`, que desplaza elementos
y puede realocar.

**Arreglo.** El índice del vocoder se publica en un atómico, mantenido bajo `chainMutex` por
`updateSnapshot()` —que ya corre en el thread de control en cada cambio estructural— y los
cuatro setters leen el **puntero del snapshot activo**, que es la vista que existía justamente
para que el thread de audio no toque `effects`.

**Esfuerzo** 1 d · **Riesgo** medio (concurrencia) · **Verificado** por TSan y por el lint

---

### WD-1.5 — Statics de función fuera del path RT

**Problema.** Seis o más contadores `static int` viven adentro de funciones RT y casi-RT
(`AudioEngine.cpp:2078, 2107, 2158, 2192, 2320`, y `monitorXRuns` del adapter de Oboe). Más allá
del incremento no atómico, son **globales de proceso**: dos instancias de `AudioEngine` los
comparten, así que el comportamiento del callback depende de cuántos motores existan.

**Criterio de aceptación.** Ningún `static` local de función en el call-graph del callback; todos
pasan a miembros.

> **Salió mucho más barato que lo estimado: quedaban 3, no "6 o más".** Los demás se cayeron
> solos con los bloques de log que los envolvían, en WD-1.1 — un `static int` que gatea un
> `LOGI` no sobrevive a que se borre el `LOGI`.
>
> De los 3, dos eran del path RT y se arreglaron (`monitorXRuns`, `updateMultiTouch`). El
> tercero —`static bool initialized` en `getGlobalRegistry()`, `EffectChain.cpp`— **no está en
> el call-graph del callback**, así que queda fuera de alcance por definición del propio WD.
> Pero es una carrera de datos real: `static EffectRegistry reg` sí tiene inicialización
> thread-safe por el estándar, `initialized` no, y dos threads que llamen `getNumParams()` a la
> vez pueden ambos ver `false` y registrar los efectos dos veces. Queda señalado acá para que
> no se pierda; el arreglo son 3 líneas.

**Esfuerzo** 1 d estimado · **real ~1 h** · **Riesgo** bajo

---

> ### 🔶 G2 — Validación en hardware (va acá, por D2)
>
> No es un WD porque pertenece al programa KMP y sigue abierto ahí. Se **agenda después de la
> Fase 1** y antes de la Fase 3. Qué se mide, ahora que el código está arreglado:
> latencia round-trip real, xruns bajo carga, Instruments sobre el render block con FTZ activo,
> y el costo de CPU de la cadena con 0/1/4/8 efectos. Ese último número es el baseline de WD-5.1.

---

## 5. Fase 2 — Verificabilidad (C4)

> **Qué la cierra:** que un cambio en un algoritmo de DSP rompa un test. Hoy no puede pasar.

---

### WD-2.1 — Motor sin device (el ítem de mayor palanca del programa)

**Problema.** No hay forma de renderizar audio sin un dispositivo. Los tests actuales lo esquivan
con `FakeAudioBackend` y `test_platform_backends.cpp` — es un buen workaround, pero es un
workaround: la cadena completa (chain → looper → output stage) sólo es alcanzable a través de
`AudioEngine`, que posee un backend. Ninguna de las 253 funciones `wma_*` toma un buffer de
entrada y un frame count.

**Decisión de alcance — REVISADA por D1-bis.** Se construía como seam de test interno. **Pasa a ser
una capacidad del producto**, y por tres motivos que se acumulan sobre el mismo mecanismo:

| Quién lo necesita | Para qué |
|---|---|
| La suite golden (WD-2.2) | Renderizar determinísticamente sin dispositivo |
| El desktop (WD-9.x) | Testear el motor en CI sin un device de audio en el runner |
| El plugin, si algún día se compromete | **Un plugin no abre un dispositivo: el host le pasa un buffer.** Esto *es* el núcleo del plugin |

Tres consumidores sobre un mecanismo de una semana. Es la mejor relación costo/beneficio del
programa, y es la razón por la que va primero.

**Criterio de aceptación.**
1. Existe un modo de construir el motor sin backend, alimentarlo con un buffer y leer la salida,
   de forma determinista y sin threads.
2. La misma cadena de efectos produce **bit a bit** el mismo resultado offline que a través de
   `FakeAudioBackend` con el mismo tamaño de bloque.
3. Renderizar N frames en un bloque y en K bloques de N/K da el mismo resultado, salvo por la
   latencia declarada de la cadena. **Este test es el que destapa efectos con estado que depende
   del tamaño de bloque** — un defecto que hoy sería invisible.

> ✅ **HECHO — y el test de invariancia encontró un defecto en su primera corrida.**
>
> −16,6 dB de error entre bloques de 64 y de 1024 frames, con la energía total sin coincidir.
> No era redondeo: era señal distinta. El perfil por ventanas mostró que **divergía sólo durante
> el primer bloque** y después el audio era bit-idéntico — o sea, un transitorio de arranque
> cuya duración era la del bloque.
>
> **La causa: un fade de largo cero no era instantáneo, era "de un bloque".**
> `startFade(from, to, sr, 0)` dejaba `current = from` con `remaining = 0`, y
> `processFadeBlock()` resolvía eso devolviendo `fadeStart = from, fadeEnd = to` — así que el
> bloque siguiente recibía igual una rampa lineal completa, de la duración del bloque.
>
> **El defecto no es del camino offline: pega más fuerte en el device**, que es donde los
> buffers son grandes. El mismo llamado da 1,3 ms con 64 frames, 21 ms con 1024, y **93 ms con
> 4096 a 44,1 kHz**. Un `wma_engine_start(engine, 0)` —documentado como "instant"— hacía un fade
> de casi una décima de segundo en un device con buffer grande.
>
> Es de la misma familia que el bug de `WMA_FADE_DEFAULT` que el repo ya había registrado: la
> semántica de fade tiene tres significados posibles (default, cero-con-rampa, cero-real) y sólo
> dos estaban modelados.
>
> Verificado por mutación: revertir el arreglo hace fallar el test en los cuatro tamaños.

**Esfuerzo** 1 sem · **Riesgo** bajo (aditivo) · **Depende de** —

---

### WD-2.2 — Suite golden de DSP

**Problema.** 696 casos de gtest y ninguno mide una propiedad de señal. Los tests de efectos,
muestreados en `test_guitar_delay_reverb.cpp`, afirman: que los defaults coinciden con Kotlin, que
la salida es finita, que la energía es mayor que cero, y que L difiere de R. Son **smoke tests**.
No pueden detectar que la RT60 de un reverb está mal, que el cutoff de un filtro está una octava
corrido, que el ratio de un compresor no coincide con su parámetro, o que un EQ tiene la Q
invertida. Cobertura: 28 archivos de implementación de efectos, 7 de test, 1.063 líneas — unas 38
líneas de test por efecto.

**Criterio de aceptación.** Por cada efecto, el subconjunto de estas mediciones que aplique:

| Medición | Método | Aplica a |
|---|---|---|
| Respuesta al impulso | IR capturada vs golden commiteado, tolerancia por muestra | EQ, filtro, delay, cabinet, parte temprana de reverbs |
| Respuesta en frecuencia | sweep log → FFT → magnitud/fase vs referencia analítica | filtros, EQ — afirma cutoff, pendiente y Q |
| THD+N | seno puro → energía armónica vs fundamental | distorsión, amp sim, soft clipper, oversampler (afirma supresión de aliasing) |
| Curva de transferencia | escalera de nivel → dB in/out vs ratio+knee | compresor, limiter, gate |
| RT60 | impulso → tiempo a −60 dB | los siete reverbs |
| Property-based | params y señales aleatorias → finito, acotado, sin NaN; `reset()` → salida idéntica | todos. **Este es el que habría cachado el hueco de `reset()` de WD-3.2** |

**Fixtures.** Generados por código, no commiteados — el precedente del repo es el fixture SF2, y
la lección registrada es que **hay que mutar el fixture además del código**. Se commitean sólo los
golden de salida. Regenerarlos pasa por una tarea explícita para que el diff sea visible.

```
testdata/
  (generados)  impulse_48k · sweep_20-20k_48k · sine_1k_-6dBFS_{44k1,48k,96k}
               staircase_-60..0dB_48k · pink_noise_48k
  golden/      <efecto>_<preset>.f32
```

> ⚠️ **El baseline se captura después de WD-1.2.** Ver la restricción de orden #1 de §3.

> ✅ **PRIMERA TANDA HECHA — filtros y EQ. Y encontró que el smoothing de
> `FilterEffect` nunca se ejecutó.**
>
> El andamio vive en `effects/tests/GoldenHarness.h` y la tanda en
> `test_golden_filter_eq.cpp`: 21 tests, `bash scripts/regen-golden.sh` para
> recapturar.
>
> **Tres capas, porque una sola no alcanza.** Las propiedades analíticas
> (−3,0103 dB en el cutoff, pico del BPF = Q, peaking = su ganancia exacta) son
> las únicas que pueden decir que el DSP está **mal** y no sólo que **cambió** —
> y sobreviven a una recaptura de golden. Encima van los `.resp` (curva en 31
> puntos, texto, diff legible en el PR) y los `.f32` (muestra a muestra).
>
> **Los dos golden no son redundantes, cubren riesgos distintos.** Medido: una
> ganancia extra de **+0,0087 dB** mata los tres `.f32` de filtro y **no toca**
> ningún `.resp`. El `.f32` es la red fina; el `.resp` es la que sobrevive al
> cambio de plataforma, porque |H(f)| es una función suave de los coeficientes y
> no acumula el error que un IIR sí acumula muestra a muestra entre una libm y
> otra.
>
> **La medición no le pregunta al código por sus coeficientes.** Sale por DFT de
> un bin sobre la IR que `process()` realmente produjo. `BiquadFilter::
> getFrequencyResponse()` existe y hubiera sido cómodo: usarlo habría dejado el
> test verde ante cualquier error en el cálculo de coeficientes, porque el error
> aparece idéntico de los dos lados.
>
> **Validado por mutación, en dos rondas y con una corrección en el medio.** 17
> mutantes, los 21 tests muertos por al menos uno. La primera ronda dejó dos
> conclusiones falsas que la segunda desarmó:
>
> - El mutante "LPF de un polo" **no** mataba el test de pendiente — y tenía
>   razón: poner `b1 = b2 = 0` deja el denominador de segundo orden intacto, así
>   que la asíntota sigue siendo −12 dB/oct. El mutante estaba mal, no el test.
> - El mutante "smoothing vivo" **no** mataba el test de invariancia de bloque.
>   Motivo real: con la guarda abierta, `process()` escribe el valor suavizado
>   **en el propio parámetro**, así que el smoother persigue lo que él mismo
>   acaba de escribir y se clava después de una sola llamada. No es un mutante
>   de estado-por-bloque: es uno de parámetro corrompido. Hizo falta uno que
>   rampee de verdad (y otro que resetee el estado del EQ por buffer) para
>   validar los dos tests de invariancia.
>
> **El hallazgo: el smoothing de cutoff y resonancia de `FilterEffect` es código
> muerto.** La guarda compara `smoothedCutoff` contra `cutoffSmoother.
> getCurrent()`, pero `process()` **escribe** ese valor en el smoother antes de
> devolverlo: la diferencia es cero idéntico, la guarda nunca se abre y los
> coeficientes nunca se recalculan desde el valor suavizado. Lo único que aplica
> un cambio de cutoff es `setCutoff()`, que llama a `updateCoefficients()` de
> una. **Consecuencia real: un barrido de cutoff desde el pad XY —la interacción
> central de NoisyPad— salta escalón por escalón**, que es exactamente el zipper
> noise que el smoother decía prevenir.
>
> **No se arregló acá, a propósito.** Arreglarlo cambia el sonido, y cambiarlo
> antes de que existan los golden es hacerlo a ciegas: es el orden que fija este
> programa y la razón por la que la Fase 2 va antes que la 3. Queda un test de
> caracterización, `FilterSmoothingIsDeadCode_CutoffJumpsInstantly`, que **se va
> a poner rojo el día que se arregle** — y ese rojo es la señal de recapturar
> los golden conscientemente y borrarlo.
>
> **Falta de esta tanda:** THD+N, curva de transferencia, RT60 y el
> property-based de `reset()`. Y el resto de los efectos.

> ✅ **SEGUNDA TANDA — property-based sobre los 23, y curva de transferencia de la
> dinámica. Encontró que 16 de 23 efectos no cumplen el contrato de `reset()`.**
>
> `test_golden_properties.cpp` barre el catálogo entero con tres propiedades que
> no dependen de qué hace cada efecto: salida **finita**, salida **acotada**, y
> `reset()` **deja el efecto como recién construido**.
> `test_golden_dynamics.cpp` mide la curva estática del compresor y el contrato
> del limiter.
>
> **El hallazgo, y es grande: 16 de 23 efectos arrastran estado a través de
> `reset()`.** Declarados en `effects/tests/reset-baseline.txt`, que es un
> **trinquete** con la misma semántica que `scripts/rt-safety-baseline.txt`:
> falla si aparece deuda nueva **y también** si una entrada declarada ya no se
> reproduce. Se reparten en tres grupos:
>
> - **9 nunca sobrescribieron `reset()`.** El default de la clase base es un
>   no-op, así que sobrevive todo su estado, y compilan perfecto.
> - **6 lo tienen y no alcanza** — el grupo peor, porque parece hecho.
> - **1 al revés: `DISTORTION` tiene el `reset()` bien y el CONSTRUCTOR mal.**
>   `reset()` siembra sus tres `ParameterSmoother` con el valor vigente del
>   parámetro; el constructor los deja en 0 mientras drive vale 0,5, level 0,7 y
>   mix 1,0. **Un distortion recién creado sube esos tres desde cero durante
>   ~10 ms**: un fade-in audible en el primer bloque después de agregarlo a la
>   cadena. `FilterEffect` sí siembra el suyo — los dos criterios conviven.
>
> **Los seis del grupo B no son seis defectos, son uno seis veces.** Todos
> limpian los buffers grandes —delay, combs, allpass, FDN— y se olvidan del
> estado escalar chico. **Cinco de los seis se olvidan exactamente de sus
> `ParameterSmoother`.** Contando el smoothing muerto de `FilterEffect` de la
> primera tanda y el constructor de `DISTORTION`, `ParameterSmoother` aparece en
> **tres** hallazgos independientes de este programa.
>
> **Se arregló una sola cosa acá, y es una declaración, no audio:**
> `LookaheadLimiter::getLatencySamples()` devolvía el 0 del default de `Effect`
> teniendo 5 ms de lookahead que **sí** retrasan la señal directa (la salida es
> el buffer demorado por la ganancia). Hoy no rompe nada porque vive en el bus
> master, pero es falso, y WD-3.1 existe para que no lo sea. El test mide el
> onset además de leer la declaración, en 44,1 / 48 / 96 kHz.
>
> **Un método que falló y hubo que corregir, otra vez.** La primera versión del
> test de `reset()` comparaba dos pasadas del mismo efecto. Sonaba equivalente a
> compararlo contra uno nuevo y **no lo era**: cada formulación caza un efecto
> que la otra no —contra-nuevo es la única que ve a `DISTORTION`, contra-sí-mismo
> la única que ve a `BEAT_GRAIN`— así que el test toma la **unión** de las dos.
>
> Y un mutante volvió a ser el defectuoso: borrar los `std::fill` de
> `DelayEffect::reset()` sobrevivía. Medido con un probe descartable: sucio **sin**
> reset difiere del nuevo en 0,418, pero sucio **con** ese reset mutado da
> diferencia **exactamente cero** — o sea que `writePos.store(0)` más resetear el
> smoother ya alcanzan, y los `fill` no son observables en ese escenario. **El
> mutante era inerte**, no el test ciego. La dirección quedó validada con
> regresiones reales sobre `CabinetSimulator`, incluida la fina (olvidar sólo los
> cuatro escalares de estado de filtro).
>
> Validación: 7 mutantes en la dinámica y 4 en el property-based, todos muertos;
> los 11 tests de la tanda muertos por al menos uno.
>
> **Falta de WD-2.2:** THD+N, RT60, y los golden por efecto del resto del
> catálogo.

**Esfuerzo** 3 sem · **Riesgo** bajo · **Depende de** WD-1.2, WD-2.1

---

### WD-2.3 — Latencia declarada vs. medida, e invariancia de sample rate

**Problema.** Dos huecos que sólo se pueden cerrar con la suite de WD-2.2 armada, y que son los
que hacen que WD-3.1 y WD-3.4 no se degraden con el tiempo.

**Criterio de aceptación.**
1. **Latencia:** por cada procesador, un impulso a la entrada, buscar el pico a la salida, y
   afirmar que la posición coincide con `getLatencySamples()`. Un procesador que miente sobre su
   latencia falla el test. Esto es lo que hace que WD-3.1 **se mantenga** arreglado.
2. **Invariancia de rate:** el mismo resultado musical a 44,1 / 48 / 96 kHz dentro de tolerancia.
   Para un Karplus-Strong: la frecuencia fundamental medida por FFT no se corre. Esto es lo que
   habría cachado WD-3.4 antes de shippear.
3. **Estabilidad numérica:** barrer parámetros a los límites de rango en los tres sample rates y
   afirmar salida finita y acotada. Esto es lo que habría cachado WD-3.5.

> **Estado al 2026-08-17 — criterios 2 y 3 cerrados** (`effects/tests/test_rate_invariance.cpp`,
> `test_nyquist_limits.cpp`, `RateHarness.h`, y dos trinquetes:
> `rate-invariance-baseline.txt` y `nyquist-baseline.txt`). El **criterio 1** ya lo cubría
> `test_effect_latency.cpp` desde WD-3.1, a 48 kHz — falta extenderlo a los tres rates.
>
> Tres cosas que la medición dejó, y que el criterio tal como está escrito no anticipaba:
>
> - **No se puede exigir que |H(f)| coincida entre rates.** Un biquad bilineal comprime el eje
>   cerca de Nyquist: un LPF a 1 kHz difiere **18,5 dB a 19 kHz** entre 44,1 y 96, y eso es el
>   método de diseño, no un defecto. Lo invariante es el **landmark** (el −3 dB cae en 1997,36 /
>   1997,36 / 1997,34 Hz). La decisión está medida por dos tests que se ponen rojos si algún día
>   deja de ser cierta.
> - **El criterio 3 tal como está escrito da verde y no encuentra nada.** Los tres rates que
>   nombra están limpios. La deuda vive por debajo de 40 kHz — ver la corrección en WD-3.5.
> - **Cinco efectos entregan hasta 5,87 dB de diferencia de nivel según el rate**
>   (`DECI_HPF`, `SHIMMER_REVERB`, `PLATE_REVERB`, `HALL_REVERB`, `CABINET`). Es la deuda de la
>   clase de WD-3.4 en la capa de efectos, y está declarada en `rate-invariance-baseline.txt`.
>   La medición separó dos poblaciones sin zona gris: 18 de 21 por debajo de 0,25 dB, y estos
>   cinco arrancando en 0,94.

**Esfuerzo** 1 sem · **Riesgo** bajo · **Depende de** WD-2.2

---

### WD-2.4 — Tests instrumentados de Android

**Problema.** `androidTest` no existe. Cero tests instrumentados. iOS tiene seis archivos de test
dedicados que ejercitan `IosAudioBridge`, `IosLooperBridge`, `IosSoundFontBridge` e
`IosArpeggiatorBridge` contra cinterop real. Android no tiene ninguno para `AudioNativeBridge`,
que es **el más grande de los dos por un factor de 2,3** (3.229 vs 1.375 LOC). La asimetría va
al revés de lo que sugiere el riesgo.

**Criterio de aceptación.** Un suite instrumentado que espeje al de iOS: marshalling de JNI,
`Result<T>` en los paths que fallan, y los mutexes por categoría. No cubre USB (necesita hardware).

**Esfuerzo** 1 sem · **Riesgo** bajo · **Depende de** —

---

## 6. Fase 3 — El contrato de `Effect` (C2 + C3)

> **Qué la cierra:** los golden de WD-2.2 verdes después de cada cambio, y los tres tests de
> WD-2.3 verdes. Sin la Fase 2 hecha, esta fase es cambiar el sonido a ciegas.

---

### WD-3.1 — `getLatencySamples()` y compensación en los modos paralelos

**Problema.** No existe `getLatencySamples()` en `Effect`. `LookaheadLimiter` introduce 5 ms de
lookahead. `DelayEffect`, los reverbs, los efectos con `Oversampler` y `CabinetSimulator`
(convolución) suman retardo algorítmico. `EffectChain` ofrece igual `PARALLEL`, `SPLIT_2X2`,
`SERIAL_PARALLEL`, `PARALLEL_SERIAL` y `FEEDBACK`, que suman ramas alineadas por muestra.

**Esto es alcanzable hoy.** `setRoutingMode(0–5)` está expuesto en `IEffectManager:218` y llega
hasta `wma_set_routing_mode`. No es un riesgo futuro.

**Escenario de falla.** Limiter (5 ms ≈ 240 muestras @48k) en la rama A, filtro (0) en la rama B,
modo `PARALLEL`. La suma es un peine de 240 muestras con notches cada ~200 Hz. Es un defecto
tonal audible y reproducible que ningún test detecta porque ninguno mide respuesta en frecuencia.

**Criterio de aceptación.**
1. `virtual int getLatencySamples() const { return 0; }` en `Effect`, implementado con el valor
   real en todos los que tienen retardo algorítmico.
2. Los modos de routing que suman ramas alinean con compensación de retardo.
3. `EffectChain::getLatencySamples()` devuelve la latencia de la cadena según el modo activo.
4. Test de WD-2.3.1 verde para todos los efectos. Test específico: limiter ∥ filtro en `PARALLEL`
   no produce notches — se mide con FFT, no a ojo.

**Nota de compatibilidad.** `Effect` **no es público** — los efectos se crean vía `EffectRegistry`
desde un enum. Esto es source-breaking sólo adentro. No requiere versión mayor.

> ✅ **HECHO. Y el fundamento del requerimiento era falso, además de que me equivoqué dos veces
> más al implementarlo.**
>
> **1. El comb-filtering NO era alcanzable hoy.** La auditoría dio como defecto vivo poner "un
> limiter en una rama y un filtro en la otra". `LookaheadLimiter` **no está registrado en
> `EffectRegistry`**: vive sólo en `OutputStage`, en el bus master, donde no hay ramas que
> sumar. El requerimiento sigue valiendo, pero por otra razón: que las declaraciones dejen de
> ser una promesa antes de que entre el primer efecto latente.
>
> **2. Dos efectos sí tenían latencia, contra mi lectura del código.** Escribí en el test que
> los 23 daban cero. La medición dijo:
>
> | Efecto | Medido | Causa |
> |---|---|---|
> | `CABINET` | 1 sample | La convolución **sí** es causal. El retardo viene del **dato**: el IR arranca con un tap en cero |
> | `DECI_HPF` | 3 (default) … **479** (máx.) | El hold no entrega su primer valor hasta alcanzar `step = fs/target`, que **depende del parámetro** |
>
> Los dos se **calculan**, no se hardcodean.
>
> **3. Publicar las latencias en el snapshot estaba mal, y lo encontró el test.** Era lo
> natural — `updateSnapshot()` ya publica el índice del vocoder — pero corre sólo en cambios
> **estructurales**. Con `DECI_HPF` yendo de 0 a 479 según un parámetro, mover ese parámetro
> dejaba la compensación desalineada sin que nada lo notara. Ahora se releen **por bloque**: son
> 12 llamadas virtuales cada ~2,7 ms, y no pueden quedar stale.
>
> **4. Un sample-and-hold no tiene latencia fija.** `DECI_HPF` es variante en el tiempo: su
> retardo instantáneo depende de la fase de su contador y va de 0 a `step`. Lo declarado es la
> **cota**, que es lo correcto para compensar — alinear contra el peor caso nunca desalinea de
> más. El test lo afirma como cota, no como igualdad, y dice por qué.
>
> **La compensación** (`compensateBranch`) alinea cada rama contra la más lenta antes de sumar,
> en `PARALLEL`, `SERIAL_PARALLEL`, `PARALLEL_SERIAL` y `SPLIT_2X2`. Tope de 512 frames, que
> cubre el peor caso real (479) con margen; pasarse acota y **cuenta** en vez de alocar en el
> thread de audio. `FEEDBACK` queda afuera a propósito: es una topología de lazo, donde
> compensar tiene otra semántica.
>
> Verificado por mutación en los dos mecanismos: apagar la compensación mata
> `TheFastBranchIsDelayedToMeetTheSlowOne`; hacer que la cadena sume en vez de tomar el máximo
> mata `TheChainReportsTheSlowestBranchNotTheSumInParallelModes`. **La primera versión de esos
> tests no mataba a ninguno** — con un solo efecto latente, suma y máximo dan el mismo número.

**Esfuerzo** 1 sem · **Riesgo** medio · **Depende de** WD-2.2, WD-2.3

---

### WD-3.2 — `reset()` pasa a virtual puro

**Problema.** `Effect::reset()` tiene default `{}`. **11 de 26 efectos no lo overridean**, y
varios son inequívocamente stateful: `VocoderEffect` (banco de filtros), `ParametricEQ` (cascada
de biquads), `FilterEffect` (`z1/z2`), `CompressorEffect` (envolvente), `ComplexTremEffect`,
`RandomResoEffect`, `BeatGrainEffect`, `AutoPanEffect`, `DeciHpfEffect`, `AmpSimulator`,
`DecimatorEffect`.

**Escenario de falla.** La transición chaos_pad → input_fx que `reset()` existe para arreglar
—documentada en `Effect.h:52–74`— sigue filtrando estado a través de una cadena que contenga un
EQ o un vocoder. El mecanismo se construyó; la cobertura nunca se auditó. Un default no-op en un
virtual relevante para seguridad es el default equivocado.

**Criterio de aceptación.**
1. `virtual void reset() = 0;`. Cada efecto escribe una implementación explícita o un `{}`
   explícito con comentario que diga por qué no tiene estado. El compilador lo fuerza.
2. El test property-based de WD-2.2 pasa para los 26: procesar → `reset()` → procesar la misma
   entrada da salida idéntica.

> ✅ **HECHO. El baseline de 16 efectos quedó VACÍO, y `reset()` es virtual pura.**
>
> La cifra del enunciado de arriba (11 de 26) era del relevamiento del 13/08 y
> se quedaba corta: **la medición fueron 16 de los 23 registrados**, y en tres
> formas distintas.
>
> **Lo que hizo falta, por grupo:**
>
> - **9 escribieron su `reset()` por primera vez.** Grupo A: nunca lo habían
>   overrideado, así que sobrevivía todo su estado.
> - **6 completaron el que ya tenían.** Grupo B, el peor: *parecía hecho*.
> - **1 arregló el CONSTRUCTOR, no `reset()`.** `DISTORTION` — ver la segunda
>   tanda de WD-2.2.
> - **Y 3 de los 6 del grupo B no se arreglaban desde el efecto.** Hall, plate y
>   shimmer seguían fallando después de completar los suyos: la deuda estaba en
>   **`FDN::reset()`**, el primitivo que comparten, que limpiaba las líneas de
>   delay y no los biquads de damping ni los LFO de modulación. **El mismo error,
>   una capa más abajo.**
>
> **`Effect::reset()` pasó a `= 0`.** El compilador enumeró exactamente las 10
> clases que faltaban — no hizo falta buscarlas. Un efecto nuevo ya no puede
> olvidarse, y uno sin estado tiene que escribir un `{}` explícito con su razón,
> que es una afirmación revisable en vez de un silencio.
>
> **Un comentario del código quedó invalidado, y vale contar cómo.**
> `ReverbEffect::reset()` tenía una nota diciendo que no hacía falta resetear sus
> sub-componentes porque su memoria es corta y llega a régimen en pocos bloques —
> y terminaba invitando: *"si una auditoría futura muestra que filtran estado,
> agregá `reset()` y llamalos desde acá"*. Esa auditoría fue WD-2.2. **El
> razonamiento de la nota no era falso**: hablaba de audibilidad, y es cierto que
> son colas cortas. Lo que cambió es la vara — una propiedad medible
> (indistinguible de recién construido) vale más que una estimación de lo que se
> notaría, justamente porque no depende de quién estime.
>
> **`RANDOM_RESO` queda afuera del test bit a bit, y no por deuda.** Su LFO
> sortea desde un `std::random_device`, así que **dos instancias recién
> construidas ya suenan distinto** — no hay nada que `reset()` pueda hacer. No va
> al baseline (eso es deuda con dueño); va a `nonDeterministicByDesign()`, y la
> exclusión está **medida** por `RandomResoIsNonDeterministicByConstructionNotByReset`,
> que se pondrá rojo si el efecto alguna vez se vuelve determinista.
>
> Para que no quede sin cobertura, se agregó **`ResetSilencesEveryEffect`**: tras
> ensuciar y resetear, con silencio a la entrada no puede quedar residuo. Es más
> débil que la reproducibilidad bit a bit, pero no depende del determinismo — y
> es la que escribe la propiedad de producto, el residual del pad que se filtraba
> al primer bloque de INPUT_FX.
>
> **Un test existente se puso rojo, y era información.**
> `DistortionAmpDryNull.DistortionMixZeroIsDry` pasaba porque el constructor **no**
> sembraba los smoothers: el drive arrancaba en 0 y la rama wet estaba casi en
> silencio durante todo el test. Con el drive en su valor real desde el primer
> bloque, la cola del smoother de mix deja 7,6e-5 de residuo. Medido: con una
> pasada de warm-up 7,6e-5, con tres 2,3e-23 — **es cola, no piso**, así que se
> agregaron pasadas en vez de aflojar la tolerancia.
>
> **Validación:** 846/846 · 7 mutantes, 6 muertos; el séptimo resultó inerte
> porque el constructor del chorus quedó duplicando lo que ahora hace `reset()`
> — redundancia introducida en este mismo cambio, y removida.
>
> **Queda anotado, no arreglado:** `LFO::randomFloat()` construye su generador
> con `std::random_device` de forma perezosa y se lo llama **desde el thread de
> audio** (por `process()`, no por este cambio). `check-rt-safety.py` no lo ve
> porque la inicialización de un `static thread_local` no está en su lista.

**Esfuerzo** 2 d · **Riesgo** bajo (forzado por el compilador) · **Depende de** WD-2.2

---

### WD-3.3 — Eliminar el auto-gain por efecto

**Problema.** `EffectChain.cpp`, en `processOneEffect`:

```cpp
constexpr float GAIN_CEILING = 1.5f;
float peak = /* escaneo de todas las muestras */;
if (peak > GAIN_CEILING) {
    float gain = GAIN_CEILING / peak;
    for (int s = 0; s < totalSamples; ++s) output[s] *= gain;
}
```

Aplica **una ganancia constante distinta a cada bloque**, sin ataque, sin release, sin suavizado
en el borde. Un transitorio que pica a 3,0 en el bloque *n* y a 1,4 en el *n+1* produce un escalón
de ×0,5 a ×1,0 en el borde: un click, cada vez, en cada efecto de la cadena. Es un limiter por
bloque, por efecto, sin lookahead, con ataque infinito y release infinito — que es la definición
del artefacto que presumiblemente se agregó para prevenir.

Además cuesta dos pasadas completas extra por buffer por efecto (pico + el escaneo de NaN), antes
de que los efectos hagan trabajo.

**Alternativa considerada y descartada:** suavizar la ganancia a lo largo del bloque. Se descarta
porque un limiter por efecto es el lugar equivocado para control de nivel, con suavizado o sin él.
La protección va una vez, al final, en `OutputStage`.

**Criterio de aceptación.**
1. `processOneEffect` no normaliza. La protección de salida queda sólo en `OutputStage`.
2. El escaneo de NaN se conserva pero se fusiona en una sola pasada e incrementa el contador de
   WD-5.1 en vez de loguear (ver WD-1.1).
3. Los golden de WD-2.2 se re-capturan **conscientemente** en este cambio, con el diff revisado —
   este requerimiento cambia el sonido a propósito.

**Esfuerzo** 1 d · **Riesgo** bajo · **Depende de** WD-2.2

> ✅ **HECHO (2026-08-18).** El auto-gain salio de `processOneEffect`. La proteccion de nivel
> queda una sola, al final, en `OutputStage`.
>
> **El sintoma se reprodujo antes de tocar nada, y el escenario escrito se queda CORTO.** Con el
> instrumento exacto (un DELAY con `wet = 0`, que es identidad bit a bit, asi que toda desviacion
> la puso la cadena) y el transitorio que el ticket describe, las ganancias por bloque salieron
> **0,521 → 0,616 → 0,727 → 0,859 → 1,0**. No es "un escalon de ×0,5 a ×1,0": es **uno por
> bloque** mientras el transitorio este arriba del techo — cuatro clicks donde el ticket
> anunciaba uno. En el peor borde el salto midio **0,231** contra **0,038** de la pendiente
> maxima de la propia onda.
>
> **Y el disparador no es el que uno supondria.** Con una nota sola a 0,9 y parametros de fabrica
> **ninguno** de los 23 efectos llega al techo; barrer las perillas tampoco (solo
> `SHIMMER_REVERB`). El eje que importa es el **nivel de entrada de la cadena**, que recibe el bus
> del sinte sumado: `VoicePool::mixToOutput` reparte headroom con `1/sqrt(n)`, asi que un acorde
> de n voces entrega `sqrt(n)` veces la amplitud por voz — 4 voces son 2,0 y 8 son 2,83. En ese
> rango disparaban **20 de los 23**, en **14 a 37 de cada 40 bloques**. O sea que no era un
> artefacto de transitorio: era un escalon por bloque durante todo un pasaje fuerte.
>
> **Criterio 2:** el saneo de NaN/Inf se conserva y ya es la unica pasada extra del helper. Y
> **no tenia ningun test**: borrar el bucle entero sobrevivia los 890 de la suite. Ahora lo mide
> `ChainGain.ANonFiniteSampleNeverLeavesTheChain`. El contador `mNonFiniteBlocks` que el criterio
> nombra no se afirma: sigue **sin lector** en el arbol, y exponerlo es WD-5.1.
>
> **Criterio 3 — la re-captura se hizo y el diff salio VACIO, y esa es la parte informativa.**
> `scripts/regen-golden.sh` reescribio los 6 presets (mtimes lo confirman) y salieron byte a byte
> identicos. El motivo es estructural: `GoldenHarness::captureImpulseResponse` toma un `Effect&` y
> llama a `fx.process()` **directo** — el camino golden no pasa por `EffectChain` en ningun punto.
> Asi que **no hay ningun golden que cubra la cadena**, y el cambio de sonido de este
> requerimiento es invisible para la suite de WD-2.2. Es el mismo desenlace que el criterio 3 de
> WD-3.6 y por otra razon; las dos veces el "tramite" resulto ser un hueco de cobertura.
>
> 🔴 **Lo que la mutacion destapo, y es lo mas importante de esta tanda.** Desactivar
> `OutputStage::processOutput` ENTERO —limiter, soft clip, dither y hard limit— **sobrevivia los
> 891 tests**. Este requerimiento vacia la capa de arriba apoyandose en esa, asi que dejarla sin
> vigilar seria cambiar una proteccion mala por ninguna. Se agrego
> `core/tests/test_output_stage_protection.cpp`, y su tercer test es el que da sentido a la
> mudanza: `OutputStage` acota **sin** dejar escalon de borde, medido con el mismo instrumento.
>
> **Hallazgo al pasar, medido y NO arreglado (no es este mecanismo):** el saneo limpia el BUFFER,
> no el ESTADO del efecto. Con un solo sample no finito en la entrada de la cadena, 40 bloques
> despues quedan **mudos para siempre 3 de 23** (solo NaN: `REVERB`, `VOCODER`, `AMP_SIM`) y
> **11 de 23** con NaN + ±Inf. El saneo no cura: **esconde** — la salida queda finita y el unico
> rastro es `mSilentOutputBlocks`, que tampoco tiene lector. Documentado en el test.
>
> Verificacion: **894/894** (886 → 894) · ASan/UBSan · TSan · `gate.sh` atestado. Mutacion **5/5**,
> con el patron de muertes = prediccion: M1 (auto-gain tal cual) muere en los tres tests de la
> cadena y no en el de FEEDBACK; **M2 (el auto-gain SUAVIZADO, o sea la alternativa que este
> ticket considera y descarta) muere solo en los dos de exactitud y NO en el del borde** — que es
> exactamente la distincion entre "sin click" y "sin ganancia"; M4 (sin proteccion de salida) y
> M5 (hard clip a lo bruto, sin lookahead) mueren cada uno en su unico test.

---

### WD-3.4 — El sample rate se propaga a todo lo que lo necesita

**Problema.** `core/SynthEngineDispatcher.cpp:25–73` prepara **dieciséis** engines con
`prepare(48000, 4096)` literal. `onStreamConfigChanged` llama a `mOscBank.prepare`,
`mEffectChain.setSampleRate` y `mOutputStage.prepare` — **no al dispatcher**.

~~**Escenario de falla.** En un device que negocia 44,1 kHz, los engines quedan preparados para 48.
Una cuerda de Karplus-Strong afinada por longitud de línea de retardo queda **8,8% sharp** — 1,5
semitonos.~~

> 🔴 **EL ESCENARIO NO REPRODUCE, y la dirección estaba invertida. Medido el 2026-08-20 sobre
> `d3559a5`.** Este ítem está **cerrado por [[REQ-006]]**; lo de abajo se conserva como quedó
> escrito, tachado.
>
> **1. El síntoma no existe.** Con el motor entero arrancado a 44,1 kHz por el camino de coerción
> real, la cuerda sale **+2,86 cents (220 Hz) y +5,41 (440 Hz)** — no 1,5 semitonos.
> `AudioEngine::start()` **sí** prepara el dispatcher con el rate real
> (`configureComponentsWithSampleRate`, `AudioEngine.cpp:568` y `:2035`). Que
> `onStreamConfigChanged` no lo mencione es cierto y era irrelevante: el rate le llegaba por otro
> lado.
>
> Verificado con **control positivo**, porque "no reproduce" es indistinguible de "el
> instrumento no mide lo que creo": forzando `prepare(48000, …)` el mismo test da
> **−143,89 / −140,68 cents**.
>
> **2. La dirección está al revés.** Sale **BAJA**, no sharp. El lazo se dimensiona en muestras
> como `fs_preparado / f`; con un `fs_preparado` mayor que el real el lazo tiene más muestras,
> tarda más en dar la vuelta, y un período más largo es una frecuencia más baja.
>
> **3. El defecto real era otro, y peor.** Esa misma línea `:568` re-prepara los 91 engines
> **después de `manager.start()`**, o sea con el backend entregando callbacks: reasigna la
> `DelayLine` de Karplus-Strong y hace `resize()` en Granular mientras `process()` las lee.
> **4 carreras y abort bajo TSan.** Y el arreglo que este ítem proponía —llamar `prepare()` desde
> `onStreamConfigChanged`— **era la fuente de la carrera**: 23 warnings al medirlo.

~~Un segundo caso, más chico: `EffectChain.cpp:50` computa
`mCrossfadeSamples = 48000 * 0.030f` en el constructor y nunca lo recalcula en `setSampleRate()`.
A 96 kHz el crossfade de routing dura 15 ms; a 44,1 kHz, 32,6 ms.~~

> 🔴 **FALSO, verificado en WD-2.3 (2026-08-17).** `EffectChain::setSampleRate()` **sí** recalcula
> `mCrossfadeSamples = sr * 0.030f` (línea 1265), y `git log -S` dice que lo hace **desde la
> extracción inicial** (`d66ac4d`): no es que se haya arreglado después, es que el ítem nunca fue
> cierto. La auditoría leyó el constructor y no el setter.

**Criterio de aceptación.**
1. ~~`onStreamConfigChanged` re-prepara los engines del dispatcher, y todo lo demás que tenga estado
   dependiente del rate. Se audita con un grep de `48000` sobre las 242 ocurrencias no-test y se
   clasifica cada una: constante legítima, default, o bug.~~ ✅ **Cerrado por REQ-006** (etapas 1,
   2 y 3). Dos correcciones sobre cómo estaba escrito:
   - Las ocurrencias no eran 242 sino **250** — el conteo drifteó, y por eso el trinquete cuenta
     **llamadas** y no ocurrencias del número.
   - **232 de las 250 no son clasificables como "bug" ni en principio**: son comentarios,
     constantes de diseño e inicializaciones de miembro en constructores, y **un constructor no
     tiene el rate**, así que ahí el literal es la única opción honesta. Lo que separa un default
     legítimo de un bug no es el archivo sino **si en ese punto el rate real estaba disponible**.
     Las 18 llamadas que sí lo estaban quedan declaradas y clasificadas en
     `scripts/literal-rate-baseline.txt`, con `scripts/check-literal-rate.py` como trinquete
     bidireccional.
2. ~~`mCrossfadeSamples` se recalcula en `setSampleRate()`.~~ Ya era falso (ver arriba).
3. ~~Test de WD-2.3.2 verde: fundamental medida por FFT no se corre entre 44,1 / 48 / 96 kHz.~~

> 🔴 **El criterio 3 estaba mal escrito y se puede cumplir dejando el defecto (2026-08-17).**
> Exigía sólo **invarianza** entre rates, y el desafine de Karplus-Strong es **absoluto**: el
> lazo mide `fs/f + D` con `D` constante de 6,79 a 7,36 muestras (retardo de grupo del filtro
> del lazo más el del interpolador, sin descontar). A 440 Hz sobre 44,1 kHz eso es
> **−118 cents, un semitono entero**, y a 48 kHz siguen siendo −108. Se puede compensar hasta
> dejar el error *constante* entre los tres rates y pasar este criterio con el instrumento
> **un semitono bajo**.
>
> **Criterio 3 (reescrito).** La fundamental medida por FFT cae en la nota pedida dentro de una
> tolerancia declarada en **cents**, a 44,1 / 48 / 96 kHz. La invarianza entre rates es
> consecuencia, no el objetivo: `D · f / fs` produce los dos síntomas —error absoluto y deriva
> con el rate— y **compensar `D` arregla los dos de una**.
>
> El instrumento ya está commiteado desde WD-2.3:
> `EnginePitch.TheKarplusLoopIsLongerThanItAsksFor` **mide `D`**, que es exactamente lo que hay
> que descontar. FM / SUPERSAW / WAVETABLE / GRANULAR **no se midieron** — el baseline lo dice
> como tarea pendiente, no como afirmación de que estén bien.

~~**Esfuerzo** 3 d · **Riesgo** medio (toca el ciclo de vida de dieciséis engines) · **Depende de** WD-2.3~~

> ✅ **WD-3.4 CERRADO por REQ-006 (2026-08-20).** El criterio 2 era falso desde siempre, el 3 se
> pagó en #135/#140, y el 1 resultó ser **dos defectos distintos del que este ítem describía**:
> una carrera al re-preparar con el audio adentro (REQ-006.1) y un hook que mantenía una lista
> propia que había drifteado (REQ-006.2). El inventario y el trinquete son REQ-006.3.
>
> **La lección, que ya es la tercera de esta clase en el programa WD**: el escenario de falla
> escrito en un ítem es una hipótesis, no un dato. Reproducirlo **con control positivo** antes de
> escribir el arreglo es lo que separó "arreglar lo que decía el ticket" de "arreglar lo que
> estaba roto" — y acá el arreglo que el ticket proponía era la fuente de un defecto nuevo.

> **Nota de partición (2026-08-17).** Son dos trabajos de costo muy distinto y conviene tomarlos
> por separado: **compensar `D`** (barato, instrumento ya commiteado, síntoma de usuario
> audible) y **re-preparar el dispatcher** (el grueso de los 3 días, dieciséis engines). El
> primero cierra el criterio 3; el segundo, el 1.

---

### WD-3.5 — Clamp de coeficientes contra Nyquist

**Problema.** `EffectParameter.kt` acota rangos en Kotlin (`FilterFrequency: 20–20000`,
`FilterResonance: 0.1–10`). Esos límites son **independientes del rate**: un cutoff de 20 kHz a
44,1 kHz de sample rate está por encima de Nyquist (22,05 kHz) menos cualquier margen, y los
coeficientes de un biquad RBJ se vuelven inestables cuando ω₀ → π. Nada en C++ vuelve a acotar
contra el rate real.

**Escenario de falla.** ~~Cutoff a 20 kHz en un device a 44,1 kHz. `tan(π · 20000/44100)` cae en
la región donde el warping de la transformada bilineal explota.~~

> 🔴 **CORREGIDO POR MEDICIÓN (WD-2.3, 2026-08-17). El escenario de arriba NO reproduce.** A
> 44,1 kHz con el cutoff en el tope, ω/π = 0,907 y sin(ω) = **+0,288**: la salida se queda en
> 1,088 de pico, finita y acotada. Los tres rates que nombra WD-2.3 —44,1 / 48 / 96— están
> limpios, y eso está medido sobre los 23 efectos en
> `RateInvariance.EveryEffectStaysFiniteAndBoundedAtEveryRate`.
>
> El defecto **es real** y el disparador es **peor** que el del ticket: cualquier rate por
> debajo de 40 kHz. La condición exacta es `sin(ω) < 0`, o sea cutoff > fs/2 — ahí el `alpha`
> del cookbook RBJ cambia de signo y los polos salen del círculo unitario. **32.000 Hz es un
> rate estándar de Android** y 16.000 el de un headset Bluetooth SCO, que es justo el hardware
> del camino de entrada.
>
> Y el alcance es más grande que un efecto: **siete** divergen por debajo de 44,1 kHz —
> `FILTER`, `VOCODER`, `PHASER`, `HPF_DELAY`, `SPRING_REVERB`, `PLATE_REVERB`,
> `SHIMMER_REVERB`— declarados en `effects/tests/nyquist-baseline.txt`. **Sólo el de `FILTER`
> tiene la causa verificada.** `VocoderBank` **sí** acota a 0,45·fs y `VOCODER` igual falla, y
> cuatro de los siete disparan con el parámetro en **cero**: hay al menos una segunda causa sin
> identificar, y el clamp por sí solo no la cubre.
>
> `BiquadFilter` y `StateVariableFilter` **ya acotan** (0,49·fs los dos). Los que calculan ω
> contra el rate sin acotar son `FilterEffect::updateCoefficients()` y los tres helpers de
> biquad de `AmpSimulator`.

**Criterio de aceptación.**
1. ~~`BiquadFilter::setCoefficients` y `StateVariableFilter` acotan~~ → **`FilterEffect::setCutoff`
   y los helpers de `AmpSimulator`** acotan a `min(valor, 0.45 · fs)`. Los dos primitivos que
   nombraba el ticket ya lo hacían.
2. Diagnosticar las otras seis entradas del baseline. No son "lo mismo que FILTER": eso está
   medido, no supuesto.
3. `nyquist-baseline.txt` vacío. El trinquete marca cada entrada al pagarse — verificado por
   mutación: aplicar el clamp retira las dos de `FILTER` y no toca las otras cinco.

**Esfuerzo** ~~1 d~~ · **Riesgo** ~~bajo~~ — a re-estimar: el ticket asumía un clamp en dos
primitivos que ya lo tenían, y lo que hay son siete efectos con al menos dos causas distintas
· **Depende de** WD-2.3 ✅

> ✅ **HECHO (2026-08-17). Las siete causas quedaron localizadas, y resultaron ser TRES —
> y una de las siete no era de este requerimiento.**
>
> **`nyquist-baseline.txt` está vacío.** Los tres mecanismos:
>
> 1. **`FILTER`** — la única que ya tenía causa verificada. `setCutoff` acota contra la
>    constante de 20 kHz y `updateCoefficients()` deriva ω contra el rate vigente.
>
> 2. **`VOCODER`, `HPF_DELAY`, `PLATE_REVERB` y `SHIMMER_REVERB` — las cuatro por UNA sola
>    línea, y desde ninguno de los cuatro se veía.** Los cuatro configuran sus filtros en el
>    constructor, a 48 kHz, llamando a un setter de `BiquadFilter` que **sí** clampea; después
>    cambian el rate. `BiquadFilter::setSampleRate()` recalculaba los coeficientes **sin volver
>    a aplicar `clampFrequency()`**. La deuda estaba en el primitivo que comparten — el mismo
>    patrón que en WD-3.2, donde tres reverbs fallaban por `FDN::reset()`.
>
>    Por eso la analogía con `FILTER` fallaba y por eso cuatro disparaban con el parámetro en
>    cero: **el parámetro nunca fue el disparador**; el filtro culpable era uno fijo del
>    constructor. Y por eso `VocoderBank` clampeando no salvaba a `VOCODER`: el que rompía era
>    su LPF de salida, no el banco.
>
> 3. **`PHASER`** — su all-pass de primer orden no pasa por `BiquadFilter`: el coeficiente sale
>    de `(tan(wc) − 1) / (tan(wc) + 1)` y `|coef|` pasa de 1 en cuanto `modFreq` supera fs/2.
>
> **Los cuatro bordes se predijeron antes de medirlos y cayeron exactos al Hz:** 24.000 para
> `VOCODER` y `HPF_DELAY` (su LPF fijo de 12 kHz), 18.000 para `PLATE` (9 kHz), 21.000 para
> `SHIMMER` (10,5 kHz) y 8.560 para `PHASER` (2 × 4.280, el tope del barrido del LFO con el
> depth por defecto). Un borde que cae donde la hipótesis dijo es lo que separa una causa
> localizada de una coincidencia.
>
> **Cero cambio de sonido a 44,1 / 48 / 96 kHz**, y no por argumento sino medido: los picos de
> los cuatro efectos son idénticos dígito a dígito antes y después (`VOCODER` 0,14123,
> `HPF_DELAY` 1,27229, `PLATE` 0,72146). El clamp sólo actúa donde antes había NaN.
>
> **Decisión de diseño que el criterio no anticipaba: el clamp NO es destructivo.** Se acota lo
> que se USA, no lo que se guarda — `BiquadFilter` recuerda la frecuencia pedida y `FilterEffect`
> deja `cutoff` intacto. Clampear en su lugar dejaría la perilla degradada para siempre después
> de que el device pase una vez por 16 kHz (Bluetooth SCO). Dos tests miden justamente eso, y son
> los únicos que distinguen las dos implementaciones.
>
> **`AmpSimulator` también recibió el clamp** aunque no tiene repro (sus frecuencias de tone
> stack son fijas, 100–4.000 Hz, y necesitaría fs < 8.000). No entra al trinquete: un baseline
> con entradas que no se pueden reproducir deja de poder decir cuándo la deuda se pagó.
>
> 🔴 **Y `SPRING_REVERB` NO ERA DE ACÁ.** Ver WD-3.6. Estaba en `nyquist-baseline.txt` por un
> artefacto del instrumento, y su defecto es peor que cualquiera de los seis anteriores.
>
> Campaña de mutación: **7 mutantes, 7 muertos, y el patrón de muertes coincidió con la
> predicción en los 7** — incluidos dos que existen sólo para verificar que el clamp no se
> volvió destructivo, y uno inverso (arreglar `SPRING`) que valida la mitad "deuda pagada" del
> trinquete nuevo.

---

### WD-3.6 — La ganancia de lazo de `SpringReverbEffect`

**De dónde sale.** Del diagnóstico de WD-3.5, no de la auditoría original. `SPRING_REVERB`
figuraba en `nyquist-baseline.txt` como "diverge a 8.000 Hz, el más lento: 25 bloques".

**Problema.** No es un defecto de sample rate. El lazo tiene ganancia mayor que 1 **con los
valores de fábrica**: los cuatro taps del tanque suman 1,49 de ganancia y el feedback por
defecto es 0,692 (`0,45 + decay · 0,11` con `decay = 2,2`). Diverge a los **ocho rates medidos**
—8.000, 11.025, 16.000, 22.050, 32.000, 44.100, 48.000 y 96.000— y en el mismo tiempo:
0,96 a 1,22 s hasta pasar la cota.

**Por qué ningún test lo vio.** Porque la ventana de los barridos iba en **bloques**: 32 bloques
de 512 muestras son 2,0 s a 8 kHz y 0,34 s a 48 kHz. El único rate cuya ventana llegaba a la
cota era el más bajo, así que el defecto se le atribuyó al único eje que el test variaba.
**Un baseline indexado por sample rate atribuye al sample rate.**

**Escenario de falla — medido, con un seno de 220 Hz a nivel de instrumento (0,30), a 48 kHz y
todo por defecto.** La salida crece desde el segundo ~6, pasa por 1e34 a los 35 s, y a los ~38 s
el tanque se va a no-finito: ahí el scrub de `if (!isfinite) wet = 0` corta la señal húmeda y
**el reverb queda mudo para siempre**. El auto-gain por bloque de `EffectChain::processOneEffect`
no lo evita — clava la salida en 1,5 (un muro comprimido) y el tanque explota igual.

Los dos parámetros que lo disparan, medidos por separado: **DRIP** (rango 0–1, defecto 0,35) es
estable sólo en 0, y ya crece con 0,10; **DECAY** (rango 0,4–5, defecto 2,2) es estable hasta 1,0
(fb 0,560) e inestable desde 2,2 (fb 0,692), aun con el drip en cero.

🔴 **Restricción de orden: WD-3.3 no puede ir antes que esto.** WD-3.3 saca el auto-gain de
`processOneEffect`, que hoy es lo único que acota la salida de este efecto.

**Criterio de aceptación.**
1. La ganancia de lazo queda por debajo de 1 en **todo** el rango de las dos perillas, no sólo
   en los defaults. La normalización va sobre los taps, que es donde está el 1,49.
2. `loop-stability-baseline.txt` vacío. El trinquete ya está puesto y verde
   (`test_loop_stability.cpp`), con su instrumento validado contra cinco efectos de
   comportamiento conocido.
3. Los golden de WD-2.2 se re-capturan **conscientemente**, con el diff revisado: a diferencia
   de WD-3.5, **este cambio sí cambia el sonido**, y a todos los rates.

**Esfuerzo** 1 d · **Riesgo** medio (cambia el sonido de un efecto) · **Depende de** —

> ✅ **HECHO (2026-08-17).** `loop-stability-baseline.txt` **vacío**.
>
> **El arreglo:** el lazo se reparte un **presupuesto** de ganancia en vez de que cada camino
> traiga la suya. `loopGain` sigue siendo el mapeo original del decay, los taps se dividen por
> su propia suma (1,49) y **el drip descuenta del mismo presupuesto** en vez de sumarse por
> afuera. Queda acotado **por construcción**, no por un clamp al final.
>
> **Medido sobre las 126 combinaciones de las tres perillas (decay × drip × tension): cero
> crecen**, y la peor razón es 0,5734. El RT60 va de 1,0 s en el mínimo del decay a 3,0 s en el
> tope — la perilla conserva su recorrido, que es lo que separa esto del arreglo trivial de
> bajar el feedback hasta que no explote.
>
> **El borde se predijo antes de medirlo y cayó exacto**: con el drip en 0, la ganancia cruza 1
> en `decay = (1/1,49 − 0,45) / 0,11 = 2,010`; medido, estable en 2,01 (0,952) e inestable en
> 2,05 (1,004). El borde del **drip**, en cambio, **discrepó** — el drip contribuye menos que su
> módulo porque lee a 7 y 9 ms contra los 17–181 ms de los taps, y esas fases no se alinean. Por
> eso lo que se acota es la **suma de módulos**: es cota superior a cualquier frecuencia, y una
> cota que depende de la frecuencia no es una cota. El arreglo es conservador a propósito.
>
> **El criterio 3 quedó sin objeto, y eso es un hallazgo, no un trámite: `SPRING_REVERB` nunca
> tuvo golden.** Los doce archivos capturados son los seis casos de filtro y EQ de la primera
> tanda de WD-2.2. Es coherente — **un efecto que diverge no es capturable**; ahora que es
> estable, sí lo es. Queda como tarea de WD-2.2, que ya declaraba pendientes "los golden por
> efecto del resto".
>
> **La exclusión de `SPRING_REVERB` en el barrido de Nyquist se fue con su motivo.** Una
> exclusión que sobrevive a la deuda que la justificaba es un punto ciego permanente.
>
> **Y el instrumento tenía un agujero que sólo apareció al arreglar el efecto.** La razón de
> crecimiento promediaba razones **locales** entre ventanas; cuando la cola decae hasta el
> silencio numérico todas valen cero, la razón queda indefinida y el veredicto salía "no
> medible" — que es justo lo que un efecto **sano** no debería recibir, y peor: el barrido de
> deuda nueva **saltea** lo no medible. Se pasó a medir punta a punta con piso de silencio.
>
> Campaña de mutación: 5 mutantes, 4 muertos y **uno sobrevivió** — acotar con un clamp al final
> escalando el total resultó ser un **diseño alternativo válido**, no un defecto: estable y
> monótono. Verificado con un probe aparte antes de tocar nada (mueve el RT60 de 2,50 a 3,50 s,
> factor 1,4, contra 1,00–3,00 del presupuesto repartido, factor 3,0). De ahí salió una
> afirmación nueva sobre el **rango útil** de la perilla, que es lo único que los distingue.
> Séptima vez en este programa que el defectuoso es el mutante y no el test.

---

## 7. Fase 4 — Puentes generados y modelo de error (C7)

### WD-4.1 — Generar los puentes desde la C API

**Problema.** Tres superficies mantenidas a mano sobre una C API de 253 funciones:
`AudioNativeBridge.kt` (3.229 LOC), `IosAudioBridge.kt` (1.375) e `IAudioNativeBridge.kt` (386).
`scripts/c-api-gap.py` existe precisamente porque driftean, y reporta: 280 entry points de JNI,
255 funciones de C API, **gap 86**, 63 funciones de C API inalcanzables desde JNI, USB en 0/36.

Tener la herramienta está bien. **Necesitarla es el hallazgo.** Dos bugs de producción ya
registrados en este repo son de esta clase exacta: el puente de iOS mapeando las dos variantes de
fade a `fade_time_ms = 0`, y iOS devolviendo `success` desde una `wma_*` que devuelve `void` y
había rechazado la llamada.

**Criterio de aceptación.**
1. Un generador (~300 LOC) produce las tres superficies desde el header de C.
2. `c-api-gap.py` reporta gap 0 para lo portable. El gap de USB queda declarado como
   Android-only en el propio generador, no como omisión.
3. El generador corre en `gate.sh` y falla si el código generado difiere del commiteado.

**Beneficio de segundo orden:** cualquier cambio futuro en la C API —incluida la Fase 7— cuesta
una vez. Es la razón de la restricción de orden #2 de §3.

**Esfuerzo** 1 sem · **Riesgo** bajo · **Depende de** —

---

### WD-4.2 — Ningún mutador `void`, y `BackendError` cruza la C API

**Problema.** Dos huecos del modelo de error:

1. La C API mezcla setters que devuelven `WmaResult` con setters que devuelven `void`, sin regla.
   `wma_set_routing_mode` es `void`. Un `void` no puede transportar un rechazo — es la clase de
   bug que ya causó que iOS devolviera `success` habiendo hecho nada. Se arregló la instancia; la
   clase sigue abierta.
2. `BackendError` (`UNDERRUN`, `OVERRUN`, `DEVICE_DISCONNECTED`, `TRANSFER_ERROR`) existe en C++ y
   no tiene equivalente en `WmaResult`. Un host no puede distinguir "tu dispositivo desapareció"
   de "error desconocido". Son justo los errores que un host tiene que manejar.

**Criterio de aceptación.**
1. Toda función que puede ser rechazada devuelve `WmaResult`. Las que genuinamente no pueden
   fallar (getters puros) devuelven su valor. **Cero mutadores `void`.** Es una auditoría mecánica
   de 253 funciones y cierra la clase de forma permanente.
2. `WmaResult` gana los códigos que faltan para cubrir `BackendError`.
3. El generador de WD-4.1 propaga el `Result<T>` correcto a las dos plataformas por construcción.

**Esfuerzo** 4 d · **Riesgo** bajo · **Depende de** WD-4.1

---

## 8. Fase 5 — Observabilidad (C8)

### WD-5.1 — `WmaDiagnostics` por polling

**Problema.** La librería reporta su salud a logcat. Un host no puede asumir que su usuario lee
logs, y todo lo que vale la pena reportar pasa en un thread que no puede loguear. Hoy no son
accesibles: xruns (se leen con `getXRunCount()` y se loguean), overruns, starvation de ring, NaN
scrubeados, tiempo de procesamiento del callback (**nunca se mide**), carga de CPU, frames
perdidos.

**Criterio de aceptación.**

```c
struct WmaDiagnostics {
    uint64_t callbacks;      uint64_t underruns;
    uint64_t overruns;       uint64_t nonFiniteSamplesScrubbed;
    uint64_t modeChanges;    uint64_t deviceChanges;
    float    lastBlockUsec;  float    peakBlockUsec;
    float    cpuLoadPercent;              // lastBlockUsec / blockDurationUsec
    int      reportedLatencyFrames;       // de WD-3.1
    int      currentSampleRate;  int currentBlockFrames;
};
WMA_API void wma_engine_get_diagnostics(const WmaEngine*, WmaDiagnostics* out);
WMA_API void wma_engine_reset_diagnostics(WmaEngine*);
```

Tres reglas lo hacen RT-safe: los contadores son atómicos `relaxed` incrementados en RT y **nunca
leídos ahí**; el timing usa un reloj monotónico leído dos veces por callback (~40 ns, práctica
estándar); el host **pollea** — el thread RT nunca empuja, nunca llama un callback, nunca toca
una cola que pueda bloquear.

El contador `nonFiniteSamplesScrubbed` es el consumidor de WD-1.1.4 y WD-3.3.2.

**Esfuerzo** 1 sem · **Riesgo** bajo · **Depende de** WD-1.1, WD-3.1

---

### WD-5.2 — Eventos asíncronos y recovery acotado

**Problema.** Dos cosas relacionadas:

1. `BackendErrorCallback` existe adentro de C++ (`IAudioBackend.h:70`) pero no hay
   `wma_engine_set_error_callback`. La pérdida de dispositivo la maneja `BackendManager` puertas
   adentro y el host se entera, si acaso, poleando `AudioState`.
2. `core/AudioEngine.cpp:2222–2238` spawnea un `std::thread` por cada error, con `join()` del
   anterior sobre el thread que entregó el error, una lambda que captura `this` y duerme 500 ms,
   y **sin límite de reintentos**. Si el motor se destruye en esa ventana, `start()` corre sobre
   un objeto muerto. Además `onBackendError` hace `mState.store(EngineState::Stopped)` directo
   (línea 2212), salteando la tabla de transiciones que existe justo para prevenir el bug
   documentado 1.900 líneas antes.

**Criterio de aceptación.**
1. Un callback de eventos registrable por la C API, despachado desde un worker —nunca desde RT—
   con un enum estable: dispositivo perdido, formato cambiado, interrupción, xrun sostenido.
2. Un único worker de recovery de vida larga con condition variable, política de reintentos
   acotada con backoff, y flag de shutdown chequeado después del sleep.
3. `onBackendError` pasa por `transitionToState()`.
4. Test: destruir el motor durante la ventana de recovery no crashea (ASan verde).

**Nota de diseño.** Bajo D1 el motor sigue auto-recuperándose, que es lo correcto para una app.
Si algún día se abre a terceros, lo correcto pasa a ser **no** auto-recuperar y dejar que el host
decida — queda anotado como disparador en §10.

**Esfuerzo** 1 sem · **Riesgo** medio · **Depende de** —

---

## 9. Fases 6 y 7

### WD-6.1 — Separar el artefacto de libusb (D3)

**Problema.** `LICENSE` dice MIT sin calificar. El binario publicado linkea libusb 1.0.27
**estáticamente**, que es LGPL-2.1. El `NOTICE` está bien escrito y de buena fe: reclama
cumplimiento del §6 porque el fuente de libusb está en el repo y el usuario puede relinkear
recompilando. Por qué eso es frágil:

- Las obligaciones del §6 corren hacia **quien recibe el binario**, no hacia quien tiene acceso
  al repo. El artefacto va a GitHub Packages; el repo fuente es privado.
- El §6(a) pide el fuente correspondiente completo **o** los object files linkeables, entregados
  con el binario o por oferta escrita. "Está en un repo que no podés ver" no satisface ninguno.
- El escáner de licencias de un consumidor lee MIT y lo aprueba. El binario que recibe lleva
  obligaciones LGPL. Ese es el modo de falla que produce incidentes de compliance.

Hoy el único consumidor es NoisyPad, privado, mismo dueño: la exposición real es casi cero. Se
arregla ahora porque es barato ahora (D3).

**Criterio de aceptación.**
1. `com.watermellonstudios:audio` (MIT, sin libusb) y `com.watermellonstudios:audio-usb`
   (LGPL-aware) se publican por separado.
2. Los builds de iOS y de host no linkean libusb — hoy lo arrastran sin usarlo.
3. `LICENSE` menciona explícitamente los componentes LGPL del artefacto `-usb`.
4. Un check de CI verifica que cada directorio bajo `thirdparty/` aparece en `NOTICE`.

**Esfuerzo** 3 d · **Riesgo** bajo · **Depende de** —

---

### WD-7.1 — `AudioBufferView` + `AudioFormat`, internos

**Problema.** `Effect::process(float* input, float* output, int numFrames)` lleva el frame count y
nada más. Canales, sample rate, interleaving y formato son invariantes sostenidas en comentarios
y forzadas en ningún lado. `numFrames * 2` aparece en doce lugares de `EffectChain.cpp`. `input`
es no-`const`, así que todo caller hace `const_cast` (`EffectChain.cpp:318`).

Peor: `AudioBuffer` direcciona el **mismo** `std::vector<float>` como planar
(`getWritePointer(channel)` → `data() + channel * mNumFrames`) y como interleaved
(`getInterleavedPointer()` → `data()`). Las dos vistas no pueden ser válidas a la vez y nada marca
cuál está vigente. `copyFromInterleaved` protege con `if (mNumChannels < 2) return;` y después
indexa `i * 2` — un buffer de 4 canales pasa la guarda y lee las muestras equivocadas.

**Por qué entra bajo D1.** Es el único hallazgo cuyo costo crece **con cada efecto y con cada
consumidor**. Hoy son 26 efectos y un consumidor. Es lo más barato que va a ser nunca. Se hace
como **tipo interno**: no se expone en la API pública, no se documenta como capacidad. El objetivo
no es habilitar mono/multicanal/WASM, es **dejar de foreclosarlos** y volver chequeables las
invariantes que hoy son comentarios.

**Criterio de aceptación.**
1. `AudioFormat { sampleRate, channels, layout, sampleFmt }` y
   `AudioBufferView { channels, numChannels, numFrames, strideSamples, format }`, no-owning.
2. Aserciones en build de debug sobre **cada** invariante que hoy es comentario — incluida la
   regla de aliasing de `EffectChain.h:361–366`, que hoy vive como prosa en un método privado.
3. `Effect::process` toma `const` a la entrada. Se borra el `const_cast`. Los efectos que
   necesitan in-place lo declaran.
4. Migración incremental detrás de un adapter: los 26 efectos siguen funcionando durante la
   transición. Los golden de WD-2.2 quedan verdes en cada paso.
5. `AudioBuffer` deja de ofrecer las dos vistas simultáneas.

**Esfuerzo** 3 sem (con la Fase 4 hecha; 5 sin ella) · **Riesgo** medio · **Depende de** WD-2.2, WD-4.1

---

## 10. Lo que queda afuera, y qué lo reabre

Diferir no es descartar. Cada ítem lleva el disparador que lo vuelve a poner en la mesa.

| Diferido | Hallazgo | Disparador |
|---|---|---|
| Split `:wma-instrument` / API pública de terceros | R9 | **Se compromete el plugin de DAW** (D1-bis). Un host es un consumidor que dicta la API, no que acepta la tuya |
| BCV + `explicitApi()` + api dump | R7 | **El mismo disparador**, y con la misma advertencia: hay que hacerlo *antes* del segundo consumidor, no después |
| Documentación de usuario (los 9 documentos) | R18 | Ídem. **Excepción hecha ahora:** corregir el README, que afirma que la librería es sólo Android |
| Refactor del god object `AudioEngine` | R22 | Un cambio de la Fase 3 o 7 resulta impracticable por el acoplamiento. Es un síntoma medible, no una opinión |
| Grafo de audio / `Processor` multi-entrada | §16 | Se necesita un resampler como etapa, AEC, o una topología dinámica en runtime. **El `AudioGraph` anterior se borró por inalcanzable — no reconstruirlo por teoría** |
| MIDI in (eventos con timestamp de muestra) | nuevo | Se compromete el plugin. **Hoy no existe nada**: `midiNote` es sólo un número para SoundFont, no hay entrada de eventos ni cola ni timestamps. Un plugin sin MIDI in es un procesador de audio, no un instrumento |
| Automatización de parámetros con offset de muestra | nuevo | Ídem. Hoy los parámetros son atómicos sin tiempo: el cambio se aplica al bloque entero, que en automatización es audible |
| Serialización de estado versionada | nuevo | Ídem. Hay presets internos, no un blob que el host guarde con el proyecto |
| Streaming de audio por red (teléfono → PC) | nuevo | **Descartado, no diferido.** 20–50 ms con jitter de WiFi y dos dominios de reloj. El concepto se cubre con WD-10.1 a 1/5 del costo |
| ~~Backend de macOS~~ | §7 | ✅ **DISPARADO** por D1-bis — NoisyPad desktop. Pasa a ser WD-9.1 |
| Builds reproducibles + SBOM | R25 | Distribución a terceros, o requisito de diligencia |
| Path Swift verificado (sample app en CI) | §26 | Un consumidor iOS nativo que no sea KMP. Hoy el XCFramework **no tiene consumidores** y sus pasos de CI no corren en PRs |
| No auto-recuperar y dejar decidir al host | WD-5.2 | Apertura a terceros. Para una app propia, auto-recuperar es lo correcto |

---

## 11. Riesgos del programa

1. **Que este documento envejezca como el de KMP.** `docs/kmp/kmp_requirements.md` tiene 3.300+
   líneas, está stale desde el 30/07, y tiene filas que **contradicen sus propias notas de
   cierre**. La contramedida acá es estructural: este documento **no lleva tabla de estado por
   ítem**. El estado vive en los tests y en el gate. Un WD está cerrado cuando su criterio de
   aceptación es un test verde en `gate.sh`, no cuando una fila dice ✅.

2. **Que las referencias `archivo:línea` envejezcan.** Ya pasó en el doc de KMP. Todas las
   referencias de acá se escribieron contra `c9f3ca9`. **Buscar por nombre de símbolo, no por
   número de línea.**

3. **Que el baseline golden se tome en el momento equivocado.** Es la restricción de orden #1 y es
   silenciosa: si se captura antes de WD-1.2, todos los golden quedan inválidos y el error se
   descubre cuando la Fase 3 falla por razones que no son de la Fase 3.

4. **Que la Fase 3 cambie el sonido sin que nadie lo note.** WD-3.3 cambia el sonido **a
   propósito**. La contramedida es que la re-captura de golden sea una tarea explícita con diff
   revisado, no un `--update-golden` que alguien corre para poner el CI en verde.

5. **Que no haya hardware.** El repo ya lo documenta: hay AVD y simulador de iOS, no hay iPhone ni
   Android físico, el emulador no tiene salida de audio real, y no hay USB. **Nada de la Fase 1 a
   la 7 necesita hardware para ser correcto** — es una propiedad deliberada del recorte. G2 mide
   el beneficio, no la corrección.

6. **Que WD-1.2 se malinterprete como optimización.** Es un cambio de modo de punto flotante y
   cambia resultados. Tratarlo como "una mejora de performance" y mergearlo sin re-capturar el
   baseline rompe la Fase 2 en silencio.

---

## 12. Resumen de esfuerzo

| Fase | Items | Esfuerzo | Necesita hardware |
|---|---|---|---|
| 1 — Thread RT | WD-1.1 … 1.5 | ~2 sem | no |
| G2 — Device | — | 1 sesión | **sí** |
| 2 — Verificabilidad | WD-2.1 … 2.4 | ~6 sem | no |
| 3 — Contrato de `Effect` | WD-3.1 … 3.5 | ~2,5 sem | no |
| 4 — Puentes y errores | WD-4.1 … 4.2 | ~1,5 sem | no |
| 5 — Observabilidad | WD-5.1 … 5.2 | ~2 sem | no |
| 6 — Distribución | WD-6.1 | 3 d | no |
| 7 — `AudioBufferView` | WD-7.1 | ~3 sem | no |
| | | **~17,5 sem** | |

Las fases 4, 5 y 6 son paralelizables entre sí y con la 2. El camino crítico real es
**1 → 2 → 3 → 7**, unas 13,5 semanas.

**Si hay que recortar:** las fases 1, 2 y 3 son el núcleo — arreglan bugs vivos y hacen que el
resto sea demostrable. La 6 son tres días y cierra un tema legal. La 7 es la única cuyo costo
crece si se pospone. Las fases 4 y 5 son las que se pueden diferir sin que nada empeore.

---

## 13. Vectores de producto (D1-bis)

Las fases 1–7 arreglan el motor. Estas tres lo convierten en producto, y las tres dan valor
**sin tocar el modelo de buffer** — que es exactamente lo que las hace defendibles bajo un
criterio de costo/beneficio.

---

### WD-8.1 — Que la latencia que reportás sea verdad

**Problema.** Para vender "latencia profesional" el número tiene que ser cierto, y hoy es falso
por construcción. `IAudioBackend::getRoundTripLatencyMs()` devuelve `input + output`: omite el
lookahead limiter de 5 ms, los rings de captura, el `DriftResampler` y el pre-roll del looper.

Peor: hay **dos latencias de salida distintas y ninguna se reporta**. `processOutput()` incluye
el `LookaheadLimiter` (5 ms); el fast-path de USB usa `processOutputLightweight()`, que lo
saltea. El mismo motor tiene dos números según por qué rama entró el bloque.

**Lo que ya tenés y es bueno.** `RoundTripMeasurer` mide latencia analógica real OUT→cable→IN
con chirps Hann y correlación cruzada, en dos planos estrictamente separados, y es
backend-agnostic. Es infraestructura de medición seria y no hay que rehacerla — hay que
*conectarla* a un presupuesto declarado.

**Criterio de aceptación.**
1. `wma_engine_get_latency_report()` devuelve el desglose real: device in, ring de captura,
   bloque, latencia algorítmica de la cadena (de WD-3.1), protección de salida, device out.
2. **El limiter de salida es opcional.** Para un presupuesto de 10 ms de guitarra, 5 ms de
   lookahead es la mitad. Que esté siempre puesto es una decisión que hoy nadie puede revertir.
3. El número declarado se valida contra el medido por `RoundTripMeasurer` en el lazo físico, y
   la discrepancia entra en el reporte.

**Depende de** WD-3.1 (sin latencia por efecto no hay suma que reportar) · **Esfuerzo** ~2 sem

---

### WD-9.1 — Backend de macOS y enumeración de dispositivos

**Problema.** `CoreAudioBackend` ya compila para Apple; lo específico de iOS es `AVAudioSession`.
Lo que no existe en ninguna plataforma es **enumerar dispositivos**: en móvil no hace falta
porque hay uno solo, en desktop es la primera pantalla que ve el usuario.

**Criterio de aceptación.** Backend de macOS sobre el mismo `IAudioBackend`; enumeración de
dispositivos de entrada y salida en la C API; el motor arranca contra un device elegido por el
host y no contra "el default".

> **Es además la prueba más barata de que el seam de plataforma aguanta**, y ese seam es lo mejor
> que tiene esta arquitectura. Si macOS cuesta más de dos semanas, el diagnóstico de la auditoría
> estaba mal y conviene saberlo antes de Windows.

**Riesgo aparte para Windows:** MSVC **nunca** compiló este código. Esperar GCC/Clang-ismos.

**Esfuerzo** ~2 sem (macOS) · Windows y Linux quedan fuera de este WD

---

### WD-10.1 — El teléfono como superficie de control

**Problema, y por qué esta forma y no la otra.** El concepto es "conectá el teléfono a la PC sin
cable y grabá en vivo tocando con NoisyPad". Hay dos formas y sólo una cierra:

| | Qué viaja por WiFi | Latencia realista | Costo |
|---|---|---|---|
| Audio en red | el audio | **20–50 ms**, más drift entre dos relojes y buffer adaptativo | un producto aparte |
| **Superficie de control** | toques, XY, acordes | **10–20 ms de control**, audio en un solo dominio de reloj | ~1 sem |

Con 20–50 ms no se toca en vivo: es el doble del umbral donde un instrumentista siente el
retardo. La segunda forma da el mismo concepto con latencia de instrumento real.

**Y ya está casi hecho.** La C API son 253 funciones que ya son un control remoto del motor:
`wma_set_xy`, `wma_trigger_chord`, `wma_effect_set_param`. Falta el transporte, no la superficie.

**Criterio de aceptación.**
1. Transporte OSC/UDP sobre la C API, con descubrimiento en la LAN.
2. **El transporte no entra en el thread de audio.** Los mensajes se aplican desde el thread de
   control, igual que hoy hace el JNI. Una latencia de red variable no puede transformarse en
   jitter del callback.
3. Reconexión sin cortar el audio: perder el teléfono deja el motor sonando, no lo mata.

**Depende de** WD-9.1 (sin desktop no hay a qué conectarse) · **Esfuerzo** ~1 sem

---

## 14. El orden, bajo D1-bis

```
  ya    Fase 1 — thread RT ................... CERRADA salvo WD-1.4 (post-G2)

   0    WD-2.1  motor sin device .............. 1 sem   ← 3 consumidores, 1 mecanismo
   0    Fase 2  verificabilidad ............... 5 sem
   1    WD-3.1  latencia declarada ............ 2 sem   ← guitar mode Y plugin
   2    WD-8.1  presupuesto de latencia real .. 2 sem   ← PRODUCTO
   3    WD-9.1  backend macOS + devices ....... 2 sem   ← PRODUCTO
   5    WD-10.1 teléfono como control ......... 1 sem   ← PRODUCTO
  ---
   4    Fase 7  AudioBufferView + planar ...... 5 sem   ← EN PARALELO desde el paso 1
```

**Los pasos 0–3 y 5 dan producto en ~13 semanas sin tocar el modelo de buffer.** El paso 4 es el
único largo, es el único que se encarece cada mes, y va en paralelo justamente por eso.

**Lo que NO está en esta lista y es deliberado:** MIDI in, automatización con offset de muestra,
serialización de estado versionada, el split `:wma-instrument`, BCV y el wrapper CLAP/VST3. Todos
tienen el mismo disparador ahora: **se compromete el plugin**. Ver §10.
