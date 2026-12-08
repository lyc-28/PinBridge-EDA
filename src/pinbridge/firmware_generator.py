"""Firmware project generator for PinBridge-EDA.

Generates standard CMake + Ninja embedded firmware projects (targeting STM32/GD32/Cortex-M)
from BoardSpec IR, SchematicTopology, and PCB SI/PI compliance reports.
Links hardware physical constraints into embedded C firmware parameters and preserves
user business code inside `/* USER CODE BEGIN ... */` blocks.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pinbridge.models import BoardSpec
from pinbridge.pcb_checker import FirmwareConstraintHint, PcbCheckReport, check_pcb
from pinbridge.sch_checker import (
    ButtonInfo,
    CrystalInfo,
    LedInfo,
    SchematicTopology,
    extract_circuit_topology,
)

logger = logging.getLogger(__name__)

USER_CODE_PATTERN = re.compile(
    r"/\*\s*USER CODE BEGIN\s+([A-Za-z0-9_]+)\s*\*/(.*?)/\*\s*USER CODE END\s+\1\s*\*/",
    re.DOTALL,
)


def extract_user_code_blocks(content: str) -> dict[str, str]:
    """Extract all user code blocks tagged with /* USER CODE BEGIN tag */ ... /* USER CODE END tag */."""
    blocks: dict[str, str] = {}
    for match in USER_CODE_PATTERN.finditer(content):
        tag = match.group(1).strip()
        body = match.group(2)
        blocks[tag] = body
    return blocks


def inject_user_code_blocks(new_content: str, existing_blocks: dict[str, str]) -> str:
    """Inject previously preserved user code blocks back into new generated content."""
    if not existing_blocks:
        return new_content

    def _replacer(match: re.Match[str]) -> str:
        tag = match.group(1).strip()
        if tag in existing_blocks:
            return f"/* USER CODE BEGIN {tag} */{existing_blocks[tag]}/* USER CODE END {tag} */"
        return match.group(0)

    return USER_CODE_PATTERN.sub(_replacer, new_content)


@dataclass
class GpioPinConfig:
    port: str  # e.g., "GPIOA", "GPIOC"
    pin_number: int  # e.g., 13
    pin_macro: str  # e.g., "GPIO_PIN_13"
    mode: str  # e.g., "GPIO_MODE_OUTPUT_PP", "GPIO_MODE_INPUT_PULLUP"
    speed: str  # e.g., "GPIO_SPEED_FREQ_LOW", "GPIO_SPEED_FREQ_HIGH"
    net_name: str
    label: str  # e.g., "LED2", "KEY1"
    active_level: int = 1  # 1 for active-high, 0 for active-low


@dataclass(frozen=True)
class McuTargetProfile:
    profile_key: str  # "stm32f103" | "gd32f103" | "stm32f411" | "esp32s3"
    display_name: str
    family: str
    arch: str
    sysclk_hz: int
    cpu_flags: str
    compile_defs: tuple[str, ...]


def resolve_mcu_profile(target_mcu: str) -> McuTargetProfile:
    """Resolve target MCU string into concrete compiler/architecture profile."""
    upper = (target_mcu or "STM32F103C8T6").upper()
    if "ESP32" in upper:
        return McuTargetProfile(
            profile_key="esp32s3",
            display_name=target_mcu,
            family="ESP32-S3",
            arch="xtensa-esp32s3",
            sysclk_hz=240000000,
            cpu_flags="",
            compile_defs=("PINBRIDGE_TARGET_ESP32S3", "CONFIG_IDF_TARGET_ESP32S3"),
        )
    if "GD32F103" in upper or "GD32" in upper:
        return McuTargetProfile(
            profile_key="gd32f103",
            display_name=target_mcu,
            family="GD32F10x",
            arch="cortex-m3",
            sysclk_hz=108000000,
            cpu_flags="-mcpu=cortex-m3 -mthumb",
            compile_defs=("GD32F10X_MD", "PINBRIDGE_TARGET_GD32"),
        )
    if "STM32F411" in upper or "STM32F4" in upper:
        return McuTargetProfile(
            profile_key="stm32f411",
            display_name=target_mcu,
            family="STM32F4xx",
            arch="cortex-m4",
            sysclk_hz=100000000,
            cpu_flags="-mcpu=cortex-m4 -mthumb",
            compile_defs=("STM32F411xE", "PINBRIDGE_TARGET_STM32F4"),
        )
    return McuTargetProfile(
        profile_key="stm32f103",
        display_name=target_mcu,
        family="STM32F1xx",
        arch="cortex-m3",
        sysclk_hz=72000000,
        cpu_flags="-mcpu=cortex-m3 -mthumb",
        compile_defs=("STM32F103xB", "PINBRIDGE_TARGET_STM32F1"),
    )


class FirmwareGenerator:
    """Standard CMake + Ninja firmware generator with SI/PI constraint injection."""

    def __init__(
        self,
        board: BoardSpec,
        topology: SchematicTopology | None = None,
        pcb_report: PcbCheckReport | None = None,
        target_mcu: str | None = None,
        diff_summary: str | None = None,
    ) -> None:
        self.board = board
        self.topology = topology or extract_circuit_topology(board)
        self.pcb_report = pcb_report or check_pcb(board)
        self.target_mcu = target_mcu or self.topology.mcu_part or "STM32F103C8T6"
        self.profile = resolve_mcu_profile(self.target_mcu)
        self.diff_summary = diff_summary
        self.template_dir = Path(__file__).resolve().parent / "templates"

    def _parse_pin_name(self, pin_name_or_net: str) -> tuple[str, int] | None:
        """Parse standard pin name like PA12 or PC13 into ('GPIOA', 12)."""
        match = re.search(r"\bP([A-E])(\d{1,2})\b", pin_name_or_net, re.IGNORECASE)
        if match:
            port = f"GPIO{match.group(1).upper()}"
            pin_num = int(match.group(2))
            if 0 <= pin_num <= 15:
                return port, pin_num
        return None

    def _collect_gpio_pins(self) -> list[GpioPinConfig]:
        """Collect all board GPIO configurations (LEDs, buttons, peripheral pins)."""
        pins: list[GpioPinConfig] = []
        used_keys: set[str] = set()

        # 1. User LEDs
        for idx, led in enumerate(self.topology.leds):
            if led.drive_polarity == "power_indicator":
                continue
            parsed = self._parse_pin_name(led.net)
            if not parsed:
                continue
            port, pin_num = parsed
            key = f"{port}_{pin_num}"
            if key in used_keys:
                continue
            used_keys.add(key)

            active_level = 0 if led.drive_polarity == "active_low" else 1
            label = led.designator or f"LED{idx + 1}"
            pins.append(
                GpioPinConfig(
                    port=port,
                    pin_number=pin_num,
                    pin_macro=f"GPIO_PIN_{pin_num}",
                    mode="GPIO_MODE_OUTPUT_PP",
                    speed="GPIO_SPEED_FREQ_LOW",
                    net_name=led.net,
                    label=label,
                    active_level=active_level,
                )
            )

        # 2. User Buttons
        for idx, btn in enumerate(self.topology.buttons):
            if btn.net.upper() in {"NRST", "RESET"}:
                continue
            parsed = self._parse_pin_name(btn.net)
            if not parsed:
                continue
            port, pin_num = parsed
            key = f"{port}_{pin_num}"
            if key in used_keys:
                continue
            used_keys.add(key)

            active_level = 0 if btn.active_level == "active_low" else 1
            mode = "GPIO_MODE_INPUT_PULLUP" if active_level == 0 else "GPIO_MODE_INPUT_PULLDOWN"
            label = btn.designator or f"BTN{idx + 1}"
            pins.append(
                GpioPinConfig(
                    port=port,
                    pin_number=pin_num,
                    pin_macro=f"GPIO_PIN_{pin_num}",
                    mode=mode,
                    speed="GPIO_SPEED_FREQ_LOW",
                    net_name=btn.net,
                    label=label,
                    active_level=active_level,
                )
            )

        # 3. Peripheral GPIOs (UART, USB, SPI, I2C)
        for periph_name, net_list in self.topology.peripheral_nets.items():
            for net in net_list:
                parsed = self._parse_pin_name(net)
                if not parsed:
                    continue
                port, pin_num = parsed
                key = f"{port}_{pin_num}"
                if key in used_keys:
                    continue
                used_keys.add(key)

                net_upper = net.upper()
                if "TX" in net_upper:
                    mode = "GPIO_MODE_AF_PP"
                    speed = "GPIO_SPEED_FREQ_HIGH"
                elif "RX" in net_upper:
                    mode = "GPIO_MODE_INPUT_PULLUP"
                    speed = "GPIO_SPEED_FREQ_LOW"
                elif "SCK" in net_upper or "MOSI" in net_upper:
                    mode = "GPIO_MODE_AF_PP"
                    speed = "GPIO_SPEED_FREQ_HIGH"
                elif "MISO" in net_upper:
                    mode = "GPIO_MODE_INPUT_PULLUP"
                    speed = "GPIO_SPEED_FREQ_LOW"
                elif "SCL" in net_upper or "SDA" in net_upper:
                    mode = "GPIO_MODE_AF_OD"
                    speed = "GPIO_SPEED_FREQ_HIGH"
                else:
                    mode = "GPIO_MODE_INPUT"
                    speed = "GPIO_SPEED_FREQ_LOW"

                pins.append(
                    GpioPinConfig(
                        port=port,
                        pin_number=pin_num,
                        pin_macro=f"GPIO_PIN_{pin_num}",
                        mode=mode,
                        speed=speed,
                        net_name=net,
                        label=f"{periph_name}_{net.split('/')[-1]}",
                    )
                )

        return pins

    def _render_board_config_h(self, gpios: list[GpioPinConfig]) -> str:
        """Render board_config.h with hardware topology, pin definitions, and SI/PI hints."""
        # Crystal frequency
        hse_freq = 8000000
        lse_freq = 32768
        for c in self.topology.crystals:
            if c.role == "HSE" and c.freq_hz > 0:
                hse_freq = int(c.freq_hz)
            elif c.role == "LSE" and c.freq_hz > 0:
                lse_freq = int(c.freq_hz)

        # SI/PI Constraints
        si_pi_macros: list[str] = [
            "/* ========================================================================",
            " * PinBridge-EDA Hardware-to-Software SI/PI Physical Constraint Linking",
            " * ======================================================================== */",
            "#define PINBRIDGE_SI_PI_CONSTRAINTS_APPLIED 1",
        ]

        if not self.pcb_report.firmware_hints:
            si_pi_macros.append("/* All PCB SI/PI and high-speed design metrics: PASS */")
            si_pi_macros.append("#define BOARD_PCB_SI_PI_STATUS_PASS 1")
        else:
            for hint in self.pcb_report.firmware_hints:
                si_pi_macros.append(f"/* [{hint.bus}] {hint.action}: {hint.reason} */")
                if hint.action == "VERIFY_USB_FS_INTEGRITY":
                    si_pi_macros.append("#define BOARD_USB_FS_VERIFY_INTEGRITY 1")
                    si_pi_macros.append("#define BOARD_USB_FS_ENABLE_SOF_RETRY 1")
                    si_pi_macros.append("#define BOARD_USB_MAX_PACKET_SIZE 64")
                elif hint.action == "DERATE_CLOCK":
                    si_pi_macros.append(f"#define BOARD_{hint.bus.upper()}_CLOCK_DERATED 1")
                    si_pi_macros.append(
                        f"#define BOARD_{hint.bus.upper()}_PRESCALER SPI_BAUDRATEPRESCALER_16"
                    )
                    si_pi_macros.append(
                        f"#define BOARD_{hint.bus.upper()}_GPIO_SPEED GPIO_SPEED_FREQ_MEDIUM"
                    )
                elif hint.action == "USE_STANDARD_MODE":
                    si_pi_macros.append(f"#define BOARD_{hint.bus.upper()}_STANDARD_MODE_100K 1")

        # GPIO macros
        gpio_macros: list[str] = [
            "/* ========================================================================",
            " * Board Peripheral Pin Mapping",
            " * ======================================================================== */",
        ]
        for g in gpios:
            clean_label = re.sub(r"[^A-Za-z0-9_]", "_", g.label).upper()
            gpio_macros.append(f"#define {clean_label}_GPIO_PORT {g.port}")
            gpio_macros.append(f"#define {clean_label}_PIN {g.pin_macro}")
            gpio_macros.append(f"#define {clean_label}_ACTIVE_LEVEL {g.active_level}")
            if "LED" in clean_label:
                if g.active_level == 1:
                    gpio_macros.append(
                        f"#define {clean_label}_On() HAL_GPIO_WritePin({g.port}, {g.pin_macro}, GPIO_PIN_SET)"
                    )
                    gpio_macros.append(
                        f"#define {clean_label}_Off() HAL_GPIO_WritePin({g.port}, {g.pin_macro}, GPIO_PIN_RESET)"
                    )
                else:
                    gpio_macros.append(
                        f"#define {clean_label}_On() HAL_GPIO_WritePin({g.port}, {g.pin_macro}, GPIO_PIN_RESET)"
                    )
                    gpio_macros.append(
                        f"#define {clean_label}_Off() HAL_GPIO_WritePin({g.port}, {g.pin_macro}, GPIO_PIN_SET)"
                    )
                gpio_macros.append(
                    f"#define {clean_label}_Toggle() HAL_GPIO_TogglePin({g.port}, {g.pin_macro})"
                )

        si_pi_block = "\n".join(si_pi_macros)
        gpio_block = "\n".join(gpio_macros)
        migration_block = ""
        if self.diff_summary:
            safe_lines = "\n".join(f" * {line}" for line in self.diff_summary.splitlines()[:25])
            migration_block = f"\n/* PinBridge Migration Summary:\n{safe_lines}\n */\n#define PINBRIDGE_MIGRATED_PROJECT 1\n"

        profile_defs = "\n".join(f"#define {d} 1" for d in self.profile.compile_defs)

        return f"""#ifndef __BOARD_CONFIG_H
