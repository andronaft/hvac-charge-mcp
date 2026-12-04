"""HVAC Charge MCP: superheat, subcooling and refrigerant PT math as a read-only MCP server (Python MCP SDK 2.x).

    pip install -r requirements.txt && python server.py      # http://127.0.0.1:8000/mcp
    python server.py --stdio                                 # for Claude Desktop, Cursor and other local clients
The Dre Dev MCP host imports this package next to the other apps' servers and mounts build_app() at /hvac-charge.

Pure arithmetic on the user's numbers: nothing is stored, nothing is logged with the inputs, nothing is sent anywhere.
"""
import os
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import core as c
from .links import AppLinks, WEBSITE_URL, app_links

MAX_PRESSURE = 1e5  # in the chosen unit (100,000 kPa = 14,500 psi): far above any chart, cheap to refuse
MIN_PRESSURE = -1e4
MAX_TEMP = 500.0
MIN_TEMP = -200.0
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _ro(title: str) -> ToolAnnotations:
    """READ_ONLY with the tool's title: directories (Claude's) read annotations.title."""
    return READ_ONLY.model_copy(update={"title": title})
SAFETY = ("Estimates from published PT tables and a manufacturer's charging table. Always follow the equipment "
          "manufacturer's charging instructions and nameplate; A2L (R-454B, R-32) and A3 refrigerants need the "
          "tools and procedures for flammable refrigerants. Refrigerant handling in the US needs EPA Section 608 "
          "certification.")

TempUnit = Literal["F", "C"]
PressureUnit = Literal["psig", "bar", "kPa", "MPa"]

server = MCPServer(
    name="hvac-charge",
    title="HVAC Charge: superheat and subcooling calculator",
    version="0.1.0",
    website_url=WEBSITE_URL,
    instructions=(
        "HVAC/R refrigerant charging math from published pressure-temperature (PT) charts of 22 refrigerants "
        "(R-410A, R-454B, R-32, R-22, R-134a, R-404A, R-407C, R-448A, R-449A, R-1234yf, R-290, R-744 and more): "
        "superheat and subcooling from gauge pressure and line temperature (dew point for superheat and bubble "
        "point for subcooling on blends with glide), the fixed-orifice (piston) target superheat from indoor wet "
        "bulb and outdoor dry bulb, saturation temperature or pressure lookups, and the US EPA leak rate under "
        "40 CFR 84.106. Ask the user for the refrigerant and the metering device (piston or TXV/EEV) when they are "
        "missing, and for the nameplate target subcooling on TXV systems; never guess a refrigerant. Give the "
        "numbers with their units and the call (on target, add or recover), with any warning first. These are "
        "estimates: the equipment manufacturer's charging instructions win, and readings outside the chart are "
        "refused, not extrapolated."
    ),
)


def _ref(name: str) -> c.Refrigerant:
    r = c.resolve(name)
    if r is None:
        raise ToolError(f"Unknown refrigerant: {name}. Known: {', '.join(c.REFRIGERANTS)}.")
    return r


