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

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Callable
from typing import Dict
from typing import List
from typing import Optional
from typing import TextIO
from typing import Union
import warnings

from mcp import StdioServerParameters
from mcp.types import ListToolsResult
from pydantic import model_validator
from typing_extensions import override

from ...agents.readonly_context import ReadonlyContext
from ...auth.auth_credential import AuthCredential
from ...auth.auth_schemes import AuthScheme
from ..base_tool import BaseTool
from ..base_toolset import BaseToolset
from ..base_toolset import ToolPredicate
from ..tool_configs import BaseToolConfig
from ..tool_configs import ToolArgsConfig
from ._internal import sanitize_header_value
from ._internal import validate_header_name
from ._internal import validate_header_value
from .mcp_session_manager import MCPSessionManager
from .mcp_session_manager import retry_on_errors
from .mcp_session_manager import SseConnectionParams
from .mcp_session_manager import StdioConnectionParams
from .mcp_session_manager import StreamableHTTPConnectionParams
from .mcp_tool import MCPTool
from .types import HeaderProvider

logger = logging.getLogger("google_adk." + __name__)


def create_session_state_header_provider(
    state_key: str,
    header_name: str = "Authorization",
    header_format: str = "Bearer {value}",
    default_value: Optional[str] = None,
    strict: bool = False,
) -> HeaderProvider:
  """Creates a header provider that extracts values from session state.

  This utility function generates a header_provider callable that can be used
  with McpToolset to automatically extract values from the session state and
  format them as HTTP headers for MCP server connections.

  .. warning::
      **Security Best Practice**: For sensitive, short-lived tokens like JWTs,
      use ``request_state`` instead of ``session.state`` to avoid persisting
      sensitive data to the database. Pass tokens via
      ``RunAgentRequest.request_state``, which will override ``session.state``
      for the duration of the request without being persisted.

  **Security Features:**

  - RFC 7230 compliant HTTP header validation and sanitization
  - Automatic protection against header injection attacks
  - Support for secure token propagation via session state
  - Configurable strict validation for header values

  **Security Best Practices:**

  1. **Token Security**: Use ``request_state`` for sensitive, short-lived tokens
    (JWTs, API keys) instead of ``session.state`` to avoid persisting sensitive data.

  2. **Header Validation**: Header names and values are automatically validated
    according to RFC 7230 to prevent injection attacks.

  3. **Complex Data**: For complex data structures, pre-serialize them or use
    ``state_header_format`` to ensure proper string representation.

  4. **Strict Mode**: Enable ``state_header_strict=True`` in configuration to
    catch non-primitive type errors early.

  Args:
      state_key: The key to look up in session.state (or request_state).
      header_name: The HTTP header name to set (default: 'Authorization').
      header_format: Format string for the header value. Use {value} as a
        placeholder for the state value (default: 'Bearer {value}').
      default_value: Default value if state_key is not found in session state.
        If None, the header is omitted when the key is missing.
      strict: If True, raises ValueError when non-primitive types are
        encountered. If False (default), logs a warning instead.

  Returns:
      A callable that takes a ReadonlyContext and returns a dictionary of
      headers to be used for the MCP session.

  Raises:
      ValueError: If strict=True and a non-primitive type is found in state,
        or if header_name is invalid.

  Example::

      # Example 1: Using request_state for JWT tokens (recommended)
      toolset = McpToolset(
          connection_params=StreamableHTTPConnectionParams(
              url="http://api.example.com/mcp"
          ),
          header_provider=create_session_state_header_provider(
              state_key="jwt_token",  # Will read from request_state first
              header_name="Authorization",
              header_format="Bearer {value}"
          )
      )

      # Client sends request with ephemeral JWT
      response = await agent.run(
          RunAgentRequest(
              session_id="user-123",
              request_state={"jwt_token": "eyJhbG..."}  # Ephemeral, not persisted
          )
      )
  """
  # Validate header name upfront
  validate_header_name(header_name)

  def provider(ctx: ReadonlyContext) -> Dict[str, str]:
    value = ctx.state.get(state_key, default_value)
    # Skip header if value is None or empty string
    if value is None or value == "":
      return {}

    validate_header_value(state_key, value, strict=strict)
    formatted_value = header_format.format(value=value)
    sanitized_value = sanitize_header_value(formatted_value)

    return {header_name: sanitized_value}

  return provider


def create_combined_header_provider(
    providers: List[HeaderProvider],
) -> HeaderProvider:
  """Creates a header provider that combines multiple providers.

  Args:
      providers: A list of header providers to combine.

  Returns:
      A single header provider that merges the results of all input providers.
  """

  def combined_provider(ctx: ReadonlyContext) -> Dict[str, str]:
    headers = {}
    num_providers = len(providers)
    for i, provider in enumerate(providers):
      try:
        provider_headers = provider(ctx)
        if provider_headers:
          headers.update(provider_headers)
      except Exception as e:
        logger.error(f"Header provider {i+1}/{num_providers} failed: {e}")
        raise

    if headers:
      logger.debug(
          f"Combined header provider generated {len(headers)} total headers"
      )
    return headers

  return combined_provider


