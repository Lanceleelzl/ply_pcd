cmake_minimum_required(VERSION 3.25)

project(ply_pcd_registration VERSION 0.1.0 LANGUAGES C CXX)

if(MSVC)
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()

option(REGISTRATION_BUILD_TESTS "Build registration tests" ON)

set(LASZIP_BUILD_STATIC ON CACHE BOOL "" FORCE)
add_subdirectory(cpp/vendor/laszip EXCLUDE_FROM_ALL)

set(CCCORELIB_USE_QT_CONCURRENT OFF CACHE BOOL "" FORCE)
set(CCCORELIB_USE_TBB OFF CACHE BOOL "" FORCE)
set(CCCORELIB_USE_CGAL OFF CACHE BOOL "" FORCE)
set(CCCORELIB_SHARED OFF CACHE BOOL "" FORCE)
add_subdirectory(libs/cloudcompare_core EXCLUDE_FROM_ALL)

set(WEBP_LINK_STATIC ON CACHE BOOL "" FORCE)
set(WEBP_BUILD_ANIM_UTILS OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_CWEBP OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_DWEBP OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_GIF2WEBP OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_IMG2WEBP OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_VWEBP OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_WEBPINFO OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_LIBWEBPMUX OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_WEBPMUX OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_EXTRAS OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_WEBP_JS OFF CACHE BOOL "" FORCE)
set(WEBP_BUILD_FUZZTEST OFF CACHE BOOL "" FORCE)
add_subdirectory(cpp/vendor/libwebp EXCLUDE_FROM_ALL)

add_library(registration_io STATIC
    cpp/src/bidirectional_registration.cpp
    cpp/src/coarse_registration.cpp
    cpp/src/gaussian_preview.cpp
    cpp/src/icp_registration.cpp
    cpp/src/las_reader.cpp
    cpp/src/matrix.cpp
    cpp/src/pcd_reader.cpp
    cpp/src/ply_reader.cpp
    cpp/src/point_cloud.cpp
    cpp/src/point_cloud_preview.cpp
    cpp/src/reference_cloud_reader.cpp
)

target_include_directories(registration_io PUBLIC cpp/include)
target_compile_features(registration_io PUBLIC cxx_std_17)

if(MSVC)
    target_compile_options(registration_io PRIVATE /W4 /permissive- /utf-8)
