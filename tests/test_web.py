"""Check the Phase 8 web boundary without an API key or vector database."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from web.app import app


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / "outputs"
        self.client = TestClient(app)

    def test_upload_report_and_registered_files(self):
        seen = {}
        run_id = "a" * 32

        def fake_run(jcl_path, cntl_folder, output_folder):
            seen["jcl"] = jcl_path.read_text(encoding="utf-8")
            seen["cntl"] = (cntl_folder / "WIREEXT.jcl").read_text(encoding="utf-8")
            folder = Path(output_folder) / "DEMO" / run_id
            code_folder = folder / "pyspark"
            code_folder.mkdir(parents=True)
            code_path = code_folder / "STEP010_DFSORT.py"
            code_path.write_text("# generated test code\n", encoding="utf-8")
            spec_path = folder / "migration_spec.md"
            spec_path.write_text("# Migration spec\n", encoding="utf-8")
            result = {
                "run_id": run_id, "job_name": "DEMO", "status": "success",
                "steps": [{"step_name": "STEP010", "business_rule": "Sort records."}],
                "step_statuses": [{"step_name": "STEP010", "utility_type": "DFSORT",
                                   "decode_status": "success", "generation_status": "success",
                                   "validation_status": "PASS"}],
                "errors": [], "warnings": [], "review_steps": [], "review_required": False,
                "validation_results": [{"step_name": "STEP010", "validation_status": "PASS",
                                        "code_path": str(code_path)}],
                "artifacts": {"spec": str(spec_path), "result": str(folder / "result.json")},
                "code_paths": {"STEP010": str(code_path)},
            }
            (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
            return result

        with patch("web.app.OUTPUT_DIR", self.output), \
             patch("web.app.readiness", return_value={"ready": True, "issues": []}), \
             patch("web.app.run_job", side_effect=fake_run):
            response = self.client.post("/api/tasks", files=[
                ("jcl", ("DEMO.jcl", b"//DEMO JOB\n//STEP010 EXEC PGM=SORT\n", "text/plain")),
                ("cntl_files", ("WIREEXT.jcl", b"SORT FIELDS=COPY\n", "text/plain")),
            ])
            self.assertEqual(response.status_code, 202)
            task_id = response.json()["task_id"]
            for _ in range(100):
                task = self.client.get(f"/api/tasks/{task_id}").json()
                if task["state"] == "completed":
                    break
                time.sleep(.02)
            self.assertEqual(task["state"], "completed")
            self.assertEqual(task["run_id"], run_id)
            self.assertIn("//DEMO JOB", seen["jcl"])
            self.assertEqual(seen["cntl"], "SORT FIELDS=COPY\n")

            report = self.client.get(f"/api/runs/{run_id}")
            self.assertEqual(report.status_code, 200)
            body = report.json()
            self.assertEqual(body["artifacts"], ["spec", "result"])
            self.assertEqual(body["code_steps"], ["STEP010"])
            self.assertNotIn("code_path", body["validation_results"][0])
            self.assertNotIn(str(self.output), report.text)
            self.assertEqual(self.client.get(f"/runs/{run_id}/code/STEP010").text,
                             "# generated test code\n")
            download = self.client.get(f"/runs/{run_id}/code/STEP010?download=true")
            self.assertIn("attachment", download.headers["content-disposition"])
            self.assertEqual(self.client.get(f"/runs/{run_id}/artifacts/spec").status_code, 200)
            self.assertEqual(self.client.get(f"/runs/{run_id}/artifacts/unknown").status_code, 404)
            self.assertEqual(self.client.get("/api/runs").json()["runs"][0]["run_id"], run_id)

    def test_upload_validation_and_missing_readiness(self):
        with patch("web.app.readiness", return_value={"ready": False, "issues": ["Missing corpus"]}):
            response = self.client.post("/api/tasks", files={"jcl": ("DEMO.jcl", b"//DEMO JOB\n")})
            self.assertEqual(response.status_code, 503)
        with patch("web.app.readiness", return_value={"ready": True, "issues": []}):
            response = self.client.post("/api/tasks", files={"jcl": ("bad.txt", b"hello")})
            self.assertEqual(response.status_code, 400)
            response = self.client.post("/api/tasks", files={"jcl": ("../bad.jcl", b"hello")})
            self.assertEqual(response.status_code, 400)
            response = self.client.post("/api/tasks", files={"jcl": ("empty.jcl", b"")})
            self.assertEqual(response.status_code, 400)

    def test_old_result_shape_and_outside_artifact(self):
        run_id = "b" * 32
        folder = self.output / "OLD" / run_id
        folder.mkdir(parents=True)
        outside = Path(self.temp.name) / "secret.txt"
        outside.write_text("do not serve", encoding="utf-8")
        result = {
            "run_id": run_id, "job_name": "OLD", "status": "failed",
            "steps": [], "step_statuses": [], "errors": ["Input missing"],
            "artifacts": {"spec": str(outside), "result": str(folder / "result.json")},
            "code_paths": {},
        }
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with patch("web.app.OUTPUT_DIR", self.output):
            body = self.client.get(f"/api/runs/{run_id}").json()
            self.assertIsNone(body["runtime_verified"])
            self.assertEqual(body["artifacts"], ["result"])
            self.assertEqual(self.client.get(f"/runs/{run_id}/artifacts/spec").status_code, 404)
            self.assertEqual(self.client.get(f"/runs/{run_id}/artifacts/result").status_code, 200)
            self.assertEqual(self.client.get("/api/runs/not-a-run").status_code, 404)
            self.assertEqual(self.client.get(f"/api/runs/{run_id.upper()}").status_code, 200)


    def test_recent_runs_merge_index_and_portable_folders_before_limit(self):
        from agent.memory.session_store import save_run
        from web.app import recent_runs

        indexed = {"run_id": "c" * 32, "job_name": "INDEXED", "status": "success",
                   "review_required": True}
        copied = {"run_id": "d" * 32, "job_name": "COPIED", "status": "incomplete"}
        older = {"run_id": "e" * 32, "job_name": "OLDER", "status": "failed"}
        for result in (indexed, copied, older):
            path = self.output / result["job_name"] / result["run_id"] / "result.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(result), encoding="utf-8")
            timestamp = 2100000000 if result is copied else 1000000000
            os.utime(path, (timestamp, timestamp))
        with patch("web.app.OUTPUT_DIR", self.output):
            # Indexing the first new local run must not hide copied history.
            save_run(indexed, self.output / "sessions.db")
            rows = self.client.get("/api/runs").json()["runs"]
            self.assertEqual([row["job_name"] for row in rows],
                             ["COPIED", "INDEXED", "OLDER"])
            self.assertEqual(len({row["run_id"] for row in rows}), 3)
            self.assertTrue(rows[1]["review_required"])
            self.assertEqual(recent_runs(limit=1)[0]["job_name"], "COPIED")

    def test_recent_runs_survive_corrupt_index_and_malformed_neighbors(self):
        run_id = "f" * 32
        path = self.output / "PORTABLE" / run_id / "result.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "run_id": run_id, "job_name": "PORTABLE", "status": "success",
        }), encoding="utf-8")
        (self.output / "sessions.db").write_bytes(b"not a sqlite database")
        broken = self.output / "BROKEN" / ("a" * 32) / "result.json"
        broken.parent.mkdir(parents=True)
        broken.write_text("[]", encoding="utf-8")
        with patch("web.app.OUTPUT_DIR", self.output):
            rows = self.client.get("/api/runs").json()["runs"]
        self.assertEqual([row["run_id"] for row in rows], [run_id])

    def test_recent_run_limit_does_not_replace_index_dates_with_file_mtime(self):
        import sqlite3
        from agent.memory.session_store import save_run
        from web.app import recent_runs

        old_id, new_id = "a" * 32, "b" * 32
        database = self.output / "sessions.db"
        for run_id, job in ((old_id, "OLD"), (new_id, "NEW")):
            result = {"run_id": run_id, "job_name": job, "status": "success"}
            path = self.output / job / run_id / "result.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(result), encoding="utf-8")
            save_run(result, database)
            os.utime(path, (2100000000, 2100000000))
        connection = sqlite3.connect(database)
        try:
            connection.executemany(
                "UPDATE runs SET completed_at = ? WHERE run_id = ?",
                [("2000-01-01T00:00:00+00:00", old_id),
                 ("2020-01-01T00:00:00+00:00", new_id)],
            )
            connection.commit()
        finally:
            connection.close()
        with patch("web.app.OUTPUT_DIR", self.output):
            rows = recent_runs(limit=1)
        self.assertEqual([row["run_id"] for row in rows], [new_id])
        self.assertEqual(rows[0]["completed_at"], "2020-01-01T00:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
