import pathlib
import sys
import tempfile
import types
import unittest
import uuid
from unittest import mock

from test_editor_api import _FakeRequest, _load_editor_api


class WorkerRoutingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = pathlib.Path(temporary.name)
        self.api, _, _ = _load_editor_api(self.output, self.output)
        self.port = 8190
        self.config = (self.port, self.output / "worker")
        self.patch("render_worker_config", return_value=self.config)
        self.patch("own_nodes", side_effect=lambda graph: graph)
        self.patch("ensure_worker_events")
        self.patch("discard_worker_files", new_callable=mock.AsyncMock)

    def patch(self, key, **options):
        patch = mock.patch.object(self.api, key, **options)
        value = patch.start()
        self.addCleanup(patch.stop)
        return value

    def prepare_submission(self, queue_response, submit):
        self.patch("comfy_queue", return_value=({"local"}, set()))
        self.patch("worker_queue", new_callable=mock.AsyncMock, return_value=queue_response)
        self.patch("comfy", new=submit)
        self.stage = mock.patch.object(self.api.render_worker, "stage_graph", return_value=({}, {"token": "stage"}))
        self.stage.start()
        self.addCleanup(self.stage.stop)
        return self.patch("queue_prompt", new_callable=mock.AsyncMock, return_value="primary-id")

    async def test_free_worker_receives_fixed_prompt_id(self):
        async def accept(method, path, payload, port=None):
            self.assertEqual((method, path, port), ("POST", "/prompt", self.port))
            return 200, {"prompt_id": payload["prompt_id"]}
        primary = self.prepare_submission(([], []), accept)
        job = {"quality": "draft"}
        await self.api.queue_batch_render(job, {}, "client")
        self.assertEqual(str(uuid.UUID(job["id"])), job["id"])
        self.assertEqual(job["worker"]["port"], self.port)
        self.assertTrue(job["worker"]["acknowledged"])
        primary.assert_not_called()

    async def test_timeout_leaves_job_on_original_worker(self):
        primary = self.prepare_submission(([], []), mock.AsyncMock(side_effect=TimeoutError()))
        job = {"quality": "draft"}
        await self.api.queue_batch_render(job, {}, "client")
        self.assertFalse(job["worker"]["acknowledged"])
        self.assertEqual(job["id"], self.api.comfy.call_args.args[2]["prompt_id"])
        primary.assert_not_called()
        self.api.discard_worker_files.assert_not_called()

    async def test_validation_refusal_falls_back_to_primary(self):
        primary = self.prepare_submission(([], []), mock.AsyncMock(return_value=(400, {"node_errors": {}})))
        job = {"quality": "final"}
        await self.api.queue_batch_render(job, {}, "client")
        self.assertEqual(job, {"quality": "final", "id": "primary-id"})
        primary.assert_awaited_once()
        self.api.discard_worker_files.assert_awaited_once()

    async def test_offline_worker_still_queues_on_primary(self):
        primary = self.prepare_submission(None, mock.AsyncMock())
        job = {"quality": "draft"}
        await self.api.queue_batch_render(job, {}, "client")
        self.assertEqual(job["id"], "primary-id")
        primary.assert_awaited_once()
        self.api.comfy.assert_not_awaited()

    async def test_worker_cancellation_is_targeted(self):
        pid = str(uuid.uuid4())
        self.patch("worker_queue", new_callable=mock.AsyncMock, return_value=([(0, pid), (1, "unrelated")], []))
        transport = self.patch("comfy", new_callable=mock.AsyncMock, return_value=(200, {}))
        await self.api.cancel_worker_prompts(self.port, [pid])
        self.assertEqual(transport.await_args_list, [
            mock.call("POST", "/queue", {"delete": [pid]}, port=self.port),
            mock.call("POST", "/interrupt", {"prompt_id": pid}, port=self.port),
        ])

    def test_queue_exposes_only_managed_remote_jobs(self):
        pid = str(uuid.uuid4())
        self.patch("_project_pending_lookup", return_value={
            pid: {"id": pid, "worker_port": self.port, "kind": "clip"},
        })
        queue = types.SimpleNamespace(get_current_queue=lambda: ([(1, "local")], []))
        server = types.SimpleNamespace(PromptServer=types.SimpleNamespace(instance=types.SimpleNamespace(prompt_queue=queue)))
        with mock.patch.dict(sys.modules, {"server": server}):
            snapshot = self.api.build_queue_snapshot(([(1, pid)], [(2, "unrelated")]), self.port)
            unavailable = self.api.build_queue_snapshot(None, self.port)
        self.assertEqual([row["id"] for row in snapshot["running"]], ["local", pid])
        self.assertEqual(snapshot["running"][1]["worker_port"], self.port)
        self.assertFalse(snapshot["pending"])
        self.assertEqual(unavailable["pending"][0]["id"], pid)
        self.assertTrue(unavailable["pending"][0]["worker_waiting"])

    async def test_watcher_preserves_offline_jobs_then_attaches_worker_take(self):
        pid = str(uuid.uuid4())
        project = self.api.store.new_project("Two GPUs")
        project["clips"] = [{"id": "clip", "name": "Clip", "takes": [], "active": None}]
        project["pending"] = [{
            "id": pid, "clip": "clip", "take": "take", "seed": 11, "quality": "draft",
            "worker": {"port": self.port, "files": {}, "acknowledged": True, "submitted_at": 0},
        }]
        self.api.write_project("two", project)
        self.api.WATCHING["folders"].add("two")
        self.patch("broadcast")
        self.patch("ensure_watcher")
        worker_state = self.patch("worker_queue", new_callable=mock.AsyncMock, side_effect=[None, ([], [])])
        remote_file = {"filename": "remote.mp4", "subfolder": "stage", "type": "output"}
        local_file = {"filename": "take.mp4", "subfolder": "clips", "type": "output"}
        entry = {"outputs": {"19": {"videos": [remote_file]}}}
        history = self.patch("worker_history", new_callable=mock.AsyncMock, return_value={pid: entry})
        self.patch("probe_file", new_callable=mock.AsyncMock, return_value={"poster": "take.jpg", "frames": 120})
        (self.output / "clips").mkdir()
        queue = types.SimpleNamespace(get_current_queue=lambda: ([], []))
        server = types.SimpleNamespace(PromptServer=types.SimpleNamespace(instance=types.SimpleNamespace(prompt_queue=queue)))
        with mock.patch.dict(sys.modules, {"server": server}), mock.patch.object(
            self.api.render_worker, "collect_media", return_value=local_file
        ) as collect:
            await self.api.watch_once()
            self.assertEqual(self.api.read_project("two")["pending"][0]["id"], pid)
            history.assert_not_called()
            await self.api.watch_once()
            history.assert_awaited_once_with(self.port, pid)
            collect.assert_called_once()
        self.assertEqual(worker_state.await_count, 2)
        updated = self.api.read_project("two")
        self.assertFalse(updated["pending"])
        self.assertEqual(updated["clips"][0]["takes"][0]["file"], "take.mp4")
        self.assertEqual(self.api.QUEUE_HISTORY[0]["worker_port"], self.port)
