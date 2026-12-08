# Copyright 2016 Google Inc.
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
"""Client for instruments that take SCPI commands over a telnet connection.

User code shouldn't need to directly access this class.
"""

import logging
import re
import select
import socket
import time

from mobly.controllers import attenuator

_CONNECT_TIMEOUT_SEC = 10
_PROMPT_TIMEOUT_SEC = 2
_RESPONSE_TIMEOUT_SEC = 5

# Telnet protocol bytes, see RFC 854.
_IAC = b"\xff"
_DONT = b"\xfe"
_DO = b"\xfd"
_WONT = b"\xfc"
_WILL = b"\xfb"
_SB = b"\xfa"
_SE = b"\xf0"


def _ascii_string(uc_string):
  return str(uc_string).encode("ASCII")


class TelnetScpiClient:
  """This is an internal helper class for Telnet+SCPI command-based
  instruments. It should only be used by those implemention control libraries
  and not by any user code directly.
  """

  def __init__(self, tx_cmd_separator="\n", rx_cmd_separator="\n", prompt=""):
    self._sock = None
    # Bytes received but not yet checked for telnet commands.
    self._raw = b""
    # Text received from the instrument but not yet consumed.
    self._text = b""
    self.tx_cmd_separator = tx_cmd_separator
    self.rx_cmd_separator = rx_cmd_separator
    self.prompt = prompt
    self.host = None
    self.port = None

  def open(self, host, port=23):
    self.close()
    self.host = host
    self.port = port
    self._sock = socket.create_connection((host, port), _CONNECT_TIMEOUT_SEC)

  @property
  def is_open(self):
    return bool(self._sock)

  def close(self):
    if self._sock:
      self._sock.close()
      self._sock = None
    self._raw = b""
    self._text = b""

  def cmd(self, cmd_str, wait_ret=True):
    """Sends a command to the instrument.

    If the command fails because the connection is broken or the instrument
    does not answer, reconnects and sends the command one more time.

    Args:
      cmd_str: The command to send, without the command separator.
      wait_ret: Whether to wait for a response.

    Returns:
      The response without separators and prompt, or None if `wait_ret` is
      False.

    Raises:
      attenuator.Error: The connection is not open or the command failed.
    """
    if not isinstance(cmd_str, str):
      raise TypeError("Invalid command string", cmd_str)
    if not self.is_open:
      raise attenuator.Error("Telnet connection not open for commands")

    cmd_str = cmd_str.strip(self.tx_cmd_separator)
    try:
      return self._cmd(cmd_str, wait_ret)
    except (OSError, attenuator.Error) as e:
      logging.warning(
          "Command %r to %s:%s failed, reconnecting: %s",
          cmd_str,
          self.host,
          self.port,
          e,
      )
    try:
      self.open(self.host, self.port)
      return self._cmd(cmd_str, wait_ret)
    except OSError as e:
      raise attenuator.Error(
          f"Command {cmd_str!r} to {self.host}:{self.port} failed: {e}"
      ) from e

  def _cmd(self, cmd_str, wait_ret):
    if self.prompt:
      prompt = re.compile(re.escape(_ascii_string(self.prompt)))
      if self._read_until(prompt, _PROMPT_TIMEOUT_SEC) is None:
        # Whatever arrived instead of the prompt is not part of the response.
        self._text = b""
    else:
      self._discard_pending(cmd_str)
    self._sock.sendall(_ascii_string(cmd_str + self.tx_cmd_separator))
    if wait_ret is False:
      return None

    response = re.compile(_ascii_string(r"\S+" + self.rx_cmd_separator))
    ret_text = self._read_until(response, _RESPONSE_TIMEOUT_SEC)
    if ret_text is None:
      received = self._text
      self._text = b""
      raise attenuator.Error(
          f"Telnet command failed to return valid data, received: {received!r}"
      )

    ret_text = ret_text.decode()
    ret_text = ret_text.strip(
        self.tx_cmd_separator + self.rx_cmd_separator + self.prompt
    )

    return ret_text

  def _discard_pending(self, cmd_str):
    """Drops data that arrived before a command is sent.

    Without a prompt to wait for, data that is already here is the late
    response to an earlier command, and would otherwise be returned as the
    response to this one.

    Args:
      cmd_str: The command about to be sent, for the log message.

    Raises:
      ConnectionError: The instrument closed the connection.
    """
    while select.select([self._sock], [], [], 0)[0]:
      data = self._sock.recv(4096)
      if not data:
        raise ConnectionError("Connection closed by the instrument.")
      self._raw += data
      self._process_raw()
    if self._text:
      logging.warning(
          "Discarding data received from %s:%s before command %r: %r",
          self.host,
          self.port,
          cmd_str,
          self._text,
      )
      self._text = b""

  def _read_until(self, pattern, timeout):
    """Consumes received text through the first match of a pattern.

    Args:
      pattern: Compiled bytes pattern to look for.
      timeout: Seconds to wait for the pattern to show up.

    Returns:
      The text up to and including the match, or None if the pattern did not
      show up in time.

    Raises:
      ConnectionError: The instrument closed the connection.
    """
    deadline = time.monotonic() + timeout
    while True:
      match = pattern.search(self._text)
      if match:
        text = self._text[: match.end()]
        self._text = self._text[match.end() :]
        return text
      remaining = deadline - time.monotonic()
      if (
          remaining <= 0
          or not select.select([self._sock], [], [], remaining)[0]
      ):
        return None
      data = self._sock.recv(4096)
      if not data:
        raise ConnectionError("Connection closed by the instrument.")
      self._raw += data
      self._process_raw()

  def _process_raw(self):
    """Moves text out of the raw bytes and answers telnet commands.

    Every option the instrument tries to negotiate is refused. A command that
    is only partially received stays in the raw bytes until the rest arrives.
    """
    while self._raw:
      text, iac, rest = self._raw.partition(_IAC)
      # NUL and XON carry no data in a telnet stream.
      self._text += text.replace(b"\x00", b"").replace(b"\x11", b"")
      if not iac:
        self._raw = b""
        return
      self._raw = iac + rest
      command = rest[:1]
      if not command:
        return
      if command in (_DO, _DONT, _WILL, _WONT):
        option = rest[1:2]
        if not option:
          return
        refusal = _WONT if command in (_DO, _DONT) else _DONT
        self._sock.sendall(_IAC + refusal + option)
        self._raw = rest[2:]
      elif command == _SB:
        _, end, rest = rest.partition(_IAC + _SE)
        if not end:
          return
        self._raw = rest
      else:
        if command == _IAC:
          self._text += _IAC
        self._raw = rest[1:]
