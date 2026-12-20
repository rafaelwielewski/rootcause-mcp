class RootcauseError(Exception):
    code = 'rootcause_error'

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ConfigurationError(RootcauseError):
    code = 'configuration_error'


class ServiceNotFoundError(RootcauseError):
    code = 'service_not_found'

    def __init__(self, service: str) -> None:
        self.service = service
        super().__init__(f"Service '{service}' is not configured.")


class BackendNotFoundError(RootcauseError):
    code = 'backend_not_found'

    def __init__(self, backend: str) -> None:
        self.backend = backend
        super().__init__(f"Backend '{backend}' is not configured.")


class InvalidTimeWindowError(RootcauseError):
    code = 'invalid_time_window'


class TraceNotFoundError(RootcauseError):
    code = 'trace_not_found'

    def __init__(self, trace_id: str) -> None:
        self.trace_id = trace_id
        super().__init__(f"Trace '{trace_id}' was not found in any configured trace backend.")


class AdapterError(RootcauseError):
    code = 'adapter_error'

    def __init__(self, backend: str, message: str, *, code: str | None = None) -> None:
        self.backend = backend
        super().__init__(f'[{backend}] {message}', code=code)


class AdapterTimeoutError(AdapterError):
    code = 'adapter_timeout'


class AdapterAuthenticationError(AdapterError):
    code = 'adapter_authentication_error'


class AdapterQueryError(AdapterError):
    code = 'adapter_query_error'


class UnsupportedCapabilityError(AdapterError):
    code = 'unsupported_capability'

    def __init__(self, backend: str, capability: str) -> None:
        self.capability = capability
        super().__init__(backend, f"Capability '{capability}' is not supported by this backend.")
