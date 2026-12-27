"""Check CLI dispatch with an in-memory transport. No host or socket is used."""

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from hardware_anything import cli


class ScpiDispatch(unittest.TestCase):
    def test_query_flag_cannot_replace_the_subcommand(self):
        for flags, port, query, ok in [
            ([], 5025, "*IDN?", True),
            (["--cmd", "*IDN?", "--port", "5025"], 5025, "*IDN?", True),
            (["--port", "5100", "--cmd", "MEAS:VOLT?"], 5100, "MEAS:VOLT?", False),
        ]:
            with self.subTest(flags=flags):
                reply = {"ok": ok, "source": "synthetic"}
                output = io.StringIO()
                with patch.object(cli, "query_scpi_tcp", return_value=reply) as call:
                    with contextlib.redirect_stdout(output):
                        code = cli.main(["scpi", "fixture.invalid", *flags])
                call.assert_called_once_with("fixture.invalid", port=port, command=query)
                self.assertEqual(code, 0 if ok else 1)
                self.assertEqual(json.loads(output.getvalue()), reply)


if __name__ == "__main__":
    unittest.main()
