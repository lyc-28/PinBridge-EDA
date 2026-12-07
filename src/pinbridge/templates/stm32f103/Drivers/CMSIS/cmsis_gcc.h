#ifndef __CMSIS_GCC_H
#define __CMSIS_GCC_H

#include <stdint.h>

#ifndef __STATIC_FORCEINLINE
  #define __STATIC_FORCEINLINE __attribute__((always_inline)) static inline
#endif

__STATIC_FORCEINLINE void __cmsis_nop(void) {
  __asm volatile ("nop");
}

#endif /* __CMSIS_GCC_H */