else()
    target_compile_options(registration_io PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_executable(registration_worker
    cpp/src/main.cpp
    cpp/src/worker_arguments.cpp
    cpp/src/worker_commands.cpp
    cpp/src/worker_output.cpp
)
if(WIN32)
    set(REGISTRATION_LASZIP_TARGET laszip3)
else()
    set(REGISTRATION_LASZIP_TARGET laszip)
endif()
target_link_libraries(registration_io PUBLIC CCCoreLib::CCCoreLib ${REGISTRATION_LASZIP_TARGET})
target_include_directories(registration_io PRIVATE
    cpp/vendor/laszip/dll
    cpp/vendor/laszip/include
    cpp/vendor/laszip/include/laszip
    ${CMAKE_CURRENT_BINARY_DIR}/cpp/vendor/laszip/include
)
target_link_libraries(registration_worker PRIVATE registration_io)

add_executable(gaussian_merge_worker
    cpp/src/gaussian_merge_worker.cpp
)
target_compile_features(gaussian_merge_worker PRIVATE cxx_std_17)
if(MSVC)
    target_compile_options(gaussian_merge_worker PRIVATE /W4 /permissive- /utf-8)
else()
    target_compile_options(gaussian_merge_worker PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_executable(gaussian_lod_worker
    cpp/src/gaussian_lod_worker.cpp
)
target_compile_features(gaussian_lod_worker PRIVATE cxx_std_17)
if(MSVC)
    target_compile_options(gaussian_lod_worker PRIVATE /W4 /permissive- /utf-8)
else()
    target_compile_options(gaussian_lod_worker PRIVATE -Wall -Wextra -Wpedantic)
endif()

add_library(gaussian_sog_core STATIC
    cpp/src/sog/ply_lod_reader.cpp
    cpp/src/sog/spatial_partition.cpp
    cpp/src/sog/quantize_1d.cpp
    cpp/src/sog/kmeans_sh.cpp
    cpp/src/sog/sog_encoder.cpp
    cpp/src/sog/streamed_sog_writer.cpp
)
target_include_directories(gaussian_sog_core PUBLIC
    cpp/include
    cpp/vendor/libwebp/src
)
target_compile_features(gaussian_sog_core PUBLIC cxx_std_17)
target_link_libraries(gaussian_sog_core PUBLIC webp)
if(MSVC)
    target_compile_options(gaussian_sog_core PRIVATE $<$<COMPILE_LANGUAGE:CXX>:/W4 /permissive- /utf-8>)
else()
    target_compile_options(gaussian_sog_core PRIVATE $<$<COMPILE_LANGUAGE:CXX>:-Wall -Wextra -Wpedantic>)
endif()

option(GAUSSIAN_SOG_ENABLE_CUDA "Enable optional CUDA GPU acceleration for gaussian_sog_worker" ON)
if(GAUSSIAN_SOG_ENABLE_CUDA)
    include(CheckLanguage)
    check_language(CUDA)
    if(CMAKE_CUDA_COMPILER)
        enable_language(CUDA)
        find_package(CUDAToolkit REQUIRED)
        target_sources(gaussian_sog_core PRIVATE cpp/src/sog/kmeans_sh_cuda.cu)
        target_compile_definitions(gaussian_sog_core PUBLIC GAUSSIAN_SOG_HAS_CUDA=1)
        target_link_libraries(gaussian_sog_core PUBLIC CUDA::cudart_static)
        if(CUDAToolkit_VERSION VERSION_GREATER_EQUAL "12.8")
            set(GAUSSIAN_SOG_CUDA_ARCHS "75-real;80-real;86-real;89-real;120")
        else()
            set(GAUSSIAN_SOG_CUDA_ARCHS "75-real;80-real;86-real;89")
        endif()
        set_target_properties(gaussian_sog_core PROPERTIES
            CUDA_STANDARD 17
            CUDA_STANDARD_REQUIRED ON
            CUDA_SEPARABLE_COMPILATION OFF
            CUDA_ARCHITECTURES "${GAUSSIAN_SOG_CUDA_ARCHS}"
        )
        if(MSVC)
            set_target_properties(gaussian_sog_core PROPERTIES
                CUDA_RUNTIME_LIBRARY "Static"
            )
            target_compile_options(gaussian_sog_core PRIVATE
                $<$<COMPILE_LANGUAGE:CUDA>:-Xcompiler=/utf-8>
            )
        endif()
    else()
        target_compile_definitions(gaussian_sog_core PUBLIC GAUSSIAN_SOG_HAS_CUDA=0)
    endif()
else()
    target_compile_definitions(gaussian_sog_core PUBLIC GAUSSIAN_SOG_HAS_CUDA=0)
endif()

add_executable(gaussian_sog_worker
    cpp/src/gaussian_sog_worker.cpp
)
target_link_libraries(gaussian_sog_worker PRIVATE gaussian_sog_core)
target_compile_features(gaussian_sog_worker PRIVATE cxx_std_17)
if(MSVC)
    target_compile_options(gaussian_sog_worker PRIVATE /W4 /permissive- /utf-8)
else()
    target_compile_options(gaussian_sog_worker PRIVATE -Wall -Wextra -Wpedantic)
endif()

if(REGISTRATION_BUILD_TESTS)
    enable_testing()
    add_executable(registration_tests cpp/tests/registration_tests.cpp)
    target_link_libraries(registration_tests PRIVATE registration_io)
    target_include_directories(registration_tests PRIVATE
        cpp/vendor/laszip/dll
        cpp/vendor/laszip/include/laszip
    )
    target_compile_definitions(registration_tests PRIVATE
        REGISTRATION_SOURCE_DIR="${CMAKE_SOURCE_DIR}"
    )
    add_test(NAME registration_tests COMMAND registration_tests)

    add_executable(gaussian_sog_tests cpp/tests/gaussian_sog_tests.cpp)
    target_link_libraries(gaussian_sog_tests PRIVATE gaussian_sog_core)
    target_compile_features(gaussian_sog_tests PRIVATE cxx_std_17)
    if(MSVC)
        target_compile_options(gaussian_sog_tests PRIVATE /W4 /permissive- /utf-8)
    else()
        target_compile_options(gaussian_sog_tests PRIVATE -Wall -Wextra -Wpedantic)
    endif()
    add_test(NAME gaussian_sog_tests COMMAND gaussian_sog_tests)
endif()

install(TARGETS registration_worker gaussian_merge_worker gaussian_lod_worker gaussian_sog_worker RUNTIME DESTINATION bin)
