"""Test layout parameters and analysis file parsing without starting AWR."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from automation.run_chip_simulation_pipeline import load_config
from automation.run_qlro_to_klayout import materialize_qlro_json
from optimization import geometry


class GeometryTests(unittest.TestCase):
    def test_coordinates_and_call_limit(self):
        np.testing.assert_allclose(geometry.geometry_um(geometry.START), [460, 53.15, 255])
        model = geometry.CountCalls(budget=1)
        np.testing.assert_allclose(model(geometry.START), [3.8, 7., -550., 2.6])
        with self.assertRaises(RuntimeError):
            model(geometry.START)
        for invalid in ([0, 1], [0, 0, 1.1], [0, np.nan, 0]):
            with self.assertRaises(ValueError):
                geometry.synthetic(invalid)

    def test_isolated_layout_and_awr_configs(self):
        with TemporaryDirectory() as tmp:
            a = geometry.prepare_candidate([.5, -.25, .1], run_root=tmp)
            b = geometry.prepare_candidate(geometry.START, run_root=tmp)
            self.assertNotEqual(a, b)
            for path, expected in [(a, [465, 52.9, 255.5]), (b, [460, 53.15, 255])]:
                layout = load_config(path / "layout.json")
                config = load_config(path / "awr.json")
                for stage in [layout, config]:
                    self.assertEqual(Path(stage["outputs"]["run_root"]) / stage["run_id"], path)
                source = layout["geometry"]["qlro"]
                params = load_config(materialize_qlro_json(source, path))
                original = load_config(geometry.PARAMETERS)
                for (group, key), value in zip(geometry.FIELDS, expected):
                    self.assertAlmostEqual(params[group][key]["1"], value)
                    original[group][key]["1"] = params[group][key]["1"]
                self.assertEqual(params, original)
                em = config["em_structure"]
                for section in [config["layout"], em["port_source"], em["metal_patch_source"]]:
                    self.assertEqual(Path(section["port_map_json"]), path / "layout/awr_port_map.json")
                self.assertTrue(config["analysis"]["enabled"])
                self.assertLessEqual(config["frequency_sweep"]["start_ghz"], 1.)
                self.assertGreaterEqual(config["frequency_sweep"]["stop_ghz"], 8.)

    def test_analysis_units_and_invalid_data(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "awr_analysis_results.json"
            result = dict(resonator_role="readout", qubit_frequency=3.7, readout_frequency=6.8,
                          chi=-430., Cr=2e-13, readout_mode_ReY=2*np.pi*2e-13*3e6)
            path.write_text(json.dumps(result))
            np.testing.assert_allclose(geometry.read_analysis(path), [3.7, 6.8, -430, 3])
            for bad in [dict(Cr=0.), dict(readout_mode_ReY=-1.), dict(resonator_role="bus"),
                        dict(chi=float("nan"))]:
                path.write_text(json.dumps({**result, **bad}))
                with self.assertRaises(ValueError):
                    geometry.read_analysis(path)


if __name__ == "__main__":
    unittest.main()