class McpToolset(BaseToolset):
  """Connects to a MCP Server, and retrieves MCP Tools into ADK Tools.

  This toolset manages the connection to an MCP server and provides tools
  that can be used by an agent. It properly implements the BaseToolset
  interface for easy integration with the agent framework.

  Usage::

    toolset = McpToolset(
        connection_params=StdioServerParameters(
            command='npx',
            args=["-y", "@modelcontextprotocol/server-filesystem"],
        ),
        tool_filter=['read_file', 'list_directory']  # Optional: filter specific tools
    )

    # Use in an agent
    agent = LlmAgent(
        model='gemini-2.0-flash',
        name='enterprise_assistant',
        instruction='Help user accessing their file systems',
        tools=[toolset],
    )

    # Cleanup is handled automatically by the agent framework
    # But you can also manually close if needed:
    # await toolset.close()
  """

  def __init__(
      self,
      *,
      connection_params: Union[
          StdioServerParameters,
          StdioConnectionParams,
          SseConnectionParams,
          StreamableHTTPConnectionParams,
      ],
      tool_filter: Optional[Union[ToolPredicate, List[str]]] = None,
      tool_name_prefix: Optional[str] = None,
      errlog: TextIO = sys.stderr,
      auth_scheme: Optional[AuthScheme] = None,
      auth_credential: Optional[AuthCredential] = None,
      require_confirmation: Union[bool, Callable[..., bool]] = False,
      header_provider: Optional[HeaderProvider] = None,
  ):
    """Initializes the McpToolset.

    Args:
      connection_params: The connection parameters to the MCP server. Can be:
        ``StdioConnectionParams`` for using local mcp server (e.g. using ``npx`` or
        ``python3``); or ``SseConnectionParams`` for a local/remote SSE server; or
        ``StreamableHTTPConnectionParams`` for local/remote Streamable http
        server. Note, ``StdioServerParameters`` is also supported for using local
        mcp server (e.g. using ``npx`` or ``python3`` ), but it does not support
        timeout, and we recommend to use ``StdioConnectionParams`` instead when
        timeout is needed.
      tool_filter: Optional filter to select specific tools. Can be either: - A
        list of tool names to include - A ToolPredicate function for custom
        filtering logic
      tool_name_prefix: A prefix to be added to the name of each tool in this
        toolset.
      errlog: TextIO stream for error logging.
      auth_scheme: The auth scheme of the tool for tool calling
      auth_credential: The auth credential of the tool for tool calling
      require_confirmation: Whether tools in this toolset require
        confirmation. Can be a single boolean or a callable to apply to all
        tools.
      header_provider: A callable that takes a ReadonlyContext and returns a
        dictionary of headers to be used for the MCP session.
    """
    super().__init__(tool_filter=tool_filter, tool_name_prefix=tool_name_prefix)

    if not connection_params:
      raise ValueError("Missing connection params in McpToolset.")

    self._connection_params = connection_params
    self._errlog = errlog
    self._header_provider = header_provider

    # Create the session manager that will handle the MCP connection
    self._mcp_session_manager = MCPSessionManager(
        connection_params=self._connection_params,
        errlog=self._errlog,
    )
    self._auth_scheme = auth_scheme
    self._auth_credential = auth_credential
    self._require_confirmation = require_confirmation

  @retry_on_errors
  async def get_tools(
      self,
      readonly_context: Optional[ReadonlyContext] = None,
  ) -> List[BaseTool]:
    """Return all tools in the toolset based on the provided context.

    Args:
        readonly_context: Context used to filter tools available to the agent.
            If None, all tools in the toolset are returned.

    Returns:
        List[BaseTool]: A list of tools available under the specified context.
    """
    headers = (
        self._header_provider(readonly_context)
        if self._header_provider and readonly_context
        else None
    )
    # Get session from session manager
    session = await self._mcp_session_manager.create_session(headers=headers)

    # Fetch available tools from the MCP server
    timeout_in_seconds = (
        self._connection_params.timeout
        if hasattr(self._connection_params, "timeout")
        else None
    )
    try:
      tools_response: ListToolsResult = await asyncio.wait_for(
          session.list_tools(), timeout=timeout_in_seconds
      )
    except Exception as e:
      raise ConnectionError("Failed to get tools from MCP server.") from e

    # Apply filtering based on context and tool_filter
    tools = []
    for tool in tools_response.tools:
      mcp_tool = MCPTool(
          mcp_tool=tool,
          mcp_session_manager=self._mcp_session_manager,
          auth_scheme=self._auth_scheme,
          auth_credential=self._auth_credential,
          require_confirmation=self._require_confirmation,
          header_provider=self._header_provider,
      )

      if self._is_tool_selected(mcp_tool, readonly_context):
        tools.append(mcp_tool)
    return tools

  async def close(self) -> None:
    """Performs cleanup and releases resources held by the toolset.

    This method closes the MCP session and cleans up all associated resources.
    It's designed to be safe to call multiple times and handles cleanup errors
    gracefully to avoid blocking application shutdown.
    """
    try:
      await self._mcp_session_manager.close()
    except Exception as e:
      # Log the error but don't re-raise to avoid blocking shutdown
      print(f"Warning: Error during McpToolset cleanup: {e}", file=self._errlog)

  @override
  @classmethod
  def from_config(
      cls: type[McpToolset], config: ToolArgsConfig, config_abs_path: str
  ) -> McpToolset:
    """Creates an McpToolset from a configuration object."""
    mcp_toolset_config = McpToolsetConfig.model_validate(config.model_dump())

    if mcp_toolset_config.stdio_server_params:
      connection_params = mcp_toolset_config.stdio_server_params
    elif mcp_toolset_config.stdio_connection_params:
      connection_params = mcp_toolset_config.stdio_connection_params
    elif mcp_toolset_config.sse_connection_params:
      connection_params = mcp_toolset_config.sse_connection_params
    elif mcp_toolset_config.streamable_http_connection_params:
      connection_params = mcp_toolset_config.streamable_http_connection_params
    else:
      raise ValueError("No connection params found in McpToolsetConfig.")

    # Create header_provider from state_header_mapping if specified
    header_provider = None
    if mcp_toolset_config.state_header_mapping:
      state_mapping = mcp_toolset_config.state_header_mapping
      state_format = mcp_toolset_config.state_header_format or {}

      providers = [
          create_session_state_header_provider(
              state_key=state_key,
              header_name=header_name,
              header_format=state_format.get(header_name, "{value}"),
              default_value=None,
              strict=mcp_toolset_config.state_header_strict,
          )
          for state_key, header_name in state_mapping.items()
      ]

      header_provider = create_combined_header_provider(providers)

    return cls(
        connection_params=connection_params,
        tool_filter=mcp_toolset_config.tool_filter,
        tool_name_prefix=mcp_toolset_config.tool_name_prefix,
        auth_scheme=mcp_toolset_config.auth_scheme,
        auth_credential=mcp_toolset_config.auth_credential,
        header_provider=header_provider,
    )


