"""Dashboard-only user fixture, real offline OCR, and fake-SDK boundaries."""
import asyncio
from dataclasses import replace
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from tire_reader.multi_dash_locator import MultiCarDashLocator, ocr_frame
from tire_reader.pressure_ocr import WindowsPressureOcr, load_image, make_profile
from tire_reader.vehicle_dash import ROOT, VEHICLES, canonical_car, pressure_formats
from tire_reader.pressure_advice import default_floor
from tire_reader.performance import TirePerformance, pressure_only
from tire_reader.color_state import states
from tire_reader.coaching import TireCoaching
from test_tire_advisor import snapshot
import test_tire_screen_reader as reader_tests

CAR = 'lamborghinitemerariogt3'


def fixture():
    return load_image(ROOT / 'samples/gt3_dash/lamborghini_temerario_gt3_race1.png')[0]


class TemerarioLocationTests(unittest.TestCase):
    def test_exact_vehicle_is_independent_from_huracan(self):
        self.assertEqual(canonical_car(CAR), CAR)
        self.assertEqual(canonical_car('lamborghinievogt3'), 'lamborghinievogt3')
        self.assertIsNone(canonical_car('lamborghinitemerario'))
        self.assertNotEqual(VEHICLES[CAR]['image'], VEHICLES['lamborghinievogt3']['image'])

    def test_metric_only_without_guessing_imperial_formats(self):
        self.assertEqual(pressure_formats(CAR, 1), (('bar', 2),))
        for mode in (0, None, True, False, 1., '1', 2):
            self.assertEqual(pressure_formats(CAR, mode), ())
        self.assertEqual(pressure_formats('lamborghinievogt3', 0), (('psi', 2),))

    def test_last_page_character_and_tyres_label_are_required_each_frame(self):
        original = fixture()
        locator = MultiCarDashLocator(CAR)
        self.assertIsNotNone(locator.locate(original)['location'])
        spec = VEHICLES[CAR]
        # RACE1's final character distinguishes its tire layout from another page.
        for box in (*spec['page_glyphs'], spec['anchor']):
            image = original.copy()
            a,b,c,d = box
            image[b:d,a:c] = 25
            self.assertIsNone(locator.locate(image)['location'])
            self.assertIsNone(locator.for_car(CAR).previous_bounds)
            self.assertIsNotNone(locator.locate(original)['location'])

    def test_other_page_token_and_black_scene_do_not_reuse_old_coordinates(self):
        locator = MultiCarDashLocator(CAR)
        self.assertIsNotNone(locator.locate(fixture())['location'])
        image = fixture()
        a,b,c,d = VEHICLES[CAR]['page_glyphs'][-1]
        image[b:d,a:c] = 25
        cv2.putText(image, '2', (a,b+12), cv2.FONT_HERSHEY_SIMPLEX, .4, (140,140,140), 1)
        self.assertIsNone(locator.locate(image)['location'])
        self.assertIsNone(locator.locate(np.zeros_like(image))['location'])

    def test_new_vehicle_cannot_read_old_huracan_or_engine_only_panel(self):
        old,_ = load_image(ROOT / 'samples/gt3_dash'/VEHICLES['lamborghinievogt3']['image'])
        self.assertIsNone(MultiCarDashLocator(CAR).locate(old)['location'])
        image = fixture()
        image[80:190,:210] = 20  # Keep engine values but remove the tire section.
        self.assertIsNone(MultiCarDashLocator(CAR).locate(image)['location'])

    def test_unverified_temperature_and_floor_do_not_enable_new_recommendations(self):
        s = snapshot()
        s = replace(s,car=CAR,session_type='Race',track_wetness_iracing=0,tire_compound_index=0,
                    installed_cold_kpa=dict.fromkeys(s.wheels,159.),
                    wheels={w:replace(v,temp_kind=None,pressure_state=None,temp_state=None)
                            for w,v in s.wheels.items()})
        self.assertIsNone(VEHICLES[CAR]['temperature_kind'])
        self.assertFalse(pressure_only(s))
        self.assertIsNone(TirePerformance()._context_key(s,dict(abs_setting=4,tc_setting=4,brake_bias=50)))
        self.assertEqual(states(fixture(),CAR,VEHICLES[CAR]['pressure'],VEHICLES[CAR]['temperature']), ({},{}))
        coaching = TireCoaching()
        coaching.observe(s,dict(run='test',samples=[]))
        self.assertIsNone(coaching.row['kind'])
        self.assertEqual(len(coaching.row['temps']),0)
        self.assertIsNone(default_floor('iracing',CAR))
        self.assertEqual(default_floor('iracing','lamborghinievogt3'),159.)

    def test_ocr_disagreement_and_single_variant_still_withhold_new_vehicle_values(self):
        for kind,texts in (('pressure',['1.70']*3+['1.90']*3),
                           ('pressure',['1.70']+['']*5),
                           ('temperature',['66']*3+['65']*3),
                           ('temperature',['66']+['']*5)):
            with self.subTest(kind=kind,texts=texts):
                image=np.zeros((40,100,3),np.uint8)
                boxes={'FL':[5,5,80,35]}
                profile=make_profile(image,'','',boxes if kind=='pressure' else {},'bar',2,
                    car_path=CAR,temperature_boxes=boxes if kind=='temperature' else {},
                    temperature_unit='C',automatic_partial=True,pressure_formats=[['bar',2]])
                engine=object.__new__(WindowsPressureOcr)
                engine.language='synthetic';engine.languages=[];engine.max_dimension=2048
                values=iter(texts)
                async def text(_):return next(values)
                engine._text=text
                result=asyncio.run(engine.recognize(image,profile))
                value=result['wheels']['FL']['kpa'] if kind=='pressure' else result['temperatures']['FL']['celsius']
                self.assertIsNone(value,result)


