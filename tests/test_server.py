"""Control values from the HVAC Charge app's own tests (test/charge_test.dart, test/pt_test.dart,
test/pt_cross_check_test.dart, test/leaklog/leak_calc_test.dart), through the MCP client the way ChatGPT or Claude
would call the tools.  Run: python -m unittest discover tests"""
import asyncio
import unittest

from hvac_charge_mcp import core as c

ATM = 14.696


def call(tool, args):
    from mcp import Client

    from hvac_charge_mcp import server

    async def run():
        async with Client(server.server) as client:
            return await client.call_tool(tool, args)

    r = asyncio.run(run())
    return (not r.is_error, r.structured_content if not r.is_error else r.content[0].text)


class Core(unittest.TestCase):
    def test_printed_cells_come_back_exactly(self):
        # pt_test.dart "printed chart cells come back exactly" (Arkema chart, psig).
        R = c.REFRIGERANTS
        for rid, t, phase, psig in [("R-410A", 40, "bubble", 118.8), ("R-22", 120, "bubble", 260.0),
                                    ("R-454B", 40, "dew", 107.0), ("R-454B", 150, "dew", 565.4),
                                    ("R-407C", 45, "dew", 70.7), ("R-448A", 20, "dew", 44.6),
                                    ("R-427A", 150, "bubble", 418.9), ("R-409A", 40, "dew", 34.2)]:
            self.assertAlmostEqual(R[rid].sat_psig(t, phase), psig, places=9, msg=rid)
            self.assertAlmostEqual(R[rid].sat_temp_f(psig, phase), t, places=9, msg=rid)
        # Absolute (psia) tables: Chemours Opteon YF and NIST.
        for rid, t, psia in [("R-1234yf", 40, 53.116), ("R-290", 40, 78.636), ("R-744", 85, 1033.1),
                             ("R-717", 40, 73.295), ("R-12", 40, 51.590)]:
            self.assertAlmostEqual(R[rid].sat_psig(t, "dew"), psia - c.ATM_PSIA, places=9, msg=rid)

    def test_vacuum_cells_and_range(self):
        # pt_test.dart: coloured cells are inches of mercury; outside the printed range there is no answer.
        R = c.REFRIGERANTS
        self.assertAlmostEqual(R["R-22"].sat_psig(-50, "bubble"), -6.1 * c.PSI_PER_INHG, places=9)
        self.assertAlmostEqual(R["R-134a"].sat_temp_f(0, "bubble"), -15, places=9)
        self.assertIsNone(R["R-410A"].sat_psig(151, "bubble"))
        self.assertIsNone(R["R-744"].sat_psig(86, "dew"))
        self.assertIsNone(R["R-513A"].sat_psig(-25, "dew"))
        self.assertEqual(len(c.REFRIGERANTS), 22)
        for r in R.values():
            self.assertEqual(r.bubble.end_f, 85 if r.id == "R-744" else 150, r.id)

    def test_between_rows_matches_chemours_xl41(self):
        # pt_test.dart: the 1 °F Chemours Opteon XL41 (R-454B) table, psia − 14.696, within 0.1 psi.
        r = c.REFRIGERANTS["R-454B"]
        for t, (b, d) in {-33: (14.09, 12.75), 42: (116.35, 111.22), 98: (292.29, 282.54),
                          149: (569.93, 558.42)}.items():
            self.assertAlmostEqual(r.sat_psig(t, "bubble"), b, delta=0.1)
            self.assertAlmostEqual(r.sat_psig(t, "dew"), d, delta=0.1)

    def test_target_superheat_table(self):
        # charge_test.dart: table cells, interpolation, dashes, outside.
        for odb, wb, sh in [(55, 50, 9), (55, 76, 45), (60, 62, 24), (85, 66, 15), (115, 76, 23)]:
            self.assertEqual(c.target_superheat(odb, wb), sh)
        self.assertAlmostEqual(c.target_superheat(87.5, 63), (8 + 11 + 5 + 9) / 4, places=9)
        self.assertEqual(c.target_superheat(95, 60), "none")
        self.assertEqual(c.target_superheat(65, 52), 6)
        self.assertEqual(c.target_superheat(65, 51), "none")
        self.assertEqual(c.target_superheat(50, 62), "out")

    def test_target_split_and_altitude(self):
        # charge_test.dart: Title 24 JA6.1-1 cells and the standard atmosphere.
        self.assertAlmostEqual(c.target_split(75, 63), 18.6, places=9)
        self.assertAlmostEqual(c.target_split(75, 63.5), 18.25, places=9)
        self.assertIsNone(c.target_split(70, 68))
        self.assertAlmostEqual(c.local_atm_psia(5000), 12.228, delta=0.002)


