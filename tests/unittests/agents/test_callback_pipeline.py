# Copyright 2025 Google LLC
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

"""Tests for callback_pipeline module."""

import pytest

from google.adk.agents.callback_pipeline import CallbackExecutor
from google.adk.agents.callback_pipeline import CallbackPipeline
from google.adk.agents.callback_pipeline import normalize_callbacks


class TestNormalizeCallbacks:
  """Tests for normalize_callbacks helper function."""

  def test_none_input(self):
    """None should return empty list."""
    result = normalize_callbacks(None)
    assert result == []
    assert isinstance(result, list)

  def test_single_callback(self):
    """Single callback should be wrapped in list."""

    def my_callback():
      return 'result'

    result = normalize_callbacks(my_callback)
    assert result == [my_callback]
    assert len(result) == 1
    assert callable(result[0])

  def test_list_input(self):
    """List of callbacks should be returned as-is."""

    def cb1():
      pass

    def cb2():
      pass

    callbacks = [cb1, cb2]
    result = normalize_callbacks(callbacks)
    assert result == callbacks
    assert result is callbacks  # Same object

  def test_empty_list_input(self):
    """Empty list should be returned as-is."""
    result = normalize_callbacks([])
    assert result == []


class TestCallbackPipeline:
  """Tests for CallbackPipeline class."""

  @pytest.mark.asyncio
  async def test_empty_pipeline(self):
    """Empty pipeline should return None."""
    pipeline = CallbackPipeline()
    result = await pipeline.execute()
    assert result is None

  @pytest.mark.asyncio
  async def test_single_sync_callback(self):
    """Pipeline should execute single sync callback."""

    def callback():
      return 'result'

    pipeline = CallbackPipeline(callbacks=[callback])
    result = await pipeline.execute()
    assert result == 'result'

  @pytest.mark.asyncio
  async def test_single_async_callback(self):
    """Pipeline should execute single async callback."""

    async def callback():
      return 'async_result'

    pipeline = CallbackPipeline(callbacks=[callback])
    result = await pipeline.execute()
    assert result == 'async_result'

  @pytest.mark.asyncio
  async def test_early_exit_on_first_non_none(self):
    """Pipeline should exit on first non-None result."""
    call_count = {'count': 0}

    def cb1():
      call_count['count'] += 1
      return None

    def cb2():
      call_count['count'] += 1
      return 'second'

    def cb3():
      call_count['count'] += 1
      raise AssertionError('cb3 should not be called')

    pipeline = CallbackPipeline(callbacks=[cb1, cb2, cb3])
    result = await pipeline.execute()

    assert result == 'second'
    assert call_count['count'] == 2  # Only cb1 and cb2 called

  @pytest.mark.asyncio
  async def test_all_callbacks_return_none(self):
    """Pipeline should return None if all callbacks return None."""

    def cb1():
      return None

    def cb2():
      return None

    pipeline = CallbackPipeline(callbacks=[cb1, cb2])
    result = await pipeline.execute()
    assert result is None

  @pytest.mark.asyncio
  async def test_mixed_sync_async_callbacks(self):
    """Pipeline should handle mix of sync and async callbacks."""

    def sync_cb():
      return None

    async def async_cb():
      return 'mixed_result'

    pipeline = CallbackPipeline(callbacks=[sync_cb, async_cb])
    result = await pipeline.execute()
    assert result == 'mixed_result'

  @pytest.mark.asyncio
  async def test_callback_with_arguments(self):
    """Pipeline should pass arguments to callbacks."""

    def callback(x, y, z=None):
      return f'{x}-{y}-{z}'

    pipeline = CallbackPipeline(callbacks=[callback])
    result = await pipeline.execute('a', 'b', z='c')
    assert result == 'a-b-c'

  @pytest.mark.asyncio
  async def test_callback_with_keyword_arguments(self):
    """Pipeline should pass keyword arguments to callbacks."""

    def callback(*, name, value):
      return f'{name}={value}'

    pipeline = CallbackPipeline(callbacks=[callback])
    result = await pipeline.execute(name='test', value=42)
    assert result == 'test=42'

  @pytest.mark.asyncio
  async def test_add_callback_dynamically(self):
    """Should be able to add callbacks dynamically."""
    pipeline = CallbackPipeline()

    def callback():
      return 'added'

    assert not pipeline.has_callbacks()
    pipeline.add_callback(callback)
    assert pipeline.has_callbacks()

    result = await pipeline.execute()
    assert result == 'added'

  def test_has_callbacks(self):
    """has_callbacks should return correct value."""
    pipeline = CallbackPipeline()
    assert not pipeline.has_callbacks()

    pipeline = CallbackPipeline(callbacks=[lambda: None])
    assert pipeline.has_callbacks()

  def test_callbacks_property(self):
    """callbacks property should return the callbacks list."""

    def cb1():
      pass

    def cb2():
      pass

    callbacks = [cb1, cb2]
    pipeline = CallbackPipeline(callbacks=callbacks)
    assert pipeline.callbacks == callbacks


