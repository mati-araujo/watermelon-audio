/**
 * @file tsf_impl.cpp
 * @brief TinySoundFont implementation compilation unit
 *
 * This file includes the tsf.h header with TSF_IMPLEMENTATION defined,
 * creating the actual function implementations. Only include this in
 * ONE compilation unit (handled by CMakeLists.txt).
 *
 * stb_vorbis is included BEFORE tsf.h so TinySoundFont enables its SF3
 * code path: SoundFont3 (.sf3) stores samples as Ogg/Vorbis, and tsf gates
 * all Ogg decoding behind `#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H`. Without
 * this include, .sf3 fonts still load but their compressed samples are read
 * as raw PCM — producing loud garbage (as if the sample rate were wrong).
 * Decoding happens at load time (off the audio thread), so it is RT-safe.
 *
 * STB_VORBIS_NO_STDIO: tsf only uses the in-memory decoder
 * (stb_vorbis_open_memory), so the file-based API and its stdio dependency
 * are dropped. Third-party warnings for this whole TU are already silenced
 * via `-w` in tinysoundfont.cmake.
 */
#define STB_VORBIS_NO_STDIO

#ifdef WMA_TSF_TEST_PROBES
// REQ-048 S3: la sonda de asignaciones de los tests (ver tsf_ext.h). Intercepta el
// `malloc` de stb_vorbis y los TSF_MALLOC/REALLOC de tsf sin tocar ninguno de los dos archivos.
// Los headers que incluyen los dos van ANTES del #define: sus declaraciones de `malloc` no se
// pueden reescribir. El producto no define WMA_TSF_TEST_PROBES.
#include <assert.h>
#include <limits.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <atomic>

namespace {
std::atomic<size_t> gProbeLargest{0};
std::atomic<size_t> gProbeStbHeapRequests{0};
std::atomic<size_t> gProbeDecoderBuffers{0};
// REQ-048 S4: las reservas de tsf, contadas, rellenables y con fallo inyectado (ver tsf_ext.h).
std::atomic<long> gProbeLive{0};
std::atomic<size_t> gProbeReservations{0};
std::atomic<size_t> gProbeFailAt{0};
std::atomic<bool> gProbeFailed{false};
std::atomic<bool> gProbeFill{false};
// REQ-048 S5: bytes vivos de tsf y su pico (un realloc cuenta como reemplazo), y el techo de la carga.
std::atomic<size_t> gProbeLiveBytes{0};
std::atomic<size_t> gProbePeakBytes{0};
std::atomic<size_t> gProbeCeilingOverride{0};
std::atomic<size_t> gProbeOggFactorOverride{0};
// = TSF_VORBIS_BUFFER_SIZE de tsf.h, que todavia no se incluyo (static_assert abajo).
constexpr size_t kProbeDecoderBufferBytes = 1024 * 1024;
// Cada bloque de tsf lleva delante su tamaño: el relleno de un realloc necesita el viejo, y el
// tamaño real de un bloque es lo que afirma el test de la muestra de guarda. 16 conserva la
// alineacion de malloc.
constexpr size_t kProbeHeader = 16;

// REQ-048 S5: el techo T de la carga que lee tsf.h (TSF_LOAD_CEILING): el de la sonda si no es 0, y si no el de produccion.
// = TSF_LOAD_CEILING_DEFAULT de tsf.h (static_assert abajo).
constexpr size_t kProbeProductionCeiling = size_t{640} * 1024 * 1024;
size_t probeLoadCeiling() {
    const size_t over = gProbeCeilingOverride.load();
    return over ? over : kProbeProductionCeiling;
}

void probeLiveAdd(size_t added, size_t removed) {
    const size_t now = gProbeLiveBytes.fetch_add(added) + added - removed;
    gProbeLiveBytes.fetch_sub(removed);
    size_t peak = gProbePeakBytes.load();
    while (now > peak && !gProbePeakBytes.compare_exchange_weak(peak, now)) {
    }
}
void probeSeen(size_t bytes) {
    size_t seen = gProbeLargest.load();
    while (bytes > seen && !gProbeLargest.compare_exchange_weak(seen, bytes)) {
    }
}
void* probeStbMalloc(size_t bytes) {
    ++gProbeStbHeapRequests;
    probeSeen(bytes);
    return malloc(bytes);
}
bool probeShouldFail() {
    const size_t n = ++gProbeReservations;
    const size_t at = gProbeFailAt.load();
    if (at == 0 || n != at) return false;
    gProbeFailed = true;
    return true;
}
size_t probeBlockBytes(const void* user) {
    size_t bytes = 0;
    memcpy(&bytes, static_cast<const unsigned char*>(user) - kProbeHeader, sizeof bytes);
    return bytes;
}
void* probeAdopt(unsigned char* raw, size_t bytes, size_t filledFrom) {
    memcpy(raw, &bytes, sizeof bytes);
    unsigned char* user = raw + kProbeHeader;
    if (gProbeFill.load() && bytes > filledFrom) memset(user + filledFrom, 0xAA, bytes - filledFrom);
    return user;
}
void* probeTsfMalloc(size_t bytes) {
    probeSeen(bytes);
    if (bytes == kProbeDecoderBufferBytes) ++gProbeDecoderBuffers;
    if (probeShouldFail() || bytes > SIZE_MAX - kProbeHeader) return nullptr;
    unsigned char* raw = static_cast<unsigned char*>(malloc(bytes + kProbeHeader));
    if (!raw) return nullptr;
    ++gProbeLive;
    probeLiveAdd(bytes, 0);
    return probeAdopt(raw, bytes, 0);
}
// Como realloc: si falla devuelve NULL y el bloque original sigue vivo.
void* probeTsfRealloc(void* ptr, size_t bytes) {
    probeSeen(bytes);
    if (probeShouldFail() || bytes > SIZE_MAX - kProbeHeader) return nullptr;
    if (!ptr) {
        unsigned char* raw = static_cast<unsigned char*>(malloc(bytes + kProbeHeader));
        if (!raw) return nullptr;
        ++gProbeLive;
        probeLiveAdd(bytes, 0);
        return probeAdopt(raw, bytes, 0);
    }
    const size_t old = probeBlockBytes(ptr);
    unsigned char* raw = static_cast<unsigned char*>(
        realloc(static_cast<unsigned char*>(ptr) - kProbeHeader, bytes + kProbeHeader));
    if (!raw) return nullptr;
    probeLiveAdd(bytes, old);
    return probeAdopt(raw, bytes, old);
}
void probeTsfFree(void* ptr) {
    if (!ptr) return;
    --gProbeLive;
    probeLiveAdd(0, probeBlockBytes(ptr));
    free(static_cast<unsigned char*>(ptr) - kProbeHeader);
}
}  // namespace

