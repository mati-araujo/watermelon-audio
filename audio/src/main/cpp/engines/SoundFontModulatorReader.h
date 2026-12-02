#pragma once

/**
 * SoundFontModulatorReader.h — de los bytes de un `.sf2` a los moduladores de cada
 * región (REQ-039 S2, tarea 2.4).
 *
 * ## Qué contesta, y por qué no es "modulador → región"
 *
 * Para cada región que `tsf` va a construir, **cuáles son sus cuatro ámbitos** de
 * SF2 §9.5. No una lista plana: un modulador de zona global no pertenece a ninguna
 * región —aplica a todas las de su instrumento o preset— y el reparto no es un
 * detalle. Medido en S1 (1.6): el mapeo por región alcanza 1692 de 2812 en
 * `GeneralUser_GS.sf3` y **4 de 25** en el `SoundFont-Spec-Test`, donde **18 de los
 * 19** moduladores de velocity son globales.
 *
 * ## 🔴 Por qué parsea el archivo en vez de pedirle los datos a `tsf`
 *
 * Dos razones, las dos medidas:
 *
 * 1. **`tsf` los tira.** La hydra se libera dentro de `tsf_load` (`tsf.h:1451`),
 *    antes de que `tsf_load_memory` retorne, y `tsf_region` no guarda ningún índice
 *    a sus moduladores (`tsf.h:426-441`). `tsf_load_presets` ni los mira: los dos
 *    TODO comentados en `tsf.h:848` y `:856` lo dicen.
 * 2. **Las funciones de lectura de `tsf` son `static`**, así que sólo se ven desde
 *    `tsf_impl.cpp` — que vive en `thirdparty/`, el árbol que
 *    `scripts/cpp_callgraph.py:33` excluye. Apoyarse en ellas metería la lógica
 *    donde `check-rt-safety` y `check-mechanism-callers` son **ciegos**, y quedarían
 *    en verde revisando menos.
 *
 * El costo de la segunda pasada está medido y es despreciable: **0,21 ms sobre
 * 282 ms** de carga en `GeneralUser_GS.sf3` (0,07 %).
 *
 * ## Lo que hay que reproducir, y por qué se puede
 *
 * El orden en que `tsf_load_presets` numera las regiones —el sorting por
 * (bank, program), el filtrado por rango de tecla y velocity, las zonas globales—.
 * El prototipo de S1 1.6 lo verificó: **0 desajustes** sobre 12 311 regiones de
 * `GeneralUser_GS.sf3` y 174 del spec-test, contra un parche a `tsf.h` usado como
 * oráculo, con dos mutantes que matan la comparación (12 119 y 12 311 desajustes)
 * para probar que no era ciega.
 *
 * 🔴 **Eso es una duplicación con dueño, y hay que decirlo**: si upstream cambiara
 * ese recorrido, este lector apuntaría a la región equivocada **en silencio**. El
 * seguro es `tsf.h` vendoreado sin parches y fijado por versión; el día que se
 * actualice, esta reconstrucción se vuelve a medir contra un parche temporal, que
 * es exactamente el procedimiento que 1.6 dejó escrito.
 */

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <vector>

#include "SoundFontModulators.h"

