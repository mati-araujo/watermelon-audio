/**
 * @file test_tsf_memory_safety.cpp
 * @brief REQ-048 S4 (AC-048.9, AC-048.10, AC-048.11): la carga y el render no escriben ni leen fuera
 *        de su memoria, aunque el font sea hostil, y la carga que falla no pierde ni libera dos veces.
 *
 * Los fonts se GENERAN (support/TsfFontBuilder.h): el fuzzer de S3 no alcanzo (5), (8) ni (9), y no se
 * escriben reproductores a mano imitando al fuzzer. Todo buffer que se le pasa a tsf es EXACTO (un
 * `new uint8_t[n]`), para que ASan marque cualquier lectura de mas. Las afirmaciones de fuga y de
 * "sin inicializar" no dependen de LeakSanitizer (que en macOS no existe): salen de la sonda de
 * allocator de `tsf_ext.h` (reservas vivas, relleno 0xAA, fallo en la k-esima reserva).
 *
 * Los numeros entre parentesis son los defectos de la tabla del diseño de S3-S5 de REQ-048.
 */

#include <gtest/gtest.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <climits>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include "engines/SoundFontManager.h"
#include "engines/SoundFontModulatorReader.h"
#include "support/TsfFontBuilder.h"
#include "tsf.h"
#include "tsf_ext.h"

#define STB_VORBIS_NO_STDIO
#define STB_VORBIS_HEADER_ONLY
#include "stb_vorbis.c"
#undef STB_VORBIS_HEADER_ONLY

// `parseFont` es privado y su unico llamador publico castea a int; el manager declara este tipo como friend.
struct SoundFontManagerTestAccess {
    static ActiveFont* parseFont(SoundFontManager& m, const void* data, size_t size) { return m.parseFont(data, size); }
};