#define TSF_LOAD_CEILING() (static_cast<unsigned long long>(probeLoadCeiling()))
#define TSF_LOAD_OGG_OPEN_FACTOR() (static_cast<unsigned long long>(gProbeOggFactorOverride.load() ? gProbeOggFactorOverride.load() : 4))
#define TSF_MALLOC probeTsfMalloc
#define TSF_REALLOC probeTsfRealloc
#define TSF_FREE probeTsfFree
#define malloc(bytes) probeStbMalloc(bytes)
#endif

#include "stb_vorbis.c"

#ifdef WMA_TSF_TEST_PROBES
#undef malloc
// Cuantos Ogg abre tsf: el test de "un buffer por carga" tiene que saber que hubo mas de uno.
namespace {
std::atomic<size_t> gProbeOggOpens{0};
std::atomic<size_t> gProbeOggOpenBytes{0};
std::atomic<size_t> gProbeOrderSteps{0};
std::atomic<size_t> gProbeNoteOnRegions{0};
std::atomic<size_t> gProbeNoteOnVoices{0};
stb_vorbis* probeOpenMemory(const unsigned char* data, int len, int* error,
                            const stb_vorbis_alloc* alloc) {
    ++gProbeOggOpens;
    gProbeOggOpenBytes += static_cast<size_t>(len);
    return stb_vorbis_open_memory(data, len, error, alloc);
}
}  // namespace
#define stb_vorbis_open_memory probeOpenMemory
#define TSF_ORDER_STEP() (++gProbeOrderSteps)
#define TSF_NOTE_ON_STEP(kind) ((kind) == 0 ? ++gProbeNoteOnRegions : ++gProbeNoteOnVoices)
#endif

#define TSF_IMPLEMENTATION
#include "tsf.h"

#ifdef WMA_TSF_TEST_PROBES
#undef stb_vorbis_open_memory
#endif

#include <stdint.h>

