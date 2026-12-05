"""MCU pinout & alternate-function database loader (`mcu_db/*.json`)."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from typing import Any

from pinbridge.models import SchematicComponent, SchematicPin


def _default_db_dir() -> Path:
    # Check repo root `mcu_db/` relative to `src/pinbridge/mcu_db.py`
    repo_candidate = Path(__file__).resolve().parent.parent.parent / "mcu_db"
    if repo_candidate.is_dir():
        return repo_candidate
    cwd_candidate = Path.cwd() / "mcu_db"
    if cwd_candidate.is_dir():
        return cwd_candidate
    return repo_candidate


def normalize_signal_token(raw: str) -> str:
    """Normalize common peripheral signal aliases into canonical tokens.

    Examples:
      `UART1_TX` / `USART1_TX` -> `USART1_TX`
      `USB_D+` / `USB_DP` / `USBD+` -> `USB_DP`
      `USB_D-` / `USB_DM` / `USBD-` -> `USB_DM`
      `I2C1_SCK` -> `I2C1_SCL`
      `SPI1_DO` -> `SPI1_MOSI`
    """
    tok = raw.strip().upper().replace("-", "_")
    # Normalize UARTx -> USARTx for STM32/GD32 naming consistency when numbered 1..3
    m_uart = re.match(r"^UART(\d+)_(TX|RX|CTS|RTS|CK)$", tok)
    if m_uart:
        tok = f"USART{m_uart.group(1)}_{m_uart.group(2)}"
    if tok in ("USB_D+", "USB_D_", "USBD+", "USB_DP", "D+", "DP"):
        if "+" in raw.upper() or "DP" in tok:
            return "USB_DP"
    if tok in ("USB_D-", "USBD-", "USB_DM", "D-", "DM"):
        return "USB_DM"
    if "USB_D+" in raw.upper() or "USB_DP" in tok:
        return "USB_DP"
    if "USB_D-" in raw.upper() or "USB_DM" in tok:
        return "USB_DM"
    return tok


def extract_peripheral_signals(net_name: str) -> list[str]:
    """Extract canonical peripheral function tokens from a schematic net name.

    For example:
      `PA9/USART1_TX` -> [`USART1_TX`]
      `USB_D+_PA12`   -> [`USB_DP`]
      `I2C1_SCL`      -> [`I2C1_SCL`]
      `OLED_SPI1_MOSI`-> [`SPI1_MOSI`]
    """
    if not net_name:
        return []
    upper = net_name.strip().upper()
    signals: list[str] = []

    if re.search(r"USB[_ ]?D\+|USB[_ ]?DP|\bUSBD\+", upper):
        signals.append("USB_DP")
    if re.search(r"USB[_ ]?D-|USB[_ ]?DM|\bUSBD-", upper):
        signals.append("USB_DM")

    for pat in (
        r"(?:US?ART\d+_(?:TX|RX|CTS|RTS|CK))",
        r"(?:I2C\d+_(?:SCL|SDA|SMBA))",
        r"(?:SPI\d+_(?:SCK|MISO|MOSI|NSS))",
        r"(?:CAN\d*_(?:TX|RX))",
        r"(?:SWDIO|SWCLK)",
        r"(?:OSC_IN|OSC_OUT|OSC32_IN|OSC32_OUT)",
    ):
        for m in re.finditer(pat, upper):
            norm = normalize_signal_token(m.group(0))
            if norm not in signals:
                signals.append(norm)

    return signals


@dataclass
class McuPinSpec:
    pin_number: str
    port: str
    pin_type: str
    functions: list[str] = field(default_factory=list)
    remap_functions: list[str] = field(default_factory=list)

    @property
    def all_functions(self) -> list[str]:
        return [*self.functions, *self.remap_functions]


@dataclass
class McuSpec:
    part_number: str
    family: str
    arch: str
    package: str
    aliases: list[str]
    lcsc_parts: list[str]
    voltage_v: float
    max_sysclk_mhz: float
    hse_range_mhz: list[float]
    default_hse_mhz: float
    gpio_matrix: bool
    debug_pins: dict[str, str]
    boot_pins: dict[str, Any]
    clock_pins: dict[str, str]
    reset_pins: list[str]
    pins: list[McuPinSpec]

    def pin_by_number(self, pin_number: str) -> McuPinSpec | None:
        pnum = str(pin_number).strip()
        for p in self.pins:
            if p.pin_number == pnum:
                return p
        return None

    def find_pin(self, pin: SchematicPin) -> McuPinSpec | None:
        by_num = self.pin_by_number(pin.pin_number)
        if by_num is not None:
            return by_num
        pname = pin.pin_name.upper()
        for p in self.pins:
            if pname == p.port.upper() or pname.startswith(f"{p.port.upper()}-"):
                return p
        return None

    def legal_pins_for_signal(self, signal: str, include_remap: bool = True) -> list[McuPinSpec]:
        norm = normalize_signal_token(signal)
        out: list[McuPinSpec] = []
        for p in self.pins:
            funcs = p.all_functions if include_remap else p.functions
            if any(normalize_signal_token(f) == norm for f in funcs):
                out.append(p)
        return out

    def check_signal_on_pin(
        self, pin: SchematicPin, signal: str
    ) -> tuple[bool, bool, list[McuPinSpec]]:
        """Check whether `signal` is legal on `pin`.

        Returns:
            `(is_legal, is_remap, legal_alternatives)`
        """
        norm = normalize_signal_token(signal)
        if self.gpio_matrix and norm not in ("USB_DP", "USB_DM", "SWDIO", "SWCLK"):
            # ESP32-style GPIO matrix supports peripheral routing on any IO pin
            spec_pin = self.find_pin(pin)
            if spec_pin and spec_pin.pin_type in ("io", "strapping"):
                return True, False, [spec_pin]

        spec_pin = self.find_pin(pin)
        if spec_pin is None:
            return True, False, []

        default_match = any(normalize_signal_token(f) == norm for f in spec_pin.functions)
        remap_match = any(normalize_signal_token(f) == norm for f in spec_pin.remap_functions)
        legal_alts = self.legal_pins_for_signal(norm, include_remap=True)
        if default_match:
            return True, False, legal_alts
        if remap_match:
            return True, True, legal_alts
        return False, False, legal_alts


class McuDatabase:
    """Repository of `mcu_db/*.json` specifications."""

    def __init__(self, db_dir: str | Path | None = None) -> None:
        self.db_dir = Path(db_dir) if db_dir else _default_db_dir()
        self.specs: list[McuSpec] = []
        self._load_all()

    def _load_all(self) -> None:
        if not self.db_dir.is_dir():
            return
        for path in sorted(self.db_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            pins = [
                McuPinSpec(
                    pin_number=str(p["pin_number"]),
                    port=str(p["port"]),
                    pin_type=str(p.get("type", "io")),
                    functions=[str(x) for x in p.get("functions", [])],
                    remap_functions=[str(x) for x in p.get("remap_functions", [])],
                )
                for p in data.get("pins", [])
            ]
            self.specs.append(
                McuSpec(
                    part_number=str(data["part_number"]),
                    family=str(data.get("family", "")),
                    arch=str(data.get("arch", "")),
                    package=str(data.get("package", "")),
                    aliases=[str(a) for a in data.get("aliases", [])],
                    lcsc_parts=[str(c) for c in data.get("lcsc_parts", [])],
                    voltage_v=float(data.get("voltage_v", 3.3)),
                    max_sysclk_mhz=float(data.get("max_sysclk_mhz", 72.0)),
                    hse_range_mhz=[float(x) for x in data.get("hse_range_mhz", [4.0, 16.0])],
                    default_hse_mhz=float(data.get("default_hse_mhz", 8.0)),
                    gpio_matrix=bool(data.get("gpio_matrix", False)),
                    debug_pins={str(k): str(v) for k, v in data.get("debug_pins", {}).items()},
                    boot_pins=dict(data.get("boot_pins", {})),
                    clock_pins={str(k): str(v) for k, v in data.get("clock_pins", {}).items()},
                    reset_pins=[str(x) for x in data.get("reset_pins", [])],
                    pins=pins,
                )
            )

    def get(self, part_name: str) -> McuSpec | None:
        target = part_name.strip().upper()
        for spec in self.specs:
            if spec.part_number.upper() == target:
                return spec
            if any(alias.upper() == target for alias in spec.aliases):
                return spec
        return None

    def match_component(self, comp: SchematicComponent) -> McuSpec | None:
        fields = [
            comp.manufacturer_part.upper(),
            comp.name.upper(),
            comp.value.upper(),
        ]
        lcsc = comp.lcsc_part.strip().upper()
        # Exact or substring match on part_number / aliases / lcsc_part
        for spec in self.specs:
            if lcsc and lcsc in [p.upper() for p in spec.lcsc_parts]:
                return spec
            names = [spec.part_number.upper(), *[a.upper() for a in spec.aliases]]
            for fld in fields:
                if not fld:
                    continue
                for n in names:
                    if n == fld or n in fld:
                        return spec
        return None
