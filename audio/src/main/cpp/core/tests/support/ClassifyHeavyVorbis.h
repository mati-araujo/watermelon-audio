#pragma once

// REQ-048 S3 (D1) — un Ogg Vorbis MONO armado bit a bit en el que la memoria temporal del decoder la
// fija la clasificacion del residuo, no la IMDCT. Es el unico caso en que el chequeo de
// `start_decoder` con `stb_vorbis_alloc` (suma `sizeof(*f) + temp_memory_required` sin redondear a 8)
// puede quedarse corto: en 32 bits `sizeof(stb_vorbis)` es 4 mod 8, y con un canal y un numero par de
// particiones `classify_mem` tambien. Ver el parche marcado `watermelon-audio (REQ-048)` en
// `stb_vorbis.c` y `test_stb_vorbis_alloc_buffer.cpp`.
//
// Por que armado a mano y no con un encoder: hace falta `part_size` = 1 (con particiones de 1 muestra,
// `classify_mem` = 4 + 4 * 1024 = 4100 bytes en 32 bits contra 4096 de la IMDCT), que ningun encoder
// emite; y el encoder nativo de ffmpeg solo escribe estereo, donde `classify_mem` es multiplo de 8. Es
// un stream VALIDO segun la especificacion de Vorbis I: un codebook escalar de 2 entradas, un floor 1
// sin particiones, un residuo tipo 1 de una clase sin libros y bloques de 2048.
//
// Solo usa la biblioteca estandar, para poder compilarlo tambien fuera de la suite (32 bits).

#include <cstddef>
#include <cstdint>
#include <vector>

