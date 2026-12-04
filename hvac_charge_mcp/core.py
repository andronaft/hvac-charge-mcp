"""HVAC charging math: a Python port of the HVAC Charge app's engine (Dart → Python, hvac-charge-app origin/main).

- lib/feature/engine/pt.dart: saturation curves, interpolated linearly in ln(P) against 1/T (°R) between 5 °F rows.
- lib/feature/engine/charge.dart: superheat, subcooling, the fixed-orifice target superheat table (Bryant/Carrier
  324476-101 Rev. B), the TXV superheat range (Title 24 RA3.2), the target temperature split (Title 24 JA6.1-1)
  and the add / recover advice.
- lib/feature/engine/units.dart: temperature and gauge pressure units.
- lib/feature/leaklog/leak_calc.dart, leak_rules.dart, leak_models.dart: the leak rate of US EPA 40 CFR 84 subpart C
  (AIM Act technology transitions rule, §84.102 and §84.106).

The PT cells are in data/pt_tables.json, copied from the app's pt_data.dart (which is generated from the printed
Arkema, Chemours and NIST tables). Pure functions, no I/O except loading that table once.
"""
import json
import math
from dataclasses import dataclass
from pathlib import Path

ATM_PSIA = 14.695949  # standard atmosphere, the zero of every psig value in the source charts
PSI_PER_INHG = 0.4911541  # one inch of mercury (32 °F) in psi
STEP_F = 5


def local_atm_psia(altitude_ft: float) -> float:
    """ASHRAE Handbook—Fundamentals, Psychrometrics, Eq. (3): p = 14.696 (1 − 6.8754×10⁻⁶ Z)^5.2559."""
    return ATM_PSIA * (1 - 6.8754e-6 * altitude_ft) ** 5.2559


def _inv(f: float) -> float:
    return 1 / (f + 459.67)


@dataclass(frozen=True)
class Curve:
    start_f: int
    cells: tuple[float, ...]
    absolute: bool = False

    @property
    def end_f(self) -> int:
        return self.start_f + STEP_F * (len(self.cells) - 1)

    def row_psia(self, i: int) -> float:
        v = self.cells[i]
        if self.absolute:
            return v
        return ATM_PSIA + v if v >= 0 else ATM_PSIA + v * PSI_PER_INHG

    def psia_at(self, temp_f: float) -> float | None:
        if temp_f < self.start_f - 1e-9 or temp_f > self.end_f + 1e-9:
            return None
        i = min(math.floor((temp_f - self.start_f) / STEP_F), len(self.cells) - 2)
        t0 = self.start_f + i * STEP_F
        p0, p1 = math.log(self.row_psia(i)), math.log(self.row_psia(i + 1))
        f = (_inv(temp_f) - _inv(t0)) / (_inv(t0 + STEP_F) - _inv(t0))
        return math.exp(p0 + (p1 - p0) * f)

    def temp_at_psia(self, psia: float) -> float | None:
        if psia <= 0:
            return None
        n = len(self.cells)
        if psia < self.row_psia(0) - 1e-9 or psia > self.row_psia(n - 1) + 1e-9:
            return None
        lp = math.log(psia)
        for i in range(n - 1):  # at most 40 rows: the table's size, not the input's
            p0, p1 = math.log(self.row_psia(i)), math.log(self.row_psia(i + 1))
            if lp <= p1 + 1e-12 or i == n - 2:
                t0 = self.start_f + i * STEP_F
                f = 0.0 if p1 == p0 else (lp - p0) / (p1 - p0)
                inv = _inv(t0) + (_inv(t0 + STEP_F) - _inv(t0)) * f
                return 1 / inv - 459.67
        return None


