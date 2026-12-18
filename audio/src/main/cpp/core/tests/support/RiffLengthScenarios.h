#pragma once

/**
 * RiffLengthScenarios.h — host test support (REQ-048 S5, cuarta revision).
 *
 * Fonts cuyo chunk declara un largo de 0xFFFFFFF8 o 0xFFFFFFFC: con un size_t de 32 bits `8 + size` da 0..7 y un
 * hijo que no cabe en su padre pasaba el chequeo de `tsf_riffchunk_read` (y de su espejo, el lector de moduladores).
 * Cada escenario fija lo que da el HOST (64 bits, donde la suma no da la vuelta): con cuantas regiones carga tsf, o -1 si
 * lo rechaza. `test_tsf_load_budget.cpp` (ReaderParity) lo afirma en 64 bits y `tools/modulator_reader_32.cpp` en 32:
 * el mismo font tiene que dar lo mismo en las dos ABI.
 */

#include <cstdint>
#include <string>
#include <vector>

#include "TsfFontBuilder.h"

namespace wma_test {
namespace riffscn {

using namespace wma_test::tsfb;

constexpr int kRegions = 3;

struct Scenario {
    std::string name;
    std::vector<uint8_t> font;
    int regions;  // con cuantas regiones carga tsf en 64 bits; -1 si lo rechaza
};

inline FontDef benignDef() {
    SampleDef sample;
    sample.end = 64;
    FontDef def = singleSample(sample);
    def.instruments[0].zones.assign(1, Zone{{}});
    def.instruments[0].zones.resize(1 + kRegions, Zone{{sampleId(0)}});
    return def;
}

inline std::vector<uint8_t> head(const char* id, uint32_t size) {
    std::vector<uint8_t> out;
    putFourCC(out, id);
    put32(out, size);
    return out;
}

inline std::vector<uint8_t> cat(std::vector<uint8_t> a, const std::vector<uint8_t>& b) {
    a.insert(a.end(), b.begin(), b.end());
    return a;
}

/** `LIST <type>` cuyo cabecera declara `size` (no el del cuerpo) y cuyo cuerpo es `contents`. */
inline std::vector<uint8_t> liar(const char* type, uint32_t size, const std::vector<uint8_t>& contents = {}) {
    std::vector<uint8_t> body;
    putFourCC(body, type);
    return cat(cat(head("LIST", size), body), contents);
}

inline std::vector<Scenario> scenarios() {
    const Hydra h = hydra(benignDef());
    const auto smpl = sdtaList("smpl", pcmRamp(64));
    std::vector<Scenario> out;
    for (const uint32_t len : {0xFFFFFFF8u, 0xFFFFFFFCu}) {
        const std::string l = len == 0xFFFFFFF8u ? "0xFFFFFFF8" : "0xFFFFFFFC";
        // a/b: un `junk` al final del RIFF, tras el pdta.
        out.push_back({"a/b junk " + l + " al final del RIFF", sfbk({infoList(), smpl, pdtaList(h), head("junk", len)}), kRegions});
        // C/D: un `pgen` / un `junk` tras los nueve chunks del pdta.
        out.push_back({"C pgen " + l + " tras los nueve chunks", sfbk({infoList(), smpl, listChunk("pdta", cat(hydraChunks(h), head("pgen", len)))}), kRegions});
        out.push_back({"D junk " + l + " tras los nueve chunks", sfbk({infoList(), smpl, listChunk("pdta", cat(hydraChunks(h), head("junk", len)))}), kRegions});
        // F: un `LIST INFO` que declara `len` tras el pdta.
        out.push_back({"F LIST INFO " + l + " tras el pdta", sfbk({infoList(), smpl, pdtaList(h), liar("INFO", len)}), kRegions});
        // E: el `LIST pdta` mismo declara `len` en un archivo de ~1 kB.
        out.push_back({"E LIST pdta " + l + " en un archivo chico", sfbk({infoList(), smpl, liar("pdta", len, hydraChunks(h))}), -1});
    }
    // G: el hijo que se pasa del padre por menos que la cabecera (1..8 bytes mas de los que quedan): el chequeo tiene que descontarla.
    for (const uint32_t over : {1u, 8u})
        out.push_back({"G junk de largo " + std::to_string(over) + " sin cuerpo al final del RIFF", sfbk({infoList(), smpl, pdtaList(h), head("junk", over)}), kRegions});
    return out;
}

}  // namespace riffscn
}  // namespace wma_test