namespace wma_test {

// Vorbis empaqueta LSB primero.
class VorbisBitWriter {
public:
    void put(uint32_t value, int bits) {
        for (int i = 0; i < bits; ++i) {
            if (mBit == 0) mBytes.push_back(0);
            if ((value >> i) & 1u) mBytes.back() |= static_cast<uint8_t>(1u << mBit);
            mBit = (mBit + 1) & 7;
        }
    }
    void putBytes(const char* s, size_t n) {
        for (size_t i = 0; i < n; ++i) put(static_cast<uint8_t>(s[i]), 8);
    }
    const std::vector<uint8_t>& bytes() const { return mBytes; }

private:
    std::vector<uint8_t> mBytes;
    int mBit = 0;
};

inline uint32_t oggCrc(const std::vector<uint8_t>& page) {
    uint32_t crc = 0;
    for (uint8_t b : page) {
        crc ^= static_cast<uint32_t>(b) << 24;
        for (int k = 0; k < 8; ++k) crc = (crc & 0x80000000u) ? (crc << 1) ^ 0x04c11db7u : crc << 1;
    }
    return crc;
}

inline void putLe(std::vector<uint8_t>& out, uint64_t v, int bytes) {
    for (int i = 0; i < bytes; ++i) out.push_back(static_cast<uint8_t>(v >> (8 * i)));
}

// Una pagina Ogg con los paquetes completos (ninguno cruza a la pagina siguiente).
inline std::vector<uint8_t> oggPage(uint8_t headerType, uint64_t granule, uint32_t sequence,
                                    const std::vector<std::vector<uint8_t>>& packets) {
    std::vector<uint8_t> lacing;
    for (const auto& p : packets) {
        size_t n = p.size();
        while (n >= 255) {
            lacing.push_back(255);
            n -= 255;
        }
        lacing.push_back(static_cast<uint8_t>(n));
    }
    std::vector<uint8_t> page = {'O', 'g', 'g', 'S', 0, headerType};
    putLe(page, granule, 8);
    putLe(page, 0x57414D45u, 4);  // serial
    putLe(page, sequence, 4);
    putLe(page, 0, 4);  // CRC, se completa abajo
    page.push_back(static_cast<uint8_t>(lacing.size()));
    page.insert(page.end(), lacing.begin(), lacing.end());
    for (const auto& p : packets) page.insert(page.end(), p.begin(), p.end());
    const uint32_t crc = oggCrc(page);
    for (int i = 0; i < 4; ++i) page[22 + i] = static_cast<uint8_t>(crc >> (8 * i));
    return page;
}

constexpr int kClassifyHeavyBlocksize = 2048;      // los dos tamaños de bloque
constexpr int kClassifyHeavyResidueEnd = 1024;     // = blocksize / 2: 1024 particiones de 1 muestra
constexpr int kClassifyHeavyAudioPackets = 6;      // el primero no produce muestras
constexpr int kClassifyHeavyFrames = (kClassifyHeavyAudioPackets - 1) * kClassifyHeavyBlocksize / 2;

inline std::vector<uint8_t> buildClassifyHeavyMonoVorbis() {
    // Header de identificacion: 30 bytes.
    VorbisBitWriter id;
    id.put(1, 8);
    id.putBytes("vorbis", 6);
    id.put(0, 32);       // version
    id.put(1, 8);        // canales: UNO (impar)
    id.put(44100, 32);   // sample rate
    id.put(0, 32);       // bitrate maximo
    id.put(0, 32);       // nominal
    id.put(0, 32);       // minimo
    id.put(11, 4);       // blocksize_0 = 2^11
    id.put(11, 4);       // blocksize_1 = 2^11
    id.put(1, 1);        // framing

    VorbisBitWriter comment;
    comment.put(3, 8);
    comment.putBytes("vorbis", 6);
    comment.put(4, 32);
    comment.putBytes("wmat", 4);  // vendor
    comment.put(0, 32);           // sin comentarios
    comment.put(1, 1);            // framing

    VorbisBitWriter setup;
    setup.put(5, 8);
    setup.putBytes("vorbis", 6);
    // Un codebook escalar: 1 dimension, 2 entradas de largo 1, sin lookup.
    setup.put(0, 8);          // codebooks - 1
    setup.put(0x564342, 24);  // sync "BCV"
    setup.put(1, 16);         // dimensiones
    setup.put(2, 24);         // entradas
    setup.put(0, 1);          // ordered
    setup.put(0, 1);          // sparse
    setup.put(0, 5);          // largo - 1 de la entrada 0
    setup.put(0, 5);          // largo - 1 de la entrada 1
    setup.put(0, 4);          // lookup type 0
    // Time domain: uno, en 0.
    setup.put(0, 6);
    setup.put(0, 16);
    // Un floor 1 sin particiones: solo los dos extremos de la lista de X.
    setup.put(0, 6);   // floors - 1
    setup.put(1, 16);  // tipo 1
    setup.put(0, 5);   // particiones
    setup.put(0, 2);   // multiplier - 1 (rango 256)
    setup.put(10, 4);  // rangebits: X = {0, 1024}
    // Un residuo tipo 1 que cubre medio bloque en particiones de 1 muestra, una clase, sin libros.
    setup.put(0, 6);                          // residuos - 1
    setup.put(1, 16);                         // tipo 1
    setup.put(0, 24);                         // begin
    setup.put(kClassifyHeavyResidueEnd, 24);  // end
    setup.put(0, 24);                         // part_size - 1: particiones de UNA muestra
    setup.put(0, 6);                          // clasificaciones - 1
    setup.put(0, 8);                          // classbook
    setup.put(0, 3);                          // cascade, bits bajos
    setup.put(0, 1);                          // sin bits altos
    // Un mapping: un submap, sin coupling, floor 0 y residuo 0.
    setup.put(0, 6);   // mappings - 1
    setup.put(0, 16);  // tipo 0
    setup.put(0, 1);   // sin submaps
    setup.put(0, 1);   // sin coupling
    setup.put(0, 2);   // reservado
    setup.put(0, 8);   // time (se descarta)
    setup.put(0, 8);   // floor
    setup.put(0, 8);   // residuo
    // Un modo: bloque corto (los dos miden 2048), mapping 0.
    setup.put(0, 6);   // modos - 1
    setup.put(0, 1);   // blockflag
    setup.put(0, 16);  // window type
    setup.put(0, 16);  // transform type
    setup.put(0, 8);   // mapping
    setup.put(1, 1);   // framing

    // Paquete de audio: tipo 0, el floor con dos Y, y la clasificacion de las 1024 particiones.
    VorbisBitWriter audio;
    audio.put(0, 1);    // paquete de audio (el modo ocupa 0 bits)
    audio.put(1, 1);    // floor nonzero
    audio.put(120, 8);  // Y del extremo 0
    audio.put(90, 8);   // Y del extremo 1
    for (int i = 0; i < kClassifyHeavyResidueEnd; ++i) audio.put(static_cast<uint32_t>(i & 1), 1);

    std::vector<uint8_t> ogg = oggPage(0x02, 0, 0, {id.bytes()});
    const std::vector<uint8_t> headers = oggPage(0x00, 0, 1, {comment.bytes(), setup.bytes()});
    ogg.insert(ogg.end(), headers.begin(), headers.end());
    const std::vector<std::vector<uint8_t>> packets(kClassifyHeavyAudioPackets, audio.bytes());
    const std::vector<uint8_t> body = oggPage(0x04, kClassifyHeavyFrames, 2, packets);
    ogg.insert(ogg.end(), body.begin(), body.end());
    return ogg;
}

// ---- El barrido de largos de buffer (necesita las declaraciones de stb_vorbis antes) ---------
#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H

struct AllocBufferScan {
    int referenceFrames = -1;      // decodificando sin buffer (stb va al heap)
    unsigned tempMemory = 0;       // stb_vorbis_info::temp_memory_required
    int minimumLength = -1;        // el buffer mas chico con el que abre
    int lengthsTried = 0;
    int lengthsOpened = 0;
    std::vector<int> wrongFrames;  // largos que abrieron y no decodificaron lo mismo que el heap
};

inline int decodeAllFrames(stb_vorbis* v) {
    int total = 0, channels = 0, n = 0;
    float** out = nullptr;
    while ((n = stb_vorbis_get_frame_float(v, &channels, &out)) > 0) total += n;
    return total;
}

// Abre con un buffer de `length` bytes y decodifica todo. -1 si no abre. Si el chequeo de
// `start_decoder` deja pasar un buffer que no alcanza, `decode_residue` escribe sobre NULL ACA
// (stb decodifica el primer paquete dentro de `stb_vorbis_open_memory`).
inline int framesWithBuffer(const std::vector<uint8_t>& ogg, std::vector<char>& buffer, int length) {
    stb_vorbis_alloc alloc;
    alloc.alloc_buffer = buffer.data();
    alloc.alloc_buffer_length_in_bytes = length;
    int error = 0;
    stb_vorbis* v = stb_vorbis_open_memory(ogg.data(), static_cast<int>(ogg.size()), &error, &alloc);
    if (!v) return -1;
    const int frames = decodeAllFrames(v);
    stb_vorbis_close(v);
    return frames;
}

// El chequeo tiene que valer para CUALQUIER largo, no solo para el 1 MiB de tsf: lo que importa es
// cuanto queda entre la memoria de setup y la temporal, y en produccion eso lo decide el stream. Se
// busca el largo minimo que abre y se prueba cada byte alrededor (el defecto aparece en uno de cada 8).
inline AllocBufferScan scanAllocBufferLengths(const std::vector<uint8_t>& ogg) {
    AllocBufferScan scan;
    int error = 0;
    stb_vorbis* v = stb_vorbis_open_memory(ogg.data(), static_cast<int>(ogg.size()), &error, nullptr);
    if (!v) return scan;
    scan.tempMemory = stb_vorbis_get_info(v).temp_memory_required;
    scan.referenceFrames = decodeAllFrames(v);
    stb_vorbis_close(v);

    std::vector<char> buffer(1024 * 1024);
    int lo = 0, hi = static_cast<int>(buffer.size());  // no abre con lo; abre con hi
    if (framesWithBuffer(ogg, buffer, hi) < 0) return scan;
    while (hi - lo > 1) {
        const int mid = lo + (hi - lo) / 2;
        (framesWithBuffer(ogg, buffer, mid) >= 0 ? hi : lo) = mid;
    }
    scan.minimumLength = hi;
    for (int length = hi - 16; length <= hi + 64; ++length) {
        ++scan.lengthsTried;
        const int frames = framesWithBuffer(ogg, buffer, length);
        if (frames < 0) continue;
        ++scan.lengthsOpened;
        if (frames != scan.referenceFrames) scan.wrongFrames.push_back(length);
    }
    return scan;
}

#endif  // STB_VORBIS_INCLUDE_STB_VORBIS_H

}  // namespace wma_test
