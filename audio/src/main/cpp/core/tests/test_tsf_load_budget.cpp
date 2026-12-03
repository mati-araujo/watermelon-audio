/**
 * @file test_tsf_load_budget.cpp
 * @brief REQ-048 S5 (AC-048.8, AC-048.12): ninguna carga pide mas memoria ni hace mas trabajo del que su
 *        contenido justifica; un font que se pasa se rechaza ANTES de pedir y el anterior queda intacto.
 *
 * Por cada limite de «Diseño de S3-S5» (spec de REQ-048) hay un font legitimo generado por codigo
 * (support/TsfFontBuilder.h) JUSTO DEBAJO (carga) y JUSTO ENCIMA (rechaza): el limite sale de la formula de la
 * spec y el punto de corte, de una busqueda aritmetica sobre la definicion del font, no de una carga. Los
 * contadores son deterministas (la sonda de `tsf_ext.h`, o la cuenta sobre la definicion): nada de tiempos.
 *
 * Definiciones (las mismas de core/tests/tools/measure_load_budget.cpp, que mide el catalogo):
 *  - floats producidos: los del buffer de muestras (Ogg decodificado, PCM reconvertido en un SF3).
 *  - visita: cada iteracion de uno de los CUATRO bucles de `tsf_preset_regions` (pbag, pgen, ibag, igen), en UNA
 *    pasada sobre los presets (la de conteo; la de llenado repite la cuenta y no suma).
 *  - moduladores copiados: por region, |instrumentGlobal| + |instrumentZone| + |presetGlobal| + |presetZone|; mas cada
 *    materializacion de una zona global (el lector la copia en cada GenInstrument / pbag que la usa, salga region o no).
 *  - trabajo de `resolve`: por merge, |base al entrar| x |incoming| + |incoming|^2 (cota superior de las comparaciones:
 *    la base crece mientras se mezcla), sumado en cada region (instrumento: defaults <- global <- zona; preset: vacio
 *    <- global <- zona; y instrumento <- preset).
 *  - pico de la carga: bytes vivos que pide tsf (un realloc cuenta como reemplazo), con el buffer de stb.
 *
 * 🔴 ROJOS contra master (S5 fase A): cada test «JustOver…» carga el font que debia rechazar; los de «NonMonotone»
 * cargan un modNdx hostil; «ProductionCeiling» lee el techo del stub de la sonda (0); «Parity» cuenta regiones que
 * tsf no cuenta. Los «JustUnder…» son verdes: fijan que el limite no rechaza lo legitimo.
 */

#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <initializer_list>
#include <iterator>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <tuple>
#include <vector>

#include "engines/SoundFontManager.h"
#include "engines/SoundFontModulatorReader.h"
#include "support/RiffLengthScenarios.h"
#include "support/RtAllocCounter.h"
#include "support/TsfFontBuilder.h"
#include "tsf.h"
#include "tsf_ext.h"

