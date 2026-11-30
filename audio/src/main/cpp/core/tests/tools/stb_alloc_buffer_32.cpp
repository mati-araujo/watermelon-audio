// stb_alloc_buffer_32 — REQ-048 S3 (D1, AC-048.2): el barrido de `test_stb_vorbis_alloc_buffer.cpp`
// en un ejecutable suelto, para correrlo en 32 bits.
//
// El defecto que vigila (el chequeo de `start_decoder` con `stb_vorbis_alloc` sin redondear a 8; ver
// el parche marcado `watermelon-audio (REQ-048)` en stb_vorbis.c) solo existe en 32 bits: en 64 los
// dos terminos ya son multiplos de 8 y el test de la suite pasa con y sin el parche. Ningun job de la
// suite es de 32 bits y gtest no se construye con -m32, asi que el CI (job `cpp-tests`) compila ESTE
// archivo con `g++ -m32` y lo corre. Sin gtest y sin CMake: es una TU con stb adentro.
//
// Medido el 30/11 en un moto g42 (armeabi-v7a, NDK 30, -O1): sin el parche, SIGSEGV con fault addr
// 0x0 en `decode_residue` (stb_vorbis.c:2408) dentro de `stb_vorbis_open_memory`; con el parche,
// exit 0. Ahi `sizeof(stb_vorbis)` = 1540 y `temp_memory_required` = 4100.
//
//   g++ -m32 -std=c++20 -O1 -w -I<cpp>/thirdparty/tinysoundfont -I<cpp>/core/tests \
//       stb_alloc_buffer_32.cpp -o stb_alloc_buffer_32 && ./stb_alloc_buffer_32
//
// Sale 0 si todo buffer con el que stb abre decodifica lo mismo que el heap; 1 si no; un crash si el
// chequeo deja pasar un buffer que no alcanza.

#define STB_VORBIS_NO_STDIO
#include "stb_vorbis.c"

#include "support/ClassifyHeavyVorbis.h"

#include <cstdio>

int main() {
    const std::vector<uint8_t> ogg = wma_test::buildClassifyHeavyMonoVorbis();
    const wma_test::AllocBufferScan scan = wma_test::scanAllocBufferLengths(ogg);
    std::printf("sizeof(void*)=%zu sizeof(stb_vorbis)=%zu temp_memory_required=%u frames=%d "
                "minimo=%d probados=%d abrieron=%d de_menos=%zu\n",
                sizeof(void*), sizeof(stb_vorbis), scan.tempMemory, scan.referenceFrames,
                scan.minimumLength, scan.lengthsTried, scan.lengthsOpened, scan.wrongFrames.size());

    const unsigned imdct = wma_test::kClassifyHeavyBlocksize * sizeof(float) / 2;
    bool ok = true;
    if (scan.referenceFrames != wma_test::kClassifyHeavyFrames) {
        std::printf("FALLA: el Ogg armado no decodifica %d frames\n", wma_test::kClassifyHeavyFrames);
        ok = false;
    }
    // La premisa: sin ella el barrido pasa tambien con el chequeo roto.
    // En 32 bits los DOS terminos del chequeo tienen que ser 4 mod 8 (sizeof(stb_vorbis) incluido).
    if (scan.tempMemory <= imdct ||
        (sizeof(void*) == 4 && (scan.tempMemory % 8 != 4 || sizeof(stb_vorbis) % 8 != 4))) {
        std::printf("FALLA: la premisa no vale (temp > imdct, y en 32 bits temp y sizeof 4 mod 8)\n");
        ok = false;
    }
    if (scan.minimumLength <= 0 || scan.lengthsOpened == 0 || scan.lengthsOpened == scan.lengthsTried) {
        std::printf("FALLA: el barrido no cruza el largo minimo\n");
        ok = false;
    }
    if (!scan.wrongFrames.empty()) {
        std::printf("FALLA: %zu largos abren y decodifican de menos\n", scan.wrongFrames.size());
        ok = false;
    }
    return ok ? 0 : 1;
}
