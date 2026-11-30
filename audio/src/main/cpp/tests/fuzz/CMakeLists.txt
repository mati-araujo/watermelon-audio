# REQ-048 S3 (AC-048.6): los targets de libFuzzer. Opcionales: solo con -DWMA_FUZZ=ON desde
# ../CMakeLists.txt, y solo con un clang que traiga libFuzzer (el de ubuntu o el LLVM de
# Homebrew). Con GCC el flag no existe, y Apple clang no trae la libreria: fallan solos al
# compilar o al linkear. No entran al build normal ni a gate.sh.
#
#   cmake -S audio/src/main/cpp/tests -B <dir> -G Ninja -DWMA_FUZZ=ON \
#         -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++
#   cmake --build <dir> --target fuzz_tsf_load
#   python3 scripts/gen-fuzz-seeds.py --out <seeds>
#
# Los flags de la corrida estan fijados en .github/workflows/fuzz.yml.

get_filename_component(WMA_FUZZ_CPP_ROOT ${CMAKE_CURRENT_SOURCE_DIR}/../.. ABSOLUTE)
set(WMA_FUZZ_TSF ${WMA_FUZZ_CPP_ROOT}/thirdparty/tinysoundfont)
# `function` y `float-cast-overflow` se piden aparte: no entran en `undefined` en todos los clang.
set(WMA_FUZZ_SANITIZE -fsanitize=fuzzer,address,undefined,function,float-cast-overflow)

# La unidad del motor se compila aca, instrumentada para el fuzzer, y no se linkea la libreria
# `tinysoundfont` de la suite.
add_executable(fuzz_tsf_load fuzz_tsf_load.cpp ${WMA_FUZZ_TSF}/tsf_impl.cpp)
set_source_files_properties(${WMA_FUZZ_TSF}/tsf_impl.cpp PROPERTIES COMPILE_OPTIONS "-w")
target_compile_definitions(fuzz_tsf_load PRIVATE WMA_TSF_TEST_PROBES=1)
target_include_directories(fuzz_tsf_load PRIVATE ${WMA_FUZZ_CPP_ROOT} ${WMA_FUZZ_TSF})
target_compile_options(fuzz_tsf_load PRIVATE
    ${WMA_FUZZ_SANITIZE} -fno-sanitize-recover=all -fno-omit-frame-pointer -O1 -g)
target_link_options(fuzz_tsf_load PRIVATE ${WMA_FUZZ_SANITIZE})
