#pragma once

/**
 * TsfFontBuilder.h — host test support (REQ-048 S4).
 *
 * Arma en memoria un SoundFont con la forma que el test pida: cualquier numero de presets,
 * instrumentos y zonas, con generadores arbitrarios (rangos de teclas y de velocity en las zonas
 * GLOBALES, que es lo que `makeMinimalSoundFont` no puede escribir), y devuelve ademas cada pieza
 * (INFO, sdta, pdta y sus nueve chunks) para que un test las reordene, las repita o mienta sobre sus
 * largos. Los fonts hostiles de S4 (AC-048.9 a .11) se generan asi y no se escriben a mano: el fuzzer
 * de S3 no los alcanzo.
 *
 * Los registros y los terminales son los de `MinimalSoundFont.h` (se reusan sus `put*`). Los
 * moduladores van vacios (sólo el terminal de `pmod` / `imod`) salvo los de `presetZoneMods` /
 * `instrumentZoneMods` (REQ-048 S5, presupuesto de moduladores).
 */

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "MinimalSoundFont.h"

namespace wma_test {
namespace tsfb {

using sf2::put16;
using sf2::put32;
using sf2::putChunk;
using sf2::putModulator;
using sf2::putFourCC;
using sf2::putName20;

/** Generadores de SF2 §8.1.2 que usan los tests. */
enum : uint16_t {
    kKeyRange = 43,
    kVelRange = 44,
    kInstrument = 41,
    kSampleId = 53,
    kSampleModes = 54,
};

struct Gen {
    uint16_t oper;
    uint16_t amount;
};

inline Gen keyRange(int lo, int hi) { return {kKeyRange, static_cast<uint16_t>((hi << 8) | lo)}; }
inline Gen velRange(int lo, int hi) { return {kVelRange, static_cast<uint16_t>((hi << 8) | lo)}; }
inline Gen instrument(int index) { return {kInstrument, static_cast<uint16_t>(index)}; }
inline Gen sampleId(int index) { return {kSampleId, static_cast<uint16_t>(index)}; }

/** Una zona (`pbag` / `ibag`) y sus generadores. Sin `instrument` / `sampleID`, es la zona global. */
struct Zone {
    std::vector<Gen> gens;
};

struct PresetDef {
    std::string name = "P";
    uint16_t program = 0;
    uint16_t bank = 0;
    std::vector<Zone> zones;
};

struct InstrumentDef {
    std::string name = "I";
    std::vector<Zone> zones;
};

/** `start` / `end` / `startLoop` / `endLoop` en lo que el formato del `smpl` use (muestras o bytes). */
struct SampleDef {
    std::string name = "S";
    uint32_t start = 0, end = 0, startLoop = 0, endLoop = 0;
    uint32_t rate = 44100;
    uint8_t originalPitch = 60;
    uint16_t type = 1;  // monoSample; 0x11 = mono + Vorbis (SF3)
};

/** Un modulador de `pmod` / `imod` (REQ-048 S5): los cinco campos de SF2 §8.2. */
using Mod = sf2::Modulator;

struct FontDef {
    std::vector<PresetDef> presets;
    std::vector<InstrumentDef> instruments;
    std::vector<SampleDef> samples;  // sin el terminal EOS: lo agrega `hydra()`
    uint32_t eosStart = 0;           // el `start` del EOS (la convencion de GeneralUser lo pone al final)
    // Moduladores por zona, clave = (indice del preset o del instrumento, indice de su zona). Aparte de `Zone` para
    // que los `Zone{{...}}` existentes no queden con un campo sin inicializar (-Wextra). La zona global es la 0.
    std::map<std::pair<int, int>, std::vector<Mod>> presetZoneMods, instrumentZoneMods;
};

/** Los nueve chunks de la hydra, ya serializados (sin su cabecera de chunk). */
struct Hydra {
    std::vector<uint8_t> phdr, pbag, pmod, pgen, inst, ibag, imod, igen, shdr;
};

inline Hydra hydra(const FontDef& def) {
    Hydra h;
    uint16_t bagNdx = 0, genNdx = 0, modNdx = 0;
    int presetIndex = 0;
    for (const PresetDef& p : def.presets) {
        putName20(h.phdr, p.name.c_str());
        put16(h.phdr, p.program);
        put16(h.phdr, p.bank);
        put16(h.phdr, bagNdx);
        put32(h.phdr, 0); put32(h.phdr, 0); put32(h.phdr, 0);
        int zoneIndex = 0;
        for (const Zone& z : p.zones) {
            put16(h.pbag, genNdx);
            put16(h.pbag, modNdx);
            for (const Gen& g : z.gens) { put16(h.pgen, g.oper); put16(h.pgen, g.amount); }
            genNdx = static_cast<uint16_t>(genNdx + z.gens.size());
            const auto mods = def.presetZoneMods.find({presetIndex, zoneIndex++});
            if (mods != def.presetZoneMods.end()) {
                for (const Mod& m : mods->second) putModulator(h.pmod, m);
                modNdx = static_cast<uint16_t>(modNdx + mods->second.size());
            }
            ++bagNdx;
        }
        ++presetIndex;
    }
    putName20(h.phdr, "EOP");
    put16(h.phdr, 0); put16(h.phdr, 0); put16(h.phdr, bagNdx);
    put32(h.phdr, 0); put32(h.phdr, 0); put32(h.phdr, 0);
    put16(h.pbag, genNdx); put16(h.pbag, modNdx);
    put16(h.pgen, 0); put16(h.pgen, 0);
    for (int i = 0; i < 5; ++i) put16(h.pmod, 0);

    bagNdx = 0;
    genNdx = 0;
    modNdx = 0;
    int instrumentIndex = 0;
    for (const InstrumentDef& in : def.instruments) {
        putName20(h.inst, in.name.c_str());
        put16(h.inst, bagNdx);
        int zoneIndex = 0;
        for (const Zone& z : in.zones) {
            put16(h.ibag, genNdx);
            put16(h.ibag, modNdx);
            for (const Gen& g : z.gens) { put16(h.igen, g.oper); put16(h.igen, g.amount); }
            genNdx = static_cast<uint16_t>(genNdx + z.gens.size());
            const auto mods = def.instrumentZoneMods.find({instrumentIndex, zoneIndex++});
            if (mods != def.instrumentZoneMods.end()) {
                for (const Mod& m : mods->second) putModulator(h.imod, m);
                modNdx = static_cast<uint16_t>(modNdx + mods->second.size());
            }
            ++bagNdx;
        }
        ++instrumentIndex;
    }
    putName20(h.inst, "EOI");
    put16(h.inst, bagNdx);
    put16(h.ibag, genNdx); put16(h.ibag, modNdx);
    put16(h.igen, 0); put16(h.igen, 0);
    for (int i = 0; i < 5; ++i) put16(h.imod, 0);

    for (const SampleDef& s : def.samples) {
        putName20(h.shdr, s.name.c_str());
        put32(h.shdr, s.start); put32(h.shdr, s.end); put32(h.shdr, s.startLoop); put32(h.shdr, s.endLoop);
        put32(h.shdr, s.rate);
        h.shdr.push_back(s.originalPitch); h.shdr.push_back(0);
        put16(h.shdr, 0);
        put16(h.shdr, s.type);
    }
    putName20(h.shdr, "EOS");
    put32(h.shdr, def.eosStart); put32(h.shdr, 0); put32(h.shdr, 0); put32(h.shdr, 0); put32(h.shdr, 0);
    h.shdr.push_back(0); h.shdr.push_back(0);
    put16(h.shdr, 0); put16(h.shdr, 0);
    return h;
}

/** Los nueve chunks en el orden del spec, con la cabecera de cada uno. */
inline std::vector<uint8_t> hydraChunks(const Hydra& h) {
    std::vector<uint8_t> out;
    putChunk(out, "phdr", h.phdr); putChunk(out, "pbag", h.pbag); putChunk(out, "pmod", h.pmod);
    putChunk(out, "pgen", h.pgen); putChunk(out, "inst", h.inst); putChunk(out, "ibag", h.ibag);
    putChunk(out, "imod", h.imod); putChunk(out, "igen", h.igen); putChunk(out, "shdr", h.shdr);
    return out;
}

/** `LIST <type> <contents>`: el tamaño cuenta el tipo de 4 bytes. */
inline std::vector<uint8_t> listChunk(const char* type, const std::vector<uint8_t>& contents) {
    std::vector<uint8_t> body;
    putFourCC(body, type);
    body.insert(body.end(), contents.begin(), contents.end());
    std::vector<uint8_t> out;
    putChunk(out, "LIST", body);
    return out;
}

inline std::vector<uint8_t> infoList() {
    std::vector<uint8_t> ifil, contents;
    put16(ifil, 3); put16(ifil, 1);
    putChunk(contents, "ifil", ifil);
    return listChunk("INFO", contents);
}

inline std::vector<uint8_t> sdtaList(const char* smplId, const std::vector<uint8_t>& smpl) {
    std::vector<uint8_t> contents;
    putChunk(contents, smplId, smpl);
    return listChunk("sdta", contents);
}

inline std::vector<uint8_t> pdtaList(const Hydra& h) { return listChunk("pdta", hydraChunks(h)); }

/** `RIFF <size> sfbk <lists>`. `claimedSize` miente sobre el largo del RIFF si es != 0. */
inline std::vector<uint8_t> sfbk(const std::vector<std::vector<uint8_t>>& lists, uint32_t claimedSize = 0) {
    std::vector<uint8_t> body;
    putFourCC(body, "sfbk");
    for (const auto& l : lists) body.insert(body.end(), l.begin(), l.end());
    std::vector<uint8_t> out;
    putFourCC(out, "RIFF");
    put32(out, claimedSize ? claimedSize : static_cast<uint32_t>(body.size()));
    out.insert(out.end(), body.begin(), body.end());
    return out;
}

/** El font completo: INFO, sdta, pdta. */
inline std::vector<uint8_t> build(const FontDef& def, const std::vector<uint8_t>& smpl,
                                  const char* smplId = "smpl") {
    return sfbk({infoList(), sdtaList(smplId, smpl), pdtaList(hydra(def))});
}

/** `count` muestras de 16 bits (una rampa distinta de cero: "sono algo" tiene contenido). */
inline std::vector<uint8_t> pcmRamp(uint32_t count) {
    std::vector<uint8_t> smpl;
    for (uint32_t i = 0; i < count; ++i) put16(smpl, static_cast<uint16_t>(1000 + 100 * i));
    return smpl;
}

/** Un preset, un instrumento, una zona con una muestra: lo mas chico que carga (el de `wrapAsSf3`). */
inline FontDef singleSample(const SampleDef& sample) {
    FontDef def;
    def.presets.push_back({"P", 0, 0, {Zone{{instrument(0)}}}});
    def.instruments.push_back({"I", {Zone{{sampleId(0)}}}});
    def.samples.push_back(sample);
    return def;
}

}  // namespace tsfb
}  // namespace wma_test