@dataclass(frozen=True)
class Refrigerant:
    id: str
    safety: str
    use: str
    source: str
    bubble: Curve
    dew_curve: Curve | None

    @property
    def dew(self) -> Curve:
        return self.dew_curve or self.bubble

    @property
    def has_glide(self) -> bool:
        return self.dew_curve is not None

    @property
    def min_f(self) -> int:
        return max(self.bubble.start_f, self.dew.start_f)

    @property
    def max_f(self) -> int:
        return min(self.bubble.end_f, self.dew.end_f)

    def curve(self, phase: str) -> Curve:
        return self.dew if phase == "dew" else self.bubble

    def sat_temp_f(self, psig: float, phase: str, atm: float = ATM_PSIA) -> float | None:
        """Saturation temperature (°F) for a gauge reading, or None outside the chart."""
        return self.curve(phase).temp_at_psia(psig + atm)

    def sat_psig(self, temp_f: float, phase: str, atm: float = ATM_PSIA) -> float | None:
        p = self.curve(phase).psia_at(temp_f)
        return None if p is None else p - atm

    def range_psig(self, phase: str, atm: float = ATM_PSIA) -> tuple[float, float]:
        c = self.curve(phase)
        return c.row_psia(0) - atm, c.row_psia(len(c.cells) - 1) - atm


def _load():
    raw = json.loads((Path(__file__).parent / "data" / "pt_tables.json").read_text(encoding="utf-8"))

    def curve(d):
        return Curve(d["start_f"], tuple(d["cells"]), d["absolute"]) if d else None

    refs = {}
    for r in raw["refrigerants"]:
        refs[r["id"]] = Refrigerant(r["id"], r["safety"], r["use"], r["source"], curve(r["bubble"]),
                                    curve(r.get("dew")))
    return refs, raw["sources"]


REFRIGERANTS, SOURCES = _load()


def _norm(s: str) -> str:
    return "".join(ch for ch in s.upper() if ch.isalnum())


_BY_NORM = {_norm(k): k for k in REFRIGERANTS}
_BY_NORM.update({"R1234YF": "R-1234yf", "HFO1234YF": "R-1234yf", "PROPANE": "R-290", "ISOBUTANE": "R-600a",
                 "CO2": "R-744", "CARBONDIOXIDE": "R-744", "AMMONIA": "R-717", "PURON": "R-410A",
                 "FREON": "R-22", "OPTEONXL41": "R-454B", "PURONADVANCE": "R-454B", "SOLSTICEN40": "R-448A",
                 "OPTEONXP40": "R-449A", "OPTEONXP10": "R-513A", "SOLSTICEN13": "R-513A", "HFC134A": "R-134a",
                 "HCFC22": "R-22", "HFC32": "R-32"})


def resolve(name: str) -> Refrigerant | None:
    """'R-410A', 'r410a', '410A', 'Puron', 'propane' → the refrigerant."""
    n = _norm(name)
    if n in _BY_NORM:
        return REFRIGERANTS[_BY_NORM[n]]
    if n and n[0].isdigit():
        n = "R" + n
    return REFRIGERANTS.get(_BY_NORM.get(n, ""))


# --- units (lib/feature/engine/units.dart) ---

PSI_PER = {"psig": 1.0, "bar": 0.0689475729, "kPa": 6.89475729, "MPa": 0.00689475729}


def to_f(v: float, unit: str) -> float:
    return v if unit == "F" else v * 1.8 + 32


def from_f(v: float, unit: str) -> float:
    return v if unit == "F" else (v - 32) / 1.8


def delta_from_f(d: float, unit: str) -> float:
    return d if unit == "F" else d / 1.8


def delta_to_f(d: float, unit: str) -> float:
    return d if unit == "F" else d * 1.8


def to_psig(v: float, unit: str) -> float:
    return v / PSI_PER[unit]


def from_psig(psig: float, unit: str) -> float:
    return psig * PSI_PER[unit]


# --- charge.dart ---

def superheat_f(line_temp_f: float, sat_temp_f: float) -> float:
    """Suction line temperature − dew-point saturation temperature at suction pressure."""
    return line_temp_f - sat_temp_f


def subcool_f(line_temp_f: float, sat_temp_f: float) -> float:
    """Bubble-point saturation temperature at liquid pressure − liquid line temperature."""
    return sat_temp_f - line_temp_f


