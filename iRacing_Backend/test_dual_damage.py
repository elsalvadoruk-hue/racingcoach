"""Damage questions must use the repair channels available for the game."""
import unittest
from unittest.mock import Mock

from race_engineer import damage_answer
from voice_coach import VoiceCoach


class DamageAnswerTests(unittest.TestCase):
    def answer(self, context_game, warnings, flags=0, **extra):
        snapshot = dict(engine_warnings=warnings, session_flags=flags, **extra)
        context = dict(connected=True, game=context_game, engineer='race', snapshot=snapshot)
        answer, source = VoiceCoach.answer(Mock(), '차량 손상 있어?', context)
        self.assertEqual(source, 'MEASURED')
        return answer

    def test_lmu_limiter_and_separate_warnings_do_not_measure_repair_status(self):
        for warnings in (0, 0x10):
            for extra in ({}, dict(lmu_parts_detached=True), dict(lmu_overheating=True)):
                with self.subTest(warnings=warnings, extra=extra):
                    answer = self.answer('lmu', warnings, **extra)
                    self.assertIn('확인할 수 없습니다', answer)
                    self.assertNotIn('꺼져', answer)

    def test_iracing_repair_indicators(self):
        self.assertIn('꺼져', self.answer('iracing', 0x10))
        self.assertIn('필수 수리', self.answer('iracing', 0x80))
        self.assertIn('필수 수리', self.answer('iracing', 0, 0x100000))
        self.assertIn('선택 수리 필요 신호가 켜져', self.answer('iracing', 0x100))
        self.assertIn('확인할 수 없습니다', self.answer('iracing', None))

    def test_direct_snapshot_and_context_game(self):
        snapshot = dict(game='lmu', session_flags=0, engine_warnings=0)
        self.assertIn('확인할 수 없습니다', damage_answer(snapshot))
        self.assertIn('확인할 수 없습니다', self.answer('lmu', 0, game='iracing'))