namespace {

using namespace wma_test::tsfb;

constexpr unsigned kControlOggFrames = 11072;  // lo que decodifica el Ogg de control (MANIFEST de 2.2d)

/// Una copia EXACTA: ni un byte de capacidad de mas detras, asi ASan ve cualquier lectura pasada el final.
struct Exact {
    std::unique_ptr<uint8_t[]> bytes;
    size_t size;
    explicit Exact(const std::vector<uint8_t>& v) : bytes(new uint8_t[v.size()]), size(v.size()) {
        std::memcpy(bytes.get(), v.data(), v.size());
    }
    tsf* load() const { return tsf_load_memory(bytes.get(), static_cast<int>(size)); }
};

/// Las reservas vivas de tsf antes de la prueba: lo que sobre al final es una fuga.
struct LeakCheck {
    long before = tsf_ext_probe_live_allocations();
    long leaked() const { return tsf_ext_probe_live_allocations() - before; }
};

struct FillWithPattern {
    FillWithPattern() { tsf_ext_probe_fill_allocations(1); }
    ~FillWithPattern() { tsf_ext_probe_fill_allocations(0); }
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

/// El `.sf3` de control de 2.2d. Con `eosAtSmplEnd` es el de la convencion de GeneralUser: la region
/// cierra EXACTAMENTE en `fontSampleCount`, que es donde el render lee `input[end]`.
std::vector<uint8_t> controlSf3(bool eosAtSmplEnd) {
    std::vector<uint8_t> ogg = controlOgg();
    const uint32_t oggBytes = static_cast<uint32_t>(ogg.size());
    if (ogg.size() % 2) ogg.push_back(0);
    if (eosAtSmplEnd) ogg.insert(ogg.end(), 20000, 0);
    FontDef def = singleSample(oggSample(oggBytes));
    def.eosStart = eosAtSmplEnd ? static_cast<uint32_t>(ogg.size() / 2) : 0;
    return build(def, ogg);
}

/// El mismo Ogg como un solo stream (`smpo`): lo que tsf decodifica en `tsf_load_samples`.
std::vector<uint8_t> controlSmpo() {
    const std::vector<uint8_t> ogg = controlOgg();
    return build(singleSample(oggSample(static_cast<uint32_t>(ogg.size()))), ogg, "smpo");
}

/// Seis `shdr` sobre el mismo Ogg: 6 x 11072 frames pasan el primer crecimiento del buffer (65536
/// floats), asi que el SEGUNDO realloc de `tsf_decode_ogg` existe y es donde fallaba con doble free.
std::vector<uint8_t> sixOggSamples() {
    const std::vector<uint8_t> ogg = controlOgg();
    std::vector<uint8_t> smpl = ogg;
    smpl.resize(2 * ogg.size(), 0);  // REQ-048 D15: 6 aperturas del Ogg caben en 4 x smpl; el relleno no se abre ni se lee
    if (smpl.size() % 2) smpl.push_back(0);
    FontDef def = singleSample(oggSample(static_cast<uint32_t>(ogg.size())));
    for (int i = 1; i < 6; ++i) def.samples.push_back(oggSample(static_cast<uint32_t>(ogg.size())));
    return build(def, smpl);
}

/// El SF2 chico: un preset, una muestra PCM de `frames` shorts, SIN los 46 ceros del spec (así la region
/// cierra en el ultimo short, que es lo que el render no puede pasar).
std::vector<uint8_t> tinySf2(uint32_t frames = 64) {
    SampleDef s;
    s.end = frames;
    return build(singleSample(s), pcmRamp(frames));
}

void playUntilTheVoicesEnd(tsf* f, int key) {
    tsf_set_output(f, TSF_STEREO_INTERLEAVED, 44100, 0.0f);
    ASSERT_TRUE(tsf_set_max_voices(f, 4));
    ASSERT_TRUE(tsf_note_on(f, 0, key, 1.0f));
    std::vector<float> block(256 * 2);
    // Termina cuando la voz llega al final de su muestra (no por reloj); el tope es solo el de un test que no termina.
    for (int i = 0; i < 400 && tsf_active_voice_count(f) > 0; ++i) {
        tsf_render_float(f, block.data(), 256, 0);
    }
    EXPECT_EQ(tsf_active_voice_count(f), 0) << "la voz no llego al final de su muestra: el test no probo nada";
}

}  // namespace

// ===========================================================================
// AC-048.10 — el render lee sólo dentro de fontSamples
// ===========================================================================

// (4) Bug que atrapa: `fontSamples` sin muestra de guarda: la interpolacion lineal de la ultima
// muestra lee `input[fontSampleCount]`. Deterministico (sin sanitizers): el bloque tiene que medir
// `(count + 1) * 4` y la muestra extra valer 0. Mide el bloque con la sonda, antes de leer fuera.
struct GuardCase {
    const char* name;
    std::vector<uint8_t> (*make)();
    unsigned frames;  // fontSampleCount de ese font
};

class FontSamplesGuard : public ::testing::TestWithParam<GuardCase> {};

TEST_P(FontSamplesGuard, AC_048_10_TheBufferHasAZeroSampleAfterTheLastOne) {
    const Exact font(GetParam().make());
    const FillWithPattern fill;  // lo que tsf no escribe conserva 0xAA: la guarda tiene que ser un cero ESCRITO
    tsf* f = font.load();
    ASSERT_NE(f, nullptr) << GetParam().name;
    const float* samples = nullptr;
    unsigned offset = 0, end = 0, loopStart = 0, loopEnd = 0;
    ASSERT_EQ(tsf_ext_region_samples(f, 0, 0, &samples, &offset, &end, &loopStart, &loopEnd), 1);

    const size_t frames = GetParam().frames;
    const size_t block = tsf_ext_probe_block_bytes(samples);
    ASSERT_GE(block, (frames + 1) * sizeof(float))
        << GetParam().name << ": fontSamples mide " << block << " bytes y tiene " << frames
        << " muestras: la ultima interpolacion lee fuera";
    EXPECT_EQ(samples[frames], 0.0f) << GetParam().name << ": la muestra de guarda no es cero";
    tsf_close(f);
}

INSTANTIATE_TEST_SUITE_P(Tsf, FontSamplesGuard,
                         ::testing::Values(GuardCase{"sf2", [] { return tinySf2(64); }, 64},
                                           GuardCase{"sf3", [] { return controlSf3(true); }, kControlOggFrames},
                                           GuardCase{"smpo", [] { return controlSmpo(); }, kControlOggFrames}),
                         [](const ::testing::TestParamInfo<GuardCase>& i) { return std::string(i.param.name); });

// (4) Bug que atrapa: el mismo, visto por ASan: renderizar una voz hasta su ultima muestra. Con el
// `.sf3` de control de 2.2d (la region cierra en fontSampleCount) y con un SF2 sin los 46 ceros.
TEST(RenderToTheLastSample, AC_048_10_TheControlSf3StaysInsideFontSamples) {
    const Exact font(controlSf3(true));
    tsf* f = font.load();
    ASSERT_NE(f, nullptr);
    playUntilTheVoicesEnd(f, 60);
    tsf_close(f);
}

TEST(RenderToTheLastSample, AC_048_10_AnSf2WithoutTrailingZerosStaysInsideFontSamples) {
    const Exact font(tinySf2(64));
    tsf* f = font.load();
    ASSERT_NE(f, nullptr);
    playUntilTheVoicesEnd(f, 60);
    tsf_close(f);
}

// (9) Bug que atrapa: un `smpo` cuyo Ogg decodifica 0 frames carga con fontSampleCount == 0, y
// `add_start_offset` deja la posicion en `end - 1 = -1`: el render lee `input[(unsigned)-1.0]`.
// Un font sin muestras se rechaza. El Ogg es el de control sin sus paquetes de audio (solo las
// paginas de encabezado): stb lo abre y no decodifica ni un frame (premisa afirmada).
namespace {

std::vector<uint8_t> oggHeadersOnly(const std::vector<uint8_t>& ogg) {
    size_t at = 0;
    while (at + 27 <= ogg.size() && std::memcmp(&ogg[at], "OggS", 4) == 0) {
        const uint8_t segments = ogg[at + 26];
        size_t pageBytes = 27 + segments;
        for (int i = 0; i < segments; ++i) pageBytes += ogg[at + 27 + i];
        uint64_t granule = 0;
        for (int i = 7; i >= 0; --i) granule = (granule << 8) | ogg[at + 6 + i];
        if (granule != 0 && granule != ~uint64_t{0}) break;  // la primera pagina con audio
        at += pageBytes;
    }
    return std::vector<uint8_t>(ogg.begin(), ogg.begin() + static_cast<std::ptrdiff_t>(at));
}

}  // namespace

TEST(ZeroFrameSmpo, AC_048_10_AFontWithoutSamplesIsRejected) {
    const std::vector<uint8_t> headers = oggHeadersOnly(controlOgg());
    ASSERT_GT(headers.size(), 100u);
    ASSERT_LT(headers.size(), controlOgg().size()) << "no se recorto ningun paquete de audio";
    int error = 0;
    stb_vorbis* v = stb_vorbis_open_memory(headers.data(), static_cast<int>(headers.size()), &error, nullptr);
    ASSERT_NE(v, nullptr) << "premisa: stb abre el Ogg sin audio (error " << error << ")";
    float** outputs = nullptr;
    ASSERT_EQ(stb_vorbis_get_frame_float(v, nullptr, &outputs), 0) << "premisa: decodifica 0 frames";
    stb_vorbis_close(v);

    const Exact font(build(singleSample(oggSample(100)), headers, "smpo"));
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr) << "cargo un font con fontSampleCount == 0";
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

// ===========================================================================
// AC-048.9 — conteo y llenado de regiones
// ===========================================================================

// (5) Bug que atrapa: el conteo de `tsf_load_presets` no hereda las zonas globales y el llenado si:
// `regionNum` sobra y las regiones del final quedan SIN escribir (basura). Dos presets con rangos de
// teclas / velocity en la zona global del preset y en la del instrumento, tales que hoy el conteo
// (3 y 2) no es lo escrito (2 y 1). Las regiones sin escribir conservan el 0xAA del allocator.
TEST(RegionCount, AC_048_9_RegionNumIsWhatWasWrittenAndWhatTheModulatorReaderCounts) {
    FontDef def;
    def.presets.push_back({"keys", 0, 0, {Zone{{keyRange(40, 80)}}, Zone{{instrument(0)}}}});
    def.presets.push_back({"vels", 1, 0, {Zone{{velRange(64, 127)}}, Zone{{instrument(1)}}}});
    def.instruments.push_back({"I0", {Zone{{keyRange(70, 127)}},                 // global: hereda Z3
                                      Zone{{keyRange(0, 30), sampleId(0)}},       // fuera de [40,80]: no hay region
                                      Zone{{keyRange(50, 60), sampleId(0)}},      // dentro
                                      Zone{{sampleId(0)}}}});                     // [70,127] ∩ [40,80]
    def.instruments.push_back({"I1", {Zone{{}},                                  // global vacia
                                      Zone{{velRange(0, 40), sampleId(0)}},       // fuera de [64,127]
                                      Zone{{sampleId(0)}}}});
    SampleDef s;
    s.end = 64;
    def.samples.push_back(s);
    const Exact font(build(def, pcmRamp(64)));

    const FillWithPattern fill;
    const LeakCheck leak;
    tsf* f = font.load();
    ASSERT_NE(f, nullptr);

    std::map<int, int> readerCount;
    for (const auto& r : wma::sfmod::readRegionModulators(font.bytes.get(), font.size)) ++readerCount[r.presetIndex];
    ASSERT_EQ(readerCount[0], 2) << "premisa: el lector hereda las zonas globales";
    ASSERT_EQ(readerCount[1], 1);

    for (int p = 0; p < 2; ++p) {
        const int regionNum = tsf_ext_preset_region_count(f, p);
        int written = 0;
        for (int r = 0; r < regionNum; ++r) {
            if (tsf_ext_probe_region_is_unwritten(f, p, r) == 0) ++written;
        }
        EXPECT_EQ(regionNum, written) << "preset " << p << ": regionNum cuenta regiones que nadie escribio";
        EXPECT_EQ(regionNum, readerCount[p]) << "preset " << p << ": el indice de region no coincide con el del lector de moduladores";
    }
    tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

// ===========================================================================
// AC-048.11 — la carga que falla
// ===========================================================================

// (6) y todo el camino de error: fallo inyectado en la k-esima reserva, para TODO k, hasta que la
// carga pasa entera sin que se pida la k-esima. Cada carga termina sin doble free (ASan), sin
// reservas vivas despues de cerrar (la sonda: vale en macOS, donde LeakSanitizer no existe). Bug
// que atrapa: el doble free de `tsf_decode_ogg` cuando falla el SEGUNDO crecimiento del buffer (hace
// falta `sixOggSamples`), una fuga de un buffer del hydra o del decoder en un camino de error.
struct SweepCase {
    const char* name;
    std::vector<uint8_t> (*make)();
};

class AllocationFailureSweep : public ::testing::TestWithParam<SweepCase> {};

TEST_P(AllocationFailureSweep, AC_048_11_EveryKthReservationFailsCleanly) {
    const Exact font(GetParam().make());
    constexpr size_t kMaxK = 4000;  // tope de un barrido que no termina; los fonts piden decenas
    size_t k = 1, rejected = 0;
    bool completed = false;
    for (; k <= kMaxK; ++k) {
        const LeakCheck leak;
        tsf_ext_probe_fail_at_reservation(k);
        tsf* f = font.load();
        const bool fired = tsf_ext_probe_failure_fired() != 0;
        tsf_ext_probe_fail_at_reservation(0);
        if (!f) ++rejected;
        if (f) tsf_close(f);
        EXPECT_EQ(leak.leaked(), 0) << GetParam().name << ": la carga con la reserva " << k << " fallida pierde memoria";
        if (!fired) {
            EXPECT_NE(f, nullptr) << GetParam().name << ": sin fallo inyectado la carga tiene que pasar";
            completed = true;
            break;
        }
    }
    ASSERT_TRUE(completed) << GetParam().name << ": el barrido no termino en " << kMaxK;
    EXPECT_GT(rejected, 0u) << GetParam().name << ": ningun fallo inyectado rechazo la carga";
}

INSTANTIATE_TEST_SUITE_P(Tsf, AllocationFailureSweep,
                         ::testing::Values(SweepCase{"sf3_control", [] { return controlSf3(false); }},
                                           SweepCase{"sf3_control_eos_at_end", [] { return controlSf3(true); }},
                                           SweepCase{"sf3_six_samples", [] { return sixOggSamples(); }},
                                           SweepCase{"smpo_control", [] { return controlSmpo(); }},
                                           SweepCase{"sf2_tiny", [] { return tinySf2(64); }}),
                         [](const ::testing::TestParamInfo<SweepCase>& i) { return std::string(i.param.name); });

namespace {

struct NamedChunk {
    const char* id;
    const std::vector<uint8_t>* payload;
};

std::vector<uint8_t> pdtaWith(const Hydra& h, const char* repeated) {
    const NamedChunk chunks[] = {{"phdr", &h.phdr}, {"pbag", &h.pbag}, {"pmod", &h.pmod},
                                 {"pgen", &h.pgen}, {"inst", &h.inst}, {"ibag", &h.ibag},
                                 {"imod", &h.imod}, {"igen", &h.igen}, {"shdr", &h.shdr}};
    std::vector<uint8_t> contents;
    for (const NamedChunk& c : chunks) putChunk(contents, c.id, *c.payload);
    for (const NamedChunk& c : chunks) {
        if (std::strcmp(c.id, repeated) == 0) putChunk(contents, c.id, *c.payload);
    }
    return listChunk("pdta", contents);
}

}  // namespace

// (7) Bug que atrapa: un chunk del hydra repetido pisa el puntero del primero (fuga) y el font carga
// con el ultimo; el lector de moduladores tambien se queda con el ultimo. Se rechaza.
class RepeatedHydraChunk : public ::testing::TestWithParam<const char*> {};

TEST_P(RepeatedHydraChunk, AC_048_11_IsRejectedWithoutLeaking) {
    const Hydra h = hydra(singleSample([] { SampleDef s; s.end = 64; return s; }()));
    const Exact font(sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaWith(h, GetParam())}));
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr) << "un `" << GetParam() << "` repetido no se rechazo";
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0) << "fuga con `" << GetParam() << "` repetido";
}

