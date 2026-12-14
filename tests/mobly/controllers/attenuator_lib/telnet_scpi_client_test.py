# Copyright 2026 Google Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for mobly.controllers.attenuator_lib.telnet_scpi_client."""

import select
import socket
import threading
import unittest
from unittest import mock

from mobly.controllers import attenuator
from mobly.controllers.attenuator_lib import telnet_scpi_client


class _FakeInstrument:
  """A telnet server on localhost that serves one behavior per connection.

  Each behavior is a function that takes the accepted connection. Whatever the
  client sends on a connection is recorded in `received` once the behavior
  returns.
  """

  def __init__(self, *behaviors):
    self.received = []
    self._behaviors = behaviors
    self._first_accepted = threading.Event()
    self._server = socket.create_server(('localhost', 0))
    self.port = self._server.getsockname()[1]
    self._thread = threading.Thread(target=self._serve, daemon=True)
    self._thread.start()

  def _serve(self):
    for behavior in self._behaviors:
      try:
        conn, _ = self._server.accept()
      except OSError:
        return
      self._first_accepted.set()
      with conn:
        self.received.append(behavior(conn))

  def wait_until_accepted(self, timeout=5.0):
    if not self._first_accepted.wait(timeout):
      raise TimeoutError('Fake instrument did not accept connection in time.')

  def stop_listening(self):
    self._server.close()

  def stop(self):
    self.stop_listening()
    self._thread.join()


def _answer(response, greeting=b''):
  """Sends a greeting, then answers one command with a response."""

  def behavior(conn):
    conn.sendall(greeting)
    received = b''
    # The client may answer telnet negotiation in the greeting before it sends
    # the command, so wait for the end of the command.
    while b'\n' not in received:
      data = conn.recv(1024)
      if not data:
        return received
      received += data
    conn.sendall(response)
    # Collect anything else the client sends until it disconnects.
    while data := conn.recv(1024):
      received += data
    return received

  return behavior


def _hang_up(conn):
  """Closes the connection as soon as a command arrives."""
  return conn.recv(1024)


def _stay_silent(conn):
  """Never answers; returns when the client disconnects."""
  received = b''
  while data := conn.recv(1024):
    received += data
  return received


