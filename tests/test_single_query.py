"""Exercise transport selection without an instrument."""
import unittest
from unittest.mock import patch
from hardware_anything.drivers.lan_scpi import query_scpi_tcp

class QueryContract(unittest.TestCase):
    @patch('hardware_anything.drivers.lan_scpi.socket.create_connection')
    def test_headers(self,connect):
        stream=connect.return_value.__enter__.return_value
        stream.recv.return_value=b'fixture\n'
        for header in ['*IDN?',':MEAS:VOLT:DC?','MEAS:VOLT?','sys:channel1?']:
            self.assertEqual(query_scpi_tcp('example.invalid',command=header)['response'],'fixture')
            stream.sendall.assert_called_with((header+'\n').encode('ascii'))
        self.assertEqual(connect.call_count,4)
    @patch('hardware_anything.drivers.lan_scpi.socket.create_connection')
    def test_non_single_header_does_not_connect(self,connect):
        for header in ['','?', 'a b?', 'a?;b?', 'a?\nb?', 'a??']:
            self.assertFalse(query_scpi_tcp('example.invalid',command=header)['ok'])
        connect.assert_not_called()