class TemerarioReaderTests(reader_tests.ScreenReaderTests):
    # Inherit and rerun the established reader contracts for the new metric vehicle.
    def setUp(self):
        super().setUp()
        self.context.update(car_path=CAR,DisplayUnits=1)

    def test_no_capture_or_ocr_until_ten_seconds_and_then_every_sample_reads(self):
        for self.now in (0,1,9.999):
            self.assertEqual(self.reader.sample()['status'],'cockpit_warmup')
        self.screens.grab.assert_not_called()
        for self.now in (10,11,12):
            self.assertEqual(self.reader.sample()['status'],'reading')
        self.assertEqual(self.profiles[0]['temperature_unit'],'C')
        self.assertEqual(self.profiles[0]['pressure_formats'],[['bar',2]])

    def test_unknown_temperature_unit_and_unsupported_car(self):
        self.enter()
        for mode in (None,0,True,False,1.,'1',2):
            self.context['DisplayUnits'] = mode
            self.assertEqual(self.reader.sample()['status'],'unit_mode_unverified')
        self.screens.grab.assert_not_called()
        self.ocr.recognize.assert_not_called()
        self.context['car_path']='unsupported'
        self.assertEqual(self.reader.sample()['status'],'unsupported_car')

    def test_unit_changes_during_ocr_discard_all_numeric_values(self):
        for mode in (0,None,True,1.,np.int64(1)):
            with self.subTest(type=type(mode).__name__,value=mode):
                self.context['DisplayUnits']=1
                self.reader.gate.reset()
                self.now+=1
                self.reader.sample()
                self.now+=10
                async def recognize(*_):
                    self.context['DisplayUnits']=mode
                    return dict(wheels={w:dict(kpa=170.) for w in self.boxes},temperatures={})
                self.ocr.recognize.side_effect=recognize
                row=self.reader.sample()
                self.assertEqual(row['status'],'context_changed_during_frame')
                self.assertNotIn('raw_kpa_FL',row)
                self.assertFalse(row['tire_snapshot']['active'])

    @unittest.skipUnless(sys.platform=='win32','Windows OCR')
    def test_metric_dashboard_flows_from_fake_capture_to_live_snapshot_and_display(self):
        from tire_reader.pressure_display import PressureDisplay
        self.frame_patch.stop()
        image=fixture()
        h,w=image.shape[:2]
        self.screens.monitors=[dict(left=0,top=0,width=w,height=h)]*2
        self.screens.grab.side_effect=lambda rect:cv2.cvtColor(image,cv2.COLOR_BGR2BGRA)
        self.reader.locator=MultiCarDashLocator()
        self.reader.ocr=WindowsPressureOcr()
        self.enter()
        row=self.reader.sample()
        self.assertEqual(row['status'],'reading',row)
        display=PressureDisplay()
        display.update(row)
        self.assertEqual(list(display.formatted().values()),['1.70','1.69','1.67','1.66'])
        self.assertEqual(list(display.formatted_temperatures().values()),['66°C','65°C','61°C','60°C'])
        self.assertIsNone(row['temperature_kind'])
        for w in ('FL','FR','RL','RR'):
            self.assertIsNone(row['tire_snapshot']['wheels'][w]['temp_kind'])
        self.context['DisplayUnits']=0
        self.now=11
        invalid=self.reader.sample()
        self.assertEqual(invalid['status'],'unit_mode_unverified')
        self.assertFalse(invalid['tire_snapshot']['active'])
        self.assertFalse(display.update(invalid))
        self.assertEqual(list(display.formatted().values()),['1.70','1.69','1.67','1.66'])