# Bryant/Carrier "Table I – Superheat Charging Table (superheat °F at low-side service port)", wiring diagram
# 563C/563G, document 324476-101 Rev. B (2-04). Rows: outdoor dry bulb °F; columns: indoor entering-air wet bulb °F.
# None = a dash in the table: do not charge by superheat in those conditions.
SH_OUTDOOR_F = [55, 60, 65, 70, 75, 80, 85, 90, 95, 100, 105, 110, 115]
SH_WET_BULB_F = [50, 52, 54, 56, 58, 60, 62, 64, 66, 68, 70, 72, 74, 76]
_ = None
SH_TABLE = [
    [9, 12, 14, 17, 20, 23, 26, 29, 32, 35, 37, 40, 42, 45],
    [7, 10, 12, 15, 18, 21, 24, 27, 30, 33, 35, 38, 40, 43],
    [_, 6, 10, 13, 16, 19, 21, 24, 27, 30, 33, 36, 38, 41],
    [_, _, 7, 10, 13, 16, 19, 21, 24, 27, 30, 33, 36, 39],
    [_, _, _, 6, 9, 12, 15, 18, 21, 24, 28, 31, 34, 37],
    [_, _, _, _, 5, 8, 12, 15, 18, 21, 25, 28, 31, 35],
    [_, _, _, _, _, _, 8, 11, 15, 19, 22, 26, 30, 33],
    [_, _, _, _, _, _, 5, 9, 13, 16, 20, 24, 27, 31],
    [_, _, _, _, _, _, _, 6, 10, 14, 18, 22, 25, 29],
    [_, _, _, _, _, _, _, _, 8, 12, 15, 20, 23, 27],
    [_, _, _, _, _, _, _, _, 5, 9, 13, 17, 22, 26],
    [_, _, _, _, _, _, _, _, _, 6, 11, 15, 20, 25],
    [_, _, _, _, _, _, _, _, _, _, 8, 14, 18, 23],
]