#define __BOARD_CONFIG_H

#ifdef __cplusplus
extern "C" {{
#endif

#include "stm32f103xb.h"
#include "pinbridge_hal.h"
#include <stdint.h>
#include <stdbool.h>

/* USER CODE BEGIN Includes */
/* USER CODE END Includes */

/* Board identification */
#define BOARD_NAME             "{self.board.project.name}"
#define BOARD_TARGET_MCU       "{self.target_mcu}"
#define BOARD_TARGET_FAMILY    "{self.profile.family}"
#define BOARD_TARGET_ARCH      "{self.profile.arch}"
{profile_defs}
{migration_block}
/* Clock configuration */
#define HSE_VALUE              ((uint32_t){hse_freq}UL)
#define LSE_VALUE              ((uint32_t){lse_freq}UL)
#define SYSCLK_FREQ_HZ         {self.profile.sysclk_hz}UL

{si_pi_block}

{gpio_block}

/* Function Prototypes */
void SystemClock_Config(void);
void MX_GPIO_Init(void);
void Board_Init(void);
void Board_Print_Audit_Report(void);

/* USER CODE BEGIN Prototypes */
/* USER CODE END Prototypes */

#ifdef __cplusplus
}}
#endif

#endif /* __BOARD_CONFIG_H */
"""

    def _render_board_config_c(self, gpios: list[GpioPinConfig]) -> str:
        """Render board_config.c with clock setup, GPIO initialization, and SI/PI audit."""
        # Calculate PLL multiplier based on HSE and target SYSCLK
        hse_freq = 8000000
        for c in self.topology.crystals:
            if c.role == "HSE" and c.freq_hz > 0:
                hse_freq = int(c.freq_hz)

        target_hz = self.profile.sysclk_hz
        pll_mul = max(2, min(16, int(round(target_hz / max(hse_freq, 1)))))
        if self.profile.profile_key == "stm32f103":
            if hse_freq == 12000000:
                pll_mul = 6
            elif hse_freq == 16000000:
                pll_mul = 4
            elif hse_freq == 8000000:
                pll_mul = 9
        elif self.profile.profile_key == "gd32f103" and hse_freq == 8000000:
            # 12 -> x14 (112MHz) in STM32, or 10 -> x12 (96MHz, USB-safe 48MHz);
            # GD32 RCU_CFG0 supports x13.5 (108MHz) via PLLMF[4:0]=0x0C (PLLMF_4=0, [3:0]=12 -> x13.5 on GD32F10x).
            pll_mul = 14  # produces PLLMUL field (14-2)=12 (0x0C -> x13.5=108MHz on GD32F103)

        pll_macro = f"((uint32_t)({pll_mul - 2}UL << 18))"  # PLLMUL bits in RCC_CFGR

        # Detect AFIO peripheral remapping from schematic topology / checker
        remap_lines: list[str] = []
        usart1_nets = " ".join(self.topology.peripheral_nets.get("USART1", [])).upper()
        i2c1_nets = " ".join(self.topology.peripheral_nets.get("I2C1", [])).upper()
        spi1_nets = " ".join(self.topology.peripheral_nets.get("SPI1", [])).upper()
        if "PB6" in usart1_nets or "PB7" in usart1_nets:
            remap_lines.append("  AFIO->MAPR |= AFIO_MAPR_USART1_REMAP; /* Remap USART1 to PB6/PB7 */")
        if "PB8" in i2c1_nets or "PB9" in i2c1_nets:
            remap_lines.append("  AFIO->MAPR |= AFIO_MAPR_I2C1_REMAP;   /* Remap I2C1 to PB8/PB9 */")
        if any(p in spi1_nets for p in ("PB3", "PB4", "PB5")):
            remap_lines.append("  AFIO->MAPR |= AFIO_MAPR_SPI1_REMAP;   /* Remap SPI1 to PB3/PB4/PB5 */")
        remap_block = ("\n" + "\n".join(remap_lines) + "\n") if remap_lines else ""

        # Ports needing clock enable
        ports_needed = {g.port for g in gpios}
        port_en_lines = []
        for port in sorted(ports_needed):
            port_char = port.replace("GPIO", "")
            port_en_lines.append(f"  RCC->APB2ENR |= RCC_APB2ENR_IOP{port_char}EN;")
        port_en_block = "\n".join(port_en_lines) if port_en_lines else "  RCC->APB2ENR |= RCC_APB2ENR_IOPCEN;"

        # GPIO Init calls
        gpio_init_lines = []
        for g in gpios:
            gpio_init_lines.append(f"  /* Configure {g.label} ({g.net_name}) */")
            gpio_init_lines.append(f"  gpio.Pin = {g.pin_macro};")
            gpio_init_lines.append(f"  gpio.Mode = {g.mode};")
            gpio_init_lines.append(f"  gpio.Speed = {g.speed};")
            gpio_init_lines.append(f"  HAL_GPIO_Init({g.port}, &gpio);")
            if "LED" in g.label.upper():
                off_state = "GPIO_PIN_RESET" if g.active_level == 1 else "GPIO_PIN_SET"
                gpio_init_lines.append(f"  HAL_GPIO_WritePin({g.port}, {g.pin_macro}, {off_state});")
            gpio_init_lines.append("")
        gpio_init_block = "\n".join(gpio_init_lines)

        return f"""#include "board_config.h"

