// measure_load_budget — REQ-048 S5 (AC-048.8): lo que pide la carga de un font, contra cada limite.
//
// Para cada font imprime lo que su carga pide y el limite que le toca (con su margen): los floats que
// produce contra 64 x los bytes de `smpl` (L2), los bytes de regiones contra max(16 MiB, el archivo) (L3),
// las visitas del recorrido de regiones contra max(1 M, 64 x los registros del hydra) (L4), los moduladores
// copiados por region y el trabajo de `resolve` (L5), y el pico de lo que pide la carga contra T = 640 MiB
// (L6, con lo del lector y la tabla de moduladores). No es un test: es la herramienta que produjo la tabla
// del catalogo de NoisyPad (los fonts no se versionan) y la que dice, con numeros, si un limite se pasa.
//
// Compila `tsf_impl.cpp` ADENTRO (con WMA_TSF_TEST_PROBES): asi ve `struct tsf` y las reservas de tsf pasan
// por la sonda de `tsf_ext.h`. Las del lector y la tabla (C++, `operator new`) las cuenta el `operator new`
// de ESTE archivo. Build, desde la raiz del repo:
//
//   clang++ -std=c++20 -O2 -w -DWMA_TSF_TEST_PROBES=1 \
//     -Iaudio/src/main/cpp -Iaudio/src/main/cpp/thirdparty/tinysoundfont -Iaudio/src/main/cpp/core/tests \
//     audio/src/main/cpp/core/tests/tools/measure_load_budget.cpp -o /tmp/measure_load_budget
//   /tmp/measure_load_budget FONT.sf3 FONT.sf2 ...
//
// Las definiciones (las mismas que usan los tests de core/tests/test_tsf_load_budget.cpp):
//  - floats producidos: los del buffer de muestras antes de la guarda (Ogg decodificado, PCM reconvertido).
//  - visita: cada iteracion de uno de los CUATRO bucles de `tsf_preset_regions` (pbag, pgen, ibag, igen),
//    en UNA pasada sobre todos los presets (la de conteo; la de llenado repite la misma cuenta).
//  - moduladores copiados: lo que cobra `LoadBudget::chargeCopied` en `readRegionModulators`: por region, |instrumentGlobal| +
//    |instrumentZone| + |presetGlobal| + |presetZone|, mas cada materializacion de una zona global.
//  - trabajo de `resolve`: lo que cobra el `WorkMeter` por merge, |base al entrar| x |incoming| + |incoming|^2 (cota
//    superior de las comparaciones), sumado en todas las regiones (instrumento: defaults <- global <- zona; preset:
//    vacio <- global <- zona; e instrumento <- preset).
//  - memoria del lector: lo que cobra `LoadBudget::chargeMemory` (cota superior; lo que la tabla suma esta aparte).
//  - bytes Ogg abiertos: la suma de los largos de los rangos que `tsf_decode_ogg` le pasa a `stb_vorbis_open_memory` (L7, D15),
//    contra 4 x los bytes de `smpl`; un SF2 no abre ninguno y `smpo` abre el chunk una vez.
//  - pico: bytes vivos que pide tsf (un realloc cuenta como reemplazo: vivos - viejo + nuevo) y, sobre lo que
//    queda vivo al volver de `tsf_load`, el pico de las reservas del lector y la tabla.

#define WMA_TSF_TEST_PROBES 1
#include "tsf_impl.cpp"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iterator>
#include <new>
#include <string>
#include <vector>

#include "engines/SoundFontModulatorTable.h"

// ---- el `operator new` que cuenta (solo lo que sigue vivo y su pico) ----------------------------------
namespace {
size_t gNewLive = 0, gNewPeak = 0;
constexpr size_t kNewHeader = 16;
}  // namespace
void* operator new(std::size_t n) {
    unsigned char* raw = static_cast<unsigned char*>(std::malloc(n + kNewHeader));
    if (!raw) throw std::bad_alloc();
    std::memcpy(raw, &n, sizeof n);
    gNewLive += n;
    if (gNewLive > gNewPeak) gNewPeak = gNewLive;
    return raw + kNewHeader;
}
void operator delete(void* p) noexcept {
    if (!p) return;
    unsigned char* raw = static_cast<unsigned char*>(p) - kNewHeader;
    size_t n;
    std::memcpy(&n, raw, sizeof n);
    gNewLive -= n;
    std::free(raw);
}
void operator delete(void* p, std::size_t) noexcept { operator delete(p); }