# California Energy Commission, 2019 Joint Appendices, JA6.1, Table JA6.1-1: target temperature split (°F).
# Rows: return air dry bulb 70…84 °F; columns: return air wet bulb 50…76 °F.
SPLIT_DB_F = list(range(70, 85))
SPLIT_WB_F = list(range(50, 77))
SPLIT_TABLE = [
    [20.9, 20.7, 20.6, 20.4, 20.1, 19.9, 19.5, 19.1, 18.7, 18.2, 17.7, 17.2, 16.5, 15.9, 15.2, 14.4, 13.7, 12.8, _, _, _, _, _, _, _, _, _],
    [21.4, 21.3, 21.1, 20.9, 20.7, 20.4, 20.1, 19.7, 19.3, 18.8, 18.3, 17.7, 17.1, 16.4, 15.7, 15.0, 14.2, 13.4, 12.5, _, _, _, _, _, _, _, _],
    [21.9, 21.8, 21.7, 21.5, 21.2, 20.9, 20.6, 20.2, 19.8, 19.3, 18.8, 18.2, 17.6, 17.0, 16.3, 15.5, 14.7, 13.9, 13.0, 12.1, _, _, _, _, _, _, _],
    [22.5, 22.4, 22.2, 22.0, 21.8, 21.5, 21.2, 20.8, 20.3, 19.9, 19.4, 18.8, 18.2, 17.5, 16.8, 16.1, 15.3, 14.4, 13.6, 12.6, 11.7, _, _, _, _, _, _],
    [23.0, 22.9, 22.8, 22.6, 22.3, 22.0, 21.7, 21.3, 20.9, 20.4, 19.9, 19.3, 18.7, 18.1, 17.4, 16.6, 15.8, 15.0, 14.1, 13.2, 12.2, 11.2, _, _, _, _, _],
    [23.6, 23.5, 23.3, 23.1, 22.9, 22.6, 22.2, 21.9, 21.4, 21.0, 20.4, 19.9, 19.3, 18.6, 17.9, 17.2, 16.4, 15.5, 14.7, 13.7, 12.7, 11.7, 10.7, _, _, _, _],
    [24.1, 24.0, 23.9, 23.7, 23.4, 23.1, 22.8, 22.4, 22.0, 21.5, 21.0, 20.4, 19.8, 19.2, 18.5, 17.7, 16.9, 16.1, 15.2, 14.3, 13.3, 12.3, 11.2, 10.1, _, _, _],
    [_, 24.6, 24.4, 24.2, 24.0, 23.7, 23.3, 22.9, 22.5, 22.0, 21.5, 21.0, 20.4, 19.7, 19.0, 18.3, 17.5, 16.6, 15.7, 14.8, 13.8, 12.8, 11.7, 10.6, 9.5, _, _],
    [_, _, _, 24.7, 24.5, 24.2, 23.9, 23.5, 23.1, 22.6, 22.1, 21.5, 20.9, 20.2, 19.5, 18.8, 18.0, 17.2, 16.3, 15.4, 14.4, 13.4, 12.3, 11.2, 10.0, 8.8, _],
    [_, _, _, _, _, 24.8, 24.4, 24.0, 23.6, 23.1, 22.6, 22.1, 21.4, 20.8, 20.1, 19.3, 18.5, 17.7, 16.8, 15.9, 14.9, 13.9, 12.8, 11.7, 10.6, 9.4, 8.1],
    [_, _, _, _, _, _, 25.0, 24.6, 24.2, 23.7, 23.2, 22.6, 22.0, 21.3, 20.6, 19.9, 19.1, 18.3, 17.4, 16.4, 15.5, 14.4, 13.4, 12.3, 11.1, 9.9, 8.7],
    [_, _, _, _, _, _, _, 25.1, 24.7, 24.2, 23.7, 23.1, 22.5, 21.9, 21.2, 20.4, 19.6, 18.8, 17.9, 17.0, 16.0, 15.0, 13.9, 12.8, 11.7, 10.4, 9.2],
    [_, _, _, _, _, _, _, _, 25.2, 24.8, 24.2, 23.7, 23.1, 22.4, 21.7, 21.0, 20.2, 19.3, 18.5, 17.5, 16.6, 15.5, 14.5, 13.4, 12.2, 11.0, 9.7],
    [_, _, _, _, _, _, _, _, _, 25.3, 24.8, 24.2, 23.6, 23.0, 22.3, 21.5, 20.7, 19.9, 19.0, 18.1, 17.1, 16.1, 15.0, 13.9, 12.7, 11.5, 10.3],
    [_, _, _, _, _, _, _, _, _, 25.9, 25.3, 24.8, 24.2, 23.5, 22.8, 22.1, 21.3, 20.4, 19.5, 18.6, 17.6, 16.6, 15.6, 14.4, 13.3, 12.1, 10.8],
]
del _

SPLIT_OVER_TARGET_MAX_F = 5.0  # JA6.1.6.3 item 4: more than 5 °F over the target split fails the airflow check
TXV_SH_MIN_F, TXV_SH_MAX_F = 4.0, 25.0  # Title 24 2022 Reference Appendices RA3.2.2.6.2, Table RA3.2-1


def _bracket(axis, x):
    for i in range(len(axis) - 1):
        if x <= axis[i + 1]:
            return i, i + 1, (x - axis[i]) / (axis[i + 1] - axis[i])
    return len(axis) - 2, len(axis) - 1, 1.0


def _bilinear(table, rows, cols, r, c):
    """Value between table cells, or 'none' when a cell that takes part is a dash, or 'out' outside the table."""
    if r < rows[0] or r > rows[-1] or c < cols[0] or c > cols[-1]:
        return "out"
    r0, r1, fr = _bracket(rows, r)
    c0, c1, fc = _bracket(cols, c)
    corners = [table[r0][c0], table[r0][c1], table[r1][c0], table[r1][c1]]
    needed = [(1 - fr) * (1 - fc) > 1e-9, (1 - fr) * fc > 1e-9, fr * (1 - fc) > 1e-9, fr * fc > 1e-9]
    if any(n and v is None for n, v in zip(needed, corners)):
        return "none"
    v = [x or 0 for x in corners]
    top = v[0] + (v[1] - v[0]) * fc
    bottom = v[2] + (v[3] - v[2]) * fc
    return top + (bottom - top) * fr