namespace wma {
namespace sfmod {

/** Los cuatro ámbitos que le tocan a una región concreta de un preset. */
struct RegionModulators {
    int presetIndex = 0;  ///< índice del preset YA ordenado por (bank, program)
    int regionIndex = 0;  ///< orden dentro del preset, como lo numera `tsf`
    Scopes scopes;
};

namespace riff {

inline std::uint16_t rd16(const std::uint8_t* d) {
    return static_cast<std::uint16_t>(d[0] | (d[1] << 8));
}
inline std::uint32_t rd32(const std::uint8_t* d) {
    return static_cast<std::uint32_t>(d[0]) | (static_cast<std::uint32_t>(d[1]) << 8) |
           (static_cast<std::uint32_t>(d[2]) << 16) | (static_cast<std::uint32_t>(d[3]) << 24);
}
inline bool isFourCC(const std::uint8_t* d, const char* cc) {
    return std::memcmp(d, cc, 4) == 0;
}

/// El recorrido de chunks de `tsf_load`, copiado de `tsf_riffchunk_read` (tsf.h): el lector camina el archivo con las MISMAS condiciones
/// de corte que tsf, sobre el mismo stream (lectura exacta, skip contra lo que queda), y por eso ve siempre el mismo hydra que tsf.
/// Todo se compara contra lo que QUEDA, nunca contra una suma que pueda dar la vuelta con un size_t de 32 bits.
struct Cursor {
    const std::uint8_t* d = nullptr;
    std::size_t total = 0, pos = 0;
    // Como `tsf_stream_memory_read`: una lectura corta consume lo que había y falla.
    bool readExact(void* out, std::size_t n) {
        const bool whole = n <= total - pos;
        const std::size_t got = whole ? n : total - pos;
        if (got) std::memcpy(out, d + pos, got);
        pos += got;
        return whole;
    }
    // Como `tsf_stream_memory_skip`: `count > total - pos` falla sin mover.
    bool skip(std::uint32_t count) {
        if (count > total - pos) return false;
        pos += count;
        return true;
    }
};

struct Chunk {
    std::uint8_t id[4] = {0, 0, 0, 0};
    std::uint32_t size = 0;
    std::uint8_t padPending = 0;
};

/// `tsf_riffchunk_read`, línea por línea: el relleno de un largo impar (sólo si es 0 y el padre tiene bytes), el id con primer byte <= ' '
/// o >= 'z', el hijo que no cabe en su padre, el RIFF anidado y el RIFF/LIST de menos de 4 bytes cortan acá donde cortan en tsf. Si tsf
/// cambia una condición cambia ésta; `ReaderParity.*` cruza cada una.
inline bool readChunk(Chunk* parent, Chunk& chunk, Cursor& s) {
    constexpr std::uint32_t kHead = 8;  // sizeof(tsf_fourcc) + sizeof(tsf_u32), en u32 como `parent->size`: tsf no suma el largo del hijo a la cabecera
    unsigned idRead = 0;
    chunk.padPending = 0;
    if (parent && parent->padPending && parent->size > 0) {
        if (!s.readExact(&chunk.id[0], 1)) return false;
        if (chunk.id[0] == 0) parent->size--;
        else idRead = 1;
    }
    if (parent) parent->padPending = 0;
    if (parent && kHead > parent->size) return false;
    if (!s.readExact(&chunk.id[idRead], 4 - idRead) || chunk.id[0] <= ' ' || chunk.id[0] >= 'z') return false;
    std::uint8_t sz[4];
    if (!s.readExact(sz, 4)) return false;
    chunk.size = rd32(sz);
    if (parent && chunk.size > parent->size - kHead) return false;  // el padre ya tiene >= kHead (arriba): sin sumar, que da la vuelta en 32 bits
    if (parent) {
        parent->size -= kHead;
        parent->size -= chunk.size;
        parent->padPending = static_cast<std::uint8_t>(chunk.size & 1);
    }
    const bool isRiff = isFourCC(chunk.id, "RIFF"), isList = isFourCC(chunk.id, "LIST");
    if (isRiff && parent) return false;
    if (!isRiff && !isList) return true;
    if (chunk.size < 4) return false;
    if (!s.readExact(chunk.id, 4) || chunk.id[0] <= ' ' || chunk.id[0] >= 'z') return false;
    chunk.size -= 4;
    return true;
}

/** Un chunk localizado dentro del `LIST pdta`. */
struct Span {
    const std::uint8_t* begin = nullptr;
    std::size_t count = 0;  ///< cantidad de registros, no de bytes
};

}  // namespace riff

/**
 * Los nueve chunks de la hydra, apuntando al buffer original.
 *
 * No copia nada: son vistas. El buffer tiene que seguir vivo mientras se use, y por
 * eso la lectura corre **entre `tsf_load_memory` y el `munmap`** de
 * `SoundFontManager.h:136` — los bytes no sobreviven a la carga.
 */
struct Hydra {
    riff::Span phdr, pbag, pmod, pgen, inst, ibag, imod, igen;
    riff::Span shdr;  ///< no se lee: cuenta para el presupuesto (registros del hydra)
    bool complete = false;
    /// REQ-048 S5, D13: `modNdx` de pbag e ibag monótono no decreciente y dentro de su tabla, como S2 hizo
    /// con `genNdx` en `tsf_hydra_valid`. tsf no mira los moduladores y carga el font; lo que lo rechaza es este lector, y
    /// `modulatorRange` ya no lee [lo, hi) al revés ni hasta 65535 registros.
    bool modNdxValid = true;
};

/// REQ-048 S5, D13: los registros del hydra, la unidad de la que cuelgan los tres presupuestos del lector y la tabla.
inline std::uint64_t hydraRecordCount(const Hydra& h) {
    return static_cast<std::uint64_t>(h.phdr.count) + h.pbag.count + h.pmod.count + h.pgen.count + h.inst.count +
           h.ibag.count + h.imod.count + h.igen.count + h.shdr.count;
}

/**
 * REQ-048 S5, D13 (defecto (11)): lo que el lector y la tabla pueden copiar, hacer y reservar a partir de un font que tsf aceptó.
 * Los tres límites se chequean ANTES de copiar, resolver o reservar (y las visitas del lector, antes de cada iteración); si uno se pasa, `exceeded` queda en `true` y la carga se
 * rechaza (`SoundFontManager::parseFont`).
 *  - copiados: Σ de moduladores copiados (los de cada región Y cada materialización de una zona global) ≤ max(1 M, 64 × registros)
 *  - trabajo de `resolve`: Σ (|base al entrar| × |incoming| + |incoming|²) ≤ max(16 M, 64 × registros del hydra)
 *  - visitas del lector: cada iteración de pbag, pgen, ibag e igen ≤ max(1 M, 64 × registros), el límite de tsf (D8) sobre lo que el
 *    LECTOR recorre
 *  - memoria: COTA SUPERIOR de los bytes que reservan los vectores ≤ lo que queda de T (`tsf_ext_load_headroom`). Es una suma
 *    sin descuentos (lo que se libera no se resta) de reservas exactas (`reserve` con el tamaño conocido) y, donde el vector
 *    crece (el `out` del lector), del pico del crecimiento: con factor 2, el viejo + el nuevo ≤ 3 × el tamaño final.
 */
struct LoadBudget {
    static constexpr std::uint64_t kCopiedFloor = 1000000;
    static constexpr std::uint64_t kWorkFloor = 16000000;
    static constexpr std::uint64_t kPerRecord = 64;
    static constexpr std::uint64_t kVisitsFloor = 1000000;  ///< el mismo limite de visitas que `tsf_load_budget` (D8)