/* USER CODE BEGIN 0 */
/* USER CODE END 0 */

void SystemClock_Config(void) {{
  /* Enable HSE */
  RCC->CR |= RCC_CR_HSEON;
  while ((RCC->CR & RCC_CR_HSERDY) == 0U) {{
    __NOP();
  }}

  /* FLASH Latency: 2 Wait States */
  FLASH->ACR |= FLASH_ACR_PRFTBE | FLASH_ACR_LATENCY_2WS;

  /* Configure AHB=DIV1, APB1=DIV2, APB2=DIV1, PLLSRC=HSE */
  RCC->CFGR &= ~(0x0FUL << 18); /* Clear PLLMUL */
  RCC->CFGR |= RCC_CFGR_PLLSRC | {pll_macro};
  RCC->CFGR |= RCC_CFGR_PPRE1_DIV2;

  /* Enable PLL */
  RCC->CR |= RCC_CR_PLLON;
  while ((RCC->CR & RCC_CR_PLLRDY) == 0U) {{
    __NOP();
  }}

  /* Select PLL as system clock source */
  RCC->CFGR &= ~0x00000003UL;
  RCC->CFGR |= RCC_CFGR_SW_PLL;
  while ((RCC->CFGR & RCC_CFGR_SWS_PLL) == 0U) {{
    __NOP();
  }}

  SystemCoreClockUpdate();
  SystemCoreClock = SYSCLK_FREQ_HZ;
  SysTick_Config(SystemCoreClock / 1000UL);
}}