namespace {

using namespace wma_test::tsfb;
namespace sf2 = wma_test::sf2;

// ---- Los limites, literales de la spec («Diseño de S3-S5» de REQ-048) -----------------------------------------
constexpr uint64_t kMiB = 1024 * 1024;
constexpr uint64_t kFloatsPerSmplByte = 64;           // D2: floats producidos <= 64 x bytes del chunk `smpl`
constexpr uint64_t kRegionBytesFloor = 16 * kMiB;     // D8: bytes de regiones <= max(16 MiB, el archivo)
constexpr uint64_t kVisitsFloor = 1000000;            // D8: visitas <= max(1 M, 64 x registros del hydra)
constexpr uint64_t kVisitsPerRecord = 64;
constexpr uint64_t kModCopiedFloor = 1000000;         // D13: moduladores copiados <= max(1 M, 64 x registros)
constexpr uint64_t kModCopiedPerRecord = 64;
constexpr uint64_t kResolveWorkFloor = 16000000;      // D13: trabajo de resolve <= max(16 M, 64 x registros)
constexpr uint64_t kResolvePerRecord = 64;
constexpr uint64_t kCeilingBytes = 640 * kMiB;        // T
constexpr unsigned kControlOggFrames = 11072;         // lo que decodifica el Ogg de control (MANIFEST de 2.2d)

struct Exact {
    std::unique_ptr<uint8_t[]> bytes;
    size_t size;
    explicit Exact(const std::vector<uint8_t>& v) : bytes(new uint8_t[v.size()]), size(v.size()) {
        std::memcpy(bytes.get(), v.data(), v.size());
    }
    tsf* load() const { return tsf_load_memory(bytes.get(), static_cast<int>(size)); }
};

std::vector<uint8_t> controlOgg() {
    std::ifstream in(std::string(WMA_SF3_DECODER_CONTROL_DIR) + "/sine441.ogg", std::ios::binary);
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

SampleDef oggSample(uint32_t oggBytes) {
    SampleDef s;
    s.name = "Ogg";
    s.end = oggBytes;
    s.type = 0x11;  // mono + Vorbis; start/end en BYTES de smpl
    return s;
}

SampleDef pcmSample(uint32_t frames) {
    SampleDef s;
    s.end = frames;
    return s;
}

/// Un solo preset, un solo instrumento y una muestra PCM de 64 shorts: el font que ya esta cargado.
std::vector<uint8_t> baseFont() { return build(singleSample(pcmSample(64)), pcmRamp(64)); }

size_t hydraRecords(const FontDef& def) {
    const Hydra h = hydra(def);
    return h.phdr.size() / 38 + h.pbag.size() / 4 + h.pmod.size() / 10 + h.pgen.size() / 4 + h.inst.size() / 22 +
           h.ibag.size() / 4 + h.imod.size() / 10 + h.igen.size() / 4 + h.shdr.size() / 46;
}

/// El mayor `n` en [lo, hi] con `ok(n)` verdadero (ok es verdadero hasta un punto y falso despues).
int lastTrue(int lo, int hi, const std::function<bool(int)>& ok) {
    while (lo < hi) {
        const int mid = lo + (hi - lo + 1) / 2;
        if (ok(mid)) lo = mid; else hi = mid - 1;
    }
    return lo;
}

// ---- Cargar un font por el camino del producto, con uno ya cargado ------------------------------------------------
struct Attempt {
    bool accepted = false;
    bool previousKept = false;  ///< el activo sigue siendo el mismo `tsf`, con sus presets y regiones
    size_t largestRequest = 0;  ///< el pedido mayor de tsf durante ESTE intento
};

Attempt attemptLoad(const std::vector<uint8_t>& candidate) {
    Attempt a;
    SoundFontManager manager;
    const Exact base(baseFont());
    EXPECT_TRUE(manager.loadFromMemory(base.bytes.get(), static_cast<int>(base.size), 44100));
    tsf* before = manager.getActiveSF();
    EXPECT_NE(before, nullptr);
    if (!before) return a;
    const int presets = tsf_get_presetcount(before);
    const int regions = tsf_ext_preset_region_count(before, 0);

    const Exact font(candidate);
    tsf_ext_probe_reset();
    a.accepted = manager.loadFromMemory(font.bytes.get(), static_cast<int>(font.size), 44100);
    a.largestRequest = tsf_ext_probe_largest_request();
    tsf* after = manager.getActiveSF();
    a.previousKept = after == before && tsf_get_presetcount(after) == presets && tsf_ext_preset_region_count(after, 0) == regions;
    return a;
}

/// Lo que un font que se pasa tiene que cumplir: rechazado, el anterior intacto, y nada pedido por encima de `ceiling`.
void expectRejectedBeforeAsking(const std::vector<uint8_t>& font, uint64_t ceiling, const char* what) {
    const Attempt a = attemptLoad(font);
    EXPECT_FALSE(a.accepted) << what << ": un font que se pasa del limite se cargo";
    if (!a.accepted) {
        EXPECT_TRUE(a.previousKept) << what << ": el font anterior no quedo intacto (AC-048.7)";
    }
    if (ceiling) {
        EXPECT_LE(a.largestRequest, ceiling) << what << ": pidio " << a.largestRequest << " B antes de rechazar (limite " << ceiling << ")";
    }
}

void expectLoads(const std::vector<uint8_t>& font, const char* what) {
    const Attempt a = attemptLoad(font);
    EXPECT_TRUE(a.accepted) << what << ": un font legitimo, justo debajo del limite, se rechazo";
}

// =====================================================================================================================
// L2 — floats producidos <= 64 x bytes de `smpl` (D2, defecto (3))
// =====================================================================================================================

/// El limite de D15 (4 x smpl en bytes de Ogg abiertos) fuera del camino: estos tests afirman el de floats (D2) y el techo T sobre N
/// `shdr` del mismo Ogg, y un Ogg legitimo (~2 floats por byte) nunca llega a 64 floats por byte abriendo 4 x smpl. Los de D15 no lo usan.
struct OggOpensUnlimited {
    OggOpensUnlimited() { tsf_ext_probe_set_ogg_open_factor(1000000); }
    ~OggOpensUnlimited() { tsf_ext_probe_set_ogg_open_factor(0); }
};

/// `shdr` Ogg sobre el MISMO Ogg: cada uno lo decodifica de nuevo (el artefacto (3) del fuzzer, a escala).
std::vector<uint8_t> repeatedOggFont(int oggShdrs, int pcmShdrs, uint64_t* smplBytes) {
    std::vector<uint8_t> smpl = controlOgg();
    const uint32_t oggBytes = static_cast<uint32_t>(smpl.size());
    if (smpl.size() % 2) smpl.push_back(0);
    *smplBytes = smpl.size();
    FontDef def = singleSample(oggSample(oggBytes));
    for (int i = 1; i < oggShdrs; ++i) def.samples.push_back(oggSample(oggBytes));
    // PCM dentro de un SF3: cada `shdr` reconvierte el chunk entero (smpl/2 floats) (start/end en SHORTS).
    for (int i = 0; i < pcmShdrs; ++i) def.samples.push_back(pcmSample(static_cast<uint32_t>(smpl.size() / 2)));
    // El EOS al final de `smpl` (la convencion de GeneralUser): no convierte nada, asi los floats son exactos.
    def.eosStart = static_cast<uint32_t>(smpl.size() / 2);
    return build(def, smpl);
}

uint64_t floatsOf(int oggShdrs, int pcmShdrs, uint64_t smplBytes) {
    return static_cast<uint64_t>(oggShdrs) * kControlOggFrames + static_cast<uint64_t>(pcmShdrs) * (smplBytes / 2);
}

// Bug que atrapa: el mismo Ogg decodificado una vez por `shdr` (artefacto (3): 513 `shdr` sobre 22 KB de `smpl` pedian
// 88 MiB y tardaban 11,7 s). Cada Ogg se decodifica COMPLETO, asi que N `shdr` producen N x 11072 floats.
TEST(LoadBudgetFloats, AC_048_8_OggDecodedJustUnderTheLimitLoads) {
    const OggOpensUnlimited unlimited;
    uint64_t smplBytes = 0;
    repeatedOggFont(1, 0, &smplBytes);
    const int n = lastTrue(1, 200, [&](int k) { return floatsOf(k, 0, smplBytes) <= kFloatsPerSmplByte * smplBytes; });
    ASSERT_GT(n, 1) << "premisa: el limite admite mas de un Ogg";
    ASSERT_LE(floatsOf(n, 0, smplBytes), kFloatsPerSmplByte * smplBytes);
    expectLoads(repeatedOggFont(n, 0, &smplBytes), "N Ogg");
}

TEST(LoadBudgetFloats, AC_048_8_OggDecodedJustOverTheLimitIsRejectedBeforeAsking) {
    const OggOpensUnlimited unlimited;
    uint64_t smplBytes = 0;
    repeatedOggFont(1, 0, &smplBytes);
    const int n = lastTrue(1, 200, [&](int k) { return floatsOf(k, 0, smplBytes) <= kFloatsPerSmplByte * smplBytes; }) + 1;
    ASSERT_GT(floatsOf(n, 0, smplBytes), kFloatsPerSmplByte * smplBytes);
    // El pedido mayor, en bytes de float: el limite es de FLOATS, asi que ninguna reserva pasa de 4 x el limite.
    expectRejectedBeforeAsking(repeatedOggFont(n, 0, &smplBytes), sizeof(float) * kFloatsPerSmplByte * smplBytes, "N+1 Ogg");
}

// Bug que atrapa: el PCM de un SF3 reconvertido una vez por `shdr` (cada uno convierte [0, smpl/2) de nuevo): el mismo
// defecto (3) sin pasar por stb_vorbis, que el presupuesto de floats tiene que cubrir tambien.
TEST(LoadBudgetFloats, AC_048_8_PcmReconvertedInAnSf3JustUnderTheLimitLoads) {
    uint64_t smplBytes = 0;
    repeatedOggFont(1, 0, &smplBytes);
    const int k = lastTrue(0, 400, [&](int n) { return floatsOf(1, n, smplBytes) <= kFloatsPerSmplByte * smplBytes; });
    ASSERT_GT(k, 1);
    expectLoads(repeatedOggFont(1, k, &smplBytes), "PCM reconvertido");
}

TEST(LoadBudgetFloats, AC_048_8_PcmReconvertedInAnSf3JustOverTheLimitIsRejectedBeforeAsking) {
    uint64_t smplBytes = 0;
    repeatedOggFont(1, 0, &smplBytes);
    const int k = lastTrue(0, 400, [&](int n) { return floatsOf(1, n, smplBytes) <= kFloatsPerSmplByte * smplBytes; }) + 1;
    ASSERT_GT(floatsOf(1, k, smplBytes), kFloatsPerSmplByte * smplBytes);
    expectRejectedBeforeAsking(repeatedOggFont(1, k, &smplBytes), sizeof(float) * kFloatsPerSmplByte * smplBytes, "PCM+1");
}

// =====================================================================================================================
// L3 — bytes de regiones <= max(16 MiB, el archivo) (D8, defecto (10))
// =====================================================================================================================

/// `presetZones` zonas de preset sobre un instrumento de `instZones` zonas, SIN rangos: se cruzan todas, y cada par
/// produce una region.
FontDef crossingRegionsDef(int presetZones, int instZones) {
    FontDef def = singleSample(pcmSample(64));
    // MINI-063 (D2): un preset admite a lo sumo 4 096 regiones, asi que las zonas se reparten en presets de a `kZonesPerPreset`
    // (13 x 300 = 3 900 regiones): el total de regiones, y con el el presupuesto de bytes, es el de siempre.
    constexpr int kZonesPerPreset = 13;
    def.presets[0].zones.assign(std::min(presetZones, kZonesPerPreset), Zone{{instrument(0)}});
    for (int left = presetZones - kZonesPerPreset; left > 0; left -= kZonesPerPreset) {
        PresetDef more = def.presets[0];
        more.zones.assign(std::min(left, kZonesPerPreset), Zone{{instrument(0)}});
        more.program = static_cast<uint16_t>(def.presets.size());
        def.presets.push_back(more);
    }
    def.instruments[0].zones.assign(instZones, Zone{{sampleId(0)}});
    return def;
}

constexpr int kRegionInstZones = 300;

bool regionBytesWithin(int presetZones) {
    const FontDef def = crossingRegionsDef(presetZones, kRegionInstZones);
    const uint64_t bytes = static_cast<uint64_t>(presetZones) * kRegionInstZones * tsf_ext_probe_region_bytes();
    return bytes <= std::max<uint64_t>(kRegionBytesFloor, build(def, pcmRamp(64)).size());
}

// Bug que atrapa: las regiones como producto de zonas de preset por zonas de instrumento sin tope (defecto (10)): un
// archivo chico pide GB. Con el limite en `max(16 MiB, archivo)`, 16 MiB / sizeof(tsf_region) regiones caben.
TEST(LoadBudgetRegionBytes, AC_048_8_RegionsJustUnderTheLimitLoad) {
    const int p = lastTrue(1, 2000, regionBytesWithin);
    ASSERT_GT(p, 1);
    expectLoads(build(crossingRegionsDef(p, kRegionInstZones), pcmRamp(64)), "regiones debajo");
}

TEST(LoadBudgetRegionBytes, AC_048_8_RegionsJustOverTheLimitAreRejectedBeforeAsking) {
    const int p = lastTrue(1, 2000, regionBytesWithin) + 1;
    ASSERT_FALSE(regionBytesWithin(p));
    expectRejectedBeforeAsking(build(crossingRegionsDef(p, kRegionInstZones), pcmRamp(64)), kRegionBytesFloor, "regiones encima");
}

// =====================================================================================================================
// L4 — visitas del recorrido de regiones <= max(1 M, 64 x registros del hydra) (D8)
// =====================================================================================================================

/// Zonas de preset sobre un instrumento grande con rangos que NO se cruzan (preset [100,100], zonas [0,50]): se visita
/// todo y no sale ninguna region, asi que ningun otro limite se pasa.
FontDef disjointRangesDef(int presetZones, int instZones) {
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(presetZones, Zone{{keyRange(100, 100), instrument(0)}});
    def.instruments[0].zones.assign(instZones, Zone{{keyRange(0, 50), sampleId(0)}});
    return def;
}

uint64_t visitsOf(const FontDef& def) {
    uint64_t v = 0;
    for (const PresetDef& p : def.presets) {
        for (const Zone& z : p.zones) {
            ++v;  // pbag
            for (const Gen& g : z.gens) {
                ++v;  // pgen
                if (g.oper != kInstrument || g.amount >= def.instruments.size()) continue;
                for (const Zone& iz : def.instruments[g.amount].zones) v += 1 + iz.gens.size();  // ibag + sus igen
            }
        }
    }
    return v;
}

constexpr int kVisitInstZones = 600;

bool visitsWithin(int presetZones) {
    const FontDef def = disjointRangesDef(presetZones, kVisitInstZones);
    return visitsOf(def) <= std::max<uint64_t>(kVisitsFloor, kVisitsPerRecord * hydraRecords(def));
}

// Bug que atrapa: un GenInstrument recorre todo el instrumento aunque no produzca regiones: sin tope de visitas el
// trabajo es cuadratico con un archivo chico y sin regiones (el tope de bytes no lo ve).
TEST(LoadBudgetVisits, AC_048_8_VisitsJustUnderTheLimitLoad) {
    const int p = lastTrue(1, 2000, visitsWithin);
    ASSERT_GT(p, 1);
    const FontDef def = disjointRangesDef(p, kVisitInstZones);
    ASSERT_LE(visitsOf(def), kVisitsFloor) << "premisa: el piso de 1 M es el limite (64 x registros es menor)";
    expectLoads(build(def, pcmRamp(64)), "visitas debajo");
}

TEST(LoadBudgetVisits, AC_048_8_VisitsJustOverTheLimitAreRejected) {
    const int p = lastTrue(1, 2000, visitsWithin) + 1;
    const FontDef def = disjointRangesDef(p, kVisitInstZones);
    ASSERT_GT(visitsOf(def), kVisitsFloor);
    expectRejectedBeforeAsking(build(def, pcmRamp(64)), kRegionBytesFloor, "visitas encima");
}

// =====================================================================================================================
// L5 — moduladores (D13, defecto (11)): copiados, trabajo de resolve y modNdx
// =====================================================================================================================

Mod sameModulator() { return Mod{sf2::srcOper(sf2::kSrcKeyNumber, false, false, false, sf2::kCurveLinear), sf2::kGenCoarseTune, 1, sf2::kSrcNone, 0}; }
Mod distinctModulator(int i) { return Mod{sf2::srcOper(sf2::kSrcKeyNumber, false, false, false, sf2::kCurveLinear), static_cast<uint16_t>(100 + i), 1, sf2::kSrcNone, 0}; }

/// `regions` zonas con muestra bajo una zona GLOBAL con `globalMods` moduladores IGUALES: cada region copia los suyos.
FontDef copiedModsDef(int regions, int globalMods) {
    FontDef def = singleSample(pcmSample(64));
    def.instruments[0].zones.assign(1, Zone{{}});
    def.instruments[0].zones.resize(1 + regions, Zone{{sampleId(0)}});
    def.instrumentZoneMods[{0, 0}].assign(globalMods, sameModulator());
    return def;
}

// MINI-063 (D2): 4 000 y no 5 000, para quedar bajo TSF_MAX_REGIONS_PER_PRESET (4 096): es UN preset, y tsf tiene que aceptarlo.
constexpr int kModRegions = 4000;

/// La unidad de trabajo de un merge (la de `WorkMeter::charge`): comparaciones de las que ya estaban en la base mas las
/// de los entrantes entre si, porque cada entrante nuevo agranda la base que ven los siguientes.
uint64_t mergeWork(uint64_t base, uint64_t incoming) { return base * incoming + incoming * incoming; }

uint64_t workLimitOf(const FontDef& def) { return std::max<uint64_t>(kResolveWorkFloor, kResolvePerRecord * hydraRecords(def)); }

bool copiedWithin(int globalMods) {
    const FontDef def = copiedModsDef(kModRegions, globalMods);
    // R copias de la global (una por region) y UNA materializacion de la global (el GenInstrument unico). Con la unidad de trabajo
    // `base x incoming + incoming^2` cada copia por region cuesta >= |defaults| comparaciones: con las regiones que caben en un font,
    // el trabajo de `resolve` (16 M) corta ANTES que los copiados (1 M) y el corte de este font es el del primero que se pasa. El
    // limite de copiados lo ejercen los tests de la global por GenInstrument (sin regiones, sin resolve).
    return static_cast<uint64_t>(kModRegions + 1) * globalMods <= std::max<uint64_t>(kModCopiedFloor, kModCopiedPerRecord * hydraRecords(def)) &&
           kModRegions * mergeWork(wma::sfmod::defaultModulators().size(), globalMods) <= workLimitOf(def);
}

// Bug que atrapa: el lector copia los moduladores de las zonas globales a CADA region (R x G) sin tope: GB de RAM y un
// `bad_alloc` sin atrapar desde un archivo chico. Con 4000 regiones bajo una global de G iguales, el primero que se pasa es el TRABAJO de
// `resolve` (G = 58 / 59), no los copiados: este par fija ese corte. El limite de copiados POR REGION lo fija el par de abajo
// (`PerRegionCopies…`), y el de la global por GenInstrument, `InstrumentGlobalCopiedPerGenInstrument…`.
TEST(LoadBudgetModulators, AC_048_12_RegionCopiesWhoseResolveWorkIsJustUnderTheLimitLoad) {
    const int g = lastTrue(1, 1000, copiedWithin);
    ASSERT_GT(g, 1);
    expectLoads(build(copiedModsDef(kModRegions, g), pcmRamp(64)), "copias por region, trabajo debajo");
}

TEST(LoadBudgetModulators, AC_048_12_RegionCopiesWhoseResolveWorkIsJustOverTheLimitAreRejected) {
    const int g = lastTrue(1, 1000, copiedWithin) + 1;
    ASSERT_FALSE(copiedWithin(g));
    const std::vector<uint8_t> font = build(copiedModsDef(kModRegions, g), pcmRamp(64));
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font; lo que lo rechaza es el presupuesto del lector";
    if (sf) tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "copias por region, trabajo encima");
}

/// `regions` zonas bajo una global de instrumento con `instMods` moduladores DISTINTOS y un preset con `presetMods`
/// DISTINTOS: el merge final suma (|defaults| + instMods) x presetMods por region.
FontDef resolveWorkDef(int regions, int instMods, int presetMods) {
    FontDef def = copiedModsDef(regions, 0);
    for (int i = 0; i < instMods; ++i) def.instrumentZoneMods[{0, 0}].push_back(distinctModulator(i));
    for (int i = 0; i < presetMods; ++i) def.presetZoneMods[{0, 0}].push_back(distinctModulator(1000 + i));
    return def;
}

constexpr int kInstMods = 100, kPresetMods = 100;

/// Lo que `resolve` cobra por UNA region con `instMods` distintos en la global de instrumento y `presetMods` en la zona de preset.
uint64_t resolveWorkPerRegion(uint64_t instMods, uint64_t presetMods) {
    const uint64_t d = wma::sfmod::defaultModulators().size();
    return mergeWork(d, instMods) + mergeWork(0, presetMods) + mergeWork(d + instMods, presetMods);
}

uint64_t resolveWork(int regions) { return static_cast<uint64_t>(regions) * resolveWorkPerRegion(kInstMods, kPresetMods); }

bool resolveWithin(int regions) {
    return resolveWork(regions) <= workLimitOf(resolveWorkDef(regions, kInstMods, kPresetMods));
}

// Bug que atrapa: `resolve` es O(|base| x |incoming|) por region (mergeReplacing / mergeAdding comparan cada entrante con
// toda la base): con moduladores distintos el trabajo crece con R x G x P aunque lo copiado sea poco.
TEST(LoadBudgetModulators, AC_048_12_ResolveWorkJustUnderTheLimitLoads) {
    const int r = lastTrue(1, 5000, resolveWithin);
    ASSERT_GT(r, 1);
    const FontDef def = resolveWorkDef(r, kInstMods, kPresetMods);
    ASSERT_LE((kInstMods + kPresetMods) * static_cast<uint64_t>(r), kModCopiedFloor) << "premisa: lo copiado no es lo que corta";
    expectLoads(build(def, pcmRamp(64)), "resolve debajo");
}

TEST(LoadBudgetModulators, AC_048_12_ResolveWorkJustOverTheLimitIsRejected) {
    const int r = lastTrue(1, 5000, resolveWithin) + 1;
    ASSERT_GT(resolveWork(r), kResolveWorkFloor);
    expectRejectedBeforeAsking(build(resolveWorkDef(r, kInstMods, kPresetMods), pcmRamp(64)), 0, "resolve encima");
}

/// Un preset con zona GLOBAL de `globalMods` moduladores distintos y `zones` zonas con instrumento (una region cada una): el
/// preset se mezcla contra si mismo en `resolve` y la base crece mientras se mezcla, asi que |base al entrar| = 0 no es costo 0.
FontDef presetGlobalSelfMergeDef(int zones, int globalMods) {
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(1, Zone{{}});
    def.presets[0].zones.resize(1 + zones, Zone{{instrument(0)}});
    for (int i = 0; i < globalMods; ++i) def.presetZoneMods[{0, 0}].push_back(distinctModulator(i));
    return def;
}

constexpr int kSelfMergeZones = 3;

bool selfMergeWithin(int globalMods) {
    const FontDef def = presetGlobalSelfMergeDef(kSelfMergeZones, globalMods);
    // El preset: vacio <- global (G^2) ; instrumento <- preset (d x G + G^2); la zona de preset no trae nada.
    const uint64_t d = wma::sfmod::defaultModulators().size();
    const uint64_t perRegion = mergeWork(0, globalMods) + mergeWork(d, globalMods);
    return kSelfMergeZones * perRegion <= workLimitOf(def);
}

// Bug que atrapa (revision de S5, B1): `mergeReplacing(preset, presetGlobal)` con la base VACIA cobraba 0 y hacia G^2/2
// comparaciones: la unidad |base al entrar| x |incoming| no ve lo que la propia mezcla agrega. Con G distintos y pocas zonas
// el trabajo real crece con G^2 y los copiados (R x G) no se acercan a su limite.
TEST(LoadBudgetModulators, AC_048_12_AGlobalZoneMergedAgainstItselfJustUnderTheLimitLoads) {
    const int g = lastTrue(1, 5000, selfMergeWithin);
    ASSERT_GT(g, 100);
    const FontDef def = presetGlobalSelfMergeDef(kSelfMergeZones, g);
    ASSERT_LE(static_cast<uint64_t>(kSelfMergeZones) * g, kModCopiedFloor) << "premisa: lo copiado no es lo que corta";
    expectLoads(build(def, pcmRamp(64)), "global contra si misma debajo");
}

TEST(LoadBudgetModulators, AC_048_12_AGlobalZoneMergedAgainstItselfJustOverTheLimitIsRejected) {
    const int g = lastTrue(1, 5000, selfMergeWithin) + 1;
    ASSERT_FALSE(selfMergeWithin(g));
    expectRejectedBeforeAsking(build(presetGlobalSelfMergeDef(kSelfMergeZones, g), pcmRamp(64)), 0, "global contra si misma encima");
}

/// Una pbag con `pgens` generadores GenInstrument que apuntan al MISMO instrumento, que tiene una sola zona (global, sin muestra)
/// con `globalMods` moduladores: ninguna region sale, y el lector copia la global del instrumento una vez por GenInstrument.
FontDef instrumentGlobalPerGenDef(int pgens, int globalMods) {
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(1, Zone{});
    def.presets[0].zones[0].gens.assign(pgens, instrument(0));
    def.instruments[0].zones.assign(1, Zone{{}});
    def.instrumentZoneMods[{0, 0}].assign(globalMods, sameModulator());
    return def;
}

constexpr int kGlobalPerGenMods = 1000;

// Bug que atrapa (revision de S5, B2): la copia de `instGlobalMods` se hacia en cada GenInstrument y sólo se cobraba si salia una
// region: P x G copias sin cobrar (sin regiones el presupuesto no las veia). Aca P x G = 1 M justo debajo (carga) y +1 pgen (rechaza).
TEST(LoadBudgetModulators, AC_048_12_InstrumentGlobalCopiedPerGenInstrumentJustUnderTheLimitLoads) {
    const int p = static_cast<int>(kModCopiedFloor / kGlobalPerGenMods);
    expectLoads(build(instrumentGlobalPerGenDef(p, kGlobalPerGenMods), pcmRamp(64)), "global por GenInstrument debajo");
}

TEST(LoadBudgetModulators, AC_048_12_InstrumentGlobalCopiedPerGenInstrumentJustOverTheLimitIsRejected) {
    const int p = static_cast<int>(kModCopiedFloor / kGlobalPerGenMods) + 1;
    const std::vector<uint8_t> font = build(instrumentGlobalPerGenDef(p, kGlobalPerGenMods), pcmRamp(64));
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font";
    if (sf) tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "global por GenInstrument encima");
}

// ---- D4: «antes de pedir» sobre lo que el lector y `resolve` efectivamente hicieron ---------------------------------------------
//
// `expectRejectedBeforeAsking(…, 0, …)` no mira nada del lector (el techo 0 apaga la comparacion con el pedido mayor): un lector que
// cobrara DESPUES de copiar rechazaria igual. Estos miran lo materializado: `LoadBudget::materialized*` se anota despues de cada
// copia, asi que una guarda tardia deja lo copiado por encima de lo cobrado.

/// Lee los moduladores de `font` con el presupuesto de `forHydra` y `memoryLimit`, y verifica lo materializado.
void expectReaderRejectsBeforeCopying(const std::vector<uint8_t>& font, uint64_t memoryLimit, const char* what) {
    const Exact exact(font);
    wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(exact.bytes.get(), exact.size), memoryLimit);
    const auto regions = wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size, &budget);
    EXPECT_TRUE(budget.exceeded) << what << ": el lector no rechazo";
    EXPECT_TRUE(regions.empty()) << what << ": el lector devolvio regiones de un font que rechazo";
    EXPECT_LE(budget.copied, budget.copiedLimit) << what;
    EXPECT_LE(budget.memory, budget.memoryLimit) << what;
    EXPECT_LE(budget.materialized, budget.copied) << what << ": copio moduladores que no habia cobrado";
    EXPECT_LE(budget.materializedBytes, budget.memory) << what << ": reservo bytes que no habia cobrado";
}

// Bug que atrapa: el lector copia y despues cobra (o cobra una cota menor que lo que copia): lo materializado pasa de lo cobrado
// aunque el font se rechace igual.
TEST(LoadBudgetBeforeAsking, AC_048_12_TheReaderChargesTheGlobalCopyBeforeMakingIt) {
    expectReaderRejectsBeforeCopying(build(instrumentGlobalPerGenDef(1001, kGlobalPerGenMods), pcmRamp(64)), UINT64_MAX, "copiados de la global");
}

TEST(LoadBudgetBeforeAsking, AC_048_12_TheReaderChargesTheRegionCopiesBeforeMakingThem) {
    expectReaderRejectsBeforeCopying(build(copiedModsDef(kModRegions, 300), pcmRamp(64)), UINT64_MAX, "copiados por region");
}

TEST(LoadBudgetBeforeAsking, AC_048_12_TheReaderChargesMemoryBeforeMakingTheCopies) {
    // Lo que cabe: ni siquiera la primera global de 1000 moduladores (10 kB).
    expectReaderRejectsBeforeCopying(build(instrumentGlobalPerGenDef(2, kGlobalPerGenMods), pcmRamp(64)), 5000, "memoria de la global");
    expectReaderRejectsBeforeCopying(build(copiedModsDef(10, 100), pcmRamp(64)), 5000, "memoria de la region");
}

// Bug que atrapa: un merge que corre y despues cobra: la base cambia (y el trabajo ya se hizo) aunque `resolve` abandone.
TEST(LoadBudgetBeforeAsking, AC_048_12_AMergeOverTheWorkLimitDoesNotRun) {
    using namespace wma::sfmod;
    std::vector<Modulator> incoming;
    for (int i = 0; i < 20; ++i) incoming.push_back(Modulator{0x0502, static_cast<uint16_t>(100 + i), 1, 0, 0});
    const std::vector<Modulator> base = {Modulator{0x0502, 7, 3, 0, 0}};

    std::vector<Modulator> replaced = base;
    detail::WorkMeter tight;
    tight.limit = mergeWork(base.size(), incoming.size()) - 1;
    EXPECT_FALSE(detail::mergeReplacing(replaced, incoming, nullptr, &tight));
    EXPECT_TRUE(tight.exceeded);
    EXPECT_EQ(tight.used, 0u) << "cobro algo de un merge que rechazo";
    EXPECT_EQ(replaced.size(), base.size()) << "mergeReplacing corrio aunque se paso del limite";

    std::vector<Modulator> added = base;
    detail::WorkMeter tightAdd;
    tightAdd.limit = mergeWork(base.size(), incoming.size()) - 1;
    EXPECT_FALSE(detail::mergeAdding(added, incoming, &tightAdd));
    EXPECT_EQ(added.size(), base.size()) << "mergeAdding corrio aunque se paso del limite";

    // Justo en el limite corre, y cobra exactamente la unidad.
    std::vector<Modulator> exact = base;
    detail::WorkMeter fits;
    fits.limit = mergeWork(base.size(), incoming.size());
    EXPECT_TRUE(detail::mergeReplacing(exact, incoming, nullptr, &fits));
    EXPECT_EQ(fits.used, mergeWork(base.size(), incoming.size()));
    EXPECT_EQ(exact.size(), base.size() + incoming.size());
}

// Un producto que no cabe en 64 bits satura y se rechaza (no da la vuelta a un numero chico).
TEST(LoadBudgetBeforeAsking, AC_048_12_TheWorkMeterDoesNotOverflow) {
    wma::sfmod::detail::WorkMeter meter;
    meter.limit = UINT64_MAX - 1;
    EXPECT_FALSE(meter.charge(UINT64_MAX / 2 + 1, 4));
    wma::sfmod::detail::WorkMeter big;
    big.limit = UINT64_MAX - 1;
    EXPECT_FALSE(big.charge(UINT64_MAX, UINT64_MAX));
}

// `modNdx` de pbag / ibag: monotono no decreciente y dentro de su tabla, como S2 hizo con `genNdx` (`tsf_hydra_valid`). tsf
// no mira los moduladores (los TODO de `tsf_load_presets`), asi que el font carga en tsf y lo rechaza el lector.
enum class ModNdxFault { Backwards, PastTheTable };

std::vector<uint8_t> modNdxFont(bool inInstrument, ModNdxFault fault) {
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(2, Zone{{instrument(0)}});
    def.instruments[0].zones.assign(2, Zone{{sampleId(0)}});
    // Zona 0: dos moduladores; zona 1: uno. Los modNdx validos son [0, 2, 3] (el terminal cierra en 3).
    auto& zoneMods = inInstrument ? def.instrumentZoneMods : def.presetZoneMods;
    zoneMods[{0, 0}] = {sameModulator(), distinctModulator(1)};
    zoneMods[{0, 1}] = {distinctModulator(2)};
    Hydra h = hydra(def);
    std::vector<uint8_t>& bags = inInstrument ? h.ibag : h.pbag;  // registros de 4 bytes: genNdx, modNdx
    auto setModNdx = [&](size_t bag, uint16_t v) { bags[bag * 4 + 2] = static_cast<uint8_t>(v & 0xFF); bags[bag * 4 + 3] = static_cast<uint8_t>(v >> 8); };
    if (fault == ModNdxFault::Backwards) { setModNdx(0, 2); setModNdx(1, 0); }  // 2, 0, 3: baja, y todos dentro de la tabla
    else setModNdx(2, 0xFFFF);                                                  // 0, 2, 65535: sube monotono y se pasa de la tabla
    return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h)});
}

class ModNdx : public ::testing::TestWithParam<std::tuple<bool, ModNdxFault>> {};

// Bug que atrapa: un modNdx que retrocede o se pasa de la tabla hace que `modulatorRange` lea [lo, hi) al reves o
// hasta 65535 registros: moduladores de otra zona en la region equivocada (o la copia por region multiplicada sin tope).
TEST_P(ModNdx, AC_048_12_ANonMonotoneOrOutOfTableModNdxIsRejected) {
    const auto [inInstrument, fault] = GetParam();
    const std::vector<uint8_t> font = modNdxFont(inInstrument, fault);
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font";
    if (sf) tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "modNdx");
}

TEST(ModNdxControl, AC_048_12_TheSameFontWithValidModNdxLoads) {
    // El control positivo: sin el parche del bag, los mismos moduladores cargan (si no, los rojos de arriba no dicen nada).
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(2, Zone{{instrument(0)}});
    def.instruments[0].zones.assign(2, Zone{{sampleId(0)}});
    def.instrumentZoneMods[{0, 0}] = {sameModulator(), distinctModulator(1)};
    def.instrumentZoneMods[{0, 1}] = {distinctModulator(2)};
    expectLoads(build(def, pcmRamp(64)), "modNdx valido");
}

INSTANTIATE_TEST_SUITE_P(Tsf, ModNdx,
                         ::testing::Combine(::testing::Bool(), ::testing::Values(ModNdxFault::Backwards, ModNdxFault::PastTheTable)),
                         [](const ::testing::TestParamInfo<std::tuple<bool, ModNdxFault>>& i) {
                             return std::string(std::get<0>(i.param) ? "ibag" : "pbag") +
                                    (std::get<1>(i.param) == ModNdxFault::Backwards ? "_backwards" : "_past_table");
                         });

// =====================================================================================================================
// L6 — T: el pico de lo que pide la carga (D12, T)
// =====================================================================================================================

struct CeilingGuard {
    explicit CeilingGuard(size_t bytes) { tsf_ext_probe_set_load_ceiling(bytes); }
    ~CeilingGuard() { tsf_ext_probe_set_load_ceiling(0); }
};

/// El pico de la carga de `font` con el techo de produccion, medido con la sonda.
size_t measuredPeak(const std::vector<uint8_t>& font) {
    const Exact exact(font);
    const size_t before = tsf_ext_probe_live_bytes();
    tsf_ext_probe_reset();
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr);
    const size_t peak = tsf_ext_probe_peak_live_bytes() - before;
    if (sf) tsf_close(sf);
    return peak;
}

constexpr int kCeilingOggs = 20;  // 20 x 11072 floats: unos 0,9 MB de floats y el buffer de 1 MiB de stb

// Lo que afirma: el techo es el que pone la sonda (o 640 MiB si no hay uno): un test no puede pedir 640 MiB en el CI.
// 🔴 Contra master queda rojo: el techo de produccion todavia no existe (el stub devuelve 0); la fase B lo hace valer.
TEST(LoadCeiling, AC_048_8_TheProductionCeilingIs640MiB) {
    const CeilingGuard guard(0);
    EXPECT_EQ(tsf_ext_probe_load_ceiling(), kCeilingBytes);
    const CeilingGuard lowered(123456);
    EXPECT_EQ(tsf_ext_probe_load_ceiling(), 123456u);
}

// Bug que atrapa: un techo que cuenta de menos (olvida el buffer de stb, el `smpl` crudo o el hydra) rechaza lo que cabe;
// con 1/64 de holgura (el techo vale el pico medido mas un 1,6 %) el font carga.
TEST(LoadCeiling, AC_048_8_ALoadJustUnderTheCeilingLoads) {
    const OggOpensUnlimited unlimited;
    uint64_t smplBytes = 0;
    const std::vector<uint8_t> font = repeatedOggFont(kCeilingOggs, 0, &smplBytes);
    const size_t peak = measuredPeak(font);
    ASSERT_GT(peak, 1024u * 1024u) << "premisa: el pico incluye el buffer de 1 MiB de stb";
    const CeilingGuard guard(peak + peak / 64);
    expectLoads(font, "bajo el techo");
}

/// Un techo con que `font` NO carga y que queda a menos de 4 kB del minimo con que carga (busqueda binaria sobre la sonda): desde
/// D3 el crecimiento de los floats se acota a lo que queda de T, asi que ya no es el pico medido con el techo de produccion
/// (que incluye el paso doblado del ultimo crecimiento). Se afloja a 4 kB para que el test cueste 8 cargas y no 20.
size_t ceilingJustUnderWhatTheLoadNeeds(const std::vector<uint8_t>& font, size_t peak) {
    size_t lo = peak / 2, hi = peak;  // `hi` carga, `lo` no
    while (hi - lo > 4096) {
        const size_t mid = lo + (hi - lo) / 2;
        const CeilingGuard guard(mid);
        const Exact exact(font);
        tsf* sf = exact.load();
        if (sf) { tsf_close(sf); hi = mid; } else { lo = mid; }
    }
    return lo;
}

// Bug que atrapa: un techo que no se aplica (hoy nadie lo lee), o que se aplica DESPUES de pedir: la carga que pasa de T
// se rechaza antes de la reserva que lo cruza, y el font anterior queda. Menos de 4 kB bajo lo que la carga necesita.
TEST(LoadCeiling, AC_048_8_ALoadJustOverTheCeilingIsRejectedBeforeAsking) {
    const OggOpensUnlimited unlimited;
    uint64_t smplBytes = 0;
    const std::vector<uint8_t> font = repeatedOggFont(kCeilingOggs, 0, &smplBytes);
    const size_t peak = measuredPeak(font);
    const size_t ceiling = ceilingJustUnderWhatTheLoadNeeds(font, peak);
    ASSERT_GT(ceiling, 1024u * 1024u) << "premisa: el techo minimo incluye el buffer de 1 MiB de stb";
    const CeilingGuard guard(ceiling);
    expectRejectedBeforeAsking(font, ceiling, "sobre el techo");
}

// Bug que atrapa: tsf carga bajo T, pero el lector y la tabla de moduladores reservan por su cuenta (R x G copias y las listas
// de la tabla) sin descontar lo que tsf ya dejo residente: la suma pasa de T aunque cada parte este bajo su limite. El techo
// se fija en el pico de tsf + 1/64, asi que lo que queda para el lector (T - residente) es del orden de la hydra y los MB de
// la tabla no caben; el mismo font con el T de produccion carga (control). Los copiados (100 k) y el trabajo de `resolve`
// (11 M) quedan bajo sus limites: lo que rechaza es la memoria.
TEST(LoadCeiling, AC_048_12_ModulatorsThatDoNotFitInWhatTsfLeavesOfTAreRejected) {
    const std::vector<uint8_t> font = build(copiedModsDef(1000, 100), pcmRamp(64));
    expectLoads(font, "T de produccion");
    const size_t peak = measuredPeak(font);
    const CeilingGuard guard(peak + peak / 64);
    const Exact exact(font);
    tsf* sf = exact.load();
    ASSERT_NE(sf, nullptr) << "premisa: tsf carga bajo el techo";
    EXPECT_LT(tsf_ext_load_headroom(sf), 1024u * 1024u) << "premisa: lo que queda de T es poco";
    tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "moduladores sobre T");
}

// Bug que atrapa (revision de S5, D3): el paso de crecimiento de los floats se recortaba al limite de floats pero no a lo que
// queda de T: un SF3 cuyo `need` cabe en T se rechazaba porque el paso (el doble, hasta 1 Mi floats) no cabia. El techo se fija
// 100 kB debajo del pico medido (el paso de 1 MiB) y por encima de lo que el font necesita (886 kB de floats).
TEST(LoadCeiling, AC_048_8_AStepThatDoesNotFitInTButTheNeedDoesLoads) {
    const OggOpensUnlimited unlimited;
    uint64_t smplBytes = 0;
    const std::vector<uint8_t> font = repeatedOggFont(kCeilingOggs, 0, &smplBytes);
    const size_t peak = measuredPeak(font);
    const uint64_t needBytes = (static_cast<uint64_t>(kCeilingOggs) * kControlOggFrames + 1) * sizeof(float);
    ASSERT_GT(peak, needBytes);
    const size_t ceiling = peak - 100000;
    ASSERT_LT(needBytes + 4096, 1024u * 1024u - 100000u) << "premisa: el need cabe, el paso doblado (1 MiB) no";
    const CeilingGuard guard(ceiling);
    expectLoads(font, "need bajo T, paso sobre T");
}

// El pedido mayor de la carga de un SF2 es el buffer de floats, exacto: (smpl / 2 + 1) floats (la guarda de D5), sin pasos ni
// holguras: la inicial de ~4x que se recortaba despues pedia 740 MB en FluidR3.
TEST(LoadCeiling, AC_048_8_AnSf2LargestRequestIsExactlyItsFloatsPlusTheGuard) {
    constexpr uint32_t kFrames = 1u << 20;
    const Exact exact(build(singleSample(pcmSample(kFrames)), pcmRamp(kFrames)));
    tsf_ext_probe_reset();
    tsf* sf = exact.load();
    ASSERT_NE(sf, nullptr);
    EXPECT_EQ(tsf_ext_probe_largest_request(), (static_cast<size_t>(kFrames) + 1) * sizeof(float));
    tsf_close(sf);
}

// =====================================================================================================================
// (pendiente (a) de S4) paridad de `regionNum` y del lector cuando la primera pbag trae un instrumento fuera de rango
// =====================================================================================================================

