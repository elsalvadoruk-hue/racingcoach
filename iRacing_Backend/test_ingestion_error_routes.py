from pathlib import Path
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient
from test_corner_comparison import api
from ibt_reader import IBTFormatError,TelemetryFileBusy
from lmu_telemetry import LmuTelemetryFormatError,LmuTelemetryUnavailable
from telemetry_repository import TelemetryFileChanged


class IngestionErrorRoutes(unittest.TestCase):
    def test_known_reader_failures_are_consistent_across_analysis_and_read_views(self):
        client=TestClient(api.app)
        cases=[(IBTFormatError('잘린 채널 표'),422,False),
               (LmuTelemetryFormatError('GPS Time 축이 올바르지 않습니다.'),422,False),
               (LmuTelemetryUnavailable('LMU reader unavailable'),503,False),
               (TelemetryFileChanged(Path('fixture.ibt')),409,True),
               (TelemetryFileBusy(Path('fixture.ibt')),409,True)]
        for error,status,retryable in cases:
            with self.subTest(error=type(error).__name__), \
                 patch.object(api,'resolve_telemetry_file',return_value=Path('fixture.ibt')), \
                 patch.object(api.repository,'load',side_effect=error):
                for path,body in [('/api/file-laps?filename=fixture.ibt',None),
                                  ('/api/lap-overlay',{'filename':'fixture.ibt','laps':[1]}),
                                  ('/api/comparison-detail',{'filename':'fixture.ibt','target_lap':1,'reference_lap':2,'entry_pct':.1,'exit_pct':.2}),
                                  ('/api/analyze',{'filename':'fixture.ibt','persist_memory':False})]:
                    response=client.get(path) if body is None else client.post(path,json=body)
                    self.assertEqual(response.status_code,status,(path,response.text))
                    self.assertEqual(response.json()['retryable'],retryable)
                    self.assertNotIn('analysis_result',response.json())


if __name__=='__main__':unittest.main()