void MX_GPIO_Init(void) {{
  GPIO_InitTypeDef gpio = {{0}};

  /* Enable AFIO & GPIO Clocks */
  RCC->APB2ENR |= RCC_APB2ENR_AFIOEN;
{port_en_block}
{remap_block}
{gpio_init_block}
  /* USER CODE BEGIN MX_GPIO_Init_Post */
  /* USER CODE END MX_GPIO_Init_Post */
}}

void Board_Init(void) {{
  HAL_Init();
  SystemClock_Config();
  MX_GPIO_Init();
  /* USER CODE BEGIN Board_Init */
  /* USER CODE END Board_Init */
}}

void Board_Print_Audit_Report(void) {{
  /* SI/PI summary and firmware adaptation record */
#ifdef BOARD_USB_FS_VERIFY_INTEGRITY
  /* USB FS signal integrity verified with software retry enabled */
#endif
#ifdef BOARD_SPI1_CLOCK_DERATED
  /* SPI1 clock conservative prescaler applied due to physical track constraints */
#endif
}}

/* USER CODE BEGIN 1 */
/* USER CODE END 1 */
"""

    def _render_main_c(self, gpios: list[GpioPinConfig]) -> str:
        """Render main.c with USER CODE BEGIN / END protection blocks."""
        first_led = next((g for g in gpios if "LED" in g.label.upper()), None)
        loop_sample = ""
        if first_led:
            clean_label = re.sub(r"[^A-Za-z0-9_]", "_", first_led.label).upper()
            loop_sample = f"""    {clean_label}_Toggle();
    HAL_Delay(500);"""
        else:
            loop_sample = """    HAL_Delay(100);"""

        return f"""/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file           : main.c
  * @brief          : Main program body generated by PinBridge-EDA
  ******************************************************************************
  */