@unittest.skipUnless(sys.platform=='win32','Windows OCR')
class TemerarioActualOcrTests(unittest.TestCase):
    def read(self, image):
        found = MultiCarDashLocator(CAR).locate(image)
        self.assertIsNotNone(found['location'],found)
        frame,p,t = ocr_frame(image,found['location'])
        profile=make_profile(frame,'','',p,'bar',2,car_path=CAR,temperature_boxes=t,
                             temperature_unit='C',temperature_kind=None,automatic_partial=True,
                             pressure_formats=[['bar',2]])
        return asyncio.run(WindowsPressureOcr().recognize(frame,profile))

    def test_fixture_reads_all_eight_numbers_in_the_correct_wheel_order(self):
        result = self.read(fixture())
        for w,p,t in zip(('FL','FR','RL','RR'),(170.,169.,167.,166.),(66.,65.,61.,60.)):
            self.assertAlmostEqual(result['wheels'][w]['kpa'],p,msg=str(result['wheels'][w]))
            self.assertAlmostEqual(result['temperatures'][w]['celsius'],t,msg=str(result['temperatures'][w]))

    def test_transformed_fixture_never_reports_a_wrong_number(self):
        for angle,scale,light in ((1.5,1.2,.6),(-2.,1.,.2)):
            image = fixture()
            matrix = cv2.getRotationMatrix2D((0,0),angle,scale)
            matrix[:,2]+=(100,90)
            scene = np.uint8(cv2.warpAffine(image,matrix,(1000,600))*light)
            result = self.read(scene)
            for w,p,t in zip(('FL','FR','RL','RR'),(170.,169.,167.,166.),(66.,65.,61.,60.)):
                self.assertIn(result['wheels'][w]['kpa'],(None,p),result)
                self.assertIn(result['temperatures'][w]['celsius'],(None,t),result)

    def test_hidden_cells_yield_no_new_number(self):
        image = fixture()
        for key in ('pressure','temperature'):
            for w in ('FL','FR','RL','RR'):
                masked = image.copy()
                a,b,c,d = VEHICLES[CAR][key][w]
                masked[b:d,a:c]=25
                result=self.read(masked)
                value=result['wheels'][w]['kpa'] if key=='pressure' else result['temperatures'][w]['celsius']
                self.assertIsNone(value,result)


if __name__=='__main__':
    unittest.main()
