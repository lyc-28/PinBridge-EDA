#ifndef __CMSIS_COMPILER_H
#define __CMSIS_COMPILER_H

#include <stdint.h>

#ifndef __ASM
  #define __ASM                                  __asm
#endif
#ifndef __INLINE
  #define __INLINE                               inline
#endif
#ifndef __STATIC_INLINE
  #define __STATIC_INLINE                        static inline
#endif
#ifndef __NO_RETURN
  #define __NO_RETURN                            __attribute__((noreturn))
#endif
#ifndef __USED
  #define __USED                                 __attribute__((used))
#endif
#ifndef __WEAK
  #define __WEAK                                 __attribute__((weak))
#endif
#ifndef __PACKED
  #define __PACKED                               __attribute__((packed, aligned(1)))
#endif

#include "cmsis_gcc.h"

#endif /* __CMSIS_COMPILER_H */
