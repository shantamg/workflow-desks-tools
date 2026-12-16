# Review source
'test run shards'
import unittest
from pathlib import Path

import run
from test_desk import IsolatedCase

MODULES = sorted(p.stem for p in Path(run.__file__).resolve().parent.glob("test_*.py"))


def load(group):
    return sum(run.unit_seconds(unit) for unit in group)


class ShardSplit(IsolatedCase):
    def test_every_unit_lands_in_exactly_one_shard(self):
        expected = sorted(unit for module in MODULES for unit in run.units(module))
        for count in range(1, 9):
            with self.subTest(count=count):
                self.assertEqual(sorted(unit for group in run.shards(MODULES, count) for unit in group), expected)

    def test_split_is_stable_whatever_the_module_order(self):
        first = run.shards(MODULES, 5)
        self.assertEqual(run.shards(list(reversed(MODULES)), 5), first)
        self.assertEqual(run.shards(MODULES, 5), first)

    def test_recorded_times_balance_the_five_ci_shards(self):
        groups = run.shards(MODULES, 5)
        loads = [load(group) for group in groups]
        heaviest_unit = max(run.unit_seconds(unit) for group in groups for unit in group)
        self.assertLessEqual(max(loads) - min(loads), heaviest_unit)
        self.assertLessEqual(max(loads), 1.05 * sum(loads) / len(loads))



        self.assertLess(max(loads) / run.SHARD_JOBS, 10.5 * 60)

    def test_heavy_modules_are_sliced_and_slices_spread(self):
        self.assertGreater(run.seconds("test_reply_link"), run.SLICE_SECONDS)
        slices = run.units("test_reply_link")
        self.assertGreater(len(slices), 1)
        for unit in slices:
            self.assertLessEqual(run.unit_seconds(unit), run.SLICE_SECONDS)
        held = [len(set(slices) & set(group)) for group in run.shards(MODULES, 5)]
        self.assertLessEqual(max(held), -(-len(slices) // 5))

    def test_unknown_module_counts_the_default(self):
        self.assertEqual(run.seconds("test_not_recorded_yet"), run.DEFAULT_SECONDS)
        groups = run.shards(MODULES + ["test_not_recorded_yet"], 5)
        self.assertEqual(sum(group.count("test_not_recorded_yet") for group in groups), 1)

    def test_each_shard_runs_its_heaviest_units_first(self):
        for group in run.shards(MODULES, 5):
            weights = [run.unit_seconds(unit) for unit in group]
            self.assertEqual(weights, sorted(weights, reverse=True))


if __name__ == "__main__":
    unittest.main()