class Tools(unittest.TestCase):
    def test_r410a_superheat(self):
        # charge_test.dart: R-410A at 118.8 psig saturates at 40 °F; a 52 °F line is 12 °F superheat.
        ok, r = call("check_refrigerant_charge", {"refrigerant": "R410A", "suction_pressure": 118.8,
                                                  "suction_line_temp": 52})
        self.assertTrue(ok, r)
        self.assertEqual(r["suction_saturation_temp"], 40.0)
        self.assertEqual(r["superheat"], 12.0)
        self.assertIn("utm_source=mcp", r["more"]["google_play"])

    def test_r454b_dew_and_bubble(self):
        # pt_cross_check_test.dart: Chemours XL41 315.47 psia liquid at 100 °F, 121.68 psia vapor at 40 °F.
        ok, r = call("check_refrigerant_charge", {
            "refrigerant": "R-454B", "suction_pressure": 121.68 - ATM, "suction_line_temp": 50,
            "liquid_pressure": 315.47 - ATM, "liquid_line_temp": 88, "target_subcooling": 12})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["superheat"], 10, delta=0.1)
        self.assertAlmostEqual(r["subcooling"], 12, delta=0.1)
        self.assertEqual(r["advice"], "on_target")

    def test_piston_advice(self):
        # Outdoor 85 °F, indoor wet bulb 66 °F → 15 °F target (table cell); 20 °F actual at ±3 °F → add.
        sat = c.REFRIGERANTS["R-22"].sat_psig(40, "dew")
        ok, r = call("check_refrigerant_charge", {
            "refrigerant": "R-22", "metering": "piston", "suction_pressure": sat, "suction_line_temp": 60,
            "indoor_wet_bulb": 66, "outdoor_dry_bulb": 85})
        self.assertTrue(ok, r)
        self.assertEqual(r["target_superheat"], 15)
        self.assertEqual(r["advice"], "add_refrigerant")

    def test_txv_low_superheat_holds_the_call(self):
        # charge_test.dart: TXV superheat under 4 °F (Title 24 RA3.2) holds any add/recover call.
        ok, r = call("check_refrigerant_charge", {
            "refrigerant": "R-410A", "suction_pressure": 118.8, "suction_line_temp": 42,
            "liquid_pressure": 318.6, "liquid_line_temp": 95, "target_subcooling": 10})
        self.assertTrue(ok, r)
        self.assertEqual(r["subcooling"], 5.0)
        self.assertIsNone(r["advice"])
        self.assertIn("compressor", r["hold"])

    def test_metric_units(self):
        # R-32 bubble 100 °F = 325.7 psig (Arkema) → 37.8 °C; same reading in bar.
        ok, r = call("lookup_refrigerant_pt", {"refrigerant": "R-32", "pressure": 325.7 * 0.0689475729,
                                               "pressure_unit": "bar", "temp_unit": "C"})
        self.assertTrue(ok, r)
        self.assertAlmostEqual(r["bubble_temperature"], 37.8, delta=0.05)

    def test_pt_glide(self):
        ok, r = call("lookup_refrigerant_pt", {"refrigerant": "R-407C", "temperature": 45})
        self.assertTrue(ok, r)
        self.assertEqual(r["bubble_pressure"], 88.8)  # pt_test.dart
        self.assertEqual(r["dew_pressure"], 70.7)
        self.assertTrue(r["has_glide"])

    def test_target_superheat_tool(self):
        ok, r = call("find_target_superheat", {"indoor_wet_bulb": 63, "outdoor_dry_bulb": 87.5})
        self.assertTrue(ok, r)
        self.assertEqual(r["target_superheat_exact"], 8.25)
        self.assertEqual(r["target_superheat"], 8)
        ok, r = call("find_target_superheat", {"indoor_wet_bulb": 60, "outdoor_dry_bulb": 95})
        self.assertEqual(r["status"], "do_not_charge_by_superheat")

    def test_leak_rate_annualizing(self):
        # leak_calc_test.dart: 10 lb into 100 lb, 72 days after the last addition → 50.7 %, over 20 %.
        ok, r = call("calculate_refrigerant_leak_rate", {"full_charge": 100, "refrigerant_added": 10,
                                                         "days_since_last_addition": 72})
        self.assertTrue(ok, r)
        self.assertEqual(r["leak_rate_percent_per_year"], 50.7)
        self.assertTrue(r["over_threshold"])
        self.assertEqual(r["formula"], "(10 lb added ÷ 100 lb full charge) × (365 ÷ 72 days) × 100 = 50.7%")
        # First since 2026: 365 days, 10 %; exactly the threshold (20 %, rolling) is not over it.
        ok, r = call("calculate_refrigerant_leak_rate", {"full_charge": 100, "refrigerant_added": 20,
                                                         "method": "rolling"})
        self.assertEqual(r["leak_rate_percent_per_year"], 20)
        self.assertFalse(r["over_threshold"])

    def test_leak_coverage(self):
        # leak_calc_test.dart: R-22 is ozone-depleting only, 14.9 lb is under the rule.
        ok, r = call("calculate_refrigerant_leak_rate", {"full_charge": 100, "refrigerant_added": 90,
                                                         "refrigerant": "R-22"})
        self.assertTrue(ok, r)
        self.assertFalse(r["covered_by_rule"])
        self.assertFalse(r["over_threshold"])
        ok, r = call("calculate_refrigerant_leak_rate", {"full_charge": 14.9, "refrigerant_added": 5})
        self.assertIn("under 15 lb", r["coverage"])

    def test_limits(self):
        for args in ({"refrigerant": "R-410A", "suction_pressure": float("inf"), "suction_line_temp": 50},
                     {"refrigerant": "R-410A", "suction_pressure": float("nan"), "suction_line_temp": 50},
                     {"refrigerant": "R-410A", "suction_pressure": 1e12, "suction_line_temp": 50},
                     {"refrigerant": "", "suction_pressure": 100},
                     {"refrigerant": "R" * 500, "suction_pressure": 100}):
            ok, _ = call("check_refrigerant_charge", args)
            self.assertFalse(ok, args)
        ok, msg = call("check_refrigerant_charge", {"refrigerant": "R-999"})
        self.assertFalse(ok)
        self.assertIn("Unknown refrigerant", msg)  # the reason reaches the model, not just "Error executing tool"
        ok, msg = call("lookup_refrigerant_pt", {"refrigerant": "R-410A"})
        self.assertFalse(ok)
        self.assertIn("either temperature or pressure", msg)
        ok, _ = call("calculate_refrigerant_leak_rate", {"full_charge": 0, "refrigerant_added": 1})
        self.assertFalse(ok)
        ok, r = call("lookup_refrigerant_pt", {"refrigerant": "R-410A", "pressure": 5000})
        self.assertTrue(ok, r)
        self.assertIsNone(r["bubble_temperature"])  # outside the chart: refused, not extrapolated


if __name__ == "__main__":
    unittest.main()
