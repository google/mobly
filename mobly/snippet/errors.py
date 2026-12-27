# Copyright 2022 Google Inc.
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
"""Module for errors thrown from snippet client objects."""

import re

# TODO(mhaoli): Package `mobly.snippet` should not import errors from
# android_device_lib. However, android_device_lib.DeviceError is the base error
# for the errors thrown from Android snippet clients and device controllers.
# We should resolve this legacy problem.
from mobly.controllers.android_device_lib import errors


class Error(errors.DeviceError):
  """Root error type for snippet clients."""


class ServerRestoreConnectionError(Error):
  """Raised when failed to restore the connection with the snippet server."""


class ServerStartError(Error):
  """Raised when failed to start the snippet server."""


class ServerStartProtocolError(ServerStartError):
  """Raised when protocol reported by the server startup process is unknown."""


class ServerStartPreCheckError(Error):
  """Raised when prechecks for starting the snippet server failed.

  Here are some precheck examples:
  * Whether the required software is installed on the device.
  * Whether the configuration file required by the server startup process
    is available.
  """


# The lines that a Java snippet server writes around the stack trace of an
# exception thrown by a snippet method.
_JAVA_STACKTRACE_HEADER = '-------------- Java Stacktrace ---------------'
_JAVA_STACKTRACE_FOOTER = '----------------------------------------------'

# A frame of a Java stack trace, e.g. "\tat com.example.Foo.bar(Foo.java:10)".
_JAVA_STACK_FRAME_PATTERN = re.compile(r'^\s+at\s')

# The string form of a Java exception: its fully qualified class name, followed
# by ": " and the exception message when there is one.
_JAVA_EXCEPTION_PATTERN = re.compile(
    r'^([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)(?::|$)'
)


def _split_java_error(error_msg):
  """Splits an error reported by a Java snippet server into its two parts.

  A Java snippet server reports an exception thrown by a snippet method as a
  single string: the Java stack trace between a header line and a footer line.
  The first lines of that stack trace describe the exception, and the lines
  after them are the stack frames.

  Args:
    error_msg: the error field of the RPC response.

  Returns:
    A tuple of (description, stacktrace) strings, or None if the error is not
    in the format of a Java snippet server. The stacktrace is None if the
    error has no stack frames.
  """
  if not isinstance(error_msg, str):
    return None
  prefix, header, body = error_msg.partition(_JAVA_STACKTRACE_HEADER)
  if not header or prefix.strip():
    return None
  body, footer, _ = body.rpartition(_JAVA_STACKTRACE_FOOTER)
  if not footer:
    return None
  lines = body.strip('\n').split('\n')
  frame_index = len(lines)
  for index, line in enumerate(lines):
    if _JAVA_STACK_FRAME_PATTERN.match(line):
      frame_index = index
      break
  description = '\n'.join(lines[:frame_index]).strip()
  if not description:
    return None
  stacktrace = '\n'.join(lines[frame_index:]).rstrip() or None
  return description, stacktrace


class ApiError(Error):
  """Raised when remote API reported an error.

  A Java snippet server reports the description of an exception and its stack
  trace as one message. This error separates the two: the description leads
  the error message, so that it is the first thing shown in test results, and
  both parts are available as attributes.

  Attributes:
    description: str, the description of the error reported by the snippet
      server. For a Java exception, this is the exception class followed by
      its message, e.g. `java.lang.IllegalStateException: Wi-Fi is off.`.
      For any other error, this is the error message as reported.
    stacktrace: str, the stack frames of the Java exception, including any
      `Caused by:` sections. None if the snippet server reported no stack
      trace.
    exception_type: str, the fully qualified class name of the Java exception,
      e.g. `java.lang.IllegalStateException`. None if the error is not a Java
      exception.
  """

  def __init__(self, ad, msg):
    self.description = msg
    self.stacktrace = None
    self.exception_type = None
    java_error = _split_java_error(msg)
    if java_error is not None:
      self.description, self.stacktrace = java_error
      match = _JAVA_EXCEPTION_PATTERN.match(self.description)
      if match:
        self.exception_type = match.group(1)
      msg = self.description
      if self.stacktrace is not None:
        msg = '\n'.join(
            [
                self.description,
                _JAVA_STACKTRACE_HEADER,
                self.stacktrace,
                _JAVA_STACKTRACE_FOOTER,
            ]
        )
    super().__init__(ad, msg)


class ProtocolError(Error):
  """Raised when there was an error in exchanging data with server."""

  NO_RESPONSE_FROM_HANDSHAKE = 'No response from handshake.'
  NO_RESPONSE_FROM_SERVER = (
      'No response from server. Check the device logcat for crashes.'
  )
  MISMATCHED_API_ID = 'RPC request-response ID mismatch.'
  RESPONSE_MISSING_FIELD = 'Missing required field in the RPC response: %s.'


class ServerDiedError(Error):
  """Raised if the snippet server died before all tests finish."""


# Error types for callback handlers
class CallbackHandlerBaseError(errors.DeviceError):
  """Base error type for snippet clients."""


class CallbackHandlerTimeoutError(Error):
  """Raised if the expected event does not occur within the time limit."""