// Bug que atrapa: tsf toma la primera pbag como zona GLOBAL si su instrumento esta fuera de rango (`continue` antes de
// `hadGenInstrument = 1`); el lector (`hadInstrument = true` antes del `continue`) no: el rango [40,80] de esa zona no filtra
// en el lector, el indice de region se corre y los moduladores caen en la region equivocada. 🔴 Rojo contra master:
// tsf cuenta 1 region y el lector 2, y la zona global de moduladores no llega a ninguna.
TEST(RegionParity, AC_048_9_AFirstZoneWithAnOutOfRangeInstrumentIsTheGlobalZoneForTheReaderToo) {
    FontDef def;
    def.presets.push_back({"P", 0, 0, {Zone{{keyRange(40, 80), instrument(7)}}, Zone{{instrument(0)}}}});
    def.instruments.push_back({"I0", {Zone{{keyRange(0, 30), sampleId(0)}}, Zone{{keyRange(50, 60), sampleId(0)}}}});
    def.samples.push_back(pcmSample(64));
    def.presetZoneMods[{0, 0}] = {sameModulator()};
    const Exact font(build(def, pcmRamp(64)));

    tsf* f = font.load();
    ASSERT_NE(f, nullptr);
    const int regionNum = tsf_ext_preset_region_count(f, 0);
    tsf_close(f);
    ASSERT_EQ(regionNum, 1) << "premisa: la zona [0,30] queda fuera del [40,80] de la zona global";

    const auto regions = wma::sfmod::readRegionModulators(font.bytes.get(), font.size);
    EXPECT_EQ(static_cast<int>(regions.size()), regionNum) << "el lector cuenta otras regiones que tsf";
    for (const auto& r : regions) {
        EXPECT_EQ(r.scopes.presetGlobal.size(), 1u) << "region " << r.regionIndex << ": el modulador de la zona global de preset no llega";
    }
}

// =====================================================================================================================
// Mutacion de S5 (5.9): cada limite en su punto exacto y los que escalan con los registros del hydra
//
// Los tests de arriba cortan por busqueda con un paso grueso (una zona, un instrumento) o con el piso de cada limite: un limite
// movido por menos que el paso (`>` por `>=`, 64 por 65) o que solo manda cuando el hydra tiene muchos registros (el 64 x registros
// de visitas, copiados y trabajo, que el piso tapa hasta ~16 k / ~250 k registros) no se ve. Estos ajustan el font hasta el borde
// (unidad de visita, un `shdr` de relleno, el tamaño del archivo al byte) y arman hydras con cientos de miles de registros.
// =====================================================================================================================

/// `n` muestras PCM de relleno: cada una es un registro `shdr` (cuenta en `hydraRecords`) y no produce nada mas.
FontDef withPadRecords(FontDef def, int n) {
    def.samples.insert(def.samples.end(), static_cast<size_t>(n), pcmSample(1));
    return def;
}

// ---- floats: el limite al float ------------------------------------------------------------------------------------

/// Un Ogg (11072 floats), 125 PCM de smpl/2 = 4100 floats y un PCM de 1228 + `extra` floats sobre un `smpl` de 8200 bytes: 11072 +
/// 512500 + 1228 = 524800 = 64 x 8200, EXACTO el limite de D2. Antes del ultimo PCM la capacidad es de 524288 floats y lleva 523572:
/// el ultimo crecimiento (el unico que cruza la capacidad) pide `need` == el limite, con `extra` = 0, y uno mas con `extra` = 1.
std::vector<uint8_t> floatsAtTheLimitFont(int extra, uint64_t* smplBytes) {
    std::vector<uint8_t> smpl = controlOgg();
    const uint32_t oggBytes = static_cast<uint32_t>(smpl.size());
    constexpr uint32_t kPcmFrames = 4100;
    smpl.resize(2 * kPcmFrames, 0);
    *smplBytes = smpl.size();
    FontDef def = singleSample(oggSample(oggBytes));
    for (int i = 0; i < 125; ++i) def.samples.push_back(pcmSample(kPcmFrames));
    def.samples.push_back(pcmSample(1228 + extra));
    def.eosStart = kPcmFrames;
    return build(def, smpl);
}

// Bug que atrapa: un limite de floats que rechaza el ultimo (`need >= limite` en el crecimiento, el limite de bytes sin la muestra de
// guarda de D5, un paso acotado a limite - 1): la carga cuyo ultimo float es el del limite cae, y un float mas pasa.
TEST(LoadBudgetFloats, AC_048_8_FloatsExactlyAtTheLimitLoadAndOneMoreIsRejected) {
    uint64_t smplBytes = 0;
    expectLoads(floatsAtTheLimitFont(0, &smplBytes), "floats == 64 x smpl");
    ASSERT_EQ(smplBytes, 8200u);
    ASSERT_EQ(kControlOggFrames + 125u * (smplBytes / 2) + 1228u, kFloatsPerSmplByte * smplBytes) << "premisa: el font produce EXACTO el limite";
    expectRejectedBeforeAsking(floatsAtTheLimitFont(1, &smplBytes), sizeof(float) * kFloatsPerSmplByte * smplBytes, "floats == limite + 1");
}

// ---- visitas ------------------------------------------------------------------------------------------------------

/// El font de visitas justo en `limit` + `over` visitas: el relleno son generadores de preset sin efecto (una visita cada uno).
FontDef visitsAtDef(int over, uint64_t* visits) {
    const int p = lastTrue(1, 2000, visitsWithin);
    FontDef def = disjointRangesDef(p, kVisitInstZones);
    const uint64_t slack = kVisitsFloor - visitsOf(def);
    def.presets[0].zones[0].gens.insert(def.presets[0].zones[0].gens.begin(), static_cast<size_t>(slack + over), Gen{48, 0});
    *visits = visitsOf(def);
    return def;
}

// Bug que atrapa: un chequeo de visitas que corta una antes (`>=`) o un bucle que no cuenta (pbag, pgen, ibag, igen): con el font
// en EXACTAMENTE 1 M visitas carga, y con una mas rechaza. La busqueda por zonas no llega: cada zona suma 1202 visitas.
TEST(LoadBudgetVisits, AC_048_8_ExactlyTheLimitLoadsAndOneMoreVisitIsRejected) {
    uint64_t visits = 0;
    const FontDef atLimit = visitsAtDef(0, &visits);
    ASSERT_EQ(visits, kVisitsFloor);
    ASSERT_LE(kVisitsPerRecord * hydraRecords(atLimit), kVisitsFloor) << "premisa: el piso de 1 M es el limite";
    expectLoads(build(atLimit, pcmRamp(64)), "1 M visitas");
    const FontDef over = visitsAtDef(1, &visits);
    ASSERT_EQ(visits, kVisitsFloor + 1);
    expectRejectedBeforeAsking(build(over, pcmRamp(64)), kRegionBytesFloor, "1 M + 1 visitas");
}

constexpr int kPadForVisits = 20000;  // 64 x ~22 k registros = 1,4 M: manda el 64 x registros, no el piso

bool paddedVisitsWithin(int presetZones) {
    const FontDef def = withPadRecords(disjointRangesDef(presetZones, kVisitInstZones), kPadForVisits);
    return visitsOf(def) <= std::max<uint64_t>(kVisitsFloor, kVisitsPerRecord * hydraRecords(def));
}

// Bug que atrapa: el limite de visitas sin su parte por registros (64 x registros del hydra, contando los `shdr`): un font grande y
// legitimo con un instrumento compartido se rechazaria; con 65 o 63 el corte se corre un registro por cada uno de sus ~22 k.
TEST(LoadBudgetVisits, AC_048_8_TheLimitScalesWithTheRecordsOfTheHydraUnder) {
    const int p = lastTrue(1, 2000, paddedVisitsWithin);
    const FontDef def = withPadRecords(disjointRangesDef(p, kVisitInstZones), kPadForVisits);
    ASSERT_GT(visitsOf(def), kVisitsFloor) << "premisa: manda 64 x registros, no el piso";
    ASSERT_GT(visitsOf(def), (kVisitsPerRecord - 1) * hydraRecords(def)) << "premisa: pasa de 63 x registros";
    expectLoads(build(def, pcmRamp(64)), "visitas, 64 x registros debajo");
}

TEST(LoadBudgetVisits, AC_048_8_TheLimitScalesWithTheRecordsOfTheHydraOver) {
    const int p = lastTrue(1, 2000, paddedVisitsWithin) + 1;
    const FontDef def = withPadRecords(disjointRangesDef(p, kVisitInstZones), kPadForVisits);
    ASSERT_GT(visitsOf(def), kVisitsPerRecord * hydraRecords(def));
    ASSERT_LE(visitsOf(def), (kVisitsPerRecord + 1) * hydraRecords(def)) << "premisa: no pasa ni de 65 x registros";
    expectRejectedBeforeAsking(build(def, pcmRamp(64)), kRegionBytesFloor, "visitas, 64 x registros encima");
}

// ---- bytes de regiones: el archivo, al byte ---------------------------------------------------------------------------

/// Un font de mas de 16 MiB con regiones de `regionBytes` bytes y un archivo de `regionBytes + delta`: el smpl se rellena hasta
/// que el archivo pese eso.
bool regionsAsBigAsTheFileFont(int64_t delta, std::vector<uint8_t>* font, uint64_t* regionBytes) {
    const uint64_t rs = tsf_ext_probe_region_bytes();
    const int presetZones = static_cast<int>((kRegionBytesFloor + kMiB) / rs / kRegionInstZones) + 1;
    const FontDef def = crossingRegionsDef(presetZones, kRegionInstZones);
    *regionBytes = static_cast<uint64_t>(presetZones) * kRegionInstZones * rs;
    const int64_t smplBytes = static_cast<int64_t>(*regionBytes) + delta - static_cast<int64_t>(build(def, pcmRamp(0)).size());
    if (smplBytes < 128 || smplBytes % 2) return false;
    *font = build(def, pcmRamp(static_cast<uint32_t>(smplBytes / 2)));
    return font->size() == *regionBytes + delta;
}

// Bug que atrapa: el limite de bytes de regiones sin su parte por archivo (max(16 MiB, el archivo)): un font de mas de 16 MiB con
// regiones del tamaño del archivo se rechazaria; o contado con un encabezado de menos (+8 en vez de los 12 de «RIFF», el largo y «sfbk»:
// el limite queda en archivo - 4): las regiones == archivo se rechazarian. El archivo mide siempre un numero par (el relleno de
// RIFF), asi que el escalon mas chico es 2 bytes: archivo + 2 carga, archivo exacto carga, archivo - 2 rechaza.
TEST(LoadBudgetRegionBytes, AC_048_8_RegionsAsBigAsTheFileInAFileOverTheFloorLoad) {
    for (const int64_t delta : {2, 0}) {
        std::vector<uint8_t> font;
        uint64_t regionBytes = 0;
        ASSERT_TRUE(regionsAsBigAsTheFileFont(delta, &font, &regionBytes));
        ASSERT_GT(regionBytes, kRegionBytesFloor) << "premisa: el piso de 16 MiB no cubre estas regiones";
        expectLoads(font, delta ? "regiones == archivo - 2" : "regiones == archivo");
    }
}

TEST(LoadBudgetRegionBytes, AC_048_8_RegionsTwoBytesOverTheFileAreRejectedBeforeAsking) {
    std::vector<uint8_t> font;
    uint64_t regionBytes = 0;
    ASSERT_TRUE(regionsAsBigAsTheFileFont(-2, &font, &regionBytes));
    ASSERT_GT(regionBytes, kRegionBytesFloor) << "premisa: el piso de 16 MiB no cubre estas regiones";
    // Sin techo de pedido: el mayor es el buffer de floats del `smpl` (2 x el archivo), que no es lo que se mide aca.
    expectRejectedBeforeAsking(font, 0, "regiones == archivo + 2");
}

// ---- moduladores: 64 x registros de copiados y de trabajo -------------------------------------------------------------

// Bug que atrapa: el limite de copiados o el de trabajo de `resolve` sin su parte por registros (64 x registros del hydra, contando los
// `shdr`), o con 63 / 65. Se mide en el presupuesto que arma el lector (`forHydra`), sobre hydras de 40 k y 300 k registros: el 64 x
// registros solo manda por encima de ~16 k (copiados, piso de 1 M) y ~250 k (trabajo, piso de 16 M), y cargar un font asi para cortar
// por trabajo cuesta ~20 s con sanitizers.
TEST(LoadBudgetModulators, AC_048_12_TheCopiedAndWorkLimitsScaleWithTheRecordsOfTheHydra) {
    for (const int pad : {0, 40000, 300000}) {
        const std::vector<uint8_t> font = build(withPadRecords(copiedModsDef(10, 2), pad), pcmRamp(64));
        const uint64_t records = hydraRecords(withPadRecords(copiedModsDef(10, 2), pad));
        const wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(font.data(), font.size()), UINT64_MAX);
        EXPECT_EQ(budget.copiedLimit, std::max<uint64_t>(kModCopiedFloor, kModCopiedPerRecord * records)) << pad << " registros de relleno";
        EXPECT_EQ(budget.work.limit, std::max<uint64_t>(kResolveWorkFloor, kResolvePerRecord * records)) << pad << " registros de relleno";
        if (pad == 300000) {
            EXPECT_GT(kResolvePerRecord * records, kResolveWorkFloor) << "premisa: con 300 k registros manda el 64 x registros";
        }
    }
}

// ---- memoria del lector y la tabla: el modelo de lo que cobran -------------------------------------------------------

/// El minimo `memoryBudget` con el que la tabla acepta `font` (busqueda binaria: aceptar es monotono en el presupuesto).
uint64_t minimalMemoryBudget(const std::vector<uint8_t>& font) {
    const auto accepts = [&](uint64_t budget) {
        wma::sfmod::ModulatorTable table;
        return table.buildFromFontBytes(font.data(), font.size(), budget);
    };
    uint64_t lo = 0, hi = uint64_t{1} << 32;  // `lo` rechaza, `hi` acepta
    if (!accepts(hi)) return 0;
    while (hi - lo > 1) {
        const uint64_t mid = lo + (hi - lo) / 2;
        if (accepts(mid)) hi = mid; else lo = mid;
    }
    return hi;
}

// Lo que cobra la memoria de D13 y D14, desde la definicion: el lector, el orden de los presets (claves y lugares), por cada materializacion de una zona global (sizeof(Modulator) por
// modulador) y por cada region (3 entradas de `RegionModulators`, las del vector de salida mientras crece, y los copiados de sus
// cuatro ambitos); la tabla, la lista de cada region (defaults + ambitos), el vector por preset, los moduladores del archivo y los
// tres vectores del mayor `resolve`.
// Bug que atrapa: un termino que falta o se achica (lo de la tabla, `fileModulatorCount`, el factor 3, los copiados de una zona o de
// la global del preset): el lector o la tabla reservan mas de lo que cobraron y la suma pasa de T sin que nada lo vea.
TEST(LoadBudgetModulators, AC_048_12_TheMemoryTheReaderAndTheTableChargeIsTheModel) {
    using namespace wma::sfmod;
    constexpr int kRegions = 6, kPresetGlobal = 3, kPresetZone = 2, kInstGlobal = 4;
    const int zoneMods[kRegions] = {0, 1, 2, 3, 1, 0};
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(2, Zone{});  // [0] la global del preset; [1] la del instrumento
    def.presets[0].zones[1].gens = {instrument(0)};
    def.instruments[0].zones.assign(1 + kRegions, Zone{{sampleId(0)}});
    def.instruments[0].zones[0] = Zone{};    // la global del instrumento
    int next = 0;
    const auto add = [&](std::vector<Mod>& to, int n) { for (int i = 0; i < n; ++i) to.push_back(distinctModulator(next++)); };
    add(def.presetZoneMods[{0, 0}], kPresetGlobal);
    add(def.presetZoneMods[{0, 1}], kPresetZone);
    add(def.instrumentZoneMods[{0, 0}], kInstGlobal);
    for (int r = 0; r < kRegions; ++r) add(def.instrumentZoneMods[{0, 1 + r}], zoneMods[r]);

    const uint64_t d = defaultModulators().size(), sm = sizeof(Modulator);
    // D14: el orden de los presets, por preset: la clave (bank, program, posicion: 8 B) y su lugar ordenado (4 B).
    uint64_t reader = (kPresetGlobal + kInstGlobal) * sm + def.presets.size() * (sizeof(detail::PresetKey) + sizeof(uint32_t)), table = 0, largest = 0, fileMods = kPresetGlobal + kPresetZone + kInstGlobal;
    for (int r = 0; r < kRegions; ++r) {
        const uint64_t scopes = kInstGlobal + kPresetGlobal + zoneMods[r] + kPresetZone;
        reader += 3 * sizeof(RegionModulators) + scopes * sm;
        table += sizeof(RegionModulatorList) + (d + scopes) * sizeof(NoteOnModulator);
        largest = std::max(largest, scopes);
        fileMods += zoneMods[r];
    }
    table += sizeof(std::vector<RegionModulatorList>) + sizeof(std::size_t) + fileMods * sm + 3 * (d + largest) * sm;

    EXPECT_EQ(minimalMemoryBudget(build(def, pcmRamp(64))), reader + table);
}