    std::uint64_t copiedLimit = kCopiedFloor, memoryLimit = 0;
    std::uint64_t copied = 0, memory = 0;
    std::uint64_t visits = 0, visitLimit = kVisitsFloor;
    /// Lo que el lector efectivamente copió (moduladores y bytes de vectores): se anota DESPUÉS de copiar, así que una guarda que
    /// cobre tarde deja `materialized > copied` / `materializedBytes > memory`. Para los tests (D4), nadie lo lee en producción.
    std::uint64_t materialized = 0, materializedBytes = 0;
    /// Los pasos del orden de los presets (D14): una iteracion del recorrido o una comparacion del sort. Para los tests.
    std::uint64_t orderSteps = 0;
    detail::WorkMeter work;
    bool exceeded = false;

    static LoadBudget forHydra(const Hydra& h, std::uint64_t memoryBytes) {
        LoadBudget b;
        const std::uint64_t records = hydraRecordCount(h);
        b.copiedLimit = std::max(kCopiedFloor, kPerRecord * records);
        b.visitLimit = std::max(kVisitsFloor, kPerRecord * records);
        b.work.limit = std::max(kWorkFloor, kPerRecord * records);
        b.memoryLimit = memoryBytes;
        b.exceeded = !h.modNdxValid;
        return b;
    }

