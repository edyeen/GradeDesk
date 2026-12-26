import copy
import unittest

from server.grade_trial import trial_summary, trial_usage


class TrialTests(unittest.TestCase):
    def setUp(self):
        self.run = dict(submission=1, revision=3, results=[
            dict(id='q1', verdict='needs_review'), dict(id='q2', verdict='correct', reviewed=True)])
        self.project = dict(revision=3, questions=[dict(id='q1'), dict(id='q2')],
                            submissions=[dict(batch_id='other')] + [dict(batch_id='a') for _ in range(9)],
                            runs=[self.run, dict(submission=2, revision=3, results=[]),
                                  dict(submission=3, revision=2), dict(submission=4, revision=3, comparison_only=True)])
        subs = self.project['submissions']
        subs[5]['excluded'] = True
        subs[6]['teacher_scored'] = True
        subs[7]['pages'] = [dict(scan_policy='rescan')]
        self.records = [dict(usage={'total_tokens': 100}), dict(model_role='review', usage={'total_tokens': 50},
                                                               fallback_attempt={'usage': {'total_tokens': 10}})]

    def summary(self):
        return trial_summary(self.project, 'a', 1, self.run, mode='precise', records=self.records,
                             meter={}, token_limit=500, fresh=True)

    def test_only_eligible_ungraded_peers_and_current_pending_count(self):
        before = copy.deepcopy(self.project)
        sample = self.summary()
        self.assertEqual(sample['sheet_no'], 1)
        self.assertEqual(sample['pending'], 1)
        self.assertEqual(sample['remaining_sheets'], 4)
        self.assertEqual(sample['estimated_tokens'], 640)
        self.assertEqual(sample['estimated_pending'], 4)
        self.assertEqual(before, self.project)
        for sub in self.project['submissions'][3:]:
            sub['excluded'] = True
        self.assertIsNone(self.summary()['estimated_tokens'])
        self.assertIsNone(self.summary()['estimated_pending'])

    def test_never_use_a_stale_or_unrelated_sample(self):
        for mutate in (
            lambda: self.project.update(revision=4),
            lambda: self.project['submissions'][1].update(batch_id='other'),
            lambda: self.project['submissions'][1].update(excluded=True),
            lambda: self.project['submissions'][1].update(teacher_scored=True),
            lambda: self.run.update(comparison_only=True),
            lambda: self.project['runs'].append(copy.deepcopy(self.run)),
            lambda: self.run['results'][0].update(answer_stale=True),
            lambda: self.run['results'][0].update(region_stale=True),
            lambda: self.project['questions'][0].update(region_version=1),
        ):
            self.setUp()
            mutate()
            self.assertIsNone(self.summary())

    def test_missing_zero_mixed_and_cached_usage_are_never_free(self):
        for tokens in (None, 0, -1, True, '7'):
            self.records = [dict(usage={'total_tokens': tokens})]
            self.assertIsNone(self.summary()['known_tokens'])
            self.assertIsNone(self.summary()['estimated_tokens'])
        for extra in ({}, dict(cached=True, usage={'total_tokens': 0}),
                      dict(usage={'total_tokens': 5}, fallback_attempt={}),
                      dict(usage={'total_tokens': 5}, key_failovers=1)):
            self.records = [dict(usage={'total_tokens': 10}), extra]
            self.assertGreaterEqual(self.summary()['known_tokens'], 10)
            self.assertIsNone(self.summary()['estimated_tokens'])
        self.assertTrue(trial_usage([], {})['incomplete_usage'])
        self.assertTrue(trial_usage([dict(usage={'total_tokens': 5})], dict(calls=2))['incomplete_usage'])
