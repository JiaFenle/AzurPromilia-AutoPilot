import sys
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(sys.platform == 'win32', 'Windows affinity')
class GameAffinityTests(unittest.TestCase):
    def setUp(self):
        from skibo import game_affinity as module
        self.service = module.GameAffinity(None)
        self.game = Mock(mask=0b111101, exited=False)
        self.game.priority = 32
        self.enterContext(patch.object(module.win32process, 'GetPriorityClass', side_effect=lambda h: h.priority))
        self.set_priority = self.enterContext(patch.object(module.win32process, 'SetPriorityClass',
                                            side_effect=lambda h, value: setattr(h, 'priority', value)))
        self.open_game = self.enterContext(patch.object(module, 'open_game', return_value=self.game))
        self.enterContext(patch.object(module, 'first_core_mask', return_value=0b10001))
        self.enterContext(patch.object(module.win32event, 'WaitForSingleObject',
                                       side_effect=lambda h, _: 0 if h.exited else 258))
        self.enterContext(patch.object(module, 'read_mask', side_effect=lambda h: h.mask))
        self.write = self.enterContext(patch.object(module.win32process, 'SetProcessAffinityMask',
                                       side_effect=lambda h, value: setattr(h, 'mask', value)))

    def test_priority_switch_and_independent_restore(self):
        self.service.sync(False, '高于正常')
        self.assertEqual(self.game.priority, 0x8000)
        self.write.assert_not_called()
        self.service.sync(True, '低')
        self.assertEqual(self.game.priority, 64)
        self.service.sync(True)
        self.assertEqual(self.game.priority, 32)
        self.assertEqual(self.game.mask, 0b101100)
        self.service.sync(False, '高')
        self.assertEqual(self.game.mask, 0b111101)
        self.assertEqual(self.game.priority, 128)
        self.game.priority = 0x4000
        self.service.sync(False)
        self.assertEqual(self.game.priority, 0x4000)

    def test_priority_restart(self):
        new = Mock(priority=64, exited=False)
        self.open_game.side_effect = [self.game, new]
        self.service.sync(False, '正常')
        self.game.exited = True
        self.service.sync(False, '正常')
        self.assertEqual(new.priority, 32)
        self.service.sync(False)
        self.assertEqual(new.priority, 64)

    def test_priority_error_does_not_block_affinity(self):
        self.set_priority.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.service.sync(True, '高于正常')
        self.assertEqual(self.game.mask, 0b101100)
        self.service.sync(False)
        self.assertEqual(self.game.mask, 0b111101)

    def test_default_and_restore_previous_subset(self):
        self.service.sync(False)
        self.open_game.assert_not_called()
        self.service.sync(True)
        self.service.sync(True)
        self.assertEqual(self.game.mask, 0b101100)
        self.write.assert_called_once()
        self.service.sync(False)
        self.assertEqual(self.game.mask, 0b111101)
        self.game.Close.assert_called_once()

    def test_wait_and_restart(self):
        new = Mock(mask=0b111, exited=False)
        self.open_game.side_effect = [None, self.game, new]
        self.service.sync(True)
        self.service.sync(True)
        self.game.exited = True
        self.service.sync(True)
        self.game.Close.assert_called_once()
        self.assertEqual(new.mask, 0b110)
        self.service.sync(False)
        self.assertEqual(new.mask, 0b111)

    def test_external_change(self):
        self.service.sync(True)
        self.game.mask = 4
        self.service.sync(True)
        self.service.sync(False)
        self.assertEqual(self.game.mask, 4)

    def test_no_remaining_cpu(self):
        self.game.mask = 1
        with self.assertRaises(RuntimeError):
            self.service.sync(True)
        self.service.sync(False)
        self.write.assert_not_called()

    def test_permission_error(self):
        self.write.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.service.sync(True)
        self.service.sync(False)
        self.assertEqual(self.game.mask, 0b111101)
        self.game.Close.assert_called_once()