// Bug que atrapa: `tsf_ext_load_headroom` que devuelve T entero, o un `residentBytes` que no cuenta las muestras, las regiones o los
// presets: el lector y la tabla creerian que tienen mas de lo que queda de T. El residente sale de la sonda (bytes vivos de tsf
// despues de cargar) y el techo se fija a ese residente mas lo que el lector y la tabla cobran, menos 1 byte.
TEST(LoadCeiling, AC_048_12_TheHeadroomIsTMinusWhatTsfLeavesResident) {
    const std::vector<uint8_t> font = build(copiedModsDef(200, 100), pcmRamp(64));
    const Exact exact(font);
    const size_t before = tsf_ext_probe_live_bytes();
    tsf* sf = exact.load();
    ASSERT_NE(sf, nullptr);
    const size_t resident = tsf_ext_probe_live_bytes() - before;
    ASSERT_GT(resident, 0u);
    EXPECT_EQ(tsf_ext_load_headroom(sf), kCeilingBytes - resident);
    tsf_close(sf);

    const uint64_t need = minimalMemoryBudget(font);
    ASSERT_GT(need, 100000u) << "premisa: el lector y la tabla cobran mucho mas de lo que tsf deja de margen";
    {
        const CeilingGuard guard(resident + need - 1);
        tsf* under = exact.load();
        ASSERT_NE(under, nullptr) << "premisa: tsf carga bajo ese techo";
        EXPECT_EQ(tsf_ext_load_headroom(under), need - 1);
        tsf_close(under);
        expectRejectedBeforeAsking(font, 0, "un byte menos de lo que queda de T");
    }
    const CeilingGuard guard(resident + need);
    expectLoads(font, "justo lo que queda de T");
}

// Bug que atrapa: el buffer de floats de un `smpo` (un solo Ogg, crece de a 65536 floats) que no se recorta apenas termina la
// decodificacion: el hydra (que viene despues del `sdta`) se lee con el buffer crecido vivo, y el pico pasa del de la decodificacion
// (el buffer de stb, el primer paso de floats y el `smpl` crudo).
TEST(LoadCeiling, AC_048_8_AnSmpoFontTrimsItsFloatsBeforeTheHydraIsRead) {
    const std::vector<uint8_t> ogg = controlOgg();
    const std::vector<uint8_t> font = build(singleSample(pcmSample(64)), ogg, "smpo");
    const size_t decodePhase = 1024u * 1024u + 65536u * sizeof(float) + ogg.size();
    EXPECT_LE(measuredPeak(font), decodePhase);
}

// ---- la carga rechazada no deja nada --------------------------------------------------------------------------------

// Bug que atrapa: `parseFont` rechaza por el presupuesto del lector pero no cierra el `tsf` que ya cargo: una fuga por cada font
// hostil que se rechaza.
TEST(LoadBudgetRejection, AC_048_7_ARejectedModulatorLoadReleasesWhatTsfLoaded) {
    SoundFontManager manager;
    const Exact base(baseFont());
    ASSERT_TRUE(manager.loadFromMemory(base.bytes.get(), static_cast<int>(base.size), 44100));
    const long live = tsf_ext_probe_live_allocations();
    const Exact hostile(build(instrumentGlobalPerGenDef(1001, kGlobalPerGenMods), pcmRamp(64)));
    EXPECT_FALSE(manager.loadFromMemory(hostile.bytes.get(), static_cast<int>(hostile.size), 44100));
    EXPECT_EQ(tsf_ext_probe_live_allocations(), live) << "el tsf del font rechazado quedo vivo";
}

// ---- un bad_alloc no sale de la carga -------------------------------------------------------------------------------

// Bug que atrapa: un pedido que el presupuesto dejo pasar y el heap no pudo dar sale como `std::bad_alloc` de la tabla (sin catch,
// o sin marcar el rechazo): la tabla tiene que devolver `false` con `rejectedForBudget()`, sea cual sea la reserva que falle.
TEST(LoadBudgetBadAlloc, AC_048_12_ABadAllocBuildingTheTableIsARejectionNotAnException) {
    const std::vector<uint8_t> font = build(copiedModsDef(30, 3), pcmRamp(64));
    int64_t total = 0;
    {
        wma::sfmod::ModulatorTable warmUp;  // los estaticos de la primera construccion (los defaults) no cuentan en las siguientes
        EXPECT_TRUE(warmUp.buildFromFontBytes(font.data(), font.size()));
        wma::sfmod::ModulatorTable table;
        wma_test::armAllocCounter();
        EXPECT_TRUE(table.buildFromFontBytes(font.data(), font.size()));
        total = wma_test::disarmAllocCounter();
    }
    ASSERT_GT(total, 40) << "premisa: la construccion hace muchas reservas";
    for (int64_t k = 1; k <= total; ++k) {
        wma::sfmod::ModulatorTable table;
        bool built = true;
        wma_test::armAllocFailure(k);
        EXPECT_NO_THROW(built = table.buildFromFontBytes(font.data(), font.size())) << "reserva " << k;
        wma_test::disarmAllocCounter();
        EXPECT_FALSE(built) << "reserva " << k << ": construyo con una reserva fallida";
        EXPECT_TRUE(table.rejectedForBudget()) << "reserva " << k;
        EXPECT_EQ(table.regionModulators(0, 0), nullptr) << "reserva " << k << ": quedo una tabla a medias";
    }
}

// Bug que atrapa: un `bad_alloc` al armar el `ActiveFont` o la tabla sale de `loadFromMemory` (al hilo de JNI) en vez de rechazar la
// carga, o la rechaza sin cerrar el `tsf` que ya cargo. Las primeras reservas de C++ despues de que tsf cargo estan dentro del `try`.
TEST(LoadBudgetBadAlloc, AC_048_12_ABadAllocBuildingTheActiveFontRejectsTheLoadAndKeepsThePreviousOne) {
    const std::vector<uint8_t> candidate = build(copiedModsDef(30, 3), pcmRamp(64));
    {
        wma::sfmod::ModulatorTable warmUp;  // los estaticos de la primera construccion (los defaults) no cuentan en las siguientes
        EXPECT_TRUE(warmUp.buildFromFontBytes(candidate.data(), candidate.size()));
    }
    for (int64_t k = 1; k <= 12; ++k) {
        SoundFontManager manager;
        const Exact base(baseFont());
        ASSERT_TRUE(manager.loadFromMemory(base.bytes.get(), static_cast<int>(base.size), 44100));
        tsf* before = manager.getActiveSF();
        const long live = tsf_ext_probe_live_allocations();
        const Exact font(candidate);
        bool accepted = true;
        wma_test::armAllocFailure(k);
        EXPECT_NO_THROW(accepted = manager.loadFromMemory(font.bytes.get(), static_cast<int>(font.size), 44100)) << "reserva " << k;
        wma_test::disarmAllocCounter();
        EXPECT_FALSE(accepted) << "reserva " << k;
        EXPECT_EQ(manager.getActiveSF(), before) << "reserva " << k << ": el font anterior no quedo activo";
        EXPECT_EQ(tsf_ext_probe_live_allocations(), live) << "reserva " << k << ": el tsf del font rechazado quedo vivo";
    }
}

// Bug que atrapa: la misma paridad con el instrumento que es el TERMINAL (EOI, indice == cantidad de instrumentos): tsf lo saltea
// (`>= instNum - 1`) y el lector, con `+ 1 > count`, lo lee como un instrumento (y su `inst[w + 1]` cae fuera del chunk).
TEST(RegionParity, AC_048_9_AFirstZoneWithTheTerminalInstrumentIsTheGlobalZoneForTheReaderToo) {
    FontDef def;
    def.presets.push_back({"P", 0, 0, {Zone{{keyRange(40, 80), instrument(1)}}, Zone{{instrument(0)}}}});
    def.instruments.push_back({"I0", {Zone{{keyRange(0, 30), sampleId(0)}}, Zone{{keyRange(50, 60), sampleId(0)}}}});
    def.samples.push_back(pcmSample(64));
    def.presetZoneMods[{0, 0}] = {sameModulator()};
    const Exact font(build(def, pcmRamp(64)));

    tsf* f = font.load();
    ASSERT_NE(f, nullptr);
    const int regionNum = tsf_ext_preset_region_count(f, 0);
    tsf_close(f);
    ASSERT_EQ(regionNum, 1) << "premisa: la zona [0,30] queda fuera del [40,80] de la zona global";

    const auto regions = wma::sfmod::readRegionModulators(font.bytes.get(), font.size);
    EXPECT_EQ(static_cast<int>(regions.size()), regionNum) << "el lector cuenta otras regiones que tsf";
    for (const auto& r : regions) EXPECT_EQ(r.scopes.presetGlobal.size(), 1u) << "region " << r.regionIndex;
}

// ---- modNdx: los bordes de la validacion y lo que el lector hace solo -----------------------------------------------------

/// El font de `modNdxFont` con los modNdx de los tres bags (dos zonas y el terminal) de pbag o ibag fijados a mano. La tabla tiene 4
/// registros (3 moduladores y el terminal): el terminal de los bags cierra en 3, y 4 es lo que se tolera (apunta al terminal).
std::vector<uint8_t> modNdxBagsFont(bool inInstrument, const std::vector<uint16_t>& modNdx, bool phdrTerminalPastTheBags = false) {
    FontDef def = singleSample(pcmSample(64));
    def.presets[0].zones.assign(2, Zone{{instrument(0)}});
    def.instruments[0].zones.assign(2, Zone{{sampleId(0)}});
    auto& zoneMods = inInstrument ? def.instrumentZoneMods : def.presetZoneMods;
    zoneMods[{0, 0}] = {sameModulator(), distinctModulator(1)};
    zoneMods[{0, 1}] = {distinctModulator(2)};
    Hydra h = hydra(def);
    std::vector<uint8_t>& bags = inInstrument ? h.ibag : h.pbag;
    for (size_t bag = 0; bag < modNdx.size(); ++bag) {
        bags[bag * 4 + 2] = static_cast<uint8_t>(modNdx[bag] & 0xFF);
        bags[bag * 4 + 3] = static_cast<uint8_t>(modNdx[bag] >> 8);
    }
    if (phdrTerminalPastTheBags) h.phdr[38 + 24] = 100;  // el bagNdx del phdr terminal: mas alla de los bags (tsf rechaza este font)
    return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h)});
}

class ModNdxBoundary : public ::testing::TestWithParam<bool> {};

// Bug que atrapa: la validacion de modNdx con un borde corrido: el salto hacia atras entre los DOS ultimos bags (el recorrido que se
// queda corto), o una cota que tolera un registro mas alla del terminal de la tabla.
TEST_P(ModNdxBoundary, AC_048_12_ABackwardsStepBetweenTheLastTwoBagsIsRejected) {
    const std::vector<uint8_t> font = modNdxBagsFont(GetParam(), {0, 3, 2});
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font";
    if (sf) tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "modNdx 0,3,2");
}

TEST_P(ModNdxBoundary, AC_048_12_AModNdxOnePastWhatIsToleratedIsRejected) {
    const std::vector<uint8_t> font = modNdxBagsFont(GetParam(), {0, 2, 5});
    expectRejectedBeforeAsking(font, 0, "modNdx 0,2,5 (tabla de 4)");
}

TEST_P(ModNdxBoundary, AC_048_12_AModNdxPointingAtTheTableTerminalIsTolerated) {
    expectLoads(modNdxBagsFont(GetParam(), {0, 2, 4}), "modNdx 0,2,4 (tabla de 4)");
}

INSTANTIATE_TEST_SUITE_P(Tsf, ModNdxBoundary, ::testing::Bool(),
                         [](const ::testing::TestParamInfo<bool>& i) { return std::string(i.param ? "ibag" : "pbag"); });

// Bug que atrapa: el lector que depende de que quien lo llame le pase un presupuesto ya rechazado: usado solo (sin `LoadBudget`) tiene
// que devolver vacio ante un modNdx hostil, y con un presupuesto ya pasado tambien, aunque el font sea valido.
TEST(ModNdxReader, AC_048_12_TheReaderRefusesAHostileModNdxWithoutABudget) {
    const Exact exact(modNdxBagsFont(false, {2, 0, 3}));
    EXPECT_TRUE(wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size).empty());
}

TEST(ModNdxReader, AC_048_12_TheReaderRefusesAnAlreadyExceededBudget) {
    const Exact exact(modNdxBagsFont(false, {0, 2, 3}));
    EXPECT_FALSE(wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size).empty()) << "control: el font es valido";
    wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(exact.bytes.get(), exact.size), UINT64_MAX);
    ASSERT_FALSE(budget.exceeded);
    budget.exceeded = true;
    EXPECT_TRUE(wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size, &budget).empty());
}

// Bug que atrapa: la validacion que rechaza por un bag que el lector nunca recorre: el phdr terminal que apunta mas alla de los bags
// es cosa de `tsf_hydra_valid` (tsf rechaza el font); el lector no inventa un rechazo por modNdx y lee las zonas que tiene.
TEST(ModNdxReader, AC_048_12_AHydraTsfRejectsAnywayIsNotRejectedForItsModNdx) {
    const Exact exact(modNdxBagsFont(false, {0, 2, 3}, true));
    EXPECT_EQ(wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size).size(), 4u);
}

// =====================================================================================================================
// Segunda revision de S5 (D12, D13): el lector ve el MISMO hydra que tsf, y cuenta sus propias visitas
// =====================================================================================================================

enum class OddChunkAt { TopLevel, InsidePdta, AtTheEnd };

/// `junk` de UN byte, de largo impar: con su relleno en cero (`padded`) o sin el (el escritor que no rellena, que tsf carga).
void putOddJunk(std::vector<uint8_t>& out, bool padded) {
    putFourCC(out, "junk");
    put32(out, 1);
    out.push_back('J');
    if (padded) out.push_back(0);
}