class TelnetScpiClientTest(unittest.TestCase):

  def _start(self, *behaviors):
    instrument = _FakeInstrument(*behaviors)
    client = telnet_scpi_client.TelnetScpiClient(
        tx_cmd_separator='\r\n', rx_cmd_separator='\r\n'
    )
    client.open('localhost', instrument.port)
    instrument.wait_until_accepted()

    def stop():
      client.close()
      instrument.stop()

    self.addCleanup(stop)
    return instrument, client

  def test_cmd_returns_response(self):
    instrument, client = self._start(_answer(b'MN=RCDAT-6000-90\r\n'))

    self.assertEqual(client.cmd('MN?'), 'MN=RCDAT-6000-90')

    client.close()
    instrument.stop()
    self.assertEqual(instrument.received, [b'MN?\r\n'])

  def test_cmd_strips_separator_from_command(self):
    instrument, client = self._start(_answer(b'1\r\n'))

    client.cmd('CHAN:1:SETATT:10\r\n')

    client.close()
    instrument.stop()
    self.assertEqual(instrument.received, [b'CHAN:1:SETATT:10\r\n'])

  def test_cmd_response_split_across_packets(self):
    def behavior(conn):
      received = conn.recv(1024)
      conn.sendall(b'12')
      conn.sendall(b'.5\r')
      conn.sendall(b'\n')
      return received

    _, client = self._start(behavior)

    self.assertEqual(client.cmd(':ATT?'), '12.5')

  def test_cmd_without_waiting_for_response(self):
    instrument, client = self._start(_stay_silent)

    self.assertIsNone(client.cmd('CHAN:1:SETATT:10', wait_ret=False))

    client.close()
    instrument.stop()
    self.assertEqual(instrument.received, [b'CHAN:1:SETATT:10\r\n'])

  def test_cmd_refuses_telnet_option_negotiation(self):
    # IAC DO ECHO, IAC WILL SUPPRESS-GO-AHEAD, and a subnegotiation.
    greeting = b'\xff\xfd\x01\xff\xfb\x03\xff\xfa\x18\x01\xff\xf0'
    instrument, client = self._start(_answer(b'10.0\r\n', greeting=greeting))

    self.assertEqual(client.cmd(':ATT?'), '10.0')

    client.close()
    instrument.stop()
    # IAC WONT ECHO and IAC DONT SUPPRESS-GO-AHEAD are sent before or after
    # the command, depending on when the greeting arrives.
    (received,) = instrument.received
    self.assertIn(b'\xff\xfc\x01\xff\xfe\x03', received)
    self.assertEqual(
        received.replace(b'\xff\xfc\x01\xff\xfe\x03', b''), b':ATT?\r\n'
    )

  def test_cmd_drops_nul_bytes(self):
    _, client = self._start(_answer(b'\x0010.0\r\x00\n'))

    self.assertEqual(client.cmd(':ATT?'), '10.0')

  def test_cmd_waits_for_prompt(self):
    instrument = _FakeInstrument(_answer(b'10.0\n> ', greeting=b'> '))
    self.addCleanup(instrument.stop)
    client = telnet_scpi_client.TelnetScpiClient(prompt='> ')
    client.open('localhost', instrument.port)
    instrument.wait_until_accepted()
    self.addCleanup(client.close)

    self.assertEqual(client.cmd(':ATT?'), '10.0')

  def test_cmd_reconnects_when_connection_is_closed(self):
    instrument, client = self._start(_hang_up, _answer(b'10.0\r\n'))

    self.assertEqual(client.cmd(':ATT?'), '10.0')

    client.close()
    instrument.stop()
    self.assertEqual(instrument.received, [b':ATT?\r\n', b':ATT?\r\n'])

  @mock.patch.object(telnet_scpi_client, '_RESPONSE_TIMEOUT_SEC', 0.05)
  def test_cmd_reconnects_when_no_response(self):
    instrument, client = self._start(_stay_silent, _answer(b'10.0\r\n'))

    self.assertEqual(client.cmd(':ATT?'), '10.0')

    client.close()
    instrument.stop()
    self.assertEqual(instrument.received, [b':ATT?\r\n', b':ATT?\r\n'])

  @mock.patch.object(telnet_scpi_client, '_RESPONSE_TIMEOUT_SEC', 0.05)
  def test_cmd_raises_when_no_response_after_reconnect(self):
    _, client = self._start(_stay_silent, _stay_silent)

    with self.assertRaisesRegex(
        attenuator.Error, 'Telnet command failed to return valid data'
    ):
      client.cmd(':ATT?')

  @mock.patch.object(telnet_scpi_client, '_RESPONSE_TIMEOUT_SEC', 0.05)
  def test_cmd_error_includes_data_received_before_timeout(self):
    # The response never ends with the separator, so it is not valid.
    _, client = self._start(_answer(b'10.'), _answer(b'10.'))

    with self.assertRaisesRegex(
        attenuator.Error, r"failed to return valid data, received: b'10\.'"
    ):
      client.cmd(':ATT?')

  @mock.patch.object(telnet_scpi_client, '_RESPONSE_TIMEOUT_SEC', 0.05)
  def test_cmd_discards_late_response_to_previous_command(self):
    first_command_failed = threading.Event()

    def answer_first_command_late(conn):
      received = conn.recv(1024)
      first_command_failed.wait()
      conn.sendall(b'late\r\n')
      received += conn.recv(1024)
      conn.sendall(b'20.0\r\n')
      while data := conn.recv(1024):
        received += data
      return received

    instrument, client = self._start(_stay_silent, answer_first_command_late)
    with self.assertRaises(attenuator.Error):
      client.cmd(':ATT?')
    first_command_failed.set()
    # Wait for the late response to arrive before sending the next command.
    self.assertTrue(select.select([client._sock], [], [], 5)[0])

    with self.assertLogs(level='WARNING') as logs:
      response = client.cmd(':ATT2?')

    self.assertEqual(response, '20.0')
    self.assertIn("b'late\\r\\n'", logs.output[0])
    client.close()
    instrument.stop()
    self.assertEqual(
        instrument.received, [b':ATT?\r\n', b':ATT?\r\n:ATT2?\r\n']
    )

  def test_cmd_raises_when_reconnect_fails(self):
    instrument, client = self._start(_hang_up)
    instrument.stop_listening()

    with self.assertRaisesRegex(attenuator.Error, "Command ':ATT\\?' to"):
      client.cmd(':ATT?')

    self.assertFalse(client.is_open)

  def test_cmd_raises_when_not_open(self):
    client = telnet_scpi_client.TelnetScpiClient()

    with self.assertRaisesRegex(attenuator.Error, 'not open'):
      client.cmd(':ATT?')

  def test_cmd_rejects_non_string_command(self):
    client = telnet_scpi_client.TelnetScpiClient()

    with self.assertRaises(TypeError):
      client.cmd(b':ATT?')


if __name__ == '__main__':
  unittest.main()