#include "tsf_ext.h"

#ifdef WMA_TSF_TEST_PROBES
static_assert(kProbeDecoderBufferBytes == TSF_VORBIS_BUFFER_SIZE,
              "la sonda cuenta los buffers del decoder por su tamaño");
static_assert(kProbeProductionCeiling == TSF_LOAD_CEILING_DEFAULT, "la sonda y tsf.h tienen el mismo T de produccion");
static_assert(TSF_LOAD_OGG_OPEN_PER_SMPL_BYTE == 4, "la sonda y tsf.h tienen el mismo factor de produccion (D15)");
extern "C" void tsf_ext_probe_reset(void) {
    gProbeLargest = 0;
    gProbeStbHeapRequests = 0;
    gProbeDecoderBuffers = 0;
    gProbeOggOpens = 0;
    gProbeOggOpenBytes = 0;
    gProbeOrderSteps = 0;
    gProbeNoteOnRegions = 0;
    gProbeNoteOnVoices = 0;
    gProbeReservations = 0;
    gProbeFailAt = 0;
    gProbeFailed = false;
    gProbePeakBytes = gProbeLiveBytes.load();
}
extern "C" size_t tsf_ext_probe_note_on_regions(void) { return gProbeNoteOnRegions.load(); }
extern "C" size_t tsf_ext_probe_note_on_voices(void) { return gProbeNoteOnVoices.load(); }
extern "C" size_t tsf_ext_probe_live_bytes(void) { return gProbeLiveBytes.load(); }
extern "C" size_t tsf_ext_probe_peak_live_bytes(void) { return gProbePeakBytes.load(); }
extern "C" void tsf_ext_probe_set_load_ceiling(size_t bytes) { gProbeCeilingOverride = bytes; }
extern "C" size_t tsf_ext_probe_load_ceiling(void) { return probeLoadCeiling(); }
extern "C" void tsf_ext_probe_set_ogg_open_factor(size_t factor) { gProbeOggFactorOverride = factor; }
extern "C" size_t tsf_ext_probe_region_bytes(void) { return sizeof(struct tsf_region) + 4; }
extern "C" long tsf_ext_probe_live_allocations(void) { return gProbeLive.load(); }
extern "C" void tsf_ext_probe_fill_allocations(int on) { gProbeFill = (on != 0); }
extern "C" void tsf_ext_probe_fail_at_reservation(size_t k) {
    gProbeReservations = 0;
    gProbeFailed = false;
    gProbeFailAt = k;
}
extern "C" int tsf_ext_probe_failure_fired(void) { return gProbeFailed.load() ? 1 : 0; }
extern "C" size_t tsf_ext_probe_reservations(void) { return gProbeReservations.load(); }
extern "C" size_t tsf_ext_probe_block_bytes(const void* block) { return block ? probeBlockBytes(block) : 0; }
extern "C" int tsf_ext_probe_region_is_unwritten(const tsf* f, int presetIndex, int regionIndex) {
    if (!f || presetIndex < 0 || presetIndex >= f->presetNum) return -1;
    const struct tsf_preset& p = f->presets[presetIndex];
    if (!p.regions || regionIndex < 0 || regionIndex >= p.regionNum) return -1;
    const unsigned char* bytes = reinterpret_cast<const unsigned char*>(&p.regions[regionIndex]);
    for (size_t i = 0; i < sizeof(struct tsf_region); ++i) {
        if (bytes[i] != 0xAA) return 0;
    }
    return 1;
}
extern "C" int tsf_ext_probe_memory_skip(unsigned int total, unsigned int pos, unsigned int count,
                                         unsigned int* posAfter) {
    tsf_stream_memory m = {nullptr, total, pos};
    const int accepted = tsf_stream_memory_skip(&m, count);
    if (posAfter) *posAfter = m.pos;
    return accepted;
}
extern "C" size_t tsf_ext_probe_largest_request(void) { return gProbeLargest.load(); }
extern "C" size_t tsf_ext_probe_stb_heap_requests(void) { return gProbeStbHeapRequests.load(); }
extern "C" size_t tsf_ext_probe_decoder_buffers(void) { return gProbeDecoderBuffers.load(); }
extern "C" size_t tsf_ext_probe_ogg_opens(void) { return gProbeOggOpens.load(); }
extern "C" size_t tsf_ext_probe_ogg_open_bytes(void) { return gProbeOggOpenBytes.load(); }
extern "C" size_t tsf_ext_probe_order_steps(void) { return gProbeOrderSteps.load(); }
extern "C" int tsf_ext_region_lokey_lovel(const tsf* f, int presetIndex, int regionIndex, int* lokey,
                                          int* lovel) {
    if (!f || !lokey || !lovel || presetIndex < 0 || presetIndex >= f->presetNum) return 0;
    const struct tsf_preset& p = f->presets[presetIndex];
    if (regionIndex < 0 || regionIndex >= p.regionNum) return 0;
    *lokey = p.regions[regionIndex].lokey;
    *lovel = p.regions[regionIndex].lovel;
    return 1;
}
#endif

