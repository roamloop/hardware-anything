# Both cameras look fresh. Which one is the wrist?

A two-view recording expects a brief dip in brightness on **top**, then **wrist**. In [this synthetic trace](swapped.json), the frames are 10–20 ms old and each has a different content label. The first dip appears on **wrist** and the second on **top**. A frame-age check and both settings of the repository’s duplicate-frame check accept the streams.

## Run offline

From the source checkout, use Python 3.11 or later. The first command runs twelve synthetic cases and exits 0 when all expected outcomes match. The second grades the swapped sample alone and **exits 1**.

```sh
python3 -IB examples/camera_routes/regression.py
python3 -IB examples/camera_routes/check.py < examples/camera_routes/swapped.json
```

```json
{"source":"synthetic","status":"FAIL","reason":"reversed_response_order","observed":["wrist","top"],"may_actuate":false}
```

No device discovery, camera access, media, network, installation or credentials are needed. The example reads synthetic JSON only. Results are about this observation window. They never authorize movement.

| Scenario | Age | Hash | Static | Two-view result |
|---|---|---|---|---|
| Swapped, changing frames | ok | ok | ok | FAIL, opposite order |
| Same content while resting, both cues match | ok | hold | ok | PASS |
| Both views dim together | ok | ok | ok | UNKNOWN |
| No response in either view | ok | hold | ok | UNKNOWN |
| 501 ms old | hold | hold | hold | FAIL |

**Age** checks the interval from each recorded sample to its corresponding check, including future timestamps. **Hash** uses this repository’s `FreshnessMonitor` with the same 500 ms bound. **Static** runs it with `allow_static_scene=True`. Synthetic labels substitute for equal or different payloads. A dash indicates missing data or a standalone copy without the repository monitor. The two-view column uses [check.py](check.py). These checks measure different things. A simple manual comparison of the same signals can also detect the reversal.

## Adapt the fixture

Copy `swapped.json` and edit only the synthetic metadata. To make a passing control, exchange the two observation arrays while leaving the plan unchanged.

- Keep the expected order independent from observations. The plan names the two views once each. Five checks represent baseline, first cue, recovery, second cue and recovery. A recorded plan chosen after seeing the outputs cannot validate the routing.
- `checks_ms` and row timestamps share one monotonic clock. Each check must be more than 500 ms after the preceding one. Each row is `[latest_frame_ms, brightness_0_to_255, content_tag]`. The timestamp should describe the last new frame seen by the reader. A polling timestamp or a dataset frame index can hide a stall. A content tag is an integer equality label within one view. Repeat it for identical content.
- For this fixture a baseline of at least 40 is required. The responding view must drop to at most one third of its baseline. The other view and both recovery samples must stay within 20% of their respective baselines. These illustrative cutoffs require local validation before use with a particular camera.
- Exit 0 indicates both cues matched. Exit 1 means a contradictory clock, stale sample or reversed order. Exit 2 means malformed input. Exit 3 means insufficient evidence, including missing observations, no distinct response or poor recovery. A quiet scene alone cannot distinguish an idle camera from a stuck one.

A reversed response can also mean the cues were applied in the wrong order. Confirm the independent cue log and review the role mapping before trusting a recording. A replay with matching responses and plausible timestamps can pass. A correct response says nothing about mounting pose, exposure time, long-term reliability or later reconnections. This example has no LeRobot integration and makes no hardware performance claim.

## Why test this

- [LeRobot’s camera guide](https://huggingface.co/docs/lerobot/v0.7.1/cameras) warns that identifiers can change after replugging or rebooting. [Its recording guide](https://github.com/huggingface/lerobot/blob/main/docs/source/il_robots.mdx) uses top and wrist views. [Linux V4L2](https://docs.kernel.org/userspace-api/media/v4l/open.html) explains how node numbers are assigned and describes the by-id and by-path alternatives.
- [LeRobot issue #5712](https://github.com/huggingface/lerobot/issues/5712) reports a stopped reader with a connected session. The existing [v0.7.1 read_latest method](https://github.com/huggingface/lerobot/blob/v0.7.1/src/lerobot/cameras/opencv/camera_opencv.py#L530-L558) checks reader state and frame age. [PR #5713](https://github.com/huggingface/lerobot/pull/5713), open when reviewed on 2026-12-27, proposes retry and optional reopen behavior. Its author reports a Linux node change and a separate macOS limitation. Those reports motivate the synthetic tests. The swapped trace is our own construction.
- [This repository’s earlier Linux enumeration](https://github.com/roamloop/hardware-anything/blob/69561d14c5c0567db1d03a4a0e33c64470c179e6/src/hardware_anything/discovery.py#L62-L75) assigned IDs by list position. For `video0, video2, video4`, the last node became `cam:v4l2:2`. Both [CLI](https://github.com/roamloop/hardware-anything/blob/69561d14c5c0567db1d03a4a0e33c64470c179e6/src/hardware_anything/cli.py#L225-L234) and [MCP](https://github.com/roamloop/hardware-anything/blob/69561d14c5c0567db1d03a4a0e33c64470c179e6/src/hardware_anything/mcp_server.py#L115-L122) passed the suffix to the [driver](https://github.com/roamloop/hardware-anything/blob/69561d14c5c0567db1d03a4a0e33c64470c179e6/src/hardware_anything/drivers/camera.py#L79-L88), which would select `video2`. The [mapping test](../../tests/test_v4l2_mapping.py) checks both dispatch paths with a simulated inventory and capture function. The [metadata test](../../tests/test_camera_metadata.py) covers absent samples and invalid timestamps.

After changing from list-based IDs to device numbers, refresh stored Linux camera mappings. Device numbers identify nodes for that inventory only. A numeric node may carry metadata rather than usable images.