namespace {

constexpr double kMiB = 1024.0 * 1024.0;
constexpr size_t kCeilingBytes = 640u * 1024u * 1024u;  // T
constexpr size_t kStbBufferBytes = 1024u * 1024u;       // L1: el buffer de stb, ya cuenta en el pico

using wma::sfmod::riff::rd16;
using wma::sfmod::riff::rd32;

struct Chunks {
    const uint8_t* body[9] = {};  // phdr pbag pmod pgen inst ibag imod igen shdr
    size_t count[9] = {};
    size_t smplBytes = 0;
    bool smpo = false;
};
const char* const kIds[9] = {"phdr", "pbag", "pmod", "pgen", "inst", "ibag", "imod", "igen", "shdr"};
const size_t kRecord[9] = {38, 4, 10, 4, 22, 4, 10, 4, 46};

Chunks scan(const std::vector<uint8_t>& f) {
    Chunks c;
    if (f.size() < 12) return c;
    size_t at = 12;
    while (at + 8 <= f.size()) {
        const uint32_t size = rd32(&f[at + 4]);
        const size_t body = at + 8;
        if (!std::memcmp(&f[at], "LIST", 4) && body + 4 <= f.size()) {
            const bool pdta = !std::memcmp(&f[body], "pdta", 4), sdta = !std::memcmp(&f[body], "sdta", 4);
            size_t in = body + 4;
            const size_t end = std::min<size_t>(f.size(), body + size);
            while (in + 8 <= end) {
                const uint32_t isize = rd32(&f[in + 4]);
                if (pdta)
                    for (int i = 0; i < 9; ++i)
                        if (!std::memcmp(&f[in], kIds[i], 4) && isize % kRecord[i] == 0) {
                            c.body[i] = &f[in + 8];
                            c.count[i] = isize / kRecord[i];
                        }
                if (sdta && (!std::memcmp(&f[in], "smpl", 4) || !std::memcmp(&f[in], "smpo", 4))) {
                    c.smplBytes = isize;
                    c.smpo = f[in + 3] == 'o';
                }
                in += 8 + isize + (isize & 1);
            }
        }
        at = body + size + (size & 1);
    }
    return c;
}

// Las visitas de UNA pasada de `tsf_preset_regions` sobre todos los presets (ver la definicion arriba).
size_t countVisits(const Chunks& c) {
    size_t visits = 0;
    const size_t instNum = c.count[4];
    for (size_t p = 0; p + 1 < c.count[0]; ++p) {
        const uint16_t bagLo = rd16(c.body[0] + p * 38 + 24), bagHi = rd16(c.body[0] + (p + 1) * 38 + 24);
        for (uint16_t b = bagLo; b != bagHi && b + 1u < c.count[1]; ++b) {
            ++visits;
            const uint16_t gLo = rd16(c.body[1] + b * 4), gHi = rd16(c.body[1] + (b + 1) * 4);
            for (uint16_t g = gLo; g != gHi && g < c.count[3]; ++g) {
                ++visits;
                if (rd16(c.body[3] + g * 4) != 41) continue;
                const uint16_t inst = rd16(c.body[3] + g * 4 + 2);
                if (inst + 1u >= instNum) continue;
                const uint16_t iLo = rd16(c.body[4] + inst * 22 + 20), iHi = rd16(c.body[4] + (inst + 1) * 22 + 20);
                for (uint16_t ib = iLo; ib != iHi && ib + 1u < c.count[5]; ++ib) {
                    ++visits;
                    const uint16_t igLo = rd16(c.body[5] + ib * 4), igHi = rd16(c.body[5] + (ib + 1) * 4);
                    for (uint16_t ig = igLo; ig != igHi && ig < c.count[7]; ++ig) ++visits;
                }
            }
        }
    }
    return visits;
}

struct ModStats {
    uint64_t copied = 0, work = 0, regions = 0, readerBytes = 0, readerVisits = 0;
};

// Lo que el lector y `resolve` cobran, con limites infinitos: la unidad es la del producto (no una copia de ella).
ModStats modStats(const void* data, size_t size) {
    using namespace wma::sfmod;
    ModStats s;
    LoadBudget budget = LoadBudget::forHydra(findHydra(data, size), UINT64_MAX);
    budget.copiedLimit = UINT64_MAX;
    const std::vector<RegionModulators> regions = readRegionModulators(data, size, &budget);
    detail::WorkMeter meter;
    std::vector<Modulator> resolved;
    for (const RegionModulators& r : regions) {
        ++s.regions;
        resolve(defaultModulators(), r.scopes, &meter, resolved);
    }
    s.copied = budget.copied;
    s.readerBytes = budget.memory;
    s.readerVisits = budget.visits;
    s.work = meter.used;
    return s;
}

void row(const char* what, double requested, double limit, const char* unit) {
    std::printf("  %-34s %14.1f %-5s limite %14.1f  usa %7.3f %%  margen %6.2fx\n", what, requested, unit, limit,
                limit > 0 ? 100.0 * requested / limit : 0.0, requested > 0 ? limit / requested : 0.0);
}

int measure(const char* path) {
    std::ifstream in(path, std::ios::binary);
    const std::vector<uint8_t> file((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    if (file.empty()) {
        std::printf("%s: no se pudo leer\n", path);
        return 1;
    }
    const Chunks c = scan(file);
    size_t records = 0;
    for (int i = 0; i < 9; ++i) records += c.count[i];

    tsf_ext_probe_reset();
    const size_t liveBefore = tsf_ext_probe_live_bytes();
    tsf* f = tsf_load_memory(file.data(), static_cast<int>(file.size()));
    if (!f) {
        std::printf("%s: tsf lo rechaza\n", path);
        return 1;
    }
    const size_t tsfPeak = tsf_ext_probe_peak_live_bytes() - liveBefore;
    const size_t tsfLive = tsf_ext_probe_live_bytes() - liveBefore;
    const size_t largest = tsf_ext_probe_largest_request();
    const size_t oggOpened = tsf_ext_probe_ogg_open_bytes();
    const size_t floats = tsf_ext_probe_block_bytes(f->fontSamples) / sizeof(float) - 1;  // sin la guarda
    size_t regionBytes = 0, regionNum = 0;
    for (int p = 0; p < f->presetNum; ++p) {
        regionNum += f->presets[p].regionNum;
        regionBytes += static_cast<size_t>(f->presets[p].regionNum) * (sizeof(struct tsf_region) + 4);  // + 4 B de `ranges` (MINI-063)
    }
    const size_t visits = countVisits(c);
    const ModStats ms = modStats(file.data(), file.size());

    // El lector y la tabla, como `SoundFontManager::parseFont`: lo que pide mientras la tabla se arma.
    const size_t newBase = gNewLive;
    gNewPeak = gNewLive;
    size_t tablePeak, tableLive;
    {
        wma::sfmod::ModulatorTable table;
        table.buildFromFontBytes(file.data(), file.size());
        tablePeak = gNewPeak - newBase;
        tableLive = gNewLive - newBase;
    }
    // Lo vivo al final de `tsf_load_presets`, con el hydra y el `smpl` crudo todavia vivos: lo que quedaria de pico
    // con una reserva EXACTA de floats (D3), porque la de floats es lo unico que sobra en un SF2.
    size_t hydraBytes = 0;
    const size_t hydraStruct[9] = {sizeof(tsf_hydra_phdr), sizeof(tsf_hydra_pbag), sizeof(tsf_hydra_pmod),
                                   sizeof(tsf_hydra_pgen), sizeof(tsf_hydra_inst), sizeof(tsf_hydra_ibag),
                                   sizeof(tsf_hydra_imod), sizeof(tsf_hydra_igen), sizeof(tsf_hydra_shdr)};
    for (int i = 0; i < 9; ++i) hydraBytes += c.count[i] * hydraStruct[i];
    const bool sf3 = floats != c.smplBytes / 2;
    const size_t endOfLoad = hydraBytes + c.smplBytes + (floats + 1) * sizeof(float) +
                             static_cast<size_t>(f->presetNum) * sizeof(struct tsf_preset) + regionBytes +
                             sizeof(tsf) + (sf3 ? kStbBufferBytes : 0);
    const size_t peakNow = std::max(tsfPeak, tsfLive + tablePeak);
    const size_t peakExact = std::max(sf3 ? tsfPeak : endOfLoad, tsfLive + tablePeak);

    std::printf("%s\n  archivo %zu B, smpl %zu B (%s), shdr %zu, registros del hydra %zu, presets %d, regiones %zu\n", path,
                file.size(), c.smplBytes, c.smpo ? "smpo" : (sf3 ? "SF3" : "SF2"), c.count[8], records, f->presetNum, regionNum);
    std::printf("  floats escritos %zu = %.4f x (smpl/2); pedido mayor de la carga %.1f MiB\n", floats,
                static_cast<double>(floats) / (c.smplBytes / 2.0), largest / kMiB);
    row("L2 floats / smpl", static_cast<double>(floats), 64.0 * c.smplBytes, "flt");
    row("L3 bytes de regiones", static_cast<double>(regionBytes), std::max(16.0 * kMiB, static_cast<double>(file.size())), "B");
    row("L7 bytes Ogg abiertos", static_cast<double>(oggOpened), 4.0 * c.smplBytes, "B");
    row("L4 visitas", static_cast<double>(visits), std::max(1e6, 64.0 * records), "vis");
    row("L4 visitas del lector", static_cast<double>(ms.readerVisits), static_cast<double>(wma::sfmod::LoadBudget::forHydra(wma::sfmod::findHydra(file.data(), file.size()), 0).visitLimit), "vis");
    row("L5 moduladores copiados", static_cast<double>(ms.copied), std::max(1e6, 64.0 * records), "mod");
    row("L5 trabajo de resolve", static_cast<double>(ms.work), std::max(16e6, 64.0 * records), "u");
    row("L5 memoria del lector (cobrada)", static_cast<double>(ms.readerBytes), static_cast<double>(kCeilingBytes - tsfLive), "B");
    std::printf("  lector+tabla: pico %.1f MiB, queda %.1f MiB; tsf: pico %.1f MiB, queda %.1f MiB\n", tablePeak / kMiB,
                tableLive / kMiB, tsfPeak / kMiB, tsfLive / kMiB);
    row("L6 pico de la carga (master)", static_cast<double>(peakNow), static_cast<double>(kCeilingBytes), "B");
    row("L6 pico con reserva exacta (D3)", static_cast<double>(peakExact), static_cast<double>(kCeilingBytes), "B");
    tsf_close(f);
    return 0;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        std::fprintf(stderr, "uso: %s FONT [FONT...]\n", argv[0]);
        return 2;
    }
    int rc = 0;
    for (int i = 1; i < argc; ++i) rc |= measure(argv[i]);
    return rc;
}
