/**
 * @file test_tsf_note_on_budget.cpp
 * @brief MINI-063 (AC-063.1 a .6): un note-on de SoundFont hace un trabajo acotado por constantes que no
 *        dependen del font, y la carga rechaza lo que desborda esas constantes.
 *
 * Los AC se afirman por PASOS CONTADOS con la sonda de `tsf_ext.h` (`tsf_ext_probe_note_on_regions` =
 * `tsf_region` tocados, `tsf_ext_probe_note_on_voices` = voces recorridas), nunca por tiempo (REQ-002). Los fonts
 * se generan con `TsfFontBuilder`: justo debajo y justo encima de cada cota, sin binarios hostiles versionados.
 *
 * N = TSF_MAX_REGIONS_PER_PRESET (16 384) y M = TSF_MAX_REGIONS_PER_NOTE_ON (16): se escriben aca como literales de
 * la spec; si cambian (D2 manda bajar N a 4 096 si el g42 lo pide) se cambian en UN lugar de este archivo.
 */

#include <gtest/gtest.h>

#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>

#include "engines/SoundFontManager.h"
#include "engines/SoundFontModulatorTable.h"
#include "support/TsfFontBuilder.h"
#include "tsf.h"
#include "tsf_ext.h"

namespace {

using namespace wma_test::tsfb;
namespace sf2 = wma_test::sf2;

constexpr int kMaxRegionsPerPreset = 16384;  // N
constexpr int kMaxRegionsPerNoteOn = 16;     // M
constexpr int kVoices = 64;
constexpr int kKey = 60;
constexpr float kVel = 0.8f;  // (short)(0.8 * 127) = 101, dentro de toda velocity 0..127

struct Exact {
    std::unique_ptr<uint8_t[]> bytes;
    size_t size;
    explicit Exact(const std::vector<uint8_t>& v) : bytes(new uint8_t[v.size()]), size(v.size()) {
        std::memcpy(bytes.get(), v.data(), v.size());
    }
    tsf* load() const { return tsf_load_memory(bytes.get(), static_cast<int>(size)); }
};

/// Un preset con una zona que apunta al instrumento 0, que tiene `ranges.size()` zonas con su rango de teclas.
FontDef presetOf(const std::vector<std::pair<int, int>>& ranges) {
    FontDef def = singleSample([] { SampleDef s; s.end = 64; return s; }());
    def.instruments[0].zones.clear();
    for (const auto& r : ranges) def.instruments[0].zones.push_back(Zone{{keyRange(r.first, r.second), sampleId(0)}});
    return def;
}

std::vector<std::pair<int, int>> allOnKey(int n) { return std::vector<std::pair<int, int>>(n, {kKey, kKey}); }

/// Un font cargado con las 64 voces reservadas, como lo deja `configureAndSwap`.
struct Loaded {
    Exact font;
    tsf* sf;
    explicit Loaded(const FontDef& def) : font(build(def, pcmRamp(64))), sf(font.load()) {
        if (sf) tsf_set_max_voices(sf, kVoices);
    }
    ~Loaded() { tsf_close(sf); }
};

// AC-063.1 — Rojo antes: se tocan 16 384.
TEST(TsfNoteOnBudget, AC_063_1_ANoteOnTouchesAtMostSixteenMatchingRegionsAndStartsSixteenVoices) {
    Loaded l(presetOf(allOnKey(kMaxRegionsPerPreset)));
    ASSERT_NE(l.sf, nullptr);
    ASSERT_EQ(tsf_ext_preset_region_count(l.sf, 0), kMaxRegionsPerPreset);
    tsf_ext_probe_reset();
    tsf_note_on(l.sf, 0, kKey, kVel);
    EXPECT_EQ(tsf_ext_probe_note_on_regions(), static_cast<size_t>(kMaxRegionsPerNoteOn));
    EXPECT_EQ(tsf_active_voice_count(l.sf), kMaxRegionsPerNoteOn);
}

// AC-063.2 — Rojo antes: 16 384 x 2 x 64 recorridos.
TEST(TsfNoteOnBudget, AC_063_2_WithEveryVoiceBusyTheVoiceWalkIsSixteenTimesTwoTimesSixtyFour) {
    Loaded l(presetOf(allOnKey(kMaxRegionsPerPreset)));
    ASSERT_NE(l.sf, nullptr);
    for (int i = 0; i < 8 && tsf_active_voice_count(l.sf) < kVoices; ++i) tsf_note_on(l.sf, 0, kKey, kVel);
    ASSERT_EQ(tsf_active_voice_count(l.sf), kVoices) << "premisa: las 64 voces activas y fuera de release";
    tsf_ext_probe_reset();
    tsf_note_on(l.sf, 0, kKey, kVel);
    EXPECT_EQ(tsf_ext_probe_note_on_regions(), static_cast<size_t>(kMaxRegionsPerNoteOn));
    EXPECT_EQ(tsf_ext_probe_note_on_voices(), static_cast<size_t>(kMaxRegionsPerNoteOn) * 2 * kVoices);
    EXPECT_EQ(tsf_active_voice_count(l.sf), kVoices) << "no se arranca ninguna voz mas";
}

// AC-063.3 — Rojo antes: se tocan 16 384 (el recorrido pasa por el tsf_region de cada una).
TEST(TsfNoteOnBudget, AC_063_3_OnlyTheMatchingRegionsAreTouched) {
    std::vector<std::pair<int, int>> ranges(kMaxRegionsPerPreset - kMaxRegionsPerNoteOn, {0, kKey - 1});
    ranges.insert(ranges.end(), kMaxRegionsPerNoteOn, {kKey, kKey});
    Loaded l(presetOf(ranges));
    ASSERT_NE(l.sf, nullptr);
    tsf_ext_probe_reset();
    tsf_note_on(l.sf, 0, kKey, kVel);
    EXPECT_EQ(tsf_ext_probe_note_on_regions(), static_cast<size_t>(kMaxRegionsPerNoteOn));
    EXPECT_EQ(tsf_active_voice_count(l.sf), kMaxRegionsPerNoteOn);
}

// AC-063.4 — Rojo antes: con 16 385 carga.
TEST(TsfNoteOnBudget, AC_063_4_APresetWithMoreRegionsThanTheKeyboardHasCellsIsRejectedAndThePreviousFontStays) {
    for (const int regions : {kMaxRegionsPerPreset, kMaxRegionsPerPreset + 1}) {
        SoundFontManager manager;
        const Exact base(build(singleSample([] { SampleDef s; s.end = 64; return s; }()), pcmRamp(64)));
        ASSERT_TRUE(manager.loadFromMemory(base.bytes.get(), static_cast<int>(base.size), 44100));
        tsf* before = manager.getActiveSF();
        const Exact candidate(build(presetOf(allOnKey(regions)), pcmRamp(64)));
        const bool accepted = manager.loadFromMemory(candidate.bytes.get(), static_cast<int>(candidate.size), 44100);
        if (regions == kMaxRegionsPerPreset) {
            EXPECT_TRUE(accepted) << "justo en el tope carga";
        } else {
            EXPECT_FALSE(accepted) << "un preset con mas regiones que celdas del teclado se rechazo";
            EXPECT_EQ(manager.getActiveSF(), before) << "el font anterior sigue (R-API-71)";
        }
    }
}

// AC-063.5 — Rojo antes: suenan 17.
TEST(TsfNoteOnBudget, AC_063_5_TheSeventeenthMatchingRegionDoesNotSound) {
    Loaded l(presetOf(allOnKey(kMaxRegionsPerNoteOn + 1)));
    ASSERT_NE(l.sf, nullptr);
    tsf_ext_probe_reset();
    tsf_note_on(l.sf, 0, kKey, kVel);
    EXPECT_EQ(tsf_ext_probe_note_on_regions(), static_cast<size_t>(kMaxRegionsPerNoteOn));
    tsf_ext_started_voice started[kVoices];
    const int n = tsf_ext_voices_started_by_last_note_on(l.sf, started, kVoices);
    ASSERT_EQ(n, kMaxRegionsPerNoteOn);
    for (int i = 0; i < n; ++i) EXPECT_EQ(started[i].regionIndex, i) << "suenan las 16 primeras, en orden de region";
}

// Guarda del predicado y del llenado de `ranges` sin depender de GeneralUser: cada region que NO calza falla por UNA frontera
// (lokey > key, hikey < key, lovel > vel, hivel < vel) y las dos que calzan estan al filo (key y vel exactas / rango ancho).
TEST(TsfNoteOnBudget, AC_063_5_EachBoundOfTheRangeArrayDecidesIndependently) {
    FontDef def = presetOf({});
    const std::vector<std::vector<Gen>> zones = {
        {keyRange(kKey + 1, 127), sampleId(0)},                  // 0: lokey > key
        {keyRange(0, kKey - 1), sampleId(0)},                    // 1: hikey < key
        {keyRange(0, 127), velRange(102, 127), sampleId(0)},     // 2: lovel > vel (101)
        {keyRange(0, 127), velRange(0, 100), sampleId(0)},       // 3: hivel < vel
        {keyRange(kKey, kKey), velRange(101, 101), sampleId(0)}, // 4: calza justo
        {keyRange(0, 127), velRange(0, 127), sampleId(0)},       // 5: calza ancho
    };
    for (const auto& g : zones) def.instruments[0].zones.push_back(Zone{g});
    Loaded l(def);
    ASSERT_NE(l.sf, nullptr);
    ASSERT_EQ(tsf_ext_preset_region_count(l.sf, 0), 6);
    tsf_note_on(l.sf, 0, kKey, kVel);
    tsf_ext_started_voice started[kVoices];
    const int n = tsf_ext_voices_started_by_last_note_on(l.sf, started, kVoices);
    ASSERT_EQ(n, 2);
    EXPECT_EQ(started[0].regionIndex, 4);
    EXPECT_EQ(started[1].regionIndex, 5);
}

// ---- AC-063.6: moduladores clasificados por region ------------------------------------------------------------------

/// `n` moduladores de instrumento de identidad distinta, TODOS clasificables (fuente velocity o key, destino de los doce
/// que el note-on evalua). Lo que distingue la identidad son los bits de la fuente (decreciente, bipolar, curva).
FontDef modulatedDef(int n) {
    static const uint16_t kDests[] = {48, 8, 0, 9, 11, 17, 26, 34, 36, 38, 16, 15};
    FontDef def = singleSample([] { SampleDef s; s.end = 64; return s; }());
    for (int i = 0; i < n; ++i) {
        const int variant = i / 12;
        const uint16_t index = (variant & 1) ? 3 : 2;
        const bool decreasing = (variant >> 1) & 1, bipolar = (variant >> 2) & 1;
        const uint16_t curve = static_cast<uint16_t>((variant >> 3) & 3);
        def.instrumentZoneMods[{0, 0}].push_back(
            Mod{sf2::srcOper(index, false, decreasing, bipolar, curve), kDests[i % 12], 1, sf2::kSrcNone, 0});
    }
    return def;
}

size_t classifiedMods(const std::vector<uint8_t>& font, bool* rejected) {
    wma::sfmod::ModulatorTable table;
    const bool ok = table.buildFromFontBytes(font.data(), font.size());
    *rejected = table.rejectedForBudget();
    if (!ok) return 0;
    const wma::sfmod::RegionModulatorList* list = table.regionModulators(0, 0);
    return list ? list->mods.size() : 0;
}

// Rojo antes: con mas de 64 clasificados, carga.
TEST(TsfNoteOnBudget, AC_063_6_ARegionWithMoreThanSixtyFourClassifiedModulatorsIsRejected) {
    constexpr size_t kMaxModsPerRegion = 64;
    // Se agregan moduladores de a uno hasta que la tabla rechaza: el ultimo que carga tiene que tener EXACTAMENTE 64.
    int firstRejected = -1;
    size_t lastClassified = 0;
    for (int n = 1; n <= 384 && firstRejected < 0; ++n) {
        bool rejected = false;
        const size_t classified = classifiedMods(build(modulatedDef(n), pcmRamp(64)), &rejected);
        if (rejected) firstRejected = n;
        else lastClassified = classified;
    }
    ASSERT_GT(firstRejected, 0) << "un font con mas de 64 clasificados en una region se rechazo por presupuesto (con 384 quedaron " << lastClassified << ")";
    EXPECT_EQ(lastClassified, kMaxModsPerRegion) << "con 64 carga y regionModulators(p, r)->mods.size() == 64";
    const int at65 = firstRejected;

    // Y el font anterior sigue activo en el manager.
    SoundFontManager manager;
    const Exact base(build(singleSample([] { SampleDef s; s.end = 64; return s; }()), pcmRamp(64)));
    ASSERT_TRUE(manager.loadFromMemory(base.bytes.get(), static_cast<int>(base.size), 44100));
    tsf* before = manager.getActiveSF();
    const Exact over(build(modulatedDef(at65), pcmRamp(64)));
    EXPECT_FALSE(manager.loadFromMemory(over.bytes.get(), static_cast<int>(over.size), 44100));
    EXPECT_EQ(manager.getActiveSF(), before);
}

}  // namespace