/// El font de `def` con un chunk impar antes del hydra (entre `sdta` y `pdta`), dentro del `pdta` (entre `phdr` y `pbag`) o como el ULTIMO
/// del archivo (sin relleno ni bytes detras: el lector no puede mirar un byte mas alla del buffer; lo caza ASan).
std::vector<uint8_t> fontWithOddChunk(const FontDef& def, OddChunkAt where, bool padded) {
    const Hydra h = hydra(def);
    std::vector<uint8_t> junk;
    putOddJunk(junk, padded);
    if (where == OddChunkAt::TopLevel) return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), junk, pdtaList(h)});
    if (where == OddChunkAt::AtTheEnd) return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h), junk});
    std::vector<uint8_t> chunks;
    putChunk(chunks, "phdr", h.phdr);
    chunks.insert(chunks.end(), junk.begin(), junk.end());
    putChunk(chunks, "pbag", h.pbag); putChunk(chunks, "pmod", h.pmod); putChunk(chunks, "pgen", h.pgen);
    putChunk(chunks, "inst", h.inst); putChunk(chunks, "ibag", h.ibag); putChunk(chunks, "imod", h.imod);
    putChunk(chunks, "igen", h.igen); putChunk(chunks, "shdr", h.shdr);
    return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), listChunk("pdta", chunks)});
}

class OddChunk : public ::testing::TestWithParam<std::tuple<OddChunkAt, bool>> {};

// Bug que atrapa (revision de S5, bloqueante): `findHydra` salteaba SIEMPRE el byte tras un chunk de largo impar; tsf toma ese byte como
// el primero del id siguiente si no es cero (escritor sin relleno). Con un chunk impar sin relleno el lector leia un hydra que tsf nunca
// vio (ni valido ni conto visitas) y lo recorria sin medidor. Los dos tienen que ver el mismo hydra: las mismas regiones y los mismos
// moduladores. Con relleno en cero (el caso normal) siempre coincidieron: es el control.
TEST_P(OddChunk, AC_048_12_TheReaderSeesTheSameHydraAsTsf) {
    const FontDef def = copiedModsDef(3, 2);
    const Exact font(fontWithOddChunk(def, std::get<0>(GetParam()), std::get<1>(GetParam())));
    tsf* f = font.load();
    ASSERT_NE(f, nullptr) << "premisa: tsf carga el font (con o sin relleno)";
    const int regionNum = tsf_ext_preset_region_count(f, 0);
    tsf_close(f);
    ASSERT_EQ(regionNum, 3);

    EXPECT_TRUE(wma::sfmod::findHydra(font.bytes.get(), font.size).complete) << "el lector no encontro el hydra que tsf cargo";
    const auto regions = wma::sfmod::readRegionModulators(font.bytes.get(), font.size);
    ASSERT_EQ(static_cast<int>(regions.size()), regionNum) << "el lector cuenta otras regiones que tsf";
    for (const auto& r : regions) EXPECT_EQ(r.scopes.instrumentGlobal.size(), 2u) << "region " << r.regionIndex;
}

INSTANTIATE_TEST_SUITE_P(Tsf, OddChunk,
                         ::testing::Combine(::testing::Values(OddChunkAt::TopLevel, OddChunkAt::InsidePdta, OddChunkAt::AtTheEnd),
                                            ::testing::Bool()),
                         [](const ::testing::TestParamInfo<std::tuple<OddChunkAt, bool>>& i) {
                             const OddChunkAt at = std::get<0>(i.param);
                             return std::string(at == OddChunkAt::TopLevel ? "top_level" : at == OddChunkAt::InsidePdta ? "inside_pdta" : "at_the_end") +
                                    (std::get<1>(i.param) ? "_padded" : "_unpadded");
                         });

// Bug que atrapa: el lector con un medidor de visitas que cuenta otra unidad que tsf (un bucle sin contar, o contado dos veces), o un
// limite corrido en uno (`>=`): con el limite en EXACTAMENTE las visitas del font carga y con una menos rechaza. La unidad es la de
// tsf: cada iteracion de pbag, pgen, ibag e igen. El limite se fija a mano (determinista): lo que se mide es el contador, no una carga.
class ReaderVisits : public ::testing::TestWithParam<bool> {};  // true: el font produce regiones

TEST_P(ReaderVisits, AC_048_8_TheReaderChargesEachVisitOfItsFourLoopsAndRejectsOneOverTheLimit) {
    const FontDef def = GetParam() ? crossingRegionsDef(3, 4) : disjointRangesDef(3, 4);
    const uint64_t visits = visitsOf(def);
    const Exact font(build(def, pcmRamp(64)));
    const auto run = [&](uint64_t limit, wma::sfmod::LoadBudget* budget) {
        *budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(font.bytes.get(), font.size), UINT64_MAX);
        budget->visitLimit = limit;
        return wma::sfmod::readRegionModulators(font.bytes.get(), font.size, budget);
    };

    wma::sfmod::LoadBudget atLimit;
    const auto regions = run(visits, &atLimit);
    EXPECT_FALSE(atLimit.exceeded) << "rechazo un recorrido que cabe justo";
    EXPECT_EQ(atLimit.visits, visits) << "el lector cuenta otras visitas que tsf";
    EXPECT_EQ(regions.empty(), !GetParam());

    wma::sfmod::LoadBudget over;
    EXPECT_TRUE(run(visits - 1, &over).empty());
    EXPECT_TRUE(over.exceeded) << "un recorrido una visita encima del limite no se rechazo";
    EXPECT_TRUE(over.exceededAny());
}

INSTANTIATE_TEST_SUITE_P(Tsf, ReaderVisits, ::testing::Bool(),
                         [](const ::testing::TestParamInfo<bool>& i) { return std::string(i.param ? "with_regions" : "disjoint_ranges"); });

// Bug que atrapa: el limite de visitas del lector sin su parte por registros (64 x registros del hydra, contando los `shdr`), o sin su
// piso de 1 M, o con 63 / 65: es el MISMO limite que el de tsf (D8), y un font grande y legitimo con un instrumento compartido se
// rechazaria. Sobre hydras de 0, 40 k y 300 k registros: el 64 x registros manda por encima de ~16 k.
TEST(ReaderVisitLimit, AC_048_8_TheReaderLimitIsTheSameAsTsfs) {
    for (const int pad : {0, 40000, 300000}) {
        const FontDef def = withPadRecords(copiedModsDef(10, 2), pad);
        const std::vector<uint8_t> font = build(def, pcmRamp(64));
        const wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(font.data(), font.size()), UINT64_MAX);
        EXPECT_EQ(budget.visitLimit, std::max<uint64_t>(kVisitsFloor, kVisitsPerRecord * hydraRecords(def))) << pad << " registros de relleno";
    }
}

// ---- copiados por region: el limite, en el termino de cada ambito -------------------------------------------------------------

enum class CopyScope { PresetGlobal, PresetZone };

constexpr int kCopyPresetZones = 100, kCopyInstZones = 900;
// MINI-063 (D2): un preset admite a lo sumo 4 096 regiones; las 100 zonas se reparten en presets de a 4 (4 x 900 = 3 600), asi que
// las 90 000 regiones de siempre salen de 25 presets. Con la global del preset, cada preset materializa la suya.
constexpr int kCopyZonesPerPreset = 4;
constexpr int kCopyPresets = (kCopyPresetZones + kCopyZonesPerPreset - 1) / kCopyZonesPerPreset;

/// 100 zonas de preset con instrumento sobre un instrumento de 900 zonas con muestra: 90 000 regiones (en 25 presets), y en cada una `k` moduladores
/// IGUALES (se funden en `resolve`) en el ambito `scope` del PRESET. Los del instrumento no sirven para este par: con ellos corta antes
/// el trabajo de `resolve` (cada region mezcla los `k` contra los defaults), no los copiados.
FontDef perRegionCopiesDef(CopyScope scope, int k) {
    FontDef def = singleSample(pcmSample(64));
    def.instruments[0].zones.assign(kCopyInstZones, Zone{{sampleId(0)}});
    def.presets.clear();
    for (int p = 0, left = kCopyPresetZones; p < kCopyPresets; ++p) {
        PresetDef preset;
        preset.program = static_cast<uint16_t>(p);
        const int zones = std::min(left, kCopyZonesPerPreset);
        left -= zones;
        preset.zones.assign(zones, Zone{{instrument(0)}});
        if (scope == CopyScope::PresetGlobal) {
            preset.zones.insert(preset.zones.begin(), Zone{{}});
            def.presetZoneMods[{p, 0}].assign(k, sameModulator());
        } else {
            for (int z = 0; z < zones; ++z) def.presetZoneMods[{p, z}].assign(k, sameModulator());
        }
        def.presets.push_back(preset);
    }
    return def;
}

/// Lo que el lector copia (D13): `k` por region, mas la materializacion de la global de cada preset (una vez por preset).
uint64_t perRegionCopies(CopyScope scope, int k) {
    const uint64_t regions = static_cast<uint64_t>(kCopyPresetZones) * kCopyInstZones;
    uint64_t copied = regions * k;
    if (scope == CopyScope::PresetGlobal) copied += static_cast<uint64_t>(kCopyPresets) * k;
    return copied;
}

class PerRegionCopies : public ::testing::TestWithParam<CopyScope> {
protected:
    static int largestUnderTheLimit(CopyScope scope) {
        return lastTrue(1, 40, [&](int k) {
            return perRegionCopies(scope, k) <= std::max<uint64_t>(kModCopiedFloor, kModCopiedPerRecord * hydraRecords(perRegionCopiesDef(scope, k)));
        });
    }
};

// Bug que atrapa (revision de S5, menor): un termino de `copiedHere` que falta (los moduladores de la global o de la zona del preset):
// el lector copia R x k y cobra menos. Cada par es JUSTO DEBAJO (carga) y JUSTO ENCIMA (rechaza) del limite de
// COPIADOS: la global del preset con k = 11 copia 990 275 (25 presets materializan su global) y con 12, 1 080 300; el trabajo de `resolve` (16 M) no corta en ninguno de los dos.
TEST_P(PerRegionCopies, AC_048_12_JustUnderTheCopiedLimitLoads) {
    const int k = largestUnderTheLimit(GetParam());
    ASSERT_EQ(k, 11) << "premisa: 90 000 regiones x 11 = 990 000 <= 1 M < 90 000 x 12";
    expectLoads(build(perRegionCopiesDef(GetParam(), k), pcmRamp(64)), "copiados por region debajo");
}

TEST_P(PerRegionCopies, AC_048_12_JustOverTheCopiedLimitIsRejectedByTheReader) {
    const int k = largestUnderTheLimit(GetParam()) + 1;
    const std::vector<uint8_t> font = build(perRegionCopiesDef(GetParam(), k), pcmRamp(64));
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font; lo que lo rechaza es el presupuesto del lector";
    if (sf) tsf_close(sf);

    // El lector solo, con memoria y trabajo sin tope: lo unico que le queda para cortar son los copiados.
    wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(exact.bytes.get(), exact.size), UINT64_MAX);
    const auto regions = wma::sfmod::readRegionModulators(exact.bytes.get(), exact.size, &budget);
    EXPECT_TRUE(budget.exceeded) << "el lector copio " << perRegionCopies(GetParam(), k) << " moduladores (limite " << budget.copiedLimit << ") sin rechazar";
    EXPECT_TRUE(regions.empty());
    EXPECT_LT(budget.visits, budget.visitLimit) << "premisa: no son las visitas lo que corta";
    expectRejectedBeforeAsking(font, 0, "copiados por region encima");
}

INSTANTIATE_TEST_SUITE_P(Tsf, PerRegionCopies,
                         ::testing::Values(CopyScope::PresetGlobal, CopyScope::PresetZone),
                         [](const ::testing::TestParamInfo<CopyScope>& i) {
                             return std::string(i.param == CopyScope::PresetGlobal ? "preset_global" : "preset_zone");
                         });

// =====================================================================================================================
// Tercera revision de S5 (D12): el lector corta donde corta tsf, en cada nivel (`ReaderParity`)
// =====================================================================================================================

constexpr int kRegionsA = 3, kRegionsB = 5;  // el hydra que ve tsf (A) y uno distinto que no tiene que ver (B)

/// Un chunk crudo: `id` de 4 bytes cualesquiera, el `size` que se declara (no el del cuerpo) y el cuerpo tal cual (sin relleno).
std::vector<uint8_t> rawChunk(const std::array<uint8_t, 4>& id, uint32_t size, const std::vector<uint8_t>& body = {}) {
    std::vector<uint8_t> out(id.begin(), id.end());
    put32(out, size);
    out.insert(out.end(), body.begin(), body.end());
    return out;
}
std::array<uint8_t, 4> idOf(const char* cc) { return {static_cast<uint8_t>(cc[0]), static_cast<uint8_t>(cc[1]), static_cast<uint8_t>(cc[2]), static_cast<uint8_t>(cc[3])}; }

std::vector<uint8_t> concat(std::initializer_list<std::vector<uint8_t>> parts) {
    std::vector<uint8_t> out;
    for (const auto& p : parts) out.insert(out.end(), p.begin(), p.end());
    return out;
}

/// INFO, sdta y despues `tail`: el font al que le falta (o no) el hydra segun lo que tsf alcance a leer de `tail`.
std::vector<uint8_t> fontWith(const std::vector<std::vector<uint8_t>>& tail) {
    std::vector<std::vector<uint8_t>> lists{infoList(), sdtaList("smpl", pcmRamp(64))};
    lists.insert(lists.end(), tail.begin(), tail.end());
    return sfbk(lists);
}

/// tsf y el lector sobre los mismos bytes: tsf carga con `regions` regiones (o lo rechaza, `regions` = -1) y el lector ve EL MISMO hydra:
/// completo si y solo si tsf cargo, y con las mismas regiones.
void expectSameHydra(const std::vector<uint8_t>& bytes, int regions, const char* what) {
    SCOPED_TRACE(what);
    const Exact font(bytes);
    tsf* f = font.load();
    ASSERT_EQ(f != nullptr, regions >= 0) << "premisa: lo que tsf hace con este font";
    if (f) {
        ASSERT_EQ(tsf_ext_preset_region_count(f, 0), regions) << "premisa: el hydra que tsf cargo";
        tsf_close(f);
    }
    EXPECT_EQ(wma::sfmod::findHydra(font.bytes.get(), font.size).complete, regions >= 0) << "el lector ve otro hydra que tsf";
    EXPECT_EQ(static_cast<int>(wma::sfmod::readRegionModulators(font.bytes.get(), font.size).size()), regions < 0 ? 0 : regions)
        << "el lector cuenta otras regiones que tsf";
}

const Hydra& hydraA() { static const Hydra h = hydra(copiedModsDef(kRegionsA, 2)); return h; }
const Hydra& hydraB() { static const Hydra h = hydra(copiedModsDef(kRegionsB, 4)); return h; }

// Bug que atrapa: el id cuyo primer byte es <= ' ' o >= 'z' no corta el recorrido del lector. tsf deja de leer chunks ahi (el `LIST pdta`
// que sigue nunca existio para el); un lector que salta el chunk por su largo y sigue ve el hydra B (ultimo gana) en vez del A. Los bordes:
// ' ' y 'z' mismos (`<` en lugar de `<=`, `>` en lugar de `>=`), un byte de control y uno de bit alto. 'y' es el control: un id valido,
// asi que el `pdta` de atras es un SEGUNDO pdta y tsf rechaza el font (D6).
class BadChunkId : public ::testing::TestWithParam<uint8_t> {};

TEST_P(BadChunkId, AC_048_12_TheReaderStopsWhereTsfStopsOnAnInvalidChunkId) {
    const uint8_t first = GetParam();
    const bool validId = first > ' ' && first < 'z';
    const std::vector<uint8_t> bad = rawChunk({first, 'a', 'd', 'd'}, 4, {1, 2, 3, 4});
    expectSameHydra(fontWith({pdtaList(hydraA()), bad, pdtaList(hydraB())}), validId ? -1 : kRegionsA, "A, id, B");
    expectSameHydra(fontWith({bad, pdtaList(hydraB())}), validId ? kRegionsB : -1, "id, B");
}