def _r1(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def _psig_out(psig: float, unit: str) -> float:
    return round(c.from_psig(psig, unit), {"psig": 1, "bar": 2, "kPa": 0, "MPa": 3}[unit])


def _source(r: c.Refrigerant) -> str:
    s = c.SOURCES[r.source]
    return f"{s['title']} ({s['basis']}), {s['url']}"


# ---------------------------------------------------------------- check_refrigerant_charge

class ChargeCheck(BaseModel):
    refrigerant: str
    safety_class: str = Field(description="ASHRAE Standard 34 safety class")
    has_glide: bool = Field(description="Zeotropic blend: superheat uses the dew point, subcooling the bubble point")
    metering: str
    temp_unit: str = Field(description="°F or °C for temperatures; superheat and subcooling in °F or K")
    suction_saturation_temp: float | None = Field(None, description="Dew point at suction pressure")
    superheat: float | None = None
    liquid_saturation_temp: float | None = Field(None, description="Bubble point at liquid pressure")
    subcooling: float | None = None
    target_superheat: float | None = Field(None, description="Piston: from the charging table, whole degrees")
    target_subcooling: float | None = Field(None, description="TXV/EEV: from the nameplate, as given")
    tolerance: float
    advice: Literal["on_target", "add_refrigerant", "recover_refrigerant"] | None = Field(
        None, description="None when there is no target, a reading is off, or something else must be fixed first")
    hold: str | None = Field(None, description="Why no add/recover call is given: fix this first")
    air_split: float | None = Field(None, description="Return − supply air dry bulb across the indoor coil")
    target_air_split: float | None = Field(None, description="Title 24 JA6.1-1, from return dry bulb and wet bulb")
    warnings: list[str]
    gauge_basis: str
    method: str
    safety: str
    more: AppLinks


@server.tool(title="Check refrigerant charge: superheat and subcooling", annotations=_ro("Check refrigerant charge: superheat and subcooling"))
def check_refrigerant_charge(
    refrigerant: str = Field(min_length=1, max_length=30,
                             description="e.g. R-410A, R-454B, R-32, R-22, R-134a, R-404A, R-407C, R-448A"),
    metering: Literal["piston", "txv"] = Field(
        "txv", description="piston = fixed orifice / capillary (charge by superheat); txv = TXV or EEV (charge by "
                           "subcooling)"),
    suction_pressure: float | None = Field(None, ge=MIN_PRESSURE, le=MAX_PRESSURE, allow_inf_nan=False,
                                           description="Low-side gauge pressure in pressure_unit (vacuum negative)"),
    suction_saturation_temp: float | None = Field(
        None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
        description="Instead of suction_pressure: the evaporator saturation temperature a digital manifold shows"),
    suction_line_temp: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                            description="Suction line temperature near the service valve"),
    liquid_pressure: float | None = Field(None, ge=MIN_PRESSURE, le=MAX_PRESSURE, allow_inf_nan=False,
                                          description="High-side (liquid line) gauge pressure in pressure_unit"),
    liquid_saturation_temp: float | None = Field(
        None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
        description="Instead of liquid_pressure: the condenser saturation temperature a digital manifold shows"),
    liquid_line_temp: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False),
    target_subcooling: float | None = Field(None, ge=0, le=60, allow_inf_nan=False,
                                            description="TXV/EEV: target subcooling from the unit nameplate"),
    indoor_wet_bulb: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                          description="Piston: wet bulb of the return air entering the indoor coil"),
    outdoor_dry_bulb: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                           description="Piston: outdoor air entering the condenser"),
    return_air_dry_bulb: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False),
    supply_air_dry_bulb: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False),
    tolerance: float | None = Field(None, gt=0, le=30, allow_inf_nan=False,
                                    description="± band for 'on target', in °F or K; default 3 °F"),
    temp_unit: TempUnit = Field("F", description="F or C; superheat and subcooling come back in °F or K"),
    pressure_unit: PressureUnit = Field("psig", description="Gauge pressure unit (bar, kPa, MPa are gauge too)"),
    altitude: float = Field(0, ge=-1500, le=30000, allow_inf_nan=False,
                            description="Job-site elevation, for gauges zeroed to local air"),
    altitude_unit: Literal["ft", "m"] = "ft",
) -> ChargeCheck:
    """Superheat and subcooling from gauge pressure (or saturation temperature) and line temperature for any of 22
    refrigerants, with the charging call: on target, add refrigerant or recover. Superheat = suction line temp −
    dew-point saturation temp; subcooling = bubble-point saturation temp − liquid line temp (dew and bubble differ on
    blends with glide such as R-454B, R-407C, R-448A). Fixed orifice / piston: compared with the target superheat from
    the Bryant/Carrier superheat charging table (indoor wet bulb, outdoor dry bulb). TXV/EEV: subcooling compared
    with the nameplate target, superheat checked against 4–25 °F (California Title 24 RA3.2). Flags readings that
    are off (negative superheat/subcooling) and low airflow (air split over the Title 24 JA6.1 target)."""
    r = _ref(refrigerant)
    u = temp_unit
    tf = (lambda v: None if v is None else c.to_f(v, u))
    tol_f = 3.0 if tolerance is None else c.delta_to_f(tolerance, u)
    alt_ft = altitude if altitude_unit == "ft" else altitude / 0.3048
    atm = c.local_atm_psia(alt_ft)
    warnings: list[str] = []

    if suction_pressure is None and suction_saturation_temp is None and liquid_pressure is None \
            and liquid_saturation_temp is None:
        raise ToolError("Give suction_pressure (or suction_saturation_temp) with suction_line_temp, and/or "
                        "liquid_pressure (or liquid_saturation_temp) with liquid_line_temp.")

    def sat(pressure, sat_temp, phase, side):
        if sat_temp is not None:
            return c.to_f(sat_temp, u)
        if pressure is None:
            return None
        psig = c.to_psig(pressure, pressure_unit)
        t = r.sat_temp_f(psig, phase, atm=atm)
        if t is None:
            lo, hi = r.range_psig(phase, atm)
            warnings.append(f"The {side} pressure is outside the {r.id} chart ({_psig_out(lo, pressure_unit)} to "
                            f"{_psig_out(hi, pressure_unit)} {pressure_unit}): check the refrigerant and the gauge.")
        return t

    s_sat = sat(suction_pressure, suction_saturation_temp, "dew", "suction")
    l_sat = sat(liquid_pressure, liquid_saturation_temp, "bubble", "liquid")
    sl, ll = tf(suction_line_temp), tf(liquid_line_temp)
    sh = c.superheat_f(sl, s_sat) if s_sat is not None and sl is not None else None
    sc = c.subcool_f(ll, l_sat) if l_sat is not None and ll is not None else None
    if s_sat is not None and sl is None:
        warnings.append("Superheat needs suction_line_temp.")
    if l_sat is not None and ll is None:
        warnings.append("Subcooling needs liquid_line_temp.")

    target_f = None
    advice = None
    if metering == "piston":
        wb, odb = tf(indoor_wet_bulb), tf(outdoor_dry_bulb)
        if wb is None or odb is None:
            warnings.append("A piston system is charged by superheat against a target: give indoor_wet_bulb and "
                            "outdoor_dry_bulb.")
        else:
            t = c.target_superheat(odb, wb)
            if t == "out":
                warnings.append("Outside the superheat charging table (outdoor 55–115 °F, indoor wet bulb 50–76 °F).")
            elif t == "none":
                warnings.append("The charging table has a dash here: do not charge by superheat in these "
                                "conditions; use the manufacturer's weigh-in or another method.")
            else:
                target_f = float(round(t))  # the table is in whole degrees, and so is the target compared
                if sh is not None:
                    advice = c.superheat_advice(sh, target_f, tol_f)
    elif sc is not None:
        if target_subcooling is None:
            warnings.append("A TXV/EEV system is charged by subcooling: give the target_subcooling on the nameplate.")
        else:
            advice = c.subcool_advice(sc, c.delta_to_f(target_subcooling, u), tol_f)

    hold = None
    sh_off, sc_off = sh is not None and sh < -1, sc is not None and sc < -1
    if sh_off or sc_off:
        which = "Superheat and subcooling" if sh_off and sc_off else "Superheat" if sh_off else "Subcooling"
        hold = (f"{which} under zero means a reading is off. Check the refrigerant chosen, that the hoses aren't "
                "swapped and the clamp on the line.")
    elif metering == "txv" and sh is not None:
        rng = c.txv_superheat_range(sh)
        if rng == "low":
            hold = ("Superheat under 4 °F at the outdoor unit: liquid can reach the compressor. Check indoor airflow "
                    "(filter, blower, dirty coil) and the TXV bulb before you change the charge.")
        elif rng == "high" and advice != "add_refrigerant":
            hold = ("Superheat over 25 °F at the outdoor unit: the evaporator is starved. With subcooling at or above "
                    "target, look for a restriction (filter drier, kinked line) or a TXV that doesn't open, not the "
                    "charge.")

    split = t_split = None
    rdb, sdb = tf(return_air_dry_bulb), tf(supply_air_dry_bulb)
    if rdb is not None and sdb is not None:
        split = rdb - sdb
        wb = tf(indoor_wet_bulb)
        t_split = c.target_split(rdb, wb) if wb is not None else None
        if t_split is not None and split - t_split > c.SPLIT_OVER_TARGET_MAX_F:
            warnings.append("The air split is more than 5 °F over the target: too little air over the indoor coil "
                            "(Title 24 JA6.1). Fix the airflow first (filter, blower speed, coil, ducts).")
            if hold is None and advice is not None and metering == "piston":
                hold = ("The superheat charging table holds only with airflow close to rated: fix the airflow first, "
                        "then check the charge again.")
    if hold is not None:
        advice = None

    d = lambda x: None if x is None else round(c.delta_from_f(x, u), 1)  # noqa: E731
    t = lambda x: None if x is None else round(c.from_f(x, u), 1)  # noqa: E731
    basis = "Gauge pressure at sea level." if alt_ft == 0 else \
        f"Gauge pressure at {altitude:g} {altitude_unit} (local air {atm:.2f} psia)."
    return ChargeCheck(
        refrigerant=r.id, safety_class=r.safety, has_glide=r.has_glide, metering=metering,
        temp_unit="°F" if u == "F" else "°C",
        suction_saturation_temp=t(s_sat), superheat=d(sh), liquid_saturation_temp=t(l_sat), subcooling=d(sc),
        target_superheat=d(target_f), target_subcooling=target_subcooling if metering == "txv" else None,
        tolerance=round(c.delta_from_f(tol_f, u), 1), advice=advice, hold=hold,
        air_split=d(split), target_air_split=d(t_split), warnings=warnings, gauge_basis=basis,
        method=("PT: " + _source(r) + "; interpolated in ln(P) against 1/T between 5 °F rows. Piston target: "
                "Bryant/Carrier superheat charging table 324476-101 Rev. B. TXV superheat 4–25 °F: California "
                "Title 24 (2022) RA3.2. Air split: Title 24 (2019) JA6.1-1."),
        safety=SAFETY,
        more=app_links("check_charge"),
    )