// REQ-048 S5, D9: lo que le queda de T a quien arma estructuras junto al font (la tabla de moduladores): T menos lo que el tsf
// cargado tiene residente. Sin API publica: constantes del fork.
extern "C" size_t tsf_ext_load_headroom(const tsf* f) {
    const unsigned long long ceiling = TSF_LOAD_CEILING();
    const unsigned long long resident = f ? f->residentBytes : 0;
    const unsigned long long left = resident >= ceiling ? 0 : ceiling - resident;
    return left > static_cast<unsigned long long>(SIZE_MAX) ? SIZE_MAX : static_cast<size_t>(left);
}

// Preset bank/program accessors (see tsf_ext.h). `struct tsf` / `struct
// tsf_preset` are fully defined in this TU (TSF_IMPLEMENTATION), so we can read
// the sorted preset table directly. tsf sorts presets by (bank, program), so a
// bank of 128 marks a GM percussion kit even when its name lacks "kit"/"drums".
extern "C" int tsf_get_preset_bank(const tsf* f, int i) {
    return (f && i >= 0 && i < f->presetNum) ? static_cast<int>(f->presets[i].bank) : -1;
}
extern "C" int tsf_get_preset_number(const tsf* f, int i) {
    return (f && i >= 0 && i < f->presetNum) ? static_cast<int>(f->presets[i].preset) : -1;
}

// El rango de teclas REAL del preset: el mínimo de `lokey` y el máximo de `hikey`
// sobre sus regiones. Un preset se toca por regiones, así que la unión es lo que
// de verdad responde a una tecla.
//
// Devuelve 0 y NO toca los out-params cuando no hay nada que informar —fuente o
// índice inválidos, o cero regiones—. Un preset sin regiones no suena en ninguna
// tecla; darle un rango plausible sería la misma clase de mentira que la
// heurística por nombre que esto reemplaza (MINI-017).
extern "C" int tsf_get_preset_key_range(const tsf* f, int i, int* out_lo, int* out_hi) {
    if (!f || i < 0 || i >= f->presetNum) return 0;
    const struct tsf_preset& p = f->presets[i];
    if (!p.regions || p.regionNum <= 0) return 0;

    int lo = 127, hi = 0;
    for (int r = 0; r < p.regionNum; ++r) {
        const int rlo = static_cast<int>(p.regions[r].lokey);
        const int rhi = static_cast<int>(p.regions[r].hikey);
        if (rlo < lo) lo = rlo;
        if (rhi > hi) hi = rhi;
    }
    if (lo > hi) return 0;  // regiones presentes pero todas degeneradas

    if (out_lo) *out_lo = lo;
    if (out_hi) *out_hi = hi;
    return 1;
}

// ---- MINI-027: los generadores de filtro de una region (medicion, thread de control) --
extern "C" int tsf_ext_preset_region_count(const tsf* f, int presetIndex) {
    if (!f || presetIndex < 0 || presetIndex >= f->presetNum) return 0;
    return f->presets[presetIndex].regionNum;
}

extern "C" int tsf_ext_region_filter(const tsf* f, int presetIndex, int regionIndex, int* initialFilterFc,
                                     int* modEnvToFilterFc, int* modLfoToFilterFc) {
    if (!f || presetIndex < 0 || presetIndex >= f->presetNum) return 0;
    const struct tsf_preset& p = f->presets[presetIndex];
    if (!p.regions || regionIndex < 0 || regionIndex >= p.regionNum) return 0;
    const struct tsf_region& r = p.regions[regionIndex];
    if (initialFilterFc) *initialFilterFc = r.initialFilterFc;
    if (modEnvToFilterFc) *modEnvToFilterFc = r.modEnvToFilterFc;
    if (modLfoToFilterFc) *modLfoToFilterFc = r.modLfoToFilterFc;
    return 1;
}