/* USER CODE END Header */

/* Includes ------------------------------------------------------------------*/
#include "main.h"

/* USER CODE BEGIN Includes */
/* USER CODE END Includes */

/* Private function prototypes -----------------------------------------------*/
/* USER CODE BEGIN PFP */
/* USER CODE END PFP */

int main(void) {{
  /* Initialize board, clock, and peripherals */
  Board_Init();

  /* USER CODE BEGIN 2 */
  /* USER CODE END 2 */

  /* Infinite loop */
  while (1) {{
    /* USER CODE BEGIN WHILE */
{loop_sample}
    /* USER CODE END WHILE */

    /* USER CODE BEGIN 3 */
    /* USER CODE END 3 */
  }}
}}

/* USER CODE BEGIN 4 */
/* USER CODE END 4 */
"""

    def _render_main_h(self) -> str:
        """Render main.h."""
        return """#ifndef __MAIN_H
#define __MAIN_H

#ifdef __cplusplus
extern "C" {
#endif

#include "stm32f103xb.h"
#include "pinbridge_hal.h"
#include "board_config.h"

/* USER CODE BEGIN Includes */
/* USER CODE END Includes */

/* USER CODE BEGIN PrivateDefines */
/* USER CODE END PrivateDefines */

#ifdef __cplusplus
}
#endif

