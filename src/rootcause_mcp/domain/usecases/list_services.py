from rootcause_mcp.domain.contracts.usecase import InputData, OutputData, Usecase
from rootcause_mcp.domain.entities.service import ServiceDescriptor
from rootcause_mcp.domain.services.fan_out_service import FanOutService


class ListServicesInput(InputData):
    environment: str | None = None


class ListServicesOutput(OutputData):
    total_services: int
    services: list[ServiceDescriptor]


class ListServicesUsecase(Usecase):
    def __init__(self, fan_out_service: FanOutService) -> None:
        self.__fan_out_service = fan_out_service

    async def execute(self, data: ListServicesInput) -> ListServicesOutput:
        services = self.__fan_out_service.build_service_descriptors(environment=data.environment)
        return ListServicesOutput(
            total_services=len(services),
            services=services,
        )