class TestCallbackExecutor:
  """Tests for CallbackExecutor class."""

  @pytest.mark.asyncio
  async def test_plugin_callback_returns_result(self):
    """Plugin callback result should be returned directly."""

    async def plugin_callback():
      return 'plugin_result'

    def agent_callback():
      raise AssertionError('Should not be called')

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[agent_callback]
    )
    assert result == 'plugin_result'

  @pytest.mark.asyncio
  async def test_plugin_callback_returns_none_fallback_to_agent(self):
    """Should fallback to agent callbacks if plugin returns None."""

    async def plugin_callback():
      return None

    def agent_callback():
      return 'agent_result'

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[agent_callback]
    )
    assert result == 'agent_result'

  @pytest.mark.asyncio
  async def test_both_return_none(self):
    """Should return None if both plugin and agent callbacks return None."""

    async def plugin_callback():
      return None

    def agent_callback():
      return None

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[agent_callback]
    )
    assert result is None

  @pytest.mark.asyncio
  async def test_empty_agent_callbacks(self):
    """Should handle empty agent callbacks list."""

    async def plugin_callback():
      return None

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[]
    )
    assert result is None

  @pytest.mark.asyncio
  async def test_sync_plugin_callback(self):
    """Should handle sync plugin callback."""

    def plugin_callback():
      return 'sync_plugin'

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[]
    )
    assert result == 'sync_plugin'

  @pytest.mark.asyncio
  async def test_arguments_passed_to_callbacks(self):
    """Arguments should be passed to both plugin and agent callbacks."""

    async def plugin_callback(x, y):
      assert x == 1
      assert y == 2
      return None

    def agent_callback(x, y):
      assert x == 1
      assert y == 2
      return f'{x}+{y}'

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback, agent_callbacks=[agent_callback], x=1, y=2
    )
    assert result == '1+2'


class TestRealWorldScenarios:
  """Tests simulating real ADK callback scenarios."""

  @pytest.mark.asyncio
  async def test_before_model_callback_scenario(self):
    """Simulate before_model_callback scenario."""
    # Simulating: plugin returns None, agent callback modifies request
    from unittest.mock import Mock

    mock_context = Mock()
    mock_request = Mock()

    async def plugin_callback(callback_context, llm_request):
      assert callback_context == mock_context
      assert llm_request == mock_request
      return None  # No override from plugin

    def agent_callback(callback_context, llm_request):
      # Agent modifies the request
      llm_request.modified = True
      return None  # Continue to next callback

    def agent_callback2(callback_context, llm_request):
      # Second agent callback returns a response (early exit)
      mock_response = Mock()
      mock_response.override = True
      return mock_response

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback,
        agent_callbacks=[agent_callback, agent_callback2],
        callback_context=mock_context,
        llm_request=mock_request,
    )

    assert result.override is True
    assert mock_request.modified is True

  @pytest.mark.asyncio
  async def test_after_tool_callback_scenario(self):
    """Simulate after_tool_callback scenario."""
    from unittest.mock import Mock

    mock_tool = Mock()
    mock_tool_args = {'arg1': 'value1'}
    mock_context = Mock()
    mock_result = {'result': 'original'}

    async def plugin_callback(tool, tool_args, tool_context, result):
      # Plugin overrides the result
      return {'result': 'overridden_by_plugin'}

    def agent_callback(tool, tool_args, tool_context, result):
      raise AssertionError('Should not be called due to plugin override')

    result = await CallbackExecutor.execute_with_plugins(
        plugin_callback=plugin_callback,
        agent_callbacks=[agent_callback],
        tool=mock_tool,
        tool_args=mock_tool_args,
        tool_context=mock_context,
        result=mock_result,
    )

    assert result == {'result': 'overridden_by_plugin'}


class TestBackwardCompatibility:
  """Tests ensuring backward compatibility with existing code."""

  def test_normalize_callbacks_matches_canonical_behavior(self):
    """normalize_callbacks should match canonical_*_callbacks behavior."""

    def callback1():
      pass

    def callback2():
      pass

    # Test None case
    assert normalize_callbacks(None) == []

    # Test single callback case
    assert normalize_callbacks(callback1) == [callback1]

    # Test list case
    callback_list = [callback1, callback2]
    assert normalize_callbacks(callback_list) == callback_list

    # This mimics the old canonical_*_callbacks logic:
    def old_canonical_callbacks(callback_input):
      if not callback_input:
        return []
      if isinstance(callback_input, list):
        return callback_input
      return [callback_input]

    # Verify they produce identical results
    for test_input in [None, callback1, callback_list]:
      assert normalize_callbacks(test_input) == old_canonical_callbacks(
          test_input
      )

