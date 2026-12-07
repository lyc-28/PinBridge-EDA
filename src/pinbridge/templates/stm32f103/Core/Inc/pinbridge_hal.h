#ifndef __PINBRIDGE_HAL_H
#define __PINBRIDGE_HAL_H

#ifdef __cplusplus
 extern "C" {
#endif

#include "stm32f103xb.h"
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

/* GPIO Pin definitions */
#define GPIO_PIN_0                 ((uint16_t)0x0001)
#define GPIO_PIN_1                 ((uint16_t)0x0002)
#define GPIO_PIN_2                 ((uint16_t)0x0004)
#define GPIO_PIN_3                 ((uint16_t)0x0008)
#define GPIO_PIN_4                 ((uint16_t)0x0010)
#define GPIO_PIN_5                 ((uint16_t)0x0020)
#define GPIO_PIN_6                 ((uint16_t)0x0040)
#define GPIO_PIN_7                 ((uint16_t)0x0080)
#define GPIO_PIN_8                 ((uint16_t)0x0100)
#define GPIO_PIN_9                 ((uint16_t)0x0200)
#define GPIO_PIN_10                ((uint16_t)0x0400)
#define GPIO_PIN_11                ((uint16_t)0x0800)
#define GPIO_PIN_12                ((uint16_t)0x1000)
#define GPIO_PIN_13                ((uint16_t)0x2000)
#define GPIO_PIN_14                ((uint16_t)0x4000)
#define GPIO_PIN_15                ((uint16_t)0x8000)
#define GPIO_PIN_All               ((uint16_t)0xFFFF)

typedef enum {
  GPIO_PIN_RESET = 0,
  GPIO_PIN_SET
} GPIO_PinState;

typedef enum {
  GPIO_MODE_INPUT = 0x00,
  GPIO_MODE_OUTPUT_PP = 0x01,
  GPIO_MODE_OUTPUT_OD = 0x02,
  GPIO_MODE_AF_PP = 0x03,
  GPIO_MODE_AF_OD = 0x04,
  GPIO_MODE_INPUT_PULLUP = 0x05,
  GPIO_MODE_INPUT_PULLDOWN = 0x06
} GPIO_PinMode;

typedef enum {
  GPIO_SPEED_FREQ_LOW = 0x02,     /* 2 MHz */
  GPIO_SPEED_FREQ_MEDIUM = 0x01,  /* 10 MHz */
  GPIO_SPEED_FREQ_HIGH = 0x03     /* 50 MHz */
} GPIO_PinSpeed;

typedef struct {
  uint32_t Pin;
  GPIO_PinMode Mode;
  GPIO_PinSpeed Speed;
} GPIO_InitTypeDef;

/* HAL Core Functions */
void HAL_Init(void);
void HAL_IncTick(void);
uint32_t HAL_GetTick(void);
void HAL_Delay(uint32_t Delay);

/* GPIO Functions */
void HAL_GPIO_Init(GPIO_TypeDef *GPIOx, const GPIO_InitTypeDef *GPIO_Init);
GPIO_PinState HAL_GPIO_ReadPin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin);
void HAL_GPIO_WritePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin, GPIO_PinState PinState);
void HAL_GPIO_TogglePin(GPIO_TypeDef *GPIOx, uint16_t GPIO_Pin);

#ifdef __cplusplus
}
#endif

#endif /* __PINBRIDGE_HAL_H */
