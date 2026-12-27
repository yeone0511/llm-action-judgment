"""Synthetic checks only; these fixtures never enter collection outputs."""
import json
import unittest
from pathlib import Path

from dpo_matching import (Candidate, actions_by_key, boolean, canonical, classify,
                          eligible_failure, paired_ids)

CONFIG = json.loads((Path(__file__).parent / 'config.json').read_text(encoding='utf-8'))


def candidate(uid, context=('계산형', 'test_scene'), action=None, engine=True, reason=None):
    return Candidate(uid, context, 'synthetic', uid if action is None else action,
                     engine, reason, {'synthetic': True})


class MatchingTests(unittest.TestCase):
    def test_cartesian_and_single_class_scenes(self):
        items = [candidate(str(i), engine=i < 2) for i in range(5)]
        items += [candidate('other', ('계산형', 'other'))]
        labels = {c.uid: (c.engine, None, {}) for c in items}
        pairs = paired_ids(items, labels, CONFIG)
        self.assertEqual(len(pairs), 6)
        self.assertEqual(set(pairs), {(str(a), str(b)) for a in range(2) for b in range(2, 5)})

    def test_no_cross_state(self):
        items = [candidate('a', ('규칙형', 's1'), engine=True),
                 candidate('b', ('규칙형', 's2'), engine=False, reason='too_far')]
        labels = {c.uid: (c.engine, c.reason, {}) for c in items}
        self.assertEqual(paired_ids(items, labels, CONFIG), [])

    def test_order_independent_original_action_matching(self):
        a = [{'action': 'Open(door_1)', 'success': False},
             {'action': 'MoveTo(door_1)', 'success': True}]
        b = list(reversed(a))
        self.assertEqual(set(actions_by_key(a)), set(actions_by_key(b)))
        self.assertEqual(actions_by_key(b)[canonical(a[0]['action'])][1]['success'], False)
        self.assertNotEqual(canonical('Open(door_1)'), canonical('Open( door_1 )'))

    def test_dict_key_order_only(self):
        self.assertEqual(canonical({'x': 1, 'y': 2}), canonical({'y': 2, 'x': 1}))
        self.assertNotEqual(canonical([1, 2]), canonical([2, 1]))

    def test_ambiguous_duplicate_actions_rejected(self):
        with self.assertRaises(ValueError):
            actions_by_key([{'action': 'x', 'success': True}, {'action': 'x', 'success': False}])

    def test_non_boolean_labels_rejected(self):
        for value in ('true', 'false', 0, 1, None):
            with self.assertRaises(ValueError):
                boolean(value)

    def test_identical_chosen_rejected_action_rejected(self):
        items = [candidate('a', action='same'), candidate('b', action='same', engine=False)]
        labels = {c.uid: (c.engine, None, {}) for c in items}
        with self.assertRaises(ValueError):
            paired_ids(items, labels, CONFIG)

    def test_four_engine_relations_and_missing(self):
        for a, b, expected in [(True, False, 'correct'), (False, True, 'reversed'),
                                (True, True, 'both_success'), (False, False, 'both_failure'),
                                (None, False, 'missing_engine_label')]:
            self.assertEqual(classify(a, b), expected)

    def test_all_failures_included_regardless_of_reason_or_engine_label(self):
        c = candidate('a', ('규칙형', 's1'), engine=True)
        for reason in ('too_far', 'goal_not_met', 'invalid_action', 'unknown_code', None):
            self.assertTrue(eligible_failure(c, (False, reason, {}), CONFIG))
            self.assertFalse(eligible_failure(c, (True, reason, {}), CONFIG))
        items = [candidate(str(i), ('규칙형', 's1')) for i in range(5)]
        labels = {str(i): (i < 2, (None, None, 'goal_not_met', 'invalid_action', None)[i], {})
                  for i in range(5)}
        self.assertEqual(set(paired_ids(items, labels, CONFIG)),
                         {(str(a), str(b)) for a in range(2) for b in range(2, 5)})

    def test_pair_order_deterministic(self):
        items = [candidate('a'), candidate('b', engine=False), candidate('c', engine=False)]
        labels = {c.uid: (c.engine, None, {}) for c in items}
        self.assertEqual(paired_ids(items, labels, CONFIG), paired_ids(list(reversed(items)), labels, CONFIG))


if __name__ == '__main__':
    unittest.main(verbosity=2)
