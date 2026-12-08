# PinBridge-EDA toolchain configuration for arm-none-eabi-gcc
set(CMAKE_SYSTEM_NAME Generic)
set(CMAKE_SYSTEM_PROCESSOR arm)

if(MINGW OR CYGWIN OR WIN32)
    set(TOOLCHAIN_EXT ".exe")
else()
    set(TOOLCHAIN_EXT "")
endif()

set(CMAKE_TRY_COMPILE_TARGET_TYPE STATIC_LIBRARY)

find_program(ARM_GCC NAMES "arm-none-eabi-gcc" "arm-none-eabi-gcc.exe")
find_program(ARM_GXX NAMES "arm-none-eabi-g++" "arm-none-eabi-g++.exe")
find_program(ARM_OBJCOPY NAMES "arm-none-eabi-objcopy" "arm-none-eabi-objcopy.exe")
find_program(ARM_SIZE NAMES "arm-none-eabi-size" "arm-none-eabi-size.exe")

if(ARM_GCC)
    set(CMAKE_C_COMPILER "${ARM_GCC}")
    set(CMAKE_ASM_COMPILER "${ARM_GCC}")
else()
    set(CMAKE_C_COMPILER "arm-none-eabi-gcc${TOOLCHAIN_EXT}")
    set(CMAKE_ASM_COMPILER "arm-none-eabi-gcc${TOOLCHAIN_EXT}")
endif()

if(ARM_GXX)
    set(CMAKE_CXX_COMPILER "${ARM_GXX}")
endif()

if(ARM_OBJCOPY)
    set(CMAKE_OBJCOPY "${ARM_OBJCOPY}" CACHE FILEPATH "arm-none-eabi objcopy")
endif()

if(ARM_SIZE)
    set(CMAKE_SIZE "${ARM_SIZE}" CACHE FILEPATH "arm-none-eabi size")
endif()

set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)
set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)
set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)
