#!/usr/bin/env python3
"""Offline Helm checks for Nova server-group placement in the Rancher template."""

import json
from pathlib import Path
import runpy
import tempfile
import unittest

import yaml

# Reuse the chart copy with synthetic Kubernetes lookups from the naming suite.
harness = runpy.run_path(str(Path(__file__).with_name("validate-cluster-naming.py")))
MASTER = "a1b2c3d4-e5f6-4789-abcd-ef1234567890"
WORKER = "b2c3d4e5-f6a7-4890-bcde-f12345678901"


class ServerGroups(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir=harness["TMP_ROOT"])
        cls.addClassCleanup(tmp.cleanup)
        cls.chart, cls.fixtures = harness["build_harness"](Path(tmp.name))

    def helm(self, mode, master="", worker="", env="stg", extra=()):
        args = ["--set-string", f"cluster.userName=example,cluster.environment={env}",
                "--set-string", f"nodePoolTemplate={mode}"]
        if mode == "MultiPool":
            args += ["--set", "nodePoolCounts.master=3,nodePoolCounts.worker=2"]
        for role, value in (("master", master), ("worker", worker)):
            if value:
                args += ["--set-string", f"cluster.config.openstack.{role}ServerGroupId={value}"]
        return harness["run_helm"](self.chart, self.fixtures, args + list(extra))

    def test_questions(self):
        form = yaml.safe_load((self.chart / "questions.yaml").read_text())
        for role, condition in (("master", None), ("worker", "nodePoolTemplate=MultiPool")):
            key = f"cluster.config.openstack.{role}ServerGroupId"
            question, = [q for q in form["questions"] if q["variable"] == key]
            self.assertEqual(question["type"], "string")
            self.assertEqual(question["default"], "")
            self.assertEqual(question.get("show_if"), condition)
            self.assertFalse(question.get("required"))

    def test_only_placement_changes(self):
        for mode, env in (("SinglePool", "stg"), ("MultiPool", "stg"), ("MultiPool", "prod")):
            with self.subTest(mode=mode, env=env):
                ids = {"master": MASTER}
                if mode == "MultiPool":
                    ids["worker"] = WORKER
                baseline = self.helm(mode, env=env)
                placed = self.helm(mode, MASTER.upper(), ids.get("worker"), env)
                self.assertEqual(baseline.returncode, 0, baseline.stderr)
                self.assertEqual(placed.returncode, 0, placed.stderr)
                docs = [d for d in yaml.safe_load_all(placed.stdout) if d]
                cluster, = [d for d in docs if d["kind"] == "Cluster"]
                pools = cluster["spec"]["rkeConfig"]["machinePools"]
                self.assertEqual([p["name"] for p in pools], list(ids))
                for pool in pools:
                    role = pool["name"]
                    ref = pool["machineConfigRef"]
                    self.assertEqual(ref["name"], f"{env}-example-{role}")
                    config = harness["find"](docs, "OpenstackConfig", ref["name"])
                    self.assertEqual(config.pop("serverGroupId"), ids[role])
                    self.assertNotIn("serverGroupName", config)
                    if mode == "MultiPool":
                        self.assertEqual(pool["quantity"], 3 if role == "master" else 2)
                        self.assertNotIn("floatingipPool", config)
                        self.assertTrue(config["bootFromVolume"])
                self.assertTrue(docs == [d for d in yaml.safe_load_all(baseline.stdout) if d],
                                "only the machine serverGroupId fields should change")

    def test_invalid_placement(self):
        for mode, master, worker, error in (
                ("SinglePool", "", WORKER, "workerServerGroupId"),
                ("MultiPool", MASTER, "", "both"),
                ("MultiPool", "", WORKER, "both"),
                ("MultiPool", MASTER.upper(), MASTER, "distinct"),
                ("MultiPool", " ", WORKER, "masterServerGroupId"),
                ("MultiPool", MASTER, "invalid", "workerServerGroupId"),
                ("SinglePool", "00000000-0000-0000-0000-000000000000", "", "masterServerGroupId")):
            with self.subTest(mode=mode, master=master, worker=worker):
                result = self.helm(mode, master, worker)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)

    def test_pool_order_and_count(self):
        pools = yaml.safe_load((self.chart / "values.yaml").read_text())["nodepools"]
        for invalid in (pools[::-1], pools[:1], pools + [dict(pools[1], name="extra")]):
            with self.subTest(pools=[p["name"] for p in invalid]):
                result = self.helm("MultiPool", MASTER, WORKER,
                                   extra=("--set-json", "nodepools=" + json.dumps(invalid)))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("nodepool", result.stderr)


if __name__ == "__main__":
    unittest.main()
