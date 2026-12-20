from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict


class InputData(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)


class OutputData(InputData):
    pass


class Usecase(ABC):
    @abstractmethod
    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError
