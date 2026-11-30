"""报到核验、个人档案与首班开通的办理流程。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from onboarding import (DecisionError, OnboardingService, RuleError,
                        STATUS_LABELS)


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self._directory = TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.workbook = Path(self._directory.name) / 'workbook.json'
        self.service = self.open()

    def open(self):
        return OnboardingService('records', self.workbook)

    def error(self, callback, kind=RuleError):
        with self.assertRaises(kind) as caught:
            callback()
        return str(caught.exception)


class IntakeTests(ServiceCase):
    def test_intake_before_verification_waits_for_identity(self):
        hire, created = self.service.intake('east-5', at=10)
        self.assertTrue(created)
        self.assertEqual(hire.status, 'pending_verification')
        self.assertIsNone(hire.worker)
        station = self.service.workstation('east')
        self.assertEqual([item['id'] for item in station['pending_verification']],
                         [hire.id])
        self.assertEqual(station['waiting'], [])

    def test_verification_attaches_one_profile(self):
        hire, _ = self.service.intake('east-5', at=10)
        result = self.service.identify('visit-3', at=12)
        self.assertEqual(result['worker'], 'worker-16')
        self.assertEqual(result['covered'], [hire.id])
        self.assertEqual(result['vouchers'], ['west-new', 'east-5'])
        self.assertEqual(hire.worker, 'worker-16')
        self.assertEqual(hire.status, 'ready')
        profile = self.service.profile('worker-16')
        self.assertEqual(profile['hires'][0]['id'], hire.id)
        self.assertEqual(profile['claimable'], ['west-new'])

    def test_verification_does_not_open_a_second_profile(self):
        self.service.identify('visit-3', at=10)
        self.service.identify('visit-3', at=11)
        self.assertEqual(list(self.service.workers), ['worker-16'])

    def test_intake_without_proof_keeps_other_unit_closed(self):
        hire, _ = self.service.intake('east-5', at=10)
        self.assertEqual(self.service.lookup('east-5', employer='west'), [])
        self.assertEqual(
            [item['id'] for item in self.service.lookup('east-5', employer='east')],
            [hire.id])

    def test_repeated_intake_returns_same_record(self):
        first, created = self.service.intake('east-5', at=10, proof_id='visit-3')
        again, again_created = self.service.intake('east-5', at=11,
                                                   proof_id='visit-3')
        self.assertTrue(created)
        self.assertFalse(again_created)
        self.assertIs(first, again)
        self.assertEqual(len(self.service.hires), 1)

    def test_repeated_intake_after_progress_returns_progress(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.confirm(hire.id, at=12, worker='worker-16')
        self.service.start(hire.id, at=13, worker='worker-16')
        found = self.service.lookup('east-5', employer='east')
        self.assertEqual(found[0]['status'], 'active')
        self.assertIn('已开通', found[0]['progress'])

    def test_old_number_is_kept_on_record(self):
        hire, _ = self.service.intake('west-new', at=10, proof_id='visit-3',
                                      roster_id='west-a')
        self.assertEqual(hire.requested, 'west-new')
        found = self.service.lookup('west-old', employer='west')
        self.assertEqual([item['id'] for item in found], [hire.id])

    def test_same_name_without_proof_is_left_for_handling(self):
        self.service.identify('visit-3', at=10)
        self.assertEqual(self.service.lookup('east-same-name', employer='east'),
                         [])
        hire, _ = self.service.intake('east-same-name', at=11,
                                      proof_id='visit-other')
        self.assertEqual(hire.worker, 'worker-17')
        self.assertNotIn('east:east-5', self.service.hires)

    def test_double_claim_is_rejected(self):
        self.service.intake('east-same-name', at=10, proof_id='visit-other')
        self.error(lambda: self.service.intake('east-same-name', at=11,
                                               proof_id='visit-3'))


class ReplacementTests(ServiceCase):
    def test_old_number_cannot_open_new_hire(self):
        self.service.identify('visit-3', at=10)
        message = self.error(
            lambda: self.service.intake('west-old', at=11, proof_id='visit-3'))
        self.assertIn('旧号', message)

    def test_old_number_returns_original_record(self):
        hire, _ = self.service.intake('west-new', at=10, proof_id='visit-3',
                                      roster_id='west-a')
        found = self.service.lookup('west-old', employer='west')
        self.assertEqual([item['id'] for item in found], [hire.id])
        again, created = self.service.intake('west-old', at=11,
                                             proof_id='visit-3')
        self.assertFalse(created)
        self.assertIs(again, hire)


class RosterTests(ServiceCase):
    def test_uses_end_of_amendment_chain(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.assertEqual(hire.roster, 'east-b')
        self.assertEqual(hire.shift, (65, 82))

    def test_amend_moves_to_new_window(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3',
                                      roster_id='east-a')
        self.assertEqual(hire.shift, (65, 82))
        hire = self.service.amend(hire.id, 'east-b', at=11)
        self.assertEqual(hire.roster, 'east-b')
        self.assertEqual(hire.shift, (65, 82))

    def test_mismatched_roster_is_rejected(self):
        self.error(lambda: self.service.intake('east-5', at=10,
                                               proof_id='visit-3',
                                               roster_id='west-a'))

    def test_other_unit_cannot_use_voucher(self):
        self.error(lambda: self.service.intake('east-5', at=10,
                                               proof_id='visit-3',
                                               employer='west'))


class ShiftTests(ServiceCase):
    def test_touching_shifts_do_not_conflict(self):
        self.service.intake('east-5', at=10, proof_id='visit-3')
        west, _ = self.service.intake('west-new', at=11, proof_id='visit-3',
                                      roster_id='west-a')
        self.assertEqual(west.status, 'ready')

    def test_second_hire_waits_after_first_confirmation(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=11)
        west, _ = self.service.intake('west-new', at=12, proof_id='visit-3',
                                      roster_id='west-a')
        self.assertEqual(west.status, 'ready')
        self.assertEqual(west.blocked_by, None)
        self.service.confirm(east.id, at=13, worker='worker-16')
        self.assertEqual(west.status, 'waiting')
        self.assertEqual(west.blocked_by, east.id)
        self.assertIn('待排班', self.service.shifts.progress(west))
        self.error(lambda: self.service.confirm(west.id, at=14,
                                                worker='worker-16'))
        self.error(lambda: self.service.start(west.id, at=14,
                                              worker='worker-16'))

    def test_release_lets_waiting_hire_continue(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=11)
        west, _ = self.service.intake('west-new', at=12, proof_id='visit-3',
                                      roster_id='west-a')
        self.service.confirm(east.id, at=13, worker='worker-16')
        self.service.release(east.id, at=14)
        self.assertEqual(west.status, 'ready')
        self.service.confirm(west.id, at=15, worker='worker-16')
        self.service.start(west.id, at=16, worker='worker-16')
        self.assertEqual(west.status, 'active')
        self.assertEqual(east.status, 'released')

    def test_reschedule_lets_waiting_hire_continue(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=11)
        west, _ = self.service.intake('west-new', at=12, proof_id='visit-3',
                                      roster_id='west-a')
        self.service.confirm(east.id, at=13, worker='worker-16')
        self.service.reschedule(west.id, 82, 100, at=14)
        self.assertEqual(west.status, 'ready')
        self.service.confirm(west.id, at=15, worker='worker-16')
        self.assertEqual(west.status, 'confirmed')

    def test_cannot_start_two_offers_in_same_window(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=11)
        west, _ = self.service.intake('west-new', at=12, proof_id='visit-3',
                                      roster_id='west-a')
        self.service.confirm(east.id, at=13, worker='worker-16')
        self.service.start(east.id, at=14, worker='worker-16')
        self.error(lambda: self.service.start(west.id, at=15,
                                              worker='worker-16'))
        self.assertEqual(east.status, 'active')

    def test_start_is_idempotent(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.confirm(hire.id, at=11, worker='worker-16')
        self.service.start(hire.id, at=12, worker='worker-16')
        self.service.start(hire.id, at=13, worker='worker-16')
        self.assertEqual(self.service.hires[hire.id].status, 'active')

    def test_confirm_is_idempotent(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        first = self.service.confirm(hire.id, at=11, worker='worker-16')
        second = self.service.confirm(hire.id, at=12, worker='worker-16')
        self.assertEqual(first.confirm_seq, second.confirm_seq)

    def test_wrong_worker_is_rejected(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.error(lambda: self.service.confirm(hire.id, at=11,
                                                worker='worker-17'))
        self.error(lambda: self.service.start(hire.id, at=11,
                                              worker='worker-17'))

    def test_expired_proof_is_rejected(self):
        self.error(lambda: self.service.intake('east-5', at=30,
                                               proof_id='visit-3'))
        hire, _ = self.service.intake('east-5', at=29, proof_id='visit-3')
        self.assertEqual(hire.worker, 'worker-16')


class WorkstationTests(ServiceCase):
    def test_pending_and_waiting_are_separate(self):
        pending, _ = self.service.intake('east-same-name', at=10)
        east, _ = self.service.intake('east-5', at=11, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=12)
        west, _ = self.service.intake('west-new', at=13, proof_id='visit-3',
                                      roster_id='west-a')
        self.service.confirm(east.id, at=14, worker='worker-16')
        east_station = self.service.workstation('east')
        self.assertEqual([item['id'] for item in east_station['pending_verification']],
                         [pending.id])
        west_station = self.service.workstation('west')
        self.assertEqual([item['id'] for item in west_station['waiting']],
                         [west.id])
        self.assertEqual(west_station['pending_verification'], [])

    def test_other_unit_cannot_see_records(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.assertEqual(self.service.workstation('west')['total'], 0)
        self.service.identify('visit-3', at=11)
        self.assertEqual(self.service.workstation('west')['total'], 0)
        self.assertEqual(
            [item['id'] for item in self.service.lookup('east-5', employer='east')],
            [hire.id])


class DurabilityTests(ServiceCase):
    def test_workbook_keeps_progress_and_history(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        self.service.reschedule(east.id, 50, 70, at=10)
        west, _ = self.service.intake('west-new', at=11, proof_id='visit-3',
                                      roster_id='west-a')
        self.service.confirm(east.id, at=12, worker='worker-16')
        reopened = self.open()
        self.assertEqual(reopened.hires[east.id].status, 'confirmed')
        self.assertEqual(reopened.hires[west.id].status, 'waiting')
        kinds = [event['kind'] for event in reopened.hires[east.id].events]
        self.assertIn('intake', kinds)
        self.assertIn('confirmed', kinds)
        reopened.release(east.id, at=13)
        again = self.open()
        self.assertEqual(again.hires[west.id].status, 'ready')

    def test_each_voucher_keeps_its_own_events(self):
        east, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        west, _ = self.service.intake('west-new', at=11, proof_id='visit-3',
                                      roster_id='west-a')
        self.assertNotEqual(east.events[0]['kind'], None)
        self.assertEqual({item['kind'] for item in west.events},
                         {'intake', 'verified', 'allocated'})
        self.assertEqual({item['kind'] for item in east.events},
                         {'intake', 'verified', 'allocated'})
        self.assertNotEqual(id(east.events), id(west.events))

    def test_offline_resume_creates_no_duplicates(self):
        hire, _ = self.service.intake('east-5', at=10, proof_id='visit-3')
        first = self.open()
        again, created = first.intake('east-5', at=11, proof_id='visit-3')
        self.assertFalse(created)
        self.assertEqual(again.id, hire.id)
        self.assertEqual(len(first.hires), 1)


if __name__ == '__main__':
    unittest.main()
