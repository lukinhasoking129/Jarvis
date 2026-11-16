"""Synthetic fixed-adapter tests: NEVER launch Blender, ffmpeg, models or network."""
import ast
import json
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import creative_tasks as creative


class SceneValidationTests(unittest.TestCase):
    def test_defaults_and_complete_scene(self):
        minimal = creative.validate_scene({"objects": [{"primitive": "cube"}]})
        self.assertEqual(minimal["objects"][0]["scale"], [1, 1, 1])
        self.assertEqual(minimal["preview"], False)
        scene = creative.validate_scene({"objects": [{"primitive": "sphere", "name": "Ball", "material": "Red",
            "location": [1, 2, 3], "rotation": [90, 0, 0], "scale": [1, 2, 1]}],
            "materials": [{"name": "Red", "color": [1, 0, 0, 1]}],
            "lights": [{"type": "POINT", "location": [1, 2, 3]}],
            "camera": {"location": [6, -6, 5], "target": [0, 0, 0]}, "preview": True,
            "resolution": [128, 256]})
        self.assertEqual(scene["materials"][0]["roughness"], 0.5)
        self.assertEqual(scene["lights"][0]["energy"], 800)
        self.assertTrue(scene["preview"])

    def test_rejects_unknown_fields_code_assets_and_extreme_scenes(self):
        cases = [None, {}, {"objects": []}, {"objects": [{"primitive": "mesh"}]},
                 {"objects": [{"primitive": "cube", "script": "print('unsafe')"}]},
                 {"objects": [{"primitive": "cube", "name": "../unsafe"}]},
                 {"objects": [{"primitive": "cube", "material": "absent"}]},
                 {"objects": [{"primitive": "cube", "scale": [0, 1, 1]}]},
                 {"objects": [{"primitive": "cube", "location": [float('nan'), 0, 0]}]},
                 {"objects": [{"primitive": "cube", "rotation": [True, 0, 0]}]},
                 {"objects": [{"primitive": "cube"}] * 17},
                 {"objects": [{"primitive": "cube"}], "preview": 1},
                 {"objects": [{"primitive": "cube"}], "resolution": [64.0, 64]},
                 {"objects": [{"primitive": "cube"}], "resolution": [1024, 64]},
                 {"objects": [{"primitive": "cube"}], "camera": {"location": [0, 0, 0], "target": [0, 0, 0]}},
                 {"objects": [{"primitive": "cube"}], "materials": [{"name": "a", "color": [1, 0, 0, 1]}] * 2},
                 {"objects": [{"primitive": "cube"}], "lights": [{"type": "SUN", "location": [0, 0, 0]}]}]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                creative.validate_scene(case)

    def test_trusted_script_is_constant_parseable_not_user_code(self):
        ast.parse(creative._BLENDER_SCRIPT)
        self.assertNotIn("eval(", creative._BLENDER_SCRIPT)
        self.assertNotIn("exec(", creative._BLENDER_SCRIPT)
        self.assertNotIn("subprocess", creative._BLENDER_SCRIPT)
        self.assertIn('json.loads', creative._BLENDER_SCRIPT)
        self.assertIn('read_factory_settings(use_empty=True)', creative._BLENDER_SCRIPT)

    def test_declarations_budget_and_no_approval_from_model(self):
        declarations = creative.declarations()
        self.assertEqual(len(declarations), 5)
        self.assertLess(len(json.dumps(declarations)), 8000)
        delegate = next(row for row in declarations if row["name"] == "creative_delegate")
        self.assertNotIn("approved", delegate["parameters"]["properties"])
        self.assertFalse(delegate["parameters"]["additionalProperties"])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.blender = self.root / "blender.exe"
        self.blender.write_bytes(b"synthetic; never launched")
        self.ffmpeg = self.root / "ffmpeg.exe"
        self.ffmpeg.write_bytes(b"synthetic; never launched")
        self.output = self.root / "private-jobs"
        self.sink = queue.Queue()
        self.processes = []
        self.started = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.produce = True
        self.output_chunk = b""
        self.exitcode = 0
        self.fail_cleanup = False
        owner = self

        class FakeProcess:
            def __init__(self, recipe, cwd, environment):
                self.recipe, self.cwd, self.environment = recipe, cwd, environment
                self.terminated = self.closed = False
                self.pid = 999
                owner.processes.append(self)
                if owner.produce:
                    names = ["scene.blend"]
                    if recipe.name == "blender_scene":
                        spec = json.loads((cwd / "scene.json").read_text(encoding="utf-8"))
                        if spec["preview"]:
                            names.append("preview.png")
                    else:
                        names = ["result.mp4"]
                    for name in names:
                        (cwd / "artifacts" / name).write_bytes(b"synthetic artifact")
                owner.started.set()
            def read_output(self, limit):
                chunk = owner.output_chunk[:limit]
                owner.output_chunk = owner.output_chunk[len(chunk):]
                return chunk
            def poll(self):
                if owner.block and not owner.release.is_set():
                    return None
                return owner.exitcode
            def terminate(self):
                self.terminated = True
                if owner.fail_cleanup:
                    raise OSError("synthetic tree termination failure")
            def close(self):
                self.closed = True

        self.launch_patch = patch.object(creative, "_WindowsJob", FakeProcess)
        self.launch_patch.start()
        self.addCleanup(self.launch_patch.stop)
        self.service = creative.CreativeTaskService(self.output, events=self.sink,
            blender_executable=self.blender, ffmpeg_executable=self.ffmpeg, timeout_seconds=2)
        self.addCleanup(self.service.close)

    def submit(self, **kwargs):
        return self.service.submit("blender_scene", scene={"objects": [{"primitive": "cube"}]}, approved=True, **kwargs)

    def terminal(self, receipt, timeout=4):
        identifier = receipt["job_id"]
        deadline = time.monotonic() + timeout
        with self.service._condition:
            while True:
                result = self.service.query(identifier)
                if result["status"] in creative.TERMINAL_STATUSES:
                    return result
                left = deadline - time.monotonic()
                if left <= 0:
                    self.fail(f"Synthetic job did not finish: {result}")
                self.service._condition.wait(left)

    def test_detection_status_no_launch_or_output_writes(self):
        self.assertFalse(self.output.exists())
        self.assertEqual(len(self.service.agents()), 2)
        self.assertTrue(all(row["installed"] for row in self.service.agents()))
        self.assertEqual(self.service.status()["jobs"], [])
        self.assertEqual(self.processes, [])
        self.assertIsNone(self.service._thread)

    def test_detection_rejects_shell_missing_relative_wrong_name(self):
        for executable in ("blender.exe", self.root / "absent.exe", self.ffmpeg):
            with self.subTest(executable=executable):
                service = creative.CreativeTaskService(self.output, blender_executable=executable)
                self.addCleanup(service.close)
                self.assertFalse(service.agents()[0]["installed"])
        with patch.object(creative.shutil, "which", return_value=str(self.blender)) as lookup:
            self.assertEqual(creative._detect("blender", None), str(self.blender))
            lookup.assert_called_once_with("blender")

    def test_unapproved_failclosed_before_validation_or_any_write(self):
        for approved in (False, None, 1, "true"):
            result = self.service.submit("blender_scene", scene={"objects": []}, approved=approved)
            self.assertEqual(result["status"], "rejected")
            self.assertIn("approval", result["error"])
        self.assertFalse(self.output.exists())
        self.assertEqual(self.processes, [])

    def test_unsupported_unknown_and_wrong_domain_arguments_no_write(self):
        cases = [dict(capability="remote_agent"), dict(capability="blender_scene", scene={"objects": []}),
                 dict(capability="blender_scene", scene={"objects": [{"primitive": "cube"}]}, video={}),
                 dict(capability="video_edit", video={}, scene={})]
        for args in cases:
            self.assertEqual(self.service.submit(**args, approved=True)["status"], "rejected")
        self.assertFalse(self.output.exists())

    def test_scene_artifact_receipt_events_and_private_recipe(self):
        receipt = self.service.submit("blender_scene", scene={"objects": [{"primitive": "cube"}], "preview": True}, approved=True)
        result = self.terminal(receipt)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(len(result["artifacts"]), 2)
        for artifact in result["artifacts"]:
            path = Path(artifact["path"])
            self.assertTrue(path.is_relative_to(self.output / receipt["job_id"]))
            self.assertGreater(artifact["bytes"], 0)
            self.assertEqual(len(artifact["sha256"]), 64)
        process = self.processes[0]
        self.assertTrue(process.terminated)
        self.assertTrue(process.closed)
        self.assertIn("--disable-autoexec", process.recipe.args)
        self.assertIn("--factory-startup", process.recipe.args)
        self.assertEqual(process.recipe.cpu_percent, 25)
        self.assertEqual(process.recipe.memory_mb, 2048)
        self.assertNotIn("OPENAI_API_KEY", process.environment)
        self.assertEqual(self.sink.get_nowait()[0], "creative_task")
        self.assertEqual(len(self.service.drain_events()), 1)
        self.assertEqual(self.service.drain_events(), [])

    def test_receipts_and_status_are_defensive_copies(self):
        result = self.terminal(self.submit())
        result["artifacts"].clear()
        status = self.service.status()
        status["jobs"].clear()
        self.assertEqual(len(self.service.query(result["job_id"])["artifacts"]), 1)
        self.assertEqual(len(self.service.status()["jobs"]), 1)

    def test_nonzero_exit_and_missing_artifact_not_success(self):
        self.exitcode = 3
        result = self.terminal(self.submit())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])
        self.exitcode, self.produce = 0, False
        result = self.terminal(self.submit())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])

    def test_empty_artifact_refused(self):
        self.block = True
        receipt = self.submit()
        self.assertTrue(self.started.wait(1))
        (self.processes[0].cwd / "artifacts" / "scene.blend").write_bytes(b"")
        self.release.set()
        result = self.terminal(receipt)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])

    def test_running_cancel_requires_host_and_acknowledges_tree(self):
        self.block = True
        receipt = self.submit()
        self.assertTrue(self.started.wait(1))
        self.assertEqual(self.service.cancel(receipt["job_id"])["status"], "rejected")
        self.service.cancel(receipt["job_id"], approved=True)
        result = self.terminal(receipt)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["artifacts"], [])
        self.assertTrue(self.processes[0].terminated)
        self.assertTrue(self.processes[0].closed)

    def test_pending_queue_bound_and_pending_cancel_no_launch(self):
        self.block = True
        first = self.submit()
        self.assertTrue(self.started.wait(1))
        second, third = self.submit(), self.submit()
        self.assertEqual(self.submit()["status"], "rejected")
        self.assertEqual(self.service.status()["pending"], 2)
        self.assertEqual(self.service.cancel(second["job_id"], approved=True)["status"], "cancelled")
        self.service.cancel(third["job_id"], approved=True)
        self.service.cancel(first["job_id"], approved=True)
        self.terminal(first)
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(len(self.service.drain_events()), 3)

    def test_deadline_and_log_limit(self):
        self.block = True
        self.service.timeout_seconds = 0.06
        result = self.terminal(self.submit())
        self.assertEqual(result["status"], "timeout")
        self.assertTrue(self.processes[0].terminated)
        self.block = False
        self.service.timeout_seconds = 2
        self.output_chunk = b"x" * (creative._LOG_BYTES + 1)
        result = self.terminal(self.submit())
        self.assertEqual(result["status"], "failed")
        self.assertLessEqual(Path(result["log_path"]).stat().st_size, creative._LOG_BYTES)

    def test_cleanup_error_disables_future_execution(self):
        self.fail_cleanup = True
        result = self.terminal(self.submit())
        self.assertEqual(result["status"], "failed")
        self.assertTrue(self.service.status()["cleanup_failed"])
        self.assertEqual(self.submit()["status"], "rejected")
        self.assertTrue(self.processes[0].closed)

    def test_queued_job_does_not_start_after_unacknowledged_cleanup(self):
        self.block = True
        self.fail_cleanup = True
        first = self.submit()
        self.assertTrue(self.started.wait(1))
        second = self.submit()
        self.release.set()
        self.assertEqual(self.terminal(first)["status"], "failed")
        result = self.terminal(second)
        self.assertEqual(result["status"], "failed")
        self.assertIn("cleanup", result["error"])
        self.assertEqual(len(self.processes), 1)

    def test_generated_file_limit_is_monitored_before_success(self):
        with patch.object(creative, "_MAX_OUTPUT_BYTES", 1):
            result = self.terminal(self.submit())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])

    def test_output_hardlinks_are_not_delivered(self):
        self.block = True
        receipt = self.submit()
        self.assertTrue(self.started.wait(1))
        artifact = self.processes[0].cwd / "artifacts" / "scene.blend"
        os.link(artifact, self.root / "external-link.blend")
        self.release.set()
        result = self.terminal(receipt)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])

    def test_non_windows_execution_has_no_unconfined_fallback(self):
        with patch.object(creative.os, "name", "posix"):
            result = self.submit()
        self.assertEqual(result["status"], "rejected")
        self.assertIn("Windows", result["error"])
        self.assertEqual(self.processes, [])
        self.assertFalse(self.output.exists())

    def test_retention_bounds_receipts_and_each_job_uses_separate_output(self):
        results = [self.terminal(self.submit()) for _ in range(22)]
        self.assertEqual(len(self.service.status()["jobs"]), 20)
        self.assertEqual(len({row["output_dir"] for row in results}), 22)
        self.assertEqual(self.service.query(results[0]["job_id"])["status"], "not_found")
        self.assertEqual(len(self.service.drain_events()), 22)

    def test_close_cancels_all_and_rejects_submit(self):
        self.block = True
        first = self.submit()
        self.assertTrue(self.started.wait(1))
        second = self.submit()
        self.service.close()
        self.assertEqual(self.service.query(first["job_id"])["status"], "cancelled")
        self.assertEqual(self.service.query(second["job_id"])["status"], "cancelled")
        self.assertEqual(self.submit()["status"], "rejected")
        self.assertFalse(self.service._thread.is_alive())

    def test_execute_tool_blocks_smuggled_approval_commands_and_unknown_ids(self):
        for name, args in (("creative_delegate", {"capability": "blender_scene", "approved": True}),
                           ("creative_query", {"job_id": "../bad"}),
                           ("creative_status", {"command": "unsafe"}), ("shell", {})):
            self.assertEqual(self.service.execute_tool(name, args, approved=True)["status"], "rejected")
        self.assertEqual(self.service.execute_tool("creative_query", {"job_id": "a" * 32})["status"], "not_found")
        self.assertIn("agents", self.service.execute_tool("creative_list_agents", {}))
        self.assertEqual(self.processes, [])

    def media(self, name="clip.mp4"):
        path = self.root / name
        path.write_bytes(b"synthetic media; never parsed")
        return str(path)

    def test_video_validation_rejects_paths_and_operations(self):
        source = self.media()
        invalid = [dict(operation="trim", inputs=["https://example.org/a.mp4"]),
                   dict(operation="trim", inputs=["clip.mp4"]),
                   dict(operation="trim", inputs=[source], duration=61),
                   dict(operation="trim", inputs=[source], start=float("inf")),
                   dict(operation="trim", inputs=[source], filter="unsafe"),
                   dict(operation="concat", inputs=[source]),
                   dict(operation="concat", inputs=[source] * 2, start=1),
                   dict(operation="shell", inputs=[source]),
                   dict(operation="trim", inputs=[self.media("empty.mp4") + ":stream"])]
        (self.root / "zero.mp4").write_bytes(b"")
        invalid.append(dict(operation="trim", inputs=[str(self.root / "zero.mp4")]))
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                creative.validate_video(spec)

    def test_video_trim_uses_snapshot_fixed_filters_no_audio_no_shell(self):
        source = self.media("a'b.mp4")
        result = self.terminal(self.service.submit("video_edit", video={"operation": "trim", "inputs": [source],
            "start": 1.5, "duration": 3}, approved=True))
        self.assertEqual(result["status"], "succeeded", result)
        process = self.processes[0]
        self.assertNotIn(source, process.recipe.args)
        self.assertIn("-nostdin", process.recipe.args)
        self.assertIn("-an", process.recipe.args)
        self.assertIn("-protocol_whitelist", process.recipe.args)
        self.assertEqual(process.recipe.args[process.recipe.args.index("-protocol_whitelist") + 1], "file")
        self.assertIn("libx264", process.recipe.args)
        self.assertEqual(Path(result["artifacts"][0]["path"]).suffix, ".mp4")
        self.assertEqual(result["inputs"][0]["source"], source)
        self.assertEqual((process.cwd / "inputs" / "input_0.mp4").read_bytes(), Path(source).read_bytes())

    def test_video_concat_filter_is_fixed_not_filename_interpolation(self):
        sources = [self.media("one.mp4"), self.media("two.mkv")]
        result = self.terminal(self.service.submit("video_edit", video={"operation": "concat", "inputs": sources}, approved=True))
        self.assertEqual(result["status"], "succeeded", result)
        args = self.processes[0].recipe.args
        filters = args[args.index("-filter_complex") + 1]
        self.assertIn("concat=n=2:v=1:a=0[out]", filters)
        self.assertTrue(all(source not in filters for source in sources))
        self.assertEqual(len(result["inputs"]), 2)
        # Each input contributes an equal bounded segment rather than letting a
        # long first clip consume the entire output duration.
        input_limits = [args[i + 1] for i, arg in enumerate(args) if arg == "-t"]
        self.assertEqual(input_limits, ["15.0", "15.0", "30"])

    def test_snapshots_reject_hardlinked_media(self):
        source = Path(self.media())
        linked = self.root / "linked.mp4"
        os.link(source, linked)
        with self.assertRaises(ValueError):
            creative.validate_video({"operation": "trim", "inputs": [str(source)]})

    def test_input_change_detected_at_snapshot(self):
        source = self.media()
        with patch.object(creative, "_identity", side_effect=[(1,), (2,)]):
            with self.assertRaisesRegex(ValueError, "changed before"):
                self.service._snapshot_input(source, self.root / "snapshot.mp4", threading.Event(), time.monotonic() + 1)


if __name__ == "__main__":
    unittest.main()
