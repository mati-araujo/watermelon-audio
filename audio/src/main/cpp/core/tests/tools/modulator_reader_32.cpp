// modulator_reader_32 — REQ-048 S5 (tercera y cuarta revision, D12): `findHydra` y `tsf_riffchunk_read` con un size_t de 32 bits.
//
// El defecto que vigila (`body + chunkSize` e `inner + 8 + isize` del lector, y `8 + chunk->size` de tsf y del lector, sumas que dan
// la vuelta con un size_t de 32 bits; armeabi-v7a y x86 shippean) solo existe en 32 bits: en 64 la suma no da la vuelta y los tests de
// la suite (`ReaderParity.*`) pasan con y sin la guarda. Una TU suelta, sin gtest: el lector es header-only y tsf entra por su
// implementacion (con stb_vorbis, como `tsf_impl.cpp`, sin la sonda). Detalle del paso en ci.yml (job `cpp-tests`).
//
//   g++ -m32 -std=c++20 -O1 -w -I<cpp>/engines -I<cpp>/thirdparty/tinysoundfont -I<cpp>/core/tests modulator_reader_32.cpp -o modulator_reader_32 -lm && ./modulator_reader_32
//
// Arma en memoria tres fonts: un font benigno (control) y los dos escenarios de la revision, que tsf CORTA (un hijo que no cabe en su
// padre) y que un lector con sumas de 32 bits no corta:
//   A  al final del RIFF, 8 bytes en cero (id invalido: tsf deja de leer) y despues un `junk` de largo 0xFFFFFFF0: `body + chunkSize`
//      da la vuelta, `at` retrocede y `findHydra` no termina.
//   B  dentro del `pdta`, tras los nueve chunks, un `pgen` de largo 0xFFFFFFF0: `inner + 8 + isize` da la vuelta, el segundo `pgen`
//      pisa al primero con 1 073 741 820 registros y `readRegionModulators` lee fuera del buffer.
// Y los escenarios de la cuarta revision (`support/RiffLengthScenarios.h`: un hijo de largo 0xFFFFFFF8 o 0xFFFFFFFC en el RIFF, en el pdta,
// un `LIST INFO` y un `LIST pdta` que miente): para cada uno tsf y el lector dan lo que dan en 64 bits (con cuantas regiones carga tsf, o
// que lo rechaza) y el lector ve el mismo hydra que tsf.
// Sale 0 si en los tres el lector termina (una alarma de 60 s lo mata si no), cada chunk que ubica cabe en el buffer y ve las mismas
// regiones que el control; 1 si no.

#define STB_VORBIS_NO_STDIO
#include "stb_vorbis.c"
#define TSF_IMPLEMENTATION
#include "tsf.h"

#include <unistd.h>

#include <cstdint>
#include <cstdio>
#include <vector>

#include "SoundFontModulatorReader.h"
#include "support/RiffLengthScenarios.h"
#include "support/TsfFontBuilder.h"

using namespace wma_test::tsfb;

namespace {

constexpr int kRegions = 3;

FontDef benignDef() {
    SampleDef sample;
    sample.end = 64;
    FontDef def = singleSample(sample);
    def.instruments[0].zones.assign(1, Zone{{}});
    def.instruments[0].zones.resize(1 + kRegions, Zone{{sampleId(0)}});
    return def;
}

std::vector<uint8_t> header(const char* id, uint32_t size) {
    std::vector<uint8_t> out;
    wma_test::sf2::putFourCC(out, id);
    wma_test::sf2::put32(out, size);
    return out;
}

std::vector<uint8_t> scenarioA() {
    std::vector<uint8_t> zero(8, 0);
    return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), pdtaList(hydra(benignDef())), zero, header("junk", 0xFFFFFFF0u)});
}

std::vector<uint8_t> scenarioB() {
    const Hydra h = hydra(benignDef());
    std::vector<uint8_t> body = hydraChunks(h);
    const std::vector<uint8_t> bad = header("pgen", 0xFFFFFFF0u);
    body.insert(body.end(), bad.begin(), bad.end());
    return sfbk({infoList(), sdtaList("smpl", pcmRamp(64)), listChunk("pdta", body)});
}

bool within(const wma::sfmod::riff::Span& span, std::size_t record, const std::vector<uint8_t>& font) {
    if (!span.begin) return false;
    const std::uint8_t* end = font.data() + font.size();
    return span.begin >= font.data() && span.begin <= end && span.count <= static_cast<std::size_t>(end - span.begin) / record;
}

bool check(const char* name, const std::vector<uint8_t>& font) {
    const wma::sfmod::Hydra h = wma::sfmod::findHydra(font.data(), font.size());
    const bool inside = within(h.phdr, 38, font) && within(h.pbag, 4, font) && within(h.pmod, 10, font) && within(h.pgen, 4, font) &&
                        within(h.inst, 22, font) && within(h.ibag, 4, font) && within(h.imod, 10, font) && within(h.igen, 4, font) &&
                        within(h.shdr, 46, font);
    std::printf("%s: sizeof(size_t)=%zu complete=%d pgen.count=%zu dentro_del_buffer=%d\n", name, sizeof(std::size_t), h.complete,
                h.pgen.count, inside);
    if (!h.complete || !inside) return false;
    const std::size_t regions = wma::sfmod::readRegionModulators(font.data(), font.size()).size();
    std::printf("%s: regiones=%zu (esperadas %d)\n", name, regions, kRegions);
    return regions == static_cast<std::size_t>(kRegions);
}

}  // namespace

// Lo que tsf carga de `font`: -1 si lo rechaza, si no las regiones del preset 0.
int tsfRegions(const std::vector<uint8_t>& font) {
    tsf* f = tsf_load_memory(font.data(), static_cast<int>(font.size()));
    if (!f) return -1;
    const int regions = f->presetNum > 0 ? f->presets[0].regionNum : 0;
    tsf_close(f);
    return regions;
}

bool checkSameAsHost(const wma_test::riffscn::Scenario& s) {
    const int tsfGot = tsfRegions(s.font);
    const wma::sfmod::Hydra h = wma::sfmod::findHydra(s.font.data(), s.font.size());
    const int readerGot = h.complete ? static_cast<int>(wma::sfmod::readRegionModulators(s.font.data(), s.font.size()).size()) : -1;
    const bool ok = tsfGot == s.regions && readerGot == s.regions && h.complete == (s.regions >= 0);
    std::printf("%s: tsf=%d lector=%d (64 bits: %d)%s\n", s.name.c_str(), tsfGot, readerGot, s.regions, ok ? "" : "  <-- DISTINTO");
    return ok;
}

int main() {
    std::setvbuf(stdout, nullptr, _IONBF, 0);  // si el alarm mata al lector, lo que alcanzo a decir queda
    alarm(60);  // un lector que no termina (escenario A) muere por SIGALRM: exit != 0
    bool ok = true;
    ok &= check("control", build(benignDef(), pcmRamp(64)));
    ok &= check("A (junk 0xFFFFFFF0 al final del RIFF)", scenarioA());
    ok &= check("B (pgen 0xFFFFFFF0 dentro del pdta)", scenarioB());
    for (const auto& s : wma_test::riffscn::scenarios()) ok &= checkSameAsHost(s);
    return ok ? 0 : 1;
}
