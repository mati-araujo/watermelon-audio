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
#include <cstdint>
#include <cstring>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <memory>
#include <string>
#include <tuple>
#include <vector>

#include "engines/SoundFontManager.h"
#include "engines/SoundFontModulatorReader.h"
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
    if (!a.accepted) EXPECT_TRUE(a.previousKept) << what << ": el font anterior no quedo intacto (AC-048.7)";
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
    uint64_t smplBytes = 0;
    repeatedOggFont(1, 0, &smplBytes);
    const int n = lastTrue(1, 200, [&](int k) { return floatsOf(k, 0, smplBytes) <= kFloatsPerSmplByte * smplBytes; });
    ASSERT_GT(n, 1) << "premisa: el limite admite mas de un Ogg";
    ASSERT_LE(floatsOf(n, 0, smplBytes), kFloatsPerSmplByte * smplBytes);
    expectLoads(repeatedOggFont(n, 0, &smplBytes), "N Ogg");
}

TEST(LoadBudgetFloats, AC_048_8_OggDecodedJustOverTheLimitIsRejectedBeforeAsking) {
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
    def.presets[0].zones.assign(presetZones, Zone{{instrument(0)}});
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

constexpr int kModRegions = 5000;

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
// `bad_alloc` sin atrapar desde un archivo chico. Con identidades iguales lo que se mide es la copia y el trabajo juntos.
TEST(LoadBudgetModulators, AC_048_12_CopiedModulatorsJustUnderTheLimitLoad) {
    const int g = lastTrue(1, 1000, copiedWithin);
    ASSERT_GT(g, 1);
    expectLoads(build(copiedModsDef(kModRegions, g), pcmRamp(64)), "copiados debajo");
}

TEST(LoadBudgetModulators, AC_048_12_CopiedModulatorsJustOverTheLimitAreRejected) {
    const int g = lastTrue(1, 1000, copiedWithin) + 1;
    ASSERT_FALSE(copiedWithin(g));
    const std::vector<uint8_t> font = build(copiedModsDef(kModRegions, g), pcmRamp(64));
    const Exact exact(font);
    tsf* sf = exact.load();
    EXPECT_NE(sf, nullptr) << "premisa: tsf acepta el font; lo que lo rechaza es el presupuesto del lector";
    if (sf) tsf_close(sf);
    expectRejectedBeforeAsking(font, 0, "copiados encima");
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

}  // namespace