# ---------------------------------------------------------------- find_target_superheat

class TargetSuperheat(BaseModel):
    status: Literal["value", "do_not_charge_by_superheat", "outside_table"]
    target_superheat: float | None = Field(None, description="At the low-side service port, °F or K")
    target_superheat_exact: float | None = Field(None, description="Bilinear between table cells, before rounding")
    temp_unit: str
    target_air_split: float | None = Field(None, description="Title 24 JA6.1-1, when return_air_dry_bulb is given")
    note: str
    source: str
    more: AppLinks


@server.tool(title="Target superheat for a fixed-orifice (piston) system", annotations=_ro("Target superheat for a fixed-orifice (piston) system"))
def find_target_superheat(
    indoor_wet_bulb: float = Field(ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                   description="Wet bulb of the return air entering the indoor coil"),
    outdoor_dry_bulb: float = Field(ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                    description="Dry bulb of the outdoor air entering the condenser"),
    return_air_dry_bulb: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                              description="Optional: also gives the target temperature split"),
    temp_unit: TempUnit = "F",
) -> TargetSuperheat:
    """Required (target) superheat for a fixed metering device (piston, orifice, capillary) from the indoor wet bulb
    and the outdoor dry bulb, read from the Bryant/Carrier superheat charging table (document 324476-101 Rev. B,
    outdoor 55–115 °F, indoor wet bulb 50–76 °F) with bilinear interpolation between cells and rounded to whole
    degrees like the table. A dash in the table means do not charge by superheat in those conditions. Optionally the
    target temperature split (return − supply air) from California Title 24 Joint Appendix JA6.1, Table JA6.1-1."""
    u = temp_unit
    wb, odb = c.to_f(indoor_wet_bulb, u), c.to_f(outdoor_dry_bulb, u)
    t = c.target_superheat(odb, wb)
    split = None
    if return_air_dry_bulb is not None:
        sp = c.target_split(c.to_f(return_air_dry_bulb, u), wb)
        split = None if sp is None else round(c.delta_from_f(sp, u), 1)
    if t == "out":
        status, note = "outside_table", ("The table covers outdoor 55–115 °F (12.8–46.1 °C) and indoor wet bulb "
                                         "50–76 °F (10–24.4 °C). Use the manufacturer's charging chart or weigh in.")
        val = exact = None
    elif t == "none":
        status, note = "do_not_charge_by_superheat", (
            "The table has a dash here: superheat is too low to charge by at this load. Weigh in the charge or come "
            "back when it is warmer outside or more humid inside.")
        val = exact = None
    else:
        status = "value"
        exact = round(c.delta_from_f(t, u), 2)
        val = round(c.delta_from_f(float(round(t)), u), 1)
        note = ("Superheat above this target means too little refrigerant (add); below it, too much (recover). The "
                "table holds with indoor airflow close to rated. Use the unit's own chart if it has one.")
    return TargetSuperheat(
        status=status, target_superheat=val, target_superheat_exact=exact, temp_unit="°F" if u == "F" else "°C",
        target_air_split=split, note=note,
        source="Bryant/Carrier, Table I – Superheat Charging Table, wiring diagram 563C/563G, 324476-101 Rev. B "
               "(2-04); target split: California Energy Commission, 2019 Joint Appendices, Table JA6.1-1",
        more=app_links("target_superheat"),
    )


