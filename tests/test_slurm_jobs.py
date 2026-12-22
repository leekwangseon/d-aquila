"""Checks that need no Slurm. Run with: python -m unittest discover tests"""

import sys
import unittest
from pathlib import Path

from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import slurm_jobs as slurm  # noqa: E402
from backend import user_files  # noqa: E402


def fields(**changes):
    return {
        "name": "job", "partition": "gpu", "cpu": 2, "gpu": 0, "gpu_type": "", "memory": "4G", "time": "01:00:00",
        "nodes": None, "ntasks": None, "array": "", "account": "", "qos": "", "dependency": "", "workdir": "", "output": "",
        "script": "#!/bin/bash\nhostname\n", **changes,
    }


class Values(unittest.TestCase):
    def test_time_limits(self):
        cases = {"30": 30, "10:30": 10.5, "02:00:00": 120, "1-12": 2160, "1-12:30": 2190, "2-00:00:00": 2880}
        for text, minutes in cases.items():
            self.assertEqual(slurm.parse_minutes(text), minutes, text)
        for text in ("0", "UNLIMITED", "-1", "", "1:2:3:4"):
            self.assertIsNone(slurm.parse_minutes(text), text)

    def test_memory(self):
        self.assertEqual(slurm.parse_memory_mb("16G"), 16384)
        self.assertEqual(slurm.parse_memory_mb("512"), 512)
        self.assertEqual(slurm.parse_memory_mb("8gb"), 8192)
        for text in ("0", "1.5G", "all", ""):
            self.assertIsNone(slurm.parse_memory_mb(text), text)

    def test_gpu_counts(self):
        cases = {"gpu:2": 2, "gres/gpu:a100:4": 4, "gpu:a100:4(S:0-1)": 4, "gpu:a100:2,gpu:t4:1": 3, "gpu": 1, "shard:8": 0, "(null)": 0}
        for text, count in cases.items():
            self.assertEqual(slurm.gres_gpus(text), count, text)
        self.assertEqual(slurm.tres_gpus("cpu=4,mem=8G,gres/gpu=2,gres/gpu:rtx=2"), 2)
        self.assertEqual(slurm.tres_gpus("cpu=4,gres/gpu:rtx=3"), 3)

    def test_job_ids(self):
        self.assertEqual(slurm.split_job_id("12"), ("12", "12"))
        self.assertEqual(slurm.split_job_id("12_3"), ("12_3", "12"))
        self.assertEqual(slurm.split_job_id("12_[3-9%2]"), ("12_[3-9]", "12"))
        for text in ("--me", "12;id", "12 13", "", "abc"):
            with self.assertRaises(HTTPException):
                slurm.split_job_id(text)

    def test_job_name_cannot_pose_as_another_field(self):
        line = "JobId=7 JobName=x UserId=root(0) StdOut=/etc/shadow UserId=alice(1000) GroupId=alice(1000) StdOut=/home/alice/a b.out"
        job = slurm.parse_job_fields(line)
        self.assertEqual(job["UserId"], "alice(1000)")
        self.assertEqual(job["StdOut"], "/home/alice/a b.out")

    def test_output_names(self):
        job = {"id": "10_4", "base_id": "10", "raw_id": "14", "name": "train", "user": "alice", "nodelist": "gpu[01-02]"}
        self.assertEqual(slurm.expand_pattern("logs/%x-%A_%a.out", job), "logs/train-10_4.out")
        self.assertEqual(slurm.expand_pattern("%u-%6j-%%.txt", job), "alice-000014-%.txt")

    def test_cut_character_at_the_end(self):
        whole = "가나".encode()
        self.assertEqual(user_files.incomplete_utf8_tail(whole), 0)
        self.assertEqual(user_files.incomplete_utf8_tail(whole[:-1]), 2)
        self.assertEqual(user_files.incomplete_utf8_tail(b"abc"), 0)


class Submissions(unittest.TestCase):
    def total(self, **changes):
        return slurm.plan_submission(fields(**changes))["total"]

    def refused(self, **changes):
        with self.assertRaises(HTTPException) as caught:
            slurm.plan_submission(fields(**changes))
        self.assertEqual(caught.exception.status_code, 400)

    def test_totals_cover_all_nodes_and_tasks(self):
        self.assertEqual(self.total(cpu=4, gpu=2, nodes=3), {"cpu": 12, "gpu": 6, "memory_gb": 12, "hours": 1})
        self.assertEqual(self.total(cpu=4, ntasks=8)["cpu"], 32)

    def test_requests_made_only_in_the_script_are_counted(self):
        cases = [
            ("--gres=gpu:4", "gpu", 4), ("--gres gpu:a100:4", "gpu", 4), ("-G 3", "gpu", 3), ("--gpus-per-node=2 -N 4", "gpu", 8),
            ("--gpus-per-task=1 -n6", "gpu", 6), ("-n 16", "cpu", 32), ("--nodes=2-4 --ntasks-per-node=2", "cpu", 16),
        ]
        for line, name, amount in cases:
            self.assertEqual(self.total(script=f"#!/bin/bash\n# note\n#SBATCH {line} # why\nrun\n")[name], amount, line)

    def test_lines_after_the_first_command_do_not_count(self):
        self.assertEqual(self.total(script="#!/bin/bash\nrun\n#SBATCH --gres=gpu:8\n")["gpu"], 0)

    def test_conflicts_and_bad_values(self):
        self.refused(gpu=1, script="#!/bin/bash\n#SBATCH --gpus=1\n")
        self.refused(script="#!/bin/bash\n#SBATCH --mem-per-cpu=1G\n")
        self.refused(script="#!/bin/bash\n#SBATCH --gpus=many\n")
        self.refused(partition="gpu --uid=root")
        self.refused(array="1-5;id")
        self.refused(name="a\nb")
        self.refused(memory="0")
        self.refused(time="UNLIMITED")

    def test_script_is_made_ready_for_sbatch(self):
        self.assertEqual(slurm.normalize_script("#!/bin/sh\r\nid\r\n"), "#!/bin/sh\nid\n")
        self.assertTrue(slurm.normalize_script("id").startswith("#!/bin/bash -l\nid"))


class Arrays(unittest.TestCase):
    def row(self, job_id, status):
        return {"id": job_id, "base_id": "12", "status": status, "source": "controller", "reason": "", "requeue": True, "stdout": "/home/a/x.out", "stderr": ""}

    def test_array_that_has_not_started(self):
        job = slurm._pick_job([self.row("12_[1-6%2]", "pending")], "12", "12")
        self.assertTrue(job["is_array"])
        self.assertEqual(job["stdout"], "")
        self.assertEqual(slurm.job_actions(job), ["hold", "cancel"])

    def test_array_with_running_tasks(self):
        rows = [self.row("12_[3-6%2]", "pending"), self.row("12_1", "running"), self.row("12_2", "running")]
        job = slurm._pick_job(rows, "12", "12")
        self.assertEqual((job["id"], job["status"], len(job["tasks"])), ("12", "running", 3))
        self.assertEqual(slurm.job_actions(job), ["cancel"])
        self.assertTrue(slurm._pick_job(rows, "12_[3-6%2]", "12")["is_array"])
        self.assertEqual(slurm._pick_job(rows, "12_1", "12")["stdout"], "/home/a/x.out")

    def test_single_job(self):
        job = slurm._pick_job([self.row("12", "running")], "12", "12")
        self.assertNotIn("is_array", job)


if __name__ == "__main__":
    unittest.main()