def target_superheat(outdoor_db_f: float, indoor_wb_f: float) -> float | str:
    """°F, or 'none' (dash: don't charge by superheat), or 'out' (outside the table)."""
    return _bilinear(SH_TABLE, SH_OUTDOOR_F, SH_WET_BULB_F, outdoor_db_f, indoor_wb_f)


def target_split(return_db_f: float, return_wb_f: float) -> float | None:
    v = _bilinear(SPLIT_TABLE, SPLIT_DB_F, SPLIT_WB_F, return_db_f, return_wb_f)
    return None if isinstance(v, str) else v


def superheat_advice(actual_f: float, target_f: float, tolerance_f: float) -> str:
    """Fixed orifice: superheat above target → too little refrigerant (Bryant/Carrier steps 8 and 9)."""
    d = actual_f - target_f
    if abs(d) <= tolerance_f:
        return "on_target"
    return "add_refrigerant" if d > 0 else "recover_refrigerant"


def subcool_advice(actual_f: float, target_f: float, tolerance_f: float) -> str:
    """TXV/EEV: subcooling below the nameplate target → too little refrigerant."""
    d = actual_f - target_f
    if abs(d) <= tolerance_f:
        return "on_target"
    return "add_refrigerant" if d < 0 else "recover_refrigerant"


def txv_superheat_range(sh_f: float) -> str:
    return "low" if sh_f < TXV_SH_MIN_F else "high" if sh_f > TXV_SH_MAX_F else "ok"


# --- leak rate: 40 CFR 84 subpart C (leak_rules.dart, leak_calc.dart) ---

ECFR_AS_OF = "2026-11-25"
ECFR_URL = "https://www.ecfr.gov/current/title-40/chapter-I/subchapter-C/part-84/subpart-C"
MIN_CHARGE_LB = 15.0  # §84.106(a)
THRESHOLDS = {  # §84.106(c)(2), percent a year; None: the rule leaves the category out
    "commercial_refrigeration": 20.0,
    "industrial_process_refrigeration": 30.0,
    "comfort_cooling": 10.0,
    "refrigerated_transport": 10.0,
    "other": 10.0,
    "residential_light_commercial_ac": None,
}
REPAIR_DAYS, REPAIR_DAYS_SHUTDOWN, PLAN_DAYS, FOLLOW_UP_DAYS = 30, 120, 30, 10  # §84.106(d), (e), (h)(1)
QUARTERLY_FROM_LB = 500.0  # §84.106(g)(1)
CHRONIC_PERCENT = 125.0  # §84.106(j)
DETECTION_FROM_LB = 1500.0  # §84.108

COVERED = {"R-410A", "R-454B", "R-32", "R-134a", "R-404A", "R-407C", "R-407A", "R-448A", "R-449A", "R-452A",
           "R-513A", "R-507A", "R-427A", "R-408A"}
ODS_ONLY = {"R-22", "R-12", "R-409A"}
LOW_GWP = {"R-1234yf", "R-290", "R-600a", "R-744", "R-717"}


def coverage(refrigerant_id: str | None, appliance_type: str, full_charge_lb: float) -> str:
    """Whether §84.106 reaches the appliance, in the order the app checks it (coverageOf)."""
    if appliance_type == "residential_light_commercial_ac":
        return "residential"
    if refrigerant_id in ODS_ONLY:
        return "ods_only"
    if refrigerant_id in LOW_GWP:
        return "low_gwp"
    if full_charge_lb < MIN_CHARGE_LB:
        return "under_15_lb"
    if refrigerant_id not in COVERED:
        return "unknown"
    return "covered"


def leak_rate_annualizing(added_lb: float, full_charge_lb: float, days: int | None) -> tuple[float, int]:
    """§84.102: (added ÷ full charge) × (365 ÷ days since the last addition, 365 at most) × 100. No earlier addition
    since January 1, 2026 → 365 days (§84.106(b)(1))."""
    d = 365 if days is None else max(1, min(365, days))
    return added_lb / full_charge_lb * (365 / d) * 100, d


def leak_rate_rolling(added_last_365_lb: float, full_charge_lb: float) -> float:
    """§84.102: (pounds added over the past 365 days, or since the last passed follow-up test) ÷ full charge × 100."""
    return added_last_365_lb / full_charge_lb * 100
