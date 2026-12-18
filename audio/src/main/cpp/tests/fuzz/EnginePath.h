/**
 * @file EnginePath.h
 * @brief REQ-048 S3 (D10): el camino del motor para un SoundFont que esta en memoria.
 *
 * Carga (`tsf_load_memory`), tabla de moduladores (`buildFromFontBytes`, como
 * `SoundFontManager::parseFont`), el note-on de produccion (`channelNoteOnWithModulators`) en
 * (lokey, lovel) de cada region, y el render con los dos buses de sends. Lo comparten el target
 * de libFuzzer (`fuzz_tsf_load`) y el test de host que re-ejecuta el corpus semilla, para que
 * lo que se fuzzea sea lo que se prueba.
 *
 * El trabajo esta acotado: `kMaxNoteOns` note-ons de pocos bloques cada uno, sea cual sea el
 * tamaño del font. Un font legitimo grande no vence el `-timeout` del fuzzer.
 *
 * Necesita `tsf_impl.cpp` compilado con WMA_TSF_TEST_PROBES.
 */
#pragma once

#include <algorithm>
#include <climits>
#include <cstddef>
#include <vector>

#include "engines/SoundFontNoteOn.h"
#include "tsf.h"
#include "tsf_ext.h"

namespace wma::fuzz {

struct EnginePathOptions {
    /// Vuelve a disparar cada region parada en la ultima muestra, para que el render llegue al
    /// final de la muestra y del loop sin renderizar el sample entero.
    bool reachTheSampleEnd = true;
};

struct EnginePathStats {
    bool loaded = false;
    int noteOns = 0;
    int voicesStarted = 0;
};

namespace detail {

constexpr int kSampleRate = 44100;
constexpr int kMaxVoices = 64;  // = SoundFontManager::kReservedVoices (MINI-064); el fuzzer no incluye el manager
constexpr int kBlock = 256;
constexpr int kMaxNoteOns = 128;
constexpr float kPastTheEnd = 1e9f;  // add_start_offset lo acota a `end - 1`

struct Buses {
    std::vector<float> out = std::vector<float>(kBlock * 2);  // estereo intercalado
    std::vector<float> reverb = std::vector<float>(kBlock);
    std::vector<float> chorus = std::vector<float>(kBlock);

    void render(tsf* f, int blocks) {
        for (int i = 0; i < blocks; ++i) {
            tsf_render_float_sends(f, out.data(), reverb.data(), chorus.data(), kBlock, 0);
        }
    }
};

/// El note-on de produccion (que ya aplica el startAddrsOffset de los moduladores, por
/// `add_start_offset`), y con `startOffset` != 0 el arranque se vuelve a poner en `startOffset`
/// muestras desde el de la region. `add_start_offset` es ABSOLUTA (parte del offset de la region,
/// no de donde quedo la voz): llamarla con 0 borraria lo que puso el modulador, asi que con 0 no se
/// llama y la voz arranca donde la dejo produccion.
inline int noteOnAt(tsf* f, const sfmod::ModulatorTable& table, int key, float vel,
                    float startOffset) {
    sfmod::channelNoteOnWithModulators(f, &table, 0, key, vel);
    tsf_ext_started_voice started[kMaxVoices];
    const int n = std::min(tsf_ext_voices_started_by_last_note_on(f, started, kMaxVoices),
                           kMaxVoices);
    if (startOffset != 0.0f) {
        for (int i = 0; i < n; ++i) {
            tsf_ext_voice_add_start_offset(f, started[i].voiceIndex, startOffset);
        }
    }
    return n;
}

/// Apaga las voces (con el release rapido de tsf, que dura menos de dos bloques).
inline void silence(tsf* f, Buses& buses) {
    tsf_reset(f);
    buses.render(f, 2);
}

inline void play(tsf* f, const sfmod::ModulatorTable& table, const EnginePathOptions& options,
                 EnginePathStats& stats) {
    tsf_set_output(f, TSF_STEREO_INTERLEAVED, kSampleRate, 0.0f);
    if (!tsf_set_max_voices(f, kMaxVoices)) return;
    Buses buses;
    const int presets = tsf_get_presetcount(f);
    for (int p = 0; p < presets && stats.noteOns < kMaxNoteOns; ++p) {
        const int regions = tsf_ext_preset_region_count(f, p);
        for (int r = 0; r < regions && stats.noteOns < kMaxNoteOns; ++r, ++stats.noteOns) {
            int key = 0, lovel = 0;
            if (!tsf_ext_region_lokey_lovel(f, p, r, &key, &lovel)) continue;
            // Medio paso arriba, para que `(short)(vel * 127)` de tsf de `lovel` y no uno menos.
            const float vel = std::min(1.0f, (std::max(lovel, 1) + 0.5f) / 127.0f);

            if (!tsf_channel_set_presetindex(f, 0, p)) return;
            stats.voicesStarted += noteOnAt(f, table, key, vel, 0.0f);
            buses.render(f, 3);
            tsf_channel_note_off(f, 0, key);  // el release de un loop "sustain" sigue de largo
            buses.render(f, 1);
            silence(f, buses);

            if (!options.reachTheSampleEnd) continue;
            if (!tsf_channel_set_presetindex(f, 0, p)) return;
            noteOnAt(f, table, key, vel, kPastTheEnd);
            buses.render(f, 1);
            silence(f, buses);
        }
    }
}

}  // namespace detail

inline EnginePathStats runEnginePath(const void* data, std::size_t size,
                                     const EnginePathOptions& options = {}) {
    EnginePathStats stats;
    if (size > static_cast<std::size_t>(INT_MAX)) return stats;
    tsf* f = tsf_load_memory(data, static_cast<int>(size));
    if (!f) return stats;
    stats.loaded = true;
    {
        sfmod::ModulatorTable table;
        // Como `SoundFontManager::parseFont` (REQ-048 S5): con lo que queda de T, y un font que se pasa de presupuesto no se toca.
        table.buildFromFontBytes(data, size, tsf_ext_load_headroom(f));
        if (!table.rejectedForBudget()) detail::play(f, table, options, stats);
    }
    tsf_close(f);
    return stats;
}

}  // namespace wma::fuzz
