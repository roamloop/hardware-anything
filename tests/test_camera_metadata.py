"""No capture or host access. Bytes are short equality labels for synthetic samples."""

import unittest
from hardware_anything.drivers.camera import verify_stream_liveness


class CameraMetadata(unittest.TestCase):
    def test_missing_evidence_cannot_pass(self):
        for frames, reason in [
            ([], "no_frames"),
            ([(b"", 990)], "empty_frame"),
            ([(b"sample", 1001)], "future_timestamp"),
        ]:
            with self.subTest(reason=reason):
                report = verify_stream_liveness(frames, now_ms=1000, allow_static_scene=True)
                self.assertFalse(report["liveness_ok"])
                self.assertFalse(report["may_actuate"])
                self.assertEqual(report["decision"], "hold")
                self.assertEqual(report["reason"], reason)
                if not frames:
                    self.assertEqual(report["frames_checked"], 0)
                    self.assertIsNone(report["connected"])

    def test_static_opt_in_preserves_age_and_clock_checks(self):
        labels = [(b"still", t) for t in (800, 900, 1000)]
        opts = dict(now_ms=1000, max_age_ms=200, allow_static_scene=True)
        self.assertTrue(verify_stream_liveness(labels, **opts)["liveness_ok"])
        self.assertEqual(verify_stream_liveness(labels[::-1], **opts)["reason"], "clock_regression")
        self.assertEqual(verify_stream_liveness([(b"still", 799)], **opts)["reason"],
                         "stale_frame_exceeded_max_age")


if __name__ == "__main__":
    unittest.main()
