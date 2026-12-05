"""Pure detector behavior and input ownership without backend/store imports."""
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import sys
import unittest

import numpy as np
from slip_corner_detection import detect_corners


def braking_grid():
    metres = np.linspace(0., 1000., 2001)
    return dict(distance_pct=metres/1000.,
                speed_kph=180.-80.*np.exp(-((metres-200.)/15.)**2)-70.*np.exp(-((metres-600.)/15.)**2),
                Brake=np.where(((metres >= 170.) & (metres <= 190.))
                               | ((metres >= 570.) & (metres <= 590.)), .7, 0.),
                Throttle=np.ones(len(metres)), SteeringWheelAngle=np.zeros(len(metres)),
                _coverage=np.ones(len(metres), dtype=bool),
                _analysis_coverage=np.ones(len(metres), dtype=bool))


class SlipCornerDetectionTests(unittest.TestCase):
    def test_braking_regions_remain_distinct_normalized_definitions(self):
        result = detect_corners(braking_grid(), 1000.)
        self.assertEqual([r['id'] for r in result], ['C1', 'C2'])
        self.assertEqual([r['source'] for r in result], ['BRAKING_METERS']*2)
        for row, centre in zip(result, (.2, .6)):
            self.assertAlmostEqual(row['entry_pct'], centre-.03)
            self.assertAlmostEqual(row['apex_pct'], centre)
            self.assertAlmostEqual(row['exit_pct'], centre+.025)
        self.assertLess(result[0]['exit_pct'], result[1]['entry_pct'])
        self.assertNotIn('entry', result[0])

    def test_coverage_hole_rejects_region_and_does_not_modify_input(self):
        grid = braking_grid()
        grid['_analysis_coverage'][420:425] = False
        original = deepcopy(grid)
        result = detect_corners(grid, 1000.)
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result[0]['apex_pct'], .6)
        for key in grid:
            np.testing.assert_array_equal(grid[key], original[key], err_msg=key)

    def test_load_only_region_uses_speed_minimum(self):
        grid = braking_grid()
        grid['Brake'][:] = 0.
        grid['SteeringWheelAngle'][340:461] = .1
        result = detect_corners(grid, 1000.)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['source'], 'LOAD_METERS')
        self.assertAlmostEqual(result[0]['apex_pct'], .2)

    def test_missing_speed_and_straight_have_no_corners(self):
        self.assertEqual(detect_corners({'distance_pct': np.linspace(0., 1., 100)}, 1000.), [])
        grid = braking_grid()
        grid['Brake'][:] = 0.
        self.assertEqual(detect_corners(grid, 1000.), [])

    def test_independent_calls_do_not_reuse_another_grids_definitions(self):
        first = braking_grid()
        self.assertEqual(len(detect_corners(first, 1000.)), 2)
        second = deepcopy(first)
        second['Brake'][:] = 0.
        self.assertEqual(detect_corners(second, 1000.), [])
        self.assertEqual(len(detect_corners(first, 1000.)), 2)

    def test_import_does_not_start_backend_or_load_personal_store(self):
        backend = Path(__file__).resolve().parent
        code = 'import sys; from slip_corner_detection import detect_corners; assert "backend_api" not in sys.modules; assert "memory_store" not in sys.modules; assert "corner_definitions" not in sys.modules'
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', code],
                                cwd=backend, capture_output=True, text=True,
                                env=dict(os.environ, PYTHONPATH=str(backend)), timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