extern "C" int tsf_ext_region_samples(const tsf* f, int presetIndex, int regionIndex, const float** samples,
                                      unsigned int* offset, unsigned int* end, unsigned int* loopStart,
                                      unsigned int* loopEnd) {
    if (!f || presetIndex < 0 || presetIndex >= f->presetNum) return 0;
    const struct tsf_preset& p = f->presets[presetIndex];
    if (!p.regions || regionIndex < 0 || regionIndex >= p.regionNum) return 0;
    const struct tsf_region& r = p.regions[regionIndex];
    if (samples) *samples = f->fontSamples;
    if (offset) *offset = r.offset;
    if (end) *end = r.end;
    if (loopStart) *loopStart = r.loop_start;
    if (loopEnd) *loopEnd = r.loop_end;
    return 1;
}

// ---- REQ-039 S2: las voces que un note-on acaba de arrancar --------------------
//
// tsf no guarda "las voces de la ultima llamada": las identifica el `playIndex`,
// que note_on toma de `f->voicePlayIndex++`, asi que las voces mas recientes
// llevan `f->voicePlayIndex - 1`. Si el note-on no creo ninguna (tecla fuera de
// rango), el contador igual avanzo y no matchea nada: se devuelve 0.
extern "C" int tsf_ext_voices_started_by_last_note_on(const tsf* f, tsf_ext_started_voice* out,
                                                        int max) {
    if (!f || !f->voices || f->voicePlayIndex == 0) return 0;
    const unsigned int last = f->voicePlayIndex - 1;
    int n = 0;
    for (int i = 0; i < f->voiceNum; ++i) {
        const struct tsf_voice& v = f->voices[i];
        if (v.playingPreset < 0 || v.playIndex != last || !v.region) continue;
        if (n < max && out) {
            const struct tsf_preset& p = f->presets[v.playingPreset];
            out[n].voiceIndex = i;
            out[n].presetIndex = v.playingPreset;
            out[n].regionIndex = static_cast<int>(v.region - p.regions);
            out[n].initialFilterFc = v.region->initialFilterFc;
            out[n].initialFilterQ = v.region->initialFilterQ;
            out[n].modEnvToFilterFc = v.region->modEnvToFilterFc;
            out[n].reverbSend = v.region->reverbSend;
            out[n].chorusSend = v.region->chorusSend;
            out[n].pitchTimecents = v.pitchInputTimecents;
        }
        ++n;
    }
    return n;
}

extern "C" void tsf_ext_voice_replace_velocity_gain(tsf* f, int voiceIndex, float vel,
                                                     float attenuationDB) {
    if (!f || !f->voices || voiceIndex < 0 || voiceIndex >= f->voiceNum) return;
    if (!(vel > 0.0f)) return;
    struct tsf_voice& v = f->voices[voiceIndex];
    // tsf.h:1619 hizo `noteGainDB = global - atten - gainToDecibels(1/vel)`.
    // Se suma de vuelta EXACTAMENTE ese termino y se resta el modulado.
    v.noteGainDB += tsf_gainToDecibels(1.0f / vel) - attenuationDB;
}

namespace {

// Misma escritura que el "Setup lowpass filter" de tsf_note_on, sobre los valores que la
// VOZ tiene (MINI-027: el corte es por voz y el render lo lee de ahi). REQ-041 S1: el corte
// se clampea a [5 Hz, 0,45·sr] adentro y el filtro no se apaga; `active` no se toca (lo puso
// note_on, y solo la sonda de tests lo baja).
void setupVoiceLowpass(tsf* f, struct tsf_voice& v) {
    v.lowpass.z1 = v.lowpass.z2 = 0;
    tsf_voice_lowpass_setup_cents(&v.lowpass, v.initialFilterFc, f->outSampleRate);
}

struct tsf_voice* voiceAt(tsf* f, int voiceIndex) {
    if (!f || !f->voices || voiceIndex < 0 || voiceIndex >= f->voiceNum) return nullptr;
    return &f->voices[voiceIndex];
}

}  // namespace

extern "C" void tsf_ext_voice_set_filter_cutoff(tsf* f, int voiceIndex, float cutoffCents) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    v->initialFilterFc = cutoffCents;
    setupVoiceLowpass(f, *v);
}

