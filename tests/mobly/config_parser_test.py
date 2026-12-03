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

import io
import os
import shutil
import tempfile
import unittest

from mobly import config_parser


class OutputTest(unittest.TestCase):
  """This test class has unit tests for the implementation of Mobly's output
  files.
  """

  def setUp(self):
    self.tmp_dir = tempfile.mkdtemp()

  def tearDown(self):
    shutil.rmtree(self.tmp_dir)

  def test__load_config_file(self):
    tmp_file_path = os.path.join(self.tmp_dir, 'config.yml')
    with io.open(tmp_file_path, 'w', encoding='utf-8') as f:
      f.write('TestBeds:\n')
      f.write('  # A test bed where adb will find Android devices.\n')
      f.write('  - Name: SampleTestBed\n')
      f.write('    Controllers:\n')
      f.write("        AndroidDevice: '*'\n")

    config = config_parser._load_config_file(tmp_file_path)
    self.assertEqual(config['TestBeds'][0]['Name'], 'SampleTestBed')

  def test__load_config_file_with_unicode(self):
    tmp_file_path = os.path.join(self.tmp_dir, 'config.yml')
    with io.open(tmp_file_path, 'w', encoding='utf-8') as f:
      f.write('TestBeds:\n')
      f.write('  # A test bed where adb will find Android devices.\n')
      f.write('  - Name: \u901a\n')
      f.write('    Controllers:\n')
      f.write("        AndroidDevice: '*'\n")

    config = config_parser._load_config_file(tmp_file_path)
    self.assertEqual(config['TestBeds'][0]['Name'], '\u901a')

  def _write_config(self, content):
    tmp_file_path = os.path.join(self.tmp_dir, 'config.yml')
    with io.open(tmp_file_path, 'w', encoding='utf-8') as f:
      f.write(content)
    return tmp_file_path

  def test_load_test_config_file_with_empty_sections(self):
    path = self._write_config(
        'MoblyParams:\n'
        'TestBeds:\n'
        '  - Name: SampleTestBed\n'
        '    Controllers:\n'
        '    TestParams:\n'
    )
    configs = config_parser.load_test_config_file(path)
    self.assertEqual(len(configs), 1)
    self.assertEqual(configs[0].controller_configs, {})
    self.assertEqual(configs[0].user_params, {})
    self.assertEqual(
        configs[0].log_path,
        os.path.abspath(config_parser._DEFAULT_LOG_PATH),
    )

  def test_load_test_config_file_with_empty_log_path(self):
    path = self._write_config(
        'MoblyParams:\n  LogPath:\nTestBeds:\n  - Name: SampleTestBed\n'
    )
    configs = config_parser.load_test_config_file(path)
    self.assertEqual(
        configs[0].log_path,
        os.path.abspath(config_parser._DEFAULT_LOG_PATH),
    )

  def test_load_test_config_file_empty_file_raises(self):
    path = self._write_config('')
    with self.assertRaisesRegex(
        config_parser.MoblyConfigError, 'Test config must be a dict'
    ):
      config_parser.load_test_config_file(path)

  def test_load_test_config_file_empty_testbeds_raises(self):
    path = self._write_config('TestBeds:\n')
    with self.assertRaisesRegex(
        config_parser.MoblyConfigError, 'must be a non-empty list'
    ):
      config_parser.load_test_config_file(path, tb_filters=['SampleTestBed'])

  def test_load_test_config_file_non_dict_sections_raise(self):
    for yaml_body, key in [
        (
            'MoblyParams: []\nTestBeds:\n  - Name: SampleTestBed\n',
            'MoblyParams',
        ),
        (
            'TestBeds:\n  - Name: SampleTestBed\n    Controllers: []\n',
            'Controllers',
        ),
        (
            'TestBeds:\n  - Name: SampleTestBed\n    TestParams: false\n',
            'TestParams',
        ),
    ]:
      with self.subTest(key=key):
        path = self._write_config(yaml_body)
        with self.assertRaisesRegex(
            config_parser.MoblyConfigError, f'Value for {key} must be a dict'
        ):
          config_parser.load_test_config_file(path)

  def test_run_config_type(self):
    config = config_parser.TestRunConfig()
    self.assertNotIn('summary_writer', str(config))
    self.assertNotIn('register_controller', str(config))

  def test_run_config_controller_configs_is_already_initialized(self):
    config = config_parser.TestRunConfig()
    expected_value = 'SOME_VALUE'
    self.assertEqual(
        config.controller_configs.get('NON_EXISTENT_KEY', expected_value),
        expected_value,
    )

  def test_run_config_user_params_is_already_initialized(self):
    config = config_parser.TestRunConfig()
    expected_value = 'SOME_VALUE'
    self.assertEqual(
        config.user_params.get('NON_EXISTENT_KEY', expected_value),
        expected_value,
    )


if __name__ == '__main__':
  unittest.main()
