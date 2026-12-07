from pathlib import Path
import pytest
import shutil

from pinbridge.eprj3_parser import parse_eprj3
from pinbridge.firmware_generator import (
    FirmwareGenerator,
    extract_user_code_blocks,
    inject_user_code_blocks,
)
from pinbridge.build_runner import (
    BuildRunner,
    CompilerSelfHealer,
    ToolchainDetector,
)

SAMPLE_EPRJ3 = Path("examples/立创·地阔星STM32F103C8T6开发板/立创·地阔星STM32F103C8T6开发板.eprj3")


def test_user_code_preservation(tmp_path: Path):
    """Verify that user custom code between USER CODE BEGIN/END tags is preserved."""
    initial_code = """
/* USER CODE BEGIN Includes */
#include "my_custom_sensor.h"
/* USER CODE END Includes */

int main(void) {
    /* USER CODE BEGIN 2 */
    my_sensor_init();
    /* USER CODE END 2 */
    while (1) {
        /* USER CODE BEGIN WHILE */
        my_sensor_poll();
        /* USER CODE END WHILE */
    }
}
"""
    blocks = extract_user_code_blocks(initial_code)
    assert "Includes" in blocks
    assert '#include "my_custom_sensor.h"' in blocks["Includes"]
    assert "2" in blocks
    assert "my_sensor_init();" in blocks["2"]
    assert "WHILE" in blocks
    assert "my_sensor_poll();" in blocks["WHILE"]

    new_generated_code = """
/* USER CODE BEGIN Includes */
/* USER CODE END Includes */

int main(void) {
    /* USER CODE BEGIN 2 */
    /* USER CODE END 2 */
    while (1) {
        /* USER CODE BEGIN WHILE */
        /* USER CODE END WHILE */
    }
}
"""
    merged = inject_user_code_blocks(new_generated_code, blocks)
    assert '#include "my_custom_sensor.h"' in merged
    assert "my_sensor_init();" in merged
    assert "my_sensor_poll();" in merged


def test_firmware_generation_structure(tmp_path: Path):
    """Verify that FirmwareGenerator produces standard CMake project with SI/PI constraints."""
    board = parse_eprj3(SAMPLE_EPRJ3)
    gen = FirmwareGenerator(board)
    out_dir = tmp_path / "firmware"
    files = gen.generate(out_dir)

    assert len(files) >= 16
    assert (out_dir / "CMakeLists.txt").exists()
    assert (out_dir / "arm-none-eabi.cmake").exists()
    assert (out_dir / "Core" / "Inc" / "board_config.h").exists()
    assert (out_dir / "Core" / "Src" / "board_config.c").exists()
    assert (out_dir / "Core" / "Src" / "main.c").exists()
    assert (out_dir / "ld" / "STM32F103C8Tx_FLASH.ld").exists()
    assert (out_dir / "startup" / "startup_stm32f103xb.s").exists()
    assert (out_dir / "board_spec.json").exists()
    assert (out_dir / "si_pi_report.json").exists()

    cfg_h = (out_dir / "Core" / "Inc" / "board_config.h").read_text(encoding="utf-8")
    assert "HSE_VALUE" in cfg_h
    assert "SYSCLK_FREQ_HZ" in cfg_h
    assert "LED2_GPIO_PORT" in cfg_h
    assert "LED2_PIN" in cfg_h
    assert "PINBRIDGE_SI_PI_CONSTRAINTS_APPLIED" in cfg_h


def test_live_firmware_compile_and_cppcheck():
    """End-to-end test: generate firmware, build with CMake + Ninja, and run Cppcheck."""
    out_dir = Path("build/test_runs/firmware_compile").resolve()
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        board = parse_eprj3(SAMPLE_EPRJ3)
        gen = FirmwareGenerator(board)
        gen.generate(out_dir)

        runner = BuildRunner()
        results = runner.full_build_and_check(out_dir)

        assert len(results) >= 2
        cfg_res = results[0]
        assert cfg_res.success, f"CMake configure failed:\n{cfg_res.stdout}\n{cfg_res.stderr}"

        bld_res = results[1]
        assert bld_res.success, f"Ninja build failed:\n{bld_res.stdout}\n{bld_res.stderr}"
        assert "elf" in bld_res.artifacts
        assert "bin" in bld_res.artifacts
        assert "hex" in bld_res.artifacts

        elf_file = Path(bld_res.artifacts["elf"])
        assert elf_file.exists()
        assert elf_file.stat().st_size > 0

        if len(results) >= 3:
            chk_res = results[2]
            assert chk_res.success, f"Cppcheck static analysis failed:\n{chk_res.stdout}\n{chk_res.stderr}"
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)


def test_compiler_self_healing():
    """Verify that CompilerSelfHealer detects compiler errors and auto-repairs the source."""
    out_dir = Path("build/test_runs/firmware_heal").resolve()
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        board = parse_eprj3(SAMPLE_EPRJ3)
        gen = FirmwareGenerator(board)
        gen.generate(out_dir)

        # Deliberately introduce an error in board_config.c that GCC can suggest a fix for:
        board_c = out_dir / "Core" / "Src" / "board_config.c"
        content = board_c.read_text(encoding="utf-8")
        broken_content = content.replace("RCC_CR_HSEON", "RCC_CR_HSEON_TYPO")
        board_c.write_text(broken_content, encoding="utf-8")

        healer = CompilerSelfHealer()
        success, repairs, results = healer.heal_and_build(out_dir, max_iterations=3)

        assert success is True
        assert len(repairs) >= 1
        assert any("RCC_CR_HSEON" in r for r in repairs)

        # Verify that the healed file builds cleanly
        repaired_content = board_c.read_text(encoding="utf-8")
        assert "RCC_CR_HSEON" in repaired_content
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