// ---- MINI-027: los ocho destinos de note-on que S2 dejo fuera ----------------------

extern "C" void tsf_ext_voice_set_mod_env_to_filter(tsf* f, int voiceIndex, float cents) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    v->modEnvToFilterFc = cents;
}

extern "C" void tsf_ext_voice_set_filter_q(tsf* f, int voiceIndex, float qCentibels) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    // La MISMA escritura que tsf_note_on (REQ-041 S1): clip a 0..96 dB y el -3,01 de
    // FluidSynth. El modulado puede salirse de 0..960 cB; el generador ya venia saturado.
    tsf_voice_lowpass_set_q(&v->lowpass, qCentibels);
    setupVoiceLowpass(f, *v);
}

namespace {

// Multiplica una duracion en segundos por 2^(tc/1200). Un segmento que tsf pinneo en 0 s
// ("instantaneo": generador < -11950 tc, tsf_region_envtosecs) parte de 2^(-12000/1200)
// cuando el desplazamiento es positivo, que es lo que el spec da para -12000 + tc; con
// desplazamiento negativo se queda en 0.
float offsetSeconds(float seconds, float tc) {
    if (tc == 0.0f) return seconds;
    if (seconds <= 0.0f) {
        if (tc <= 0.0f) return seconds;
        seconds = tsf_timecents2Secsf(-12000.0f);
    }
    return seconds * tsf_timecents2Secsf(tc);
}

}  // namespace

extern "C" void tsf_ext_voice_offset_envelope(tsf* f, int voiceIndex, int isAmpEnv, float attackTc,
                                              float decayTc, float releaseTc) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    struct tsf_voice_envelope& e = isAmpEnv ? v->ampenv : v->modenv;
    e.parameters.attack = offsetSeconds(e.parameters.attack, attackTc);
    e.parameters.decay = offsetSeconds(e.parameters.decay, decayTc);
    e.parameters.release = offsetSeconds(e.parameters.release, releaseTc);
    // Desde el principio, como note_on: la voz no rindio todavia. keynumToHold/Decay ya
    // entraron en setup (parameters.hold/decay estan en segundos); multiplicar es correcto.
    tsf_voice_envelope_nextsegment(&e, TSF_SEGMENT_NONE, f->outSampleRate);
}

extern "C" void tsf_ext_voice_add_start_offset(tsf* f, int voiceIndex, float samples) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v || !v->region) return;
    double pos = (double)v->region->offset + (double)samples;
    const double lo = (double)v->region->offset;
    const double hi = (double)v->region->end - 1.0;
    if (pos < lo) pos = lo;
    if (pos > hi) pos = hi;
    v->sourceSamplePosition = pos;
}

extern "C" void tsf_ext_voice_set_sends(tsf* f, int voiceIndex, float reverbSend, float chorusSend) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    v->reverbSend = reverbSend < 0.0f ? 0.0f : (reverbSend > 1.0f ? 1.0f : reverbSend);
    v->chorusSend = chorusSend < 0.0f ? 0.0f : (chorusSend > 1.0f ? 1.0f : chorusSend);
}

extern "C" void tsf_ext_voice_add_pan(tsf* f, int voiceIndex, float pan) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v || !v->region) return;
    // La misma ley que tsf_channel_setup_voice: region + canal (+ lo modulado), saturando.
    float newpan = v->region->pan + pan;
    if (f->channels && v->playingChannel >= 0 && v->playingChannel < f->channels->channelNum)
        newpan += f->channels->channels[v->playingChannel].panOffset;
    if      (newpan <= -0.5f) { v->panFactorLeft = 1.0f; v->panFactorRight = 0.0f; }
    else if (newpan >=  0.5f) { v->panFactorLeft = 0.0f; v->panFactorRight = 1.0f; }
    else { v->panFactorLeft = TSF_SQRTF(0.5f - newpan); v->panFactorRight = TSF_SQRTF(0.5f + newpan); }
}

// ---- REQ-041 S1: la sonda del render neutral (solo tests, ver tsf_ext.h) --------------
extern "C" void tsf_ext_voice_bypass_lowpass(tsf* f, int voiceIndex) {
    struct tsf_voice* v = voiceAt(f, voiceIndex);
    if (!v) return;
    v->lowpass.active = TSF_FALSE;
}