# ---------------------------------------------------------------- lookup_refrigerant_pt

class PtPoint(BaseModel):
    refrigerant: str
    safety_class: str
    use: str
    has_glide: bool
    temp_unit: str
    pressure_unit: str
    temperature: float | None = Field(None, description="Saturation temperature asked or found")
    bubble_pressure: float | None = Field(None, description="Saturated liquid (use for subcooling)")
    dew_pressure: float | None = Field(None, description="Saturated vapour (use for superheat)")
    pressure: float | None = Field(None, description="Gauge pressure asked")
    bubble_temperature: float | None = Field(None, description="Bubble point at that pressure (subcooling)")
    dew_temperature: float | None = Field(None, description="Dew point at that pressure (superheat)")
    glide: float | None = Field(None, description="Dew − bubble temperature at that pressure, °F or K")
    chart_range: str
    warnings: list[str]
    source: str
    more: AppLinks


@server.tool(title="Refrigerant PT chart lookup (saturation temperature / pressure)", annotations=_ro("Refrigerant PT chart lookup (saturation temperature / pressure)"))
def lookup_refrigerant_pt(
    refrigerant: str = Field(min_length=1, max_length=30,
                             description="R-410A, R-454B, R-32, R-22, R-134a, R-404A, R-407C, R-407A, R-448A, R-449A, "
                                         "R-452A, R-513A, R-1234yf, R-507A, R-427A, R-408A, R-409A, R-290, R-600a, "
                                         "R-744, R-717 or R-12"),
    temperature: float | None = Field(None, ge=MIN_TEMP, le=MAX_TEMP, allow_inf_nan=False,
                                      description="Saturation temperature → pressure"),
    pressure: float | None = Field(None, ge=MIN_PRESSURE, le=MAX_PRESSURE, allow_inf_nan=False,
                                   description="Gauge pressure → saturation temperature (vacuum negative)"),
    temp_unit: TempUnit = "F",
    pressure_unit: PressureUnit = "psig",
    altitude: float = Field(0, ge=-1500, le=30000, allow_inf_nan=False),
    altitude_unit: Literal["ft", "m"] = "ft",
) -> PtPoint:
    """Refrigerant pressure-temperature (PT chart) lookup for 22 refrigerants: saturation pressure at a temperature,
    or saturation temperature at a gauge pressure, with bubble point (liquid) and dew point (vapour) separately for
    zeotropic blends with temperature glide (R-454B, R-407C, R-448A, R-449A, R-452A, R-513A, R-407A, R-427A, R-409A).
    Data: Arkema Forane PT charts (NIST REFPROP 10), Chemours Opteon YF and the NIST Chemistry WebBook, interpolated
    in ln(P) against 1/T between the printed 5 °F rows. Gauge pressure (psig, bar, kPa, MPa) against sea-level air
    unless an altitude is given."""
    r = _ref(refrigerant)
    if (temperature is None) == (pressure is None):
        raise ToolError("Give either temperature or pressure, not both.")
    u, pu = temp_unit, pressure_unit
    atm = c.local_atm_psia(altitude if altitude_unit == "ft" else altitude / 0.3048)
    warnings: list[str] = []
    out = dict(temperature=None, bubble_pressure=None, dew_pressure=None, pressure=None, bubble_temperature=None,
               dew_temperature=None, glide=None)
    if temperature is not None:
        tf = c.to_f(temperature, u)
        b, d = r.sat_psig(tf, "bubble", atm), r.sat_psig(tf, "dew", atm)
        if b is None and d is None:
            warnings.append("Outside the chart: no value is extrapolated.")
        out.update(temperature=temperature, bubble_pressure=None if b is None else _psig_out(b, pu),
                   dew_pressure=None if d is None else _psig_out(d, pu))
    else:
        psig = c.to_psig(pressure, pu)
        b, d = r.sat_temp_f(psig, "bubble", atm), r.sat_temp_f(psig, "dew", atm)
        if b is None and d is None:
            warnings.append("Outside the chart: no value is extrapolated. Check the refrigerant and the gauge.")
        out.update(pressure=pressure, bubble_temperature=None if b is None else round(c.from_f(b, u), 1),
                   dew_temperature=None if d is None else round(c.from_f(d, u), 1),
                   glide=None if b is None or d is None else round(c.delta_from_f(d - b, u), 1))
    if r.id == "R-744":
        warnings.append("CO2's critical point is 87.8 °F (31 °C): above it there is no saturation (transcritical).")
    lo, hi = r.min_f, r.max_f
    rng = f"{round(c.from_f(lo, u), 1)} to {round(c.from_f(hi, u), 1)} °{u}"
    return PtPoint(refrigerant=r.id, safety_class=r.safety, use=r.use, has_glide=r.has_glide,
                   temp_unit="°" + u, pressure_unit=pu, chart_range=rng, warnings=warnings, source=_source(r),
                   more=app_links("pt_lookup"), **out)