INSTANTIATE_TEST_SUITE_P(Tsf, RepeatedHydraChunk,
                         ::testing::Values("phdr", "pbag", "pmod", "pgen", "inst", "ibag", "imod", "igen", "shdr"),
                         [](const ::testing::TestParamInfo<const char*>& i) { return std::string(i.param); });

// (7) Bug que atrapa: un segundo `LIST pdta` vuelve a reservar los nueve chunks (fuga de los nueve).
TEST(RepeatedHydraChunk, AC_048_11_ASecondListPdtaIsRejectedWithoutLeaking) {
    const Hydra h = hydra(singleSample([] { SampleDef s; s.end = 64; return s; }()));
    const Exact font(sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h), pdtaList(h)}));
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

// (7) Bug que atrapa: sin el chequeo `pdtaSeen`, los nueve chunks repartidos entre DOS `LIST pdta` no repiten
// ninguno (cada `HandleChunk` ve su puntero en NULL) y el font carga con la hydra partida; un font con dos
// `LIST pdta` no es un font. A diferencia del test de arriba (hydra completa dos veces), aca el segundo pdta
// solo trae `shdr`: lo unico que lo rechaza es el chequeo del segundo `LIST pdta`.
TEST(RepeatedHydraChunk, AC_048_11_AHydraSplitAcrossTwoListPdtaIsRejectedWithoutLeaking) {
    const Hydra h = hydra(singleSample([] { SampleDef s; s.end = 64; return s; }()));
    std::vector<uint8_t> first, second;
    putChunk(first, "phdr", h.phdr); putChunk(first, "pbag", h.pbag); putChunk(first, "pmod", h.pmod);
    putChunk(first, "pgen", h.pgen); putChunk(first, "inst", h.inst); putChunk(first, "ibag", h.ibag);
    putChunk(first, "imod", h.imod); putChunk(first, "igen", h.igen);
    putChunk(second, "shdr", h.shdr);
    const Exact font(sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), listChunk("pdta", first), listChunk("pdta", second)}));
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) {
        tsf_close(f);
    }
    EXPECT_EQ(leak.leaked(), 0);
}

