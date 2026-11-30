/**
 * @file RiffMutator.h
 * @brief REQ-048 S3: mutador de libFuzzer que respeta la estructura RIFF de un SoundFont.
 *
 * Mutando bytes, el fuzzer casi nunca arma un font con registros del hydra de mas y los largos
 * de chunk, LIST y RIFF todavia coherentes: el que no cierra se rechaza antes de llegar a las
 * regiones, el decoder o los moduladores. Este mutador opera sobre el arbol de chunks
 * (repite o borra registros, duplica zonas enteras, repite chunks, toca campos) y vuelve a
 * escribir los largos. Una de cada dos veces deja la mutacion de bytes de libFuzzer, que es
 * la que ataca el propio parseo de RIFF.
 */
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <random>
#include <string>
#include <vector>

extern "C" std::size_t LLVMFuzzerMutate(std::uint8_t* data, std::size_t size, std::size_t maxSize);

namespace wma::fuzz::riff {

using Bytes = std::vector<std::uint8_t>;

struct Chunk {
    std::string id;
    Bytes data;
};
struct List {
    std::string type;
    std::vector<Chunk> chunks;
};

inline std::uint32_t read32(const std::uint8_t* p) {
    return p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<std::uint32_t>(p[3]) << 24);
}

/// RIFF sfbk { LIST { chunk* }* }. Lo que no tenga esa forma se muta por bytes.
inline bool parse(const std::uint8_t* d, std::size_t size, std::vector<List>& lists) {
    if (size < 12 || std::memcmp(d, "RIFF", 4) != 0 || std::memcmp(d + 8, "sfbk", 4) != 0) return false;
    std::size_t at = 12;
    while (at + 12 <= size && std::memcmp(d + at, "LIST", 4) == 0) {
        const std::size_t end = at + 8 + read32(d + at + 4);
        if (end > size || end < at + 12) return false;
        List list{std::string(reinterpret_cast<const char*>(d + at + 8), 4), {}};
        std::size_t c = at + 12;
        while (c + 8 <= end) {
            const std::size_t length = read32(d + c + 4);
            if (length > end - c - 8) return false;
            list.chunks.push_back({std::string(reinterpret_cast<const char*>(d + c), 4),
                                   Bytes(d + c + 8, d + c + 8 + length)});
            c += 8 + length + (length & 1);
        }
        lists.push_back(std::move(list));
        at = end + ((end - at) & 1);
    }
    return !lists.empty();
}

inline void append(Bytes& out, const std::string& id, const Bytes& data) {
    out.insert(out.end(), id.begin(), id.end());
    for (int i = 0; i < 4; ++i) out.push_back(static_cast<std::uint8_t>(data.size() >> (8 * i)));
    out.insert(out.end(), data.begin(), data.end());
    if (data.size() & 1) out.push_back(0);
}

inline Bytes serialize(const std::vector<List>& lists) {
    Bytes body{'s', 'f', 'b', 'k'};
    for (const List& list : lists) {
        Bytes content(list.type.begin(), list.type.end());
        for (const Chunk& c : list.chunks) append(content, c.id, c.data);
        append(body, "LIST", content);
    }
    Bytes out;
    append(out, "RIFF", body);
    return out;
}

inline std::size_t recordSize(const std::string& id) {
    if (id == "phdr") return 38;
    if (id == "inst") return 22;
    if (id == "shdr") return 46;
    if (id == "pmod" || id == "imod") return 10;
    if (id == "pbag" || id == "ibag" || id == "pgen" || id == "igen") return 4;
    return 0;
}

inline Chunk* find(std::vector<List>& lists, const char* id) {
    for (List& list : lists)
        for (Chunk& c : list.chunks)
            if (c.id == id) return &c;
    return nullptr;
}

inline std::uint16_t get16(const Bytes& b, std::size_t at) {
    return static_cast<std::uint16_t>(b[at] | (b[at + 1] << 8));
}
inline void set16(Bytes& b, std::size_t at, std::uint32_t v) {
    b[at] = static_cast<std::uint8_t>(v);
    b[at + 1] = static_cast<std::uint8_t>(v >> 8);
}