INSTANTIATE_TEST_SUITE_P(Tsf, BadChunkId, ::testing::Values(uint8_t{0x01}, uint8_t{' '}, uint8_t{'!'}, uint8_t{'y'}, uint8_t{'z'}, uint8_t{0xFF}),
                         [](const ::testing::TestParamInfo<uint8_t>& i) { return "first_byte_" + std::to_string(i.param); });

// Bug que atrapa: el lector sin el chequeo del TIPO de un LIST (id de 4 bytes tras el largo): con su primer byte invalido tsf corta; el
// lector que lo toma por un hermano sigue hasta el B. Y el LIST de menos de 4 bytes (ni tiene tipo): tsf corta, el lector que lo salta
// por su largo (0 o 2) lee B.
TEST(ReaderParity, AC_048_12_AListWithABadTypeOrNoRoomForOneStopsTheReaderAsItStopsTsf) {
    const std::vector<uint8_t> badType = concat({rawChunk(idOf("LIST"), 8, {0x01, 'b', 'c', 'd'}), {1, 2, 3, 4}});
    expectSameHydra(fontWith({pdtaList(hydraA()), badType, pdtaList(hydraB())}), kRegionsA, "LIST de tipo invalido");
    expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("LIST"), 0), pdtaList(hydraB())}), kRegionsA, "LIST de largo 0");
    expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("LIST"), 2, {0, 0}), pdtaList(hydraB())}), kRegionsA, "LIST de largo 2");
    expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("LIST"), 3, {'a', 'b', 'c'}), pdtaList(hydraB())}), kRegionsA, "LIST de largo 3");
    expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("LIST"), 4, {'T', 'y', 'p', 'e'}), pdtaList(hydraB())}), -1,
                    "LIST de largo 4 (el minimo, valido): el pdta de atras es un segundo pdta");
    // Los bordes del tipo: ' ' y 'z' cortan; '!' e 'y' no (el pdta de atras es un segundo pdta).
    for (const uint8_t first : {uint8_t{0x01}, uint8_t{' '}, uint8_t{'!'}, uint8_t{'y'}, uint8_t{'z'}, uint8_t{0xFF}}) {
        const bool valid = first > ' ' && first < 'z';
        expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("LIST"), 8, {first, 'b', 'c', 'd', 1, 2, 3, 4}), pdtaList(hydraB())}),
                        valid ? -1 : kRegionsA, ("tipo de LIST que empieza en " + std::to_string(first)).c_str());
    }
}

// Bug que atrapa: el lector que acepta un RIFF que no es `sfbk` (un WAVE con chunks que parecen un hydra): tsf lo rechaza.
TEST(ReaderParity, AC_048_12_ARiffThatIsNotAnSfbkIsNoHydra) {
    std::vector<uint8_t> font = build(copiedModsDef(kRegionsA, 2), pcmRamp(64));
    expectSameHydra(font, kRegionsA, "control");
    std::memcpy(font.data() + 8, "WAVE", 4);
    expectSameHydra(font, -1, "RIFF WAVE");
}

// Bug que atrapa: un chunk del hydra cuyo largo no es multiplo de su registro. tsf lo salta como a un chunk comun (el hydra queda sin
// ese chunk y rechaza el font); el lector que lo toma igual completa un hydra con un registro de menos.
TEST(ReaderParity, AC_048_12_AHydraChunkWhoseSizeIsNotARecordMultipleIsNoHydra) {
    Hydra h = hydraA();
    h.pgen.resize(h.pgen.size() - 2);
    expectSameHydra(fontWith({pdtaList(h)}), -1, "pgen con medio registro");
}

/// Un `LIST pdta` del hydra A con `extra` detras de los nueve chunks, de largo EXACTO (sin relleno: un LIST de largo impar tampoco lo lleva).
std::vector<uint8_t> pdtaWithTail(const std::vector<uint8_t>& extra) {
    std::vector<uint8_t> body;
    putFourCC(body, "pdta");
    const std::vector<uint8_t> chunks = hydraChunks(hydraA());
    body.insert(body.end(), chunks.begin(), chunks.end());
    body.insert(body.end(), extra.begin(), extra.end());
    return rawChunk(idOf("LIST"), static_cast<uint32_t>(body.size()), body);
}

// Bug que atrapa: el relleno que se lee aunque el padre ya no tenga bytes. Un `pdta` que termina en un chunk impar SIN relleno: tsf no lee
// ese byte (al padre no le queda nada) y el `LIST pdta` de B que sigue es un segundo pdta; el lector que lo lee se come la `L` de B y
// pierde el hilo.
TEST(ReaderParity, AC_048_12_TheOddPaddingByteIsNotReadWhenTheParentHasNoBytesLeft) {
    expectSameHydra(fontWith({pdtaWithTail(rawChunk(idOf("odd1"), 1, {'x'})), pdtaList(hydraB())}), -1, "pdta que termina en un chunk impar sin relleno");
}

// Bug que atrapa: el relleno consumido que no se descuenta del padre: el padre cree tener un byte de mas, y un hijo que pasa su fin
// por EXACTAMENTE ese byte se acepta (tsf lo corta: retoma desde el cuerpo del hijo, un `junk` vacio, y ve el segundo pdta; el lector que
// lo acepta salta 1 byte de B y pierde el hilo).
TEST(ReaderParity, AC_048_12_ThePaddingByteIsDiscountedFromTheParent) {
    const std::vector<uint8_t> emptyJunk = rawChunk(idOf("junk"), 0);  // 8 bytes: el cuerpo del hijo que no cabe
    const std::vector<uint8_t> odd = concat({rawChunk(idOf("odd1"), 1, {'x'}), {0}});
    expectSameHydra(fontWith({pdtaWithTail(concat({odd, rawChunk(idOf("junk"), 9, emptyJunk)})), pdtaList(hydraB()),
                                std::vector<uint8_t>(8, 0)}),  // los 8 de cola compensan los del cuerpo que tsf lee dos veces (ver arriba)
                    -1,
                    "hijo que pasa el fin del padre por el byte de relleno");
}

// Bug que atrapa: un RIFF anidado ("not allowed" en tsf) que el lector toma por un chunk cualquiera. tsf corta en el: el B que viene
// despues no existe. Con el RIFF antes de todo hydra, tsf rechaza el font (le falta el hydra) y el lector tambien.
TEST(ReaderParity, AC_048_12_ANestedRiffStopsTheReaderAsItStopsTsf) {
    const std::vector<uint8_t> nested = rawChunk(idOf("RIFF"), 4, {'s', 'f', 'b', 'k'});
    expectSameHydra(fontWith({pdtaList(hydraA()), nested, pdtaList(hydraB())}), kRegionsA, "A, RIFF, B");
    expectSameHydra(fontWith({nested, pdtaList(hydraB())}), -1, "RIFF, B");
}

// Bug que atrapa: un hijo que no cabe en su padre. Dentro del `pdta`, un `igen` cuyo largo pasa el fin del LIST pero entra en el archivo:
// el lector que lo mide contra el archivo en vez de contra el padre lo toma (completa un hydra al que tsf, que corta ahi, le falta el
// `igen`). Al final del archivo: un hermano de largo mayor que lo que queda del RIFF (tsf corta; da igual).
TEST(ReaderParity, AC_048_12_AChildThatDoesNotFitItsParentStopsTheReaderAsItStopsTsf) {
    const Hydra& h = hydraA();
    std::vector<uint8_t> body = concat({[&] { std::vector<uint8_t> o; putChunk(o, "phdr", h.phdr); putChunk(o, "pbag", h.pbag); putChunk(o, "pmod", h.pmod);
                                              putChunk(o, "pgen", h.pgen); putChunk(o, "inst", h.inst); putChunk(o, "ibag", h.ibag);
                                              putChunk(o, "imod", h.imod); putChunk(o, "shdr", h.shdr); return o; }(),
                                        rawChunk(idOf("igen"), static_cast<uint32_t>(8 + h.igen.size()))});
    std::vector<uint8_t> pdta;
    putFourCC(pdta, "pdta");
    pdta.insert(pdta.end(), body.begin(), body.end());
    std::vector<uint8_t> list;
    putChunk(list, "LIST", pdta);
    std::vector<uint8_t> igenBytes = h.igen;
    expectSameHydra(fontWith({list, concat({rawChunk(idOf("junk"), static_cast<uint32_t>(igenBytes.size()), igenBytes)})}), -1,
                    "igen que pasa el fin del pdta");
    expectSameHydra(fontWith({pdtaList(hydraA()), rawChunk(idOf("junk"), 1000, {1, 2, 3, 4}), pdtaList(hydraB())}), kRegionsA, "hermano mas grande que el RIFF");
}

// Bug que atrapa: el padre al que le quedan menos de 8 bytes (cabecera de un hijo). tsf corta SIN leer; el lector que lee los 8 igual
// deja el stream 8 bytes mas adelante y el siguiente hermano se lee corrido: aca el `LIST pdta` de B, que tsf ve (como segundo pdta,
// y rechaza) y un lector corrido no.
TEST(ReaderParity, AC_048_12_AParentWithLessThanAChunkHeaderLeftStopsWithoutReading) {
    std::vector<uint8_t> pdta;
    putFourCC(pdta, "pdta");
    const std::vector<uint8_t> chunks = hydraChunks(hydraA());
    pdta.insert(pdta.end(), chunks.begin(), chunks.end());
    putFourCC(pdta, "tail");  // 4 bytes: no alcanza para la cabecera de un hijo
    std::vector<uint8_t> list;
    putChunk(list, "LIST", pdta);
    // tsf retoma desde `tail`: id "tail", largo = los 4 bytes que siguen (4), cuerpo = los 4 siguientes (el segundo pdta ya viene). Esos
    // 12 bytes se descuentan del RIFF aunque 4 ya estaban en el LIST: los 4 ceros del final lo compensan para que el segundo pdta entre.
    expectSameHydra(fontWith({list, rawChunk(idOf("\x04\0\0\0"), 0, {}), pdtaList(hydraB()), {0, 0, 0, 0}}), -1, "padre con 4 bytes de sobra");
}

// Bug que atrapa: el lector que toma el ultimo (o cualquiera) de un chunk del hydra repetido, o de dos `LIST pdta`: tsf los rechaza
// (D6), el lector tiene que decir "no hay hydra" en vez de elegir uno (el que tsf nunca cargo).
TEST(ReaderParity, AC_048_12_ARepeatedHydraChunkOrASecondPdtaIsNoHydra) {
    expectSameHydra(fontWith({pdtaList(hydraA()), pdtaList(hydraB())}), -1, "dos LIST pdta");
    expectSameHydra(fontWith({pdtaList(hydraA()), listChunk("pdta", {})}), -1, "un segundo LIST pdta vacio (no repite ningun chunk)");
    const Hydra& h = hydraA();
    for (const char* repeated : {"phdr", "pbag", "pmod", "pgen", "inst", "ibag", "imod", "igen", "shdr"}) {
        std::vector<uint8_t> pdta;
        putFourCC(pdta, "pdta");
        const std::vector<uint8_t> chunks = hydraChunks(h);
        pdta.insert(pdta.end(), chunks.begin(), chunks.end());
        const std::vector<uint8_t>& same = std::string(repeated) == "phdr" ? h.phdr : std::string(repeated) == "pbag" ? h.pbag
            : std::string(repeated) == "pmod" ? h.pmod : std::string(repeated) == "pgen" ? h.pgen : std::string(repeated) == "inst" ? h.inst
            : std::string(repeated) == "ibag" ? h.ibag : std::string(repeated) == "imod" ? h.imod : std::string(repeated) == "igen" ? h.igen : h.shdr;
        putChunk(pdta, repeated, same);
        std::vector<uint8_t> list;
        putChunk(list, "LIST", pdta);
        expectSameHydra(fontWith({list}), -1, repeated);
    }
}

// Bug que atrapa: el archivo cortado (el RIFF declara mas de lo que el buffer tiene): tsf lo rechaza antes de leer. El lector no puede
// quedarse con un hydra a medias.
TEST(ReaderParity, AC_048_12_ABodyBeyondTheFileIsNoHydra) {
    std::vector<uint8_t> font = build(copiedModsDef(kRegionsA, 2), pcmRamp(64));
    font.resize(font.size() - 6);  // el RIFF declara mas de lo que el buffer tiene: tsf_load_memory lo rechaza
    expectSameHydra(font, -1, "archivo cortado");
}

// Bug que atrapa: el lector que acota el RIFF con el tamano del buffer (`min`) donde tsf rechaza el font que declara mas.
TEST(ReaderParity, AC_048_12_ARiffThatClaimsMoreThanTheBufferIsNoHydra) {
    const std::vector<uint8_t> ok = build(copiedModsDef(kRegionsA, 2), pcmRamp(64));
    std::vector<uint8_t> lie = ok;
    lie[4] += 1;  // un byte mas de lo que hay (el tamano es multiplo de 4: no hay acarreo)
    expectSameHydra(ok, kRegionsA, "control");
    expectSameHydra(lie, -1, "RIFF declara un byte de mas");
}

// Bug que atrapa (cuarta revision de S5): el hijo que declara 0xFFFFFFF8..0xFFFFFFFC. En 64 bits `8 + size` no da la vuelta y tsf (y el
// lector) lo cortan; en 32 bits (armeabi-v7a, x86) daba 0..7 y el hijo "cabia". Aca se FIJA lo que da el host, y `tools/modulator_reader_32.cpp`
// afirma lo mismo en 32 bits: este test pasa con y sin el arreglo (en 64 bits no ve la vuelta); lo que lo ata a la vuelta es el otro.
TEST(ReaderParity, AC_048_12_AChildThatDeclaresNearly4GbStopsTsfAndTheReaderTheSameOnEveryAbi) {
    for (const auto& s : wma_test::riffscn::scenarios()) expectSameHydra(s.font, s.regions, s.name.c_str());
}

// =====================================================================================================================
// D14 — el orden de los presets es O(P log P), no O(P^2) (AC-048.8)
// =====================================================================================================================

/// Una clave de orden de un `phdr`: lo unico que el orden mira (con el indice del archivo para desempatar).
struct PresetKey {
    uint16_t bank, preset;
};

/// EL ORACULO: el algoritmo que `tsf_load_presets` y el lector tenian antes de D14, copiado tal cual (O(P^2)): el lugar de cada
/// `phdr` es cuantos otros lo preceden por (bank, preset) y, a igualdad, por posicion en el archivo.
std::vector<int> oracleSortedIndex(const std::vector<PresetKey>& keys) {
    std::vector<int> ranks(keys.size());
    for (size_t p = 0; p < keys.size(); ++p) {
        int sortedIndex = 0;
        for (size_t q = 0; q < keys.size(); ++q) {
            if (q == p || keys[q].bank > keys[p].bank) continue;
            else if (keys[q].bank < keys[p].bank) sortedIndex++;
            else if (keys[q].preset > keys[p].preset) continue;
            else if (keys[q].preset < keys[p].preset) sortedIndex++;
            else if (q < p) sortedIndex++;
        }
        ranks[p] = sortedIndex;
    }
    return ranks;
}