# ---------------------------------------------------------------- calculate_refrigerant_leak_rate

class LeakRate(BaseModel):
    leak_rate_percent_per_year: float
    method: str
    formula: str
    covered_by_rule: bool
    coverage: str = Field(description="Why §84.106 does or doesn't reach the appliance")
    threshold_percent: float | None
    over_threshold: bool = Field(description="More than the threshold, not equal to it")
    required_actions: list[str]
    chronic_leak_report: str | None = Field(None, description="§84.106(j): 125 % of the full charge in a year")
    rule: str
    more: AppLinks


COVERAGE_TEXT = {
    "covered": "Covered by 40 CFR 84.106 (HFC or HFC blend, full charge 15 lb or more).",
    "under_15_lb": "Not covered: full charge under 15 lb (§84.106(a)).",
    "residential": "Not covered: residential and light commercial AC and heat pumps are outside §84.106.",
    "ods_only": "Not covered by §84.106: solely an ozone-depleting refrigerant; 40 CFR 82 subpart F applies.",
    "low_gwp": "Not covered: no HFC and GWP not over 53 (§84.106(a)(1)-(2)).",
    "unknown": "Refrigerant not in the list: treated as covered, check whether it contains an HFC.",
}


@server.tool(title="Refrigerant leak rate (EPA 40 CFR 84.106, AIM Act)", annotations=_ro("Refrigerant leak rate (EPA 40 CFR 84.106, AIM Act)"))
def calculate_refrigerant_leak_rate(
    full_charge: float = Field(gt=0, le=1e6, allow_inf_nan=False, description="Full charge of the appliance"),
    refrigerant_added: float = Field(gt=0, le=1e6, allow_inf_nan=False,
                                     description="Annualizing: this addition (all entries for the same leak). "
                                                 "Rolling: everything added in the last 365 days, or since the last "
                                                 "passed follow-up verification test"),
    appliance_type: Literal["commercial_refrigeration", "industrial_process_refrigeration", "comfort_cooling",
                            "refrigerated_transport", "other", "residential_light_commercial_ac"] = Field(
        "commercial_refrigeration"),
    refrigerant: str = Field("R-404A", min_length=1, max_length=30),
    method: Literal["annualizing", "rolling"] = "annualizing",
    days_since_last_addition: int | None = Field(
        None, ge=0, le=100000,
        description="Annualizing only: days since refrigerant was last added; omit for the first addition since "
                    "January 1, 2026 (365 days are used)"),
    weight_unit: Literal["lb", "kg", "oz"] = "lb",
    repair_needs_industrial_shutdown: bool = Field(False, description="120 days to repair instead of 30"),
    added_this_calendar_year: float | None = Field(None, ge=0, le=1e6, allow_inf_nan=False,
                                                   description="Optional, for the 125 % chronic-leak report"),
) -> LeakRate:
    """Leak rate of a refrigeration or AC appliance under the US EPA HFC leak repair rule, 40 CFR 84 subpart C
    (§84.102 and §84.106, AIM Act technology transitions, in force from January 1, 2026): annualizing method
    (added ÷ full charge × 365 ÷ days since the last addition, 365 at most) or rolling average method (added in the
    last 365 days ÷ full charge). Compared with the leak rate thresholds: 20 % commercial refrigeration, 30 %
    industrial process refrigeration, 10 % comfort cooling and other appliances, for 15 lb or more of an HFC. Gives
    the repair, verification test and retrofit-plan deadlines and inspections that follow an exceedance."""
    g = {"lb": 1.0, "kg": 1 / 0.45359237, "oz": 1 / 16}[weight_unit]
    full_lb, added_lb = full_charge * g, refrigerant_added * g
    r = c.resolve(refrigerant)
    rid = r.id if r else refrigerant.strip()
    cov = c.coverage(rid, appliance_type, full_lb)
    threshold = c.THRESHOLDS[appliance_type] if cov in ("covered", "unknown") else None

    def w(x):
        s = f"{x / g:.2f}".rstrip("0").rstrip(".")
        return f"{s} {weight_unit}"

    if method == "annualizing":
        rate, days = c.leak_rate_annualizing(added_lb, full_lb, days_since_last_addition)
        formula = f"({w(added_lb)} added ÷ {w(full_lb)} full charge) × (365 ÷ {days} days) × 100 = {rate:.1f}%"
    else:
        if days_since_last_addition is not None:
            raise ToolError("days_since_last_addition is for the annualizing method; the rolling method sums what "
                            "was added over the last 365 days.")
        rate = c.leak_rate_rolling(added_lb, full_lb)
        formula = f"({w(added_lb)} added in the last 365 days ÷ {w(full_lb)} full charge) × 100 = {rate:.1f}%"
    over = threshold is not None and rate > threshold + 1e-9
    actions: list[str] = []
    if over:
        repair = c.REPAIR_DAYS_SHUTDOWN if repair_needs_industrial_shutdown else c.REPAIR_DAYS
        actions = [
            f"Identify and repair the leaks within {repair} days of the refrigerant addition that showed the rate "
            "(§84.106(d)).",
            f"Initial verification test within those {repair} days, before refrigerant goes back in; follow-up "
            f"verification test within {c.FOLLOW_UP_DAYS} days after it or after normal operation resumes "
            "(§84.106(e)).",
            f"If the repair isn't made or fails: a retrofit or retirement plan within {c.PLAN_DAYS} days, carried out "
            "within 12 months (§84.106(h)).",
            ("Leak inspections quarterly until four quarters show no exceedance (§84.106(g)(1))."
             if full_lb >= c.QUARTERLY_FROM_LB and appliance_type in ("commercial_refrigeration",
                                                                      "industrial_process_refrigeration")
             else "A leak inspection every year until a year shows no exceedance (§84.106(g)(1))."),
            "Keep the records at least three years (§84.106(l)).",
        ]
    chronic = None
    if added_this_calendar_year is not None and cov in ("covered", "unknown"):
        pct = added_this_calendar_year * g / full_lb * 100
        chronic = (f"{pct:.1f}% of the full charge added this calendar year: "
                   + ("125% or more, report to EPA by March 1 of next year (§84.106(j))." if pct >= c.CHRONIC_PERCENT
                      else "under the 125% that needs a report (§84.106(j))."))
    if cov in ("covered", "unknown") and full_lb >= c.DETECTION_FROM_LB and appliance_type in (
            "commercial_refrigeration", "industrial_process_refrigeration"):
        actions.append("1,500 lb or more of commercial or industrial process refrigeration needs automatic leak "
                       "detection (§84.108).")
    return LeakRate(
        leak_rate_percent_per_year=round(rate, 1), method=method, formula=formula,
        covered_by_rule=cov in ("covered", "unknown"), coverage=COVERAGE_TEXT[cov], threshold_percent=threshold,
        over_threshold=over, required_actions=actions, chronic_leak_report=chronic,
        rule=f"40 CFR 84 subpart C, eCFR as of {c.ECFR_AS_OF}: {c.ECFR_URL}. Not legal advice; additions for a new "
             "installation, a retrofit or seasonal variance are not counted (§84.106(b)).",
        more=app_links("leak_rate"),
    )


