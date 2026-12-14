cmake_minimum_required(VERSION 3.16)
project(listen CXX C)
set(CMAKE_CXX_STANDARD 17)
set(BUILD_SHARED_LIBS ON)
set(WHISPER_BUILD_TESTS OFF)
set(WHISPER_BUILD_EXAMPLES OFF)
set(GGML_NATIVE OFF)           # the image runs on other processors than the one it is built on:
set(GGML_BACKEND_DL ON)        # include code for old and new ones, and choose at the start
set(GGML_CPU_ALL_VARIANTS ON)
set(GGML_OPENMP OFF)
add_subdirectory(whisper)
add_executable(listen listen.cpp)
target_link_libraries(listen PRIVATE whisper)