// (8) Bug que atrapa: el RIFF `sfbk` sin acotar al stream: sus listas heredan el largo mentiroso y
// cada reserva sigue lo que el archivo DICE. Un RIFF que declara mas de lo que hay se rechaza, aunque
// lo que si hay sea un font completo. Incluye un chunk final de 0xFFFFFFF0 bytes: `skip` sumaba
// `pos + count` y daba la vuelta (solo alcanzable con un RIFF que miente: tsf_stream_memory_skip).
class RiffLargerThanTheStream : public ::testing::TestWithParam<uint32_t> {};

TEST_P(RiffLargerThanTheStream, AC_048_11_IsRejected) {
    const std::vector<uint8_t> honest = tinySf2(64);
    const uint32_t base = static_cast<uint32_t>(honest.size() - 8);
    const uint32_t delta = GetParam();
    const uint32_t claimed = delta == 0xFFFFFFFFu ? delta : base + delta;
    std::vector<uint8_t> bytes = honest;
    bytes[4] = claimed & 0xFF; bytes[5] = (claimed >> 8) & 0xFF;
    bytes[6] = (claimed >> 16) & 0xFF; bytes[7] = (claimed >> 24) & 0xFF;
    const Exact font(bytes);
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr) << "un RIFF que declara " << claimed << " bytes en un stream de " << font.size << " cargo";
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