/// Un font con un preset por clave (cada uno con su nombre `p<i>`); el preset 0 con una zona sobre un instrumento, el resto vacio (el
/// vector del auditor: `presetBagNdx` iguales y ningun registro), o todos con una zona si `withRegions`.
FontDef presetsDef(const std::vector<PresetKey>& keys, bool withRegions) {
    FontDef def;
    def.instruments.push_back({"I", {Zone{{sampleId(0)}}}});
    def.samples.push_back(pcmSample(64));
    for (size_t i = 0; i < keys.size(); ++i) {
        PresetDef p;
        p.name = "p" + std::to_string(i);
        p.program = keys[i].preset;
        p.bank = keys[i].bank;
        if (withRegions || i == 0) p.zones.push_back(Zone{{instrument(0)}});
        def.presets.push_back(p);
    }
    return def;
}

/// El adversario de McIlroy ("A Killer Adversary for Quicksort"): corre el `qsort` de esta libc sobre `count` valores aun sin fijar y los
/// fija a medida que las comparaciones los obligan, de modo que el pivote siempre quede en un extremo. El resultado es la entrada que
/// vuelve cuadratico a ese quicksort (a cualquiera con pivote por mediana de tres o por muestra); un mergesort no depende de la entrada.
std::vector<int> mcilroyKiller(int count) {
    struct Adversary {
        std::vector<int> val;
        int solid = 0, candidate = 0, gas = 0;
    };
    static thread_local Adversary* adv = nullptr;
    Adversary a;
    a.val.assign(count, count);
    a.gas = count;
    adv = &a;
    std::vector<int> ptr(count);
    for (int i = 0; i < count; ++i) ptr[i] = i;
    std::qsort(ptr.data(), static_cast<size_t>(count), sizeof(int), [](const void* px, const void* py) {
        const int x = *static_cast<const int*>(px), y = *static_cast<const int*>(py);
        Adversary& g = *adv;
        if (g.val[x] == g.gas && g.val[y] == g.gas) (x == g.candidate ? g.val[x] : g.val[y]) = g.solid++;
        if (g.val[x] == g.gas) g.candidate = x;
        else if (g.val[y] == g.gas) g.candidate = y;
        return g.val[x] - g.val[y];
    });
    adv = nullptr;
    return a.val;
}

/// Las claves de los patrones que un quicksort ingenuo lleva al peor caso: ordenadas, al reves, todas iguales, y azar con muchos empates.
std::vector<PresetKey> keyPattern(const std::string& pattern, int count) {
    std::vector<PresetKey> keys(count);
    uint32_t state = 12345;
    const auto next = [&state] { state = state * 1664525u + 1013904223u; return state >> 8; };
    for (int i = 0; i < count; ++i) {
        if (pattern == "ascending") keys[i] = {static_cast<uint16_t>(i / 128), static_cast<uint16_t>(i % 128)};
        else if (pattern == "descending") keys[i] = {static_cast<uint16_t>((count - 1 - i) / 128), static_cast<uint16_t>((count - 1 - i) % 128)};
        else if (pattern == "equal") keys[i] = {7, 7};
        else if (pattern == "random") keys[i] = {static_cast<uint16_t>(next() % 4), static_cast<uint16_t>(next() % 16)};
    }
    if (pattern == "mcilroy") {
        const std::vector<int> killer = mcilroyKiller(count);
        for (int i = 0; i < count; ++i) keys[i] = {static_cast<uint16_t>(killer[i]), 0};
    }
    return keys;
}

constexpr int kOrderPresets = 4096;
// Cota de pasos del orden: c x P x log2(P) con c = 3. Un sort por comparaciones hace ~1 x P x log2(P) (el quicksort con mediana de tres
// y el introsort, entre 0,9 y 1,3); 3 deja margen para la libc de cada plataforma y queda 113 veces por debajo de los P^2 = 16,7 M del
// recorrido cuadratico (49 152 x 3 = 147 456).
constexpr uint64_t kOrderStepsBound = 3ull * kOrderPresets * 12;
// Cota de tsf, que ordena con su propio mergesort de abajo hacia arriba: hace a lo sumo n x ceil(log2 n) comparaciones (cada una de las
// ceil(log2 n) pasadas hace a lo sumo n - 1). La cota de 3 x P x log2 P dejaba pasar un qsort de libc (el de macOS hace 144 065 con el
// adversario de McIlroy y P = 4096); esta lo atrapa.
constexpr uint64_t kTsfOrderStepsBound = 1ull * kOrderPresets * 12;

// Bug que atrapa: el orden de los presets por conteo de cada uno contra todos (P^2 pasos): 120 000 `phdr` vacios con el mismo
// `presetBagNdx` (4,6 MB) tardaban 8,6 s en tsf y 24,1 s en el lector. Un contador determinista de pasos, no un tiempo.
class OrderSteps : public ::testing::TestWithParam<const char*> {};

TEST_P(OrderSteps, AC_048_8_TsfOrdersPresetsInNLogNSteps) {
    const Exact font(build(presetsDef(keyPattern(GetParam(), kOrderPresets), false), pcmRamp(64)));
    tsf_ext_probe_reset();
    tsf* f = font.load();
    ASSERT_NE(f, nullptr);
    EXPECT_EQ(tsf_get_presetcount(f), kOrderPresets);
    EXPECT_LE(tsf_ext_probe_order_steps(), kTsfOrderStepsBound) << "el orden de " << kOrderPresets << " presets (" << GetParam() << ") no es O(P log P)";
    EXPECT_GT(tsf_ext_probe_order_steps(), 0u) << "premisa: la sonda cuenta";
    tsf_close(f);
}

TEST_P(OrderSteps, AC_048_8_TheReaderOrdersPresetsInNLogNSteps) {
    const Exact font(build(presetsDef(keyPattern(GetParam(), kOrderPresets), false), pcmRamp(64)));
    wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(font.bytes.get(), font.size), UINT64_MAX);
    wma::sfmod::readRegionModulators(font.bytes.get(), font.size, &budget);
    EXPECT_FALSE(budget.exceeded);
    EXPECT_LE(budget.orderSteps, kOrderStepsBound) << "el orden de " << kOrderPresets << " presets (" << GetParam() << ") no es O(P log P)";
    EXPECT_GT(budget.orderSteps, 0u) << "premisa: el lector cuenta";
}

INSTANTIATE_TEST_SUITE_P(Patterns, OrderSteps, ::testing::Values("ascending", "descending", "equal", "random", "mcilroy"),
                         [](const ::testing::TestParamInfo<const char*>& i) { return std::string(i.param); });

// Bug que atrapa: un comparador que cambia el orden (una clave de menos, bank y preset al reves, o el desempate por posicion que falta
// o al reves). El oraculo es el algoritmo viejo; el nuevo tiene que dar EXACTAMENTE el mismo lugar a cada `phdr`, en tsf (por nombre
// en la posicion ordenada) y en el lector (por `presetIndex` de la region de cada preset), sobre muchos arreglos al azar con muchos
// empates (pocos valores de bank y de preset).
TEST(OrderDifferential, AC_048_8_TheNewOrderIsTheOldOneInTsfAndInTheReader) {
    constexpr int kCases = 600;
    uint32_t state = 2024;
    const auto next = [&state](uint32_t mod) { state = state * 1664525u + 1013904223u; return (state >> 8) % mod; };
    const uint16_t banks[] = {0, 1, 2, 128, 255, 256, 65535}, programs[] = {0, 1, 5, 127, 128, 256, 65535};
    int differences = 0, withTies = 0;
    for (int c = 0; c < kCases; ++c) {
        const int count = 1 + static_cast<int>(next(c % 10 == 0 ? 200 : 40));
        const uint32_t bankPool = 1 + next(7), programPool = 1 + next(7);
        std::vector<PresetKey> keys(count);
        for (PresetKey& k : keys) k = {banks[next(bankPool)], programs[next(programPool)]};
        const std::vector<int> ranks = oracleSortedIndex(keys);
        std::vector<int> seen(count, 0);
        for (int r : ranks) ++seen[r];
        ASSERT_EQ(*std::min_element(seen.begin(), seen.end()), 1) << "premisa: el oraculo da una permutacion";
        std::set<std::pair<int, int>> distinct;
        for (const PresetKey& k : keys) distinct.insert({k.bank, k.preset});
        if (static_cast<int>(distinct.size()) < count) ++withTies;

        const Exact font(build(presetsDef(keys, true), pcmRamp(64)));
        tsf* f = font.load();
        ASSERT_NE(f, nullptr);
        ASSERT_EQ(tsf_get_presetcount(f), count);
        for (int i = 0; i < count; ++i) {
            if (std::string(tsf_get_presetname(f, ranks[i])) != "p" + std::to_string(i)) ++differences;
        }
        tsf_close(f);

        wma::sfmod::LoadBudget budget = wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(font.bytes.get(), font.size), UINT64_MAX);
        const auto regions = wma::sfmod::readRegionModulators(font.bytes.get(), font.size, &budget);
        ASSERT_EQ(regions.size(), static_cast<size_t>(count));
        for (int i = 0; i < count; ++i) {
            if (regions[i].presetIndex != ranks[i]) ++differences;
        }
    }
    EXPECT_EQ(differences, 0);
    EXPECT_GT(withTies, kCases / 2) << "premisa: la mayoria de los arreglos tienen empates de (bank, preset)";
}

// =====================================================================================================================
// D15 — los bytes de los Ogg que se abren <= 4 x los bytes de `smpl` (AC-048.8)
// =====================================================================================================================

constexpr uint64_t kOggOpenFactor = 4;  // D15: sum de los bytes de los rangos Ogg abiertos <= 4 x smpl

/// El Ogg sin su audio: solo las paginas de encabezado (stb lo abre y no decodifica ni un frame).
std::vector<uint8_t> headersOnlyOgg(const std::vector<uint8_t>& ogg) {
    size_t at = 0;
    while (at + 27 <= ogg.size() && std::memcmp(&ogg[at], "OggS", 4) == 0) {
        const uint8_t segments = ogg[at + 26];
        size_t pageBytes = 27 + segments;
        for (int i = 0; i < segments; ++i) pageBytes += ogg[at + 27 + i];
        uint64_t granule = 0;
        for (int i = 7; i >= 0; --i) granule = (granule << 8) | ogg[at + 6 + i];
        if (granule != 0 && granule != ~uint64_t{0}) break;
        at += pageBytes;
    }
    return std::vector<uint8_t>(ogg.begin(), ogg.begin() + static_cast<std::ptrdiff_t>(at));
}

struct OggOpensFont {
    std::vector<uint8_t> font;
    uint64_t smplBytes = 0, opened = 0;  ///< lo que `smpl` mide y lo que sus rangos abren en total
};

/// `smpl` = [el Ogg de control][sus encabezados][relleno hasta `smplBytes`]; un `shdr` sobre el Ogg entero (el unico que produce audio:
/// un font sin floats no carga) y `headerShdrs` sobre los encabezados (cada uno una apertura completa sin un solo float).
OggOpensFont oggOpensFont(int headerShdrs, uint64_t smplBytes) {
    const std::vector<uint8_t> ogg = controlOgg(), headers = headersOnlyOgg(ogg);
    OggOpensFont r;
    std::vector<uint8_t> smpl = ogg;
    smpl.insert(smpl.end(), headers.begin(), headers.end());
    smpl.resize(smplBytes, 0);
    FontDef def = singleSample(oggSample(static_cast<uint32_t>(ogg.size())));
    for (int i = 0; i < headerShdrs; ++i) {
        SampleDef s = oggSample(static_cast<uint32_t>(ogg.size() + headers.size()));
        s.start = static_cast<uint32_t>(ogg.size());
        def.samples.push_back(s);
    }
    def.eosStart = static_cast<uint32_t>(smpl.size() / 2);
    r.font = build(def, smpl);
    r.smplBytes = smpl.size();
    r.opened = ogg.size() + static_cast<uint64_t>(headerShdrs) * headers.size();
    return r;
}

/// Los `headerShdrs` y el `smpl` para los que lo abierto es EXACTAMENTE 4 x smpl (con `smpl` >= Ogg + encabezados + 1, para poder
/// acortarlo en un byte).
struct ExactOpens {
    int headerShdrs = 0;
    uint64_t smplBytes = 0;
};

ExactOpens exactOpens() {
    const uint64_t o = controlOgg().size(), h = headersOnlyOgg(controlOgg()).size();
    for (int k = 4; k < 256; ++k) {
        if ((o + k * h) % kOggOpenFactor == 0 && (o + k * h) / kOggOpenFactor > o + h) return {k, (o + k * h) / kOggOpenFactor};
    }
    return {};
}

// Bug que atrapa: un Ogg de solo encabezados referenciado por N `shdr` abria N veces el decoder sin producir un float ni cobrarse
// (10 000 `shdr` en 469 KB tardaban 1,39 s). La suma de los bytes de los rangos Ogg abiertos queda acotada por 4 x `smpl`:
// justo en el limite carga (`>` y no `>=`, y el factor es 4 y no 3), y 4 bytes por encima rechaza ANTES de abrir el que no cabe.
TEST(LoadBudgetOggOpens, AC_048_8_OggRangesOpenedExactlyAtTheLimitLoad) {
    const ExactOpens x = exactOpens();
    ASSERT_GT(x.headerShdrs, 0);
    const OggOpensFont at = oggOpensFont(x.headerShdrs, x.smplBytes);
    ASSERT_EQ(at.opened, kOggOpenFactor * at.smplBytes) << "premisa: lo abierto es justo 4 x smpl";
    expectLoads(at.font, "Ogg abiertos == 4 x smpl");
}

TEST(LoadBudgetOggOpens, AC_048_8_OggRangesOpenedOverTheLimitAreRejectedBeforeOpeningTheOneThatDoesNotFit) {
    const ExactOpens x = exactOpens();
    ASSERT_GT(x.headerShdrs, 0);
    const OggOpensFont over = oggOpensFont(x.headerShdrs, x.smplBytes - 1);
    ASSERT_EQ(over.opened, kOggOpenFactor * over.smplBytes + kOggOpenFactor) << "premisa: 4 bytes encima de 4 x smpl";
    expectRejectedBeforeAsking(over.font, 0, "Ogg abiertos 4 bytes sobre 4 x smpl");

    const Exact font(over.font);
    tsf_ext_probe_reset();
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_LE(tsf_ext_probe_ogg_open_bytes(), kOggOpenFactor * over.smplBytes) << "abrio un rango que no cabia (el chequeo va ANTES de abrir)";
    EXPECT_EQ(tsf_ext_probe_ogg_opens(), static_cast<size_t>(x.headerShdrs)) << "premisa: el Ogg y todos los encabezados menos el ultimo";
}

// Bug que atrapa: el vector del auditor a escala de test: 2000 `shdr` sobre los mismos encabezados en un `smpl` de unos KB. Se rechaza
// y las aperturas quedan acotadas por el limite, no por la cantidad de `shdr`.
TEST(LoadBudgetOggOpens, AC_048_8_ManyShdrOnAnOggWithoutAudioAreRejectedAfterAFewOpens) {
    const uint64_t smplBytes = controlOgg().size() + headersOnlyOgg(controlOgg()).size();
    const OggOpensFont hostile = oggOpensFont(2000, smplBytes);
    expectRejectedBeforeAsking(hostile.font, 0, "2000 shdr sobre un Ogg sin audio");
    const Exact font(hostile.font);
    tsf_ext_probe_reset();
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_LE(tsf_ext_probe_ogg_open_bytes(), kOggOpenFactor * smplBytes);
    EXPECT_LT(tsf_ext_probe_ogg_opens(), 100u) << "las aperturas dependen de los `shdr` y no del limite";
}

}  // namespace
