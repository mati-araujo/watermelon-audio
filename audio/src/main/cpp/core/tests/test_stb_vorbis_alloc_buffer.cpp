/**
 * @file test_stb_vorbis_alloc_buffer.cpp
 * @brief REQ-048 S3 (D1, AC-048.2): con `stb_vorbis_alloc`, todo buffer con el que stb abre alcanza.
 *
 * tsf le pasa a stb_vorbis un buffer de 1 MiB (D1). En ese modo `start_decoder` chequea que despues
 * de la memoria de setup entren el `stb_vorbis` y la memoria temporal del decoder, sumando
 * `sizeof(*f) + temp_memory_required` SIN redondear; pero `setup_malloc` y `setup_temp_malloc`
 * redondean cada pedido a 8. En 32 bits (armeabi-v7a, x86) `sizeof(stb_vorbis)` es 4 mod 8, y con un
 * canal y un numero par de particiones del residuo `classify_mem` tambien: el chequeo pasa con 8
 * bytes de menos, `setup_temp_malloc` devuelve NULL en `decode_residue` y stb escribe sobre NULL.
 * Sin buffer (antes de D1) ese camino usaba `work_buffer` y no podia fallar. El parche (una linea,
 * marcada `watermelon-audio (REQ-048)` en stb_vorbis.c, listada en thirdparty/VENDORED.md) redondea
 * los dos terminos.
 *
 * 🔴 En 64 bits los dos terminos ya son multiplos de 8 y este test pasa CON y SIN el parche: solo
 * es rojo en un ABI de 32 bits. Por eso el mismo barrido corre tambien como TU suelta con
 * `g++ -m32` en el job `cpp-tests` (`tools/stb_alloc_buffer_32.cpp`, que dice donde se vio rojo).
 * El Ogg y el barrido: `support/ClassifyHeavyVorbis.h`.
 */

#include <gtest/gtest.h>

#include <cstdint>
#include <vector>

// Solo las declaraciones: la implementacion es la de `tsf_impl.cpp`, la que corre en el producto.
#define STB_VORBIS_NO_STDIO
#define STB_VORBIS_HEADER_ONLY
#include "stb_vorbis.c"
#undef STB_VORBIS_HEADER_ONLY

#include "support/ClassifyHeavyVorbis.h"

// La premisa: en el Ogg armado la memoria temporal la fija la clasificacion del residuo (un canal,
// 1024 particiones de una muestra), no la IMDCT (blocksize * sizeof(float) / 2). Si dejara de ser
// asi, el barrido de abajo pasaria tambien con el chequeo roto, en cualquier ABI.
TEST(StbVorbisAllocBuffer, TheTemporaryMemoryIsSetByTheResidueClassificationOfOneChannel) {
    const std::vector<uint8_t> ogg = wma_test::buildClassifyHeavyMonoVorbis();
    const wma_test::AllocBufferScan scan = wma_test::scanAllocBufferLengths(ogg);
    ASSERT_EQ(scan.referenceFrames, wma_test::kClassifyHeavyFrames) << "el Ogg armado no decodifica";

    const unsigned classify = 1u * (sizeof(void*) + wma_test::kClassifyHeavyResidueEnd * sizeof(void*));
    const unsigned imdct = wma_test::kClassifyHeavyBlocksize * sizeof(float) / 2;
    EXPECT_EQ(scan.tempMemory, classify);
    EXPECT_GT(scan.tempMemory, imdct);
    // En 32 bits el defecto necesita los DOS terminos en 4 mod 8. El de sizeof(stb_vorbis) lo
    // afirma `tools/stb_alloc_buffer_32.cpp`: aca stb_vorbis es un tipo incompleto.
    if (sizeof(void*) == 4) {
        EXPECT_EQ(scan.tempMemory % 8, 4u) << "el caso del defecto en 32 bits";
    }
}

// Bug que atrapa: el chequeo de `start_decoder` sin redondear (en 32 bits, un largo del barrido
// termina en SIGSEGV dentro de stb_vorbis_open_memory), o cualquier otro faltante: un buffer con el
// que stb abre y que despues no le alcanza para decodificar lo mismo que con el heap.
TEST(StbVorbisAllocBuffer, EveryBufferStbOpensWithDecodesTheWholeStream) {
    const std::vector<uint8_t> ogg = wma_test::buildClassifyHeavyMonoVorbis();
    const wma_test::AllocBufferScan scan = wma_test::scanAllocBufferLengths(ogg);
    ASSERT_EQ(scan.referenceFrames, wma_test::kClassifyHeavyFrames);
    ASSERT_GT(scan.minimumLength, 0) << "no abre ni con 1 MiB";

    EXPECT_GT(scan.lengthsOpened, 0);
    EXPECT_LT(scan.lengthsOpened, scan.lengthsTried) << "el barrido no cruza el minimo";
    EXPECT_TRUE(scan.wrongFrames.empty()) << scan.wrongFrames.size() << " largos decodifican de menos";
}
