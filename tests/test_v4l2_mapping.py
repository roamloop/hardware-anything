"""Synthetic Linux device names exercise both dispatch paths without probing a host."""

import contextlib
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hardware_anything import cli, discovery, mcp_server


def inventory(paths):
    fake_os = SimpleNamespace(system=lambda: "Linux")
    fake_glob = SimpleNamespace(glob=lambda pattern: paths)
    with patch.object(discovery, "platform", fake_os), patch.object(discovery, "glob", fake_glob):
        return discovery.discover_cameras()


def sample(device_index, **_):
    return {"ok": True, "synthetic_node": "/dev/video" + device_index}


class CameraMapping(unittest.TestCase):
    def test_sparse_and_two_digit_nodes_round_trip(self):
        for names in [("0", "1"), ("4", "0", "2"), ("2", "10", "1", "0"), ("17",)]:
            paths = ["/dev/video" + n for n in names]
            devices = inventory(paths)
            self.assertCountEqual([d.address for d in devices], paths)
            for d in devices:
                with self.subTest(node=d.address, interface="cli"):
                    output = io.StringIO()
                    with patch.object(cli, "capture_camera_frame", sample), contextlib.redirect_stdout(output):
                        self.assertEqual(cli.main(["sense", d.device_id]), 0)
                    self.assertEqual(json.loads(output.getvalue())["synthetic_node"], d.address)
                with self.subTest(node=d.address, interface="mcp"):
                    params = {"name": "hw_sense", "arguments": {"device_id": d.device_id}}
                    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
                    with patch.object(mcp_server, "capture_camera_frame", sample):
                        result = mcp_server.handle_mcp_request(req, object())["result"]
                    self.assertFalse(result["isError"])
                    self.assertEqual(json.loads(result["content"][0]["text"])["synthetic_node"], d.address)

    def test_only_numeric_video_nodes_get_numeric_ids(self):
        devices = inventory(["/dev/video", "/dev/video4", "/dev/video-port", "/dev/video3.old"])
        self.assertEqual([d.device_id for d in devices], ["cam:v4l2:4"])


if __name__ == "__main__":
    unittest.main()
