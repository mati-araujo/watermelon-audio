---
title: "Aviso a NoisyPad — bump a 2.29.0"
type: reference
status: draft
created: 2026-12-18
---

# Aviso a NoisyPad — 2.28.x → 2.29.0

**watermelon-audio → NoisyPad.** 2.29.0 trae **REQ-065** (el looper graba lo que entra por el micrófono).

> **Borrador: sólo la parte de S1 («el render»).** Las etapas siguientes de REQ-065 agregan su sección
> a este mismo archivo (§2.2 en adelante); lo de §3 y §4 (seguridad, verificación) se completa al
> cerrar el REQ. Nada de esto está publicado ni enviado.

## 1 · Antes de subir: requisitos de consumo

Sin cambios de S1: no hay requisitos de consumo nuevos, ni cambios de API.

## 2 · Cambios de contrato (lo que conviene revisar)

### 2.1 S1 — el render del modo guitarra y de la entrada

Los niveles son **medidos en host** (render offline del motor completo, cadena de efectos vacía,
master 1,0, compuerta apagada, seno de 1013 Hz a −40 dBFS de pico, RMS en régimen). La referencia es
la entrada después de la ganancia, y el «antes» es master `96ad6361`.

#### D6 — `INPUT_FX` en Android ya no sale mudo
En el modo guitarra (`INPUT_FX`, entrada por Oboe) el ring de monitoreo se leía **dos veces por
bloque**: la segunda lectura lo encontraba vacío y la mayoría de los bloques salían mudos o cortados.
Ahora se lee una sola vez. En el host, con el volumen en 1,0, un bloque de master sale a RMS 1,2e-5
(silencio del motor); hoy sale a la entrada.

#### D5 / D27 — con el instrumento apagado, el motor sigue corriendo
Con el instrumento apagado los loops ya no se congelan ni enmudecen, y el transport avanza. Las colas
de reverb y delay **decaen** en vez de quedar congeladas, y no se corta el audio de las pistas.

#### D17 — la cadena de `INPUT_FX` recibe la entrada a ganancia de entrada
Antes, el volumen de monitoreo se aplicaba **al ring**, o sea **antes** de la cadena de efectos. Ahora
la cadena recibe la entrada a ganancia de entrada, y el volumen de monitoreo pasa a ser un **fader
después de la cadena**. Vale también en `MIX` al sumar el mic, y con el motor parado.

| Qué | Antes | Ahora | Δ |
|---|---|---|---|
| Nivel que recibe la cadena (Oboe, volumen de monitoreo por defecto 0,7, ganancia 0 dB), respecto de la entrada después de la ganancia | −3,1 dB (4,951e-3 sobre 7,073e-3) | 0,0 dB (7,073e-3) | **+3,1 dB** |
| Nivel a la salida con la cadena vacía, volumen 0,7 | −3,1 dB | −3,1 dB (4,946e-3 contra 7,066e-3 a volumen 1,0) | 0 |

Con la cadena vacía el oyente no nota nada: el fader reproduce el −3,1 dB. **Lo que cambia es el
sonido de los efectos no lineales** (distorsión, compresor, amp): reciben 3,1 dB más de señal con el
mismo ajuste. El default de `mMonitoringVolume` es 0,7 (confirmado en `InputNode.h`). **Si quieren el
sonido de antes, bajen la ganancia de entrada 3,1 dB.**

Medido por el ring de monitoreo (lo que lee la cadena), no por la salida: en master la salida de
`INPUT_FX` por Oboe es la del D6 (silencio), así que la salida no sirve de «antes».

#### D18 — USB / iOS: la entrada por callback pasa por el DSP de entrada
En el camino de entrada por callback (USB, iOS), la entrada llegaba **cruda** a la cadena: la ganancia
de entrada, el bloqueo de DC y la compuerta no actuaban. Ahora actúan, igual que en Oboe.

| Qué | Antes | Ahora | Δ |
|---|---|---|---|
| Nivel que recibe la cadena con el default de ganancia del motor (+12 dB, confirmado en `InputNode.h`) | 7,065e-3 (la entrada cruda, 0 dB) | 2,813e-2 | **+12,0 dB** |
| Nivel a la salida con la cadena vacía (fader 0,7) | 7,065e-3 | 1,969e-2 | +8,9 dB |
| Misma escena con la ganancia en 0 dB y el fader en 1,0 | 7,065e-3 | 7,067e-3 | 0 dB |

**Tres cambios más en ese camino:**
- En USB/iOS, con el oscilador apagado y el **monitoreo apagado**, el micrófono **deja de sonar**
  (antes sonaba por la cadena): `INPUT_FX` suena con el monitoreo encendido, como en Oboe. El medidor y
  el afinador siguen recibiendo la entrada.
- El **afinador ahora recibe señal** en `INPUT_FX` por callback: antes no le llegaba nada. En `MIX` por
  callback ya la recibía.
- Android con LIBUSB y `wma_input_start` (el stream propio del nodo corriendo a la vez que el backend
  entrega la entrada): **la entrada del callback manda** y el bloque del stream propio se descarta (no
  escribe ni el DSP de entrada ni los rings). Vale para `INPUT_FX` y para `MIX`. Es el flujo Guitar FX
  con un DAC USB: suena la guitarra del DAC, no la entrada por defecto de Oboe. El micrófono interno ya
  no se mezcla con nada, así que no hay un cambio audible negativo que contar.

**Les pedimos:** que NoisyPad pase su default de ganancia de entrada a **0 dB en USB/iOS, en el mismo
bump**. Con 0 dB y el volumen de monitoreo en 1,0 el camino por callback queda como hoy. **El default
del motor (+12 dB) no cambia.**

#### D22 — dónde queda el fader y qué ve cada cosa
- El **modulador del vocoder** recibe la entrada **sin** el fader de monitoreo.
- En `INPUT_FX`, una pista del looper con ruteo **pre-cadena** sale de la misma cadena que la entrada
  en vivo y pasa por el fader: con el volumen de monitoreo en 0 **no se oye**. Una pista
  **post-cadena** no pasa por el fader: suena igual con cualquier volumen.
- La toma que graba el looper es el bus **antes** del fader: no lleva el volumen de monitoreo.
- Motor parado con el monitoreo encendido: el volumen 0,0 saca cero.

#### Lo que no cambia
En el camino por callback en `INPUT_FX`, la pausa sigue silenciando los loops como hoy, y el volumen
del instrumento (`synthVolume`) no aplica. En `CHAOS_PAD` y `MIX` con entrada por callback la pausa
no silencia los loops, como hoy.

### 2.2 Etapas siguientes de REQ-065
_Pendiente: cada etapa agrega acá su sección (S2 en adelante)._

## 3 · Seguridad
_Pendiente: se completa al cerrar el REQ._

## 4 · Cómo lo verificamos
- **S1 (host):** 37 casos `InputBus*` (`test_input_bus.cpp`), más la suite de host completa
  en verde, y `InputBus*` limpio bajo TSan. Cada guarda de la tabla de Mutación tiene un mutante que
  pone un test en rojo.
- Los niveles de §2.1 salen de un arnés offline que corre master y la rama con la misma escena; el
  arnés no está en el repo.
- _Pendiente:_ device (g42) y lo de las etapas siguientes.