/// Repite `times` veces una zona de preset o de instrumento, con sus generadores y moduladores,
/// y corre los indices que vienen despues: el hydra sigue siendo coherente.
inline void duplicateZone(std::vector<List>& lists, bool preset, int times, std::minstd_rand& rng,
                          std::size_t maxBytes) {
    Chunk* header = find(lists, preset ? "phdr" : "inst");
    Chunk* bag = find(lists, preset ? "pbag" : "ibag");
    Chunk* gen = find(lists, preset ? "pgen" : "igen");
    Chunk* mod = find(lists, preset ? "pmod" : "imod");
    if (!header || !bag || !gen || !mod || bag->data.size() < 8) return;
    const std::size_t headerSize = preset ? 38 : 22, bagField = preset ? 24 : 20;
    const std::size_t zone = rng() % (bag->data.size() / 4 - 1);

    for (int t = 0; t < times && gen->data.size() + bag->data.size() + mod->data.size() < maxBytes; ++t) {
        const std::size_t g0 = get16(bag->data, zone * 4) * 4u, g1 = get16(bag->data, zone * 4 + 4) * 4u;
        const std::size_t m0 = get16(bag->data, zone * 4 + 2) * 10u, m1 = get16(bag->data, zone * 4 + 6) * 10u;
        if (g0 > g1 || g1 > gen->data.size() || m0 > m1 || m1 > mod->data.size()) return;
        const Bytes gens(gen->data.begin() + g0, gen->data.begin() + g1);
        const Bytes mods(mod->data.begin() + m0, mod->data.begin() + m1);
        gen->data.insert(gen->data.begin() + g1, gens.begin(), gens.end());
        mod->data.insert(mod->data.begin() + m1, mods.begin(), mods.end());
        Bytes record(4);
        set16(record, 0, g1 / 4);
        set16(record, 2, m1 / 10);
        bag->data.insert(bag->data.begin() + zone * 4 + 4, record.begin(), record.end());
        for (std::size_t at = (zone + 2) * 4; at + 4 <= bag->data.size(); at += 4) {
            set16(bag->data, at, get16(bag->data, at) + gens.size() / 4);
            set16(bag->data, at + 2, get16(bag->data, at + 2) + mods.size() / 10);
        }
        for (std::size_t at = bagField; at + 2 <= header->data.size(); at += headerSize) {
            if (get16(header->data, at) > zone) set16(header->data, at, get16(header->data, at) + 1);
        }
    }
}

inline void mutateTree(std::vector<List>& lists, std::minstd_rand& rng, std::size_t maxBytes) {
    List& list = lists[rng() % lists.size()];
    const int times = 1 << (rng() % 10);  // de 1 a 512: los defectos de presupuesto necesitan muchos
    switch (rng() % 7) {
        case 0:
        case 1:
            duplicateZone(lists, rng() % 2 == 0, times, rng, maxBytes);
            return;
        case 2:  // otro chunk igual, u otra LIST igual
            if (rng() % 3 == 0 || list.chunks.empty()) {
                const List copy = list;
                lists.push_back(copy);
            } else {
                const Chunk copy = list.chunks[rng() % list.chunks.size()];
                list.chunks.push_back(copy);
            }
            return;
        default:
            break;
    }
    if (list.chunks.empty()) return;
    Chunk& chunk = list.chunks[rng() % list.chunks.size()];
    const std::size_t record = recordSize(chunk.id);
    if (record == 0 || chunk.data.size() < record) {  // las muestras: mutacion de bytes del chunk
        Bytes& d = chunk.data;
        const std::size_t before = d.size();
        d.resize(before + 256);
        d.resize(LLVMFuzzerMutate(d.data(), before, d.size()));
        return;
    }
    const std::size_t records = chunk.data.size() / record;
    const std::size_t first = rng() % records;
    switch (rng() % 3) {
        case 0: {  // repetir un registro, antes del terminal
            const Bytes one(chunk.data.begin() + first * record, chunk.data.begin() + (first + 1) * record);
            for (int t = 0; t < times && chunk.data.size() < maxBytes; ++t)
                chunk.data.insert(chunk.data.begin() + first * record, one.begin(), one.end());
            return;
        }
        case 1:  // borrar uno
            chunk.data.erase(chunk.data.begin() + first * record, chunk.data.begin() + (first + 1) * record);
            return;
        default: {  // un campo de 16 bits a un valor de borde
            // Bordes, mas los operadores que cambian la forma del font (instrument, keyRange,
            // velRange, sampleID) y rangos que no se cruzan entre si.
            const std::uint32_t values[] = {0, 1, 2, 0x7F, 0x7F00, 0x007F, 0x7FFF, 0x8000, 0xFFFF,
                                            41, 43, 44, 53, 0x3F00, 0x7F40,
                                            static_cast<std::uint32_t>(records),
                                            static_cast<std::uint32_t>(records - 1)};
            const std::size_t at = first * record + 2 * (rng() % (record / 2));
            set16(chunk.data, at, values[rng() % (sizeof(values) / sizeof(values[0]))]);
            return;
        }
    }
}

inline std::size_t mutate(std::uint8_t* data, std::size_t size, std::size_t maxSize, unsigned int seed) {
    std::minstd_rand rng(seed);
    std::vector<List> lists;
    if (rng() % 2 == 0 && parse(data, size, lists)) {
        for (unsigned int i = 0, n = 1 + rng() % 3; i < n; ++i) mutateTree(lists, rng, maxSize);
        const Bytes out = serialize(lists);
        if (out.size() <= maxSize) {
            std::copy(out.begin(), out.end(), data);
            return out.size();
        }
    }
    return LLVMFuzzerMutate(data, size, maxSize);
}

}  // namespace wma::fuzz::riff
