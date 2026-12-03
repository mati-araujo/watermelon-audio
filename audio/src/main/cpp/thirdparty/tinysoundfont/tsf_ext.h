#pragma once

// Minimal extension accessors for TinySoundFont.
//
// The public tsf API only lets you map (bank, program) -> preset index
// (tsf_get_presetindex). We need the reverse — the SF2 bank and GM program of a
// given preset index — to classify instruments correctly (bank 128 = percussion
// kit, regardless of the preset's often-ambiguous name). These are implemented
// in tsf_impl.cpp, the single TU where the full `struct tsf` is visible under
// TSF_IMPLEMENTATION.

#include <stddef.h>

struct tsf;

#ifdef __cplusplus
extern "C" {
#endif

// SF2 bank of preset [preset_index] (0 = melodic banks, 128 = GM percussion),
// or -1 when the font/index is invalid.
int tsf_get_preset_bank(const tsf* f, int preset_index);

// GM program number (0-127) of preset [preset_index], or -1 when invalid.
int tsf_get_preset_number(const tsf* f, int preset_index);

// MIDI key range actually declared by preset [preset_index]: the min of `lokey`
// and the max of `hikey` across its regions. Writes *out_lo / *out_hi and returns
// 1 on success; returns 0 — touching neither out-param — when the font or the
// index is invalid, or when the preset declares no regions at all.
//
// This is the datum SoundFontManager used to GUESS from the preset name. Its old
// comment said probing regions "requires private struct access that isn't
// reachable from this translation unit" — true of that TU, and never a blocker:
// THIS is that translation unit, and it is where the bank/program accessors above
// already live for the very same reason.
int tsf_get_preset_key_range(const tsf* f, int preset_index, int* out_lo, int* out_hi);

// ---- MINI-027: los generadores de filtro de una region, para MEDIR --------------
//
// Cuantas regiones del font que se shippea tienen filtro dinamico (mod env o mod LFO
// al corte) es el numero que dice cuanto pesaba el limite de S2, y un numero que se
// afirma se mide del arbol, no se escribe (REQ-021). Thread de control, solo lectura.
// Devuelve 1 y escribe los tres, o 0 sin tocar nada si el preset o la region no existen.
int tsf_ext_preset_region_count(const tsf* f, int presetIndex);
int tsf_ext_region_filter(const tsf* f, int presetIndex, int regionIndex, int* initialFilterFc,
                          int* modEnvToFilterFc, int* modLfoToFilterFc);

// ---- REQ-048 S1: el PCM decodificado de una region, para MEDIR -----------------
//
// AC-048.4 pide que cambiar el decoder de SF3 (stb_vorbis) no cambie las muestras de los
// fonts legitimos, o que la diferencia se mida. Eso se afirma sobre lo que tsf deja en
// `fontSamples` despues de `tsf_load_*`, no sobre un render (que mezcla envolventes y filtro).
// Thread de control, solo lectura. Devuelve 1 y escribe los cinco (los indices son en
// muestras dentro de `*samples`), o 0 sin tocar nada si el preset o la region no existen.
int tsf_ext_region_samples(const tsf* f, int presetIndex, int regionIndex, const float** samples,
                           unsigned int* offset, unsigned int* end, unsigned int* loopStart,
                           unsigned int* loopEnd);

// ---- REQ-039 S2: las voces que un note-on acaba de arrancar --------------------
//
// `tsf_note_on` calcula por voz la ganancia de velocity (`tsf.h:1619`, cableada
// como 20·log10(vel)) y el corte del filtro (de `region->initialFilterFc`, fijo).
// SF2 §8.4 dice que las dos vienen de MODULADORES, y tsf los descarta al cargar.
// Esta extension NO parchea tsf.h: deja que note_on haga lo suyo y despues expone
// las voces recien creadas para que el motor REEMPLACE esos dos valores por los
// modulados. Todo corre en el thread de audio: sin alocar, sin lock, sin log.
//
// El region index es el que `tsf_load_presets` numera dentro del preset — el mismo
// que reconstruye SoundFontModulatorReader —, asi que la tabla de moduladores y
// la voz hablan del mismo `tsf_region`.

typedef struct tsf_ext_started_voice {
    int voiceIndex;   // indice en f->voices, para las dos escrituras de abajo
    int presetIndex;  // preset YA ordenado por (bank, program)
    int regionIndex;  // orden de la region dentro del preset
    int initialFilterFc;  // el corte de la region en cents absolutos (13500 = 19 912 Hz, el
                          // maximo del generador; desde REQ-041 S1 se clampea a 0,45·sr y el
                          // filtro no se apaga): la base sobre la que un modulador SUMA
    int initialFilterQ;   // MINI-027: el Q de la region en centibeles (0..960), misma base
    int modEnvToFilterFc; // MINI-027: cuanto mod env entra al filtro en la region, en cents
    float reverbSend;     // REQ-040: los sends de la region (gens 16/15 ya sumados preset +
    float chorusSend;     //          instrumento), en 0..1
    double pitchTimecents;  // el pitch RESUELTO de la voz al arrancar, en cents absolutos
                            // (tecla * 100 con keytrack 100 y sin offsets): raiz + keytrack +
                            // coarse + fine + pitchCorrection (MINI-025), mas el tuning del
                            // canal. Solo lectura: es lo que `tsf_voice_calcpitchratio` dejo
} tsf_ext_started_voice;

// Las voces que arranco el ULTIMO tsf_note_on / tsf_channel_note_on: comparten el
// `playIndex` mas reciente. Escribe hasta `max` entradas y devuelve cuantas hay
// (puede ser mas que `max`; el llamador decide si le alcanza). RT-safe.
int tsf_ext_voices_started_by_last_note_on(const tsf* f, tsf_ext_started_voice* out, int max);

// Reemplaza el termino de velocity que tsf.h:1619 resto (`gainToDecibels(1/vel)`)
// por `attenuationDB`, la atenuacion MODULADA (SF2 §8.4.1 y lo que el archivo
// declare). `vel` es el MISMO float 0..1 que se le paso a note_on: se deshace con
// la misma aritmetica con la que se hizo. Reemplaza, no suma: sumar daria la curva
// del archivo MAS la cableada. RT-safe.
void tsf_ext_voice_replace_velocity_gain(tsf* f, int voiceIndex, float vel, float attenuationDB);

// Re-setupea el low-pass de la voz con un corte en cents absolutos, reproduciendo
// el setup de note_on. RT-safe. Desde REQ-041 S1 el corte se clampea adentro a
// [5 Hz, 0,45·sr] y el filtro no se apaga: 13500 c (19 912 Hz) ya no es "abierto",
// es 0,45·sr a 44,1 kHz (-3,01 dB ahi), como en FluidSynth 2.6.0.
//
// Hasta MINI-027 esto tenia un LIMITE DECLARADO: si la region tenia `modLfoToFilterFc`
// o `modEnvToFilterFc`, `tsf_voice_render` recalculaba el corte cada bloque desde
// `region->initialFilterFc` y pisaba esto en el primer bloque. Medido sobre GeneralUser
// (2026-09-15): 3380 de 12311 regiones, en 111 presets, con el velocity -> filtro
// INERTE (166 zonas de instrumento en 24 instrumentos). Desde MINI-027 el corte es un
// campo POR VOZ (`tsf_voice::initialFilterFc`), esto lo escribe y el render lo lee:
// sobrevive al bloque dinamico.
void tsf_ext_voice_set_filter_cutoff(tsf* f, int voiceIndex, float cutoffCents);

// ---- MINI-027: los ocho destinos de note-on que REQ-039 S2 dejo fuera ------------
//
// Cada uno REEMPLAZA por voz lo que tsf_note_on copio de la region, con el valor ya
// modulado (generador + lo que la tabla resolvio para esta tecla y velocity). Todo RT:
// aritmetica sobre la voz, sin alocar, sin lock, sin log. Se llaman DESPUES de
// tsf_channel_note_on y ANTES del primer render de la voz.

// Cuanto mod env entra al filtro, en cents (SF2 §8.1.2 #11), por voz. Con != 0 el
// render trata a la voz como de filtro dinamico aunque la region no lo declare.
void tsf_ext_voice_set_mod_env_to_filter(tsf* f, int voiceIndex, float cents);

// El Q del low-pass en centibeles (#9), por voz. Re-setupea el filtro con el corte que
// la voz tiene (el de la region o el que set_filter_cutoff dejo).
void tsf_ext_voice_set_filter_q(tsf* f, int voiceIndex, float qCentibels);

// Desplaza las tres duraciones de una envolvente por voz en TIMECENTS (#26/#34/#36/#38:
// el modulador SUMA timecents al generador, o sea MULTIPLICA la duracion por
// 2^(tc/1200)). `isAmpEnv` elige volumen (1) o modulacion (0). Un segmento que tsf
// habia fijado en 0 s (generador < -11950 tc, "instantaneo") parte de 2^(-12000/1200) =
// 0,98 ms si el desplazamiento es positivo, que es lo que el spec da para
// -12000 + tc. Reinicia la envolvente desde el principio: la voz todavia no rindio
// ninguna muestra, asi que es exactamente lo que note_on habria hecho con el
// generador ya sumado.
void tsf_ext_voice_offset_envelope(tsf* f, int voiceIndex, int isAmpEnv, float attackTc,
                                   float decayTc, float releaseTc);

// Corre el punto de arranque del sample `samples` muestras (#0, startAddrsOffset) desde
// donde note_on lo dejo (el offset de la region), sin salirse del sample.
void tsf_ext_voice_add_start_offset(tsf* f, int voiceIndex, float samples);

// REQ-040 S3: los sends de la voz, en 0..1 (region + moduladores resueltos al disparar, ya
// sumados por el llamador; se saturan a 0..1 como el generador). Los lee el render por voz.
void tsf_ext_voice_set_sends(tsf* f, int voiceIndex, float reverbSend, float chorusSend);

// Suma `pan` (-0.5..0.5, la misma escala que `region->pan`: 0,1 % = 0.001) al paneo de la
// voz y recalcula los dos factores con la ley de note_on / setup_voice (raiz cuadrada,
// saturando en los extremos). Tiene en cuenta el panOffset del canal si hay canales.
void tsf_ext_voice_add_pan(tsf* f, int voiceIndex, float pan);

// ---- REQ-041 S1: la sonda del render NEUTRAL, para tests --------------------------
//
// Apaga el low-pass de la voz: la voz rinde el sample tal cual, sin filtro y sin el
// termino de nivel 1/sqrt(q) que el filtro aporta (SF2 p. 59). Produccion NUNCA lo llama:
// desde S1 el filtro corre siempre (a rates bajos es el anti-alias, como en FluidSynth
// 2.6.0), y la unica forma de afirmar "+1,505 dB relativo al render con el filtro
// neutralizado" (AC-041.1) es tener ese render. Un biquad de esta forma no admite una
// identidad por coeficientes (tsf reutiliza a0 como a2), asi que se apaga, no se anula.
// Se llama DESPUES del note-on y ANTES del primer render de la voz. RT-safe.
void tsf_ext_voice_bypass_lowpass(tsf* f, int voiceIndex);

// ---- REQ-048 S5, D9: lo que queda del techo de la carga (interno, no es API publica) --------------
//
// T (640 MiB, constante del fork) menos los bytes que el tsf cargado deja residentes (muestras, presets, regiones). Es el
// presupuesto de memoria de lo que el motor arma sobre el mismo font (el lector y la tabla de moduladores). 0 si ya no queda.
size_t tsf_ext_load_headroom(const tsf* f);

// ---- REQ-048 S3: las sondas de los tests y del fuzzer -----------------------------
//
// Solo existen con WMA_TSF_TEST_PROBES, que definen el CMake de la suite de host y el del
// fuzzer (tests/fuzz), nunca el producto. Las dos primeras cuentan lo que una carga le pide al
// heap (tsf y stb_vorbis), para afirmar con un contador determinista que un header hostil no
// puede hacer pedir gigabytes (D1).
#ifdef WMA_TSF_TEST_PROBES
void tsf_ext_probe_reset(void);
// El pedido de memoria mas grande desde el ultimo reset.
size_t tsf_ext_probe_largest_request(void);
// Cuantas veces stb_vorbis fue al heap por su cuenta desde el ultimo reset: con el buffer
// acotado, ninguna.
size_t tsf_ext_probe_stb_heap_requests(void);
// Cuantos buffers del decoder (TSF_MALLOC de TSF_VORBIS_BUFFER_SIZE) pidio tsf desde el ultimo
// reset: uno por carga, lo reusan todos los Ogg del font.
size_t tsf_ext_probe_decoder_buffers(void);
// Cuantos Ogg abrio tsf (`stb_vorbis_open_memory`) desde el ultimo reset.
size_t tsf_ext_probe_ogg_opens(void);
// La suma de los bytes de los rangos Ogg que tsf abrio desde el ultimo reset (D15).
size_t tsf_ext_probe_ogg_open_bytes(void);
// Los pasos del orden de los presets de `tsf_load_presets` desde el ultimo reset (D14): las comparaciones
// del sort. Para afirmar con un contador determinista que no es cuadratico.
size_t tsf_ext_probe_order_steps(void);
// MINI-063 (D4): el trabajo de `tsf_note_on` desde el ultimo reset. `regions` = cuantos `tsf_region` se tocaron;
// `voices` = cuantas voces se recorrieron (la busqueda de una libre, el grupo exclusivo, el robo). Pasos contados,
// nunca un tiempo (REQ-002).
size_t tsf_ext_probe_note_on_regions(void);
size_t tsf_ext_probe_note_on_voices(void);
// La tecla y la velocity mas bajas que la region acepta, para disparar cada region una vez
// (D10). Devuelve 1 y escribe las dos, o 0 sin tocar nada si el preset o la region no existen.
int tsf_ext_region_lokey_lovel(const tsf* f, int presetIndex, int regionIndex, int* lokey,
                               int* lovel);

// ---- REQ-048 S4: las reservas de tsf (TSF_MALLOC / TSF_REALLOC / TSF_FREE), para los tests --------
//
// Las reservas de tsf (no las de stb_vorbis) pasan por un allocator que lleva su tamaño en el bloque:
// cuenta las vivas, rellena lo que reserva con 0xAA, y falla en la k-esima.
//
// Reservas vivas ahora (malloc y realloc de NULL suman, free resta). Un test compara contra el valor
// de antes de cargar: no asume que la suite entera no filtra.
long tsf_ext_probe_live_allocations(void);
// Con `on` != 0, todo lo reservado desde ahora (y lo que un realloc agrega) se rellena con 0xAA, para
// ver lo que tsf NO escribio: un bloque sin inicializar conserva el patron.
void tsf_ext_probe_fill_allocations(int on);
// Hace fallar (devuelve NULL, como una falta de memoria) la k-esima reserva desde esta llamada, malloc
// y realloc por igual; k = 0 lo apaga. Reinicia el contador de reservas y `failure_fired`. Un realloc que
// falla deja vivo el bloque original, como el de libc.
void tsf_ext_probe_fail_at_reservation(size_t k);
// 1 si la reserva k fallo (o sea que la carga llego a pedirla); 0 si la carga termino antes de pedir k.
int tsf_ext_probe_failure_fired(void);
// Cuantas reservas (malloc y realloc) pidio tsf desde el ultimo `fail_at_reservation` / `reset`.
size_t tsf_ext_probe_reservations(void);
// El tamaño con que se reservo el bloque (NULL = 0). Solo vale para un puntero que dio tsf.
size_t tsf_ext_probe_block_bytes(const void* block);
// 1 si la region ocupa un bloque que conserva el patron 0xAA entero (nadie la escribio), 0 si no, -1 si
// el preset o la region no existen.
int tsf_ext_probe_region_is_unwritten(const tsf* f, int presetIndex, int regionIndex);
// El skip del stream de memoria de tsf (`tsf_stream_memory_skip`) sobre un buffer de `total` bytes ya
// leido hasta `pos`: devuelve 1 si lo acepta y 0 si lo rechaza, y escribe la posicion que queda. Es el
// unico camino al desborde de `pos + count`, que `tsf_load_memory` tapa acotando el RIFF al buffer.
int tsf_ext_probe_memory_skip(unsigned int total, unsigned int pos, unsigned int count,
                              unsigned int* posAfter);

// ---- REQ-048 S5: el techo de la carga (T) y su pico, para los tests ---------------------------------
//
// Bytes vivos que pidio tsf (TSF_MALLOC / TSF_REALLOC menos TSF_FREE; un realloc cuenta como reemplazo:
// vivos - viejo + nuevo) y el mayor valor que alcanzaron desde el ultimo `reset`. Sin el header de la sonda.
size_t tsf_ext_probe_live_bytes(void);
size_t tsf_ext_probe_peak_live_bytes(void);
// Cambia el techo T de la carga (`bytes` = 0 vuelve al de produccion). Un test lo baja para no pedir 640 MiB.
// Persiste entre cargas: quien lo cambia lo restaura.
void tsf_ext_probe_set_load_ceiling(size_t bytes);
// Cambia el factor de D15 (los bytes de Ogg abiertos <= factor x `smpl`; `factor` = 0 vuelve al de produccion, 4). Un test de OTRO limite
// (los floats de D2: 64 por byte de `smpl`, que un Ogg legitimo, de ~2 floats por byte, no alcanza abriendo 4 x smpl) lo sube para
// aislarlo. Persiste entre cargas: quien lo cambia lo restaura.
void tsf_ext_probe_set_ogg_open_factor(size_t factor);
// El techo que la carga aplica ahora: el de la sonda si no es 0, y si no el de produccion (640 MiB).
size_t tsf_ext_probe_load_ceiling(void);
// Lo que la carga cobra al presupuesto de regiones por cada region: sizeof(struct tsf_region) + 4 B del arreglo compacto de rangos
// (MINI-063, D2). El tipo es opaco fuera de tsf_impl.cpp y el limite de bytes de regiones se cuenta con esto.
size_t tsf_ext_probe_region_bytes(void);
#endif

#ifdef __cplusplus
}
#endif