#endif /* __MAIN_H */
"""

    def _render_cmakelists(self, project_name: str) -> str:
        """Render CMakeLists.txt configured for arm-none-eabi and Ninja."""
        ascii_only = re.sub(r"[^A-Za-z0-9_]", "_", project_name).strip("_")
        clean_project = ascii_only if ascii_only and not ascii_only.startswith("_") else "pinbridge_firmware"
        defs_flags = " ".join(f"-D{d}" for d in self.profile.compile_defs)
        mcu_flags = self.profile.cpu_flags or "-mcpu=cortex-m3 -mthumb"
        return f"""cmake_minimum_required(VERSION 3.20)

# Toolchain configuration (must precede project() call)
if(NOT CMAKE_TOOLCHAIN_FILE)
    set(CMAKE_TOOLCHAIN_FILE "${{CMAKE_CURRENT_SOURCE_DIR}}/arm-none-eabi.cmake")
endif()

project({clean_project} C ASM)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

# Architecture & Compiler Flags ({self.profile.display_name})
set(MCU_FLAGS "{mcu_flags} {defs_flags}")
set(CMAKE_C_FLAGS "${{MCU_FLAGS}} -Wall -Wextra -O2 -ffunction-sections -fdata-sections")
set(CMAKE_C_FLAGS_DEBUG "${{MCU_FLAGS}} -Wall -Wextra -g -O0 -ffunction-sections -fdata-sections")
set(CMAKE_C_FLAGS_RELEASE "${{MCU_FLAGS}} -Wall -Wextra -O2 -ffunction-sections -fdata-sections")
set(CMAKE_ASM_FLAGS "${{MCU_FLAGS}} -x assembler-with-cpp")

# Linker Configuration
set(LINKER_SCRIPT "${{CMAKE_CURRENT_SOURCE_DIR}}/ld/STM32F103C8Tx_FLASH.ld")
set(CMAKE_EXE_LINKER_FLAGS
    "${{MCU_FLAGS}} -T${{LINKER_SCRIPT}} -Wl,--gc-sections --specs=nano.specs --specs=nosys.specs -Wl,-Map=${{PROJECT_NAME}}.map"
)

# Include Directories
include_directories(
    Core/Inc
    Drivers/CMSIS
)

# Source Files
set(SOURCES
    Core/Src/main.c
    Core/Src/board_config.c
    Core/Src/pinbridge_hal.c
    Core/Src/system_stm32f1xx.c
    Core/Src/stm32f1xx_it.c
    startup/startup_stm32f103xb.s
)

# Executable target
add_executable(${{PROJECT_NAME}}.elf ${{SOURCES}})

# Generate HEX, BIN, and size report
if(CMAKE_OBJCOPY)
    add_custom_command(TARGET ${{PROJECT_NAME}}.elf POST_BUILD
        COMMAND ${{CMAKE_OBJCOPY}} -O ihex ${{PROJECT_NAME}}.elf ${{PROJECT_NAME}}.hex
        COMMAND ${{CMAKE_OBJCOPY}} -O binary ${{PROJECT_NAME}}.elf ${{PROJECT_NAME}}.bin
        COMMENT "Generating ${{PROJECT_NAME}}.hex and ${{PROJECT_NAME}}.bin..."
    )