# Plain-text routes next to /mcp: the OpenAI domain check and a health check for the proxy and uptime monitors.
from starlette.requests import Request
from starlette.responses import PlainTextResponse


@server.custom_route("/.well-known/openai-apps-challenge", methods=["GET"])
async def openai_apps_challenge(request: Request) -> PlainTextResponse:
    token = os.environ.get("OPENAI_APPS_CHALLENGE", "").strip()
    return PlainTextResponse(token, status_code=200 if token else 404)


@server.custom_route("/health", methods=["GET"])
async def health(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def build_app():
    """PUBLIC_HOST (e.g. mcp.zhukovskyi.space) is the Host the proxy passes; other hosts are refused (DNS rebinding
    protection). Without it only localhost works."""
    from mcp.server.transport_security import TransportSecuritySettings

    port = os.environ.get("PORT", "8000")
    hosts = ["127.0.0.1", f"127.0.0.1:{port}", "localhost", f"localhost:{port}"]
    origins = ["https://chatgpt.com", "https://chat.openai.com", "https://platform.openai.com", "https://claude.ai"]
    origins += [o.strip() for o in os.environ.get("EXTRA_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    public = os.environ.get("PUBLIC_HOST", "").strip()
    if public:
        hosts.append(public)
        origins.append(f"https://{public}")
    security = TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)
    app = server.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                                     host=os.environ.get("HOST", "127.0.0.1"),
                                     streamable_http_path=os.environ.get("MCP_PATH", "/mcp"))
    return NoStreamOnGet(app)  # .app is the inner Starlette app; the multi-server host starts its lifespan


class NoStreamOnGet:
    """Stateless JSON server: GET on the MCP path answers 405 at once instead of holding an event stream open."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "GET" and scope["path"].rstrip("/").endswith("/mcp"):
            await PlainTextResponse("MCP endpoint: send JSON-RPC with POST.", status_code=405,
                                    headers={"Allow": "POST"})(scope, receive, send)
            return
        await self.app(scope, receive, send)


def main():
    if "--stdio" in sys.argv:
        server.run("stdio")
    else:
        import uvicorn

        uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                    proxy_headers=True, forwarded_allow_ips="127.0.0.1", access_log=True)