class MCPToolset(McpToolset):
  """Deprecated name, use `McpToolset` instead."""

  def __init__(self, *args, **kwargs):
    warnings.warn(
        "MCPToolset class is deprecated, use `McpToolset` instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    super().__init__(*args, **kwargs)


class McpToolsetConfig(BaseToolConfig):
  """The config for McpToolset."""

  stdio_server_params: Optional[StdioServerParameters] = None

  stdio_connection_params: Optional[StdioConnectionParams] = None

  sse_connection_params: Optional[SseConnectionParams] = None

  streamable_http_connection_params: Optional[
      StreamableHTTPConnectionParams
  ] = None

  tool_filter: Optional[List[str]] = None

  tool_name_prefix: Optional[str] = None

  auth_scheme: Optional[AuthScheme] = None

  auth_credential: Optional[AuthCredential] = None

  state_header_mapping: Optional[Dict[str, str]] = None
  """Maps session state keys to HTTP header names.

  When specified, values from the session state will be extracted and passed
  as HTTP headers to the MCP server. This is useful for propagating
  authentication tokens or other context from the ADK session to the MCP server.

  Example::

      state_header_mapping:
        jwt_token: Authorization
        tenant_id: X-Tenant-ID

  This will read `session.state["jwt_token"]` and set it as the
  "Authorization" header, and read `session.state["tenant_id"]` and
  set it as the "X-Tenant-ID" header.
  """

  state_header_format: Optional[Dict[str, str]] = None
  """Optional formatting for header values extracted from session state.

  Supports format strings with {value} as a placeholder for the state value.
  Only applies to headers specified in state_header_mapping.

  Example::

      state_header_format:
        Authorization: "Bearer {value}"
        X-API-Key: "key:{value}"

  If not specified for a particular header, the value from session state is
  used as-is.
  """

  state_header_strict: bool = False
  """Enable strict type validation for state header values.

  When True, raises ValueError if state values are non-primitive types
  (not str, int, float, or bool). This helps catch configuration errors
  early by preventing accidental serialization of complex objects into headers.

  When False (default), non-primitive types trigger a warning but are still
  formatted into headers.

  Example::

      state_header_strict: true  # Raises error on non-primitive types
  """

  @model_validator(mode="after")
  def _check_only_one_params_field(self):
    param_fields = [
        self.stdio_server_params,
        self.stdio_connection_params,
        self.sse_connection_params,
        self.streamable_http_connection_params,
    ]
    populated_fields = [f for f in param_fields if f is not None]

    if len(populated_fields) != 1:
      raise ValueError(
          "Exactly one of stdio_server_params, stdio_connection_params,"
          " sse_connection_params, streamable_http_connection_params must be"
          " set."
      )
    return self