endif()
if(CMAKE_SIZE)
    add_custom_command(TARGET ${{PROJECT_NAME}}.elf POST_BUILD
        COMMAND ${{CMAKE_SIZE}} ${{PROJECT_NAME}}.elf
        COMMENT "Reporting firmware size for ${{PROJECT_NAME}}.elf..."
    )
elseif(ARM_SIZE)
    add_custom_command(TARGET ${{PROJECT_NAME}}.elf POST_BUILD
        COMMAND ${{ARM_SIZE}} ${{PROJECT_NAME}}.elf
        COMMENT "Reporting firmware size for ${{PROJECT_NAME}}.elf..."
    )
endif()
"""

    def _generate_esp32s3(self, out: Path, gpios: list[GpioPinConfig]) -> list[Path]:
        """Generate standard ESP-IDF CMake project for ESP32-S3 targets."""
        main_dir = out / "main"
        main_dir.mkdir(parents=True, exist_ok=True)
        generated_files: list[Path] = []

        ascii_only = re.sub(r"[^A-Za-z0-9_]", "_", self.board.project.name).strip("_")
        clean_project = ascii_only if ascii_only and not ascii_only.startswith("_") else "pinbridge_esp32s3"

        gpio_lines: list[str] = []
        for idx, g in enumerate(gpios):
            clean_label = re.sub(r"[^A-Za-z0-9_]", "_", g.label).upper()
            # Parse IOxx / GPIOxx or fallback index
            m_io = re.search(r"(?:GPIO|IO)(\d{1,2})", g.net_name, re.IGNORECASE)
            gpio_num = int(m_io.group(1)) if m_io else ((idx + 4) % 48)
            gpio_lines.append(f"#define {clean_label}_GPIO_NUM GPIO_NUM_{gpio_num}")
            gpio_lines.append(f"#define {clean_label}_ACTIVE_LEVEL {g.active_level}")

        hint_lines = []
        for h in self.pcb_report.firmware_hints:
            hint_lines.append(f"/* [{h.bus}] {h.action}: {h.reason} */")
            hint_lines.append(f"#define BOARD_{h.bus.upper()}_{h.action} 1")

        dynamic_targets = {
            out / "CMakeLists.txt": (
                "cmake_minimum_required(VERSION 3.16)\n"
                "include($ENV{IDF_PATH}/tools/cmake/project.cmake)\n"
                f"project({clean_project})\n"
            ),
            out / "sdkconfig.defaults": (
                'CONFIG_IDF_TARGET="esp32s3"\n'
                "CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_240=y\n"
            ),
            main_dir / "CMakeLists.txt": (
                'idf_component_register(SRCS "app_main.c"\n'
                '                    INCLUDE_DIRS ".")\n'
            ),
            main_dir / "board_config.h": "\n".join(
                [
                    "#ifndef __BOARD_CONFIG_H",
                    "#define __BOARD_CONFIG_H",
                    f'#define BOARD_NAME "{self.board.project.name}"',
                    f'#define BOARD_TARGET_MCU "{self.target_mcu}"',
                    f"#define SYSCLK_FREQ_HZ {self.profile.sysclk_hz}UL",
                    *hint_lines,
                    *gpio_lines,
                    "/* USER CODE BEGIN Includes */",
                    "/* USER CODE END Includes */",
                    "#endif",
                    "",
                ]
            ),
            main_dir / "app_main.c": (
                '#include <stdio.h>\n'
                '#include "freertos/FreeRTOS.h"\n'
                '#include "freertos/task.h"\n'
                '#include "driver/gpio.h"\n'
                '#include "board_config.h"\n\n'
                "/* USER CODE BEGIN Includes */\n/* USER CODE END Includes */\n\n"
                "void app_main(void) {\n"
                '    printf("PinBridge-EDA ESP32-S3 Board Init: %s\\n", BOARD_NAME);\n'
                "    /* USER CODE BEGIN 2 */\n    /* USER CODE END 2 */\n"
                "    while (1) {\n"
                "        /* USER CODE BEGIN WHILE */\n"
                "        vTaskDelay(pdMS_TO_TICKS(500));\n"
                "        /* USER CODE END WHILE */\n"
                "    }\n"
                "}\n"
            ),
        }

        for path, new_content in dynamic_targets.items():
            if path.exists():
                preserved = extract_user_code_blocks(path.read_text(encoding="utf-8"))
                final_content = inject_user_code_blocks(new_content, preserved)
            else:
                final_content = new_content
            path.write_text(final_content, encoding="utf-8")
            generated_files.append(path)

        board_spec_path = out / "board_spec.json"
        board_spec_path.write_text(self.board.to_json(indent=2), encoding="utf-8")
        generated_files.append(board_spec_path)

        si_pi_report_path = out / "si_pi_report.json"
        si_pi_report_path.write_text(self.pcb_report.to_json(indent=2), encoding="utf-8")
        generated_files.append(si_pi_report_path)
        return generated_files

    def generate(self, output_dir: str | Path) -> list[Path]:
        """Generate the complete firmware CMake project preserving existing user code."""
        raw_out = str(output_dir)
        if Path("/mnt").is_dir() and len(raw_out) >= 3 and raw_out[1:3] in (":\\", ":/") and raw_out[0].isalpha():
            norm_out = raw_out.replace("\\", "/")
            out = Path(f"/mnt/{norm_out[0].lower()}/{norm_out[3:]}").resolve()
        else:
            out = Path(output_dir).resolve()
        gpios = self._collect_gpio_pins()

        if self.profile.profile_key == "esp32s3":
            return self._generate_esp32s3(out, gpios)

        core_inc = out / "Core" / "Inc"
        core_src = out / "Core" / "Src"
        cmsis = out / "Drivers" / "CMSIS"
        ld_dir = out / "ld"
        startup_dir = out / "startup"

        for d in (core_inc, core_src, cmsis, ld_dir, startup_dir):
            d.mkdir(parents=True, exist_ok=True)

        generated_files: list[Path] = []

        # 1. Copy static templates (toolchain, linker script, startup, CMSIS headers)
        shutil.copy2(self.template_dir / "arm-none-eabi.cmake", out / "arm-none-eabi.cmake")
        generated_files.append(out / "arm-none-eabi.cmake")

        stm_tmpl = self.template_dir / "stm32f103"
        shutil.copy2(
            stm_tmpl / "ld" / "STM32F103C8Tx_FLASH.ld", ld_dir / "STM32F103C8Tx_FLASH.ld"
        )
        generated_files.append(ld_dir / "STM32F103C8Tx_FLASH.ld")

        startup_dest = startup_dir / "startup_stm32f103xb.s"
        startup_text = (stm_tmpl / "startup" / "startup_stm32f103xb.s").read_text(encoding="utf-8")
        if self.profile.arch == "cortex-m4":
            startup_text = startup_text.replace(".cpu cortex-m3", ".cpu cortex-m4")
        startup_dest.write_text(startup_text, encoding="utf-8")
        generated_files.append(startup_dest)

        for cmsis_file in (stm_tmpl / "Drivers" / "CMSIS").glob("*"):
            dest = cmsis / cmsis_file.name
            shutil.copy2(cmsis_file, dest)
            generated_files.append(dest)

        for src_static in ("pinbridge_hal.c", "system_stm32f1xx.c", "stm32f1xx_it.c"):
            dest = core_src / src_static
            shutil.copy2(stm_tmpl / "Core" / "Src" / src_static, dest)
            generated_files.append(dest)

        for inc_static in ("pinbridge_hal.h", "stm32f1xx_it.h"):
            dest = core_inc / inc_static
            shutil.copy2(stm_tmpl / "Core" / "Inc" / inc_static, dest)
            generated_files.append(dest)

        # 2. Dynamic templates with User Code Preservation
        dynamic_targets = {
            out / "CMakeLists.txt": self._render_cmakelists(self.board.project.name),
            core_inc / "main.h": self._render_main_h(),
            core_inc / "board_config.h": self._render_board_config_h(gpios),
            core_src / "board_config.c": self._render_board_config_c(gpios),
            core_src / "main.c": self._render_main_c(gpios),
        }

        for path, new_content in dynamic_targets.items():
            if path.exists():
                existing_text = path.read_text(encoding="utf-8")
                preserved_blocks = extract_user_code_blocks(existing_text)
                final_content = inject_user_code_blocks(new_content, preserved_blocks)
            else:
                final_content = new_content
            path.write_text(final_content, encoding="utf-8")
            generated_files.append(path)

        # 4. Export board_spec.json and si_pi_report.json into project directory
        board_spec_path = out / "board_spec.json"
        board_spec_path.write_text(self.board.to_json(indent=2), encoding="utf-8")
        generated_files.append(board_spec_path)

        si_pi_report_path = out / "si_pi_report.json"
        si_pi_report_path.write_text(self.pcb_report.to_json(indent=2), encoding="utf-8")
        generated_files.append(si_pi_report_path)

        logger.info(
            "Generated %d firmware project files at %s for MCU %s",
            len(generated_files),
            out,
            self.target_mcu,
        )
        return generated_files
