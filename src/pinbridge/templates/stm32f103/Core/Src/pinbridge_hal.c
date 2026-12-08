#include "pinbridge_hal.h"

static volatile uint32_t uwTick = 0;

void HAL_Init(void) {
  /* Setup SysTick for 1ms interrupt using current SystemCoreClock */
  SysTick_Config(SystemCoreClock / 1000UL);
}

void HAL_IncTick(void) {
  uwTick++;
}

uint32_t HAL_GetTick(void) {
  return uwTick;
}

void HAL_Delay(uint32_t Delay) {
  uint32_t tickstart = HAL_GetTick();
  uint32_t wait = Delay;
  if (wait < 0xFFFFFFFFU) {
    wait += 1U;
  }
  while ((HAL_GetTick() - tickstart) < wait) {
    __NOP();
  }
}

void HAL_GPIO_Init(GPIO_TypeDef *GPIOx, const GPIO_InitTypeDef *GPIO_Init) {
  if (GPIOx == NULL || GPIO_Init == NULL) return;

  uint32_t pinpos;
  for (pinpos = 0; pinpos < 16; pinpos++) {
    uint32_t pos = 1U << pinpos;
    if ((GPIO_Init->Pin & pos) == pos) {
      uint32_t config = 0;
      uint32_t mode = 0;

      switch (GPIO_Init->Mode) {
        case GPIO_MODE_OUTPUT_PP:
          mode = GPIO_Init->Speed;
          config = 0x00;
          break;
        case GPIO_MODE_OUTPUT_OD:
          mode = GPIO_Init->Speed;
          config = 0x01;
          break;
        case GPIO_MODE_AF_PP:
          mode = GPIO_Init->Speed;
          config = 0x02;
          break;
        case GPIO_MODE_AF_OD:
          mode = GPIO_Init->Speed;
          config = 0x03;
          break;
        case GPIO_MODE_INPUT:
          mode = 0x00;
          config = 0x01; /* Floating input */
          break;
        case GPIO_MODE_INPUT_PULLUP:
          mode = 0x00;
          config = 0x02;
          GPIOx->BSRR = pos; /* Pull-up */
          break;
        case GPIO_MODE_INPUT_PULLDOWN:
          mode = 0x00;
          config = 0x02;
          GPIOx->BRR = pos; /* Pull-down */
          break;
      }

      uint32_t val = (config << 2) | (mode & 0x03);
      if (pinpos < 8) {
        uint32_t shift = pinpos * 4;
        GPIOx->CRL &= ~(0x0FUL << shift);
        GPIOx->CRL |= (val << shift);
      } else {
        uint32_t shift = (pinpos - 8) * 4;
        GPIOx->CRH &= ~(0x0FUL << shift);
        GPIOx->CRH |= (val << shift);
      }
    }
  }
}

GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin) {
  if ((GPIOx->IDR & GPIO_Pin) != 0U) {
    return GPIO_PIN_SET;
  }
  return GPIO_PIN_RESET;
}

void HAL_GPIO_WritePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin, GPIO_PinState PinState) {
  if (PinState != GPIO_PIN_RESET) {
    GPIOx->BSRR = GPIO_Pin;
  } else {
    GPIOx->BRR = GPIO_Pin;
  }
}

void HAL_GPIO_TogglePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin) {
  uint32_t odr = GPIOx->ODR;
  GPIOx->BSRR = ((odr & GPIO_Pin) << 16U) | (~odr & GPIO_Pin);
}
