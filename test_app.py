"""python -m unittest"""
import socket
import unittest

import app


class Ports(unittest.TestCase):
    def test_blocked(self):
        for p in (-1, 0, 1, 80, 1023, 65536, *app.BROWSER_BLOCKED):
            self.assertFalse(app.port_ok(p), p)
        self.assertTrue(app.port_ok(app.LOCAL_PORT))

    def test_free_port_skips_blocked_busy_and_out_of_range(self):
        for start in (1, 5060, 6665, 10080, 65530, 65536):
            self.assertTrue(app.port_ok(app.free_port(start)), start)
        with socket.create_server(("127.0.0.1", 0)) as s:
            self.assertNotEqual(app.free_port(s.getsockname()[1]), s.getsockname()[1])


if __name__ == "__main__":
    unittest.main()
