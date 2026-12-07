#include "stm32f1xx_it.h"
#include "pinbridge_hal.h"

void NMI_Handler(void) {
}

void HardFault_Handler(void) {
  while (1) {
    __NOP();
  }
}

void MemManage_Handler(void) {
  while (1) {
    __NOP();
  }
}

void BusFault_Handler(void) {
  while (1) {
    __NOP();
  }
}

void UsageFault_Handler(void) {
  while (1) {
    __NOP();
  }
}

void SVC_Handler(void) {
}

void DebugMon_Handler(void) {
}

void PendSV_Handler(void) {
}

void SysTick_Handler(void) {
  HAL_IncTick();
}