INSTANTIATE_TEST_SUITE_P(Tsf, RiffLargerThanTheStream, ::testing::Values(2u, 0x1000u, 0xFFFFFFFFu),
                         [](const ::testing::TestParamInfo<uint32_t>& i) { return "plus_" + std::to_string(i.param); });

TEST(RiffLargerThanTheStream, AC_048_11_ATrailingChunkOf0xFFFFFFF0BytesIsRejected) {
    std::vector<uint8_t> bytes = tinySf2(64);
    putChunk(bytes, "JUNK", {});
    // El JUNK final declara 0xFFFFFFF0 bytes: el RIFF tambien tiene que declarar de mas para que el chunk "entre".
    const size_t junk = bytes.size() - 8;
    for (int i = 0; i < 4; ++i) bytes[junk + 4 + i] = static_cast<uint8_t>((0xFFFFFFF0u >> (8 * i)) & 0xFF);
    for (int i = 0; i < 4; ++i) bytes[4 + i] = 0xFF;
    const Exact font(bytes);
    const LeakCheck leak;
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

namespace {

void patch32(std::vector<uint8_t>& bytes, size_t at, uint32_t value) {
    for (int i = 0; i < 4; ++i) bytes[at + i] = static_cast<uint8_t>((value >> (8 * i)) & 0xFF);
}
uint32_t get32(const std::vector<uint8_t>& bytes, size_t at) {
    return static_cast<uint32_t>(bytes[at]) | (static_cast<uint32_t>(bytes[at + 1]) << 8) |
           (static_cast<uint32_t>(bytes[at + 2]) << 16) | (static_cast<uint32_t>(bytes[at + 3]) << 24);
}
size_t find4(const std::vector<uint8_t>& bytes, const char* id) {
    const auto it = std::search(bytes.begin(), bytes.end(), id, id + 4);
    return static_cast<size_t>(it - bytes.begin());
}

/// Hace que un chunk DECLARE `newSize` bytes (los contenedores crecen igual, asi nada lo desmiente
/// salvo el largo del stream).
std::vector<uint8_t> inflated(std::vector<uint8_t> bytes, const char* chunk, const char* list, uint32_t newSize) {
    const size_t c = find4(bytes, chunk);
    const size_t l = find4(bytes, list);
    const uint32_t delta = newSize - get32(bytes, c + 4);
    patch32(bytes, c + 4, newSize);
    patch32(bytes, l - 4, get32(bytes, l - 4) + delta);
    patch32(bytes, 4, get32(bytes, 4) + delta);
    return bytes;
}

}  // namespace

// (8) Bug que atrapa: `tsf_load_samples` / `HandleChunk` reservan lo que el chunk DECLARA (hasta 4 GB)
// aunque el archivo mida mil bytes. Toda reserva queda <= el archivo (D7). Con un `smpl` y con un
// `shdr` que declaran de mas. Un contenedor (LIST/RIFF) de
// menos de 4 bytes, que NO cubren estos dos, lo cubre ShortContainerSize.
TEST(DeclaredLargerThanTheFile, AC_048_11_ASampleChunkIsNotReservedPastTheFile) {
    const std::vector<uint8_t> bytes = inflated(tinySf2(64), "smpl", "sdta", 8u * 1024 * 1024);
    const Exact font(bytes);
    const LeakCheck leak;
    tsf_ext_probe_reset();
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_LE(tsf_ext_probe_largest_request(), font.size) << "una reserva de las que declara el archivo, no del archivo";
    EXPECT_EQ(leak.leaked(), 0);
}

TEST(DeclaredLargerThanTheFile, AC_048_11_AHydraChunkIsNotReservedPastTheFile) {
    const std::vector<uint8_t> bytes = inflated(tinySf2(64), "shdr", "pdta", 46u * 100000);
    const Exact font(bytes);
    const LeakCheck leak;
    tsf_ext_probe_reset();
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_LE(tsf_ext_probe_largest_request(), font.size);
    EXPECT_EQ(leak.leaked(), 0);
}

// (8) Bug que atrapa: `LIST`/`RIFF` con size < 4 restaba 4 de un unsigned y daba ~0xFFFFFFFC: los hijos se
// acotaban contra eso y `HandleChunk` reservaba lo que declara el hijo (un archivo de ~500 B pedia 380 MB).
// El pdta/sdta de size 0 o 2 va seguido de su tipo y de un hijo que declara de mas; el RIFF de size 0 es el
// mismo desborde un nivel arriba. Rechazo, sin fuga y sin pedir mas que el archivo.
struct ShortContainer {
    const char* name;
    std::vector<uint8_t> (*make)();
};

namespace {

std::vector<uint8_t> listWithClaimedSize(const char* type, uint32_t claimed, const char* childId, uint32_t childClaimed) {
    std::vector<uint8_t> out;
    putFourCC(out, "LIST");
    put32(out, claimed);
    putFourCC(out, type);
    putFourCC(out, childId);
    put32(out, childClaimed);
    for (int i = 0; i < 16; ++i) out.push_back(0);
    return out;
}

std::vector<uint8_t> sfbkWithTail(const std::vector<uint8_t>& tail) {
    return sfbk({infoList(), tail});
}

}  // namespace

class ShortContainerSize : public ::testing::TestWithParam<ShortContainer> {};

TEST_P(ShortContainerSize, AC_048_11_IsRejectedWithoutReservingPastTheFile) {
    const Exact font(GetParam().make());
    const LeakCheck leak;
    tsf_ext_probe_reset();
    tsf* f = font.load();
    EXPECT_EQ(f, nullptr) << GetParam().name;
    if (f) {
        tsf_close(f);
    }
    EXPECT_LE(tsf_ext_probe_largest_request(), font.size) << "pidio mas de lo que mide el archivo: " << GetParam().name;
    EXPECT_EQ(leak.leaked(), 0);
}

INSTANTIATE_TEST_SUITE_P(
    Tsf, ShortContainerSize,
    ::testing::Values(
        ShortContainer{"list_pdta_0", [] { return sfbkWithTail(listWithClaimedSize("pdta", 0, "phdr", 38u * 10000000u)); }},
        ShortContainer{"list_pdta_2", [] { return sfbkWithTail(listWithClaimedSize("pdta", 2, "phdr", 38u * 10000000u)); }},
        ShortContainer{"list_sdta_0", [] { return sfbkWithTail(listWithClaimedSize("sdta", 0, "smpl", 0x10000000u)); }},
        ShortContainer{"riff_0", [] {
            std::vector<uint8_t> bytes = sfbk({infoList(), listWithClaimedSize("pdta", 0, "phdr", 38u * 10000000u)});
            for (size_t i = 4; i < 8; ++i) {
                bytes[i] = 0;
            }
            return bytes;
        }}),
    [](const ::testing::TestParamInfo<ShortContainer>& i) { return std::string(i.param.name); });

// (8) Bug que atrapa: `skip` sumaba `pos + count` en unsigned y daba la vuelta: con `count` cerca de 4 GB
// "entraba" en el buffer y dejaba la posicion corrida. Se llama directo (la sonda): por `tsf_load_memory` el
// RIFF acotado al buffer ya no deja llegar a un `count` asi, y el chequeo no se veria.
TEST(MemorySkip, AC_048_11_ACountThatWrapsPastTheEndIsRejected) {
    unsigned int after = 0;
    EXPECT_EQ(tsf_ext_probe_memory_skip(100, 60, 0xFFFFFFF0u, &after), 0);
    EXPECT_EQ(after, 60u) << "un skip rechazado no mueve la posicion";
    EXPECT_EQ(tsf_ext_probe_memory_skip(100, 60, 41, &after), 0);
    EXPECT_EQ(tsf_ext_probe_memory_skip(100, 60, 40, &after), 1) << "control: hasta el final es valido";
    EXPECT_EQ(after, 100u);
}

namespace {

/// Un stream cuyo dato se acaba en `limit` (como un archivo cortado o un error de E/S) sin que tsf
/// sepa el total: la lectura devuelve lo que quedaba, o 0.
struct CutStream {
    const uint8_t* data;
    size_t limit, pos;
};
int cutRead(void* self, void* ptr, unsigned int size) {
    CutStream* s = static_cast<CutStream*>(self);
    const size_t n = std::min<size_t>(size, s->limit - s->pos);
    std::memcpy(ptr, s->data + s->pos, n);
    s->pos += n;
    return static_cast<int>(n);
}
int cutSkip(void* self, unsigned int count) {
    CutStream* s = static_cast<CutStream*>(self);
    if (count > s->limit - s->pos) return 0;
    s->pos += count;
    return 1;
}

}  // namespace

// (8) Bug que atrapa: `TSFR` ignora el retorno de `read` y `tsf_load_samples` toma una lectura corta
// como buena: el font carga con registros del hydra o muestras SIN INICIALIZAR (aca, 0xAA). Se corta
// el stream en cada offset: ningun font cortado carga. Dos ordenes de chunks, para cortar tanto el
// `shdr` (ultimo del pdta) como el `smpl` (ultimo del archivo).
class ShortRead : public ::testing::TestWithParam<bool> {};

TEST_P(ShortRead, AC_048_11_EveryTruncatedStreamIsRejected) {
    const bool sdtaLast = GetParam();
    const Hydra h = hydra(singleSample([] { SampleDef s; s.end = 64; return s; }()));
    const std::vector<uint8_t> font =
        sdtaLast ? sfbk({infoList(), pdtaList(h), sdtaList("smpl", pcmRamp(64))})
                 : sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h)});
    const Exact exact(font);
    const FillWithPattern fill;

    std::vector<size_t> accepted;
    const LeakCheck leak;
    for (size_t cut = 1; cut < exact.size; ++cut) {
        CutStream state{exact.bytes.get(), cut, 0};
        tsf_stream stream{&state, &cutRead, &cutSkip};
        tsf* f = tsf_load(&stream);
        if (f) {
            accepted.push_back(cut);
            tsf_close(f);
        }
    }
    EXPECT_TRUE(accepted.empty()) << accepted.size() << " cortes cargaron un font (el primero en " << accepted.front()
                                  << " de " << exact.size << " bytes)";
    EXPECT_EQ(leak.leaked(), 0);

    CutStream whole{exact.bytes.get(), exact.size, 0};
    tsf_stream stream{&whole, &cutRead, &cutSkip};
    tsf* f = tsf_load(&stream);
    EXPECT_NE(f, nullptr) << "control: el font entero tiene que cargar";
    if (f) tsf_close(f);
}

