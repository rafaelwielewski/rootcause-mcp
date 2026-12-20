from rootcause_mcp.domain.services.fan_out_service import FanOutService
from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase
from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase


def build_list_deployments_usecase(fan_out_service: FanOutService) -> ListDeploymentsUsecase:
    from rootcause_mcp.domain.usecases.list_deployments import ListDeploymentsUsecase as UsecaseCls

    return UsecaseCls(fan_out_service=fan_out_service)


def build_investigate_window_usecase(fan_out_service: FanOutService) -> InvestigateWindowUsecase:
    from rootcause_mcp.domain.usecases.investigate_window import InvestigateWindowUsecase as UsecaseCls
    from rootcause_mcp.presentation.factories.services import build_log_template_service

    return UsecaseCls(
        fan_out_service=fan_out_service,
        template_service=build_log_template_service(),
    )
