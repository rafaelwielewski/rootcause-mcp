import json
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError

from rootcause_mcp.presentation.mcp.server import MCPContainer


def _serialize_service_topology(container: MCPContainer, service_name: str) -> str:
    if not container.fan_out_service.has_service(service_name):
        available = ', '.join(container.fan_out_service.list_service_names())
        raise ResourceNotFoundError(
            f"Service '{service_name}' is not configured. Available services: {available}.",
        )

    service_cfg = container.fan_out_service.get_service_config(service_name)
    bindings_payload: list[dict[str, Any]] = []
    all_capabilities: set[str] = set()

    for binding in service_cfg.backends:
        adapter = container.adapters[binding.backend]
        adapter_caps = sorted(cap.value for cap in adapter.capabilities)
        all_capabilities.update(adapter_caps)
        bindings_payload.append(
            {
                'backend': binding.backend,
                'backend_type': adapter.backend_type,
                'service_selector': binding.service_selector or service_name,
                'capabilities': adapter_caps,
                'options': dict(binding.options),
            },
        )

    payload = {
        'service': service_name,
        'environment': container.fan_out_service.resolve_service_environment(service_name),
        'description': service_cfg.description,
        'owner': service_cfg.owner,
        'repository': service_cfg.repository,
        'tags': list(service_cfg.tags),
        'capabilities': sorted(all_capabilities),
        'bindings': bindings_payload,
    }
    return json.dumps(payload, indent=2)


def register_resources(
    server: MCPServer[MCPContainer],
    get_container: Callable[[], MCPContainer | None],
) -> None:
    @server.resource(
        'service://catalog',
        name='service_catalog',
        title='Service Catalog',
        description='JSON catalog of all configured services, environments, observability backends, and supported capabilities.',
        mime_type='application/json',
    )
    async def get_service_catalog() -> str:
        container = get_container()
        if container is None:
            raise ResourceError('Server container is not initialized.')

        descriptors = container.fan_out_service.build_service_descriptors()
        backends_payload = [
            {
                'name': backend_name,
                'type': adapter.backend_type,
                'capabilities': sorted(cap.value for cap in adapter.capabilities),
                'timeout_seconds': container.config.backends[backend_name].timeout_seconds,
            }
            for backend_name, adapter in sorted(container.adapters.items())
        ]
        payload = {
            'total_services': len(descriptors),
            'services': [descriptor.model_dump(mode='json') for descriptor in descriptors],
            'backends': backends_payload,
        }
        return json.dumps(payload, indent=2)

    @server.resource(
        'service://{name}/topology',
        name='service_topology',
        title='Service Topology',
        description='Detailed backend bindings, selectors, and effective signal capabilities for a single configured service.',
        mime_type='application/json',
    )
    async def get_service_topology(name: str, ctx: Context[Any, MCPContainer]) -> str:
        container = ctx.request_context.lifespan_context
        return _serialize_service_topology(container, name)