INSTANTIATE_TEST_SUITE_P(Tsf, ShortRead, ::testing::Values(false, true),
                         [](const ::testing::TestParamInfo<bool>& i) { return i.param ? "sdta_last" : "pdta_last"; });

// (8) Bug que atrapa: se ignoraba el retorno de `skip`. Un font completo con un chunk de relleno al final
// que el stream no alcanza a saltar (cortado dentro de el) carga como si nada. Un chunk desconocido en cada
// nivel donde tsf salta chunks: a nivel del `sfbk`, dentro de `sdta` y dentro de `pdta`.
class ShortSkip : public ::testing::TestWithParam<int> {};

TEST_P(ShortSkip, AC_048_11_AnUnskippableChunkRejectsTheFont) {
    const Hydra h = hydra(singleSample([] { SampleDef s; s.end = 64; return s; }()));
    const std::vector<uint8_t> junk(100, 0x55);
    std::vector<uint8_t> bytes;
    if (GetParam() == 0) {
        std::vector<uint8_t> tail;
        putChunk(tail, "JUNK", junk);
        bytes = sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(h), tail});
    } else if (GetParam() == 1) {
        std::vector<uint8_t> contents;
        putChunk(contents, "smpl", pcmRamp(64));
        putChunk(contents, "JUNK", junk);
        bytes = sfbk({infoList(), pdtaList(h), listChunk("sdta", contents)});
    } else {
        std::vector<uint8_t> contents = hydraChunks(h);
        putChunk(contents, "JUNK", junk);
        bytes = sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), listChunk("pdta", contents)});
    }
    const Exact exact(bytes);
    const LeakCheck leak;

    CutStream whole{exact.bytes.get(), exact.size, 0};
    tsf_stream wholeStream{&whole, &cutRead, &cutSkip};
    tsf* control = tsf_load(&wholeStream);
    EXPECT_NE(control, nullptr) << "control: el font entero tiene que cargar";
    if (control) {
        tsf_close(control);
    }

    CutStream cut{exact.bytes.get(), exact.size - 50, 0};
    tsf_stream cutStream{&cut, &cutRead, &cutSkip};
    tsf* f = tsf_load(&cutStream);
    EXPECT_EQ(f, nullptr) << "el chunk de relleno quedo cortado y el font cargo";
    if (f) {
        tsf_close(f);
    }
    EXPECT_EQ(leak.leaked(), 0);
}

