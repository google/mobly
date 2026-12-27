# Copyright 2018 Google Inc.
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

import logging
import os
import shutil
import time
from typing import Any, Callable, Optional, Pattern, Sequence, Set, Union

from mobly import utils
from mobly.controllers.android_device_lib import adb
from mobly.controllers.android_device_lib import errors
from mobly.controllers.android_device_lib import logcat_processor
from mobly.controllers.android_device_lib.services import base_service

CREATE_LOGCAT_FILE_TIMEOUT_SEC = 5

# Single compound device-shell command used by `_enable_logpersist`. See the
# comments in that method for why each step exists.
_ENABLE_LOGPERSIST_CMD = (
    'command -v logpersist.start >/dev/null 2>&1'
    ' && logpersist.stop --clear'
    ' && logpersist.start'
)

# Unique per kernel boot; used to detect that the device rebooted between a
# `stop()` and the next `start()` of this service.
_BOOT_ID_CMD = 'cat /proc/sys/kernel/random/boot_id'


class Error(errors.ServiceError):
  """Root error type for logcat service."""

  SERVICE_TYPE = 'Logcat'


class LogcatTimeoutError(Error):
  """Raised when a logcat wait operation times out."""


class Config:
  """Config object for logcat service.

  Attributes:
    clear_log: bool, clears the logcat before collection if True.
    logcat_params: string, extra params to be added to logcat command.
    output_file_path: string, the path on the host to write the log file to,
      including the actual filename. The service will automatically generate one
      if not specified.
  """

  def __init__(self, logcat_params=None, clear_log=True, output_file_path=None):
    self.clear_log = clear_log
    self.logcat_params = logcat_params if logcat_params else ''
    self.output_file_path = output_file_path