    /// Cobra UNA iteración de uno de los cuatro bucles de recorrido (pbag, pgen, ibag, igen): la misma unidad que `TSF_VISIT` de tsf.
    /// Defensa por construcción (D12): lo que el lector recorra queda acotado aunque ve otro hydra que tsf.
    bool chargeVisit() {
        if (++visits > visitLimit) { exceeded = true; return false; }
        return true;
    }
    bool chargeCopied(std::uint64_t n) { return charge(copied, n, copiedLimit); }
    bool chargeMemory(std::uint64_t bytes) { return charge(memory, bytes, memoryLimit); }
    /// Cobra ANTES de copiar `n` moduladores: copiados y los bytes de su vector (reserva exacta).
    bool chargeModulatorCopy(std::uint64_t n) { return chargeCopied(n) && chargeMemory(n * sizeof(Modulator)); }
    void noteMaterialized(std::uint64_t n, std::uint64_t bytes) { materialized += n; materializedBytes += bytes; }
    bool exceededAny() const { return exceeded || work.exceeded; }

private:
    // Sin desborde: `used + add > limit` se escribe `add > limit - used`.
    bool charge(std::uint64_t& used, std::uint64_t add, std::uint64_t limit) {
        if (used > limit || add > limit - used) { exceeded = true; return false; }
        used += add;
        return true;
    }
};

namespace detail {

/// La clave de orden de un `phdr` (D14); `index` es su posición en el archivo, el desempate.
struct PresetKey {
    std::uint16_t bank, preset;
    std::uint32_t index;
};

/// Los bytes de las dos tablas del orden de `presetCount` presets: las claves y el lugar de cada uno.
inline std::uint64_t presetOrderBytes(std::uint64_t presetCount) {
    return presetCount * (sizeof(PresetKey) + sizeof(std::uint32_t));
}

constexpr std::size_t kPhdrSize = 38, kBagSize = 4, kModSize = 10, kGenSize = 4,
                      kInstSize = 22, kShdrSize = 46;
constexpr std::uint16_t kGenInstrument = 41, kGenKeyRange = 43, kGenVelRange = 44,
                        kGenSampleId = 53;

/** Lee un modulador del chunk, en el orden del spec §8.2. */
inline Modulator modulatorAt(const riff::Span& span, std::size_t index) {
    const std::uint8_t* p = span.begin + index * kModSize;
    Modulator m;
    m.srcOper = riff::rd16(p);
    m.destOper = riff::rd16(p + 2);
    m.amount = static_cast<std::int16_t>(riff::rd16(p + 4));
    m.amtSrcOper = riff::rd16(p + 6);
    m.transOper = riff::rd16(p + 8);
    return m;
}

/** Los moduladores del rango [lo, hi) de un chunk, saltando el terminal. */
inline std::size_t modulatorCount(const riff::Span& span, std::uint16_t lo, std::uint16_t hi) {
    // El último registro de `pmod`/`imod` es el TERMINAL que exige el spec: nunca es
    // un modulador. Sin este tope, un font sin moduladores devolvería uno de ceros.
    const std::size_t last = span.count > 0 ? span.count - 1 : 0;
    const std::size_t end = hi < last ? hi : last;
    return lo < end ? end - lo : 0;
}

/// Quien llama ya cobró `modulatorCount(span, lo, hi)` en `budget` (si hay): acá sólo se copia y se anota lo copiado.
inline std::vector<Modulator> modulatorRange(const riff::Span& span, std::uint16_t lo, std::uint16_t hi,
                                             LoadBudget* budget = nullptr) {
    std::vector<Modulator> out;
    // REQ-048 S5: el tamaño se calcula y se reserva antes de llenar (nada de crecer con push_back).
    const std::size_t n = modulatorCount(span, lo, hi);
    out.reserve(n);
    for (std::size_t i = 0; i < n; ++i) out.push_back(modulatorAt(span, lo + i));
    if (budget) budget->noteMaterialized(n, n * sizeof(Modulator));
    return out;
}

/// Los bytes que el lector reserva por una región con `copied` moduladores: su entrada en el vector de salida (`out` crece con
/// push_back y en cada crecimiento conviven el vector viejo y el nuevo: ≤ 3 × el tamaño final, factor de crecimiento 2) y los
/// cuatro vectores copiados (reserva exacta).
inline std::uint64_t readBytesOfRegion(std::uint64_t copied) {
    return 3 * sizeof(RegionModulators) + copied * sizeof(Modulator);
}

/** Un generador de un chunk `pgen`/`igen`: sólo hace falta el oper y el amount. */
inline std::uint16_t genOperAt(const riff::Span& span, std::size_t index) {
    return riff::rd16(span.begin + index * kGenSize);
}
inline std::uint16_t genAmountAt(const riff::Span& span, std::size_t index) {
    return riff::rd16(span.begin + index * kGenSize + 2);
}

/// `modNdx` de los bags [0, `lastBag`] (el terminal que cierra la última zona, el mismo tramo que valida `tsf_hydra_valid`
/// para `genNdx`): no decreciente y ≤ la cantidad de registros de su tabla (el fin exclusivo: un terminal que apunta un
/// registro más allá del terminal de `pmod` ya se toleraba, `modulatorRange` lo recorta; ver
/// `UnBagQueApuntaAlTerminalNoLoDevuelveComoModulador`). `lastBagAt` apunta al índice de bag del último phdr / inst.
inline bool modNdxMonotone(const riff::Span& bags, const std::uint8_t* lastBagAt, std::size_t modCount) {
    const std::size_t last = riff::rd16(lastBagAt);
    if (last >= bags.count) return true;  // tsf rechaza este font; lo que el lector no alcanza no se valida
    for (std::size_t i = 0; i < last; ++i) {
        if (riff::rd16(bags.begin + i * kBagSize + 2) > riff::rd16(bags.begin + (i + 1) * kBagSize + 2)) return false;
    }
    return riff::rd16(bags.begin + last * kBagSize + 2) <= modCount;
}

/** Los rangos de tecla y velocity que filtran una zona. */
struct Range {
    std::uint8_t lokey = 0, hikey = 127, lovel = 0, hivel = 127;
};

inline void applyRangeGen(Range& r, std::uint16_t oper, std::uint16_t amount) {
    if (oper == kGenKeyRange) {
        r.lokey = static_cast<std::uint8_t>(amount & 0xFF);
        r.hikey = static_cast<std::uint8_t>((amount >> 8) & 0xFF);
    } else if (oper == kGenVelRange) {
        r.lovel = static_cast<std::uint8_t>(amount & 0xFF);
        r.hivel = static_cast<std::uint8_t>((amount >> 8) & 0xFF);
    }
}

}  // namespace detail

/**
 * Localiza los nueve chunks de la hydra dentro de un `.sf2` en memoria, con el recorrido de `tsf_load`.
 *
 * Devuelve `complete = false` si falta alguno, si el archivo no es un `RIFF…sfbk` o si tsf lo rechazaría en el recorrido: un font que
 * `tsf` no va a poder cargar tampoco tiene moduladores que leer, y decirlo es mejor que devolver una lista vacía que se lee como
 * "no tiene". Un chunk del hydra repetido o un segundo `LIST pdta` es un rechazo de tsf (D6): el lector devuelve el hydra vacío en vez
 * de elegir uno de los dos, así nunca ve un hydra que tsf no haya visto.
 */
inline Hydra findHydra(const void* data, std::size_t size) {
    Hydra h;
    const Hydra rejected;
    riff::Cursor s;
    s.d = static_cast<const std::uint8_t*>(data);
    s.total = size;
    // `tsf_load_memory`: el RIFF declarado tiene que caber en el buffer.
    if (size >= 8 && riff::rd32(s.d + 4) > size - 8) return rejected;
    riff::Chunk head;
    if (!riff::readChunk(nullptr, head, s) || !riff::isFourCC(head.id, "sfbk")) return rejected;

    bool pdtaSeen = false;
    riff::Chunk list;
    while (riff::readChunk(&head, list, s)) {
        riff::Chunk chunk;
        if (riff::isFourCC(list.id, "pdta")) {
            if (pdtaSeen) return rejected;
            pdtaSeen = true;
            while (riff::readChunk(&list, chunk, s)) {
                // `HandleChunk` de tsf: el id coincide y el largo es múltiplo del registro; si no, cae al skip.
                auto take = [&](const char* cc, riff::Span& span, std::size_t recordSize, bool& dup) {
                    if (!riff::isFourCC(chunk.id, cc) || chunk.size % recordSize != 0) return false;
                    if (span.begin) dup = true;
                    else {
                        span.begin = s.d + s.pos;
                        span.count = chunk.size / recordSize;
                    }
                    return true;
                };
                bool dup = false;
                (void)(take("phdr", h.phdr, detail::kPhdrSize, dup) || take("pbag", h.pbag, detail::kBagSize, dup) ||
                                     take("pmod", h.pmod, detail::kModSize, dup) || take("pgen", h.pgen, detail::kGenSize, dup) ||
                                     take("inst", h.inst, detail::kInstSize, dup) || take("ibag", h.ibag, detail::kBagSize, dup) ||
                                     take("imod", h.imod, detail::kModSize, dup) || take("igen", h.igen, detail::kGenSize, dup) ||
                                     take("shdr", h.shdr, detail::kShdrSize, dup));
                if (dup || !s.skip(chunk.size)) return rejected;  // lo que tsf lee registro a registro o salta: sin bytes, rechaza
            }
        } else if (riff::isFourCC(list.id, "sdta")) {
            while (riff::readChunk(&list, chunk, s)) {
                if (!s.skip(chunk.size)) return rejected;  // smpl (lectura exacta) y el resto (skip) avanzan chunk.size o rechazan
            }
        } else if (!s.skip(list.size)) {
            return rejected;
        }
    }
    if (h.phdr.count > 0 && h.inst.count > 0 && h.pbag.begin && h.ibag.begin && h.pmod.begin && h.imod.begin) {
        h.modNdxValid = detail::modNdxMonotone(h.pbag, h.phdr.begin + (h.phdr.count - 1) * detail::kPhdrSize + 24, h.pmod.count) &&
                        detail::modNdxMonotone(h.ibag, h.inst.begin + (h.inst.count - 1) * detail::kInstSize + 20, h.imod.count);
    }
    h.complete = h.phdr.begin && h.pbag.begin && h.pmod.begin && h.pgen.begin && h.inst.begin &&
                 h.ibag.begin && h.imod.begin && h.igen.begin;
    return h;
}

/**
 * Los moduladores de cada región, en el mismo orden en que `tsf` las construye.
 *
 * Reproduce el recorrido de `tsf_load_presets` (`tsf.h:708-865`). Verificado en S1
 * 1.6 contra un parche a `tsf.h`: **0 desajustes** sobre 12 485 regiones de dos
 * fonts, con mutantes que prueban que la comparación no era ciega.
 */
/**
 * Los moduladores tal como estan EN EL ARCHIVO: cada entrada de `pmod` e `imod` una
 * vez, sin los dos terminadores. Es la unidad con la que se cuenta "cuantos declara
 * el font" y "cuantos manda rechazar el spec" — propiedades del ARCHIVO. Contarlas
 * por region multiplica cada modulador global por las regiones de su instrumento:
 * GeneralUser tiene 2812 en el archivo y 63 822 region × modulador. Medido.
 */
/// Cuántos moduladores declara el archivo (sin los dos terminadores): el tamaño EXACTO de `readFileModulators`.
inline std::uint64_t fileModulatorCount(const Hydra& h) {
    if (!h.complete) return 0;
    return (h.pmod.count > 0 ? h.pmod.count - 1 : 0) + (h.imod.count > 0 ? h.imod.count - 1 : 0);
}

inline std::vector<Modulator> readFileModulators(const void* data, std::size_t size) {
    using namespace detail;
    std::vector<Modulator> out;
    const Hydra h = findHydra(data, size);
    if (!h.complete) return out;
    out.reserve(static_cast<std::size_t>(fileModulatorCount(h)));  // exacto: la tabla cobra fileModulatorCount x sizeof(Modulator)
    for (const riff::Span* span : {&h.pmod, &h.imod}) {
        if (span->count < 1) continue;
        for (std::size_t i = 0; i + 1 < span->count; ++i) out.push_back(modulatorAt(*span, i));
    }
    return out;
}

inline std::vector<RegionModulators> readRegionModulators(const void* data, std::size_t size,
                                                          LoadBudget* budget = nullptr) {
    using namespace detail;
    std::vector<RegionModulators> out;
    const Hydra h = findHydra(data, size);
    if (!h.complete || h.phdr.count < 2 || !h.modNdxValid || (budget && budget->exceeded)) return out;

    const std::size_t presetCount = h.phdr.count - 1;  // el último phdr es el terminal
    // REQ-048 S5, D14: el lugar de cada preset es su posición en el orden por (bank, program, posición en el archivo), el mismo
    // orden total estricto que `tsf_load_presets`: las claves se ordenan una vez (O(P log P)) y de ahí sale el lugar de cada preset.
    // La memoria de las dos tablas (reservas exactas) se cobra antes de pedirla.
    if (budget && !budget->chargeMemory(presetOrderBytes(presetCount))) return out;
    std::vector<PresetKey> order;
    order.reserve(presetCount);
    for (std::size_t q = 0; q < presetCount; ++q) {
        const std::uint8_t* other = h.phdr.begin + q * kPhdrSize;
        order.push_back({riff::rd16(other + 22), riff::rd16(other + 20), static_cast<std::uint32_t>(q)});
    }
    std::sort(order.begin(), order.end(), [budget](const PresetKey& a, const PresetKey& b) {
        if (budget) ++budget->orderSteps;
        if (a.bank != b.bank) return a.bank < b.bank;
        if (a.preset != b.preset) return a.preset < b.preset;
        return a.index < b.index;
    });
    std::vector<std::uint32_t> sortedIndexOf(presetCount);
    for (std::size_t k = 0; k < presetCount; ++k) sortedIndexOf[order[k].index] = static_cast<std::uint32_t>(k);
    // REQ-048 S5, D12: una visita por iteración de los cuatro bucles, como `TSF_VISIT` en `tsf_preset_regions` (el mismo orden y la misma unidad).
    const auto visit = [budget] { return !budget || budget->chargeVisit(); };
    for (std::size_t p = 0; p < presetCount; ++p) {
        const std::uint8_t* phdr = h.phdr.begin + p * kPhdrSize;
        const std::uint16_t bagLo = riff::rd16(phdr + 24);
        const std::uint16_t bagHi = riff::rd16(h.phdr.begin + (p + 1) * kPhdrSize + 24);

        const int sortedIndex = static_cast<int>(sortedIndexOf[p]);

        int regionIndex = 0;
        Range presetGlobalRange;
        std::vector<Modulator> presetGlobalMods;

        for (std::uint16_t b = bagLo; static_cast<std::size_t>(b) + 1 < h.pbag.count && b < bagHi; ++b) {
            if (!visit()) return std::vector<RegionModulators>{};
            const std::uint16_t genLo = riff::rd16(h.pbag.begin + b * kBagSize);
            const std::uint16_t genHi = riff::rd16(h.pbag.begin + (b + 1) * kBagSize);
            const std::uint16_t modLo = riff::rd16(h.pbag.begin + b * kBagSize + 2);
            const std::uint16_t modHi = riff::rd16(h.pbag.begin + (b + 1) * kBagSize + 2);

            Range presetRange = presetGlobalRange;
            bool hadInstrument = false;

            for (std::uint16_t g = genLo; g < genHi && g < h.pgen.count; ++g) {
                if (!visit()) return std::vector<RegionModulators>{};
                const std::uint16_t oper = genOperAt(h.pgen, g);
                const std::uint16_t amount = genAmountAt(h.pgen, g);
                if (oper != kGenInstrument) {
                    applyRangeGen(presetRange, oper, amount);
                    continue;
                }
                // REQ-048 S5 (pendiente (a) de S4): el instrumento fuera de rango se saltea ANTES de marcar `hadInstrument`,
                // como `tsf_preset_regions` (`continue` antes de `hadGenInstrument = 1`): con una primera pbag así, tsf la
                // toma por la zona global del preset y el lector tiene que hacer lo mismo o el índice de región se corre.
                if (static_cast<std::size_t>(amount) + 1 >= h.inst.count) continue;
                hadInstrument = true;

                const std::uint16_t iBagLo = riff::rd16(h.inst.begin + amount * kInstSize + 20);
                const std::uint16_t iBagHi =
                    riff::rd16(h.inst.begin + (amount + 1) * kInstSize + 20);

                Range instGlobalRange;
                std::vector<Modulator> instGlobalMods;

                for (std::uint16_t ib = iBagLo; static_cast<std::size_t>(ib) + 1 < h.ibag.count && ib < iBagHi; ++ib) {
                    if (!visit()) return std::vector<RegionModulators>{};
                    const std::uint16_t iGenLo = riff::rd16(h.ibag.begin + ib * kBagSize);
                    const std::uint16_t iGenHi = riff::rd16(h.ibag.begin + (ib + 1) * kBagSize);
                    const std::uint16_t iModLo = riff::rd16(h.ibag.begin + ib * kBagSize + 2);
                    const std::uint16_t iModHi =
                        riff::rd16(h.ibag.begin + (ib + 1) * kBagSize + 2);

                    Range zoneRange = instGlobalRange;
                    bool hadSample = false;

                    for (std::uint16_t ig = iGenLo; ig < iGenHi && ig < h.igen.count; ++ig) {
                        if (!visit()) return std::vector<RegionModulators>{};
                        const std::uint16_t iOper = genOperAt(h.igen, ig);
                        if (iOper != kGenSampleId) {
                            applyRangeGen(zoneRange, iOper, genAmountAt(h.igen, ig));
                            continue;
                        }
                        // El rango del preset FILTRA al de la zona: si no se cruzan,
                        // `tsf` no crea región y el índice no avanza.
                        if (zoneRange.hikey < presetRange.lokey ||
                            zoneRange.lokey > presetRange.hikey) {
                            continue;
                        }
                        if (zoneRange.hivel < presetRange.lovel ||
                            zoneRange.lovel > presetRange.hivel) {
                            continue;
                        }
                        // REQ-048 S5, D13: lo que esta región copia y reserva se cobra ANTES de copiarlo.
                        if (budget) {
                            const std::uint64_t copiedHere = instGlobalMods.size() + presetGlobalMods.size() +
                                                             modulatorCount(h.imod, iModLo, iModHi) +
                                                             modulatorCount(h.pmod, modLo, modHi);
                            if (!budget->chargeCopied(copiedHere) || !budget->chargeMemory(readBytesOfRegion(copiedHere))) {
                                return std::vector<RegionModulators>{};
                            }
                        }
                        RegionModulators rm;
                        rm.presetIndex = sortedIndex;
                        rm.regionIndex = regionIndex++;
                        rm.scopes.instrumentGlobal = instGlobalMods;
                        rm.scopes.instrumentZone = modulatorRange(h.imod, iModLo, iModHi, budget);
                        rm.scopes.presetGlobal = presetGlobalMods;
                        rm.scopes.presetZone = modulatorRange(h.pmod, modLo, modHi, budget);
                        if (budget) {
                            budget->noteMaterialized(instGlobalMods.size() + presetGlobalMods.size(),
                                                     (instGlobalMods.size() + presetGlobalMods.size()) * sizeof(Modulator) +
                                                         sizeof(RegionModulators));
                        }
                        out.push_back(std::move(rm));
                        hadSample = true;
                    }

                    // La zona GLOBAL del instrumento es la primera bag sin sample: sus
                    // rangos y sus moduladores valen para todas las zonas siguientes.
                    if (ib == iBagLo && !hadSample) {
                        instGlobalRange = zoneRange;
                        // Se copia en CADA GenInstrument que apunta a este instrumento aunque no salga ninguna región: se cobra acá.
                        if (budget && !budget->chargeModulatorCopy(modulatorCount(h.imod, iModLo, iModHi))) {
                            return std::vector<RegionModulators>{};
                        }
                        instGlobalMods = modulatorRange(h.imod, iModLo, iModHi, budget);
                    }
                }
            }

            // Y la zona global del preset, con la misma regla.
            if (b == bagLo && !hadInstrument) {
                presetGlobalRange = presetRange;
                if (budget && !budget->chargeModulatorCopy(modulatorCount(h.pmod, modLo, modHi))) {
                    return std::vector<RegionModulators>{};
                }
                presetGlobalMods = modulatorRange(h.pmod, modLo, modHi, budget);
            }
        }
    }
    return out;
}

}  // namespace sfmod
}  // namespace wma