INSTANTIATE_TEST_SUITE_P(Tsf, ShortSkip, ::testing::Values(0, 1, 2),
                         [](const ::testing::TestParamInfo<int>& i) {
                             return i.param == 0 ? "sfbk_level" : i.param == 1 ? "in_sdta" : "in_pdta";
                         });

// (8) Bug que atrapa: `tsf_load_memory(buffer, -1)` toma `total = 0xFFFFFFFF` y lee hasta donde el
// RIFF diga: con un buffer valido carga, y con uno corto lee fuera del buffer del llamador.
class NegativeSize : public ::testing::TestWithParam<int> {};

TEST_P(NegativeSize, AC_048_11_TsfLoadMemoryRejectsIt) {
    const Exact font(tinySf2(64));
    const LeakCheck leak;
    tsf* f = tsf_load_memory(font.bytes.get(), GetParam());
    EXPECT_EQ(f, nullptr);
    if (f) tsf_close(f);
    EXPECT_EQ(leak.leaked(), 0);
}

INSTANTIATE_TEST_SUITE_P(Tsf, NegativeSize, ::testing::Values(-1, INT_MIN),
                         [](const ::testing::TestParamInfo<int>& i) { return i.param == -1 ? "minus_one" : "int_min"; });

// (8) Bug que atrapa: sin buffer, `tsf_load_memory` leia desde NULL + pos.
TEST(NegativeSize, AC_048_11_TsfLoadMemoryRejectsANullBuffer) {
    const LeakCheck leak;
    tsf* f = tsf_load_memory(nullptr, 100);
    EXPECT_EQ(f, nullptr);
    if (f) {
        tsf_close(f);
    }
    EXPECT_EQ(leak.leaked(), 0);
}