class Logcat(base_service.BaseService):
  """Android logcat service for Mobly's AndroidDevice controller.

  Attributes:
    adb_logcat_file_path: string, path to the file that the service writes adb
      logcat to by default.
  """

  OUTPUT_FILE_TYPE = 'logcat'

  def __init__(self, android_device, configs=None):
    super().__init__(android_device, configs)
    self._ad = android_device
    self._adb_logcat_process = None
    self._adb_logcat_file_obj = None
    self.adb_logcat_file_path = None
    self._processor = None
    self._last_connection_time = None
    # Kernel boot id observed by the most recent `start()`; None until the
    # service has started once (or if the id could not be read).
    self._boot_id = None
    # Logcat service uses a single config obj, using singular internal
    # name: `_config`.
    self._config = configs if configs else Config()

  def _get_processor(self) -> logcat_processor.LogcatProcessor:
    if self._processor is None:
      if not self.adb_logcat_file_path:
        raise Error(self._ad, 'Logcat service has not been started.')
      self._processor = logcat_processor.LogcatProcessor(
          self.adb_logcat_file_path,
          timeout_error_cls=lambda msg: LogcatTimeoutError(self._ad, msg),
      )
    return self._processor

  def _enable_logpersist(self):
    """Attempts to enable logpersist daemon to persist logs."""
    # Logpersist is only allowed on rootable devices because of excessive
    # reads/writes for persisting logs.
    if not self._ad.is_rootable:
      return

    logpersist_warning = (
        '%s encountered an error enabling persistent logs, logs may not get'
        ' saved.'
    )
    try:
      # A single compound shell command replaces three separate adb
      # round-trips. The `&&` chaining preserves the original short-circuit
      # semantics:
      #   1. Android L and older versions do not have logpersist installed,
      #      so check that the logpersist script exists before trying to use
      #      it. If missing, nothing else runs.
      #   2. Disable adb log spam filter for rootable devices. Have to stop
      #      and clear settings first because 'start' doesn't support --clear
      #      option before Android N. If stop fails, start is skipped.
      # Any non-zero exit code surfaces as a single AdbError.
      self._ad.adb.shell(_ENABLE_LOGPERSIST_CMD)
    except adb.AdbError:
      logging.warning(logpersist_warning, self)

  def _get_device_time(self) -> Optional[str]:
    """Retrieves current timestamp from device via ADB date command."""
    try:
      response = self._ad.adb.shell(['date', r'+%Y-%m-%d\ %H:%M:%S.%3N'])
      if response:
        return response.decode('utf-8').strip()
    except (adb.AdbError, UnicodeDecodeError):
      self._ad.log.debug('Failed to get device timestamp.')
    return None

  def _get_boot_id(self) -> Optional[str]:
    """Returns the device's current kernel boot id, or None if unavailable."""
    try:
      response = self._ad.adb.shell(_BOOT_ID_CMD)
      if response:
        return response.decode('utf-8').strip() or None
    except (adb.AdbError, UnicodeDecodeError):
      self._ad.log.debug('Failed to get device boot id.')
    return None

  def now(self) -> logcat_processor.LogcatPosition:
    """Captures the current logcat position and device timestamp.

    Creates a position marker representing the logcat stream right now to bound
    subsequent queries or wait operations.

    Examples::

      start = ad.services.logcat.now()
      ad.droid.wifiEnable()
      lines = ad.services.logcat.get_lines('STATE_CONNECTED', since=start)

    Returns:
      A :class:`logcat_processor.LogcatPosition` instance representing the
      current log state.
    """
    return logcat_processor.LogcatPosition.from_file(
        self.adb_logcat_file_path or '',
        timestamp=self._get_device_time(),
    )

  def get_lines(
      self,
      pattern: Optional[Union[str, Pattern[str]]] = None,
      *,
      tag: Optional[Union[str, Pattern[str], Sequence[str], Set[str]]] = None,
      level: Optional[Union[str, Sequence[str], Set[str]]] = None,
      since: Optional[
          Union[logcat_processor.LogcatPosition, logcat_processor.LogLine]
      ] = None,
      max_lines: Optional[int] = None,
  ) -> list[logcat_processor.LogLine]:
    """Gets log lines from the logcat file matching the given filters.

    Filters are evaluated conjunctively. At least one filter criteria
    (``pattern``, ``tag``, ``level``, ``since``, or ``max_lines``) must be
    specified. To retrieve the latest un-filtered logs, use :meth:`tail`
    instead.

    Examples::

      # Find error logs for a specific tag
      lines = ad.services.logcat.get_lines(tag='ActivityManager', level='E')

      # Find pattern matches since a marked position
      start = ad.services.logcat.now()
      ad.droid.wifiEnable()
      lines = ad.services.logcat.get_lines('WiFi connected', since=start)

    Args:
      pattern: Regular expression pattern matched against message and raw line.
      tag: Tag string, compiled regex pattern, or collection of tags to match.
      level: Severity level string ('V', 'D', 'I', 'W', 'E', 'F') or collection.
      since: Optional :class:`logcat_processor.LogcatPosition` or
        :class:`logcat_processor.LogLine` bounding search start.
      max_lines: Maximum number of matching log lines to return.

    Returns:
      A list of matching
      :class:`~mobly.controllers.android_device_lib.logcat_processor.LogLine`
      objects in file order.

    Raises:
      ValueError: If no filter criteria are provided.
    """
    return self._get_processor().get_lines(
        pattern=pattern,
        tag=tag,
        level=level,
        since=since,
        max_lines=max_lines,
    )

  def tail(
      self,
      num_lines: int = 100,
      pattern: Optional[Union[str, Pattern[str]]] = None,
      tag: Optional[Union[str, Pattern[str], Sequence[str], Set[str]]] = None,
      level: Optional[Union[str, Sequence[str], Set[str]]] = None,
  ) -> list[logcat_processor.LogLine]:
    """Tails the last matching log lines from the logcat file.

    Examples::

      # Get the last 50 log lines
      recent_lines = ad.services.logcat.tail(num_lines=50)

      # Get the last 5 fatal errors
      fatal_lines = ad.services.logcat.tail(num_lines=5, level='F')

    Args:
      num_lines: Number of matching lines to return from the end of the file.
      pattern: Optional regex pattern filter.
      tag: Optional tag filter.
      level: Optional severity level filter.

    Returns:
      A list of the last ``num_lines`` matching
      :class:`~mobly.controllers.android_device_lib.logcat_processor.LogLine`
      objects.
    """
    return self._get_processor().tail(
        num_lines=num_lines,
        pattern=pattern,
        tag=tag,
        level=level,
    )

  def listen(
      self,
      pattern: Optional[Union[str, Pattern[str]]] = None,
      tag: Optional[Union[str, Pattern[str], Sequence[str], Set[str]]] = None,
      level: Optional[Union[str, Sequence[str], Set[str]]] = None,
  ) -> logcat_processor.LogcatListenerContext:
    """Listens for real-time logcat events within a scoped context manager.

    Automatically captures current logcat position on entry and cleans up
    background workers upon exiting the context.

    Examples::

      with ad.services.logcat.listen(tag='WifiService') as listener:
        ad.droid.wifiEnable()
        event = listener.get_next_event(timeout=10.0)
        assert 'STATE_CONNECTED' in event.message

    Args:
      pattern: Optional regex pattern to filter incoming events.
      tag: Optional tag filter.
      level: Optional severity level filter.

    Returns:
      A :class:`logcat_processor.LogcatListenerContext` managing event queue
      and background stream.
    """
    cursor = self.now()
    return self._get_processor().listen(
        pattern=pattern,
        tag=tag,
        level=level,
        position=cursor,
    )

  def wait_for(
      self,
      patterns: Sequence[Union[str, Pattern[str]]],
      timeout_sec: float = 60.0,
      in_order: bool = True,
      since: Optional[
          Union[logcat_processor.LogcatPosition, logcat_processor.LogLine]
      ] = None,
  ) -> list[logcat_processor.LogLine]:
    """Waits until pattern(s) appear in logcat within the given timeout.

    Examples::

      # Wait for a single pattern
      lines = ad.services.logcat.wait_for(
          ['Bluetooth connected'], timeout_sec=10.0
      )

      # Wait for multiple patterns in sequential order
      steps = ['DHCP DISCOVER', 'DHCP OFFER', 'DHCP ACK']
      lines = ad.services.logcat.wait_for(
          steps, in_order=True, timeout_sec=15.0
      )

    Args:
      patterns: Sequence of string patterns or compiled regular expressions.
      timeout_sec: Maximum wall-clock time in seconds to wait before timing out.
      in_order: Whether patterns must occur in the specified sequential order
        (True) or any order (False).
      since: Optional :class:`logcat_processor.LogcatPosition` or
        :class:`logcat_processor.LogLine` bounding search start.

    Returns:
      A list of matching :class:`logcat_processor.LogLine` objects
      corresponding to each pattern in ``patterns``.

    Raises:
      LogcatTimeoutError: If matching pattern(s) are not found within
        ``timeout_sec``.
    """
    return self._get_processor().wait_for(
        patterns=patterns,
        timeout_sec=timeout_sec,
        in_order=in_order,
        since=since,
    )

  def create_output_excerpts(self, test_info):
    """Creates excerpts of adb logcat copied from current stream.

    This copies logcat lines from self.adb_logcat_file_path to an excerpt
    file, starting from the location where the previous excerpt ended.

    Call this method at the end of: `setup_class`, `teardown_test`, and
    `teardown_class`.

    Args:
      test_info: `self.current_test_info` in a Mobly test.

    Returns:
      List of strings, the absolute paths to excerpt files.
    """
    dest_path = test_info.output_path
    utils.create_dir(dest_path)
    filename = self._ad.generate_filename(
        self.OUTPUT_FILE_TYPE, test_info, 'txt'
    )
    excerpt_file_path = os.path.join(dest_path, filename)
    with open(
        excerpt_file_path,
        'w',
        encoding='utf-8',
        errors='replace',
        # When newline is '', line endings are read without conversion.
        newline='',
    ) as out:
      # Devices may accidentally go offline during test,
      # check not None before copying.
      if self._adb_logcat_file_obj:
        # Copies from the current offset (where the previous excerpt ended)
        # to EOF in large chunks instead of line-by-line in Python.
        shutil.copyfileobj(self._adb_logcat_file_obj, out)
    self._ad.log.debug('logcat excerpt created at: %s', excerpt_file_path)
    return [excerpt_file_path]

  @property
  def is_alive(self):
    return True if self._adb_logcat_process else False

  def clear_adb_log(self):
    """Clears cached adb content."""
    try:
      self._ad.adb.logcat('-c')
    except adb.AdbError as e:
      # On Android O, the clear command fails due to a known bug.
      # Catching this so we don't crash from this Android issue.
      if b'failed to clear' in e.stderr:
        self._ad.log.warning('Encountered known Android error to clear logcat.')
      else:
        raise

  def _assert_not_running(self):
    """Asserts the logcat service is not running.

    Raises:
      Error, if the logcat service is running.
    """
    if self.is_alive:
      raise Error(
          self._ad,
          'Logcat thread is already running, cannot start another one.',
      )

  def update_config(self, new_config):
    """Updates the configuration for the service.

    The service needs to be stopped before updating, and explicitly started
    after the update.

    This will reset the service. Previous output files may be orphaned if
    output path is changed.

    Args:
      new_config: Config, the new config to use.
    """
    self._assert_not_running()
    self._ad.log.info(
        '[LogcatService] Changing config from %s to %s',
        self._config,
        new_config,
    )
    self._config = new_config
    self._processor = None

  def _open_logcat_file(self):
    """Creates a file object that points to the beginning of the logcat file.

    Wait for the logcat file to be created by the subprocess if it doesn't
    exist.
    """
    if not self._adb_logcat_file_obj:
      deadline = time.perf_counter() + CREATE_LOGCAT_FILE_TIMEOUT_SEC
      while not os.path.exists(self.adb_logcat_file_path):
        if time.perf_counter() > deadline:
          raise Error(
              self._ad, 'Timeout while waiting for logcat file to be created.'
          )
        time.sleep(1)
      self._adb_logcat_file_obj = open(
          self.adb_logcat_file_path,  # pytype: disable=wrong-arg-types
          'r',
          encoding='utf-8',
          errors='replace',
          # When newline is '', line endings are read without conversion.
          newline='',
      )
      self._adb_logcat_file_obj.seek(0, os.SEEK_END)

  def _close_logcat_file(self):
    """Closes and resets the logcat file object, if it exists."""
    if self._adb_logcat_file_obj:
      self._adb_logcat_file_obj.close()
      self._adb_logcat_file_obj = None

  def start(self):
    """Starts a standing adb logcat collection.

    The collection runs in a separate subprocess and saves logs in a file.

    When the service is restarted after the device rebooted (e.g. by
    `AndroidDevice.handle_reboot`), the device's log buffer only holds lines
    produced since boot and nothing from it has been collected yet. In that
    case the buffer is not cleared, regardless of `Config.clear_log`, and the
    new `adb logcat` process dumps the whole buffer before following, so that
    logs emitted during boot (before `sys.boot_completed`) end up in
    `adb_logcat_file_path` and are visible to `get_lines`, `wait_for`, etc.
    """
    if self._ad.is_bootloader:
      self._ad.log.warning(
          'Skip starting logcat because the device is in fastboot mode.'
      )
      return
    self._assert_not_running()
    boot_id = self._get_boot_id()
    rebooted = (
        self._boot_id is not None
        and boot_id is not None
        and boot_id != self._boot_id
    )
    self._boot_id = boot_id
    if rebooted:
      self._ad.log.debug(
          '[LogcatService] Device rebooted since the last start; keeping the'
          ' boot-time logs instead of clearing the buffer.'
      )
    elif self._config.clear_log:
      self.clear_adb_log()
    self._start(dump_buffer=rebooted)
    self._open_logcat_file()

  def _start(self, dump_buffer=False):
    """Starts the actual subprocess logic of starting logcat.

    Args:
      dump_buffer: bool, if True the whole device log buffer is dumped before
        following new output, instead of only the most recent line.
    """
    self._enable_logpersist()
    output_file_path = self._config.output_file_path
    if output_file_path and output_file_path != self.adb_logcat_file_path:
      self._close_logcat_file()
      self.adb_logcat_file_path = output_file_path
    if not self.adb_logcat_file_path:
      f_name = self._ad.generate_filename(
          self.OUTPUT_FILE_TYPE, extension_name='txt'
      )
      logcat_file_path = os.path.join(self._ad.log_path, f_name)
      self.adb_logcat_file_path = logcat_file_path
    self._processor = logcat_processor.LogcatProcessor(
        self.adb_logcat_file_path,
        timeout_error_cls=lambda msg: LogcatTimeoutError(self._ad, msg),
    )
    utils.create_dir(os.path.dirname(self.adb_logcat_file_path))
    # In debugging mode of IntelijIDEA, "patch_args" remove
    # double quotes in args if starting and ending with it.
    # Add spaces at beginning and at last to fix this issue.
    if self._last_connection_time is not None:
      # Resuming: pick up everything logged since the service was paused.
      t_argument = '-T "%s"' % self._last_connection_time
      self._last_connection_time = None
    elif dump_buffer:
      # Restarting after a reboot: the buffer only holds this boot's logs.
      t_argument = ''
    else:
      # Fresh start: follow from the most recent line only.
      t_argument = '-T "1"'
    cmd = ' "%s" -s %s logcat -v threadtime %s %s >> "%s" ' % (
        adb.ADB,
        self._ad.serial,
        t_argument,
        self._config.logcat_params,
        self.adb_logcat_file_path,
    )
    process = utils.start_standing_subprocess(cmd, shell=True)
    self._adb_logcat_process = process

  def stop(self):
    """Stops the adb logcat service."""
    self._close_logcat_file()
    self._stop()

  def _stop(self):
    """Stops the background process for logcat."""
    if not self._adb_logcat_process:
      return
    try:
      utils.stop_standing_subprocess(self._adb_logcat_process)
    except Exception:
      self._ad.log.exception('Failed to stop adb logcat.')
    self._adb_logcat_process = None
    self._last_connection_time = None

  def pause(self):
    """Pauses logcat collection.

    Note: the service is unable to collect the logs when paused, if more
    logs are generated on the device than the device's log buffer can hold,
    some logs would be lost.
    """
    self._stop()
    try:
      response = self._ad.adb.shell(['date', r'+%Y-%m-%d\ %H:%M:%S.%3N'])
      if response:
        self._last_connection_time = response.decode('utf-8').strip()
    except adb.AdbError:
      self._ad.log.exception('Failed to get device time.')

  def resume(self):
    """Resumes a paused logcat service."""
    self._assert_not_running()
    # Not clearing the log regardless of the config when resuming.
    # Otherwise the logs during the paused time will be lost.
    self._start()
    self._open_logcat_file()
