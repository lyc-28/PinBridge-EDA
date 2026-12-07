#include "stm32f103xb.h"
#include "board_config.h"

uint32_t SystemCoreClock = 72000000UL;

void SystemInit(void) {
  /* Reset RCC clock configuration to default state */
  RCC->CR |= RCC_CR_HSION;
  RCC->CFGR &= 0xF8FF0000U;
  RCC->CR &= ~(RCC_CR_HSEON | RCC_CR_CSSON | RCC_CR_PLLON);
  RCC->CR &= ~RCC_CR_HSEBYP;
  RCC->CFGR &= 0xFF80FFFFU;
  RCC->CIR = 0x009F0000U;
}

void SystemCoreClockUpdate(void) {
  SystemCoreClock = 72000000UL;
}