// Casos: 0 = INT_MAX + 1, 1 = 0xFFFFFFFF, 2 = size_t(-1). Ojo: estos tres los rechaza tsf igual (un `size`
// negativo) aunque se quite el chequeo `size > INT_MAX` de parseFont; solo guardan que el cast no se vuelva a
// usar sin mirar. El que depende de ese chequeo es ASizeThatWrapsToAValidIntIsRejected (2^32 + N, solo 64 bits).
// (8) Lo que afirma: con un size > INT_MAX `parseFont` devuelve NULL, sin leer (el buffer es chico y exacto).
// Con 2^31 y 2^32 - 1 el cast da INT_MIN y -1, que `tsf_load_memory` rechaza por si solo: el test no distingue
// si ataja el chequeo de `parseFont` o el de tsf (ver el «Ojo»). El bug que `parseFont` evita (castear `size_t` a
// `int` sin mirar y que el lector de moduladores lea con el size_t crudo) solo es observable con 2^32 + N, abajo.
// Se llama por `SoundFontManagerTestAccess` (friend, arriba): el unico llamador publico con un tamaño > INT_MAX
// es un archivo de mas de 2 GB, que un test no puede mapear.
class ParseFontSize : public ::testing::TestWithParam<size_t> {};

TEST_P(ParseFontSize, AC_048_11_ASizeAboveIntMaxIsRejected) {
    const Exact font(tinySf2(64));
    SoundFontManager manager;
    const LeakCheck leak;
    ActiveFont* parsed = SoundFontManagerTestAccess::parseFont(manager, font.bytes.get(), GetParam());
    EXPECT_EQ(parsed, nullptr);
    if (parsed) {
        tsf_close(parsed->sf);
        delete parsed;
    }
    EXPECT_EQ(leak.leaked(), 0);
}

// (8) Bug que atrapa: un size de 2^32 + N pasa el cast a int como N, y tsf carga el font entero mientras el
// lector de moduladores recibe el size_t crudo. Solo en 64 bits (en 32 el size_t no puede valer 2^32 + N).
TEST(ParseFontSize, AC_048_11_ASizeThatWrapsToAValidIntIsRejected) {
    if (sizeof(size_t) < 8) {
        GTEST_SKIP() << "size_t de 32 bits";
    }
    const Exact font(tinySf2(64));
    SoundFontManager manager;
    const LeakCheck leak;
    const uint64_t wrapped = (static_cast<uint64_t>(1) << 32) + font.size;
    ActiveFont* parsed = SoundFontManagerTestAccess::parseFont(manager, font.bytes.get(), static_cast<size_t>(wrapped));
    EXPECT_EQ(parsed, nullptr);
    if (parsed) {
        tsf_close(parsed->sf);
        delete parsed;
    }
    EXPECT_EQ(leak.leaked(), 0);
}

INSTANTIATE_TEST_SUITE_P(Tsf, ParseFontSize,
                         ::testing::Values(static_cast<size_t>(INT_MAX) + 1, static_cast<size_t>(0xFFFFFFFFu),
                                           static_cast<size_t>(-1)),
                         [](const ::testing::TestParamInfo<size_t>& i) {
                             // Indice, no valor: en 32 bits 0xFFFFFFFF y size_t(-1) son el mismo numero y gtest
                             // aborta con dos nombres iguales.
                             return "case_" + std::to_string(i.index);
                         });
