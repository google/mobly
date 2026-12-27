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
"""Unit tests for mobly.snippet.errors."""

import unittest
from unittest import mock

from mobly.snippet import errors

_HEADER = '-------------- Java Stacktrace ---------------'
_FOOTER = '----------------------------------------------'

_FRAMES = (
    '\tat junit.framework.Assert.fail(Assert.java:50)\n'
    '\tat com.example.SignUpSnippet.signUp(SignUpSnippet.java:76)\n'
    '\tat java.lang.reflect.Method.invoke(Native Method)'
)


def _java_error(stacktrace):
  """Formats an error the way the Java snippet server reports it."""
  return f'\n{_HEADER}\n{stacktrace}\n{_FOOTER}'


class ApiErrorTest(unittest.TestCase):
  """Unit tests for errors.ApiError."""

  def setUp(self):
    super().setUp()
    self.mock_device = mock.MagicMock()
    self.mock_device.__repr__ = lambda _: '<AndroidDevice|SERIAL>'

  def test_java_exception_with_message(self):
    error = errors.ApiError(
        self.mock_device,
        _java_error(f'junit.framework.AssertionFailedError: blah\n{_FRAMES}'),
    )

    self.assertEqual(
        error.description, 'junit.framework.AssertionFailedError: blah'
    )
    self.assertEqual(error.stacktrace, _FRAMES)
    self.assertEqual(
        error.exception_type, 'junit.framework.AssertionFailedError'
    )
    self.assertEqual(
        str(error),
        '<AndroidDevice|SERIAL> junit.framework.AssertionFailedError: blah\n'
        f'{_HEADER}\n{_FRAMES}\n{_FOOTER}',
    )

  def test_java_exception_without_message(self):
    error = errors.ApiError(
        self.mock_device,
        _java_error(f'java.lang.NullPointerException\n{_FRAMES}'),
    )

    self.assertEqual(error.description, 'java.lang.NullPointerException')
    self.assertEqual(error.exception_type, 'java.lang.NullPointerException')
    self.assertEqual(error.stacktrace, _FRAMES)

  def test_java_exception_nested_class(self):
    error = errors.ApiError(
        self.mock_device,
        _java_error(
            'com.google.android.mobly.snippet.event.EventSnippet$'
            f'EventSnippetException: timeout.\n{_FRAMES}'
        ),
    )

    self.assertEqual(
        error.exception_type,
        'com.google.android.mobly.snippet.event.EventSnippet$'
        'EventSnippetException',
    )
    self.assertIn('EventSnippetException: timeout.', str(error))

  def test_java_exception_with_multiline_message(self):
    error = errors.ApiError(
        self.mock_device,
        _java_error(
            'java.lang.IllegalStateException: first line\n'
            f'second line\n{_FRAMES}'
        ),
    )

    self.assertEqual(
        error.description,
        'java.lang.IllegalStateException: first line\nsecond line',
    )
    self.assertEqual(error.stacktrace, _FRAMES)

  def test_java_exception_with_cause(self):
    stacktrace = (
        f'java.lang.RuntimeException: outer\n{_FRAMES}\n'
        'Caused by: java.io.IOException: inner\n'
        '\tat com.example.Io.read(Io.java:5)\n'
        '\t... 3 more'
    )
    error = errors.ApiError(self.mock_device, _java_error(stacktrace))

    self.assertEqual(error.description, 'java.lang.RuntimeException: outer')
    self.assertEqual(error.exception_type, 'java.lang.RuntimeException')
    self.assertTrue(error.stacktrace.startswith(_FRAMES))
    self.assertTrue(error.stacktrace.endswith('\t... 3 more'))
    self.assertIn('Caused by: java.io.IOException: inner', error.stacktrace)

  def test_java_exception_without_frames(self):
    error = errors.ApiError(
        self.mock_device, _java_error('java.lang.RuntimeException: no frames')
    )

    self.assertEqual(error.description, 'java.lang.RuntimeException: no frames')
    self.assertIsNone(error.stacktrace)
    self.assertEqual(
        str(error),
        '<AndroidDevice|SERIAL> java.lang.RuntimeException: no frames',
    )

  def test_message_not_from_java_server(self):
    error = errors.ApiError(self.mock_device, 'Snippet executed with error.')

    self.assertEqual(error.description, 'Snippet executed with error.')
    self.assertIsNone(error.stacktrace)
    self.assertIsNone(error.exception_type)
    self.assertEqual(
        str(error), '<AndroidDevice|SERIAL> Snippet executed with error.'
    )

  def test_message_with_text_before_header_is_kept_as_is(self):
    msg = f'Server said:{_java_error(f"java.lang.Error: x\n{_FRAMES}")}'
    error = errors.ApiError(self.mock_device, msg)

    self.assertEqual(error.description, msg)
    self.assertIsNone(error.stacktrace)
    self.assertIsNone(error.exception_type)
    self.assertEqual(str(error), f'<AndroidDevice|SERIAL> {msg}')

  def test_message_without_footer_is_kept_as_is(self):
    msg = f'\n{_HEADER}\njava.lang.Error: x\n{_FRAMES}'
    error = errors.ApiError(self.mock_device, msg)

    self.assertEqual(error.description, msg)
    self.assertIsNone(error.stacktrace)
    self.assertIsNone(error.exception_type)

  def test_description_not_a_java_class(self):
    error = errors.ApiError(
        self.mock_device, _java_error(f'Something went wrong\n{_FRAMES}')
    )

    self.assertEqual(error.description, 'Something went wrong')
    self.assertEqual(error.stacktrace, _FRAMES)
    self.assertIsNone(error.exception_type)

  def test_non_string_message(self):
    error = errors.ApiError(self.mock_device, {'code': 1})

    self.assertEqual(error.description, {'code': 1})
    self.assertIsNone(error.stacktrace)
    self.assertIsNone(error.exception_type)


if __name__ == '__main__':
  unittest.main()
